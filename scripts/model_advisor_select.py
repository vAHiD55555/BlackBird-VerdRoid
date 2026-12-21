"""Short real-event test to pick the free Workers AI model for the advisor.

Only models in ``event_advisor.FREE_MODELS`` (zero price, not paid-only) are
tested.  A few real events are taken from cached OKX candles, each model gets
the same short prompt, and the script records quality (valid JSON, direction
hit on the next 12 bars) and consumption (tokens, latency).  The result is
saved in ``reports/model_advisor/model_selection.json`` and read by the
advisor and the dashboard.

Paper only. No exchange keys, no orders, no deploy.
"""

from __future__ import annotations

import gzip
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from blackbird.live import event_advisor as ea          # noqa: E402
from blackbird.live.config import LiveConfig            # noqa: E402
from blackbird.live.costs import CostModel              # noqa: E402
from blackbird.live.rulebook import RuleConfig          # noqa: E402

OUT = ROOT / "reports" / "model_advisor" / "model_selection.json"
DATA = ROOT / "data" / "pack_v3"
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT", "LINKUSDT", "SUIUSDT")
MAX_EVENTS = 6


def load_candles(symbol: str, timeframe: str = "1H", months: int = 24):
    path = DATA / f"{symbol}_{timeframe}_{months}m.json.gz"
    if not path.exists():
        return []
    rows = json.loads(gzip.open(path, "rb").read().decode("utf-8"))
    return ea.candles_from_rows(rows, ts_in_ms=True)


def pick_events() -> list[tuple[str, list, ea.Event]]:
    """Take real events of every kind from BTCUSDT/ETHUSDT 1H."""
    picked: list[tuple[str, list, ea.Event]] = []
    seen_kinds: set[str] = set()
    for symbol in ("BTCUSDT", "ETHUSDT"):
        candles = load_candles(symbol, "1H")
        if not candles:
            continue
        for ev in ea.scan_events(candles, symbol=symbol, timeframe="1H"):
            # require room for the 12-bar outcome
            if ev.index + ea.MAX_HOLD_BARS >= len(candles):
                continue
            if ev.kind not in seen_kinds or len(picked) < MAX_EVENTS:
                picked.append((symbol, candles, ev))
                seen_kinds.add(ev.kind)
            if len(picked) >= MAX_EVENTS:
                return picked
    return picked


def evaluate_model(model: str, samples) -> dict:
    cfg = LiveConfig()
    rules = RuleConfig()
    costs = CostModel.from_config(cfg)
    valid = 0
    directional = 0
    directional_hits = 0
    tokens_total = 0
    latencies = []
    errors = []
    per_event = []
    for symbol, candles, ev in samples:
        messages = ea.build_prompt(ev, ea._trend_label(candles, ev.index))
        reply = ea.call_workers_ai(model, messages)
        latencies.append(float(reply.get("latency_ms") or 0.0))
        tok = int((reply.get("tokens") or {}).get("total_tokens") or 0)
        tokens_total += tok
        if not reply.get("ok"):
            errors.append(reply.get("error") or "error")
            per_event.append({"kind": ev.kind, "ok": False, "error": reply.get("error")})
            continue
        proposal = ea.parse_proposal(reply.get("text", ""))
        if proposal.get("parsed_json"):
            valid += 1
        outcome = ea._next_move_outcome(candles, ev.index, ea.MAX_HOLD_BARS)
        move = outcome.get("move_pct") or 0.0
        side = proposal["side"]
        hit = None
        if side == "BUY":
            directional += 1
            hit = move > 0
        elif side == "SELL":
            directional += 1
            hit = move < 0
        if hit:
            directional_hits += 1
        per_event.append({
            "symbol": symbol, "kind": ev.kind, "time": ea._iso(ev.ts),
            "rule_side": ev.rule_side, "side": side, "reason": proposal["reason"],
            "next_move_pct": move, "hit": hit, "ok": True,
        })
    n = len(samples)
    valid_rate = valid / n if n else 0.0
    direction_score = (directional_hits / directional) if directional else 0.0
    avg_tokens = tokens_total / n if n else 0.0
    avg_latency = sum(latencies) / len(latencies) if latencies else 0.0
    quality = 0.5 * valid_rate + 0.5 * direction_score
    efficiency = (0.5 * (1.0 - min(1.0, avg_tokens / 400.0))
                  + 0.5 * (1.0 - min(1.0, avg_latency / 5000.0)))
    score = round(0.7 * quality + 0.3 * efficiency, 4)
    return {
        "model": model,
        "label": ea.FREE_MODELS[model]["label"],
        "free": True,
        "events": n,
        "ok_calls": n - len(errors),
        "valid_json_rate": round(valid_rate, 3),
        "directional_calls": directional,
        "directional_hits": directional_hits,
        "direction_hit_rate": round(direction_score, 3),
        "avg_tokens": round(avg_tokens, 1),
        "tokens_total": tokens_total,
        "avg_latency_ms": round(avg_latency, 1),
        "quality_score": round(quality, 4),
        "efficiency_score": round(efficiency, 4),
        "score": score,
        "errors": errors[:3],
        "per_event": per_event,
    }


def main() -> int:
    samples = pick_events()
    if not samples:
        print("no real events found in data/pack_v3", flush=True)
        return 1
    print(f"real events for the short test: {len(samples)}", flush=True)
    results = []
    for model in ea.FREE_MODELS:
        r = evaluate_model(model, samples)
        results.append(r)
        print(f"[{model}] score={r['score']} valid={r['valid_json_rate']} "
              f"dir={r['directional_hits']}/{r['directional_calls']} "
              f"tokens={r['avg_tokens']} latency={r['avg_latency_ms']}ms "
              f"errors={len(r['errors'])}", flush=True)
    # best score; tie-break lower tokens, then lower latency
    results.sort(key=lambda r: (-r["score"], r["avg_tokens"], r["avg_latency_ms"]))
    best = results[0]
    family = "Granite" if "granite" in best["model"] else (
        "PhoneLLM" if "phonellm" in best["model"] else "Mistral")
    reason_fa = (
        f"مدل {best['label']} ({best['model']}) با بالاترین امتیاز در تست "
        f"{best['events']} رویداد واقعی انتخاب شد: "
        f"JSON معتبر {round(best['valid_json_rate']*100)}٪، "
        f"برخورد جهت {best['directional_hits']} از {best['directional_calls']}، "
        f"میانگین {best['avg_tokens']} توکن و {best['avg_latency_ms']} میلی‌ثانیه. "
        "فقط مدل‌های رایگان Workers AI آزموده شدند."
    )
    reason_en = (
        f"{best['model']} won the short real-event test: valid JSON "
        f"{round(best['valid_json_rate']*100)}%, direction hit "
        f"{best['directional_hits']}/{best['directional_calls']}, "
        f"avg {best['avg_tokens']} tokens, {best['avg_latency_ms']} ms. "
        "Free Workers AI models only."
    )
    payload = {
        "active_model": best["model"],
        "active_label": best["label"],
        "free_only": True,
        "chosen_at": time.time(),
        "chosen_at_iso": ea._iso(time.time()),
        "tested_events": len(samples),
        "event_samples": [
            {"symbol": s, "kind": ev.kind, "time": ea._iso(ev.ts),
             "price": round(ev.price, 6), "rule_side": ev.rule_side}
            for s, _, ev in samples
        ],
        "score_formula": "0.7*(0.5*valid_json + 0.5*direction_hit) + 0.3*(0.5*token_eff + 0.5*latency_eff)",
        "prompt_tokens_avg": best["avg_tokens"],
        "reason_fa": reason_fa,
        "reason_en": reason_en,
        "candidates": results,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("selected:", best["model"], flush=True)
    print(reason_en, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
