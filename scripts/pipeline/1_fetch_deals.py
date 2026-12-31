#!/usr/bin/env python3
"""Stage 1 (0-Token 純腳本)：抓取多平台公開優惠／SKU 基準資料與匯入檔，輸出 data/raw/YYYY-MM-DD.json。

絕不呼叫任何 LLM / AI API，不消耗 Token。
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from tw_deal_radar.db import DealRadarDB
from tw_deal_radar.link_guard import is_non_product_ecommerce_url
from tw_deal_radar.multi_sources import collect_multi_platform_deals
from tw_deal_radar.platform_scrapers import (
    MomoBlockedError,
    ShopeeCredentialsMissingError,
    search_momo,
    search_shopee,
    search_yahoo,
)
from tw_deal_radar.price_sync import DEFAULT_PRICE_UPDATES_CSV, import_prices_from_csv

DEFAULT_AFFILIATE_KEYWORDS: tuple[str, ...] = (
    "特福不沾鍋",
    "洗衣球",
    "氣炸鍋",
    "除濕機",
    "吹風機",
)
DEFAULT_KEYWORDS_FILE = ROOT / "data" / "affiliate_keywords.txt"
DEFAULT_AFFILIATE_PLATFORMS: tuple[str, ...] = ("yahoo", "momo", "shopee")

_PLATFORM_MERCHANT_LABEL: dict[str, str] = {
    "Yahoo": "Yahoo 購物",
    "momo": "momo 購物網",
    "Shopee": "蝦皮購物",
}


def _load_keywords(cli_keywords: list[str] | None, keywords_file: Path = DEFAULT_KEYWORDS_FILE) -> list[str]:
    if cli_keywords:
        return [k.strip() for k in cli_keywords if k.strip()]
    if keywords_file.exists():
        lines = [
            ln.strip()
            for ln in keywords_file.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        if lines:
            return lines
    return list(DEFAULT_AFFILIATE_KEYWORDS)


def fetch_affiliate_platform_deals(
    keywords: list[str],
    *,
    platforms: tuple[str, ...] = DEFAULT_AFFILIATE_PLATFORMS,
    per_keyword_limit: int = 6,
    delay: float = 0.25,
    diagnostics_out: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """從已開通分潤的平台（Yahoo / momo / Shopee API）抓取候選商品；異常與缺設定皆明確輸出診斷 log。"""
    items: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    seen_ids: set[tuple[str, str]] = set()
    blocked_platforms: set[str] = set()

    for raw_plat in platforms:
        plat = raw_plat.lower()
        if plat not in ("yahoo", "momo", "shopee"):
            print(f"  [{plat}] 略過：不支援的分潤抓取平台（僅支援 yahoo / momo / shopee）", file=sys.stderr)
            if diagnostics_out is not None:
                diagnostics_out[plat] = {"status": "unsupported", "added": 0, "raw_fetched": 0}
            continue

        plat_added = 0
        plat_raw_fetched = 0
        plat_errors: list[str] = []
        momo_using_feebee = False
        diag: dict[str, Any] = {"status": "ok", "added": 0, "raw_fetched": 0}

        for kw in keywords:
            if plat in blocked_platforms:
                break
            try:
                if plat == "yahoo":
                    rows = search_yahoo(kw, pages=1, delay=0)
                elif plat == "momo":
                    if momo_using_feebee:
                        rows = search_momo(kw, pages=1, delay=0, prefer_feebee=True)
                    else:
                        rows = search_momo(kw, pages=1, delay=0)
                else:
                    rows = search_shopee(kw, pages=1, limit=20, delay=0)
            except ShopeeCredentialsMissingError as exc:
                err_msg = str(exc)
                print(f"  [{plat}] 略過抓取：{err_msg}", file=sys.stderr)
                plat_errors.append(err_msg)
                diag["status"] = "missing_credentials"
                diag["missing_env_keys"] = exc.missing_keys
                diag["message"] = err_msg
                blocked_platforms.add(plat)
                break
            except Exception as exc:
                err_msg = str(exc)
                print(f"  [{plat}] 抓取「{kw}」略過：{err_msg}", file=sys.stderr)
                plat_errors.append(err_msg)
                if isinstance(exc, MomoBlockedError) or "403" in err_msg or "Forbidden" in err_msg:
                    diag["status"] = "blocked_403"
                    diag["message"] = err_msg
                    blocked_platforms.add(plat)
                else:
                    diag["status"] = "error"
                    diag["message"] = err_msg
                continue

            if plat == "momo" and not momo_using_feebee and any(r.get("source_via") == "feebee_fallback" for r in rows):
                momo_using_feebee = True
                diag["status"] = "feebee_fallback"
                diag["message"] = "momo 直連遭 Akamai WAF 阻擋（HTTP 403 Forbidden），已改用公開比價源 Feebee (?s=momoshop)"
                print(f"  [momo] {diag['message']}", file=sys.stderr)

            plat_raw_fetched += len(rows)
            valid = [
                r for r in rows
                if not r.get("is_ad")
                and (r.get("price") or 0) >= 150
                and (r.get("url") or "").startswith("http")
                and not is_non_product_ecommerce_url(r.get("url") or "")
                and (r.get("name") or "").strip()
            ]
            # 優先挑有評價或合理價格區間的代表品項
            valid.sort(key=lambda r: (-(int(r.get("reviews") or 0)), float(r.get("price") or 1e9)))
            picked = 0
            for r in valid:
                key = (str(r.get("platform") or plat), str(r.get("item_id") or r.get("url")))
                if key in seen_ids:
                    continue
                seen_ids.add(key)
                plat_name = str(r.get("platform") or plat)
                merchant = _PLATFORM_MERCHANT_LABEL.get(plat_name, plat_name)
                items.append({
                    "id": f"aff:{plat}:{r.get('item_id') or picked}",
                    "source_platform": f"{merchant}搜尋",
                    "merchant": merchant,
                    "title": r["name"],
                    "buy_price": float(r["price"]),
                    "url": r["url"],
                    "category": "price_drop",
                    "commission_rate": r.get("commission_rate"),
                    "snippet": f"關鍵字：{kw}｜{r.get('sales_text') or ''}".strip("｜"),
                })
                picked += 1
                plat_added += 1
                if picked >= per_keyword_limit:
                    break

        diag["added"] = plat_added
        diag["raw_fetched"] = plat_raw_fetched
        if plat_added > 0:
            counts[f"分潤平台({plat})"] = plat_added
            print(f"  [{plat}] 成功取得 {plat_added} 筆候選商品（原始 {plat_raw_fetched} 筆）", file=sys.stderr)
        elif not plat_errors:
            diag["status"] = "empty"
            diag["message"] = (
                f"完成 {len(keywords)} 個關鍵字搜尋，共取得 {plat_raw_fetched} 筆原始結果、通過篩選 0 筆"
                "（請確認關鍵字、售價 >= $150 門檻或平台 API 回傳）"
            )
            print(f"  [{plat}] {diag['message']}", file=sys.stderr)

        if diagnostics_out is not None:
            diagnostics_out[plat] = diag
    return items, counts


def _load_extra_csv_deals(csv_path: Path) -> list[dict[str, Any]]:
    """載入額外匯入的蝦皮高佣／酷澎 CSV 檔，轉為統一原始 deal 格式。"""
    if not csv_path.exists():
        return []
    out: list[dict[str, Any]] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        for idx, row in enumerate(csv.DictReader(fh), start=1):
            title = (row.get("title") or row.get("product_name") or row.get("商品名稱") or "").strip()
            if not title:
                continue
            raw_price = row.get("buy_price") or row.get("price") or row.get("售價") or row.get("價格") or ""
            try:
                buy_price = float(str(raw_price).replace(",", "").replace("$", "").strip())
            except ValueError:
                buy_price = None
            raw_comm = row.get("commission_rate") or row.get("分潤率") or ""
            try:
                comm_rate = float(str(raw_comm).replace("%", "").strip()) if raw_comm else None
            except ValueError:
                comm_rate = None
            out.append({
                "id": f"csv:{csv_path.stem}:{idx}",
                "source_platform": (row.get("platform") or row.get("平台") or "CSV匯入").strip(),
                "merchant": (row.get("merchant") or row.get("platform") or row.get("平台") or "電商").strip(),
                "title": title,
                "buy_price": buy_price,
                "url": (row.get("url") or row.get("offer_link") or row.get("連結") or "").strip(),
                "category": (row.get("category") or row.get("分類") or "price_drop").strip(),
                "commission_rate": comm_rate,
                "snippet": (row.get("note") or row.get("備註") or "").strip(),
            })
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="0-Token Stage 1: 蒐集多平台原始商品與優惠資料")
    parser.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"), help="日期戳記 YYYY-MM-DD")
    parser.add_argument("--db", help="自訂 SQLite 資料庫路徑")
    parser.add_argument("--sources", nargs="*", help="指定情報源（預設全部；offline 模式僅取 radar_skus + inbox）")
    parser.add_argument("--offline", action="store_true", help="離線模式：僅使用本機 SQLite SKU 庫與 data/inbox.txt")
    parser.add_argument("--no-affiliate-platforms", action="store_true", help="略過 Yahoo/momo/Shopee 分潤平台關鍵字抓取")
    parser.add_argument("--affiliate-keywords", nargs="*", help="自訂分潤平台抓取關鍵字")
    parser.add_argument("--affiliate-platforms", nargs="*", help="指定分潤抓取平台（預設 yahoo momo shopee）")
    parser.add_argument("--per-keyword-limit", type=int, default=6, help="每個關鍵字每平台最多抓幾筆（預設 6）")
    parser.add_argument("--import-csv", nargs="*", default=[], help="額外匯入蝦皮高佣／酷澎 CSV 檔案路徑")
    parser.add_argument("--out-dir", default=str(ROOT / "data" / "raw"), help="輸出目錄（預設 data/raw）")
    args = parser.parse_args(argv)

    db = DealRadarDB(Path(args.db) if args.db else None)
    db.seed_from_json()
    if DEFAULT_PRICE_UPDATES_CSV.exists():
        import_prices_from_csv(db, DEFAULT_PRICE_UPDATES_CSV)

    only_sources = args.sources
    if args.offline and not only_sources:
        only_sources = ["radar_skus", "inbox"]

    with contextlib.redirect_stdout(sys.stderr):
        raw_items, source_counts = collect_multi_platform_deals(db=db, only_sources=only_sources)

    aff_diagnostics: dict[str, dict[str, Any]] = {}
    if not args.offline and not args.no_affiliate_platforms:
        kws = _load_keywords(args.affiliate_keywords)
        plats = tuple(args.affiliate_platforms) if args.affiliate_platforms else DEFAULT_AFFILIATE_PLATFORMS
        aff_items, aff_counts = fetch_affiliate_platform_deals(
            kws,
            platforms=plats,
            per_keyword_limit=args.per_keyword_limit,
            diagnostics_out=aff_diagnostics,
        )
        raw_items.extend(aff_items)
        source_counts.update(aff_counts)

    csv_count = 0
    for csv_arg in args.import_csv:
        loaded = _load_extra_csv_deals(Path(csv_arg))
        raw_items.extend(loaded)
        csv_count += len(loaded)
    if csv_count:
        source_counts["imported_csv"] = csv_count

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{args.date}.json"
    latest_file = out_dir / "latest.json"

    payload = {
        "date": args.date,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "offline": bool(args.offline),
        "raw_count": len(raw_items),
        "source_counts": source_counts,
        "affiliate_diagnostics": aff_diagnostics,
        "items": raw_items,
    }
    encoded = json.dumps(payload, ensure_ascii=False, indent=2)
    out_file.write_text(encoded, encoding="utf-8")
    latest_file.write_text(encoded, encoding="utf-8")

    summary: dict[str, Any] = {
        "ok": True,
        "output": str(out_file),
        "raw_count": len(raw_items),
        "source_counts": source_counts,
    }
    if aff_diagnostics:
        summary["affiliate_diagnostics"] = aff_diagnostics
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
