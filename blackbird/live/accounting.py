"""Accounting ledger and two-source reconciliation for BlackBird (paper only).

The ledger is an append-persisted JSONL file under ``var/ledger.jsonl``.  It is
seeded idempotently from the existing trade history and optional cash-movement
records, so the accounting view survives restarts and never invents numbers.

Two independent sources are compared:
  A) Core account state from ``/api/overview`` (``account``).
  B) Recomputation from the ledger: initial + realized - fees + unrealized
     (plus deposits/withdrawals/funding when present).

A mismatch is always reported; it is never hidden or rounded away.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Optional

from .performance_data import _load_trades, _engine_live, _num, _var_dir

TOLERANCE = 0.01


def _iso(ts: Any) -> Optional[str]:
    value = _num(ts)
    if value is None:
        return None
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(value)))
    except (OverflowError, OSError, ValueError):
        return None


def _round(value: Optional[float], digits: int = 6) -> Optional[float]:
    if value is None:
        return None
    return round(float(value), digits)


def _read_json(path: Path) -> Optional[dict]:
    try:
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, json.JSONDecodeError, UnicodeDecodeError):
        return None


def _read_jsonl(path: Path) -> list[dict]:
    out: list[dict] = []
    try:
        if not path.exists():
            return out
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except (ValueError, json.JSONDecodeError):
                    continue
                if isinstance(item, dict) and item.get("id"):
                    out.append(item)
    except OSError:
        pass
    return out


def ledger_path(cfg: Any) -> Path:
    return _var_dir(cfg) / "ledger.jsonl"


def _initial_balance(cfg: Any, account: Optional[dict], broker: Optional[dict]) -> Optional[float]:
    for source in (account or {}, broker or {}, {"cfg": getattr(cfg, "balance", None)}):
        value = _num(source.get("initial_balance") if source is not account else source.get("initial_balance"))
        if value is None:
            value = _num(source.get("cfg"))
        if value is not None:
            return float(value)
    return None


def _trade_fee_info(trade: dict, cfg: Any) -> dict:
    """Return one fee entry amount and an open/close fee split for a trade.

    Older ClosedTrade rows store ``fee=0.0`` because the paper broker already
    deducts the closing fee from ``pnl``.  For those rows we estimate the same
    fee convention the paper broker uses: taker fee on entry, maker fee on exit.
    """
    maker = _num(getattr(cfg, "maker_fee", None))
    taker = _num(getattr(cfg, "taker_fee", None))
    maker = 0.0002 if maker is None else float(maker)
    taker = 0.0006 if taker is None else float(taker)
    qty = _num(trade.get("qty"))
    entry = _num(trade.get("entry"))
    exit_px = _num(trade.get("exit"))
    recorded = _num(trade.get("fee"))
    open_est = abs(qty) * abs(entry) * taker if qty is not None and entry is not None else None
    close_est = abs(qty) * abs(exit_px) * maker if qty is not None and exit_px is not None else None
    if recorded is not None and recorded > 0:
        fee = float(recorded)
        close_fee = close_est if close_est is not None else None
        open_fee = max(0.0, fee - close_fee) if close_fee is not None else None
        if open_fee is None:
            open_fee = fee
        source = "recorded"
    elif open_est is not None and close_est is not None:
        open_fee = float(open_est)
        close_fee = float(close_est)
        fee = open_fee + close_fee
        source = "estimated"
    else:
        return {"fee": None, "open_fee": None, "close_fee": None, "source": "missing"}
    return {
        "fee": round(fee, 8),
        "open_fee": round(open_fee, 8) if open_fee is not None else None,
        "close_fee": round(close_fee, 8) if close_fee is not None else None,
        "source": source,
    }


def _seed_entries(cfg: Any, account: Optional[dict] = None) -> list[dict]:
    """Build the deterministic seed ledger from trade/cash history."""
    var = _var_dir(cfg)
    broker = _read_json(var / "broker_paper.json") or {}
    initial = _initial_balance(cfg, account, broker)
    entries: list[dict] = []
    if initial is not None:
        entries.append({
            "id": "initial_balance",
            "type": "initial_balance",
            "ts": 0.0,
            "time": _iso(0.0),
            "amount": _round(initial, 8),
            "trade_id": None,
            "symbol": None,
            "side": None,
            "source": "account" if _num((account or {}).get("initial_balance")) is not None
                      else ("broker" if _num(broker.get("initial_balance")) is not None else "config"),
            "note": "موجودی اولیه حساب Paper",
        })

    trades = _load_trades(cfg)
    for idx, trade in enumerate(trades):
        tid = str(trade.get("id") or "").strip() or f"trade-{idx + 1}"
        symbol = trade.get("symbol") or None
        side = trade.get("side") or trade.get("raw_side") or None
        closed_ts = _num(trade.get("closed"))
        closed_ts = closed_ts if closed_ts is not None else _num(trade.get("opened"))
        pnl = _num(trade.get("pnl"))
        if pnl is not None:
            entries.append({
                "id": f"trade:{tid}:realized",
                "type": "realized_pnl",
                "ts": closed_ts,
                "time": _iso(closed_ts),
                "amount": _round(pnl, 8),
                "trade_id": tid,
                "symbol": symbol,
                "side": side,
                "qty": _num(trade.get("qty")),
                "entry": _num(trade.get("entry")),
                "exit": _num(trade.get("exit")),
                "source": "trades",
                "note": "سود/زیان محقق‌شده معامله بسته‌شده",
            })
        fee = _trade_fee_info(trade, cfg)
        if fee["fee"] is not None:
            entries.append({
                "id": f"trade:{tid}:fee",
                "type": "fee",
                "ts": closed_ts,
                "time": _iso(closed_ts),
                "amount": _round(-abs(fee["fee"]), 8),
                "trade_id": tid,
                "symbol": symbol,
                "side": side,
                "qty": _num(trade.get("qty")),
                "entry": _num(trade.get("entry")),
                "exit": _num(trade.get("exit")),
                "open_fee": fee["open_fee"],
                "close_fee": fee["close_fee"],
                "fee_source": fee["source"],
                "source": "trades",
                "note": "کارمزد معامله (بر اساس داده ثبت‌شده یا فرمول بروکر Paper)",
            })

    # Optional external cash movements: deposits, withdrawals and funding.
    live = _read_json(var / "live_state.json") or {}
    movements: list[Any] = list(_read_jsonl(var / "cash_movements.jsonl"))
    if isinstance(live.get("cash_movements"), list):
        movements.extend(live["cash_movements"])
    for idx, raw in enumerate(movements):
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("type") or "").strip().lower()
        if kind in ("deposit", "withdrawal", "funding"):
            pass
        elif kind in ("withdraw", "withdrawal_usd"):
            kind = "withdrawal"
        elif kind in ("fund", "funding_fee"):
            kind = "funding"
        else:
            continue
        amount = _num(raw.get("amount"))
        if amount is None:
            continue
        if kind == "withdrawal":
            amount = -abs(amount)
        ts = _num(raw.get("ts") if raw.get("ts") is not None else raw.get("time"))
        mid = str(raw.get("id") or f"cash:{kind}:{idx + 1}").strip()
        entries.append({
            "id": f"cash:{mid}",
            "type": kind,
            "ts": ts,
            "time": _iso(ts),
            "amount": _round(amount, 8),
            "trade_id": raw.get("trade_id") or None,
            "symbol": raw.get("symbol") or None,
            "side": None,
            "source": raw.get("source") or "cash_movements",
            "note": str(raw.get("note") or {
                "deposit": "واریز به حساب",
                "withdrawal": "برداشت از حساب",
                "funding": "هزینه/درآمد فاندینگ",
            }[kind]),
        })
    return entries


def _sync_ledger(cfg: Any, account: Optional[dict] = None) -> tuple[list[dict], Path, bool]:
    """Merge seed entries into var/ledger.jsonl idempotently."""
    path = ledger_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = _read_jsonl(path)
    lock_path = path.with_suffix(".lock")
    lock_fh = None
    try:
        lock_fh = lock_path.open("a+", encoding="utf-8")
        try:
            import fcntl
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        except Exception:
            pass
        # Re-read under the lock so concurrent requests do not duplicate entries.
        existing = _read_jsonl(path)
        by_id: dict[str, dict] = {}
        for item in existing:
            by_id[str(item.get("id"))] = item
        seeds = _seed_entries(cfg, account)
        changed = False
        for entry in seeds:
            eid = str(entry.get("id"))
            if eid not in by_id:
                by_id[eid] = entry
                changed = True
        seeded_ids = {str(e.get("id")) for e in seeds}
        # Keep custom entries that are not part of the deterministic seed.
        combined = [e for e in seeds if str(e.get("id")) in by_id] + [
            e for e in by_id.values() if str(e.get("id")) not in seeded_ids
        ]
        # Preserve initial balance first, then chronological order.
        combined.sort(key=lambda e: (
            0 if e.get("type") == "initial_balance" else 1,
            _num(e.get("ts")) if _num(e.get("ts")) is not None else 0.0,
            str(e.get("id")),
        ))
        if changed or not path.exists() or len(existing) != len(combined):
            tmp = path.with_suffix(".tmp")
            with tmp.open("w", encoding="utf-8") as fh:
                for entry in combined:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            os.replace(tmp, path)
        return combined, path, changed
    except OSError:
        # Fall back to in-memory seed if the var directory is not writable.
        return existing or _seed_entries(cfg, account), path, False
    finally:
        if lock_fh is not None:
            try:
                import fcntl
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                lock_fh.close()
            except Exception:
                pass


def _safe_sum(entries: list[dict], kind: str) -> Optional[float]:
    rows = [e for e in entries if e.get("type") == kind]
    if not rows:
        return 0.0
    values = [_num(e.get("amount")) for e in rows]
    if any(v is None for v in values):
        return None
    return sum(float(v) for v in values)


def _value_or_none(obj: dict, key: str) -> Optional[float]:
    if not isinstance(obj, dict):
        return None
    return _num(obj.get(key))


def _build_reconciliation(entries: list[dict], account: Optional[dict], live: dict,
                          cfg: Any) -> dict:
    account = account if isinstance(account, dict) else {}
    missing: list[str] = []
    seed_entries = [e for e in entries if e.get("type") != "unrealized_pnl"]

    initial = None
    for e in seed_entries:
        if e.get("type") == "initial_balance":
            initial = _num(e.get("amount"))
            break
    if initial is None:
        missing.append("initial_balance")

    realized = _safe_sum(seed_entries, "realized_pnl")
    fee_signed = _safe_sum(seed_entries, "fee")
    fees = None if fee_signed is None else abs(fee_signed)
    funding = _safe_sum(seed_entries, "funding")
    deposits = _safe_sum(seed_entries, "deposit")
    withdrawals_signed = _safe_sum(seed_entries, "withdrawal")
    withdrawals = None if withdrawals_signed is None else abs(withdrawals_signed)
    net_external = None
    if deposits is not None and withdrawals_signed is not None:
        net_external = deposits + withdrawals_signed
    fee_rows = [e for e in seed_entries if e.get("type") == "fee"]
    opening_fees = None
    closing_fees = None
    if fee_rows:
        open_vals = [_num(e.get("open_fee")) for e in fee_rows]
        close_vals = [_num(e.get("close_fee")) for e in fee_rows]
        if all(v is not None for v in open_vals):
            opening_fees = sum(float(v) for v in open_vals)
        if all(v is not None for v in close_vals):
            closing_fees = sum(float(v) for v in close_vals)
    elif fee_signed is not None:
        opening_fees = 0.0
        closing_fees = 0.0

    # Live unrealized PnL comes from broker/live_state files, not from a hardcoded 0.
    has_position = bool(live.get("has_position"))
    if has_position:
        unrealized = _num(live.get("floating_pnl"))
        if unrealized is None:
            missing.append("unrealized_pnl")
        if not live.get("mark_fresh"):
            missing.append("unrealized_mark")
    else:
        unrealized = 0.0

    # Open position value (qty * fresh mark, else qty * entry) from real files.
    open_meta = live.get("open_meta") if isinstance(live.get("open_meta"), dict) else {}
    pos_qty = _num(live.get("qty"))
    if pos_qty is None:
        pos_qty = _num(open_meta.get("qty"))
    pos_entry = _num(live.get("entry"))
    if pos_entry is None:
        pos_entry = _num(open_meta.get("entry"))
    pos_mark = _num(live.get("mark")) if live.get("mark_fresh") else None
    pos_price = pos_mark if pos_mark is not None else pos_entry
    if not has_position:
        open_position_value = 0.0
    elif pos_qty is not None and pos_price is not None:
        open_position_value = abs(pos_qty) * pos_price
    else:
        open_position_value = None
        missing.append("open_position_value")

    # ----- Source B: independent ledger recomputation -----
    source_b_equity = None
    source_b_pnl = None
    if (initial is not None and realized is not None and fee_signed is not None
            and funding is not None and net_external is not None and unrealized is not None):
        source_b_pnl = realized + fee_signed + funding + unrealized
        source_b_equity = initial + source_b_pnl + net_external
    else:
        missing.append("source_b")

    # ----- Source A: Core account state (/api/overview account) -----
    a_equity = _value_or_none(account, "equity")
    a_initial = _value_or_none(account, "initial_balance")
    if a_initial is None:
        a_initial = initial
    if a_equity is None:
        missing.append("account.equity")
    a_net_external = net_external if net_external is not None else 0.0
    a_pnl = None
    if a_equity is not None and a_initial is not None:
        a_pnl = a_equity - a_initial - (deposits or 0.0) + (withdrawals or 0.0)
    else:
        missing.append("source_a_pnl")
    a_realized = _value_or_none(account, "realized_pnl")
    a_fees = _value_or_none(account, "fees")
    a_cash = _value_or_none(account, "cash")
    if a_cash is None:
        broker_live = live.get("broker") if isinstance(live.get("broker"), dict) else {}
        a_cash = _num(broker_live.get("cash"))
    if a_cash is None:
        missing.append("account.cash")

    source_a = {
        "equity": _round(a_equity),
        "pnl": _round(a_pnl),
        "initial_balance": _round(a_initial),
        "realized_pnl": _round(a_realized),
        "fees": _round(a_fees),
        "cash": _round(a_cash),
        "trades": _value_or_none(account, "trades"),
        "wins": _value_or_none(account, "wins"),
        "source": account.get("source") or "overview.account",
    }
    source_b = {
        "equity": _round(source_b_equity),
        "pnl": _round(source_b_pnl),
        "initial_balance": _round(initial),
        "realized_pnl": _round(realized),
        "fees": _round(fees),
        "funding": _round(funding),
        "deposits": _round(deposits),
        "withdrawals": _round(withdrawals),
        "unrealized_pnl": _round(unrealized),
        "net_external_flows": _round(net_external),
        "formula": "initial + realized - fees + unrealized + net_external_flows",
        "source": "ledger",
    }

    def _check(a: Optional[float], b: Optional[float]) -> dict:
        if a is None or b is None:
            return {
                "source_a": _round(a), "source_b": _round(b),
                "difference": None, "status": "missing",
                "tag": "نامشخص", "explanation": "داده کافی برای تطبیق موجود نیست.",
            }
        diff = a - b
        if abs(diff) <= TOLERANCE:
            return {
                "source_a": _round(a), "source_b": _round(b),
                "difference": _round(diff), "status": "match",
                "tag": "تطبیق دارد", "explanation": "اختلاف در محدوده تحمل یک سنت است.",
            }
        return {
            "source_a": _round(a), "source_b": _round(b),
            "difference": _round(diff), "status": "mismatch",
            "tag": "اختلاف", "explanation": "اختلاف واقعی است و پنهان نمی‌شود.",
        }

    equity_check = _check(a_equity, source_b_equity)
    pnl_check = _check(a_pnl, source_b_pnl)
    statuses = {equity_check["status"], pnl_check["status"]}
    if "mismatch" in statuses:
        status = "mismatch"
        tag = "اختلاف"
    elif "missing" in statuses:
        status = "missing"
        tag = "نامشخص"
    else:
        status = "match"
        tag = "تطبیق دارد"

    # ----- Diagnostic: what the ledger reproduces -----
    reproduced_equity = None
    reproduced_pnl = None
    if (initial is not None and realized is not None and opening_fees is not None
            and funding is not None and net_external is not None and unrealized is not None):
        reproduced_pnl = realized - opening_fees + funding + unrealized
        reproduced_equity = initial + reproduced_pnl + net_external
    reproduced_diff = None
    if a_equity is not None and reproduced_equity is not None:
        reproduced_diff = a_equity - reproduced_equity
    unexplained = reproduced_diff
    closing_double = closing_fees
    if closing_double is not None and abs(closing_double) <= TOLERANCE:
        closing_double = 0.0
    if a_equity is not None and reproduced_equity is not None:
        if abs(reproduced_diff) <= TOLERANCE:
            explanation = (
                "دفتر کل با فرمول «اولیه + realized - fees + unrealized» همین اختلاف را "
                "بازتولید می‌کند. علت اصلی: pnl هر معامله از قبل کارمزد بستن را کم کرده، "
                "پس کسر دوبارهٔ کل کارمزد (شامل کارمزد بستن) اختلاف می‌سازد. با کنار گذاشتن "
                "کارمزد بستن از کسر دوم، equity دفتر کل با منبع A تطبیق می‌کند."
            )
        else:
            explanation = (
                "حتی با کنار گذاشتن کارمزد بستن از کسر دوم، اختلاف باقی‌مانده‌ای بین دفتر کل "
                "و منبع A وجود دارد که در داده‌های موجود توضیح داده نشده است."
            )
    else:
        explanation = "برای توضیح اختلاف، داده کافی موجود نیست."
    diagnostics = {
        "requested_formula": "initial + realized - fees + unrealized (+ net external flows)",
        "ledger": {
            "initial_balance": _round(initial),
            "realized_pnl": _round(realized),
            "fees": _round(fees),
            "opening_fees": _round(opening_fees),
            "closing_fees": _round(closing_fees),
            "funding": _round(funding),
            "deposits": _round(deposits),
            "withdrawals": _round(withdrawals),
            "net_external_flows": _round(net_external),
            "unrealized_pnl": _round(unrealized),
        },
        "reported": {
            "realized_pnl": _round(a_realized),
            "fees": _round(a_fees),
            "fees_minus_ledger_fees": (
                _round(a_fees - fees) if a_fees is not None and fees is not None else None
            ),
            "realized_minus_ledger_realized": (
                _round(a_realized - realized)
                if a_realized is not None and realized is not None else None
            ),
        },
        "reproduced": {
            "equity": _round(reproduced_equity),
            "pnl": _round(reproduced_pnl),
            "difference_to_source_a": _round(reproduced_diff),
            "formula": "initial + realized - opening_fees + unrealized + net_external_flows",
            "closing_fee_double_count": _round(closing_double),
            "unexplained_gap": _round(unexplained),
        },
        "explanation": explanation,
        "tolerance": TOLERANCE,
    }

    # Simple balance line requested by the accounting UI:
    # equity == initial_balance + closed_pnl + unrealized_pnl
    check_initial = a_initial if a_initial is not None else initial
    expected_equity = None
    if (a_equity is not None and check_initial is not None
            and realized is not None and unrealized is not None):
        expected_equity = check_initial + realized + unrealized
    if a_equity is None or expected_equity is None:
        balance_check = {
            "equity": _round(a_equity),
            "initial_balance": _round(check_initial),
            "closed_pnl": _round(realized),
            "unrealized_pnl": _round(unrealized),
            "expected_equity": None,
            "difference": None,
            "status": "missing",
            "tag": "نامشخص",
            "formula": "equity = initial_balance + closed_pnl + unrealized_pnl",
            "explanation": "داده کافی برای تطبیق موجودی موجود نیست.",
        }
    else:
        diff = a_equity - expected_equity
        ok = abs(diff) <= TOLERANCE
        balance_check = {
            "equity": _round(a_equity),
            "initial_balance": _round(check_initial),
            "closed_pnl": _round(realized),
            "unrealized_pnl": _round(unrealized),
            "expected_equity": _round(expected_equity),
            "difference": _round(diff),
            "status": "match" if ok else "mismatch",
            "tag": "می‌خواند" if ok else "اختلاف دارد",
            "formula": "equity = initial_balance + closed_pnl + unrealized_pnl",
            "explanation": ("موجودی حساب با سرمایه اولیه + سود بسته‌شده + سود شناور می‌خواند."
                            if ok else "اختلاف واقعی بین موجودی حساب و سرمایه اولیه + سود بسته‌شده + سود شناور وجود دارد."),
        }

    ledger_summary = {
        "initial_balance": _round(initial),
        "realized_pnl": _round(realized),
        "closed_pnl": _round(realized),
        "fees": _round(fees),
        "funding": _round(funding),
        "deposits": _round(deposits),
        "withdrawals": _round(withdrawals),
        "net_external_flows": _round(net_external),
        "unrealized_pnl": _round(unrealized),
        "cash": _round(a_cash),
        "open_position_value": _round(open_position_value),
        "equity": _round(a_equity),
        "total_pnl": _round(source_b_pnl),
        "entry_count": len(entries),
        "trade_count": len({e.get("trade_id") for e in seed_entries
                            if e.get("trade_id") is not None}),
    }

    return {
        "source_a": source_a,
        "source_b": source_b,
        "equity": equity_check,
        "pnl": pnl_check,
        "status": status,
        "tag": tag,
        "difference": {
            "equity": equity_check["difference"],
            "pnl": pnl_check["difference"],
        },
        "diagnostics": diagnostics,
        "missing": sorted(set(missing)),
        "summary": ledger_summary,
        "balance_check": balance_check,
        "initial_balance": _round(initial),
    }


def _unrealized_entry(entries: list[dict], live: dict, now: float) -> dict:
    has_position = bool(live.get("has_position"))
    if has_position:
        amount = _num(live.get("floating_pnl"))
        if amount is not None and not live.get("mark_fresh"):
            amount = None
        symbol = live.get("open_symbol") or None
        note = ("سود/زیان شناور پوزیشن باز" if live.get("mark_fresh")
                else "قیمت نشان‌شده تازه نیست؛ سود شناور نامشخص است")
    else:
        amount = 0.0
        symbol = None
        note = "پوزیشن بازی وجود ندارد"
    return {
        "id": "unrealized:current",
        "type": "unrealized_pnl",
        "ts": now,
        "time": _iso(now),
        "amount": _round(amount),
        "trade_id": None,
        "symbol": symbol,
        "side": None,
        "source": "live",
        "note": note,
    }


def build_accounting(cfg: Any, *, account: Optional[dict] = None,
                     now: Optional[float] = None) -> dict:
    """Return ledger, summary and two-source reconciliation (never hides mismatch)."""
    now = time.time() if now is None else float(now)
    entries, path, written = _sync_ledger(cfg, account)
    live = _engine_live(cfg, now)
    unrealized = _unrealized_entry(entries, live, now)
    full_entries = list(entries) + [unrealized]
    rec = _build_reconciliation(full_entries, account, live, cfg)
    rel_path = "var/" + path.name
    return {
        "ok": True,
        "generated_at": now,
        "mode": str(getattr(cfg, "mode", "paper") or "paper"),
        "paper_only": True,
        "ledger_path": rel_path,
        "ledger_written": bool(written),
        "initial_balance": rec["initial_balance"],
        "summary": rec["summary"],
        "ledger": full_entries,
        "persistent_ledger": entries,
        "account": account if isinstance(account, dict) else None,
        "source_a": rec["source_a"],
        "source_b": rec["source_b"],
        "equity": rec["equity"],
        "pnl": rec["pnl"],
        "status": rec["status"],
        "tag": rec["tag"],
        "difference": rec["difference"],
        "diagnostics": rec["diagnostics"],
        "missing": rec["missing"],
        "balance_check": rec["balance_check"],
        "reconciliation": rec,
    }


def build_reconcile(cfg: Any, *, account: Optional[dict] = None,
                    now: Optional[float] = None) -> dict:
    """Return the two-source reconciliation payload for /api/accounting/reconcile."""
    data = build_accounting(cfg, account=account, now=now)
    return {
        "ok": True,
        "generated_at": data["generated_at"],
        "mode": data["mode"],
        "paper_only": True,
        "initial_balance": data["initial_balance"],
        "source_a": data["source_a"],
        "source_b": data["source_b"],
        "equity": data["equity"],
        "pnl": data["pnl"],
        "status": data["status"],
        "tag": data["tag"],
        "difference": data["difference"],
        "diagnostics": data["diagnostics"],
        "missing": data["missing"],
        "summary": data["summary"],
        "balance_check": data["balance_check"],
        "reconciliation": data["reconciliation"],
    }
