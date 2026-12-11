"""AngryBird + BlackBird — هر دو با هم.
داشبورد بلک‌برد روی پورت خودش، انگری‌برد روی ۲۰۰۹۰.
اگر یکی بمیرد، کل کانتینر می‌ایستد و پنل دوباره بالا می‌آوردش — یعنی هر دو زنده می‌مانند.
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))

JOBS = (
    ("run_dashboard.py", {}),
    ("angrybird_main.py", {"ANGRYBIRD_PORT": "20090"}),
)

procs = []
for script, extra in JOBS:
    path = os.path.join(ROOT, script)
    if not os.path.exists(path):
        print(f"[boot] missing {script}", flush=True)
        continue
    env = dict(os.environ, **extra)
    print(f"[boot] starting {script}", flush=True)
    procs.append(subprocess.Popen([sys.executable, path], cwd=ROOT, env=env))

if not procs:
    sys.exit(1)

# هر کدام که اول تمام شود، کل فرآیند را می‌بندد تا پنل ری‌استارت کند
codes = [p.wait() for p in procs]
sys.exit(max(codes))
