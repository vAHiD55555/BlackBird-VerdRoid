"""Wire the performance page and APIs into ``blackbird.server.Handler``.

``blackbird/server.py`` already uses bottom-of-module extension hooks.  To add
routes without rewriting that large module, ``blackbird/__init__.py`` installs
a narrow ``BaseHTTPRequestHandler.__init_subclass__`` hook.  When the server
defines its ``Handler`` class, this module wraps ``Handler._get`` and the
page renderer.  All existing behavior falls through to the original methods.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

_INSTALLED = False

_CROSS_NAV = (
    '<nav class="bb-crossnav" aria-label="پنل‌های بلک‌برد">'
    '<span class="bb-crossnav-title">پنل‌ها</span>'
    '<a href="/dashboard"{dash}>داشبورد</a>'
    '<a href="/openmind"{openmind}>ذهن باز</a>'
    '<a href="/mobile"{mobile}>موبایل</a>'
    '<a href="/performance"{performance}>عملکرد</a>'
    '<a href="/accounting"{accounting}>حسابداری</a>'
    '</nav>'
)


def _cross_nav(path_name: str) -> str:
    current = {
        "index.html": "dash",
        "openmind.html": "openmind",
        "mobile.html": "mobile",
        "performance.html": "performance",
        "accounting.html": "accounting",
    }.get(path_name, "")
    out = _CROSS_NAV
    for key in ("dash", "openmind", "mobile", "performance", "accounting"):
        out = out.replace("{" + key + "}",
                          ' class="is-current" aria-current="page"' if key == current else "")
    return out


def _num(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out and abs(out) != float("inf") else None


def _pick(*values):
    for value in values:
        out = _num(value)
        if out is not None:
            return out
    return None


def normalize_overview(data: dict, server_module) -> dict:
    """Add the risk usage/limits aliases the dashboard UI reads.

    Engine-mode overview used ``current``/aliases such as ``max_trades_day``
    and ``risk_per_trade_pct``; the desktop page reads ``usage`` and the
    canonical limit names, so fields silently showed 0.  Keep all original
    keys and fill the canonical aliases from real state/config values.
    """
    if not isinstance(data, dict):
        return data
    account = data.get("account") if isinstance(data.get("account"), dict) else {}
    risk = data.get("risk") if isinstance(data.get("risk"), dict) else {}
    lim = dict(risk.get("limits") or {})
    use = dict(risk.get("usage") or {})
    cur = dict(risk.get("current") or {})
    state = getattr(server_module, "STATE", {}) or {}
    bird = state.get("bird") if isinstance(state, dict) else None
    rl = getattr(bird, "risk_limits", None)
    ba = getattr(bird, "account", None)
    eng = getattr(bird, "engine", None)
    eng_lim = getattr(eng, "limits", None)
    cfg = getattr(server_module, "CFG", None)
    def attr(obj, name):
        return getattr(obj, name, None) if obj is not None else None
    live_file = {}
    try:
        if cfg is not None and getattr(cfg, "var_dir", None):
            from pathlib import Path
            lp = Path(cfg.var_dir) / "live_state.json"
            if lp.exists():
                import json
                loaded = json.loads(lp.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    live_file = loaded
    except Exception:
        live_file = {}

    risk_per_trade = _pick(lim.get("risk_per_trade"), lim.get("risk_per_trade_pct"),
                           attr(eng_lim, "max_risk_per_trade"), attr(cfg, "risk_per_trade"))
    max_trades = _pick(lim.get("max_trades_per_day"), lim.get("max_trades_day"),
                       attr(rl, "max_trades_per_day"), attr(cfg, "max_trades_day"))
    drawdown_limit = _pick(lim.get("drawdown_pct"), lim.get("total_loss_pct"),
                           attr(rl, "kill_switch_drawdown_pct"), attr(cfg, "total_loss_limit"))
    daily_limit = _pick(lim.get("daily_loss_pct"), lim.get("max_daily_loss_pct"),
                        attr(rl, "max_daily_loss_pct"), attr(cfg, "daily_loss_limit"))
    limits = {
        "daily_loss_pct": daily_limit,
        "drawdown_pct": drawdown_limit,
        "risk_per_trade": risk_per_trade,
        "risk_per_trade_pct": risk_per_trade,
        "max_position_fraction": _pick(lim.get("max_position_fraction"),
                                       attr(eng_lim, "max_position_fraction"),
                                       attr(cfg, "max_position_fraction")),
        "max_trades_per_day": max_trades,
        "max_trades_day": max_trades,
        "max_consecutive_losses": _pick(lim.get("max_consecutive_losses"),
                                        attr(rl, "max_consecutive_losses")),
        "cooldown_sec": _pick(lim.get("cooldown_sec"), attr(cfg, "cooldown_sec"),
                              (attr(rl, "cooldown_after_loss_ms") / 1000.0)
                              if attr(rl, "cooldown_after_loss_ms") is not None else None),
        "min_notional_usd": _pick(lim.get("min_notional_usd"), attr(rl, "min_notional_usd")),
        "max_symbol_exposure_pct": _pick(lim.get("max_symbol_exposure_pct"),
                                         attr(rl, "max_symbol_exposure_pct")),
        "max_net_exposure_pct": _pick(lim.get("max_net_exposure_pct"),
                                      attr(rl, "max_net_exposure_pct")),
        "max_open_positions": _pick(lim.get("max_open_positions"),
                                    attr(rl, "max_open_positions")),
    }
    # Keep any additional engine/future limit keys.
    for key, value in lim.items():
        if key not in limits:
            limits[key] = value
    eq = _num(account.get("equity"))
    start = _num(account.get("start_of_day"))
    peak = _num(account.get("peak"))
    daily = _pick(use.get("daily_loss_pct"), cur.get("daily_loss_pct"))
    if daily is None and eq is not None and start is not None and start > 0:
        daily = max(0.0, (start - eq) / start)
    drawdown = _pick(use.get("drawdown_pct"), cur.get("drawdown_pct"))
    if drawdown is None and eq is not None and peak is not None and peak > 0:
        drawdown = max(0.0, (peak - eq) / peak)
    cooldown_remaining = _pick(use.get("cooldown_remaining_sec"))
    if cooldown_remaining is None:
        cooldown_until = _num(attr(ba, "cooldown_until"))
        if cooldown_until is not None:
            import time
            cooldown_remaining = max(0.0, cooldown_until - time.time())
        elif use.get("cooldown_ok") is True or cur.get("cooldown_ok") is True:
            cooldown_remaining = 0.0
    usage = {
        "daily_loss_pct": daily,
        "drawdown_pct": drawdown,
        "headroom_daily_pct": _pick(use.get("headroom_daily_pct"),
            max(0.0, limits["daily_loss_pct"] - daily)
            if limits["daily_loss_pct"] is not None and daily is not None else None),
        "headroom_drawdown_pct": _pick(use.get("headroom_drawdown_pct"),
            max(0.0, limits["drawdown_pct"] - drawdown)
            if limits["drawdown_pct"] is not None and drawdown is not None else None),
        "trades_today": _pick(use.get("trades_today"), cur.get("trades_today"),
                              live_file.get("trades_today"), attr(ba, "trades_today")),
        "consecutive_losses": _pick(use.get("consecutive_losses"),
                                    cur.get("consecutive_losses"), attr(ba, "consecutive_losses")),
        "cooldown_remaining_sec": cooldown_remaining,
        "cooldown_ok": use.get("cooldown_ok", cur.get("cooldown_ok")),
    }
    for key, value in use.items():
        if key not in usage:
            usage[key] = value
    risk["limits"] = limits
    risk["usage"] = usage
    data["risk"] = risk
    # Expose AI workers in /api/overview too (Gemini watchman, advisor, free-rein).
    try:
        from . import ai_activity
        cfg = getattr(server_module, "CFG", None)
        activity = ai_activity.ai_activity_payload(cfg)
        data["gemini_onduty"] = activity["gemini_onduty"]
        data["model_advisor"] = activity["model_advisor"]
        data["model_free"] = activity["model_free"]
        data["lanes"] = ai_activity.lanes(
            cfg, gemini=activity["gemini_onduty"],
            advisor=activity["model_advisor"], free=activity["model_free"],
        )
        try:
            from .performance import model_on_duty_payload
            data["onduty"] = model_on_duty_payload(cfg)
        except Exception:  # noqa: BLE001
            pass
        try:
            from . import buffy_trader
            data["buffy_trader"] = buffy_trader.status_payload(cfg)
            if isinstance(data.get("onduty"), dict):
                data["onduty"]["buffy_trader"] = data["buffy_trader"]
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001 - overview keeps working without extras
        pass
    return data


def _inject_links(raw: bytes, path_name: str, version: str = "") -> bytes:
    """Add /performance links and the model-on-duty card to existing HTML."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw
    suffix = f"?v={version}" if version else ""
    if path_name == "mobile.html":
        text = text.replace(
            ".nav{flex:0 0 auto;display:grid;grid-template-columns:repeat(4,1fr);",
            ".nav{flex:0 0 auto;display:grid;grid-template-columns:repeat(5,1fr);",
            1,
        )
        marker = "</svg>راهنما</button></nav>"
        if marker in text and "/performance" not in text:
            text = text.replace(
                marker,
                "</svg>راهنما</button>"
                "<button type=\"button\" onclick=\"location.assign('/performance')\" "
                "aria-label=\"عملکرد\"><svg viewBox=\"0 0 24 24\">"
                "<path d=\"M4 20V10m6 10V4m6 16v-7m6 7H2\"/></svg>عملکرد</button></nav>",
                1,
            )
        if "/static/onduty.css" not in text and "</head>" in text:
            text = text.replace(
                "</head>",
                f'<link rel="stylesheet" href="/static/onduty.css{suffix}">\n</head>',
                1,
            )
        hero_marker = '<div class="glass hero"><div class="hero-grid">'
        if "ondutySection" not in text and hero_marker in text:
            duty_html = (
                '<section class="glass onduty-card" id="ondutySection" aria-labelledby="ondutyTitle">\n'
                '<div class="onduty-head"><h2 id="ondutyTitle" class="onduty-title">مدل کشیک</h2>'
                '<span class="onduty-badge" id="ondutyBadge">نامشخص</span></div>\n'
                '<div class="onduty-body" id="ondutyBody"><p class="onduty-note">'
                'در حال خواندن وضعیت کشیک مدل…</p></div>\n'
                '</section>\n'
            )
            text = text.replace(hero_marker, duty_html + hero_marker, 1)
        if "/static/model_onduty.js" not in text and "</body>" in text:
            text = text.replace(
                "</body>",
                f'<script src="/static/model_onduty.js{suffix}" defer></script>\n</body>',
                1,
            )
        if "/static/model_advisor.js" not in text and "</body>" in text:
            text = text.replace(
                "</body>",
                f'<script src="/static/model_advisor.js{suffix}" defer></script>\n</body>',
                1,
            )
        if "/static/analyst.css" not in text and "</head>" in text:
            text = text.replace(
                "</head>",
                f'<link rel="stylesheet" href="/static/analyst.css{suffix}">\n</head>',
                1,
            )
        if "/static/analyst.js" not in text and "</body>" in text:
            text = text.replace(
                "</body>",
                f'<script src="/static/analyst.js{suffix}" defer></script>\n</body>',
                1,
            )
    elif path_name == "index.html":
        marker = '<a class="rail-link" href="#risk"'
        link = (
            '<a class="rail-link" href="/performance">\n'
            '        <svg aria-hidden="true"><use href="#i-chart"/></svg> کارنامه و عملکرد\n'
            '      </a>\n      '
        )
        if marker in text and "href=\"/performance\"" not in text:
            text = text.replace(marker, link + marker, 1)
        if "/static/dashboard_live.js" not in text and "</body>" in text:
            text = text.replace(
                "</body>",
                f'<script src="/static/dashboard_live.js{suffix}" defer></script>\n</body>',
                1,
            )
        if "/static/analyst.css" not in text and "</head>" in text:
            text = text.replace(
                "</head>",
                f'<link rel="stylesheet" href="/static/analyst.css{suffix}">\n</head>',
                1,
            )
        if "/static/analyst.js" not in text and "</body>" in text:
            text = text.replace(
                "</body>",
                f'<script src="/static/analyst.js{suffix}" defer></script>\n</body>',
                1,
            )
        if "analystSection" not in text:
            marker = '<section class="section" id="overview"'
            panel = (
                '<section class="glass analyst-card" id="analystSection" hidden '
                'aria-labelledby="analystTitle">\n'
                '<div class="analyst-head"><h2 class="analyst-title" id="analystTitle">تحلیل</h2>'
                '<span class="analyst-badge" id="analystBadge">نامشخص</span></div>\n'
                '<div class="analyst-body" id="analystBody"></div>\n'
                '</section>\n'
            )
            if marker in text:
                text = text.replace(marker, panel + marker, 1)
    # Shared cross-panel shortcuts on every non-mobile page (mobile has its own
    # in-page copy of the same nav).  Only links + a stylesheet are injected so
    # the pages keep their strict CSP.
    if path_name.endswith(".html") and path_name != "mobile.html":
        nav = _cross_nav(path_name)
        if "bb-crossnav" not in text and re.search(r"<body[^>]*>", text, re.I):
            text = re.sub(r"(<body[^>]*>)", lambda m: m.group(1) + "\n" + nav,
                          text, count=1, flags=re.I)
        if "/static/crossnav.css" not in text and "</head>" in text:
            text = text.replace(
                "</head>",
                f'<link rel="stylesheet" href="/static/crossnav.css{suffix}">\n</head>',
                1,
            )
    # Shared fixed semantic colour/glyph assets on every HTML page (CSP-safe:
    # external files only, no inline style/script).
    if path_name.endswith(".html"):
        if "/static/semantic.css" not in text and "</head>" in text:
            text = text.replace(
                "</head>",
                f'<link rel="stylesheet" href="/static/semantic.css{suffix}">\n</head>',
                1,
            )
        if "/static/semantic.js" not in text and "</body>" in text:
            text = text.replace(
                "</body>",
                f'<script src="/static/semantic.js{suffix}" defer></script>\n</body>',
                1,
            )
    return text.encode("utf-8")


def _tree_for_lines(lines) -> dict:
    tree = {"total": 0, "sources": {}, "kinds": {}}
    for rec in lines:
        if not isinstance(rec, dict):
            continue
        tree["total"] += 1
        src = str(rec.get("source") or "core")
        kind = str(rec.get("kind") or "event")
        tree["sources"].setdefault(src, {})
        tree["sources"][src][kind] = tree["sources"][src].get(kind, 0) + 1
        tree["kinds"][kind] = tree["kinds"].get(kind, 0) + 1
    return tree


def _overall_for_lines(lines) -> dict:
    """Overall semantic entry (fixed map only) from the local stream lines."""
    from . import semantic
    errors = 0
    closed = 0
    pnl = 0.0
    has_pnl = False
    vetoes = 0
    halted = False
    for rec in lines:
        if not isinstance(rec, dict):
            continue
        kind = rec.get("kind")
        data = rec.get("data") if isinstance(rec.get("data"), dict) else {}
        if kind in semantic.ERROR_KINDS or rec.get("level") == "error":
            errors += 1
        elif kind == "trade_closed":
            closed += 1
            try:
                pnl += float(data.get("pnl") or 0.0)
                has_pnl = True
            except (TypeError, ValueError):
                pass
        elif kind in semantic.VETO_KINDS:
            vetoes += 1
        elif kind == "risk" and data.get("halted") is True:
            halted = True
    key = semantic.overall_meaning(errors=errors, halted=halted,
                                   realized_pnl=pnl if has_pnl else None,
                                   closed_trades=closed, vetoes=vetoes,
                                   lines=len(lines))
    return semantic.require(key)


def install(server_module, handler_cls) -> None:
    global _INSTALLED
    if getattr(handler_cls, "_bb_perf_routes", False):
        return
    handler_cls._bb_perf_routes = True
    _INSTALLED = True

    try:
        server_module.PAGES.setdefault("performance", server_module.DASH / "performance.html")
        server_module.PAGES.setdefault("accounting", server_module.DASH / "accounting.html")
        server_module.PAGES.setdefault("logs", server_module.DASH / "logs.html")
    except Exception:
        pass

    original_get = handler_cls._get

    def _get(self) -> None:
        parsed = urlparse(getattr(self, "path", "") or "")
        path = parsed.path
        from . import log_stream
        mode = log_stream.dashboard_mode()
        # When the dashboard moved to server 2 (or log-only is forced), the old
        # dashboard routes on BotKeep become the light "log only" page.
        if mode == "log_only" and path in (
            "/dashboard", "/dashboard/", "/mobile", "/mobile/",
            "/performance", "/performance/", "/accounting", "/accounting/",
        ):
            self._redirect("/logs")
            return
        if path in ("/logs", "/logs/", "/api/log/recent", "/api/log/tree"):
            token = self._access_login(self._cookie_token())
            decision = server_module.ACCESS.decide(
                self._remote_addr(), self.headers, path, token=token
            )
            if not decision.allowed:
                if path.startswith("/api/"):
                    self._json({"ok": False, "error": decision.reason}, decision.status_code)
                else:
                    self._redirect("/")
                return
            session = server_module.ACCESS.get_session(token)
            if path in ("/logs", "/logs/"):
                if not session:
                    self._redirect("/")
                    return
                self._html(server_module.PAGES["logs"])
                return
            if not session:
                self._json({"ok": False, "error": "احراز هویت سازمانی لازم است"}, 401)
                return
            qlog = parse_qs(parsed.query)
            try:
                log_limit = int(qlog.get("limit", ["200"])[0])
            except (TypeError, ValueError):
                log_limit = 200
            lines = log_stream.read_recent(limit=log_limit)
            if path == "/api/log/tree":
                self._json({"ok": True, "tree": _tree_for_lines(lines)})
                return
            self._json({
                "ok": True,
                "mode": mode,
                "second_server_configured": bool(log_stream.remote_url()),
                "lines": lines,
                "overall": _overall_for_lines(lines),
                "tree": _tree_for_lines(lines),
            })
            return
        if path in ("/performance", "/performance/") or path in (
            "/api/performance", "/api/performance/trades", "/api/model/onduty",
            "/api/model/advisor", "/api/model/buffy", "/api/buffy",
            "/api/buffy_trader", "/api/buffy-trader", "/api/analyst"
        ) or path in ("/accounting", "/accounting/") or path in (
            "/api/accounting", "/api/accounting/reconcile"
        ) or path in ("/api/overview", "/api/snapshot"):
            token = self._access_login(self._cookie_token())
            decision = server_module.ACCESS.decide(
                self._remote_addr(), self.headers, path, token=token
            )
            if not decision.allowed:
                if path.startswith("/api/"):
                    self._json({"ok": False, "error": decision.reason}, decision.status_code)
                else:
                    self._redirect("/")
                return
            session = server_module.ACCESS.get_session(token)
            if path in ("/performance", "/performance/"):
                if not session:
                    self._redirect("/")
                    return
                self._html(server_module.PAGES["performance"])
                return
            if path in ("/accounting", "/accounting/"):
                if not session:
                    self._redirect("/")
                    return
                self._html(server_module.PAGES["accounting"])
                return
            if not session:
                self._json({"ok": False, "error": "احراز هویت سازمانی لازم است"}, 401)
                return
            if path in ("/api/overview", "/api/snapshot"):
                try:
                    data = server_module.build_overview(session)
                    data = normalize_overview(data, server_module)
                except Exception as exc:
                    self._json({"ok": False, "error": type(exc).__name__}, 500)
                    return
                self._json(data)
                return
            if path in ("/api/accounting", "/api/accounting/reconcile"):
                from . import accounting
                account = None
                try:
                    overview = server_module.build_overview() or {}
                    account = overview.get("account") if isinstance(overview, dict) else None
                except Exception:
                    account = None
                if path == "/api/accounting/reconcile":
                    self._json(accounting.build_reconcile(server_module.CFG, account=account))
                else:
                    self._json(accounting.build_accounting(server_module.CFG, account=account))
                return
            from . import performance
            if path == "/api/performance":
                self._json(performance.build_performance(server_module.CFG))
                return
            if path == "/api/model/onduty":
                self._json(performance.model_on_duty_payload(server_module.CFG))
                return
            if path == "/api/model/advisor":
                from . import event_advisor
                self._json(event_advisor.advisor_payload(server_module.CFG))
                return
            if path in ("/api/model/buffy", "/api/buffy", "/api/buffy_trader",
                        "/api/buffy-trader"):
                from . import buffy_trader
                self._json(buffy_trader.status_payload(server_module.CFG))
                return
            if path == "/api/analyst":
                from . import analyst_client
                self._json(analyst_client.fetch_dashboard())
                return
            q = parse_qs(parsed.query)
            try:
                limit = int(q.get("limit", ["200"])[0])
            except (TypeError, ValueError):
                limit = 200
            symbol = (q.get("symbol", [""])[0] or "").strip() or None
            side = (q.get("side", [""])[0] or "").strip() or None
            self._json(performance.trades_payload(
                server_module.CFG, limit=limit, symbol=symbol, side=side
            ))
            return
        return original_get(self)

    handler_cls._get = _get

    original_render = getattr(server_module, "render_page", None)
    if callable(original_render) and not getattr(server_module, "_bb_perf_render", False):
        def render_page(path):
            raw = original_render(path)
            try:
                version = str(getattr(server_module, "ASSET_VERSION", "") or "")
                return _inject_links(raw, getattr(path, "name", ""), version)
            except Exception:
                return raw

        server_module.render_page = render_page
        server_module._bb_perf_render = True
