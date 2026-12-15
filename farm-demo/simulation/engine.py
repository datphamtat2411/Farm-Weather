"""Deterministic virtual farm controller, ported from the standalone web demo."""

import math
import random
from collections import deque
from statistics import median

DEFAULT = {
    "temperature": 29.0, "humidity": 68.0, "pressure": 1012.0,
    "wind": 3.0, "direction": 135.0, "rain_rate": 0.0, "soil": 32.0,
    "indoor": 30.0, "indoor_humidity": 72.0, "tank": 85.0,
}
RANGES = {
    "temperature": (-10, 55), "humidity": (0, 100), "pressure": (850, 1100),
    "wind": (0, 40), "direction": (0, 359), "rain_rate": (0, 180),
    "soil": (0, 100), "indoor": (0, 65), "indoor_humidity": (0, 100), "tank": (0, 100),
}
PRESETS = {
    "normal": DEFAULT,
    "wind": dict(wind=13.0, rain_rate=0.0),
    "rain": dict(rain_rate=60.0, humidity=90.0, wind=4.0),
    "heat": dict(temperature=38.0, indoor=40.0, indoor_humidity=80.0, rain_rate=0.0),
    "dry": dict(soil=24.0, rain_rate=0.0, wind=3.0, tank=85.0),
    "combined": dict(wind=13.0, rain_rate=60.0, indoor=39.0, indoor_humidity=85.0),
    "recover": dict(wind=3.0, rain_rate=0.0, temperature=28.0, indoor=28.0, indoor_humidity=68.0),
}
FAULTS = ("none", "wind", "soil", "temperature", "pump", "fan")
SPEEDS = (1, 10, 30, 60)
SWITCHES = ("auto_env", "lora", "lte", "auto", "manual_stop")
RULES = {
    "wind_on": 10, "wind_off": 7, "wind_samples": 3, "rain_on": 5, "rain_off": 2,
    "rain_rate": 10, "rain_confirm": 30, "rain_window": 600,
    "soil_on": 35, "soil_off": 60, "dry_confirm": 60, "wet_confirm": 30,
    "tank_min": 15, "tank_critical": 5, "invalid_limit": 3,
    "safe_confirm": 60, "cooldown": 120, "fan_confirm": 60, "fan_hysteresis": 1,
}
FAN_STAGES = ((35, 100), (33, 75), (30, 50), (28, 30))
SWITCH_LABELS = {
    "speed": "Tốc độ thời gian", "auto_env": "Thời tiết tự biến động",
    "lora": "LoRaWAN", "lte": "4G", "auto": "Điều khiển tự động", "manual_stop": "Tạm dừng tưới",
}
FAULT_LABELS = {
    "none": "Không lỗi", "wind": "Cảm biến gió", "soil": "Cảm biến đất",
    "temperature": "Cảm biến nhiệt nhà màng", "pump": "Máy bơm", "fan": "Quạt thông gió",
}
PRESET_LABELS = {
    "normal": "Bình thường", "wind": "Gió mạnh", "rain": "Mưa lớn", "heat": "Nắng nóng",
    "dry": "Đất khô", "combined": "Gió + mưa + nóng", "recover": "Phục hồi",
}


class Engine:
    def __init__(self):
        self.t = 0
        self.env = dict(DEFAULT)
        self.speed = 30
        self.auto_env = self.lora = self.lte = self.auto = True
        self.manual_stop = self.noise = False
        self.fault = "none"
        self.preset = None
        self.rng = random.Random(12)
        self.wind_window = deque(maxlen=RULES["wind_samples"])
        self.rain_window = deque(maxlen=RULES["rain_window"])
        self.temps = deque(maxlen=5)
        self.wind_high = self.rain_high = False
        self.wind_good = self.rain_good = self.raining = 0
        self.wind_bad = self.soil_bad = self.fan_bad = self.healthy = 0
        self.valid = dict(wind=True, soil=True, indoor=True)
        self.demand = False
        self.soil_dry = self.soil_wet = 0
        self.lock = None
        self.fan_lock = False
        self.pump = 0
        self.fan = self.fan_candidate = 30
        self.fan_since = 0
        self.fan_reason = "Thông gió nền khi khởi tạo"
        self.fan_decision = None
        self.last_stop = -RULES["cooldown"]
        self.last_start = 0
        self.recover_count = 0
        self.pause_latched = False
        self.total_l = self.rain_total = self.rain10 = 0.0
        self.events = deque(maxlen=100)
        self.event_id = 0
        self.state = "IDLE"
        self.reason = "Đang xác nhận nhu cầu tưới"
        self.blockers = []
        self.decision = None
        self.recovery_remaining = 0
        self.log("system", "Bắt đầu phiên vận hành")

    def log(self, kind, message):
        self.event_id += 1
        self.events.appendleft(dict(id=self.event_id, t=self.t, kind=kind, message=message))

    @staticmethod
    def validate_values(fields):
        if not isinstance(fields, dict):
            raise ValueError("Thông số phải là một đối tượng.")
        for key, value in fields.items():
            if (key not in RANGES or type(value) not in (int, float)
                    or not RANGES[key][0] <= value <= RANGES[key][1]):
                raise ValueError(f"Giá trị không hợp lệ: {key}")

    def update(self, fields):
        self.validate_values(fields)
        self.env.update(fields)
        self.auto_env = False

    def controls(self, changes):
        allowed = {*SWITCHES, "preset", "values", "speed", "fault", "noise", "unlock"}
        if not isinstance(changes, dict) or not changes or set(changes) - allowed:
            raise ValueError("Điều khiển không hợp lệ.")
        if "unlock" in changes:
            if changes != {"unlock": True} or changes["unlock"] is not True:
                raise ValueError("Gửi xác nhận an toàn riêng.")
            self.acknowledge()
            return
        if "preset" in changes and (type(changes["preset"]) is not str or changes["preset"] not in PRESETS):
            raise ValueError("Kịch bản không hợp lệ.")
        if "speed" in changes and (type(changes["speed"]) is not int or changes["speed"] not in SPEEDS):
            raise ValueError("Tốc độ không hợp lệ.")
        if "fault" in changes and changes["fault"] not in FAULTS:
            raise ValueError("Loại lỗi thử không hợp lệ.")
        if any(type(changes[key]) is not bool for key in (*SWITCHES, "noise") if key in changes):
            raise ValueError("Công tắc phải là giá trị bật hoặc tắt.")
        if "values" in changes:
            self.validate_values(changes["values"])
        if {"values", "preset", "fault"} & changes.keys() or changes.get("noise"):
            self.healthy = 0
        if "preset" in changes:
            self.preset = changes["preset"]
            self.update(PRESETS[self.preset])
            self.log("system", f"Kịch bản: {PRESET_LABELS[self.preset]}")
        if "values" in changes:
            self.preset = None
            self.update(changes["values"])
            self.log("system", "Đã cập nhật đầu vào môi trường.")
        for key in (*SWITCHES, "speed"):
            if key in changes and getattr(self, key) != changes[key]:
                value = changes[key]
                setattr(self, key, value)
                label = f"{value}×" if key == "speed" else ("Bật" if value else "Tắt")
                self.log("network" if key in ("lora", "lte") else "system", f"{SWITCH_LABELS[key]}: {label}")
        if "fault" in changes and changes["fault"] != self.fault:
            self.fault = changes["fault"]
            self.log("fault", f"Kịch bản lỗi: {FAULT_LABELS[self.fault]}")
        if changes.get("noise"):
            self.noise = True
            self.log("sensor", "Đã chèn một mẫu gió nhiễu; mẫu sẽ bị loại.")

    def acknowledge(self):
        if not self.lock and not self.fan_lock:
            raise ValueError("Không có khóa an toàn cần xác nhận.")
        if not self.can_unlock:
            raise ValueError("Cần gỡ lỗi, đủ nước và xác nhận thời tiết an toàn trong 60 giây.")
        if self.lock:
            self.last_stop = self.t
            self.pause_latched = True
        self.lock = None
        self.fan_lock = False
        self.recover_count = 0
        self.log("system", "Đã xác nhận kiểm tra an toàn; chờ điều kiện vận hành.")

    @property
    def can_unlock(self):
        return (bool(self.lock or self.fan_lock) and self.fault == "none" and not self.noise
                and self.healthy >= RULES["safe_confirm"] and self.env["tank"] >= RULES["tank_min"])

    def sample_weather(self):
        e = self.env
        was_valid = self.valid
        self.valid = dict(wind=self.fault != "wind" and not self.noise,
                          soil=self.fault != "soil", indoor=self.fault != "temperature")
        self.noise = False
        for key, label in (("wind", "Gió"), ("soil", "Độ ẩm đất"), ("indoor", "Nhiệt nhà màng")):
            if self.valid[key] != was_valid[key]:
                text = "mẫu hợp lệ trở lại" if self.valid[key] else "đã loại mẫu không hợp lệ"
                self.log("sensor", f"{label}: {text}.")
        if self.valid["wind"]:
            self.wind_window.append(e["wind"])
        else:
            self.wind_window.clear()
        complete = len(self.wind_window) == RULES["wind_samples"]
        average = sum(self.wind_window) / len(self.wind_window) if self.wind_window else None
        wind_safe = complete and average < RULES["wind_off"]
        if complete and average >= RULES["wind_on"]:
            self.wind_high = True
            self.wind_good = 0
        elif self.wind_high:
            self.wind_good = self.wind_good + 1 if wind_safe else 0
            if self.wind_good >= RULES["safe_confirm"]:
                self.wind_high = False

        rain = e["rain_rate"] / 3600
        self.rain_window.append(rain)
        self.rain_total += rain
        self.rain10 = sum(self.rain_window)
        rain_safe = self.rain10 < RULES["rain_off"] and e["rain_rate"] < 1
        if self.rain10 >= RULES["rain_on"] - 1e-9:
            self.rain_high = True
            self.rain_good = 0
        elif self.rain_high:
            self.rain_good = self.rain_good + 1 if rain_safe else 0
            if self.rain_good >= RULES["safe_confirm"]:
                self.rain_high = False
        self.raining = self.raining + 1 if e["rain_rate"] >= RULES["rain_rate"] else 0
        safe = wind_safe and rain_safe and e["tank"] >= RULES["tank_min"]
        self.healthy = self.healthy + 1 if safe and self.fault == "none" else 0
        return rain, safe

    def irrigation(self, safe):
        e = self.env
        self.wind_bad = 0 if self.valid["wind"] else self.wind_bad + 1
        self.soil_bad = 0 if self.valid["soil"] else self.soil_bad + 1
        if self.fault == "pump":
            self.lock = "Lỗi máy bơm — cần kiểm tra"
        elif e["tank"] <= RULES["tank_critical"]:
            self.lock = "Bồn nước cạn — bảo vệ bơm"
        elif max(self.wind_bad, self.soil_bad) >= RULES["invalid_limit"]:
            self.lock = "Lỗi cảm biến quan trọng — cần kiểm tra"

        self.soil_dry = self.soil_dry + 1 if self.valid["soil"] and e["soil"] <= RULES["soil_on"] else 0
        self.soil_wet = self.soil_wet + 1 if self.valid["soil"] and e["soil"] >= RULES["soil_off"] else 0
        if self.soil_dry >= RULES["dry_confirm"]:
            self.demand = True
        if self.soil_wet >= RULES["wet_confirm"]:
            self.demand = False

        blockers = []
        if self.wind_high:
            blockers.append("Gió mạnh đã xác nhận")
        if self.rain_high:
            blockers.append("Mưa tích lũy 10 phút vượt ngưỡng")
        if self.raining >= RULES["rain_confirm"]:
            blockers.append("Mưa liên tục 30 giây")
        if e["tank"] < RULES["tank_min"]:
            blockers.append("Mực nước thấp")
        if self.manual_stop or not self.auto:
            blockers.append("Người vận hành tạm dừng tưới")
        valid = self.valid["wind"] and self.valid["soil"]
        modulation = 100 if e["soil"] < RULES["soil_on"] else 65 if e["soil"] < 50 else 30
        target = 0
        self.recovery_remaining = 0
        if self.lock or blockers:
            state = "LOCKED" if self.lock else "PAUSED"
            reason = " · ".join(([self.lock] if self.lock else []) + blockers)
            self.pause_latched = True
            self.recover_count = 0
        elif not self.demand:
            state, reason = "IDLE", "Đất đủ ẩm hoặc chưa xác nhận nhu cầu tưới"
            self.recover_count = 0
        elif not valid:
            # A single invalid sample inhibits a start but does not trip a running pump.
            target = self.pump
            state, reason = ("RUNNING" if target else "RECOVERING"), "Chờ mẫu cảm biến hợp lệ"
            self.recover_count = 0
        elif self.pause_latched or self.t - self.last_stop < RULES["cooldown"]:
            self.recover_count = self.recover_count + 1 if safe else 0
            self.recovery_remaining = max(RULES["safe_confirm"] - self.recover_count,
                                          RULES["cooldown"] - (self.t - self.last_stop), 0)
            if self.recovery_remaining == 0:
                self.pause_latched = False
                target, state = modulation, "RUNNING"
                reason = "Điều kiện an toàn và đất còn cần nước — tự phục hồi"
            else:
                state = "RECOVERING"
                reason = ("Chờ xác nhận an toàn và hết thời gian chống đóng cắt" if safe
                          else "Chờ gió, mưa và mực nước trở về mức an toàn")
        else:
            target, state = modulation, "RUNNING"
            reason = "Đất cần nước, thời tiết và nguồn nước phù hợp"

        if target and self.pump and self.t - self.last_start < 30:
            target = self.pump
        if target != self.pump:
            if target:
                self.last_start = self.t
            else:
                self.last_stop = self.t
            self.log("irrigation", f"Bơm và van {self.pump}% → {target}%: {reason}.")
            self.pump = target
        # Log changes of confirmed blockers even when the device is already stopped.
        decision = (state, self.lock, tuple(blockers))
        if decision != self.decision:
            self.log("alert" if state in ("LOCKED", "PAUSED") else "state", reason)
        self.state, self.reason, self.blockers, self.decision = state, reason, blockers, decision

    def ventilation(self):
        e = self.env
        if self.fault == "fan":
            self.fan_lock = True
        self.fan_bad = 0 if self.valid["indoor"] else self.fan_bad + 1
        if self.valid["indoor"]:
            self.temps.append(e["indoor"])
        else:
            self.temps.clear()
        if self.fan_lock:
            candidate, mode, reason = 0, "lock", "Lỗi quạt — khóa an toàn"
        elif not self.auto:
            candidate, mode, reason = 0, "off", "Điều khiển tự động đã tắt"
        elif self.fan_bad >= RULES["invalid_limit"]:
            candidate, mode, reason = 30, "fallback", "Lỗi cảm biến nhiệt — thông gió dự phòng"
        elif not self.valid["indoor"]:
            candidate, mode, reason = self.fan, "validate", "Chờ xác nhận cảm biến nhiệt"
        else:
            temp = median(self.temps)
            candidate = next((stage for threshold, stage in FAN_STAGES if temp >= threshold), 0)
            for threshold, stage in FAN_STAGES:
                if candidate < self.fan == stage and temp >= threshold - RULES["fan_hysteresis"]:
                    candidate = stage
            humid = e["indoor_humidity"] >= 80 and e["humidity"] + 5 < e["indoor_humidity"]
            if humid:
                candidate = max(candidate, 75)
            mode = "auto"
            reason = f"Nhiệt nhà màng {temp:.1f} °C · Độ ẩm {e['indoor_humidity']:.0f}%"
            if humid:
                reason += " · Không khí bên ngoài khô hơn"
        if mode != self.fan_decision and mode in ("lock", "fallback"):
            self.log("alert", reason)
        if candidate != self.fan_candidate:
            self.fan_candidate, self.fan_since = candidate, self.t
        if candidate != self.fan and (mode in ("lock", "off")
                                      or self.t - self.fan_since >= RULES["fan_confirm"]):
            self.log("ventilation", f"Quạt {self.fan}% → {candidate}%: {reason}.")
            self.fan = candidate
        if candidate != self.fan:
            reason += f" · Đang xác nhận cấp {candidate}%"
        self.fan_reason, self.fan_decision = reason, mode

    def tick(self):
        self.t += 1
        if self.auto_env and self.t % 30 == 0:
            for key, base, amplitude in (
                ("temperature", 29, 1.5), ("humidity", 68, 5), ("wind", 3, 1),
                ("indoor", 31, 1.5), ("indoor_humidity", 72, 4), ("pressure", 1012, 1),
            ):
                drift = amplitude * math.sin(self.t / 900) + self.rng.uniform(-amplitude / 5, amplitude / 5)
                self.env[key] = round(base + drift, 2)
        rain, safe = self.sample_weather()
        self.irrigation(safe)
        self.ventilation()
        # Illustrative water balance; there is no physical flow measurement.
        liters = 12 * self.pump / 100 / 60
        self.total_l += liters
        self.env["soil"] = min(100, max(0, self.env["soil"] + liters * .025 + rain * .5 - .0007))
        self.env["tank"] = max(0, self.env["tank"] - liters / 20)

    def snapshot(self):
        return dict(
            t=self.t, env={key: round(value, 2) for key, value in self.env.items()},
            speed=self.speed, auto_env=self.auto_env, auto=self.auto, manual_stop=self.manual_stop,
            lora=self.lora, lte=self.lte, fault=self.fault, preset=self.preset,
            state=self.state, reason=self.reason, blockers=list(self.blockers),
            pump=self.pump, valve=self.pump, fan=self.fan, fan_reason=self.fan_reason,
            flow=round(12 * self.pump / 100, 2), water=round(self.total_l, 2),
            rain10=round(self.rain10, 3), rain_total=round(self.rain_total, 3),
            wind_alarm=self.wind_high, rain_alarm=self.rain_high,
            sustained_rain=self.raining >= RULES["rain_confirm"], lock=self.lock,
            fan_lock=self.fan_lock, demand=self.demand, valid=dict(self.valid),
            healthy=min(self.healthy, RULES["safe_confirm"]), can_unlock=self.can_unlock,
            recovery_remaining=self.recovery_remaining, events=list(self.events),
        )
