# BlackBird-AgentBuilder

A handover-ready project for building **BlackBird Guardian**: a Persian-capable conversational operations agent that supervises BlackBird and activates only approved pre-designed strategies under strict policy controls.

## Current decision
**Cloudflare-first free deployment experiment**:
- Workers: API and mobile chat control plane
- Workers AI: bounded managed inference (not self-hosted model weights)
- D1: durable structured state and audit records
- Cron Triggers: scheduled health/market checks within free limits

Do not download model weights or rent GPU for v0.1. Preserve a future self-hosted llama.cpp/vLLM adapter.

## Start here
1. Read [VISION/CONVERSATION_HANDOVER_FA.md](VISION/CONVERSATION_HANDOVER_FA.md).
2. Read [VISION/PROJECT_VISION.md](VISION/PROJECT_VISION.md), [VISION/ARCHITECTURE.md](VISION/ARCHITECTURE.md), and [VISION/CLOUDFLARE_FREE_FIRST_DECISION.md](VISION/CLOUDFLARE_FREE_FIRST_DECISION.md).
3. Execute [DoIt/MASTER_PROMPT.md](DoIt/MASTER_PROMPT.md).
4. Follow [DoIt/ACCEPTANCE_TESTS.md](DoIt/ACCEPTANCE_TESTS.md).

## Non-negotiable rules
- First complete assigned tasks using existing approved tools and scripts.
- Do not invent completion, test results, deployment status, or repository state.
- Paper trading only in v0.1.
- Guardian may activate only registered Core strategies through a narrow authenticated interface.
- New scripts are proposals; Guardian cannot approve or execute its own unapproved code.
- No arbitrary shell execution, self-granted permissions, or direct live-trading authority.
- Core owns final risk enforcement and trading execution.

## Implementation status (2026-12-14)

Guardian v0.1 first vertical slice is implemented and tested locally:

- Persian mobile chat API + UI (`guardian/api.py`, `guardian/static/index.html`)
- Provider-neutral model interface with mock, OpenAI-compatible and Workers AI adapters
- USER / ADMIN auth plus the `BLACKBIRD_OPERATOR` agent identity and permission matrix
- Deterministic policy engine, fail-closed `WAIT` behavior, emergency pause
- Append-only, hash-chained audit log in a portable sqlite file
- Deterministic market-regime classifier and registered-strategy selector
- Core HTTP adapter built from the real Core source (`/health`, `/ops/status`,
  `/api/auth/password` with a low-privilege operator account, `/api/strategies/activate`)
- Script proposal, static checks and Admin-only approval; execution is disabled
- Passive security checks with a mandatory target allowlist

Run the tests: `python3 -m unittest discover -s tests -t .` — 110 tests, all pass, no network.

**Not done:** no deployment, no live Core round trip, no live model call, no active
security testing, no monitoring probes, no sandbox executor. Details and limits:
[docs/IMPLEMENTATION.md](docs/IMPLEMENTATION.md).

## Quick start

```bash
python3 scripts/make_token.py --user you@example.com --role ADMIN
cp .env.example .env      # set GUARDIAN_SECRET and GUARDIAN_USERS
set -a; . ./.env; set +a
python3 -m guardian       # http://127.0.0.1:8080
```

Provider switching is configuration only: `GUARDIAN_MODEL_PROVIDER=mock|openai_compat|workers_ai`.
Deployment and migration: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).
Security model: [docs/SECURITY.md](docs/SECURITY.md).

Cloudflare account eligibility and a live Workers AI smoke test remain unconfirmed.
