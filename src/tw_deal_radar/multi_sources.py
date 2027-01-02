"""多平台台灣省錢情報蒐集器（100% Python 標準函式庫，免額外套件，支援本機與 GitHub Actions）。

聚合來源：
  1. PTT 省錢板（Lifeismoney）
  2. PTT 速食板（fastfood）與超商板（CVS）
  3. PChome 24h 官方限時瘋搶 JSON API
  4. ETMall 東森購物官方搜尋 JSON API（針對熱門關鍵字）
  5. Google News 台灣優惠快訊 RSS（超商／速食／百貨點數／全聯／酷澎）
  6. TW-DealRadar 本機 SKU 資料庫高分套利／Track C 項目
  7. 社群情報收件匣（data/inbox.txt，可貼入 Threads / LINE 群神價）
"""
from __future__ import annotations

import html
import json
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .config import PROJECT_ROOT
from .db import DealRadarDB
from .link_guard import detect_platform, is_non_product_ecommerce_url, platform_label

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_INBOX_PATH = PROJECT_ROOT / "data" / "inbox.txt"

_PTT_POST_RE = re.compile(
    r'<div class="nrec">(.*?)</div>.*?'
    r'<div class="title">\s*<a href="([^"]+)">(.*?)</a>.*?'
    r'<div class="date">\s*([^<]+)</div>',
    re.S,
)
_PTT_PREV_RE = re.compile(r'<a class="btn wide" href="([^"]+)">&lsaquo; 上頁</a>')
_URL_RE = re.compile(r"https?://[^\s<>\"'）)」】]+")
_DEAL_KW = ("情報", "優惠", "省錢", "特價", "買一送一", "折", "免費", "代碼", "點數", "免運", "下殺", "回饋", "半價")

DEFAULT_NEWS_QUERIES = [
    "買一送一 OR 第二杯 OR 優惠券 when:2d",
    "特價 OR 下殺 OR 限時優惠 酷澎 OR 全聯 OR 7-11 OR 全家 when:2d",
    "免費領 OR 點數 OR 週年慶 優惠 when:2d",
]
DEFAULT_ETMALL_KEYWORDS = ["不沾鍋", "洗衣球", "氣炸鍋"]


def _http_get_bytes(url: str, cookies: Optional[str] = None, timeout: int = 15) -> bytes:
    headers = {"User-Agent": UA, "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8"}
    if cookies:
        headers["Cookie"] = cookies
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _http_get_text(url: str, cookies: Optional[str] = None, timeout: int = 15) -> str:
    return _http_get_bytes(url, cookies=cookies, timeout=timeout).decode("utf-8", errors="ignore")


def _parse_push(nrec_html: str) -> int:
    txt = re.sub(r"<[^>]+>", "", nrec_html).strip()
    if txt == "爆":
        return 100
    if txt.startswith("X"):
        return -100 if txt == "XX" else -10 * int(txt[1:] or 1)
    try:
        return int(txt)
    except ValueError:
        return 0


def _extract_ptt_body(article_html: str) -> tuple[str, str]:
    m = re.search(r'<div id="main-content"[^>]*>(.*?)<span class="f2">※ 發信站', article_html, re.S)
    chunk = m.group(1) if m else article_html
    chunk = re.sub(r'<div class="article-metaline[^"]*">.*?</div>', "", chunk, flags=re.S)
    text = html.unescape(re.sub(r"<[^>]+>", " ", chunk))
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    ext_url = ""
    for u in _URL_RE.findall(text):
        low = u.lower()
        if any(s in low for s in ("ptt.cc", "imgur.com", ".jpg", ".png", ".webp")):
            continue
        ext_url = u.rstrip(".,;)")
        break
    return text[:600], ext_url


def fetch_ptt_board(
    board: str = "Lifeismoney",
    pages: int = 2,
    fetch_body_top_n: int = 18,
    min_push: int = 5,
) -> list[dict[str, Any]]:
    url = f"https://www.ptt.cc/bbs/{board}/index.html"
    items: list[dict[str, Any]] = []
    seen: set[str] = set()

    for idx in range(max(1, pages)):
        page_html = _http_get_text(url, cookies="over18=1")
        for nrec, href, raw_title, dt in _PTT_POST_RE.findall(page_html):
            title = html.unescape(raw_title).strip()
            if title.startswith(("Re:", "Fw:")):
                continue
            if any(skip in title for skip in ("[公告]", "[討論]", "[問題]", "[抱怨]", "[心得]")):
                if board != "Lifeismoney" or not any(k in title for k in ("情報", "優惠", "免費", "代碼")):
                    continue
            if not any(k in title for k in _DEAL_KW):
                continue
            push = _parse_push(nrec)
            if push < min_push:
                continue
            full_url = "https://www.ptt.cc" + href
            if full_url in seen:
                continue
            seen.add(full_url)
            items.append({
                "source_platform": f"PTT {board}",
                "merchant": "",
                "title": title,
                "raw_text": title,
                "price_text": "",
                "orig_price_text": "",
                "discount_pct": None,
                "expiry": "",
                "url": full_url,
                "article_url": full_url,
                "popularity": push,
                "published_at": dt.strip(),
            })

        m_prev = _PTT_PREV_RE.search(page_html)
        if not m_prev or idx + 1 >= pages:
            break
        url = "https://www.ptt.cc" + m_prev.group(1)
        time.sleep(0.5)

    items.sort(key=lambda x: x["popularity"], reverse=True)
    for item in items[:fetch_body_top_n]:
        try:
            art_html = _http_get_text(item["article_url"], cookies="over18=1")
            snippet, ext_url = _extract_ptt_body(art_html)
            if snippet:
                item["raw_text"] = f"{item['title']}\n{snippet}"
            if ext_url:
                item["url"] = ext_url
            time.sleep(0.3)
        except Exception:
            pass
    return items


def fetch_pchome_onsale(max_items: int = 35) -> list[dict[str, Any]]:
    data = json.loads(_http_get_text("https://ecapi-cdn.pchome.com.tw/fsapi/cms/onsale"))
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for slot in data.get("data") or []:
        end_time = slot.get("endTime") or slot.get("date") or ""
        status = slot.get("status") or ""
        for p in slot.get("products") or []:
            pid = p.get("id")
            if not pid or pid in seen:
                continue
            seen.add(pid)
            p_obj = p.get("price") or {}
            onsale = p_obj.get("onsale")
            origin = p_obj.get("origin")
            if not onsale:
                continue
            disc = round((1 - onsale / origin) * 100, 1) if origin and origin > onsale else None
            expiry = f"限時至 {end_time[:16].replace('T', ' ')}" if end_time else "限時瘋搶"
            out.append({
                "source_platform": "PChome 限時瘋搶",
                "merchant": "PChome 24h",
                "title": (p.get("name") or "").strip(),
                "raw_text": (
                    f"PChome 24h 限時瘋搶（{status}）：{p.get('name', '')}，特價 ${int(onsale)}"
                    + (f"（原價 ${int(origin)}，省 {disc}%）" if disc else "")
                    + f"，{expiry}"
                ),
                "price_text": f"${int(onsale):,}",
                "orig_price_text": f"原價 ${int(origin):,}" if origin and origin > onsale else "",
                "buy_price": float(onsale),
                "ref_price": float(origin) if origin and origin > onsale else None,
                "spread_amount": float(origin - onsale) if origin and origin > onsale else None,
                "discount_pct": disc,
                "expiry": expiry,
                "url": p.get("url") or f"https://24h.pchome.com.tw/prod/{pid}",
                "popularity": int(disc or 0),
                "published_at": datetime.now().strftime("%m/%d"),
            })
    out.sort(key=lambda x: x["discount_pct"] or 0, reverse=True)
    return out[:max_items]


def _to_num(v: Any) -> Optional[float]:
    if v is None:
        return None
    s = re.sub(r"[^\d.]", "", str(v))
    try:
        return float(s) if s else None
    except ValueError:
        return None


def fetch_etmall_deals(keywords: Optional[list[str]] = None, max_items: int = 20) -> list[dict[str, Any]]:
    kws = keywords or DEFAULT_ETMALL_KEYWORDS
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for kw in kws:
        url = "https://www.etmall.com.tw/Search/Get?" + urllib.parse.urlencode({"Keyword": kw, "Page": 0})
        try:
            data = json.loads(_http_get_text(url))
        except Exception:
            continue
        prods = ((data.get("SearchProductResult") or {}).get("products")) or []
        for p in prods:
            pid = str(p.get("id") or "")
            if not pid or pid in seen or p.get("advertisementId"):
                continue
            final_p = _to_num(p.get("finalPrice"))
            mkt_p = _to_num(p.get("marketingPrice"))
            if not final_p or not mkt_p or mkt_p <= final_p:
                continue
            disc = round((1 - final_p / mkt_p) * 100, 1)
            if disc < 15.0:
                continue
            seen.add(pid)
            link = p.get("pageLink") or f"/i/{pid}"
            if link.startswith("/"):
                link = "https://www.etmall.com.tw" + link
            out.append({
                "source_platform": "ETMall 東森購物",
                "merchant": "ETMall 東森",
                "title": (p.get("title") or "").strip(),
                "raw_text": f"ETMall 東森購物（{kw}）：{p.get('title', '')}，現價 ${int(final_p):,}（市價 ${int(mkt_p):,}，省 {disc}%）",
                "price_text": f"${int(final_p):,}",
                "orig_price_text": f"原價 ${int(mkt_p):,}",
                "buy_price": float(final_p),
                "ref_price": float(mkt_p),
                "spread_amount": float(mkt_p - final_p),
                "discount_pct": disc,
                "expiry": "即時下殺",
                "url": link,
                "popularity": int(disc),
                "published_at": datetime.now().strftime("%m/%d"),
            })
        time.sleep(0.5)
    out.sort(key=lambda x: x["discount_pct"] or 0, reverse=True)
    return out[:max_items]


def fetch_google_news_deals(queries: Optional[list[str]] = None, max_items: int = 35) -> list[dict[str, Any]]:
    qs = queries or DEFAULT_NEWS_QUERIES
    out: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    for q in qs:
        rss_url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": q, "hl": "zh-TW", "gl": "TW", "ceid": "TW:zh-Hant"}
        )
        try:
            raw = _http_get_bytes(rss_url)
            root = ET.fromstring(raw)
        except Exception:
            continue
        for item in root.findall(".//item"):
            raw_title = (item.findtext("title") or "").strip()
            if not raw_title:
                continue
            parts = raw_title.rsplit(" - ", 1)
            clean_title = parts[0].strip()
            outlet = parts[1].strip() if len(parts) == 2 else "媒體快訊"
            key = re.sub(r"\W+", "", clean_title)[:24]
            if key in seen_titles:
                continue
            seen_titles.add(key)
            out.append({
                "source_platform": f"媒體優惠（{outlet}）",
                "merchant": outlet,
                "title": clean_title,
                "raw_text": f"[{outlet}] {clean_title}",
                "price_text": "",
                "orig_price_text": "",
                "discount_pct": None,
                "expiry": "",
                "url": (item.findtext("link") or "").strip(),
                "popularity": 12,
                "published_at": (item.findtext("pubDate") or "")[:16],
            })
            if len(out) >= max_items:
                return out
        time.sleep(0.4)
    return out


def fetch_radar_sku_deals(db: DealRadarDB, max_items: int = 15) -> list[dict[str, Any]]:
    """從 TW-DealRadar 自有 SKU 資料庫提取高分套利與 Track C 精選商品（含 2026 費率精算淨利）。"""
    evaluated = db.evaluate_all_skus(is_promo_day=False)
    out: list[dict[str, Any]] = []
    for item in evaluated:
        dec = item["decision"]
        if dec.track in ("WATCHLIST", "CHEAPER_ELSEWHERE"):
            continue
        prod = item["product"]
        url = (prod.get("coupang_url") or "").strip()
        # 無單一商品直連頁（空連結、通用活動頁、品牌頁、分類頁、搜尋頁、首頁）不進入每日推薦清單
        if not url or is_non_product_ecommerce_url(url):
            continue
        plat = detect_platform(url)
        merchant_label = "酷澎 Coupang" if plat == "coupang" else (platform_label(plat) if plat and plat != "other" else "酷澎 Coupang")
        bench = item["benchmark"]
        buy = float(item["effective_buy_price"])
        ref_p = float(bench.get("benchmark_price") or 0)
        comp_low = bench.get("competing_low_price")
        eff_sell = min(ref_p, float(comp_low)) if (ref_p and comp_low and float(comp_low) > 0) else ref_p
        disc = round((1 - buy / eff_sell) * 100, 1) if eff_sell and eff_sell > buy else None
        spread = round(eff_sell - buy, 1) if eff_sell and eff_sell > buy else None

        # 取最佳套利通路的精算淨利與淨利率
        if dec.track == "TRACK_A_SHOPEE":
            net_profit = round(dec.shopee_plan1.net_profit, 0)
            net_margin = round(dec.shopee_plan1.net_margin * 100, 1)
            best_ch = "蝦皮方案一"
            action_tag = "🟢 實貨可套利"
        elif dec.track == "TRACK_A_MYSHIP":
            net_profit = round(dec.myship_711.net_profit, 0)
            net_margin = round(dec.myship_711.net_margin * 100, 1)
            best_ch = "7-11 賣貨便"
            action_tag = "🟢 賣貨便可套利"
        elif dec.track == "TRACK_B_BUNDLE" and getattr(dec, "bundle_3x_shopee", None):
            net_profit = round(dec.bundle_3x_shopee.net_profit, 0)
            net_margin = round(dec.bundle_3x_shopee.net_margin * 100, 1)
            best_ch = "3件組套利"
            action_tag = "🟡 組合包套利"
        else:
            net_profit = round(max(dec.myship_711.net_profit, dec.shopee_plan1.net_profit), 0)
            net_margin = round(max(dec.myship_711.net_margin, dec.shopee_plan1.net_margin) * 100, 1)
            best_ch = "零庫存分潤"
            action_tag = "🔵 分潤導購"

        out.append({
            "source_platform": "酷澎套利雷達（SKU庫）",
            "merchant": merchant_label,
            "title": f"{prod['brand']} {prod['name']}",
            "raw_text": (
                f"TW-DealRadar {action_tag}（評分 {dec.score:.0f}）：{prod['brand']} {prod['name']}，"
                f"進貨/WOW價 ${int(buy):,} → 市場參考售 ${int(eff_sell):,}（價差 ${int(spread or 0):,}）。"
                f"最佳通路 {best_ch} 預估淨利 +${int(net_profit):,}（淨利率 {net_margin:.1f}%）。"
                f"{bench.get('notes', '')}"
            ),
            "price_text": f"${int(buy):,}",
            "orig_price_text": f"市價 ${int(eff_sell):,}" if eff_sell > buy else "",
            "buy_price": buy,
            "ref_price": eff_sell if eff_sell > 0 else None,
            "spread_amount": spread,
            "discount_pct": disc,
            "est_net_profit": net_profit,
            "est_net_margin_pct": net_margin,
            "best_channel": best_ch,
            "track": dec.track,
            "action_tag": action_tag,
            "expiry": "即時監控",
            "url": url,
            "popularity": int(dec.score),
            "published_at": datetime.now().strftime("%m/%d"),
        })
        if len(out) >= max_items:
            break
    return out


def fetch_inbox_deals(path: Optional[Path] = None) -> list[dict[str, Any]]:
    p = Path(path) if path else DEFAULT_INBOX_PATH
    if not p.exists():
        return []
    text = p.read_text(encoding="utf-8").strip()
    if not text:
        return []
    blocks = re.split(r"\n\s*---+\s*\n|\n{2,}", text)
    out: list[dict[str, Any]] = []
    for blk in blocks:
        lines = [ln.strip() for ln in blk.splitlines() if ln.strip() and not ln.strip().startswith("#")]
        if not lines:
            continue
        joined = "\n".join(lines)
        urls = _URL_RE.findall(joined)
        out.append({
            "source_platform": "社群收件匣（Threads/LINE）",
            "merchant": "",
            "title": lines[0][:80],
            "raw_text": joined[:800],
            "price_text": "",
            "orig_price_text": "",
            "discount_pct": None,
            "expiry": "",
            "url": urls[0].rstrip(".,;)") if urls else "",
            "popularity": 60,
            "published_at": datetime.now().strftime("%m/%d"),
        })
    return out


def collect_multi_platform_deals(
    db: Optional[DealRadarDB] = None,
    only_sources: Optional[list[str]] = None,
    inbox_path: Optional[Path] = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    allow = {s.lower() for s in only_sources} if only_sources else None

    def want(key: str) -> bool:
        return allow is None or key in allow

    all_items: list[dict[str, Any]] = []
    stats: dict[str, int] = {}

    def run_src(label: str, fn):
        try:
            got = fn()
            stats[label] = len(got)
            print(f"  [{label}] {len(got)} 則")
            all_items.extend(got)
        except Exception as exc:
            stats[label] = 0
            print(f"  [{label}] 略過（{exc}）")

    if want("ptt_lifeismoney"):
        run_src("PTT 省錢板", lambda: fetch_ptt_board("Lifeismoney", pages=3, fetch_body_top_n=20, min_push=5))
    if want("ptt_fastfood"):
        run_src("PTT 速食板", lambda: fetch_ptt_board("fastfood", pages=2, fetch_body_top_n=6, min_push=0))
    if want("ptt_cvs"):
        run_src("PTT 超商板", lambda: fetch_ptt_board("CVS", pages=2, fetch_body_top_n=6, min_push=0))
    if want("ptt_creditcard"):
        run_src("PTT 信用卡板", lambda: fetch_ptt_board("creditcard", pages=2, fetch_body_top_n=8, min_push=5))
    if want("ptt_hypermall"):
        run_src("PTT 量販好市多", lambda: fetch_ptt_board("hypermall", pages=2, fetch_body_top_n=8, min_push=3))
    if want("pchome_onsale"):
        run_src("PChome 限時瘋搶", lambda: fetch_pchome_onsale(max_items=35))
    if want("etmall"):
        run_src("ETMall 東森購物", lambda: fetch_etmall_deals(max_items=20))
    if want("google_news"):
        run_src("台灣媒體優惠快訊", lambda: fetch_google_news_deals(max_items=35))
    if want("radar_skus") and db is not None:
        run_src("酷澎套利雷達", lambda: fetch_radar_sku_deals(db, max_items=15))
    if want("inbox"):
        run_src("社群收件匣", lambda: fetch_inbox_deals(inbox_path))

    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for it in all_items:
        norm = re.sub(r"\W+", "", (it.get("title") or "")).lower()[:26]
        url = (it.get("url") or "").strip()
        if (url and url in seen) or (norm and norm in seen):
            continue
        if url:
            seen.add(url)
        if norm:
            seen.add(norm)
        deduped.append(it)

    return deduped, stats
