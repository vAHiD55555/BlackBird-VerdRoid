# Architecture and Integration Map

This is a tracing checklist, not a substitute for inspecting current source.

Expected flow:
public exchange REST/WebSocket feed -> provider adapter/normalization -> freshness and schema validation -> canonical market snapshot/candle store -> strategy/RuleBook -> risk/portfolio checks -> PaperBroker -> persistence/reports -> API -> mobile dashboard.

Boundaries:
- Providers are read-only.
- Strategies produce decisions; they do not place exchange orders.
- Risk controls remain independent of strategy scoring.
- PaperBroker is the only permitted execution adapter for this task.
- Dashboard is presentation only; server remains authoritative.
- Authentication and admin authorization remain server-enforced.

Inspect current repository for:
1. Entrypoint and deployment command.
2. Dashboard route, templates and static mount.
3. Market provider interface, exchange adapters and synthetic/mock providers.
4. Scheduler and engine cycle entrypoint.
5. Strategy registry, selection and invocation.
6. Risk manager, sizing, fees/slippage and cooldown.
7. Paper broker and any live broker adapter.
8. Persistence and report schemas.
9. Health/overview API.
10. Tests and CI.

Keep API response shapes backward-compatible where possible. Update all consumers/tests in the same change if a contract must change.
