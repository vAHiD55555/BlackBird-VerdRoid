"""امتیازدهی خودکار تکنیک‌های تکنیک‌بانک BlackBird.

هر تکنیک تکنیک‌بانک (T01…T14) یک شناسهٔ ثابت دارد و در یک دفتر JSON
نگه داشته می‌شود. این دفتر **هرگز چیزی حذف نمی‌کند**: تکنیک ردشده با امتیاز
منفی و وضعیت ``rejected`` می‌ماند تا دوباره آزمایش نشود.

قاعدهٔ امتیاز (خالص بعد از کارمزد، عدد صحیح):

* بخش بک‌تست: اگر تعداد معامله‌های بک‌تست ≥ ۳۰ باشد،
  ``clamp(round(25 * avg_r), -50, +50)``؛ کمتر از آن صفر.
* بخش ورق/لایو: اگر تعداد معامله‌های بستهٔ واقعی ≥ ۵ باشد،
  ``clamp(round(20 * avg_r), -40, +40)``؛ کمتر از آن صفر.
* جریمهٔ افت سرمایه: اگر بیشترین افت (بک‌تست یا ورق) از ۱۰٪ بگذرد، −۱۰.
* اصلاح دستی اپراتور: ``manual_adjust`` با یادداشت (پیش‌فرض ۰).

``score = backtest + paper + dd_penalty + manual_adjust``

وضعیت هر تکنیک از روی شواهد تعیین می‌شود:

* ``untested``: هیچ مدرکی نیست.
* ``collecting``: مدرک هست ولی به حد نصاب معامله نرسیده.
* ``positive``: امتیاز ≥ +۱۰ و حداقل یک مدرک به حد نصاب رسیده.
* ``negative``: امتیاز < ۰.
* ``rejected``: امتیاز ≤ −۱۰، یا ≥ ۱۰ معاملهٔ ورق با میانگین R منفی.
* اگر ``manual_status`` تنظیم شده باشد (مثلاً ``paused``) همان می‌ماند.

هر بار که امتیاز تغییر کند یک رکورد به ``history`` اضافه می‌شود
(فقط افزایشی). اجرای دوباره روی همان داده امتیاز را عوض نمی‌کند.

اجرای دستی::

    python -m blackbird.live.technique_scores update --trades /var/trades.jsonl
    python -m blackbird.live.technique_scores show
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

ROOT = Path(__file__).resolve().parents[2]
BANK_MD = ROOT / "Vision" / "BlackBird_Technique_Bank.md"
DEFAULT_SCORES_PATH = ROOT / "data" / "technique_scores.json"

# نگاشت نام scout موتور به کد تکنیک. فقط نگاشت‌های روشن؛ بقیه بدون انتساب می‌مانند.
SCOUT_TECHNIQUE = {
    "simple-trend": "T03",  # مومنتوم مقطعی هفتگی روی ۶ ارز
}

MIN_BACKTEST_TRADES = 30
MIN_PAPER_TRADES = 5
MAX_BACKTEST_POINTS = 50
MAX_PAPER_POINTS = 40
DD_PENALTY_LIMIT = 0.10
DD_PENALTY = -10

STATUS_LABELS_FA = {
    "untested": "آزمایش‌نشده",
    "collecting": "در حال جمع‌آوری داده",
    "positive": "مثبت",
    "negative": "منفی",
    "rejected": "ردشده",
    "paused": "متوقف",
}


def technique_for_scout(scout: Any) -> str:
    """کد تکنیک متناظر با scout موتور، یا رشتهٔ خالی."""
    return SCOUT_TECHNIQUE.get(str(scout or "").strip().lower(), "")


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def scores_path() -> Path:
    raw = os.environ.get("BLACKBIRD_TECHNIQUE_SCORES", "").strip()
    return Path(raw) if raw else DEFAULT_SCORES_PATH


def parse_bank_ids(md_path: Optional[Path] = None) -> List[Dict[str, str]]:
    """شناسه‌ها و نام تکنیک‌ها را از جدول «فهرست تکنیک‌ها» در فایل بانک می‌خواند."""
    path = md_path or BANK_MD
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    start = text.find("فهرست تکنیک‌ها")
    if start == -1:
        return []
    out: List[Dict[str, str]] = []
    for line in text[start:].splitlines():
        line = line.strip()
        if not line.startswith("| T"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) >= 6 and re.fullmatch(r"T\d+", cells[0]):
            out.append({"id": cells[0], "name": cells[1], "market": cells[2],
                        "timeframe": cells[3], "level": cells[4], "start": cells[5]})
    return out


def _blank_entry(code: str, name: str = "", market: str = "", timeframe: str = "",
                 level: str = "", start: str = "") -> Dict[str, Any]:
    return {
        "id": code,
        "name": name or code,
        "market": market,
        "timeframe": timeframe,
        "level": level,
        "start_phase": start,
        "score": 0,
        "status": "untested",
        "manual_status": "",
        "manual_adjust": 0,
        "manual_note": "",
        "backtest": {"n": 0, "avg_r": 0.0, "win_rate": None, "max_dd": None,
                     "source": "", "period": ""},
        "paper": {"n": 0, "avg_r": 0.0, "wins": 0, "pnl": 0.0, "max_dd": None,
                  "trades": 0},
        "breakdown": {"backtest": 0, "paper": 0, "dd_penalty": 0, "manual": 0},
        "last_updated": None,
        "history": [],
        "notes": "",
    }


def load_registry(path: Optional[Path] = None) -> Dict[str, Any]:
    path = path or scores_path()
    if not path.exists():
        return {"schema": 1, "techniques": [], "updated": None}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("techniques"), list):
        raise ValueError("technique scores registry is not a valid object")
    return data


def save_registry(registry: Dict[str, Any], path: Optional[Path] = None) -> None:
    path = path or scores_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    registry["updated"] = time.time()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(registry, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def sync_bank(registry: Dict[str, Any], md_path: Optional[Path] = None) -> List[str]:
    """تکنیک‌های بانک را به دفتر اضافه می‌کند. هیچ تکنیکی حذف نمی‌شود."""
    known = {e["id"]: e for e in registry["techniques"]}
    added: List[str] = []
    for row in parse_bank_ids(md_path):
        code = row["id"]
        entry = known.get(code)
        if entry is None:
            entry = _blank_entry(code, row["name"], row["market"],
                                 row["timeframe"], row["level"], row["start"])
            registry["techniques"].append(entry)
            known[code] = entry
            added.append(code)
        else:
            # به‌روزرسانی فقط فیلدهای توصیفی؛ امتیاز و تاریخ دست نمی‌خورد.
            entry["name"] = row["name"] or entry.get("name", code)
            entry["market"] = row["market"] or entry.get("market", "")
            entry["timeframe"] = row["timeframe"] or entry.get("timeframe", "")
            entry["level"] = row["level"] or entry.get("level", "")
            entry["start_phase"] = row["start"] or entry.get("start_phase", "")
    return added


def _stats_from_trades(trades: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    n = 0
    total_r = 0.0
    wins = 0
    pnl = 0.0
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for t in trades:
        r = t.get("r_multiple")
        if r is None:
            continue
        n += 1
        r = float(r)
        total_r += r
        if r > 0:
            wins += 1
        pnl += float(t.get("pnl") or 0.0)
        equity += float(t.get("pnl") or 0.0)
        peak = max(peak, equity)
        if peak - equity > max_dd:
            max_dd = peak - equity
    avg_r = total_r / n if n else 0.0
    return {"n": n, "avg_r": avg_r, "wins": wins, "pnl": pnl,
            "max_dd_abs": max_dd}


def collect_paper_trades(trades: Iterable[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """معامله‌های بسته را بر اساس تکنیک گروه می‌کند.

    هر معامله یا فیلد ``technique`` دارد یا از ``scout`` نگاشت می‌شود.
    """
    out: Dict[str, List[Dict[str, Any]]] = {}
    for t in trades:
        code = str(t.get("technique") or "").strip().upper()
        if not code:
            code = technique_for_scout(t.get("scout"))
        if not code:
            continue
        out.setdefault(code, []).append(t)
    return out


def derive_status(score: int, n_bt: int, n_paper: int, paper_avg_r: float,
                  manual_status: str = "", previous_status: str = "") -> str:
    if manual_status:
        return manual_status
    if previous_status == "rejected" and score < 10:
        # ردشده می‌ماند تا شواهد مثبت قوی دوباره بازش کند؛ حذف نمی‌شود.
        return "rejected"
    if n_bt == 0 and n_paper == 0:
        return "untested"
    if (n_paper >= 10 and paper_avg_r < 0) or score <= -10:
        return "rejected"
    if score < 0:
        return "negative"
    if score >= 10 and (n_bt >= MIN_BACKTEST_TRADES or n_paper >= 10):
        return "positive"
    return "collecting"


def recompute_entry(entry: Dict[str, Any], paper_trades: List[Dict[str, Any]]) -> bool:
    """امتیاز یک تکنیک را از روی شواهد حساب می‌کند. اگر امتیاز عوض شد True."""
    bt = entry.get("backtest") or {}
    n_bt = int(bt.get("n") or 0)
    avg_r_bt = float(bt.get("avg_r") or 0.0)
    bt_points = (_clamp(int(round(25 * avg_r_bt)), -MAX_BACKTEST_POINTS, MAX_BACKTEST_POINTS)
                 if n_bt >= MIN_BACKTEST_TRADES else 0)

    stats = _stats_from_trades(paper_trades)
    entry["paper"] = {"n": stats["n"], "avg_r": round(stats["avg_r"], 4),
                      "wins": stats["wins"], "pnl": round(stats["pnl"], 4),
                      "max_dd": None, "trades": stats["n"]}
    n_paper = stats["n"]
    paper_points = (_clamp(int(round(20 * stats["avg_r"])), -MAX_PAPER_POINTS, MAX_PAPER_POINTS)
                    if n_paper >= MIN_PAPER_TRADES else 0)

    dd_values = [float(x) for x in (bt.get("max_dd"), entry["paper"].get("max_dd"))
                 if isinstance(x, (int, float))]
    dd_penalty = DD_PENALTY if dd_values and max(dd_values) > DD_PENALTY_LIMIT else 0
    manual = _clamp(int(entry.get("manual_adjust") or 0), -100, 100)

    score = bt_points + paper_points + dd_penalty + manual
    old_score = int(entry.get("score") or 0)
    had_history = bool(entry.get("history"))
    entry["breakdown"] = {"backtest": bt_points, "paper": paper_points,
                          "dd_penalty": dd_penalty, "manual": manual}
    entry["score"] = score
    entry["status"] = derive_status(score, n_bt, n_paper, stats["avg_r"],
                                    str(entry.get("manual_status") or ""),
                                    str(entry.get("status") or ""))
    if score != old_score or not had_history:
        ts = time.time()
        entry["last_updated"] = ts
        entry.setdefault("history", []).append({
            "ts": ts,
            "score": score,
            "delta": score - old_score,
            "reason": (f"backtest={bt_points} paper={paper_points} "
                       f"dd={dd_penalty} manual={manual}; "
                       f"n_bt={n_bt} n_paper={n_paper} paper_avg_r={round(stats['avg_r'], 3)}"),
        })
        return True
    return False


def update_scores(trades: Iterable[Dict[str, Any]],
                  path: Optional[Path] = None,
                  md_path: Optional[Path] = None) -> Dict[str, Any]:
    """دفتر را از بانک همگام و امتیاز همه را از روی معامله‌ها به‌روز می‌کند."""
    existed = (path or scores_path()).exists()
    registry = load_registry(path)
    added = sync_bank(registry, md_path)
    grouped = collect_paper_trades(trades)
    changed: List[str] = []
    for entry in registry["techniques"]:
        if recompute_entry(entry, grouped.get(entry["id"], [])):
            changed.append(entry["id"])
    if changed or added or not existed:
        save_registry(registry, path)
    registry["_changed"] = changed
    return registry


def refresh_from_store(store_path: Any) -> Dict[str, Any]:
    """به‌روزرسانی خودکار پس از بسته‌شدن هر معامله (از فایل معامله‌های موتور)."""
    try:
        return update_scores(_read_trades(Path(store_path)))
    except Exception:
        return {}


def scores_by_code(path: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    """خلاصهٔ امتیاز هر کد برای داشبورد."""
    try:
        registry = load_registry(path)
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for entry in registry.get("techniques", []):
        out[entry["id"]] = {
            "score": int(entry.get("score") or 0),
            "status": entry.get("status", "untested"),
            "status_fa": STATUS_LABELS_FA.get(entry.get("status", "untested"),
                                              entry.get("status", "")),
            "breakdown": entry.get("breakdown", {}),
            "backtest_n": (entry.get("backtest") or {}).get("n", 0),
            "paper_n": (entry.get("paper") or {}).get("n", 0),
            "paper_avg_r": (entry.get("paper") or {}).get("avg_r", 0.0),
            "last_updated": entry.get("last_updated"),
        }
    return out


def render_markdown_table(registry: Dict[str, Any]) -> str:
    lines = ["| کد | تکنیک | امتیاز | وضعیت | بک‌تست (تعداد / میانگین R) | ورق (تعداد / میانگین R) |",
             "|---|---|---:|---|---|---|"]
    for e in sorted(registry.get("techniques", []), key=lambda x: x["id"]):
        bt = e.get("backtest") or {}
        pp = e.get("paper") or {}
        lines.append(
            f"| `{e['id']}` | {e.get('name', '')} | {int(e.get('score') or 0):+d} | "
            f"{STATUS_LABELS_FA.get(e.get('status', ''), e.get('status', ''))} | "
            f"{int(bt.get('n') or 0)} / {float(bt.get('avg_r') or 0.0):+.2f} | "
            f"{int(pp.get('n') or 0)} / {float(pp.get('avg_r') or 0.0):+.2f} |")
    return "\n".join(lines)


def update_markdown_table(registry: Dict[str, Any], md_path: Optional[Path] = None) -> bool:
    """جدول امتیاز داخل فایل بانک را بین نشانه‌ها بازنویسی می‌کند."""
    path = md_path or BANK_MD
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    start_marker = "<!-- TECHNIQUE_SCORES:START -->"
    end_marker = "<!-- TECHNIQUE_SCORES:END -->"
    if start_marker not in text or end_marker not in text:
        return False
    head, rest = text.split(start_marker, 1)
    _, tail = rest.split(end_marker, 1)
    block = "\n" + render_markdown_table(registry) + "\n"
    new_text = head + start_marker + block + end_marker + tail
    if new_text == text:
        return False
    path.write_text(new_text, encoding="utf-8")
    return True


def _read_trades(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    out: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="BlackBird technique-bank scores")
    sub = parser.add_subparsers(dest="cmd", required=True)
    up = sub.add_parser("update", help="sync bank ids and recompute scores from trades")
    up.add_argument("--trades", default="/var/trades.jsonl")
    up.add_argument("--registry", default="")
    up.add_argument("--markdown", action="store_true", help="also refresh the table in the Vision file")
    sub.add_parser("show", help="print current scores")
    args = parser.parse_args(argv)

    reg_path = Path(args.registry) if getattr(args, "registry", "") else None
    if args.cmd == "update":
        trades = _read_trades(Path(args.trades))
        registry = update_scores(trades, path=reg_path)
        if args.markdown:
            update_markdown_table(registry)
        print("changed:", ", ".join(registry.get("_changed") or []) or "none")
        print(render_markdown_table(registry))
        return 0
    print(render_markdown_table(load_registry(reg_path)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
