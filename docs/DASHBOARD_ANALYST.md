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

## D. Fixed semantic colour + dynamic glyph language

- Fixed map: `blackbird/live/semantic.py` and its exact mirror
  `dashboard/static/semantic.js`. Keys: `profit`, `loss`, `risk`, `onduty`,
  `veto`, `error`, `quiet`, `unknown`. Unknown input is rejected (`resolve()`
  returns `None`, `require()` raises, JS `BBSemantic.get()` returns `null` and
  `apply()` returns `false`).
- Every meaning has one fixed CSS class (`sem-good`, `sem-bad`, `sem-warn`,
  `sem-active`, `sem-veto`, `sem-error`, `sem-quiet`, `sem-unknown`) and one
  small animated glyph (`trend-up`, `trend-down`, `risk-needle`, `pulse`,
  `veto-blink`, `dot`) in `dashboard/static/semantic.css`.
- Colour is never the only carrier: every badge also shows a short symbol
  (▲ ▼ ◐ ● ✕ ! … ?) and a short Persian label.
- API responses send only meaning keys (`meaning`, `overall.meaning`, risk
  `level`); the browser looks up the fixed map. Analyst reports and the
  analyst panel use the same keys (`interpretations[].meaning`).

## E. Server 1 = complete log stream, server 2 = dashboard + analyst

- **Server 1 (BotKeep / BlackBird Core)**: `blackbird/live/log_stream.py`
  turns every important event into one fixed JSON line:
  `{"v":1,"id":"<unique>","ts":...,"time":"...Z","source":"core",
  "kind":"...","level":"debug|info|warn|error","meaning":"...",
  "data":{...}}`. Kinds: trade open/close, proposal/veto, Gemini watch,
  Workers AI advisor, model-free outcome, risk, errors, on-duty changes.
  Lines are appended to `BLACKBIRD_LOG_STREAM_PATH` (default
  `var/logs/stream.jsonl`) and pushed non-blockingly by `analyst_forward` to
  the second server (`POST /api/events` with `lines`, or directly
  `POST /api/log/ingest`).
- **Server 2**: `services/dashboard_analyst/` now also stores the stream
  (`Store.stream`, dedupe by id, optional `ANALYST_STREAM_KEEP` retention with
  a persistent source→kind tree) and serves the full dashboard itself on the
  same port (`GET /`, `/api/dashboard`, `/api/log/recent`, `/api/log/tree`,
  static `/static/*`). `GET /api/dashboard` is secret-protected by default;
  `ANALYST_DASHBOARD_PUBLIC=1` opens only that read-only endpoint for a
  private panel.
- **BotKeep in log-only mode**: set `BLACKBIRD_DASHBOARD_URL` (second-server
  base URL) or `BLACKBIRD_LOG_ONLY=1`. Then `/dashboard`, `/mobile`,
  `/performance`, `/accounting` redirect to the light `/logs` page, which
  reads only the local stream through `GET /api/log/recent`. When
  `BLACKBIRD_DASHBOARD_URL` is empty (and log-only is not forced), nothing
  changes: the old dashboard works locally and `/api/analyst` still proxies
  when `BLACKBIRD_ANALYST_URL` is set.
- Local test without a second server: run the sidecar with
  `ANALYST_DATA_DIR=/tmp/bb ANALYST_STREAM_FILE=var/logs/stream.jsonl
  ANALYST_DASHBOARD_PUBLIC=1` (optional `ANALYST_STREAM_TAIL=1` to poll the
  file) or run the unit suite.

## Authorship

- Buffy (Freebuff coding agent): 100% of code, tests and docs.
- Other models: 0%.
