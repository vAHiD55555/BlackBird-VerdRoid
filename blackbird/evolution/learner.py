"""Learner — یادگیری بازو-محور (port از learner.js).

بازوهای مجزا بر اساس (نماد، استراتژی، رژیم). فقط از معامله‌های بسته‌شده و
تاییدشده توسط شاهد یاد می‌گیرد. بایاس در بازه [-۰.۲، +۰.۲] بر اساس امید
ریاضی بازو. شکل TP/SL در محدوده‌های قفل‌شده (حداکثر ۸٪ در هر چرخه) تنظیم می‌شود.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List


@dataclass
class Arm:
    """بازوی (نماد، استراتژی، رژیم)."""
    n: int = 0
    wins: int = 0
    pnl: float = 0.0
    gross_win: float = 0.0
    gross_loss: float = 0.0
    last_update: float = 0.0


@dataclass
class LearnerParams:
    min_vol_percentile: float = 0.55
    tp_atr_mult: float = 2.0
    sl_atr_mult: float = 2.0


class Learner:
    def __init__(self, cfg=None) -> None:
        self.cfg = cfg
        self.arms: Dict[str, Arm] = {}
        self._legacy_biases: Dict[str, float] = {}
        self.params = LearnerParams()
        self.changes: List[dict] = []
        self.enabled = True
        self.min_samples_per_arm = 5
        self.adapt_tp_sl = True
        self.max_records_in_memory = 500

    # ---------- بازوها ----------
    @staticmethod
    def key(symbol: str, strategy: str, regime: str) -> str:
        return f"{symbol}|{strategy}|{regime}"

    def arm(self, symbol: str, strategy: str, regime: str) -> Arm:
        k = Learner.key(symbol, strategy, regime)
        if k not in self.arms:
            self.arms[k] = Arm()
        return self.arms[k]

    def bias(self, symbol: str, strategy: str, regime: str) -> float:
        """بایاس در بازه [-۰.۲، +۰.۲] بر اساس امید ریاضی بازو."""
        if not self.enabled:
            return 0.0
        a = self.arm(symbol, strategy, regime)
        if a.n < self.min_samples_per_arm:
            return 0.0
        scale = max(abs(a.gross_win - a.gross_loss) / max(a.n, 1), 0.5)
        expectancy = a.pnl / a.n
        val = (expectancy / scale) * 0.2
        return max(-0.2, min(0.2, round(val, 3)))

    # ---------- مشاهده معامله ----------
    def observe(self, symbol_or_outcome, strategy=None, regime=None,
                pnl=None, win=None, witness_verified: bool = True) -> None:
        """فقط از معامله‌های تاییدشده توسط شاهد یاد می‌گیرد.

        دو حالت پشتیبانی می‌شود:
          - observe(Outcome(scout, correct))  — legado
          - observe(symbol, strategy, regime, pnl, win, witness_verified)
        """
        if isinstance(symbol_or_outcome, Outcome):
            # حالت legacy
            cur = self._legacy_biases.get(symbol_or_outcome.scout, 0.5)
            delta = 0.05 if symbol_or_outcome.correct else -0.05
            self._legacy_biases[symbol_or_outcome.scout] = max(
                0.0, min(1.0, cur + delta))
            return
        if not self.enabled or not witness_verified:
            return
        if strategy is None or regime is None or pnl is None or win is None:
            return
        a = self.arm(symbol_or_outcome, strategy, regime)
        a.n += 1
        a.pnl += pnl
        if win:
            a.wins += 1
            a.gross_win += pnl
        else:
            a.gross_loss += abs(pnl)
        a.last_update = __import__("time").time()

    # ---------- تنظیم شکل TP/SL ----------
    def adapt(self, trades: List[dict]) -> dict | None:
        """تنظیم شکل TP/SL با شواهد کافی، حداکثر ۸٪ در هر چرخه."""
        if not self.enabled or not self.adapt_tp_sl:
            return None
        if not trades or len(trades) < self.min_samples_per_arm:
            return None
        wins = [t for t in trades if t.get("win")]
        losses = [t for t in trades if not t.get("win")]
        if not wins or not losses:
            return None

        avg_win = sum(t.get("pnl_bps", 0) for t in wins) / len(wins)
        avg_loss = abs(sum(t.get("pnl_bps", 0) for t in losses) / len(losses))
        wr = len(wins) / len(trades)
        expectancy = sum(t.get("pnl_bps", 0) for t in trades) / len(trades)

        before = LearnerParams(self.params.min_vol_percentile,
                               self.params.tp_atr_mult, self.params.sl_atr_mult)
        p = LearnerParams(self.params.min_vol_percentile,
                          self.params.tp_atr_mult, self.params.sl_atr_mult)

        if expectancy < 0:
            p.min_vol_percentile = max(0.45, min(0.85, p.min_vol_percentile + 0.03))
            self.changes.append({
                "ts": __import__("time").time(), "what": "min_vol_percentile",
                "from": before.min_vol_percentile, "to": p.min_vol_percentile,
                "why": f"expectancy {expectancy:.2f}bps < 0",
            })
        elif wr > 0.6 and avg_win < avg_loss:
            p.tp_atr_mult = max(0.5, min(2.5, p.tp_atr_mult * 1.05))
            self.changes.append({
                "ts": __import__("time").time(), "what": "tp_atr_mult",
                "from": before.tp_atr_mult, "to": p.tp_atr_mult,
                "why": f"wr {wr*100:.0f}% but avg win {avg_win:.1f}bps < avg loss {avg_loss:.1f}bps",
            })
        elif wr < 0.4 and avg_loss > avg_win * 1.4:
            p.sl_atr_mult = max(0.3, min(2.0, p.sl_atr_mult * 0.95))
            self.changes.append({
                "ts": __import__("time").time(), "what": "sl_atr_mult",
                "from": before.sl_atr_mult, "to": p.sl_atr_mult,
                "why": f"wr {wr*100:.0f}% with wide stops",
            })

        self.params = p
        if p != before:
            self.changes = self.changes[-20:]
            return self.params
        return None

    def snapshot(self) -> dict:
        arms = [
            {"key": k, "n": a.n, "win_rate": round(a.wins / a.n * 1000) / 10 if a.n else 0,
             "pnl": round(a.pnl, 2),
             "expectancy": round(a.pnl / a.n, 2) if a.n else 0}
            for k, a in self.arms.items()
        ]
        arms.sort(key=lambda x: x["n"], reverse=True)
        return {
            "arms": arms[:20],
            "params": {"min_vol_percentile": self.params.min_vol_percentile,
                       "tp_atr_mult": self.params.tp_atr_mult,
                       "sl_atr_mult": self.params.sl_atr_mult},
            "recent_changes": self.changes[-5:],
        }

    # ---------- سازگاری با کد قدیمی ----------
    def bias_of(self, scout: str) -> float:
        """بایاس legacy برای نام Scout (۰ تا ۱)."""
        # حالت legacy: اگر به‌صورت مشاهده Outcome ثبت شده باشد
        if scout in self._legacy_biases:
            return self._legacy_biases[scout]
        # در سیستم جدید بایاس بر اساس (نماد، استراتژی، رژیم) است؛
        # برای سازگاری قبلی، از اولین بازو مطابقت‌دار استفاده می‌کنیم.
        for k, a in self.arms.items():
            parts = k.split("|")
            if len(parts) == 3 and parts[0] == scout:
                if a.n < self.min_samples_per_arm:
                    return 0.5
                scale = max(abs(a.gross_win - a.gross_loss) / max(a.n, 1), 0.5)
                exp = a.pnl / a.n if a.n else 0
                val = (exp / scale) * 0.2
                return max(0.0, min(1.0, 0.5 + val))
        return 0.5

    def ranked(self) -> List[tuple[str, float]]:
        """رتبه‌بندی legacy بر اساس نام Scout."""
        out: Dict[str, float] = {}
        for k, a in self.arms.items():
            parts = k.split("|")
            if len(parts) == 3:
                scout = parts[0]
                out[scout] = max(out.get(scout, 0.5), self.bias_of(scout))
        return sorted(out.items(), key=lambda kv: kv[1], reverse=True)


# سازگاری با کد قدیمی (Outcome / bias_of)
@dataclass
class Outcome:
    scout: str
    correct: bool


class LegacyLearner:
    """بایاس هر Scout را بر اساس سوابق تعدیل می‌کند (۰ تا ۱)."""

    def __init__(self) -> None:
        self.biases: Dict[str, float] = {}

    def observe(self, outcome: Outcome) -> None:
        cur = self.biases.get(outcome.scout, 0.5)
        delta = 0.05 if outcome.correct else -0.05
        self.biases[outcome.scout] = max(0.0, min(1.0, cur + delta))

    def bias_of(self, scout: str) -> float:
        return self.biases.get(scout, 0.5)

    def ranked(self) -> List[tuple[str, float]]:
        return sorted(self.biases.items(), key=lambda kv: kv[1], reverse=True)
