// Thin region proxy for Gemini (Cloudflare Worker).
// Stores no key. Forwards method, path, body and the caller's x-goog-api-key
// header to generativelanguage.googleapis.com and returns the response as-is.
// Protected by an invented bearer token stored as the PROXY_TOKEN secret.
// No header or body logging.

const TARGET = "https://generativelanguage.googleapis.com";

export default {
  async fetch(request, env) {
    const token = (env.PROXY_TOKEN || "").trim();
    const auth = request.headers.get("authorization") || "";
    if (!token || auth !== `Bearer ${token}`) {
      return new Response("unauthorized", { status: 401 });
    }

    const incoming = new URL(request.url);
    const targetUrl = TARGET + incoming.pathname + incoming.search;

    const headers = new Headers();
    const key = request.headers.get("x-goog-api-key");
    if (key) {
      headers.set("x-goog-api-key", key);
    }
    const contentType = request.headers.get("content-type");
    if (contentType) {
      headers.set("content-type", contentType);
    }

    const init = { method: request.method, headers };
    if (request.method !== "GET" && request.method !== "HEAD") {
      init.body = await request.arrayBuffer();
    }

    const upstream = await fetch(targetUrl, init);
    const outHeaders = new Headers(upstream.headers);
    return new Response(upstream.body, {
      status: upstream.status,
      headers: outHeaders,
    });
  },
};
