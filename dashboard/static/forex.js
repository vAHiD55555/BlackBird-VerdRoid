/* BlackBird — dedicated Forex paper tab (Persian RTL, same style as dashboard).
   This block is independent from the main dashboard script. It reads only
   /api/forex/overview, which reads only the separate Forex paper files. */
(function () {
  "use strict";

  var faNum = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 2 });
  var faInt = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 0 });
  var REASON = {
    stop: "حد ضرر", target: "حد سود", time: "پایان زمان", halt: "توقف",
    partial: "بستن جزئی", signal: "سیگنال", stop_loss: "حد ضرر"
  };
  var WAIT = {
    forex_disabled: "خط فارکس خاموش است (BLACKBIRD_FOREX_ENABLED=0).",
    waiting_for_forex_symbol: "هنوز نماد فارکس تنظیم نشده است؛ خط فارکس در انتظار نماد فارکس است.",
    waiting_for_live_quote: "در انتظار مظنهٔ زندهٔ فارکس؛ هیچ عددی جعل نمی‌شود."
  };
  var QUALITY = {
    reference_real: "نرخ مرجع روزانه (reference) — قابل معاملهٔ زنده نیست",
    live_quote: "مظنهٔ زندهٔ شاخص (indicative live quote)",
    real: "مظنهٔ زندهٔ بازار (real)",
    synthetic_fallback: "دادهٔ ساختگی (فقط آزمایشی)",
    unavailable: "نامشخص"
  };
  function quality(v) { return QUALITY[v] || (v || "—"); }

  function $(id) { return document.getElementById(id); }
  function fa(v) { return faNum.format(Number(v) || 0); }
  function int(v) { return faInt.format(Number(v) || 0); }
  function pct(v) { return fa(Number(v) * 100) + "٪"; }
  function usd(v) { return fa(v) + " USD"; }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function setText(id, text) {
    var n = $(id);
    if (n) n.textContent = text;
  }
  function time(ts) {
    if (!ts) return "—";
    try {
      return new Date(ts * 1000).toLocaleTimeString("fa-IR", {
        hour: "2-digit", minute: "2-digit", second: "2-digit"
      });
    } catch (err) { return "—"; }
  }
  function side(v) {
    var s = String(v || "").toUpperCase();
    return s === "BUY" ? "خرید" : (s === "SELL" ? "فروش" : (s || "—"));
  }
  function reason(v) {
    var raw = String(v || "");
    return REASON[raw] || (raw || "—");
  }
  function row(key, value) {
    var wrap = el("div", "kv-row");
    wrap.appendChild(el("span", "kv-key", key));
    wrap.appendChild(el("span", "kv-val", value));
    return wrap;
  }
  function renderKV(root, pairs) {
    if (!root) return;
    root.replaceChildren();
    if (!pairs.length) {
      root.appendChild(el("p", "small", "داده‌ای برای نمایش نیست."));
      return;
    }
    pairs.forEach(function (p) { root.appendChild(row(p[0], p[1])); });
  }
  function setMeter(fillId, widthPct, wrapId) {
    var fill = $(fillId);
    if (fill) fill.style.width = Math.max(0, Math.min(100, widthPct)) + "%";
    var wrap = $(wrapId);
    if (wrap) {
      var r = widthPct / 100;
      wrap.classList.toggle("is-warn", r >= 0.6 && r < 0.85);
      wrap.classList.toggle("is-bad", r >= 0.85);
    }
  }

  var SECTION_HTML = [
    '<div class="section-head">',
    '  <div class="copy">',
    '    <p class="eyebrow">خط فارکس · فقط Paper</p>',
    '    <h2 class="h1" id="forexTitle">فارکس، بودجهٔ جدا.</h2>',
    '    <p class="body">خط فارکس فقط کاغذی است و بودجهٔ مستقل خود را دارد. داده‌ها فقط از دفتر کل، بروکر، ژورنال و اسپول جداگانهٔ فارکس خوانده می‌شوند و به حساب کریپتو دست نمی‌زنند.</p>',
    '  </div>',
    '  <div class="actions">',
    '    <span class="pill" id="forexEnabledPill">وضعیت: —</span>',
    '    <span class="pill" id="forexHaltedPill">—</span>',
    '  </div>',
    '</div>',
    '<div class="card card-pad-lg searchable" id="forexWaitingCard" hidden>',
    '  <p class="card-sub" id="forexWaitingText"></p>',
    '</div>',
    '<div class="grid grid-kpi mt-14">',
    '  <article class="card searchable"><span class="kpi-label">بودجهٔ فارکس</span><span class="kpi-value num" id="forexBudget">—</span><span class="kpi-foot" id="forexEnabledFoot">—</span></article>',
    '  <article class="card searchable"><span class="kpi-label">سرمایهٔ جاری فارکس</span><span class="kpi-value num" id="forexEquity">—</span><span class="kpi-foot" id="forexEquityFoot">—</span></article>',
    '  <article class="card searchable"><span class="kpi-label">موجودی نقدی فارکس</span><span class="kpi-value num" id="forexCash">—</span><span class="kpi-foot" id="forexCashFoot">—</span></article>',
    '  <article class="card searchable"><span class="kpi-label">سود/زیان محقق‌شدهٔ امروز</span><span class="kpi-value num" id="forexPnlToday">—</span><span class="kpi-foot" id="forexPnlTodayFoot">—</span></article>',
    '</div>',
    '<div class="grid grid-2 mt-14">',
    '  <article class="card card-pad-lg searchable">',
    '    <div class="card-head"><div><h3 class="card-title">پوزیشن باز فارکس</h3><p class="card-sub">نماد، جهت، مقدار، ورود، حد ضرر، حد سود</p></div></div>',
    '    <div class="kv" id="forexPositionBody"></div>',
    '  </article>',
    '  <article class="card card-pad-lg searchable">',
    '    <div class="card-head"><div><h3 class="card-title">نماد و مظنهٔ زندهٔ فارکس</h3><p class="card-sub">آخرین مظنهٔ ثبت‌شده در ژورنال فارکس؛ کیفیت داده صادقانه برچسب‌گذاری می‌شود (نرخ مرجع یا مظنهٔ زنده)</p></div><span class="pill" id="forexQuotePill">—</span></div>',
    '    <div class="kv" id="forexQuoteBody"></div>',
    '  </article>',
    '</div>',
    '<div class="grid grid-3 mt-14">',
    '  <article class="card searchable">',
    '    <div class="card-head"><h3 class="card-title">ضرر روزانهٔ فارکس</h3><span class="pill" id="forexDayPill">—</span></div>',
    '    <div class="meter" id="forexMeterDay"><div class="meter-track"><div class="meter-fill" id="forexDayFill" data-w="0"></div></div><div class="meter-legend"><span id="forexDayUsed">—</span><span id="forexDayLimit">—</span></div></div>',
    '  </article>',
    '  <article class="card searchable">',
    '    <div class="card-head"><h3 class="card-title">دراوداون فارکس</h3><span class="pill" id="forexDdPill">—</span></div>',
    '    <div class="meter" id="forexMeterDd"><div class="meter-track"><div class="meter-fill" id="forexDdFill" data-w="0"></div></div><div class="meter-legend"><span id="forexDdUsed">—</span><span id="forexDdLimit">—</span></div></div>',
    '  </article>',
    '  <article class="card searchable">',
    '    <div class="card-head"><h3 class="card-title">توقف و کارمزد فارکس</h3><span class="pill" id="forexHaltStatePill">—</span></div>',
    '    <div class="kv" id="forexHaltBody"></div>',
    '  </article>',
    '</div>',
    '<article class="card card-pad-lg searchable mt-14">',
    '  <div class="card-head"><div><h3 class="card-title">معاملات اخیر فارکس</h3><p class="card-sub">دلیل بستن: حد ضرر، حد سود یا پایان زمان</p></div><span class="pill" id="forexTradesPill">—</span></div>',
    '  <div class="table-wrap"><table class="data">',
    '    <thead><tr><th>نماد</th><th>جهت</th><th>مقدار</th><th>ورود</th><th>خروج</th><th>سود/زیان</th><th>کارمزد</th><th>دلیل</th><th>زمان</th></tr></thead>',
    '    <tbody id="forexTradesBody"><tr><td colspan="9" class="small">در حال بارگذاری…</td></tr></tbody>',
    '  </table></div>',
    '</article>'
  ].join("");

  function ensureTab() {
    if ($("forex")) return true;
    var main = document.querySelector("main.main");
    if (!main) return false;
    var overview = $("overview");
    var risk = $("risk");
    if (!overview && !risk) return false;

    // Navigation link in the same rail group as the other sections.
    var rail = document.querySelector(".rail-link[data-nav=\"overview\"]");
    if (rail && rail.parentNode) {
      var link = el("a", "rail-link");
      link.href = "#forex";
      link.dataset.nav = "forex";
      link.appendChild(el("span", null, "فارکس"));
      rail.parentNode.insertBefore(link, rail.nextSibling);
    }

    var section = document.createElement("section");
    section.className = "section";
    section.id = "forex";
    section.setAttribute("aria-labelledby", "forexTitle");
    section.innerHTML = SECTION_HTML;
    if (risk && risk.parentNode) risk.parentNode.insertBefore(section, risk);
    else main.appendChild(section);
    return true;
  }

  function renderForex(fx) {
    var enabledPill = $("forexEnabledPill");
    var haltedPill = $("forexHaltedPill");
    var waitingCard = $("forexWaitingCard");
    if (!fx || typeof fx !== "object") {
      if (enabledPill) { enabledPill.className = "pill"; enabledPill.textContent = "وضعیت: —"; }
      if (haltedPill) { haltedPill.className = "pill"; haltedPill.textContent = "—"; }
      if (waitingCard) { waitingCard.hidden = false; setText("forexWaitingText", "دادهٔ فارکس در دسترس نیست."); }
      renderKV($("forexPositionBody"), []);
      renderKV($("forexQuoteBody"), []);
      renderKV($("forexHaltBody"), []);
      var emptyBody = $("forexTradesBody");
      if (emptyBody) {
        emptyBody.replaceChildren();
        var emptyRow = document.createElement("tr");
        var emptyCell = el("td", "small", "دادهٔ فارکس در دسترس نیست.");
        emptyCell.setAttribute("colspan", "9");
        emptyRow.appendChild(emptyCell);
        emptyBody.appendChild(emptyRow);
      }
      return;
    }

    var enabled = !!fx.enabled;
    if (enabledPill) {
      enabledPill.className = "pill " + (enabled ? "pill-ok" : "pill-bad");
      enabledPill.textContent = "خط فارکس: " + (enabled ? "روشن" : "خاموش");
    }
    var halted = !!fx.halted;
    if (haltedPill) {
      haltedPill.className = "pill " + (halted ? "pill-bad" : "pill-ok");
      haltedPill.textContent = halted ? "فارکس متوقف است" : "فارکس فعال است";
    }

    var waiting = fx.waiting_reason || "";
    if (waitingCard) {
      waitingCard.hidden = !waiting;
      if (waiting) setText("forexWaitingText", WAIT[waiting] || ("در انتظار فارکس: " + waiting));
    }

    setText("forexBudget", usd(fx.budget));
    setText("forexEnabledFoot", "BLACKBIRD_FOREX_ENABLED=" + (enabled ? "1" : "0") + " · " + (enabled ? "روشن" : "خاموش"));
    setText("forexEquity", fx.equity == null ? "—" : usd(fx.equity));
    setText("forexEquityFoot", fx.peak_equity == null ? "سقف سرمایه: —" : "سقف سرمایه: " + usd(fx.peak_equity));
    setText("forexCash", fx.cash == null ? "—" : usd(fx.cash));
    setText("forexCashFoot", "بودجهٔ مستقل فارکس، جدا از حساب کریپتو");
    var pnl = Number(fx.realized_pnl_today || 0);
    var pnlNode = $("forexPnlToday");
    if (pnlNode) {
      pnlNode.className = "kpi-value num " + (pnl > 0 ? "delta-up" : (pnl < 0 ? "delta-down" : ""));
      pnlNode.textContent = usd(pnl);
    }
    setText("forexPnlTodayFoot", "معاملات امروز: " + int(fx.trades_today || 0) + " · کارمزد امروز: " + usd(fx.fees_today || 0));

    var pos = fx.open_position;
    if (pos) {
      renderKV($("forexPositionBody"), [
        ["نماد", pos.symbol || "—"], ["جهت", side(pos.side)],
        ["مقدار", fa(pos.qty)], ["قیمت ورود", pos.entry == null ? "—" : String(pos.entry)],
        ["حد ضرر", pos.stop == null ? "—" : String(pos.stop)],
        ["حد سود", pos.target == null ? "—" : String(pos.target)]
      ]);
    } else {
      renderKV($("forexPositionBody"), [["پوزیشن", "پوزیشن بازی وجود ندارد."]]);
    }

    var symbols = (fx.symbols || []).join(" · ") || "تنظیم نشده";
    var quote = fx.last_quote;
    var quotes = (Array.isArray(fx.quotes) && fx.quotes.length) ? fx.quotes : (quote ? [quote] : []);
    var quotePill = $("forexQuotePill");
    if (quotePill) {
      quotePill.className = "pill " + (quotes.length ? "pill-ok" : "pill-warn");
      quotePill.textContent = quotes.length ? (int(quotes.length) + " مظنه") : "در انتظار مظنه";
    }
    var quotePairs = [
      ["وضعیت فعال‌سازی", enabled ? "روشن" : "خاموش"],
      ["نماد(های) فارکس", symbols]
    ];
    if (quotes.length) {
      quotes.forEach(function (q) {
        var qsym = q.symbol || "—";
        quotePairs.push([qsym + " · Mid", q.mid == null ? "—" : String(q.mid)]);
        quotePairs.push([qsym + " · Bid/Ask", (q.bid == null ? "—" : String(q.bid)) + " / " + (q.ask == null ? "—" : String(q.ask))]);
        quotePairs.push([qsym + " · اسپرد", q.spread_bps == null ? "—" : fa(q.spread_bps) + " bps"]);
        quotePairs.push([qsym + " · کیفیت داده", quality(q.quality)]);
        quotePairs.push([qsym + " · منبع", q.source || "—"]);
        quotePairs.push([qsym + " · زمان", q.timestamp || "—"]);
        quotePairs.push([qsym + " · سن مظنه", q.age_seconds == null ? "—" : int(q.age_seconds) + " ثانیه"]);
      });
    } else {
      quotePairs.push(["مظنهٔ زنده", "ثبت نشده — در انتظار مظنهٔ زندهٔ فارکس"]);
    }
    renderKV($("forexQuoteBody"), quotePairs);

    var limits = fx.limits || {};
    var dayRatio = (fx.daily_loss == null ? 0 : fx.daily_loss) / (limits.daily_loss_limit || 1);
    var ddRatio = (fx.drawdown == null ? 0 : fx.drawdown) / (limits.total_loss_limit || 1);
    setText("forexDayUsed", fx.daily_loss == null ? "—" : pct(fx.daily_loss));
    setText("forexDayLimit", "سقف " + pct(limits.daily_loss_limit || 0));
    setMeter("forexDayFill", fx.daily_loss == null ? 0 : dayRatio * 100, "forexMeterDay");
    setText("forexDdUsed", fx.drawdown == null ? "—" : pct(fx.drawdown));
    setText("forexDdLimit", "سقف " + pct(limits.total_loss_limit || 0));
    setMeter("forexDdFill", fx.drawdown == null ? 0 : ddRatio * 100, "forexMeterDd");
    var dayPill = $("forexDayPill");
    if (dayPill) {
      dayPill.className = "pill " + (fx.daily_loss == null ? "" : (dayRatio >= 0.85 ? "pill-bad" : dayRatio >= 0.6 ? "pill-warn" : "pill-ok"));
      dayPill.textContent = fx.daily_loss == null ? "—" : (dayRatio >= 0.85 ? "نزدیک توقف" : dayRatio >= 0.6 ? "هشدار" : "سالم");
    }
    var ddPill = $("forexDdPill");
    if (ddPill) {
      ddPill.className = "pill " + (fx.drawdown == null ? "" : (ddRatio >= 0.85 ? "pill-bad" : ddRatio >= 0.6 ? "pill-warn" : "pill-ok"));
      ddPill.textContent = fx.drawdown == null ? "—" : (ddRatio >= 0.85 ? "نزدیک توقف" : ddRatio >= 0.6 ? "هشدار" : "سالم");
    }

    var haltPill = $("forexHaltStatePill");
    if (haltPill) {
      haltPill.className = "pill " + (halted ? "pill-bad" : "pill-ok");
      haltPill.textContent = halted ? "متوقف" : "فعال";
    }
    renderKV($("forexHaltBody"), [
      ["وضعیت توقف", halted ? "متوقف" : "فعال"],
      ["دلیل توقف", fx.halt_reason || "ندارد"],
      ["کارمزد امروز", usd(fx.fees_today || 0)],
      ["کارمزد کل", fx.fees_total == null ? "—" : usd(fx.fees_total)],
      ["سواپ کل", fx.swaps_total == null ? "—" : usd(fx.swaps_total)],
      ["اهرم فارکس", int(limits.forex_leverage || 0) + "×"]
    ]);

    var trades = fx.recent_trades || [];
    setText("forexTradesPill", int(trades.length) + " معامله");
    var tbody = $("forexTradesBody");
    if (tbody) {
      tbody.replaceChildren();
      if (!trades.length) {
        var tr = document.createElement("tr");
        var td = el("td", "small", "هنوز معاملهٔ بسته‌شده‌ای برای فارکس ثبت نشده است.");
        td.setAttribute("colspan", "9");
        tr.appendChild(td);
        tbody.appendChild(tr);
      } else {
        trades.forEach(function (t) {
          var tr2 = document.createElement("tr");
          var pnlValue = Number(t.pnl || 0);
          tr2.appendChild(el("td", null, t.symbol || "—"));
          tr2.appendChild(el("td", null, side(t.side)));
          tr2.appendChild(el("td", "num", fa(t.qty)));
          tr2.appendChild(el("td", "num", t.entry == null ? "—" : String(t.entry)));
          tr2.appendChild(el("td", "num", t.exit == null ? "—" : String(t.exit)));
          tr2.appendChild(el("td", "num", usd(pnlValue)));
          tr2.appendChild(el("td", "num", usd(t.fee || 0)));
          var reasonCell = document.createElement("td");
          reasonCell.appendChild(el("span", "pill " + (pnlValue >= 0 ? "pill-ok" : "pill-bad"), reason(t.reason)));
          tr2.appendChild(reasonCell);
          tr2.appendChild(el("td", "num", time(t.closed)));
          tbody.appendChild(tr2);
        });
      }
    }
  }

  function loadForex() {
    if (!$("forex")) return Promise.resolve();
    return fetch("/api/forex/overview", {
      headers: { "Accept": "application/json" },
      cache: "no-store",
      credentials: "same-origin"
    }).then(function (res) {
      if (res.status === 401) return null;
      if (!res.ok) throw new Error("HTTP " + res.status);
      return res.json();
    }).then(function (fx) {
      if (fx) renderForex(fx);
    }).catch(function () {
      renderForex(null);
    });
  }

  function boot() {
    if (!ensureTab()) return;
    loadForex();
    window.setInterval(function () {
      if (!document.hidden) loadForex();
    }, 15000);
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) loadForex();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }

  window.BlackBirdForex = { reload: loadForex, render: renderForex };
})();
