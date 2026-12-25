/* BlackBird — Performance page. Reads real engine data from same-origin APIs only. */
(function () {
  "use strict";
  var MISSING = "نامشخص";
  var S = { perf: null, trades: null, timer: null, loading: false };
  var faNum = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 2 });
  var faInt = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 0 });
  var enNum = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });

  function $(id) { return document.getElementById(id); }
  function setText(id, text, cls) {
    var n = $(id);
    if (!n) return;
    n.textContent = text;
    n.classList.remove("pos", "neg");
    if (cls) n.classList.add(cls);
  }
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
  function pct(v) {
    if (!isNum(v)) return MISSING;
    return fa(v, 2) + "٪";
  }
  function hours(v) {
    if (!isNum(v)) return MISSING;
    return fa(v, 2) + " ساعت";
  }
  function numOrMissing(v) {
    if (!isNum(v)) return MISSING;
    return faInt.format(v);
  }
  function tone(v) {
    if (!isNum(v) || v === 0) return "";
    return v > 0 ? "pos" : "neg";
  }
  function reasonFa(reason) {
    var r = String(reason || "").toLowerCase();
    if (r === "stop") return "حد ضرر";
    if (r === "target") return "حد سود";
    if (r === "time") return "پایان زمان";
    if (r === "halt") return "توقف اضطراری";
    if (r === "reversal") return "برگشت روند";
    if (r === "trader_close" || r === "close" || r === "manual") return "بستن دستی";
    return reason ? String(reason) : MISSING;
  }
  function sideFa(side) {
    var s = String(side || "").toUpperCase();
    if (s === "LONG" || s === "BUY") return "لانگ";
    if (s === "SHORT" || s === "SELL") return "شورت";
    return s || MISSING;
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
  function td(text, cls) {
    var n = document.createElement("td");
    if (cls) n.className = cls;
    n.textContent = text;
    return n;
  }
  function tr() { return document.createElement("tr"); }

  function showError(msg) {
    var box = $("errorBox");
    if (!box) return;
    if (!msg) { box.classList.add("hidden"); box.textContent = ""; return; }
    box.textContent = msg;
    box.classList.remove("hidden");
  }

  function renderSummary(perf) {
    var s = (perf && perf.summary) || {};
    setText("sEquity", money(s.equity));
    setText("sRealized", money(s.realized_pnl), tone(s.realized_pnl));
    setText("sFloating", money(s.floating_pnl), tone(s.floating_pnl));
    setText("sClosed", numOrMissing(s.closed_trades));
    setText("sWinsLosses", isNum(s.wins) && isNum(s.losses) ? (faInt.format(s.wins) + " برد / " + faInt.format(s.losses) + " باخت") : MISSING);
    setText("sWinRate", pct(s.win_rate_pct));
    setText("sFees", money(s.fees_paid));
    setText("sPeak", money(s.peak_equity));
    setText("sDrawdown", pct(s.drawdown_from_peak_pct), s.drawdown_from_peak_pct > 0 ? "neg" : "");
    setText("sMaxDD", pct(s.max_drawdown_pct), s.max_drawdown_pct > 0 ? "neg" : "");
    var today = MISSING;
    if (isNum(s.trades_today)) {
      today = faInt.format(s.trades_today) + (isNum(s.max_trades_day) && s.max_trades_day > 0 ? " / " + faInt.format(s.max_trades_day) : "");
    }
    setText("sTradesToday", today);
    var openTxt = MISSING;
    if (isNum(s.open_positions)) {
      openTxt = s.open_positions > 0 ? ("باز" + (s.open_symbol ? " · " + s.open_symbol : "")) : "بدون پوزیشن باز";
    }
    setText("sOpen", openTxt, s.open_positions > 0 ? "" : "");
  }

  function renderAI(perf) {
    var ai = (perf && perf.ai_vs_system) || {};
    var a = ai.ai_assisted || {};
    var b = ai.system_only || {};
    setText("totalRunning", hours(ai.total_running_hours));
    setText("modelHours", hours(ai.model_answering_hours));
    setText("activeTradingHours", hours(ai.active_trading_hours));

    setText("aiHours", hours(a.active_hours));
    setText("aiTrades", numOrMissing(a.trades));
    setText("aiPnl", money(a.realized_pnl), tone(a.realized_pnl));
    setText("aiRate", money(a.pnl_per_active_hour), tone(a.pnl_per_active_hour));

    setText("sysHours", hours(b.active_hours));
    setText("sysTrades", numOrMissing(b.trades));
    setText("sysPnl", money(b.realized_pnl), tone(b.realized_pnl));
    setText("sysRate", money(b.pnl_per_active_hour), tone(b.pnl_per_active_hour));

    var verdict = (ai.verdict && ai.verdict.verdict_fa) || MISSING;
    setText("verdictLine", verdict);
    var note = $("sampleNote");
    if (note) {
      var nt = ai.verdict && ai.verdict.note_fa;
      if (nt) { note.textContent = nt; note.classList.remove("hidden"); }
      else { note.textContent = ""; note.classList.add("hidden"); }
    }
    var src = $("aiSourceNote");
    if (src) {
      var text = "منبع: معاملات و پوزیشن‌های موتور + رکوردهای حضور مدل در روتر.";
      if (ai.available) {
        text += " دادهٔ حضور مدل در دسترس است.";
      } else if (ai.missing_reason) {
        text += " " + ai.missing_reason;
      }
      if (ai.router && ai.router.ok === false) {
        text += " (روتر در دسترس نیست؛ مقدارهای مدل نامشخص می‌مانند.)";
      }
      src.textContent = text;
    }
    renderAIActivity(ai);
  }

  function activityRow(label, value, cls) {
    var r = document.createElement("div");
    r.className = "row";
    var k = document.createElement("span");
    k.textContent = label;
    var v = document.createElement("b");
    if (cls) v.className = cls;
    v.textContent = value;
    r.appendChild(k);
    r.appendChild(v);
    return r;
  }
  function addSemBadge(parent, meaning) {
    if (!parent || !meaning || !window.BBSemantic || !window.BBSemantic.badge) return;
    var b = window.BBSemantic.badge(meaning);
    if (b) parent.appendChild(b);
  }
  function renderAIActivity(ai) {
    var body = $("aiActivityBody");
    if (!body) return;
    body.replaceChildren();
    var act = ai.ai_activity || {};
    var g = act.gemini_onduty || {};
    var ad = act.model_advisor || {};
    var mf = act.model_free || {};
    var boxG = document.createElement("div");
    boxG.className = "side-card ai";
    var hG = document.createElement("h3");
    hG.textContent = "دیده‌بان جمنای (Gemini Watchman)";
    addSemBadge(hG, g.meaning);
    boxG.appendChild(hG);
    boxG.appendChild(activityRow("وضعیت", g.state_fa || MISSING));
    boxG.appendChild(activityRow("مدل", g.model ? String(g.model) : MISSING, "ltr"));
    boxG.appendChild(activityRow("تصمیم ALLOW / VETO", numOrMissing(g.veto_allow) + " / " + numOrMissing(g.veto_veto), "ltr"));
    boxG.appendChild(activityRow("بازرسی NOTE / QUIET / خطا", numOrMissing(g.watch_note) + " / " + numOrMissing(g.watch_quiet) + " / " + numOrMissing(g.watch_errors), "ltr"));
    boxG.appendChild(activityRow("تماس امروز / سقف (از ۰۳:۳۰ تهران)", numOrMissing(g.calls_today) + " / " + numOrMissing(g.daily_cap), "ltr"));
    boxG.appendChild(activityRow("آخرین فعالیت", isNum(g.last_activity_ts) ? timeFa(g.last_activity_ts) : MISSING));
    body.appendChild(boxG);

    var boxA = document.createElement("div");
    boxA.className = "side-card ai";
    var hA = document.createElement("h3");
    hA.textContent = "مشاور Workers AI";
    addSemBadge(hA, ad.meaning);
    boxA.appendChild(hA);
    boxA.appendChild(activityRow("مدل فعال", ad.active_model ? String(ad.active_model) : MISSING, "ltr"));
    boxA.appendChild(activityRow("فراخوانی‌ها (کل دوره)", numOrMissing(ad.calls), "ltr"));
    boxA.appendChild(activityRow("آخرین فراخوانی", isNum(ad.last_call_ts) ? timeFa(ad.last_call_ts) : MISSING));
    body.appendChild(boxA);

    var boxM = document.createElement("div");
    boxM.className = "side-card sys";
    var hM = document.createElement("h3");
    hM.textContent = "معامله‌گر آزاد جمنای (خاموش)";
    addSemBadge(hM, mf.meaning);
    boxM.appendChild(hM);
    boxM.appendChild(activityRow("وضعیت", mf.state_fa || MISSING));
    boxM.appendChild(activityRow("معاملات بسته‌شده", numOrMissing(mf.closed_trades), "ltr"));
    var rec = mf.record || {};
    boxM.appendChild(activityRow("برد / باخت (۱۰ تای آخر)", numOrMissing(rec.last10_wins) + " / " + numOrMissing(rec.last10_losses), "ltr"));
    boxM.appendChild(activityRow("سود خالص (کل دوره)", money(rec.net), tone(rec.net) + " ltr"));
    boxM.appendChild(activityRow("درس‌ها", numOrMissing(mf.lessons_count), "ltr"));
    if (rec && isNum(rec.n) && isNum(rec.by_side_sum) && rec.by_side_sum !== rec.n) {
      boxM.appendChild(activityRow("جمع جهات در سابقه", numOrMissing(rec.by_side_sum) + " از " + numOrMissing(rec.n), "ltr"));
    }
    body.appendChild(boxM);

    var attr = $("aiAttributionNote");
    if (attr) {
      var a = ai.attribution || {};
      attr.textContent = a.rule_fa || "قاعدهٔ انتساب: معامله فقط با هم‌پوشانی بازهٔ کشیک روتر یا علامت مدل‌محور، «با هوش مصنوعی» شمرده می‌شود.";
    }
  }

  function renderSymbols(perf) {
    var body = $("symbolBody");
    if (!body) return;
    body.replaceChildren();
    var rows = Array.isArray(perf && perf.symbols) ? perf.symbols : [];
    var empty = $("symbolEmpty");
    if (!rows.length) {
      if (empty) empty.classList.remove("hidden");
      return;
    }
    if (empty) empty.classList.add("hidden");
    rows.forEach(function (s) {
      var row = tr();
      row.appendChild(td(s.symbol || MISSING, "sym ltr"));
      row.appendChild(td(numOrMissing(s.trades), "ltr"));
      row.appendChild(td(numOrMissing(s.wins), "ltr"));
      row.appendChild(td(numOrMissing(s.losses), "ltr"));
      row.appendChild(td(pct(s.win_rate_pct), "ltr"));
      var pnlCell = td(money(s.realized_pnl), "ltr " + tone(s.realized_pnl));
      row.appendChild(pnlCell);
      var st = document.createElement("td");
      var badge = document.createElement("span");
      badge.className = "badge" + (s.open ? " open" : "");
      badge.textContent = s.open ? "باز" : "بسته";
      st.appendChild(badge);
      row.appendChild(st);
      body.appendChild(row);
    });
  }

  function renderTrades(payload) {
    var body = $("tradesBody");
    if (!body) return;
    body.replaceChildren();
    var rows = Array.isArray(payload && payload.trades) ? payload.trades : [];
    var empty = $("tradesEmpty");
    if (!rows.length) {
      if (empty) empty.classList.remove("hidden");
      return;
    }
    if (empty) empty.classList.add("hidden");
    rows.forEach(function (t) {
      var row = tr();
      row.appendChild(td(timeFa(t.closed), "ltr"));
      row.appendChild(td(t.symbol || MISSING, "sym ltr"));
      var sideCell = document.createElement("td");
      var badge = document.createElement("span");
      var isLong = String(t.side || "").toUpperCase() === "LONG";
      badge.className = "badge " + (isLong ? "long" : "short");
      badge.textContent = sideFa(t.side);
      sideCell.appendChild(badge);
      row.appendChild(sideCell);
      row.appendChild(td(isNum(t.entry) ? "$" + enNum.format(t.entry) : MISSING, "ltr"));
      row.appendChild(td(isNum(t.exit) ? "$" + enNum.format(t.exit) : MISSING, "ltr"));
      row.appendChild(td(isNum(t.size) ? enNum.format(t.size) : MISSING, "ltr"));
      row.appendChild(td(isNum(t.stop) ? "$" + enNum.format(t.stop) : MISSING, "ltr"));
      row.appendChild(td(isNum(t.target) && t.target > 0 ? "$" + enNum.format(t.target) : "بدون هدف", "ltr"));
      var pnlText = money(t.pnl_usd);
      if (isNum(t.pnl_pct)) pnlText += " (" + (t.pnl_pct > 0 ? "+" : (t.pnl_pct < 0 ? "−" : "")) + fa(Math.abs(t.pnl_pct), 2) + "٪)";
      row.appendChild(td(pnlText, "ltr " + tone(t.pnl_usd)));
      row.appendChild(td(reasonFa(t.reason), ""));
      body.appendChild(row);
    });
  }

  function drawChart(perf) {
    var c = $("equityCanvas");
    if (!c) return;
    var ctx = c.getContext("2d");
    var series = (perf && perf.series && Array.isArray(perf.series.equity)) ? perf.series.equity : [];
    var empty = $("chartEmpty");
    var dpr = Math.min(2, window.devicePixelRatio || 1);
    var cssW = Math.max(280, c.clientWidth || 340);
    var cssH = c.clientHeight || 270;
    c.width = Math.round(cssW * dpr);
    c.height = Math.round(cssH * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);
    if (!series.length) {
      if (empty) empty.classList.remove("hidden");
      return;
    }
    if (empty) empty.classList.add("hidden");

    var padL = 10, padR = 10, padT = 12, gap = 12;
    var ddH = Math.max(44, Math.round(cssH * 0.22));
    var topH = cssH - padT - gap - ddH - 8;
    var plotW = cssW - padL - padR;

    var eqVals = series.map(function (p) { return p.equity; });
    var pkVals = series.map(function (p) { return isNum(p.peak) ? p.peak : p.equity; });
    var minEq = Math.min.apply(null, eqVals.concat(pkVals));
    var maxEq = Math.max.apply(null, eqVals.concat(pkVals));
    var range = maxEq - minEq;
    if (range <= 0) range = Math.max(1, Math.abs(maxEq) * 0.01);
    function xAt(i) { return padL + (series.length === 1 ? plotW / 2 : (i / (series.length - 1)) * plotW); }
    function yAt(v) { return padT + 4 + (1 - (v - minEq) / range) * Math.max(10, topH - 8); }

    // grid
    ctx.strokeStyle = "rgba(147,165,192,.14)";
    ctx.lineWidth = 1;
    for (var g = 0; g <= 3; g++) {
      var gy = padT + 4 + (g / 3) * Math.max(10, topH - 8);
      ctx.beginPath(); ctx.moveTo(padL, gy); ctx.lineTo(cssW - padR, gy); ctx.stroke();
    }

    // peak line (dashed amber)
    ctx.save();
    ctx.strokeStyle = "#fbbf24";
    ctx.globalAlpha = 0.75;
    ctx.lineWidth = 1.3;
    ctx.setLineDash([5, 4]);
    ctx.beginPath();
    series.forEach(function (p, i) {
      var y = yAt(isNum(p.peak) ? p.peak : p.equity);
      if (i === 0) ctx.moveTo(xAt(i), y); else ctx.lineTo(xAt(i), y);
    });
    ctx.stroke();
    ctx.restore();

    // equity area + line
    var grad = ctx.createLinearGradient(0, padT, 0, padT + topH);
    grad.addColorStop(0, "rgba(34,211,238,.22)");
    grad.addColorStop(1, "rgba(34,211,238,0)");
    ctx.beginPath();
    series.forEach(function (p, i) {
      var x = xAt(i), y = yAt(p.equity);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    if (series.length > 1) {
      ctx.lineTo(xAt(series.length - 1), padT + 4 + Math.max(10, topH - 8));
      ctx.lineTo(xAt(0), padT + 4 + Math.max(10, topH - 8));
      ctx.closePath();
      ctx.fillStyle = grad;
      ctx.fill();
    }
    ctx.beginPath();
    series.forEach(function (p, i) {
      var x = xAt(i), y = yAt(p.equity);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = "#22d3ee";
    ctx.lineWidth = 2;
    ctx.stroke();
    var last = series[series.length - 1];
    ctx.beginPath();
    ctx.arc(xAt(series.length - 1), yAt(last.equity), 3.5, 0, Math.PI * 2);
    ctx.fillStyle = "#34d399";
    ctx.fill();

    // min/max labels
    ctx.fillStyle = "rgba(147,165,192,.85)";
    ctx.font = "10px Tahoma, sans-serif";
    ctx.textAlign = "left";
    ctx.fillText("$" + enNum.format(maxEq), padL, padT + 2);
    ctx.fillText("$" + enNum.format(minEq), padL, padT + topH - 2);

    // drawdown panel
    var ddTop = padT + topH + gap;
    ctx.strokeStyle = "rgba(147,165,192,.14)";
    ctx.beginPath(); ctx.moveTo(padL, ddTop); ctx.lineTo(cssW - padR, ddTop); ctx.stroke();
    var dds = series.map(function (p) { return Math.max(0, isNum(p.drawdown_pct) ? p.drawdown_pct : 0); });
    var maxDD = Math.max.apply(null, dds.concat([0.01]));
    var baseY = cssH - 6;
    ctx.beginPath();
    series.forEach(function (p, i) {
      var dd = Math.max(0, isNum(p.drawdown_pct) ? p.drawdown_pct : 0);
      var y = baseY - (dd / maxDD) * (ddH - 8);
      if (i === 0) ctx.moveTo(xAt(i), y); else ctx.lineTo(xAt(i), y);
    });
    if (series.length > 1) {
      ctx.lineTo(xAt(series.length - 1), baseY);
      ctx.lineTo(xAt(0), baseY);
      ctx.closePath();
      ctx.fillStyle = "rgba(251,113,133,.22)";
      ctx.fill();
    }
    ctx.beginPath();
    series.forEach(function (p, i) {
      var dd = Math.max(0, isNum(p.drawdown_pct) ? p.drawdown_pct : 0);
      var y = baseY - (dd / maxDD) * (ddH - 8);
      if (i === 0) ctx.moveTo(xAt(i), y); else ctx.lineTo(xAt(i), y);
    });
    ctx.strokeStyle = "#fb7185";
    ctx.lineWidth = 1.5;
    ctx.stroke();
    ctx.fillStyle = "rgba(251,113,133,.85)";
    ctx.textAlign = "right";
    ctx.fillText("افت از سقف: " + fa(maxDD, 2) + "٪", cssW - padR, ddTop + 11);
  }

  function render(perf, trades, duty) {
    S.perf = perf; S.trades = trades;
    setText("updatedAt", "آخرین به‌روزرسانی: " + timeFa(perf && perf.generated_at));
    setText("modePill", "حالت: " + ((perf && perf.mode) || MISSING));
    renderSummary(perf);
    renderAI(perf);
    renderSymbols(perf);
    renderTrades(trades);
    drawChart(perf);
    if (window.BBOnduty && typeof window.BBOnduty.render === "function") {
      window.BBOnduty.render(duty || (perf && perf.ai_vs_system && perf.ai_vs_system.model_on_duty) || null);
    }
  }

  function handleAuth(res) {
    if (res.status === 401) {
      window.location.assign("/");
      return null;
    }
    return res;
  }

  function load() {
    if (S.loading) return;
    S.loading = true;
    var btn = $("refreshBtn");
    if (btn) btn.disabled = true;
    showError("");
    var dutyReq = fetch("/api/model/onduty", { credentials: "same-origin", cache: "no-store" })
      .then(handleAuth)
      .then(function (res) {
        if (!res || !res.ok) return null;
        return res.json().catch(function () { return null; });
      })
      .catch(function () { return null; });
    Promise.all([
      fetch("/api/performance", { credentials: "same-origin", cache: "no-store" }).then(handleAuth),
      fetch("/api/performance/trades?limit=250", { credentials: "same-origin", cache: "no-store" }).then(handleAuth),
      dutyReq
    ]).then(function (responses) {
      if (!responses[0] || !responses[1]) return null;
      if (!responses[0].ok || !responses[1].ok) throw new Error("پاسخ سرور نامعتبر بود");
      return Promise.all([responses[0].json(), responses[1].json(), Promise.resolve(responses[2])]);
    }).then(function (data) {
      if (!data) return;
      render(data[0], data[1], data[2]);
    }).catch(function () {
      showError("دریافت دادهٔ عملکرد ناموفق بود. اتصال به سرور را بررسی کنید.");
    }).finally(function () {
      S.loading = false;
      if (btn) btn.disabled = false;
    });
  }

  var btn = $("refreshBtn");
  if (btn) btn.addEventListener("click", load);
  window.addEventListener("resize", function () { if (S.perf) drawChart(S.perf); });
  load();
  S.timer = setInterval(load, 15000);
})();
