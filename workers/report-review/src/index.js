const MAX_BODY = 18 * 1024;
const WINDOW_MS = 60_000;
const LIMIT = 3;
const buckets = new Map();

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
    },
  });
}

function authorized(request, env) {
  const expected = String(env.REPORT_WORKER_TOKEN || "");
  if (!expected) return false;
  const supplied = (request.headers.get("authorization") || "").replace(/^Bearer\s+/i, "");
  if (supplied.length !== expected.length) return false;
  let diff = 0;
  for (let i = 0; i < expected.length; i++) diff |= supplied.charCodeAt(i) ^ expected.charCodeAt(i);
  return diff === 0;
}

function allowed(ip) {
  const now = Date.now();
  const old = buckets.get(ip);
  if (!old || now - old.start >= WINDOW_MS) {
    buckets.set(ip, { start: now, count: 1 });
    return true;
  }
  if (old.count >= LIMIT) return false;
  old.count += 1;
  return true;
}

export default {
  async fetch(request, env) {
    if (request.method !== "POST") return json({ ok: false, error: "method_not_allowed" }, 405);
    if (!authorized(request, env)) return json({ ok: false, error: "unauthorized" }, 401);

    const ip = request.headers.get("cf-connecting-ip") || "unknown";
    if (!allowed(ip)) return json({ ok: false, error: "rate_limited" }, 429);

    const length = Number(request.headers.get("content-length") || 0);
    if (length > MAX_BODY) return json({ ok: false, error: "payload_too_large" }, 413);

    let body;
    try {
      const raw = await request.text();
      if (raw.length > MAX_BODY) return json({ ok: false, error: "payload_too_large" }, 413);
      body = JSON.parse(raw);
    } catch {
      return json({ ok: false, error: "invalid_json" }, 400);
    }

    const report = typeof body.report === "string" ? body.report.trim() : "";
    if (!report || report.length > 14_000) {
      return json({ ok: false, error: "invalid_report" }, 400);
    }

    const model = String(env.REPORT_MODEL || "@cf/zai-org/glm-4.7-flash");
    const system = [
      "You are BlackBird's independent operational and risk reviewer.",
      "Review only the supplied operational report. Do not invent missing facts or numbers.",
      "Write in clear Persian. Distinguish observed facts, plausible interpretations, and unknowns.",
      "Prioritize data integrity, accounting reconciliation, feed freshness, execution quality, security, and system reliability.",
      "List warnings with severity (بحرانی/بالا/متوسط/اطلاع‌رسانی), evidence from the report, and a concrete verification or mitigation step.",
      "Do not give buy/sell calls, price predictions, leverage suggestions, or trade instructions.",
      "Never propose enabling live trading. BlackBird is PAPER ONLY.",
      "If evidence is insufficient, explicitly say so. Be concise but professional.",
      "End with a short prioritized action list. Your output is advisory and must never be treated as an execution command."
    ].join("\n");

    try {
      const result = await env.AI.run(model, {
        messages: [
          { role: "system", content: system },
          { role: "user", content: "گزارش عملیاتی برای ارزیابی کارشناسی:\n\n" + report },
        ],
        max_tokens: 1400,
        temperature: 0.2,
      });
      const review = typeof result === "string" ? result :
        (result && (result.response ||
          (result.choices && result.choices[0] && result.choices[0].message &&
            result.choices[0].message.content))) || "";
      if (!String(review).trim()) throw new Error("empty_model_response");
      return json({
        ok: true,
        model,
        review: String(review).slice(0, 12_000),
        generated_at: new Date().toISOString(),
        advisory_only: true,
      });
    } catch {
      return json({ ok: false, error: "model_unavailable" }, 502);
    }
  },
};
