# The Constitution → today's code

`constitution/constitution.yaml` is the single source of truth for the rules the
engine applies. This file maps each of the 9 articles to the code that actually
enforces it today, and lists what is only prose.

Status vocabulary:

- `proven` — a test in the repo fails if the rule stops being enforced.
- `unproven` — the rule exists in text or in a module, but no test proves it is
  enforced on the trade path. **Not enforced. Do not claim otherwise.**

Run `python3 -m unittest tests.test_constitution_schema tests.test_rules_parity`
to validate the file and the engine that compiles it. Use the panel button
«اجرای شاهد» (run proofs) to execute every declared test and record the result
in `constitution/proofs.json`.

## Articles

| # | Title | Enforced at (module · stage) | Proof |
|---|-------|------------------------------|-------|
| A1 | Cost principle: edge ≥ 1.5× honest round trip | `blackbird/live/rulebook.py` `RuleBook.cost_price` + `evaluate` step 2 · signal | `tests/test_rules_parity.py`, `tests/test_cost_model.py` |
| A2 | Regime quality: EMA slope + ATR > cost | `blackbird/live/rulebook.py` `ema`, `atr`, `evaluate` steps 1 and 3 · signal | `tests/test_rules_parity.py` |
| A3 | Risk geometry: ATR stop + fixed R:R | `blackbird/live/rulebook.py` `evaluate` (stop/target/confidence) · signal | `tests/test_rules_parity.py` |
| A4 | Sizing: 0.5% risk, 20% notional cap | `blackbird/live/rulebook.py` `RuleBook.size`, `blackbird/live/risk_limits.py` `check_position_size` · sizing | `tests/test_risk_wiring.py` |
| A5 | Daily loss halt at 4% | `blackbird/lifecycle.py` `BlackBird.run_cycle` → `RiskLimits.check_daily_loss` → `KillSwitch.halt` · risk | `tests/test_risk_wiring.py` |
| A6 | Drawdown kill switch at 12% | `blackbird/lifecycle.py` `run_cycle`/`resume`, `blackbird/core/killswitch.py` · risk | `tests/test_risk_wiring.py` |
| A7 | Cadence: cooldown 600 s, 30 trades/day | `blackbird/live/rulebook.py` `evaluate` (trades_today, last_trade_ts), `blackbird/live/risk_limits.py` `max_trades_per_day` · entry | `tests/test_risk_wiring.py` |
| A8 | Access + secret hygiene | `blackbird/security/access.py` `AccessController.decide`, `ADMIN_EXACT`/`ADMIN_PREFIXES`, `security/redact.py` · ops | `tests/test_security_hardening.py`, `tests/test_redact.py` |
| A9 | No trade is a win; fail closed | every `return None` branch of `RuleBook.evaluate` and `ConstitutionEngine.evaluate` · signal | `tests/test_rules_parity.py` |

### Line-level notes

- **A1** — `LiveConfig.round_trip_cost_for(maker_entry=False)` =
  `taker + taker + 2·slip = 0.0006 + 0.0006 + 0.001 = 0.0022` (0.22%).
  `maker_entry=True` = `0.0002 + 0.0006 + 0.001 = 0.0018` (0.18%). The exit leg
  is always taker. `RuleBook.evaluate` rejects a bar when
  `|EMA_fast − EMA_slow| < min_edge_mult · price · cost`. That is the 1.5× rule.
- **A2** — `len(candles) < ema_slow + slope_lookback` is the warm-up guard;
  `atr < min_atr_mult · cost` is the noise guard; direction needs
  `fast > slow and fast > fast_prev and price > slow` (mirror for sells).
- **A3** — `stop = price ∓ atr_mult·ATR`, `target = price ± rr·stop_dist`.
  There is no branch that returns a proposal without both prices.
- **A4** — `size()` = `min(equity·risk_per_trade/risk_per_unit,
  equity·max_position_fraction/entry)`, rounded to 6 decimals.
- **A5/A6** — checked before any proposal in `run_cycle`; `resume()` re-reads the
  drawdown and refuses while it is at or above the limit.
- **A7** — the same two guards exist twice: `RuleBook` before the signal and
  `RiskLimits` in the cycle. They read the same `LiveConfig` fields.
- **A8** — default deny in `decide()`; `/ops/*` and config mutations need admin;
  sessions are `HttpOnly`, `SameSite=Strict`, and secrets go through `redact`.
- **A9** — the empty signal path costs nothing. `ConstitutionEngine` keeps
  `BlockCounts` so the panel can show *why* no trade happened.

## Clauses

| id | Serves | Decision point | Proof |
|----|--------|----------------|-------|
| A1.c1 | A1 | `LiveConfig.round_trip_cost` (market entry) | `tests/test_cost_model.py` |
| A1.c2 | A1 | `LiveConfig.round_trip_cost_for(maker_entry=True)` | `tests/test_cost_model.py` |
| A1.c3 | A1 | exit fee is taker in `RuleBook`/backtest PnL | `tests/test_cost_model.py` |
| C1 | A8 | role order user < employer < admin; admin-only paths | `tests/test_security_hardening.py` |
| C2 | A6 | `KillSwitch.resume` only below drawdown limit | `tests/test_risk_wiring.py` |
| C3 | A9 | strategies are JSON data (`live/bank.py`), no server file edits | `tests/test_bank.py` |
| C4 | A8 | redaction before logs/responses | `tests/test_redact.py` |
| C5 | A5 | 4 consecutive losses start a cooldown; one win resets | `tests/test_risk_wiring.py` |
| C6 | A2 | stale price blocks entry | `tests/test_risk_wiring.py` |
| C7 | A9 | paper only: no live key is loaded on this path | `tests/test_constitution_schema.py` |
| C8 | A1 | 8-hour funding is charged in the research engine | `scripts/h2_prereg.py` (research only) |
| C10 | A7 | every change needs a dry run and a passing proof before enable | `tests/test_constitution_schema.py` |

## Unproven — prose only, NOT enforced

| id | Claim | Reality today |
|----|-------|---------------|
| A9.c1 | Strategy promotion needs ≥ 77% council approval | Threshold appears in `blackbird/ministry/`; no test proves the live cycle refuses below it. |
| A9.c2 | Every trade and every financial day is reported to Telegram and copied to the council | Reporting exists as code (`notify/`, `reporting.py`) but nothing asserts the trader cannot skip it. |
| A3.c1 | Position closes after `max_hold_bars` = 12 bars | The number is real in `live/tracker.py` and the backtest, but no test proves a time exit, and `evaluate` does not apply it. |
| C9 | The lawyer must confirm no conflict before each trade | `blackbird/legal/` exists; the trade path does not call it. |

## Declared but not yet read from the constitution

These parameters are in the file and bounded, but the code that enforces the
rule still uses its own defaults. The panel shows them; changing them does not
change the live engine yet. This is stated again in `reports/OPEN_MIND.md`.

- `session_ttl_sec`, `session_absolute_ttl_sec` (A8) — `security/access.py`
  builds sessions from its own constants and env vars.
- `daily_loss_limit`, `total_loss_limit`, `risk_per_trade`,
  `max_position_fraction`, `max_trades_day`, `cooldown_sec` (A4–A7) — read by
  `LiveConfig`, and `ops.drift_check()` compares the two on every panel load.
  A mismatch is reported as drift; the constitution is not yet the runtime input
  for the live `RuleBook`.

## History

Every panel edit, enable, disable and rollback appends `constitution/history/vNNNN.json`
plus a YAML snapshot, and one line to `index.jsonl`. Files are never rewritten.
`state.json` and `proofs.json` are runtime state and are not committed.
