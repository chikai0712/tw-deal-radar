"""連結守門員：平台辨識、網域白名單、常見錯字修正、搜尋關鍵字清理與分潤連結轉換。

設計原則：
- 寧可不放連結，也不放錯連結（AI 產出的網址先修錯字，再過白名單，不在白名單就清空）。
- 分潤連結只從 data/affiliate_links.csv 對照表取用（由你在酷澎 Partners／蝦皮分潤後台手動產生後貼上），
  不在程式內存放任何金鑰，也不把 Partners API 回傳寫進比價資料庫（符合「只查不存」條款）。
"""
from __future__ import annotations

import csv
import re
import urllib.parse
from pathlib import Path
from typing import Any, Iterable, Optional

from .config import PROJECT_ROOT

AFFILIATE_LINKS_CSV = PROJECT_ROOT / "data" / "affiliate_links.csv"
AFFILIATE_FIELDS = ["original_url", "affiliate_url", "platform", "note"]

# 網域 → 平台代碼（以後綴比對，例如 www.tw.coupang.com 也會命中 coupang.com）
PLATFORM_DOMAINS: dict[str, str] = {
    "coupang.com": "coupang",
    "link.coupang.com": "coupang",
    "coupa.ng": "coupang",
    "shopee.tw": "shopee",
    "shope.ee": "shopee",
    "momoshop.com.tw": "momo",
    "pchome.com.tw": "pchome",
    "buy.yahoo.com": "yahoo",
    "tw.buy.yahoo.com": "yahoo",
    "tw.mall.yahoo.com": "yahoo",
    "etmall.com.tw": "etmall",
    "findprice.com.tw": "findprice",
    "feebee.com.tw": "feebee",
    "biggo.com.tw": "biggo",
    "ptt.cc": "ptt",
    "rakuten.com.tw": "rakuten",
    "books.com.tw": "books",
    "pxmart.com.tw": "pxmart",
    "7-eleven.com.tw": "7-eleven",
    "family.com.tw": "familymart",
    "kfc.com.tw": "brand",
    "pizzahut.com.tw": "brand",
    "burgerking.com.tw": "brand",
    "85cafe.com.tw": "brand",
    "mcdonalds.com.tw": "brand",
    "dominos.com.tw": "brand",
    "starbucks.com.tw": "brand",
    "louisacoffee.co": "brand",
    "goshare.com.tw": "brand",
    "foodpanda.com.tw": "brand",
    "ubereats.com": "brand",
    "line.me": "line",
    "news.google.com": "news",
    "udn.com": "news",
    "ettoday.net": "news",
    "ltn.com.tw": "news",
    "chinatimes.com": "news",
    "setn.com": "news",
    "tvbs.com.tw": "news",
    "cna.com.tw": "news",
    "yahoo.com": "news",
    "businesstoday.com.tw": "news",
    "bnext.com.tw": "news",
    "nownews.com": "news",
    "mirrormedia.mg": "news",
    "neoflam.com.tw": "brand",
}

PLATFORM_LABELS: dict[str, str] = {
    "coupang": "酷澎",
    "shopee": "蝦皮",
    "momo": "momo",
    "pchome": "PChome",
    "yahoo": "Yahoo",
    "etmall": "東森",
    "findprice": "比價網",
    "feebee": "飛比",
    "biggo": "BigGo",
    "ptt": "PTT",
    "rakuten": "樂天",
    "books": "博客來",
    "pxmart": "全聯",
    "7-eleven": "7-11",
    "familymart": "全家",
    "line": "LINE",
    "news": "新聞",
    "brand": "官網",
    "other": "原連結",
}

# AI 或人工最常打錯的網域（左：錯，右：正）
DOMAIN_TYPOS: dict[str, str] = {
    "ppt.cc": "ptt.cc",
    "www.ppt.cc": "www.ptt.cc",
    "tw.coupang.com": "www.tw.coupang.com",
    "shoppe.tw": "shopee.tw",
    "shopee.com.tw": "shopee.tw",
    "momo.com.tw": "www.momoshop.com.tw",
    "momoshop.tw": "www.momoshop.com.tw",
    "pchome.tw": "24h.pchome.com.tw",
}

# 白名單之外，額外允許的「官方品牌站」網域後綴（台灣公司／組織常見後綴）
_EXTRA_ALLOWED_SUFFIXES = (".com.tw", ".gov.tw", ".org.tw", ".net.tw")


def _host(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _match_domain(host: str) -> Optional[str]:
    for dom, plat in PLATFORM_DOMAINS.items():
        if host == dom or host.endswith("." + dom):
            return plat
    return None


def detect_platform(url: str) -> str:
    """回傳平台代碼（coupang / shopee / momo / pchome / yahoo / ... / other）；空字串代表沒有網址。"""
    if not url:
        return ""
    return _match_domain(_host(url)) or "other"


def platform_label(platform: str) -> str:
    return PLATFORM_LABELS.get(platform or "other", "原連結")


def fix_url(url: str) -> str:
    """修正常見網域錯字、補 https、去除前後空白與中文標點；無法解析則回傳空字串。"""
    u = (url or "").strip().strip("。，、）)」'\"")
    if not u:
        return ""
    if u.startswith("//"):
        u = "https:" + u
    if not re.match(r"^https?://", u, re.I):
        if re.match(r"^[\w.-]+\.[a-z]{2,}(/|$)", u, re.I):
            u = "https://" + u
        else:
            return ""
    try:
        parts = urllib.parse.urlsplit(u)
    except ValueError:
        return ""
    host = (parts.hostname or "").lower()
    if not host or "." not in host:
        return ""
    fixed_host = DOMAIN_TYPOS.get(host, host)
    netloc = fixed_host + (f":{parts.port}" if parts.port else "")
    scheme = "https" if parts.scheme.lower() in ("http", "https") else parts.scheme
    return urllib.parse.urlunsplit((scheme, netloc, parts.path, parts.query, parts.fragment))


def is_allowed_url(url: str) -> bool:
    host = _host(url)
    if not host:
        return False
    if _match_domain(host):
        return True
    return host.endswith(_EXTRA_ALLOWED_SUFFIXES)


def sanitize_url(url: str) -> str:
    """修錯字後再過白名單；不安全或不認得的網域直接清空（前端就不會出現壞連結）。"""
    fixed = fix_url(url)
    return fixed if fixed and is_allowed_url(fixed) else ""


# Tracked affiliate short/redirect hosts that legitimately carry short paths and must not
# be mistaken for generic store homepages.
_SHORT_REDIRECT_HOSTS: frozenset[str] = frozenset({
    "link.coupang.com",
    "coupa.ng",
    "s.shopee.tw",
    "shope.ee",
})


def non_product_page_reason(url: str) -> str:
    """Return a non-empty reason if url is a known generic/non-single-product e-commerce page.

    Detects campaign/activity landing pages (e.g. Yahoo `/activity/...`), brand storefronts,
    category/listing pages, search result pages, aggregator search pages, and e-commerce
    homepages so they are never treated as single-product direct links or marked
    `verified_cheaper`. Returns "" for valid product pages or non-e-commerce URLs.
    """
    fixed = fix_url(url)
    if not fixed:
        return ""
    try:
        parts = urllib.parse.urlsplit(fixed)
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https"):
        return ""
    host = (parts.hostname or "").lower()
    if not host or host in _SHORT_REDIRECT_HOSTS:
        return ""

    path = re.sub(r"/+", "/", (parts.path or "/").strip()).lower()
    norm_path = path.rstrip("/") or "/"

    # Yahoo 購物中心 / 超級商城
    if host == "buy.yahoo.com" or host.endswith(".buy.yahoo.com") or host == "tw.mall.yahoo.com":
        if norm_path == "/":
            return "yahoo_homepage"
        if norm_path == "/activity" or norm_path.startswith("/activity/"):
            return "yahoo_activity_page"
        if norm_path in ("/brand", "/brands") or norm_path.startswith(("/brand/", "/brands/")):
            return "yahoo_brand_page"
        if norm_path in ("/category", "/sub") or norm_path.startswith(("/category/", "/sub/")):
            return "yahoo_category_page"
        if norm_path == "/search" or norm_path.startswith("/search/"):
            return "yahoo_search_page"
        if norm_path.startswith(("/event/", "/promo/", "/rushbuy")) or norm_path in ("/event", "/promo", "/rushbuy"):
            return "yahoo_promo_page"
        return ""

    # Coupang 酷澎（排除已追蹤短鏈 link.coupang.com / coupa.ng）
    if host == "coupang.com" or host.endswith(".coupang.com"):
        if norm_path == "/":
            return "coupang_homepage"
        if norm_path == "/srp" or norm_path.startswith(("/srp/", "/np/search")):
            return "coupang_search_page"
        if norm_path.startswith(("/np/categories/", "/categories/")) or norm_path in ("/np/categories", "/categories"):
            return "coupang_category_page"
        if norm_path.startswith(("/np/campaigns/", "/campaigns/", "/events/")):
            return "coupang_campaign_page"
        return ""

    # momo 購物網
    if host == "momoshop.com.tw" or host.endswith(".momoshop.com.tw"):
        if norm_path in ("/", "/main/main.jsp"):
            return "momo_homepage"
        if norm_path == "/search" or norm_path.startswith("/search/"):
            return "momo_search_page"
        if norm_path.startswith(("/category/", "/edm/", "/project/", "/activity/")):
            return "momo_activity_or_category_page"
        return ""

    # PChome 24h
    if host == "pchome.com.tw" or host.endswith(".pchome.com.tw"):
        if norm_path == "/":
            return "pchome_homepage"
        if norm_path == "/search" or norm_path.startswith("/search/"):
            return "pchome_search_page"
        if norm_path.startswith(("/store/", "/region/", "/activity/", "/onsale")) or norm_path == "/onsale":
            return "pchome_activity_or_category_page"
        return ""

    # ETMall 東森購物
    if host == "etmall.com.tw" or host.endswith(".etmall.com.tw"):
        if norm_path == "/":
            return "etmall_homepage"
        if norm_path == "/search" or norm_path.startswith("/search/"):
            return "etmall_search_page"
        if norm_path.startswith(("/activity/", "/xml/content/", "/c1/", "/c2/")):
            return "etmall_activity_or_category_page"
        return ""

    # Shopee 蝦皮（排除已追蹤短鏈 s.shopee.tw / shope.ee）
    if host == "shopee.tw" or host.endswith(".shopee.tw"):
        if norm_path == "/":
            return "shopee_homepage"
        if norm_path == "/search" or norm_path.startswith("/search/"):
            return "shopee_search_page"
        if norm_path.startswith(("/m/", "/flash_sale")) or norm_path == "/flash_sale":
            return "shopee_activity_page"
        return ""

    # 比價聚合搜尋頁（非單一電商商品直連頁）
    if (
        host == "findprice.com.tw" or host.endswith(".findprice.com.tw")
        or host == "feebee.com.tw" or host.endswith(".feebee.com.tw")
        or host == "biggo.com.tw" or host.endswith(".biggo.com.tw")
    ):
        if norm_path == "/" or norm_path.startswith(("/g/", "/s/")):
            return "aggregator_search_page"
        return ""

    # 品牌官網通用分類／特賣列表頁
    if "/categories/" in path:
        return "generic_category_page"

    return ""


def is_non_product_ecommerce_url(url: str) -> bool:
    """Return True if url points to a generic e-commerce landing/activity/category/search page."""
    return bool(non_product_page_reason(url))


_NOISE_RE = re.compile(
    r"(?:[★☆◆◇■□●○▲△▼▽※♥♡✨🔥💥⚡️]|"           # 裝飾符號
    r"(?:NT)?\$\s*[\d,]+(?:\.\d+)?|"                  # 價格 $199、NT$1,299
    r"\d{1,2}/\d{1,2}(?:\s*[-~～–]\s*\d{1,2}/\d{1,2})?|"  # 日期 12/17、12/1-12/31
    r"\d{1,2}/(?!\d)|"                                 # 殘缺日期 12/
    r"[、，,。！!？?：:；;|｜/／\\]+)"
)


def clean_search_keyword(text: str, max_len: int = 30) -> str:
    """把商品標題清成適合丟進蝦皮／飛比搜尋的關鍵字（去裝飾符號、價格、日期、標點）。"""
    s = re.sub(r"[【】\[\]()（）「」《》〈〉]", " ", text or "")
    s = _NOISE_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" -_~～")
    if len(s) <= max_len:
        return s
    # 盡量在空白處截斷，避免切到半個型號
    cut = s[:max_len]
    if " " in cut[max_len // 2 :]:
        cut = cut[: cut.rfind(" ")]
    return cut.strip()


def build_search_url(platform: str, keyword: str) -> str:
    kw = clean_search_keyword(keyword)
    if not kw:
        return ""
    enc = urllib.parse.quote(kw)
    if platform == "shopee":
        return f"https://shopee.tw/search?keyword={enc}"
    if platform == "feebee":
        return f"https://feebee.com.tw/s/{enc}/"
    return ""


# ---------------------------------------------------------------------------
# 分潤連結對照表
# ---------------------------------------------------------------------------

def normalize_url_key(url: str) -> str:
    """對照用正規化：小寫網域、去掉追蹤參數與結尾斜線。"""
    fixed = fix_url(url)
    if not fixed:
        return ""
    p = urllib.parse.urlsplit(fixed)
    q = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
        if not k.lower().startswith(("utm_", "fbclid", "gclid", "src", "spm"))
    ]
    path = p.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit(("https", (p.hostname or "").lower(), path, urllib.parse.urlencode(q), ""))


def load_affiliate_map(path: Optional[Path] = None) -> dict[str, str]:
    p = Path(path) if path else AFFILIATE_LINKS_CSV
    if not p.exists():
        return {}
    out: dict[str, str] = {}
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            orig = normalize_url_key(row.get("original_url") or "")
            aff = (row.get("affiliate_url") or "").strip()
            if orig and aff and fix_url(aff):
                out[orig] = fix_url(aff)
    return out


def affiliate_for(url: str, aff_map: dict[str, str]) -> str:
    if not url or not aff_map:
        return ""
    return aff_map.get(normalize_url_key(url), "")


def write_missing_affiliate_template(
    urls: Iterable[tuple[str, str]],
    path: Optional[Path] = None,
) -> dict[str, int]:
    """把尚未有分潤連結、且屬於酷澎／蝦皮／momo／Yahoo 的網址補進對照表（affiliate_url 留空待填）。"""
    p = Path(path) if path else AFFILIATE_LINKS_CSV
    rows: list[dict[str, str]] = []
    existing: set[str] = set()
    if p.exists():
        with p.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                rows.append({k: row.get(k, "") or "" for k in AFFILIATE_FIELDS})
                existing.add(normalize_url_key(row.get("original_url") or ""))
    added = 0
    for url, note in urls:
        plat = detect_platform(url)
        key = normalize_url_key(url)
        if plat not in ("coupang", "shopee", "momo", "yahoo") or not key or key in existing:
            continue
        rows.append({"original_url": url, "affiliate_url": "", "platform": plat, "note": note[:60]})
        existing.add(key)
        added += 1
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=AFFILIATE_FIELDS)
        w.writeheader()
        w.writerows(rows)
    filled = sum(1 for r in rows if r.get("affiliate_url"))
    return {"added": added, "total": len(rows), "filled": filled}


def apply_links_to_digest_items(items: list[dict[str, Any]], aff_map: Optional[dict[str, str]] = None) -> dict[str, int]:
    """懶人包項目：修錯字＋白名單、清理搜尋關鍵字、套用分潤連結、以網址＋標題去重（就地修改）。"""
    aff_map = aff_map if aff_map is not None else load_affiliate_map()
    stats = {"fixed": 0, "dropped_links": 0, "affiliate": 0, "deduped": 0}
    seen: set[str] = set()
    kept: list[dict[str, Any]] = []
    for it in items:
        raw = it.get("url") or ""
        safe = sanitize_url(raw)
        if raw and safe and safe != raw.strip():
            stats["fixed"] += 1
        if raw and not safe:
            stats["dropped_links"] += 1
        it["url"] = safe
        it["link_platform"] = detect_platform(safe)
        it["link_label"] = platform_label(it["link_platform"]) if safe else ""
        aff = affiliate_for(safe, aff_map)
        it["affiliate_url"] = aff
        if aff:
            stats["affiliate"] += 1
        q = it.get("verify_query") or it.get("title") or ""
        if it.get("shopee_search_url"):
            it["shopee_search_url"] = build_search_url("shopee", q)
        if it.get("feebee_search_url"):
            it["feebee_search_url"] = build_search_url("feebee", q)

        title_key = re.sub(r"\W+", "", (it.get("title") or "").lower())[:40]
        key = f"{normalize_url_key(safe)}|{title_key}" if safe else f"|{title_key}"
        if key in seen:
            stats["deduped"] += 1
            continue
        seen.add(key)
        kept.append(it)
    items[:] = kept
    return stats
