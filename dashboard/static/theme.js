/* BlackBird — theme controller.
   پیش‌فرض از تنظیم سیستم پیروی می‌کند؛ انتخاب دستی در localStorage می‌ماند. */
(function () {
  "use strict";

  var KEY = "bb-theme";
  var root = document.documentElement;
  var mq = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function stored() {
    try { return window.localStorage.getItem(KEY); } catch (err) { return null; }
  }

  function isDark() {
    var choice = root.getAttribute("data-theme");
    if (choice === "dark") return true;
    if (choice === "light") return false;
    return !!(mq && mq.matches);
  }

  function paint() {
    var dark = isDark();
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", dark ? "#0a0a0d" : "#fbfbfd");
    var button = document.getElementById("themeToggle");
    if (!button) return;
    var use = button.querySelector("use");
    if (use) use.setAttribute("href", dark ? "#i-sun" : "#i-moon");
    button.setAttribute("aria-pressed", dark ? "true" : "false");
    button.setAttribute("title", dark ? "حالت روشن" : "حالت تیره");
    button.setAttribute("aria-label", dark ? "تغییر به حالت روشن" : "تغییر به حالت تیره");
  }

  function apply(choice) {
    if (choice === "dark" || choice === "light") root.setAttribute("data-theme", choice);
    else root.removeAttribute("data-theme");
    paint();
  }

  function bind() {
    var button = document.getElementById("themeToggle");
    if (button && !button.dataset.themeBound) {
      button.dataset.themeBound = "1";
      button.addEventListener("click", function () {
        var next = isDark() ? "light" : "dark";
        try { window.localStorage.setItem(KEY, next); } catch (err) { /* private mode */ }
        apply(next);
      });
    }
    paint();
  }

  apply(stored());

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bind);
  } else {
    bind();
  }

  if (mq && mq.addEventListener) {
    mq.addEventListener("change", function () {
      if (!stored()) apply(null);
    });
  }

  // Dedicated Forex paper tab: load its own script so the main dashboard
  // files stay untouched.
  try {
    if (!document.querySelector('script[data-forex-tab]')) {
      var forexScript = document.createElement("script");
      forexScript.src = "/static/forex.js?v=3.5.0";
      forexScript.defer = true;
      forexScript.setAttribute("data-forex-tab", "1");
      (document.head || document.documentElement).appendChild(forexScript);
    }
  } catch (err) { /* Forex tab stays hidden if loader fails. */ }
})();
