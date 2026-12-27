// Cloudflare Pages Function: POST /api/shorten
// Authenticated API to mint permanent self-hosted short URLs for verified affiliate links.
//
// Setup in Cloudflare Dashboard -> Workers & Pages -> tw-deal-radar -> Settings:
//   - Bindings -> KV Namespace: variable name SHORT_LINKS
//   - Variables & Secrets -> Secret: SHORTENER_API_KEY (random >=32 char bearer token)
//   - (Optional) Variable: SHORT_BASE_URL (e.g. https://go.yourdomain.tw if using a custom short domain)
//   - (Optional) Variable: ALLOWED_SHORTEN_HOSTS (comma-separated extra affiliate host suffixes)

const BASE62 = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ";
const MAX_URL_LEN = 2048;

const DEFAULT_AFFILIATE_HOSTS = [
  "s.shopee.tw",
  "shope.ee",
  "affiliates.one",
  "vbtrax.com",
  "igamebuy",
  "mchannles.com",
  "oeya.com.tw",
  "ibanana.biz",
  "easyfun.biz",
  "iorange.biz",
  "joymall.co",
  "gamepark.com.tw",
  "link.coupang.com",
  "shoppingfun.co",
  "greenmall.info",
  "wonderfulapple.net",
  "shopsquare.co",
  "igamepark.biz",
  "adcenter.conn.tw",
  "easymall.co",
  "idragon.info",
  "dreamstore.info",
  "ibestfun.net",
  "buyforfun.biz",
  "pinkrose.info",
  "igrape.net",
];

function jsonResponse(payload, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      "Cache-Control": "no-store",
      "X-Robots-Tag": "noindex, nofollow",
    },
  });
}

function timingSafeEqualStr(a, b) {
  const enc = new TextEncoder();
  const ba = enc.encode(String(a || ""));
  const bb = enc.encode(String(b || ""));
  const maxLen = Math.max(ba.length, bb.length, 1);
  let diff = ba.length ^ bb.length;
  for (let i = 0; i < maxLen; i += 1) {
    diff |= (ba[i] || 0) ^ (bb[i] || 0);
  }
  return diff === 0 && ba.length > 0;
}

function isAllowedAffiliateHost(hostname, extraHostsCsv) {
  const host = String(hostname || "").toLowerCase();
  if (!host) return false;
  const extras = String(extraHostsCsv || "")
    .split(",")
    .map((s) => s.trim().toLowerCase())
    .filter(Boolean);
  const all = DEFAULT_AFFILIATE_HOSTS.concat(extras);
  return all.some((suffix) => host.includes(suffix));
}

async function deterministicCode(input, length = 6) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(input));
  const bytes = new Uint8Array(digest);
  let code = "";
  for (let i = 0; i < length; i += 1) {
    code += BASE62[bytes[i] % BASE62.length];
  }
  return code;
}

function parseStoredUrl(raw) {
  if (!raw) return "";
  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed.url === "string") return parsed.url;
  } catch {
    return String(raw);
  }
  return "";
}

export async function onRequestPost({ request, env }) {
  if (!env.SHORT_LINKS || typeof env.SHORT_LINKS.get !== "function" || typeof env.SHORT_LINKS.put !== "function") {
    return jsonResponse({ ok: false, error: "SHORT_LINKS KV binding is not configured" }, 503);
  }
  if (!env.SHORTENER_API_KEY) {
    return jsonResponse({ ok: false, error: "SHORTENER_API_KEY secret is not configured" }, 503);
  }

  const authHeader = request.headers.get("Authorization") || "";
  const token = authHeader.startsWith("Bearer ") ? authHeader.slice(7).trim() : "";
  if (!timingSafeEqualStr(token, env.SHORTENER_API_KEY)) {
    return jsonResponse({ ok: false, error: "Unauthorized" }, 401);
  }

  let body;
  try {
    body = await request.json();
  } catch {
    return jsonResponse({ ok: false, error: "Invalid JSON body" }, 400);
  }

  const url = String(body?.url || "").trim();
  if (!url || url.length > MAX_URL_LEN) {
    return jsonResponse({ ok: false, error: "Missing or overly long url" }, 400);
  }

  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return jsonResponse({ ok: false, error: "Invalid URL format" }, 400);
  }
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    return jsonResponse({ ok: false, error: "Only http/https URLs are allowed" }, 400);
  }
  if (!isAllowedAffiliateHost(parsed.hostname, env.ALLOWED_SHORTEN_HOSTS)) {
    return jsonResponse(
      { ok: false, error: "Only verified affiliate tracking hosts may be shortened" },
      400,
    );
  }

  const baseUrl = String(env.SHORT_BASE_URL || new URL(request.url).origin).replace(/\/+$/, "");

  for (let attempt = 0; attempt < 5; attempt += 1) {
    const seed = attempt === 0 ? url : `${url}#${attempt}`;
    const code = await deterministicCode(seed, attempt === 0 ? 6 : 7);
    const existingRaw = await env.SHORT_LINKS.get(code);
    if (existingRaw) {
      const existingUrl = parseStoredUrl(existingRaw);
      if (existingUrl === url) {
        return jsonResponse({
          ok: true,
          code,
          short_url: `${baseUrl}/r/${code}`,
          original_url: url,
          cached: true,
        });
      }
      continue;
    }

    const record = {
      url,
      created_at: new Date().toISOString(),
      meta: body?.meta && typeof body.meta === "object" ? body.meta : undefined,
    };
    await env.SHORT_LINKS.put(code, JSON.stringify(record));
    return jsonResponse({
      ok: true,
      code,
      short_url: `${baseUrl}/r/${code}`,
      original_url: url,
      cached: false,
    });
  }

  return jsonResponse({ ok: false, error: "Could not allocate unique short code" }, 500);
}

export function onRequest() {
  return new Response("Method Not Allowed", { status: 405, headers: { Allow: "POST" } });
}
