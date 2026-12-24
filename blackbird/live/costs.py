"""One fee + slippage model, shared by the backtest and the paper broker.

Why this exists
---------------
The v3 pack charged 10 bps fee in backtest and 10 bps fee *plus* 10 bps
slippage only in paper, so the two paths disagreed. This module is the single
source of cost truth. The backtest, the paper broker and the signal gate all
read the same numbers.

Model (Bybit derivatives VIP0, per side):
  * taker 6.0 bps (0.0006)
  * maker 2.0 bps (0.0002)
  * slippage 5.0 bps per side (0.0005), explicit and configurable

Exit is taker in practice (stop / time / halt exit is a market order). A target
exit can be maker. Slippage is charged on both sides.
"""

from __future__ import annotations

from dataclasses import dataclass

BPS = 1e-4

# Bybit derivatives VIP0 fee schedule (single source of truth).
BYBIT_VIP0_MAKER_BPS = 2.0
BYBIT_VIP0_TAKER_BPS = 6.0

# Explicit slippage per side. Configurable through BLACKBIRD_SLIP_BUFFER.
DEFAULT_SLIPPAGE_BPS = 5.0


def to_rate(bps: float) -> float:
    """Convert basis points to a fraction (6.0 bps -> 0.0006)."""
    return float(bps) * BPS


# Default fee/slippage fractions in decimal form, derived from the bps values.
DEFAULT_MAKER_FEE = to_rate(BYBIT_VIP0_MAKER_BPS)
DEFAULT_TAKER_FEE = to_rate(BYBIT_VIP0_TAKER_BPS)
DEFAULT_SLIPPAGE = to_rate(DEFAULT_SLIPPAGE_BPS)
MAKER_FEE = DEFAULT_MAKER_FEE
TAKER_FEE = DEFAULT_TAKER_FEE
SLIPPAGE = DEFAULT_SLIPPAGE


@dataclass(frozen=True)
class CostModel:
    """Fee and slippage rates as fractions of notional."""

    maker_fee: float = to_rate(BYBIT_VIP0_MAKER_BPS)
    taker_fee: float = to_rate(BYBIT_VIP0_TAKER_BPS)
    slippage: float = to_rate(DEFAULT_SLIPPAGE_BPS)

    # ---------- construction ----------
    @classmethod
    def bybit_vip0(cls, slippage_bps: float = DEFAULT_SLIPPAGE_BPS) -> "CostModel":
        return cls(maker_fee=to_rate(BYBIT_VIP0_MAKER_BPS),
                   taker_fee=to_rate(BYBIT_VIP0_TAKER_BPS),
                   slippage=to_rate(slippage_bps))

    @classmethod
    def from_config(cls, cfg, slippage: float | None = None) -> "CostModel":
        """Read the live config, so backtest and paper use the same numbers."""
        slip = getattr(cfg, "slip_buffer", None) if slippage is None else slippage
        return cls(
            maker_fee=float(getattr(cfg, "maker_fee", to_rate(BYBIT_VIP0_MAKER_BPS))),
            taker_fee=float(getattr(cfg, "taker_fee", to_rate(BYBIT_VIP0_TAKER_BPS))),
            slippage=float(slip if slip is not None else to_rate(DEFAULT_SLIPPAGE_BPS)),
        )

    # ---------- rates ----------
    def fee_rate(self, maker: bool = False) -> float:
        return self.maker_fee if maker else self.taker_fee

    def round_trip_cost(self, maker_entry: bool = False) -> float:
        """Total cost as a fraction of price: fees both sides + slippage both sides."""
        entry_fee = self.maker_fee if maker_entry else self.taker_fee
        return entry_fee + self.taker_fee + 2.0 * self.slippage

    def cost_price(self, price: float, maker_entry: bool = False) -> float:
        return float(price) * self.round_trip_cost(maker_entry)

    # ---------- money ----------
    def sides_cost(self, qty: float, entry: float, exit: float,
                   maker_entry: bool = False, maker_exit: bool = False) -> dict:
        """Fee and slippage in quote currency for one round trip."""
        q = abs(float(qty))
        entry_notional = q * abs(float(entry))
        exit_notional = q * abs(float(exit))
        entry_fee = entry_notional * self.fee_rate(maker_entry)
        exit_fee = exit_notional * self.fee_rate(maker_exit)
        slippage = (entry_notional + exit_notional) * self.slippage
        return {
            "entry_fee": entry_fee,
            "exit_fee": exit_fee,
            "fees": entry_fee + exit_fee,
            "slippage": slippage,
            "total": entry_fee + exit_fee + slippage,
        }

    def net_pnl(self, is_long: bool, entry: float, exit: float, qty: float,
                maker_entry: bool = False, maker_exit: bool = False) -> dict:
        """Gross PnL minus fees and slippage. Same formula in backtest and paper."""
        q = abs(float(qty))
        if is_long:
            gross = (float(exit) - float(entry)) * q
        else:
            gross = (float(entry) - float(exit)) * q
        cost = self.sides_cost(q, entry, exit, maker_entry, maker_exit)
        return {
            "gross": gross,
            "fees": cost["fees"],
            "slippage": cost["slippage"],
            "cost": cost["total"],
            "net": gross - cost["total"],
        }

    # ---------- viability ----------
    def expected_profit_per_trade(self, rr: float, win_rate: float,
                                  cost_frac: float | None = None,
                                  stop_frac: float | None = None) -> dict:
        """Expected profit per trade in units of the risk (R), before/after cost.

        `stop_frac` is the stop distance as a share of price (e.g. 1.5*ATR/price).
        With it, the round-trip cost is multiplied by 1/stop_frac to become R.
        Without it, cost is reported as a share of notional (not comparable to R).
        """
        rr = float(rr)
        win_rate = min(1.0, max(0.0, float(win_rate)))
        gross_r = win_rate * rr - (1.0 - win_rate)
        cost = self.round_trip_cost() if cost_frac is None else float(cost_frac)
        cost_r = None
        if stop_frac is not None and float(stop_frac) > 0:
            cost_r = cost / float(stop_frac)
        net_r = None if cost_r is None else gross_r - cost_r
        return {
            "gross_r": gross_r,
            "cost_frac": cost,
            "stop_frac": None if stop_frac is None else float(stop_frac),
            "cost_r": cost_r,
            "net_r": net_r,
            "viable": (net_r is not None and net_r > 0.0),
        }

    def as_dict(self) -> dict:
        return {
            "maker_bps": round(self.maker_fee / BPS, 4),
            "taker_bps": round(self.taker_fee / BPS, 4),
            "slippage_bps": round(self.slippage / BPS, 4),
            "round_trip_market_pct": round(self.round_trip_cost() * 100, 4),
            "round_trip_maker_pct": round(self.round_trip_cost(True) * 100, 4),
        }


def fill_price(reference: float, side: str, slippage: float, exit: bool = False) -> float:
    """Adverse fill: a buy pays up, a sell receives less."""
    ref = float(reference)
    if str(side).upper() in ("BUY", "LONG"):
        return ref * (1.0 + slippage if not exit else 1.0 - slippage)
    return ref * (1.0 - slippage if not exit else 1.0 + slippage)
