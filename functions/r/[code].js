// Cloudflare Pages Function: GET /r/:code
// Self-hosted permanent affiliate short-link redirector backed by Workers KV (binding: SHORT_LINKS).
//
// Setup in Cloudflare Dashboard -> Workers & Pages -> tw-deal-radar -> Settings -> Bindings:
//   1. Create a KV Namespace (e.g. tw_deal_radar_short_links) and bind it as: SHORT_LINKS
//   2. (Optional) Bind Analytics Engine dataset as CLICKS (shared with /api/click) for click telemetry.
//
// Returns HTTP 302 with Cache-Control: no-store so affiliate tracking parameters are always preserved
// and browser/CDN caches never hold stale redirects.

const CODE_RE = /^[A-Za-z0-9_-]{4,32}$/;

function extractTargetUrl(raw) {
  if (!raw) return "";
  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed.url === "string") {
      return parsed.url.trim();
    }
  } catch {
    // Allow plain URL strings stored directly in KV.
  }
  return String(raw).trim();
}

function isHttpUrl(url) {
  try {
    const u = new URL(url);
    return u.protocol === "https:" || u.protocol === "http:";
  } catch {
    return false;
  }
}

export async function onRequestGet({ request, env, params }) {
  const code = String(params?.code || "").trim();
  if (!CODE_RE.test(code)) {
    return new Response("Invalid short code", { status: 400 });
  }
  if (!env.SHORT_LINKS || typeof env.SHORT_LINKS.get !== "function") {
    return new Response("URL shortener KV (SHORT_LINKS) is not configured", { status: 503 });
  }

  const raw = await env.SHORT_LINKS.get(code);
  const targetUrl = extractTargetUrl(raw);
  if (!targetUrl || !isHttpUrl(targetUrl)) {
    return new Response("Short link not found", {
      status: 404,
      headers: { "Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow" },
    });
  }

  if (env.CLICKS && typeof env.CLICKS.writeDataPoint === "function") {
    const host = new URL(targetUrl).hostname;
    const country = request.cf?.country || "";
    env.CLICKS.writeDataPoint({
      blobs: ["short_redirect", code, host, "/r/" + code, targetUrl.slice(0, 300), country],
      doubles: [1],
      indexes: ["short_redirect"],
    });
  }

  return new Response(null, {
    status: 302,
    headers: {
      Location: targetUrl,
      "Cache-Control": "no-store",
      "X-Robots-Tag": "noindex, nofollow",
      "Referrer-Policy": "strict-origin-when-cross-origin",
    },
  });
}

export function onRequestHead(context) {
  return onRequestGet(context);
}

export function onRequest() {
  return new Response("Method Not Allowed", { status: 405, headers: { Allow: "GET, HEAD" } });
}
