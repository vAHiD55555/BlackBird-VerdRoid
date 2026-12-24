"""حالت پایدار (Store) — سرمایه، روز، معاملات و امید ریاضی.

همه‌چیز اتمیک روی دیسک نوشته می‌شود تا سه هسته و ری‌استارت‌ها
همیشه یک منبع حقیقت داشته باشند.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List, Optional

from .config import LiveConfig
from .instruments import infer_market


def max_positions(default: int = 3) -> int:
    """Maximum concurrent paper positions (BLACKBIRD_MAX_POSITIONS, default 3)."""
    raw = (os.environ.get("BLACKBIRD_MAX_POSITIONS") or "").strip()
    if not raw:
        return default
    try:
        return max(1, int(float(raw)))
    except (TypeError, ValueError):
        return default


class OpenPositions(dict):
    """Symbol-keyed open positions with legacy single-position access.

    Existing callers/tests sometimes read ``store._open['symbol']`` on the
    single-position dict.  Those reads keep working while multi-position code
    uses ``store._open[symbol]`` / ``store.get_open(symbol)``.
    """

    def _single(self) -> Optional[dict]:
        if len(self) == 1:
            value = next(iter(self.values()))
            return value if isinstance(value, dict) else None
        return None

    def __getitem__(self, key):
        if dict.__contains__(self, key):
            return dict.__getitem__(self, key)
        pos = self._single()
        if pos is not None and key in pos:
            return pos[key]
        raise KeyError(key)

    def get(self, key, default=None):
        if dict.__contains__(self, key):
            return dict.__getitem__(self, key)
        pos = self._single()
        if pos is not None:
            return pos.get(key, default)
        return default

    def __contains__(self, key):
        if dict.__contains__(self, key):
            return True
        pos = self._single()
        return pos is not None and key in pos


@dataclass
class ClosedTrade:
    id: str
    symbol: str
    side: str
    qty: float
    entry: float
    exit: float
    stop: float
    target: float
    opened: float
    closed: float
    r_multiple: float
    pnl: float
    fee: float
    reason: str
    technique: str = ""


@dataclass
class LiveState:
    equity: float
    day: str
    start_of_day_equity: float
    peak_equity: float
    trades_today: int = 0
    last_trade_ts: float = 0.0
    halted: bool = False
    halt_reason: str = ""
    cycles: int = 0
    updated: float = field(default_factory=time.time)
    closed: List[ClosedTrade] = field(default_factory=list)

    # ---------- محاسبات ----------
    def daily_loss(self) -> float:
        base = max(1e-9, self.start_of_day_equity)
        return (base - self.equity) / base

    def total_drawdown(self) -> float:
        peak = max(1e-9, self.peak_equity)
        return (peak - self.equity) / peak

    def expectancy_r(self) -> float:
        if not self.closed:
            return 0.0
        return sum(t.r_multiple for t in self.closed) / len(self.closed)

    def win_rate(self) -> float:
        if not self.closed:
            return 0.0
        wins = sum(1 for t in self.closed if t.pnl > 0)
        return wins / len(self.closed)

    def profit_factor(self) -> float:
        gains = sum(t.pnl for t in self.closed if t.pnl > 0)
        losses = -sum(t.pnl for t in self.closed if t.pnl < 0)
        if losses <= 0:
            return float("inf") if gains > 0 else 0.0
        return gains / losses


class Store:
    """خواندن/نوشتن اتمیک وضعیت زنده."""

    def __init__(self, cfg: LiveConfig) -> None:
        self.cfg = cfg
        # Forex paper gets its own ledger; crypto keeps the original names.
        self.is_forex = infer_market(getattr(cfg, "symbol", "")) == "forex"
        suffix = "_forex" if self.is_forex else ""
        self.path = cfg.var_dir / f"live_state{suffix}.json"
        self.trades_path = cfg.var_dir / f"trades{suffix}.jsonl"
        self._open: Optional[OpenPositions] = None
        self.state = self._load()

    # ---------- پایه ----------
    def _today(self) -> str:
        return time.strftime("%Y-%m-%d", time.gmtime())

    def _start_equity(self) -> float:
        if self.is_forex:
            return float(getattr(self.cfg, "forex_balance", 100.0))
        return float(getattr(self.cfg, "active_balance", self.cfg.balance))

    def _default(self) -> LiveState:
        start = self._start_equity()
        return LiveState(equity=start, day=self._today(),
                         start_of_day_equity=start,
                         peak_equity=start)

    def _load(self) -> LiveState:
        if not self.path.exists():
            return self._default()
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            closed = [ClosedTrade(**t) for t in d.get("closed", [])]
            self._open = self._parse_open(d)
            start = self._start_equity()
            st = LiveState(
                equity=float(d.get("equity", start)),
                day=str(d.get("day", self._today())),
                start_of_day_equity=float(d.get("start_of_day_equity", start)),
                peak_equity=float(d.get("peak_equity", start)),
                trades_today=int(d.get("trades_today", 0)),
                last_trade_ts=float(d.get("last_trade_ts", 0.0)),
                halted=bool(d.get("halted", False)),
                halt_reason=str(d.get("halt_reason", "")),
                cycles=int(d.get("cycles", 0)),
                closed=closed,
            )
            return st
        except (json.JSONDecodeError, OSError, ValueError, TypeError):
            return self._default()

    @staticmethod
    def _is_single_position(op: dict) -> bool:
        return (dict.__contains__(op, "symbol")
                and isinstance(dict.get(op, "symbol"), str)
                and any(dict.__contains__(op, k)
                        for k in ("side", "entry", "qty", "stop", "target")))

    def _parse_open(self, data: dict) -> Optional["OpenPositions"]:
        op = data.get("open")
        positions: "OpenPositions" = OpenPositions()
        if isinstance(op, dict) and op:
            if self._is_single_position(op):
                sym = str(op.get("symbol") or "")
                if sym:
                    positions[sym] = dict(op)
            else:
                for sym, pos in op.items():
                    if not isinstance(pos, dict):
                        continue
                    item = dict(pos)
                    key = str(item.get("symbol") or sym or "")
                    if key:
                        item.setdefault("symbol", key)
                        positions[key] = item
        if not positions:
            rows = data.get("open_positions")
            if isinstance(rows, list):
                for pos in rows:
                    if not isinstance(pos, dict):
                        continue
                    sym = str(pos.get("symbol") or "")
                    if sym:
                        positions[sym] = dict(pos)
        return positions or None

    def _open_payload(self) -> Optional[dict]:
        if not self._open:
            return None
        if len(self._open) == 1:
            return dict(next(iter(self._open.values())))
        return {k: dict(v) for k, v in self._open.items()}

    def open_positions(self) -> "OpenPositions":
        return self._open if self._open is not None else OpenPositions()

    def get_open(self, symbol: str) -> Optional[dict]:
        if not self._open:
            return None
        if dict.__contains__(self._open, symbol):
            return dict.__getitem__(self._open, symbol)
        for key, pos in self._open.items():
            if str(pos.get("symbol") or key) == str(symbol):
                return pos
        return None

    def remove_open(self, symbol: str) -> None:
        if not self._open:
            return
        if dict.__contains__(self._open, symbol):
            dict.__delitem__(self._open, symbol)
        else:
            for key, pos in list(self._open.items()):
                if str(pos.get("symbol") or key) == str(symbol):
                    dict.__delitem__(self._open, key)
        if not self._open:
            self._open = None

    def save(self) -> None:
        self.cfg.var_dir.mkdir(parents=True, exist_ok=True)
        self.state.updated = time.time()
        body = json.dumps({
            "equity": self.state.equity,
            "day": self.state.day,
            "start_of_day_equity": self.state.start_of_day_equity,
            "peak_equity": self.state.peak_equity,
            "trades_today": self.state.trades_today,
            "last_trade_ts": self.state.last_trade_ts,
            "halted": self.state.halted,
            "halt_reason": self.state.halt_reason,
            "cycles": self.state.cycles,
            "updated": self.state.updated,
            "closed": [asdict(t) for t in self.state.closed[-200:]],
            "open": self._open_payload(),
            "open_positions": ([dict(p) for p in self._open.values()]
                               if self._open else []),
        }, ensure_ascii=False)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, self.path)
        # Append an equity snapshot so performance history survives restarts.
        # Forex has a separate budget and must not write into the crypto series.
        if not self.is_forex:
            try:
                from .performance import record_equity_snapshot
                record_equity_snapshot(
                    self.cfg, ts=self.state.updated,
                    equity=self.state.equity,
                    peak_equity=self.state.peak_equity,
                )
            except Exception:
                pass

    # ---------- گردش روز ----------
    def roll_day(self) -> bool:
        """اگر روز عوض شد، محدودیت‌ها را تازه کن. خروجی: آیا عوض شد؟"""
        today = self._today()
        if self.state.day == today:
            return False
        self.state.day = today
        self.state.start_of_day_equity = self.state.equity
        self.state.trades_today = 0
        self.state.halted = False
        self.state.halt_reason = ""
        self.save()
        return True

    # ---------- ثبت ----------
    def mark(self, equity: float) -> None:
        self.state.equity = float(equity)
        # یک مارک بد نباید سقف را برای همیشه بالا ببرد (kill switch را قفل می‌کند).
        try:
            from ..core.killswitch import peak_allows
        except Exception:  # pragma: no cover - import guard only
            peak_allows = lambda peak, eq: True  # noqa: E731
        if peak_allows(self.state.peak_equity, self.state.equity):
            self.state.peak_equity = max(self.state.peak_equity, float(equity))

    def note_trade_opened(self, ts: float) -> None:
        self.state.trades_today += 1
        self.state.last_trade_ts = ts

    def add_closed(self, trade: ClosedTrade) -> None:
        self.state.closed.append(trade)
        if len(self.state.closed) > 500:
            self.state.closed = self.state.closed[-500:]
        with self.trades_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(asdict(trade), ensure_ascii=False) + "\n")

    def halt(self, reason: str) -> None:
        self.state.halted = True
        self.state.halt_reason = reason
        self.save()

    def snapshot(self) -> dict:
        st = self.state
        return {
            "equity": round(st.equity, 4),
            "start_of_day_equity": round(st.start_of_day_equity, 4),
            "peak": round(st.peak_equity, 4),
            "daily_loss": round(st.daily_loss(), 6),
            "drawdown": round(st.total_drawdown(), 6),
            "trades_today": st.trades_today,
            "max_trades_day": self.cfg.max_trades_day,
            "halted": st.halted,
            "halt_reason": st.halt_reason,
            "cycles": st.cycles,
            "closed_trades": len(st.closed),
            "expectancy_r": round(st.expectancy_r(), 4),
            "win_rate": round(st.win_rate(), 4),
            "profit_factor": (round(st.profit_factor(), 3)
                              if st.profit_factor() != float("inf") else "∞"),
            "open": self._open_payload(),
            "open_positions": ([dict(p) for p in self._open.values()]
                               if self._open else []),
            "updated": st.updated,
        }

    def set_open(self, pos: Optional[dict]) -> None:
        if pos is None:
            self._open = None
            return
        if not isinstance(pos, dict) or not pos:
            self._open = None
            return
        if not isinstance(self._open, OpenPositions):
            self._open = OpenPositions()
        if self._is_single_position(pos):
            sym = str(pos.get("symbol") or "")
            if sym:
                self._open[sym] = pos
            return
        # A symbol-keyed mapping: merge each position into the book.
        for sym, item in pos.items():
            if not isinstance(item, dict):
                continue
            key = str(item.get("symbol") or sym or "")
            if key:
                item.setdefault("symbol", key)
                self._open[key] = item
        if not self._open:
            self._open = None