/* TW-DealRadar Frontend Engine (Parity with Python 2026/12/11 fee engine) */

const STORAGE_KEY = "tw_deal_radar_items_v2";

const CHANNEL_PRESETS = {
  shopee_plan1: {
    display: "蝦皮一般賣家（2026 方案一：免運 6.5%）",
    commissionRate: 0.06,
    promoSurcharge: 0.04,
    shippingRate: 0.065,
    shippingFlat: 0,
    shippingFlatMin: 99,
    paymentRate: 0.025,
    paymentFlat: 0,
    paymentIncludesShipping: true,
    defaultBuyerShipping: 45,
    returnBuffer: 0.02,
  },
  shopee_plan2: {
    display: "蝦皮一般賣家（2026 方案二系統預設：每單 $65）",
    commissionRate: 0.06,
    promoSurcharge: 0.04,
    shippingRate: 0.065,
    shippingFlat: 65,
    shippingFlatMin: 99,
    paymentRate: 0.025,
    paymentFlat: 0,
    paymentIncludesShipping: true,
    defaultBuyerShipping: 45,
    returnBuffer: 0.02,
  },
  myship_711: {
    display: "7-11 賣貨便（免平台成交費）",
    commissionRate: 0,
    promoSurcharge: 0,
    shippingRate: 0,
    shippingFlat: 0,
    shippingFlatMin: 0,
    paymentRate: 0,
    paymentFlat: 10,
    paymentIncludesShipping: false,
    defaultBuyerShipping: 38,
    returnBuffer: 0.015,
  },
  line_group: {
    display: "LINE 社群團購 / 私域直售",
    commissionRate: 0,
    promoSurcharge: 0,
    shippingRate: 0,
    shippingFlat: 0,
    shippingFlatMin: 0,
    paymentRate: 0,
    paymentFlat: 0,
    paymentIncludesShipping: false,
    defaultBuyerShipping: 0,
    returnBuffer: 0.01,
  },
};

const PACKAGING_COST = {
  convenience_store: 15,
  home_delivery: 45,
};

let baseItems = [];
let currentItems = [];

function calculateProfit(opts) {
  const cfg = CHANNEL_PRESETS[opts.channel];
  const qty = opts.bundleQty || 1;
  const sell = Number(opts.sellPrice);
  const rawBuy = Number(opts.purchasePrice) * qty;
  const cashbackRate = opts.cardCashbackRate ?? 0.03;
  const coupon = opts.couponDiscount ?? 0;
  const effectiveBuy = Math.max(0, rawBuy - coupon - rawBuy * cashbackRate);
  const wowAlloc = opts.useWow === false ? 0 : 59 / 30;

  const warnings = [];
  const commissionFee = sell * cfg.commissionRate;
  let promoFee = 0;
  if (opts.isPromoDay && cfg.promoSurcharge > 0) {
    promoFee = sell * cfg.promoSurcharge;
    warnings.push("大促日未開長期蝦幣，額外加收 4%");
  }

  let shipProgFee = 0;
  if (cfg.shippingFlat > 0) {
    if (sell >= cfg.shippingFlatMin) {
      shipProgFee = cfg.shippingFlat;
      if (sell < 1000) {
        warnings.push(
          `客單 NT$${sell} 套用方案二固定 $65，比方案一 ($${(sell * 0.065).toFixed(1)}) 貴！`
        );
      }
    } else {
      shipProgFee = sell * cfg.shippingRate;
    }
  } else {
    shipProgFee = sell * cfg.shippingRate;
  }

  const payBase = sell + (cfg.paymentIncludesShipping ? cfg.defaultBuyerShipping : 0);
  const paymentFee = payBase * cfg.paymentRate + cfg.paymentFlat;
  const totalPlatformFees = commissionFee + promoFee + shipProgFee + paymentFee;

  const pkgCost = PACKAGING_COST[opts.packageSizeTier] ?? 15;
  if (opts.packageSizeTier === "home_delivery" && opts.channel === "myship_711") {
    warnings.push("大鍋具可能超超商 45cm 限制，賣貨便寄件前請核對箱規");
  }
  const returnBuf = sell * cfg.returnBuffer;
  const totalOther = pkgCost + returnBuf + wowAlloc;
  const netProfit = sell - effectiveBuy - totalPlatformFees - totalOther;
  const netMargin = sell > 0 ? netProfit / sell : 0;
  const roi = effectiveBuy > 0 ? netProfit / effectiveBuy : 0;

  if (netProfit <= 0) warnings.push("淨利為負或打平，切勿直接進貨轉售");

  return {
    channel: opts.channel,
    display: cfg.display,
    sell,
    effectiveBuy,
    totalPlatformFees,
    platformFeeRatio: totalPlatformFees / sell,
    totalOther,
    netProfit,
    netMargin,
    roi,
    warnings,
  };
}

function solveMaxBuyPrice(sellPrice, targetMargin, channel, tier, isPromoDay, cashbackRate = 0.03) {
  const zeroRes = calculateProfit({
    purchasePrice: 0,
    sellPrice,
    channel,
    packageSizeTier: tier,
    isPromoDay,
    cardCashbackRate: 0,
  });
  const maxEff = zeroRes.netProfit - sellPrice * targetMargin;
  if (maxEff <= 0) return 0;
  return Math.floor(maxEff / Math.max(0.01, 1 - cashbackRate));
}

function solveMinSellPrice(purchasePrice, targetMargin, channel, tier, bundleQty, isPromoDay, cashbackRate = 0.03) {
  let low = Math.max(1, Math.floor(purchasePrice * bundleQty));
  let high = Math.max(low + 100, Math.floor(purchasePrice * bundleQty * 6) + 500);
  let ans = high;
  while (low <= high) {
    const mid = Math.floor((low + high) / 2);
    const r = calculateProfit({
      purchasePrice,
      sellPrice: mid,
      channel,
      packageSizeTier: tier,
      bundleQty,
      isPromoDay,
      cardCashbackRate: cashbackRate,
    });
    if (r.netMargin >= targetMargin) {
      ans = mid;
      high = mid - 1;
    } else {
      low = mid + 1;
    }
  }
  return ans;
}

const MSRP_SUSPECT_RATIO = 3.0;
const CHEAPER_ELSEWHERE_RATIO = 0.97;
const WATCH_TRACKS = ["WATCHLIST", "CHEAPER_ELSEWHERE"];

function itemOutUrl(item) {
  return item.affiliate_url || item.source_url || item.coupang_url || "";
}

function itemOutLabel(item) {
  return item.source_label || "原連結";
}

function historyText(item) {
  const n = (item.history_30d || []).length;
  const parts = [];
  if (item.all_time_low_price) parts.push(`歷史低 $${Math.round(item.all_time_low_price)}`);
  if (item.median_30d_price) parts.push(`30日中位 $${Math.round(item.median_30d_price)}`);
  parts.push(n >= 2 ? `${n} 天紀錄` : "價格紀錄累積中");
  return parts.join("｜");
}

// 點擊統計：送到 Cloudflare Pages Function /api/click（沒部署也不影響連結本身）
function trackClick(kind, id, url) {
  try {
    const body = JSON.stringify({ kind, id, url, page: location.pathname, ts: Date.now() });
    if (navigator.sendBeacon) navigator.sendBeacon("/api/click", new Blob([body], { type: "application/json" }));
  } catch {
    /* 忽略 */
  }
}

document.addEventListener(
  "click",
  (e) => {
    const a = e.target.closest && e.target.closest("a[data-track]");
    if (a) trackClick(a.dataset.track, a.dataset.trackId || "", a.href);
  },
  true
);

function classifyItem(item, isPromoDay) {
  const buy = Number(item.wow_price ?? item.normal_price ?? item.effective_buy_price ?? 0);
  const bench = Number(item.benchmark_price || 0);
  const compLow = Number(item.competing_low_price || 0);
  const effSell =
    compLow > 0 && compLow < bench
      ? Math.round(compLow + (bench - compLow) * 0.3)
      : bench;

  const sp = calculateProfit({
    purchasePrice: buy,
    sellPrice: effSell,
    channel: "shopee_plan1",
    packageSizeTier: item.package_size_tier,
    isPromoDay,
  });
  const ms = calculateProfit({
    purchasePrice: buy,
    sellPrice: effSell,
    channel: "myship_711",
    packageSizeTier: item.package_size_tier,
  });

  let b3 = null;
  if (buy <= 150) {
    b3 = calculateProfit({
      purchasePrice: buy,
      sellPrice: Math.round(effSell * 2.85),
      channel: "shopee_plan1",
      packageSizeTier: "convenience_store",
      bundleQty: 3,
      isPromoDay,
    });
  }

  const maxBuySp = solveMaxBuyPrice(effSell, 0.2, "shopee_plan1", item.package_size_tier, isPromoDay);
  const maxBuyMs = solveMaxBuyPrice(effSell, 0.2, "myship_711", item.package_size_tier, false);

  const normalPrice = Number(item.normal_price || buy);
  // 原價超過進價 3 倍視為灌水，不採計折扣動能（與 Python profit_engine.MSRP_SUSPECT_RATIO 一致）
  const msrpSuspect = buy > 0 && normalPrice > buy * MSRP_SUSPECT_RATIO;
  const wowDisc = !msrpSuspect && normalPrice > buy ? (normalPrice - buy) / normalPrice : 0;
  const median = Number(item.median_30d_price || 0);
  const dropMed = median > buy ? (median - buy) / median : 0;

  let momentum = 0;
  if ((item.monthly_buyers || 0) >= 300) momentum += 18;
  else if ((item.monthly_buyers || 0) >= 100) momentum += 10;
  if ((item.sold_ratio || 0) >= 70) momentum += 12;
  if (wowDisc >= 0.15) momentum += 10;
  if (dropMed >= 0.15) momentum += 15;

  let track = "WATCHLIST";
  let badge = "⚪ 觀察名單";
  let badgeClass = "badge-gray";
  let score = Math.max(0, sp.netMargin * 60 + momentum * 0.5);
  let reason = `待降價：蝦皮可行 ≤ NT$${maxBuySp}、賣貨便 ≤ NT$${maxBuyMs}`;

  if (item.is_first_order) {
    track = "EXCLUDE_FIRST_ORDER";
    badge = "🔴 首購限定排除";
    badgeClass = "badge-red";
    score = momentum * 0.5;
    reason = "首購／加入禮限定價，不可重複進貨。";
  } else if (sp.netMargin >= 0.2 && sp.netProfit >= 60 && effSell >= 299) {
    track = "TRACK_A_SHOPEE";
    badge = "🟢 Track A：蝦皮套利";
    badgeClass = "badge-green";
    score = Math.min(100, sp.netMargin * 150 + momentum);
    reason = `蝦皮淨利 NT$${Math.round(sp.netProfit)} (${(sp.netMargin * 100).toFixed(1)}%)`;
  } else if (b3 && b3.netMargin >= 0.22 && b3.netProfit >= 55 && b3.sell >= 249) {
    track = "TRACK_B_BUNDLE";
    badge = "🟡 Track B：3件組套利";
    badgeClass = "badge-amber";
    score = Math.min(95, b3.netMargin * 130 + momentum);
    reason = `3件組售 NT$${b3.sell} → 淨利 NT$${Math.round(b3.netProfit)} (${(b3.netMargin * 100).toFixed(1)}%)`;
  } else if (ms.netMargin >= 0.22 && ms.netProfit >= 60) {
    track = "TRACK_A_MYSHIP";
    badge = "🟢 Track A：賣貨便套利";
    badgeClass = "badge-green";
    score = Math.min(90, ms.netMargin * 120 + momentum);
    reason = `轉 7-11 賣貨便／LINE 團購淨利 NT$${Math.round(ms.netProfit)} (${(ms.netMargin * 100).toFixed(1)}%)`;
  } else if (wowDisc >= 0.12 || dropMed >= 0.12 || (item.monthly_buyers || 0) >= 150 || (item.sold_ratio || 0) >= 70) {
    track = "TRACK_C_AFFILIATE";
    badge = "🔵 Track C：分潤＆短影音";
    badgeClass = "badge-blue";
    score = Math.min(90, 40 + momentum + wowDisc * 80);
    reason = "實貨利潤偏薄但具高熱度／折扣動能，適合零庫存分潤導購！";
  }

  const cheaperElsewhere = compLow > 0 && compLow < buy * CHEAPER_ELSEWHERE_RATIO;
  if (cheaperElsewhere && track !== "EXCLUDE_FIRST_ORDER") {
    const ch = String(item.competing_low_channel || "他網").split(" (")[0];
    track = "CHEAPER_ELSEWHERE";
    badge = "⚪ 他網更便宜";
    badgeClass = "badge-gray";
    score = Math.min(score, 30) * 0.5;
    reason = `${ch} NT$${Math.round(compLow)} 比進價便宜 NT$${Math.round(buy - compLow)}，請改推／改從 ${ch} 進貨`;
  }

  return {
    item,
    buy,
    effSell,
    msrpSuspect,
    cheaperElsewhere,
    sp,
    ms,
    b3,
    maxBuySp,
    maxBuyMs,
    track,
    badge,
    badgeClass,
    score: Number(score.toFixed(1)),
    reason,
  };
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderOverview() {
  const isPromo = document.getElementById("promoDayToggle").checked;
  const q = document.getElementById("searchInput").value.trim().toLowerCase();
  const cat = document.getElementById("categoryFilter").value;
  const trk = document.getElementById("trackFilter").value;
  const ver = document.getElementById("verifiedFilter").value;

  const evaluated = currentItems
    .map((it) => classifyItem(it, isPromo))
    .sort((a, b) => b.score - a.score);

  const abCount = evaluated.filter((x) =>
    ["TRACK_A_SHOPEE", "TRACK_A_MYSHIP", "TRACK_B_BUNDLE"].includes(x.track)
  ).length;
  const cCount = evaluated.filter((x) => x.track === "TRACK_C_AFFILIATE").length;
  const wCount = evaluated.filter((x) => WATCH_TRACKS.includes(x.track)).length;

  document.getElementById("kpiTotal").textContent = `${evaluated.length} 款`;
  document.getElementById("kpiTrackAB").textContent = `${abCount} 款`;
  document.getElementById("kpiTrackC").textContent = `${cCount} 款`;
  document.getElementById("kpiWatch").textContent = `${wCount} 款`;

  const filtered = evaluated.filter((x) => {
    const hay = `${x.item.sku_id} ${x.item.brand} ${x.item.name} ${x.item.spec_normalized}`.toLowerCase();
    if (q && !hay.includes(q)) return false;
    if (cat !== "all" && x.item.category !== cat) return false;
    if (trk === "AB" && !["TRACK_A_SHOPEE", "TRACK_A_MYSHIP", "TRACK_B_BUNDLE"].includes(x.track)) return false;
    if (trk === "C" && x.track !== "TRACK_C_AFFILIATE") return false;
    if (trk === "WATCHLIST" && !WATCH_TRACKS.includes(x.track)) return false;
    if (ver === "verified" && !x.item.verified) return false;
    if (ver === "unverified" && x.item.verified) return false;
    return true;
  });

  const tbody = document.getElementById("rankingTbody");
  tbody.innerHTML = filtered
    .map((x) => {
      const spCls = x.sp.netProfit >= 0 ? "pos" : "neg";
      const msCls = x.ms.netProfit >= 0 ? "pos" : "neg";
      const verBadge = x.item.verified
        ? `<span class="badge badge-green">✅ 已實測</span>`
        : `<span class="badge badge-gray">⏳ 待核實</span>`;
      const b3Txt = x.b3
        ? `<span class="${x.b3.netProfit >= 0 ? "pos" : "neg"}">NT$${Math.round(x.b3.netProfit)}</span><span class="sub-text">${(x.b3.netMargin * 100).toFixed(1)}% (售$${x.b3.sell})</span>`
        : `<span class="sub-text">—</span>`;
      const outUrl = itemOutUrl(x.item);
      const isAff = Boolean(x.item.affiliate_url);
      const linkHtml = outUrl
        ? `<a class="link-btn" href="${escapeHtml(outUrl)}" target="_blank" rel="${isAff ? "sponsored noopener" : "noopener"}" data-track="sku" data-track-id="${escapeHtml(x.item.sku_id)}">${escapeHtml(itemOutLabel(x.item))}${isAff ? "・分潤" : ""}↗</a>`
        : "";
      const flagHtml =
        (x.msrpSuspect ? `<span class="badge badge-amber" title="原價超過進價 3 倍，折扣不列入評分">⚠️ 原價疑灌水</span>` : "") +
        (x.cheaperElsewhere ? `<span class="badge badge-gray">💸 他網更便宜</span>` : "");
      return `
        <tr>
          <td><strong>${x.score.toFixed(1)}</strong></td>
          <td><span class="badge ${x.badgeClass}">${x.badge}</span><span class="sub-text">${escapeHtml(x.reason)}</span></td>
          <td>
            <strong>${escapeHtml(x.item.brand)} ${escapeHtml(x.item.name)}</strong> ${verBadge} ${flagHtml}
            <span class="sub-text">${escapeHtml(x.item.sku_id)}｜${escapeHtml(x.item.spec_normalized || "")}</span>
            <span class="sub-text">📈 ${escapeHtml(historyText(x.item))}</span>
          </td>
          <td>NT$${Math.round(x.buy)}</td>
          <td>NT$${Math.round(x.effSell)}</td>
          <td><span class="${spCls}">NT$${Math.round(x.sp.netProfit)}</span><span class="sub-text">${(x.sp.netMargin * 100).toFixed(1)}%</span></td>
          <td><span class="${msCls}">NT$${Math.round(x.ms.netProfit)}</span><span class="sub-text">${(x.ms.netMargin * 100).toFixed(1)}%</span></td>
          <td>${b3Txt}</td>
          <td>$${x.maxBuySp} / $${x.maxBuyMs}</td>
          <td>
            ${linkHtml}
            <button class="btn secondary small" onclick="sendToCalc('${escapeHtml(x.item.sku_id)}')">試算</button>
          </td>
        </tr>
      `;
    })
    .join("");
}

window.sendToCalc = function (skuId) {
  const item = currentItems.find((i) => i.sku_id === skuId);
  if (!item) return;
  document.getElementById("cBuy").value = item.wow_price ?? item.normal_price ?? 0;
  document.getElementById("cSell").value = item.benchmark_price ?? 0;
  document.getElementById("cQty").value = 1;
  document.getElementById("cTier").value = item.package_size_tier || "convenience_store";
  switchTab("calculator");
  renderCalculator();
};

function renderCalculator() {
  const buy = Number(document.getElementById("cBuy").value) || 0;
  const qty = Number(document.getElementById("cQty").value) || 1;
  const sell = Number(document.getElementById("cSell").value) || 1;
  const tier = document.getElementById("cTier").value;
  const cashback = (Number(document.getElementById("cCashback").value) || 0) / 100;
  const coupon = Number(document.getElementById("cCoupon").value) || 0;
  const useWow = document.getElementById("cWow").checked;
  const isPromo = document.getElementById("cPromo").checked;

  const maxBuy = solveMaxBuyPrice(sell, 0.2, "shopee_plan1", tier, isPromo, cashback);
  const minSell = solveMinSellPrice(buy, 0.25, "shopee_plan1", tier, qty, isPromo, cashback);
  document.getElementById("outMaxBuy").textContent = `NT$${maxBuy}`;
  document.getElementById("outMinSell").textContent = `NT$${minSell}`;

  const container = document.getElementById("channelCards");
  container.innerHTML = Object.keys(CHANNEL_PRESETS)
    .map((ch) => {
      const r = calculateProfit({
        purchasePrice: buy,
        sellPrice: sell,
        channel: ch,
        packageSizeTier: tier,
        bundleQty: qty,
        cardCashbackRate: cashback,
        couponDiscount: coupon,
        useWow,
        isPromoDay: isPromo,
      });
      const cls = r.netProfit >= 0 ? "pos" : "neg";
      const warnHtml = r.warnings.length
        ? `<div class="ch-warn">⚠️ ${r.warnings.map(escapeHtml).join("；")}</div>`
        : "";
      return `
        <div class="ch-card">
          <div class="ch-card-head">
            <strong>${r.display}</strong>
            <span class="${cls}">淨利 NT$${r.netProfit.toFixed(1)}（${(r.netMargin * 100).toFixed(1)}%）</span>
          </div>
          <div class="ch-card-meta">
            有效進貨 NT$${r.effectiveBuy.toFixed(1)} ｜ 平台總費 NT$${r.totalPlatformFees.toFixed(1)} (${(r.platformFeeRatio * 100).toFixed(1)}%) ｜ 包材＋其他 NT$${r.totalOther.toFixed(1)} ｜ ROI ${(r.roi * 100).toFixed(1)}%
          </div>
          ${warnHtml}
        </div>
      `;
    })
    .join("");
}

function populateSelects() {
  const dbSel = document.getElementById("dbSkuSelect");
  const cSel = document.getElementById("contentSkuSelect");
  dbSel.innerHTML =
    `<option value="">➕ 新增商品...</option>` +
    currentItems
      .map((i) => `<option value="${escapeHtml(i.sku_id)}">${escapeHtml(i.sku_id)}｜${escapeHtml(i.brand)} ${escapeHtml(i.name)}</option>`)
      .join("");
  cSel.innerHTML = currentItems
    .map((i) => `<option value="${escapeHtml(i.sku_id)}">${escapeHtml(i.brand)} ${escapeHtml(i.name)} (NT$${Math.round(i.wow_price ?? i.normal_price ?? 0)})</option>`)
    .join("");
  if (currentItems.length) {
    dbSel.value = currentItems[0].sku_id;
    fillDbForm(currentItems[0].sku_id);
    renderContentOutputs();
  }
}

function fillDbForm(skuId) {
  const item = currentItems.find((i) => i.sku_id === skuId);
  if (!item) {
    document.getElementById("dbSkuId").value = "";
    document.getElementById("dbBrand").value = "";
    document.getElementById("dbName").value = "";
    document.getElementById("dbNormal").value = 0;
    document.getElementById("dbWow").value = 0;
    document.getElementById("dbBench").value = 0;
    document.getElementById("dbCompLow").value = 0;
    document.getElementById("dbFirstOrder").checked = false;
    return;
  }
  document.getElementById("dbSkuId").value = item.sku_id;
  document.getElementById("dbBrand").value = item.brand;
  document.getElementById("dbName").value = item.name;
  document.getElementById("dbNormal").value = item.normal_price ?? 0;
  document.getElementById("dbWow").value = item.wow_price ?? item.normal_price ?? 0;
  document.getElementById("dbBench").value = item.benchmark_price ?? 0;
  document.getElementById("dbCompLow").value = item.competing_low_price ?? 0;
  document.getElementById("dbFirstOrder").checked = Boolean(item.is_first_order);
}

function renderContentOutputs() {
  const skuId = document.getElementById("contentSkuSelect").value;
  const item = currentItems.find((i) => i.sku_id === skuId);
  if (!item) return;
  const isPromo = document.getElementById("promoDayToggle").checked;
  const ev = classifyItem(item, isPromo);
  const link =
    document.getElementById("affiliateUrlInput").value.trim() ||
    item.coupang_url ||
    "[貼上您的 Coupang Partners / 蝦皮分潤短網址]";
  const normal = Number(item.normal_price || ev.buy);
  const discLine =
    normal > ev.buy
      ? `💰 價差亮點：比原價省下 NT$${Math.round(normal - ev.buy)}（直接折 ${Math.round(((normal - ev.buy) / normal) * 100)}%）\n`
      : "";
  const buyersLine = item.monthly_buyers
    ? `🔥 近一個月已有 ${item.monthly_buyers}+ 人入手`
    : "🔥 近期高關注度居家好物";
  const soldLine = item.sold_ratio ? `（限時活動已售 ${item.sold_ratio}%！）` : "";

  const post = [
    `【廚房省錢雷達】${item.brand} ${item.name} 下殺 NT$${Math.round(ev.buy)}！`,
    "",
    `規格：${item.spec_normalized || "依商品頁標示為準"}`,
    `${buyersLine}${soldLine}`,
    discLine.trim(),
    "",
    "為什麼推這款？",
    `👉 ${ev.reason}`,
    "",
    `🛒 傳送門：${link}`,
    "（實際結帳價依當下頁面顯示為準，建議確認是否需 WOW 會員）",
    "",
    "#合作 #分潤連結 #廚房好物 #省錢情報 #居家收納",
  ]
    .filter((line, idx, arr) => !(line === "" && arr[idx - 1] === ""))
    .join("\n");

  const demo =
    item.category === "cookware"
      ? "實拍開火煎蛋不沾測試＋掂重量＋確認鍋底是否適用 IH 爐"
      : item.category === "consumable"
      ? "實拍單片/單張成本拆算＋去油汙／吸水力 5 秒實測對比"
      : "實拍流理台改造前 vs 安裝後 3 秒收納空間 Before/After";

  const script = `【30秒短影音腳本｜${item.brand} ${item.name}】

0-3秒（Hook）：
  畫面：手持商品＋大字「NT$${Math.round(ev.buy)} 值得買嗎？」
  口白：「每次買廚具都怕買貴踩雷？今天幫大家實測這款 ${item.brand} ${item.name}！」

3-15秒（痛點＋實測）：
  畫面：${demo}
  口白：「規格是 ${item.spec_normalized || "標準規格"}，實際用起來最有感的是……」

15-24秒（跨平台比價）：
  畫面：秀出比價截圖（現價 NT$${Math.round(ev.buy)} vs 他網參考 NT$${Math.round(item.benchmark_price || ev.effSell)}）
  口白：「提醒大家不要被首購價誤導，要看一般／WOW 結帳價，這波 NT$${Math.round(ev.buy)} 很甜！」

24-30秒（CTA＋利益揭露）：
  畫面：手指連結／置頂留言
  口白：「連結放主頁／留言區（含分潤推廣），想看我實測哪款好物留言告訴我！」`;

  document.getElementById("socialPostOut").value = post;
  document.getElementById("videoScriptOut").value = script;
}

function switchTab(name) {
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === name);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${name}`);
  });
}

async function init() {
  try {
    const resp = await fetch("data.json", { cache: "no-store" });
    const data = await resp.json();
    baseItems = data.items || [];
    document.getElementById("generatedAtBadge").textContent = `資料更新：${data.generated_at || "本機"}`;
  } catch (err) {
    document.getElementById("generatedAtBadge").textContent = "載入 data.json 失敗（請透過 HTTP 伺服器開啟）";
  }

  await initDigestTab();

  const saved = localStorage.getItem(STORAGE_KEY);
  if (saved) {
    try {
      currentItems = JSON.parse(saved);
    } catch {
      currentItems = structuredClone(baseItems);
    }
  } else {
    currentItems = structuredClone(baseItems);
  }

  populateSelects();
  renderOverview();
  renderCalculator();

  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  ["promoDayToggle", "searchInput", "categoryFilter", "trackFilter", "verifiedFilter"].forEach((id) => {
    document.getElementById(id).addEventListener("input", () => {
      renderOverview();
      renderContentOutputs();
    });
    document.getElementById(id).addEventListener("change", () => {
      renderOverview();
      renderContentOutputs();
    });
  });

  ["cBuy", "cQty", "cSell", "cTier", "cCashback", "cCoupon", "cWow", "cPromo"].forEach((id) => {
    document.getElementById(id).addEventListener("input", renderCalculator);
    document.getElementById(id).addEventListener("change", renderCalculator);
  });

  document.getElementById("dbSkuSelect").addEventListener("change", (e) => fillDbForm(e.target.value));
  document.getElementById("contentSkuSelect").addEventListener("change", renderContentOutputs);
  document.getElementById("affiliateUrlInput").addEventListener("input", renderContentOutputs);

  document.getElementById("saveSkuBtn").addEventListener("click", () => {
    const skuId = document.getElementById("dbSkuId").value.trim();
    if (!skuId) return;
    const idx = currentItems.findIndex((i) => i.sku_id === skuId);
    const updated = {
      ...(idx >= 0 ? currentItems[idx] : { category: "cookware", package_size_tier: "convenience_store", coupang_url: "" }),
      sku_id: skuId,
      brand: document.getElementById("dbBrand").value.trim() || "未分類",
      name: document.getElementById("dbName").value.trim() || skuId,
      normal_price: Number(document.getElementById("dbNormal").value) || 0,
      wow_price: Number(document.getElementById("dbWow").value) || 0,
      effective_buy_price: Number(document.getElementById("dbWow").value) || Number(document.getElementById("dbNormal").value) || 0,
      benchmark_price: Number(document.getElementById("dbBench").value) || 0,
      competing_low_price: Number(document.getElementById("dbCompLow").value) || 0,
      is_first_order: document.getElementById("dbFirstOrder").checked,
      verified: true,
    };
    if (idx >= 0) currentItems[idx] = updated;
    else currentItems.unshift(updated);
    localStorage.setItem(STORAGE_KEY, JSON.stringify(currentItems));
    populateSelects();
    document.getElementById("dbSkuSelect").value = skuId;
    fillDbForm(skuId);
    renderOverview();
    document.getElementById("dbStatusMsg").textContent = `✅ 已更新 ${skuId} 並重新計算全榜！`;
  });

  document.getElementById("importBookmarkletBtn").addEventListener("click", () => {
    try {
      const parsed = JSON.parse(document.getElementById("bookmarkletJson").value);
      if (parsed.platform === "coupang") {
        if (parsed.normal_price) document.getElementById("dbNormal").value = parsed.normal_price;
        if (parsed.wow_price) document.getElementById("dbWow").value = parsed.wow_price;
        document.getElementById("dbFirstOrder").checked = Boolean(parsed.is_first_order);
        document.getElementById("dbStatusMsg").textContent = "✅ 已帶入酷澎書籤數值，請點「儲存更新」寫入！";
      } else if (parsed.platform === "shopee" && parsed.price) {
        document.getElementById("dbBench").value = parsed.price;
        document.getElementById("dbStatusMsg").textContent = "✅ 已帶入蝦皮成交基準價，請點「儲存更新」寫入！";
      } else {
        document.getElementById("dbStatusMsg").textContent = "⚠️ 無法辨識 JSON 欄位，請確認格式。";
      }
    } catch (err) {
      document.getElementById("dbStatusMsg").textContent = `⚠️ JSON 解析失敗：${err.message}`;
    }
  });

  document.getElementById("exportCsvBtn").addEventListener("click", () => {
    const headers = [
      "sku_id",
      "source",
      "normal_price",
      "wow_price",
      "is_first_order",
      "sold_ratio",
      "monthly_buyers",
      "review_count",
      "shopee_benchmark_price",
      "competing_low_price",
      "competing_low_channel",
      "verified",
      "notes",
    ];
    const esc = (v) => {
      const s = v === null || v === undefined ? "" : String(v);
      return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
    };
    const lines = [headers.join(",")];
    for (const it of currentItems) {
      lines.push(
        [
          it.sku_id,
          "web_dashboard_export",
          it.normal_price ?? "",
          it.wow_price ?? "",
          it.is_first_order ? "true" : "false",
          it.sold_ratio ?? "",
          it.monthly_buyers ?? "",
          it.review_count ?? "",
          it.benchmark_price ?? "",
          it.competing_low_price ?? "",
          it.competing_low_channel ?? "",
          it.verified ? "true" : "false",
          it.notes ?? "",
        ]
          .map(esc)
          .join(",")
      );
    }
    const blob = new Blob(["\uFEFF" + lines.join("\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "price_updates.csv";
    a.click();
    URL.revokeObjectURL(url);
  });

  document.getElementById("exportJsonBtn").addEventListener("click", () => {
    const blob = new Blob([JSON.stringify({ generated_at: new Date().toISOString(), items: currentItems }, null, 2)], {
      type: "application/json",
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "tw-deal-radar-data.json";
    a.click();
    URL.revokeObjectURL(url);
  });

  document.getElementById("resetLocalBtn").addEventListener("click", () => {
    localStorage.removeItem(STORAGE_KEY);
    currentItems = structuredClone(baseItems);
    populateSelects();
    renderOverview();
    document.getElementById("dbStatusMsg").textContent = "↩️ 已還原為預設 60 款種子資料。";
  });

  document.getElementById("copyPostBtn").addEventListener("click", () => {
    navigator.clipboard.writeText(document.getElementById("socialPostOut").value);
  });
  document.getElementById("copyScriptBtn").addEventListener("click", () => {
    navigator.clipboard.writeText(document.getElementById("videoScriptOut").value);
  });
}

/* ---------------- Multi-Platform Daily Digest Tab ---------------- */
const DIGEST_CATS = [
  { id: "featured", num: "01", emoji: "💥", short: "精選", title: "今日超值精選" },
  { id: "coupon", num: "02", emoji: "🎟️", short: "優惠券", title: "優惠券・買一送一" },
  { id: "flash_sale", num: "03", emoji: "⚡", short: "限時特價", title: "限時特價與下殺" },
  { id: "points", num: "04", emoji: "🎁", short: "免費・點數", title: "點數與免費好康" },
  { id: "price_drop", num: "05", emoji: "📉", short: "跨平台低價", title: "酷澎套利・電商低價" },
];

let currentDigest = null;
let digestCatFilter = "all";
let digestSrcFilter = "all";
let digestSortMode = "default";
let digestOnlyProfitable = false;
let digestOnlyNew = false;
let digestSearchQuery = "";

function escHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function fmtNtd(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "";
  return `$${Math.round(Number(v)).toLocaleString("zh-TW")}`;
}

function renderCardProfitBox(it) {
  const netP = Number(it.est_net_profit || 0);
  const netM = it.est_net_margin_pct;
  const buyP = it.buy_price;
  const refP = it.ref_price;
  const spread = Number(it.spread_amount || 0);
  const disc = Number(it.discount_pct || 0);
  const zh = it.discount_zh || "";
  const comps = Array.isArray(it.market_comparisons) ? it.market_comparisons : [];
  const compsHtml = comps.length
    ? `<div class="d-pbox-comps">✅ 跨網實測比價（含蝦皮/momo）：${comps
        .slice(0, 4)
        .map((c) => `${escHtml(c.store)} ${fmtNtd(c.price)}`)
        .join(" · ")}</div>`
    : "";

  // 1. 套利型（精算淨利 >= 60）
  if (netP >= 60) {
    const flow =
      buyP && refP
        ? `進貨 ${fmtNtd(buyP)} → 市場賣 ${fmtNtd(refP)}（價差 ${fmtNtd(refP - buyP)}）`
        : "";
    return `
      <div class="d-pbox d-pbox-arb">
        <div class="d-pbox-top">
          <span class="d-pbox-big-arb">💰 預估淨利 +${fmtNtd(netP)}</span>
          ${netM !== null && netM !== undefined ? `<span class="d-pill-arb">淨利率 ${Number(netM).toFixed(1)}%</span>` : ""}
          ${it.best_channel ? `<span class="d-pill-ch">${escHtml(it.best_channel)}</span>` : ""}
        </div>
        ${flow ? `<div class="d-pbox-sub">${flow}</div>` : ""}
        ${compsHtml}
      </div>`;
  }

  // 2. 經跨網核實、確實比他站便宜的電商下殺
  if (spread > 0) {
    const pct = Math.min(95, Math.max(8, Math.round(disc)));
    const saveBadge =
      `🔥 比他站省 ${fmtNtd(spread)}` +
      (zh ? `（${escHtml(zh)}）` : disc > 0 ? `（-${Math.round(disc)}%）` : "");
    const origStr = it.original_price
      ? `<s>${escHtml(it.original_price)}</s>`
      : refP
      ? `<s>他站最低 ${fmtNtd(refP)}</s>`
      : "";
    return `
      <div class="d-pbox d-pbox-deal">
        <div class="d-pbox-top">
          <span class="d-pbox-big-deal">${escHtml(it.price_highlight || fmtNtd(buyP))}</span>
          <span class="d-pill-save">${saveBadge}</span>
        </div>
        <div class="d-pbox-sub">${origStr}${disc > 0 ? ` ・ 實測比他站低 ${Math.round(disc)}%` : ""}</div>
        <div class="d-pbar"><div class="d-pbar-fill" style="width:${pct}%"></div></div>
        ${compsHtml}
      </div>`;
  }

  // 3. 免費／點數／買一送一，或尚未核實他站市價的商品（不採計賣家灌水原價）
  if (it.price_highlight) {
    if (it.badge_type === "points") {
      return `
        <div class="d-pbox d-pbox-pts">
          <span class="d-pbox-big-pts">🎁 ${escHtml(it.price_highlight)}</span>
          <span class="d-pbox-inline">零成本／高回饋</span>
        </div>`;
    }
    if (it.verification_status === "unverified") {
      return `
        <div class="d-pbox d-pbox-pts">
          <span class="d-pbox-big-deal">${escHtml(it.price_highlight)}</span>
          <span class="d-pbox-inline">尚未查到他站同款報價（已移除賣家自稱原價防誤導）</span>
        </div>`;
    }
    return `
      <div class="d-pbox d-pbox-pts">
        <span class="d-pbox-big-deal">${escHtml(it.price_highlight)}</span>
        ${it.original_price ? `<span class="d-pbox-inline">（${escHtml(it.original_price)}）</span>` : ""}
        ${compsHtml}
      </div>`;
  }
  return "";
}

function renderDigestCardHtml(it) {
  const outUrl = it.affiliate_url || it.url;
  const link = outUrl
    ? `<a class="d-link" href="${escHtml(outUrl)}" target="_blank" rel="${it.affiliate_url ? "sponsored noopener" : "noopener noreferrer"}" data-track="digest" data-track-id="${escHtml(it.title || "")}">立即查看${it.link_label ? `（${escHtml(it.link_label)}）` : ""} ↗</a>`
    : `<span class="d-link muted">現場活動・無網址</span>`;
  const verifyLinks = [];
  if (it.shopee_search_url) {
    verifyLinks.push(`<a class="d-sub-link" href="${escHtml(it.shopee_search_url)}" target="_blank" rel="noopener noreferrer">🔍 蝦皮 ↗</a>`);
  }
  if (it.feebee_search_url) {
    verifyLinks.push(`<a class="d-sub-link" href="${escHtml(it.feebee_search_url)}" target="_blank" rel="noopener noreferrer">🔍 飛比 ↗</a>`);
  }
  const promoCode = (it.promo_code || "").trim();
  const promoBtn = promoCode
    ? `<button type="button" class="d-promo-btn" data-code="${escHtml(promoCode)}">📋 複製代碼：${escHtml(promoCode)}</button>`
    : "";
  const newBadge = it.is_new_today ? `<span class="d-new-badge">🆕 新上榜</span>` : "";
  return `
    <article class="d-card ${(it.est_net_profit || 0) >= 60 ? "d-card-arb" : ""}">
      <div class="d-card-meta">
        ${newBadge}
        ${it.action_tag ? `<span class="d-act-tag">${escHtml(it.action_tag)}</span>` : ""}
        <span class="d-merchant">${escHtml(it.merchant || "精選情報")}</span>
        <span class="d-expiry">${escHtml(it.expiry || "效期未標示")}</span>
        <span class="d-source">${escHtml(it.source_platform || "")}</span>
      </div>
      <h4 class="d-title">${escHtml(it.title || "")}</h4>
      ${renderCardProfitBox(it)}
      ${promoBtn}
      ${it.conditions ? `<p class="d-cond">${escHtml(it.conditions)}</p>` : ""}
      <div class="d-foot">${link}<div class="d-foot-right">${verifyLinks.join("")}</div></div>
    </article>`;
}

function renderDigestView(dg) {
  currentDigest = dg;
  const items = dg.items || [];
  document.getElementById("digestTitle").textContent = `📰 ${dg.title || "省錢懶人包"}`;
  document.getElementById("digestIssueBadge").textContent = dg.issue_label || dg.date || "今日刊";
  document.getElementById("digestEnginePill").textContent = dg.engine ? `AI 引擎：${dg.engine}` : "";

  // Profit Summary KPI 4-tile strip
  const ps = dg.profit_summary || {};
  const arbCount = ps.arbitrage_count ?? items.filter((x) => (x.est_net_profit || 0) >= 60).length;
  const topNet = ps.top_net_profit ?? Math.max(0, ...items.map((x) => Number(x.est_net_profit || 0)));
  const topSpread = ps.top_spread_amount ?? Math.max(0, ...items.map((x) => Number(x.spread_amount || 0)));
  const bestZh = ps.best_discount_zh || "";
  document.getElementById("digestKpiStrip").innerHTML = `
    <div class="dkpi dkpi-arb"><span>🟢 可套利精選</span><strong>${arbCount} 筆</strong></div>
    <div class="dkpi dkpi-arb"><span>💰 單件最高淨利</span><strong>+${fmtNtd(topNet)}</strong></div>
    <div class="dkpi dkpi-deal"><span>🔥 最大現省價差</span><strong>${fmtNtd(topSpread)}</strong></div>
    <div class="dkpi dkpi-deal"><span>📉 最殺折數</span><strong>${escHtml(bestZh || "—")}</strong></div>
  `;

  // Top 3 Profit & Spread Spotlight Strip
  const topArb = [...items]
    .filter((x) => (x.est_net_profit || 0) >= 60)
    .sort((a, b) => (b.est_net_profit || 0) - (a.est_net_profit || 0));
  const topDeal = [...items]
    .filter((x) => (x.est_net_profit || 0) < 60 && (x.spread_amount || 0) > 0)
    .sort((a, b) => (b.spread_amount || 0) - (a.spread_amount || 0));
  const spotlightList = [...topArb.slice(0, 2), ...topDeal.slice(0, 2)].slice(0, 3);
  const spotEl = document.getElementById("digestSpotlight");
  if (spotlightList.length) {
    spotEl.innerHTML =
      `<div class="dspot-head">⚡ 今日最大利潤／價差速報（一眼看重點）</div><div class="dspot-grid">` +
      spotlightList
        .map((it) => {
          const isArb = (it.est_net_profit || 0) >= 60;
          const headline = isArb
            ? `💰 淨利 +${fmtNtd(it.est_net_profit)}（${Number(it.est_net_margin_pct || 0).toFixed(0)}%｜${escHtml(it.best_channel || "")}）`
            : `🔥 現省 ${fmtNtd(it.spread_amount)}${it.discount_zh ? `（${escHtml(it.discount_zh)}）` : ""}`;
          const sub =
            it.buy_price && it.ref_price
              ? `${isArb ? "進貨" : "特價"} ${fmtNtd(it.buy_price)} → ${isArb ? "市價" : "原價"} ${fmtNtd(it.ref_price)}`
              : escHtml(it.price_highlight || "");
          return `
            <a class="dspot-card ${isArb ? "arb" : "deal"}" href="${escHtml(it.affiliate_url || it.url || "#")}" target="_blank" rel="${it.affiliate_url ? "sponsored noopener" : "noopener noreferrer"}" data-track="spotlight" data-track-id="${escHtml(it.title || "")}">
              <div class="dspot-badge">${headline}</div>
              <div class="dspot-title">${escHtml(it.merchant)}｜${escHtml(it.title)}</div>
              <div class="dspot-sub">${sub}</div>
            </a>`;
        })
        .join("") +
      `</div>`;
  } else {
    spotEl.innerHTML = "";
  }

  const stats = dg.source_stats || {};
  const statsStr = Object.entries(stats)
    .filter(([, v]) => v > 0)
    .map(([k, v]) => `${k} ${v}`)
    .join(" · ");
  const vs = dg.verification_stats || {};
  let shieldHtml = "";
  if (vs.verified_cheaper || vs.rejected_fake_or_overpriced) {
    const rejList = (vs.rejected_samples || [])
      .map((r) => {
        const cStr = (r.comparisons || []).slice(0, 2).map((x) => `${escHtml(x.store)} ${fmtNtd(x.price)}`).join(" / ");
        return `<li><strong>${escHtml(r.merchant)}</strong> ${escHtml(r.title)}（標價 ${fmtNtd(r.listed_price)} → 他站：${cStr}）</li>`;
      })
      .join("");
    shieldHtml = `
      <details class="d-verify-shield">
        <summary>🛡️ 跨網防灌水核實（蝦皮/momo/Yahoo/酷澎）：已驗證 <strong>${vs.verified_cheaper || 0}</strong> 筆確實低於市價 ｜ 已自動剔除 <strong>${vs.rejected_fake_or_overpriced || 0}</strong> 筆灌水原價／他站更貴商品（點此看被攔截清單）</summary>
        ${rejList ? `<ul>${rejList}</ul>` : ""}
      </details>`;
  }
  document.getElementById("digestMeta").innerHTML =
    `資料區間：<strong>${escHtml(dg.window_text || "")}</strong> ｜ ` +
    `參考 <strong>${dg.raw_count || 0}</strong> 則情報・本期收錄 <strong>${items.length}</strong> 則` +
    (statsStr ? `<div class="digest-stats-line">來源分布：${escHtml(statsStr)}</div>` : "") +
    shieldHtml;
  const noteEl = document.getElementById("digestEditorNote");
  noteEl.textContent = dg.editor_note || "";
  noteEl.style.display = dg.editor_note ? "block" : "none";
  document.getElementById("digestDisclosure").textContent =
    dg.disclosure || "本頁記錄刊出時的價格與條件，部分連結含分潤。";

  // Category tabs
  const byCat = {};
  const srcs = [];
  for (const it of items) {
    const c = it.category || "flash_sale";
    (byCat[c] = byCat[c] || []).push(it);
    if (it.source_platform && !srcs.includes(it.source_platform)) srcs.push(it.source_platform);
  }
  const catTabs = document.getElementById("digestCatTabs");
  catTabs.innerHTML =
    `<button class="d-tab ${digestCatFilter === "all" ? "active" : ""}" data-cat="all">全部 (${items.length})</button>` +
    DIGEST_CATS.filter((c) => (byCat[c.id] || []).length > 0)
      .map(
        (c) =>
          `<button class="d-tab ${digestCatFilter === c.id ? "active" : ""}" data-cat="${c.id}">${c.emoji} ${c.short} (${byCat[c.id].length})</button>`
      )
      .join("");
  catTabs.querySelectorAll(".d-tab").forEach((b) =>
    b.addEventListener("click", () => {
      digestCatFilter = b.dataset.cat;
      renderDigestView(currentDigest);
    })
  );

  // Source chips
  const srcBar = document.getElementById("digestSrcChips");
  srcBar.innerHTML =
    `<button class="d-src ${digestSrcFilter === "all" ? "active" : ""}" data-src="all">全部來源</button>` +
    srcs
      .map(
        (s) =>
          `<button class="d-src ${digestSrcFilter === s ? "active" : ""}" data-src="${escHtml(s)}">${escHtml(s)}</button>`
      )
      .join("");
  srcBar.querySelectorAll(".d-src").forEach((b) =>
    b.addEventListener("click", () => {
      digestSrcFilter = b.dataset.src;
      renderDigestView(currentDigest);
    })
  );

  const passesFilters = (it) => {
    if (digestCatFilter !== "all" && (it.category || "flash_sale") !== digestCatFilter) return false;
    if (digestSrcFilter !== "all" && it.source_platform !== digestSrcFilter) return false;
    if (digestOnlyProfitable && !((it.est_net_profit || 0) >= 60 || (it.spread_amount || 0) >= 150)) return false;
    if (digestOnlyNew && !it.is_new_today) return false;
    if (digestSearchQuery) {
      const hay = `${it.merchant || ""} ${it.title || ""} ${it.conditions || ""} ${it.promo_code || ""} ${it.source_platform || ""}`.toLowerCase();
      if (!hay.includes(digestSearchQuery)) return false;
    }
    return true;
  };

  const secWrap = document.getElementById("digestSections");
  // 若選了「淨利最高 / 省最多金額 / 折數最低」，直接跨分類按數值由高到低一覽排行！
  if (digestSortMode !== "default") {
    const flat = items.filter(passesFilters);
    if (digestSortMode === "profit") {
      flat.sort((a, b) => (b.est_net_profit || -1) - (a.est_net_profit || -1) || (b.spread_amount || 0) - (a.spread_amount || 0));
    } else if (digestSortMode === "spread") {
      flat.sort((a, b) => (b.spread_amount || 0) - (a.spread_amount || 0) || (b.est_net_profit || 0) - (a.est_net_profit || 0));
    } else if (digestSortMode === "discount") {
      flat.sort((a, b) => (b.discount_pct || 0) - (a.discount_pct || 0) || (b.spread_amount || 0) - (a.spread_amount || 0));
    }
    const labels = {
      profit: "💰 依預估套利淨利由高到低排行",
      spread: "💵 依現省價差金額由高到低排行",
      discount: "📉 依折扣力度（折數最低）由高到低排行",
    };
    secWrap.innerHTML = flat.length
      ? `<section class="d-section">
          <div class="d-sec-head"><span class="d-sec-num">TOP</span><h3>${labels[digestSortMode]}</h3><span class="d-sec-cnt">${flat.length} 則</span></div>
          <div class="d-card-grid">${flat.map(renderDigestCardHtml).join("")}</div>
        </section>`
      : `<div class="d-empty">目前篩選條件下無符合的情報項目。</div>`;
    return;
  }

  // 預設分類檢視（每個分類內優先把可套利與高價差排前面）
  const blocks = [];
  for (const meta of DIGEST_CATS) {
    if (digestCatFilter !== "all" && digestCatFilter !== meta.id) continue;
    const list = (byCat[meta.id] || [])
      .filter(passesFilters)
      .sort((a, b) => (b.est_net_profit || 0) - (a.est_net_profit || 0) || (b.spread_amount || 0) - (a.spread_amount || 0));
    if (!list.length) continue;
    blocks.push(`
      <section class="d-section">
        <div class="d-sec-head">
          <span class="d-sec-num">${meta.num}</span>
          <h3>${meta.emoji} ${meta.title}</h3>
          <span class="d-sec-cnt">${list.length} 則</span>
        </div>
        <div class="d-card-grid">${list.map((it, i) => foldWrap(renderDigestCardHtml(it), i, meta.id)).join("")}</div>
        ${foldButton(list.length, meta.id)}
      </section>`);
  }
  secWrap.innerHTML =
    blocks.join("") || `<div class="d-empty">目前篩選條件下無符合的情報項目。</div>`;
}

// 手機版每個分類先顯示前 FOLD_LIMIT 則，其餘按「看更多」展開，避免首頁長達上萬像素
const FOLD_LIMIT = 4;
const digestExpanded = new Set();
function isNarrow() {
  return window.matchMedia && window.matchMedia("(max-width: 640px)").matches;
}
function foldWrap(html, idx, secId) {
  if (!isNarrow() || idx < FOLD_LIMIT || digestExpanded.has(secId) || digestSearchQuery) return html;
  return html.replace('<article class="d-card', '<article hidden class="d-card');
}
function foldButton(total, secId) {
  if (!isNarrow() || total <= FOLD_LIMIT || digestExpanded.has(secId) || digestSearchQuery) return "";
  return `<button type="button" class="d-more-btn" data-sec="${escHtml(secId)}">看更多 ${total - FOLD_LIMIT} 則 ▾</button>`;
}

async function loadDigestUrl(url) {
  const resp = await fetch(url, { cache: "no-store" });
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  const dg = await resp.json();
  digestCatFilter = "all";
  digestSrcFilter = "all";
  renderDigestView(dg);
}

async function initDigestTab() {
  const archSel = document.getElementById("digestArchiveSelect");
  try {
    await loadDigestUrl("digest.json");
  } catch {
    document.getElementById("digestMeta").textContent =
      "尚未產生 digest.json，請執行：PYTHONPATH=src python3 -m tw_deal_radar.cli build-digest";
  }
  try {
    const aResp = await fetch("digest_archive/index.json", { cache: "no-store" });
    if (aResp.ok) {
      const list = await aResp.json();
      archSel.innerHTML =
        `<option value="">最新一期</option>` +
        list
          .map(
            (a) =>
              `<option value="digest_archive/${escHtml(a.date)}.json">${escHtml(a.issue_label)}（${a.count} 則｜${escHtml(a.engine || "")}）</option>`
          )
          .join("");
    }
  } catch {
    /* ignore archive list error */
  }
  archSel?.addEventListener("change", async () => {
    await loadDigestUrl(archSel.value || "digest.json");
  });
  document.getElementById("copyLineDigestBtn")?.addEventListener("click", () => {
    if (currentDigest?.line_post) navigator.clipboard.writeText(currentDigest.line_post);
  });
  document.getElementById("copyThreadsDigestBtn")?.addEventListener("click", () => {
    if (currentDigest?.threads_post) navigator.clipboard.writeText(currentDigest.threads_post);
  });
  document.querySelectorAll("#digestSortBar .d-sort").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#digestSortBar .d-sort").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      digestSortMode = btn.dataset.sort;
      if (currentDigest) renderDigestView(currentDigest);
    });
  });
  document.getElementById("digestOnlyProfitable")?.addEventListener("change", (e) => {
    digestOnlyProfitable = Boolean(e.target.checked);
    if (currentDigest) renderDigestView(currentDigest);
  });
  document.getElementById("digestOnlyNew")?.addEventListener("change", (e) => {
    digestOnlyNew = Boolean(e.target.checked);
    if (currentDigest) renderDigestView(currentDigest);
  });
  document.getElementById("digestSearchInput")?.addEventListener("input", (e) => {
    digestSearchQuery = (e.target.value || "").trim().toLowerCase();
    if (currentDigest) renderDigestView(currentDigest);
  });
  document.getElementById("digestSections")?.addEventListener("click", (e) => {
    const more = e.target.closest(".d-more-btn");
    if (more) {
      digestExpanded.add(more.dataset.sec);
      if (currentDigest) renderDigestView(currentDigest);
      return;
    }
    const btn = e.target.closest(".d-promo-btn");
    if (!btn) return;
    const code = btn.dataset.code || "";
    navigator.clipboard?.writeText(code);
    const old = btn.textContent;
    btn.textContent = `✅ 已複製：${code}`;
    setTimeout(() => {
      btn.textContent = old;
    }, 1400);
  });
}

init();
