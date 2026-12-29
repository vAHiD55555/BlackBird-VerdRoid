# BotKeep paper state reset — 2026-12-29

Workload: `d1c17e8f-1c4b-471d-b3dd-39b93d4c2f73`
Branch to deploy after testing: `feat/model-event-advisor` (merge `feat/botkeep-trading-fix` first)
Public site: https://blackbird.loc.cc

## Option A — run the reset script inside the workload

```bash
python scripts/reset_paper_state.py --var-dir /var --backup-suffix 20261229
```

This deletes only `/var/spool/HALT` and rewrites only:
- `/var/live_state.json` -> fresh 1000 USDT state, peak=1000, halted=false, open=null
- `/var/broker_paper.json` -> fresh 1000 USDT cash, qty=0, fees=0
- `/var/trades.jsonl` -> backed up to `/var/trades.jsonl.corrupt-20261229`, then emptied
- `/var/equity_snapshots.jsonl` -> emptied

Nothing else under `/var` is touched.

## Option B — BotKeep API (upload base64 JSON files, then restart)

Set your key locally (never commit it):

```bash
export BOTKEEP_API_KEY='...'
WID=d1c17e8f-1c4b-471d-b3dd-39b93d4c2f73
```

Generate the base64 JSON payloads:

```bash
python3 - <<'PY'
import base64, json, time, os
day = time.strftime("%Y-%m-%d", time.gmtime())
now = time.time()
files = {
  "/var/live_state.json": json.dumps({
    "equity": 1000.0, "day": day, "start_of_day_equity": 1000.0,
    "peak_equity": 1000.0, "trades_today": 0, "last_trade_ts": 0.0,
    "halted": False, "halt_reason": "", "cycles": 0, "updated": now,
    "closed": [], "open": None}),
  "/var/broker_paper.json": json.dumps({
    "cash": 1000.0, "qty": 0.0, "entry": 0.0, "opened": 0.0,
    "entry_fee": 0.0, "fees": 0.0, "ts": now, "realized_pnl": 0.0,
    "trades": 0, "wins": 0, "initial_balance": 1000.0}),
  "/var/trades.jsonl": "",
  "/var/equity_snapshots.jsonl": "",
  # An empty HALT file has halt_reason()=="" so the engine is not frozen.
  "/var/spool/HALT": "",
}
os.makedirs("reset_payloads", exist_ok=True)
for i, (path, text) in enumerate(files.items()):
    b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
    with open(f"reset_payloads/{i}.json", "w") as fh:
        json.dump({"path": path, "content": b64}, fh)
    print(i, path)
PY
```

Upload each file:

```bash
for f in reset_payloads/*.json; do
  curl -sS -X POST \
    "https://api.botkeep.cloud/api/v1/developer/workloads/$WID/files/upload" \
    -H "Authorization: Bearer $BOTKEEP_API_KEY" \
    -H "Content-Type: application/json" \
    --data-binary @"$f"
  echo
done
```

Restart the workload:

```bash
curl -sS -X POST \
  "https://api.botkeep.cloud/api/v1/developer/workloads/$WID/actions" \
  -H "Authorization: Bearer $BOTKEEP_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"action":"restart"}'
```

Notes:
- If the `files/upload` field name differs in your BotKeep tenant, check one
  upload response before sending all five. The script in Option A is the most
  exact reset because it also backs up the corrupt `trades.jsonl`.
- `POST .../actions` with `{"action":"restart"}` starts a fresh engine cycle.
