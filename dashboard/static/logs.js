/* BlackBird — light "log only" page on BotKeep. Reads same-origin
   /api/log/recent only (local stream file); no dashboard compute, no CDN,
   no innerHTML, no inline styles. */
(function () {
  "use strict";
  var MISSING = "نامشخص";
  var S = { loading: false, timer: null };
  var faInt = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 0 });
  var KIND_FA = {
    trade_opened: "معامله باز شد", trade_closed: "معامله بسته شد",
    proposal_allowed: "اجازهٔ پیشنهاد", proposal_vetoed: "وتوی پیشنهاد",
    watch_note: "یادداشت دیده‌بان", watch_quiet: "بی‌خبری دیده‌بان",
    watch_error: "خطای دیده‌بان", advisor_call: "فراخوانی مشاور",
    model_free_outcome: "نتیجهٔ مدل آزاد", risk: "ریسک",
    engine_error: "خطای موتور", onduty_state: "تغییر وضعیت کشیک",
    error: "خطا"
  };
  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function timeFa(ts) {
    if (typeof ts !== "number" || !isFinite(ts)) return MISSING;
    var d = new Date(ts * 1000);
    if (isNaN(d.getTime())) return MISSING;
    try {
      return d.toLocaleString("fa-IR", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
    } catch (e) { return d.toISOString().slice(0, 19).replace("T", " "); }
  }
  function badge(key) {
    return (window.BBSemantic && window.BBSemantic.badge) ? window.BBSemantic.badge(key) : null;
  }
  function render(data) {
    var panel = $("overallPanel");
    var box = $("overallBadge");
    if (box && panel) {
      box.replaceChildren();
      var key = data && data.overall ? data.overall.meaning : "unknown";
      var b = badge(key);
      if (b) box.appendChild(b); else box.textContent = MISSING;
      if (window.BBSemantic) {
        var def = window.BBSemantic.get(key);
        if (def) panel.className = "bb-sem-panel " + def.cls;
      }
      var note = $("overallNote");
      if (note) {
        note.textContent = "خطوط نمایش‌داده‌شده: " + faInt.format(data.lines ? data.lines.length : 0)
          + (data.second_server_configured ? " · داشبورد کامل روی سرور دوم فعال است" : " · سرور دوم تنظیم نشده؛ داشبورد قدیمی محلی در دسترس است");
      }
      var pill = $("modePill");
      if (pill) pill.textContent = "حالت: " + (data.mode === "log_only" ? "فقط لاگ" : "محلی");
    }
    var list = $("logList");
    if (!list) return;
    list.replaceChildren();
    var rows = Array.isArray(data && data.lines) ? data.lines.slice().reverse() : [];
    var meta = $("logMeta");
    if (meta) meta.textContent = rows.length ? ("آخرین " + faInt.format(rows.length) + " خط جریان") : "";
    if (!rows.length) {
      list.appendChild(el("p", "note", "هنوز خطی در جریان نوشته نشده است."));
      return;
    }
    rows.forEach(function (rec) {
      var row = el("div", "log-row");
      row.appendChild(el("span", "log-when", timeFa(rec.ts)));
      var main = el("div", "log-main");
      var head = el("div", "log-head");
      var b = badge(rec.meaning);
      if (b) head.appendChild(b);
      head.appendChild(el("span", "log-kind", KIND_FA[rec.kind] || String(rec.kind || MISSING)));
      head.appendChild(el("span", "log-src", String(rec.source || "")));
      main.appendChild(head);
      var text = "";
      try { text = JSON.stringify(rec.data || {}); } catch (e) { text = ""; }
      if (text && text.length > 300) text = text.slice(0, 300) + "…";
      if (text) main.appendChild(el("p", "log-data", text));
      row.appendChild(main);
      list.appendChild(row);
    });
  }
  function load() {
    if (S.loading) return;
    S.loading = true;
    fetch("/api/log/recent?limit=200", { credentials: "same-origin", cache: "no-store", headers: { "Accept": "application/json" } })
      .then(function (r) {
        if (r.status === 401) return { unauthorized: true };
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (data) {
        var auth = $("authMsg");
        if (!data || data.unauthorized) { if (auth) auth.classList.remove("hidden"); return; }
        if (auth) auth.classList.add("hidden");
        var err = $("errorBox"); if (err) err.classList.add("hidden");
        render(data);
      })
      .catch(function () {
        var err = $("errorBox");
        if (err) { err.textContent = "خواندن جریان لاگ ناموفق بود."; err.classList.remove("hidden"); }
      })
      .finally(function () { S.loading = false; });
  }
  function start() {
    var btn = $("refreshBtn");
    if (btn) btn.addEventListener("click", load);
    load();
    S.timer = setInterval(load, 10000);
    document.addEventListener("visibilitychange", function () { if (!document.hidden) load(); });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true });
  else start();
})();
