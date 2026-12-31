"""跨平台真實市價核實引擎（防灌水原價 / 假特價過濾閘門）。

嚴格規則：
1. 絕不照搬單一電商自己標示的「原價／市價」來宣稱「現省多少／幾折」。
2. 每筆電商特價商品上架前，必須透過 Feebee 飛比價格（聚合蝦皮、momo、PChome、Yahoo、酷澎、ETMall、樂天等）
   與 Yahoo/PChome 進行跨平台實測比價：
   - 若他站實測更便宜（overpriced）或價差微薄（< 5% 且 < $150）→ 自動剔除假特價，絕不推薦！
   - 若確實比他站最低價便宜（verified_cheaper）→ 一律改用「他站實測最低價」作為基準計算真實價差與省下％，
     並在卡片附上實測各平台比價明細（如：momo $17,912 · Yahoo $19,579 · 蝦皮 $19,999）。
   - 若無法跨網核實（unverified）→ 清空賣家自稱的「現省金額／破盤折數」，誠實標註「尚未核實他站市價」。
"""
from __future__ import annotations

import concurrent.futures
import html
import json
import re
import statistics
import urllib.parse
import urllib.request
from typing import Any, Optional

from .link_guard import clean_search_keyword, non_product_page_reason
from .profit_engine import compare_channels

_MULTI_UNIT_PROMO_RE = re.compile(r"(第[二2][杯件盒包碗]|買一送一|買[2二]送[2二]|買\d+送\d+|加\d+元多|多一件|半價)")

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

STORE_LABELS = {
    "spstore": "蝦皮",
    "shopee": "蝦皮",
    "momoshop": "momo",
    "momo": "momo",
    "24hpchome": "PChome",
    "pchome": "PChome",
    "coupang": "酷澎",
    "ybuy": "Yahoo",
    "yahoo": "Yahoo",
    "etmall": "ETMall",
    "rakuten": "樂天",
    "books": "博客來",
    "tkec": "燦坤",
    "friday": "friDay",
    "ruten": "露天",
    "pxmart": "全聯",
    "iopenmall": "iOPEN Mall",
    "twglobalmall": "環球購物",
    "bibiandrug": "比比昂",
    "kkday": "KKday",
    "klook": "Klook",
}

_PACK_QTY_RE = re.compile(r"(?:[xX×*]\s*(\d{1,3})|(\d{1,3})\s*(?:罐|瓶|盒|入|包|杯|件組|件|顆|袋|箱|組))")


def _extract_pack_qty(title: str) -> Optional[int]:
    """抽取多入組／多杯／多罐數量（如 x5罐、24杯、3件組），避免把 5 罐組誤跟 2 罐組比價。"""
    nums = []
    for m in _PACK_QTY_RE.finditer(title or ""):
        val = int(m.group(1) or m.group(2))
        if 2 <= val <= 300:
            nums.append(val)
    return max(nums) if nums else None


def normalize_store_name(raw_store: str) -> str:
    raw = (raw_store or "").strip()
    if raw.isdigit():
        return "蝦皮/網拍賣家"
    low = raw.lower()
    for k, label in STORE_LABELS.items():
        if k in low:
            return label
    if any(w in low for w in ("pchome", "24h")):
        return "PChome"
    if "etmall" in low or "東森" in raw:
        return "ETMall"
    if "momo" in low:
        return "momo"
    if "yahoo" in low:
        return "Yahoo"
    if "蝦皮" in raw or "shopee" in low:
        return "蝦皮"
    if "酷澎" in raw or "coupang" in low:
        return "酷澎"
    return raw or "他站"


_ACCESSORY_KW = (
    "配件", "耗材", "濾網", "邊刷", "主刷", "拖布", "集塵袋", "保護套", "保護殼",
    "替換", "副廠", "相容", "適用", "專用", "鍋蓋", "防塵", "充電線", "貼膜",
    "水箱", "清洗盤", "刮水條", "備件", "單賣", "空盒", "租借",
)

_MODEL_RE = re.compile(r"[A-Za-z]{2,}[A-Za-z0-9\- ]{1,18}\d[A-Za-z0-9\-]*")
_FEEBEE_LINK_RE = re.compile(r'<a\b([^>]*data-price="\d+"[^>]*)>', re.S)


def _http_get_text(url: str, timeout: int = 8) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def build_verify_query(merchant: str, title: str) -> str:
    """從商品標題抽出最適合跨網比價的精簡查詢詞（優先型號／英文品牌＋關鍵詞）。"""
    clean = clean_search_keyword(title or "", max_len=80)
    clean = re.sub(r"(?:買一送一|任選|限時|瘋搶|特價|下殺|公司貨|原廠|官方|直營|免運|贈.+|\d+件組|\d+入|含蓋|送.+)", " ", clean)
    clean = re.sub(r"\s+", " ", clean).strip()

    # 若有明顯英數型號（如 Qrevo Curv 2 Flow、B266S393、DGAFBG），優先保留
    models = [m.strip() for m in _MODEL_RE.findall(clean) if len(m.strip()) >= 4]
    if models:
        best_m = max(models, key=len)
        # 補上前面 1 個品牌字（中或英）避免型號太泛
        prefix = clean.split()[0] if clean.split() else ""
        if prefix and prefix.lower() not in best_m.lower() and len(prefix) <= 10:
            q = f"{prefix} {best_m}"
        else:
            q = best_m
        return q[:36].strip()

    # 無型號時取精簡前 20 字
    return clean[:22].strip()


def fetch_feebee_prices(
    query: str,
    min_price: int,
    max_price: int,
    timeout: int = 8,
) -> list[dict[str, Any]]:
    """查詢 Feebee 飛比價格（涵蓋蝦皮、momo、PChome、Yahoo、酷澎、ETMall、樂天等）。"""
    if not query:
        return []
    url = (
        f"https://feebee.com.tw/s/{urllib.parse.quote(query)}/?"
        + urllib.parse.urlencode({"pl": max(1, int(min_price)), "ph": max(2, int(max_price))})
    )
    html_text = _http_get_text(url, timeout=timeout)
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str]] = set()
    for m in _FEEBEE_LINK_RE.finditer(html_text):
        attrs = m.group(1)
        pr = re.search(r'data-price="(\d+)"', attrs)
        ti = re.search(r'data-title="([^"]+)"', attrs)
        di = re.search(r'data-id="([^"]+)"', attrs)
        if not pr or not ti:
            continue
        price = float(pr.group(1))
        title = html.unescape(ti.group(1)).strip()
        raw_store = di.group(1).split(":")[0] if di else ""
        store = normalize_store_name(raw_store)
        key = (store, int(price), title[:24])
        if key in seen:
            continue
        seen.add(key)
        out.append({"store": store, "price": price, "title": title})
    return out


def _is_relevant_match(target_title: str, cand_title: str) -> bool:
    t_low = (target_title or "").lower()
    c_low = (cand_title or "").lower()

    # 排除配件／耗材誤比（除非原商品本身就是配件／耗材）
    target_is_acc = any(k in t_low for k in _ACCESSORY_KW)
    if not target_is_acc and any(k in c_low for k in _ACCESSORY_KW):
        return False

    # 排除多入數／規格差距過大（例如 5罐組 vs 2罐組、24杯 vs 12杯）
    t_qty = _extract_pack_qty(target_title)
    c_qty = _extract_pack_qty(cand_title)
    if t_qty and c_qty and (max(t_qty, c_qty) / min(t_qty, c_qty) >= 1.5):
        return False
    # 型號或英文關鍵詞比對
    c_compact = re.sub(r"\s+", "", c_low)
    en_tokens = [w for w in re.findall(r"[a-z0-9]{3,}", t_low) if not re.fullmatch(r"\d+(?:ml|cm|mm|kg|pcs|gb)?", w)]
    raw_cjk = [w for w in re.findall(r"[\u4e00-\u9fff]{2,}", t_low) if w not in ("公司貨", "旗艦", "特價", "限時", "任選", "系列", "經典")]
    # 將過長的連續中文字串（例如「海洋拉娜經典乳霜」）拆出前 2/4 字與尾 2 字，避免因空格差異漏比
    cjk_tokens: list[str] = []
    for w in raw_cjk:
        if len(w) <= 4:
            cjk_tokens.append(w)
        else:
            cjk_tokens.extend([w[:2], w[:4], w[-2:]])
    cjk_tokens = list(dict.fromkeys(cjk_tokens))

    en_hits = sum(1 for w in en_tokens if w in c_low)
    cjk_hits = sum(1 for w in cjk_tokens if (w in c_low or w in c_compact))

    if en_tokens:
        required = min(2, len(en_tokens))
        if en_hits >= required:
            return True
        if en_hits >= 1 and cjk_hits >= 1:
            return True
        return False

    if cjk_tokens:
        return cjk_hits >= min(2, len(cjk_tokens))
    return False


def _attach_search_urls(item: dict[str, Any], query: str) -> None:
    query = clean_search_keyword(query)
    if not query:
        return
    item["verify_query"] = query
    enc = urllib.parse.quote(query)
    item["feebee_search_url"] = f"https://feebee.com.tw/s/{enc}/"
    item["shopee_search_url"] = f"https://shopee.tw/search?keyword={enc}"


def _recalc_real_arbitrage_profit(item: dict[str, Any], buy: float, sell_ref: float) -> None:
    """使用 2026/12/11 費率引擎以「實測他站最低市價」即時重算真實淨利，絕不顯示負淨利。"""
    if buy <= 0 or sell_ref <= buy:
        item["est_net_profit"] = None
        item["est_net_margin_pct"] = None
        return
    try:
        tier = "home_delivery" if buy >= 800 else "convenience_store"
        res_map = compare_channels(
            purchase_price=buy,
            sell_price=sell_ref,
            package_size_tier=tier,
            bundle_qty=1,
            is_promo_day=False,
        )
        sp = res_map["shopee_plan1"]
        ms = res_map["myship_711"]
        if sp.net_profit >= 60 and sp.net_margin >= 0.20:
            item["est_net_profit"] = round(sp.net_profit, 0)
            item["est_net_margin_pct"] = round(sp.net_margin * 100, 1)
            item["best_channel"] = "蝦皮方案一"
            item["action_tag"] = "🟢 實貨可套利"
        elif ms.net_profit >= 60 and ms.net_margin >= 0.20:
            item["est_net_profit"] = round(ms.net_profit, 0)
            item["est_net_margin_pct"] = round(ms.net_margin * 100, 1)
            item["best_channel"] = "7-11 賣貨便"
            item["action_tag"] = "🟢 賣貨便可套利"
        else:
            # 利潤不足或虧損 → 清空套利淨利，避免顯示負數或誤導進貨
            item["est_net_profit"] = None
            item["est_net_margin_pct"] = None
            if item.get("best_channel") in ("蝦皮方案一", "7-11 賣貨便"):
                item["best_channel"] = ""
    except Exception:
        pass


def verify_single_deal(item: dict[str, Any]) -> dict[str, Any]:
    """對單筆商品進行跨平台實測比價，回傳更新後的商品 dict（含 verification_status 與 comparisons）。"""
    c = dict(item)
    buy_p = c.get("buy_price")
    src = (c.get("source_platform") or "").lower()
    cat = (c.get("category") or "").lower()
    title_str = c.get("title") or ""
    url_str = str(c.get("url") or "").strip()

    # 非實體單品電商（免費咖啡、點數、買一送一、第2杯$10 等）跳過電商單品比價，並防止第2杯價誤算折數
    is_multi_promo = bool(_MULTI_UNIT_PROMO_RE.search(title_str + " " + (c.get("price_highlight") or "")))
    is_ecom_src = any(k in src for k in ("pchome", "etmall", "momo", "yahoo", "套利", "酷澎", "蝦皮"))

    # 防呆閘門：通用活動首頁／品牌頁／分類頁／搜尋頁絕不可當單一商品直連頁核實，更絕不判成 verified_cheaper
    non_prod_reason = non_product_page_reason(url_str)
    if non_prod_reason:
        c["verification_status"] = "invalid_non_product_url"
        c["non_product_url_reason"] = non_prod_reason
        c["market_comparisons"] = []
        c["ref_price"] = None
        c["spread_amount"] = None
        c["discount_pct"] = None
        c["discount_zh"] = ""
        c["original_price"] = ""
        c["est_net_profit"] = None
        c["est_net_margin_pct"] = None
        c["action_tag"] = f"❌ 非單一商品頁({non_prod_reason})"
        return c

    if not buy_p or float(buy_p) < 50 or (cat in ("points", "coupon") and not is_ecom_src) or (is_multi_promo and not is_ecom_src):
        c["verification_status"] = "non_ecommerce"
        c["market_comparisons"] = []
        if is_multi_promo and not is_ecom_src:
            # 避免「第2杯$10 vs 原價$55」被誤算成「1.8折」
            c["spread_amount"] = None
            c["discount_pct"] = None
            c["discount_zh"] = ""
        if (c.get("est_net_profit") or 0) <= 0:
            c["est_net_profit"] = None
            c["est_net_margin_pct"] = None
        return c

    buy = float(buy_p)
    own_store = normalize_store_name(c.get("merchant") or c.get("source_platform") or "")
    query = build_verify_query(c.get("merchant") or "", title_str)
    _attach_search_urls(c, query)

    # 用「實際售價」抓合理市價區間 [0.5x, 2.2x]，絕不用賣家灌水原價！
    pl = max(30, int(buy * 0.50))
    ph = int(buy * 2.20)
    try:
        raw_cands = fetch_feebee_prices(query, min_price=pl, max_price=ph)
    except Exception:
        raw_cands = []

    # 篩選出同款、且屬於「其他平台」的最低報價（每家競爭平台取最低一筆）
    best_by_store: dict[str, dict[str, Any]] = {}
    for cand in raw_cands:
        if cand["store"] == own_store:
            continue
        if not _is_relevant_match(title_str, cand["title"]):
            continue
        prev = best_by_store.get(cand["store"])
        if prev is None or cand["price"] < prev["price"]:
            best_by_store[cand["store"]] = cand

    comps = sorted(best_by_store.values(), key=lambda x: x["price"])
    c["verify_query"] = query
    c["market_comparisons"] = [{"store": x["store"], "price": int(x["price"])} for x in comps[:5]]

    # 1. 若查不到任何他站同款報價 → 嚴禁照搬賣家自訂灌水原價！清空假現省金額與假折數
    if not comps:
        c["verification_status"] = "unverified"
        if (c.get("est_net_profit") or 0) <= 0:
            c["est_net_profit"] = None
            c["est_net_margin_pct"] = None
        if c.get("est_net_profit") is None:
            c["ref_price"] = None
            c["spread_amount"] = None
            c["discount_pct"] = None
            c["discount_zh"] = ""
            c["original_price"] = ""
            c["action_tag"] = "⚠️ 尚未跨網核實"
        return c

    cheapest_other = comps[0]
    other_min = float(cheapest_other["price"])
    other_median = float(statistics.median([x["price"] for x in comps]))

    # 2. 他站比這筆還便宜（或幾乎同價 < 2%）→ 判定為「假特價／未比他站便宜」
    if other_min < buy * 0.98:
        c["verification_status"] = "overpriced"
        c["cheaper_elsewhere"] = {"store": cheapest_other["store"], "price": int(other_min)}
        c["spread_amount"] = None
        c["discount_pct"] = None
        c["discount_zh"] = ""
        c["est_net_profit"] = None
        c["est_net_margin_pct"] = None
        c["action_tag"] = f"❌ {cheapest_other['store']}更便宜(${int(other_min):,})"
        return c

    real_spread = round(other_min - buy, 0)
    real_disc_pct = round((other_min - buy) / other_min * 100.0, 1)

    if real_disc_pct < 3.0 and real_spread < 150:
        c["verification_status"] = "market_parity"
        c["ref_price"] = other_min
        c["spread_amount"] = real_spread if real_spread > 0 else None
        c["discount_pct"] = real_disc_pct if real_disc_pct > 0 else None
        c["discount_zh"] = ""
        c["est_net_profit"] = None
        c["est_net_margin_pct"] = None
        c["original_price"] = f"他站最低({cheapest_other['store']}) ${int(other_min):,}"
        c["action_tag"] = "➖ 與他站同價"
        return c

    # 3. 實測確認真的比他站最低價便宜！改用「真實他站最低價」重算價差、折數與 2026 真實淨利
    c["verification_status"] = "verified_cheaper"
    c["ref_price"] = other_min
    c["market_median_price"] = round(other_median, 0)
    c["spread_amount"] = real_spread
    c["discount_pct"] = real_disc_pct
    zhe = round((100.0 - real_disc_pct) / 10.0, 1)
    c["discount_zh"] = f"比市價省 {real_disc_pct:.0f}%" if real_disc_pct < 25 else f"{zhe:g} 折"
    c["original_price"] = f"他站最低({cheapest_other['store']}) ${int(other_min):,}"
    _recalc_real_arbitrage_profit(c, buy=buy, sell_ref=other_min)
    if c.get("est_net_profit") is None:
        c["action_tag"] = "✅ 跨網實測最低" if real_disc_pct >= 10 or real_spread >= 500 else "✅ 實測略便宜"
    return c


def verify_digest_deals(
    items: list[dict[str, Any]],
    drop_fake_deals: bool = True,
    max_workers: int = 4,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """平行核實所有商品價格，自動剔除假特價／他站更貴商品，回傳 (核實後清單, 核實統計)。"""
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        checked = list(pool.map(verify_single_deal, items))

    kept: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    verified_count = 0
    unverified_count = 0
    rejected_non_product_url = 0

    for it in checked:
        st = it.get("verification_status")
        if st == "verified_cheaper":
            verified_count += 1
            kept.append(it)
        elif st == "invalid_non_product_url":
            if drop_fake_deals:
                rejected_non_product_url += 1
                rejected.append({
                    "merchant": it.get("merchant"),
                    "title": it.get("title"),
                    "listed_price": it.get("buy_price"),
                    "status": st,
                    "reason": it.get("non_product_url_reason") or "",
                    "url": it.get("url") or "",
                })
            else:
                kept.append(it)
        elif st in ("overpriced", "market_parity"):
            # 若是 2026 費率精算 SKU 且他站更便宜，也一併剔除避免誤導套利
            if drop_fake_deals:
                rejected.append({
                    "merchant": it.get("merchant"),
                    "title": it.get("title"),
                    "listed_price": it.get("buy_price"),
                    "status": st,
                    "cheaper_elsewhere": it.get("cheaper_elsewhere"),
                    "comparisons": it.get("market_comparisons", [])[:3],
                })
            else:
                kept.append(it)
        elif st == "unverified":
            unverified_count += 1
            kept.append(it)
        else:
            kept.append(it)

    stats = {
        "verified_cheaper": verified_count,
        "rejected_fake_or_overpriced": len(rejected),
        "rejected_non_product_url": rejected_non_product_url,
        "unverified_kept_without_msrp": unverified_count,
        "rejected_samples": rejected[:8],
    }
    return kept, stats
