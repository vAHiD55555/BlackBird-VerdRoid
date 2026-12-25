/* BlackBird server-2 dashboard: reads only same-origin /api/dashboard
   (built from the received single-line log stream + sidecar storage).
   No innerHTML, no inline styles, no external resources. */
(function () {
  "use strict";
  var MISSING = "نامشخص";
  var S = { loading: false, timer: null };
  var enNum = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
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
  function isNum(v) { return typeof v === "number" && isFinite(v); }
  function num(v) { return isNum(v) ? faInt.format(v) : MISSING; }
  function money(v) {
    if (!isNum(v)) return MISSING;
    var sign = v > 0 ? "+" : (v < 0 ? "−" : "");
    return sign + "$" + enNum.format(Math.abs(v));
  }
  function pct(v) { return isNum(v) ? enNum.format(v) + "%" : MISSING; }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function setText(id, value, cls) {
    var n = $(id);
    if (!n) return;
    n.textContent = value;
    if (cls !== undefined) n.className = cls;
  }
  function timeFa(ts) {
    if (!isNum(ts)) return MISSING;
    var d = new Date(ts * 1000);
    if (isNaN(d.getTime())) return MISSING;
    try {
      return d.toLocaleString("fa-IR", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
    } catch (e) { return d.toISOString().slice(0, 19).replace("T", " "); }
  }
  function badge(key) {
    return (window.BBSemantic && window.BBSemantic.badge) ? window.BBSemantic.badge(key) : null;
  }
  function appendBadge(parent, key) {
    var b = badge(key);
    if (b) parent.appendChild(b);
    return b;
  }

  function renderOverall(data) {
    var panel = $("overallPanel");
    var box = $("overallBadge");
    if (!panel || !box) return;
    box.replaceChildren();
    var key = data && data.overall ? data.overall.meaning : "unknown";
    var b = appendBadge(box, key);
    if (!b) box.textContent = MISSING;
    if (window.BBSemantic) {
      var def = window.BBSemantic.get(key);
      if (def) panel.className = "bb-sem-panel " + def.cls;
    }
    var note = $("overallNote");
    if (note) {
      var s = (data && data.summary) || {};
      note.textContent = "جریان ذخیره‌شده: " + num(data && data.stream ? data.stream.stored : null)
        + " خط · معاملات بسته: " + num(s.closed_trades)
        + " · خطا: " + num(s.errors) + " · وتو: " + num(s.vetoes);
    }
  }

  function renderSummary(data) {
    var s = (data && data.summary) || {};
    setText("sPnl", money(s.realized_pnl), "v ltr" + (isNum(s.realized_pnl) ? (s.realized_pnl > 0 ? " sem-good" : (s.realized_pnl < 0 ? " sem-bad" : "")) : ""));
    setText("sClosed", num(s.closed_trades), "v ltr");
    setText("sWinLoss", num(s.wins) + " / " + num(s.losses), "v ltr");
    setText("sOpen", num(s.open_positions), "v ltr");
    setText("sErrors", num(s.errors), "v ltr" + (isNum(s.errors) && s.errors > 0 ? " sem-error" : ""));
    setText("sVeto", num(s.vetoes) + " / " + num(s.allows), "v ltr");
    var r = (data && data.risk) || {};
    setText("sRisk", pct(r.drawdown_pct) + " / " + pct(r.drawdown_limit_pct), "v ltr");
    setText("sLines", num(data && data.stream ? data.stream.stored : null) + " (" + num(data && data.stream ? data.stream.retained : null) + ")", "v ltr");
  }

  function renderRisk(data) {
    var r = (data && data.risk) || {};
    var gauge = $("riskGauge");
    var text = $("riskText");
    if (!gauge) return;
    gauge.replaceChildren();
    var g = window.BBSemantic ? window.BBSemantic.glyph("risk") : null;
    if (g) {
      if (window.BBSemantic.markRisk) window.BBSemantic.markRisk(g, r.level);
      gauge.appendChild(g);
    }
    if (text) {
      if (!r.available) {
        text.textContent = "دادهٔ ریسک در جریان نیست — " + MISSING;
      } else {
        text.textContent = "افت " + pct(r.drawdown_pct) + " از سقف " + pct(r.drawdown_limit_pct)
          + " · زیان روزانه " + pct(r.daily_loss_pct) + " از " + pct(r.daily_limit_pct)
          + (r.halted === true ? " · توقف فعال است" : (r.halted === false ? " · توقف: خیر" : ""));
      }
    }
  }

  function laneCard(title, rows, meaning) {
    var card = el("div", "lane");
    var head = el("div", "lane-head");
    head.appendChild(el("b", "", title));
    appendBadge(head, meaning);
    card.appendChild(head);
    var box = el("div", "lane-rows");
    rows.forEach(function (r) {
      var item = el("span", "", r[0] + ": ");
      item.appendChild(el("b", "ltr", r[1]));
      box.appendChild(item);
    });
    card.appendChild(box);
    return card;
  }

  function renderLanes(data) {
    var box = $("lanes");
    if (!box) return;
    box.replaceChildren();
    var ai = (data && data.ai) || {};
    var g = ai.gemini || {};
    var a = ai.advisor || {};
    var f = ai.model_free || {};
    box.appendChild(laneCard("دیده‌بان جمنای", [
      ["یادداشت", num(g.watch_note)], ["بی‌خبری", num(g.watch_quiet)],
      ["خطا", num(g.watch_errors)], ["اجازه / وتو", num(g.veto_allow) + " / " + num(g.veto_veto)]
    ], g.meaning));
    box.appendChild(laneCard("مشاور Workers AI", [["فراخوانی", num(a.calls)]], a.meaning));
    box.appendChild(laneCard("معامله‌گر آزاد جمنای", [["نتیجه", num(f.outcomes)]], f.meaning));
    var ch = data && data.onduty_change;
    var line = $("ondutyChange");
    if (line) {
      if (ch && ch.data) {
        line.textContent = "آخرین تغییر کشیک: " + String(ch.data.lane || MISSING) + " → " + (ch.data.to ? "روشن" : "خاموش") + " · " + timeFa(ch.ts);
      } else {
        line.textContent = "تغییر وضعیت کشیکی در جریان ثبت نشده است.";
      }
    }
  }

  function renderAnalyst(data) {
    var box = $("analystBody");
    if (!box) return;
    box.replaceChildren();
    var items = Array.isArray(data && data.interpretations) ? data.interpretations : [];
    if (!items.length) {
      box.appendChild(el("p", "note", "هنوز تحلیلی ثبت نشده است."));
      return;
    }
    items.slice().reverse().forEach(function (it) {
      if (!it || typeof it.summary_fa !== "string") return;
      var card = el("div", "analyst-item");
      var meta = el("div", "analyst-meta");
      meta.appendChild(el("span", "", (isNum(it.ts) ? timeFa(it.ts) : (it.time || MISSING)) + " · " + (it.source === "model" ? "مدل" : "قاعده‌محور")));
      appendBadge(meta, it.meaning);
      card.appendChild(meta);
      card.appendChild(el("p", "analyst-summary", it.summary_fa));
      var hl = Array.isArray(it.highlights_fa) ? it.highlights_fa : [];
      if (hl.length) {
        var ul = el("ul", "analyst-highlights");
        hl.forEach(function (h) { if (typeof h === "string" && h) ul.appendChild(el("li", "", h)); });
        if (ul.childNodes.length) card.appendChild(ul);
      }
      box.appendChild(card);
    });
  }

  function renderTrades(data) {
    var box = $("tradesBody");
    if (!box) return;
    box.replaceChildren();
    var t = (data && data.trades) || {};
    var closed = Array.isArray(t.closed) ? t.closed.slice().reverse() : [];
    var opened = Array.isArray(t.opened) ? t.opened : [];
    if (!closed.length && !opened.length) {
      box.appendChild(el("p", "note", "معامله‌ای در جریان نیست."));
      return;
    }
    closed.slice(0, 20).forEach(function (tr) {
      var row = el("div", "trade-row");
      var main = el("div", "trade-main");
      appendBadge(main, tr.meaning);
      main.appendChild(el("b", "", String(tr.symbol || MISSING)));
      main.appendChild(el("span", "", String(tr.side || "")));
      row.appendChild(main);
      var right = el("div", "trade-main");
      right.appendChild(el("span", "trade-pnl ltr", money(tr.pnl)));
      right.appendChild(el("span", "", timeFa(tr.ts)));
      row.appendChild(right);
      box.appendChild(row);
    });
    if (opened.length) {
      var head = el("p", "note", "باز شده‌ها: " + opened.map(function (o) {
        return String(o.symbol || MISSING) + " (" + String(o.side || "") + ")";
      }).join("، "));
      box.appendChild(head);
    }
  }

  function renderLog(data) {
    var box = $("logList");
    var meta = $("logMeta");
    if (!box) return;
    box.replaceChildren();
    var rows = Array.isArray(data && data.log) ? data.log.slice().reverse() : [];
    if (meta) {
      var st = (data && data.stream) || {};
      meta.textContent = "نمایش " + num(rows.length) + " خط آخر از " + num(st.stored) + " خط ذخیره‌شده (نگه‌داشته: " + num(st.retained) + ")";
    }
    if (!rows.length) {
      box.appendChild(el("p", "note", "هنوز خطی از سرور اول نرسیده است."));
      return;
    }
    rows.forEach(function (rec) {
      var row = el("div", "log-row");
      row.appendChild(el("span", "log-when", timeFa(rec.ts)));
      var main = el("div", "log-main");
      var head = el("div", "log-head");
      appendBadge(head, rec.meaning);
      head.appendChild(el("span", "log-kind", KIND_FA[rec.kind] || String(rec.kind || MISSING)));
      head.appendChild(el("span", "log-src", String(rec.source || "")));
      main.appendChild(head);
      var dataText = "";
      try { dataText = JSON.stringify(rec.data || {}); } catch (e) { dataText = ""; }
      if (dataText && dataText.length > 300) dataText = dataText.slice(0, 300) + "…";
      if (dataText) main.appendChild(el("p", "log-data", dataText));
      row.appendChild(main);
      box.appendChild(row);
    });
  }

  function render(data) {
    renderOverall(data);
    renderSummary(data);
    renderRisk(data);
    renderLanes(data);
    renderAnalyst(data);
    renderTrades(data);
    renderLog(data);
  }

  function load() {
    if (S.loading) return;
    S.loading = true;
    fetch("/api/dashboard?limit=200", { credentials: "same-origin", cache: "no-store", headers: { "Accept": "application/json" } })
      .then(function (r) {
        if (r.status === 401) return { unauthorized: true };
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (data) {
        if (!data || data.unauthorized) {
          var msg = $("authMsg"); if (msg) msg.classList.remove("hidden");
          var state = $("connState"); if (state) state.textContent = MISSING;
          return;
        }
        var msg = $("authMsg"); if (msg) msg.classList.add("hidden");
        var err = $("errorBox"); if (err) err.classList.add("hidden");
        render(data);
        var state = $("connState");
        if (state) state.textContent = data.available ? "متصل · " + timeFa(data.generated_at) : "متصل، جریان خالی";
      })
      .catch(function (e) {
        var state = $("connState"); if (state) state.textContent = "قطع";
        var err = $("errorBox");
        if (err) { err.textContent = "دریافت داده از سرور دوم ناموفق بود."; err.classList.remove("hidden"); }
      })
      .finally(function () { S.loading = false; });
  }

  function start() {
    var btn = $("refreshBtn");
    if (btn) btn.addEventListener("click", load);
    load();
    S.timer = setInterval(load, 15000);
    document.addEventListener("visibilitychange", function () { if (!document.hidden) load(); });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start, { once: true });
  else start();
})();
