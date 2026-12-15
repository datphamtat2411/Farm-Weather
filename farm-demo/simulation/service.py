"""Run the web simulator and its private, ThingsBoard-authenticated API."""

import argparse
import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from engine import FAULT_LABELS, PRESET_LABELS, RANGES, RULES, SPEEDS, Engine
from provision import ApiError, Rest
from thingsboard import Telemetry, ident, install, telemetry_values

PREFIX = "/api/farm-simulation"
POLL = 0.25
LOG = logging.getLogger(__name__)


class Simulation:
    def __init__(self, path, transport):
        self.transport = transport
        self.lock = threading.RLock()
        self.closed = threading.Event()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS owner (device TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, started INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS records (
                session TEXT NOT NULL, seq INTEGER NOT NULL, ts INTEGER NOT NULL UNIQUE,
                data TEXT NOT NULL, stage TEXT NOT NULL CHECK(stage IN ('STATION','EDGE','SYNCED')),
                PRIMARY KEY(session, seq));
            CREATE INDEX IF NOT EXISTS records_stage_ts ON records(stage, ts);
        """)
        device_id = ident(transport.device)
        with self.db:
            self.db.execute("INSERT INTO owner SELECT ? WHERE NOT EXISTS (SELECT 1 FROM owner)", (device_id,))
        if self.db.execute("SELECT device FROM owner").fetchall() != [(device_id,)]:
            self.db.close()
            raise ValueError("This database belongs to a different ThingsBoard virtual station.")
        self.last_ts = self.db.execute("SELECT COALESCE(MAX(ts), 0) FROM records").fetchone()[0]
        self.cloud_error = ""
        self.new_session()

    def new_session(self):
        session, engine = uuid.uuid4().hex, Engine()
        ts = max(time.time_ns() // 1_000_000, self.last_ts + 1)
        with self.db:
            self.db.execute("INSERT INTO sessions VALUES (?, ?)", (session, ts))
            self.write_record(session, 1, ts, engine)
            self.db.execute("UPDATE records SET stage='EDGE' WHERE stage='STATION'")
        self.session, self.engine, self.seq, self.last_ts = session, engine, 1, ts
        self.pending_sample = False
        self.fraction = 0.0

    def write_record(self, session, sequence, timestamp, engine):
        data = engine.snapshot()
        del data["events"]
        stage = "EDGE" if engine.lora else "STATION"
        self.db.execute("INSERT INTO records VALUES (?, ?, ?, ?, ?)",
                        (session, sequence, timestamp, json.dumps(data, ensure_ascii=False), stage))

    def record(self):
        ts = max(time.time_ns() // 1_000_000, self.last_ts + 1)
        with self.db:
            self.write_record(self.session, self.seq + 1, ts, self.engine)
        self.seq += 1
        self.last_ts = ts

    def advance(self, steps):
        with self.lock:
            for _ in range(steps):
                old_event = self.engine.event_id
                self.engine.tick()
                if self.pending_sample or self.engine.t % 60 == 0 or self.engine.event_id != old_event:
                    self.record()
                    self.pending_sample = False
            if self.engine.lora:
                with self.db:
                    self.db.execute("UPDATE records SET stage='EDGE' WHERE stage='STATION'")

    def tick_loop(self):
        previous = time.monotonic()
        while not self.closed.wait(POLL):
            now = time.monotonic()
            with self.lock:
                # Don't fast-forward an entire laptop suspend on wakeup.
                self.fraction += min(now - previous, 1) * self.engine.speed
                steps = int(self.fraction)
                self.fraction -= steps
                self.advance(steps)
            previous = now

    def sync_once(self):
        with self.lock:
            if not self.engine.lte:
                return False
            rows = self.db.execute(
                "SELECT session,seq,ts,data FROM records WHERE stage='EDGE' ORDER BY ts LIMIT 20"
            ).fetchall()
        if not rows:
            return False
        batch = [{"ts": ts, "values": telemetry_values(session, seq, json.loads(raw))}
                 for session, seq, ts, raw in rows]
        try:
            verified = self.transport.publish(batch)
            error = ""
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            verified = ()
            error = "Chưa thể xác minh telemetry với ThingsBoard; sẽ thử lại."
        with self.lock, self.db:
            self.db.executemany("UPDATE records SET stage='SYNCED' WHERE ts=? AND stage='EDGE'",
                                ((ts,) for ts in verified))
            if error and error != self.cloud_error:
                LOG.warning("%s", error)
            self.cloud_error = error
        return len(verified) == len(batch)

    def sync_loop(self):
        while not self.closed.wait(0.5):
            if not self.sync_once() and self.cloud_error:
                self.closed.wait(1)

    def snapshot(self):
        with self.lock:
            counts = dict(self.db.execute(
                "SELECT stage, count(*) FROM records WHERE session=? GROUP BY stage", (self.session,)
            ))
            verified = self.db.execute(
                "SELECT MAX(ts) FROM records WHERE session=? AND stage='SYNCED'", (self.session,)
            ).fetchone()[0]
            pending = self.db.execute(
                "SELECT count(*) FROM records WHERE session!=? AND stage IN ('STATION','EDGE')",
                (self.session,),
            ).fetchone()[0]
            return {
                **self.engine.snapshot(), "session": self.session, "counts": counts,
                "awaiting_sample": self.pending_sample,
                "cloud": {"device": self.transport.device["name"], "device_id": ident(self.transport.device),
                          "error": self.cloud_error, "last_verified": verified, "prior_pending": pending},
                "config": {"rules": RULES, "ranges": RANGES, "speeds": SPEEDS,
                           "presets": PRESET_LABELS, "faults": FAULT_LABELS},
            }

    def history(self, session=None):
        with self.lock:
            session = session or self.session
            selected = self.db.execute("SELECT started FROM sessions WHERE id=?", (session,)).fetchone()
            if not selected:
                raise RequestError(404, "Không tìm thấy phiên vận hành.")
            sessions = self.db.execute("SELECT id, started FROM sessions ORDER BY started DESC LIMIT 25")
            rows = self.db.execute(
                "SELECT ts,data,stage FROM records WHERE session=? ORDER BY seq DESC LIMIT 160", (session,)
            ).fetchall()
            return {
                "selected": session, "active": self.session,
                "sessions": [{"id": key, "started": started} for key, started in sessions],
                "records": [{**json.loads(data), "ts": ts, "stage": stage} for ts, data, stage in reversed(rows)],
            }

    def apply(self, session, changes):
        with self.lock:
            if session != self.session:
                raise RequestError(409, "Phiên đã thay đổi. Hãy cập nhật trước khi gửi lại.")
            if changes == {"reset": True} and changes["reset"] is True:
                self.new_session()
            else:
                self.engine.controls(changes)
                self.pending_sample = True
            return self.snapshot()

    def close(self):
        with self.lock:
            self.db.close()


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def check_user(url, ca_file, tenant):
    def authenticate(authorization):
        if not authorization or not authorization.startswith("Bearer ") or len(authorization) > 8192:
            raise RequestError(401, "Cần đăng nhập ThingsBoard.")
        try:
            user = Rest(url, ca_file, authorization=authorization, timeout=5).request("GET", "/api/auth/user")
        except ApiError as error:
            if error.status in (401, 403):
                raise RequestError(401, "Phiên đăng nhập ThingsBoard đã hết hạn.") from None
            raise
        if user["authority"] != "TENANT_ADMIN" or user["tenantId"] != tenant:
            raise RequestError(403, "Chỉ quản trị viên FarmWeather có quyền truy cập.")
    return authenticate


def handler_for(app, authenticate):
    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *_args):
            pass

        def reply(self, status, value):
            payload = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def handle_request(self):
            try:
                target = urlsplit(self.path)
                route = (self.command, target.path)
                if route not in {("GET", PREFIX + "/state"), ("GET", PREFIX + "/history"),
                                 ("POST", PREFIX + "/control")}:
                    raise RequestError(404, "Không tìm thấy điểm truy cập.")
                authenticate(self.headers.get("X-Authorization"))
                if route[0] == "POST":
                    if self.headers.get_content_type() != "application/json":
                        raise RequestError(415, "Yêu cầu kiểu dữ liệu JSON.")
                    if self.headers.get("Transfer-Encoding"):
                        raise RequestError(400, "Yêu cầu không hợp lệ.")
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 8192:
                        raise RequestError(413, "Kích thước không hợp lệ.")
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict) or set(body) != {"session", "changes"}:
                        raise RequestError(400, "Yêu cầu điều khiển không hợp lệ.")
                    value = app.apply(body["session"], body["changes"])
                elif target.path.endswith("/history"):
                    query = parse_qs(target.query)
                    value = app.history(query.get("session", [None])[0])
                else:
                    value = app.snapshot()
                self.reply(200, value)
            except RequestError as error:
                self.reply(error.status, {"error": str(error)})
            except (ValueError, TypeError) as error:
                self.reply(400, {"error": str(error)})
            except (OSError, RuntimeError, sqlite3.Error, KeyError):
                self.reply(503, {"error": "Dịch vụ FarmWeather hoặc ThingsBoard chưa sẵn sàng."})

        do_GET = do_POST = handle_request

    return Handler


def run(url, ca_file, db_path, port, public_url, username, password):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    api = Rest(url, ca_file, timeout=10)
    api.login(username, password)
    user = api.request("GET", "/api/auth/user")
    if user["authority"] != "TENANT_ADMIN":
        raise ValueError("A ThingsBoard tenant administrator is required.")
    dashboard, device, token = install(api)
    auth = check_user(url, ca_file, user["tenantId"])
    app = Simulation(db_path, Telemetry(api, device, token, username, password))
    workers = []
    try:
        with ThreadingHTTPServer(("127.0.0.1", port), handler_for(app, auth)) as server:
            server.daemon_threads = False
            workers = [threading.Thread(target=target) for target in (app.tick_loop, app.sync_loop)]
            for worker in workers:
                worker.start()
            print(f"FarmWeather: {public_url.rstrip('/')}/dashboards/{dashboard}", flush=True)
            server.serve_forever()
    finally:
        app.closed.set()
        for worker in workers:
            worker.join()
        app.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--ca-file", required=True)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--public-url", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        run(args.url, args.ca_file, args.db, args.port, args.public_url,
            os.environ["FARM_TB_ADMIN_USER"], os.environ["FARM_TB_ADMIN_PASSWORD"])
    except KeyboardInterrupt:
        pass
