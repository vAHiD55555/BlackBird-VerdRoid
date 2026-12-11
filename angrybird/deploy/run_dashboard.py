"""راه‌انداز سرور: دروازهٔ بافی جلو، داشبورد بلک‌برد پشت.

- داشبورد بلک‌برد روی 127.0.0.1:20091 (فقط داخلی)
- AngryBird روی 20089 (پورت عمومی) و همه‌چیز را با دروازهٔ «باز شو بافی» رد می‌کند

اگر انگری‌برد بمیرد، داشبورد زنده می‌ماند و برعکس.
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
PUBLIC_PORT = os.environ.get("PORT", "20089")
INTERNAL_PORT = "20091"


def spawn(script: str, env_extra: dict):
    path = os.path.join(ROOT, script)
    if not os.path.exists(path):
        print(f"[boot] missing {script}", flush=True)
        return None
    env = dict(os.environ)
    env.pop("PORT", None)
    env.update(env_extra)
    print(f"[boot] starting {script} -> {env_extra}", flush=True)
    return subprocess.Popen([sys.executable, path], cwd=ROOT, env=env)


dashboard = spawn("run_dashboard_orig.py", {"PORT": INTERNAL_PORT})
gate = spawn("angrybird_main.py", {
    "ANGRYBIRD_PORT": PUBLIC_PORT,
    "PROXY_TO": f"http://127.0.0.1:{INTERNAL_PORT}",
})

if not dashboard and not gate:
    sys.exit(1)

# اگر دروازه مرد، داشبورد نباید بمیرد
while True:
    if dashboard is not None:
        code = dashboard.poll()
        if code is not None:
            print(f"[boot] dashboard exited {code}", flush=True)
            break
    if gate is not None and gate.poll() is not None:
        print("[boot] gate exited; restarting it", flush=True)
        gate = spawn("angrybird_main.py", {
            "ANGRYBIRD_PORT": PUBLIC_PORT,
            "PROXY_TO": f"http://127.0.0.1:{INTERNAL_PORT}",
        })
    import time
    time.sleep(3)
sys.exit(1)
