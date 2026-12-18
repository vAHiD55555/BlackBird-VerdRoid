from pathlib import Path

p = Path("blackbird/server.py")
s = p.read_text(encoding="utf-8")
reps = [
    ("from .live.strategy import Strategy\nfrom .market import MarketHub, SyntheticProvider",
     "from .live.strategy import Strategy\nfrom .live import trader_api\nfrom .market import MarketHub, SyntheticProvider"),
    ("def _safe(fn, errors: list, label: str):",
     "def _paper_engine_account_overlay(account: dict) -> dict:\n"
     "    \"\"\"Overlay persisted paper engine account fields onto dashboard accounts.\n\n"
     "    Trader API trades update var/broker_paper.json and var/live_state.json.\n"
     "    When the dashboard is not in engine-status mode, these files still keep\n"
     "    /api/overview account state honest and immediate.\n"
     "    \"\"\"\n"
     "    try:\n"
     "        broker_path = Path(CFG.var_dir) / \"broker_paper.json\"\n"
     "        if broker_path.exists():\n"
     "            b = json.loads(broker_path.read_text(encoding=\"utf-8\"))\n"
     "            if isinstance(b, dict):\n"
     "                for key in (\"cash\", \"qty\", \"entry\", \"realized_pnl\", \"trades\",\n"
     "                            \"wins\", \"fees\", \"initial_balance\"):\n"
     "                    if key in b:\n"
     "                        account[key] = b[key]\n"
     "        state_path = Path(CFG.var_dir) / \"live_state.json\"\n"
     "        if state_path.exists():\n"
     "            st = json.loads(state_path.read_text(encoding=\"utf-8\"))\n"
     "            if isinstance(st, dict):\n"
     "                mapping = ((\"equity\", \"equity\"), (\"peak\", \"peak_equity\"),\n"
     "                           (\"start_of_day\", \"start_of_day_equity\"),\n"
     "                           (\"halted\", \"halted\"), (\"day_key\", \"day\"))\n"
     "                for dest, src in mapping:\n"
     "                    if st.get(src) is not None:\n"
     "                        account[dest] = st[src]\n"
     "    except (OSError, ValueError, json.JSONDecodeError):\n"
     "        pass\n"
     "    return account\n\n\n"
     "def _safe(fn, errors: list, label: str):"),
    ("                \"day_key\": bird.account.day_key,\n                \"source\": \"synthetic-paper\",\n            }\n            risk = _risk_view(bird)",
     "                \"day_key\": bird.account.day_key,\n                \"source\": \"synthetic-paper\",\n            }\n            _paper_engine_account_overlay(account)\n            risk = _risk_view(bird)"),
    ("                \"day_key\": bird.account.day_key,\n                \"source\": \"live-public-paper\",\n            }\n            risk = _risk_view(bird)",
     "                \"day_key\": bird.account.day_key,\n                \"source\": \"live-public-paper\",\n            }\n            _paper_engine_account_overlay(account)\n            risk = _risk_view(bird)"),
    ("        if path in (\"/api/overview\", \"/api/snapshot\"):\n            self._json(build_overview(session))\n            return\n        if path == \"/api/strategies\":",
     "        if path in (\"/api/overview\", \"/api/snapshot\"):\n            self._json(build_overview(session))\n            return\n        if path == \"/api/positions\":\n            self._json(trader_api.positions_payload(CFG))\n            return\n        if path == \"/api/strategies\":"),
    ("        try:\n            body = self._body()\n        except ValueError as exc:\n            self._json({\"ok\": False, \"error\": str(exc)}, 400)\n            return\n\n        if path == \"/api/cycle\":",
     "        try:\n            body = self._body()\n        except ValueError as exc:\n            self._json({\"ok\": False, \"error\": str(exc)}, 400)\n            return\n\n        if path == \"/api/trader/intent\":\n            # role user or admin is allowed; anonymous was already rejected.\n            with LOCK:\n                halted = bool(getattr(STATE[\"bird\"].account, \"halted\", False))\n                result = trader_api.submit_intent(\n                    CFG, body, actor=str(getattr(session, \"email\", \"\") or \"\"),\n                    server_halted=halted,\n                )\n            self._json(result, 200)\n            return\n\n        if path == \"/api/cycle\":"),
]
for old, new in reps:
    if new in s:
        continue
    if s.count(old) != 1:
        raise SystemExit(f"replacement anchor count={s.count(old)} for: {old[:70]!r}")
    s = s.replace(old, new, 1)
p.write_text(s, encoding="utf-8")
print("server.py patched")
