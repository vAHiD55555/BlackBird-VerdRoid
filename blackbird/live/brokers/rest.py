"""بروکرهای واقعی (Bybit / Binance) با امضای HMAC — فقط در حالت live.

هیچ‌وقت به‌صورت پیش‌فرض فعال نمی‌شوند؛ فعال‌سازی با BLACKBIRD_MODE=live
و BLACKBIRD_API_KEY / BLACKBIRD_API_SECRET انجام می‌شود.
"""

from __future__ import annotations

import json
import time
import urllib.parse
from pathlib import Path
from typing import Optional

from ...models import Order, Side
from ..config import LiveConfig
from ..http import LiveError, get_json, now_ms, post_json, sign_hmac, with_retries
from ..instruments import infer_market
from .forex_paper import ForexPaperBroker
from .paper import PaperBroker


class _RestBroker:
    live = True
    quote = "USDT"

    def __init__(self, cfg: LiveConfig) -> None:
        if not (cfg.api_key and cfg.api_secret):
            raise LiveError(f"{self.name}: کلید API لازم است (BLACKBIRD_API_KEY).")
        self.cfg = cfg
        self.key = cfg.api_key
        self.secret = cfg.api_secret

    # --- helpers ---
    def _sign(self, payload: str) -> dict:
        return {self.AUTH_HEADER: self.key, self.SIGN_HEADER: sign_hmac(self.secret, payload)}

    def available(self) -> float:  # pragma: no cover - نیاز به شبکه
        raise NotImplementedError

    def equity(self, mark: float) -> float:  # pragma: no cover
        raise NotImplementedError

    def position(self) -> Optional[dict]:  # pragma: no cover
        raise NotImplementedError

    def submit(self, order: Order) -> Order:  # pragma: no cover
        raise NotImplementedError

    def close(self, qty: float, mark: float, reason: str) -> float:  # pragma: no cover
        raise NotImplementedError


class BybitBroker(_RestBroker):
    """Bybit v5 — Linear Perpetual."""

    name = "bybit"
    BASE = "https://api.bybit.com"
    AUTH_HEADER = "X-BAPI-API-KEY"
    SIGN_HEADER = "X-BAPI-SIGN"

    def _signed(self, method: str, path: str, body: dict | None = None):
        ts = str(now_ms())
        recv = "5000"
        if method == "GET":
            query = urllib.parse.urlencode(body or {})
            payload = f"{ts}{self.key}{recv}{query}"
            url = f"{self.BASE}{path}?{query}"
            headers = self._sign(payload)
            headers["X-BAPI-TIMESTAMP"] = ts
            headers["X-BAPI-RECV-WINDOW"] = recv
            return get_json(url, headers)
        raw = json.dumps(body or {}, separators=(",", ":"))
        payload = f"{ts}{self.key}{recv}{raw}"
        headers = self._sign(payload)
        headers.update({"X-BAPI-TIMESTAMP": ts, "X-BAPI-RECV-WINDOW": recv,
                        "Content-Type": "application/json"})
        return post_json(f"{self.BASE}{path}", body or {}, headers)

    def available(self) -> float:  # pragma: no cover
        d = self._signed("GET", "/v5/account/wallet-balance",
                         {"accountType": "UNIFIED"})
        rows = (d or {}).get("result", {}).get("list") or []
        if not rows:
            raise LiveError("bybit: خالی بودن wallet-balance")
        coins = rows[0].get("coin") or []
        for c in coins:
            if c.get("coin") == self.quote:
                return float(c.get("availableToWithdraw")
                             or c.get("walletBalance") or 0.0)
        return 0.0

    def equity(self, mark: float) -> float:  # pragma: no cover
        d = self._signed("GET", "/v5/account/wallet-balance",
                         {"accountType": "UNIFIED"})
        rows = (d or {}).get("result", {}).get("list") or []
        return float(rows[0].get("totalEquity", 0.0)) if rows else 0.0

    def position(self) -> Optional[dict]:  # pragma: no cover
        d = self._signed("GET", "/v5/position/list",
                         {"category": "linear", "symbol": self.cfg.symbol})
        rows = (d or {}).get("result", {}).get("list") or []
        for r in rows:
            size = float(r.get("size", 0.0))
            if size > 0:
                return {"qty": size,
                        "entry": float(r.get("avgPrice", 0.0)),
                        "opened": float(r.get("createdTime", 0)) / 1000.0}
        return None

    def submit(self, order: Order) -> Order:  # pragma: no cover
        body = {
            "category": "linear",
            "symbol": order.symbol or self.cfg.symbol,
            "side": "Buy" if order.side == Side.BUY else "Sell",
            "orderType": "Limit",
            "price": f"{order.price:.6f}",
            "qty": f"{order.quantity:.6f}",
            "timeInForce": "GTC",
            "reduceOnly": False,
            "orderLinkId": f"bb-{now_ms()}",
        }
        d = self._signed("POST", "/v5/order/create", body)
        ret = (d or {}).get("retCode", -1)
        if ret != 0:
            raise LiveError(f"bybit: رد سفارش ({ret}) "
                            f"{(d or {}).get('retMsg')}")
        order.filled = False   # Limit: پرشدن بعداً تأیید می‌شود
        order.slippage = 0.0
        return order

    def close(self, qty: float, mark: float, reason: str) -> float:  # pragma: no cover
        body = {
            "category": "linear",
            "symbol": self.cfg.symbol,
            "side": "Sell",
            "orderType": "Market",
            "qty": f"{qty:.6f}",
            "reduceOnly": True,
            "orderLinkId": f"bbx-{now_ms()}",
        }
        d = self._signed("POST", "/v5/order/create", body)
        if (d or {}).get("retCode", -1) != 0:
            raise LiveError(f"bybit: بستن ناموفق {(d or {}).get('retMsg')}")
        return 0.0


class BinanceBroker(_RestBroker):
    """Binance — USDT-M Futures."""

    name = "binance"
    BASE = "https://fapi.binance.com"
    AUTH_HEADER = "X-MBX-APIKEY"
    SIGN_HEADER = "X-MBX-SIGN"

    def _signed(self, method: str, path: str, params: dict | None = None):
        q = urllib.parse.urlencode(params or {})
        q = f"{q}&timestamp={now_ms()}&recvWindow=5000" if q else \
            f"timestamp={now_ms()}&recvWindow=5000"
        sig = sign_hmac(self.secret, q)
        url = f"{self.BASE}{path}?{q}&signature={sig}"
        headers = {self.AUTH_HEADER: self.key}
        return get_json(url, headers) if method == "GET" else \
            post_json(f"{self.BASE}{path}", {}, headers)

    def available(self) -> float:  # pragma: no cover
        d = self._signed("GET", "/fapi/v2/balance")
        for a in (d or []):
            if a.get("asset") == self.quote:
                return float(a.get("availableBalance", 0.0))
        return 0.0

    def equity(self, mark: float) -> float:  # pragma: no cover
        d = self._signed("GET", "/fapi/v2/account")
        return float((d or {}).get("totalMarginBalance", 0.0))

    def position(self) -> Optional[dict]:  # pragma: no cover
        d = self._signed("GET", "/fapi/v2/positionRisk",
                         {"symbol": self.cfg.symbol})
        for r in (d or []):
            size = float(r.get("positionAmt", 0.0))
            if abs(size) > 0:
                return {"qty": abs(size),
                        "entry": float(r.get("entryPrice", 0.0)),
                        "opened": time.time()}
        return None

    def submit(self, order: Order) -> Order:  # pragma: no cover
        params = {
            "symbol": order.symbol or self.cfg.symbol,
            "side": "BUY" if order.side == Side.BUY else "SELL",
            "type": "LIMIT",
            "timeInForce": "GTC",
            "quantity": f"{order.quantity:.6f}",
            "price": f"{order.price:.6f}",
        }
        d = self._signed("POST", "/fapi/v1/order", params)
        if (d or {}).get("code", -1) != 0:
            raise LiveError(f"binance: رد سفارش {(d or {}).get('msg')}")
        order.filled = False
        order.slippage = 0.0
        return order

    def close(self, qty: float, mark: float, reason: str) -> float:  # pragma: no cover
        params = {"symbol": self.cfg.symbol, "side": "SELL", "type": "MARKET",
                  "quantity": f"{qty:.6f}", "reduceOnly": "true"}
        d = self._signed("POST", "/fapi/v1/order", params)
        if (d or {}).get("code", -1) != 0:
            raise LiveError(f"binance: بستن ناموفق {(d or {}).get('msg')}")
        return 0.0



def make_broker(cfg: LiveConfig, path=None):
    """انتخاب بروکر بر اساس بازار نماد فعال؛ فارکس همیشه Paper است.

    - نماد فارکس: ForexPaperBroker (هیچ بروکر زندهٔ فارکس وصل نیست؛
      انتخاب bybit/binance در حالت live برای فارکس صریحاً رد می‌شود).
    - نماد کریپتو: رفتار قبلی (paper / bybit / binance / auto).
    """
    choice = (cfg.broker or "auto").lower()
    market = infer_market(getattr(cfg, "symbol", "BTCUSDT"))
    if market == "forex":
        if choice in ("bybit", "binance") and cfg.is_live:
            raise LiveError(
                "بروکر زندهٔ فارکس وصل نیست؛ فقط forex_paper (Paper) فعال است.")
        fx_path = None
        if path is not None:
            p = Path(path)
            fx_path = p.with_name("broker_forex_paper.json")
        return ForexPaperBroker(
            float(getattr(cfg, "active_balance", cfg.forex_balance)),
            spread_bps=float(getattr(cfg, "forex_spread_bps", 8.0)),
            maker_fee=cfg.maker_fee, taker_fee=cfg.taker_fee, path=fx_path,
            leverage=float(getattr(cfg, "forex_leverage", 50.0)),
            swap_long_bps_per_day=float(getattr(cfg, "forex_swap_long_bps_per_day", 0.0)),
            swap_short_bps_per_day=float(getattr(cfg, "forex_swap_short_bps_per_day", 0.0)),
        )
    if choice == "forex_paper":
        raise LiveError("forex_paper فقط برای نمادهای فارکس است؛ برای کریپتو broker=paper")
    slip = float(getattr(cfg, "slip_buffer", 0.0005) or 0.0)
    if choice == "paper":
        return PaperBroker(cfg.balance, cfg.maker_fee, cfg.taker_fee, path,
                           slip_buffer=slip)
    if choice == "bybit":
        return BybitBroker(cfg)
    if choice == "binance":
        return BinanceBroker(cfg)
    # auto: فقط با کلید واقعی → live، در غیر این صورت کاغذی
    if cfg.is_live and cfg.api_key and cfg.api_secret:
        return BybitBroker(cfg)
    return PaperBroker(cfg.balance, cfg.maker_fee, cfg.taker_fee, path,
                       slip_buffer=slip)
