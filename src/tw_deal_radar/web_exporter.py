from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .config import PROJECT_ROOT
from .db import DealRadarDB
from .link_guard import affiliate_for, detect_platform, load_affiliate_map, platform_label, sanitize_url
from .price_history import history_series

DEFAULT_WEB_DIR = PROJECT_ROOT / "web"


def export_web_data(
    db: DealRadarDB,
    output_path: Optional[Path] = None,
) -> dict[str, Any]:
    """將 SQLite 資料庫中的 SKU、最新雙價快照與市場基準匯出為前端靜態站使用的 JSON。"""
    target = Path(output_path) if output_path else (DEFAULT_WEB_DIR / "data.json")
    target.parent.mkdir(parents=True, exist_ok=True)

    evaluated_normal = db.evaluate_all_skus(is_promo_day=False)
    items_payload: list[dict[str, Any]] = []
    aff_map = load_affiliate_map()
    series = history_series(days=30)

    for item in evaluated_normal:
        prod = item["product"]
        snap = item["snapshot"]
        bench = item["benchmark"]
        stats = item["stats"]
        dec = item["decision"]
        source_url = sanitize_url(prod.get("coupang_url", ""))
        source_platform = detect_platform(source_url)
        items_payload.append(
            {
                "sku_id": prod["sku_id"],
                "gtin_ean": prod.get("gtin_ean", ""),
                "brand": prod["brand"],
                "name": prod["name"],
                "model_no": prod.get("model_no", ""),
                "spec_normalized": prod.get("spec_normalized", ""),
                "category": prod["category"],
                "package_size_tier": prod["package_size_tier"],
                "coupang_url": prod.get("coupang_url", ""),  # 舊欄位：保留給 SKU 編輯器與 localStorage 相容
                "source_url": source_url,
                "source_platform": source_platform,
                "source_label": platform_label(source_platform) if source_url else "",
                "affiliate_url": affiliate_for(source_url, aff_map),
                "target_buy_price": prod.get("target_buy_price", 0),
                "normal_price": snap.get("normal_price"),
                "wow_price": snap.get("wow_price"),
                "effective_buy_price": item["effective_buy_price"],
                "promo_tag": snap.get("promo_tag", ""),
                "is_first_order": bool(snap.get("is_first_order", 0)),
                "sold_ratio": snap.get("sold_ratio"),
                "monthly_buyers": snap.get("monthly_buyers"),
                "review_count": snap.get("review_count"),
                "benchmark_price": bench.get("benchmark_price"),
                "competing_low_price": bench.get("competing_low_price"),
                "competing_low_channel": bench.get("competing_low_channel", ""),
                "monthly_sold_est": bench.get("monthly_sold_est"),
                "verified": bool(bench.get("verified", 0)),
                "notes": bench.get("notes", ""),
                "median_30d_price": stats.get("median_30d_price"),
                "all_time_low_price": stats.get("all_time_low_price"),
                "snapshot_count": stats.get("snapshot_count"),
                "history_30d": series.get(prod["sku_id"], []),
                "initial_track": dec.track,
                "initial_score": dec.score,
                "quality_flags": list(getattr(dec, "flags", []) or []),
            }
        )

    bundle = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "fee_policy_version": "2026-12-11-TW",
        "sku_count": len(items_payload),
        "items": items_payload,
    }
    target.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"output_path": str(target), "sku_count": len(items_payload)}
