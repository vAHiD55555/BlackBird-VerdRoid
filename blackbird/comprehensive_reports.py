"""Comprehensive operational reports with an optional Cloudflare Worker AI review.

The deterministic report is the source of truth. AI review is advisory only and
is never connected to order execution or risk controls.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
_REPORT_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_LAST_AI_CALL = 0.0
_AI_COOLDOWN_SECONDS = 45.0


def _tehran_now() -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Tehran"))
    except Exception:
        return datetime.now(timezone(timedelta(hours=3, minutes=30)))


def _fmt(value: Any, suffix: str = "") -> str:
    if value is None:
        return "نامشخص"
    if isinstance(value, bool):
        return "بله" if value else "خیر"
    if isinstance(value, float):
        return f"{value:,.8f}".rstrip("0").rstrip(".") + suffix
    if isinstance(value, (int, str)):
        return str(value) + suffix
    return json.dumps(value, ensure_ascii=False, default=str)[:500]


def _pick(mapping: Any, *keys: str) -> Any:
    if not isinstance(mapping, dict):
        return None
    for key in keys:
        value = mapping.get(key)
        if value is not None:
            return value
    return None


def load_trade_records(config: Any = None) -> list[dict]:
    """Read trade history without mutating runtime state."""
    var_raw = (getattr(config, "var_dir", None) if config is not None else None)
    var_raw = var_raw or os.environ.get("BLACKBIRD_VAR_DIR") or "var"
    var_dir = Path(var_raw)
    if not var_dir.is_absolute():
        var_dir = ROOT / var_dir

    raw_records: list[dict] = []
    try:
        with (var_dir / "trades.jsonl").open("r", encoding="utf-8") as handle:
            for line in handle:
                if len(raw_records) >= 5000:
                    break
                try:
                    item = json.loads(line)
                    if isinstance(item, dict):
                        raw_records.append(item)
                except (json.JSONDecodeError, ValueError):
                    continue
    except OSError:
        pass
    try:
        live = json.loads((var_dir / "live_state.json").read_text(encoding="utf-8"))
        closed = live.get("closed", []) if isinstance(live, dict) else []
        if isinstance(closed, list):
            raw_records.extend(item for item in closed if isinstance(item, dict))
    except (OSError, json.JSONDecodeError, ValueError, UnicodeDecodeError):
        pass

    dedup: dict[str, dict] = {}
    for item in raw_records:
        identity = str(item.get("id") or "").strip()
        if not identity:
            identity = "|".join(str(item.get(k) or "") for k in
                                ("symbol", "side", "opened", "closed", "entry", "exit"))
        dedup[identity] = item

    def number(value: Any) -> float | None:
        try:
            result = float(value)
            return result if result == result and abs(result) != float("inf") else None
        except (TypeError, ValueError):
            return None

    out = []
    for item in dedup.values():
        entry = number(item.get("entry"))
        exit_price = number(item.get("exit"))
        pnl = number(item.get("pnl", item.get("pnl_usd")))
        fee = number(item.get("fee"))
        if entry is None and exit_price is None and pnl is None:
            continue
        out.append({
            "symbol": str(item.get("symbol") or "نامشخص")[:24],
            "side": str(item.get("side") or "نامشخص")[:12],
            "entry": entry, "exit": exit_price, "pnl": pnl, "fee": fee,
            "reason": str(item.get("reason") or item.get("close_reason") or "")[:120],
            "closed": item.get("closed") or item.get("closed_at"),
            "accounting_complete": item.get("accounting_complete") is True,
        })
    return out[-500:]


def build_report_text(overview: dict, config: Any = None,
                      engine: dict | None = None,
                      security: dict | None = None,
                      trades: list[dict] | None = None) -> str:
    """Build a reproducible Persian report from current server snapshots."""
    overview = overview if isinstance(overview, dict) else {}
    account = overview.get("account") or {}
    market = overview.get("market") or {}
    risk = overview.get("risk") or {}
    journal = overview.get("journal") or {}
    cycle = overview.get("cycle") or {}
    errors = overview.get("errors") or []
    sections = overview.get("sections") or {}
    now = _tehran_now()

    mode = getattr(config, "mode", None) if config is not None else None
    broker = getattr(config, "broker", None) if config is not None else None
    symbol = _pick(market, "symbol") or (getattr(config, "symbol", None) if config else None)
    feed = _pick(market, "feed", "source") or _pick(engine or {}, "feed")
    equity = _pick(account, "equity", "balance")
    initial = _pick(account, "initial", "initial_balance", "start_equity")
    pnl = _pick(account, "realized_pnl", "pnl", "profit_loss")
    if pnl is None and equity is not None and initial is not None:
        try:
            pnl = float(equity) - float(initial)
        except (TypeError, ValueError):
            pnl = None

    lines = [
        "BLACKBIRD — گزارش جامع عملیاتی",
        "=" * 58,
        f"زمان تولید: {now.isoformat()}",
        f"حالت: {_fmt(mode)} | کارگزار: {_fmt(broker)} | نماد: {_fmt(symbol)}",
        "",
        "۱) خلاصه مدیریتی",
        f"وضعیت موتور: {_fmt(_pick(overview, 'status', 'engine_status') or _pick(engine or {}, 'status'))}",
        f"سرمایه/ارزش حساب: {_fmt(equity)}",
        f"سود و زیان ثبت‌شده: {_fmt(pnl)}",
        f"وضعیت توقف: {_fmt(_pick(account, 'halted'))}",
        f"تعداد خطاهای بخش‌ها: {len(errors) if isinstance(errors, list) else 0}",
        "",
        "۲) بازار و کیفیت داده",
        f"نماد: {_fmt(symbol)}",
        f"قیمت آخرین snapshot: {_fmt(_pick(market, 'price'))}",
        f"روند/جهت: {_fmt(_pick(market, 'trend', 'direction'))}",
        f"منبع گزارش‌شده: {_fmt(feed)}",
        f"زمان داده: {_fmt(_pick(market, 'timestamp', 'updated_at'))}",
        f"داده کهنه: {_fmt(_pick(market, 'stale'))}",
        f"وضعیت live فید: {_fmt(_pick(engine or {}, 'feed_live'))}",
        f"آخرین خطای فید: {_fmt(_pick(engine or {}, 'feed_last_error'))}",
        "",
        "۳) ریسک و انضباط",
    ]

    if isinstance(risk, dict):
        for key in sorted(risk):
            if key.lower() in ("secret", "token", "password", "api_key"):
                continue
            value = risk[key]
            if isinstance(value, (str, int, float, bool)) or value is None:
                lines.append(f"{key}: {_fmt(value)}")
            elif isinstance(value, dict):
                lines.append(f"{key}: " + ", ".join(
                    f"{k}={_fmt(v)}" for k, v in list(value.items())[:12]
                    if isinstance(v, (str, int, float, bool)) or v is None
                ))
    else:
        lines.append("اطلاعات ریسک در snapshot موجود نیست.")

    if isinstance(account, dict):
        lines.extend(["", "جزئیات حساب"])
        for key in sorted(account):
            value = account[key]
            if isinstance(value, (str, int, float, bool)) or value is None:
                lines.append(f"{key}: {_fmt(value)}")

    engine_data = engine if isinstance(engine, dict) else {}
    lines.extend([
        "",
        "وضعیت موتور اجرایی",
        f"فایل وضعیت موجود: {_fmt(_pick(engine_data, 'status_file_exists'))}",
        f"وضعیت تازه: {_fmt(_pick(engine_data, 'fresh'))}",
        f"سن وضعیت (ثانیه): {_fmt(_pick(engine_data, 'age_seconds'))}",
        f"آخرین چرخه: {_fmt(_pick(engine_data, 'last_cycle_at'))}",
        f"آخرین خطای موتور: {_fmt(_pick(engine_data, 'last_error'))}",
        f"سفارش اجراشده در آخرین snapshot: {_fmt(_pick(engine_data, 'executed'))}",
        f"حالت موتور: {_fmt(_pick(engine_data, 'mode'))}",
        f"منابع فید: {_fmt(_pick(engine_data, 'feed_sources'))}",
    ])

    lines.extend([
        "",
        "۴) آخرین چرخه و ژورنال",
        f"چرخه: {_fmt(_pick(cycle, 'id', 'cycle_id', 'number'))}",
        f"تصمیم: {_fmt(_pick(cycle, 'decision', 'action', 'step'))}",
        f"علت: {_fmt(_pick(cycle, 'reason', 'explanation'))}",
        f"تعداد رویدادهای ژورنال: {_fmt(_pick(journal, 'entries', 'count'))}",
        f"یکپارچگی ژورنال: {_fmt(_pick(journal, 'ok', 'integrity'))}",
    ])
    recent_entries = _pick(journal, "recent", "entries_recent")
    if isinstance(recent_entries, list) and recent_entries:
        lines.extend(["", "رویدادهای اخیر ژورنال (حداکثر ۲۰ مورد)"])
        for item in recent_entries[-20:]:
            if not isinstance(item, dict):
                continue
            fields_out = []
            for key in ("ts", "timestamp", "kind", "event", "side", "symbol",
                        "price", "reason", "decision", "status"):
                value = item.get(key)
                if value is not None and isinstance(value, (str, int, float, bool)):
                    fields_out.append(f"{key}={_fmt(value)}")
            if fields_out:
                lines.append("- " + " | ".join(fields_out))

    trade_rows = trades if isinstance(trades, list) else []
    known_pnl = [float(t["pnl"]) for t in trade_rows
                 if isinstance(t, dict) and isinstance(t.get("pnl"), (int, float))]
    known_fees = [float(t["fee"]) for t in trade_rows
                  if isinstance(t, dict) and isinstance(t.get("fee"), (int, float))]
    wins = sum(1 for value in known_pnl if value > 0)
    losses = sum(1 for value in known_pnl if value < 0)
    lines.extend([
        "",
        "۵) سابقه معاملات ثبت‌شده (فقط داده‌های موجود)",
        f"تعداد رکوردهای قابل‌خواندن: {len(trade_rows)}",
        f"رکوردهای دارای PnL: {len(known_pnl)}",
        f"برد / باخت: {wins} / {losses}",
        f"مجموع فیلدهای PnL ثبت‌شده: {_fmt(sum(known_pnl)) if known_pnl else 'نامشخص'}",
        f"مجموع کارمزدهای ثبت‌شده: {_fmt(sum(known_fees)) if known_fees else 'نامشخص'}",
        f"رکوردهای دارای accounting_complete: {sum(1 for t in trade_rows if t.get('accounting_complete'))}",
        "توجه: تعریف PnL هر منبع باید جداگانه بررسی شود؛ کارمزد از PnL دوباره کسر نشده است.",
    ])
    if trade_rows:
        lines.append("معاملات اخیر:")
        for item in trade_rows[-12:]:
            lines.append(
                "- " + " | ".join([
                    str(item.get("symbol") or "نامشخص"),
                    str(item.get("side") or "نامشخص"),
                    "ورود=" + _fmt(item.get("entry")),
                    "خروج=" + _fmt(item.get("exit")),
                    "PnL=" + _fmt(item.get("pnl")),
                    "Fee=" + _fmt(item.get("fee")),
                    "علت=" + str(item.get("reason") or "نامشخص"),
                ])
            )

    lines.extend(["", "۶) وضعیت ماژول‌ها"])
    if isinstance(sections, dict):
        for name, value in sections.items():
            if isinstance(value, dict):
                summary = ", ".join(
                    f"{k}={_fmt(v)}" for k, v in list(value.items())[:8]
                    if isinstance(v, (str, int, float, bool)) or v is None
                )
                lines.append(f"{name}: {summary or 'جزئیات ساختاری در داشبورد'}")
            elif isinstance(value, (str, int, float, bool)) or value is None:
                lines.append(f"{name}: {_fmt(value)}")
    if isinstance(security, dict):
        lines.extend(["", "۷) ارزیابی امنیت محلی",
                      f"وضعیت کلی: {_fmt(security.get('overall'))}",
                      f"تعداد موارد ناموفق: {_fmt(security.get('failed_count'))}"])
        for check in security.get("checks", [])[:20]:
            if isinstance(check, dict):
                lines.append(
                    f"- {_fmt(check.get('title'))}: "
                    f"{'سالم' if check.get('ok') else 'نیازمند رسیدگی'} — "
                    f"{_fmt(check.get('detail'))}"
                )

    lines.extend(["", "۸) خطاها و موارد نیازمند رسیدگی"])
    if isinstance(errors, list) and errors:
        for item in errors[:30]:
            if isinstance(item, dict):
                lines.append(f"- {_fmt(item.get('section'))}: {_fmt(item.get('error'))}")
            else:
                lines.append(f"- {_fmt(item)}")
    else:
        lines.append("در snapshot فعلی خطای بخشی گزارش نشده است؛ این موضوع به‌تنهایی اثبات سلامت کامل نیست.")

    lines.extend([
        "",
        "۹) محدودیت و تفسیر",
        "- این گزارش یک snapshot است؛ جایگزین ممیزی سورس، دفتر معاملات و سوابق کامل بازار نیست.",
        "- داده ناموجود با مقدار صفر یکسان نیست و با عنوان «نامشخص» نمایش داده می‌شود.",
        "- این نسخه برای Paper Trading است؛ گزارش و ارزیابی AI هیچ مجوزی برای معامله زنده ایجاد نمی‌کند.",
        "- نظر مدل هوش مصنوعی، در صورت وجود، صرفاً مشورتی است و باید با داده‌های قابل‌ردیابی تطبیق داده شود.",
    ])
    return "\n".join(lines) + "\n"


def _reports_dir() -> Path:
    raw = (os.environ.get("BLACKBIRD_REPORTS_DIR") or "").strip()
    path = Path(raw) if raw else ROOT / "reports"
    if not path.is_absolute():
        path = ROOT / path
    return path / "generated"


def save_report(report_text: str) -> tuple[str, str]:
    report_id = uuid.uuid4().hex
    directory = _reports_dir()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"blackbird-report-{report_id}.txt"
    path.write_text(report_text, encoding="utf-8")
    # Keep disk use bounded: retain the newest 200 generated TXT reports.
    try:
        reports = sorted(directory.glob("blackbird-report-*.txt"),
                         key=lambda item: item.stat().st_mtime, reverse=True)
        for old in reports[200:]:
            old.unlink(missing_ok=True)
    except OSError:
        pass
    return report_id, path.name


def read_report(report_id: str) -> bytes | None:
    if not _REPORT_ID_RE.fullmatch(str(report_id or "")):
        return None
    path = _reports_dir() / f"blackbird-report-{report_id}.txt"
    try:
        return path.read_bytes() if path.is_file() else None
    except OSError:
        return None


def worker_review(report_text: str) -> dict:
    """Optional server-to-server call to a protected Cloudflare Worker."""
    global _LAST_AI_CALL
    url = (os.environ.get("BLACKBIRD_REPORT_WORKER_URL") or "").strip()
    token = (os.environ.get("BLACKBIRD_REPORT_WORKER_TOKEN") or "").strip()
    enabled = (os.environ.get("BLACKBIRD_REPORT_AI_ENABLED") or "0").strip().lower()
    if enabled not in ("1", "true", "yes", "on") or not url:
        return {"available": False, "status": "not_configured",
                "message": "ارزیابی مدل فعال یا پیکربندی نشده است."}
    if not url.startswith("https://"):
        return {"available": False, "status": "invalid_configuration",
                "message": "نشانی Worker باید HTTPS باشد."}
    if not token:
        return {"available": False, "status": "invalid_configuration",
                "message": "توکن احراز هویت Worker تنظیم نشده است."}
    now = time.monotonic()
    if now - _LAST_AI_CALL < _AI_COOLDOWN_SECONDS:
        return {"available": False, "status": "rate_limited",
                "message": "برای کنترل مصرف، بین دو فراخوانی مدل فاصله در نظر گرفته شده است."}
    _LAST_AI_CALL = now

    payload = json.dumps({"report": report_text[:14000]}, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    try:
        timeout = float(os.environ.get("BLACKBIRD_REPORT_AI_TIMEOUT") or "12")
        timeout = max(2.0, min(20.0, timeout))
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read(500_000)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or data.get("ok") is False:
            raise ValueError("Worker returned an invalid response")
        review = str(data.get("review") or data.get("response") or "").strip()
        if not review:
            raise ValueError("Worker response contained no review")
        return {
            "available": True, "status": "completed",
            "model": str(data.get("model") or "Cloudflare Workers AI"),
            "review": review[:12000],
            "generated_at": data.get("generated_at") or time.time(),
        }
    except (urllib.error.URLError, TimeoutError, OSError, ValueError,
            json.JSONDecodeError) as exc:
        return {"available": False, "status": "failed",
                "message": f"فراخوانی Worker موفق نبود: {type(exc).__name__}"}
