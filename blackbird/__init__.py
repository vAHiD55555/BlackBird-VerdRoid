"""BlackBird — خودگردان دیجیتال مقاوم.

۵ لایه:
  core       — هسته و بقا (بدون AI)
  cognitive  — ادراک و هوش (Scouts / JEV / AngryBird)
  governance — حاکمیت (Council / Commander / Crisis)
  immune     — ایمنی و راستی‌آزمایی (Dolphin / Witness / Auditors)
  evolution  — تکامل و حافظه (Learner / Journal)
"""

__all__ = ["models", "core", "cognitive", "governance", "immune", "evolution"]
__version__ = "0.1.0"

# Install the performance page/API extension when blackbird.server defines its
# Handler class.  This keeps server.py's existing structure untouched while
# making /performance, /api/performance and /api/performance/trades available
# to every launcher (run_dashboard.py, api/index.py, tests).
def _install_bb_perf_hook() -> None:
    try:
        import http.server
        base = http.server.BaseHTTPRequestHandler
        if getattr(base, "_bb_perf_hook_installed", False):
            return

        def _init_subclass(cls, **kwargs):
            try:
                if getattr(cls, "__module__", "") == "blackbird.server" and cls.__name__ == "Handler":
                    import sys
                    module = sys.modules.get("blackbird.server")
                    if module is not None:
                        from .live.performance_server import install
                        install(module, cls)
            except Exception:
                pass
            return super(base, cls).__init_subclass__(**kwargs)

        base.__init_subclass__ = classmethod(_init_subclass)
        base._bb_perf_hook_installed = True
    except Exception:
        pass


_install_bb_perf_hook()
