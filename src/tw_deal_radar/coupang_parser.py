from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from typing import Optional

FIRST_ORDER_KEYWORDS = (
    "首購",
    "新客",
    "WOW會員加入禮",
    "WOW 會員加入禮",
    "首次購買",
    "首單優惠",
)

OUT_OF_STOCK_KEYWORDS = (
    "暫時缺貨",
    "已售完",
    "補貨中",
    "目前無庫存",
)


@dataclass
class CoupangPageSnapshot:
    url: str
    title: str
    product_id: str
    gtin: str
    normal_price: Optional[float]
    wow_price: Optional[float]
    wow_discount_amount: Optional[float]
    wow_discount_rate: Optional[float]
    is_first_order: bool
    promo_tag: str
    sold_ratio: Optional[int]
    monthly_buyers: Optional[int]
    review_count: Optional[int]
    in_stock: bool
    raw_notes: list[str]

    def to_dict(self) -> dict:
        return asdict(self)


def _parse_int_amount(text: str) -> Optional[float]:
    cleaned = re.sub(r"[^\d]", "", text)
    if not cleaned:
        return None
    val = float(cleaned)
    return val if val > 0 else None


def extract_product_id_from_url(url: str) -> str:
    match = re.search(r"/products/(?:[^/?#]*-)?(\d{6,})", url)
    return match.group(1) if match else ""


def parse_coupang_html(html_text: str, url: str = "") -> CoupangPageSnapshot:
    """
    解析酷澎台灣公開商品頁 HTML（呼應 12/09 無痕瀏覽 PoC：未登入頁同時含一般價與 WOW 價）。
    結合 JSON-LD 結構化資料與常見文字區塊正則，並自動偵測首購／缺貨標記以防誤判。
    """
    notes: list[str] = []
    title = ""
    gtin = ""
    jsonld_price: Optional[float] = None
    review_count: Optional[int] = None

    # 1. 先嘗試抽取 JSON-LD (<script type="application/ld+json">)
    for block in re.findall(
        r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html_text,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        try:
            data = json.loads(block.strip())
        except json.JSONDecodeError:
            continue
        candidates = data if isinstance(data, list) else [data]
        for obj in candidates:
            if not isinstance(obj, dict):
                continue
            if obj.get("@type") == "Product":
                title = title or str(obj.get("name", "")).strip()
                gtin = gtin or str(obj.get("gtin13") or obj.get("gtin") or obj.get("sku") or "")
                offers = obj.get("offers")
                if isinstance(offers, dict) and offers.get("price"):
                    try:
                        jsonld_price = float(offers["price"])
                    except (TypeError, ValueError):
                        pass
                agg = obj.get("aggregateRating")
                if isinstance(agg, dict) and agg.get("reviewCount"):
                    try:
                        review_count = int(str(agg["reviewCount"]).replace(",", ""))
                    except ValueError:
                        pass

    # 移除 script/style 後取得純文字進行價格與促銷標籤解析
    plain = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html_text, flags=re.I | re.S)
    plain = re.sub(r"<[^>]+>", " ", plain)
    plain = re.sub(r"\s+", " ", plain).strip()

    if not title:
        m_title = re.search(r"<title>(.*?)</title>", html_text, flags=re.I | re.S)
        if m_title:
            title = re.sub(r"\s+", " ", m_title.group(1)).strip()

    # 2. 偵測首購／缺貨狀態（防誤判核心）
    matched_first_order = [kw for kw in FIRST_ORDER_KEYWORDS if kw in plain]
    is_first_order = len(matched_first_order) > 0
    if is_first_order:
        notes.append(f"偵測到首購/新客關鍵字: {', '.join(matched_first_order)}")

    in_stock = not any(kw in plain for kw in OUT_OF_STOCK_KEYWORDS)
    if not in_stock:
        notes.append("頁面顯示缺貨或售完")

    # 3. 抽取 WOW 會員價與一般價（支援多種酷澎頁面文字格式）
    wow_price: Optional[float] = None
    normal_price: Optional[float] = None

    wow_patterns = [
        r"(?:WOW\s*會員(?:限時優惠|專屬)?價|WOW\s*優惠價)[^\d$NT]{0,16}(?:NT\$|\$)?\s*([\d,]+)",
        r"(?:NT\$|\$)\s*([\d,]+)\s*(?:元)?\s*(?:WOW\s*會員|WOW\s*優惠)",
    ]
    for pat in wow_patterns:
        m = re.search(pat, plain, flags=re.I)
        if m:
            wow_price = _parse_int_amount(m.group(1))
            if wow_price:
                break

    normal_patterns = [
        r"(?:一般(?:會員)?售價|參考價|原價|售價)[^\d$NT]{0,16}(?:NT\$|\$)?\s*([\d,]+)",
    ]
    for pat in normal_patterns:
        m = re.search(pat, plain, flags=re.I)
        if m:
            normal_price = _parse_int_amount(m.group(1))
            if normal_price:
                break

    if normal_price is None and jsonld_price is not None:
        normal_price = jsonld_price
    if wow_price is None and normal_price is not None:
        # 嘗試抓取「WOW 會員折扣 -$100」或「WOW 可折 100 元」推算會員價
        m_disc = re.search(
            r"WOW[^\d]{0,15}(?:折抵|折扣|省|現折)[^\d]{0,8}(?:NT\$|\$)?\s*([\d,]+)",
            plain,
            flags=re.I,
        )
        if m_disc:
            disc = _parse_int_amount(m_disc.group(1))
            if disc and normal_price > disc:
                wow_price = normal_price - disc
                notes.append(f"依一般價與 WOW 折抵 NT${disc:.0f} 推算會員價")

    # 若只抓到 WOW 價且同時有「WOW 折扣 -$100」，回推一般價
    if wow_price is not None and normal_price is None:
        m_disc = re.search(
            r"WOW[^\d]{0,15}(?:折抵|折扣|省|現折)[^\d]{0,8}(?:NT\$|\$)?\s*([\d,]+)",
            plain,
            flags=re.I,
        )
        if m_disc:
            disc = _parse_int_amount(m_disc.group(1))
            if disc:
                normal_price = wow_price + disc

    wow_discount_amount: Optional[float] = None
    wow_discount_rate: Optional[float] = None
    if normal_price and wow_price and normal_price > wow_price:
        wow_discount_amount = round(normal_price - wow_price, 2)
        wow_discount_rate = round(wow_discount_amount / normal_price, 4)

    # 4. 抽取活動銷售進度（如 70% 已售出）
    sold_ratio: Optional[int] = None
    m_sold = re.search(
        r"(?:已售出?|活動銷售進度)[^\d]{0,8}(\d{1,3})\s*%|(\d{1,3})\s*%\s*已售",
        plain,
    )
    if m_sold:
        val = int(m_sold.group(1) or m_sold.group(2))
        if 0 <= val <= 100:
            sold_ratio = val

    # 5. 抽取近一個月購買人數（如 近一個月內有 600+ 人購買）
    monthly_buyers: Optional[int] = None
    m_buyers = re.search(
        r"(?:近一個月|過去一個月)[^\d]{0,12}([\d,]+)\+?\s*(?:位|人)?(?:購買|購入)",
        plain,
    )
    if m_buyers:
        monthly_buyers = int(m_buyers.group(1).replace(",", ""))

    # 6. 抽取評價數（如 1,317 則商品評價）
    if review_count is None:
        m_rev = re.search(r"([\d,]+)\s*(?:則|筆)?(?:商品)?評價", plain)
        if m_rev:
            review_count = int(m_rev.group(1).replace(",", ""))

    promo_tag = "首購限定(排除)" if is_first_order else (
        "WOW會員優惠" if (wow_discount_amount and wow_discount_amount > 0) else "一般公開價"
    )

    return CoupangPageSnapshot(
        url=url,
        title=title,
        product_id=extract_product_id_from_url(url),
        gtin=gtin,
        normal_price=normal_price,
        wow_price=wow_price if wow_price is not None else normal_price,
        wow_discount_amount=wow_discount_amount,
        wow_discount_rate=wow_discount_rate,
        is_first_order=is_first_order,
        promo_tag=promo_tag,
        sold_ratio=sold_ratio,
        monthly_buyers=monthly_buyers,
        review_count=review_count,
        in_stock=in_stock,
        raw_notes=notes,
    )


def fetch_coupang_public_page(url: str, timeout_ms: int = 25000) -> CoupangPageSnapshot:
    """
    使用 Playwright 無痕瀏覽器開啟酷澎公開商品頁並解析雙價資訊。
    （遵守低頻率原則，建議每次抓取間隔 15~30 秒，且不破解反爬蟲驗證。）
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "尚未安裝 playwright，請執行: pip install playwright && playwright install chromium"
        ) from exc

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            locale="zh-TW",
            timezone_id="Asia/Taipei",
            viewport={"width": 1280, "height": 900},
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        )
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        page.wait_for_timeout(3000)
        html_text = page.content()
        final_url = page.url
        browser.close()

    return parse_coupang_html(html_text=html_text, url=final_url)
