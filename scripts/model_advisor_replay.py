"""Replay the event advisor on real cached candles: model vs rule-based.

Reads real OKX candles from ``data/pack_v3`` (no key, no download), fires the
explicit event detector, calls the selected free Workers AI model only on
events, and compares two strategies on the SAME events and the SAME locked
risk/cost rules:

  * rule strategy : direction from the event rule (breakout direction / candle
                    direction for volatility and volume events)
  * model strategy: direction from the model proposal (BUY/SELL/HOLD), with
                    stop, target, size and risk cap still locked in code and
                    the expected-profit > fee+slippage gate applied

Writes one JSONL line per call (with the next outcome) and a JSON report.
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

DATA = ROOT / "data" / "pack_v3"
OUT_DIR = ROOT / "reports" / "model_advisor"
OUT_JSON = OUT_DIR / "replay.json"
OUT_MD = OUT_DIR / "REPLAY_FA.md"
LOG = OUT_DIR / "calls.jsonl"
SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT", "LINKUSDT", "SUIUSDT")
TIMEFRAME = "1H"
MONTHS = 24
MAX_EVENTS = 60


def load_candles(symbol: str) -> list:
    path = DATA / f"{symbol}_{TIMEFRAME}_{MONTHS}m.json.gz"
    if not path.exists():
        return []
    rows = json.loads(gzip.open(path, "rb").read().decode("utf-8"))
    return ea.candles_from_rows(rows, ts_in_ms=True)


def write_markdown(report: dict) -> None:
    m = report["model_strategy"]
    r = report["rule_strategy"]
    d = report["difference"]
    sym_lines = []
    for sym, info in (report.get("data") or {}).get("symbols", {}).items():
        sym_lines.append(f"| {sym} | {info.get('bars')} | {info.get('events')} |")
    lines = [
        "# بازپخش مشاور مدل روی رویداد — مدل در برابر قاعده",
        "",
        "Paper only. بدون کلید صرافی و بدون دیپلوی.",
        "",
        "## داده و مدل",
        f"- مدل فعال: `{report['model']}` ({report['model_label']}) — فقط مدل رایگان Workers AI",
        f"- منبع داده: {report['data']['source']}",
        f"- بازه: {report['data']['first']} تا {report['data']['last']}",
        f"- تایم‌فریم: {report['timeframe']} · کندل‌ها: {report['data']['bars_total']}",
        f"- رویدادها: {report['events']} · فراخوانی مدل: {report['calls']}",
        f"- توکن: {report['tokens']['total']} کل · میانگین {report['tokens']['avg_per_call']} در هر فراخوانی",
        f"- میانگین تأخیر: {report['latency_ms_avg']} میلی‌ثانیه",
        f"- JSONL هر فراخوانی: `{report['jsonl']}`",
        "",
        "## تعریف رویداد (فراخوانی فقط سر رویداد، نه هر کندل)",
        f"- شکست سطح: {report['event_definition']['level_breakout']}",
        f"- نوسان غیرعادی: {report['event_definition']['abnormal_volatility']}",
        f"- حجم غیرعادی: {report['event_definition']['abnormal_volume']}",
        f"- کول‌داون بین رویدادها: {report['event_definition']['cooldown_bars']} کندل",
        f"- حداکثر نگهداری: {report['event_definition']['max_hold_bars']} کندل",
        "",
        "## قفل ریسک و دروازه هزینه",
        f"- حد ضرر = {report['locked_rules']['atr_mult']} × ATR(14) — در کد قفل است",
        f"- هدف = {report['locked_rules']['rr']} × فاصله حد ضرر — در کد قفل است",
        f"- ریسک هر معامله = {report['locked_rules']['risk_per_trade']*100:.2f}٪ سرمایه",
        f"- سقف پوزیشن = {report['locked_rules']['max_position_fraction']*100:.0f}٪ سرمایه",
        "- پیشنهاد مدل فقط جهت و دلیل است؛ حد ضرر، هدف و حجم از کد می‌آید.",
        "- دروازه هزینه: سود انتظاری باید بیشتر از کارمزد + لغزش باشد.",
        f"- کارمزد و لغزش: taker {report['cost_model']['taker_bps']}bps، maker {report['cost_model']['maker_bps']}bps، لغزش {report['cost_model']['slippage_bps']}bps هر سمت",
        "",
        "## مقایسه عددی",
        "| شاخص | مدل (پیشنهاد مدل) | قاعده‌محور | تفاوت (مدل − قاعده) |",
        "|---|---:|---:|---:|",
        f"| سود خالص ($) | {m['net']} | {r['net']} | {d['net']} |",
        f"| کارمزد ($) | {m['fees']} | {r['fees']} | {d['fees']} |",
        f"| تعداد معامله | {m['trades']} | {r['trades']} | {d['trades']} |",
        f"| نرخ برد (٪) | {m['win_rate_pct']} | {r['win_rate_pct']} | {d['win_rate_pct']} |",
        f"| برد / باخت | {m['wins']} / {m['losses']} | {r['wins']} / {r['losses']} | — |",
        f"| سود ناخالص ($) | {m['gross']} | {r['gross']} | — |",
        f"| سرمایه پایانی ($) | {m['final_equity']} | {r['final_equity']} | — |",
        "",
        f"**بهتر: {report['better']}** (بر اساس سود خالص).",
        "",
        "## نمادها",
        "| نماد | کندل | رویداد |",
        "|---|---:|---:|",
        *sym_lines,
        "",
        "## نکته صداقت",
        "- این نتیجه روی همان داده تاریخی واقعی و با همان قواعد قفل‌شده است؛ نمونه کوچک است و حکم قطعی نیست.",
        "- مدل فقط روی رویدادها صدا زده شد؛ نسبت فراخوانی به کندل بسیار کوچک است.",
        "- اگر مدل HOLD بدهد یا دروازه هزینه رد کند، معامله‌ای انجام نمی‌شود.",
    ]
    OUT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    candles_by_symbol = {}
    for sym in SYMBOLS:
        c = load_candles(sym)
        if c:
            candles_by_symbol[sym] = c
    if not candles_by_symbol:
        print("no cached real candles found", flush=True)
        return 1

    model = ea.active_model()
    print(f"active model: {model}", flush=True)
    print(f"symbols: {list(candles_by_symbol)}", flush=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    # Each run starts a fresh call log so the JSONL matches this report.
    if LOG.exists():
        LOG.unlink()
    started = time.time()
    cfg = LiveConfig()
    cfg.mode = "paper"
    report = ea.run_replay(
        candles_by_symbol, timeframe=TIMEFRAME, model=model, cfg=cfg,
        costs=CostModel.from_config(cfg), rules=RuleConfig(),
        max_events=MAX_EVENTS, log_path=LOG, write_log=True)
    report["runtime_sec"] = round(time.time() - started, 1)
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    write_markdown(report)
    print(json.dumps({
        "model": report["model"], "events": report["events"],
        "calls": report["calls"], "tokens": report["tokens"],
        "model_strategy": report["model_strategy"],
        "rule_strategy": report["rule_strategy"],
        "difference": report["difference"], "better": report["better"],
        "runtime_sec": report["runtime_sec"],
    }, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
