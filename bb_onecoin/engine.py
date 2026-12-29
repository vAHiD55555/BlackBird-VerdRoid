"""One-coin paper engine core.

One symbol (BTCUSDT perpetual), one position at a time, one ledger.
Every fill pays the full round-trip cost (22 bp by default, split evenly
between entry and exit). A position closes exactly once; the close removes
the position and appends one journal line while holding the ledger lock.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import math
import os
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterator, Optional

SYMBOL = "BTCUSDT"
STATE_FILE = "live_state.json"
JOURNAL_FILE = "trades.jsonl"
SNAPSHOT_FILE = "equity_snapshots.jsonl"
EVENTS_FILE = "events.jsonl"
HALT_FILE = "HALT"
LOCK_FILE = ".ledger.lock"


class OneCoinError(Exception):
    """Base error for the one-coin core."""


class OnePositionError(OneCoinError):
    """Raised when a second position is opened while one is still open."""


class AlreadyClosedError(OneCoinError):
    """Raised when a close is attempted on a position that is already closed."""


class DoubleCloseError(AlreadyClosedError):
    """Raised when a trade id would appear twice in the journal."""


class HaltError(OneCoinError):
    """Raised when an action is blocked by an HALT file."""


class EntryRejected(OneCoinError):
    """Raised when an entry breaks the entry rules."""


class StopMoveError(OneCoinError):
    """Raised when a stop move would move the stop against the trade."""


@dataclass
class OneCoinConfig:
    symbol: str = SYMBOL
    mode: str = "paper"
    initial_balance: float = 10_000.0
    risk_per_trade: float = 0.01       # at most 1% of equity per trade
    max_stop_pct: float = 0.01         # stop distance at most 1% of price
    min_rr_after_fees: float = 1.5     # R/R after fees must be >= 1.5
    cost_bp: float = 22.0              # round-trip taker fee + slippage (bp)
    daily_loss_cap: float = 0.02       # block new entries at -2% on the day
    max_drawdown: float = 0.06         # kill switch at -6% from peak
    spool_dir: str = "var/onecoin"

    def validate(self) -> None:
        if self.mode != "paper":
            raise OneCoinError("one-coin core is paper mode only")
        if self.symbol != SYMBOL:
            raise OneCoinError(f"one-coin core trades only {SYMBOL}")
        if self.cost_bp < 22.0:
            raise OneCoinError("cost_bp must be at least 22 bp (round trip)")
        if not (0 < self.risk_per_trade <= 0.01):
            raise OneCoinError("risk_per_trade must be in (0, 0.01]")
        if not (0 < self.max_stop_pct <= 0.01):
            raise OneCoinError("max_stop_pct must be in (0, 0.01]")
        if self.min_rr_after_fees < 1.5:
            raise OneCoinError("min_rr_after_fees must be at least 1.5")
        if self.initial_balance <= 0:
            raise OneCoinError("initial_balance must be positive")

    @property
    def side_fee_rate(self) -> float:
        """Fee + slippage rate for one side (half of the round-trip cost)."""
        return (self.cost_bp / 2.0) / 10_000.0


def entry_fee(qty: float, price: float, cfg: OneCoinConfig) -> float:
    return abs(qty) * abs(price) * cfg.side_fee_rate


def exit_fee(qty: float, price: float, cfg: OneCoinConfig) -> float:
    return abs(qty) * abs(price) * cfg.side_fee_rate


def net_pnl(side: str, qty: float, entry_price: float, exit_price: float,
            fee_entry: float, fee_exit: float) -> tuple[float, float]:
    """Return (gross_pnl, net_pnl) for a closed position."""
    if side == "long":
        gross = (exit_price - entry_price) * qty
    elif side == "short":
        gross = (entry_price - exit_price) * qty
    else:
        raise OneCoinError(f"bad side {side!r}")
    return gross, gross - fee_entry - fee_exit


def calc_drawdown(equity: float, peak_equity: float) -> tuple[float, float]:
    """Return (new_peak, drawdown) with drawdown = equity/peak - 1 (never > 0).

    The peak is lifted first when equity makes a new high, so a stale peak
    can never produce a positive or bogus drawdown number.
    """
    if not (math.isfinite(equity) and math.isfinite(peak_equity)):
        raise OneCoinError("equity and peak must be finite")
    if equity <= 0:
        raise OneCoinError("equity must be positive")
    if peak_equity <= 0:
        peak_equity = equity
    peak = max(peak_equity, equity)
    dd = equity / peak - 1.0
    if dd > 0:
        dd = 0.0
    return peak, dd


def validate_entry(side: str, entry_price: float, stop_price: float,
                   target_price: float, equity: float, cfg: OneCoinConfig
                   ) -> tuple[float, float, dict[str, float]]:
    """Validate an entry against the rules and return (qty, risk_amount, metrics).

    Rules: stop distance <= 1% of price, risk <= 1% of equity, the move to
    target covers the fees, and net R/R (after fees) >= min_rr_after_fees.
    Raises EntryRejected on any violation.
    """
    if side not in ("long", "short"):
        raise EntryRejected("side must be long or short")
    for name, val in (("entry", entry_price), ("stop", stop_price),
                      ("target", target_price), ("equity", equity)):
        if not (isinstance(val, (int, float)) and math.isfinite(val) and val > 0):
            raise EntryRejected(f"{name} must be a positive finite number")
    if side == "long":
        if not (stop_price < entry_price < target_price):
            raise EntryRejected("long needs stop < entry < target")
        stop_dist = entry_price - stop_price
        reward_dist = target_price - entry_price
    else:
        if not (target_price < entry_price < stop_price):
            raise EntryRejected("short needs target < entry < stop")
        stop_dist = stop_price - entry_price
        reward_dist = entry_price - target_price

    stop_pct = stop_dist / entry_price
    if stop_pct > cfg.max_stop_pct + 1e-12:
        raise EntryRejected(
            f"stop distance {stop_pct:.4%} exceeds {cfg.max_stop_pct:.2%} of price")

    risk_budget = equity * cfg.risk_per_trade
    qty = risk_budget / stop_dist
    risk_amount = qty * stop_dist
    if risk_amount > equity * cfg.risk_per_trade + 1e-9:
        raise EntryRejected("risk per trade exceeds 1% of equity")
    if qty <= 0:
        raise EntryRejected("qty must be positive")

    fees = entry_fee(qty, entry_price, cfg) + exit_fee(qty, target_price, cfg)
    gross_reward = qty * reward_dist
    gross_risk = qty * stop_dist
    if gross_reward <= fees:
        raise EntryRejected("move to target does not cover fees")
    rr_after_fees = (gross_reward - fees) / (gross_risk + fees)
    if rr_after_fees < cfg.min_rr_after_fees - 1e-9:
        raise EntryRejected(
            f"R/R after fees {rr_after_fees:.3f} < {cfg.min_rr_after_fees:.2f}")

    metrics = {
        "stop_pct": stop_pct,
        "stop_dist": stop_dist,
        "reward_dist": reward_dist,
        "gross_risk": gross_risk,
        "gross_reward": gross_reward,
        "fees_est": fees,
        "rr_after_fees": rr_after_fees,
        "risk_amount": risk_amount,
    }
    return qty, risk_amount, metrics


@dataclass
class Position:
    id: str
    symbol: str
    side: str
    qty: float
    entry_price: float
    stop: float
    target: float
    opened_at: float
    entry_fee: float
    risk_amount: float
    status: str = "open"
    closed_at: Optional[float] = None
    exit_price: Optional[float] = None
    exit_fee: Optional[float] = None
    fee_total: Optional[float] = None
    gross_pnl: Optional[float] = None
    pnl: Optional[float] = None
    exit_reason: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Position":
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})


class Ledger:
    """Single-position ledger with atomic close + journal write."""

    def __init__(self, spool_dir: str | Path | None = None,
                 cfg: OneCoinConfig | None = None,
                 initial_balance: float | None = None):
        self.cfg = cfg or OneCoinConfig()
        if spool_dir is not None:
            self.cfg.spool_dir = str(spool_dir)
        if initial_balance is not None:
            self.cfg.initial_balance = float(initial_balance)
        self.cfg.validate()
        self.dir = Path(self.cfg.spool_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._lock_depth = 0
        self._lock_fh: list[Any] = []
        self._lock_path = self.dir / LOCK_FILE
        self._journal_ids: set[str] = set()
        self._load_or_init()

    # ---------- locking ----------
    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        # Reentrant: flock is per open file description, so nested calls from
        # the same thread must not take a second lock on a new descriptor.
        with self._lock:
            if self._lock_depth == 0:
                fh = open(self._lock_path, "a+", encoding="utf-8")
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                self._lock_fh.append(fh)
            self._lock_depth += 1
            try:
                yield
            finally:
                self._lock_depth -= 1
                if self._lock_depth == 0:
                    fh = self._lock_fh.pop()
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                    finally:
                        fh.close()

    # ---------- paths ----------
    @property
    def state_path(self) -> Path:
        return self.dir / STATE_FILE

    @property
    def journal_path(self) -> Path:
        return self.dir / JOURNAL_FILE

    @property
    def snapshot_path(self) -> Path:
        return self.dir / SNAPSHOT_FILE

    @property
    def events_path(self) -> Path:
        return self.dir / EVENTS_FILE

    @property
    def halt_path(self) -> Path:
        return self.dir / HALT_FILE

    # ---------- low-level file helpers ----------
    def _atomic_write_json(self, path: Path, payload: dict[str, Any]) -> None:
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def _append_jsonl(self, path: Path, record: dict[str, Any]) -> None:
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())

    @staticmethod
    def _read_json(path: Path) -> Optional[dict[str, Any]]:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    @staticmethod
    def _read_jsonl(path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    # ---------- init / recovery ----------
    def _load_or_init(self) -> None:
        with self._locked():
            journal = self._read_jsonl(self.journal_path)
            self._journal_ids = {str(r.get("id")) for r in journal if r.get("id")}
            sum_pnl = sum(float(r.get("pnl", 0.0)) for r in journal)
            expected_equity = self.cfg.initial_balance + sum_pnl

            state = self._read_json(self.state_path)
            if state is None:
                state = {
                    "symbol": self.cfg.symbol,
                    "mode": self.cfg.mode,
                    "initial_balance": self.cfg.initial_balance,
                    "equity": expected_equity,
                    "peak_equity": max(self.cfg.initial_balance, expected_equity),
                    "day": self._utc_day(time.time()),
                    "day_start_equity": expected_equity,
                    "position": None,
                    "next_id": len(journal) + 1,
                }
            else:
                # Repair equity from the journal so the invariant always holds.
                if abs(float(state.get("equity", 0.0)) - expected_equity) > 1e-6:
                    state["equity"] = expected_equity
                pos = state.get("position")
                if pos and str(pos.get("id")) in self._journal_ids:
                    # Crash between journal append and state write: trade is
                    # already closed in the journal, so drop the open copy.
                    state["position"] = None
                peak = max(float(state.get("peak_equity", expected_equity)),
                           expected_equity)
                state["peak_equity"] = peak
                state.setdefault("day", self._utc_day(time.time()))
                state.setdefault("day_start_equity", expected_equity)
                state.setdefault("next_id", len(journal) + 1)
            self.state: dict[str, Any] = state
            self._save_state_unlocked()

    def _save_state_unlocked(self) -> None:
        self._atomic_write_json(self.state_path, self.state)

    @staticmethod
    def _utc_day(ts: float) -> str:
        return time.strftime("%Y-%m-%d", time.gmtime(ts))

    # ---------- public views ----------
    @property
    def equity(self) -> float:
        return float(self.state["equity"])

    @property
    def peak_equity(self) -> float:
        return float(self.state["peak_equity"])

    @property
    def position(self) -> Optional[Position]:
        pos = self.state.get("position")
        return Position.from_dict(pos) if pos else None

    def is_halted(self) -> bool:
        return self.halt_path.exists()

    def halt_info(self) -> Optional[dict[str, Any]]:
        if not self.halt_path.exists():
            return None
        info = self._read_json(self.halt_path)
        return info if info is not None else {"reason": "unknown"}

    def write_halt(self, reason: str, ts: float | None = None) -> dict[str, Any]:
        info = {
            "reason": reason,
            "ts": ts if ts is not None else time.time(),
            "equity": self.equity,
            "peak_equity": self.peak_equity,
        }
        with self._locked():
            if not self.halt_path.exists():
                self._atomic_write_json(self.halt_path, info)
            self._append_jsonl(self.events_path, {"event": "halt_written", **info})
        return info

    def log_event(self, event: str, **fields: Any) -> None:
        with self._locked():
            self._append_jsonl(self.events_path,
                               {"event": event, "ts": time.time(), **fields})

    def honour_halt(self) -> dict[str, Any]:
        """Log that a HALT file exists and block trading. Never deletes HALT."""
        info = self.halt_info() or {"reason": "unknown"}
        record = {"event": "halt_honoured", "ts": time.time(), **info}
        with self._locked():
            self._append_jsonl(self.events_path, record)
        return record

    # ---------- open ----------
    def open_position(self, side: str, entry_price: float, stop_price: float,
                      target_price: float, ts: float | None = None,
                      pos_id: str | None = None) -> Position:
        with self._locked():
            if self.is_halted():
                info = self.honour_halt()
                raise HaltError(f"HALT active: {info.get('reason')}")
            if self.position is not None:
                raise OnePositionError("only one position at a time")
            self._roll_day_unlocked(ts if ts is not None else time.time())
            self._check_daily_loss_unlocked()

            equity = self.equity
            qty, risk_amount, _metrics = validate_entry(
                side, entry_price, stop_price, target_price, equity, self.cfg)
            fee = entry_fee(qty, entry_price, self.cfg)
            if fee <= 0:
                raise OneCoinError("entry fee must be positive on a real fill")

            pid = pos_id or f"{self.cfg.symbol}-{int(self.state.get('next_id', 1)):06d}"
            if pid in self._journal_ids:
                raise DoubleCloseError(f"trade id {pid} already in journal")
            self.state["next_id"] = int(self.state.get("next_id", 1)) + 1
            pos = Position(
                id=pid, symbol=self.cfg.symbol, side=side, qty=qty,
                entry_price=float(entry_price), stop=float(stop_price),
                target=float(target_price),
                opened_at=ts if ts is not None else time.time(),
                entry_fee=fee, risk_amount=risk_amount,
            )
            self.state["position"] = pos.to_dict()
            self._append_jsonl(self.events_path, {
                "event": "opened", "ts": pos.opened_at, "id": pid,
                "side": side, "qty": qty, "entry_price": entry_price,
                "stop": stop_price, "target": target_price,
                "fee_entry": fee, "risk_amount": risk_amount,
            })
            self._save_state_unlocked()
            return pos

    # ---------- stop management ----------
    def move_stop(self, new_stop: float, mark_price: float | None = None) -> Position:
        """Move a stop only in the direction of the trade (never against it)."""
        with self._locked():
            pos = self.position
            if pos is None:
                raise OnePositionError("no open position")
            if not (math.isfinite(new_stop) and new_stop > 0):
                raise StopMoveError("stop must be positive")
            if pos.side == "long":
                if new_stop < pos.stop:
                    raise StopMoveError("cannot move a long stop down")
                if mark_price is not None and new_stop >= mark_price:
                    raise StopMoveError("long stop must stay below the market")
            else:
                if new_stop > pos.stop:
                    raise StopMoveError("cannot move a short stop up")
                if mark_price is not None and new_stop <= mark_price:
                    raise StopMoveError("short stop must stay above the market")
            pos.stop = float(new_stop)
            self.state["position"] = pos.to_dict()
            self._save_state_unlocked()
            return pos

    # ---------- close ----------
    def close_position(self, exit_price: float, reason: str = "manual",
                       ts: float | None = None,
                       pos_id: str | None = None) -> dict[str, Any]:
        """Close the open position exactly once and remove it atomically."""
        with self._locked():
            if pos_id is not None and str(pos_id) in self._journal_ids:
                raise DoubleCloseError(f"trade id {pos_id} already in journal")
            pos = self.position
            if pos is None:
                raise OnePositionError("no open position")
            if pos.status != "open" or pos.closed_at is not None:
                raise AlreadyClosedError(f"position {pos.id} is already closed")
            if pos.id in self._journal_ids:
                raise DoubleCloseError(f"trade id {pos.id} already in journal")
            if not (math.isfinite(exit_price) and exit_price > 0):
                raise OneCoinError("exit price must be positive")
            close_ts = ts if ts is not None else time.time()

            fee_exit = exit_fee(pos.qty, exit_price, self.cfg)
            if pos.entry_fee <= 0 or fee_exit <= 0:
                raise OneCoinError("fees must be positive on every real fill")
            gross, pnl = net_pnl(pos.side, pos.qty, pos.entry_price, exit_price,
                                 pos.entry_fee, fee_exit)
            fee_total = pos.entry_fee + fee_exit

            equity_after = self.equity + pnl
            peak_after, dd_after = calc_drawdown(equity_after, self.peak_equity)

            record: dict[str, Any] = {
                "id": pos.id,
                "symbol": pos.symbol,
                "side": pos.side,
                "qty": pos.qty,
                "entry_price": pos.entry_price,
                "stop": pos.stop,
                "target": pos.target,
                "entry_ts": pos.opened_at,
                "exit_ts": close_ts,
                "exit_price": float(exit_price),
                "exit_reason": reason,
                "fee_entry": pos.entry_fee,
                "fee_exit": fee_exit,
                "fee_total": fee_total,
                "gross_pnl": gross,
                "pnl": pnl,
                "equity_after": equity_after,
                "peak_equity_after": peak_after,
                "drawdown_after": dd_after,
            }
            # Journal line first (fsync), then remove the position from state.
            # Both happen under the ledger lock; the id check above guarantees
            # this trade id can never appear twice in trades.jsonl.
            self._append_jsonl(self.journal_path, record)
            self._journal_ids.add(pos.id)
            self.state["position"] = None
            self.state["equity"] = equity_after
            self.state["peak_equity"] = peak_after
            self._save_state_unlocked()

            if dd_after <= -self.cfg.max_drawdown:
                self.write_halt(f"max_drawdown {dd_after:.4%}")
            return record

    # ---------- equity / drawdown / snapshots ----------
    def _roll_day_unlocked(self, ts: float) -> None:
        day = self._utc_day(ts)
        if day != self.state.get("day"):
            self.state["day"] = day
            self.state["day_start_equity"] = self.equity
            self._save_state_unlocked()

    def _check_daily_loss_unlocked(self) -> None:
        day_start = float(self.state.get("day_start_equity", self.cfg.initial_balance))
        if day_start <= 0:
            return
        loss = self.equity / day_start - 1.0
        if loss <= -self.cfg.daily_loss_cap:
            self._append_jsonl(self.events_path, {
                "event": "daily_loss_cap_block", "ts": time.time(),
                "equity": self.equity, "day_start_equity": day_start,
                "loss": loss,
            })
            raise EntryRejected(
                f"daily loss {loss:.4%} reached cap {-self.cfg.daily_loss_cap:.2%}")

    def unrealized_pnl(self, mark_price: float) -> float:
        pos = self.position
        if pos is None:
            return 0.0
        if pos.side == "long":
            return (mark_price - pos.entry_price) * pos.qty
        return (pos.entry_price - mark_price) * pos.qty

    def mark(self, mark_price: float, ts: float | None = None,
             stop_out_blocked: bool = False) -> dict[str, Any]:
        """Mark to market, lift the peak if equity makes a new high, check HALT.

        The realized equity stays equal to initial balance + sum of closed net
        pnl. Total equity adds open unrealized PnL for drawdown and kill-switch
        math.
        """
        with self._locked():
            if not (math.isfinite(mark_price) and mark_price > 0):
                raise OneCoinError("mark price must be positive")
            unreal = self.unrealized_pnl(mark_price)
            realized = self.equity
            total = realized + unreal
            peak_after, dd_after = calc_drawdown(max(total, 0.0) if total > 0 else 1e-9,
                                                 self.peak_equity)
            self.state["peak_equity"] = peak_after
            self._save_state_unlocked()
            out = {
                "ts": ts if ts is not None else time.time(),
                "mark_price": mark_price,
                "equity": realized,
                "unrealized_pnl": unreal,
                "total_equity": total,
                "peak_equity": peak_after,
                "drawdown": dd_after,
                "halted": self.is_halted(),
            }
            if dd_after <= -self.cfg.max_drawdown:
                if not self.is_halted():
                    self.write_halt(f"max_drawdown {dd_after:.4%}")
                out["halted"] = True
            return out

    def snapshot(self, mark_price: float | None = None,
                 ts: float | None = None) -> dict[str, Any]:
        with self._locked():
            if mark_price is not None:
                info = self.mark(mark_price, ts=ts)
            else:
                realized = self.equity
                total = realized
                peak_after, dd_after = calc_drawdown(total, self.peak_equity)
                self.state["peak_equity"] = peak_after
                self._save_state_unlocked()
                info = {
                    "ts": ts if ts is not None else time.time(),
                    "mark_price": None,
                    "equity": realized,
                    "unrealized_pnl": 0.0,
                    "total_equity": total,
                    "peak_equity": peak_after,
                    "drawdown": dd_after,
                    "halted": self.is_halted(),
                }
            rec = {
                "ts": info["ts"],
                "equity": info["equity"],
                "unrealized_pnl": info["unrealized_pnl"],
                "total_equity": info["total_equity"],
                "peak_equity": info["peak_equity"],
                "drawdown": info["drawdown"],
                "halted": info["halted"],
            }
            self._append_jsonl(self.snapshot_path, rec)
            return rec

    # ---------- verification ----------
    def verify_equity(self) -> dict[str, Any]:
        """Check equity == initial balance + sum of closed net pnl in the journal."""
        with self._locked():
            journal = self._read_jsonl(self.journal_path)
            ids = [str(r.get("id")) for r in journal]
            duplicates = sorted({i for i in ids if ids.count(i) > 1})
            sum_pnl = sum(float(r.get("pnl", 0.0)) for r in journal)
            computed = self.cfg.initial_balance + sum_pnl
            recorded = self.equity
            ok = (abs(computed - recorded) <= 1e-6 and not duplicates
                  and all(float(r.get("fee_entry", 0.0)) > 0
                          and float(r.get("fee_exit", 0.0)) > 0 for r in journal))
            return {
                "ok": ok,
                "computed_equity": computed,
                "recorded_equity": recorded,
                "sum_closed_pnl": sum_pnl,
                "trades": len(journal),
                "duplicate_ids": duplicates,
            }

    def reconcile(self) -> dict[str, Any]:
        """Repair state from the journal (used after a crash)."""
        with self._locked():
            journal = self._read_jsonl(self.journal_path)
            ids = [str(r.get("id")) for r in journal]
            if len(ids) != len(set(ids)):
                raise DoubleCloseError("journal contains duplicate trade ids")
            self._journal_ids = set(ids)
            sum_pnl = sum(float(r.get("pnl", 0.0)) for r in journal)
            equity = self.cfg.initial_balance + sum_pnl
            self.state["equity"] = equity
            pos = self.state.get("position")
            if pos and str(pos.get("id")) in self._journal_ids:
                self.state["position"] = None
            self.state["peak_equity"] = max(self.peak_equity, equity)
            self._save_state_unlocked()
            return self.verify_equity()


def position_from_state(state: dict[str, Any]) -> Optional[Position]:
    pos = state.get("position")
    return Position.from_dict(pos) if pos else None


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def run_cycle(ledger: Ledger, strategy_fn, candle: Any,
              ts: float | None = None) -> dict[str, Any]:
    """Run one paper cycle on one closed candle.

    Honours HALT, manages stop/target on the candle, checks risk guards, and
    asks strategy_fn for a new signal only when flat. The strategy returns
    None or a dict {side, entry, stop, target}.
    """
    now = ts if ts is not None else float(getattr(candle, "ts", time.time()))
    high = float(candle.high)
    low = float(candle.low)
    close = float(candle.close)

    if ledger.is_halted():
        rec = ledger.honour_halt()
        ledger.snapshot(close, ts=now)
        return {"action": "halted", "halt": rec, "opened": False, "closed": False}

    with ledger._locked():
        ledger._roll_day_unlocked(now)

    out: dict[str, Any] = {"action": "none", "opened": False, "closed": False,
                           "close": None, "position_id": None}
    bar_open = float(getattr(candle, "open", close))

    # 1) Manage the open position: stop is checked before target (conservative).
    pos = ledger.position
    if pos is not None:
        out["position_id"] = pos.id
        exit_price = None
        reason = None
        if pos.side == "long":
            if low <= pos.stop:
                # A gap below the stop fills at the open, not at the stop.
                exit_price = bar_open if bar_open <= pos.stop else pos.stop
                reason = "stop_loss"
            elif high >= pos.target:
                exit_price = bar_open if bar_open >= pos.target else pos.target
                reason = "target"
        else:
            if high >= pos.stop:
                exit_price = bar_open if bar_open >= pos.stop else pos.stop
                reason = "stop_loss"
            elif low <= pos.target:
                exit_price = bar_open if bar_open <= pos.target else pos.target
                reason = "target"
        if exit_price is not None:
            rec = ledger.close_position(exit_price, reason=reason, ts=now)
            out.update({"action": "closed", "closed": True, "close": rec})
            if ledger.is_halted():
                ledger.honour_halt()
                ledger.snapshot(close, ts=now)
                out["action"] = "closed_and_halted"
                return out
            pos = None

    # 2) Risk guards and optional new entry when flat.
    if ledger.position is None:
        try:
            ledger._check_daily_loss_unlocked()
            signal = strategy_fn(candle)
            if signal:
                entry = float(signal.get("entry", close))
                stop = float(signal["stop"])
                target = float(signal["target"])
                pos = ledger.open_position(signal["side"], entry, stop, target,
                                           ts=now)
                out.update({"opened": True, "position_id": pos.id,
                            "action": "opened" if out["action"] == "none"
                            else out["action"]})
        except (EntryRejected, HaltError) as exc:
            out["rejected"] = str(exc)
            ledger.log_event("entry_rejected", reason=str(exc))
            if isinstance(exc, HaltError):
                out["action"] = "halted"

    ledger.snapshot(close, ts=now)
    return out
