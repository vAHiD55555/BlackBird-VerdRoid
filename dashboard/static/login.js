/* BlackBird — صفحه ورود (دمو): نام کاربری/رمز، توکن مدیر، GitHub و Google.
   هیچ گذرواژه یا توکنی در localStorage ذخیره نمی‌شود؛ نشست فقط کوکی
   HttpOnly سمت سرور است. روش‌های ورود بر اساس /api/session نمایش داده
   می‌شوند تا هیچ دکمه جعلی/غیرقابل‌کاری نشان داده نشود. */
(function () {
  "use strict";

  function $(id) { return document.getElementById(id); }

  function showError(message) {
    var node = $("loginError");
    if (!node) return;
    node.textContent = message || "";
    node.hidden = !message;
  }

  function postJson(path, payload) {
    return fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify(payload || {})
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok || data.ok === false) {
          throw new Error(data.error || "ورود ناموفق بود");
        }
        return data;
      });
    });
  }

  function ghErrorMessage() {
    try {
      var q = new URLSearchParams(window.location.search).get("gh_error");
      if (!q) return "";
      if (q === "not_member") return "این حساب GitHub عضو سازمان بلک‌برد نیست؛ فقط دمو در دسترس است.";
      if (q === "state") return "نشست ورود GitHub نامعتبر بود؛ دوباره تلاش کنید.";
      return "ورود با GitHub ناموفق بود؛ دوباره تلاش کنید.";
    } catch (err) { return ""; }
  }

  function applyMethods(info) {
    var simpleForm = $("simpleLoginForm");
    var tokenBlock = $("tokenLoginBlock");
    var ghBtn = $("githubLoginBtn");
    var gsiWrap = $("gsiWrap");
    var gsiFallback = $("gsiFallback");
    if (simpleForm) simpleForm.hidden = !info.simple_auth_enabled;
    if (tokenBlock) tokenBlock.hidden = !info.admin_token_enabled;
    if (ghBtn) ghBtn.hidden = !info.github_enabled;
    if (gsiWrap) gsiWrap.hidden = !info.google_enabled;
    if (gsiFallback) {
      // fallback گوگل فقط وقتی همه روش‌ها خاموش‌اند معنی دارد؛ وگرنه پنهانش کن
      var anyAuth = info.google_enabled || info.github_enabled || info.simple_auth_enabled;
      gsiFallback.hidden = anyAuth;
      if (!anyAuth) {
        gsiFallback.disabled = true;
        gsiFallback.textContent = "هیچ روش ورودی پیکربندی نشده است";
      }
    }
    var pill = $("accessPill");
    if (pill) {
      var methods = [];
      if (info.simple_auth_enabled) methods.push("نام کاربری");
      if (info.github_enabled) methods.push("GitHub");
      if (info.google_enabled) methods.push("Google");
      pill.textContent = methods.length
        ? "ورود امن سازمانی · " + methods.join(" / ")
        : "ورود سازمانی پیکربندی نشده است";
    }
  }

  function boot() {
    var msg = ghErrorMessage();
    if (msg) showError(msg);

    fetch("/api/session", {
      headers: { "Accept": "application/json" },
      cache: "no-store",
      credentials: "same-origin"
    }).then(function (res) { return res.json(); })
      .then(applyMethods)
      .catch(function () { /* بدون شبکه: فرم‌ها طبق پیش‌فرض می‌مانند */ });

    var simpleForm = $("simpleLoginForm");
    if (simpleForm) {
      simpleForm.addEventListener("submit", function (event) {
        event.preventDefault();
        showError("");
        postJson("/api/auth/login", {
          username: $("loginUsername") ? $("loginUsername").value : "",
          password: $("loginPassword") ? $("loginPassword").value : ""
        }).then(function () { window.location.assign("/dashboard"); })
          .catch(function (err) { showError(err.message); });
      });
    }

    var tokenForm = $("tokenLoginForm");
    if (tokenForm) {
      tokenForm.addEventListener("submit", function (event) {
        event.preventDefault();
        showError("");
        postJson("/api/auth/token", {
          token: $("adminToken") ? $("adminToken").value : ""
        }).then(function () { window.location.assign("/dashboard"); })
          .catch(function (err) { showError(err.message); });
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
