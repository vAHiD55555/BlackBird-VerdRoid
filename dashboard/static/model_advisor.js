/* BlackBird — Event model advisor card. Reads same-origin /api/model/advisor only. */
(function () {
  "use strict";
  var MISSING = "نامشخص";
  var S = { loading: false };

  function isNum(v) { return typeof v === "number" && isFinite(v); }
  function fa(v, d) {
    if (!isNum(v)) return MISSING;
    return Number(v).toLocaleString("fa-IR", { maximumFractionDigits: d == null ? 2 : d });
  }
  function money(v) {
    if (!isNum(v)) return MISSING;
    var sign = v > 0 ? "+" : (v < 0 ? "−" : "");
    return sign + "$" + Number(Math.abs(v)).toLocaleString("en-US", { maximumFractionDigits: 2 });
  }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function sideFa(s) {
    if (s === "BUY") return "خرید";
    if (s === "SELL") return "فروش";
    if (s === "HOLD") return "بدون اقدام";
    return s ? String(s) : MISSING;
  }
  function kindFa(k) {
    var map = {
      level_breakout: "شکست سطح",
      abnormal_volatility: "نوسان غیرعادی",
      abnormal_volume: "حجم غیرعادی"
    };
    return map[k] || (k ? String(k) : MISSING);
  }
  function row(label, value, cls) {
    var r = el("div", "onduty-row");
    r.appendChild(el("span", "onduty-k", label));
    r.appendChild(el("b", "onduty-v" + (cls ? " " + cls : ""), value));
    return r;
  }

  function render(data) {
    var body = document.getElementById("advisorBody");
    var badge = document.getElementById("advisorBadge");
    if (!body) return;
    body.innerHTML = "";
    if (!data || !data.ok) {
      if (badge) badge.textContent = MISSING;
      body.appendChild(el("p", "onduty-note", "دادهٔ مشاور مدل در دسترس نیست."));
      return;
    }
    if (badge) badge.textContent = data.active_model || MISSING;
    var head = el("p", "onduty-quality");
    head.textContent = "مدل فعال: " + (data.active_model || MISSING) +
      (data.active_label ? " (" + data.active_label + ")" : "") +
      " · فقط مدل رایگان Workers AI";
    body.appendChild(head);
    if (data.reason_fa) {
      body.appendChild(el("p", "onduty-note", data.reason_fa));
    }
    var rows = el("div", "onduty-rows");
    rows.appendChild(row("فراخوانی‌های ثبت‌شده", isNum(data.calls) ? fa(data.calls, 0) : MISSING));
    rows.appendChild(row("کل توکن مصرفی", isNum(data.tokens_total) ? fa(data.tokens_total, 0) : MISSING));
    rows.appendChild(row("میانگین تأخیر", isNum(data.latency_ms_avg) ? fa(data.latency_ms_avg, 0) + " میلی‌ثانیه" : MISSING));
    body.appendChild(rows);

    var last = data.last_call;
    if (last && typeof last === "object") {
      var ev = last.event || {};
      var p = last.proposal || {};
      body.appendChild(el("p", "onduty-quality",
        "آخرین فراخوانی: " + kindFa(ev.kind) + " · " + (last.symbol || MISSING) + " · " +
        "پیشنهاد مدل: " + sideFa(p.side) + " · تصمیم: " + sideFa(last.decision) +
        (p.reason ? " · دلیل: " + p.reason : "")));
      body.appendChild(el("p", "onduty-note",
        "تأخیر: " + (isNum(last.latency_ms) ? fa(last.latency_ms, 0) + " میلی‌ثانیه" : MISSING) +
        " · توکن: " + (last.tokens && isNum(last.tokens.total_tokens) ? fa(last.tokens.total_tokens, 0) : MISSING) +
        " · دروازه هزینه: " + (last.gate ? (last.gate.passed ? "عبور" : "رد") : (last.reason_code === "model_hold" ? "بدون اقدام" : MISSING))));
    }

    var rp = data.replay || {};
    if (rp.available) {
      var m = rp.model_strategy || {};
      var r = rp.rule_strategy || {};
      body.appendChild(el("p", "onduty-quality",
        "بازپخش فرضی روی دادهٔ تاریخی — مدل در برابر قاعده‌محور (" + (rp.events || 0) + " رویداد)"));
      body.appendChild(el("p", "onduty-note",
        "سودهای زیر نتیجهٔ شبیه‌سازی تاریخی با سرمایهٔ فرضی ۱۰٬۰۰۰ دلار هستند؛ " +
        "سود زندهٔ کاغذی جداگانه و با سرمایهٔ واقعی کاغذی (~۹۹۹ دلار) محاسبه می‌شود."));
      var cmp = el("div", "onduty-rows");
      cmp.appendChild(row("سود خالص مدل (بازپخش فرضی)", money(m.net)));
      cmp.appendChild(row("سود خالص قاعده‌محور (بازپخش فرضی)", money(r.net)));
      cmp.appendChild(row("کارمزد مدل / قاعده", money(m.fees) + " / " + money(r.fees)));
      cmp.appendChild(row("تعداد معامله مدل / قاعده", fa(m.trades, 0) + " / " + fa(r.trades, 0)));
      cmp.appendChild(row("نرخ برد مدل / قاعده",
        (isNum(m.win_rate_pct) ? fa(m.win_rate_pct, 1) + "٪" : MISSING) + " / " +
        (isNum(r.win_rate_pct) ? fa(r.win_rate_pct, 1) + "٪" : MISSING)));
      var better = rp.better === "model" ? "مدل" : (rp.better === "rule" ? "قاعده‌محور" : "مساوی");
      cmp.appendChild(row("بهتر", better));
      body.appendChild(cmp);
    } else {
      body.appendChild(el("p", "onduty-note", "هنوز بازپخشی اجرا نشده است."));
    }
  }

  function load() {
    if (S.loading) return;
    S.loading = true;
    fetch("/api/model/advisor", { credentials: "same-origin", cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        try { render(data); } catch (e) { /* keep the card harmless */ }
      })
      .catch(function () {
        try { render(null); } catch (e) { /* ignore */ }
      })
      .finally(function () { S.loading = false; });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", load);
  } else {
    load();
  }
})();
