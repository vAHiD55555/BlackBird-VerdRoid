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

  function stdTime(v) {
    if (isNum(v)) return timeFa(v);
    if (typeof v === "string" && v) {
      var d = new Date(v);
      if (!isNaN(d.getTime())) return timeFa(d.getTime() / 1000);
    }
    return MISSING;
  }
  function laneTitle(root, title, badgeText, meaning) {
    var head = el("div", "onduty-head");
    head.appendChild(el("h3", "onduty-title", title));
    if (meaning && window.BBSemantic && window.BBSemantic.badge) {
      var sb = window.BBSemantic.badge(meaning);
      if (sb) head.appendChild(sb);
    }
    if (badgeText) head.appendChild(el("span", "onduty-badge", badgeText));
    root.appendChild(head);
  }
  function renderLanes(root, data) {
    if (!data) return;
    var g = data.gemini_onduty;
    if (g) {
      var box = el("div", "onduty-lane");
      laneTitle(box, "دیده‌بان جمنای (Gemini)", g.state_fa || MISSING, g.meaning);
      var models = Array.isArray(g.models) && g.models.length ? g.models.join("، ") : MISSING;
      var rows = [
        ["مدل(ها)", models, "", true],
        ["تصمیم وتو: ALLOW / VETO (کل دوره)", faInt.format(isNum(g.veto_allow) ? g.veto_allow : 0) + " / " + faInt.format(isNum(g.veto_veto) ? g.veto_veto : 0), "", false],
        ["بازرسی: NOTE / QUIET / خطا (کل دوره)", faInt.format(isNum(g.watch_note) ? g.watch_note : 0) + " / " + faInt.format(isNum(g.watch_quiet) ? g.watch_quiet : 0) + " / " + faInt.format(isNum(g.watch_errors) ? g.watch_errors : 0), "", false],
        ["تماس امروز / سقف (ریست ۰۳:۳۰ تهران)", isNum(g.calls_today) ? faInt.format(g.calls_today) + (isNum(g.daily_cap) ? " / " + faInt.format(g.daily_cap) : "") : MISSING, "", false],
        ["آخرین فعالیت", stdTime(g.last_activity_ts || (g.last_watch && g.last_watch.time) || (g.last_veto && g.last_veto.time)), "", false]
      ];
      if (g.watch_last_error) rows.push(["آخرین خطا", String(g.watch_last_error), "", false]);
      addRows(box, rows);
      root.appendChild(box);
    }
    var ad = data.model_advisor;
    if (ad) {
      var boxA = el("div", "onduty-lane");
      laneTitle(boxA, "مشاور Workers AI", ad.state_fa || MISSING, ad.meaning);
      var free = Array.isArray(ad.free_models) && ad.free_models.length ? ad.free_models.join("، ") : MISSING;
      addRows(boxA, [
        ["مدل فعال", ad.active_model || MISSING, "", true],
        ["فراخوانی‌ها (کل دوره)", isNum(ad.calls) ? faInt.format(ad.calls) : MISSING, "", false],
        ["آخرین فراخوانی", isNum(ad.last_call_ts) ? timeFa(ad.last_call_ts) : stdTime(ad.last_call_iso), "", false],
        ["مدل‌های رایگان / آخرین تماس‌ها", free + " · " + (Array.isArray(ad.recent_calls) ? faInt.format(ad.recent_calls.length) : MISSING), "", false]
      ]);
      root.appendChild(boxA);
    }
    var mf = data.model_free;
    if (mf) {
      var boxM = el("div", "onduty-lane");
      laneTitle(boxM, "معامله‌گر آزاد جمنای", mf.state_fa || MISSING, mf.meaning);
      var rec = mf.record || {};
      var sideParts = [];
      if (rec && rec.by_side && typeof rec.by_side === "object") {
        Object.keys(rec.by_side).forEach(function (k) {
          var s = rec.by_side[k] || {};
          sideParts.push(k + ": " + faInt.format(isNum(s.n) ? s.n : 0));
        });
      }
      addRows(boxM, [
        ["وضعیت", mf.state_fa || MISSING, "", false],
        ["معاملات بسته‌شده", isNum(mf.closed_trades) ? faInt.format(mf.closed_trades) : MISSING, "", false],
        ["باخت پیاپی", isNum(mf.loss_streak) ? faInt.format(mf.loss_streak) : MISSING, "", false],
        ["برد / باخت (۱۰ تای آخر)", faInt.format(isNum(rec.last10_wins) ? rec.last10_wins : 0) + " / " + faInt.format(isNum(rec.last10_losses) ? rec.last10_losses : 0), "", false],
        ["سود خالص (کل دوره)", money(rec.net), tone(rec.net), true],
        ["به تفکیک جهت", sideParts.length ? sideParts.join(" · ") : MISSING, "", false],
        ["درس‌ها", isNum(mf.lessons_count) ? faInt.format(mf.lessons_count) : MISSING, "", false]
      ]);
      if (mf.note_fa) boxM.appendChild(el("p", "onduty-note", mf.note_fa));
      root.appendChild(boxM);
    }
  }

  function buffyState(label) {
    var map = {
      active: { cls: "active", sym: "◆", label: "نیت فعال" },
      accepted: { cls: "accepted", sym: "✓", label: "پذیرفته" },
      rejected: { cls: "rejected", sym: "✕", label: "رد شده" },
      empty: { cls: "empty", sym: "…", label: "بدون ثبت" }
    };
    return map[label] || map.empty;
  }
  function buffyBadge(state, text) {
    var def = buffyState(state);
    var b = el("span", "buffy-state buffy-state-" + def.cls);
    var sym = el("span", "buffy-sym", def.sym);
    sym.setAttribute("aria-hidden", "true");
    b.appendChild(sym);
    b.appendChild(el("span", "", text || def.label));
    return b;
  }
  function numText(v) {
    return isNum(v) ? enNum.format(v) : MISSING;
  }
  function renderBuffy(root, b) {
    if (!b) return;
    var box = el("div", "onduty-lane buffy-lane");
    var head = el("div", "onduty-head");
    head.appendChild(el("h3", "onduty-title", "بافی تریدر (Buffy Trader)"));
    head.appendChild(buffyBadge(b.state, b.state_fa));
    box.appendChild(head);
    box.appendChild(el("p", "onduty-note", b.message_fa || MISSING));

    var counts = b.counts || {};
    addRows(box, [
      ["نیت‌های فعال", faInt.format(isNum(counts.active_intents) ? counts.active_intents : 0), "", false],
      ["تصمیم‌های پذیرفته / رد", faInt.format(isNum(counts.accept) ? counts.accept : 0) + " / " + faInt.format(isNum(counts.skip) ? counts.skip : 0), "", false],
      ["مجموع تصمیم‌ها", faInt.format(isNum(counts.total_decisions) ? counts.total_decisions : 0), "", false]
    ]);

    var active = Array.isArray(b.active_intents) ? b.active_intents : [];
    if (active.length) {
      box.appendChild(el("p", "buffy-sub", "نیت‌های فعال"));
      active.slice(0, 5).forEach(function (it) {
        var card = el("div", "buffy-intent");
        var row = el("div", "buffy-intent-head");
        row.appendChild(buffyBadge("active", "نیت فعال"));
        row.appendChild(el("b", "buffy-symbol ltr", (it.symbol || MISSING) + " · " + (it.side || MISSING)));
        card.appendChild(row);
        var parts = [];
        if (isNum(it.entry)) parts.push("ورود " + numText(it.entry));
        if (isNum(it.stop)) parts.push("حد ضرر " + numText(it.stop));
        if (isNum(it.target)) parts.push("هدف " + numText(it.target));
        card.appendChild(el("div", "buffy-meta ltr", parts.length ? parts.join(" · ") : MISSING));
        if (it.expire_ts) card.appendChild(el("div", "buffy-meta", "انقضا: " + timeFa(it.expire_ts)));
        if (it.note) card.appendChild(el("div", "buffy-note", String(it.note)));
        box.appendChild(card);
      });
    } else {
      box.appendChild(el("p", "onduty-note", "نیت فعالی وجود ندارد."));
    }

    var decisions = Array.isArray(b.decisions) ? b.decisions : [];
    if (decisions.length) {
      box.appendChild(el("p", "buffy-sub", "آخرین تصمیم‌ها"));
      decisions.slice(0, 10).forEach(function (d) {
        var card = el("div", "buffy-decision");
        var row = el("div", "buffy-intent-head");
        row.appendChild(buffyBadge(d.status, d.state_fa));
        row.appendChild(el("b", "buffy-symbol ltr", (d.symbol || MISSING) + " · " + (d.side || MISSING)));
        if (isNum(d.ts)) row.appendChild(el("span", "buffy-time", timeFa(d.ts)));
        card.appendChild(row);
        var parts = [];
        if (isNum(d.price)) parts.push("قیمت " + numText(d.price));
        if (isNum(d.entry)) parts.push("ورود " + numText(d.entry));
        if (isNum(d.stop)) parts.push("حد ضرر " + numText(d.stop));
        if (isNum(d.target)) parts.push("هدف " + numText(d.target));
        if (parts.length) card.appendChild(el("div", "buffy-meta ltr", parts.join(" · ")));
        card.appendChild(el("div", "buffy-note", "دلیل: " + (d.reason_fa || d.reason || MISSING)));
        box.appendChild(card);
      });
    } else {
      box.appendChild(el("p", "onduty-note", "هنوز تصمیمی در ژورنال بافی‌تریدر ثبت نشده است."));
    }
    root.appendChild(box);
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
    var head = document.querySelector("#ondutySection .onduty-head");
    if (head && window.BBSemantic && window.BBSemantic.badge) {
      var old = head.querySelector(".bb-sem-badge");
      if (old) old.remove();
      var mk = data && data.meaning;
      if (!mk) mk = state === "active" ? "onduty" : (state === "stopped" || state === "never" ? "quiet" : "unknown");
      var ob = window.BBSemantic.badge(mk);
      if (ob) head.insertBefore(ob, head.firstChild ? head.firstChild.nextSibling : null);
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
      renderLanes(body, data);
      renderBuffy(body, data.buffy_trader);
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
