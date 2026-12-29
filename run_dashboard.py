"""BlackBird dashboard entry point — UI/state-read only.

The dashboard reads state/status files and serves the UI. It makes zero
outbound market or news calls. Price/news fetching live in separate processes:
  scripts/run_feed_prices.py
  scripts/run_feed_news.py

Legacy supervisor helpers remain below for old deployments that opt into
BLACKBIRD_LEGACY_SUPERVISOR=1, but the default path is the dashboard server
only. Engine processes are meant to run on BotKeep/server 1, not here.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))


def _load_dotenv():
    """Load .env (KEY=VALUE) into os.environ without overriding existing vars."""
    try:
        with open(os.path.join(ROOT, ".env"), "r", encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv()
# BotKeep assigns the public port in PORT/BLACKBIRD_PORT. Ignore the old local
# default 20089 when the managed value is missing or stale.
PUBLIC_PORT = (os.environ.get("PORT") or "").strip()
if PUBLIC_PORT in ("", "20089"):
    PUBLIC_PORT = (os.environ.get("BLACKBIRD_PORT") or "").strip() or "62001"
os.environ["PORT"] = PUBLIC_PORT
INTERNAL_PORT = "20091"
INTERNAL_URL = "http://127.0.0.1:" + INTERNAL_PORT
TOKEN_FILE = os.path.join(ROOT, ".cloudflared_token")


def spawn(script, env_extra):
    path = os.path.join(ROOT, script)
    if not os.path.exists(path):
        print("[boot] missing " + script, flush=True)
        return None
    env = dict(os.environ)
    env.pop("PORT", None)
    env.update(env_extra)
    print("[boot] starting " + script + " -> " + str(env_extra), flush=True)
    return subprocess.Popen([sys.executable, path], cwd=ROOT, env=env)


def start_gate():
    return spawn("angrybird_main.py", {"ANGRYBIRD_PORT": PUBLIC_PORT, "PROXY_TO": INTERNAL_URL})


def start_engine():
    return spawn("bb_engine.py", {"INGEST_URL": "http://127.0.0.1:" + PUBLIC_PORT + "/ingest", "PROXY_TO": INTERNAL_URL})


def start_forex_engine():
    # Separate paper-only Forex loop; its cfg keeps it apart from crypto files.
    return spawn("bb_forex_engine.py", {})


def tunnel_token():
    tok = (os.environ.get("CLOUDFLARE_TUNNEL_TOKEN") or os.environ.get("CLOUDFLARED_TOKEN") or "").strip()
    if tok:
        return tok
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def ensure_cloudflared():
    path = os.path.join(ROOT, "cloudflared")
    if os.path.exists(path):
        return path
    url = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"
    part = path + ".part"
    print("[boot] downloading cloudflared", flush=True)
    urllib.request.urlretrieve(url, part)
    os.replace(part, path)
    os.chmod(path, 0o755)
    print("[boot] cloudflared ready", flush=True)
    return path


def start_tunnel():
    tok = tunnel_token()
    if not tok:
        print("[boot] no cloudflared token; tunnel off", flush=True)
        return None
    try:
        exe = ensure_cloudflared()
    except Exception as exc:
        print("[boot] cloudflared download failed: " + str(exc), flush=True)
        return None
    print("[boot] starting cloudflared tunnel", flush=True)
    return subprocess.Popen([exe, "tunnel", "--no-autoupdate", "run", "--token", tok], cwd=ROOT)


def run_dashboard_server() -> None:
    """Default entry point: serve UI/state only. No market/news fetches."""
    from blackbird.server import serve
    serve()


def _legacy_supervisor() -> None:
    """Old all-in-one launcher, only when explicitly requested."""
    dashboard = spawn("run_dashboard_orig.py", {"PORT": INTERNAL_PORT})
    gate = start_gate()
    engine = start_engine()
    forex_engine = start_forex_engine()
    tunnel = start_tunnel()
    if not dashboard and not gate:
        sys.exit(1)
    while True:
        if dashboard is not None and dashboard.poll() is not None:
            print("[boot] dashboard exited " + str(dashboard.poll()), flush=True)
            break
        if gate is not None and gate.poll() is not None:
            gate = start_gate()
        if engine is not None and engine.poll() is not None:
            engine = start_engine()
        if forex_engine is not None and forex_engine.poll() is not None:
            forex_engine = start_forex_engine()
        if tunnel is not None and tunnel.poll() is not None:
            time.sleep(5)
            tunnel = start_tunnel()
        time.sleep(3)
    sys.exit(1)


if __name__ == "__main__":
    if os.environ.get("BLACKBIRD_LEGACY_SUPERVISOR") == "1":
        _legacy_supervisor()
    else:
        run_dashboard_server()
