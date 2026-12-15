"""Exercise the actual HTTPS launcher, native ThingsBoard data and Chromium UI."""

import argparse
import json
import re
import time
import uuid
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from start import DEMO_USER, SYSTEM_USER, activate, generate_password
from provision import ApiError, Rest
from service import PREFIX
from thingsboard import TITLE, ident, install

OLD_COPY = re.compile(r"mô phỏng|Simulation Lab", re.IGNORECASE)


def wait_for(read, ready, description, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = read()
        if ready(result):
            return result
        time.sleep(.2)
    raise AssertionError(description)


def rejects(api, method, route, status, body=None):
    try:
        api.request(method, route, body)
    except ApiError as error:
        assert error.status == status, str(error)
    else:
        raise AssertionError(f"{method} {route} should return {status}")


def verify_api(url, ca, password, system_password):
    anonymous = Rest(url, ca, timeout=5)

    def private_route_ready():
        try:
            anonymous.request("GET", PREFIX + "/state")
        except ApiError as error:
            if error.status in (502, 503, 504):
                return False
            if error.status == 401:
                return True
            raise
        except OSError:
            return False
        raise AssertionError("The simulation state route accepted an anonymous request.")

    wait_for(private_route_ready, bool, "The simulator did not become reachable through the HTTPS launcher", timeout=120)
    user = Rest(url, ca)
    user.login(DEMO_USER, password)
    admin = Rest(url, ca)
    admin.login(SYSTEM_USER, system_password)
    rejects(admin, "GET", PREFIX + "/state", 403)
    rejects(admin, "POST", PREFIX + "/control", 403, {"session": "", "changes": {"reset": True}})
    suffix = uuid.uuid4().hex[:8]
    foreign_tenant = admin.request("POST", "/api/tenant", {"title": f"FarmWeather verification {suffix}"})
    try:
        email = f"verification-{suffix}@farmweather.example"
        foreign_user = admin.request("POST", "/api/user", {
            "email": email, "authority": "TENANT_ADMIN", "tenantId": foreign_tenant["id"],
        }, sendActivationMail="false")
        foreign_password = generate_password()
        activate(admin, foreign_user, foreign_password)
        foreign = Rest(url, ca)
        foreign.login(email, foreign_password)
        rejects(foreign, "GET", PREFIX + "/state", 403)
    finally:
        admin.request("DELETE", f"/api/tenant/{ident(foreign_tenant)}")
    dashboard = user.named("/api/tenant/dashboards", TITLE, "title")
    dashboard_id, device, _ = install(user)
    again, same_device, _ = install(user)
    assert dashboard_id == again == ident(dashboard)
    assert ident(device) == ident(same_device)
    assert device["additionalInfo"]["simulated"] is True

    def state():
        return user.request("GET", PREFIX + "/state")

    def control(changes):
        return user.request("POST", PREFIX + "/control", {"session": state()["session"], "changes": changes})

    initial = control({"reset": True})
    session = initial["session"]
    assert initial["state"] == "IDLE" and not initial["pump"] and not initial["lock"]
    control({"speed": 1})
    verified = wait_for(state, lambda s: s["counts"].get("SYNCED", 0) >= 2
                        and not s["awaiting_sample"] and not s["counts"].get("EDGE"),
                        "initial telemetry was not verified")
    before = verified["counts"]["SYNCED"]
    control({"speed": 60, "lora": False, "lte": False, "preset": "combined"})
    both_down = wait_for(state, lambda s: s["counts"].get("STATION", 0) >= 2
                         and len(s["blockers"]) >= 2 and s["fan"] == 100, "station backlog or automation missing")
    assert both_down["counts"].get("SYNCED") == before
    control({"lora": True})
    edge = wait_for(state, lambda s: s["counts"].get("EDGE", 0) >= 2 and not s["counts"].get("STATION"),
                    "LoRaWAN did not flush Station to Edge")
    assert edge["counts"].get("SYNCED") == before
    fresh = control({"reset": True})
    assert fresh["session"] != session and fresh["cloud"]["prior_pending"] >= 2
    rejects(user, "POST", PREFIX + "/control", 409, {"session": session, "changes": {"preset": "wind"}})
    rejects(user, "POST", PREFIX + "/control", 400,
            {"session": fresh["session"], "changes": {"values": {"soil": 101}}})
    old = wait_for(lambda: user.request("GET", PREFIX + "/history", session=session),
                   lambda h: len(h["records"]) >= 3 and all(row["stage"] == "SYNCED" for row in h["records"]),
                   "previous session records did not finish syncing after reset")
    rows = old["records"]
    series = f"/api/plugins/telemetry/DEVICE/{ident(device)}/values/timeseries"
    points = user.request("GET", series, keys="sim_record_id,simulated,pump_percent,fan_percent,wind_speed",
                          startTs=rows[0]["ts"] - 1, endTs=rows[-1]["ts"] + 1, agg="NONE", limit=len(rows) + 3)
    by_key = {key: {point["ts"]: point["value"] for point in data} for key, data in points.items()}
    assert len(points["sim_record_id"]) == len(by_key["sim_record_id"])
    assert sum(value.startswith(session + ":") for value in by_key["sim_record_id"].values()) == len(rows)
    for row in rows:
        ts = row["ts"]
        assert str(by_key["simulated"][ts]).lower() == "true"
        assert int(by_key["pump_percent"][ts]) == row["pump"]
        assert int(by_key["fan_percent"][ts]) == row["fan"]
        assert float(by_key["wind_speed"][ts]) == row["env"]["wind"]
    return dashboard_id, ident(device)


def login(page, url, password):
    page.goto(url + "/login", wait_until="domcontentloaded")
    page.locator("#username-input").fill(DEMO_USER)
    page.locator("#password-input").fill(password)
    with page.expect_response(lambda response: response.url.endswith("/api/auth/login") and response.ok):
        page.locator("form.tb-login-form button[type=submit]").click()
    page.wait_for_url(lambda uri: "/login" not in uri)


def select_page(page, key, title):
    page.locator(f'.fw-nav [data-page="{key}"]').click()
    expect(page.locator(".fw-sim h1")).to_have_text(title, timeout=15000)
    expect(page.locator(f'.fw-nav [data-page="{key}"]')).to_have_attribute("aria-current", "page")
    expect(page.locator(".fw-sim")).not_to_contain_text(OLD_COPY)


def reset(page):
    previous = page.locator("[data-session]").inner_text()
    page.get_by_role("button", name="Phiên mới", exact=True).click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Bắt đầu phiên mới").click()
    expect(page.locator("[data-session]")).not_to_have_text(previous)
    expect(page.locator("[data-message]")).to_have_text("Đã bắt đầu phiên mới.")


def verify_browser(url, dashboard, device, password, evidence, chromium):
    failures = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=chromium, headless=True)
        context = browser.new_context(ignore_https_errors=True, viewport={"width": 1440, "height": 1000})
        monitor = context.new_page()
        monitor.on("pageerror", failures.append)
        login(monitor, url, password)
        path = url + "/dashboards/" + dashboard
        monitor.goto(path, wait_until="domcontentloaded")
        expect(monitor.locator(".fw-sim h1")).to_have_text("Tổng quan trang trại", timeout=30000)
        logo = monitor.locator(".fw-sim").get_by_alt_text("ThingsBoard")
        expect(logo).to_be_visible()
        assert logo.evaluate("img => img.complete && img.naturalWidth > 0")
        expect(monitor.locator(".fw-demo")).to_have_text("Dữ liệu demo")
        expect(monitor.locator("body")).not_to_contain_text(OLD_COPY)

        lab = context.new_page()
        lab.on("pageerror", failures.append)
        lab.goto(path, wait_until="domcontentloaded")
        select_page(lab, "scenarios", "Kịch bản vận hành")
        lab_url = lab.url
        assert "state=" in lab_url
        reset(lab)
        lab.locator("[data-speed]").select_option("60")
        lab.locator('[data-preset="normal"]').click()
        pump = monitor.locator('[data-device="pump"] .fw-number')
        expect(pump).to_have_text("100%", timeout=15000)
        lab.get_by_role("button", name="Chèn một mẫu gió nhiễu").click()
        expect(monitor.get_by_text("Gió: đã loại mẫu không hợp lệ.")).to_be_visible()
        expect(pump).to_have_text("100%")

        lab.get_by_role("spinbutton", name="Nhiệt độ ngoài trời (°C)", exact=True).fill("40.5")
        lab.get_by_role("button", name="Áp dụng thông số").click()
        expect(monitor.locator(".fw-weather strong")).to_have_text("40,5°")
        lab.locator('[data-preset="combined"]').click()
        expect(pump).to_have_text("0%")
        expect(monitor.locator('[data-device="fan"] .fw-number')).to_have_text("100%")
        expect(monitor.locator("[data-safety]")).to_contain_text("Mưa liên tục")
        expect(monitor.locator("[data-safety]")).to_contain_text("Gió mạnh")
        monitor.screenshot(path=str(evidence / "overview.png"))

        select_page(monitor, "devices", "Thiết bị")
        expect(monitor.locator('[data-device="valve"] .fw-number')).to_have_text("0%")
        station_link = monitor.get_by_role("link", name="Mở thiết bị ThingsBoard")
        station_href = f"/entities/devices/all/{device}"
        expect(station_link).to_have_attribute("href", station_href)
        station_link.click()
        monitor.wait_for_url(url + station_href)
        expect(monitor.locator("tb-entity-details-page")).to_be_visible()
        monitor.go_back(wait_until="domcontentloaded")
        expect(monitor.locator(".fw-sim h1")).to_have_text("Thiết bị")
        select_page(monitor, "automation", "Tự động hóa")
        expect(monitor.get_by_text("Quy tắc điều khiển")).to_be_visible()
        select_page(monitor, "alerts", "Cảnh báo & hoạt động")
        monitor.locator("[data-event-filter]").select_option("warnings")
        expect(monitor.locator("[data-events]")).to_contain_text("Gió mạnh")
        select_page(monitor, "history", "Lịch sử thời tiết")
        expect(monitor.locator(".fw-chart")).to_have_count(2)
        expect(monitor.locator(".fw-table tbody")).to_contain_text("Đã xác minh")
        archive = monitor.locator("[data-archive]")
        expect(archive.locator("option")).not_to_have_count(1)
        archive.select_option(index=1)
        expect(monitor.locator(".fw-table tbody")).to_contain_text("Đã xác minh")
        monitor.screenshot(path=str(evidence / "history.png"))

        lab.locator('[data-preset="recover"]').click()
        expect(lab.locator('[data-device="pump"] .fw-number')).not_to_have_text("0%", timeout=22000)
        lab.locator("[data-fault]").select_option("pump")
        expect(lab.locator("[data-safety]")).to_contain_text("Khóa an toàn")
        expect(lab.locator('[data-device="pump"] .fw-number')).to_have_text("0%")
        lab.locator("[data-fault]").select_option("none")
        acknowledgement = lab.get_by_role("button", name="Xác nhận kiểm tra an toàn")
        expect(acknowledgement).to_be_enabled()
        expect(lab.locator('[data-device="pump"] .fw-number')).to_have_text("0%")
        acknowledgement.click()
        expect(lab.locator('[data-device="pump"] .fw-number')).not_to_have_text("0%")
        lab.locator('[data-switch="lora"]').uncheck()
        expect(lab.locator("[data-connection]")).to_have_text("LoRaWAN đang gián đoạn")
        expect(lab.locator('[data-stage="STATION"]')).not_to_have_text("0")
        lab.locator('[data-switch="lora"]').check()
        expect(lab.locator('[data-stage="STATION"]')).to_have_text("0")
        reset(lab)
        lab.screenshot(path=str(evidence / "scenarios.png"))

        context.close()
        mobile = browser.new_context(ignore_https_errors=True, viewport={"width": 390, "height": 844}, is_mobile=True)
        phone = mobile.new_page()
        phone.on("pageerror", failures.append)
        login(phone, url, password)
        phone.goto(lab_url, wait_until="domcontentloaded")
        expect(phone.locator(".fw-sim h1")).to_have_text("Kịch bản vận hành")
        expect(phone.locator(".fw-sim")).not_to_contain_text(OLD_COPY)
        expect(phone.locator(".fw-sim").get_by_alt_text("ThingsBoard")).to_be_visible()
        assert phone.locator(".fw-sim").evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        assert phone.locator(".fw-panels").evaluate("el => getComputedStyle(el).gridTemplateColumns.split(' ').length === 1")
        phone.screenshot(path=str(evidence / "mobile.png"))
        browser.close()
    assert not failures, failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="https://127.0.0.1:8460")
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".farmweather-web-demo")
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--chromium", help="Use an existing Chromium/Chrome binary instead of the Playwright bundle")
    args = parser.parse_args()
    args.evidence.mkdir(parents=True, exist_ok=True)
    credentials = json.loads((args.state_dir / "credentials.json").read_text())
    dashboard, device = verify_api(args.url, args.state_dir / "tls/ca.crt",
                                   credentials["presenter"], credentials["system"])
    print("PASS: native provisioning, authorization, two-hop queue, reset and exact ThingsBoard history", flush=True)
    verify_browser(args.url, dashboard, device, credentials["presenter"], args.evidence, args.chromium)
    print("PASS: authenticated Chromium desktop/mobile, all six states, controls, noise, recovery and reset")
