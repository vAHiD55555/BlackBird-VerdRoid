"""Buffy — Kill switch peak guard: one bad mark must not brick the engine.

2026-12-24: a bad SUI mark lifted equity from 1008 to 1209. peak_equity kept
1209 forever, so the 12% drawdown kill switch stayed on while the account was
in profit. These tests pin the guard: a mark may lift the peak by at most 10%
per step, real drawdown still halts, honor goes on.

Signature: Buffy (gatekeeper) — design and text: Buffy 100%.
"""

from blackbird.core.killswitch import MAX_PEAK_JUMP_PCT, KillSwitch
from blackbird.models import Account


def _account(**kw):
    base = dict(
        equity=1000.0,
        start_of_day_equity=1000.0,
        peak_equity=1000.0,
        daily_loss_limit=0.04,
        total_loss_limit=0.12,
        halted=False,
    )
    base.update(kw)
    return Account(**base)


def test_normal_growth_lifts_peak():
    ks = KillSwitch(_account())
    ks.update_equity(1010.0)
    assert ks.account.peak_equity == 1010.0
    ks.update_equity(1020.0)
    assert ks.account.peak_equity == 1020.0
    assert ks.account.halted is False


def test_bad_mark_cannot_set_impossible_peak():
    ks = KillSwitch(_account())
    ks.update_equity(1008.54)
    ks.update_equity(1209.31)  # bad mark: would be +20.9% in one step
    assert ks.account.peak_equity == 1008.54
    assert ks.account.halted is False
    # Equity is still marked (honest), only the peak is protected.
    assert ks.account.equity == 1209.31


def test_step_limit_is_the_constant():
    ks = KillSwitch(_account())
    top = 1000.0 * (1.0 + MAX_PEAK_JUMP_PCT)
    ks.update_equity(top)
    assert ks.account.peak_equity == top
    ks.update_equity(1500.0)  # far beyond one allowed step from the peak
    assert ks.account.peak_equity == top


def test_real_drawdown_still_halts():
    ks = KillSwitch(_account(peak_equity=1100.0))
    ks.update_equity(1080.0)
    assert ks.account.halted is False
    ks.update_equity(960.0)
    assert ks.account.halted is True


def test_daily_loss_still_halts():
    ks = KillSwitch(_account())
    ks.update_equity(955.0)
    assert ks.account.halted is True


def test_shared_helper_and_store_mark():
    from blackbird.core.killswitch import peak_allows

    assert peak_allows(0.0, 5.0) is True
    assert peak_allows(1000.0, 1050.0) is True
    assert peak_allows(1008.54, 1209.31) is False
