# Ancient Node v17 Rules - Spec

Source: old BlackBird Node.js v17 engine (`src/strategy/rotator.js`, `src/config.js`, `src/agents/exits.js`).
Ported into the current Python engine as a separate strategy/rule set. Paper only.

## Rules

1. **Weekly cross-sectional momentum rotation (Orbital)** on 6 symbols:
   BTCUSDT, ETHUSDT, SOLUSDT, DOGEUSDT, LINKUSDT, SUIUSDT.
   Rebalance every 168 hours. Rank by past return; long strongest, short weakest.

2. **Three variants blended into one book**:
   - lookback 72h, top=2, gate=False (long-only)
   - lookback 168h, top=2, gate=True (long + short)
   - lookback 168h, skipHours=24, top=3, gate=True (long + short)
   Blend by majority vote; a symbol cannot be both long and short.

3. **Maker entry and maker exit intent.** Fees use the core model:
   Bybit VIP0 maker 2 bps, taker 5.5 bps, slippage 2 bps. Cost gate unchanged.

4. **Disaster stop = 6 x ATR(14) from entry.**

5. **Trailing ladder**, R = 1.5 x ATR (trailing_r_mult, changed from 6.0):
   - below 1R: keep structural stop
   - at 1R: move stop to breakeven (entry)
   - at 2R: lock at least 1R profit, trail 1.5 x ATR behind best price
   - stop only tightens (never loosens)

6. **BTCUSDT EMA(2400) trend gate for longs** (changed from 200):
   longs only when BTC close > EMA(2400) on 1H bars (about 100 days).

7. **Volatility target 45% annualised**, floor 0.3, cap 1.6.
   Drawdown throttle steps (pairs of dd threshold, exposure):
   0.08->0.6, 0.15->0.35, 0.22->0.2. Above 0.22 -> 0.2 (floor).

8. **Risk per trade 0.5% of equity**; max 8 positions; constitution caps
   (max position fraction, gross/net caps) unchanged.

9. **Min notional 15 USD**; **emergency exit 15 min** for stale prices.

## Live paper wiring
- When `BLACKBIRD_ANCIENT_RULES=1` in paper mode, the live tracker uses the
  ancient ladder: R = risk unit (6 x ATR), breakeven and lock start at 1.5R
  (`trailing_r_mult`), trail distance 1.5 ATR. With the flag off the old
  tracker ladder stays unchanged.
- When the flag is on, startup requires `BLACKBIRD_INTERVAL=60` (1H) and
  `BLACKBIRD_KLINES>=2400`. It refuses to start with one error line otherwise.
  The proposal path also rejects shorter feed history at runtime.

## Fail-closed
- Invalid config or data -> no proposals, errors reported.
- No live orders; paper only.
