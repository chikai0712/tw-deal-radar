/*
 * TW-DealRadar 瀏覽器一鍵擷取書籤（Bookmarklet）
 * 使用方式：
 * 1. 在 Chrome / Safari 新增一個書籤，名稱填「擷取商品價」。
 * 2. 將下方 javascript:(function(){...})(); 壓縮成單行貼到書籤網址列。
 * 3. 瀏覽酷澎台灣或蝦皮商品頁時點一下書籤，系統會把價格/評價/銷量複製成 JSON，
 *    回到 Streamlit Dashboard 的「SKU 持久化資料庫」貼上即可 1 秒入庫！
 */
javascript:(function () {
  var host = location.hostname;
  var text = (document.body.innerText || "").replace(/\s+/g, " ");
  var payload = {
    platform: host.indexOf("coupang") !== -1 ? "coupang" : (host.indexOf("shopee") !== -1 ? "shopee" : "other"),
    url: location.href,
    title: document.title,
    captured_at: new Date().toISOString()
  };

  if (payload.platform === "coupang") {
    var mWow = text.match(/(?:WOW\s*會員[^\d$]{0,12}|WOW\s*優惠價[^\d$]{0,12})(?:NT\$|\$)?\s*([\d,]+)/i);
    var mNorm = text.match(/(?:一般售價|參考價|原價|售價)[^\d$]{0,12}(?:NT\$|\$)?\s*([\d,]+)/i);
    var mRev = text.match(/([\d,]+)\s*(?:則|筆)?(?:商品)?評價/);
    payload.wow_price = mWow ? Number(mWow[1].replace(/,/g, "")) : null;
    payload.normal_price = mNorm ? Number(mNorm[1].replace(/,/g, "")) : payload.wow_price;
    payload.review_count = mRev ? Number(mRev[1].replace(/,/g, "")) : null;
    payload.is_first_order = /(首購|新客|WOW會員加入禮|首次購買)/.test(text);
  } else if (payload.platform === "shopee") {
    var mPrice = text.match(/(?:NT\$|\$)\s*([\d,]+)/);
    var mSold = text.match(/已售出\s*([\d.,]+)\s*(萬)?/);
    payload.price = mPrice ? Number(mPrice[1].replace(/,/g, "")) : null;
    if (mSold) {
      var n = parseFloat(mSold[1].replace(/,/g, ""));
      payload.sold_count = mSold[2] ? Math.round(n * 10000) : Math.round(n);
    }
  }

  var out = JSON.stringify(payload, null, 2);
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(out).then(function () {
      alert("已複製商品資料 JSON！請貼回 TW-DealRadar Dashboard：\n\n" + out);
    });
  } else {
    prompt("請複製以下 JSON 貼回 TW-DealRadar Dashboard：", out);
  }
})();
