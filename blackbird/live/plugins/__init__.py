"""سیستم پلاگین (port از plugins/vol-brake.js).

هر پلاگین manifest دارد (نام، نسخه، مجوزها، اولویت).
لایه risk-overlay: هر پلاگین ضریب ریسک پیشنهادی می‌دهد؛ سیستم MIN را می‌گیرد
و به بازه (۰، ۱] ক্লamped می‌کند. پلاگین نمی‌تواند ریسک را افزایش دهد.
"""

from __future__ import annotations

import importlib
import inspect
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional


@dataclass
class PluginManifest:
    name: str
    version: str = "1.0.0"
    api_version: int = 1
    description: str = ""
    permissions: List[str] = field(default_factory=list)
    priority: int = 50


class PluginBase:
    """پایهٔ پلاگین. متدهای on_tick / on_bar / risk_overlay / on_report."""

    manifest: PluginManifest

    def register(self, ctx) -> None:
        """فراخوانی می‌شود هنگام ثبت در رجیستری."""
        pass

    def on_tick(self, symbol: str, price: float) -> None:
        pass

    def on_bar(self, symbol: str, candle) -> None:
        pass

    def risk_overlay(self, symbol: str, price: float) -> float:
        """ضریب پیشنهادی در بازه (۰، ۱]. ۱ = بدون تغییر."""
        return 1.0

    def on_report(self) -> Optional[str]:
        return None


class PluginRegistry:
    def __init__(self, cfg) -> None:
        self.cfg = cfg
        self.plugins: List[PluginBase] = []
        self.enabled = bool(getattr(cfg, "plugins_enabled", True))
        self.risk_min = float(getattr(cfg, "plugin_risk_multiplier_min", 0.5))

    def register(self, plugin: PluginBase) -> None:
        self.plugins.append(plugin)
        try:
            plugin.register(self)
        except Exception:
            pass
        self.plugins.sort(key=lambda p: getattr(p.manifest, "priority", 50))

    def risk_multiplier(self, symbol: str, price: float) -> float:
        """MIN در میان تمام پلاگین‌ها، 클amped به (۰، ۱]."""
        if not self.enabled or not self.plugins:
            return 1.0
        mult = 1.0
        for p in self.plugins:
            try:
                m = float(p.risk_overlay(symbol, price))
            except Exception:
                continue
            if m < mult:
                mult = m
        return max(self.risk_min, min(1.0, mult))

    def on_tick(self, symbol: str, price: float) -> None:
        for p in self.plugins:
            try:
                p.on_tick(symbol, price)
            except Exception:
                pass

    def on_bar(self, symbol: str, candle) -> None:
        for p in self.plugins:
            try:
                p.on_bar(symbol, candle)
            except Exception:
                pass

    def on_report(self) -> List[str]:
        out: List[str] = []
        for p in self.plugins:
            try:
                line = p.on_report()
                if line:
                    out.append(line)
            except Exception:
                pass
        return out

    def snapshot(self) -> dict:
        return {
            "enabled": self.enabled,
            "count": len(self.plugins),
            "plugins": [{"name": p.manifest.name, "version": p.manifest.version,
                         "priority": p.manifest.priority} for p in self.plugins],
        }


# ============================================================
#  پلاگین vol-brake (port از plugins/vol-brake/plugin.js)
# ============================================================
import math


class VolBrake(PluginBase):
    """حجم معامله را کاهش می‌دهد وقتی نوسان हाल به Norm خود بیشتر است."""

    manifest = PluginManifest(
        name="vol-brake", version="1.0.0", api_version=1,
        description="Trades smaller when realised volatility is far above its norm.",
        permissions=["risk-overlay", "data", "notify"],
        priority=50,
    )

    def __init__(self) -> None:
        self.state: Dict[str, List[float]] = {}

    def risk_overlay(self, symbol: str, price: float) -> float:
        ring = self.state.get(symbol, [])
        if len(ring) < 40:
            return 1.0

        def stdev(xs: List[float]) -> float:
            if len(xs) < 2:
                return 0.0
            m = sum(xs) / len(xs)
            var = sum((x - m) ** 2 for x in xs) / len(xs)
            return math.sqrt(var)

        recent = stdev(ring[-20:])
        norm = stdev(ring)
        if recent <= 0 or norm <= 0:
            return 1.0
        ratio = recent / norm
        if ratio <= 1.2:
            return 1.0
        return max(self._cfg_risk_min(), 1.0 - (ratio - 1.2) * 0.5)

    def _cfg_risk_min(self) -> float:
        return 0.5

    def on_tick(self, symbol: str, price: float) -> None:
        ring = self.state.setdefault(symbol, [])
        # need last price stored separately
        last = getattr(self, "_last", {}).get(symbol)
        if last is not None and price > 0 and last > 0:
            r = (price - last) / last
            ring.append(r)
            if len(ring) > 200:
                ring.pop(0)
        self._last = getattr(self, "_last", {})
        self._last[symbol] = price

    def on_report(self) -> Optional[str]:
        return f"vol-brake: watching {len(self.state)} symbol(s)"


def _register_dropins(registry: PluginRegistry, register) -> None:
    """پلاگین‌های تازه را از پوشهٔ dropins خودکار پیدا و ثبت می‌کند.

    نصب پلاگین = گذاشتن یک فایل .py در blackbird/live/plugins/dropins/
    که زیرکلاس PluginBase با manifest داشته باشد و سازندهٔ بدون آرگومان.
    خطای یک پلاگین هرگز کل سیستم را نمی‌خواباند.
    """
    folder = Path(__file__).resolve().parent / "dropins"
    if not folder.is_dir():
        return
    for f in sorted(folder.glob("*.py")):
        if f.name == "__init__.py" or f.stem.startswith("_"):
            continue
        try:
            mod = importlib.import_module(f".dropins.{f.stem}", __package__)
        except Exception:
            continue
        for _name, obj in inspect.getmembers(mod, inspect.isclass):
            if obj is PluginBase or not issubclass(obj, PluginBase):
                continue
            if getattr(obj, "__module__", None) != mod.__name__:
                continue
            try:
                register(obj())
            except Exception:
                continue


def register_defaults(registry: PluginRegistry) -> None:
    """پلاگین‌های پیش‌فرض: vol-brake؛ اگر نماد فارکس باشد forex-feed؛
    به‌علاوهٔ هر پلاگین تازه در پوشهٔ dropins."""
    seen = {getattr(p.manifest, "name", "") for p in registry.plugins}

    def _reg(plugin) -> None:
        name = getattr(plugin.manifest, "name", "")
        if name and name not in seen:
            registry.register(plugin)
            seen.add(name)

    _reg(VolBrake())
    cfg = getattr(registry, "cfg", None)
    try:
        from ..instruments import is_forex_symbol, normalize_instruments
        pool = normalize_instruments(getattr(cfg, "symbols", None),
                                     getattr(cfg, "symbol", "BTCUSDT"))
    except Exception:
        pool = []
    if any(is_forex_symbol(s) for s in pool):
        try:
            from .forex_feed import ForexFeedPlugin
            _reg(ForexFeedPlugin())
        except Exception:
            pass
    _register_dropins(registry, _reg)
