"""Paper-cycle runner — چرخهٔ خودکار معاملهٔ کاغذی روی دادهٔ زنده.

فقط Paper: ورودی‌ها وقتی فید کهنه (stale)، آفلاین یا سنتتیک باشند مسدود می‌شوند
و هرگز بروکر زندهٔ (Bybit/Binance) در این مسیر پذیرفته نمی‌شود.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Optional

from .brokers.rest import make_broker
from .config import LiveConfig
from .feeds import AutoFeed
from ..models import Account, Side
from ..security.redact import redact_text


def _env_flag(name: str, default: str = "1") -> bool:
    for key in (name, "BLACKBIRD_" + name):
        v = os.environ.get(key)
        if v not in (None, ""):
            return str(v).strip().lower() in ("1", "true", "yes", "y", "on")
    return default.strip().lower() in ("1", "true", "yes", "y", "on")


def _env_int(name: str, default: int) -> int:
    for key in (name, "BLACKBIRD_" + name):
        v = os.environ.get(key)
        if v not in (None, ""):
            try:
                return int(float(v))
            except ValueError:
                pass
    return default


def _feed_fields(feed: Any) -> dict:
    """وضعیت صادقانهٔ فید برای state/داشبورد (اگر فید آن را افشا کند)."""
    snapshot = getattr(feed, "status_snapshot", None)
    if not callable(snapshot):
        return {}
    try:
        status = snapshot()
    except Exception:
        return {}
    if not isinstance(status, dict):
        return {}
    return {
        "feed_status": status,
        "feed_source": status.get("source"),
        "feed_live": status.get("live"),
        "feed_stale": status.get("stale"),
        "feed_last_error": status.get("last_error"),
        "feed_last_tick_at": status.get("last_tick_at"),
    }


def _feed_admissible(feed: Any, cfg: LiveConfig) -> Optional[str]:
    """ورودی را مسدود می‌کند اگر فید کهنه/آفلاین/سنتتیک باشد (فقط کاغذی).

    خروجی: None اگر پذیرفتنی است، در غیر این صورت دلیل مسدودسازی.
    """
    st = feed.status_snapshot() if hasattr(feed, "status_snapshot") else {}
    if st.get("stale"):
        return "stale"
    if not st.get("live") and os.environ.get(
        "PAPER_ALLOW_SYNTHETIC_PAPER", "0"
    ).strip().lower() not in ("1", "true", "yes", "y", "on"):
        return "offline_or_synthetic"
    return None


def run_one_tick(cfg: LiveConfig, bird: Any, feed: Any, broker: Any,
                 state: dict, lock: Any) -> dict:
    result: dict = {"ok": False, "error": None}
    try:
        if getattr(getattr(bird, "account", None), "halted", False):
            result["error"] = "halted"
            with lock:
                state["runner_last_error"] = "halted"
            return result
    except Exception:
        pass

    try:
        data = feed.market(cfg.symbol)
    except Exception as exc:
        err = f"feed error: {type(exc).__name__}: {redact_text(exc)}"
        with lock:
            state["runner_last_error"] = err
            state.update(_feed_fields(feed))
        result["error"] = err
        return result

    # مسدودی ورودی روی فید کهنه/آفلاین/سنتتیک — هیچ عدد made-up نمی‌رود.
    _blocked = _feed_admissible(feed, cfg)
    if _blocked is not None:
        _err = f"feed blocked: {_blocked}"
        with lock:
            state["runner_last_error"] = _err
            state.update(_feed_fields(feed))
        result["error"] = _err
        return result

    feed_source = getattr(feed, "active", None) or "unknown"
    feed_price = getattr(data, "price", None)
    feed_ts = time.time()
    with lock:
        state["feed_source"] = feed_source
        state["feed_symbol"] = cfg.symbol
        state["feed_price"] = feed_price
        state["feed_updated_at"] = feed_ts
        state.update(_feed_fields(feed))
        state["runner_last_error"] = None
    result["feed_source"] = feed_source
    result["feed_price"] = feed_price
    result["feed_updated_at"] = feed_ts

    try:
        cycle = bird.run_cycle(data)
    except Exception as exc:
        err = f"cycle error: {type(exc).__name__}: {redact_text(exc)}"
        with lock:
            state["runner_last_error"] = err
        result["error"] = err
        return result

    with lock:
        state["last"] = cycle
        state["data"] = data
        state["data_at"] = feed_ts
        if "bird" in state:
            state["bird"] = bird
        state["runner_last_error"] = None

    try:
        if getattr(cycle, "order", None) is not None and getattr(cycle, "proposal", None) is not None:
            order = cycle.order
            pos = broker.position() if hasattr(broker, "position") else None
            if pos is not None:
                qty = float(pos.get("qty", 0.0))
                side_val = getattr(order.side, "value", str(order.side))
                if (qty > 0 and side_val == "SELL") or (qty < 0 and side_val == "BUY"):
                    try:
                        pnl = broker.close(abs(qty), float(data.price), "signal")
                        if hasattr(broker, "record_trade"):
                            broker.record_trade(float(pnl))
                    except Exception:
                        pass
            if broker.position() is None:
                try:
                    broker.submit(order)
                except Exception:
                    pass
    except Exception as exc:
        with lock:
            state["runner_last_error"] = f"broker error: {type(exc).__name__}: {redact_text(exc)}"

    try:
        if hasattr(broker, "mark"):
            broker.mark = float(data.price)
        else:
            setattr(broker, "_mark", float(data.price))
    except Exception:
        pass

    result["ok"] = True
    result["cycle"] = cycle
    return result


_RUNNER_STOP = None
_RUNNER_THREAD = None
_RUNNER_LOCK = threading.Lock()


def _cycle_sec() -> int:
    return max(5, _env_int("PAPER_CYCLE_SEC", 60))


def _autorun_enabled() -> bool:
    return _env_flag("PAPER_AUTORUN", "1")


def start_paper_runner(cfg=None, state=None, bird=None, feed=None, broker=None, lock=None):
    global _RUNNER_STOP, _RUNNER_THREAD
    with _RUNNER_LOCK:
        if _RUNNER_THREAD is not None and getattr(_RUNNER_THREAD, "is_alive", lambda: False)():
            return _RUNNER_THREAD
        if not _autorun_enabled():
            return None
        if cfg is None:
            cfg = LiveConfig.from_env()
        if state is None:
            try:
                from . import server as _srv
                state = _srv.STATE
            except Exception:
                state = {}
        if lock is None:
            try:
                from . import server as _srv
                lock = _srv.LOCK
            except Exception:
                import threading as _t
                lock = _t.RLock()
        if bird is None:
            try:
                from . import server as _srv
                bird = _srv.STATE.get("bird")
            except Exception:
                bird = None
        if feed is None:
            try:
                feed = AutoFeed(cfg.feed, cfg.interval)
                if hasattr(feed, "log_startup"):
                    feed.log_startup()
            except Exception:
                feed = None
        if broker is None:
            try:
                from . import server as _srv
                broker = _srv.STATE.get("paper_broker")
            except Exception:
                broker = None
        if broker is None:
            try:
                broker = make_broker(cfg, cfg.var_dir / "broker_paper.json")
            except Exception:
                broker = None

        if bird is None or feed is None or broker is None:
            return None
        # مرز PaperBroker-only: هرگز بروکر زندهٔ کریپتو در این مسیر عملیاتی.
        if getattr(broker, "live", False):
            raise RuntimeError(
                "start_paper_runner refused a live broker (Bybit/Binance); "
                "operational trading is Paper-only (broker=paper). Live trading "
                "requires the explicit run_live path."
            )

        try:
            with lock:
                state["paper_broker"] = broker
                state.setdefault("feed_source", getattr(feed, "active", "unknown"))
                state.setdefault("feed_price", None)
                state.setdefault("feed_updated_at", None)
                state.setdefault("feed_symbol", cfg.symbol)
                state.setdefault("runner_last_error", None)
        except Exception:
            pass

        stop = threading.Event()
        _RUNNER_STOP = stop

        def loop():
            stop.wait(5)
            while not stop.is_set():
                if not getattr(getattr(bird, "account", None), "halted", False):
                    try:
                        run_one_tick(cfg, bird, feed, broker, state, lock)
                    except Exception:
                        pass
                stop.wait(_cycle_sec())

        t = threading.Thread(target=loop, name="blackbird-paper-runner", daemon=True)
        t.start()
        _RUNNER_THREAD = t
        return t


def stop_paper_runner() -> None:
    global _RUNNER_STOP, _RUNNER_THREAD
    with _RUNNER_LOCK:
        if _RUNNER_STOP is not None:
            _RUNNER_STOP.set()
        _RUNNER_STOP = None
        _RUNNER_THREAD = None
