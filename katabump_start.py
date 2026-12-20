"""KataBump entry point with fail-closed deployment preflight."""
from __future__ import annotations
import os, re, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent

def load_env():
    path = ROOT / ".env"
    if not path.is_file():
        raise SystemExit("[preflight] .env is missing; create it from .env.katabump.example")
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line: continue
        if line.startswith("export "): line = line[7:].strip()
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ: os.environ[key] = value

def main():
    load_env()
    for name in ("GATE_SECRET", "INGEST_SECRET", "BLACKBIRD_SECRET"):
        value = os.environ.get(name, "")
        if len(value) < 32 or value.startswith(("REPLACE_", "your_", "<")):
            raise SystemExit(f"[preflight] {name} must be a unique random secret of at least 32 characters")
    if os.environ.get("GATE_DISABLE_BUILTINS", "").strip() != "1":
        raise SystemExit("[preflight] GATE_DISABLE_BUILTINS=1 is required; built-in public passphrases must be disabled")
    phrase = os.environ.get("GATE_PHRASES", "").strip()
    if len(phrase) < 24 or phrase.startswith(("REPLACE_", "your_", "<")):
        raise SystemExit("[preflight] GATE_PHRASES must be a private passphrase of at least 24 characters")
    if os.environ.get("BLACKBIRD_AI_ROUTER_DISABLE", "").strip() != "1":
        raise SystemExit("[preflight] external AI router must remain disabled on this staging host")
    secrets = [os.environ[name] for name in ("GATE_SECRET", "INGEST_SECRET", "BLACKBIRD_SECRET")]
    if len(set(secrets)) != len(secrets):
        raise SystemExit("[preflight] GATE_SECRET, INGEST_SECRET and BLACKBIRD_SECRET must all be different")
    if os.environ.get("BLACKBIRD_MODE", "paper").strip().lower() != "paper":
        raise SystemExit("[preflight] only BLACKBIRD_MODE=paper is permitted")
    if os.environ.get("BLACKBIRD_BROKER", "paper").strip().lower() not in ("paper", "auto"):
        raise SystemExit("[preflight] only a Paper broker is permitted")
    if os.environ.get("BLACKBIRD_API_KEY") or os.environ.get("BLACKBIRD_API_SECRET"):
        raise SystemExit("[preflight] exchange credentials are forbidden in this Paper-only package")
    required = ("run_dashboard.py", "run_dashboard_orig.py", "bb_engine.py",
                "angrybird_main.py", "angrybird_gate.py", "blackbird/server.py")
    missing = [name for name in required if not (ROOT / name).is_file()]
    if missing: raise SystemExit("[preflight] package is incomplete: " + ", ".join(missing))
    if not (os.environ.get("CLOUDFLARE_TUNNEL_TOKEN") or os.environ.get("CLOUDFLARED_TOKEN")):
        print("[preflight] no Tunnel token; confirm direct public-port reachability in KataBump", flush=True)
    print("[preflight] PASS — Paper-only, secrets present, package structure valid", flush=True)
    os.chdir(ROOT)
    os.execv(sys.executable, [sys.executable, str(ROOT / "run_dashboard.py")])

if __name__ == "__main__": main()
