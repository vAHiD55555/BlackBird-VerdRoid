"""حالت پایدار (Store) — سرمایه، روز، معاملات و امید ریاضی.

همه‌چیز اتمیک روی دیسک نوشته می‌شود تا سه هسته و ری‌استارت‌ها
همیشه یک منبع حقیقت داشته باشند.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List, Optional

from .config import LiveConfig
from .instruments import infer_market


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
        """Signed drawdown from peak: equity / peak - 1."""
        peak = max(1e-9, self.peak_equity)
        return (self.equity / peak) - 1.0

    def drawdown_loss(self) -> float:
        """Positive loss fraction below peak (0 when at a new high)."""
        return max(0.0, -self.total_drawdown())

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

    _CLOSE_LOCK = threading.RLock()

    def __init__(self, cfg: LiveConfig) -> None:
        self.cfg = cfg
        # Forex paper gets its own ledger; crypto keeps the original names.
        self.is_forex = infer_market(getattr(cfg, "symbol", "")) == "forex"
        suffix = "_forex" if self.is_forex else ""
        self.path = cfg.var_dir / f"live_state{suffix}.json"
        self.trades_path = cfg.var_dir / f"trades{suffix}.jsonl"
        self._open: Optional[dict] = None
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
            op = d.get("open")
            self._open = dict(op) if isinstance(op, dict) else None
            start = self._start_equity()
            equity = float(d.get("equity", start))
            stored_peak = float(d.get("peak_equity", start))
            st = LiveState(
                equity=equity,
                day=str(d.get("day", self._today())),
                start_of_day_equity=float(d.get("start_of_day_equity", start)),
                peak_equity=max(stored_peak, equity),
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
            "open": self._open,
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
        self.state.peak_equity = max(self.state.peak_equity, float(equity))

    def note_trade_opened(self, ts: float) -> None:
        self.state.trades_today += 1
        self.state.last_trade_ts = ts

    def _closed_ids_on_disk(self) -> set[str]:
        """All trade ids already present in trades.jsonl (bounded memory per call)."""
        ids: set[str] = set()
        try:
            if not self.trades_path.exists():
                return ids
            with self.trades_path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except (ValueError, json.JSONDecodeError):
                        continue
                    if isinstance(rec, dict) and rec.get("id") is not None:
                        ids.add(str(rec.get("id")))
        except OSError:
            pass
        return ids

    def has_closed_id(self, trade_id: str) -> bool:
        tid = str(trade_id)
        if any(str(getattr(t, "id", "")) == tid for t in self.state.closed):
            return True
        return tid in self._closed_ids_on_disk()

    def add_closed(self, trade: ClosedTrade) -> bool:
        """Append a closed trade at most once (idempotent by id)."""
        with self._CLOSE_LOCK:
            if self.has_closed_id(trade.id):
                return False
            self.state.closed.append(trade)
            if len(self.state.closed) > 500:
                self.state.closed = self.state.closed[-500:]
            self.trades_path.parent.mkdir(parents=True, exist_ok=True)
            with self.trades_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(asdict(trade), ensure_ascii=False) + "\n")
            return True

    def record_close_once(self, trade: ClosedTrade) -> bool:
        """Atomically clear the open position and append the closed trade once.

        The state file is written once with open=None and the new closed trade,
        so a restart can never see the position as still open.
        """
        with self._CLOSE_LOCK:
            op = self._open
            if isinstance(op, dict) and op.get("id") is not None:
                if str(op.get("id")) != str(trade.id):
                    return False
            if self.has_closed_id(trade.id):
                self._open = None
                self.save()
                return False
            self._open = None
            self.state.closed.append(trade)
            if len(self.state.closed) > 500:
                self.state.closed = self.state.closed[-500:]
            self.trades_path.parent.mkdir(parents=True, exist_ok=True)
            with self.trades_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(asdict(trade), ensure_ascii=False) + "\n")
            self.save()
            return True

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
            "open": self._open,
            "updated": st.updated,
        }

    def set_open(self, pos: Optional[dict]) -> None:
        self._open = pos