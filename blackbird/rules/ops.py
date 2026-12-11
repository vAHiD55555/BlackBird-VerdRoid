"""عملیات پنل Open Mind: نسخه‌بندی، dry-run، دفتر شاهد، پایش و تشخیص رانش."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..live.rulebook import atr, ema
from ..models import Side
from .engine import ConstitutionEngine
from .schema import load_constitution, resolved_parameters, validate

ROOT = Path(__file__).resolve().parent.parent.parent
CONSTITUTION = ROOT / "constitution" / "constitution.yaml"
HISTORY = ROOT / "constitution" / "history"
STATE = ROOT / "constitution" / "state.json"
PROOFS = ROOT / "constitution" / "proofs.json"
FIXTURE = ROOT / "tests" / "fixtures" / "candles_openmind.json"
REAL_CACHE = ROOT / "var" / "cache" / "m3lab" / "um" / "BTCUSDT" / "1h"
SYMBOL = "BTCUSDT"
WINDOW = 120
REPLAY_BARS = 4000
# خروج زمانی (A3.c1) هنوز در قانون نیست؛ همان عدد پیش‌فرض tracker.
MAX_HOLD_BARS = 12


# ---------------------------------------------------------------- وضعیت
def _read_json(p: Path, default: Any) -> Any:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(p: Path, obj: Any) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def state() -> Dict[str, Any]:
    return _read_json(STATE, {"overrides": {}, "version": 1, "enabled": False,
                              "last_proof_run": None})


def save_state(s: Dict[str, Any]) -> None:
    _write_json(STATE, s)


def engine() -> ConstitutionEngine:
    s = state()
    return ConstitutionEngine.from_constitution(str(CONSTITUTION), s.get("overrides") or {})


# ---------------------------------------------------------------- نسخه‌بندی
def _next_version() -> int:
    return len(list(HISTORY.glob("v*.json"))) + 1


def history_list() -> List[Dict[str, Any]]:
    out = []
    for p in sorted(HISTORY.glob("v*.json")):
        d = _read_json(p, {})
        out.append({"version": d.get("version"), "ts": d.get("ts"), "actor": d.get("actor"),
                    "kind": d.get("kind"), "summary": d.get("summary"),
                    "dryrun": {k: (d.get("dryrun") or {}).get(k) for k in
                               ("trades", "expectancy_r", "max_drawdown_pct", "edge_cost_ratio")},
                    "overrides": d.get("overrides")})
    return out


def history_entry(version: int) -> Dict[str, Any]:
    return _read_json(HISTORY / f"v{int(version):04d}.json", {})


def commit_change(actor: str, overrides: Dict[str, float], dryrun: Dict[str, Any],
                  kind: str = "edit", summary: str = "") -> Dict[str, Any]:
    """ثبت یک نسخهٔ جدید (فقط افزودنی). snapshot قانون و نتیجهٔ dry-run ذخیره می‌شود."""
    info = load_constitution(str(CONSTITUTION))
    merged = resolved_parameters(info["doc"], overrides)
    HISTORY.mkdir(parents=True, exist_ok=True)
    v = _next_version()
    entry = {
        "version": v, "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "actor": actor or "unknown", "kind": kind, "summary": summary,
        "overrides": overrides, "resolved": merged, "dryrun": dryrun,
        "constitution_sha": _sha(CONSTITUTION),
        "previous_version": v - 1 if v > 1 else None,
    }
    _write_json(HISTORY / f"v{v:04d}.json", entry)
    with (HISTORY / "index.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"version": v, "ts": entry["ts"], "actor": entry["actor"],
                             "summary": summary, "kind": kind}, ensure_ascii=False) + "\n")
    snap = HISTORY / f"v{v:04d}.yaml"
    shutil.copyfile(CONSTITUTION, snap)
    return entry


def rollback(to_version: int, actor: str, dryrun: Dict[str, Any]) -> Dict[str, Any]:
    """بازگشت به نسخهٔ قبلی = نوشتن نسخهٔ جدید با همان بازنویسی‌ها (تاریخ بازنویسی نمی‌شود)."""
    old = history_entry(to_version)
    if not old:
        raise ValueError(f"نسخهٔ {to_version} وجود ندارد")
    return commit_change(actor, old.get("overrides") or {}, dryrun,
                         kind="rollback", summary=f"بازگشت به نسخهٔ {to_version}")


def _sha(p: Path) -> str:
    import hashlib
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16]


# ---------------------------------------------------------------- دادهٔ replay
def _candles() -> List[Any]:
    from ..live.feeds import Candle
    files = sorted(REAL_CACHE.glob("*.zip"))
    if files:
        try:
            sys.path.insert(0, str(ROOT / "scripts"))
            from validate_m3 import load_candles          # noqa: WPS433
            cs, _q = load_candles(files, 3_600_000)
            return cs[-REPLAY_BARS:]
        except Exception:
            pass
    data = _read_json(FIXTURE, [])
    return [Candle(ts=float(d["ts"]), open=d["open"], high=d["high"], low=d["low"],
                   close=d["close"], volume=d.get("volume", 0.0)) for d in data][-REPLAY_BARS:]


# ---------------------------------------------------------------- dry-run
def dryrun(overrides: Dict[str, float], actor: str = "panel") -> Dict[str, Any]:
    """اجرای ویرایش پیشنهادی روی تاریخچهٔ ذخیره‌شده — بدون هیچ فعال‌سازی."""
    eng = ConstitutionEngine.from_constitution(str(CONSTITUTION), overrides)
    candles = _candles()
    if len(candles) < WINDOW + 50:
        return {"ok": False, "error": "تاریخچهٔ کافی برای dry-run موجود نیست"}
    risk = eng.params["risk_per_trade"]
    maxfrac = eng.params["max_position_fraction"]
    hold = MAX_HOLD_BARS
    equity = 10_000.0
    peak = equity
    dd = 0.0
    trades: List[float] = []
    ratios: List[float] = []
    day = None
    trades_today = 0
    last_ts = 0.0
    i = WINDOW
    while i < len(candles) - 2:
        c = candles[i]
        d = int(c.ts // 86_400_000)
        if d != day:
            day, trades_today = d, 0
        prop = eng.evaluate(candles[i - WINDOW + 1:i + 1], c.close, SYMBOL, equity,
                            trades_today, last_ts, c.ts)
        if prop is None:
            i += 1
            continue
        win = candles[i - WINDOW + 1:i + 1]
        closes = [x.close for x in win]
        f, s = ema(closes, eng.params["ema_fast"])[-1], ema(closes, eng.params["ema_slow"])[-1]
        ratios.append(abs(f - s) / max(1e-9, eng.cost_price(c.close)))
        risk_unit = abs(prop.entry - prop.stop)
        qty = min(equity * risk / risk_unit, equity * maxfrac / prop.entry)
        exit_px = None
        j = i + 1
        while j < len(candles) and j <= i + hold:
            b = candles[j]
            if prop.side == Side.BUY:
                if b.low <= prop.stop:
                    exit_px = prop.stop
                    break
                if b.high >= prop.target:
                    exit_px = prop.target
                    break
            else:
                if b.high >= prop.stop:
                    exit_px = prop.stop
                    break
                if b.low <= prop.target:
                    exit_px = prop.target
                    break
            j += 1
        if exit_px is None:
            exit_px = candles[min(j, len(candles) - 1)].close
        fee = (prop.entry + exit_px) * qty * eng.params["taker_fee"]
        pnl = ((exit_px - prop.entry) if prop.side == Side.BUY else (prop.entry - exit_px)) * qty - fee
        budget = equity * risk
        trades.append(pnl / budget if budget else 0.0)
        equity += pnl
        peak = max(peak, equity)
        dd = max(dd, (peak - equity) / peak if peak else 0.0)
        trades_today += 1
        last_ts = candles[min(j, len(candles) - 1)].ts
        i = j + 1

    n = len(trades)
    wins = [t for t in trades if t > 0]
    return {
        "ok": True, "actor": actor, "bars": len(candles),
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "trades": n,
        "expectancy_r": round(sum(trades) / n, 4) if n else 0.0,
        "win_rate_pct": round(len(wins) / n * 100, 1) if n else 0.0,
        "return_pct": round((equity / 10_000.0 - 1) * 100, 2),
        "max_drawdown_pct": round(dd * 100, 2),
        "edge_cost_ratio": round(sum(ratios) / len(ratios), 3) if ratios else 0.0,
        "cost_pct": round(eng.round_trip_cost() * 100, 4),
        "params": eng.params,
    }


# ---------------------------------------------------------------- دفتر شاهد
def run_proofs(timeout: int = 120) -> Dict[str, Any]:
    """هر آزمون اعلام‌شده را واقعاً اجرا می‌کند و نتیجه را ثبت می‌کند."""
    info = load_constitution(str(CONSTITUTION))
    targets = _declared_tests(info["doc"])
    out: Dict[str, Any] = {"ran_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                           "tests": {}}
    for path in sorted(targets):
        p = ROOT / path
        if not p.exists():
            out["tests"][path] = {"exists": False, "passed": False,
                                  "reason": "فایل آزمون وجود ندارد"}
            continue
        if not path.startswith("tests/"):
            out["tests"][path] = {"exists": True, "passed": False,
                                  "reason": "شاهد پژوهشی — خارج از مجموعهٔ unittest"}
            continue
        mod = path.replace("/", ".").replace(".py", "")
        try:
            proc = subprocess.run([sys.executable, "-m", "unittest", mod],
                                  cwd=str(ROOT), capture_output=True, text=True,
                                  timeout=timeout)
            ok = proc.returncode == 0
            tail = (proc.stderr or proc.stdout).strip().splitlines()
            out["tests"][path] = {"exists": True, "passed": ok,
                                  "detail": tail[-1] if tail else "",
                                  "returncode": proc.returncode}
        except subprocess.TimeoutExpired:
            out["tests"][path] = {"exists": True, "passed": False, "reason": "timeout"}
    _write_json(PROOFS, out)
    s = state()
    s["last_proof_run"] = out["ran_at"]
    save_state(s)
    return out


def _declared_tests(doc: Dict[str, Any]) -> List[str]:
    out = []
    for art in doc["articles"]:
        t = (art.get("proof") or {}).get("test")
        if t:
            out.append(t)
        for cl in art.get("clauses") or []:
            t = (cl.get("proof") or {}).get("test")
            if t:
                out.append(t)
    for cl in doc.get("clauses") or []:
        t = (cl.get("proof") or {}).get("test")
        if t:
            out.append(t)
    return out


def proof_report() -> Dict[str, Any]:
    """وضعیت شاهد هر مقاله/بند + آیا اجازهٔ فعال‌سازی دارد."""
    info = load_constitution(str(CONSTITUTION))
    runs = _read_json(PROOFS, {}).get("tests", {})
    out = []
    for art in info["doc"]["articles"]:
        proof = art.get("proof") or {}
        test = proof.get("test") or ""
        res = runs.get(test, {}) if test else {}
        out.append({
            "id": art["id"], "title": art["title"],
            "status": proof.get("status"), "test": test,
            "note": proof.get("note", ""),
            "test_exists": bool(res.get("exists")),
            "test_passed": bool(res.get("passed")),
            "can_enable": bool(proof.get("status") == "proven" and res.get("passed")),
            "reason": _reason(proof, res),
        })
    return {"articles": out, "ran_at": _read_json(PROOFS, {}).get("ran_at")}


def _reason(proof: Dict[str, Any], res: Dict[str, Any]) -> str:
    if proof.get("status") != "proven":
        return "شاهد اثبات نشده — قاعده فقط در متن است"
    if not proof.get("test"):
        return "آزمون اعلام‌نشده"
    if not res:
        return "آزمون اجرا نشده — دکمهٔ «اجرای شاهد» را بزنید"
    if not res.get("exists"):
        return "فایل آزمون وجود ندارد"
    if not res.get("passed"):
        return f"آزمون رد شد ({res.get('detail', '')})"
    return ""


# ---------------------------------------------------------------- پایش
def compliance_replay() -> Dict[str, Any]:
    candles = _candles()
    eng = engine()
    for i in range(WINDOW, len(candles)):
        c = candles[i]
        eng.evaluate(candles[i - WINDOW + 1:i + 1], c.close, SYMBOL, 10_000.0, 0, 0.0, c.ts)
    comp = eng.compliance()
    comp["window_bars"] = len(candles)
    comp["first_ts"] = candles[WINDOW].ts if len(candles) > WINDOW else None
    comp["last_ts"] = candles[-1].ts if candles else None
    return comp


def drift_check() -> Dict[str, Any]:
    """آیا مسیر کد هنوز همان چیزی است که قانون می‌گوید؟"""
    info = load_constitution(str(CONSTITUTION))
    params = resolved_parameters(info["doc"])
    engine_src = (Path(__file__).parent / "engine.py").read_text(encoding="utf-8")
    issues = []
    # فقط پارامترهایی که نقطهٔ اجرایشان خود موتور اعلانی است باید در آن خوانده شوند؛
    # پارامترهای A4-A8 در ماژول‌های ریسک/دسترسی مصرف می‌شوند.
    engine_modules = {"blackbird/rules/engine.py", "blackbird/live/rulebook.py"}
    for art in info["doc"]["articles"]:
        if (art.get("enforcement") or {}).get("module") not in engine_modules:
            continue
        for p in art["parameters"]:
            name = p["name"]
            used = re.search(rf'(?:\bp|self\.params)\["{re.escape(name)}"\]', engine_src)
            if not used:
                issues.append({"kind": "unused_parameter", "parameter": name,
                               "detail": "در موتور خوانده نمی‌شود"})
    # انحراف پیش‌فرض‌های RuleBook از قانون
    from ..live.config import LiveConfig
    cfg = LiveConfig()
    checks = {
        "taker_fee": (cfg.taker_fee, params["taker_fee"]),
        "maker_fee": (cfg.maker_fee, params["maker_fee"]),
        "slip_buffer": (cfg.slip_buffer, params["slip_buffer"]),
        "risk_per_trade": (cfg.risk_per_trade, params["risk_per_trade"]),
        "max_position_fraction": (cfg.max_position_fraction, params["max_position_fraction"]),
        "max_trades_day": (cfg.max_trades_day, params["max_trades_day"]),
        "cooldown_sec": (cfg.cooldown_sec, params["cooldown_sec"]),
        "daily_loss_limit": (cfg.daily_loss_limit, params["daily_loss_limit"]),
        "total_loss_limit": (cfg.total_loss_limit, params["total_loss_limit"]),
    }
    for k, (live_v, cons_v) in checks.items():
        if abs(float(live_v) - float(cons_v)) > 1e-12:
            issues.append({"kind": "default_mismatch", "parameter": k,
                           "detail": f"کد={live_v} قانون={cons_v}"})
    expected_cost = params["taker_fee"] + params["taker_fee"] + 2 * params["slip_buffer"]
    if abs(cfg.round_trip_cost - expected_cost) > 1e-12:
        issues.append({"kind": "cost_mismatch",
                       "detail": f"LiveConfig={cfg.round_trip_cost} قانون={expected_cost}"})
    return {"drifted": bool(issues), "issues": issues,
            "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def monitor_snapshot(cfg=None, account=None) -> Dict[str, Any]:
    s = state()
    eng = engine()
    comp = compliance_replay()
    live = {}
    if cfg is not None:
        live = {
            "mode": getattr(cfg, "mode", "paper"),
            "symbol": getattr(cfg, "symbol", SYMBOL),
            "broker": getattr(cfg, "broker", "paper"),
            "feed": getattr(cfg, "feed", "auto"),
        }
    head = {}
    if account is not None:
        eq = float(getattr(account, "equity", 0.0))
        peak = float(getattr(account, "peak_equity", eq) or eq)
        head = {
            "equity": round(eq, 2),
            "peak_equity": round(peak, 2),
            "halted": bool(getattr(account, "halted", False)),
            "trades_today": getattr(account, "trades_today", 0),
            "drawdown_pct": round((peak - eq) / peak * 100, 2) if peak else 0.0,
            "drawdown_headroom_pct": round(
                eng.params["total_loss_limit"] * 100
                - ((peak - eq) / peak * 100 if peak else 0.0), 2),
            "daily_headroom_pct": round(eng.params["daily_loss_limit"] * 100, 2),
            "trades_headroom": max(0, eng.params["max_trades_day"]
                                   - int(getattr(account, "trades_today", 0))),
        }
    return {
        "mode": "paper",
        "version": s.get("version", 1),
        "enabled": bool(s.get("enabled")),
        "overrides": s.get("overrides") or {},
        "live": live,
        "compliance": comp,
        "risk_headroom": head,
        "drift": drift_check(),
        "proofs_ran_at": _read_json(PROOFS, {}).get("ran_at"),
        "engine": {"source": str(CONSTITUTION.relative_to(ROOT)),
                   "cost_market_pct": round(eng.round_trip_cost() * 100, 4),
                   "cost_maker_pct": round(eng.round_trip_cost(True) * 100, 4)},
    }


def enable(actor: str, dryrun_result: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """فعال‌سازی فقط با شاهد سبز و dry-run موفق از همان پارامترها."""
    pr = proof_report()
    blocked = [a for a in pr["articles"] if not a["can_enable"]]
    if blocked:
        return {"ok": False, "error": "شاهد سبز نیست: " + "، ".join(a["id"] for a in blocked)}
    s = state()
    ov = s.get("overrides") or {}
    dr = dryrun_result or dryrun(ov, actor)
    if not dr.get("ok") or dr.get("trades", 0) <= 0:
        return {"ok": False, "error": "dry-run معامله‌ای تولید نکرد", "dryrun": dr}
    if dr.get("expectancy_r", 0) <= 0:
        return {"ok": False, "error": f"dry-run انتظار منفی دارد ({dr['expectancy_r']}R)",
                "dryrun": dr}
    s["enabled"] = True
    s["version"] = s.get("version", 1)
    save_state(s)
    commit_change(actor, ov, dr, kind="enable", summary="فعال‌سازی با شاهد سبز")
    return {"ok": True, "dryrun": dr, "version": history_list()[-1]["version"] if history_list() else None}


def disable(actor: str) -> Dict[str, Any]:
    s = state()
    s["enabled"] = False
    save_state(s)
    commit_change(actor, s.get("overrides") or {}, dryrun(actor=actor),
                  kind="disable", summary="غیرفعال‌سازی")
    return {"ok": True, "enabled": False}


def propose(actor: str, overrides: Dict[str, float], summary: str = "") -> Dict[str, Any]:
    """ذخیرهٔ ویرایش پیشنهادی به‌عنوان نسخهٔ جدید، همراه نتیجهٔ dry-run."""
    info = load_constitution(str(CONSTITUTION))
    resolved_parameters(info["doc"], overrides)         # اعتبارسنجی نام و بازه
    dr = dryrun(overrides, actor)
    if not dr.get("ok"):
        return {"ok": False, "error": dr.get("error", "dry-run ناموفق")}
    s = state()
    s["overrides"] = overrides
    s["version"] = _next_version()
    s["enabled"] = False                                 # هر تغییر، فعال‌سازی را می‌بندد
    save_state(s)
    entry = commit_change(actor, overrides, dr, kind="edit",
                          summary=summary or "ویرایش پارامترها")
    return {"ok": True, "version": entry["version"], "dryrun": dr, "enabled": False}


def history_candles_count() -> int:
    try:
        return len(_candles())
    except Exception:
        return 0
