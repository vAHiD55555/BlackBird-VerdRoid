/* BlackBird accounting page — live ledger + two-source reconciliation. */
(function () {
  "use strict";
  var MISSING = "نامشخص";
  var TYPE_FA = {
    initial_balance: "موجودی اولیه",
    realized_pnl: "سود/زیان محقق‌شده",
    fee: "کارمزد",
    funding: "فاندینگ",
    deposit: "واریز",
    withdrawal: "برداشت",
    unrealized_pnl: "سود/زیان شناور"
  };
  var faNum = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 2 });
  var faInt = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 0 });
  var enNum = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
  var S = { loading: false, timer: null };

  function $(id) { return document.getElementById(id); }
  function isNum(v) { return typeof v === "number" && isFinite(v); }
  function num(v) {
    if (v === null || v === undefined || v === "" || typeof v === "boolean") return null;
    var n = Number(v);
    return isFinite(n) ? n : null;
  }
  function money(v, signed) {
    var n = num(v);
    if (n === null) return MISSING;
    var sign = n < 0 ? "−" : (signed && n > 0 ? "+" : "");
    return sign + "$" + enNum.format(Math.abs(n));
  }
  function fa(v, digits) {
    var n = num(v);
    if (n === null) return MISSING;
    return n.toLocaleString("fa-IR", { maximumFractionDigits: digits == null ? 2 : digits });
  }
  function faCount(v) {
    var n = num(v);
    return n === null ? MISSING : faInt.format(n);
  }
  function timeFa(ts) {
    var n = num(ts);
    if (n === null || n === 0) return "—";
    var d = new Date(n > 1e12 ? n : n * 1000);
    if (isNaN(d.getTime())) return MISSING;
    try {
      return d.toLocaleString("fa-IR", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
    } catch (e) {
      return d.toISOString().slice(0, 16).replace("T", " ");
    }
  }
  function setText(id, text, cls) {
    var n = $(id);
    if (!n) return;
    n.textContent = text == null ? MISSING : String(text);
    if (cls !== undefined) n.className = cls;
  }
  function showError(msg) {
    var box = $("errorBox");
    if (!box) return;
    if (!msg) { box.hidden = true; box.textContent = ""; return; }
    box.hidden = false;
    box.textContent = msg;
  }
  function getJSON(url) {
    return fetch(url, { credentials: "same-origin", cache: "no-store", headers: { "Accept": "application/json" } })
      .then(function (res) {
        if (res.status === 401) {
          window.location.assign("/");
          throw new Error("auth");
        }
        return res.json().catch(function () { return {}; }).then(function (data) {
          if (!res.ok || !data || data.ok === false) {
            throw new Error((data && data.error) || ("HTTP " + res.status));
          }
          return data;
        });
      });
  }
  function setTag(id, check) {
    var n = $(id);
    if (!n) return;
    if (!check) {
      n.textContent = MISSING;
      n.className = "tag missing";
      return;
    }
    n.textContent = check.tag || MISSING;
    n.className = "tag " + (check.status === "match" ? "match" : check.status === "mismatch" ? "mismatch" : "missing");
  }
  function checkRow(check, prefix) {
    if (!check) {
      setText(prefix + "A", MISSING);
      setText(prefix + "B", MISSING);
      setText(prefix + "Diff", MISSING);
      setTag(prefix + "Tag", null);
      return;
    }
    setText(prefix + "A", money(check.source_a, prefix === "aPnl"));
    setText(prefix + "B", money(check.source_b, prefix === "aPnl"));
    setText(prefix + "Diff", money(check.difference, true));
    setTag(prefix + "Tag", check);
  }
  function renderReconcile(rec) {
    if (!rec) {
      checkRow(null, "aEq");
      checkRow(null, "aPnl");
      setTag("overallTag", null);
      ["diagReproducedEq", "diagReproducedPnl", "diagDiff", "diagClosing", "diagFees",
       "diagUnexplained"].forEach(function (id) { setText(id, MISSING); });
      setText("diagExplanation", "داده تطبیق از سرور دریافت نشد.");
      return;
    }
    checkRow(rec.equity, "aEq");
    checkRow(rec.pnl, "aPnl");
    setTag("overallTag", { tag: rec.tag, status: rec.status });
    var d = rec.diagnostics || {};
    var rep = d.reproduced || {};
    var led = d.ledger || {};
    var reported = d.reported || {};
    setText("diagReproducedEq", money(rep.equity, true));
    setText("diagReproducedPnl", money(rep.pnl, true));
    setText("diagDiff", money(rep.difference_to_source_a, true));
    setText("diagClosing", money(rep.closing_fee_double_count, true));
    var feesText = MISSING;
    if (num(led.fees) !== null || num(reported.fees) !== null) {
      feesText = money(led.fees) + " / " + money(reported.fees);
    }
    setText("diagFees", feesText);
    setText("diagUnexplained", money(rep.unexplained_gap, true));
    setText("diagExplanation", d.explanation || "برای توضیح اختلاف داده کافی موجود نیست.");
  }
  function setReconTag(check) {
    var tag = $("recCheckTag");
    if (!tag) return;
    if (!check || check.status === "missing") {
      tag.textContent = (check && check.tag) || MISSING;
      tag.className = "tag missing";
      return;
    }
    var ok = check.status === "match";
    tag.textContent = ok ? "می‌خواند" : "اختلاف دارد";
    tag.className = "tag " + (ok ? "match" : "mismatch");
  }
  function renderBrokerRecon(acc, rec) {
    var root = rec || (acc && acc.reconciliation) || null;
    var s = (acc && acc.summary) || (root && root.summary) || {};
    var a = (acc && acc.source_a) || (root && root.source_a) || {};
    var bc = (acc && acc.balance_check) || (rec && rec.balance_check) ||
      (root && root.balance_check) || null;
    var initial = num(s.initial_balance) !== null ? s.initial_balance : (num(acc && acc.initial_balance) !== null ? acc.initial_balance : a.initial_balance);
    var cash = num(s.cash) !== null ? s.cash : a.cash;
    var openValue = s.open_position_value;
    var closed = num(s.closed_pnl) !== null ? s.closed_pnl : s.realized_pnl;
    var fees = num(s.fees) !== null ? s.fees : a.fees;
    var unrealized = s.unrealized_pnl;
    setText("recInitial", money(initial));
    setText("recCash", money(cash));
    setText("recOpenValue", money(openValue));
    setText("recClosedPnl", money(closed, true));
    setText("recFees", money(fees));
    setText("recUnrealized", money(unrealized, true));
    if (!bc) {
      var equity = num(a.equity) !== null ? a.equity : (num(acc && acc.account && acc.account.equity) !== null ? acc.account.equity : null);
      if (num(equity) !== null && num(initial) !== null && num(closed) !== null && num(unrealized) !== null) {
        var expected = Number(initial) + Number(closed) + Number(unrealized);
        var diff = Number(equity) - expected;
        bc = {
          status: Math.abs(diff) <= 0.01 ? "match" : "mismatch",
          tag: Math.abs(diff) <= 0.01 ? "می‌خواند" : "اختلاف دارد",
          equity: equity, expected_equity: expected, difference: diff
        };
      } else {
        bc = { status: "missing", tag: MISSING };
      }
    }
    setReconTag(bc);
    var line = $("recCheckLine");
    if (!line) return;
    line.classList.remove("match", "mismatch", "missing");
    if (bc.status !== "match" && bc.status !== "mismatch") {
      line.classList.add("missing");
      line.textContent = "داده کافی برای تطبیق موجودی با سرمایه اولیه + سود بسته‌شده + سود شناور موجود نیست.";
      return;
    }
    var ok = bc.status === "match";
    line.classList.add(ok ? "match" : "mismatch");
    line.textContent = (ok ? "می‌خواند" : "اختلاف دارد") +
      ": موجودی حساب " + money(bc.equity) +
      " با سرمایه اولیه + سود بسته‌شده + سود شناور " + money(bc.expected_equity) +
      " مقایسه شد" +
      (num(bc.difference) !== null ? " (اختلاف " + money(bc.difference, true) + ")" : "") + ".";
  }

  function renderSummary(summary) {
    var s = summary || {};
    setText("sumInitial", money(s.initial_balance));
    setText("sumRealized", money(s.realized_pnl, true));
    setText("sumFees", money(s.fees));
    setText("sumFunding", s.funding === null || s.funding === undefined ? MISSING : money(s.funding, true));
    setText("sumDeposits", money(s.deposits, true));
    setText("sumWithdrawals", money(s.withdrawals));
    setText("sumUnrealized", money(s.unrealized_pnl, true));
    setText("sumEntries", faCount(s.entry_count));
  }
  function td(text, cls) {
    var n = document.createElement("td");
    if (cls) n.className = cls;
    n.textContent = text == null ? MISSING : String(text);
    return n;
  }
  function renderLedger(entries, summary) {
    var body = $("ledgerBody");
    if (!body) return;
    body.replaceChildren();
    var rows = Array.isArray(entries) ? entries : null;
    if (!rows) {
      var er = document.createElement("tr");
      var ec = td("دفتر کل در دسترس نیست.", "empty-cell");
      ec.colSpan = 6;
      er.appendChild(ec);
      body.appendChild(er);
      setText("ledgerCount", MISSING);
      return;
    }
    setText("ledgerCount", faCount(rows.length));
    if (!rows.length) {
      var tr0 = document.createElement("tr");
      var td0 = td("هنوز حرکتی در دفتر کل ثبت نشده است.", "empty-cell");
      td0.colSpan = 6;
      tr0.appendChild(td0);
      body.appendChild(tr0);
      return;
    }
    rows.forEach(function (entry) {
      var tr = document.createElement("tr");
      var amount = num(entry.amount);
      var isInitial = entry.type === "initial_balance";
      tr.appendChild(td(timeFa(entry.ts)));
      var typeTd = document.createElement("td");
      var badge = document.createElement("span");
      badge.className = "type-badge";
      badge.textContent = TYPE_FA[entry.type] || entry.type || MISSING;
      typeTd.appendChild(badge);
      tr.appendChild(typeTd);
      tr.appendChild(td(entry.symbol || "—", "ltr"));
      tr.appendChild(td(entry.trade_id || "—", "ltr"));
      var amountCls = "amount" + (amount === null ? "" : (amount > 0 ? " pos" : (amount < 0 ? " neg" : "")));
      tr.appendChild(td(amount === null ? MISSING : (isInitial ? money(amount) : money(amount, true)), amountCls));
      tr.appendChild(td(entry.note || "—"));
      body.appendChild(tr);
    });
  }
  function render(acc, rec) {
    var root = rec || (acc && acc.reconciliation) || null;
    setText("accUpdated", "آخرین به‌روزرسانی: " + (acc ? timeFa(acc.generated_at) : (root ? timeFa(root.generated_at) : MISSING)));
    setText("accMode", "حالت: " + ((acc && acc.mode) || (root && root.mode) || MISSING));
    setText("accLedgerPath", "دفتر: " + ((acc && acc.ledger_path) || MISSING));
    renderReconcile(root);
    renderSummary((acc && acc.summary) || (root && root.summary));
    renderBrokerRecon(acc, rec);
    renderLedger(acc ? acc.ledger : null, acc ? acc.summary : null);
  }
  function load() {
    if (S.loading) return;
    S.loading = true;
    var btn = $("refreshBtn");
    if (btn) btn.disabled = true;
    showError("");
    var pAcc = getJSON("/api/accounting").catch(function (e) { return { _error: e.message }; });
    var pRec = getJSON("/api/accounting/reconcile").catch(function (e) { return { _error: e.message }; });
    Promise.all([pAcc, pRec]).then(function (results) {
      var acc = results[0] && !results[0]._error ? results[0] : null;
      var rec = results[1] && !results[1]._error ? results[1] : null;
      if (!acc && !rec) {
        throw new Error("دریافت داده حسابداری ناموفق بود. اتصال به سرور را بررسی کنید.");
      }
      if (!acc) showError("دفتر کل در دسترس نیست؛ فقط نتیجه تطبیق نمایش داده می‌شود.");
      if (!rec) showError("نتیجه تطبیق جداگانه در دسترس نیست؛ از پاسخ دفتر کل استفاده شد.");
      render(acc, rec);
    }).catch(function (e) {
      if (e && e.message === "auth") return;
      showError(e && e.message ? e.message : "دریافت داده حسابداری ناموفق بود.");
      render(null, null);
    }).finally(function () {
      S.loading = false;
      if (btn) btn.disabled = false;
    });
  }
  var btn = $("refreshBtn");
  if (btn) btn.addEventListener("click", load);
  load();
  S.timer = setInterval(load, 20000);
})();
