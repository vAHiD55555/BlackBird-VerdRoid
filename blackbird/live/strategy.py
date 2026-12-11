"""مدل استراتژی + چیده استراتژی (Strategy Zoo).

استراتژی یک «ابزار» است: مجموعه‌ای از پارامترها + منطق سیگنال.
چون پارامترها داده هستند، افزودن/بازنشستگی = افزودن/حذف یک رکورد JSON.
منطق سیگنال (features/signal/manage) از نسخه Node.js v16 پورت شده است.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Sequence


# ============================================================
#  آمار استراتژی
# ============================================================
@dataclass
class StrategyStats:
    wins: int = 0
    losses: int = 0
    pnl: float = 0.0
    r_sum: float = 0.0

    @property
    def trades(self) -> int:
        return self.wins + self.losses

    @property
    def win_rate(self) -> float:
        return self.wins / self.trades if self.trades else 0.0

    @property
    def expectancy(self) -> float:
        return self.r_sum / self.trades if self.trades else 0.0

    @property
    def profit_factor(self) -> float:
        gains = max(0.0, self.pnl)
        losses = max(0.0, -self.pnl)
        if losses <= 0:
            return float("inf") if gains > 0 else 0.0
        return gains / losses


# ============================================================
#  مدل استراتژی (داده)
# ============================================================
@dataclass
class Strategy:
    id: str
    name: str
    kind: str
    regime: str
    params: Dict[str, float | int]
    source: str = "manual"
    status: str = "paper"
    created: float = field(default_factory=time.time)
    last_used: float = 0.0
    uses: int = 0
    stats: StrategyStats = field(default_factory=StrategyStats)

    @classmethod
    def new(cls, name: str, kind: str, regime: str,
            params: Dict[str, float | int], source: str = "manual",
            status: str = "paper") -> "Strategy":
        return cls(id=f"{int(time.time()*1000)}-{uuid.uuid4().hex[:6]}",
                   name=name, kind=kind, regime=regime, params=params,
                   source=source, status=status)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["stats"] = asdict(self.stats)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Strategy":
        stats = StrategyStats(**d.get("stats", {}))
        return cls(
            id=str(d["id"]), name=str(d["name"]), kind=str(d["kind"]),
            regime=str(d["regime"]), params=dict(d.get("params", {})),
            source=str(d.get("source", "manual")),
            status=str(d.get("status", "paper")),
            created=float(d.get("created", time.time())),
            last_used=float(d.get("last_used", 0.0)),
            uses=int(d.get("uses", 0)), stats=stats,
        )

    @property
    def is_usable(self) -> bool:
        return self.status == "active" and bool(self.params)

    def mark_used(self) -> None:
        self.uses += 1
        self.last_used = time.time()

    def record(self, r_multiple: float, pnl: float) -> None:
        self.stats.r_sum += r_multiple
        self.stats.pnl += pnl
        if pnl > 0:
            self.stats.wins += 1
        else:
            self.stats.losses += 1

    def matches(self, regime: str) -> bool:
        return self.regime == "any" or self.regime == regime


def default_params() -> Dict[str, float | int]:
    return {
        "ema_fast": 12, "ema_slow": 48, "atr_period": 14,
        "atr_mult": 1.5, "rr": 2.0, "min_edge_mult": 1.5,
        "min_atr_mult": 1.2, "max_hold_bars": 12, "slope_lookback": 3,
    }


# ============================================================
#  توابع اندیکاتور (port از research/sim.js)
# ============================================================
def ema(values: Sequence[float], period: int) -> List[float]:
    if not values:
        return []
    k = 2.0 / (period + 1)
    out = [float(values[0])]
    for v in values[1:]:
        out.append(float(v) * k + out[-1] * (1 - k))
    return out


def sma(values: Sequence[float], period: int) -> List[float]:
    out: List[float] = []
    for i in range(len(values)):
        if i < period - 1:
            out.append(float("nan"))
        else:
            out.append(sum(values[i - period + 1:i + 1]) / period)
    return out


def stdev(values: Sequence[float], period: int) -> List[float]:
    out: List[float] = []
    for i in range(len(values)):
        if i < period - 1:
            out.append(float("nan"))
        else:
            win = values[i - period + 1:i + 1]
            m = sum(win) / period
            var = sum((x - m) ** 2 for x in win) / period
            out.append(var ** 0.5)
    return out


def rsi(values: Sequence[float], period: int = 14) -> List[float]:
    out: List[float] = [50.0] * len(values)
    if len(values) < period + 1:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        ch = values[i] - values[i - 1]
        if ch > 0:
            gains += ch
        else:
            losses -= ch
    avg_gain = gains / period
    avg_loss = losses / period
    out[period] = 100.0 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss)
    for i in range(period + 1, len(values)):
        ch = values[i] - values[i - 1]
        g = max(ch, 0)
        l = max(-ch, 0)
        avg_gain = (avg_gain * (period - 1) + g) / period
        avg_loss = (avg_loss * (period - 1) + l) / period
        out[i] = 100.0 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss)
    return out


def atr(highs, lows, closes, period: int = 14) -> List[float]:
    n = len(closes)
    trs: List[float] = [0.0] * n
    for i in range(n):
        if i == 0:
            trs[i] = highs[i] - lows[i]
        else:
            trs[i] = max(highs[i] - lows[i],
                         abs(highs[i] - closes[i - 1]),
                         abs(lows[i] - closes[i - 1]))
    out: List[float] = [0.0] * n
    if n < period:
        return out
    first = sum(trs[:period]) / period
    out[period - 1] = first
    for i in range(period, n):
        out[i] = (out[i - 1] * (period - 1) + trs[i]) / period
    return out


def highest(values: Sequence[float], period: int) -> List[float]:
    out: List[float] = []
    for i in range(len(values)):
        lo = max(0, i - period + 1)
        out.append(max(values[lo:i + 1]))
    return out


def lowest(values: Sequence[float], period: int) -> List[float]:
    out: List[float] = []
    for i in range(len(values)):
        lo = max(0, i - period + 1)
        out.append(min(values[lo:i + 1]))
    return out


def roc(values: Sequence[float], period: int) -> List[float]:
    out: List[float] = [float("nan")] * len(values)
    for i in range(period, len(values)):
        if values[i - period] != 0:
            out[i] = (values[i] / values[i - period] - 1) * 100
    return out


def classify_regime(candles: Sequence, atr_pct: float) -> tuple[str, float]:
    """رژیم بازار: toxic | muddy | trend + امتیاز ۰ تا ۱."""
    if len(candles) < 20:
        return "muddy", 0.3
    closes = [c["close"] if isinstance(c, dict) else c.close for c in candles]
    e50 = ema(closes, 50)
    e200 = ema(closes, 200)
    last = closes[-1]
    trend_up = e50[-1] > e200[-1] and last > e200[-1]
    trend_dn = e50[-1] < e200[-1] and last < e200[-1]
    if atr_pct > 0.08:
        return "toxic", 0.1
    if trend_up or trend_dn:
        score = min(1.0, abs(e50[-1] / e200[-1] - 1) * 60)
        return "trend", max(0.5, score)
    return "muddy", 0.4


# ============================================================
#  چیده استراتژی (Strategy Zoo) — port از research/strategies.js
# ============================================================
@dataclass
class Signal:
    sym: str
    dir: int          # +1 = BUY, -1 = SELL
    strength: float
    why: str
    entry: float = 0.0
    sl: float = 0.0
    tp: float = 0.0


class StrategyLogic:
    """پایهٔ منطق استراتژی. هر استراتژی features/signal/manage دارد."""

    def __init__(self, **params):
        self.p = params

    def features(self, candles):
        closes = [c["close"] if isinstance(c, dict) else c.close for c in candles]
        highs = [c["high"] if isinstance(c, dict) else c.high for c in candles]
        lows = [c["low"] if isinstance(c, dict) else c.low for c in candles]
        return {
            "atr": atr(highs, lows, closes, 14),
            "ema20": ema(closes, 20),
            "ema50": ema(closes, 50),
            "ema200": ema(closes, 200),
            "rsi": rsi(closes, 14),
            "close": closes,
        }

    def signal(self, ctx, i: int) -> List[Signal]:
        return []

    def manage(self, ctx, i: int, open_pos) -> List[dict]:
        return []


class DonchianBreakout(StrategyLogic):
    """شکست کانال — خرید بالای سقف N میله قبلی، فروش پایین کف."""

    def __init__(self, ch: int = 20, trend: int = 200, **kw):
        super().__init__(ch=ch, trend=trend, **kw)
        self.ch = ch
        self.trend = trend

    def features(self, candles):
        closes = [c["close"] if isinstance(c, dict) else c.close for c in candles]
        highs = [c["high"] if isinstance(c, dict) else c.high for c in candles]
        lows = [c["low"] if isinstance(c, dict) else c.low for c in candles]
        return {
            "atr": atr(highs, lows, closes, 14),
            "hh": highest(highs, self.ch),
            "ll": lowest(lows, self.ch),
            "ema": ema(closes, self.trend),
            "close": closes,
        }

    def signal(self, ctx, i: int) -> List[Signal]:
        out: List[Signal] = []
        if i < 1:
            return out
        f = ctx["feat"]
        c = ctx["close"]
        a = f["atr"][i]
        if a <= 0 or f["hh"][i - 1] <= 0:
            return out
        up = c[i] > f["ema"][i]
        dn = c[i] < f["ema"][i]
        if up and c[i] > f["hh"][i - 1]:
            out.append(Signal(ctx["sym"], +1, 0.6, f"donchian breakout above {f['hh'][i-1]:.2f}"))
        elif dn and c[i] < f["ll"][i - 1]:
            out.append(Signal(ctx["sym"], -1, 0.6, f"donchian breakdown below {f['ll'][i-1]:.2f}"))
        return out


class TrendPullback(StrategyLogic):
    """پولبک به EMA20 در روند صعودی/نزولی — هستهٔ v2."""

    def __init__(self, fast: int = 20, slow: int = 50, base: int = 200, **kw):
        super().__init__(fast=fast, slow=slow, base=base, **kw)
        self.fast = fast
        self.slow = slow
        self.base = base

    def features(self, candles):
        closes = [c["close"] if isinstance(c, dict) else c.close for c in candles]
        highs = [c["high"] if isinstance(c, dict) else c.high for c in candles]
        lows = [c["low"] if isinstance(c, dict) else c.low for c in candles]
        return {
            "atr": atr(highs, lows, closes, 14),
            "ef": ema(closes, self.fast),
            "es": ema(closes, self.slow),
            "eb": ema(closes, self.base),
            "rsi": rsi(closes, 14),
            "close": closes, "high": highs, "low": lows,
        }

    def signal(self, ctx, i: int) -> List[Signal]:
        out: List[Signal] = []
        if i < 1:
            return out
        f = ctx["feat"]
        c = ctx["close"]
        r = f["rsi"][i]
        r_prev = f["rsi"][i - 1]
        up_trend = f["ef"][i] > f["es"][i] and c[i] > f["eb"][i]
        dn_trend = f["ef"][i] < f["es"][i] and c[i] < f["eb"][i]
        dip_up = f["low"][i] <= f["ef"][i] * 1.0005 and c[i] > f["ef"][i] and 45 < r < 68 and r > r_prev
        dip_dn = f["high"][i] >= f["ef"][i] * 0.9995 and c[i] < f["ef"][i] and 32 < r < 55 and r < r_prev
        if up_trend and dip_up:
            out.append(Signal(ctx["sym"], +1, 0.7, f"pullback to EMA{f['ef'] and self.fast} in uptrend, rsi {r:.0f}"))
        elif dn_trend and dip_dn:
            out.append(Signal(ctx["sym"], -1, 0.7, f"rally into EMA{self.fast} in downtrend, rsi {r:.0f}"))
        return out


class MeanReversionBB(StrategyLogic):
    """میانگین‌گرایی با باندهای بولینگر + فیلتر روند."""

    def __init__(self, n: int = 20, k: float = 2.2, **kw):
        super().__init__(n=n, k=k, **kw)
        self.n = n
        self.k = k

    def features(self, candles):
        closes = [c["close"] if isinstance(c, dict) else c.close for c in candles]
        highs = [c["high"] if isinstance(c, dict) else c.high for c in candles]
        lows = [c["low"] if isinstance(c, dict) else c.low for c in candles]
        return {
            "atr": atr(highs, lows, closes, 14),
            "mid": sma(closes, self.n),
            "sd": stdev(closes, self.n),
            "rsi": rsi(closes, 14),
            "eb": ema(closes, 200),
            "close": closes,
        }

    def signal(self, ctx, i: int) -> List[Signal]:
        out: List[Signal] = []
        if i < 1:
            return out
        f = ctx["feat"]
        c = ctx["close"]
        if f["sd"][i] != f["sd"][i] or f["atr"][i] <= 0:
            return out
        lo = f["mid"][i] - self.k * f["sd"][i]
        hi = f["mid"][i] + self.k * f["sd"][i]
        up = c[i] > f["eb"][i]
        dn = c[i] < f["eb"][i]
        if up and c[i] < lo and f["rsi"][i] < 32:
            out.append(Signal(ctx["sym"], +1, 0.65, f"below {lo:.2f} (BB{self.k}), rsi {f['rsi'][i]:.0f}"))
        elif dn and c[i] > hi and f["rsi"][i] > 68:
            out.append(Signal(ctx["sym"], -1, 0.65, f"above {hi:.2f} (BB{self.k}), rsi {f['rsi'][i]:.0f}"))
        return out


class VolBreakout(StrategyLogic):
    """شکست با تأیید حجم — عبور از سقف/کف N میله با حجم بالا."""

    def __init__(self, ch: int = 55, **kw):
        super().__init__(ch=ch, **kw)
        self.ch = ch

    def features(self, candles):
        closes = [c["close"] if isinstance(c, dict) else c.close for c in candles]
        highs = [c["high"] if isinstance(c, dict) else c.high for c in candles]
        lows = [c["low"] if isinstance(c, dict) else c.low for c in candles]
        vols = [c["volume"] if isinstance(c, dict) else getattr(c, "volume", 1.0) for c in candles]
        return {
            "atr": atr(highs, lows, closes, 14),
            "hh": highest(highs, self.ch),
            "ll": lowest(lows, self.ch),
            "vma": sma(vols, 20),
            "close": closes,
        }

    def signal(self, ctx, i: int) -> List[Signal]:
        out: List[Signal] = []
        if i < 1:
            return out
        f = ctx["feat"]
        c = ctx["close"]
        v = ctx.get("volume", [1.0] * len(c))
        if f["atr"][i] <= 0 or f["vma"][i] != f["vma"][i]:
            return out
        vol_ok = v[i] > 1.4 * f["vma"][i]
        if not vol_ok:
            return out
        if c[i] > f["hh"][i - 1]:
            out.append(Signal(ctx["sym"], +1, 0.6, f"vol breakout above {f['hh'][i-1]:.2f}"))
        elif c[i] < f["ll"][i - 1]:
            out.append(Signal(ctx["sym"], -1, 0.6, f"vol breakdown below {f['ll'][i-1]:.2f}"))
        return out


# رجیستری چیده استراتژی
ZOO: Dict[str, type] = {
    "donchian": DonchianBreakout,
    "pullback": TrendPullback,
    "meanrev": MeanReversionBB,
    "volbreak": VolBreakout,
}


def make_logic(kind: str, **params) -> Optional[StrategyLogic]:
    cls = ZOO.get(kind)
    if cls is None:
        return None
    return cls(**params)