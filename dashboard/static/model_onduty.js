/* BlackBird — Model on duty card. Reads same-origin /api/model/onduty only. */
(function () {
  "use strict";
  var MISSING = "نامشخص";
  var faInt = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 0 });
  var enNum = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
  var S = { timer: null, loading: false };

  function isNum(v) { return typeof v === "number" && isFinite(v); }
  function fa(v, d) {
    if (!isNum(v)) return MISSING;
    return Number(v).toLocaleString("fa-IR", { maximumFractionDigits: d == null ? 2 : d });
  }
  function money(v) {
    if (!isNum(v)) return MISSING;
    var sign = v > 0 ? "+" : (v < 0 ? "−" : "");
    return sign + "$" + enNum.format(Math.abs(v));
  }
  function hours(v) {
    if (!isNum(v)) return MISSING;
    return fa(v, 2) + " ساعت";
  }
  function tone(v) {
    if (!isNum(v) || v === 0) return "";
    return v > 0 ? "pos" : "neg";
  }
  function timeFa(ts) {
    if (!isNum(ts)) return MISSING;
    var d = new Date(ts * 1000);
    if (isNaN(d.getTime())) return MISSING;
    try {
      return d.toLocaleString("fa-IR", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
    } catch (e) {
      return d.toISOString().slice(0, 16).replace("T", " ");
    }
  }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function addRows(root, rows) {
    var box = el("div", "onduty-rows");
    rows.forEach(function (r) {
      var row = el("div", "onduty-row");
      row.appendChild(el("span", "onduty-k", r[0]));
      var val = el("b", "onduty-v" + (r[2] || "") + (r[3] ? " ltr" : ""), r[1]);
      row.appendChild(val);
      box.appendChild(row);
    });
    root.appendChild(box);
  }
  function okText(v) {
    if (v === true) return "موفق";
    if (v === false) return "ناموفق";
    return null;
  }
  function lastReplyInfo(rep) {
    if (!rep) return MISSING;
    var parts = [];
    var okt = okText(rep.ok);
    if (okt) parts.push(okt);
    if (rep.text) parts.push(String(rep.text));
    if (rep.error) parts.push(String(rep.error));
    if (isNum(rep.tokens)) parts.push(faInt.format(rep.tokens) + " توکن");
    if (isNum(rep.latency_ms)) parts.push(fa(rep.latency_ms, 0) + " میلی‌ثانیه");
    if (isNum(rep.ts)) parts.push(timeFa(rep.ts));
    return parts.length ? parts.join(" · ") : MISSING;
  }
  function eventText(ev) {
    if (!ev) return MISSING;
    var parts = [];
    var name = String(ev.event || "");
    if (name.indexOf("on_duty") !== -1 || name === "model_start" || name === "start_duty") parts.push("شروع کشیک");
    else if (name.indexOf("off_duty") !== -1 || name === "model_stop" || name === "stop_duty") parts.push("پایان کشیک");
    else if (name) parts.push(name);
    if (ev.text) parts.push(String(ev.text));
    if (isNum(ev.ts)) parts.push(timeFa(ev.ts));
    return parts.length ? parts.join(" · ") : MISSING;
  }
  function lastInfo(data) {
    if (data.last_reply) return lastReplyInfo(data.last_reply);
    if (data.last_event) return eventText(data.last_event);
    return MISSING;
  }
  function winsLosses(data) {
    var w = data.wins, l = data.losses;
    if (isNum(w) && isNum(l)) return faInt.format(w) + " برد / " + faInt.format(l) + " باخت";
    return MISSING;
  }
  function budgetText(b) {
    if (isNum(b)) return fa(b, 0);
    if (typeof b === "string" && b) return b;
    if (b && typeof b === "object") {
      var labels = { limit: "سقف", total: "کل", budget: "بودجه", used: "مصرف", remaining: "باقی‌مانده", left: "باقی‌مانده" };
      var parts = [];
      Object.keys(b).forEach(function (k) {
        if (isNum(b[k])) parts.push((labels[k] || k) + ": " + fa(b[k], 0));
      });
      if (parts.length) return parts.join(" · ");
    }
    return MISSING;
  }
  function addQuality(root, data) {
    var q = data.quality || {};
    if (!q.available) return;
    var parts = [];
    if (q.quality_type !== null && q.quality_type !== undefined && q.quality_type !== "") parts.push("کیفیت: " + String(q.quality_type));
    if (Array.isArray(q.tags) && q.tags.length) parts.push("برچسب‌ها: " + q.tags.join("، "));
    parts.push("نورون‌های امروز: " + (isNum(q.today_neurons) ? fa(q.today_neurons, 0) : MISSING));
    parts.push("بودجه: " + budgetText(q.budget));
    root.appendChild(el("p", "onduty-quality", parts.join(" · ")));
  }
  function addStats(root, data) {
    var st = data.stats || {};
    var parts = [];
    if (isNum(st.on_duty_hours)) parts.push("کل ساعات کشیک مدل: " + hours(st.on_duty_hours));
    if (isNum(st.ai_on_duty_sessions)) parts.push("تعداد نشست‌های کشیک: " + faInt.format(st.ai_on_duty_sessions));
    if (isNum(st.total_requests)) parts.push("کل درخواست‌ها: " + faInt.format(st.total_requests));
    if (parts.length) root.appendChild(el("p", "onduty-stats", parts.join(" · ")));
  }

  function render(data) {
    var root = document.getElementById("ondutySection");
    if (!root) return;
    var badge = document.getElementById("ondutyBadge");
    var body = document.getElementById("ondutyBody");
    if (!body) return;
    var state = (data && data.state) || "unknown";
    if (badge) {
      badge.className = "onduty-badge " + state;
      badge.textContent = state === "active" ? "کشیک فعال"
        : state === "stopped" ? "آخرین مدل"
        : state === "never" ? "بدون کشیک" : MISSING;
    }
    body.replaceChildren();
    var win = (data && data.window) || {};
    var ws = isNum(win.start) ? timeFa(win.start) : MISSING;
    var we = isNum(win.end) ? timeFa(win.end) : MISSING;
    var range = (isNum(win.start) || isNum(win.end)) ? (ws + " تا " + we) : MISSING;

    if (state === "active") {
      var hero = el("div", "onduty-hero");
      hero.appendChild(el("div", "onduty-model ltr", data.model || MISSING));
      hero.appendChild(el("div", "onduty-provider", data.provider_route_fa || MISSING));
      body.appendChild(hero);
      addRows(body, [
        ["شروع کشیک", isNum(data.on_duty_since) ? timeFa(data.on_duty_since) : MISSING, "", false],
        ["آخرین پاسخ / رویداد", lastInfo(data), "", false],
        ["درخواست / تصمیم در این کشیک", isNum(data.decisions) ? faInt.format(data.decisions) : MISSING, "", false],
        ["سود تحقق‌یافته در این کشیک", money(data.realized_pnl), tone(data.realized_pnl), true],
        ["تعداد معامله در این کشیک", isNum(data.trades_count) ? faInt.format(data.trades_count) : MISSING, "", false],
        ["برد / باخت", winsLosses(data), "", false]
      ]);
    } else if (state === "stopped") {
      body.appendChild(el("p", "onduty-note", "مدل اکنون کشیک نیست. آخرین مدل استفاده‌شده:"));
      var hero2 = el("div", "onduty-hero");
      hero2.appendChild(el("div", "onduty-model ltr", data.model || MISSING));
      hero2.appendChild(el("div", "onduty-provider", data.provider_route_fa || MISSING));
      body.appendChild(hero2);
      addRows(body, [
        ["زمان توقف", isNum(data.stopped_at) ? timeFa(data.stopped_at) : MISSING, "", false],
        ["بازهٔ کشیک", range, "", false],
        ["سود تحقق‌یافته در بازهٔ کشیک", money(data.realized_pnl), tone(data.realized_pnl), true],
        ["درخواست / تصمیم در بازه", isNum(data.decisions) ? faInt.format(data.decisions) : MISSING, "", false],
        ["تعداد معامله در بازه", isNum(data.trades_count) ? faInt.format(data.trades_count) : MISSING, "", false],
        ["برد / باخت", winsLosses(data), "", false],
        ["آخرین پاسخ / رویداد", lastInfo(data), "", false]
      ]);
    } else if (state === "never") {
      body.appendChild(el("p", "onduty-note", data.reason_fa || "هنوز مدلی در روتر کشیک نشده است."));
      addRows(body, [
        ["مدل", MISSING, "", false],
        ["مسیر / ارائه‌دهنده", MISSING, "", false],
        ["سود تحقق‌یافته", MISSING, "", true],
        ["درخواست / تصمیم", MISSING, "", false],
        ["تعداد معامله", MISSING, "", false],
        ["برد / باخت", MISSING, "", false]
      ]);
    } else {
      body.appendChild(el("p", "onduty-note", (data && data.reason_fa) || "دادهٔ کشیک مدل در دسترس نیست."));
      addRows(body, [
        ["مدل", data && data.model ? String(data.model) : MISSING, "", true],
        ["مسیر / ارائه‌دهنده", data && data.provider_route_fa ? String(data.provider_route_fa) : MISSING, "", false],
        ["سود تحقق‌یافته", money(data && data.realized_pnl), tone(data && data.realized_pnl), true],
        ["درخواست / تصمیم", isNum(data && data.decisions) ? faInt.format(data.decisions) : MISSING, "", false],
        ["تعداد معامله", isNum(data && data.trades_count) ? faInt.format(data.trades_count) : MISSING, "", false],
        ["برد / باخت", winsLosses(data || {}), "", false]
      ]);
    }
    if (data) {
      addQuality(body, data);
      addStats(body, data);
    }
    if (window.location.pathname !== "/performance") {
      var a = el("a", "onduty-link", "جزئیات در کارنامه و عملکرد ←");
      a.href = "/performance";
      body.appendChild(a);
    }
  }

  function load() {
    if (S.loading || window.location.protocol === "file:") return;
    var root = document.getElementById("ondutySection");
    if (!root) return;
    S.loading = true;
    fetch("/api/model/onduty", { credentials: "same-origin", cache: "no-store", headers: { "Accept": "application/json" } })
      .then(function (r) {
        if (r.status === 401) return null;
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (data) {
        if (!data) return;
        render(data);
      })
      .catch(function () {
        render({ state: "unknown", reason_fa: "دریافت وضعیت کشیک مدل ناموفق بود." });
      })
      .finally(function () { S.loading = false; });
  }

  window.BBOnduty = { render: render, load: load };

  function autoStart() {
    var root = document.getElementById("ondutySection");
    if (!root || root.hasAttribute("data-onduty-manual")) return;
    load();
    if (S.timer) clearInterval(S.timer);
    S.timer = setInterval(load, 15000);
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) load();
    });
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", autoStart, { once: true });
  } else {
    autoStart();
  }
})();
