from __future__ import annotations

import concurrent.futures
import csv
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .config import PROJECT_ROOT
from .coupang_parser import (
    CoupangPageSnapshot,
    fetch_coupang_public_page,
    parse_coupang_html,
)
from .db import DealRadarDB

DEFAULT_PRICE_UPDATES_CSV = PROJECT_ROOT / "data" / "price_updates.csv"

WAF_SIGNATURES = (
    "access denied",
    "cf-browser-verification",
    "just a moment...",
    "attention required! | cloudflare",
    "captcha",
    "verify you are human",
)


def _to_float(val: str) -> Optional[float]:
    s = (val or "").strip()
    if not s:
        return None
    return float(s.replace(",", ""))


def _to_int(val: str) -> Optional[int]:
    s = (val or "").strip()
    if not s:
        return None
    return int(float(s.replace(",", "")))


def _to_bool(val: str) -> bool:
    return (val or "").strip().lower() in ("1", "true", "yes", "y", "是")


def import_prices_from_csv(
    db: DealRadarDB,
    csv_path: Optional[Path] = None,
) -> dict[str, Any]:
    """
    從 data/price_updates.csv 批次匯入實測價格與蝦皮成交基準。
    可直接於 GitHub 網頁版編輯此 CSV，推播後即自動重算全榜並更新 Cloudflare Pages。
    """
    path = Path(csv_path) if csv_path else DEFAULT_PRICE_UPDATES_CSV
    if not path.exists():
        return {"ok": False, "reason": f"找不到檔案: {path}", "updated_snapshots": 0, "updated_benchmarks": 0}

    existing_skus = {p["sku_id"] for p in db.list_products(active_only=False)}
    updated_snapshots = 0
    updated_benchmarks = 0
    skipped_unknown: list[str] = []

    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            sku_id = (row.get("sku_id") or "").strip()
            if not sku_id or sku_id.startswith("#"):
                continue
            if sku_id not in existing_skus:
                skipped_unknown.append(sku_id)
                continue

            normal_price = _to_float(row.get("normal_price", ""))
            wow_price = _to_float(row.get("wow_price", ""))
            is_first_order = _to_bool(row.get("is_first_order", ""))
            sold_ratio = _to_int(row.get("sold_ratio", ""))
            monthly_buyers = _to_int(row.get("monthly_buyers", ""))
            review_count = _to_int(row.get("review_count", ""))
            source = (row.get("source") or "csv_batch_update").strip()
            notes = (row.get("notes") or "").strip()

            if normal_price is not None or wow_price is not None:
                db.add_snapshot(
                    sku_id=sku_id,
                    source=source,
                    normal_price=normal_price,
                    wow_price=wow_price if wow_price is not None else normal_price,
                    promo_tag="首購限定(排除)" if is_first_order else "批次實測更新",
                    is_first_order=is_first_order,
                    sold_ratio=sold_ratio,
                    monthly_buyers=monthly_buyers,
                    review_count=review_count,
                )
                updated_snapshots += 1

            bench_price = _to_float(row.get("shopee_benchmark_price", ""))
            if bench_price is not None and bench_price > 0:
                db.add_benchmark(
                    sku_id=sku_id,
                    benchmark_price=bench_price,
                    channel="shopee",
                    competing_low_price=_to_float(row.get("competing_low_price", "")),
                    competing_low_channel=(row.get("competing_low_channel") or "").strip(),
                    verified=_to_bool(row.get("verified", "true")),
                    notes=notes,
                )
                updated_benchmarks += 1

    return {
        "ok": True,
        "csv_path": str(path),
        "updated_snapshots": updated_snapshots,
        "updated_benchmarks": updated_benchmarks,
        "skipped_unknown": skipped_unknown,
    }


def _fetch_html_urllib(url: str, timeout: int = 15) -> tuple[int, str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8", errors="ignore")
    except Exception:
        return 0, ""


def _looks_like_waf(html_text: str) -> bool:
    low = html_text.lower()
    return any(sig in low for sig in WAF_SIGNATURES)


def sync_live_coupang_products(
    db: DealRadarDB,
    mode: str = "http",
    limit: int = 10,
    delay_seconds: float = 2.0,
) -> dict[str, Any]:
    """
    針對已綁定酷澎直接商品連結（/products/...）的 SKU 嘗試更新公開雙價。
    嚴格遵守不破解反爬蟲／不寫入無效頁原則：遇 403 或 WAF 驗證頁會安全略過並記錄狀態。
    """
    candidates = [
        p
        for p in db.list_products(active_only=True)
        if "/products/" in (p.get("coupang_url") or "")
    ][: max(1, limit)]

    results: list[dict[str, Any]] = []
    updated = 0
    blocked = 0
    failed = 0

    for idx, prod in enumerate(candidates):
        sku_id = prod["sku_id"]
        url = prod["coupang_url"]
        if idx > 0 and delay_seconds > 0:
            time.sleep(delay_seconds)

        snap: Optional[CoupangPageSnapshot] = None
        try:
            if mode == "playwright":
                snap = fetch_coupang_public_page(url)
            else:
                status, html_text = _fetch_html_urllib(url)
                if status in (403, 429, 503) or (html_text and _looks_like_waf(html_text)):
                    blocked += 1
                    results.append({"sku_id": sku_id, "status": "blocked_by_waf", "http_status": status})
                    continue
                if status != 200 or not html_text:
                    failed += 1
                    results.append({"sku_id": sku_id, "status": "http_error", "http_status": status})
                    continue
                snap = parse_coupang_html(html_text, url=url)
        except Exception as exc:
            failed += 1
            results.append({"sku_id": sku_id, "status": "error", "detail": str(exc)[:120]})
            continue

        if snap is None or (snap.normal_price is None and snap.wow_price is None):
            failed += 1
            results.append({"sku_id": sku_id, "status": "no_price_parsed"})
            continue

        db.add_snapshot(
            sku_id=sku_id,
            source=f"live_sync_{mode}",
            normal_price=snap.normal_price,
            wow_price=snap.wow_price,
            promo_tag=snap.promo_tag,
            is_first_order=snap.is_first_order,
            sold_ratio=snap.sold_ratio,
            monthly_buyers=snap.monthly_buyers,
            review_count=snap.review_count,
            in_stock=snap.in_stock,
        )
        updated += 1
        results.append(
            {
                "sku_id": sku_id,
                "status": "updated",
                "normal_price": snap.normal_price,
                "wow_price": snap.wow_price,
                "is_first_order": snap.is_first_order,
            }
        )

    return {
        "mode": mode,
        "attempted": len(candidates),
        "updated": updated,
        "blocked_by_waf": blocked,
        "failed": failed,
        "details": results,
    }


def _norm_token(text: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", (text or "").lower())


def _parse_num_safe(val: Any) -> Optional[float]:
    if val is None:
        return None
    s = re.sub(r"[^\d.]", "", str(val))
    try:
        return float(s) if s else None
    except ValueError:
        return None


def _search_pchome_candidates(query: str, timeout: int = 6) -> list[dict[str, Any]]:
    url = "https://ecshweb.pchome.com.tw/search/v4.3/all/results?" + urllib.parse.urlencode(
        {"q": query, "page": 1, "pageCount": 10}
    )
    status, text = _fetch_html_urllib(url, timeout=timeout)
    if status != 200 or not text:
        return []
    data = json.loads(text)
    out = []
    for p in data.get("Prods") or []:
        price = _parse_num_safe(p.get("Price"))
        name = (p.get("Name") or "").strip()
        if price and price > 0 and name:
            out.append({"channel": "PChome", "name": name, "price": price})
    return out


def _search_etmall_candidates(query: str, timeout: int = 6) -> list[dict[str, Any]]:
    url = "https://www.etmall.com.tw/Search/Get?" + urllib.parse.urlencode({"Keyword": query, "Page": 0})
    status, text = _fetch_html_urllib(url, timeout=timeout)
    if status != 200 or not text:
        return []
    data = json.loads(text)
    prods = ((data.get("SearchProductResult") or {}).get("products")) or []
    out = []
    for p in prods[:12]:
        if p.get("advertisementId"):
            continue
        price = _parse_num_safe(p.get("finalPrice"))
        name = (p.get("title") or "").strip()
        if price and price > 0 and name:
            out.append({"channel": "ETMall", "name": name, "price": price})
    return out


def _pick_best_market_match(
    candidates: list[dict[str, Any]],
    brand: str,
    name: str,
    model_no: str,
    ref_price: float,
) -> Optional[dict[str, Any]]:
    if not candidates or ref_price <= 0:
        return None
    lo, hi = ref_price * 0.45, ref_price * 1.85
    brand_tokens = [t for t in re.split(r"[\s/（）()]+", brand.lower()) if len(t) >= 2]
    model_norm = _norm_token(model_no)
    name_cjk = re.findall(r"[\u4e00-\u9fff]{2,}", name)
    name_tokens = [t.lower() for t in name_cjk[:3]]

    exact_model: list[dict[str, Any]] = []
    fuzzy_brand: list[dict[str, Any]] = []
    for c in candidates:
        p = float(c["price"])
        if not (lo <= p <= hi):
            continue
        cn_low = c["name"].lower()
        cn_norm = _norm_token(c["name"])
        if model_norm and len(model_norm) >= 4 and model_norm in cn_norm:
            exact_model.append(c)
            continue
        brand_hit = not brand_tokens or any(bt in cn_low for bt in brand_tokens)
        name_hit = not name_tokens or any(nt in cn_low for nt in name_tokens)
        if brand_hit and name_hit:
            fuzzy_brand.append(c)

    pool = exact_model or fuzzy_brand
    if not pool:
        return None
    return min(pool, key=lambda x: x["price"])


def sync_competing_market_prices(
    db: DealRadarDB,
    limit: int = 60,
    delay_seconds: float = 0.1,
    max_workers: int = 4,
) -> dict[str, Any]:
    """透過公開無 WAF 的 PChome 24h 與 ETMall 搜尋 API，自動更新 60 款 SKU 的他網公開低價。"""
    products = db.list_products(active_only=True)[: max(1, limit)]
    today_tag = datetime.now().strftime("%m/%d")
    tasks: list[tuple[dict[str, Any], dict[str, Any]]] = []
    skipped = 0
    for prod in products:
        bench = db.get_latest_benchmark(prod["sku_id"])
        if not bench or not bench.get("benchmark_price"):
            skipped += 1
            continue
        tasks.append((prod, bench))

    def _query_one(pair: tuple[dict[str, Any], dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any], Optional[dict[str, Any]]]:
        prod, bench = pair
        ref_price = float(bench["benchmark_price"])
        brand = (prod.get("brand") or "").strip()
        name = (prod.get("name") or "").strip()
        model_no = (prod.get("model_no") or "").strip()
        brand_short = brand.split()[0] if brand else ""
        query = f"{brand_short} {model_no}".strip() if len(_norm_token(model_no)) >= 4 else f"{brand_short} {name[:14]}".strip()
        if delay_seconds > 0:
            time.sleep(delay_seconds)

        cands: list[dict[str, Any]] = []
        try:
            cands.extend(_search_pchome_candidates(query))
        except Exception:
            pass
        try:
            cands.extend(_search_etmall_candidates(query))
        except Exception:
            pass
        try:
            from .price_verifier import fetch_feebee_prices
            for fb in fetch_feebee_prices(query, min_price=int(ref_price * 0.45), max_price=int(ref_price * 1.85), timeout=6):
                if fb["store"] != "酷澎":
                    cands.append({"channel": fb["store"], "name": fb["title"], "price": fb["price"]})
        except Exception:
            pass
        best = _pick_best_market_match(cands, brand, name, model_no, ref_price)
        if not best and len(_norm_token(model_no)) >= 4:
            alt_query = f"{brand_short} {name[:12]}".strip()
            alt_cands: list[dict[str, Any]] = []
            try:
                alt_cands.extend(_search_pchome_candidates(alt_query))
            except Exception:
                pass
            try:
                alt_cands.extend(_search_etmall_candidates(alt_query))
            except Exception:
                pass
            best = _pick_best_market_match(alt_cands, brand, name, "", ref_price)
        return prod, bench, best

    updated = 0
    matched_pchome = 0
    matched_etmall = 0
    details: list[dict[str, Any]] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
        for prod, bench, best in pool.map(_query_one, tasks):
            if not best:
                skipped += 1
                continue
            ch = best["channel"]
            if ch == "PChome":
                matched_pchome += 1
            else:
                matched_etmall += 1
            old_notes = re.sub(r"\s*｜即時他網低價\(.*?\)", "", (bench.get("notes") or "")).strip()
            new_note = f"{old_notes}｜即時他網低價({ch} ${int(best['price']):,} @ {today_tag})".lstrip("｜")
            db.add_benchmark(
                sku_id=prod["sku_id"],
                benchmark_price=float(bench["benchmark_price"]),
                channel=bench.get("channel") or "shopee",
                competing_low_price=float(best["price"]),
                competing_low_channel=f"{ch} ({today_tag})",
                monthly_sold_est=bench.get("monthly_sold_est"),
                verified=bool(bench.get("verified", 0)),
                notes=new_note,
            )
            updated += 1
            details.append({
                "sku_id": prod["sku_id"],
                "channel": ch,
                "competing_low_price": best["price"],
                "matched_title": best["name"][:48],
            })

    return {
        "attempted": len(products),
        "updated": updated,
        "matched_pchome": matched_pchome,
        "matched_etmall": matched_etmall,
        "skipped": skipped,
        "details": details[:15],
    }
