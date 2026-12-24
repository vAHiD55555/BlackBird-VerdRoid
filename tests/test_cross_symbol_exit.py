"""خروج پوزیشن باز باید با کندل و قیمتِ خودِ نماد پوزیشن بررسی شود، نه نماد دیگر."""
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from blackbird.cores import core_alpha
from blackbird.live.config import LiveConfig
from blackbird.live.feeds import Candle


class SymbolFeed:
    active = "mock"

    def __init__(self, data):
        self.data = data  # symbol -> (price, [Candle])

    def market(self, symbol, *a, **k):
        price = self.data[symbol][0]
        return SimpleNamespace(symbol=symbol, price=price, vwap=price,
                               trend="up", timestamp=time.time())

    def candles(self, symbol, interval, limit):
        return list(self.data[symbol][1][-int(limit):])

    def ticker(self, symbol):
        return self.data[symbol][0]


def _c(ts, close):
    return Candle(ts=ts, open=close, high=close * 1.001, low=close * 0.999,
                  close=close, volume=1.0)


class CrossSymbolExitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = LiveConfig(mode="paper", symbol="SUIUSDT", balance=1000.0,
                              var_dir=Path(self.tmp.name) / "var",
                              broker="paper", feed="synthetic", klines=140,
                              poll=0.01, respect_market_session=False,
                              plugins_enabled=False)
        self.cfg.symbols = ["SUIUSDT", "BTCUSDT"]
        self.cfg.ensure_dirs()
        self.alpha = core_alpha.CoreAlpha(self.cfg)
        now = time.time()
        opened = now - 1800.0
        # پوزیشن باز شورت BTC با هدف 44826 که بازار به آن نرسیده
        self.alpha.feed = SymbolFeed({
            "SUIUSDT": (0.57, [_c(now + 60, 0.57)]),
            "BTCUSDT": (47100.0, [_c(now + 60, 47100.0)]),
        })
        self.alpha.store.state.equity = 1000.0
        self.alpha.store.state.peak_equity = 1000.0
        self.alpha.store.state.start_of_day_equity = 1000.0
        self.alpha.broker.cash = 1000.0 + 0.001 * 47088.4
        self.alpha.broker.entry = 47088.4
        self.alpha.broker.qty = -0.001
        self.alpha.store.set_open({
            "id": "t-btc", "symbol": "BTCUSDT", "side": "SELL", "qty": 0.001,
            "entry": 47088.4, "stop": 48065.0, "target": 44826.0,
            "opened": opened, "bars": 0, "last_bar_ts": 0,
            "strategy": None, "scout": "ancient-orbital", "technique": "T03",
            "risk": 1.0, "risk_unit": 976.6, "best": 47088.4,
        })

    def test_other_symbol_candle_cannot_close_btc_short(self):
        self.alpha.prepare()
        self.assertIsNotNone(self.alpha.store._open)
        self.assertEqual(self.alpha.store._open["symbol"], "BTCUSDT")

    def test_own_symbol_candle_can_still_close_at_target(self):
        now = time.time()
        self.cfg.symbol = "BTCUSDT"
        self.alpha.feed = SymbolFeed({
            "BTCUSDT": (44800.0, [_c(now + 60, 44800.0)]),
        })
        self.alpha.prepare()
        self.assertIsNone(self.alpha.store._open)


if __name__ == "__main__":
    unittest.main()
