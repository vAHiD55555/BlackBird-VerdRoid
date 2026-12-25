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

## Server 2: receive the log stream and serve the dashboard

This folder is the second server. One process, one port: it receives the
complete single-line log stream from BotKeep, stores it, runs the analyst and
serves the dashboard itself.

- Stream format (one JSON line per event, unique `id` + UTC `time`):
  `{"v":1,"id":"...","ts":1700000000.0,"time":"...Z","source":"core",
  "kind":"trade_closed","level":"info","meaning":"profit","data":{...}}`.
- Inputs: `POST /api/log/ingest` (JSON `{"lines":[...]}`, JSON array, or raw
  NDJSON body) or the existing `POST /api/events` with `lines`; both need
  `X-BlackBird-Secret`. Optionally replay/tail a shared file with
  `ANALYST_STREAM_FILE` (+ `ANALYST_STREAM_TAIL=1`).
- Dashboard: open `http://<server2>:8099/`. The page reads only
  `GET /api/dashboard` (built from the stored stream + interpretations).
  Protected by the shared secret by default; set `ANALYST_DASHBOARD_PUBLIC=1`
  to open only that read-only endpoint on a private network.

```bash
# on server 2 (no inbound access to BotKeep needed)
ANALYST_SECRET=change-me ANALYST_DASHBOARD_PUBLIC=1 \
ANALYST_DATA_DIR=/var/lib/blackbird-analyst \
python3 -m services.dashboard_analyst.run
# on server 1 (BotKeep):
# BLACKBIRD_ANALYST_URL or BLACKBIRD_DASHBOARD_URL = http://<server2>:8099
# BLACKBIRD_ANALYST_SECRET = change-me
# BLACKBIRD_LOG_STREAM_PATH = var/logs/stream.jsonl
```

When `BLACKBIRD_DASHBOARD_URL` is set, BotKeep stops serving the old
heavy dashboard and serves the light `GET /logs` page (local stream only).
Empty URL = old local dashboard behavior, unchanged.

New env vars: `ANALYST_DASHBOARD_PUBLIC` (`0`), `ANALYST_STREAM_KEEP`
(`0` = keep all; else keep newest N lines, tree counts persist),
`ANALYST_STREAM_FILE` (optional replay path), `ANALYST_STREAM_TAIL` (`0`).
On BotKeep: `BLACKBIRD_DASHBOARD_URL`, `BLACKBIRD_LOG_ONLY`, and
`BLACKBIRD_LOG_STREAM_PATH`.

## API

- `GET /`, `/dashboard`, `/logs` — server-2 dashboard page (strict CSP)
- `GET /api/dashboard?limit=200` — full data tree from stream + analysis
- `GET /api/log/recent?limit=200`, `GET /api/log/tree` — stream lines / tree
- `POST /api/log/ingest` — ingest stream lines (JSON or NDJSON)
- `POST /api/events` — `{"events":[{ "ts": 0, "kind": "watch_note", "data": {...} }], "lines":[...]}`
- `POST /api/analyst/run` — interpret the next batch now
- `GET /api/analyst/dashboard?limit=5` — latest interpretations + `layout`
- `GET /healthz` — `{"status":"ok"}`

Protected routes need `X-BlackBird-Secret: <secret>` (or Bearer token).

## Events forwarded by BlackBird

`trade_opened`, `trade_closed`, `proposal_allowed`, `proposal_vetoed`,
`watch_note`, `watch_quiet`, `watch_error`, `advisor_call`, `engine_error`,
`onduty_state`, `model_free_outcome`, `risk`, `error`.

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
