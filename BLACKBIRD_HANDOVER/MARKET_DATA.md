# Market Data for Paper Trading

Operational paper decisions must use real public exchange data. Public ticker/candle endpoints should not require credentials. No private account endpoints or order endpoints.

Proposed provider priority: Bybit -> OKX -> Bitget -> MEXC. This is a proposed order, not a claim that each provider has been tested or is reachable. Verify official endpoint docs, rate limits, symbol coverage, current availability and network access.

Minimum normalized record:
- provider and instrument identifier
- normalized symbol
- bid/ask and/or last/mark price, clearly distinguished
- OHLCV candles: open/close time, OHLC, volume
- exchange timestamp and local receive timestamp
- request latency and data age
- validation status and error detail

Reject malformed, unordered, duplicate or incomplete candles; stale quotes/candles; unsupported symbols; mixed spot/derivative instruments; and incomparable price types. Record source changes with each decision.

If all providers fail or data is stale, block new paper entries. Do not fabricate prices. Existing paper positions may use a clearly labeled last-known mark, never presented as live.

PaperBroker: simulated fills only; documented fee/slippage; no exchange credentials or order calls. Persist data provenance, candle timestamps, strategy version, risk checks and simulated fills.

Dashboard states:
- LIVE only after a fresh validated fetch.
- Show provider, symbol, timeframe, last update and age.
- Distinguish PAPER, DEGRADED, STALE and OFFLINE.
- Heartbeat reflects measured health/latency, not decoration.
