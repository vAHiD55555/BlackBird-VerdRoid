/* BlackBird desktop dashboard live wiring patch.
   Runs after app.js: fills the account card from /api/overview + /api/positions
   and replaces any zero shown only because a field was missing with نامشخص. */
(function () {
  "use strict";
  var MISSING = "نامشخص";
  var S = { overview: null, positions: null, timer: null, patchTimer: null };
  var faNum = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 2 });
  var faInt = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 0 });

  function $(id) { return document.getElementById(id); }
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
  function fa(v) { var n = num(v); return n === null ? MISSING : faNum.format(n); }
  function int(v) { var n = num(v); return n === null ? MISSING : faInt.format(n); }
  function pct(v) { var n = num(v); return n === null ? MISSING : fa(n * 100) + "٪"; }
  function usdt(v) { var n = num(v); return n === null ? MISSING : fa(n) + " USDT"; }
  function fractionText(a, b) {
    var na = num(a), nb = num(b);
    if (na === null) return MISSING;
    return int(na) + (nb === null ? "" : " از " + int(nb));
  }
  function sourceLabel(source) {
    if (source === "synthetic-paper") return "شبیه‌سازی (Paper)";
    if (source === "live-public") return "زندهٔ عمومی (Paper)";
    if (source === "engine") return "موتور Paper";
    if (source === "no-data") return "در دسترس نیست";
    return source ? String(source) : MISSING;
  }
  function setText(id, value) {
    var n = $(id);
    if (n) n.textContent = value;
  }
  function replaceTag(node, tag, cls, text) {
    if (!node) return;
    var out = document.createElement(tag);
    out.className = cls;
    out.textContent = text;
    node.replaceWith(out);
    return out;
  }
  function make(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  function ensureAccountCard() {
    var existing = $("accountPreview");
    if (existing) return $("accountBody");
    var preview = $("journalPreview");
    if (!preview || !preview.parentNode) return null;
    var card = make("article", "card card-pad-lg searchable mt-14");
    card.id = "accountPreview";
    var head = make("div", "card-head");
    var copy = make("div");
    copy.appendChild(make("h3", "card-title", "حساب Paper"));
    copy.appendChild(make("p", "card-sub", "از وضعیت زندهٔ حساب و پوزیشن‌های باز"));
    head.appendChild(copy);
    var link = make("a", "btn btn-sm btn-quiet", "حسابداری کامل");
    link.href = "/accounting";
    head.appendChild(link);
    card.appendChild(head);
    var body = make("div", "kv");
    body.id = "accountBody";
    card.appendChild(body);
    preview.parentNode.insertBefore(card, preview.nextSibling);
    return body;
  }
  function kvRow(key, value) {
    var row = make("div", "kv-row");
    row.appendChild(make("span", "kv-key", key));
    row.appendChild(make("span", "kv-val", value));
    return row;
  }
  function renderAccount() {
    var body = ensureAccountCard();
    if (!body) return;
    var o = S.overview || {};
    var a = o.account || {};
    var p = S.positions;
    var openText = MISSING;
    if (p && Array.isArray(p.positions)) {
      openText = p.positions.length
        ? p.positions.map(function (pos) {
            return (pos.symbol || MISSING) + " · " + (pos.side === "buy" ? "لانگ" : pos.side === "sell" ? "شورت" : (pos.side || MISSING)) +
              " · اندازه " + fa(pos.size != null ? pos.size : pos.qty);
          }).join(" | ")
        : "بدون پوزیشن باز";
    }
    var pairs = [
      ["موجودی اولیه", usdt(a.initial_balance)],
      ["نقد آزاد", usdt(a.cash)],
      ["سود/زیان محقق‌شده", usdt(a.realized_pnl)],
      ["کارمزد کل", usdt(a.fees)],
      ["معاملات بسته‌شده", fractionText(a.trades, null)],
      ["برد", fractionText(a.wins, null)],
      ["پوزیشن باز", openText],
      ["سرمایه", usdt(a.equity)]
    ];
    body.replaceChildren();
    pairs.forEach(function (pair) { body.appendChild(kvRow(pair[0], pair[1])); });
  }

  function normalized(data) {
    var raw = data.risk || {};
    var lim = raw.limits || {};
    var use = raw.usage || {};
    var acc = data.account || {};
    var eq = num(acc.equity), start = num(acc.start_of_day), peak = num(acc.peak);
    var daily = pick(use.daily_loss_pct);
    if (daily === null && eq !== null && start !== null && start > 0) daily = Math.max(0, (start - eq) / start);
    var dd = pick(use.drawdown_pct);
    if (dd === null && eq !== null && peak !== null && peak > 0) dd = Math.max(0, (peak - eq) / peak);
    return {
      limits: {
        daily_loss_pct: pick(lim.daily_loss_pct),
        drawdown_pct: pick(lim.drawdown_pct),
        risk_per_trade: pick(lim.risk_per_trade),
        max_position_fraction: pick(lim.max_position_fraction),
        max_trades_per_day: pick(lim.max_trades_per_day),
        max_consecutive_losses: pick(lim.max_consecutive_losses),
        cooldown_sec: pick(lim.cooldown_sec),
        min_notional_usd: pick(lim.min_notional_usd),
        max_symbol_exposure_pct: pick(lim.max_symbol_exposure_pct),
        max_net_exposure_pct: pick(lim.max_net_exposure_pct)
      },
      usage: {
        daily_loss_pct: daily,
        drawdown_pct: dd,
        headroom_daily_pct: pick(use.headroom_daily_pct),
        headroom_drawdown_pct: pick(use.headroom_drawdown_pct),
        trades_today: pick(use.trades_today),
        consecutive_losses: pick(use.consecutive_losses),
        cooldown_remaining_sec: pick(use.cooldown_remaining_sec),
        cooldown_ok: use.cooldown_ok
      }
    };
  }

  function patchRiskTable(limits, usage) {
    var body = $("riskTableBody");
    if (!body) return;
    function ratio(a, b) { return (a !== null && b !== null && b > 0) ? a / b : null; }
    var rows = [
      ["سقف ضرر روزانه", pct(limits.daily_loss_pct), ratio(usage.daily_loss_pct, limits.daily_loss_pct)],
      ["Kill Switch (دراوداون)", pct(limits.drawdown_pct), ratio(usage.drawdown_pct, limits.drawdown_pct)],
      ["سقف معاملات روز", int(limits.max_trades_per_day), ratio(usage.trades_today, limits.max_trades_per_day)],
      ["باخت متوالی مجاز", int(limits.max_consecutive_losses), ratio(usage.consecutive_losses, limits.max_consecutive_losses)],
      ["کول‌داون پس از باخت", limits.cooldown_sec === null ? MISSING : int(limits.cooldown_sec) + " ثانیه", null],
      ["ریسک هر معامله", pct(limits.risk_per_trade), null],
      ["سقف هر پوزیشن", pct(limits.max_position_fraction), null],
      ["سقف هر نماد", pct(limits.max_symbol_exposure_pct), null],
      ["سقف خالص", pct(limits.max_net_exposure_pct), null],
      ["حداقل اندازهٔ سفارش", limits.min_notional_usd === null ? MISSING : "$" + fa(limits.min_notional_usd), null]
    ];
    body.replaceChildren();
    rows.forEach(function (row) {
      var tr = make("tr");
      tr.appendChild(make("td", null, row[0]));
      tr.appendChild(make("td", "num", row[1]));
      var statusText = MISSING, cls = "pill";
      if (row[1] !== MISSING) {
        if (row[2] === null) { statusText = "فعال"; cls = "pill pill-ok"; }
        else if (row[2] >= 0.85) { statusText = "در آستانه"; cls = "pill pill-bad"; }
        else if (row[2] >= 0.6) { statusText = "هشدار"; cls = "pill pill-warn"; }
        else { statusText = "فعال"; cls = "pill pill-ok"; }
      }
      var td = make("td");
      td.appendChild(make("span", cls, statusText));
      tr.appendChild(td);
      body.appendChild(tr);
    });
  }

  function patchDom() {
    var data = S.overview;
    if (!data) return;
    var n = normalized(data);
    var limits = n.limits, usage = n.usage;
    var account = data.account || {};
    var market = data.market || {};

    // market rows: replace app.js's silent 0 for missing price/VWAP/trend/source.
    var mBody = $("marketBody");
    if (mBody) {
      var values = {
        "نماد": market.symbol || MISSING,
        "قیمت": usdt(market.price),
        "VWAP": usdt(market.vwap),
        "روند": market.trend === "up" ? "صعودی" : market.trend === "down" ? "نزولی" : market.trend === "range" ? "رِنج" : MISSING,
        "منبع": sourceLabel(market.source)
      };
      Array.prototype.forEach.call(mBody.querySelectorAll(".kv-row"), function (row) {
        var k = row.querySelector(".kv-key");
        var v = row.querySelector(".kv-val");
        if (k && v && Object.prototype.hasOwnProperty.call(values, k.textContent)) {
          v.textContent = values[k.textContent];
        }
      });
      setText("marketSub", "منبع داده: " + sourceLabel(market.source));
    }
    var stale = $("marketStale");
    if (stale) {
      stale.className = "pill " + (market.stale === true ? "pill-warn" : market.stale === false ? "pill-ok" : "");
      stale.textContent = market.stale === true ? "داده کهنه" : market.stale === false ? "تازه" : MISSING;
    }

    // hero + KPI values with missing-aware text
    if (usage.daily_loss_pct === null || limits.daily_loss_pct === null) {
      setText("heroRiskText", MISSING);
    } else {
      setText("heroRiskText", pct(usage.daily_loss_pct) + " از " + pct(limits.daily_loss_pct));
    }
    if (account.equity === null || account.equity === undefined || account.start_of_day === null || account.start_of_day === undefined) {
      var delta = $("heroDelta");
      if (delta) { delta.className = "hero-delta"; delta.textContent = MISSING; }
    }
    if (account.halted === null || account.halted === undefined) {
      var hp = $("heroHalt");
      if (hp) { hp.className = "pill"; hp.textContent = "موتور: نامشخص"; }
      setText("kpiState", MISSING);
      setText("kpiStateFoot", MISSING);
      var st = $("stripStatus");
      if (st) { st.className = "pill pill-live"; st.textContent = MISSING; }
    }
    setText("kpiDay", pct(usage.daily_loss_pct));
    setText("kpiDayFoot", limits.daily_loss_pct === null ? MISSING
      : "سقف " + pct(limits.daily_loss_pct) + " · باقی‌مانده " + pct(usage.headroom_daily_pct));
    setText("kpiDd", pct(usage.drawdown_pct));
    setText("kpiDdFoot", limits.drawdown_pct === null ? MISSING : "Kill Switch در " + pct(limits.drawdown_pct));
    setText("kpiTrades", int(usage.trades_today));
    setText("kpiTradesFoot", limits.max_trades_per_day === null ? MISSING : "سقف روزانه " + int(limits.max_trades_per_day));

    setText("meterDayUsed", pct(usage.daily_loss_pct));
    setText("meterDayLimit", "سقف " + pct(limits.daily_loss_pct));
    setText("meterDdUsed", pct(usage.drawdown_pct));
    setText("meterDdLimit", "سقف " + pct(limits.drawdown_pct));

    var dayRatio = (usage.daily_loss_pct !== null && limits.daily_loss_pct > 0) ? usage.daily_loss_pct / limits.daily_loss_pct : null;
    var ddRatio = (usage.drawdown_pct !== null && limits.drawdown_pct > 0) ? usage.drawdown_pct / limits.drawdown_pct : null;
    var dayPill = $("riskDayPill");
    if (dayPill) {
      dayPill.className = "pill " + (dayRatio === null ? "" : dayRatio >= 0.85 ? "pill-bad" : dayRatio >= 0.6 ? "pill-warn" : "pill-ok");
      dayPill.textContent = dayRatio === null ? MISSING : dayRatio >= 0.85 ? "نزدیک توقف" : dayRatio >= 0.6 ? "هشدار" : "سالم";
    }
    var ddPill = $("riskDdPill");
    if (ddPill) {
      ddPill.className = "pill " + (ddRatio === null ? "" : ddRatio >= 0.85 ? "pill-bad" : ddRatio >= 0.6 ? "pill-warn" : "pill-ok");
      ddPill.textContent = ddRatio === null ? MISSING : ddRatio >= 0.85 ? "نزدیک Kill Switch" : ddRatio >= 0.6 ? "هشدار" : "سالم";
    }
    var streak = $("riskStreakPill");
    if (streak) {
      var lossRatio = (usage.consecutive_losses !== null && limits.max_consecutive_losses > 0) ? usage.consecutive_losses / limits.max_consecutive_losses : null;
      streak.className = "pill " + (lossRatio === null ? "" : lossRatio >= 1 ? "pill-bad" : "");
      streak.textContent = num(usage.cooldown_remaining_sec) > 0 || usage.cooldown_ok === false ? "کول‌داون" : (usage.cooldown_ok === true || lossRatio !== null ? "عادی" : MISSING);
    }
    var streakBody = $("riskStreakBody");
    if (streakBody) {
      var pairs = [
        ["باخت متوالی", fractionText(usage.consecutive_losses, limits.max_consecutive_losses)],
        ["کول‌داون", num(usage.cooldown_remaining_sec) > 0 ? int(usage.cooldown_remaining_sec) + " ثانیه" : (usage.cooldown_ok === false ? "فعال" : usage.cooldown_ok === true ? "ندارد" : MISSING)],
        ["معاملات امروز", fractionText(usage.trades_today, limits.max_trades_per_day)]
      ];
      streakBody.replaceChildren();
      pairs.forEach(function (pair) { streakBody.appendChild(kvRow(pair[0], pair[1])); });
    }
    patchRiskTable(limits, usage);
    renderAccount();
  }

  function getJSON(url) {
    return fetch(url, { credentials: "same-origin", cache: "no-store", headers: { "Accept": "application/json" } })
      .then(function (res) { if (!res.ok) throw new Error("HTTP " + res.status); return res.json(); });
  }
  function load() {
    var pO = getJSON("/api/overview").catch(function () { return null; });
    var pP = getJSON("/api/positions").catch(function () { return null; });
    Promise.all([pO, pP]).then(function (res) {
      if (res[0]) S.overview = res[0];
      S.positions = res[1];
      patchDom();
    });
  }
  load();
  S.timer = setInterval(load, 12000);
  S.patchTimer = setInterval(patchDom, 2500);
})();
