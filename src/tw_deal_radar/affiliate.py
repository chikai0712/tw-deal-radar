"""聯盟分潤連結轉鏈與預估佣金計算（0-Token 純程式模組）。

整併自 tw-price-compare/affiliate.py，並新增各平台預設分潤率與預估佣金精算。
支援佔位符：
  - {url}         原始商品網址
  - {url_encoded} URL 編碼後的網址（聯盟網 Affiliates.One / 通路王 iChannels 常用）
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
from pathlib import Path
from typing import Any, Optional

from .config import PROJECT_ROOT

_YAHOO_GDSALE_SLUG_RE = re.compile(r"^/gdsale/.+-(\d{5,})\.html$", re.IGNORECASE)

DOMAIN_MAP: tuple[tuple[str, str], ...] = (
    ("pchome.com.tw", "pchome"),
    ("momoshop.com.tw", "momo"),
    ("buy.yahoo.com", "yahoo"),
    ("etmall.com.tw", "etmall"),
    ("coupang.com", "coupang"),
    ("shopee.tw", "shopee"),
    ("jd.com", "jd"),
    ("books.com.tw", "books"),
    ("rakuten.com.tw", "rakuten"),
    ("klook.com", "klook"),
    ("kkday.com", "kkday"),
    ("shopping.friday.tw", "friday"),
)

DEFAULT_COMMISSION_RATES: dict[str, float] = {
    "shopee": 0.05,
    "coupang": 0.04,
    "momo": 0.03,
    "yahoo": 0.03,
    "etmall": 0.03,
    "pchome": 0.02,
    "jd": 0.03,
    "books": 0.03,
    "rakuten": 0.03,
    "klook": 0.04,
    "kkday": 0.04,
    "friday": 0.03,
}

ALREADY_TRACKED_HOSTS: tuple[str, ...] = (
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
)

# Additional iChannels / affiliate redirector hosts recognized by the publish gate.
EXTRA_TRACKED_HOSTS: tuple[str, ...] = (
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
)

ALL_TRACKED_AFFILIATE_HOSTS: tuple[str, ...] = ALREADY_TRACKED_HOSTS + EXTRA_TRACKED_HOSTS

DEFAULT_AFFILIATE_CONFIG_PATH = PROJECT_ROOT / "config" / "affiliate.json"


def is_affiliate_url(url: str, extra_hosts: tuple[str, ...] = ()) -> bool:
    """Return True only when url is a valid HTTP(S) URL on a known affiliate tracking host."""
    raw = (url or "").strip()
    if not raw:
        return False
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return False
    host = (parsed.hostname or parsed.netloc).lower()
    tracked = ALL_TRACKED_AFFILIATE_HOSTS + tuple(h.lower() for h in extra_hosts if h)
    return any(th in host for th in tracked)


def detect_affiliate_key(url: str) -> Optional[str]:
    if not url:
        return None
    host = urllib.parse.urlparse(url).netloc.lower()
    for suffix, key in DOMAIN_MAP:
        if suffix in host:
            return key
    return None


def normalize_platform_key(platform_or_url: str) -> str:
    raw = (platform_or_url or "").strip().lower()
    if raw.startswith("http"):
        return detect_affiliate_key(raw) or "other"
    if "蝦皮" in raw or "shopee" in raw:
        return "shopee"
    if "酷澎" in raw or "coupang" in raw:
        return "coupang"
    if "momo" in raw:
        return "momo"
    if "yahoo" in raw:
        return "yahoo"
    if "etmall" in raw or "東森" in raw:
        return "etmall"
    if "pchome" in raw or "24h" in raw:
        return "pchome"
    if "京東" in raw or "jd.com" in raw or raw == "jd":
        return "jd"
    if "博客來" in raw or "books" in raw:
        return "books"
    if "樂天" in raw or "rakuten" in raw:
        return "rakuten"
    if "klook" in raw:
        return "klook"
    if "kkday" in raw:
        return "kkday"
    if "friday" in raw:
        return "friday"
    return "other"


def load_affiliate_config(path: Optional[Path] = None) -> dict[str, Any]:
    """載入分潤模板、自訂網域模板與佣金率設定（檔案不存在時安全回傳預設值）。"""
    cfg_path = path or DEFAULT_AFFILIATE_CONFIG_PATH
    data: dict[str, Any] = {
        "templates": {},
        "domain_templates": {},
        "commission_rates": dict(DEFAULT_COMMISSION_RATES),
    }
    if cfg_path.exists():
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            templates = raw.get("templates") or raw.get("affiliate") or {}
            if isinstance(templates, dict):
                data["templates"].update(templates)
            domain_templates = raw.get("domain_templates") or {}
            if isinstance(domain_templates, dict):
                data["domain_templates"].update(domain_templates)
            rates = raw.get("commission_rates") or {}
            if isinstance(rates, dict):
                for k, v in rates.items():
                    try:
                        data["commission_rates"][str(k).lower()] = float(v)
                    except (TypeError, ValueError):
                        pass

    # 允許透過環境變數覆寫模板（避免把個人分潤 ID 寫進公開 repo）
    for key in ("pchome", "momo", "yahoo", "etmall", "coupang", "shopee", "jd", "books", "rakuten", "klook", "kkday", "friday", "default"):
        env_val = os.getenv(f"TW_DEAL_AFFILIATE_{key.upper()}", "").strip()
        if env_val:
            data["templates"][key] = env_val
    return data


def shorten_product_url(url: str) -> str:
    """縮短過長的電商中文 slug 網址，避免社群平台（如 Threads 500 字上限）發佈時撐爆字數。

    目前處理：
      - Yahoo 購物中心長中文 slug：
        https://tw.buy.yahoo.com/gdsale/<中文slug>-11627634.html
        -> https://tw.buy.yahoo.com/gdsale/gdsale.asp?gdid=11627634
        （已實測 Yahoo 直連 HTTP 200 與通路王 Deep Link HTTP 302 皆正常跳轉）
    """
    if not url:
        return ""
    parsed = urllib.parse.urlparse(url)
    host = parsed.netloc.lower()
    if host == "tw.buy.yahoo.com":
        m = _YAHOO_GDSALE_SLUG_RE.match(parsed.path)
        if m:
            return f"https://tw.buy.yahoo.com/gdsale/gdsale.asp?gdid={m.group(1)}"
    return url


def to_affiliate_url(url: str, affiliate_cfg: Optional[dict[str, Any]]) -> tuple[str, bool]:
    """回傳 (轉換後網址, 是否已套用分潤模板)。支援平台 key 與自訂 domain_templates。"""
    if not url or not affiliate_cfg:
        return url or "", False

    host = urllib.parse.urlparse(url).netloc.lower()
    if any(k in host for k in ALREADY_TRACKED_HOSTS):
        return url, True

    target_url = shorten_product_url(url)

    template = ""
    # 1. 優先比對自訂網域模板（讓使用者零改碼就能新增任何品牌）
    domain_templates = affiliate_cfg.get("domain_templates")
    if isinstance(domain_templates, dict):
        for suffix, tmpl in domain_templates.items():
            if suffix and str(suffix).lower() in host and str(tmpl or "").strip():
                template = str(tmpl).strip()
                break

    # 2. 其次比對內建平台 key
    templates = affiliate_cfg.get("templates") if isinstance(affiliate_cfg.get("templates"), dict) else affiliate_cfg
    if not template:
        key = detect_affiliate_key(target_url)
        if key and isinstance(templates, dict):
            template = str(templates.get(key) or "").strip()
    if not template and isinstance(templates, dict):
        template = str(templates.get("default") or "").strip()
    if not template:
        return target_url, False

    encoded = urllib.parse.quote(target_url, safe="")
    rewritten = template.replace("{url_encoded}", encoded).replace("{url}", target_url)
    return rewritten, rewritten != target_url


def estimate_commission(
    price: Optional[float],
    platform_or_url: str,
    explicit_rate: Optional[float] = None,
    commission_rates: Optional[dict[str, float]] = None,
) -> dict[str, Any]:
    """精算單件預估分潤金額（售價 × 分潤%）。"""
    platform_key = normalize_platform_key(platform_or_url)
    rates = commission_rates or DEFAULT_COMMISSION_RATES

    if explicit_rate is not None:
        rate = float(explicit_rate)
        if rate > 1.0:
            rate = rate / 100.0
    else:
        rate = float(rates.get(platform_key, 0.02))

    if price is None or float(price) <= 0:
        return {
            "platform_key": platform_key,
            "commission_rate": round(rate, 4),
            "commission_pct": round(rate * 100.0, 2),
            "est_commission_ntd": 0.0,
        }

    est = round(float(price) * rate, 1)
    return {
        "platform_key": platform_key,
        "commission_rate": round(rate, 4),
        "commission_pct": round(rate * 100.0, 2),
        "est_commission_ntd": est,
    }
