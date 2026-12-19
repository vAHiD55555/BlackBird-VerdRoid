"""هستهٔ گاما — ایمنی: Dolphin (مجزا و مستقل)، Witness، ممیزها، KillSwitch.

این هسته در فرآیند جداگانه زندگی می‌کند و تنها مرجع «وتو» است.
اگر گاما زنده نباشد، آلفا هیچ سفارشی ثبت نمی‌کند (fail-closed).
"""

from __future__ import annotations

import time
from typing import Optional

from ..immune.auditors import Auditor, Lawyer
from ..immune.dolphin import Dolphin
from ..immune.witness import Witness
from ..live.config import LiveConfig
from ..live.feeds import AutoFeed
from ..live.journal import DiskJournal
from ..live.spool import Spool
from ..live.state import Store
from ..monitor import LOAD_MONITOR
from ..models import Order, Proposal, Side

CORE = "gamma"


def _proposal(d: dict) -> Proposal:
    return Proposal(scout=str(d.get("scout", "rulebook")),
                    side=Side(str(d.get("side", "BUY"))),
                    symbol=str(d.get("symbol", "")),
                    entry=float(d.get("entry", 0.0)),
                    stop=float(d.get("stop", 0.0)),
                    target=float(d.get("target", 0.0)),
                    rationale=str(d.get("rationale", "")),
                    confidence=float(d.get("confidence", 0.5)))


class CoreGamma:
    name = CORE

    def __init__(self, cfg: Optional[LiveConfig] = None) -> None:
        self.cfg = cfg or LiveConfig.from_env()
        self.cfg.ensure_dirs()
        self.spool = Spool(self.cfg)
        self.journal = DiskJournal(self.cfg, CORE)
        self.store = Store(self.cfg)
        self.feed = AutoFeed(self.cfg.feed, getattr(self.cfg, "frankfurter_base_url", "https://api.frankfurter.dev/v1"))
        self.dolphin = Dolphin()          # ← وتوی مستقل، بدون رأی شورا
        self.witness = Witness()
        self.auditor = Auditor()
        self.lawyer = Lawyer()

    # ---------- وتو ----------
    def review(self, payload: dict) -> dict:
        prop = _proposal(payload)
        checks: dict = {}

        ok, why = self.dolphin.review(prop)
        checks["dolphin"] = {"ok": ok, "detail": why}

        try:
            a, b, src = self.feed.dual(prop.symbol, prop.entry)
            wr = self.witness.verify(a, b)
            checks["witness"] = {"ok": wr.ok, "detail": f"{src}: {wr.detail}"}
        except Exception as exc:
            checks["witness"] = {
                "ok": False,
                "detail": f"independent witness unavailable; veto ({exc})",
            }

        probe = Order(symbol=prop.symbol, side=prop.side, quantity=0.0,
                      price=prop.entry, maker=True)
        lr = self.lawyer.check(probe, self.cfg.risk_per_trade)
        checks["lawyer"] = {"ok": lr.ok, "detail": lr.detail}
        ar = self.auditor.audit(probe)
        checks["auditor"] = {"ok": ar.ok, "detail": ar.detail}

        allow = all(c["ok"] for c in checks.values())
        reason = "همهٔ ایمنی‌ها سبز." if allow else \
            "وتو: " + "; ".join(f"{k}({v['detail']})" for k, v in checks.items()
                                 if not v["ok"])
        return {"allow": allow, "reason": reason, "checks": checks,
                "dolphin": checks["dolphin"]["detail"]}

    # ---------- پایش سرمایه (KillSwitch مستقل) ----------
    def guard(self) -> Optional[str]:
        snap = self.store.snapshot()
        if snap["halted"]:
            return snap["halt_reason"] or "halted"
        if snap["daily_loss"] >= self.cfg.daily_loss_limit:
            return f"daily_loss={snap['daily_loss']:.2%}"
        if snap["drawdown"] >= self.cfg.total_loss_limit:
            return f"drawdown={snap['drawdown']:.2%}"
        return None

    # ---------- گام ----------
    def step(self) -> int:
        LOAD_MONITOR.heartbeat("gamma")
        LOAD_MONITOR.cycle_start("gamma")
        work_done = 0
        errors = 0
        try:
            self.spool.heartbeat(CORE)
            done = 0
            reason = self.guard()
            if reason and not self.spool.halt_reason():
                self.spool.set_halt(reason)
                self.journal.append("halt", {"reason": reason})

            since = self.spool.cursor(CORE, "proposals")
            for p in self.spool.pending("proposals", since):
                try:
                    result = self.review(p)
                    self.spool.put("verdicts", dict(result, id=p["id"]))
                    self.journal.append("verdict", {
                        "id": p["id"], "allow": result["allow"],
                        "reason": result["reason"]})
                except Exception as exc:
                    # fail-closed: هر خطا یعنی وتو
                    self.spool.put("verdicts", {
                        "id": p.get("id"), "allow": False,
                        "reason": f"gamma error: {exc!r}", "checks": {}})
                    self.journal.append("verdict_error", {"id": p.get("id"),
                                                          "error": repr(exc)})
                self.spool.set_cursor(CORE, "proposals", p["id"])
                done += 1
            work_done = done
        except Exception as exc:
            errors = 1
            self.journal.append("error", {"error": repr(exc)})
        finally:
            LOAD_MONITOR.cycle_end("gamma", work_done, errors)
        return work_done

    def run_forever(self, cycles: int = 0) -> None:
        n = 0
        while True:
            try:
                self.step()
            except Exception as exc:
                self.journal.append("error", {"error": repr(exc)})
            n += 1
            if cycles and n >= cycles:
                return
            time.sleep(max(0.4, self.cfg.poll * 0.6))

    def snapshot(self) -> dict:
        snap = self.store.snapshot()
        return {
            "name": self.name,
            "halted": snap.get("halted"),
            "halt_reason": snap.get("halt_reason"),
            "daily_loss": snap.get("daily_loss"),
            "drawdown": snap.get("drawdown"),
        }


if __name__ == "__main__":
    _cfg = LiveConfig.from_env()
    CoreGamma(_cfg).run_forever(_cfg.cycles)