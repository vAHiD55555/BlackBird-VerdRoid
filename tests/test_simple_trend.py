import os
from unittest import mock
from types import SimpleNamespace

from blackbird.live import simple_trend as st


class FakeFeed:
    def __init__(self, data):
        self.data = data

    def candles(self, symbol, interval, klines):
        return self.data.get(symbol, [])


def mk(trend, base=100.0, n=800):
    cs = []
    for i in range(n):
        p = base + trend * i
        cs.append(SimpleNamespace(ts=float(i), open=p, high=p + 1, low=p - 1, close=p, volume=1.0))
    return cs


def cfg():
    return SimpleNamespace(symbol="BTCUSDT", symbols=["BTCUSDT", "ETHUSDT"],
                           interval="60", klines=2400)


def test_disabled_by_default():
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("BLACKBIRD_SIMPLE_TREND", None)
        assert st.enabled() is False


def test_enabled_by_flag():
    with mock.patch.dict(os.environ, {"BLACKBIRD_SIMPLE_TREND": "1"}):
        assert st.enabled() is True


def test_picks_strongest_absolute_momentum_and_side():
    feed = FakeFeed({"BTCUSDT": mk(0.05), "ETHUSDT": mk(-1.0, base=2000.0)})
    pick = st.choose(cfg(), feed)
    assert pick["symbol"] == "ETHUSDT"
    assert pick["side"] == "SELL"
    assert pick["stop"] > pick["entry"] > pick["target"]


def test_long_side_stop_and_target():
    feed = FakeFeed({"BTCUSDT": mk(0.2), "ETHUSDT": mk(0.05)})
    pick = st.choose(cfg(), feed)
    assert pick["symbol"] == "BTCUSDT"
    assert pick["side"] == "BUY"
    assert pick["stop"] < pick["entry"] < pick["target"]


def test_short_history_fails_closed():
    feed = FakeFeed({"BTCUSDT": mk(0.2, n=10), "ETHUSDT": mk(0.05)})
    assert st.choose(cfg(), feed) is None


def test_flat_market_no_trade():
    feed = FakeFeed({"BTCUSDT": mk(0.0), "ETHUSDT": mk(0.0)})
    assert st.choose(cfg(), feed) is None
