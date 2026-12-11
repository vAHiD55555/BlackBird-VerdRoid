/* BlackBird guide — live values, TOC spy, sign-out. */
(function () {
  "use strict";

  var fa = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 2 });
  var int = new Intl.NumberFormat("fa-IR", { maximumFractionDigits: 0 });

  function $(id) { return document.getElementById(id); }
  function pct(value) { return fa.format((Number(value) || 0) * 100) + "٪"; }
  function time(ts) {
    if (!ts) return "—";
    try {
      return new Date(ts * 1000).toLocaleTimeString("fa-IR", {
        hour: "2-digit", minute: "2-digit", second: "2-digit"
      });
    } catch (err) { return "—"; }
  }
  function set(id, text) { var node = $(id); if (node) node.textContent = text; }

  function render(data) {
    var user = data.user || {};
    var account = data.account || {};
    var risk = data.risk || {};
    var usage = risk.usage || {};
    var limits = risk.limits || {};
    var journal = data.journal || {};

    set("gUser", (user.name || user.email || "کاربر") + " · " + (user.role_label || "—"));
    set("gEquity", "سرمایه: " + fa.format(account.equity || 0) + " USDT");
    set("gDay", "ضرر روز: " + pct(usage.daily_loss_pct || 0) + " از " + pct(limits.daily_loss_pct || 0));
    set("gTrades", "معاملات: " + int.format(usage.trades_today || 0) + " از " + int.format(limits.max_trades_per_day || 0));
    set("gJournal", "ژورنال: " + int.format(journal.entries || 0) + " رویداد · " + (journal.ok ? "سالم" : "نامعتبر"));
    set("gUpdated", "آخرین به‌روزرسانی: " + time(data.generated_at));

    set("railName", user.name || user.email || "کاربر سازمانی");
    set("railRole", user.role_label || "—");
    var avatar = $("railAvatar");
    if (avatar) {
      if (user.picture) {
        var img = document.createElement("img");
        img.className = "avatar";
        img.src = user.picture;
        img.alt = "";
        img.width = 34;
        img.height = 34;
        img.referrerPolicy = "no-referrer";
        img.id = "railAvatar";
        avatar.replaceWith(img);
      } else if (user.name) {
        avatar.textContent = user.name.slice(0, 1);
      }
    }
  }

  function load() {
    fetch("/api/overview", {
      headers: { "Accept": "application/json" },
      cache: "no-store",
      credentials: "same-origin"
    }).then(function (res) {
      if (res.status === 401) { window.location.assign("/"); return null; }
      if (!res.ok) throw new Error("HTTP " + res.status);
      return res.json();
    }).then(function (data) { if (data) render(data); })
      .catch(function () {
        var toast = $("toast");
        if (toast) {
          toast.textContent = "بارگذاری داده‌های زنده ناموفق بود.";
          toast.classList.add("is-open", "is-bad");
          window.setTimeout(function () { toast.classList.remove("is-open"); }, 3500);
        }
      });
  }

  function setupToc() {
    var links = document.querySelectorAll(".toc-inline a");
    var sections = [];
    links.forEach(function (link) {
      var target = document.querySelector(link.getAttribute("href"));
      if (target) sections.push(target);
      link.addEventListener("click", function (event) {
        event.preventDefault();
        var node = document.querySelector(link.getAttribute("href"));
        if (node) node.scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });
    if (!("IntersectionObserver" in window)) return;
    var observer = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (!entry.isIntersecting) return;
        links.forEach(function (link) {
          var href = link.getAttribute("href");
          link.classList.toggle("is-active", href === "#" + entry.target.id);
        });
      });
    }, { rootMargin: "-45% 0px -50% 0px" });
    sections.forEach(function (section) { observer.observe(section); });
  }

  function setupLogout() {
    var button = $("logoutBtn");
    if (!button) return;
    button.addEventListener("click", function () {
      fetch("/api/auth/logout", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: "{}"
      }).finally(function () { window.location.assign("/"); });
    });
  }

  function boot() {
    setupToc();
    setupLogout();
    load();
    // همان بازهٔ داشبورد تا برچسب «به‌روزرسانی» همیشه یک عدد بماند
    window.setInterval(function () { if (!document.hidden) load(); }, 15000);
    document.addEventListener("visibilitychange", function () { if (!document.hidden) load(); });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
