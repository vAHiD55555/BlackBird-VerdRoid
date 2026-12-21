"""سرپرست سه هسته — اجرا، پایش ضربان، ری‌استارت، حالت امن.

هر هسته در یک فرآیند جداگانه اجرا می‌شود (جداسازی واقعی، نه تئوری).
اگر هسته‌ای بمیرد، سرپرست آن را برمی‌گرداند؛ اگر تکرار شود،
سیستم وارد «حالت امن» می‌شود: بدون ورودی جدید، فقط مدیریت پوزیشن.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

from ..live.config import LiveConfig
from ..live.spool import Spool
from ..live.state import Store
from .core_alpha import CoreAlpha
from .core_beta import CoreBeta
from .core_gamma import CoreGamma

CORE_MODULES = {
    "alpha": "blackbird.cores.core_alpha",
    "beta": "blackbird.cores.core_beta",
    "gamma": "blackbird.cores.core_gamma",
    "research": "blackbird.live.researcher",
}
STALE_SEC = 20.0
MAX_RESTARTS = 3


def run_once(cfg: Optional[LiveConfig] = None) -> dict:
    """یک چرخهٔ کامل در یک فرآیند (برای تست/داشبورد)."""
    cfg = cfg or LiveConfig.from_env()
    cfg.ensure_dirs()
    alpha, beta, gamma = CoreAlpha(cfg), CoreBeta(cfg), CoreGamma(cfg)
    beta.step()
    gamma.step()
    prep = alpha.prepare()
    if not prep:
        return {"executed": False, "reason": "no_proposal",
                "rejection_stage": getattr(alpha, "_last_rejection", ""),
                "state": Store(cfg).snapshot()}
    beta.step()
    gamma.step()
    result = alpha.execute(prep["id"])
    return {"executed": result is not None, "order": result,
            "state": Store(cfg).snapshot()}


def run_simulation(cfg: LiveConfig, steps: int) -> dict:
    """شبیه‌سازی سریالی با یک فید واحد (نمایش سودآوری/امید ریاضی)."""
    alpha, beta, gamma = CoreAlpha(cfg), CoreBeta(cfg), CoreGamma(cfg)
    executed = 0
    for _ in range(max(1, steps)):
        beta.step()
        gamma.step()
        prep = alpha.prepare()
        if not prep:
            continue
        beta.step()
        gamma.step()
        if alpha.execute(prep["id"]):
            executed += 1
    return {"steps": steps, "executed": executed,
            "state": Store(cfg).snapshot()}


class Supervisor:
    def __init__(self, cfg: Optional[LiveConfig] = None) -> None:
        self.cfg = cfg or LiveConfig.from_env()
        self.cfg.ensure_dirs()
        self.spool = Spool(self.cfg)
        self.procs: Dict[str, subprocess.Popen] = {}
        self.restarts: Dict[str, int] = {k: 0 for k in CORE_MODULES}
        self.logs: Dict[str, Path] = {
            k: self.cfg.var_dir / "logs" / f"{k}.log" for k in CORE_MODULES}
        self.safe_mode = False
        self._stop = False

    # ---------- چرخهٔ عمر ----------
    def _spawn(self, core: str) -> None:
        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"
        log = self.logs[core].open("a", encoding="utf-8")
        log.write(f"\n=== {core} start {time.strftime('%H:%M:%S')} ===\n")
        log.flush()
        self.procs[core] = subprocess.Popen(
            [sys.executable, "-m", CORE_MODULES[core]],
            stdout=log, stderr=subprocess.STDOUT, env=env,
            cwd=str(Path(__file__).resolve().parent.parent.parent))

    def start(self) -> None:
        self.spool.clear_halt()
        for core in CORE_MODULES:
            self._spawn(core)
        print(f"BlackBird live cores: {', '.join(CORE_MODULES)} "
              f"[{self.cfg.mode} {self.cfg.symbol}]")

    def _alive(self, core: str) -> bool:
        p = self.procs.get(core)
        return p is not None and p.poll() is None

    def _kill(self, core: str) -> None:
        p = self.procs.get(core)
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()

    def stop(self) -> None:
        self._stop = True
        for core in list(self.procs):
            self._kill(core)
        print("BlackBird: cores stopped.")

    # ---------- پایش ----------
    def monitor(self) -> List[str]:
        notes: List[str] = []
        for core in CORE_MODULES:
            beat = self.spool.beat(core)
            stale = (time.time() - beat) if beat else 999.0
            if not self._alive(core) or stale > STALE_SEC:
                self._kill(core)
                self.restarts[core] += 1
                if self.restarts[core] > MAX_RESTARTS:
                    reason = f"core {core} unstable (restarts={self.restarts[core]})"
                    self.spool.set_halt(reason)
                    self.safe_mode = True
                    notes.append(reason)
                    continue
                self._spawn(core)
                notes.append(f"restart {core} (#{self.restarts[core]})")
        return notes

    def run_forever(self) -> None:
        self.start()

        def _sig(*_a):
            self.stop()
            sys.exit(0)

        signal.signal(signal.SIGINT, _sig)
        signal.signal(signal.SIGTERM, _sig)
        try:
            while not self._stop:
                for note in self.monitor():
                    print(f"  · {note}")
                time.sleep(max(1.0, self.cfg.poll))
        finally:
            self.stop()

    # ---------- وضعیت ----------
    def status(self) -> dict:
        beats = {c: self.spool.beat(c) for c in CORE_MODULES}
        now = time.time()
        return {
            "mode": self.cfg.mode,
            "symbol": self.cfg.symbol,
            "safe_mode": self.safe_mode,
            "halt": self.spool.halt_reason(),
            "cores": {c: {"alive": self._alive(c),
                          "age": round(now - b, 1) if b else None}
                      for c, b in beats.items()},
            "spool": self.spool.counts(),
        }