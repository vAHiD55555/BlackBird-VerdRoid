# Smart dashboard: AI activity, data fixes, analyst sidecar

Base branch: `feat/blackbird-parallel` (the branch with the live paper
dashboard: Gemini on-duty watchman, free-rein trader and Workers AI advisor).

## A. Visibility and data fixes

1. **On-duty card** (`/api/model/onduty` + `dashboard/static/model_onduty.js`)
   - Shows the AI Router session (as before) **and** three live lanes:
     - Gemini watchman (`gemini_onduty`): enabled, model(s), ALLOW/VETO,
       NOTE/QUIET/errors, today's calls/cap, last activity, last error.
     - Workers AI advisor (`model_advisor`): active model, calls, last call
       time, free models, last calls.
     - Gemini free-rein trader (`model_free`): off/on, closed trades, losses,
       net PnL, lessons (history stays visible while it is off).
   - When the router has no open session but a lane is calling, the overall
     state is `active` instead of a forever `stopped` card.
   - `/api/overview` now also includes `gemini_onduty`, `model_advisor`,
     `model_free`, `lanes` and `onduty`.
2. **Stats** (`/api/performance` → `ai_vs_system.ai_activity`)
   - Counts Gemini watchman decisions (ALLOW/VETO), watch notes/quiet/errors,
     advisor calls and the free-rein record. Each service has a label, count
     and last time, plus its counter window.
   - **Attribution rule (not faked):** a closed trade is AI-assisted only if
     (1) its open..close interval overlaps an AI router on-duty record, or
     (2) the trade itself is marked model-originated (`scout`/`origin`
     `model-free` or `rationale` mentions `model-free`). Gemini notes/vetoes
     and shadow advisor calls are reported separately and never relabel a
     trade. The rule is in `ai_vs_system.attribution` and
     `/api/performance/trades` (`ai_assisted_rule`).
3. **Data bugs**
   - Journal is the single source for Gemini lifetime counters; QUIET watches
     and watch errors are now journaled. Legacy state-only counters are
     absorbed once in a `kind: baseline` journal row (no history loss, no
     double count).
   - Every counter has a window label: `calls_today` is *today* (resets
     00:00 UTC = 03:30 Tehran); watch/veto counters are *lifetime* (journal).
   - `model_free` `by_side` no longer drops a trade with no side: missing side
     goes to `UNKNOWN`, so `by_side_sum == n` (and `by_symbol_sum == n`).
4. **Advisor freshness** (`/api/model/advisor` + `model_advisor.js`)
   - No cache: calls, `last_call_ts`, `last_call_iso`, `last_call_age_sec`,
     `free_models`, `recent_calls` are read from the live call log on every
     request. The card refreshes every 15 seconds and shows the last few calls.

## B. Helper server

`services/dashboard_analyst/` — see its `README.md`. BlackBird forwards events
with `blackbird/live/analyst_forward.py` (env-gated, bounded queue, short
timeout, drops on failure). The sidecar stores events, batches them every
`ANALYST_INTERVAL_SEC`, asks a free model (Workers AI REST or an
OpenAI-compatible free endpoint), parses Persian JSON/prose, falls back to a
rule-based Persian summary using real counts, and persists interpretations.

## C. Dashboard analysis + layout hint

- `/api/analyst` proxies the sidecar (same origin, strict CSP preserved).
- `dashboard/static/analyst.js` renders the «تحلیل» panel (time-stamped,
  Persian) on mobile, desktop and performance pages.
- Layout hint whitelist: `hero, metrics, openpos, onduty, advisor, analyst`;
  values limited to `order` 0..100, `visible` boolean, `size` sm/md/lg.
  Invalid hints are rejected whole (server, proxy and browser). No colors,
  CSS or code can come from the analyst.
- When the sidecar is unreachable, `/api/analyst` returns `available: false`,
  the panel stays hidden and the dashboard works exactly as before.

## Env vars

BlackBird: `BLACKBIRD_ANALYST_URL`, `BLACKBIRD_ANALYST_SECRET`,
`BLACKBIRD_ANALYST_TIMEOUT` (optional), `BLACKBIRD_GEMINI_ONDUTY_ACTIVE_SEC`
(optional, default 1200), `BLACKBIRD_ADVISOR_ACTIVE_SEC` (optional, default 3600).

Sidecar: `ANALYST_HOST`, `ANALYST_PORT`, `ANALYST_SECRET`, `ANALYST_DATA_DIR`,
`ANALYST_INTERVAL_SEC`, `ANALYST_TIMEOUT`, `ANALYST_MODEL_CHAIN`,
`ANALYST_LLM_URL`, `ANALYST_LLM_KEY`, `ANALYST_LLM_MODEL`,
`ANALYST_CF_ACCOUNT_ID`, `ANALYST_CF_API_TOKEN`.

## Authorship

- Buffy (Freebuff coding agent): 100% of code, tests and docs.
- Other models: 0%.
