"""Invariant tests for the one-coin BTCUSDT paper core."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bb_onecoin.engine import (
    AlreadyClosedError,
    DoubleCloseError,
    EntryRejected,
    HaltError,
    HALT_FILE,
    JOURNAL_FILE,
    Ledger,
    OneCoinConfig,
    OnePositionError,
    StopMoveError,
    calc_drawdown,
    entry_fee,
    exit_fee,
    net_pnl,
    run_cycle,
    validate_entry,
)
from bb_onecoin.strategy import Bar, make_levels


def make_ledger(tmp_path: Path, **overrides) -> Ledger:
    cfg = OneCoinConfig(spool_dir=str(tmp_path), **overrides)
    return Ledger(cfg=cfg)


def good_trade(cfg: OneCoinConfig, equity: float = 10_000.0, side: str = "long"):
    entry = 60_000.0
    stop_ref = entry - 400.0  # 0.67% stop, under the 1% cap
    if side == "short":
        stop_ref = entry + 400.0
    stop, target = make_levels(side, entry, stop_ref, cfg)
    qty, risk, metrics = validate_entry(side, entry, stop, target, equity, cfg)
    assert qty > 0 and risk <= equity * 0.01 + 1e-9
    assert metrics["rr_after_fees"] >= cfg.min_rr_after_fees
    return side, entry, stop, target, qty


def test_config_requires_cost_at_least_22bp(tmp_path):
    with pytest.raises(Exception):
        OneCoinConfig(spool_dir=str(tmp_path), cost_bp=21.9).validate()
    with pytest.raises(Exception):
        OneCoinConfig(spool_dir=str(tmp_path), mode="live").validate()


def test_no_double_close_and_one_journal_line(tmp_path):
    ledger = make_ledger(tmp_path)
    side, entry, stop, target, _ = good_trade(ledger.cfg)
    pos = ledger.open_position(side, entry, stop, target, ts=100.0)
    rec = ledger.close_position(pos.target, reason="target", ts=200.0)
    assert rec["id"] == pos.id

    with pytest.raises(AlreadyClosedError):
        ledger.close_position(entry, reason="again", ts=201.0, pos_id=pos.id)
    with pytest.raises(OnePositionError):
        ledger.close_position(entry, reason="again", ts=202.0)

    lines = ledger.journal_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    ids = [json.loads(line)["id"] for line in lines]
    assert ids.count(pos.id) == 1
    assert ledger.position is None
    assert ledger.state["position"] is None


def test_only_one_position_at_a_time(tmp_path):
    ledger = make_ledger(tmp_path)
    side, entry, stop, target, _ = good_trade(ledger.cfg)
    ledger.open_position(side, entry, stop, target, ts=100.0)
    with pytest.raises(OnePositionError):
        ledger.open_position(side, entry, stop, target, ts=101.0)
    assert ledger.position is not None


def test_journal_id_never_appears_twice(tmp_path):
    ledger = make_ledger(tmp_path)
    side, entry, stop, target, _ = good_trade(ledger.cfg)
    pos = ledger.open_position(side, entry, stop, target, ts=100.0,
                               pos_id="BTCUSDT-000001")
    ledger.close_position(pos.target, reason="target", ts=200.0)
    # A new position with a reused id is refused before it can be journaled.
    with pytest.raises(DoubleCloseError):
        ledger.open_position(side, entry, stop, target, ts=300.0,
                             pos_id="BTCUSDT-000001")
    ledger2 = make_ledger(tmp_path)
    journal = [json.loads(x) for x in
               ledger2.journal_path.read_text(encoding="utf-8").splitlines()]
    assert len({r["id"] for r in journal}) == len(journal) == 1


def test_fee_never_zero_and_pnl_is_net_of_fees(tmp_path):
    ledger = make_ledger(tmp_path)
    side, entry, stop, target, qty = good_trade(ledger.cfg)
    pos = ledger.open_position(side, entry, stop, target, ts=100.0)
    assert pos.entry_fee > 0
    rec = ledger.close_position(target, reason="target", ts=200.0)
    assert rec["fee_entry"] > 0 and rec["fee_exit"] > 0
    assert rec["fee_total"] == pytest.approx(rec["fee_entry"] + rec["fee_exit"])
    assert rec["fee_entry"] == pytest.approx(entry_fee(qty, entry, ledger.cfg))
    assert rec["fee_exit"] == pytest.approx(exit_fee(qty, target, ledger.cfg))
    gross, pnl = net_pnl(side, qty, entry, target, rec["fee_entry"], rec["fee_exit"])
    assert rec["pnl"] == pytest.approx(gross - rec["fee_total"]) == pytest.approx(pnl)
    # Round-trip cost is at least 22 bp of notional.
    notional = qty * entry
    assert rec["fee_total"] >= notional * 0.0022 - 1e-9


def test_equity_equals_balance_plus_sum_closed_pnl(tmp_path):
    ledger = make_ledger(tmp_path)
    for k in range(4):
        side, entry, stop, target, _ = good_trade(ledger.cfg, ledger.equity)
        pos = ledger.open_position(side, entry, stop, target, ts=100.0 + k * 10)
        exit_price = target if k % 2 == 0 else stop
        ledger.close_position(exit_price, reason="test", ts=105.0 + k * 10)
    v = ledger.verify_equity()
    assert v["ok"] is True
    assert v["trades"] == 4
    assert v["duplicate_ids"] == []
    assert ledger.equity == pytest.approx(10_000.0 + v["sum_closed_pnl"])
    state = json.loads((tmp_path / "live_state.json").read_text(encoding="utf-8"))
    assert state["equity"] == pytest.approx(ledger.equity)


def test_peak_and_drawdown_are_correct_never_positive(tmp_path):
    ledger = make_ledger(tmp_path)
    assert ledger.peak_equity == 10_000.0

    # Equity makes a new high: peak lifts first, drawdown is 0.
    side, entry, stop, target, _ = good_trade(ledger.cfg)
    pos = ledger.open_position(side, entry, stop, target, ts=100.0)
    up = ledger.mark(entry + 100.0, ts=110.0)
    assert up["unrealized_pnl"] > 0
    assert up["peak_equity"] == pytest.approx(ledger.equity + up["unrealized_pnl"])
    assert up["drawdown"] == pytest.approx(0.0)
    assert up["drawdown"] <= 0.0

    # Price falls: drawdown is negative and matches equity/peak - 1.
    down = ledger.mark(entry - 100.0, ts=120.0)
    assert down["peak_equity"] == pytest.approx(up["peak_equity"])
    assert down["drawdown"] < 0
    assert down["drawdown"] == pytest.approx(
        down["total_equity"] / down["peak_equity"] - 1.0)
    # No bogus HALT from a normal open loss (this is far above the kill switch).
    assert not ledger.is_halted()

    # Recovering past the old peak lifts peak again and resets drawdown to 0.
    recover = ledger.mark(entry + 200.0, ts=130.0)
    assert recover["peak_equity"] > up["peak_equity"]
    assert recover["drawdown"] == pytest.approx(0.0)

    # Calc helper: stale peak never yields a positive drawdown.
    peak, dd = calc_drawdown(10_500.0, 10_000.0)
    assert peak == 10_500.0 and dd == 0.0
    peak, dd = calc_drawdown(9_000.0, 10_000.0)
    assert peak == 10_000.0 and dd == pytest.approx(-0.1)


def test_kill_switch_triggers_halt_on_real_drawdown(tmp_path):
    ledger = make_ledger(tmp_path, max_drawdown=0.06)
    side, entry, stop, target, _ = good_trade(ledger.cfg)
    pos = ledger.open_position(side, entry, stop, target, ts=100.0)
    # Loss bigger than 6% of equity while open (72% of a 1% risk position).
    huge_stop = entry - 100.0  # not realistic, just mark math
    ledger.state["position"]["stop"] = huge_stop
    ledger._save_state_unlocked()
    info = ledger.mark(entry - 100_000.0 * 0.09, ts=110.0)
    assert info["drawdown"] <= -0.06
    assert ledger.is_halted()
    halt = json.loads((tmp_path / HALT_FILE).read_text(encoding="utf-8"))
    assert "max_drawdown" in halt["reason"]


def test_halt_file_is_honoured_and_logged(tmp_path):
    ledger = make_ledger(tmp_path)
    (tmp_path / HALT_FILE).write_text('{"reason": "test_halt"}', encoding="utf-8")
    assert ledger.is_halted()
    side, entry, stop, target, _ = good_trade(ledger.cfg)
    with pytest.raises(HaltError):
        ledger.open_position(side, entry, stop, target, ts=100.0)
    assert not ledger.journal_path.exists() or ledger.journal_path.read_text() == ""

    candle = Bar(ts=100.0, open=entry, high=entry + 50, low=entry - 50,
                 close=entry)
    res = run_cycle(ledger, lambda c: {"side": side, "entry": entry,
                                       "stop": stop, "target": target}, candle)
    assert res["action"] == "halted"
    assert res["opened"] is False
    events = [json.loads(x) for x in
              ledger.events_path.read_text(encoding="utf-8").splitlines()]
    assert any(e["event"] == "halt_honoured" for e in events)
    # HALT is never deleted by the engine.
    assert (tmp_path / HALT_FILE).exists()


def test_stop_cannot_move_against_the_trade(tmp_path):
    ledger = make_ledger(tmp_path)
    side, entry, stop, target, _ = good_trade(ledger.cfg, side="long")
    ledger.open_position(side, entry, stop, target, ts=100.0)
    with pytest.raises(StopMoveError):
        ledger.move_stop(stop - 10.0)
    moved = ledger.move_stop(entry - 150.0)
    assert moved.stop == pytest.approx(entry - 150.0)
    ledger.close_position(entry, reason="manual", ts=200.0)

    side, entry, stop, target, _ = good_trade(ledger.cfg, side="short")
    ledger.open_position(side, entry, stop, target, ts=300.0)
    with pytest.raises(StopMoveError):
        ledger.move_stop(stop + 10.0)
    moved = ledger.move_stop(entry + 150.0)
    assert moved.stop == pytest.approx(entry + 150.0)


def test_entry_rules_stop_cap_risk_cap_and_rr_after_fees(tmp_path):
    cfg = OneCoinConfig(spool_dir=str(tmp_path))
    equity = 10_000.0
    # Stop wider than 1% is rejected.
    with pytest.raises(EntryRejected):
        validate_entry("long", 60_000.0, 60_000.0 * 0.985,
                       60_000.0 * 1.03, equity, cfg)
    # Stop 1% is allowed; risk is capped at 1% of equity.
    qty, risk, metrics = validate_entry(
        "long", 60_000.0, 60_000.0 * 0.99, 60_000.0 * 1.05, equity, cfg)
    assert risk <= equity * 0.01 + 1e-9
    assert metrics["risk_amount"] <= equity * 0.01 + 1e-9
    # Tight stop with a tiny target cannot pass net R/R >= 1.5.
    with pytest.raises(EntryRejected):
        validate_entry("long", 60_000.0, 59_900.0, 60_150.0, equity, cfg)
    # Target must cover fees.
    with pytest.raises(EntryRejected):
        validate_entry("long", 60_000.0, 59_900.0, 60_001.0, equity, cfg)


def test_stop_distance_and_risk_limits_hold_for_many_prices(tmp_path):
    cfg = OneCoinConfig(spool_dir=str(tmp_path))
    for entry in (20_000.0, 60_000.0, 110_000.0):
        for side in ("long", "short"):
            sign = 1 if side == "long" else -1
            stop_ref = entry - sign * entry * 0.03  # too wide, gets capped
            stop, target = make_levels(side, entry, stop_ref, cfg)
            qty, risk, m = validate_entry(side, entry, stop, target,
                                          10_000.0, cfg)
            assert m["stop_pct"] <= 0.01 + 1e-12
            assert risk <= 100.0 + 1e-9
            assert m["rr_after_fees"] >= 1.5
            assert qty > 0


def test_daily_loss_cap_blocks_new_entries(tmp_path):
    ledger = make_ledger(tmp_path, daily_loss_cap=0.005)  # 0.5% cap for test
    day = 24 * 3600 * 1000
    side, entry, stop, target, _ = good_trade(ledger.cfg)
    pos = ledger.open_position(side, entry, stop, target, ts=float(day))
    ledger.close_position(stop, reason="stop_loss", ts=float(day) + 60.0)
    assert ledger.equity < 10_000.0 * 0.995
    with pytest.raises(EntryRejected):
        ledger.open_position(side, entry, stop, target, ts=float(day) + 120.0)
    # Next UTC day resets the daily guard.
    ledger.open_position(side, entry, stop, target, ts=float(day + 86400))
    assert ledger.position is not None


def test_run_cycle_closes_once_and_keeps_equity_invariant(tmp_path):
    ledger = make_ledger(tmp_path)
    side, entry, stop, target, _ = good_trade(ledger.cfg)
    sig = {"side": side, "entry": entry, "stop": stop, "target": target}

    c1 = Bar(ts=100.0, open=entry, high=entry + 20, low=entry - 20, close=entry)
    r1 = run_cycle(ledger, lambda c: sig, c1, ts=100.0)
    assert r1["opened"] is True
    assert ledger.position is not None

    # Bar hits the target: position closes once.
    c2 = Bar(ts=200.0, open=entry, high=target + 50, low=entry - 10,
             close=target)
    r2 = run_cycle(ledger, lambda c: None, c2, ts=200.0)
    assert r2["closed"] is True
    assert ledger.position is None

    # Next bar cannot re-close the same trade; settlement stays flat.
    c3 = Bar(ts=300.0, open=target, high=target + 1, low=target - 5,
             close=target)
    r3 = run_cycle(ledger, lambda c: None, c3, ts=300.0)
    assert r3["closed"] is False
    assert ledger.verify_equity()["ok"] is True
    journal = [json.loads(x) for x in
               ledger.journal_path.read_text(encoding="utf-8").splitlines()]
    assert len(journal) == 1

    # Snapshot equity equals journal-derived equity.
    snaps = [json.loads(x) for x in
             ledger.snapshot_path.read_text(encoding="utf-8").splitlines()]
    assert snaps[-1]["equity"] == pytest.approx(ledger.equity)
    assert snaps[-1]["peak_equity"] >= ledger.equity
    assert snaps[-1]["drawdown"] <= 0.0
