"""موتور جداگانهٔ فارکس کاغذی — فقط Paper و کاملاً جدا از موتور کریپتو.

این حلقه با نمادهای فارکس (EURUSD, GBPUSD, USDJPY) و فید مرجع رایگان
Frankfurter کار می‌کند. هر چرخه برای هر نماد یک رکورد ``fx_quote`` در
ژورنال فارکس (``var/journal/*_forex.jsonl``) می‌نویسد و سپس چرخهٔ کاغذی
فارکس را اجرا می‌کند. وضعیت در فایل مستقل ``var/engine_status_forex.json``
ذخیره می‌شود. هیچ فایل یا حساب کریپتو خوانده/نوشته نمی‌شود.
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from blackbird.live.config import LiveConfig  # noqa: E402
from blackbird.live.feeds import AutoFeed  # noqa: E402
from blackbird.live.forex_dashboard import forex_enabled  # noqa: E402
from blackbird.live.instruments import infer_market, normalize_symbol  # noqa: E402
from blackbird.live.journal import DiskJournal  # noqa: E402
from blackbird.cores.supervisor import run_once  # noqa: E402

DEFAULT_FOREX_SYMBOLS = ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD")
FOREX_INTERVAL = "60"
FOREX_FEED = "frankfurter"
CYCLE_SECONDS = max(15, int(os.environ.get("FOREX_CYCLE_SECONDS", "60") or 60))
STATUS_PATH = Path(
    os.environ.get("FOREX_STATUS_PATH")
    or (HERE / "var" / "engine_status_forex.json")
)


def _log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)


def forex_symbols() -> list[str]:
    """Forex symbols for this loop only; never reads BLACKBIRD_SYMBOLS."""
    raw = (os.environ.get("BLACKBIRD_FOREX_SYMBOLS") or "").strip()
    tokens: list[str] = []
    if raw:
        for chunk in raw.replace(";", ",").split(","):
            tokens.extend(chunk.split())
    out: list[str] = []
    for token in tokens:
        symbol = normalize_symbol(token)
        if symbol and infer_market(symbol) == "forex" and symbol not in out:
            out.append(symbol)
    if not out:
        out = list(DEFAULT_FOREX_SYMBOLS)
    return out


def forex_cfg(base: Optional[LiveConfig] = None,
              symbols: Optional[list[str]] = None) -> LiveConfig:
    """Paper-only Forex config, separate from the crypto engine settings."""
    cfg = base or LiveConfig.from_env()
    cfg.mode = "paper"
    cfg.broker = "forex_paper"
    cfg.feed = FOREX_FEED
    cfg.interval = FOREX_INTERVAL
    pool = list(symbols or forex_symbols())
    pool = [s for s in (normalize_symbol(x) for x in pool)
            if s and infer_market(s) == "forex"]
    if not pool:
        pool = list(DEFAULT_FOREX_SYMBOLS)
    cfg.symbols = pool
    cfg.symbol = pool[0]
    return cfg


def build_fx_quote(cfg: Optional[LiveConfig], symbol: str, price: float,
                   source: str = FOREX_FEED, now: Optional[float] = None,
                   quality: str = "reference_real",
                   timestamp: Optional[str] = None,
                   age_seconds: float = 0.0) -> dict:
    """Build one honest Forex quote payload for the ``fx_quote`` journal kind.

    Frankfurter is a daily reference rate (reference_real); the gold feed is
    an indicative live spot quote (live_quote). Bid/ask/spread stay None
    because these sources do not provide them; no number is invented.
    """
    now = float(now if now is not None else time.time())
    return {
        "symbol": normalize_symbol(symbol),
        "bid": None,
        "ask": None,
        "mid": float(price),
        "price": float(price),
        "spread_bps": None,
        "source": str(source or FOREX_FEED),
        "quality": str(quality or "reference_real"),
        "timestamp": (str(timestamp) if timestamp else
                      time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))),
        "age_seconds": float(age_seconds or 0.0),
        "commission_model": (getattr(cfg, "forex_commission_model", "")
                             if cfg is not None else None),
        "paper_only": True,
    }


def append_fx_quotes(cfg: LiveConfig, feed: Any, journal: DiskJournal,
                     symbols: list[str], now: Optional[float] = None) -> dict:
    """Fetch and journal one fx_quote per Forex symbol for this cycle."""
    quotes: list[dict] = []
    errors: list[dict] = []
    for symbol in symbols:
        try:
            price = float(feed.ticker(symbol))
            if price <= 0:
                raise ValueError(f"invalid price for {symbol}")
            source = getattr(feed, "active", None) or FOREX_FEED
            quality = getattr(feed, "active_quality", None) or "reference_real"
            meta = getattr(feed, "last_quote", None)
            ts = None
            age = 0.0
            if isinstance(meta, dict) and normalize_symbol(meta.get("symbol")) == normalize_symbol(symbol):
                ts = meta.get("timestamp") or None
                try:
                    age = float(meta.get("age_seconds") or 0.0)
                except (TypeError, ValueError):
                    age = 0.0
            payload = build_fx_quote(cfg, symbol, price, source=source, now=now,
                                     quality=quality, timestamp=ts,
                                     age_seconds=age)
            journal.append("fx_quote", payload)
            quotes.append(payload)
        except Exception as exc:  # one bad symbol must not stop the others
            errors.append({"symbol": symbol, "error": f"{type(exc).__name__}: {exc}"})
    return {"quotes": quotes, "errors": errors}


def run_forex_cycle(cfg: LiveConfig, feed: Any, journal: DiskJournal,
                    symbols: Optional[list[str]] = None,
                    now: Optional[float] = None,
                    cycle_runner: Optional[Callable[[LiveConfig], dict]] = None) -> dict:
    """Run one Forex paper cycle: quotes first, then the paper engine cycle."""
    symbols = list(symbols or cfg.normalized_symbols())
    quote_result = append_fx_quotes(cfg, feed, journal, symbols, now=now)
    runner = cycle_runner or run_once
    results: list[dict] = []
    errors = list(quote_result["errors"])
    for symbol in symbols:
        cfg.symbol = symbol
        try:
            result = runner(cfg) or {}
            results.append({
                "symbol": symbol,
                "executed": bool(result.get("executed")),
                "reason": result.get("reason", ""),
                "rejection_stage": result.get("rejection_stage", ""),
            })
        except Exception as exc:
            errors.append({"symbol": symbol, "error": f"{type(exc).__name__}: {exc}"})
    return {"quotes": quote_result["quotes"], "results": results, "errors": errors}


def _write_status(record: dict) -> None:
    try:
        STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATUS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, STATUS_PATH)
    except OSError:
        pass


def main() -> None:
    cfg = forex_cfg()
    cfg.ensure_dirs()
    feed = AutoFeed(FOREX_FEED, cfg.frankfurter_base_url)
    journal = DiskJournal(cfg, "alpha")
    symbols = list(cfg.symbols)
    _log(f"BlackBird Forex paper engine start: mode={cfg.mode} symbols={symbols} "
         f"interval={cfg.interval} feed={FOREX_FEED} cycle={CYCLE_SECONDS}s")
    once = "--once" in sys.argv
    cycle_no = 0
    watch_every = max(1, int(os.environ.get("BLACKBIRD_GEMINI_FOREX_WATCH_EVERY", "5") or 5))
    while True:
        cycle_no += 1
        t0 = time.time()
        record: dict = {
            "source": "forex-engine",
            "paper_only": True,
            "mode": cfg.mode,
            "symbols": symbols,
            "interval": cfg.interval,
            "feed": FOREX_FEED,
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        if not forex_enabled(cfg):
            record.update({"enabled": False, "waiting_reason": "forex_disabled",
                           "seconds": 0.0, "quotes": [], "results": [], "error": ""})
            _write_status(record)
            if once:
                return
            time.sleep(CYCLE_SECONDS)
            continue
        error = ""
        try:
            out = run_forex_cycle(cfg, feed, journal, symbols)
            record.update({"enabled": True, "quotes": out["quotes"],
                           "results": out["results"], "errors": out["errors"]})
            if out["errors"]:
                error = "; ".join(e["error"] for e in out["errors"])[:300]
            # On-duty (Gemini) watch on the Forex line: own journal and state.
            try:
                from blackbird.live import gemini_onduty as _go
                from blackbird.live import model_free as _mf
                if _go.enabled() and (cycle_no % watch_every) == 1:
                    rows = [{"symbol": q.get("symbol"), "price": q.get("price")}
                            for q in (record.get("quotes") or [])]
                    summary = {
                        "mode": "paper", "market": "forex",
                        "active_symbol": (rows[0]["symbol"] if rows else ""),
                        "interval": cfg.interval, "halted": False,
                        "open_position": None, "trades_today": 0,
                        "symbols": rows}
                    _go.maybe_watch(cfg, summary)
                record["gemini_onduty"] = _go.status_payload(cfg)
                record["model_free"] = _mf.status_payload(cfg)
            except Exception as exc:  # never break the Forex loop
                record["gemini_onduty_error"] = f"{type(exc).__name__}: {exc}"[:160]
        except Exception:  # noqa: BLE001 - never crash the parent process
            error = traceback.format_exc(limit=4)
            record.update({"enabled": True, "quotes": [], "results": [], "errors": []})
        record.update({"seconds": round(time.time() - t0, 2), "error": error.strip()})
        _write_status(record)
        _log(f"forex cycle {record['seconds']}s quotes={len(record.get('quotes') or [])} "
             f"executed={sum(1 for r in record.get('results') or [] if r.get('executed'))} "
             f"err={(error.strip().splitlines()[-1] if error.strip() else '-')[:140]}")
        if once:
            return
        time.sleep(CYCLE_SECONDS)


if __name__ == "__main__":
    main()
