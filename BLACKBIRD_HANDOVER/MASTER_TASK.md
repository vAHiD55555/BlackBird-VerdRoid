# Master Task

## Goal
One integrated BlackBird build: supplied dashboard design, real exchange market data for paper trading, observable strategy decisions, safe paper-only execution.

## Work sequence
1. Fetch latest default branch HEAD; compare with uploaded source and deployed version if verifiable. Run baseline tests and preserve exact SHA/results.
2. Inspect raw operational reports and trace the first causal engine error. Verify the reported missing governance module still exists.
3. Trace scheduler -> feed -> normalization/validation -> market snapshot -> strategy/RuleBook -> risk -> PaperBroker -> persistence -> API -> dashboard.
4. Fix startup/initialization and strategy invocation defects. Record structured rejection reason codes and metrics: stale data, insufficient candles, spread/cost, volatility, trend conflict, risk cap, cooldown, strategy unavailable, etc. Do not loosen risk controls just to create trades.
5. Connect public read-only exchange data to operational paper cycles. Proposed priority: Bybit, OKX, Bitget, MEXC, subject to current official docs, rate limits, symbol coverage and actual reachability. No API keys should be needed for public data.
6. Normalize symbols, price types, timestamps, OHLCV ordering/precision. Validate schemas, freshness, gaps, duplicates and outliers. Track provider, receive time, exchange time, latency, age and fallback.
7. No silent synthetic fallback in operational paper mode. If all feeds fail or data is stale, block new paper entries and show OFFLINE/STALE/DEGRADED. Synthetic data may remain only for explicit tests/demo.
8. Enforce paper-only at execution boundary. No exchange order endpoints, private account APIs, API keys, withdrawals or live broker fallback. Persist market provenance, strategy version, risk checks and simulated fee/slippage.
9. Port supplied dashboard into existing route/static structure, replacing old dashboard. Preserve auth/API boundaries and all supplied visual assets. Centered logo -> shrink/translate upper-left; text right of logo; progressive reveal; approx. six seconds; mobile and reduced-motion behavior.
10. Run tests, local smoke tests, feed tests and paper cycles. Build one ZIP with release notes, exact commit SHA and checksum.

## Acceptance criteria
- App starts without runtime errors.
- Existing dashboard is replaced and assets resolve.
- Logo starts centered and lands upper-left, with brand text on its right.
- Dashboard identifies real source and freshness; heartbeat derives from actual health/latency.
- Operational paper mode never silently falls back to synthetic prices.
- Stale/offline data blocks new paper entries.
- Strategy invocation and rejection reasons are observable.
- Paper broker only; tests prove no live order calls.
- Complete test report and deployable ZIP delivered.

Do not deploy or alter production settings without explicit user authorization.
