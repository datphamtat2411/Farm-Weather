#!/usr/bin/env python3
"""Start the local ThingsBoard demonstration (Docker Compose, nginx and OpenSSL)."""

import argparse
import fcntl
import hashlib
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

CLOUD = Path(__file__).resolve().parents[1] / "cloud"
sys.path.insert(0, str(CLOUD))
from provision import ApiError, Rest
from security import activate
from service import run

TENANT = "FarmWeather Web Demo"
SYSTEM_USER = "system@farmweather.example"
DEMO_USER = "presenter@farmweather.example"


def generate_password():
    return "Fw9!" + secrets.token_urlsafe(24)


def local_credentials(path):
    if not path.exists():
        data = {
            "database": secrets.token_hex(24), "system": generate_password(),
            "presenter": generate_password(),
        }
        with path.open("x", encoding="utf-8") as stream:
            json.dump(data, stream)
    return json.loads(path.read_text(encoding="utf-8"))


def prepare_tls(directory):
    ca, cert, key = (directory / name for name in ("ca.crt", "server.crt", "server.key"))
    if all(path.is_file() for path in (ca, cert, key)):
        return
    # The parent directory is private. The non-root ThingsBoard process needs
    # to read just these mounted loopback certificates inside its container.
    directory.mkdir(mode=0o755, exist_ok=True)
    directory.chmod(0o755)
    ca_key, request = directory / "ca.key", directory / "server.csr"
    extensions = directory / "extensions"
    extensions.write_text("subjectAltName=DNS:localhost,IP:127.0.0.1\n"
                          "extendedKeyUsage=serverAuth\n"
                          "keyUsage=digitalSignature,keyEncipherment\n", encoding="ascii")
    commands = [
        ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650", "-subj", "/CN=FarmWeather Local CA",
         "-addext", "basicConstraints=critical,CA:TRUE", "-keyout", ca_key, "-out", ca],
        ["req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=localhost",
         "-keyout", key, "-out", request],
        ["x509", "-req", "-in", request, "-CA", ca, "-CAkey", ca_key, "-set_serial", str(secrets.randbits(128)),
         "-days", "3650", "-extfile", extensions, "-out", cert],
    ]
    try:
        for command in commands:
            subprocess.run(["openssl", *command], check=True, capture_output=True)
    finally:
        for path in (ca_key, request, extensions):
            path.unlink(missing_ok=True)
    for path in (ca, cert, key):
        path.chmod(0o644)


def setup_tenant(url, ca, credentials):
    system = Rest(url, ca, timeout=5)
    deadline = time.monotonic() + 180
    while True:
        try:
            state = system.request("GET", "/api/noauth/setup/state")["status"]
            break
        except OSError:
            if time.monotonic() >= deadline:
                raise RuntimeError("ThingsBoard did not start. Check the local Compose logs.") from None
            time.sleep(2)
    system.timeout = 30
    if state == "ACCOUNT_REQUIRED":
        system.request("POST", "/api/noauth/setup/complete", {
            "email": SYSTEM_USER, "password": credentials["system"], "loadDemo": False,
        })
        state = system.request("GET", "/api/noauth/setup/state")["status"]
    system.login(SYSTEM_USER, credentials["system"])
    if state == "NON_PRODUCTION_CONFIRMATION_REQUIRED":
        system.request("POST", "/api/admin/nonProduction/confirm")
        state = system.request("GET", "/api/noauth/setup/state")["status"]
    if state != "READY":
        raise RuntimeError(f"ThingsBoard setup is incomplete: {state}")
    tenant = system.named("/api/tenants", TENANT, "title")
    if not tenant:
        tenant = system.request("POST", "/api/tenant", {"title": TENANT})
    presenter = system.named(f"/api/tenant/{tenant['id']['id']}/users", DEMO_USER, "email")
    if not presenter:
        presenter = system.request("POST", "/api/user", {
            "email": DEMO_USER, "authority": "TENANT_ADMIN", "tenantId": tenant["id"],
            "firstName": "FarmWeather", "lastName": "Presenter",
        }, sendActivationMail="false")
    # Retry a previously interrupted user creation/activation, without rotating credentials.
    try:
        Rest(url, ca).login(DEMO_USER, credentials["presenter"])
    except ApiError as error:
        if error.status != 401:
            raise
        activate(system, presenter, credentials["presenter"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "stop", "credentials"), nargs="?", default="start")
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".farmweather-web-demo")
    parser.add_argument("--port", type=int, default=8460, help="HTTPS port; the following three ports are reserved")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65532:
        parser.error("Choose a base port from 1024 to 65532.")
    state = args.state_dir.expanduser().resolve()
    os.umask(0o077)
    if args.action == "credentials":
        if not (state / "credentials.json").exists():
            parser.error("Start the demo once before requesting credentials.")
        print(f"Email: {DEMO_USER}\nPassword: {local_credentials(state / 'credentials.json')['presenter']}")
        return
    required = ("docker", "nginx", "openssl") if args.action == "start" else ("docker",)
    for tool in required:
        if not shutil.which(tool):
            parser.error(f"{tool} is required.")
    state.mkdir(parents=True, exist_ok=True)
    if state.stat().st_mode & 0o077:
        parser.error("The demo state directory must be private (chmod 700).")
    with (state / "launcher.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("This demo is already running. Stop its launcher with Ctrl+C.")
        launch(args, state)


def launch(args, state):
    public_port, tb_port, api_port, mqtt_port = range(args.port, args.port + 4)
    credentials = local_credentials(state / "credentials.json")
    tls = state / "tls"
    ca = str(tls / "ca.crt")
    stack = "farmweather-web-" + hashlib.sha256(os.fsencode(state)).hexdigest()[:12]
    compose = ["docker", "compose", "--project-name", stack, "-f", str(CLOUD / "compose.yml")]
    env = {**os.environ, "FARM_DB_PASSWORD": credentials["database"], "FARM_TLS_DIR": str(tls),
           "FARM_HTTPS_PORT": str(tb_port), "FARM_MQTTS_PORT": str(mqtt_port)}
    if args.action == "stop":
        subprocess.run(compose + ["stop"], env=env, check=True)
        return
    for port in (public_port, api_port):
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                listener.bind(("127.0.0.1", port))
            except OSError as error:
                raise RuntimeError(f"Loopback port {port} is unavailable. Choose another --port.") from error
    prepare_tls(tls)
    installed = state / "schema-installed"
    if not installed.exists():
        subprocess.run(compose + ["run", "--rm", "-e", "INSTALL_TB=true", "thingsboard"], env=env, check=True)
        installed.touch()
    subprocess.run(compose + ["up", "-d"], env=env, check=True)

    tb_url = f"https://127.0.0.1:{tb_port}"
    public_url = f"https://127.0.0.1:{public_port}"
    print("Waiting for the isolated ThingsBoard instance…", flush=True)
    setup_tenant(tb_url, ca, credentials)
    config = Path(__file__).with_name("nginx.conf").read_text(encoding="utf-8")
    for key, port in (("PUBLIC_PORT", public_port), ("TB_PORT", tb_port), ("API_PORT", api_port)):
        config = config.replace(f"@{key}@", str(port))
    (state / "nginx.conf").write_text(config, encoding="utf-8")
    nginx = ["nginx", "-p", str(state) + "/", "-c", "nginx.conf"]
    subprocess.run(nginx + ["-t"], check=True)
    proxy = subprocess.Popen(nginx + ["-g", "daemon off;"], start_new_session=True)
    try:
        print(f"ThingsBoard login: {DEMO_USER} (use the credentials command for the generated password)", flush=True)
        print(f"Loopback CA: {ca}", flush=True)
        run(tb_url, ca, state / "simulation.sqlite", api_port, public_url, DEMO_USER, credentials["presenter"])
    finally:
        proxy.terminate()
        proxy.wait()


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_args: signal.raise_signal(signal.SIGINT))
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError, subprocess.CalledProcessError, ValueError) as error:
        sys.exit(f"FarmWeather could not start: {error}")
