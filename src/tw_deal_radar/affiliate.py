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

from .config import PROJECT_ROOT, get_coupang_api_env
from .link_guard import AFFILIATE_LINKS_CSV, load_affiliate_map, normalize_url_key

_YAHOO_GDSALE_SLUG_RE = re.compile(r"^/gdsale/.+-(\d{5,})\.html$", re.IGNORECASE)

DOMAIN_MAP: tuple[tuple[str, str], ...] = (
    ("pchome.com.tw", "pchome"),
    ("pchome.tw", "pchome"),
    ("momoshop.com.tw", "momo"),
    ("buy.yahoo.com", "yahoo"),
    ("tw.mall.yahoo.com", "yahoo"),
    ("etmall.com.tw", "etmall"),
    ("coupang.com", "coupang"),
    ("coupa.ng", "coupang"),
    ("shopee.tw", "shopee"),
    ("shope.ee", "shopee"),
    ("jd.com", "jd"),
    ("books.com.tw", "books"),
    ("rakuten.com.tw", "rakuten"),
    ("klook.com", "klook"),
    ("kkday.com", "kkday"),
    ("shopping.friday.tw", "friday"),
)

# Maps platform keys to common brand_home_links keys for clearer missing-template diagnostics.
_BRAND_HOME_LINK_ALIASES: dict[str, tuple[str, ...]] = {
    "coupang": ("coupang", "coupang_tw"),
    "shopee": ("shopee", "shopee_tw"),
    "yahoo": ("yahoo", "yahoo_buy"),
    "momo": ("momo", "momo_tw"),
    "pchome": ("pchome", "pchome_24h"),
    "etmall": ("etmall",),
}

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
    "coupa.ng",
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


def _extract_host(url: str) -> str:
    try:
        parsed = urllib.parse.urlsplit((url or "").strip())
    except ValueError:
        return ""
    if parsed.scheme.lower() not in ("http", "https"):
        return ""
    return (parsed.hostname or "").lower()


def _host_matches_suffix(host: str, suffix: str) -> bool:
    clean = (suffix or "").strip().lower().lstrip(".")
    if not host or not clean:
        return False
    return host == clean or host.endswith("." + clean)


def is_affiliate_url(url: str, extra_hosts: tuple[str, ...] = ()) -> bool:
    """Return True only when url is a valid HTTP(S) URL on a known affiliate tracking host."""
    raw = (url or "").strip()
    if not raw:
        return False
    host = _extract_host(raw)
    if not host:
        return False
    tracked = ALL_TRACKED_AFFILIATE_HOSTS + tuple(h.lower() for h in extra_hosts if h)
    return any(_host_matches_suffix(host, th) or th in host for th in tracked)


def detect_affiliate_key(url: str) -> Optional[str]:
    if not url:
        return None
    host = _extract_host(url)
    if not host:
        return None
    for suffix, key in DOMAIN_MAP:
        if _host_matches_suffix(host, suffix):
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


def load_affiliate_config(
    path: Optional[Path] = None,
    links_csv_path: Optional[Path] = None,
) -> dict[str, Any]:
    """載入分潤模板、自訂網域模板、手動對照表與佣金率設定（檔案不存在時安全回傳預設值）。"""
    cfg_path = path or DEFAULT_AFFILIATE_CONFIG_PATH
    data: dict[str, Any] = {
        "templates": {},
        "domain_templates": {},
        "brand_home_links": {},
        "manual_links": {},
        "coupang_deeplinks": {},
        "coupang_api_missing_keys": [],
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
            brand_home_links = raw.get("brand_home_links") or {}
            if isinstance(brand_home_links, dict):
                data["brand_home_links"].update(brand_home_links)
            rates = raw.get("commission_rates") or {}
            if isinstance(rates, dict):
                for k, v in rates.items():
                    try:
                        data["commission_rates"][str(k).lower()] = float(v)
                    except (TypeError, ValueError):
                        pass

    # 載入手動分潤單品對照表（data/affiliate_links.csv，例如酷澎 Partners / 蝦皮手動短鏈）
    csv_path = links_csv_path if links_csv_path is not None else (AFFILIATE_LINKS_CSV if path is None else None)
    if csv_path is not None and csv_path.exists():
        data["manual_links"] = load_affiliate_map(csv_path)

    # 允許透過環境變數覆寫模板（避免把個人分潤 ID 寫進公開 repo）
    for key in ("pchome", "momo", "yahoo", "etmall", "coupang", "shopee", "jd", "books", "rakuten", "klook", "kkday", "friday", "default"):
        env_val = os.getenv(f"TW_DEAL_AFFILIATE_{key.upper()}", "").strip()
        if env_val:
            data["templates"][key] = env_val

    # 記錄 Coupang Partners Deeplink API 環境變數缺漏診斷（僅記鍵名，絕不存放金鑰值）
    cp_env = get_coupang_api_env()
    cp_missing: list[str] = []
    if not cp_env["access_key"]:
        cp_missing.append("COUPANG_ACCESS_KEY")
    if not cp_env["secret_key"]:
        cp_missing.append("COUPANG_SECRET_KEY")
    data["coupang_api_missing_keys"] = cp_missing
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


def _has_brand_home_link(platform_key: str, affiliate_cfg: dict[str, Any]) -> bool:
    brand_home = affiliate_cfg.get("brand_home_links")
    if not isinstance(brand_home, dict):
        return False
    aliases = _BRAND_HOME_LINK_ALIASES.get(platform_key, (platform_key,))
    return any(str(brand_home.get(a) or "").strip() for a in aliases)


def resolve_affiliate_url(url: str, affiliate_cfg: Optional[dict[str, Any]]) -> dict[str, Any]:
    """解析單筆網址的分潤套用結果與未套用診斷原因（絕不印出或洩漏模板內容）。"""
    raw_url = (url or "").strip()
    if not raw_url:
        return {
            "affiliate_url": "",
            "applied": False,
            "source": "",
            "platform_key": "",
            "miss_reason": "missing_url",
        }

    host = _extract_host(raw_url)
    if not host:
        return {
            "affiliate_url": raw_url,
            "applied": False,
            "source": "",
            "platform_key": "",
            "miss_reason": "invalid_url",
        }

    detected_key = detect_affiliate_key(raw_url) or ""

    if is_affiliate_url(raw_url):
        return {
            "affiliate_url": raw_url,
            "applied": True,
            "source": "already_tracked",
            "platform_key": detected_key,
            "miss_reason": "",
        }

    target_url = shorten_product_url(raw_url)
    if not affiliate_cfg:
        return {
            "affiliate_url": target_url,
            "applied": False,
            "source": "",
            "platform_key": detected_key,
            "miss_reason": f"missing_template:{detected_key}" if detected_key else f"non_affiliate_domain:{host}",
        }

    # 1. 檢查手動單品對照表（data/affiliate_links.csv，例如酷澎 Partners / 蝦皮手動短鏈）
    manual_links = affiliate_cfg.get("manual_links")
    if isinstance(manual_links, dict) and manual_links:
        mapped = manual_links.get(normalize_url_key(raw_url)) or manual_links.get(normalize_url_key(target_url)) or ""
        if mapped and is_affiliate_url(mapped):
            return {
                "affiliate_url": mapped,
                "applied": True,
                "source": "csv_map",
                "platform_key": detected_key,
                "miss_reason": "",
            }

    # 2. 比對自訂網域模板（精確後綴比對，避免誤配子字串）
    template = ""
    source = ""
    domain_templates = affiliate_cfg.get("domain_templates")
    if isinstance(domain_templates, dict):
        for suffix, tmpl in domain_templates.items():
            if suffix and _host_matches_suffix(host, str(suffix)) and str(tmpl or "").strip():
                template = str(tmpl).strip()
                source = "domain_template"
                break

    # 3. 比對內建平台 key
    templates = affiliate_cfg.get("templates") if isinstance(affiliate_cfg.get("templates"), dict) else affiliate_cfg
    if not template and detected_key and isinstance(templates, dict):
        cand = str(templates.get(detected_key) or "").strip()
        if cand:
            template = cand
            source = "platform_template"
    if not template and isinstance(templates, dict):
        cand = str(templates.get("default") or "").strip()
        if cand:
            template = cand
            source = "default_template"

    if not template:
        # 4. Coupang Partners Deeplink API 批次轉換結果（限酷澎網域且須通過 is_affiliate_url 檢核）
        if detected_key == "coupang":
            norm_raw = normalize_url_key(raw_url)
            norm_target = normalize_url_key(target_url)
            coupang_deeplinks = affiliate_cfg.get("coupang_deeplinks")
            if isinstance(coupang_deeplinks, dict) and coupang_deeplinks:
                api_mapped = (
                    coupang_deeplinks.get(raw_url)
                    or coupang_deeplinks.get(target_url)
                    or (coupang_deeplinks.get(norm_raw) if norm_raw else "")
                    or (coupang_deeplinks.get(norm_target) if norm_target else "")
                    or ""
                )
                api_mapped = str(api_mapped).strip()
                if api_mapped and is_affiliate_url(api_mapped):
                    return {
                        "affiliate_url": api_mapped,
                        "applied": True,
                        "source": "coupang_deeplink_api",
                        "platform_key": detected_key,
                        "miss_reason": "",
                    }

            cp_item_errors = affiliate_cfg.get("coupang_api_item_errors")
            if isinstance(cp_item_errors, dict) and cp_item_errors:
                item_err = (
                    cp_item_errors.get(raw_url)
                    or (cp_item_errors.get(norm_raw) if norm_raw else "")
                    or (cp_item_errors.get(norm_target) if norm_target else "")
                    or ""
                )
                if item_err:
                    return {
                        "affiliate_url": target_url,
                        "applied": False,
                        "source": "",
                        "platform_key": detected_key,
                        "miss_reason": f"coupang_deeplink_api_error:{item_err}",
                    }

        if detected_key:
            if _has_brand_home_link(detected_key, affiliate_cfg):
                miss_reason = f"missing_template:{detected_key}(brand_home_link_only)"
            elif detected_key == "coupang" and affiliate_cfg.get("coupang_api_missing_keys"):
                missing_keys = [
                    str(k).strip()
                    for k in affiliate_cfg["coupang_api_missing_keys"]
                    if str(k).strip()
                ]
                miss_reason = (
                    f"missing_template:coupang(missing_env:{','.join(missing_keys)})"
                    if missing_keys
                    else "missing_template:coupang"
                )
            else:
                miss_reason = f"missing_template:{detected_key}"
        else:
            miss_reason = f"non_affiliate_domain:{host}"
        return {
            "affiliate_url": target_url,
            "applied": False,
            "source": "",
            "platform_key": detected_key,
            "miss_reason": miss_reason,
        }

    encoded = urllib.parse.quote(target_url, safe="")
    rewritten = template.replace("{url_encoded}", encoded).replace("{url}", target_url)
    applied = rewritten != target_url
    return {
        "affiliate_url": rewritten,
        "applied": applied,
        "source": source if applied else "",
        "platform_key": detected_key,
        "miss_reason": "" if applied else f"template_unchanged:{detected_key or host}",
    }


def to_affiliate_url(url: str, affiliate_cfg: Optional[dict[str, Any]]) -> tuple[str, bool]:
    """回傳 (轉換後網址, 是否已套用分潤模板)。支援手動對照表、平台 key 與自訂 domain_templates。"""
    res = resolve_affiliate_url(url, affiliate_cfg)
    return res["affiliate_url"], bool(res["applied"])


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
