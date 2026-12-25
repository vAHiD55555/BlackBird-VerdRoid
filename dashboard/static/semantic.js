/* BlackBird — fixed semantic map + small dynamic glyphs (mirror of
   blackbird/live/semantic.py).  Unknown keys are rejected: get() returns null,
   apply() returns false and changes nothing.  No raw colours from the API,
   no innerHTML, colour is always paired with a short symbol and label. */
(function () {
  "use strict";
  var MAP = {
    profit: {cls:"sem-good", glyph:"trend-up", symbol:"▲", label:"سود"},
    loss: {cls:"sem-bad", glyph:"trend-down", symbol:"▼", label:"زیان"},
    risk: {cls:"sem-warn", glyph:"risk-needle", symbol:"◐", label:"ریسک"},
    onduty: {cls:"sem-active", glyph:"pulse", symbol:"●", label:"کشیک فعال"},
    veto: {cls:"sem-veto", glyph:"veto-blink", symbol:"✕", label:"وتو"},
    error: {cls:"sem-error", glyph:"pulse", symbol:"!", label:"خطا"},
    quiet: {cls:"sem-quiet", glyph:"dot", symbol:"…", label:"بی‌خبری"},
    unknown: {cls:"sem-unknown", glyph:"dot", symbol:"?", label:"نامشخص"}
  };
  var KEYS = ["profit", "loss", "risk", "onduty", "veto", "error", "quiet", "unknown"];
  var GLYPHS = ["pulse", "trend-up", "trend-down", "risk-needle", "veto-blink", "dot"];
  var CLASSES = ["sem-good", "sem-bad", "sem-warn", "sem-active", "sem-veto", "sem-error", "sem-quiet", "sem-unknown"];
  var RISK_LEVELS = ["risk-low", "risk-mid", "risk-high"];

  function has(obj, key) { return Object.prototype.hasOwnProperty.call(obj, key); }

  function get(key) {
    if (typeof key !== "string" || !has(MAP, key)) return null;
    return MAP[key];
  }

  function glyph(keyOrName) {
    var def = get(keyOrName);
    var name = def ? def.glyph : keyOrName;
    if (typeof name !== "string" || GLYPHS.indexOf(name) === -1) return null;
    var n = document.createElement("span");
    n.className = "bb-glyph glyph-" + name;
    n.setAttribute("aria-hidden", "true");
    n.setAttribute("data-glyph", name);
    return n;
  }

  function badge(key) {
    var def = get(key);
    if (!def) return null;
    var n = document.createElement("span");
    n.className = "bb-sem-badge " + def.cls;
    n.setAttribute("data-sem", key);
    n.setAttribute("role", "status");
    n.setAttribute("aria-label", def.label);
    var g = glyph(key);
    if (g) n.appendChild(g);
    var sym = document.createElement("span");
    sym.className = "bb-sem-symbol";
    sym.textContent = def.symbol;
    n.appendChild(sym);
    var lbl = document.createElement("span");
    lbl.className = "bb-sem-label";
    lbl.textContent = def.label;
    n.appendChild(lbl);
    return n;
  }

  function apply(el, key) {
    if (!el || !el.classList) return false;
    var def = get(key);
    if (!def) return false;
    CLASSES.forEach(function (c) { el.classList.remove(c); });
    el.classList.add(def.cls);
    el.setAttribute("data-sem", key);
    el.setAttribute("aria-label", def.label);
    return true;
  }

  function riskLevel(ratio) {
    if (typeof ratio !== "number" || !isFinite(ratio)) return "risk-low";
    if (ratio >= 0.75) return "risk-high";
    if (ratio >= 0.4) return "risk-mid";
    return "risk-low";
  }

  function markRisk(glyphEl, level) {
    if (!glyphEl || !glyphEl.classList) return false;
    var name = level === true ? "risk-high" : level;
    if (RISK_LEVELS.indexOf(name) === -1) return false;
    RISK_LEVELS.forEach(function (c) { glyphEl.classList.remove(c); });
    glyphEl.classList.add(name);
    return true;
  }

  window.BBSemantic = {
    KEYS: KEYS, GLYPHS: GLYPHS, get: get, glyph: glyph, badge: badge,
    apply: apply, riskLevel: riskLevel, markRisk: markRisk
  };
})();
