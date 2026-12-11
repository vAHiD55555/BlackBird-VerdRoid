"""هستهٔ بتا — ذهن: شورا، JEV، فرمانده، یادگیرنده.

پیشنهاد نمی‌دهد؛ فقط داوری می‌کند و ریسک را تعدیل می‌کند.
همچنین بازخورد نتایج (outcomes) را به Learner و AngryBird می‌دهد.
"""

from __future__ import annotations

import time
from typing import Optional

from ..evolution.learner import Learner, Outcome
from ..cognitive.angrybird import AngryBird
from ..cognitive.jev import JEV
from ..governance.commander import Commander
from ..governance.council import Council
from ..live.config import LiveConfig
from ..live.journal import DiskJournal
from ..live.spool import Spool
from ..monitor import LOAD_MONITOR
from ..models import Proposal, Side

CORE = "beta"


def _proposal(d: dict) -> Proposal:
    return Proposal(scout=str(d.get("scout", "rulebook")),
                    side=Side(str(d.get("side", "BUY"))),
                    symbol=str(d.get("symbol", "")),
                    entry=float(d.get("entry", 0.0)),
                    stop=float(d.get("stop", 0.0)),
                    target=float(d.get("target", 0.0)),
                    rationale=str(d.get("rationale", "")),
                    confidence=float(d.get("confidence", 0.5)))


class CoreBeta:
    name = CORE

    def __init__(self, cfg: Optional[LiveConfig] = None) -> None:
        self.cfg = cfg or LiveConfig.from_env()
        self.cfg.ensure_dirs()
        self.spool = Spool(self.cfg)
        self.journal = DiskJournal(self.cfg, CORE)
        self.council = Council()
        self.jev = JEV()
        self.commander = Commander()
        self.learner = Learner()
        self.angrybird = AngryBird()

    # ---------- داوری ----------
    def judge(self, payload: dict) -> dict:
        prop = _proposal(payload)
        votes = self.council.debate(prop)
        mult, note = self.jev.arbitrate(prop, votes)
        decision = self.commander.decide(prop, votes, mult)
        return {
            "approved": decision.approved,
            "risk_multiplier": decision.risk_multiplier,
            "reason": decision.reason,
            "jev": note,
            "disagreement": round(Council.disagreement(votes), 4),
            "votes": [v.verdict.value for v in votes],
        }

    # ---------- گام ----------
    def step(self) -> int:
        LOAD_MONITOR.heartbeat("beta")
        LOAD_MONITOR.cycle_start("beta")
        work_done = 0
        errors = 0
        try:
            self.spool.heartbeat(CORE)
            done = 0

            since = self.spool.cursor(CORE, "proposals")
            for p in self.spool.pending("proposals", since):
                try:
                    result = self.judge(p)
                    self.spool.put("decisions", dict(result, id=p["id"]))
                    self.journal.append("decision", {
                        "id": p["id"], "approved": result["approved"],
                        "disagreement": result["disagreement"]})
                except Exception as exc:
                    self.journal.append("judge_error", {"id": p.get("id"),
                                                        "error": repr(exc)})
                self.spool.set_cursor(CORE, "proposals", p["id"])
                done += 1

            since_o = self.spool.cursor(CORE, "outcomes")
            for o in self.spool.pending("outcomes", since_o):
                scout = str(o.get("scout", "rulebook"))
                correct = bool(o.get("correct", False))
                self.learner.observe(Outcome(scout=scout, correct=correct))
                if scout == "angry-bird":
                    self.angrybird.reward(10.0 if correct else -5.0)
                self.journal.append("learn", {"scout": scout, "correct": correct,
                                              "bias": round(self.learner.bias_of(scout), 3)})
                self.spool.set_cursor(CORE, "outcomes", o["id"])
                done += 1
            work_done = done
        except Exception as exc:
            errors = 1
            self.journal.append("error", {"error": repr(exc)})
        finally:
            LOAD_MONITOR.cycle_end("beta", work_done, errors)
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
        return {
            "name": self.name,
            "biases": self.learner.ranked(),
            "angrybird": {"score": round(self.angrybird.score, 1),
                          "mature": self.angrybird.mature},
        }


if __name__ == "__main__":
    _cfg = LiveConfig.from_env()
    CoreBeta(_cfg).run_forever(_cfg.cycles)