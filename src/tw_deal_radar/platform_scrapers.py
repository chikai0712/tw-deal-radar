"""台灣 5 大電商公開搜尋解析模組（整併自 tw-price-compare/scrapers.py，100% Python 標準函式庫）。

支援平台：
  - PChome 24h（官方搜尋 JSON API）
  - momo 購物網（解析 Next.js self.__next_f goodsInfoList）
  - Yahoo 購物中心（解析 isoredux-data JSON）
  - ETMall 東森購物（官方搜尋 JSON API）
  - Shopee 蝦皮（官方聯盟 GraphQL API，需環境變數 SHOPEE_APP_ID / SHOPEE_APP_SECRET）

每個函式皆回傳統一格式的 list[dict]：
  platform, item_id, name, price, list_price, rating, reviews, sales_text, url, image, is_ad, commission_rate
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.parse
import urllib.request
from typing import Any, Optional

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_HEADERS = {
    "User-Agent": UA,
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
}
DEFAULT_TIMEOUT = 15

_NEXT_F = re.compile(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)')
_ISOREDUX = re.compile(r'<script[^>]*id="isoredux-data"[^>]*>(.*?)</script>', re.S)

SHOPEE_ENDPOINT = "https://open-api.affiliate.shopee.tw/graphql"
SHOPEE_QUERY = """
query($keyword: String, $page: Int, $limit: Int) {
  productOfferV2(keyword: $keyword, page: $page, limit: $limit, sortType: 2) {
    nodes {
      itemId productName price priceMin priceMax
      commissionRate sales ratingStar shopName
      imageUrl productLink offerLink
    }
    pageInfo { page limit hasNextPage }
  }
}"""


def _num(val: Any) -> Optional[float]:
    if val is None:
        return None
    s = re.sub(r"[^\d.]", "", str(val))
    try:
        return float(s) if s else None
    except ValueError:
        return None


def _http_get_text(url: str, timeout: int = DEFAULT_TIMEOUT) -> str:
    req = urllib.request.Request(url, headers=DEFAULT_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def _http_get_json(url: str, timeout: int = DEFAULT_TIMEOUT) -> dict[str, Any]:
    return json.loads(_http_get_text(url, timeout=timeout))


def _http_post_json(url: str, payload: str, headers: dict[str, str], timeout: int = DEFAULT_TIMEOUT) -> dict[str, Any]:
    req = urllib.request.Request(url, data=payload.encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


# ---------------------------------------------------------------- PChome 24h
def parse_pchome(data: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for p in data.get("Prods") or []:
        pid = p.get("Id")
        if not pid:
            continue
        pic = p.get("PicB") or ""
        rows.append({
            "platform": "PChome",
            "item_id": str(pid),
            "name": (p.get("Name") or "").strip(),
            "price": _num(p.get("Price")),
            "list_price": _num(p.get("OriginPrice")),
            "rating": p.get("ratingValue"),
            "reviews": p.get("reviewCount"),
            "sales_text": "",
            "url": f"https://24h.pchome.com.tw/prod/{pid}",
            "image": ("https://cs-a.ecimg.tw" + pic) if pic else "",
            "is_ad": False,
            "commission_rate": None,
        })
    return rows


def search_pchome(keyword: str, pages: int = 1, page_size: int = 20, delay: float = 0.8) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for page in range(1, max(1, pages) + 1):
        url = (
            "https://ecshweb.pchome.com.tw/search/v4.3/all/results?"
            + urllib.parse.urlencode({"q": keyword, "page": page, "pageCount": page_size})
        )
        data = _http_get_json(url)
        out.extend(parse_pchome(data))
        if page >= int(data.get("TotalPage") or 1):
            break
        if delay > 0:
            time.sleep(delay)
    return out


# ---------------------------------------------------------------- momo
def _extract_json_array(text: str, key: str) -> list[dict[str, Any]]:
    needle = f'"{key}":['
    idx = text.find(needle)
    if idx < 0:
        return []
    start = text.index("[", idx)
    arr, _ = json.JSONDecoder().raw_decode(text[start:])
    return arr if isinstance(arr, list) else []


def parse_momo(html_text: str) -> list[dict[str, Any]]:
    buf = "".join(json.loads('"' + m + '"') for m in _NEXT_F.findall(html_text))
    rows: list[dict[str, Any]] = []
    for g in _extract_json_array(buf, "goodsInfoList"):
        code = g.get("goodsCode") or g.get("goodsId") or str((g.get("action") or {}).get("actionValue") or "")
        rows.append({
            "platform": "momo",
            "item_id": str(code),
            "name": (g.get("goodsName") or "").strip(),
            "price": _num(g.get("SALE_PRICE") or g.get("goodsPrice")),
            "list_price": _num(g.get("goodsPriceOri")),
            "rating": _num(g.get("rating")),
            "reviews": int(_num(g.get("ratingTimes")) or 0),
            "sales_text": (g.get("totalSalesInfo") or {}).get("text", ""),
            "url": f"https://www.momoshop.com.tw/goods/GoodsDetail.jsp?i_code={code}",
            "image": g.get("imgUrl", ""),
            "is_ad": bool(g.get("isAdGoods")) and str(g.get("isAdGoods")) not in ("0", "false", "N"),
            "commission_rate": None,
        })
    return rows


def search_momo(keyword: str, pages: int = 1, delay: float = 0.8) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for page in range(1, max(1, pages) + 1):
        url = (
            "https://www.momoshop.com.tw/search/"
            + urllib.parse.quote(keyword)
            + "?"
            + urllib.parse.urlencode({"curPage": page})
        )
        out.extend(parse_momo(_http_get_text(url)))
        if page < pages and delay > 0:
            time.sleep(delay)
    return out


# ---------------------------------------------------------------- Yahoo 購物中心
def parse_yahoo(html_text: str) -> list[dict[str, Any]]:
    m = _ISOREDUX.search(html_text)
    if not m:
        return []
    data = json.loads(m.group(1))
    hits = (((data.get("search") or {}).get("ecsearch") or {}).get("hits")) or []
    rows: list[dict[str, Any]] = []
    for h in hits:
        item_url = h.get("ec_item_url") or (h.get("pres_data") or {}).get("producturl", "")
        fallback_id = (re.findall(r"(\d+)(?:\.html)?$", item_url) or [None])[0]
        rows.append({
            "platform": "Yahoo",
            "item_id": str(h.get("ec_productno") or fallback_id or ""),
            "name": (h.get("ec_title") or "").strip(),
            "price": _num(h.get("ec_price")),
            "list_price": _num(h.get("ec_listprice")),
            "rating": _num(h.get("ec_global_rating")),
            "reviews": int(_num(h.get("ec_rating_count")) or 0),
            "sales_text": h.get("ec_storename", ""),
            "url": item_url,
            "image": h.get("ec_image", ""),
            "is_ad": False,
            "commission_rate": None,
        })
    return rows


def search_yahoo(keyword: str, pages: int = 1, delay: float = 0.8) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for page in range(1, max(1, pages) + 1):
        url = (
            "https://tw.buy.yahoo.com/search/product?"
            + urllib.parse.urlencode({"p": keyword, "pg": page})
        )
        out.extend(parse_yahoo(_http_get_text(url)))
        if page < pages and delay > 0:
            time.sleep(delay)
    return out


# ---------------------------------------------------------------- ETMall 東森購物
def parse_etmall(data: dict[str, Any]) -> list[dict[str, Any]]:
    prods = ((data.get("SearchProductResult") or {}).get("products")) or []
    rows: list[dict[str, Any]] = []
    for p in prods:
        pid = p.get("id")
        if pid is None:
            continue
        link = p.get("pageLink") or f"/i/{pid}"
        if link.startswith("/"):
            link = "https://www.etmall.com.tw" + link
        img = p.get("imageUrl") or ""
        if img.startswith("//"):
            img = "https:" + img
        rows.append({
            "platform": "ETMall",
            "item_id": str(pid),
            "name": (p.get("title") or "").strip(),
            "price": _num(p.get("finalPrice")),
            "list_price": _num(p.get("marketingPrice")),
            "rating": None,
            "reviews": None,
            "sales_text": " / ".join(p.get("productTags") or []),
            "url": link,
            "image": img,
            "is_ad": bool(p.get("advertisementId")),
            "commission_rate": None,
        })
    return rows


def search_etmall(keyword: str, pages: int = 1, delay: float = 0.8) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for page in range(max(1, pages)):
        url = (
            "https://www.etmall.com.tw/Search/Get?"
            + urllib.parse.urlencode({"Keyword": keyword, "Page": page})
        )
        data = _http_get_json(url)
        got = parse_etmall(data)
        out.extend(got)
        total_pages = int(((data.get("SearchProductResult") or {}).get("totalPages")) or 1)
        if page + 1 >= total_pages or not got:
            break
        if delay > 0:
            time.sleep(delay)
    return out


# ---------------------------------------------------------------- Shopee 聯盟官方 API
def parse_shopee(body: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = (((body.get("data") or {}).get("productOfferV2") or {}).get("nodes")) or []
    rows: list[dict[str, Any]] = []
    for n in nodes:
        rows.append({
            "platform": "Shopee",
            "item_id": str(n.get("itemId") or ""),
            "name": (n.get("productName") or "").strip(),
            "price": _num(n.get("priceMin") or n.get("price")),
            "list_price": _num(n.get("priceMax")),
            "rating": _num(n.get("ratingStar")),
            "reviews": None,
            "sales_text": f"已售 {n.get('sales')}",
            "url": n.get("offerLink") or n.get("productLink") or "",
            "image": n.get("imageUrl", ""),
            "is_ad": False,
            "commission_rate": _num(n.get("commissionRate")),
        })
    return rows


def search_shopee(
    keyword: str,
    app_id: Optional[str] = None,
    secret: Optional[str] = None,
    pages: int = 1,
    limit: int = 20,
    delay: float = 0.8,
) -> list[dict[str, Any]]:
    aid = (app_id or os.getenv("SHOPEE_APP_ID", "")).strip()
    sec = (secret or os.getenv("SHOPEE_APP_SECRET", "")).strip()
    if not aid or not sec:
        return []
    out: list[dict[str, Any]] = []
    for page in range(1, max(1, pages) + 1):
        payload = json.dumps(
            {"query": SHOPEE_QUERY, "variables": {"keyword": keyword, "page": page, "limit": limit}},
            separators=(",", ":"),
        )
        ts = str(int(time.time()))
        sign = hashlib.sha256((aid + ts + payload + sec).encode("utf-8")).hexdigest()
        body = _http_post_json(
            SHOPEE_ENDPOINT,
            payload=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"SHA256 Credential={aid}, Timestamp={ts}, Signature={sign}",
            },
        )
        if body.get("errors"):
            raise RuntimeError(f"Shopee API error: {body['errors']}")
        out.extend(parse_shopee(body))
        has_next = bool((((body.get("data") or {}).get("productOfferV2") or {}).get("pageInfo") or {}).get("hasNextPage"))
        if not has_next:
            break
        if delay > 0:
            time.sleep(delay)
    return out


def compare_keyword_across_platforms(
    keyword: str,
    platforms: Optional[list[str]] = None,
    pages: int = 1,
) -> dict[str, Any]:
    """跨平台即時搜尋同一關鍵字，回傳按實測價排序結果與各平台錯誤紀錄。"""
    targets = [p.lower() for p in (platforms or ["pchome", "momo", "yahoo", "etmall", "shopee"])]
    dispatch = {
        "pchome": lambda: search_pchome(keyword, pages=pages),
        "momo": lambda: search_momo(keyword, pages=pages),
        "yahoo": lambda: search_yahoo(keyword, pages=pages),
        "etmall": lambda: search_etmall(keyword, pages=pages),
        "shopee": lambda: search_shopee(keyword, pages=pages),
    }
    rows: list[dict[str, Any]] = []
    errors: dict[str, str] = {}
    for p in targets:
        fn = dispatch.get(p)
        if not fn:
            continue
        try:
            got = fn()
            rows.extend(r for r in got if not r.get("is_ad") and (r.get("price") or 0) > 0)
        except Exception as exc:
            errors[p] = str(exc)

    rows.sort(key=lambda r: float(r.get("price") or 1e9))
    return {"keyword": keyword, "count": len(rows), "items": rows, "errors": errors}
