// Cloudflare Pages Function：POST /api/click
// 前端以 navigator.sendBeacon 送出 {kind, id, url, page}，這裡只做輕量記錄，不影響連結跳轉。
//
// 啟用方式（擇一，皆免費額度內）：
//   A. Workers Analytics Engine：Pages 專案 → Settings → Bindings → 新增 Analytics Engine，
//      變數名稱 CLICKS、資料集 tw_deal_radar_clicks。之後可用 SQL API 查「哪則優惠最多人點」。
//   B. 不綁定也可以：此 Function 會回 204，並把紀錄寫到 Functions 即時日誌（wrangler pages deployment tail）。

const MAX_LEN = 300;

function clip(v) {
  return String(v ?? "").slice(0, MAX_LEN);
}

function hostOf(u) {
  try {
    return new URL(u).hostname;
  } catch {
    return "";
  }
}

export async function onRequestPost({ request, env }) {
  let data = {};
  try {
    data = await request.json();
  } catch {
    return new Response(null, { status: 204 });
  }
  const kind = clip(data.kind);
  const id = clip(data.id);
  const url = clip(data.url);
  const page = clip(data.page);
  const host = hostOf(url);
  const country = request.cf?.country || "";

  if (env.CLICKS && typeof env.CLICKS.writeDataPoint === "function") {
    env.CLICKS.writeDataPoint({
      blobs: [kind, id, host, page, url, country],
      doubles: [1],
      indexes: [kind || "unknown"],
    });
  } else {
    console.log(JSON.stringify({ evt: "click", kind, id, host, page, country }));
  }
  return new Response(null, { status: 204 });
}

export function onRequest() {
  return new Response("Method Not Allowed", { status: 405, headers: { Allow: "POST" } });
}
