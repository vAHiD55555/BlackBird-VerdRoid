"""BlackBird Sentinel — نگهبان قانون‌نامهٔ بلک‌برد.

یک سرویس کوچک، فقط با کتابخانهٔ استاندارد پایتون، برای میزبانی رایگان (۳۰۸MB RAM).
کارش: گرفتن وضعیت از موتور بلک‌برد، سنجش هر بند قانون‌نامه روی آن وضعیت،
ثبت نتیجه، و خبر دادن به تلگرام وقتی بندی شکسته می‌شود.

مسیرها:
  GET  /health        → زنده‌ام؟ (برای مانیتورهای بیرونی)
  GET  /state         → آخرین وضعیت + حکم هر بند
  GET  /constitution  → قانون‌نامهٔ بارگذاری‌شده
  POST /ingest        → موتور/داشبورد وضعیت تازه می‌فرستد
  GET  /              → صفحهٔ وضعیت ساده (فارسی)

هیچ کلید یا توکنی در لاگ نوشته نمی‌شود.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import angrybird_gate as gate_mod

VERSION = "1.0.4"
HERE = Path(__file__).resolve().parent


def _read_env_file() -> dict:
    out = {}
    try:
        raw = (HERE / "angrybird.env").read_text(encoding="utf-8")
    except OSError:
        return out
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


_FILE_ENV = _read_env_file()


def cfg(key: str, default: str = "") -> str:
    return os.environ.get(key) or _FILE_ENV.get(key, default)


# ---------- تنظیمات ----------
BLACKBIRD_URL = cfg("BLACKBIRD_URL", "").rstrip("/")
POLL_SECONDS = int(cfg("POLL_SECONDS", "60"))
ALERT_COOLDOWN = int(cfg("ALERT_COOLDOWN_SECONDS", "1800"))
TELEGRAM_TOKEN = cfg("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT = cfg("TELEGRAM_CHAT_ID", "")
DOORBELL = cfg("INGEST_SECRET", "")
PROXY_TO = cfg("PROXY_TO", "").rstrip("/")
MANUAL_TTL = int(cfg("MANUAL_TTL_SECONDS", "900"))  # دادهٔ دستی بعد از این مدت کنار می‌رود   # مثلاً http://127.0.0.1:20091
OPEN_PATHS = ("/health", "/healthz", "/readyz", "/api/public/status", "/gate", "/login", "/logout", "/favicon.ico")
HOP_HEADERS = {"host", "content-length", "transfer-encoding", "connection", "accept-encoding"}

# اگر آدرس موتور داده نشده باشد، همان داشبورد پشت دروازه را پایش می‌کند
BLACKBIRD_URL = BLACKBIRD_URL or PROXY_TO  # اگر خالی باشد، /ingest باز است
LOG_DIR = Path(os.environ.get("DATA_DIR", str(HERE / "var")))
CONSTITUTION_PATH = Path(os.environ.get("CONSTITUTION_PATH", str(HERE / "angrybird_constitution.json")))

SEVERITY_ORDER = {"ok": 0, "warn": 1, "violation": 2, "critical": 3}


# ---------- قانون‌نامه ----------
def load_constitution(path: Path = CONSTITUTION_PATH) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    articles = data.get("articles") or []
    if len(articles) != 9:
        raise ValueError(f"قانون‌نامه باید ۹ بند داشته باشد، {len(articles)} پیدا شد")
    ids = [a["id"] for a in articles]
    if len(set(ids)) != 9:
        raise ValueError("شناسهٔ بندها تکراری است")
    for a in articles:
        for name, spec in (a.get("params") or {}).items():
            if spec.get("type") == "number" and not (spec["min"] <= spec["default"] <= spec["max"]):
                raise ValueError(f"{a['id']}.{name}: پیش‌فرض بیرون از بازهٔ مجاز")
    return data


def params_of(constitution: dict, article_id: str) -> dict:
    for a in constitution["articles"]:
        if a["id"] == article_id:
            return {k: v["default"] for k, v in (a.get("params") or {}).items()}
    return {}


def _f(snapshot: dict, key: str, default=None):
    value = snapshot.get(key, default)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def evaluate(snapshot: dict, constitution: dict) -> list[dict]:
    """هر بند را روی یک وضعیت می‌سنجد. ورودی ناموجود = بند بی‌حکم (warn)."""
    out: list[dict] = []
    p1 = params_of(constitution, "A1")
    p2 = params_of(constitution, "A2")
    p4 = params_of(constitution, "A4")
    p5 = params_of(constitution, "A5")
    p6 = params_of(constitution, "A6")
    p8 = params_of(constitution, "A8")

    def add(aid, ok, detail, severity=None):
        sev = severity or ("ok" if ok else "violation")
        out.append({"id": aid, "ok": bool(ok), "severity": sev, "detail": detail})

    # A1 برتری هزینه
    edge, cost = _f(snapshot, "edge_bp"), _f(snapshot, "cost_bp")
    if edge is None or cost is None:
        add("A1", True, "لبه/هزینه گزارش نشده", "warn")
    else:
        need = p1["min_edge_mult"] * cost
        add("A1", edge >= need, f"لبه {edge:.1f}bps در برابر نیاز {need:.1f}bps")

    # A2 کف نوسان
    atr = _f(snapshot, "atr_bp")
    if atr is None or cost is None:
        add("A2", True, "ATR گزارش نشده", "warn")
    else:
        need = p2["min_atr_mult"] * cost
        add("A2", atr >= need, f"ATR {atr:.1f}bps در برابر نیاز {need:.1f}bps")

    # A3 هم‌سویی جهت
    trend = snapshot.get("trend_agrees")
    entry = bool(snapshot.get("entry_in_last_cycle"))
    if trend is None:
        add("A3", True, "وضعیت روند گزارش نشده", "warn")
    else:
        add("A3", (not entry) or bool(trend),
            "ورود هم‌سو با روند" if trend else "ورود خلاف روند")

    # A4 خروج تعریف‌شده
    stop, target, rr = snapshot.get("stop_price"), snapshot.get("target_price"), _f(snapshot, "rr")
    has_pos = bool(snapshot.get("has_position"))
    if not has_pos:
        add("A4", True, "پوزیشن باز نیست")
    elif stop is None or target is None:
        add("A4", False, "پوزیشن باز بدون حد ضرر یا هدف")
    else:
        ok = rr is None or rr >= p4["min_rr"]
        add("A4", ok, f"R:R = {rr if rr is not None else 'نامعلوم'}")

    # A5 سقف آهنگ
    trades, cap = _f(snapshot, "trades_today"), _f(snapshot, "max_trades_day")
    cap = cap if cap is not None else p5["max_trades_day"]
    cooldown_ok = snapshot.get("cooldown_ok", True)
    if trades is None:
        add("A5", True, "تعداد معامله گزارش نشده", "warn")
    else:
        # کول‌داون فقط برای ورود تازه معنا دارد؛ پوزیشن بازِ در حال مدیریت نقض نیست.
        cd_breach = (not bool(cooldown_ok)) and entry
        add("A5", trades <= cap and not cd_breach,
            f"{int(trades)} معامله از سقف {int(cap)}" + (" · ورود در کول‌داون!" if cd_breach else ""))

    # A6 سقف زیان
    dd, dd_cap = _f(snapshot, "drawdown_pct"), _f(snapshot, "max_drawdown_pct")
    dd_cap = dd_cap if dd_cap is not None else p6["max_drawdown_pct"]
    if dd is None:
        add("A6", True, "دراوداون گزارش نشده", "warn")
    else:
        over = dd > dd_cap
        add("A6", not over, f"دراوداون {dd:.1f}٪ از سقف {dd_cap:.1f}٪", "critical" if over else None)

    # A7 کلید توقف
    kill = bool(snapshot.get("kill_switch"))
    if kill and entry:
        add("A7", False, "کلید توقف فعال بود ولی ورود انجام شد", "critical")
    else:
        add("A7", True, "کلید توقف فعال" if kill else "کلید توقف غیرفعال")

    # A8 تازگی قلب
    age, stale = _f(snapshot, "age_seconds"), _f(snapshot, "stale_seconds")
    stale = stale if stale is not None else p8["stale_seconds"]
    if age is None:
        add("A8", True, "سن قلب نامعلوم", "warn")
    else:
        add("A8", age <= stale, f"قلب {age:.0f} ثانیه پیش، سقف {stale:.0f} ثانیه", "warn" if age > stale else None)

    # A9 معاملهٔ نکردن هم برد است — همیشه سبز، فقط برای یادآوری
    add("A9", True, f"{int(trades or 0)} معامله — نکردن هم مجاز است", "ok")

    return out


def worst_severity(verdicts: list[dict]) -> str:
    worst = "ok"
    for v in verdicts:
        if SEVERITY_ORDER[v["severity"]] > SEVERITY_ORDER[worst]:
            worst = v["severity"]
    return worst


def drift_check(snapshot: dict, constitution: dict) -> list[str]:
    """اگر عددی بیرون از بازهٔ اعلام‌شده در قانون‌نامه بیاید، یعنی کد از قانون جدا شده."""
    notes = []
    for a in constitution["articles"]:
        for name, spec in (a.get("params") or {}).items():
            if "min" not in spec or "max" not in spec:
                continue
            value = _f(snapshot, name)
            if value is None:
                continue
            if not (spec["min"] <= value <= spec["max"]):
                notes.append(f"انحراف: {a['id']}.{name} = {value} بیرون از بازهٔ {spec['min']}..{spec['max']}")
    return notes


# ---------- وضعیت ----------
class Store:
    def __init__(self, data_dir: Path, constitution: dict):
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.constitution = constitution
        self.started = time.time()
        self.snapshot: dict = {}
        self.verdicts: list[dict] = []
        self.updated_at: float | None = None
        self.drift: list[str] = []
        self.last_heartbeat: dict | None = None
        self._alerted: dict[str, float] = {}
        self.manual: dict[str, tuple] = {}   # کلید → (مقدار، زمان)؛ فقط برای داده‌ای که از بیرون می‌آید
        self.log_path = self.data_dir / "compliance.jsonl"

    def ingest(self, snapshot: dict) -> dict:
        verdicts = evaluate(snapshot, self.constitution)
        drift = drift_check(snapshot, self.constitution)
        now = time.time()
        with self.lock:
            self.snapshot = snapshot
            self.verdicts = verdicts
            self.drift = drift
            self.updated_at = now
            entry = {"ts": now, "worst": worst_severity(verdicts), "verdicts": verdicts, "drift": drift}
            try:
                with self.log_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except OSError:
                pass
        self._alert(verdicts, drift)
        return entry

    def ingest_manual(self, snapshot: dict) -> dict:
        now = time.time()
        with self.lock:
            for k, v in snapshot.items():
                self.manual[k] = (v, now)
        return self.ingest(snapshot)

    def drop_expired_manual(self) -> None:
        now = time.time()
        with self.lock:
            for k, (_, ts) in list(self.manual.items()):
                if now - ts > MANUAL_TTL:
                    self.manual.pop(k, None)

    def state(self) -> dict:
        with self.lock:
            age = None if self.updated_at is None else time.time() - self.updated_at
            return {
                "service": "blackbird-sentinel",
                "version": VERSION,
                "constitution": self.constitution.get("version"),
                "uptime_seconds": int(time.time() - self.started),
                "last_snapshot_age_seconds": None if age is None else round(age, 1),
                "worst": worst_severity(self.verdicts) if self.verdicts else "unknown",
                "verdicts": self.verdicts,
                "drift": self.drift,
                "heartbeat": self.last_heartbeat,
                "snapshot": self.snapshot,
            }

    def _alert(self, verdicts: list[dict], drift: list[str]) -> None:
        if not (TELEGRAM_TOKEN and TELEGRAM_CHAT):
            return
        now = time.time()
        for v in verdicts:
            if v["severity"] not in ("violation", "critical"):
                continue
            last = self._alerted.get(v["id"], 0.0)
            if now - last < ALERT_COOLDOWN:
                continue
            self._alerted[v["id"]] = now
            text = f"⚑ BlackBird {v['id']} — {v['detail']}"
            self._telegram(text)
        if drift:
            text = "⚑ BlackBird drift — " + "؛ ".join(drift[:3])
            last = self._alerted.get("drift", 0.0)
            if now - last >= ALERT_COOLDOWN:
                self._alerted["drift"] = now
                self._telegram(text)

    @staticmethod
    def _telegram(text: str) -> None:
        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
        body = json.dumps({"chat_id": TELEGRAM_CHAT, "text": text}).encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        ok = True
        try:
            urllib.request.urlopen(req, timeout=10).read()
        except (urllib.error.URLError, OSError):
            ok = False  # خبر نرسید، ولی نگهبان نمی‌ایستد
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            with open(LOG_DIR / "telegram.log", "a", encoding="utf-8") as fh:
                stamp = time.strftime("%Y-%m-%d %H:%M:%S")
                fh.write(f"{stamp} {'ok' if ok else 'fail'} {text[:160]}\n")
        except OSError:
            pass


# ---------- پل به موتور بلک‌برد ----------
def fetch_engine_status(base_url: str, timeout: int = 10) -> dict | None:
    if not base_url:
        return None
    try:
        with urllib.request.urlopen(f"{base_url}/api/public/status", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return None
    feed = data.get("feed") or {}
    updated = feed.get("last_update")
    age = None
    if updated:
        try:
            age = max(0.0, time.time() - float(updated))
        except (TypeError, ValueError):
            age = None
    return {
        "source": "poll",
        "engine_ok": bool(data.get("ok")),
        "symbol": feed.get("symbol"),
        "price": feed.get("price"),
        "age_seconds": age,
        "stale": bool(feed.get("stale")),
    }


def poller(store: Store) -> None:
    while True:
        hb = fetch_engine_status(BLACKBIRD_URL)
        with store.lock:
            store.last_heartbeat = dict(hb or {"source": "poll", "engine_ok": False})
        if hb:
            store.drop_expired_manual()
            snapshot = dict(store.snapshot or {})
            for key in list(snapshot):
                if key in ("source", "engine_ok", "symbol", "price", "age_seconds", "stale"):
                    continue
                if key not in store.manual:
                    snapshot.pop(key, None)
            snapshot.update({
                "engine_ok": hb.get("engine_ok"),
                "age_seconds": hb.get("age_seconds"),
                "symbol": hb.get("symbol"),
            })
            store.ingest(snapshot)
        time.sleep(max(15, POLL_SECONDS))


# ---------- HTTP ----------
PAGE = """<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>BlackBird Sentinel</title>
<style>
:root{color-scheme:dark}
body{margin:0;background:#0d1117;color:#e6edf3;font:16px/1.7 system-ui,sans-serif;padding:24px}
h1{font-size:20px;margin:0 0 4px}
.muted{color:#8b949e;font-size:13px}
ul{list-style:none;padding:0}
li{display:flex;gap:10px;align-items:baseline;border-bottom:1px solid #21262d;padding:10px 0}
.b{font-weight:700;min-width:34px}
.ok{color:#3fb950}.warn{color:#d29922}.violation{color:#f85149}.critical{color:#ff7b72}
</style>
<h1>نگهبان بلک‌برد</h1>
<div class="muted" id="meta">…</div>
<ul id="list"></ul>
<script>
fetch('/state').then(r=>r.json()).then(s=>{
  document.getElementById('meta').textContent =
    (s.constitution?'قانون‌نامه '+s.constitution+' · ':'')+'وضعیت: '+s.worst+
    (s.last_snapshot_age_seconds!=null?' · آخرین گزارش '+Math.round(s.last_snapshot_age_seconds)+' ثانیه پیش':'');
  document.getElementById('list').innerHTML = (s.verdicts||[]).map(v=>
    `<li><span class="b ${v.severity}">${v.id}</span><span>${v.detail}</span></li>`).join('')
    + (s.drift||[]).map(d=>`<li><span class="b warn">Δ</span><span>${d}</span></li>`).join('');
});
</script></html>"""


GATE = gate_mod.Gate()

LOGIN_PAGE = """<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>باز شو بافی · AngryBird</title>
<style>
:root{color-scheme:dark}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:radial-gradient(60% 50% at 50% 0%,#16202b,#0d1117 70%);color:#e6edf3;font:16px/1.8 system-ui,sans-serif;padding:24px}
.box{width:min(420px,100%);background:#11161d;border:1px solid #222b36;border-radius:18px;padding:28px}
h1{font-size:19px;margin:0 0 2px}
.sub{color:#8b949e;font-size:13px;margin-bottom:18px}
label{display:block;font-size:13px;color:#8b949e;margin:14px 0 6px}
input{width:100%;box-sizing:border-box;background:#0d1117;border:1px solid #26303b;color:#e6edf3;border-radius:12px;padding:12px 14px;font:inherit}
input:focus{outline:none;border-color:#3fb950}
button{width:100%;margin-top:16px;background:#238636;border:0;color:#fff;border-radius:12px;padding:12px;font:inherit;font-weight:600;cursor:pointer}
button:active{transform:translateY(1px)}
.hint{margin-top:16px;color:#6e7681;font-size:12px;line-height:1.7}
.err{margin-top:12px;color:#f85149;font-size:13px;min-height:1.2em}
</style>
<div class="box">
  <h1>باز شو بافی</h1>
  <div class="sub">دروازهٔ AngryBird — Open, Buffy</div>
  <form method="post" action="/gate">
    <label for="p">کلمهٔ عبور · Passphrase</label>
    <input id="p" name="phrase" autocomplete="off" autocapitalize="off" spellcheck="false" autofocus>
    <div class="err">__ERROR__</div>
    <button type="submit">باز کن · Open</button>
  </form>
  <div class="hint">فارسی یا انگلیسی، هر کدام که یادت است.
  <br>In Persian or in English, whichever you remember.</div>
</div></html>"""


class Handler(BaseHTTPRequestHandler):
    store: Store

    def log_message(self, fmt, *args):  # لاگ سرور بدون داده‌های حساس
        return

    def _send(self, body: bytes, code: int = 200, ctype: str = "application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200, headers: dict | None = None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    # ---------- دروازه ----------
    def _cookie_token(self) -> str | None:
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                if k.strip() == gate_mod.COOKIE_NAME:
                    return v.strip()
        return None

    def _authed(self) -> bool:
        return GATE.verify(self._cookie_token())

    def _client_key(self) -> str:
        return self.client_address[0] if self.client_address else "?"

    def _gate_cookie(self, token: str) -> str:
        return f"{gate_mod.COOKIE_NAME}={token}; HttpOnly; Path=/; SameSite=Lax; Max-Age={GATE.ttl}"

    # ---------- پراکسی: دروازه جلوی داشبورد ----------
    def _proxy(self, method: str) -> None:
        import urllib.request
        body = b""
        length = int(self.headers.get("Content-Length") or 0)
        if method == "POST" and 0 < length <= 1_000_000:
            body = self.rfile.read(length)
        _remote = (getattr(self, "client_address", ("", 0)) or ("", 0))[0]
        _local_hop = _remote in ("127.0.0.1", "::1", "localhost")
        headers = {k: v for k, v in self.headers.items()
                   if k.lower() not in HOP_HEADERS
                   and (_local_hop or not k.lower().startswith("cf-access-"))}
        headers["Host"] = PROXY_TO.split("//", 1)[-1]
        req = urllib.request.Request(PROXY_TO + self.path, data=body or None, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = resp.read()
                status = resp.status
                rheaders = [(k, v) for k, v in resp.getheaders()
                            if k.lower() in ("content-type", "location", "set-cookie", "cache-control",
                                             "etag", "last-modified", "x-frame-options", "content-security-policy")]
        except urllib.error.HTTPError as exc:
            payload, status = exc.read(), exc.code
            rheaders = [(k, v) for k, v in exc.headers.items() if k.lower() in ("content-type", "location", "set-cookie")]
        except (urllib.error.URLError, OSError):
            self._json({"ok": False, "error": "داشبورد بلک‌برد پاسخ نداد", "upstream": PROXY_TO}, 502)
            return
        self.send_response(status)
        for k, v in rheaders:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(payload)

    def _redirect(self, location: str, cookie: str | None = None):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()

    def _login_page(self, error: str = "", code: int = 200):
        self._send(LOGIN_PAGE.replace("__ERROR__", error).encode("utf-8"), code, "text/html; charset=utf-8")

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/health", "/healthz"):
            self._json({"status": "ok", "service": "blackbird-sentinel", "version": VERSION})
            return
        if path in ("/gate", "/login"):
            self._login_page()
            return
        if path == "/logout":
            self._redirect("/gate", f"{gate_mod.COOKIE_NAME}=; Path=/; Max-Age=0")
            return
        if not self._authed() and path not in OPEN_PATHS:
            if path in ("/", "/index.html", "/dashboard"):
                self._login_page()
                return
            self._json({"ok": False, "error": "دروازه بسته است — «باز شو بافی» / open buffy"}, 401)
            return
        if path == "/state":
            self._json(self.store.state())
            return
        if path == "/constitution":
            self._json(self.store.constitution)
            return
        if path in ("/", "/index.html"):
            self._send(PAGE.encode("utf-8"), 200, "text/html; charset=utf-8")
            return
        if PROXY_TO:
            self._proxy("GET")
            return
        self._json({"ok": False, "error": "not found"}, 404)

    def do_POST(self):
        route = self.path.split("?")[0]
        if route in ("/gate", "/login"):
            self._handle_gate()
            return
        if route != "/ingest":
            if PROXY_TO and self._authed():
                self._proxy("POST")
                return
            if PROXY_TO:
                self._json({"ok": False, "error": "دروازه بسته است — «باز شو بافی» / open buffy"}, 401)
                return
            self._json({"ok": False, "error": "not found"}, 404)
            return
        if not (self._authed() or (DOORBELL and self.headers.get("X-Ingest-Secret", "") == DOORBELL)):
            self._json({"ok": False, "error": "forbidden"}, 403)
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 64_000:
            self._json({"ok": False, "error": "bad body"}, 400)
            return
        try:
            snapshot = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(snapshot, dict):
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            self._json({"ok": False, "error": "invalid json"}, 400)
            return
        entry = self.store.ingest_manual(snapshot)
        self._json({"ok": True, "worst": entry["worst"], "verdicts": entry["verdicts"]})


def _gate_handler(self):
    length = int(self.headers.get("Content-Length") or 0)
    raw = self.rfile.read(length).decode("utf-8", "replace") if 0 < length <= 8_000 else ""
    ctype = (self.headers.get("Content-Type") or "").lower()
    phrase, wants_page = "", True
    if "application/json" in ctype:
        try:
            phrase = str((json.loads(raw) or {}).get("phrase", ""))
        except (ValueError, AttributeError):
            phrase = ""
        wants_page = False
    else:
        phrase = (parse_qs(raw).get("phrase") or [""])[0]
    ok, message = GATE.login(phrase, self._client_key())
    if ok:
        cookie = self._gate_cookie(GATE.issue())
        if wants_page:
            self._redirect("/dashboard", cookie)
            return
        self._json({"ok": True, "message": message}, 200, {"Set-Cookie": cookie})
        return
    if wants_page:
        self._login_page(error=message, code=429 if GATE.attempts.blocked(self._client_key()) else 401)
        return
    self._json({"ok": False, "error": message}, 429 if GATE.attempts.blocked(self._client_key()) else 401)


Handler._handle_gate = _gate_handler


def build_server(store: Store, host: str = "0.0.0.0", port: int | None = None) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"store": store})
    return ThreadingHTTPServer((host, port or int(os.environ.get("ANGRYBIRD_PORT", "20090"))), handler)


def main() -> None:
    constitution = load_constitution()
    store = Store(LOG_DIR, constitution)
    port = int(os.environ.get("ANGRYBIRD_PORT", "20090"))
    threading.Thread(target=poller, args=(store,), daemon=True).start()
    server = build_server(store, port=port)
    print(f"blackbird-sentinel {VERSION} روی پورت {port} · قانون‌نامه {constitution.get('version')}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
