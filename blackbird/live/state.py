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
    r_multiple: Optional[float]
    pnl: Optional[float]
    fee: Optional[float]
    reason: str
    funding: Optional[float] = None
    accounting_complete: bool = False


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

    def _accounted(self) -> list[ClosedTrade]:
        return [t for t in self.closed
                if t.accounting_complete and t.pnl is not None
                and t.r_multiple is not None and t.funding is not None]

    def expectancy_r(self) -> float:
        rows = self._accounted()
        return sum(float(t.r_multiple) for t in rows) / len(rows) if rows else 0.0

    def win_rate(self) -> float:
        rows = self._accounted()
        return (sum(1 for t in rows if float(t.pnl) > 0) / len(rows)) if rows else 0.0

    def profit_factor(self) -> float:
        rows = self._accounted()
        gains = sum(float(t.pnl) for t in rows if float(t.pnl) > 0)
        losses = -sum(float(t.pnl) for t in rows if float(t.pnl) < 0)
        if losses <= 0:
            return float("inf") if gains > 0 else 0.0
        return gains / losses


class Store:
    """خواندن/نوشتن اتمیک وضعیت زنده."""

    def __init__(self, cfg: LiveConfig) -> None:
        self.cfg = cfg
        self.path = cfg.var_dir / "live_state.json"
        self.trades_path = cfg.var_dir / "trades.jsonl"
        self._open: Optional[dict] = None
        self.state = self._load()

    # ---------- پایه ----------
    def _today(self) -> str:
        return time.strftime("%Y-%m-%d", time.gmtime())

    def _default(self) -> LiveState:
        return LiveState(equity=self.cfg.balance, day=self._today(),
                         start_of_day_equity=self.cfg.balance,
                         peak_equity=self.cfg.balance)

    def _load(self) -> LiveState:
        if not self.path.exists():
            return self._default()
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(d, dict):
                raise ValueError("state root must be an object")
            required = {"equity", "day", "start_of_day_equity", "peak_equity",
                        "trades_today", "last_trade_ts", "halted", "halt_reason",
                        "cycles", "closed", "open"}
            if not required.issubset(d):
                raise ValueError("required live state fields are missing")
            closed_data = d.get("closed")
            op = d.get("open")
            if not isinstance(closed_data, list) or (op is not None and not isinstance(op, dict)):
                raise ValueError("invalid open/closed state shape")
            if any(not isinstance(t, dict) for t in closed_data):
                raise ValueError("invalid closed trade record")
            closed = [ClosedTrade(**t) for t in closed_data]
            self._open = dict(op) if isinstance(op, dict) else None
            st = LiveState(
                equity=float(d.get("equity", self.cfg.balance)),
                day=str(d.get("day", self._today())),
                start_of_day_equity=float(d.get("start_of_day_equity",
                                                self.cfg.balance)),
                peak_equity=float(d.get("peak_equity", self.cfg.balance)),
                trades_today=int(d.get("trades_today", 0)),
                last_trade_ts=float(d.get("last_trade_ts", 0.0)),
                halted=bool(d.get("halted", False)),
                halt_reason=str(d.get("halt_reason", "")),
                cycles=int(d.get("cycles", 0)),
                closed=closed,
            )
            return st
        except (json.JSONDecodeError, OSError, ValueError, TypeError) as exc:
            raise RuntimeError("Live state is corrupt; refusing to reset equity, positions, or halt state.") from exc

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

    def add_closed(self, trade: ClosedTrade) -> None:
        self.state.closed.append(trade)
        if len(self.state.closed) > 500:
            self.state.closed = self.state.closed[-500:]
        with self.trades_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(asdict(trade), ensure_ascii=False) + "\n")
        from .journal import DiskJournal
        DiskJournal(self.cfg, "ledger").append("closed_trade", asdict(trade))
        self.save()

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
            "accounting_complete_trades": len(st._accounted()),
            "accounting_incomplete_trades": len(st.closed) - len(st._accounted()),
            "expectancy_r": round(st.expectancy_r(), 4),
            "win_rate": round(st.win_rate(), 4),
            "profit_factor": (round(st.profit_factor(), 3)
                              if st.profit_factor() != float("inf") else "∞"),
            "open": self._open,
            "updated": st.updated,
        }

    def set_open(self, pos: Optional[dict]) -> None:
        self._open = pos
        self.save()