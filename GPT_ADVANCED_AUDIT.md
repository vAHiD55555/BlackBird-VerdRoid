# GPT-Advanced — Initial Architecture and Source Audit

Date: 2026-12-19
Branch: `GPT-Advanced`
Base commit: `c4ef65e0d1fe94213e67c665194c97468cba553b`
Scope: read-only source inspection; no runtime or exchange calls were made.

## Non-negotiable operating boundary

- All work in this branch only. Never edit `master`.
- Paper trading only. No live orders, exchange credentials, private account APIs, or production deployment.
- No synthetic prices in operational paper mode. If market data is stale/unavailable/ambiguous, block new entries.
- Never relax risk limits to manufacture trade frequency.
- No claim of profitability without independently reconciled, fee-inclusive evidence.
- Every change requires tests and a reviewable evidence trail.

## Four-server target topology

1. **BlackBird Core / BotKeep Cloud — autonomous trading body**
   - Owns canonical constitution, deterministic strategies, public market-data adapters, local state and PaperBroker.
   - Must continue to observe, decide, simulate, manage paper positions and recover without the AI harness or remote supervisory services.
   - A future live path is out of scope and remains disabled.

2. **AI Harness — constrained strategic co-pilot**
   - Can analyze, propose and (in paper mode) steer strategy selection within constitution limits.
   - Must not hold exchange credentials, call broker endpoints, edit core files or alter constitutional invariants.
   - Every instruction is a typed proposal with provenance, expiry and traceable rationale; deterministic core validates it.

3. **Independent Inspector — accounting and forensic auditor**
   - Read-only observer with a separate append-only ledger and independent calculations.
   - Recomputes fills, fees, slippage, funding, realized/unrealized PnL, equity, exposure and drawdown from raw events.
   - Raises discrepancy incidents; it does not repair source records silently.

4. **Independent Risk Firewall / Order Gate — pre-trade veto**
   - Separately validates every order intent before PaperBroker accepts it (and would be mandatory before any future live path).
   - Verifies constitution version/hash, symbol/instrument, side, quantity/notional, stop/target, fee-adjusted edge, exposure, loss limits, freshness, duplicate/idempotency key and kill-switch state.
   - Fail-closed on missing, stale, inconsistent or unsigned inputs. No AI or admin API can bypass hard invariants.
   - If unavailable: paper diagnostics may continue, but no new order is accepted until the gate recovers. No live path is permitted.

## Human decision-safety layer

The user requested protection against impulsive or harmful control changes. Implement this as a neutral system guard, not as a judgment about the user:
- Immediate STOP / kill-switch is always available.
- Risk increases, rule changes, resume after a halt, credential changes and mode changes use a proposal -> impact preview -> cooling-off -> independent validation -> explicit confirmation flow.
- No one-tap increase of leverage, risk, trade frequency or loss limits.
- Runtime UI/API cannot override constitutional hard limits. Changes require versioned constitution history, dry-run, passing tests and a signed release.
- The system must explain the exact reason for blocking an action and provide a safe alternative (e.g. remain paused).

## Verified findings from the current source snapshot

1. Repository default branch is `master`; inspected HEAD was `c4ef65e0d1fe94213e67c665194c97468cba553b`. Branch `GPT-Advanced` was created from this exact HEAD.
2. The handover requires paper-only operation, public read-only market data, no synthetic fallback in operational paper mode, and no deployment without explicit authorization.
3. `main.py` is a synthetic-data demo: it hardcodes `cfg.feed = "synthetic"` and generates 500 random candles. It is not evidence of operational market trading.
4. The BotKeep-style `bb_engine.py` sets `cfg_obj.mode = "paper"` and calls `blackbird.cores.supervisor.run_once`; the actual operational decision path is the three-core pipeline, not the synthetic demo in `main.py`.
5. `CoreAlpha.prepare()` obtains a market snapshot and then separately obtains candles. Those are two feed calls; the code must be checked for provider/source consistency before trusting a signal.
6. `CoreGamma.review()` currently treats failure of the independent dual-price witness as `ok=True` (fallback). That is fail-open behavior and contradicts a strict independent veto.
7. `CoreGamma` checks a zero-quantity probe order before execution. The current review path does not constitute a separate post-fill accounting reconciliation service.
8. `run_live.py` exposes `--mode live`; `LiveConfig` accepts `mode=live`; and `make_broker()` can select Bybit/Binance live brokers when configured. Therefore the repository is not globally paper-only, even though `bb_engine.py` forces paper mode. This is a safety-boundary inconsistency to resolve before any future live consideration.
9. `constitution/README.md` explicitly marks A3.c1 (time exit), A9.c1 (77% strategy approval), A9.c2 (mandatory reporting), and C9 (lawyer confirmation on every trade) as unproven/not enforced. It also documents parameter drift between the constitution and runtime config.
10. The constitution claims a paper-only boundary (C7), but the reachable live runner/broker path above contradicts that claim. The claim must not be treated as proof of enforcement.
11. The repository has no branch protection on `master` and no repository rulesets were returned. The available GitHub connection can create branches and commit files but does not expose branch-protection/ruleset mutation. Exclusive edit permission for this branch is therefore not configured by this agent.

## First engineering priorities

P0 — Restore safe and observable paper execution:
- Trace `run_once -> CoreAlpha.prepare -> RuleBook -> CoreBeta -> CoreGamma -> CoreAlpha.execute -> PaperBroker -> Store/Journal`.
- Add stable rejection codes and per-cycle correlation IDs; expose the exact blocking stage and provider.
- Make the dual-source witness fail-closed for order approval; distinguish unavailable second source from a verified match.
- Bind ticker and candles to a single provider snapshot (or explicitly reject mixed-source decisions).
- Prove that stale/offline/invalid data blocks entries and that no operational path silently uses synthetic data.
- Verify paper fills, position lifecycle, fees, slippage and persistence.

P1 — Reconcile accounting:
- Establish one canonical event ledger and independent inspector ledger.
- Recompute equity and net PnL from fills and all costs; reconcile counters for open, closed and daily trades.
- Never infer profitability from a balance snapshot alone.

P2 — Harden constitutional control:
- Enforce paper-only at the execution boundary, not just in one launcher.
- Make the constitution the actual runtime source for safety parameters, with drift treated as a hard block.
- Close every declared-but-unproven clause or explicitly mark it non-operative.
- Add the Risk Firewall as an independent order-intent validator.

P3 — AI harness integration:
- Typed, expiring proposals only; no direct broker access.
- AI may reduce risk or abstain, never raise hard limits.
- Keep the base engine autonomous when AI is offline.

## Verification status

- Branch creation: verified.
- Static source and handover review: partial, based on GitHub file reads.
- Runtime baseline tests: not run in this environment.
- Live public feed reachability: not tested.
- BotKeep deployment/runtime state: not verified.
- No source code or production configuration has been changed in this audit.
