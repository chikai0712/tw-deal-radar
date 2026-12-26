"""聯盟分潤週報 CSV 精算模組（0-Token 純數學統計）。

支援蝦皮分潤（Shopee Affiliate）、酷澎夥伴（Coupang Partners）與通用聯盟 CSV 報表：
  - 精算總訂單數、總成交額（GMV）、總預估佣金、平均佣金率
  - 精算各品類點擊率、轉單率、收益排行
  - 精算「同店歸因 vs. 跨店整車歸因比例」（cross_shop_ratio）
"""
from __future__ import annotations

import csv
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Optional


def _to_float(val: Any) -> float:
    if val is None:
        return 0.0
    s = re.sub(r"[^\d.\-]", "", str(val))
    try:
        return float(s) if s else 0.0
    except ValueError:
        return 0.0


def _pick(row: dict[str, str], aliases: tuple[str, ...]) -> str:
    lower_map = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
    for alias in aliases:
        al = alias.lower()
        if al in lower_map and lower_map[al] != "":
            return lower_map[al]
    for k, v in lower_map.items():
        if not v:
            continue
        for alias in aliases:
            if alias.lower() in k:
                return v
    return ""


def _detect_cross_shop(row: dict[str, str]) -> bool:
    """判斷該筆訂單是否屬於「跨店／整車歸因」（點擊 A 店卻買了 B 店商品）。"""
    flag = _pick(
        row,
        (
            "attribution_type",
            "attribution",
            "order_type",
            "is_cross_shop",
            "cross_shop",
            "歸因類型",
            "是否跨店",
            "跨店歸因",
            "訂單歸因",
            "同店/跨店",
        ),
    ).lower()
    if any(k in flag for k in ("cross", "indirect", "跨店", "整車", "非同店", "true", "yes", "1", "是")):
        if not any(neg in flag for neg in ("same", "direct", "同店", "false", "no", "0", "否")):
            return True

    clicked_shop = _pick(row, ("clicked_shop", "點擊賣場", "推廣賣場"))
    ordered_shop = _pick(row, ("ordered_shop", "下單賣場", "成交賣場", "shop_name"))
    if clicked_shop and ordered_shop and clicked_shop.lower() != ordered_shop.lower():
        return True
    return False


def _detect_platform(path: Path, row: dict[str, str]) -> str:
    explicit = _pick(row, ("platform", "平台", "通路", "channel"))
    if explicit:
        return explicit
    fname = path.name.lower()
    if "shopee" in fname or "蝦皮" in fname:
        return "Shopee"
    if "coupang" in fname or "酷澎" in fname:
        return "Coupang"
    if "momo" in fname:
        return "momo"
    return "Unknown"


def parse_affiliate_csv(csv_path: Path) -> list[dict[str, Any]]:
    """解析單一聯盟分潤 CSV 成為標準訂單記錄清單。"""
    records: list[dict[str, Any]] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            if not row or all(not (v or "").strip() for v in row.values()):
                continue
            status = _pick(row, ("status", "order_status", "訂單狀態", "狀態")).lower()
            if any(bad in status for bad in ("cancel", "invalid", "取消", "無效", "退貨")):
                continue

            gmv = _to_float(_pick(row, ("gmv", "sales", "purchase_value", "order_amount", "成交金額", "銷售額", "訂單金額")))
            commission = _to_float(
                _pick(
                    row,
                    (
                        "commission",
                        "est_commission",
                        "net_commission",
                        "total_commission",
                        "預估佣金",
                        "分潤金額",
                        "佣金",
                    ),
                )
            )
            clicks = int(_to_float(_pick(row, ("clicks", "點擊數", "點擊"))))
            category = _pick(row, ("category", "l1_category", "品類", "分類", "類別")) or "未分類"
            order_id = _pick(row, ("order_id", "訂單編號", "訂單id"))
            item_name = _pick(row, ("item_name", "product_name", "商品名稱", "品名"))
            platform = _detect_platform(csv_path, row)
            is_cross = _detect_cross_shop(row)

            records.append({
                "source_file": csv_path.name,
                "platform": platform,
                "order_id": order_id,
                "item_name": item_name,
                "category": category,
                "gmv": round(gmv, 2),
                "commission": round(commission, 2),
                "clicks": clicks,
                "is_cross_shop": is_cross,
            })
    return records


def aggregate_weekly_reports(csv_paths: list[Path], period_label: Optional[str] = None) -> dict[str, Any]:
    """彙總多份聯盟 CSV 報表，產出 data/stats/weekly.json。"""
    all_records: list[dict[str, Any]] = []
    for p in csv_paths:
        if p.exists() and p.is_file():
            all_records.extend(parse_affiliate_csv(p))

    total_orders = len(all_records)
    total_gmv = round(sum(r["gmv"] for r in all_records), 2)
    total_commission = round(sum(r["commission"] for r in all_records), 2)
    total_clicks = sum(r["clicks"] for r in all_records)

    cross_recs = [r for r in all_records if r["is_cross_shop"]]
    same_recs = [r for r in all_records if not r["is_cross_shop"]]

    cross_orders = len(cross_recs)
    cross_gmv = round(sum(r["gmv"] for r in cross_recs), 2)
    cross_commission = round(sum(r["commission"] for r in cross_recs), 2)

    by_cat_raw: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"orders": 0, "gmv": 0.0, "commission": 0.0, "clicks": 0, "cross_shop_orders": 0}
    )
    by_plat_raw: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"orders": 0, "gmv": 0.0, "commission": 0.0, "clicks": 0, "cross_shop_orders": 0}
    )

    for r in all_records:
        for bucket in (by_cat_raw[r["category"]], by_plat_raw[r["platform"]]):
            bucket["orders"] += 1
            bucket["gmv"] = round(bucket["gmv"] + r["gmv"], 2)
            bucket["commission"] = round(bucket["commission"] + r["commission"], 2)
            bucket["clicks"] += r["clicks"]
            if r["is_cross_shop"]:
                bucket["cross_shop_orders"] += 1

    def _finalize(raw_map: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for name, b in raw_map.items():
            cvr = round(b["orders"] / b["clicks"], 4) if b["clicks"] > 0 else None
            eff_rate = round(b["commission"] / b["gmv"], 4) if b["gmv"] > 0 else 0.0
            cross_ratio = round(b["cross_shop_orders"] / b["orders"], 4) if b["orders"] > 0 else 0.0
            out.append({
                "name": name,
                "orders": b["orders"],
                "gmv": b["gmv"],
                "commission": b["commission"],
                "effective_commission_rate": eff_rate,
                "clicks": b["clicks"],
                "conversion_rate": cvr,
                "cross_shop_orders": b["cross_shop_orders"],
                "cross_shop_ratio": cross_ratio,
            })
        out.sort(key=lambda x: x["commission"], reverse=True)
        return out

    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "period": period_label or datetime.now().strftime("%Y-W%W"),
        "source_files": [p.name for p in csv_paths if p.exists()],
        "summary": {
            "total_orders": total_orders,
            "total_gmv": total_gmv,
            "total_commission": total_commission,
            "effective_commission_rate": round(total_commission / total_gmv, 4) if total_gmv > 0 else 0.0,
            "total_clicks": total_clicks,
            "conversion_rate": round(total_orders / total_clicks, 4) if total_clicks > 0 else None,
            "same_shop_orders": len(same_recs),
            "cross_shop_orders": cross_orders,
            "cross_shop_gmv": cross_gmv,
            "cross_shop_commission": cross_commission,
            "cross_shop_order_ratio": round(cross_orders / total_orders, 4) if total_orders > 0 else 0.0,
            "cross_shop_commission_ratio": round(cross_commission / total_commission, 4) if total_commission > 0 else 0.0,
        },
        "by_category": _finalize(by_cat_raw),
        "by_platform": _finalize(by_plat_raw),
    }
