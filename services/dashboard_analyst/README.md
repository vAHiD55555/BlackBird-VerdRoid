# Dashboard analyst sidecar

A small standalone service (Python standard library only) that receives
important events from BlackBird, stores them, periodically asks a free
Workers AI model for a short Persian interpretation, and serves the latest
interpretations plus a safe layout hint for the dashboard.

## Run

From the repository root:

```bash
ANALYST_SECRET=change-me \
ANALYST_DATA_DIR=var/analyst \
python3 -m services.dashboard_analyst.run
```

Or from this folder:

```bash
ANALYST_SECRET=change-me python3 run.py
```

Default listen address: `0.0.0.0:8099`.

## BlackBird side (live server)

Set these env vars where the engine and the dashboard server run:

- `BLACKBIRD_ANALYST_URL` — base URL of this sidecar, e.g. `http://10.0.0.5:8099`.
  Empty = forwarding and `/api/analyst` are disabled (dashboard works as before).
- `BLACKBIRD_ANALYST_SECRET` — same value as `ANALYST_SECRET`. Sent as
  `X-BlackBird-Secret`. Never commit it.
- `BLACKBIRD_ANALYST_TIMEOUT` — short HTTP timeout in seconds (default 0.8 for
  forwarding, 1.5 for the dashboard proxy).

The dashboard reads same-origin `GET /api/analyst`; the BlackBird server
proxies it to `GET {BLACKBIRD_ANALYST_URL}/api/analyst/dashboard`.

## Sidecar env

| Var | Default | Meaning |
|---|---|---|
| `ANALYST_HOST` | `0.0.0.0` | Listen host |
| `ANALYST_PORT` | `8099` | Listen port |
| `ANALYST_SECRET` | empty | Shared secret; protected routes fail closed (401) when empty |
| `ANALYST_DATA_DIR` | `var/analyst` | JSONL storage folder |
| `ANALYST_INTERVAL_SEC` | `60` | Batch interval |
| `ANALYST_TIMEOUT` | `12` | Model HTTP timeout |
| `ANALYST_MODEL_CHAIN` | free Workers AI chain | Comma-separated fallback models |
| `ANALYST_LLM_URL` + `ANALYST_LLM_KEY` (+ `ANALYST_LLM_MODEL`) | empty | OpenAI-compatible endpoint (free model) |
| `ANALYST_CF_ACCOUNT_ID` + `ANALYST_CF_API_TOKEN` | empty | Workers AI REST API |

The model key is read from the environment only. When no model/key is
configured or the model fails, the service writes a rule-based Persian
fallback that uses only the real event counts.

## API

- `POST /api/events` — `{"events":[{ "ts": 0, "kind": "watch_note", "data": {...} }]}`
- `POST /api/analyst/run` — interpret the next batch now
- `GET /api/analyst/dashboard?limit=5` — latest interpretations + `layout`
- `GET /healthz` — `{"status":"ok"}`

Protected routes need `X-BlackBird-Secret: <secret>` (or Bearer token).

## Events forwarded by BlackBird

`trade_opened`, `trade_closed`, `proposal_allowed`, `proposal_vetoed`,
`watch_note`, `watch_quiet`, `watch_error`, `advisor_call`, `engine_error`,
`onduty_state`, `model_free_outcome`.

Forwarding is non-blocking: a bounded queue (200) and a daemon worker with a
short timeout. If the sidecar is slow or down, events are dropped; the trading
loop never waits.

## Layout hint

The analyst may only send `{"panels":[{"id":..., "order":0..100,
"visible":true|false, "size":"sm"|"md"|"lg"}], "reason_fa":"..."}` with ids
from `hero, metrics, openpos, onduty, advisor, analyst`. Unknown ids, extra
keys (e.g. colors), bad types, duplicates or out-of-range values reject the
whole hint on the server, in the proxy and in the browser. No colors, CSS or
code can be set by the analyst.
