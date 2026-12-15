"""Deterministic controller and durable outbox regression tests."""

import tempfile
import unittest

from engine import Engine
from service import RequestError, Simulation


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.engine = Engine()
        self.engine.auto_env = False

    def advance(self, seconds):
        for _ in range(seconds):
            self.engine.tick()

    def start(self):
        self.advance(65)
        self.assertEqual(self.engine.pump, 100)

    def test_noise_wind_hysteresis_and_cooldown(self):
        e = self.engine
        self.start()
        e.controls({"noise": True})
        self.advance(1)
        self.assertFalse(e.valid["wind"])
        self.assertEqual(e.pump, 100)
        e.update({"wind": 13})
        self.advance(4)
        self.assertTrue(e.wind_high)
        self.assertEqual(e.pump, 0)
        e.update({"wind": 8})
        self.advance(200)
        self.assertTrue(e.wind_high)
        self.assertEqual(e.pump, 0)
        e.update({"wind": 3})
        self.advance(59)
        self.assertEqual(e.pump, 0)
        self.advance(65)
        self.assertGreater(e.pump, 0)
        self.assertEqual(e.snapshot()["valve"], e.pump)

    def test_manual_pause_cooldown(self):
        e = self.engine
        self.start()
        e.controls({"manual_stop": True})
        self.advance(1)
        e.controls({"manual_stop": False})
        self.advance(119)
        self.assertEqual(e.state, "RECOVERING")
        self.assertEqual(e.pump, 0)
        self.advance(1)
        self.assertEqual(e.state, "RUNNING")

    def test_competing_conditions_and_recovery_without_demand(self):
        e = self.engine
        self.start()
        e.update({"wind": 13, "rain_rate": 60, "indoor": 40})
        self.advance(305)
        self.assertEqual(len(e.blockers), 3)
        self.assertEqual(e.pump, 0)
        self.assertEqual(e.fan, 100)
        self.assertTrue(any("Gió mạnh" in a["message"] and "Mưa" in a["message"] for a in e.events))
        e.update({"wind": 3})
        self.advance(65)
        self.assertFalse(e.wind_high)
        self.assertTrue(e.rain_high)
        self.assertEqual(e.pump, 0)
        e.update({"rain_rate": 0, "soil": 70})
        self.advance(800)
        self.assertFalse(e.rain_high)
        self.assertFalse(e.demand)
        self.assertEqual(e.pump, 0)

    def test_fault_lock_and_acknowledgement(self):
        e = self.engine
        self.start()
        e.controls({"fault": "wind"})
        self.advance(2)
        self.assertNotEqual(e.state, "LOCKED")
        self.advance(1)
        self.assertEqual(e.state, "LOCKED")
        e.controls({"fault": "none", "values": {"wind": 8}})
        self.advance(125)
        self.assertEqual(e.pump, 0)
        with self.assertRaises(ValueError):
            e.controls({"unlock": True})
        e.controls({"values": {"wind": 3}})
        self.advance(125)
        self.assertTrue(e.can_unlock)
        with self.assertRaises(ValueError):
            e.controls({"unlock": True, "fault": "pump"})
        self.assertTrue(e.lock)
        e.controls({"unlock": True})
        self.advance(119)
        self.assertEqual(e.pump, 0)
        self.advance(1)
        self.assertGreater(e.pump, 0)

    def test_water_regulation_and_dry_run_lock(self):
        e = self.engine
        self.start()
        e.update({"soil": 45})
        self.advance(30)
        self.assertEqual(e.pump, 65)
        self.assertEqual(e.snapshot()["flow"], 7.8)
        e.update({"tank": 14})
        self.advance(1)
        self.assertEqual(e.state, "PAUSED")
        e.update({"tank": 4})
        self.advance(1)
        self.assertEqual(e.state, "LOCKED")
        self.assertEqual(e.pump, 0)
        e.update({"tank": 85})
        self.advance(140)
        self.assertEqual(e.state, "LOCKED")

    def test_fan_hysteresis_and_humidity(self):
        e = self.engine
        e.update({"indoor": 40})
        self.advance(70)
        self.assertEqual(e.fan, 100)
        e.update({"indoor": 34.5})
        self.advance(70)
        self.assertEqual(e.fan, 100)
        e.update({"indoor": 28, "indoor_humidity": 82})
        self.advance(70)
        self.assertEqual(e.fan, 75)
        e.update({"indoor_humidity": 65})
        self.advance(70)
        self.assertEqual(e.fan, 30)

    def test_fan_fault_and_temperature_fallback(self):
        e = self.engine
        e.controls({"preset": "heat", "fault": "fan"})
        self.advance(1)
        self.assertTrue(e.fan_lock)
        self.assertEqual(e.fan, 0)
        e.controls({"fault": "none"})
        self.advance(65)
        self.assertEqual(e.fan, 0)
        e.controls({"unlock": True})
        self.advance(65)
        self.assertEqual(e.fan, 100)
        e.controls({"fault": "temperature"})
        self.advance(65)
        self.assertEqual(e.fan, 30)
        self.assertFalse(e.valid["indoor"])
        e.controls({"auto": False})
        self.advance(1)
        self.assertEqual(e.fan, 0)

    def test_validation_is_atomic(self):
        e = self.engine
        for changes in ({"values": {"wind": 55}}, {"values": {"soil": float("nan")}},
                        {"values": {"wind": True}}, {"preset": []}, {"speed": True},
                        {"values": {"tank": 20, "direction": 360}, "lte": False}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                e.controls(changes)
        self.assertEqual(e.env["wind"], 3)
        self.assertEqual(e.env["tank"], 85)
        self.assertTrue(e.lte)


class Verification:
    device = {"id": {"id": "demo-station"}, "name": "test station"}

    def __init__(self):
        self.verified = False
        self.batches = []

    def publish(self, batch):
        self.batches.append(batch)
        return [row["ts"] for row in batch] if self.verified else []


class OutboxTests(unittest.TestCase):
    def test_station_edge_readback_reset_and_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = directory + "/simulation.sqlite"
            transport = Verification()
            app = Simulation(path, transport)
            initial = app.session
            app.apply(initial, {"lora": False, "lte": False})
            app.advance(5)
            self.assertEqual(app.snapshot()["counts"], {"STATION": 1, "EDGE": 1})
            self.assertFalse(app.sync_once())
            self.assertFalse(transport.batches)
            app.apply(initial, {"lora": True})
            app.advance(1)
            self.assertEqual(app.snapshot()["counts"], {"EDGE": 3})
            app.apply(initial, {"reset": True})
            self.assertNotEqual(app.session, initial)
            self.assertEqual(app.snapshot()["cloud"]["prior_pending"], 3)
            with self.assertRaises(RequestError):
                app.apply(initial, {"preset": "wind"})
            self.assertFalse(app.sync_once())
            self.assertEqual(app.snapshot()["counts"], {"EDGE": 1})
            app.close()

            app = Simulation(path, transport)
            try:
                transport.verified = True
                self.assertTrue(app.sync_once())
                self.assertEqual(transport.batches[0], transport.batches[1][:4])
                self.assertEqual(app.snapshot()["cloud"]["prior_pending"], 0)
                archive = app.history(initial)
                self.assertEqual(len(archive["records"]), 3)
                self.assertTrue(all(row["stage"] == "SYNCED" for row in archive["records"]))
            finally:
                app.close()
