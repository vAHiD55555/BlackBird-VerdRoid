/* BlackBird — interactive particle galaxy (looped, pointer/touch reactive).
   Arbitration 2026-12-11: toned down per owner request — fewer stars,
   softer nebula/core glow, gentler twinkle, slower drift, weaker pointer
   swirl. No exaggerated graphics. Honors prefers-reduced-motion by
   drawing a single static frame. */
(function () {
  "use strict";

  var canvas = document.getElementById("galaxy");
  if (!canvas) return;
  var ctx = canvas.getContext("2d", { alpha: false });

  var TAU = Math.PI * 2;
  var reduce = false;
  try { reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches; } catch (err) { reduce = false; }

  var W = 0, H = 0, DPR = 1, CX = 0, CY = 0, R = 0;
  var stars = [];
  var raf = 0;
  var last = 0;
  var pointer = { x: 0, y: 0, active: false, down: false };
  var COLORS = [[255, 255, 255], [208, 232, 255], [255, 238, 200], [150, 210, 255]];

  function build() {
    stars = [];
    var count = Math.round(Math.min(850, Math.max(260, (W * H) / 3200)));
    R = Math.min(W, H) * 0.44;
    CX = W / 2;
    CY = H * 0.5;
    for (var i = 0; i < count; i += 1) {
      var rr = Math.pow(Math.random(), 0.62);
      var arm = i % 3;
      var angle = arm * (TAU / 3) + rr * 5.4 + (Math.random() - 0.5) * 0.62;
      var radius = (0.045 + rr * 0.955) * R;
      var pick = Math.random();
      var color = pick < 0.78 ? COLORS[0] : pick < 0.9 ? COLORS[1] : pick < 0.97 ? COLORS[2] : COLORS[3];
      stars.push({
        a: angle,
        r: radius,
        z: Math.random() - 0.5,
        size: 0.4 + Math.random() * (0.5 + rr * 1.0),
        sp: (0.02 + 0.08 / (0.35 + rr * 3.2)) * (0.6 + Math.random() * 0.9),
        tw: 0.2 + Math.random() * 1.2,
        ph: Math.random() * TAU,
        ox: 0,
        oy: 0,
        c: color
      });
    }
  }

  function resize() {
    DPR = Math.min(2, window.devicePixelRatio || 1);
    W = canvas.clientWidth || window.innerWidth;
    H = canvas.clientHeight || window.innerHeight;
    canvas.width = Math.max(1, Math.floor(W * DPR));
    canvas.height = Math.max(1, Math.floor(H * DPR));
    ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
    build();
    if (!pointer.active) { pointer.x = CX; pointer.y = CY * 0.9; }
    if (reduce) draw(0);
  }

  function pointAt(star) {
    var radius = star.r * (1 + star.z * 0.1);
    var cos = Math.cos(star.a);
    var sin = Math.sin(star.a);
    var px = (pointer.x - CX) * 0.006;
    var py = (pointer.y - CY) * 0.006;
    return {
      x: CX + cos * radius + px * (1 + star.z * 0.6) + star.ox,
      y: CY + sin * radius * 0.64 + py * (1 + star.z * 0.6) + star.oy
    };
  }

  function update(dt) {
    var limit = 120;
    var swirl = pointer.down ? 1.4 : 1;
    var damp = Math.pow(0.9, dt * 60);
    for (var i = 0; i < stars.length; i += 1) {
      var s = stars[i];
      if (!reduce) s.a += s.sp * dt * 0.10;
      var p = pointAt(s);
      var dx = pointer.x - p.x;
      var dy = pointer.y - p.y;
      var d2 = dx * dx + dy * dy;
      if (d2 < limit * limit && d2 > 0.01) {
        var d = Math.sqrt(d2);
        var f = 1 - d / limit;
        f = f * f * dt * 60 * swirl * 0.25;
        var nx = dx / d;
        var ny = dy / d;
        s.ox += (-nx * 0.9 - ny * 1.5) * f;
        s.oy += (-ny * 0.9 + nx * 1.5) * f;
      }
      s.ox *= damp;
      s.oy *= damp;
      var m = Math.sqrt(s.ox * s.ox + s.oy * s.oy);
      if (m > 28) { s.ox *= 28 / m; s.oy *= 28 / m; }
    }
  }

  function nebula(x, y, radius, rgb, alpha) {
    var g = ctx.createRadialGradient(x, y, 0, x, y, radius);
    g.addColorStop(0, "rgba(" + rgb[0] + "," + rgb[1] + "," + rgb[2] + "," + alpha + ")");
    g.addColorStop(0.55, "rgba(" + rgb[0] + "," + rgb[1] + "," + rgb[2] + "," + alpha * 0.35 + ")");
    g.addColorStop(1, "rgba(" + rgb[0] + "," + rgb[1] + "," + rgb[2] + ",0)");
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, W, H);
  }

  function draw(t) {
    ctx.globalCompositeOperation = "source-over";
    ctx.fillStyle = "#05070c";
    ctx.fillRect(0, 0, W, H);

    nebula(CX, CY, R * 1.35, [64, 120, 255], 0.05);
    nebula(CX + W * 0.2, CY - H * 0.18, R * 0.7, [255, 180, 110], 0.02);
    nebula(CX - W * 0.24, CY + H * 0.16, R * 0.65, [90, 220, 255], 0.02);

    var core = ctx.createRadialGradient(CX, CY, 0, CX, CY, R * 0.16);
    core.addColorStop(0, "rgba(255,255,255,0.28)");
    core.addColorStop(0.5, "rgba(190,220,255,0.08)");
    core.addColorStop(1, "rgba(120,170,255,0)");
    ctx.fillStyle = core;
    ctx.fillRect(CX - R * 0.2, CY - R * 0.2, R * 0.4, R * 0.4);

    ctx.globalCompositeOperation = "lighter";
    for (var i = 0; i < stars.length; i += 1) {
      var s = stars[i];
      var p = pointAt(s);
      if (p.x < -8 || p.x > W + 8 || p.y < -8 || p.y > H + 8) continue;
      var twinkle = 0.5 + 0.5 * Math.sin(t * s.tw + s.ph);
      ctx.globalAlpha = 0.15 + twinkle * 0.35;
      ctx.fillStyle = "rgb(" + s.c[0] + "," + s.c[1] + "," + s.c[2] + ")";
      var size = s.size * (0.85 + twinkle * 0.4);
      if (size > 1.5) {
        ctx.beginPath();
        ctx.arc(p.x, p.y, size * 0.7, 0, TAU);
        ctx.fill();
      } else {
        ctx.fillRect(p.x, p.y, size, size);
      }
    }

    if (pointer.active) {
      ctx.globalAlpha = 1;
      ctx.beginPath();
      ctx.arc(pointer.x, pointer.y, pointer.down ? 22 : 14, 0, TAU);
      ctx.strokeStyle = "rgba(120, 200, 255, 0.12)";
      ctx.lineWidth = 1;
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(pointer.x, pointer.y, pointer.down ? 6 : 3, 0, TAU);
      ctx.fillStyle = "rgba(160, 220, 255, 0.35)";
      ctx.fill();
    }

    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";
  }

  function frame(now) {
    if (reduce) { draw(0); return; }
    raf = requestAnimationFrame(frame);
    if (document.hidden) return;
    var dt = last ? Math.min(0.05, (now - last) / 1000) : 0.016;
    last = now;
    update(dt);
    draw(now / 1000);
  }

  function onPointerMove(event) {
    pointer.x = event.clientX;
    pointer.y = event.clientY;
    pointer.active = true;
  }
  function onPointerDown(event) {
    pointer.x = event.clientX;
    pointer.y = event.clientY;
    pointer.active = true;
    pointer.down = true;
  }
  function onPointerUp() { pointer.down = false; }
  function onLeave() { pointer.active = false; pointer.down = false; }

  window.addEventListener("pointermove", onPointerMove, { passive: true });
  window.addEventListener("pointerdown", onPointerDown, { passive: true });
  window.addEventListener("pointerup", onPointerUp, { passive: true });
  window.addEventListener("pointercancel", onLeave, { passive: true });
  window.addEventListener("resize", resize);
  document.addEventListener("visibilitychange", function () { last = 0; });

  resize();
  if (!reduce) raf = requestAnimationFrame(frame);
})();
