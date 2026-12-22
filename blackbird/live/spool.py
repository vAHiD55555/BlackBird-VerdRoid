"""اسپول (Spool) — ارتباط بین سه هسته با فایل‌های اتمیک (بدون وابستگی).

جریان:
  alpha  → proposals/<id>.json
  beta   → decisions/<id>.json
  gamma  → verdicts/<id>.json
  alpha  → orders/<id>.json  +  outcomes/<id>.json (برای beta)
  همه   → events.jsonl (برای داشبورد) + hb_<core> (ضربان)
"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional

from .config import LiveConfig
from .instruments import infer_market

KINDS = ("proposals", "decisions", "verdicts", "orders", "outcomes")


class Spool:
    def __init__(self, cfg: LiveConfig) -> None:
        self.cfg = cfg
        # Forex gets its own spool so its halt/events/heartbeats never touch
        # or block the main BlackBird paper engine.
        spool_name = "spool_forex" if infer_market(getattr(cfg, "symbol", "")) == "forex" else "spool"
        self.root = cfg.var_dir / spool_name
        self.root.mkdir(parents=True, exist_ok=True)
        for k in KINDS:
            (self.root / k).mkdir(parents=True, exist_ok=True)
        self.events_path = self.root / "events.jsonl"

    # ---------- نوشتن ----------
    @staticmethod
    def new_id() -> str:
        return f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:6]}"

    def put(self, kind: str, payload: dict) -> str:
        _id = str(payload.get("id") or self.new_id())
        payload = dict(payload, id=_id, ts=time.time())
        path = self.root / kind / f"{_id}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        self.event(kind, payload)
        return _id

    def get(self, kind: str, _id: str) -> Optional[dict]:
        path = self.root / kind / f"{_id}.json"
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None

    def wait(self, kind: str, _id: str, timeout: float) -> Optional[dict]:
        deadline = time.time() + max(0.0, timeout)
        while time.time() < deadline:
            got = self.get(kind, _id)
            if got is not None:
                return got
            time.sleep(min(0.25, self.cfg.poll))
        return self.get(kind, _id)

    # ---------- خواندن ----------
    def pending(self, kind: str, since: Optional[str] = None) -> List[dict]:
        out: List[dict] = []
        d = self.root / kind
        for p in sorted(d.glob("*.json")):
            if since and p.stem <= since:
                continue
            try:
                out.append(json.loads(p.read_text(encoding="utf-8")))
            except (json.JSONDecodeError, OSError):
                continue
        return out

    def cursor_path(self, core: str, kind: str) -> Path:
        return self.root / f"cursor_{core}_{kind}"

    def cursor(self, core: str, kind: str) -> str:
        p = self.cursor_path(core, kind)
        return p.read_text(encoding="utf-8").strip() if p.exists() else ""

    def set_cursor(self, core: str, kind: str, _id: str) -> None:
        self.cursor_path(core, kind).write_text(str(_id), encoding="utf-8")

    # ---------- رویداد/ضربان/توقف ----------
    def event(self, kind: str, payload: dict) -> None:
        try:
            with self.events_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"kind": kind, "ts": time.time(),
                                     "data": payload}, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def heartbeat(self, core: str) -> None:
        (self.root / f"hb_{core}").write_text(str(time.time()), encoding="utf-8")

    def beat(self, core: str) -> float:
        p = self.root / f"hb_{core}"
        if not p.exists():
            return 0.0
        try:
            return float(p.read_text(encoding="utf-8").strip())
        except ValueError:
            return 0.0

    def set_halt(self, reason: str) -> None:
        (self.root / "HALT").write_text(str(reason), encoding="utf-8")
        self.event("halt", {"reason": reason})

    def clear_halt(self) -> None:
        p = self.root / "HALT"
        if p.exists():
            p.unlink()

    def halt_reason(self) -> str:
        p = self.root / "HALT"
        return p.read_text(encoding="utf-8").strip() if p.exists() else ""

    # ---------- وضعیت برای داشبورد ----------
    def counts(self) -> Dict[str, int]:
        return {k: len(list((self.root / k).glob("*.json"))) for k in KINDS}

    def recent_events(self, n: int = 40) -> List[dict]:
        if not self.events_path.exists():
            return []
        lines = self.events_path.read_text(encoding="utf-8").splitlines()
        return [json.loads(x) for x in lines[-n:] if x.strip()]