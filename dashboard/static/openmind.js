/* Open Mind panel — dependency-free, text nodes only, same-origin fetch. */
(function () {
  "use strict";

  var S = { data: null, draft: {}, dry: null, dryKey: null, busy: false };
  var faNum = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 2 });

  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) { n.className = cls; }
    if (text !== undefined && text !== null) { n.textContent = String(text); }
    return n;
  }
  function kv(pairs, parent) {
    var box = el("div", "kv");
    pairs.forEach(function (p) {
      var d = el("div");
      d.appendChild(el("dt", null, p[0]));
      d.appendChild(el("dd", null, p[1]));
      box.appendChild(d);
    });
    parent.appendChild(box);
    return box;
  }
  function pill(text, cls) {
    var p = el("span", "pill" + (cls ? " " + cls : ""));
    p.appendChild(document.createTextNode(text));
    return p;
  }
  function err(msg) {
    var n = $("omError");
    if (!msg) { n.hidden = true; n.textContent = ""; return; }
    n.hidden = false; n.textContent = msg;
  }
  function api(path, body) {
    var opts = { method: body ? "POST" : "GET", credentials: "same-origin",
      headers: { "Accept": "application/json" } };
    if (body) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    return fetch(path, opts).then(function (r) {
      return r.json().catch(function () { return { ok: false, error: "پاسخ نامعتبر (HTTP " + r.status + ")" }; })
        .then(function (j) { if (!r.ok && j.ok !== false) { j.ok = false; } return j; });
    });
  }

  function load() {
    err("");
    api("/api/openmind").then(function (j) {
      if (!j.ok) { err(j.error || "بارگذاری ناموفق"); return; }
      S.data = j;
      render();
    }).catch(function () { err("اتصال به سرور برقرار نشد"); });
  }

  function render() {
    var d = S.data;
    $("omMode").textContent = "حالت: " + (d.mode === "paper" ? "کاغذی (paper)" : d.mode);
    $("omMode").className = "pill pill-blue";
    $("omEnabled").textContent = d.enabled ? "موتور: فعال" : "موتور: غیرفعال (پیش‌فرض)";
    $("omEnabled").className = "pill " + (d.enabled ? "pill-ok" : "");
    var proven = d.proven_articles, total = proven + d.unproven_articles;
    $("omProofPill").textContent = "شاهد: " + faNum.format(proven) + " از " + faNum.format(total) + " مقاله";
    $("omProofPill").className = "pill " + (proven === total ? "pill-ok" : "pill-warn");
    renderArticles();
    renderLedger();
    renderMonitor();
    renderHistory();
    renderGate();
  }

  function renderArticles() {
    var box = $("omArticles");
    box.textContent = "";
    S.data.articles.forEach(function (a) {
      var card = el("article", "om-article");
      card.dataset.article = a.id;
      var head = el("div", "om-art-head");
      head.appendChild(el("span", "om-id", a.id));
      head.appendChild(el("h3", "om-art-title", a.title));
      head.appendChild(pill(a.proof.status === "proven" ? "اثبات‌شده" : "فقط در متن",
        a.proof.status === "proven" ? "pill-ok" : "pill-warn"));
      card.appendChild(head);
      card.appendChild(el("p", "om-statement", a.statement));
      card.appendChild(el("p", "om-enf", a.enforcement.module + " · " + a.enforcement.stage));

      var live = el("p", "om-live");
      live.dataset.live = a.id;
      card.appendChild(live);

      var grid = el("div", "om-params");
      a.parameters.forEach(function (p) {
        var wrap = el("div", "om-param" + (p.changed ? " is-changed" : ""));
        var id = "p_" + a.id + "_" + p.name;
        var lab = el("label", null, p.name);
        lab.setAttribute("for", id);
        wrap.appendChild(lab);
        var input = el("input");
        input.id = id;
        input.type = "number";
        input.value = String(p.value);
        input.min = String(p.min);
        input.max = String(p.max);
        input.step = p.type === "int" ? "1" : "0.0001";
        input.dataset.param = p.name;
        input.dataset.article = a.id;
        input.addEventListener("input", function () {
          onEdit(a.id, p, input, wrap);
        });
        wrap.appendChild(input);
        wrap.appendChild(el("span", "om-range", p.type + " · [" + p.min + ", " + p.max + "] · پیش‌فرض " + p.default));
        grid.appendChild(wrap);
      });
      card.appendChild(grid);

      if (a.clauses && a.clauses.length) {
        var ul = el("ul", "om-ledger om-ledger-sub");
        a.clauses.forEach(function (c) {
          var li = el("li");
          var left = el("span");
          left.appendChild(el("strong", null, c.id + " "));
          left.appendChild(document.createTextNode(c.text));
          li.appendChild(left);
          li.appendChild(pill(c.proof.status === "proven" ? "اثبات‌شده" : "بی‌شاهد",
            c.proof.status === "proven" ? "pill-ok" : "pill-warn"));
          ul.appendChild(li);
        });
        card.appendChild(ul);
      }
      box.appendChild(card);
    });
    updateLive();
  }

  function onEdit(articleId, p, input, wrap) {
    var v = Number(input.value);
    wrap.classList.toggle("is-changed", v !== p.value);
    if (!isFinite(v)) { return; }
    if (v < p.min || v > p.max) { input.style.borderColor = "var(--red)"; }
    else { input.style.borderColor = ""; }
    if (v === p.value) { delete S.draft[p.name]; } else { S.draft[p.name] = v; }
    var card = wrap.closest(".om-article");
    if (card) { card.classList.toggle("is-dirty", Object.keys(S.draft).length > 0); }
    S.dryKey = null;
    updateLive();
    renderGate();
  }

  function updateLive() {
    S.data.articles.forEach(function (a) {
      var node = document.querySelector('[data-live="' + a.id + '"]');
      if (!node) { return; }
      var parts = a.parameters.map(function (p) {
        var v = S.draft[p.name] !== undefined ? S.draft[p.name] : p.value;
        return p.name + "=" + v;
      });
      node.textContent = "بیان با اعداد فعلی: " + parts.join(" · ");
    });
  }

  function renderLedger() {
    var ul = $("omLedger");
    ul.textContent = "";
    S.data.proofs.articles.forEach(function (a) {
      var li = el("li");
      var left = el("span");
      left.appendChild(el("strong", null, a.id + " " + a.title + " "));
      var why = a.reason || (a.test_passed ? "آزمون " + a.test + " سبز است" : "در انتظار اجرای شاهد");
      left.appendChild(el("span", "om-why", why));
      li.appendChild(left);
      li.appendChild(pill(a.can_enable ? "اجازهٔ فعال‌سازی" : "قفل",
        a.can_enable ? "pill-ok" : "pill-bad"));
      ul.appendChild(li);
    });
    var sub = $("omClauseLedger");
    sub.textContent = "";
    var clauses = S.data.clauses || [];
    S.data.articles.forEach(function (a) { clauses = clauses.concat(a.clauses || []); });
    clauses.forEach(function (c) {
      var li = el("li");
      var left = el("span");
      left.appendChild(el("strong", null, c.id + " "));
      left.appendChild(document.createTextNode(c.text));
      li.appendChild(left);
      li.appendChild(pill(c.proof.status === "proven" ? "اثبات‌شده" : "بی‌شاهد",
        c.proof.status === "proven" ? "pill-ok" : "pill-warn"));
      sub.appendChild(li);
    });
  }

  function renderGate() {
    var d = S.data;
    var btn = $("omEnable"), dis = $("omDisable"), reason = $("omEnableReason");
    var fresh = S.dry && S.dryKey === JSON.stringify(payload());
    var dr = fresh ? S.dry : null;
    var why = "";
    if (!d.can_enable) { why = "شاهد سبز نیست: " + d.blocked_ids.join("، "); }
    else if (!dr) { why = "اول dry-run بگیرید؛ فعال‌سازی بدون آن ممکن نیست."; }
    else if (!dr.ok) { why = "dry-run ناموفق: " + (dr.error || "خطای نامشخص"); }
    else if (!dr.trades) { why = "dry-run هیچ معامله‌ای تولید نکرد."; }
    else if (dr.expectancy_r <= 0) { why = "انتظار dry-run منفی است (" + faNum.format(dr.expectancy_r) + "R)."; }
    else { why = ""; }
    reason.textContent = why || "همهٔ شرط‌ها سبز است: شاهد + dry-run مثبت.";
    btn.disabled = !!why;
    btn.hidden = d.enabled;
    dis.hidden = !d.enabled;
    $("omSave").disabled = !fresh;
  }

  function renderDry(r) {
    var card = $("omDryCard");
    card.hidden = false;
    var body = $("omDryBody");
    body.textContent = "";
    if (!r.ok) {
      $("omDryPill").textContent = "ناموفق";
      $("omDryPill").className = "pill pill-bad";
      $("omDrySub").textContent = r.error || "dry-run ناموفق";
      return;
    }
    $("omDryPill").textContent = "اجرا شد";
    $("omDryPill").className = "pill " + (r.expectancy_r > 0 ? "pill-ok" : "pill-warn");
    $("omDrySub").textContent = "کندل‌های بازپخش‌شده: " + faNum.format(r.bars) +
      " · هزینهٔ رفت‌وبرگشت " + faNum.format(r.cost_pct) + "٪";
    kv([
      ["معاملات", faNum.format(r.trades)],
      ["انتظار (R)", faNum.format(r.expectancy_r)],
      ["نرخ برد", faNum.format(r.win_rate_pct) + "٪"],
      ["حداکثر افت", faNum.format(r.max_drawdown_pct) + "٪"],
      ["لبه ÷ هزینه", faNum.format(r.edge_cost_ratio) + "×"],
      ["بازده", faNum.format(r.return_pct) + "٪"]
    ], body);
  }

  function renderMonitor() {
    var box = $("omMonitor");
    box.textContent = "";
    var m = S.data.monitor;
    var c = m.compliance;
    $("omMonitorAt").textContent = "پنجره: " + faNum.format(c.window_bars) + " کندل";

    var engine = el("article", "card card-pad-lg");
    engine.appendChild(el("h3", "card-title", "موتور و هزینه"));
    kv([
      ["وضعیت", m.enabled ? "فعال" : "غیرفعال"],
      ["نسخهٔ قانون", m.version],
      ["هزینهٔ market", faNum.format(m.engine.cost_market_pct) + "٪"],
      ["هزینهٔ maker", faNum.format(m.engine.cost_maker_pct) + "٪"],
      ["سیگنال‌های ارزیابی‌شده", faNum.format(c.evaluated)],
      ["پیشنهادها", faNum.format(c.proposals) + " (" + faNum.format(c.hit_rate_pct) + "٪)"]
    ], engine);
    box.appendChild(engine);

    var blocks = el("article", "card card-pad-lg");
    blocks.appendChild(el("h3", "card-title", "کجا و چرا مسدود شد"));
    var pairs = [];
    Object.keys(c.blocked || {}).forEach(function (k) {
      if (k === "evaluated" || k === "proposals" || k === "no_signal") { return; }
      var n = c.blocked[k];
      if (!n) { return; }
      pairs.push([(c.blocked_labels && c.blocked_labels[k]) || k, faNum.format(n)]);
    });
    if (!pairs.length) { pairs = [["مسدودسازی", "بدون رد در این پنجره"]]; }
    kv(pairs, blocks);
    box.appendChild(blocks);

    var risk = el("article", "card card-pad-lg");
    risk.appendChild(el("h3", "card-title", "ریسک و کلید کشنده"));
    var h = m.risk_headroom || {};
    var rp = [["کلید کشنده", h.halted ? "فعال — متوقف" : "آزاد"]];
    if (Object.keys(h).length) {
      rp.push(["سرمایه", faNum.format(h.equity) + " USDT"]);
      rp.push(["افت فعلی", faNum.format(h.drawdown_pct) + "٪"]);
      rp.push(["فضای دراوداون", faNum.format(h.drawdown_headroom_pct) + "٪"]);
      rp.push(["سقف ضرر روز", faNum.format(h.daily_headroom_pct) + "٪"]);
      rp.push(["معاملات امروز", faNum.format(h.trades_today)]);
      rp.push(["فضای معامله", faNum.format(h.trades_headroom)]);
    }
    kv(rp, risk);
    box.appendChild(risk);

    var drift = el("article", "card card-pad-lg");
    drift.appendChild(el("h3", "card-title", "تشخیص رانش"));
    var d = m.drift || { drifted: false, issues: [] };
    drift.appendChild(pill(d.drifted ? "کد از قانون جدا شده" : "کد و قانون هم‌راستا",
      d.drifted ? "pill-bad" : "pill-ok"));
    if (d.issues && d.issues.length) {
      var ul = el("ul", "om-ledger om-ledger-sub");
      d.issues.forEach(function (i) {
        var li = el("li");
        li.appendChild(el("span", null, (i.parameter || i.kind) + " — " + (i.detail || "")));
        ul.appendChild(li);
      });
      drift.appendChild(ul);
    }
    box.appendChild(drift);
  }

  function renderHistory() {
    var ul = $("omHistory");
    ul.textContent = "";
    var rows = S.data.history || [];
    if (!rows.length) {
      ul.appendChild(el("li", null, "هنوز نسخه‌ای ثبت نشده است."));
      return;
    }
    rows.forEach(function (h) {
      var li = el("li");
      li.appendChild(el("span", "om-num", "v" + h.version));
      li.appendChild(el("span", null, (h.kind || "") + " · " + (h.actor || "")));
      li.appendChild(el("span", "om-why", (h.dryrun && h.dryrun.trades !== null)
        ? "dry-run: " + faNum.format(h.dryrun.trades || 0) + " معامله، "
          + faNum.format(h.dryrun.expectancy_r || 0) + "R"
        : "بدون dry-run"));
      li.appendChild(el("span", "caption", h.ts || ""));
      var back = el("button", "btn btn-sm btn-quiet", "بازگشت به این نسخه");
      back.type = "button";
      back.addEventListener("click", function () { rollback(h.version); });
      li.appendChild(back);
      ul.appendChild(li);
    });
  }

  function busy(on) {
    S.busy = on;
    ["omDryrun", "omRunProofs"].forEach(function (id) {
      var b = $(id);
      if (b) { b.disabled = on; b.setAttribute("aria-busy", on ? "true" : "false"); }
    });
    if (!on && S.data) { renderGate(); }
  }

  // پارامترهای مؤثر = نسخهٔ ذخیرهشده + ویرایش‌های کاربر.
  // (پیش‌تر dry-run فقط «ویرایش‌ها» را می‌فرستاد و نسخهٔ ذخیره‌شده را نادیده می‌گرفت.)
  function payload() {
    var out = {};
    S.data.articles.forEach(function (a) {
      a.parameters.forEach(function (p) { if (p.value !== p.default) { out[p.name] = p.value; } });
    });
    Object.keys(S.draft).forEach(function (k) { out[k] = S.draft[k]; });
    return out;
  }

  function doDryrun() {
    if (S.busy) { return; }
    busy(true); err("");
    var body = payload();
    var key = JSON.stringify(body);
    api("/api/openmind/dryrun", { overrides: body }).then(function (j) {
      S.dry = j; S.dryKey = key;
      renderDry(j);
      renderGate();
    }).catch(function () { err("dry-run ناموفق بود"); })
      .then(function () { busy(false); renderGate(); });
  }

  function doSave() {
    if (S.busy || !S.dry || S.dryKey !== JSON.stringify(payload())) { return; }
    busy(true);
    api("/api/openmind/propose", { overrides: payload(), summary: "ویرایش از پنل" }).then(function (j) {
      if (!j.ok) { err(j.error || "ثبت ناموفق"); return; }
      S.draft = {}; S.dry = null; S.dryKey = null;
      load();
    }).catch(function () { err("ثبت ناموفق"); })
      .then(function () { busy(false); });
  }

  function doProofs() {
    if (S.busy) { return; }
    busy(true);
    $("omRunProofs").textContent = "در حال اجرا…";
    api("/api/openmind/proofs", {}).then(function (j) {
      if (!j.ok) { err(j.error || "اجرای شاهد ناموفق"); return; }
      load();
    }).catch(function () { err("اجرای شاهد ناموفق"); })
      .then(function () {
        $("omRunProofs").textContent = "اجرای شاهد";
        busy(false);
      });
  }

  function doEnable() {
    api("/api/openmind/enable", {}).then(function (j) {
      if (!j.ok) { err(j.error || "فعال‌سازی رد شد"); return; }
      load();
    });
  }

  function doDisable() {
    api("/api/openmind/disable", {}).then(function () { load(); });
  }

  function rollback(version) {
    api("/api/openmind/rollback", { version: version }).then(function (j) {
      if (!j.ok) { err(j.error || "بازگشت ناموفق"); return; }
      load();
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    $("omDryrun").addEventListener("click", doDryrun);
    $("omSave").addEventListener("click", doSave);
    $("omRunProofs").addEventListener("click", doProofs);
    $("omEnable").addEventListener("click", doEnable);
    $("omDisable").addEventListener("click", doDisable);
    load();
  });
})();
