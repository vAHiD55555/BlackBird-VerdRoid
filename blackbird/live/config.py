"""پیکربندی یک‌جای زیرساخت زنده.

تراز اولویت: پیش‌فرض کلاس < config.json < متغیر محیطی (BLACKBIRD_*).
هیچ‌یک از مقادیر باعث خطای راه‌اندازی نمی‌شوند؛ validate() به صورت صریح فراخوانی می‌شود
و یک گزارش قابل-readhuman می‌چاپد.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path

from .instruments import infer_market, instrument_for, normalize_instruments, normalize_symbol


def _env(key: str, default: str) -> str:
    v = os.environ.get(f"BLACKBIRD_{key}")
    return v if v not in (None, "") else default


def _envf(key: str, default: float) -> float:
    try:
        return float(_env(key, str(default)))
    except ValueError:
        return default


def _envi(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except ValueError:
        return default


def _envb(key: str, default: bool) -> bool:
    v = _env(key, str(default)).strip().lower()
    return v in ("1", "true", "yes", "y", "on")


def _as_bool(value, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if value in (None, ""):
        return default
    return str(value).strip().lower() in ("1", "true", "yes", "y", "on")


def _load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


@dataclass
class LiveConfig:
    """تنظیمات یکپارچه. پیش‌فرض: paper + فید خودکار + بروکر کاغذی."""

    mode: str = "paper"                 # paper | live
    symbol: str = "BTCUSDT"
    balance: float = 10_000.0
    var_dir: Path = field(default_factory=lambda: Path("var"))
    config_path: Path = field(default_factory=lambda: Path("config.json"))

    # ریسک و محدودیت‌های سخت (قانون اساسی بخش ۷)
    risk_per_trade: float = 0.005       # ۰.۵٪
    max_position_fraction: float = 0.20
    max_trades_day: int = 30
    daily_loss_limit: float = 0.04      # ۴٪
    total_loss_limit: float = 0.12      # ۱۲٪
    cooldown_sec: float = 600.0

    # هزینه‌ها
    maker_fee: float = 0.0002
    taker_fee: float = 0.0006
    slip_buffer: float = 0.0005

    # منابع
    feed: str = "auto"                  # auto | bybit | binance | synthetic | frankfurter
    broker: str = "auto"                # auto | paper | bybit | binance | forex_paper
    interval: str = "5"                 # دقیقه
    klines: int = 120

    # زمان‌بندی
    poll: float = 2.0
    verdict_timeout: float = 8.0
    jev_max_latency_ms: int = 400        # بودجهٔ تأخیر JEV؛ بیشتر از آن ورود لغو می‌شود
    cycles: int = 0                     # ۰ = بی‌نهایت

    # پژوهش و بانک استراتژی
    research_interval: float = 86400.0  # روزانه (ثانیه)
    research_candidates: int = 24       # نامزد در هر دور پژوهش
    promote_min_expectancy: float = 0.08
    promote_min_profit_factor: float = 1.1
    promote_min_trades: int = 5
    bank_max_active: int = 40

    # پلاگین‌ها
    plugins_enabled: bool = True
    plugin_risk_multiplier_min: float = 0.5

    # ابزارهای قابل‌انتخاب (کریپتو + فارکس) و پارامترهای Paper فارکس
    # Forex paper line is OFF by default behind an explicit feature flag.
    # It is public-quote paper-only: no live broker, no credentials, no real orders.
    symbols: list[str] = field(default_factory=lambda: ["BTCUSDT"])
    forex_enabled: bool = False
    # The Forex paper line runs on its own USD budget, separate from the main
    # BlackBird paper balance. It never reads or changes ``balance``.
    forex_balance: float = 100.0
    frankfurter_base_url: str = "https://api.frankfurter.dev/v1"
    forex_spread_bps: float = 8.0
    forex_commission_usd_per_lot: float = 0.0
    forex_leverage: float = 50.0
    forex_swap_long_bps_per_day: float = 0.0
    forex_swap_short_bps_per_day: float = 0.0
    respect_market_session: bool = True

    # اعتبارنامه (فقط در حالت live لازم است)
    api_key: str = ""
    api_secret: str = ""

    def __post_init__(self) -> None:
        requested = normalize_symbol(self.symbol) or "BTCUSDT"
        pool = normalize_instruments(self.symbols, requested)
        # نماد فعال همیشه اول فهرست باشد تا symbol/symbols از هم جدا نیفتند.
        self.symbols = [requested] + [s for s in pool if s != requested]
        self.symbol = requested

    # ---------- ساخت ----------
    @classmethod
    def from_env(cls, config_path: str | Path | None = None) -> "LiveConfig":
        cp = Path(config_path) if config_path is not None else Path(_env("CONFIG_PATH", "config.json"))
        json_data = _load_json(cp)
        var = Path(_env("VAR_DIR", "var"))

        def env_or_json(key: str, default):
            # متغیر محیطی برنده است؛ اگر نبود، از config.json می‌خواند؛ اگر نبود، پیش‌فرض.
            env_key = f"BLACKBIRD_{key}"
            if env_key in os.environ and os.environ[env_key] not in ("", None):
                return os.environ[env_key]
            if key in json_data and json_data[key] not in (None, ""):
                return json_data[key]
            return default

        _symbol_raw = env_or_json("SYMBOL", None)
        _symbols_raw = env_or_json("SYMBOLS", None)

        def _first_symbol(v):
            if isinstance(v, str):
                toks = []
                for chunk in v.replace(";", ",").split(","):
                    toks.extend(chunk.split())
                return normalize_symbol(toks[0]) if toks else ""
            try:
                seq = list(v)
            except TypeError:
                return normalize_symbol(v)
            return normalize_symbol(seq[0]) if seq else ""

        _symbols_value = (_symbols_raw if _symbols_raw not in (None, "")
                          else ([str(_symbol_raw)] if _symbol_raw else ["BTCUSDT"]))
        _active_symbol = (str(_symbol_raw) if _symbol_raw
                          else (_first_symbol(_symbols_value) or "BTCUSDT"))

        return cls(
            mode=str(env_or_json("MODE", "paper")),
            symbol=str(_active_symbol),
            balance=float(env_or_json("BALANCE", 10_000.0)),
            var_dir=var,
            config_path=cp,
            risk_per_trade=float(env_or_json("RISK_PER_TRADE", 0.005)),
            max_position_fraction=float(env_or_json("MAX_POSITION_FRACTION", 0.20)),
            max_trades_day=int(env_or_json("MAX_TRADES_DAY", 30)),
            daily_loss_limit=float(env_or_json("DAILY_LOSS_LIMIT", 0.04)),
            total_loss_limit=float(env_or_json("TOTAL_LOSS_LIMIT", 0.12)),
            cooldown_sec=float(env_or_json("COOLDOWN_SEC", 600.0)),
            maker_fee=float(env_or_json("MAKER_FEE", 0.0002)),
            taker_fee=float(env_or_json("TAKER_FEE", 0.0006)),
            slip_buffer=float(env_or_json("SLIP_BUFFER", 0.0005)),
            feed=str(env_or_json("FEED", "auto")),
            broker=str(env_or_json("BROKER", "auto")),
            interval=str(env_or_json("INTERVAL", "5")),
            klines=int(env_or_json("KLINES", 120)),
            poll=float(env_or_json("POLL", 2.0)),
            verdict_timeout=float(env_or_json("VERDICT_TIMEOUT", 8.0)),
            jev_max_latency_ms=int(env_or_json("JEV_MAX_LATENCY_MS", 400)),
            cycles=int(env_or_json("CYCLES", 0)),
            research_interval=float(env_or_json("RESEARCH_INTERVAL", 86400.0)),
            research_candidates=int(env_or_json("RESEARCH_CANDIDATES", 24)),
            promote_min_expectancy=float(env_or_json("PROMOTE_MIN_EXPECTANCY", 0.08)),
            promote_min_profit_factor=float(env_or_json("PROMOTE_MIN_PROFIT_FACTOR", 1.1)),
            promote_min_trades=int(env_or_json("PROMOTE_MIN_TRADES", 5)),
            bank_max_active=int(env_or_json("BANK_MAX_ACTIVE", 40)),
            plugins_enabled=_as_bool(env_or_json("PLUGINS_ENABLED", True), True),
            plugin_risk_multiplier_min=float(env_or_json("PLUGIN_RISK_MULTIPLIER_MIN", 0.5)),
            symbols=_symbols_value,
            forex_enabled=_as_bool(env_or_json("FOREX_ENABLED", False), False),
            forex_balance=float(env_or_json("FOREX_BALANCE", 100.0)),
            frankfurter_base_url=str(env_or_json("FRANKFURTER_BASE_URL", "https://api.frankfurter.dev/v1")),
            forex_spread_bps=float(env_or_json("FOREX_SPREAD_BPS", 8.0)),
            forex_commission_usd_per_lot=float(env_or_json("FOREX_COMMISSION_USD_PER_LOT", 0.0)),
            forex_leverage=float(env_or_json("FOREX_LEVERAGE", 50.0)),
            forex_swap_long_bps_per_day=float(env_or_json("FOREX_SWAP_LONG_BPS_PER_DAY", 0.0)),
            forex_swap_short_bps_per_day=float(env_or_json("FOREX_SWAP_SHORT_BPS_PER_DAY", 0.0)),
            respect_market_session=_as_bool(env_or_json("RESPECT_MARKET_SESSION", True), True),
            api_key=os.environ.get("BLACKBIRD_API_KEY", "") or json_data.get("API_KEY", ""),
            api_secret=os.environ.get("BLACKBIRD_API_SECRET", "") or json_data.get("API_SECRET", ""),
        )

    # ---------- اعتبارسنجی ----------
    def validate(self) -> list[str]:
        """بررسی ناهماهنگی‌ها. لیستی از خطاها برمی‌گرداند (خالی = سالم)."""
        errors: list[str] = []
        if self.mode not in ("paper", "live"):
            errors.append(f"MODE نامعتبر: {self.mode!r} (باید paper یا live باشد)")
        if self.balance <= 0:
            errors.append(f"BALANCE باید مثبت باشد: {self.balance}")
        if self.forex_balance <= 0:
            errors.append(f"FOREX_BALANCE باید مثبت باشد: {self.forex_balance}")
        if not (0 < self.risk_per_trade <= 0.1):
            errors.append(f"RISK_PER_TRADE خارج از بازه امن: {self.risk_per_trade}")
        if not (0 < self.max_position_fraction <= 1.0):
            errors.append(f"MAX_POSITION_FRACTION خارج از بازه: {self.max_position_fraction}")
        if self.max_trades_day < 1:
            errors.append(f"MAX_TRADES_DAY باید >= 1 باشد: {self.max_trades_day}")
        if not (0 < self.daily_loss_limit <= 0.5):
            errors.append(f"DAILY_LOSS_LIMIT خارج از بازه: {self.daily_loss_limit}")
        if not (0 < self.total_loss_limit <= 1.0):
            errors.append(f"TOTAL_LOSS_LIMIT خارج از بازه: {self.total_loss_limit}")
        if self.maker_fee < 0 or self.taker_fee < 0:
            errors.append("کارمزد نمی‌تواند منفی باشد")
        if self.slip_buffer < 0:
            errors.append("slip_buffer نمی‌تواند منفی باشد")
        if self.feed not in ("auto", "bybit", "binance", "synthetic", "frankfurter", "biquote"):
            errors.append(f"FEED نامعتبر: {self.feed}")
        if self.broker not in ("auto", "paper", "bybit", "binance", "forex_paper"):
            errors.append(f"BROKER نامعتبر: {self.broker}")
        if self.poll <= 0:
            errors.append(f"POLL باید مثبت باشد: {self.poll}")
        if self.verdict_timeout <= 0:
            errors.append(f"VERDICT_TIMEOUT باید مثبت باشد: {self.verdict_timeout}")
        if self.research_candidates < 1:
            errors.append(f"RESEARCH_CANDIDATES باید >= 1 باشد: {self.research_candidates}")
        if not (0 < self.promote_min_profit_factor):
            errors.append(f"PROMOTE_MIN_PROFIT_FACTOR باید مثبت باشد: {self.promote_min_profit_factor}")
        if self.bank_max_active < 1:
            errors.append(f"BANK_MAX_ACTIVE باید >= 1 باشد: {self.bank_max_active}")
        if not (0 < self.plugin_risk_multiplier_min <= 1.0):
            errors.append(f"PLUGIN_RISK_MULTIPLIER_MIN خارج از بازه (۰، ۱]: {self.plugin_risk_multiplier_min}")
        if not self.symbol or not str(self.symbol).strip():
            errors.append("SYMBOL نباید خالی باشد")
        if not self.symbols:
            errors.append("SYMBOLS نباید خالی باشد")
        if self.market == "forex" and not self.forex_enabled:
            errors.append("خط فارکس خاموش است؛ برای فعال‌سازی صریح BLACKBIRD_FOREX_ENABLED=1 لازم است (فقط Paper)")
        if self.market == "forex" and self.mode == "live":
            errors.append("فارکس فقط Paper است؛ معاملهٔ زنده تا مسیر دارای مجوز رسمی فعال نمی‌شود")
        if self.market == "forex" and self.broker in ("bybit", "binance"):
            errors.append("بروکر کریپتو (bybit/binance) برای نماد فارکس قابل استفاده نیست؛ broker=forex_paper")
        if self.broker == "forex_paper" and self.market != "forex":
            errors.append("broker=forex_paper فقط برای نمادهای فارکس است")
        if not (0 < self.forex_spread_bps <= 100):
            errors.append(f"FOREX_SPREAD_BPS خارج از بازه امن: {self.forex_spread_bps}")
        if self.forex_commission_usd_per_lot < 0:
            errors.append("FOREX_COMMISSION_USD_PER_LOT نمی‌تواند منفی باشد")
        if not (1 <= self.forex_leverage <= 500):
            errors.append(f"FOREX_LEVERAGE خارج از بازه امن: {self.forex_leverage}")
        if abs(self.forex_swap_long_bps_per_day) > 1000 or abs(self.forex_swap_short_bps_per_day) > 1000:
            errors.append("FOREX_SWAP_*_BPS_PER_DAY خارج از بازه امن (بیشینهٔ ۱۰۰۰)")
        if not str(self.frankfurter_base_url).startswith(("http://", "https://")):
            errors.append(f"FRANKFURTER_BASE_URL نامعتبر: {self.frankfurter_base_url!r}")
        if self.is_live and not (self.api_key and self.api_secret):
            errors.append("در حالت live هر دو BLACKBIRD_API_KEY و BLACKBIRD_API_SECRET الزامی است")
        return errors

    # ---------- مشتقات ----------
    @property
    def is_live(self) -> bool:
        return self.mode == "live"

    @property
    def market(self) -> str:
        """طبقهٔ بازار نماد فعال: crypto | forex."""
        return infer_market(self.symbol)

    @property
    def forex_commission_model(self) -> str:
        """Label the Forex cost scenario honestly.

        A zero or default commission is only a spread-only scenario, not a
        verified broker cost. Any live Forex use needs a compliant licensed route.
        """
        return ("spread_only_unverified"
                if self.forex_commission_usd_per_lot <= 0
                else "spread_plus_commission")

    @property
    def active_balance(self) -> float:
        """Budget for the active market: Forex budget only for Forex."""
        if self.market == "forex":
            return float(self.forex_balance)
        return float(self.balance)

    @property
    def instrument(self):
        return instrument_for(self.symbol)

    def normalized_symbols(self) -> list[str]:
        return normalize_instruments(getattr(self, "symbols", None), self.symbol)

    def session_status(self, when=None) -> dict:
        from .sessions import session_status
        return session_status(self.market, symbol=self.symbol, when=when)

    def round_trip_cost_for(self, maker_entry: bool = False) -> float:
        """هزینهٔ واقع‌گرایانهٔ رفت‌وبرگشت (کسر قیمت).

        خروج (حد ضرر/هدف/زمان) در عمل همیشه taker است؛ ورود فقط وقتی maker است
        که واقعاً سفارش limit باشد. اسلیپیج هر دو سمت اعمال می‌شود.
        """
        entry = self.maker_fee if maker_entry else self.taker_fee
        return entry + self.taker_fee + 2 * self.slip_buffer

    @property
    def round_trip_cost(self) -> float:
        """هزینهٔ پیش‌فرض RuleBook: ورود market (taker) و خروج taker."""
        return self.round_trip_cost_for(maker_entry=False)

    def ensure_dirs(self) -> None:
        for sub in ("spool", "logs", "journal", "bank"):
            (self.var_dir / sub).mkdir(parents=True, exist_ok=True)

    def redacted(self) -> dict:
        """خروجی امن برای لاگ/داشبورد (بدون راز)."""
        return {
            "mode": self.mode,
            "symbol": self.symbol,
            "balance": self.balance,
            "forex_balance": self.forex_balance,
            "active_balance": self.active_balance,
            "risk_per_trade": self.risk_per_trade,
            "max_trades_day": self.max_trades_day,
            "daily_loss_limit": self.daily_loss_limit,
            "feed": self.feed,
            "broker": self.broker,
            "forex_enabled": self.forex_enabled,
            "forex_commission_model": self.forex_commission_model,
            "interval": self.interval,
            "has_keys": bool(self.api_key and self.api_secret),
            "plugins_enabled": self.plugins_enabled,
            "symbols": self.normalized_symbols(),
            "market": self.market,
            "instrument": self.instrument.to_dict(),
            "session": self.session_status(),
            "forex_spread_bps": self.forex_spread_bps,
            "forex_commission_usd_per_lot": self.forex_commission_usd_per_lot,
            "forex_leverage": self.forex_leverage,
            "respect_market_session": self.respect_market_session,
        }

    def as_dict(self) -> dict:
        """تمام فیلدها به‌صورت dict (برای ذخیره در config.json)."""
        out: dict = {}
        for f in fields(self):
            v = getattr(self, f.name)
            if isinstance(v, Path):
                v = str(v)
            out[f.name] = v
        out.pop("config_path", None)
        return out

    def save_json(self, path: str | Path | None = None) -> None:
        """تنظیمات فعلی را به config.json می‌نویسد (برای نسخه‌سازی)."""
        target = Path(path) if path is not None else self.config_path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8") as fh:
            json.dump(self.as_dict(), fh, ensure_ascii=False, indent=2)

# ---------- Feed-mode compatibility ----------
# LiveConfig.validate() originally accepted only
# auto|bybit|binance|synthetic|frankfurter, while AutoFeed also supports
# live|okx|bitget|mexc (public feeds). Accept those modes here, and normalise
# mode/feed/broker casing after __post_init__ so "OKX"/"Auto" from env or
# config.json cannot drift from the lowercase values the feed code expects.
_orig_liveconfig_post_init = LiveConfig.__post_init__


def _liveconfig_post_init(self) -> None:
    _orig_liveconfig_post_init(self)
    self.mode = str(self.mode or "paper").strip().lower()
    self.feed = str(self.feed or "auto").strip().lower()
    self.broker = str(self.broker or "auto").strip().lower()


LiveConfig.__post_init__ = _liveconfig_post_init

_orig_liveconfig_validate = LiveConfig.validate


def _liveconfig_validate(self) -> list[str]:
    errors = _orig_liveconfig_validate(self)
    if str(getattr(self, "feed", "") or "").strip().lower() in (
            "live", "okx", "bitget", "mexc"):
        errors = [e for e in errors if not str(e).startswith("FEED نامعتبر")]
    return errors


LiveConfig.validate = _liveconfig_validate
