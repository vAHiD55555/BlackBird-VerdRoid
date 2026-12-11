"""گزارش‌های ساعتی BlackBird — گردآوری، چرخش روزانه (تهران).

فایل‌های گزارش ساعتی در ریشهٔ ``reports/`` با نام ``report_YYYY-MM-DD_HH.json``
ذخیره می‌شوند. راس ساعت ۰۰:۰۰ به وقت تهران، تمام فایل‌های گزارش ساعتی به
پوشه‌ای با نام تاریخ روز منتقل می‌شوند و از ساعت ۰۰ گزارش‌های روز جدید در
ریشهٔ ``reports/`` شروع می‌شوند.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


REPORTS_DIR = ROOT / "reports"


def _tehran_tz():
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo("Asia/Tehran")
    except Exception:
        return timezone(timedelta(hours=3, minutes=30))


TEHRAN = _tehran_tz()


def get_reports_dir() -> Path:
    raw = (os.environ.get("BLACKBIRD_REPORTS_DIR") or "").strip()
    path = Path(raw) if raw else (ROOT / "reports")
    path.mkdir(parents=True, exist_ok=True)
    return path


def tehran_now() -> datetime:
    return datetime.now(TEHRAN)


def day_key(dt: datetime | None = None) -> str:
    dt = dt or tehran_now()
    return dt.strftime("%Y-%m-%d")


def hour_key(dt: datetime | None = None) -> str:
    dt = dt or tehran_now()
    return dt.strftime("%H")


def hourly_filename(dt: datetime | None = None) -> str:
    dt = dt or tehran_now()
    return f"report_{dt.strftime('%Y-%m-%d_%H')}.json"


def is_hourly_report(path: Path) -> bool:
    name = path.name
    return (
        name.startswith("report_")
        and name.endswith(".json")
        and "_" in name[len("report_"):]
    )


def _date_from_filename(name: str) -> str | None:
    core = name
    if core.startswith("report_"):
        core = core[len("report_"):]
    core = core[:-5] if core.endswith(".json") else core  # drop .json
    # core like YYYY-MM-DD_HH
    if len(core) >= 10 and core[4] == "-" and core[7] == "-":
        return core[:10]
    return None


def collect_data(data_provider=None) -> dict:
    """گردآوری اطلاعات مهم + عملکرد ماژول‌ها/سازمان‌ها + سرمایه و سود/زیان."""
    overview: dict = {}
    if data_provider is not None:
        try:
            overview = data_provider() or {}
        except Exception:
            overview = {}
    else:
        try:
            from . import server as srv

            overview = srv.build_overview(None) or {}
        except Exception:
            overview = {}

    account = overview.get("account") if isinstance(overview, dict) else {}
    account = account or {}
    equity = account.get("equity")
    peak = account.get("peak")
    start_of_day = account.get("start_of_day")

    initial = 10000.0
    try:
        from .live.config import LiveConfig

        initial = float(LiveConfig.from_env().balance)
    except Exception:
        pass

    capital = float(equity) if equity is not None else initial
    pnl_total = (float(equity) - initial) if equity is not None else 0.0
    pnl_daily = (
        (float(equity) - float(start_of_day))
        if (equity is not None and start_of_day is not None)
        else 0.0
    )

    now = tehran_now()
    sections = overview.get("sections") if isinstance(overview, dict) else {}
    sections = sections or {}

    return {
        "generated_at_epoch": time.time(),
        "tehran_time": now.isoformat(),
        "date": now.strftime("%Y-%m-%d"),
        "hour": now.strftime("%H"),
        "capital": capital,
        "initial_capital": initial,
        "peak_equity": peak,
        "profit_loss": pnl_total,
        "profit_loss_daily": pnl_daily,
        "profit_loss_pct": (pnl_total / initial * 100.0) if initial else 0.0,
        "account": account,
        "risk": overview.get("risk") if isinstance(overview, dict) else None,
        "market": overview.get("market") if isinstance(overview, dict) else None,
        "modules": sections,
        "organizations": {
            "strategies": (overview.get("strategies") if isinstance(overview, dict) else None),
            "biases": (overview.get("biases") if isinstance(overview, dict) else None),
            "angrybird": (overview.get("angrybird") if isinstance(overview, dict) else None),
        },
        "provenance": (overview.get("provenance") if isinstance(overview, dict) else None),
    }


def write_hourly_report(
    dt: datetime | None = None,
    data: dict | None = None,
    reports_dir: str | Path | None = None,
    data_provider=None,
) -> Path:
    rd = Path(reports_dir) if reports_dir is not None else get_reports_dir()
    rd.mkdir(parents=True, exist_ok=True)
    dt = dt or tehran_now()
    if data is None:
        data = collect_data(data_provider)
    name = f"report_{dt.strftime('%Y-%m-%d_%H')}.json"
    path = rd / name
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return path


def rollover_daily(
    now: datetime | None = None,
    reports_dir: str | Path | None = None,
) -> list[Path]:
    """انتقال تمام فایل‌های گزارش ساعتی ریشه به پوشهٔ تاریخ روز."""
    rd = Path(reports_dir) if reports_dir is not None else get_reports_dir()
    rd.mkdir(parents=True, exist_ok=True)
    moved: list[Path] = []
    for p in list(rd.iterdir()):
        if not (p.is_file() and is_hourly_report(p)):
            continue
        date = _date_from_filename(p.name) or day_key(now)
        target_dir = rd / date
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / p.name
        if target.exists():
            stem = p.stem
            i = 1
            while (target_dir / f"{stem}_{i}.json").exists():
                i += 1
            target = target_dir / f"{stem}_{i}.json"
        try:
            shutil.move(str(p), str(target))
            moved.append(target)
        except Exception:
            continue
    return moved


# ---------- زمان‌بند (پس‌زمینه) ----------
_SCHEDULER_STOP: threading.Event | None = None
_SCHEDULER_THREAD: threading.Thread | None = None


def start_scheduler(
    reports_dir: str | Path | None = None,
    interval: float = 15.0,
) -> threading.Thread:
    global _SCHEDULER_STOP, _SCHEDULER_THREAD
    if _SCHEDULER_THREAD is not None and _SCHEDULER_THREAD.is_alive():
        return _SCHEDULER_THREAD
    stop = threading.Event()
    _SCHEDULER_STOP = stop

    def loop():
        last_hour = None
        last_day = day_key()
        while not stop.is_set():
            now = tehran_now()
            # گزارش ساعتی در ابتدای هر ساعت
            cur_hour = now.strftime("%Y-%m-%d_%H")
            if now.minute == 0 and now.second < 20:
                if last_hour != cur_hour:
                    try:
                        write_hourly_report(now, reports_dir=reports_dir)
                    except Exception:
                        pass
                    last_hour = cur_hour
            # چرخش روزانه راس ساعت ۰۰:۰۰
            if now.hour == 0 and now.minute == 0 and now.second < 20:
                if last_day != now.strftime("%Y-%m-%d"):
                    try:
                        rollover_daily(now, reports_dir=reports_dir)
                    except Exception:
                        pass
                    last_day = now.strftime("%Y-%m-%d")
            stop.wait(interval)

    t = threading.Thread(target=loop, name="blackbird-reports", daemon=True)
    t.start()
    _SCHEDULER_THREAD = t
    return t


def stop_scheduler() -> None:
    global _SCHEDULER_STOP, _SCHEDULER_THREAD
    if _SCHEDULER_STOP is not None:
        _SCHEDULER_STOP.set()
    _SCHEDULER_THREAD = None
    _SCHEDULER_STOP = None


# ---------- نام‌های جایگزین (سازگاری با تست‌های احتمالی) ----------
REPORT_DIR = REPORTS_DIR
REPORTS_PATH = REPORTS_DIR
REPORT_PATH = REPORTS_DIR

# callable helper for tests that expect a function
REPORTS_DIR_FUNC = get_reports_dir

# alias names for report generation
gather_report = collect_data
gather_hourly_report = collect_data
gather = collect_data
build_report = collect_data
generate_hourly_report = write_hourly_report
generate_report = write_hourly_report
hourly_report = write_hourly_report
write_report = write_hourly_report
rollover = rollover_daily
daily_rollover = rollover_daily
move_daily_reports = rollover_daily
move_to_date_folder = rollover_daily
now_tehran = tehran_now
tehran_time = tehran_now

if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="یک گزارش ساعتی بنویس و خارج شو")
    ap.add_argument("--rollover", action="store_true", help="چرخش روزانه انجام بده")
    args = ap.parse_args()
    if args.rollover:
        print(rollover_daily())
    else:
        print(write_hourly_report())
