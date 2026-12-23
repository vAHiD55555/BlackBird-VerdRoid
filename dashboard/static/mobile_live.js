/* BlackBird mobile — live API wiring only. Missing values render as نامشخص. */
(function () {
  "use strict";
  var MISSING = "نامشخص";
  var S = { timer: null, loading: false, data: {}, booted: false, googleLoaded: false };
  var faNum = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 2 });
  var faInt = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 0 });
  var KIND = {
    observe: "مشاهده", proposal: "پیشنهاد", council: "شورا", veto: "وتو", decision: "تصمیم",
    order: "سفارش", audit: "ممیزی", outcome: "نتیجه", halt: "توقف", resume: "ادامه",
    stale: "داده کهنه", cooldown: "کول‌داون", no_proposal: "بدون پیشنهاد", no_order: "بدون سفارش",
    closed: "معامله بسته‌شده"
  };

  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function clear(node) { if (node) node.replaceChildren(); }
  function isNum(v) { return typeof v === "number" && isFinite(v); }
  function num(v) {
    if (v === null || v === undefined || v === "" || typeof v === "boolean") return null;
    var n = Number(v);
    return isFinite(n) ? n : null;
  }
  function pick() {
    for (var i = 0; i < arguments.length; i++) {
      var n = num(arguments[i]);
      if (n !== null) return n;
    }
    return null;
  }
  function fa(v, digits) {
    var n = num(v);
    if (n === null) return MISSING;
    return n.toLocaleString("fa-IR", { maximumFractionDigits: digits == null ? 2 : digits });
  }
  function intFa(v) {
    var n = num(v);
    return n === null ? MISSING : faInt.format(n);
  }
  function money(v, signed) {
    var n = num(v);
    if (n === null) return MISSING;
    var sign = n < 0 ? "−" : (signed && n > 0 ? "+" : "");
    return sign + "$" + faNum.format(Math.abs(n));
  }
  function pct(v) {
    var n = num(v);
    if (n === null) return MISSING;
    return fa(n * 100, 2) + "٪";
  }
  function timeFa(ts) {
    var n = num(ts);
    if (n === null) return MISSING;
    var ms = n > 1e12 ? n : n * 1000;
    var d = new Date(ms);
    if (isNaN(d.getTime())) return MISSING;
    try {
      return d.toLocaleString("fa-IR", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
    } catch (e) {
      return d.toISOString().slice(0, 16).replace("T", " ");
    }
  }
  function sideFa(side) {
    var s = String(side || "").trim().toLowerCase();
    if (s === "buy" || s === "long") return "لانگ";
    if (s === "sell" || s === "short") return "شورت";
    return s ? s : MISSING;
  }
  function toast(msg, bad) {
    var t = $("toast");
    if (!t) return;
    t.textContent = msg;
    t.classList.toggle("bad", !!bad);
    t.classList.add("show");
    clearTimeout(toast._t);
    toast._t = setTimeout(function () { t.classList.remove("show"); }, 2800);
  }
  function setText(id, text, cls) {
    var n = $(id);
    if (!n) return;
    n.textContent = text == null ? MISSING : String(text);
    if (cls !== undefined) n.className = cls;
  }
  function tone(v) {
    var n = num(v);
    if (n === null || n === 0) return "";
    return n > 0 ? "pos" : "neg";
  }

  function getJSON(url) {
    return fetch(url, { credentials: "same-origin", cache: "no-store", headers: { "Accept": "application/json" } })
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (data) {
          if (res.status === 401) {
            var err = new Error("auth");
            err.status = 401;
            throw err;
          }
          if (!res.ok) {
            var e2 = new Error((data && data.error) || ("HTTP " + res.status));
            e2.status = res.status;
            throw e2;
          }
          return data;
        });
      });
  }
  function postJSON(url, body) {
    return fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify(body || {})
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok || !data.ok) throw new Error((data && data.error) || "درخواست ناموفق بود");
        return data;
      });
    });
  }

  /* ---------------- auth ---------------- */
  function showLogin(info) {
    var app = $("appMain");
    if (app) app.hidden = true;
    var login = $("viewLogin");
    if (login) login.classList.add("active");
    var nav = $("bottomNav");
    if (nav) nav.hidden = true;
    var btn = $("logoutBtn");
    if (btn) btn.hidden = true;
    var gw = $("gsiWrap");
    if (gw && !(info && info.google_enabled && info.client_id)) gw.hidden = true;
    var gh = $("githubBtn");
    if (gh && info && info.github_enabled === false) gh.hidden = true;
    var cf = $("cfBtn");
    if (cf && info && info.cloudflare_access_enabled === false) cf.hidden = true;
    var sf = $("simpleForm");
    if (sf && info && info.simple_auth_enabled === false) sf.hidden = true;
    var tf = $("tokenForm");
    if (tf && info && info.admin_token_enabled === false) tf.hidden = true;
    if (info && info.google_enabled && info.client_id) loadGsi(info.client_id);
  }
  function loadGsi(clientId) {
    if (S.googleLoaded) { initGsi(clientId); return; }
    S.googleLoaded = true;
    var sc = document.createElement("script");
    sc.src = "https://accounts.google.com/gsi/client";
    sc.async = true;
    sc.defer = true;
    sc.onload = function () { initGsi(clientId); };
    sc.onerror = function () { setText("authStatus", "بارگذاری ورود گوگل ناموفق بود."); };
    document.head.appendChild(sc);
  }
  function initGsi(clientId) {
    if (!window.google || !google.accounts || !google.accounts.id) {
      setText("authStatus", "ورود گوگل در دسترس نیست.");
      return;
    }
    google.accounts.id.initialize({
      client_id: clientId, auto_select: false, cancel_on_tap_outside: true, ux_mode: "popup",
      callback: function (resp) {
        if (!resp || !resp.credential) return;
        setText("authStatus", "در حال ورود…");
        postJSON("/api/auth/google", { credential: resp.credential }).then(function () {
          window.location.reload();
        }).catch(function (e) { setText("authStatus", e.message || "ورود ناموفق بود."); });
      }
    });
    var wrap = $("gsiWrap");
    if (wrap) {
      wrap.replaceChildren();
      google.accounts.id.renderButton(wrap, {
        type: "standard", theme: "filled_black", size: "large",
        text: "signin_with", shape: "pill", locale: "fa", width: 240
      });
    }
  }
  function bindLoginOnce() {
    if (S.booted) return;
    S.booted = true;
    var sf = $("simpleForm");
    if (sf) sf.addEventListener("submit", function (ev) {
      ev.preventDefault();
      setText("authStatus", "در حال ورود…");
      postJSON("/api/auth/login", { username: ($("username") || {}).value || "", password: ($("password") || {}).value || "" })
        .then(function () { window.location.reload(); })
        .catch(function (e) { setText("authStatus", e.message || "ورود ناموفق بود."); });
    });
    var tf = $("tokenForm");
    if (tf) tf.addEventListener("submit", function (ev) {
      ev.preventDefault();
      setText("authStatus", "در حال ورود…");
      postJSON("/api/auth/token", { token: ($("adminToken") || {}).value || "" })
        .then(function () { window.location.reload(); })
        .catch(function (e) { setText("authStatus", e.message || "ورود ناموفق بود."); });
    });
    var gh = $("githubBtn");
    if (gh) gh.addEventListener("click", function () { window.location.assign("/api/auth/github"); });
    var cf = $("cfBtn");
    if (cf) cf.addEventListener("click", function () { window.location.assign("/api/auth/cf"); });
    var logout = $("logoutBtn");
    if (logout) logout.addEventListener("click", function () {
      fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" })
        .then(function () { window.location.reload(); })
        .catch(function () { window.location.reload(); });
    });
    document.querySelectorAll("#bottomNav [data-tab]").forEach(function (b) {
      b.addEventListener("click", function () { showView(b.getAttribute("data-tab")); });
    });
    document.querySelectorAll("[data-go]").forEach(function (b) {
      b.addEventListener("click", function () { showView(b.getAttribute("data-go")); });
    });
    var refresh = $("rRefresh");
    if (refresh) refresh.addEventListener("click", function () { loadAll(true); });
  }
  function enterApp(user) {
    bindLoginOnce();
    var login = $("viewLogin");
    if (login) login.classList.remove("active");
    var app = $("appMain");
    if (app) app.hidden = false;
    var nav = $("bottomNav");
    if (nav) nav.hidden = false;
    var logout = $("logoutBtn");
    if (logout) logout.hidden = false;
    var role = (user && (user.role_label || user.role)) || MISSING;
    setText("roleLabel", role);
    showView("home");
    loadAll();
    if (!S.timer) S.timer = setInterval(function () { loadAll(); }, 15000);
  }
  function showView(name) {
    var map = { home: "viewHome", positions: "viewPositions", tech: "viewTech", news: "viewNews", reports: "viewReports" };
    Object.keys(map).forEach(function (key) {
      var node = $(map[key]);
      if (node) node.classList.toggle("active", key === name);
    });
    document.querySelectorAll("#bottomNav [data-tab]").forEach(function (b) {
      b.classList.toggle("active", b.getAttribute("data-tab") === name);
    });
  }

  /* ---------------- data loading ---------------- */
  var URLS = ["/api/overview", "/api/positions", "/api/techniques", "/api/news",
              "/api/accounting", "/api/accounting/reconcile"];
  function loadAll(manual) {
    if (S.loading) return;
    S.loading = true;
    var jobs = URLS.map(function (url) {
      return getJSON(url).then(function (data) {
        return { ok: true, data: data };
      }).catch(function (err) {
        return { ok: false, error: err && err.message ? err.message : "خطا", status: err && err.status };
      });
    });
    Promise.all(jobs).then(function (results) {
      var byUrl = {};
      URLS.forEach(function (url, i) { byUrl[url] = results[i]; });
      S.data = byUrl;
      var authFailed = results.some(function (r) { return r.status === 401; });
      var pill = $("ecgPill");
      if (authFailed) {
        if (pill) { pill.className = "ecg bad"; pill.textContent = "نیاز به ورود"; }
        fetch("/api/session", { credentials: "same-origin", cache: "no-store" })
          .then(function (r) { return r.json(); })
          .then(function (info) { showLogin(info || {}); })
          .catch(function () { showLogin({}); });
        return;
      }
      if (pill) {
        var anyOk = results.some(function (r) { return r.ok; });
        pill.className = "ecg " + (anyOk ? "ok" : "bad");
        pill.textContent = anyOk ? "متصل" : "قطع";
      }
      renderAll();
      if (manual) toast("داده‌های زنده تازه شد.");
    }).catch(function () {
      var pill = $("ecgPill");
      if (pill) { pill.className = "ecg bad"; pill.textContent = "خطا"; }
      renderAll();
    }).finally(function () { S.loading = false; });
  }
  function okData(url) {
    var r = S.data[url];
    return r && r.ok && r.data ? r.data : null;
  }

  /* ---------------- home ---------------- */
  function findTechnique(o, items) {
    var code = null;
    var c = o.cycle || {};
    if (c.proposal && c.proposal.technique_id) code = c.proposal.technique_id;
    if (!code && c.order && c.order.technique_id) code = c.order.technique_id;
    if (!code) {
      var recent = (o.journal && o.journal.recent) || [];
      for (var i = recent.length - 1; i >= 0; i--) {
        var pl = recent[i].payload;
        if (typeof pl === "string") { try { pl = JSON.parse(pl); } catch (e) { pl = null; } }
        if (pl && pl.technique_id) { code = pl.technique_id; break; }
      }
    }
    if (!code) return null;
    var name = null;
    (items || []).forEach(function (t) {
      if (String(t.code || "").toUpperCase() === String(code).toUpperCase()) name = t.name || null;
    });
    return name ? code + " · " + name : String(code);
  }
  function positionCard(pos, markFresh) {
    var card = el("article", "glass position-card");
    var head = el("div", "pos-head");
    var left = el("div");
    left.appendChild(el("div", "pos-symbol", pos.symbol || MISSING));
    left.appendChild(el("div", "pos-side", "سمت: " + sideFa(pos.side) + " · اندازه: " + fa(pos.size != null ? pos.size : pos.qty, 6)));
    var pnl = pos.unrealized;
    var pnlNode = el("b", "pos-pnl " + tone(markFresh ? pnl : null), markFresh ? money(pnl, true) : MISSING);
    head.appendChild(left);
    head.appendChild(pnlNode);
    card.appendChild(head);
    var grid = el("div", "pos-grid");
    function cell(label, value) {
      var d = el("div");
      d.appendChild(el("small", null, label));
      d.appendChild(el("b", "latin", value));
      grid.appendChild(d);
    }
    cell("ورود", fa(pos.entry, 6));
    cell("قیمت نشان", markFresh ? fa(pos.mark, 6) : MISSING);
    cell("حد ضرر", pos.stop != null ? fa(pos.stop, 6) : MISSING);
    cell("حد سود", pos.target != null ? fa(pos.target, 6) : MISSING);
    cell("باز شده", pos.opened_at ? timeFa(Date.parse(pos.opened_at) / 1000) : MISSING);
    cell("نماد", pos.symbol || MISSING);
    card.appendChild(grid);
    return card;
  }
  function renderHome() {
    var o = okData("/api/overview");
    var p = okData("/api/positions");
    var tech = okData("/api/techniques");
    var acc = o && o.account ? o.account : {};
    var risk = o && o.risk ? o.risk : {};
    var limits = risk.limits || {};
    var usage = risk.usage || {};
    var cur = risk.current || {};
    var engine = o && o.engine ? o.engine : {};
    var eq = num(acc.equity);
    setText("mEquity", money(eq));
    var start = num(acc.start_of_day);
    var daily = (eq !== null && start !== null) ? eq - start : pick(usage.daily_pnl, cur.daily_pnl);
    var dailyNode = $("mDailyPnl");
    if (dailyNode) {
      dailyNode.textContent = "سود روز: " + (daily === null ? MISSING : money(daily, true));
      dailyNode.className = "delta " + tone(daily);
    }
    setText("mUpdated", "آخرین به‌روزرسانی: " + (o ? timeFa(o.generated_at) : MISSING));
    var dd = pick(usage.drawdown_pct, cur.drawdown_pct);
    if (dd === null) {
      var peak = num(acc.peak);
      if (peak !== null && eq !== null && peak > 0) dd = Math.max(0, (peak - eq) / peak);
    }
    setText("mDrawdown", pct(dd));
    var engineText = MISSING;
    if (engine.available === true) {
      engineText = (engine.fresh !== false && !engine.last_error && !engine.feed_stale) ? "فعال" : "خطا / کهنه";
    } else if (engine.available === false) {
      engineText = "در دسترس نیست";
    }
    setText("mEngineStatus", engineText);
    var cycleTs = pick(engine.last_cycle_at, o && o.cycle ? o.cycle.at : null);
    setText("mLastCycle", timeFa(cycleTs));
    var riskPerTrade = pick(limits.risk_per_trade, limits.risk_per_trade_pct);
    setText("mRiskPerTrade", pct(riskPerTrade));
    var techName = o ? findTechnique(o, (tech && tech.techniques) || []) : null;
    setText("mActiveTech", techName || MISSING);
    var posList = p && Array.isArray(p.positions) ? p.positions : null;
    setText("mOpenCount", posList ? intFa(posList.length) : MISSING);
    var openBox = $("mOpenPos");
    if (openBox) {
      clear(openBox);
      if (!posList) {
        openBox.appendChild(el("p", "muted", p ? "پوزیشن‌ها در دسترس نیستند." : "دریافت پوزیشن‌ها ناموفق بود."));
      } else if (!posList.length) {
        openBox.appendChild(el("p", "muted", "پوزیشن بازی وجود ندارد."));
      } else {
        var pos = posList[0];
        openBox.appendChild(el("div", "pos-symbol", pos.symbol || MISSING));
        openBox.appendChild(el("div", "pos-side", sideFa(pos.side) + " · اندازه " + fa(pos.size != null ? pos.size : pos.qty, 6)));
        var pnl = p.mark_fresh && isNum(pos.unrealized) ? pos.unrealized : null;
        openBox.appendChild(el("b", "pos-pnl " + tone(pnl), pnl === null ? MISSING : money(pnl, true)));
      }
    }
  }

  /* ---------------- positions ---------------- */
  function renderPositions() {
    var p = okData("/api/positions");
    var root = $("mPositionsList");
    var total = $("mTotalUnrealized");
    var count = $("mPosCount");
    clear(root);
    if (!p) {
      setText("mPosCount", MISSING);
      setText("mTotalUnrealized", MISSING);
      root.appendChild(el("article", "glass position-card", "دریافت پوزیشن‌ها ناموفق بود."));
      return;
    }
    var list = Array.isArray(p.positions) ? p.positions : [];
    if (count) count.textContent = intFa(list.length);
    if (!list.length) {
      root.appendChild(el("article", "glass position-card", "پوزیشن بازی وجود ندارد."));
      if (total) total.textContent = money(0);
      return;
    }
    var sum = 0;
    var allFresh = true;
    list.forEach(function (pos) {
      root.appendChild(positionCard(pos, !!p.mark_fresh));
      if (p.mark_fresh && isNum(pos.unrealized)) sum += pos.unrealized;
      else allFresh = false;
    });
    if (total) total.textContent = allFresh ? money(sum, true) : MISSING;
  }

  /* ---------------- techniques ---------------- */
  function renderTechniques() {
    var t = okData("/api/techniques");
    var root = $("mTechList");
    clear(root);
    if (!t) {
      setText("mTechCount", MISSING);
      root.appendChild(el("article", "glass tech-card", "دریافت تکنیک‌ها ناموفق بود."));
      return;
    }
    var items = Array.isArray(t.techniques) ? t.techniques : [];
    setText("mTechCount", intFa(items.length));
    if (!items.length) {
      root.appendChild(el("article", "glass tech-card", "تکنیکی در بانک موجود نیست."));
      return;
    }
    items.forEach(function (item) {
      var card = el("article", "glass tech-card");
      card.appendChild(el("div", "tech-code", item.code || MISSING));
      card.appendChild(el("div", "tech-name", item.name || MISSING));
      card.appendChild(el("div", "tech-meta",
        "بازار: " + (item.market || MISSING) + " · تایم‌فریم: " + (item.timeframe || MISSING) +
        " · سطح: " + (item.level || MISSING) + " · وضعیت: " + (item.status || MISSING)));
      var sc = typeof item.score === "number" ? item.score : 0;
      var scoreEl = el("div", "tech-meta", "امتیاز: " + (sc > 0 ? "+" : "") + sc + " · " + (item.score_status_fa || "آزمایش‌نشده"));
      card.appendChild(scoreEl);
      root.appendChild(card);
    });
  }

  /* ---------------- news ---------------- */
  function renderNews() {
    var n = okData("/api/news");
    var root = $("mNewsList");
    clear(root);
    if (!n) {
      setText("mNewsCount", MISSING);
      root.appendChild(el("article", "glass news-item", "دریافت اخبار ناموفق بود."));
      return;
    }
    var items = Array.isArray(n.items) ? n.items : [];
    setText("mNewsCount", intFa(items.length));
    if (!items.length) {
      root.appendChild(el("article", "glass news-item", "فعلاً خبری از سرور دریافت نشد."));
      return;
    }
    items.slice().reverse().forEach(function (item) {
      var card = el("article", "glass news-item");
      card.appendChild(el("b", null, item.title || "خبر بدون عنوان"));
      if (item.source) card.appendChild(el("small", null, item.source));
      if (item.summary) card.appendChild(el("p", null, item.summary));
      root.appendChild(card);
    });
  }

  /* ---------------- reports / guide ---------------- */
  function renderReports() {
    var o = okData("/api/overview");
    var accData = okData("/api/accounting");
    var recData = okData("/api/accounting/reconcile");
    var risk = o && o.risk ? o.risk : {};
    var limits = risk.limits || {};
    var usage = risk.usage || {};
    var cur = risk.current || {};
    var acc = o && o.account ? o.account : {};
    var eq = num(acc.equity);
    var start = num(acc.start_of_day);
    var daily = pick(usage.daily_loss_pct, cur.daily_loss_pct);
    if (daily === null && eq !== null && start !== null && start > 0) daily = Math.max(0, (start - eq) / start);
    setText("rRiskPerTrade", pct(pick(limits.risk_per_trade, limits.risk_per_trade_pct)));
    setText("rDailyLoss", pct(daily));
    var dd = pick(usage.drawdown_pct, cur.drawdown_pct);
    if (dd === null) {
      var peak = num(acc.peak);
      if (peak !== null && eq !== null && peak > 0) dd = Math.max(0, (peak - eq) / peak);
    }
    setText("rDrawdown", pct(dd));
    var today = pick(usage.trades_today, cur.trades_today);
    var maxT = pick(limits.max_trades_per_day, limits.max_trades_day, cur.max_trades_day);
    setText("rTradesToday", today === null ? MISSING : (fa(today, 0) + (maxT === null ? "" : " / " + fa(maxT, 0))));

    var rec = recData || (accData && accData.reconciliation) || null;
    function setTag(id, check) {
      var n = $(id);
      if (!n) return;
      if (!check) { n.textContent = MISSING; n.className = "tag missing"; return; }
      n.textContent = check.tag || MISSING;
      n.className = "tag " + (check.status || "missing");
    }
    var eqChk = rec && rec.equity ? rec.equity : null;
    var pnlChk = rec && rec.pnl ? rec.pnl : null;
    setText("rEquityA", eqChk ? money(eqChk.source_a) : MISSING);
    setText("rEquityB", eqChk ? money(eqChk.source_b) : MISSING);
    setText("rEquityDiff", eqChk ? money(eqChk.difference, true) : MISSING);
    setTag("rEquityTag", eqChk);
    setText("rPnlA", pnlChk ? money(pnlChk.source_a, true) : MISSING);
    setText("rPnlB", pnlChk ? money(pnlChk.source_b, true) : MISSING);
    setText("rPnlDiff", pnlChk ? money(pnlChk.difference, true) : MISSING);
    setTag("rPnlTag", pnlChk);
    var diag = rec && rec.diagnostics ? rec.diagnostics : null;
    setText("rExplanation", diag && diag.explanation ? diag.explanation : (rec ? "برای توضیح اختلاف داده کافی موجود نیست." : "داده حسابداری در دسترس نیست."));

    var jRoot = $("mJournal");
    clear(jRoot);
    var recent = (o && o.journal && Array.isArray(o.journal.recent)) ? o.journal.recent : [];
    if (!recent.length) {
      jRoot.appendChild(el("p", "muted", "رویدادی در ژورنال ثبت نشده است."));
    } else {
      recent.slice().reverse().slice(0, 10).forEach(function (entry) {
        var row = el("div", "recon-row");
        var payload = entry.payload;
        if (typeof payload === "string") { try { payload = JSON.parse(payload); } catch (e) { payload = null; } }
        var summary = entry.kind === "order" && payload && payload.symbol
          ? (payload.symbol + " · " + sideFa(payload.side))
          : (entry.hash ? String(entry.hash).slice(0, 10) : "");
        row.appendChild(el("span", null, (KIND[entry.kind] || entry.kind || "رویداد") + " #" + intFa(entry.index)));
        row.appendChild(el("b", "ltr", summary || MISSING));
        jRoot.appendChild(row);
      });
    }
  }
  function renderAll() {
    renderHome();
    renderPositions();
    renderTechniques();
    renderNews();
    renderReports();
  }

  function boot() {
    bindLoginOnce();
    getJSON("/api/session").then(function (info) {
      if (info && info.authenticated && info.user) {
        enterApp(info.user);
      } else {
        showLogin(info || {});
      }
    }).catch(function () {
      showLogin({});
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
