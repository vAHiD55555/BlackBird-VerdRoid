"""Wire the performance page and APIs into ``blackbird.server.Handler``.

``blackbird/server.py`` already uses bottom-of-module extension hooks.  To add
routes without rewriting that large module, ``blackbird/__init__.py`` installs
a narrow ``BaseHTTPRequestHandler.__init_subclass__`` hook.  When the server
defines its ``Handler`` class, this module wraps ``Handler._get`` and the
page renderer.  All existing behavior falls through to the original methods.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlparse

_INSTALLED = False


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
    elif path_name == "index.html":
        marker = '<a class="rail-link" href="#risk"'
        link = (
            '<a class="rail-link" href="/performance">\n'
            '        <svg aria-hidden="true"><use href="#i-chart"/></svg> کارنامه و عملکرد\n'
            '      </a>\n      '
        )
        if marker in text and "href=\"/performance\"" not in text:
            text = text.replace(marker, link + marker, 1)
    return text.encode("utf-8")


def install(server_module, handler_cls) -> None:
    global _INSTALLED
    if getattr(handler_cls, "_bb_perf_routes", False):
        return
    handler_cls._bb_perf_routes = True
    _INSTALLED = True

    try:
        server_module.PAGES.setdefault("performance", server_module.DASH / "performance.html")
    except Exception:
        pass

    original_get = handler_cls._get

    def _get(self) -> None:
        parsed = urlparse(getattr(self, "path", "") or "")
        path = parsed.path
        if path in ("/performance", "/performance/") or path in (
            "/api/performance", "/api/performance/trades", "/api/model/onduty"
        ):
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
            if not session:
                self._json({"ok": False, "error": "احراز هویت سازمانی لازم است"}, 401)
                return
            from . import performance
            if path == "/api/performance":
                self._json(performance.build_performance(server_module.CFG))
                return
            if path == "/api/model/onduty":
                self._json(performance.model_on_duty_payload(server_module.CFG))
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
