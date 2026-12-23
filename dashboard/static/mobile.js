/* BlackBird — Mobile app (external file for CSP: script-src 'self').
   Real Google ID-token login via POST /api/auth/google (HttpOnly cookie),
   live data from /api/overview. No fake numbers, no fake toggles.
   Arbitration fix 2026-12-11: after login on the mobile page, redirect
   back to /mobile (not desktop /dashboard). */
(function () {
  "use strict";
  var S = { overview: null, pollTimer: null, equityHist: [], role: "", unlocked: false, taps: [] };
  var faNum = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 2 });
  var enNum = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function toast(msg, bad) {
    var t = $("toast"); if (!t) return;
    t.textContent = msg;
    t.style.borderColor = bad ? "rgba(251,113,133,.6)" : "";
    t.classList.add("show");
    clearTimeout(t._t);
    t._t = setTimeout(function () { t.classList.remove("show"); }, 2600);
  }
  function pct(v) {
    var n = Number(v) || 0;
    return (Math.round(n * 1000) / 10).toLocaleString("fa-IR") + "٪";
  }
  function kvInto(root, pairs) {
    if (!root) return;
    root.replaceChildren();
    pairs.forEach(function (p) {
      var r = el("div", "kv-row");
      r.appendChild(el("span", "kv-key", p[0]));
      r.appendChild(el("span", "kv-val", p[1]));
      root.appendChild(r);
    });
    if (!pairs.length) root.appendChild(el("p", "small", "داده‌ای برای نمایش نیست."));
  }

  /* ── احراز هویت واقعی ── */
  var gsiReady = false;
  function submitCredential(credential) {
    fetch("/api/auth/google", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ credential: credential })
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (res.ok && data.ok) {
          var onMobile = window.location.pathname.indexOf("mobile") !== -1;
          window.location.assign(onMobile ? "/mobile" : (data.redirect || "/dashboard"));
          return;
        }
        toast(data.error || "ورود ناموفق بود. دوباره تلاش کنید.", true);
      });
    }).catch(function () { toast("ارتباط با سرور برقرار نشد.", true); });
  }
  function initGsi(clientId) {
    if (!window.google || !google.accounts || !google.accounts.id) { gsiReady = false; return; }
    google.accounts.id.initialize({
      client_id: clientId, auto_select: false, cancel_on_tap_outside: true, ux_mode: "popup",
      callback: function (r) { if (r && r.credential) submitCredential(r.credential); }
    });
    var wrap = $("gsiWrap");
    if (wrap) {
      wrap.replaceChildren();
      google.accounts.id.renderButton(wrap, {
        type: "standard", theme: "filled_black", size: "large",
        text: "signin_with", shape: "pill", locale: "fa", width: 230
      });
    }
    gsiReady = true;
  }
  function loadGsi(clientId) {
    var sc = document.createElement("script");
    sc.src = "https://accounts.google.com/gsi/client";
    sc.async = true; sc.defer = true;
    sc.onload = function () { initGsi(clientId); };
    sc.onerror = function () {
      var fb = $("gsiFallback");
      if (fb) { fb.hidden = false; fb.disabled = true; }
    };
    document.head.appendChild(sc);
  }
  function showView(id) {
    document.querySelectorAll(".view").forEach(function (v) {
      v.classList.toggle("active", v.id === "v-" + id);
    });
    document.querySelectorAll("#mainNav button").forEach(function (b) {
      b.classList.toggle("on", b.dataset.v === id);
    });
  }
  function showApp(user) {
    S.role = (user && user.role) || "";
    var r = $("roleLabel");
    if (r) r.textContent = ((user && user.role_label) || S.role || "—") + " · " + ((user && (user.name || user.email)) || "");
    var kill = $("killBtn");
    if (kill) kill.classList.toggle("hidden", S.role !== "admin");
    var devBtn = $("devNavBtn");
    if (devBtn) devBtn.classList.toggle("hidden", !(S.role === "admin" || S.role === "employer"));
    var nav = $("mainNav");
    if (nav) nav.classList.remove("hidden");
    showView("home");
  }
  function showAuth() {
    var nav = $("mainNav");
    if (nav) nav.classList.add("hidden");
    showView("auth");
  }
  function checkAuth() {
    fetch("/api/session", { credentials: "same-origin", cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (data && data.authenticated && data.member) {
          showApp(data.user);
          startPolling();
          return;
        }
        showAuth();
        var meta = document.querySelector('meta[name="google-client-id"]');
        var cid = (meta && meta.getAttribute("content") || "").trim();
        var fb = $("gsiFallback");
        if (cid && !gsiReady) { loadGsi(cid); }
        else if (!cid && fb) {
          fb.hidden = false;
          fb.disabled = true;
          fb.textContent = "ورود گوگل پیکربندی نشده — مدیر سیستم باید GOOGLE_CLIENT_ID را تنظیم کند";
        }
      })
      .catch(function () { showAuth(); });
  }

  /* ── دادهٔ زنده از سرور ── */
  function pollOverview() {
    fetch("/api/overview", { credentials: "same-origin", cache: "no-store" })
      .then(function (r) { if (r.status === 401) { showAuth(); return null; } return r.json(); })
      .then(function (j) { if (!j) return; S.overview = j; renderOverview(j); })
      .catch(function () {});
  }
  function startPolling() {
    if (S.pollTimer) clearInterval(S.pollTimer);
    pollOverview();
    S.pollTimer = setInterval(pollOverview, 10000);
  }

  function renderOverview(o) {
    var acc = o.account || {}, risk = o.risk || {}, limits = risk.limits || {};
    var usage = risk.usage || risk.current || {};
    var eq = $("equity");
    if (typeof acc.equity === "number") {
      eq.textContent = enNum.format(acc.equity);
      S.equityHist.push(acc.equity);
      if (S.equityHist.length > 40) S.equityHist.shift();
      drawChart();
    }
    var mkt = o.market || {};
    var chgEl = $("chg");
    if (typeof mkt.price === "number" && typeof mkt.vwap === "number") {
      var d = mkt.price - mkt.vwap;
      chgEl.textContent = (d >= 0 ? "▲ " : "▼ ") + faNum.format(Math.abs(d));
      chgEl.className = "chg latin " + (d >= 0 ? "pos" : "neg");
    } else { chgEl.textContent = "—"; }

    var dayPnl = null;
    if (typeof acc.equity === "number" && typeof acc.start_of_day === "number") {
      dayPnl = acc.equity - acc.start_of_day;
    } else if (typeof acc.realized_pnl === "number") {
      dayPnl = acc.realized_pnl;
    }
    var dp = $("dayPnl");
    if (dayPnl === null) { dp.textContent = "—"; }
    else {
      dp.textContent = (dayPnl >= 0 ? "+" : "") + faNum.format(dayPnl);
      dp.className = "v latin " + (dayPnl >= 0 ? "pos" : "neg");
    }
    var sh = $("sharpe");
    sh.textContent = (typeof risk.sharpe === "number") ? faNum.format(risk.sharpe) : "—";
    var dd = (typeof usage.drawdown_pct === "number") ? usage.drawdown_pct : null;
    var mdd = $("maxDD");
    mdd.textContent = dd === null ? "—" : pct(dd);

    var rp = null;
    if (typeof limits.risk_per_trade_pct === "number") rp = limits.risk_per_trade_pct;
    else if (typeof limits.risk_per_trade === "number") rp = limits.risk_per_trade;
    $("riskPct").textContent = rp === null ? "—" : pct(rp);
    $("riskBar").style.width = (rp === null ? 0 : Math.min(100, rp * 5000)) + "%";
    var dl = (typeof usage.daily_loss_pct === "number") ? usage.daily_loss_pct : null;
    $("dayLoss").textContent = dl === null ? "—" : pct(dl);
    $("dayLossBar").style.width = (dl === null ? 0 : Math.min(100, dl * 1250)) + "%";
    $("ddPct").textContent = dd === null ? "—" : pct(dd);
    $("ddBar").style.width = (dd === null ? 0 : Math.min(100, dd * 1250)) + "%";

    var ana = o.sections && o.sections.analysis ? o.sections.analysis : null;
    var op = (ana && ana.opinions && ana.opinions[0]) || {};
    $("techName").textContent = op.summary || "تحلیل در دسترس نیست";
    $("techDesc").textContent = op.detail || "";
    $("techSource").textContent = ana ? ("منبع داده: " + (ana.data_source || "—")) : "";

    renderPositions(o);
    renderTechniques(o);
    renderReport(o);
    renderDev(o);
  }

  function renderPositions(o) {
    var acc = o.account || {};
    var raw = acc.positions || o.positions || [];
    var list = Array.isArray(raw) ? raw : [];
    var pc = $("posCount");
    if (pc) pc.textContent = String(list.length);
    function fill(rootId, items) {
      var root = $(rootId);
      if (!root) return;
      root.replaceChildren();
      if (!items.length) {
        root.appendChild(el("p", "small", "پوزیشن بازی در دادهٔ فعلی نمایش داده نمی‌شود."));
        return;
      }
      items.forEach(function (p) {
        var side = String(p.side || "LONG").toUpperCase();
        var card = el("div", "poscard");
        var mid = el("div", "mid");
        mid.appendChild(el("div", "sym latin", p.symbol || "—"));
        mid.appendChild(el("span", "side " + (side === "LONG" ? "long" : "short"), side));
        card.appendChild(mid);
        var pnlBox = el("div", "pnl");
        var pnl = (typeof p.unrealized_pnl === "number") ? p.unrealized_pnl : 0;
        pnlBox.appendChild(el("div", "v latin " + (pnl >= 0 ? "pos" : "neg"), faNum.format(pnl)));
        pnlBox.appendChild(el("div", "k latin", "SL " + faNum.format(p.stop || 0)));
        card.appendChild(pnlBox);
        root.appendChild(card);
      });
    }
    fill("posList", list.slice(0, 4));
    fill("allPosList", list);
    if (!list.length && typeof acc.qty === "number" && acc.qty !== 0) {
      var root = $("posList");
      root.replaceChildren();
      var card = el("div", "poscard");
      var mid = el("div", "mid");
      mid.appendChild(el("div", "sym latin", (o.market && o.market.symbol) || "—"));
      mid.appendChild(el("div", "small", "qty " + faNum.format(acc.qty) + " · entry " + faNum.format(acc.entry || 0)));
      card.appendChild(mid);
      root.appendChild(card);
    }
  }

  function renderTechniques(o) {
    var sec = (o.sections && o.sections.techniques) || {};
    var items = sec.items || [];
    var g = $("techGuidance");
    if (g && sec.guidance) g.textContent = sec.guidance;
    var root = $("techList");
    if (!root) return;
    if (!items.length) {
      fetch("/api/techniques", { credentials: "same-origin" })
        .then(function (r) { return r.json(); })
        .then(function (d) { fillItems(root, (d && d.techniques) || []); })
        .catch(function () {});
      return;
    }
    fillItems(root, items);
  }
  function fillItems(root, items) {
    root.replaceChildren();
    if (!items.length) {
      root.appendChild(el("p", "small", "بانک تکنیک در دسترس نیست."));
      return;
    }
    items.forEach(function (t) {
      var card = el("div", "card techcard");
      card.appendChild(el("h4", null, (t.code || "") + " — " + (t.name || "")));
      card.appendChild(el("p", "meta", "بازار: " + (t.market || "—") + " · تایم‌فریم: " + (t.timeframe || "—") + " · سطح: " + (t.level || "—")));
      card.appendChild(el("p", "meta", "وضعیت: " + (t.status || "—")));
      var sc = typeof t.score === "number" ? t.score : 0;
      card.appendChild(el("p", "meta", "امتیاز: " + (sc > 0 ? "+" : "") + sc + " · " + (t.score_status_fa || "آزمایش‌نشده")));
      root.appendChild(card);
    });
  }

  function renderReport(o) {
    var root = $("reportContent");
    if (!root) return;
    var prov = o.provenance || {};
    var errs = Array.isArray(o.errors) ? o.errors.length : 0;
    kvInto(root, [
      ["حالت اجرا", prov.mode || "—"],
      ["منبع بازار", prov.market || "—"],
      ["موتور", prov.engine || "—"],
      ["بخش‌های ناقص", String(errs)],
      ["نقش شما", ((o.user || {}).role_label) || ((o.user || {}).role) || "—"]
    ]);
  }

  function renderDev(o) {
    if (!(S.role === "admin" || S.role === "employer")) return;
    var user = o.user || {};
    kvInto($("devRole"), [
      ["نقش", user.role_label || S.role || "—"],
      ["ایمیل", user.email || "—"],
      ["پنل مخفی", "۶ ضربه روی لوگوی بالای خانه — فقط مدیر سیستم"]
    ]);
    var mr = (((o.sections || {}).resources || {}).model_reports) || {};
    var all = mr.all_providers || {};
    var pairs = [
      ["کل فعالیت ۴۸ ساعت", String(all.total || 0)],
      ["نرخ موفقیت", pct(all.success_rate || 0)],
      ["هزینه کل (دلار)", String(all.total_cost_usd || 0)]
    ];
    var by = all.by_model || {};
    Object.keys(by).slice(0, 5).forEach(function (k) {
      var mm = by[k] || {};
      pairs.push([k, (mm.count || 0) + " فعالیت"]);
    });
    kvInto($("devModels"), pairs);
    kvInto($("devOps"), [
      ["آپدیتر", S.role === "admin" ? "بررسی و اعمال از دکمه‌ها" : "فقط مدیر سیستم"],
      ["بک‌آپ لاگ", S.role === "admin" ? "خروجی محو‌شده (redacted)" : "فقط مدیر سیستم"],
      ["وضعیت", "Paper — معاملهٔ زنده انجام نمی‌شود"]
    ]);
  }

  function drawChart() {
    var c = $("chart");
    if (!c) return;
    var ctx = c.getContext("2d");
    var w = c.width = c.offsetWidth || 300;
    var h = c.height = c.offsetHeight || 90;
    ctx.clearRect(0, 0, w, h);
    var data = S.equityHist;
    if (data.length < 2) {
      ctx.strokeStyle = "rgba(255,255,255,.25)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(0, h / 2);
      ctx.lineTo(w, h / 2);
      ctx.stroke();
      return;
    }
    var min = Math.min.apply(null, data);
    var max = Math.max.apply(null, data);
    var range = (max - min) || 1;
    ctx.strokeStyle = "#38bdf8";
    ctx.lineWidth = 2;
    ctx.beginPath();
    data.forEach(function (v, i) {
      var x = (i / (data.length - 1)) * w;
      var y = h - 6 - ((v - min) / range) * (h - 12);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();
  }

  /* ── عملیات ادمین ── */
  function adminCall(path, method, payload) {
    var opts = {
      method: method, credentials: "same-origin",
      headers: { "Accept": "application/json" }, cache: "no-store"
    };
    if (payload) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(payload);
    }
    return fetch(path, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        return { ok: r.ok, data: d };
      });
    });
  }
  function showDevResult(text) {
    var n = $("devOpsResult");
    if (n) n.textContent = text;
  }
  function loadWhitelist() {
    adminCall("/api/admin/whitelist", "GET").then(function (r) {
      var wl = (r.data && r.data.whitelist) || [];
      kvInto($("wlBody"), wl.map(function (w) { return [w.email, w.label || w.role]; }));
    });
  }
  function loadEnv() {
    adminCall("/api/admin/env", "GET").then(function (r) {
      var env = (r.data && r.data.env) || {};
      kvInto($("envBody"), Object.keys(env).sort().map(function (k) {
        return [k, env[k] === "" ? "—" : env[k]];
      }));
    });
  }
  function unlockAdmin() {
    var p = $("hiddenAdmin");
    if (!p) return;
    p.classList.remove("hidden");
    S.unlocked = true;
    loadWhitelist();
    loadEnv();
    toast("پنل مخفی مدیر باز شد.");
  }
  function setupLogoTaps() {
    var logo = $("appLogo");
    if (!logo) return;
    logo.addEventListener("click", function () {
      var now = Date.now();
      S.taps = S.taps.filter(function (t) { return now - t < 10000; });
      S.taps.push(now);
      if (S.role !== "admin") {
        if (S.taps.length >= 6) {
          toast("پنل مخفی فقط برای مدیر سیستم است.", true);
          S.taps = [];
        }
        return;
      }
      adminCall("/api/admin/logo-tap", "POST", {}).then(function (r) {
        if (r.data && r.data.unlocked) {
          S.taps = [];
          unlockAdmin();
        }
      }).catch(function () {});
    });
  }

  /* ── رویدادها ── */
  document.querySelectorAll("#mainNav button").forEach(function (b) {
    b.addEventListener("click", function () { showView(b.dataset.v); });
  });
  var cf = $("cfBtn");
  if (cf) cf.addEventListener("click", function () {
    toast("اگر Cloudflare Access فعال باشد، ورود در لبهٔ کلودفلر انجام می‌شود؛ صفحه تازه می‌شود…");
    setTimeout(function () { window.location.reload(); }, 900);
  });
  var kill = $("killBtn");
  if (kill) kill.addEventListener("click", function () {
    if (!window.confirm("Kill-Switch فعال شود؟")) return;
    fetch("/api/control", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "halt" })
    }).then(function (r) { return r.json(); })
      .then(function (j) {
        toast(j.ok ? "Kill-Switch فعال شد" : (j.error || "خطا"), !j.ok);
        pollOverview();
      })
      .catch(function () { toast("ارتباط با سرور برقرار نشد.", true); });
  });
  var lo = $("logoutBtn");
  if (lo) lo.addEventListener("click", function () {
    fetch("/api/auth/logout", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" }, body: "{}"
    }).finally(function () { window.location.assign("/"); });
  });
  var uc = $("upCheckBtn");
  if (uc) uc.addEventListener("click", function () {
    adminCall("/api/updater/check", "GET").then(function (r) {
      showDevResult(r.ok ? "بررسی انجام شد؛ نتیجه در لاگ سرور ثبت می‌شود." : ((r.data || {}).error || "بررسی ناموفق بود."));
      toast(r.ok ? "بررسی آپدیت انجام شد" : "خطا در بررسی آپدیت", !r.ok);
    });
  });
  var ua = $("upApplyBtn");
  if (ua) ua.addEventListener("click", function () {
    if (!window.confirm("آپدیت اعمال شود؟ فقط fast-forward.")) return;
    adminCall("/api/updater/apply", "POST", {}).then(function (r) {
      showDevResult((r.data || {}).message || "انجام شد.");
      toast(r.ok ? "آپدیت اعمال شد" : "اعمال آپدیت ناموفق بود", !r.ok);
    });
  });
  var lf = $("logFlushBtn");
  if (lf) lf.addEventListener("click", function () {
    adminCall("/api/logs/backup", "GET").then(function (r) {
      showDevResult(r.ok ? "فلش بک‌آپ لاگ انجام شد." : ((r.data || {}).error || "فلش ناموفق بود."));
      toast(r.ok ? "بک‌آپ لاگ فلش شد" : "خطا", !r.ok);
    });
  });
  var wa = $("wlAddBtn");
  if (wa) wa.addEventListener("click", function () {
    var em = $("wlEmail").value.trim(), role = $("wlRole").value;
    adminCall("/api/admin/whitelist", "POST", { email: em, role: role }).then(function (r) {
      toast((r.data || {}).message || "انجام شد.", !r.ok);
      loadWhitelist();
    });
  });
  var es = $("envSetBtn");
  if (es) es.addEventListener("click", function () {
    var k = $("envKey").value.trim(), v = $("envVal").value;
    adminCall("/api/admin/env", "POST", { key: k, value: v }).then(function (r) {
      toast((r.data || {}).message || "انجام شد.", !r.ok);
      loadEnv();
    });
  });

  setupLogoTaps();
  checkAuth();
})();
