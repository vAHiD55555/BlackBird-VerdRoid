# Offload feeds + dashboard to server 2 (paper only)

Goal: BotKeep keeps only the paper trading engines. The dashboard, price feed
worker and news feed worker run on server 2 (SillyDev box
`92.118.206.86:6551`). No exchange keys are used and no real orders are placed.

## Architecture

| Process | Entry point | Writes | Health |
| --- | --- | --- | --- |
| Dashboard | `run_dashboard.py` | `var/dashboard_status.json` | `GET /healthz` on dashboard port |
| Price feed | `scripts/run_feed_prices.py` | `var/feed_prices_status.json` (+ signed webhook) | `GET /healthz` on `20092` |
| News feed | `scripts/run_feed_news.py` | `var/news_feed.jsonl`, `var/feed_news_status.json` | `GET /healthz` on `20093` |

* Dashboard makes **zero outbound market/news calls**. It reads status files,
  `var/news_feed.jsonl`, and engine state files only.
* Price feed uses Gate futures first, then OKX (www), Bitget, MEXC:
  `gate -> okx(www) -> bitget -> mexc`. Forex uses Yahoo Finance chart API
  (`EURUSD=X`, `GBPUSD=X`, `USDJPY=X`); gold uses `GC=F`, with Gate spot
  `XAUT_USDT` as fallback. Every quote carries its `source` label and the
  status feed shows `last_update` / `source`.
* After a price cycle, the feed POSTs one JSON payload per valid symbol to
  `BLACKBIRD_PRICE_WEBHOOK_URL` with header
  `X-BlackBird-Signature: <hex HMAC-SHA256 of raw body>` and
  `X-BlackBird-Signature-Alg: HMAC-SHA256`. It retries 3 times with
  exponential backoff, then drops the payload with a log line. If the URL is
  unset, it logs and continues (feed fails open; trading stays fail-closed and
  never opens an entry on stale prices).
* The dashboard page has a **"سه پردازش، سه وضعیت"** section showing all
  three processes, their alive/stale state and last update time.

## 1. Server 2 setup (dashboard + both feeds)

Use a checkout of branch `feat/offload-feeds-dashboard` on server 2:

```bash
ssh -p 6551 <user>@92.118.206.86
cd ~/BlackBird-VerdRoid
git fetch origin
git checkout feat/offload-feeds-dashboard
git pull --ff-only origin feat/offload-feeds-dashboard
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt   # if requirements.txt exists
```

Create `var/` and keep server 2 status files there. Engine state files from
BotKeep can be copied read-only into server 2 `var/` (rsync/cron or a shared
volume) so the dashboard shows engine state:

```bash
mkdir -p var
# Example periodic sync from BotKeep (run on server 2, replace host/user):
# rsync -az --include='engine_status.json' --include='live_state*.json' \
#   --include='broker_*.json' --include='journal/***' --include='*/' --exclude='*' \
#   <user>@<botkeep-host>:~/BlackBird-VerdRoid/var/ ./var/
```

### Shared environment for server 2

Put these in a private file (for example `~/blackbird-server2.env`, mode 600)
and `set -a; . ~/blackbird-server2.env; set +a`. Never commit secrets.

```bash
export BLACKBIRD_VAR_DIR="$HOME/BlackBird-VerdRoid/var"
export BLACKBIRD_QUIET=1
export BLACKBIRD_REPORTS_ENABLED=0

# Dashboard (UI/state-read only)
export PORT=62001
export HOST=0.0.0.0
export BLACKBIRD_DASHBOARD_STATUS="$BLACKBIRD_VAR_DIR/dashboard_status.json"
# Or run the public web port assigned to the box:
# export PORT=6551

# Price feed
export BLACKBIRD_SYMBOLS="BTCUSDT,ETHUSDT,SOLUSDT,DOGEUSDT,LINKUSDT,SUIUSDT"
export BLACKBIRD_FOREX_SYMBOLS="EURUSD,GBPUSD,USDJPY,XAUUSD"
export BLACKBIRD_FEED_PRICES_FOREX=1
export BLACKBIRD_FEED_TIMEFRAME=1m
export BLACKBIRD_FEED_CANDLES=120
export BLACKBIRD_FEED_PRICES_CYCLE_SECONDS=30
export BLACKBIRD_FEED_PRICES_HEALTH_PORT=20092
export BLACKBIRD_FEED_PRICES_STATUS="$BLACKBIRD_VAR_DIR/feed_prices_status.json"

# Price webhook (set URL to the receiver; keep the secret private)
export BLACKBIRD_PRICE_WEBHOOK_URL="http://<receiver-host>:<port>/<webhook-path>"
export BLACKBIRD_PRICE_WEBHOOK_SECRET="<long-random-secret>"

# News feed
export BLACKBIRD_NEWS_FEEDS="https://www.coindesk.com/arc/outboundfeeds/rss/,https://cointelegraph.com/rss"
export BLACKBIRD_FEED_NEWS_CYCLE_SECONDS=300
export BLACKBIRD_FEED_NEWS_HEALTH_PORT=20093
export BLACKBIRD_NEWS_FEED_JSONL="$BLACKBIRD_VAR_DIR/news_feed.jsonl"
export BLACKBIRD_FEED_NEWS_STATUS="$BLACKBIRD_VAR_DIR/feed_news_status.json"
```

If `BLACKBIRD_PRICE_WEBHOOK_URL` is left unset, the price feed still runs and
logs that the webhook is off. That is fail-open for the feed only.

### Run each process (server 2)

Run all three separately (three terminals, systemd units, or `nohup`):

```bash
set -a; . ~/blackbird-server2.env; set +a

# 1) Dashboard (UI/state only, no outbound market/news calls)
nohup python3 run_dashboard.py > var/logs/dashboard.log 2>&1 &

# 2) Price feed
nohup python3 scripts/run_feed_prices.py > var/logs/feed_prices.log 2>&1 &

# 3) News feed
nohup python3 scripts/run_feed_news.py > var/logs/feed_news.log 2>&1 &
```

One-shot checks (useful before daemonizing):

```bash
python3 scripts/run_feed_prices.py --once
python3 scripts/run_feed_news.py --once
```

Health endpoints:

```bash
curl -sS http://127.0.0.1:62001/healthz    # dashboard
curl -sS http://127.0.0.1:20092/healthz    # price feed
curl -sS http://127.0.0.1:20093/healthz    # news feed
```

Public checks: `http://92.118.206.86:62001/healthz` (or the port assigned to
the box), and the dashboard page section shows all three processes, their
alive/stale state and last update times.

Status files to inspect when something dies:

```bash
cat var/dashboard_status.json
cat var/feed_prices_status.json
cat var/feed_news_status.json
tail -n 20 var/logs/feed_prices.log var/logs/feed_news.log var/logs/dashboard.log
```

## 2. BotKeep setup (engine only)

BotKeep must no longer run `run_dashboard.py` as the all-in-one launcher
(unless `BLACKBIRD_LEGACY_SUPERVISOR=1` is explicitly set for legacy use).
Run only the paper engines there; they keep using the free live feeds for
their own decisions, while dashboard/feeds are offloaded to server 2.

Environment on BotKeep:

```bash
export BLACKBIRD_VAR_DIR="$HOME/BlackBird-VerdRoid/var"
export BLACKBIRD_MODE=paper
export BLACKBIRD_BROKER=auto
export BLACKBIRD_FEED=auto
export BLACKBIRD_SYMBOLS="BTCUSDT,ETHUSDT,SOLUSDT,DOGEUSDT,LINKUSDT,SUIUSDT"
export BLACKBIRD_INTERVAL=5
export BLACKBIRD_KLINES=120
export ENGINE_CYCLE_SECONDS=60
export ENGINE_STATUS_PATH="$BLACKBIRD_VAR_DIR/engine_status.json"

# Forex engine (paper only)
export BLACKBIRD_FOREX_ENABLED=1
export BLACKBIRD_FOREX_BALANCE=100
export BLACKBIRD_FOREX_SYMBOLS="EURUSD,GBPUSD,USDJPY,XAUUSD"
export FOREX_CYCLE_SECONDS=60
export FOREX_STATUS_PATH="$BLACKBIRD_VAR_DIR/engine_status_forex.json"

# Paper only: never set real exchange keys
```

Commands on BotKeep (engine processes only):

```bash
# Crypto paper engine
nohup python3 bb_engine.py > var/logs/engine.log 2>&1 &

# Separate Forex paper engine (Yahoo FX + GC=F, Gate XAUT fallback)
nohup python3 bb_forex_engine.py > var/logs/forex_engine.log 2>&1 &
```

Do not run `scripts/run_feed_prices.py`, `scripts/run_feed_news.py`, or the
dashboard server on BotKeep. If BotKeep's process manager still points at
`run_dashboard.py`, change its start command to `python3 bb_engine.py` (and
`python3 bb_forex_engine.py` separately). If a webhook receiver is needed on
BotKeep, point server 2's `BLACKBIRD_PRICE_WEBHOOK_URL` at it and use the same
`BLACKBIRD_PRICE_WEBHOOK_SECRET` on both hosts.

## 3. Webhook payload

Example signed payload:

```json
{
  "symbol": "BTCUSDT",
  "timeframe": "1m",
  "last_close": 48302.1,
  "candle_timestamps": ["2026-12-29T13:10:00Z", "..."],
  "indicators": {"sma20": 48200.0, "rsi14": 54.2, "vwap": 48250.0, "trend": "up"},
  "processed_at": "2026-12-29T13:12:03Z",
  "source": "gate",
  "stale": false
}
```

Verify a received body with:

```python
import hmac, hashlib
expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
assert hmac.compare_digest(expected, header_signature)
```

## 4. Rollback / notes

* Paper only: no real orders, no exchange API keys anywhere in this flow.
* Do not merge this branch to the deployed branch without review.
* KataBump, the KataBump account, constitution rules and Gemini on-duty code
  are untouched.
