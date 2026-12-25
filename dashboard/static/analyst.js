/* BlackBird — Analyst panel + safe server-driven layout hint.
   Reads same-origin /api/analyst only. If the sidecar is down, the panel stays
   hidden and the dashboard works exactly as before. Layout hints accept only
   whitelisted panel ids and bounded sizes; colors and code are never changed. */
(function () {
  "use strict";
  var MISSING = "نامشخص";
  var WHITELIST = ["hero", "metrics", "openpos", "onduty", "advisor", "analyst"];
  var SIZES = ["sm", "md", "lg"];
  var S = { timer: null, loading: false, lastLayout: null };

  function isNum(v) { return typeof v === "number" && isFinite(v); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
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
  function sourceFa(src) {
    if (src === "model") return "مدل";
    if (src === "fallback") return "قاعده‌محور (مدل در دسترس نبود)";
    return src ? String(src) : MISSING;
  }

  /* Strict copy of the server whitelist. Any bad value rejects the whole hint. */
  function sanitizeLayout(hint) {
    if (!hint || typeof hint !== "object" || Array.isArray(hint)) return null;
    var allowedTop = { panels: 1, reason_fa: 1, generated_at: 1, source: 1 };
    var k;
    for (k in hint) {
      if (Object.prototype.hasOwnProperty.call(hint, k) && !allowedTop[k]) return null;
    }
    var items = hint.panels;
    if (!Array.isArray(items) || !items.length || items.length > WHITELIST.length) return null;
    var out = [];
    var seen = {};
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      if (!it || typeof it !== "object" || Array.isArray(it)) return null;
      var allowed = { id: 1, order: 1, visible: 1, size: 1 };
      for (k in it) {
        if (Object.prototype.hasOwnProperty.call(it, k) && !allowed[k]) return null;
      }
      if (typeof it.id !== "string" || WHITELIST.indexOf(it.id) === -1 || seen[it.id]) return null;
      seen[it.id] = true;
      var order = it.order === undefined ? 0 : it.order;
      if (typeof order !== "number" || !isFinite(order) || Math.floor(order) !== order || order < 0 || order > 100) return null;
      var visible = it.visible === undefined ? true : it.visible;
      if (typeof visible !== "boolean") return null;
      var size = it.size === undefined ? "md" : it.size;
      if (typeof size !== "string" || SIZES.indexOf(size) === -1) return null;
      out.push({ id: it.id, order: order, visible: visible, size: size });
    }
    out.sort(function (a, b) { return a.order - b.order || (a.id < b.id ? -1 : 1); });
    return { panels: out };
  }

  function applyLayout(hint) {
    var layout = sanitizeLayout(hint);
    if (!layout) return false;
    var home = document.getElementById("viewHome");
    if (!home) return false;
    var all = Array.prototype.slice.call(home.querySelectorAll("[data-panel]"));
    if (!all.length) return false;
    var byId = {};
    all.forEach(function (node) {
      var id = node.getAttribute("data-panel");
      if (id && !byId[id]) byId[id] = node;
    });
    all.forEach(function (node) {
      node.hidden = false;
      node.classList.remove("panel-size-sm", "panel-size-md", "panel-size-lg");
    });
    var ordered = [];
    layout.panels.forEach(function (p) {
      var node = byId[p.id];
      if (!node) return;
      node.hidden = !p.visible;
      node.classList.add("panel-size-" + p.size);
      ordered.push(node);
    });
    all.forEach(function (node) { if (ordered.indexOf(node) === -1) ordered.push(node); });
    ordered.forEach(function (node) { home.appendChild(node); });
    S.lastLayout = layout;
    return true;
  }

  function render(data) {
    var section = document.getElementById("analystSection");
    var body = document.getElementById("analystBody");
    var badge = document.getElementById("analystBadge");
    if (!section || !body) return;
    if (!data || !data.available || !Array.isArray(data.interpretations) || !data.interpretations.length) {
      section.hidden = true;
      return;
    }
    body.replaceChildren();
    if (badge) badge.textContent = "تازه";
    data.interpretations.slice(-4).reverse().forEach(function (item) {
      if (!item || typeof item.summary_fa !== "string" || !item.summary_fa) return;
      var card = el("div", "analyst-item");
      var when = isNum(item.ts) ? timeFa(item.ts) : (item.time || MISSING);
      var meta = el("div", "analyst-time", when + " · " + sourceFa(item.source));
      if (window.BBSemantic && window.BBSemantic.badge) {
        var sb = window.BBSemantic.badge(item.meaning || "unknown");
        if (sb) meta.appendChild(sb);
      }
      card.appendChild(meta);
      card.appendChild(el("p", "analyst-summary", item.summary_fa));
      if (Array.isArray(item.highlights_fa) && item.highlights_fa.length) {
        var ul = el("ul", "analyst-highlights");
        item.highlights_fa.forEach(function (h) {
          if (typeof h === "string" && h) ul.appendChild(el("li", "", h));
        });
        if (ul.childNodes.length) card.appendChild(ul);
      }
      body.appendChild(card);
    });
    section.hidden = body.childNodes.length === 0;
  }

  function load() {
    if (S.loading || window.location.protocol === "file:") return;
    if (!document.getElementById("analystSection")) return;
    S.loading = true;
    fetch("/api/analyst", { credentials: "same-origin", cache: "no-store", headers: { "Accept": "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data || !data.available) return;
        render(data);
        if (data.layout) applyLayout(data.layout);
      })
      .catch(function () {})
      .finally(function () { S.loading = false; });
  }

  window.BBAnalyst = { render: render, applyLayout: applyLayout, sanitizeLayout: sanitizeLayout, load: load };

  function start() {
    if (!document.getElementById("analystSection")) return;
    load();
    if (S.timer) clearInterval(S.timer);
    S.timer = setInterval(load, 30000);
    document.addEventListener("visibilitychange", function () { if (!document.hidden) load(); });
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", start, { once: true });
  } else {
    start();
  }
})();
