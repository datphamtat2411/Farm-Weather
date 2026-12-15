"""Install the FarmWeather widget and virtual station using native REST APIs."""

import json
import time
import urllib.parse
import uuid
from pathlib import Path

from provision import ApiError, Rest, ensure_attributes, ensure_profile

TITLE = "FarmWeather | Vận hành"
LEGACY_TITLE = "FarmWeather | Mô phỏng"
FQN = "farm_weather_simulation_v1"
DEVICE = "FARM_WEB_SIM_STATION"
STATION_LABEL = "Trạm thời tiết · Khu 01"
PROFILE = "FarmWeather Virtual Station"
MARKER = "farm-weather-web-simulation"
OWNER = {"simulationOwner": MARKER, "simulated": True}
PAGES = {
    "default": "Tổng quan", "devices": "Thiết bị", "automation": "Tự động hóa",
    "history": "Lịch sử", "alerts": "Cảnh báo", "scenarios": "Kịch bản vận hành",
}
WIDGET = Path(__file__).with_name("widget")


def ident(entity):
    return entity["id"]["id"]


def install(api):
    profile = ensure_profile(api, PROFILE)
    device = api.named("/api/tenant/devices", DEVICE)
    if not device:
        device = api.request("POST", "/api/device", {
            "name": DEVICE, "label": STATION_LABEL,
            "deviceProfileId": profile["id"], "additionalInfo": OWNER,
        })
    if (device.get("deviceProfileId") != profile["id"]
            or (device.get("additionalInfo") or {}).get("simulationOwner") != MARKER):
        raise ValueError("The virtual station name is already used by another device.")
    if device.get("label") == "FarmWeather · Trạm thời tiết ảo":
        device = api.request("POST", "/api/device", {**device, "label": STATION_LABEL})
    ensure_attributes(api, device, "SERVER_SCOPE", {"simulated": True, "source": MARKER})
    credentials = api.request("GET", f"/api/device/{ident(device)}/credentials")
    if credentials["credentialsType"] != "ACCESS_TOKEN" or not credentials["credentialsId"]:
        raise ValueError("The virtual station requires its own ThingsBoard access token.")

    widget_config = {
        "datasources": [], "showTitle": False, "padding": "0px", "dropShadow": False,
        "backgroundColor": "#f3f7f4",
    }
    widget = {
        "fqn": FQN, "name": "FarmWeather operations dashboard",
        "description": "FarmWeather monitoring, device status and operating scenarios",
        "descriptor": {
            "type": "static", "sizeX": 24, "sizeY": 24, "resources": [],
            "templateHtml": (WIDGET / "workspace.html").read_text(encoding="utf-8"),
            "templateCss": (WIDGET / "workspace.css").read_text(encoding="utf-8"),
            "controllerScript": (WIDGET / "workspace.js").read_text(encoding="utf-8"),
            "settingsSchema": "{}", "dataKeySettingsSchema": "{}",
            "defaultConfig": json.dumps(widget_config),
        },
    }
    full_fqn = f"tenant.{FQN}"
    try:
        existing = api.request("GET", "/api/widgetType", fqn=full_fqn)
        widget["id"] = existing["id"]
    except ApiError as error:
        if error.status != 404:
            raise
    if api.request("POST", "/api/widgetType", widget)["fqn"] != FQN:
        raise ValueError("Unexpected FarmWeather widget FQN.")

    grid = {
        "columns": 24, "margin": 0, "outerMargin": False, "autoFillHeight": True,
        "mobileAutoFillHeight": True, "mobileRowHeight": 70, "layoutType": "default",
        "backgroundColor": widget_config["backgroundColor"],
    }
    tiles, states = {}, {}
    for page, title in PAGES.items():
        key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{FQN}/{page}"))
        tiles[key] = {
            "id": key, "typeFullFqn": full_fqn, "type": "static", "sizeX": 24, "sizeY": 24,
            "config": {**widget_config, "settings": {"page": page}},
        }
        states[page] = {
            "name": title, "root": page == "default",
            "layouts": {"main": {"gridSettings": grid, "widgets": {
                key: {"sizeX": 24, "sizeY": 24, "row": 0, "col": 0, "mobileOrder": 1},
            }}},
        }
    config = {
        "widgets": tiles, "states": states, "entityAliases": {}, "filters": {},
        "settings": {"showTitle": True, "showDashboardsSelect": False, "stateControllerId": "default",
                     "showDashboardTimewindow": False, "showDashboardExport": False},
    }
    previous = api.named("/api/tenant/dashboards", TITLE, "title")
    if not previous:
        previous = api.named("/api/tenant/dashboards", LEGACY_TITLE, "title")
    existing_dashboard = {}
    if previous:
        existing_dashboard = api.request("GET", f"/api/dashboard/{ident(previous)}")
        installed = existing_dashboard["configuration"].get("widgets", {})
        if not installed or any(item["typeFullFqn"] != full_fqn for item in installed.values()):
            raise ValueError("Refusing to replace a dashboard that is not managed by FarmWeather Simulation.")
    dashboard = api.request("POST", "/api/dashboard", {
        **existing_dashboard, "title": TITLE, "mobileHide": False, "configuration": config,
    })
    return ident(dashboard), device, credentials["credentialsId"]


class Telemetry:
    def __init__(self, api, device, token, username, password):
        self.api = api
        self.device = device
        self.username, self.password = username, password
        self.transport = Rest(api.url, api.ca_file, timeout=api.timeout)
        # Do not pass this path to log messages or return it to the browser.
        self.ingress = "/api/v1/" + urllib.parse.quote(token, safe="") + "/telemetry"
        self.series = f"/api/plugins/telemetry/DEVICE/{ident(device)}/values/timeseries"

    def publish(self, batch):
        def read():
            query = dict(keys="sim_record_id", startTs=batch[0]["ts"] - 1, endTs=batch[-1]["ts"] + 1,
                         agg="NONE", limit=len(batch) + 2, orderBy="ASC")
            try:
                result = self.api.request("GET", self.series, **query)
            except ApiError as error:
                if error.status != 401:
                    raise
                self.api.login(self.username, self.password)
                result = self.api.request("GET", self.series, **query)
            return {int(point["ts"]): str(point["value"]) for point in result.get("sim_record_id", [])}

        # After an ambiguous transport response or restart, check durable state
        # before sending again. Normal rule-engine processing is asynchronous.
        expected = {row["ts"]: row["values"]["sim_record_id"] for row in batch}
        stored = read()
        if any(ts in stored and stored[ts] != value for ts, value in expected.items()):
            raise RuntimeError("Conflicting ThingsBoard record identity.")
        missing = [row for row in batch if row["ts"] not in stored]
        if not missing:
            return list(expected)
        try:
            self.transport.request("POST", self.ingress, missing)
        except ApiError as error:
            raise RuntimeError(f"ThingsBoard từ chối telemetry (HTTP {error.status}).") from None
        for delay in (0.15, 0.30, 0.60):
            time.sleep(delay)
            stored = read()
            if all(stored.get(ts) == value for ts, value in expected.items()):
                return list(expected)
        return [ts for ts, value in expected.items() if stored.get(ts) == value]


def telemetry_values(session, sequence, state):
    names = {
        "wind": "wind_speed", "direction": "wind_direction", "soil": "soil_moisture",
        "indoor": "greenhouse_temperature", "indoor_humidity": "greenhouse_humidity",
        "tank": "tank_level",
    }
    # Inputs include the injected simulator values. The validity flags are
    # separately stored at the same timestamp so they can never be mistaken for measurements.
    values = {names.get(key, key): value for key, value in state["env"].items()}
    return {
        **values, "simulated": True, "sim_session": session, "sim_record_id": f"{session}:{sequence}",
        "simulation_seconds": state["t"], "rainfall_10m": state["rain10"],
        "pump_percent": state["pump"], "valve_percent": state["valve"], "fan_percent": state["fan"],
        "flow_l_min": state["flow"], "water_l": state["water"], "irrigation_state": state["state"],
        "irrigation_reason": state["reason"], "ventilation_reason": state["fan_reason"],
        "wind_alarm": state["wind_alarm"], "rain_alarm": state["rain_alarm"] or state["sustained_rain"],
        "irrigation_locked": bool(state["lock"]), "ventilation_locked": state["fan_lock"],
        **{f"{key}_valid": valid for key, valid in state["valid"].items()},
    }
