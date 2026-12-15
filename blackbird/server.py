"""سرور داشبورد BlackBird — فقط standard library (http.server).

مسیرها:
  GET  /                → دموی کهکشان (ناشناس) یا ریدایرکت به داشبورد (عضو)
  GET  /dashboard       → داشبورد (فقط عضو سازمانی)
  GET  /guide           → راهنما (فقط عضو سازمانی)
  GET  /demo            → دموی کهکشان نقطه‌ها
  GET  /api/overview    → نمای یکپارچه (نیازمند جلسه)
  GET  /api/session     → وضعیت نشست
  POST /api/auth/google → ورود با توکن ID گوگل (کوکی HttpOnly)
  POST /api/auth/logout
  POST /api/cycle | /api/series | /api/strategies/*
  POST /api/control     → halt/resume (فقط admin)
  GET  /ops/status      → (admin)

امنیت: default-deny، کوکی HttpOnly + SameSite=Strict، بررسی هم‌مبدأ بودن،
سقف بدنه، هدرهای امنیتی، مسیر ایستا با resolve امن، قفل سراسری وضعیت.
"""

from __future__ import annotations

import hmac
import json
import mimetypes
import os
import re
import secrets
import threading
import time
from dataclasses import fields
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import openmind_api
from .log_backup import init_log_backup, get_log_backup
from .updater import init_updater, get_updater
from .lifecycle import BlackBird
from .live.bank import StrategyBank
from .live.config import LiveConfig
from .live.feeds import AutoFeed
from .live.strategy import Strategy
from .market import MarketHub, SyntheticProvider
from .vercel_feed import VercelFeedProvider, is_vercel_environment
from .live.engine_state import read_engine_state as _read_engine_state
from .models import Account

ROOT = Path(__file__).resolve().parent.parent
DASH = ROOT / "dashboard"
STATIC_DIR = (DASH / "static").resolve()
PAGES = {
    "app": DASH / "index.html",
    "guide": DASH / "guide.html",
    "demo": DASH / "demo.html",
    "openmind": DASH / "openmind.html",
    "mobile": DASH / "mobile.html",
}

COOKIE_NAME = "bb_session"
MAX_BODY = 64 * 1024
# نسخهٔ دارایی‌های استاتیک؛ با هر تغییر CSS/JS یکی بالا برود تا کش مرورگر
# بلافاصله کنار برود (به‌همراه Cache-Control: no-cache برای بازاعتبارسنجی).
ASSET_VERSION = "3.4.0"
# عکس بازار برای همهٔ صفحه‌ها مشترک است تا برچسب «آخرین به‌روزرسانی»
# در داشبورد و راهنما یک عدد باشد، نه زمان هر درخواست.
DATA_TTL_SEC = 10.0


def frame_ancestors() -> list[str]:
    """مبدأهای مجاز برای جای‌گیری در iframe.

    پیش‌فرض خالی است → `frame-ancestors 'none'` و `X-Frame-Options: DENY`.
    فقط مبدأ دقیق پنل/میزبان را بنویسید؛ `*` پذیرفته نمی‌شود تا هرگز
    همهٔ سایت‌ها نتوانند داشبورد را در iframe بگذارند.
    """
    raw = (os.environ.get("BLACKBIRD_FRAME_ANCESTORS") or "").strip()
    if not raw:
        return []
    allowed: list[str] = []
    for item in raw.split():
        item = item.strip()
        if item == "'self'":
            allowed.append(item)
        elif item.startswith("https://") and not any(ch in item for ch in "*;,\"\r\n"):
            allowed.append(item)
    return allowed
LOCK = threading.RLock()

# ── وضعیت سرور (در حافظه) ──
CFG = LiveConfig.from_env()


def _initial_market_provider():
    """Selects the public market feed for the Paper dashboard.

    - ``BLACKBIRD_FEED=synthetic`` → SyntheticProvider (explicit synthetic, safe for tests/demo).
    - Vercel(serverless) → VercelFeedProvider (public feed, no key needed).
    - ``BLACKBIRD_FEED=auto`` or any explicit live source
      (bybit/okx/bitget/mexc/binance/frankfurter) → AutoFeed: real public feed
      (Bybit → OKX → Bitget → MEXC; on total failure raises LiveError, never
      silently falls back to synthetic). Paper path only.
    - Any other/unknown value → AutoFeed as well, so operational paper mode never
      silently uses synthetic prices.
    """
    feed_mode = str(getattr(CFG, "feed", "auto") or "auto").strip().lower()
    if feed_mode == "synthetic":
        return SyntheticProvider(seed=11)
    if is_vercel_environment():
        return VercelFeedProvider(
            mode=feed_mode,
            interval=str(getattr(CFG, "interval", "5") or "5"),
        )
    return AutoFeed(mode=feed_mode,
                    interval=str(getattr(CFG, "interval", "5") or "5"))


def _is_public_provider(provider) -> bool:
    if isinstance(provider, VercelFeedProvider):
        return provider.config.mode != "synthetic"
    return isinstance(provider, AutoFeed) and provider.mode != "synthetic"


def _public_feed_source(provider) -> str:
    return (provider.active if isinstance(provider, AutoFeed)
            else provider.last_source) or "public"


STATE = {
    "bird": BlackBird(Account(CFG.balance, CFG.balance, CFG.balance)),
    "hub": MarketHub(_initial_market_provider()),
    "last": None,
    "data": None,
    "data_at": 0.0,
    "data_slot": -1,
}


def market_snapshot():
    """عکس مشترک بازار برای یک «بازهٔ» زمانی (DATA_TTL_SEC).

    همهٔ صفحه‌ها در یک بازه همان عکس و همان زمان تولید را می‌بینند؛ پس
    برچسب «آخرین به‌روزرسانی» در داشبورد و راهنما یکی است — نه زمان
    هر درخواست (که با هر poll چند ثانیه فرق می‌کرد).
    """
    slot = int(time.time() // DATA_TTL_SEC)
    with LOCK:
        if STATE.get("data") is None or STATE.get("data_slot") != slot:
            data = STATE["hub"].snapshot(getattr(CFG, "symbol", "BTCUSDT") or "BTCUSDT")
            STATE["data"] = data
            STATE["data_at"] = float(data.timestamp or time.time())
            STATE["data_slot"] = slot
        return STATE["data"]

# ── ماژول‌های سازمان (singleton) ──
from .architect import Architect
from .cores import CoreAlpha, CoreBeta, CoreGamma
from .governance.config_guard import ConfigGuard
from .legal import LegalAdvisor
from .live.backtest import Backtester
from .live.opportunity import OpportunityScanner
from .ministry import MinistryIntegration
from .models import Side
from .monitor import CORES, CoreLoadMonitor
from .monitor.cost_benefit import CostBenefitFilter
from .monitor.source_monitor import SourceMonitor
from .notify import EmailNotifier, HiddenInformants, MediaMonitor, TelegramChannel
from .notify.telegram_bot import TelegramBot
from .model_report import init_model_reports
from .resources import AIManager
from .security import DigitalShield
from .security.access import Role, init_access_control
from .security.local_watch import init_local_watch

SHIELD = DigitalShield(CFG)
TELEGRAM = TelegramChannel()
INFORMANTS = HiddenInformants(TELEGRAM)
LEGAL = LegalAdvisor()
ARCHITECT = Architect()
OPPS = OpportunityScanner()
BACKTEST = Backtester(CFG)
MEDIA = MediaMonitor()
EMAIL = EmailNotifier()
LOAD_MONITOR = CoreLoadMonitor()
SOURCE_MONITOR = SourceMonitor()
COST_BENEFIT = CostBenefitFilter()
MINISTRY = MinistryIntegration()
AI = AIManager(reports=init_model_reports())
CORE_ALPHA = CoreAlpha(CFG)
CORE_BETA = CoreBeta(CFG)
CORE_GAMMA = CoreGamma(CFG)
CONFIG_GUARD = ConfigGuard(CFG)
TELEGRAM_BOT = TelegramBot(config_guard=CONFIG_GUARD)
BANK = StrategyBank(CFG)
ACCESS = init_access_control()
LOCAL_WATCH = init_local_watch(CFG)

LOG_BACKUP = init_log_backup()
UPDATER = init_updater(repo_path=ROOT, remote="origin", branch="master", interval_sec=3600)

read_engine_state = _read_engine_state

SECRET_RE = re.compile(r"(secret|token|password|passwd|credential|api_key|apikey|private)", re.I)


def mask_secret(name: str, value) -> str:
    if SECRET_RE.search(name or ""):
        return "••••••" if value else ""
    return str(value)


# ── نمای وضعیت ──
def build_snapshot(bird: BlackBird | None = None, cycle=None, data=None) -> dict:
    bird = bird or STATE["bird"]
    data = data or market_snapshot()
    snap = bird.snapshot(cycle if cycle is not None else STATE["last"], data)
    snap["recent"] = bird.recent_entries(40)
    snap["biases"] = bird.biases()
    return snap


def _analysis(engine=None) -> dict:
    """تحلیل صادقانه: هیچ عدد بازاری جعل نمی‌شود."""
    _provider = getattr(STATE.get("hub"), "provider", None)
    live_provider = _is_public_provider(_provider)
    detail = ("هیچ عدد بازاری جعل نشده است. این داشبورد با SyntheticProvider "
              "کار می‌کند؛ مسیر اجرای زنده (Bybit/Binance) در run_live است.")
    supplementary = [
        "داده: SyntheticProvider (Paper)",
        "برای داده واقعی، مسیر run_live با فید bybit/binance",
        "در حالت live، کلید API الزامی است",
    ]
    if engine and engine.get("available"):
        data_source = "engine:" + str(engine.get("feed") or "unknown")
        summary = "دادهٔ بازار از موتور مهندسی (فید: %s) است." % (engine.get("feed") or "نامشخص")
        if engine.get("_live_public"):
            summary = "دادهٔ بازار زندهٔ عمومی بدون کلید است (فید: %s)؛ حساب فقط Paper است." % (engine.get("feed") or "نامشخص")
            detail = ("قیمت از منبع عمومی واقعی خوانده شده (بدون کلید API)؛ "
                      "هیچ عددی جعل نشده و اجرای معامله فقط Paper است.")
            supplementary = [
                "داده: فید عمومی زنده (بدون کلید API)",
                "حساب و چرخه‌ها فقط Paper هستند؛ معاملهٔ زنده انجام نمی‌شود",
            ]
    elif engine and engine.get("_live_attempted"):
        data_source = "no-data"
        summary = "فید عمومی زنده در دسترس نیست؛ هیچ عدد بازاری جعل نشده است."
        detail = "همهٔ منابع عمومی فید شکست خوردند یا نماد پشتیبانی نمی‌شود؛ داشبورد به‌جای دادهٔ ساختگی، no-data نشان می‌دهد."
        supplementary = ["داده: در دسترس نیست (no-data)"]
    elif live_provider and not (engine and engine.get("status_file_exists")):
        try:
            market_snapshot()
            _src = _public_feed_source(_provider)
            data_source = "engine:" + str(_src)
            summary = "دادهٔ بازار زندهٔ عمومی بدون کلید است (فید: %s)؛ حساب فقط Paper است." % _src
            detail = ("قیمت از منبع عمومی واقعی خوانده شده (بدون کلید API)؛ "
                      "هیچ عددی جعل نشده و اجرای معامله فقط Paper است.")
            supplementary = [
                "داده: فید عمومی زنده (بدون کلید API)",
                "حساب و چرخه‌ها فقط Paper هستند؛ معاملهٔ زنده انجام نمی‌شود",
            ]
        except Exception:
            data_source = "no-data"
            summary = "فید عمومی زنده در دسترس نیست؛ هیچ عدد بازاری جعل نشده است."
            detail = "همهٔ منابع عمومی فید شکست خوردند؛ داشبورد به‌جای دادهٔ ساختگی، no-data نشان می‌دهد."
            supplementary = ["داده: در دسترس نیست (no-data)"]
    elif (engine and engine.get("status_file_exists")) or os.environ.get("BOTKEEP_MODE") == "1":
        data_source = "no-data"
        summary = "دادهٔ موتور در دسترس نیست."
        detail = summary
        supplementary = ["داده: در دسترس نیست (no-data)"]
    else:
        data_source = "synthetic-paper"
        summary = "دادهٔ بازار این نمونه شبیه‌سازی‌شده (Paper) است؛ تحلیل زنده فعال نیست."
    return {
        "healthy": True,
        "live": False,
        "data_source": data_source,
        "opinions": [{
            "id": "analysis_provenance",
            "source": "سیستم تحلیل",
            "summary": summary,
            "detail": detail,
            "correctness": 0.0,
            "confidence": "ندارد",
            "supplementary": supplementary,
        }],
    }


def _risk_view(bird: BlackBird) -> dict:
    a = bird.account
    rl = bird.risk_limits
    daily = (a.start_of_day_equity - a.equity) / max(1e-9, a.start_of_day_equity)
    dd = (a.peak_equity - a.equity) / max(1e-9, a.peak_equity)
    return {
        "limits": {
            "daily_loss_pct": rl.max_daily_loss_pct,
            "drawdown_pct": rl.kill_switch_drawdown_pct,
            "risk_per_trade": bird.engine.limits.max_risk_per_trade,
            "max_position_fraction": bird.engine.limits.max_position_fraction,
            "max_trades_per_day": rl.max_trades_per_day,
            "max_consecutive_losses": rl.max_consecutive_losses,
            "cooldown_sec": rl.cooldown_after_loss_ms / 1000.0,
            "min_notional_usd": rl.min_notional_usd,
            "max_symbol_exposure_pct": rl.max_symbol_exposure_pct,
            "max_net_exposure_pct": rl.max_net_exposure_pct,
            "max_open_positions": rl.max_open_positions,
        },
        "usage": {
            "daily_loss_pct": round(max(0.0, daily), 6),
            "drawdown_pct": round(max(0.0, dd), 6),
            "headroom_daily_pct": round(max(0.0, rl.max_daily_loss_pct - max(0.0, daily)), 6),
            "headroom_drawdown_pct": round(max(0.0, rl.kill_switch_drawdown_pct - max(0.0, dd)), 6),
            "trades_today": a.trades_today,
            "consecutive_losses": a.consecutive_losses,
            "cooldown_remaining_sec": max(0, int(a.cooldown_until - time.time())),
        },
    }


def _safe(fn, errors: list, label: str):
    try:
        return fn()
    except Exception as exc:  # بخش خراب نباید کل داشبورد را از کار بیندازد
        errors.append({"section": label, "error": type(exc).__name__})
        return None


def build_overview(user=None) -> dict:
    errors: list = []
    engine = read_engine_state(cfg=CFG)
    engine_file_exists = bool(engine.get("status_file_exists"))
    botkeep_mode = os.environ.get("BOTKEEP_MODE") == "1"
    _hub = STATE.get("hub")
    _provider = getattr(_hub, "provider", None)
    live_public = _is_public_provider(_provider)
    # روی Vercel موتور دائمی/فایل وضعیت وجود ندارد؛ فید عمومی زنده جای آن می‌نشیند.
    # اگر فایل موتور واقعاً موجود باشد (اجرای محلی)، مسیر موتور اولویت دارد.
    use_live_public = live_public and not engine_file_exists
    synthetic_fallback = (not engine_file_exists and not botkeep_mode
                          and isinstance(_provider, SyntheticProvider))
    engine_for_analysis = dict(engine)
    live_data = None
    live_error = None
    if use_live_public:
        try:
            live_data = market_snapshot()
        except Exception as exc:  # همهٔ منابع عمومی شکست خوردند؛ عدد جعل نمی‌شود
            live_error = f"{type(exc).__name__}: {exc}"
            errors.append({"section": "live_feed", "error": type(exc).__name__})
            engine_for_analysis["_live_attempted"] = True
        else:
            engine_for_analysis.update({
                "available": True,
                "_live_public": True,
                "feed": _public_feed_source(_provider),
            })

    with LOCK:
        bird: BlackBird = STATE["bird"]
        data = market_snapshot() if synthetic_fallback else live_data
        cycle = STATE["last"] if (synthetic_fallback or use_live_public) else None
        snap = build_snapshot(bird, cycle, data) if (synthetic_fallback or (use_live_public and live_data is not None)) else None

        if synthetic_fallback:
            account = {
                "equity": bird.account.equity,
                "peak": bird.account.peak_equity,
                "start_of_day": bird.account.start_of_day_equity,
                "halted": bird.account.halted,
                "day_key": bird.account.day_key,
                "source": "synthetic-paper",
            }
            risk = _risk_view(bird)
            market = {
                "symbol": data.symbol,
                "price": data.price,
                "vwap": data.vwap,
                "trend": data.trend,
                "timestamp": data.timestamp,
                "stale": (time.time() - data.timestamp) * 1000 > bird.risk_limits.stale_price_ms,
                "source": "synthetic-paper",
                "feed": "synthetic",
            }
            recent = bird.recent_entries(40)
            journal = {
                "entries": len(bird.journal.entries),
                "ok": bird.journal.verify(),
                "counts": snap.get("counts", {}) if snap else {},
                "recent": recent,
                "source": "synthetic-paper",
            }
            biases = bird.biases()
            angry = snap.get("angrybird", {}) if snap else {}
            strategies = BANK.snapshot()
        elif use_live_public and live_data is not None:
            _feed_name = engine_for_analysis["feed"]
            account = {
                "equity": bird.account.equity,
                "peak": bird.account.peak_equity,
                "start_of_day": bird.account.start_of_day_equity,
                "halted": bird.account.halted,
                "day_key": bird.account.day_key,
                "source": "live-public-paper",
            }
            risk = _risk_view(bird)
            market = {
                "symbol": live_data.symbol,
                "price": live_data.price,
                "vwap": live_data.vwap,
                "trend": live_data.trend,
                "timestamp": live_data.timestamp,
                "stale": (time.time() - live_data.timestamp) * 1000 > bird.risk_limits.stale_price_ms,
                "source": "live-public",
                "feed": _feed_name,
            }
            recent = bird.recent_entries(40)
            journal = {
                "entries": len(bird.journal.entries),
                "ok": bird.journal.verify(),
                "counts": snap.get("counts", {}) if snap else {},
                "recent": recent,
                "source": "live-public",
            }
            biases = bird.biases()
            angry = snap.get("angrybird", {}) if snap else {}
            strategies = BANK.snapshot()
        elif engine.get("available"):
            snap_es = engine.get("engine_status") or {}
            es_snapshot = snap_es.get("snapshot") or {}
            live_state = engine.get("live_state") or {}
            broker = engine.get("broker") or {}

            equity = live_state.get("equity", es_snapshot.get("equity"))
            peak = live_state.get("peak_equity")
            start_of_day = live_state.get("start_of_day_equity")
            halted = live_state.get("halted", es_snapshot.get("kill_switch", False))
            day_key = live_state.get("day")

            account = {
                "equity": equity,
                "peak": peak,
                "start_of_day": start_of_day,
                "halted": bool(halted) if halted is not None else False,
                "day_key": day_key,
                "cash": broker.get("cash"),
                "qty": broker.get("qty"),
                "entry": broker.get("entry"),
                "realized_pnl": broker.get("realized_pnl"),
                "trades": broker.get("trades"),
                "wins": broker.get("wins"),
                "fees": broker.get("fees"),
                "initial_balance": broker.get("initial_balance"),
                "source": "engine",
            }
            risk = _risk_view(bird) if False else {
                "limits": {
                    "daily_loss_pct": CFG.daily_loss_limit,
                    "total_loss_pct": CFG.total_loss_limit,
                    "risk_per_trade_pct": CFG.risk_per_trade,
                    "max_trades_day": CFG.max_trades_day,
                    "cooldown_sec": CFG.cooldown_sec,
                },
                "current": {
                    "drawdown_pct": engine.get("drawdown_pct"),
                    "trades_today": engine.get("trades_today", live_state.get("trades_today")),
                    "max_trades_day": engine.get("max_trades_day", CFG.max_trades_day),
                    "cooldown_ok": engine.get("cooldown_ok"),
                },
                "source": "engine",
            }
            market = {
                "symbol": engine.get("symbol", CFG.symbol),
                "price": engine.get("price"),
                "vwap": None,
                "trend": None,
                "timestamp": es_snapshot.get("ts"),
                "stale": (not bool(engine.get("fresh"))) or bool(engine.get("feed_stale")),
                "source": "engine",
                "feed": engine.get("feed"),
                "feed_live": engine.get("feed_live"),
                "feed_last_tick_at": engine.get("feed_last_tick_at"),
                "feed_last_error": engine.get("feed_last_error"),
                "feed_stale": engine.get("feed_stale"),
                "mode": engine.get("mode"),
                "engine_status": ("ok" if not engine.get("last_error")
                                  and not engine.get("feed_stale") else "error"),
            }
            journal = {
                "entries": engine.get("journal_count", 0),
                "ok": engine.get("journal_ok", True),
                "counts": {},
                "recent": engine.get("journal_recent", []),
                "source": "engine",
            }
            biases = bird.biases()
            angry = {}
            strategies = BANK.snapshot()
            cycle = {
                "step": "engine",
                "executed": engine.get("executed"),
                "reason": engine.get("last_error") or "ok",
                "seconds": engine.get("cycle_seconds"),
                "at": engine.get("last_cycle_at"),
                "source": "engine",
            }
        else:
            # Engine state file exists but is missing/empty/invalid, or BotKeep
            # has no engine file: never fall back to invented numbers.
            account = {
                "equity": None, "peak": None, "start_of_day": None,
                "halted": None, "day_key": None, "source": "no-data",
            }
            risk = {"limits": {}, "current": {}, "source": "no-data"}
            market = {
                "symbol": CFG.symbol, "price": None, "vwap": None, "trend": None,
                "timestamp": None, "stale": True, "source": "no-data", "feed": None,
                "feed_error": live_error,
            }
            journal = {"entries": 0, "ok": None, "counts": {}, "recent": [], "source": "no-data"}
            biases = []
            angry = {}
            strategies = BANK.snapshot()
            cycle = None

    is_admin = bool(user and user.has_role(Role.ADMIN))
    now = float(STATE.get("data_at") or time.time()) if (synthetic_fallback or live_data is not None) else time.time()

    sections = {
        "security": _safe(lambda: {
            "shield": SHIELD.snapshot(),
            "health": SHIELD.health(),
            "watch": LOCAL_WATCH.snapshot(),
            "ids_events": SHIELD.snapshot().get("ids", {}).get("events", [])[-8:] if is_admin else [],
        }, errors, "security"),
        "notify": _safe(lambda: {
            "channel": TELEGRAM.snapshot(),
            "informants": INFORMANTS.snapshot(),
            "verification": "not_tested",
        }, errors, "notify"),
        "legal": _safe(lambda: LEGAL.snapshot(), errors, "legal"),
        "architect": _safe(lambda: ARCHITECT.snapshot(), errors, "architect"),
        "media": _safe(lambda: MEDIA.snapshot(), errors, "media"),
        "monitor": _safe(lambda: LOAD_MONITOR.snapshot(), errors, "monitor"),
        "cost_benefit": _safe(lambda: COST_BENEFIT.snapshot(), errors, "cost_benefit"),
        "ministry": _safe(lambda: MINISTRY.snapshot(), errors, "ministry"),
        "email": _safe(lambda: EMAIL.snapshot(), errors, "email"),
        "resources": _safe(lambda: AI.snapshot(), errors, "resources"),
        "cores": _safe(lambda: {
            "alpha": CORE_ALPHA.snapshot(),
            "beta": CORE_BETA.snapshot(),
            "gamma": CORE_GAMMA.snapshot(),
            "expected": list(CORES),
            "load": LOAD_MONITOR.snapshot(),
        }, errors, "cores"),
        "config_guard": _safe(lambda: CONFIG_GUARD.snapshot(), errors, "config_guard"),
        "telegram": _safe(lambda: TELEGRAM_BOT.snapshot(), errors, "telegram"),
        "analysis": _safe(lambda: _analysis(engine_for_analysis), errors, "analysis"),
        "access": _safe(lambda: ACCESS.snapshot(), errors, "access") if is_admin else None,
    }

    market_source = market.get("source", "no-data")
    provenance_market = market_source
    if market_source in ("engine", "live-public") and market.get("feed"):
        provenance_market = market_source + ":" + str(market.get("feed"))

    return {
        "generated_at": now,
        "provenance": {
            "mode": CFG.mode,
            "market": provenance_market,
            "engine": "deterministic-rules",
            "note": (
                "دادهٔ بازار از موتور مهندسی است." if market_source == "engine"
                else ("دادهٔ بازار زندهٔ عمومی بدون کلید است؛ حساب فقط Paper است و معاملهٔ زنده انجام نمی‌شود."
                      if market_source == "live-public"
                      else ("دادهٔ بازار شبیه‌سازی‌شده است؛ این داشبورد ادعای معاملهٔ زنده ندارد."
                            if market_source == "synthetic-paper"
                            else "دادهٔ موتور هنوز موجود نیست."))
            ),
        },
        "user": ({
            "email": user.email, "name": user.name, "picture": user.picture,
            "role": user.role, "role_label": Role.label_fa(user.role),
            "is_admin": is_admin,
        } if user else None),
        "account": account,
        "risk": risk,
        "market": market,
        "journal": journal,
        "cycle": cycle,
        "biases": biases,
        "angrybird": angry,
        "strategies": strategies,
        "sections": sections,
        "engine": {
            "available": bool(engine.get("available")),
            "status_file_exists": engine.get("status_file_exists"),
            "fresh": engine.get("fresh"),
            "age_seconds": engine.get("age_seconds"),
            "last_cycle_at": engine.get("last_cycle_at"),
            "last_error": engine.get("last_error"),
            "executed": engine.get("executed"),
            "cycle_seconds": engine.get("cycle_seconds"),
            "mode": engine.get("mode"),
            "feed": engine.get("feed"),
            "feed_live": engine.get("feed_live"),
            "feed_last_tick_at": engine.get("feed_last_tick_at"),
            "feed_last_error": engine.get("feed_last_error"),
            "feed_stale": engine.get("feed_stale"),
            "feed_sources": engine.get("feed_sources"),
            "errors": engine.get("errors", []),
        },
        "vars": _safe(lambda: [
            {
                "key": f"BLACKBIRD_{f.name.upper()}",
                "value": mask_secret(f.name, getattr(CFG, f.name)),
                "critical": f.name.upper() in CONFIG_GUARD.CRITICAL_KEYS,
                "restart_required": f.name.upper() in CONFIG_GUARD.RESTART_REQUIRED_KEYS,
                "env_set": f"BLACKBIRD_{f.name.upper()}" in os.environ,
            }
            for f in fields(CFG)
        ], errors, "vars"),
        "errors": errors,
    }



def render_page(path: Path) -> bytes:
    text = path.read_text(encoding="utf-8")
    client_id = (os.environ.get("GOOGLE_CLIENT_ID", "") or "").replace('"', "")
    text = text.replace("__GOOGLE_CLIENT_ID__", client_id)
    text = text.replace("__ASSET_VERSION__", ASSET_VERSION)
    return text.encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = "BlackBird/3.4"
    sys_version = ""

    def version_string(self) -> str:
        return self.server_version

    # ---------- پاسخ ----------
    def _security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        # X-Frame-Options نمی‌تواند فهرست مبدأ بدهد؛ اگر جای‌گیری صریحاً مجاز
        # شده باشد آن را نمی‌فرستیم و کنترل کامل به frame-ancestors می‌سپاریم.
        ancestors = frame_ancestors()
        if not ancestors:
            self.send_header("X-Frame-Options", "DENY")
        csp_ancestors = " ".join(ancestors) if ancestors else "'none'"
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin-allow-popups")
        _req_path = urlparse(getattr(self, "path", "") or "").path
        _is_mobile_page = _req_path == "/mobile"
        _script_src = "'self' 'unsafe-inline' https://accounts.google.com/gsi/client" if _is_mobile_page else "'self' https://accounts.google.com/gsi/client"
        _style_src = "'self' 'unsafe-inline'" if _is_mobile_page else "'self'"
        _frame_src = "'self' https://accounts.google.com" if _is_mobile_page else "https://accounts.google.com"
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; base-uri 'none'; object-src 'none'; "
            f"frame-ancestors {csp_ancestors}; form-action 'self'; "
            "img-src 'self' data: https://*.googleusercontent.com https://avatars.githubusercontent.com; "
            f"script-src {_script_src}; "
            f"style-src {_style_src}; font-src 'self'; connect-src 'self' https://accounts.google.com; "
            f"frame-src {_frame_src}; worker-src 'none'",
        )
        if self._is_https():
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")

    def _is_https(self) -> bool:
        # 1. Force HTTPS via env (for reverse proxy deployments)
        if os.environ.get("BLACKBIRD_FORCE_HTTPS", "").strip().lower() in ("1", "true", "yes", "on"):
            return True
        # 2. Check X-Forwarded-Proto header (standard for reverse proxies)
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        if proto:
            return proto == "https"
        # 3. Check X-Forwarded-Ssl header (alternative)
        fwd_ssl = (self.headers.get("X-Forwarded-Ssl") or "").strip().lower()
        if fwd_ssl in ("on", "true", "1"):
            return True
        # 4. Fallback: check TLS connection directly
        try:
            return self.connection.cipher() is not None
        except Exception:
            return False

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if ctype.startswith("text/html") or ctype.startswith("application/json"):
            self.send_header("Cache-Control", "no-store")
        self._security_headers()
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        pending_cookies = getattr(self, "_pending_cookies", None)
        if pending_cookies:
            for _pending in list(pending_cookies):
                self.send_header("Set-Cookie", _pending)
            self._pending_cookies = []
        pending_cookie = getattr(self, "_pending_cookie", "")
        if pending_cookie:
            self.send_header("Set-Cookie", pending_cookie)
            self._pending_cookie = ""
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, code: int = 200, extra: dict | None = None) -> None:
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8", extra)

    def _html(self, path: Path, code: int = 200) -> None:
        self._send(code, render_page(path), "text/html; charset=utf-8")

    def _redirect(self, location: str) -> None:
        self._send(302, b"", "text/plain; charset=utf-8", {"Location": location})

    # ---------- پل Cloudflare Access ----------
    def _access_email(self) -> str:
        email = (self.headers.get("Cf-Access-Authenticated-User-Email") or "").strip().lower()
        if not email or "@" not in email:
            return ""
        raw = os.environ.get("CLOUDFLARE_ACCESS_ALLOWED_EMAILS", "")
        allowed = {e.strip().lower().split(":")[0] for e in raw.split(",") if e.strip()}
        return email if email in allowed else ""

    def _access_login(self, token: str) -> str:
        if ACCESS.get_session(token):
            return token
        # Cloudflare Access — fail-closed: هدر ایمیل به تنهایی کافی نیست،
        # باید JWT با validate شود. بدون JWT معتبر، نشست ایجاد نمی‌شود.
        jwt = (self.headers.get("Cf-Access-Jwt-Assertion") or "").strip()
        if jwt:
            result, role = ACCESS.authenticate_cloudflare_access(
                jwt, self._client_ip(), self.headers.get("User-Agent", ""))
            if result.ok and result.email:
                sess = ACCESS.create_session(
                    result.email, result.name or result.email.split("@")[0], "",
                    "cf-access:" + result.email, role or Role.USER,
                    ip=self._client_ip(),
                    user_agent=self.headers.get("User-Agent", ""),
                )
                self._pending_cookie = self._session_cookie(sess.token)
                return sess.token
        # بدون JWT معتبر → persist نمی‌کند (fail-closed)
        return token
    # ---------- نشست ----------
    def _cookie_token(self) -> str:
        raw = self.headers.get("Cookie", "")
        if not raw:
            return ""
        try:
            jar = SimpleCookie()
            jar.load(raw)
            morsel = jar.get(COOKIE_NAME)
            return morsel.value if morsel else ""
        except Exception:
            return ""

    def _session_cookie(self, token: str, max_age: int = 8 * 3600) -> str:
        # SameSite=Lax allows cookie on top-level navigations (OAuth redirects)
        # while still providing CSRF protection for same-site requests.
        parts = [
            f"{COOKIE_NAME}={token}", "Path=/", "HttpOnly", "SameSite=Lax",
            f"Max-Age={max_age}",
        ]
        # Secure flag required for HTTPS (and when SameSite=None, but we use Lax)
        if self._is_https():
            parts.append("Secure")
        return "; ".join(parts)

    def _clear_cookie(self) -> str:
        parts = [f"{COOKIE_NAME}=", "Path=/", "HttpOnly", "SameSite=Lax", "Max-Age=0"]
        if self._is_https():
            parts.append("Secure")
        return "; ".join(parts)

    def _remote_addr(self) -> str:
        addr = getattr(self, "client_address", ("127.0.0.1", 0))
        try:
            return addr[0] or "127.0.0.1"
        except Exception:
            return "127.0.0.1"

    def _client_ip(self) -> str:
        remote = self._remote_addr()
        info = ACCESS.cloudflare.extract(remote, self.headers)
        return info.real_ip or remote

    # ---------- بدنه ----------
    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise ValueError("بدنه بیش از حد بزرگ است")
        raw = self.rfile.read(length)
        if not raw:
            return {}
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("بدنه باید شیء JSON باشد")
        return data

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True  # کلاینت غیرمرورگری؛ محافظ اصلی کوکی SameSite=Strict است
        if origin == "null":
            return False
        host = self.headers.get("Host", "")
        allowed = {f"https://{host}", f"http://{host}"}
        app_origin = (os.environ.get("APP_ORIGIN") or "").rstrip("/")
        if app_origin:
            allowed.add(app_origin)
        return origin in allowed

    def _admin_token_ok(self) -> bool:
        expected = os.environ.get("ADMIN_TOKEN", "")
        if not expected:
            return False
        provided = self.headers.get("X-Admin-Token", "") or \
            self.headers.get("Authorization", "").replace("Bearer ", "", 1)
        return hmac.compare_digest(expected, provided or "")

    def _require_admin(self, session) -> bool:
        return bool(session and session.has_role(Role.ADMIN))

    def _techniques(self) -> list:
        path = ROOT / "Vision" / "BlackBird_Technique_Bank.md"
        out = []
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return out
        start = text.find("فهرست تکنیک‌ها")
        if start == -1:
            return out
        for line in text[start:].splitlines():
            line = line.strip()
            if not line.startswith("| T"):
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) >= 6 and cells[0].startswith("T") and cells[0][1:].isdigit():
                out.append({
                    "code": cells[0], "name": cells[1], "market": cells[2],
                    "timeframe": cells[3], "level": cells[4], "status": cells[5],
                })
        return out

    # ---------- GET ----------
    def do_GET(self) -> None:
        try:
            self._get()
        except Exception as exc:
            if os.environ.get("BLACKBIRD_QUIET", "1") != "1":
                import sys
                sys.stderr.write(f"[blackbird] GET error: {type(exc).__name__}\n")
            self._json({"ok": False, "error": "خطای داخلی سرور"}, 500)

    def _get(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        token = self._access_login(self._cookie_token())

        # ops — توکن ادمین یا جلسهٔ admin
        if path.startswith("/ops/"):
            self._ops(path)
            return

        decision = ACCESS.decide(self._remote_addr(), self.headers, path, token=token)
        if not decision.allowed:
            if path.startswith("/api/"):
                self._json({"ok": False, "error": decision.reason}, decision.status_code)
            elif path.startswith("/static/"):
                # فایل ایستا: دلیل مسدودسازی را افشا نکن
                self._json({"ok": False, "error": "یافت نشد"}, 404)
            else:
                self._redirect("/")
            return

        if path in ("/health", "/healthz", "/readyz"):
            body = {
                "status": "ok", "service": "blackbird",
                "feed": None, "feed_live": None, "feed_last_tick_at": None,
                "feed_last_error": None, "feed_stale": None,
                "feed_configured": CFG.feed,
            }
            _live_provider = getattr(STATE["hub"], "provider", None)
            if _is_public_provider(_live_provider):
                _st = _live_provider.status_snapshot()
                _feed_error = _st.get("last_error") or getattr(_live_provider, "last_error", None)
                _source = _st.get("source")
                _available = not _feed_error and _source not in (None, "none")
                _source = _source if _available else "no-data"
                body.update({
                    "feed_provider": _st.get("provider", "auto-live-public"),
                    "feed": _source,
                    "feed_live": _available and _st.get("live", False),
                    "feed_last_tick_at": _st.get("last_tick_at"),
                    "feed_last_error": _feed_error,
                    "feed_stale": not _available or _st.get("stale"),
                    "feed_source": _source,
                    "feed_sources": _st.get("sources"),
                })
            # وضعیت فید از حالتِ نوشته‌شدهٔ موتور خوانده می‌شود؛ هیچ عددی جعل نمی‌شود.
            try:
                es = read_engine_state(cfg=CFG)
            except Exception:
                es = {}
            if es.get("available"):
                body.update({
                    "feed": es.get("feed"),
                    "feed_live": es.get("feed_live"),
                    "feed_last_tick_at": es.get("feed_last_tick_at"),
                    "feed_last_error": es.get("feed_last_error"),
                    "feed_stale": es.get("feed_stale"),
                })
            self._json(body)
            return
        if path == "/api/public/status":
            self._json({
                "ok": True, "service": "blackbird", "status": "ok",
                "auth_configured": bool(ACCESS.google.enabled or ACCESS.github.enabled or ACCESS.cf_access.enabled or ACCESS._simple_auth_enabled()),
                "auth_methods": ACCESS.auth_snapshot(),
                "members_configured": ACCESS.snapshot()["members_configured"],
            })
            return

        if path in ("/auth/github", "/api/auth/github"):
            self._github_start()
            return
        if path == "/api/auth/github/callback":
            self._github_callback(parsed)
            return
        if path in ("/api/auth/cf", "/api/auth/cloudflare"):
            self._cf_login()
            return

        session = ACCESS.get_session(token)

        # صفحات
        if path in ("/", "/index.html"):
            if session:
                self._redirect("/dashboard")
            else:
                self._html(PAGES["demo"])
            return
        if path == "/demo":
            self._html(PAGES["demo"])
            return
        if path == "/dashboard":
            if not session:
                self._redirect("/")
                return
            self._html(PAGES["app"])
            return
        if path == "/guide":
            if not session:
                self._redirect("/")
                return
            self._html(PAGES["guide"])
            return
        if path == "/openmind":
            if not session:
                self._redirect("/")
                return
            self._html(PAGES["openmind"])
            return
        if path == "/mobile":
            # داشبورد جدید صفحهٔ ورود خودش را دارد؛ احراز هویت سمت کلاینت
            # با /api/session انجام می‌شود و APIهای داده همچنان نشست می‌خواهند.
            self._html(PAGES["mobile"])
            return
        if path == "/favicon.ico":
            icon = STATIC_DIR / "logo.svg"
            if icon.is_file():
                self._send(200, icon.read_bytes(), "image/svg+xml")
            else:
                self._json({"ok": False}, 404)
            return

        if path.startswith("/static/"):
            self._static(path)
            return

        if path == "/api/session":
            self._json({
                "ok": True,
                "authenticated": bool(session),
                "member": bool(session),
                "user": ({"email": session.email, "name": session.name,
                          "picture": session.picture, "role": session.role,
                          "role_label": Role.label_fa(session.role)} if session else None),
                "google_enabled": ACCESS.google.enabled,
                "github_enabled": ACCESS.github.enabled,
                "simple_auth_enabled": ACCESS._simple_auth_enabled(),
                "admin_token_enabled": ACCESS._admin_token_enabled(),
                "cloudflare_access_enabled": ACCESS.cf_access.enabled,
                "client_id": os.environ.get("GOOGLE_CLIENT_ID", ""),
                "auth_methods": ACCESS.auth_snapshot(),
                "members_configured": ACCESS.snapshot()["members_configured"],
            })
            return

        if not session:
            self._json({"ok": False, "error": "احراز هویت سازمانی لازم است"}, 401)
            return

        if path == "/api/news":
            try:
                _snap = MEDIA.snapshot() if hasattr(MEDIA, "snapshot") else {}
            except Exception:
                _snap = {}
            _names = {}
            for _s in (_snap.get("sources", []) or []):
                if isinstance(_s, dict) and _s.get("id"):
                    _names[str(_s.get("id"))] = str(_s.get("name") or _s.get("id"))
            _items = []
            for _it in (_snap.get("recent", []) or []):
                if not isinstance(_it, dict):
                    continue
                _title = str(_it.get("title") or "").strip()
                if not _title:
                    continue
                _sid = str(_it.get("source_id") or _it.get("source") or "")
                _items.append({
                    "title": _title,
                    "source": _names.get(_sid, _sid or "BlackBird Media"),
                    "summary": str(_it.get("text") or _it.get("summary") or ""),
                })
            self._json({"items": _items[-8:]})
            return

        # API های داده
        if path in ("/api/overview", "/api/snapshot"):
            self._json(build_overview(session))
            return
        if path == "/api/strategies":
            with LOCK:
                self._json(BANK.snapshot())
            return
        if path == "/api/analysis":
            self._json(_analysis(read_engine_state(cfg=CFG)))
            return
        if path == "/api/config/public":
            _es = read_engine_state(cfg=CFG)
            _live_provider = getattr(STATE["hub"], "provider", None)
            _is_live_public = _is_public_provider(_live_provider)
            _live_source = None
            if _es.get("available"):
                _marker = "engine:" + str(_es.get("feed"))
            elif _es.get("status_file_exists"):
                _marker = "no-data"
            elif _is_live_public:
                try:
                    market_snapshot()
                    _live_source = _public_feed_source(_live_provider)
                    _marker = "live-public:" + _live_source
                except Exception:
                    _marker = "no-data"
            else:
                _marker = ("synthetic-paper" if os.environ.get("BOTKEEP_MODE") != "1"
                           else "no-data")
            self._json({
                "mode": _es.get("mode", CFG.mode) if _es.get("available") else CFG.mode,
                "symbol": _es.get("symbol", CFG.symbol) if _es.get("available") else CFG.symbol,
                "feed": _es.get("feed", CFG.feed) if _es.get("available") else CFG.feed,
                "broker": CFG.broker,
                "port": int(os.environ.get("PORT", "20089")),
                "host": os.environ.get("HOST", "0.0.0.0"),
                "marker": _marker,
                "engine_available": bool(_es.get("available")),
                "live_public_feed": bool(_is_live_public),
                "live_public_source": _live_source,
            })
            return
        if path == "/api/vars/list":
            out = []
            for f in fields(CFG):
                key = f"BLACKBIRD_{f.name.upper()}"
                out.append({
                    "key": key,
                    "value": mask_secret(f.name, getattr(CFG, f.name)),
                    "critical": f.name.upper() in CONFIG_GUARD.CRITICAL_KEYS,
                    "restart_required": f.name.upper() in CONFIG_GUARD.RESTART_REQUIRED_KEYS,
                    "env_set": key in os.environ,
                })
            self._json({"ok": True, "vars": out,
                        "critical_count": sum(1 for v in out if v["critical"])})
            return
        if path == "/api/security/health":
            self._json(SHIELD.health())
            return
        if path == "/api/security/status":
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            self._json(SHIELD.snapshot())
            return
        if path == "/api/notify/status":
            self._json({"channel": TELEGRAM.snapshot(),
                        "informants": INFORMANTS.snapshot(),
                        "verification": "not_tested"})
            return
        if path == "/api/legal/status":
            self._json(LEGAL.snapshot())
            return
        if path == "/api/architect/status":
            self._json(ARCHITECT.snapshot())
            return
        if path == "/api/opportunities":
            self._json(OPPS.snapshot(["BTCUSDT", "ETHUSDT", "SOLUSDT"]))
            return
        if path == "/api/media/snapshot":
            self._json(MEDIA.snapshot())
            return
        if path == "/api/media/pulse":
            item = MEDIA.synthetic_pulse()
            self._json({"ok": True, "item": item.to_dict() if item else None})
            return
        if path == "/api/monitor/snapshot":
            self._json(LOAD_MONITOR.snapshot())
            return
        if path == "/api/monitor/poll-sources":
            ideas = SOURCE_MONITOR.poll_all()
            self._json({"ok": True, "ideas": [i.to_dict() for i in ideas]})
            return
        if path == "/api/monitor/cost-benefit":
            self._json(COST_BENEFIT.snapshot())
            return
        if path == "/api/ministry/snapshot":
            self._json(MINISTRY.snapshot())
            return
        if path == "/api/email/snapshot":
            self._json(EMAIL.snapshot())
            return
        if path == "/api/resources/snapshot":
            self._json(AI.snapshot())
            return
        if path == "/api/cores/snapshot":
            self._json({"alpha": CORE_ALPHA.snapshot(), "beta": CORE_BETA.snapshot(),
                        "gamma": CORE_GAMMA.snapshot(), "load": LOAD_MONITOR.snapshot()})
            return
        if path == "/api/config/guard/snapshot":
            self._json(CONFIG_GUARD.snapshot())
            return
        if path == "/api/telegram/snapshot":
            self._json(TELEGRAM_BOT.snapshot())
            return
        if path == "/api/access/snapshot":
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            self._json(ACCESS.snapshot())
            return

        if path == "/api/openmind/dryrun":
            body = self._body()
            self._json(openmind_api.dryrun(body.get("overrides"), session.email))
            return
        if path == "/api/openmind/propose":
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "تغییر قانون فقط با نقش مدیر"}, 403)
                return
            body = self._body()
            self._json(openmind_api.propose(body.get("overrides"), session.email,
                                            str(body.get("summary") or "")))
            return
        if path == "/api/openmind/proofs":
            self._json(openmind_api.proofs())
            return
        if path == "/api/openmind/enable":
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "فعال‌سازی فقط با نقش مدیر"}, 403)
                return
            self._json(openmind_api.enable(session.email))
            return
        if path == "/api/openmind/disable":
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "غیرفعال‌سازی فقط با نقش مدیر"}, 403)
                return
            self._json(openmind_api.disable(session.email))
            return
        if path == "/api/openmind/rollback":
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "بازگشت نسخه فقط با نقش مدیر"}, 403)
                return
            body = self._body()
            try:
                version = int(body.get("version"))
            except (TypeError, ValueError):
                self._json({"ok": False, "error": "version نامعتبر"}, 400)
                return
            with LOCK:
                self._json(openmind_api.rollback(version, session.email))
            return

        # ---------- تکنیک‌ها (خواندنی، هر عضو سازمانی) ----------
        if path == "/api/techniques":
            self._json({"ok": True, "techniques": self._techniques(),
                        "count": len(self._techniques())})
            return

        # ---------- پنل ادمین مخفی ----------
        if path == "/api/admin/whitelist":
            if not self._require_admin(session):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            self._json({"ok": True, "whitelist": ACCESS.list_whitelist()})
            return
        if path == "/api/admin/env":
            if not self._require_admin(session):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            self._json({"ok": True, "env": ACCESS.get_tier2_env(session.email)})
            return
        if path == "/api/admin/logo-tap":
            if not self._require_admin(session):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
        if path == "/api/admin/confirmations":
            if not self._require_admin(session):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            parsed_q = urlparse(self.path)
            q = parse_qs(parsed_q.query)
            status = q.get("status", ["pending"])[0]
            try:
                limit = int(q.get("limit", ["100"])[0])
            except (ValueError, TypeError):
                limit = 100
            self._json({"ok": True, "confirmations": ACCESS.list_confirmations(status, limit),
                        "summary": ACCESS.confirmations.snapshot()})
            return
        if path.startswith("/api/admin/confirmations/") and path.count("/") == 4:
            # GET /api/admin/confirmations/<id>
            if not self._require_admin(session):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            cid = path.split("/")[-1]
            conf = ACCESS.get_confirmation(cid)
            if not conf:
                self._json({"ok": False, "error": "درخواست تأیید یافت نشد"}, 404)
                return
            self._json({"ok": True, "confirmation": conf})
            return
        if path == "/api/logs/backup":
            if not self._require_admin(session):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            LB = get_log_backup()
            if LB:
                LB.flush()
            self._json({"ok": True, "snapshot": LB.snapshot() if LB else {}})
            return
        if path == "/api/updater/check":
            if not self._require_admin(session):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            res = UPDATER.check_update() if UPDATER else None
            self._json({"ok": True, "result": res.__dict__ if res else None})
            return
        if path == "/api/model/reports":
            self._json({"ok": True, "reports": AI.snapshot().get("model_reports", {})})
            return

        self._json({"ok": False, "error": "مسیر یافت نشد"}, 404)

    def _static(self, path: str) -> None:
        rel = path[len("/static/"):]
        parts = [segment for segment in rel.split("/") if segment not in ("", ".")]
        unsafe = (not rel or "\\" in rel or not parts or
                  any(segment == ".." or segment.startswith(".") for segment in parts))
        if unsafe:
            self._json({"ok": False, "error": "مسیر نامعتبر"}, 404)
            return
        candidate = STATIC_DIR.joinpath(*parts).resolve()
        try:
            if os.path.commonpath([str(STATIC_DIR), str(candidate)]) != str(STATIC_DIR):
                self._json({"ok": False, "error": "مسیر نامعتبر"}, 404)
                return
        except ValueError:
            self._json({"ok": False, "error": "مسیر نامعتبر"}, 404)
            return
        if not candidate.is_file():
            self._json({"ok": False, "error": "یافت نشد"}, 404)
            return
        if candidate.suffix.lower() not in {".css", ".js", ".svg", ".png", ".webp", ".woff2", ".jpg", ".jpeg", ".webm", ".gif"}:
            self._json({"ok": False, "error": "نوع فایل مجاز نیست"}, 404)
            return
        ctype = {
            ".woff2": "font/woff2",
            ".svg": "image/svg+xml",
            ".js": "text/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
        }.get(candidate.suffix.lower()) or mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
        data = candidate.read_bytes()
        # no-cache یعنی مرورگر نگه می‌دارد ولی هر بار بازاعتبارسنجی می‌کند؛
        # اصلاح CSS/JS فوراً دیده می‌شود و 304 هزینهٔ شبکه را کم می‌کند.
        stat = candidate.stat()
        etag = f'W/"bf-{int(stat.st_mtime)}-{len(data)}"'
        if (self.headers.get("If-None-Match") or "").strip() == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self._security_headers()
            self.end_headers()
            return
        self._send(200, data, ctype, {"Cache-Control": "no-cache", "ETag": etag})

    def _ops(self, path: str) -> None:
        session = ACCESS.get_session(self._cookie_token())
        if not (self._admin_token_ok() or (session and session.has_role(Role.ADMIN))):
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return
        with LOCK:
            if path == "/ops/status":
                self._json({
                    "bird": build_snapshot(),
                    "bank": BANK.snapshot(),
                    "config": CFG.redacted(),
                })
                return
        self._json({"ok": False, "error": "مسیر یافت نشد"}, 404)

    # ---------- POST ----------
    def do_POST(self) -> None:
        try:
            self._post()
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
        except Exception:
            self._json({"ok": False, "error": "خطای داخلی سرور"}, 500)

    def _post(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if not self._same_origin():
            self._json({"ok": False, "error": "درخواست از مبدأ غیرمجاز"}, 403)
            return

        if path == "/ops/control":
            if not (self._admin_token_ok() or (
                    ACCESS.get_session(self._cookie_token()) and
                    ACCESS.get_session(self._cookie_token()).has_role(Role.ADMIN))):
                self._json({"ok": False, "error": "unauthorized"}, 401)
                return
            body = self._body()
            action = str(body.get("action") or "")
            with LOCK:
                if action == "halt":
                    STATE["bird"].halt("manual")
                    self._json({"ok": True, "action": "halt"})
                elif action == "resume":
                    ok = STATE["bird"].resume()
                    self._json({"ok": ok, "action": "resume",
                                "error": None if ok else "دراوداون هنوز بالای حد کشنده است"})
                else:
                    self._json({"ok": False, "error": "action نامعتبر"}, 400)
            return

        # ورود — مسیرهای عمومی احراز هویت (معمولی/توکن/گوگل/گیت‌هاب/کلودفلر)
        if path == "/api/auth/google":
            self._login()
            return
        if path == "/api/auth/login":
            self._simple_login()
            return
        if path == "/api/auth/token":
            self._token_login()
            return
        if path == "/api/auth/github":
            self._github_start()
            return
        if path in ("/api/auth/cf", "/api/auth/cloudflare"):
            self._cf_login()
            return

        token = self._cookie_token()
        decision = ACCESS.decide(self._remote_addr(), self.headers, path, token=token)
        if not decision.allowed:
            self._json({"ok": False, "error": decision.reason}, decision.status_code)
            return
        session = ACCESS.get_session(token)

        if path == "/api/auth/logout":
            ACCESS.remove_session(token)
            self._json({"ok": True}, 200, {"Set-Cookie": self._clear_cookie()})
            return

        try:
            body = self._body()
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
            return

        if path == "/api/cycle":
            with LOCK:
                data = market_snapshot()
                STATE["last"] = STATE["bird"].run_cycle(data)
            self._json(build_overview(session))
            return

        if path == "/api/series":
            # فقط مدیر سیستم: اجرای زنجیرهٔ چرخه‌ها منحصربه‌فرد و پرهزینه است
            # و در دسترس همه می‌تواند ابزار توقف سرویس باشد.
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "این عملیات فقط برای مدیر سیستم است"}, 403)
                return
            q = parse_qs(parsed.query)
            try:
                n = min(12, max(1, int(q.get("n", [str(body.get("n", 12))])[0])))
            except (ValueError, TypeError):
                n = 12
            with LOCK:
                bird = STATE["bird"]
                hub = STATE["hub"]
                last = None
                for _ in range(n):
                    d = hub.snapshot()
                    last = bird.run_cycle(d)
                    if last.order is not None and last.proposal is not None:
                        nxt = hub.snapshot()
                        correct = ((nxt.price > d.price) if last.proposal.side == Side.BUY
                                   else (nxt.price < d.price))
                        bird.record_outcome(last.proposal.scout, correct=correct)
                STATE["last"] = last
            overview = build_overview(session)
            overview["series"] = {"steps": n}
            self._json(overview)
            return

        if path == "/api/strategies/add":
            name = str(body.get("name") or "استراتژی دستی")[:80]
            kind = str(body.get("kind") or "trend").lower()
            regime = str(body.get("regime") or "any").lower()
            params = body.get("params") if isinstance(body.get("params"), dict) else None
            if not params:
                from .live.strategy import default_params
                params = default_params()
            s = Strategy.new(name=name, kind=kind, regime=regime, params=params,
                             source="manual", status="active")
            with LOCK:
                BANK.add(s)
            self._json({"ok": True, "strategy": s.to_dict()})
            return
        if path in ("/api/strategies/retire", "/api/strategies/activate"):
            sid = str(body.get("id") or "")
            with LOCK:
                ok = BANK.retire(sid) if path.endswith("retire") else BANK.activate(sid)
            self._json({"ok": ok, "id": sid})
            return

        if path == "/api/control":
            action = str(body.get("action") or "")
            with LOCK:
                if action == "halt":
                    STATE["bird"].halt("manual")
                    self._json({"ok": True, "action": "halt"})
                elif action == "resume":
                    ok = STATE["bird"].resume()
                    self._json({"ok": ok, "action": "resume",
                                "error": None if ok else "دراوداون هنوز بالای حد کشنده است"})
                else:
                    self._json({"ok": False, "error": "action نامعتبر"}, 400)
            return

        if path == "/api/backtest":
            symbol = str(body.get("symbol") or CFG.symbol)
            try:
                months = float(body.get("months") or 12)
            except (TypeError, ValueError):
                months = 12
            res = BACKTEST.run(symbol, min(36.0, max(1.0, months)))
            self._json({"ok": True, "result": res.to_dict()})
            return
        if path == "/api/legal/scan":
            alerts = LEGAL.scan()
            self._json({"ok": True, "alerts": [a.to_dict() for a in alerts]})
            return
        if path == "/api/architect/run":
            out = ARCHITECT.run(build_snapshot())
            self._json({"ok": True, "result": out})
            return
        if path == "/api/media/ingest":
            # تغذیهٔ منبع خبری تغییر می‌دهد؛ فقط مدیر سیستم
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "این عملیات فقط برای مدیر سیستم است"}, 403)
                return
            item = MEDIA.ingest(str(body.get("source_id") or ""),
                                str(body.get("title") or "")[:200],
                                str(body.get("text") or "")[:2000],
                                float(body.get("impact") or 0.0),
                                str(body.get("category") or "market"))
            self._json({"ok": True, "item": item.to_dict()})
            return
        if path == "/api/media/pulse":
            item = MEDIA.synthetic_pulse()
            self._json({"ok": True, "item": item.to_dict() if item else None})
            return
        if path == "/api/ministry/submit":
            uid = str(body.get("id") or f"upd-{int(time.time())}")[:80]
            dec = MINISTRY.submit_update(uid, str(body.get("title") or "آپدیت جدید")[:120])
            self._json({"ok": True, "decision": dec.to_dict()})
            return
        if path == "/api/ministry/vote":
            uid = str(body.get("id") or "")
            ok = MINISTRY.cast_vote(uid, str(body.get("source_id") or ""),
                                    bool(body.get("approve", False)),
                                    str(body.get("reason") or "")[:200])
            dec = MINISTRY._find_decision(uid) if ok else None
            self._json({"ok": ok, "decision": dec.to_dict() if dec else None})
            return
        if path == "/api/ministry/deploy":
            uid = str(body.get("id") or "")
            ok = MINISTRY.deploy_paper_mode(uid)
            self._json({"ok": ok, "id": uid})
            return
        if path == "/api/resources/handle":
            result = AI.handle(str(body.get("text") or "")[:500],
                               body.get("context") if isinstance(body.get("context"), dict) else {})
            self._json({"ok": True, "result": result.to_dict()})
            return
        if path == "/api/cores/control":
            core_name = str(body.get("core") or "alpha")
            action = str(body.get("action") or "")
            if core_name not in ("alpha", "beta", "gamma"):
                self._json({"ok": False, "error": "core ناشناخته"}, 400)
                return
            if action != "heartbeat":
                self._json({"ok": False, "error": "action ناشناخته"}, 400)
                return
            LOAD_MONITOR.heartbeat(core_name)
            self._json({"ok": True, "core": core_name, "action": "heartbeat"})
            return
        if path == "/api/cores/step":
            core = {"alpha": CORE_ALPHA, "beta": CORE_BETA, "gamma": CORE_GAMMA}.get(
                str(body.get("core") or "alpha"))
            if not core:
                self._json({"ok": False, "error": "core ناشناخته"}, 400)
                return
            self._json({"ok": True, "core": str(body.get("core") or "alpha"),
                        "result": core.step()})
            return
        if path == "/api/config/guard/assess":
            impact = CONFIG_GUARD.assess(str(body.get("key") or ""), str(body.get("value") or ""))
            self._json({"ok": True, "impact": impact.to_dict()})
            return
        if path == "/api/config/guard/approve":
            key = str(body.get("key") or "")
            self._json({"ok": CONFIG_GUARD.approve(key), "key": key})
            return
        if path == "/api/config/guard/reject":
            key = str(body.get("key") or "")
            self._json({"ok": CONFIG_GUARD.reject(key, str(body.get("reason") or "")), "key": key})
            return
        if path == "/api/config/guard/apply" or path == "/api/vars/apply":
            key = str(body.get("key") or "")
            ok, msg = CONFIG_GUARD.apply(key)
            self._json({"ok": ok, "key": key, "message": msg})
            return
        if path == "/api/config/guard/ignore":
            key = str(body.get("key") or "")
            self._json({"ok": CONFIG_GUARD.ignore(key), "key": key})
            return
        if path == "/api/email/test":
            ok = EMAIL.send("تست ایمیل BlackBird", "این یک پیام تستی از سیستم BlackBird است.")
            self._json({"ok": ok, "snapshot": EMAIL.snapshot()})
            return
        if path == "/api/notify/test":
            self._json(TELEGRAM.test())
            return

        # ---------- Open Mind ----------
        if path == "/api/openmind/dryrun":
            self._json(openmind_api.dryrun(body.get("overrides"), session.email))
            return
        if path == "/api/openmind/propose":
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "تغییر قانون فقط با نقش مدیر"}, 403)
                return
            self._json(openmind_api.propose(body.get("overrides"), session.email,
                                            str(body.get("summary") or "")))
            return
        if path == "/api/openmind/proofs":
            self._json(openmind_api.proofs())
            return
        if path == "/api/openmind/enable":
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "فعال‌سازی فقط با نقش مدیر"}, 403)
                return
            self._json(openmind_api.enable(session.email))
            return
        if path == "/api/openmind/disable":
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "غیرفعال‌سازی فقط با نقش مدیر"}, 403)
                return
            self._json(openmind_api.disable(session.email))
            return
        if path == "/api/openmind/rollback":
            if not session.has_role(Role.ADMIN):
                self._json({"ok": False, "error": "بازگشت نسخه فقط با نقش مدیر"}, 403)
                return
            try:
                version = int(body.get("version"))
            except (TypeError, ValueError):
                self._json({"ok": False, "error": "version نامعتبر"}, 400)
                return
            with LOCK:
                self._json(openmind_api.rollback(version, session.email))
            return

        # ---------- پنل ادمین مخفی (POST) ----------
        if path == "/api/admin/whitelist":
            if not self._require_admin(session):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            body = self._body()
            ok, msg = ACCESS.add_whitelist_entry(
                str(body.get("email") or ""), str(body.get("role") or ""),
                session.email)
            self._json({"ok": ok, "message": msg})
            return
        if path == "/api/admin/env":
            if not self._require_admin(session):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            body = self._body()
            ok, msg = ACCESS.set_tier2_env(str(body.get("key") or ""),
                                           str(body.get("value") or ""),
                                           session.email)
            self._json({"ok": ok, "key": body.get("key"), "message": msg})
            return
        if path == "/api/admin/logo-tap":
            if not self._require_admin(session):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
        if path == "/api/admin/confirmations/approve":
            if not self._require_admin(session):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            body = self._body()
            cid = str(body.get("id") or "")
            note = str(body.get("note") or "")
            ok, msg = ACCESS.approve_confirmation(cid, session.email, note)
            self._json({"ok": ok, "message": msg})
            return
        if path == "/api/admin/confirmations/reject":
            if not self._require_admin(session):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            body = self._body()
            cid = str(body.get("id") or "")
            note = str(body.get("note") or "")
            ok, msg = ACCESS.reject_confirmation(cid, session.email, note)
            self._json({"ok": ok, "message": msg})
            return
        if path == "/api/logs/backup/flush":
            if not self._require_admin(session):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            LB = get_log_backup()
            if LB:
                LB.flush()
            self._json({"ok": True, "snapshot": LB.snapshot() if LB else {}})
            return
        if path == "/api/updater/apply":
            if not self._require_admin(session):
                self._json({"ok": False, "error": "فقط برای مدیر سیستم"}, 403)
                return
            res = UPDATER.apply_update() if UPDATER else None
            self._json({"ok": bool(res and res.ok),
                        "message": res.message if res else "آپدیتر راه‌اندازی نشده",
                        "result": res.__dict__ if res else None})
            return

        self._json({"ok": False, "error": "مسیر یافت نشد"}, 404)

    def _login(self) -> None:
        try:
            body = self._body()
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
            return
        credential = str(body.get("credential") or body.get("id_token") or "")
        if not credential or len(credential) > 8192:
            self._json({"ok": False, "error": "توکن ورود موجود نیست"}, 400)
            return
        ip = self._client_ip()
        ua = self.headers.get("User-Agent", "")
        result, role = ACCESS.authenticate_google(credential, ip, ua)
        if not result.ok or result.user is None:
            self._json({"ok": False, "error": result.error or "ورود ناموفق بود"}, 401)
            return
        if role is None:
            # حساب گوگل معتبر است اما عضو سازمان نیست → فقط دمو
            self._json({
                "ok": False,
                "demo": True,
                "error": "این حساب عضو سازمان بلک‌برد نیست؛ فقط دموی کهکشان در دسترس است.",
            }, 403)
            return
        sess = ACCESS.create_session(
            result.user.email, result.user.name, result.user.picture,
            result.user.sub, role, ip=ip, user_agent=ua,
        )
        self._json({
            "ok": True,
            "user": {"email": sess.email, "name": sess.name, "picture": sess.picture,
                     "role": sess.role, "role_label": Role.label_fa(sess.role)},
            "redirect": "/dashboard",
        }, 200, {"Set-Cookie": self._session_cookie(sess.token)})

    # ---------- ورود معمولی / توکن مدیر / گیت‌هاب / کلودفلر ----------
    def _cookie_named(self, name: str) -> str:
        raw = self.headers.get("Cookie", "")
        if not raw:
            return ""
        try:
            jar = SimpleCookie()
            jar.load(raw)
            morsel = jar.get(name)
            return morsel.value if morsel else ""
        except Exception:
            return ""

    def _auth_ok_json(self, sess, redirect: str = "/mobile") -> None:
        self._json({
            "ok": True,
            "user": {"email": sess.email, "name": sess.name, "picture": sess.picture,
                     "role": sess.role, "role_label": Role.label_fa(sess.role)},
            "redirect": redirect,
        }, 200, {"Set-Cookie": self._session_cookie(sess.token)})

    def _simple_login(self) -> None:
        try:
            body = self._body()
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
            return
        username = str(body.get("username") or body.get("email") or "").strip()
        password = str(body.get("password") or "")
        if not username or not password:
            self._json({"ok": False, "error": "نام کاربری و رمز عبور لازم است"}, 400)
            return
        ip = self._client_ip()
        ua = self.headers.get("User-Agent", "")
        role, error = ACCESS.authenticate_simple(username, password, ip)
        if role is None:
            self._json({"ok": False, "error": error or "نام کاربری یا رمز عبور نادرست است"}, 401)
            return
        email = username.lower()
        sess = ACCESS.create_session(
            email, email.split("@")[0], "", "simple:" + email, role,
            ip=ip, user_agent=ua,
        )
        self._auth_ok_json(sess)

    def _token_login(self) -> None:
        try:
            body = self._body()
        except ValueError as exc:
            self._json({"ok": False, "error": str(exc)}, 400)
            return
        ip = self._client_ip()
        ua = self.headers.get("User-Agent", "")
        role, error = ACCESS.authenticate_admin_token(str(body.get("token") or ""), ip)
        if role is None:
            self._json({"ok": False, "error": error or "توکن مدیر نادرست است"}, 401)
            return
        sess = ACCESS.create_session(
            "admin-token@blackbird.local", "Admin Token", "", "admin-token", role,
            ip=ip, user_agent=ua,
        )
        self._auth_ok_json(sess)

    def _github_redirect_uri(self) -> str:
        configured = (os.environ.get("GITHUB_REDIRECT_URI", "") or "").strip()
        if configured:
            return configured
        host = (self.headers.get("Host", "") or "localhost").split(",")[0].strip() or "localhost"
        scheme = "https" if self._is_https() else "http"
        return f"{scheme}://{host}/api/auth/github/callback"

    def _github_start(self) -> None:
        gh = ACCESS.github
        if not gh.enabled:
            if self.command == "GET":
                self._redirect("/mobile?gh_error=not_configured")
            else:
                self._json({"ok": False, "error": "ورود با GitHub پیکربندی نشده است"}, 503)
            return
        state = secrets.token_urlsafe(24)
        self._pending_cookie = (
            f"bb_gh_state={state}; Path=/; HttpOnly; SameSite=Lax; Max-Age=600"
        )
        url = gh.authorize_url(self._github_redirect_uri(), state)
        if self.command == "GET":
            self._redirect(url)
        else:
            self._json({"ok": True, "redirect_url": url})

    def _github_callback(self, parsed) -> None:
        clear_state = "bb_gh_state=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"

        def fail(code_name: str) -> None:
            self._pending_cookie = clear_state
            self._redirect(f"/mobile?gh_error={code_name}")

        q = parse_qs(parsed.query)
        code = str(q.get("code", [""])[0] or "")
        state = str(q.get("state", [""])[0] or "")
        expected = self._cookie_named("bb_gh_state")
        if not state or not expected or not hmac.compare_digest(state, expected):
            fail("state")
            return
        if not code:
            fail("error")
            return
        user, _err = ACCESS.github.exchange_code_for_user(code, self._github_redirect_uri())
        if not user:
            fail("error")
            return
        login = str(user.get("login") or "")
        role, err = ACCESS.authenticate_github_login(login, self._client_ip())
        if role is None:
            fail("not_member" if err == "not_member" else ("blocked" if err == "blocked" else "error"))
            return
        email = str(user.get("email") or "").strip().lower() or f"{login.lower()}@github.local"
        sess = ACCESS.create_session(
            email, str(user.get("name") or login), str(user.get("picture") or ""),
            f"github:{login}:{user.get('id', '')}", role,
            ip=self._client_ip(), user_agent=self.headers.get("User-Agent", ""),
        )
        self._pending_cookies = [self._session_cookie(sess.token), clear_state]
        self._redirect("/mobile")

    def _cf_login(self) -> None:
        if self.command == "GET" and ACCESS.get_session(self._cookie_token()):
            self._redirect("/mobile")
            return
        ip = self._client_ip()
        ua = self.headers.get("User-Agent", "")
        jwt = ""
        if self.command == "POST":
            try:
                body = self._body()
            except ValueError as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
                return
            jwt = str(body.get("token") or body.get("jwt") or "")
        if not jwt:
            jwt = (self.headers.get("Cf-Access-Jwt-Assertion", "") or "").strip()
        result, role = ACCESS.authenticate_cloudflare_access(jwt, ip, ua) if jwt else (None, None)
        if not jwt or result is None or not result.ok or role is None:
            error = ((result.error if result is not None else "") or
                     "ورود Cloudflare Access نامعتبر است؛ از دامنهٔ محافظت‌شده با Access وارد شوید.")
            if self.command == "GET":
                self._redirect("/mobile?cf_error=1")
            else:
                self._json({"ok": False, "error": error}, 401)
            return
        sess = ACCESS.create_session(
            result.email, result.name or result.email.split("@")[0], "",
            result.sub or ("cf-access:" + result.email), role,
            ip=ip, user_agent=ua,
        )
        if self.command == "GET":
            self._pending_cookie = self._session_cookie(sess.token)
            self._redirect("/mobile")
        else:
            self._auth_ok_json(sess)

    def do_OPTIONS(self) -> None:
        self._json({"ok": False, "error": "این API فقط same-origin است"}, 405)

    def log_message(self, fmt, *args):
        if os.environ.get("BLACKBIRD_QUIET", "1") != "1":
            import sys
            sys.stderr.write(f"[{self.address_string()}] {fmt % args}\n")


def serve(host: str | None = None, port: int | None = None) -> None:
    if host is None:
        host = os.environ.get("HOST", "0.0.0.0")
    if port is None:
        try:
            port = int(os.environ.get("PORT", "20089"))
        except ValueError:
            port = 20089

    if not ACCESS.google.enabled:
        print("⚠ GOOGLE_CLIENT_ID تنظیم نشده — ورود غیرفعال است و همه فقط دمو را می‌بینند.")
    if ACCESS.snapshot()["members_configured"] == 0:
        print("⚠ هیچ عضو سازمانی تعریف نشده — GOOGLE_ALLOWED_DOMAINS یا GOOGLE_AUTHORIZED_EMAILS را تنظیم کنید.")

    # زمان‌بند گزارش‌های ساعتی (تهران) — پیش‌فرض فعال
    if os.environ.get("BLACKBIRD_REPORTS_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off"):
        try:
            from .reporting import start_scheduler, write_hourly_report
            start_scheduler()
            # اگر گزارش این ساعت هنوز نوشته نشده، یکی بنویس
            try:
                write_hourly_report()
            except Exception:
                pass
        except Exception:
            pass

    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    print(f"BlackBird dashboard → http://{host}:{port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.shutdown()

# ── Arbitration completion patches (2026-12-11) ──────────────────────────
# این بخش عمداً در انتهای فایل است تا هندلرهای پایدار دست‌نخورده بمانند و
# همهٔ اصلاح‌ها یک‌جا و قابل‌ممیزی باشند. هنگام import اجرا می‌شود، پیش از
# فراخوانی serve() توسط رانر.


from .orgs import PlanningBudgetOrg, ResearchRebuildInnovationOrg, TaxAssetsAuditOrg

try:
    RESEARCH_ORG = ResearchRebuildInnovationOrg(CFG, BANK)
    PLANNING_ORG = PlanningBudgetOrg(CFG)
    TAX_AUDIT_ORG = TaxAssetsAuditOrg()
except Exception:  # سازمان‌ها نباید import سرور را بخوابانند
    RESEARCH_ORG = PLANNING_ORG = TAX_AUDIT_ORG = None

# ۱) پارس بدنهٔ خوانا/دوباره‌خوانا: بدنه فقط یک‌بار از rfile خوانده می‌شود و
#    فراخوانی‌های بعدی همان dict را برمی‌گردانند. این باگ «خواندن دوبارهٔ
#    بدنه در اندپوینت‌های ادمین» را که باعث هنگ/خالی‌شدن می‌شد برطرف می‌کند.
_orig_body = Handler._body


def _cached_body(self):
    cached = getattr(self, "_bb_cached_body", None)
    if cached is not None:
        return dict(cached)
    data = _orig_body(self)
    try:
        self._bb_cached_body = dict(data)
    except Exception:
        pass
    return data


Handler._body = _cached_body

# ۲) حذف ایمیل شخصیِ هاردکد از پیش‌فرض Cloudflare Access: بدون تنظیم env
#    هیچ ایمیلی مجاز نیست (fail-closed). قالب env: email یا email:role.

# ۳) بارگذار سطح‌ماژول بانک تکنیک (مصرف مشترک اندپوینت و overview).
def _load_techniques() -> list:
    path = ROOT / "Vision" / "BlackBird_Technique_Bank.md"
    out: list = []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    start = text.find("فهرست تکنیک‌ها")
    if start == -1:
        return out
    for line in text[start:].splitlines():
        line = line.strip()
        if not line.startswith("| T"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) >= 6 and cells[0].startswith("T") and cells[0][1:].isdigit():
            out.append({
                "code": cells[0], "name": cells[1], "market": cells[2],
                "timeframe": cells[3], "level": cells[4], "status": cells[5],
            })
    return out


def _handler_techniques(self) -> list:
    return _load_techniques()


Handler._techniques = _handler_techniques

# ۴) سیم‌کشی سه سازمان + تکنیک‌ها داخل overview (جلوگیری از تکرار ثبت در
#    دفتر کل: در هر poll فقط snapshot خوانده می‌شود، چیزی ثبت نمی‌شود).
_build_overview_orig = build_overview


def build_overview(user=None) -> dict:
    data = _build_overview_orig(user)
    try:
        sections = data.setdefault("sections", {})
        bank_snap = data.get("strategies") or {}
        if RESEARCH_ORG is not None:
            sections["research_org"] = RESEARCH_ORG.snapshot(
                bank_snap if isinstance(bank_snap, dict) else {})
        if PLANNING_ORG is not None:
            sections["planning_org"] = PLANNING_ORG.snapshot()
        if TAX_AUDIT_ORG is not None:
            journal = data.get("journal") or {}
            account = data.get("account") or {}
            sections["tax_audit_org"] = TAX_AUDIT_ORG.snapshot(
                journal_ok=journal.get("ok"),
                entries=journal.get("entries"),
                equity=account.get("equity"),
                peak=account.get("peak"),
            )
        items = _load_techniques()
        sections["techniques"] = {
            "items": items,
            "count": len(items),
            "guidance": ("گزینه‌های امن بانک تکنیک؛ انتخاب تکنیک و پذیرش پیامد آن "
                         "با کاربر است. هیچ گزینه‌ای نباید به سلامت سیستم آسیب بزند. "
                         "مسیر اجرا فقط Paper است."),
            "user_responsible": True,
            "paper_only": True,
        }
    except Exception:
        pass
    return data

# ── Live-public Paper dashboard completion (2026-12-15) ─────────────────
# Operational Paper mode must use the real public feed (AutoFeed on a normal
# host, VercelFeedProvider on Vercel) and never silently fall back to
# synthetic prices. AutoFeed now exposes fetch() (MarketProvider protocol),
# but build_overview/_analysis/health/config only recognised
# VercelFeedProvider as "live public". This section:
#   * recognises AutoFeed as live-public (synthetic only if explicitly so),
#   * reports an honest feed heartbeat (LIVE/REFERENCE/STALE/OFFLINE/SYNTHETIC),
#   * returns no-data (never invented numbers) when the live feed is down,
#   * keeps /api/cycle answering with that honest overview in that case,
#   * starts the Paper-only runner from serve() (PaperBroker only; the
#     runner itself refuses live brokers and blocks stale/offline/synthetic).
from .live.feeds import AutoFeed as _BbAutoFeed


def _bb_is_synthetic_provider(provider) -> bool:
    if provider is None:
        return False
    if isinstance(provider, SyntheticProvider):
        return True
    return str(getattr(provider, "mode", "") or "").strip().lower() == "synthetic"


def _bb_is_live_public_provider(provider) -> bool:
    if provider is None or _bb_is_synthetic_provider(provider):
        return False
    if isinstance(provider, VercelFeedProvider):
        return True
    return isinstance(provider, _BbAutoFeed)


def _bb_provider_status(provider) -> dict:
    if provider is None:
        return {}
    fn = getattr(provider, "status_snapshot", None)
    if not callable(fn):
        return {}
    try:
        if isinstance(provider, VercelFeedProvider):
            st = fn(getattr(CFG, "symbol", "BTCUSDT"))
        else:
            st = fn()
    except TypeError:
        try:
            st = fn()
        except Exception:
            return {}
    except Exception:
        return {}
    return st if isinstance(st, dict) else {}


def _bb_provider_source(provider):
    src = getattr(provider, "last_source", None)
    if src and str(src) != "none":
        return str(src)
    active = getattr(provider, "active", None)
    if active and str(active) != "none":
        return str(active)
    st = _bb_provider_status(provider)
    src = st.get("source")
    return str(src) if src and str(src) != "none" else None


def _bb_feed_heartbeat(market_source, provider=None, engine=None) -> dict:
    """Honest feed state: LIVE / REFERENCE / STALE / OFFLINE / SYNTHETIC."""
    engine = engine or {}
    if market_source == "synthetic-paper":
        return {"state": "SYNTHETIC", "source": "synthetic", "live": False,
                "stale": False, "last_tick_at": None, "last_error": None,
                "quality": "synthetic_fallback"}
    if market_source == "engine":
        live = bool(engine.get("feed_live"))
        stale = bool(engine.get("feed_stale"))
        state = "STALE" if stale else ("LIVE" if live else "OFFLINE")
        return {"state": state, "source": engine.get("feed"), "live": live,
                "stale": stale, "last_tick_at": engine.get("feed_last_tick_at"),
                "last_error": engine.get("feed_last_error"), "quality": None}
    if market_source == "live-public":
        st = _bb_provider_status(provider)
        quality = st.get("quality")
        stale = bool(st.get("stale"))
        live = bool(st.get("live"))
        src = _bb_provider_source(provider)
        if quality == "reference_real" and not stale:
            state = "REFERENCE"
        elif stale:
            state = "STALE"
        elif live or src:
            state = "LIVE"
        else:
            state = "OFFLINE"
        return {"state": state, "source": src, "live": live, "stale": stale,
                "last_tick_at": st.get("last_tick_at"),
                "last_error": st.get("last_error"), "quality": quality}
    return {"state": "OFFLINE", "source": None, "live": False, "stale": True,
            "last_tick_at": None, "last_error": None, "quality": None}


# Faster failover for the operational provider: a dead source must surface as
# OFFLINE quickly instead of stalling every overview poll for ~18s of retries.
try:
    _bb_prov = STATE["hub"].provider
    if isinstance(_bb_prov, _BbAutoFeed) and str(
            getattr(_bb_prov, "mode", "") or "").strip().lower() != "synthetic":
        try:
            _bb_timeout = float(os.environ.get("BLACKBIRD_FEED_TIMEOUT") or 4.0)
        except (TypeError, ValueError):
            _bb_timeout = 4.0
        try:
            _bb_retries = int(float(os.environ.get("BLACKBIRD_FEED_RETRIES") or 1))
        except (TypeError, ValueError):
            _bb_retries = 1
        STATE["hub"].provider = _BbAutoFeed(
            mode=getattr(_bb_prov, "mode", "auto"),
            interval=str(getattr(_bb_prov, "interval", "5") or "5"),
            frankfurter_base_url=getattr(
                getattr(_bb_prov, "_frankfurter", None), "base_url", None),
            timeout=_bb_timeout,
            retry_attempts=max(1, _bb_retries),
            retry_delay=0.2,
        )
except Exception:
    pass


_bb_prev_analysis = _analysis


def _analysis(engine=None) -> dict:  # noqa: F811 - patched (see section header)
    _provider = getattr(STATE.get("hub"), "provider", None)
    if (_bb_is_live_public_provider(_provider)
            and not (engine and engine.get("status_file_exists"))
            and not (engine and engine.get("available")
                     and not engine.get("_live_public"))):
        try:
            market_snapshot()
        except Exception:
            return {
                "healthy": True, "live": False, "data_source": "no-data",
                "opinions": [{
                    "id": "analysis_provenance", "source": "سیستم تحلیل",
                    "summary": "فید عمومی زنده در دسترس نیست؛ هیچ عدد بازاری جعل نشده است.",
                    "detail": "همهٔ منابع عمومی فید شکست خوردند؛ داشبورد به‌جای دادهٔ ساختگی، no-data نشان می‌دهد.",
                    "correctness": 0.0, "confidence": "ندارد",
                    "supplementary": ["داده: در دسترس نیست (no-data)"],
                }],
            }
        _src = _bb_provider_source(_provider) or "public"
        return {
            "healthy": True, "live": False, "data_source": "engine:" + str(_src),
            "opinions": [{
                "id": "analysis_provenance", "source": "سیستم تحلیل",
                "summary": "دادهٔ بازار زندهٔ عمومی بدون کلید است (فید: %s)؛ حساب فقط Paper است." % _src,
                "detail": "قیمت از منبع عمومی واقعی خوانده شده (بدون کلید API)؛ هیچ عددی جعل نشده و اجرای معامله فقط Paper است.",
                "correctness": 0.0, "confidence": "ندارد",
                "supplementary": [
                    "داده: فید عمومی زنده (بدون کلید API)",
                    "حساب و چرخه‌ها فقط Paper هستند؛ معاملهٔ زنده انجام نمی‌شود",
                ],
            }],
        }
    return _bb_prev_analysis(engine)


def _bb_no_data_overview(user=None, provider=None, exc=None, engine=None) -> dict:
    """Honest no-data overview when the live public feed is unreachable."""
    engine = engine or {}
    bird = STATE["bird"]
    try:
        risk = _risk_view(bird)
        risk["source"] = "no-data"
    except Exception:
        risk = {
            "limits": {
                "daily_loss_pct": CFG.daily_loss_limit,
                "total_loss_pct": CFG.total_loss_limit,
                "risk_per_trade_pct": CFG.risk_per_trade,
                "max_trades_day": CFG.max_trades_day,
                "cooldown_sec": CFG.cooldown_sec,
            },
            "usage": {}, "source": "no-data",
        }
    try:
        _entries = len(bird.journal.entries)
    except Exception:
        _entries = 0
    try:
        _jok = bird.journal.verify()
    except Exception:
        _jok = None
    try:
        _recent = bird.recent_entries(40)
    except Exception:
        _recent = []
    try:
        _strategies = BANK.snapshot()
    except Exception:
        _strategies = {}
    try:
        _biases = bird.biases()
    except Exception:
        _biases = []
    try:
        _vars = [{
            "key": f"BLACKBIRD_{f.name.upper()}",
            "value": mask_secret(f.name, getattr(CFG, f.name)),
            "critical": f.name.upper() in CONFIG_GUARD.CRITICAL_KEYS,
            "restart_required": f.name.upper() in CONFIG_GUARD.RESTART_REQUIRED_KEYS,
            "env_set": f"BLACKBIRD_{f.name.upper()}" in os.environ,
        } for f in fields(CFG)]
    except Exception:
        _vars = None
    _fs = _bb_feed_heartbeat("no-data", provider, engine)
    if exc is not None:
        _fs["last_error"] = f"{type(exc).__name__}: {exc}"[:300]
    _user_payload = None
    if user:
        try:
            _user_payload = {
                "email": user.email, "name": user.name, "picture": user.picture,
                "role": user.role, "role_label": Role.label_fa(user.role),
                "is_admin": bool(user.has_role(Role.ADMIN)),
            }
        except Exception:
            _user_payload = None
    return {
        "feed_status": _fs,
        "generated_at": float(time.time()),
        "provenance": {
            "mode": CFG.mode, "market": "no-data",
            "engine": "deterministic-rules",
            "note": "فید عمومی زنده در دسترس نیست؛ هیچ عدد بازاری جعل نشده است.",
        },
        "user": _user_payload,
        "account": {
            "equity": None, "peak": None, "start_of_day": None,
            "halted": bool(getattr(bird.account, "halted", False)),
            "day_key": getattr(bird.account, "day_key", None),
            "source": "no-data",
        },
        "risk": risk,
        "market": {
            "symbol": getattr(CFG, "symbol", "BTCUSDT"), "price": None,
            "vwap": None, "trend": None, "timestamp": None, "stale": True,
            "source": "no-data", "feed": None,
            "feed_error": _fs.get("last_error"),
        },
        "journal": {
            "entries": _entries, "ok": _jok, "counts": {},
            "recent": _recent, "source": "no-data",
        },
        "cycle": None,
        "biases": _biases,
        "angrybird": {},
        "strategies": _strategies,
        "sections": {"analysis": _bb_prev_analysis({"_live_attempted": True})},
        "engine": {
            "available": bool(engine.get("available")),
            "status_file_exists": engine.get("status_file_exists"),
            "fresh": engine.get("fresh"),
            "age_seconds": engine.get("age_seconds"),
            "last_cycle_at": engine.get("last_cycle_at"),
            "last_error": engine.get("last_error"),
            "executed": engine.get("executed"),
            "cycle_seconds": engine.get("cycle_seconds"),
            "mode": engine.get("mode"),
            "feed": engine.get("feed"),
            "feed_live": engine.get("feed_live"),
            "feed_last_tick_at": engine.get("feed_last_tick_at"),
            "feed_last_error": engine.get("feed_last_error"),
            "feed_stale": engine.get("feed_stale"),
            "feed_sources": engine.get("feed_sources"),
            "errors": engine.get("errors", []),
        },
        "vars": _vars,
        "errors": [{"section": "live_feed",
                    "error": type(exc).__name__ if exc is not None else "unavailable"}],
    }


def _bb_apply_live_public(data: dict, provider) -> dict:
    bird = STATE["bird"]
    market = data.get("market")
    if not isinstance(market, dict):
        market = {}
        data["market"] = market
    live_data = STATE.get("data")
    if market.get("price") is None and live_data is not None:
        market.update({
            "symbol": live_data.symbol, "price": live_data.price,
            "vwap": live_data.vwap, "trend": live_data.trend,
            "timestamp": live_data.timestamp,
        })
        acct = data.get("account")
        if not isinstance(acct, dict) or acct.get("equity") is None:
            data["account"] = {
                "equity": bird.account.equity,
                "peak": bird.account.peak_equity,
                "start_of_day": bird.account.start_of_day_equity,
                "halted": bird.account.halted,
                "day_key": bird.account.day_key,
                "source": "live-public-paper",
            }
        _risk = data.get("risk")
        if not isinstance(_risk, dict) or not _risk.get("limits"):
            try:
                data["risk"] = _risk_view(bird)
            except Exception:
                pass
        _jr = data.get("journal")
        if not isinstance(_jr, dict) or not _jr.get("entries"):
            try:
                data["journal"] = {
                    "entries": len(bird.journal.entries),
                    "ok": bird.journal.verify(), "counts": {},
                    "recent": bird.recent_entries(40),
                    "source": "live-public",
                }
            except Exception:
                pass
    st = _bb_provider_status(provider)
    _feed_existing = market.get("feed")
    src = (_bb_provider_source(provider)
           or (_feed_existing if _feed_existing not in (None, "synthetic") else "public"))
    market.update({
        "source": "live-public",
        "feed": src,
        "stale": bool(st.get("stale")) or bool(market.get("stale")),
        "feed_live": bool(st.get("live")),
        "feed_stale": bool(st.get("stale")),
        "feed_last_tick_at": st.get("last_tick_at"),
        "feed_last_error": st.get("last_error"),
        "quality": st.get("quality"),
        "feed_state": _bb_feed_heartbeat("live-public", provider, {}).get("state"),
    })
    acct = data.get("account")
    if isinstance(acct, dict) and acct.get("source") == "synthetic-paper":
        acct["source"] = "live-public-paper"
    _jr = data.get("journal")
    if isinstance(_jr, dict) and _jr.get("source") == "synthetic-paper":
        _jr["source"] = "live-public"
    data["feed_status"] = _bb_feed_heartbeat("live-public", provider, {})
    _prov = data.get("provenance")
    if isinstance(_prov, dict):
        _prov["market"] = "live-public:" + str(src)
        _prov["note"] = ("دادهٔ بازار زندهٔ عمومی بدون کلید است؛ حساب فقط "
                         "Paper است و معاملهٔ زنده انجام نمی‌شود.")
    if live_data is not None:
        try:
            data["generated_at"] = float(
                STATE.get("data_at")
                or getattr(live_data, "timestamp", 0)
                or data.get("generated_at")
                or time.time())
        except Exception:
            pass
    try:
        _an = _analysis({"available": True, "_live_public": True,
                         "feed": src, "status_file_exists": False})
        _sections = data.get("sections")
        if isinstance(_sections, dict) and isinstance(_an, dict):
            _sections["analysis"] = _an
    except Exception:
        pass
    return data


_bb_prev_build_overview = build_overview


def build_overview(user=None) -> dict:  # noqa: F811 - patched (see header)
    _provider = getattr(STATE.get("hub"), "provider", None)
    try:
        _engine = read_engine_state(cfg=CFG) or {}
    except Exception:
        _engine = {}
    _wants_live = (_bb_is_live_public_provider(_provider)
                   and not _engine.get("status_file_exists"))
    if _wants_live:
        try:
            market_snapshot()
        except Exception as exc:  # honest no-data; never invented numbers
            return _bb_no_data_overview(user, _provider, exc, _engine)
    data = _bb_prev_build_overview(user)
    if _wants_live:
        try:
            _bb_apply_live_public(data, _provider)
        except Exception:
            pass
    else:
        try:
            _ms = (data.get("market") or {}).get("source", "no-data") \
                if isinstance(data, dict) else "no-data"
            data["feed_status"] = _bb_feed_heartbeat(_ms, _provider, _engine)
        except Exception:
            pass
    return data


# /api/cycle: a dead live feed must still answer with the honest overview.
_bb_prev_post = Handler._post


def _bb_post(self):  # noqa: N802 - method replacement
    try:
        return _bb_prev_post(self)
    except Exception as exc:
        try:
            _path = urlparse(getattr(self, "path", "") or "").path
        except Exception:
            _path = ""
        if _path != "/api/cycle":
            raise
        _token = self._cookie_token()
        _session = ACCESS.get_session(_token) if _token else None
        self._json(build_overview(_session))


Handler._post = _bb_post


# /healthz + /api/config/public: report AutoFeed as live-public too.
_bb_prev_get = Handler._get


def _bb_get(self):  # noqa: N802 - method replacement
    try:
        _path = urlparse(getattr(self, "path", "") or "").path
    except Exception:
        _path = ""
    if _path not in ("/health", "/healthz", "/readyz", "/api/config/public"):
        return _bb_prev_get(self)
    _captured: dict = {}
    _orig_json = self._json

    def _capture(obj, code=200, extra=None):
        _captured["body"] = obj
        _captured["code"] = code
        _captured["extra"] = extra

    self._json = _capture
    try:
        _bb_prev_get(self)
    finally:
        self._json = _orig_json
    _body = _captured.get("body")
    if not isinstance(_body, dict):
        return
    _provider = getattr(STATE["hub"], "provider", None)
    if _path in ("/health", "/healthz", "/readyz"):
        if _body.get("status") == "ok" and _bb_is_live_public_provider(_provider):
            try:
                _engine = read_engine_state(cfg=CFG) or {}
            except Exception:
                _engine = {}
            if not _engine.get("available"):
                _st = _bb_provider_status(_provider)
                _body.update({
                    "feed_provider": ("vercel-live-public"
                                      if isinstance(_provider, VercelFeedProvider)
                                      else "autofeed-live-public"),
                    "feed": _bb_provider_source(_provider) or _st.get("source"),
                    "feed_live": _st.get("live"),
                    "feed_last_tick_at": _st.get("last_tick_at"),
                    "feed_last_error": _st.get("last_error"),
                    "feed_stale": _st.get("stale"),
                    "feed_source": _bb_provider_source(_provider) or _st.get("source"),
                    "feed_sources": _st.get("sources"),
                    "feed_state": _bb_feed_heartbeat(
                        "live-public", _provider, {}).get("state"),
                })
                if _body.get("feed") in (None, "none"):
                    _body["feed"] = None
                    _body["feed_stale"] = True
    elif _path == "/api/config/public":
        if ("marker" in _body and not _body.get("engine_available")
                and _bb_is_live_public_provider(_provider)):
            try:
                market_snapshot()
                _src = _bb_provider_source(_provider) or "public"
                _body["marker"] = "live-public:" + str(_src)
                _body["live_public_feed"] = True
                _body["live_public_source"] = _src
            except Exception:
                _body["marker"] = "no-data"
                _body["live_public_feed"] = True
                _body["live_public_source"] = _bb_provider_source(_provider)
    _orig_json(_body, _captured.get("code", 200), _captured.get("extra"))


Handler._get = _bb_get


# serve(): start the Paper-only runner (real public feed, PaperBroker only).
_bb_prev_serve = serve


def serve(host: str | None = None, port: int | None = None) -> None:  # noqa: F811
    try:
        if not is_vercel_environment():
            from .live.runner import start_paper_runner
            _prov = getattr(STATE.get("hub"), "provider", None)
            _runner_feed = _prov if isinstance(_prov, _BbAutoFeed) else None
            start_paper_runner(cfg=CFG, state=STATE, bird=STATE.get("bird"),
                               feed=_runner_feed, lock=LOCK)
    except Exception as exc:
        print(f"paper runner not started: {type(exc).__name__}: {exc}")
    return _bb_prev_serve(host, port)
