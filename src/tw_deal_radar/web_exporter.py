from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from .config import PROJECT_ROOT
from .db import DealRadarDB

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

    for item in evaluated_normal:
        prod = item["product"]
        snap = item["snapshot"]
        bench = item["benchmark"]
        stats = item["stats"]
        dec = item["decision"]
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
                "coupang_url": prod.get("coupang_url", ""),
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
                "initial_track": dec.track,
                "initial_score": dec.score,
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
