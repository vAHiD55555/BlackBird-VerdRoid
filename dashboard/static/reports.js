/* BlackBird comprehensive reports UI — textContent only, no HTML injection. */
(function () {
  "use strict";
  function $(id) { return document.getElementById(id); }

  function setBusy(busy) {
    ["reportGenerateBtn", "reportGenerateAiBtn"].forEach(function (id) {
      var button = $(id);
      if (button) button.disabled = !!busy;
    });
  }

  function renderAi(ai) {
    var card = $("reportAiCard");
    var pill = $("reportAiPill");
    var meta = $("reportAiMeta");
    var output = $("reportAiOutput");
    if (!card || !pill || !meta || !output) return;
    card.hidden = false;
    if (ai && ai.available && ai.review) {
      pill.textContent = "ارزیابی تکمیل شد";
      pill.className = "pill pill-good";
      meta.textContent = "مدل: " + (ai.model || "Cloudflare Workers AI");
      output.textContent = ai.review;
    } else {
      pill.textContent = "در دسترس نیست";
      pill.className = "pill pill-warn";
      meta.textContent = "ارزیابی مدل انجام نشد؛ گزارش پایه معتبر و قابل دریافت است.";
      output.textContent = (ai && ai.message) || "Worker یا مدل هوش مصنوعی پیکربندی نشده است.";
    }
  }

  function generate(includeAi) {
    var status = $("reportStatus");
    var output = $("reportOutput");
    var download = $("reportDownloadBtn");
    if (!status || !output) return;
    setBusy(true);
    status.textContent = includeAi
      ? "در حال تولید گزارش و درخواست ارزیابی از Worker…"
      : "در حال تولید گزارش جامع…";
    output.textContent = "لطفاً صبر کنید…";
    if (download) download.hidden = true;

    fetch("/api/reports/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      credentials: "same-origin",
      cache: "no-store",
      body: JSON.stringify({ include_ai: !!includeAi })
    }).then(function (response) {
      if (response.status === 401) {
        window.location.assign("/");
        throw new Error("نشست کاربری پایان یافته است.");
      }
      return response.json().then(function (data) {
        if (!response.ok || !data || data.ok !== true) {
          throw new Error((data && data.error) || "تولید گزارش ناموفق بود.");
        }
        return data;
      });
    }).then(function (data) {
      output.textContent = data.report_text || "متن گزارش دریافت نشد.";
      status.textContent = "گزارش ذخیره شد · " + (data.filename || "TXT");
      if (download && data.download_url) {
        download.href = data.download_url;
        download.hidden = false;
        download.setAttribute("download", data.filename || "blackbird-report.txt");
      }
      if (includeAi) renderAi(data.ai_review || {});
      else {
        var card = $("reportAiCard");
        if (card) card.hidden = true;
      }
    }).catch(function (error) {
      status.textContent = "تولید گزارش با خطا روبه‌رو شد.";
      output.textContent = error && error.message ? error.message : "خطای نامشخص";
    }).finally(function () {
      setBusy(false);
    });
  }

  function setup() {
    var basic = $("reportGenerateBtn");
    var expert = $("reportGenerateAiBtn");
    if (basic) basic.addEventListener("click", function () { generate(false); });
    if (expert) expert.addEventListener("click", function () { generate(true); });

    var link = document.querySelector('.rail-link[data-nav="reports"]');
    var section = $("reports");
    if (link && section && "IntersectionObserver" in window) {
      var observer = new IntersectionObserver(function (entries) {
        entries.forEach(function (entry) {
          if (!entry.isIntersecting) return;
          document.querySelectorAll(".rail-link[data-nav]").forEach(function (item) {
            if (item === link) item.setAttribute("aria-current", "page");
            else item.removeAttribute("aria-current");
          });
          var title = $("pageTitle");
          if (title) title.textContent = "گزارش جامع";
        });
      }, { rootMargin: "-42% 0px -52% 0px", threshold: 0 });
      observer.observe(section);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", setup);
  } else {
    setup();
  }
})();
