"""每日價格快照（data/price_history.csv，進 Git 版控）。

SQLite（data/deal_radar.db）被 .gitignore 排除，雲端每次建置都從種子重建，所以
「近 30 日中位數／歷史最低價／突破歷史低價才推播」永遠沒有歷史可比。
這裡把每天的進價與他網低價寫成一行 CSV 跟著 repo 走，任何環境建置時再回灌進 SQLite。
"""
from __future__ import annotations

import csv
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from .config import PROJECT_ROOT
from .db import DealRadarDB

PRICE_HISTORY_CSV = PROJECT_ROOT / "data" / "price_history.csv"
HISTORY_FIELDS = [
    "date",
    "sku_id",
    "buy_price",
    "normal_price",
    "wow_price",
    "competing_low_price",
    "competing_low_channel",
]
HISTORY_SOURCE = "history_csv"
KEEP_DAYS = 400  # 保留約 13 個月，足夠看去年同期（雙 11／雙 12）


def _f(val: Any) -> Optional[float]:
    try:
        v = float(val)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def read_history(path: Optional[Path] = None) -> list[dict[str, Any]]:
    p = Path(path) if path else PRICE_HISTORY_CSV
    if not p.exists():
        return []
    with p.open(encoding="utf-8-sig", newline="") as f:
        return [dict(r) for r in csv.DictReader(f)]


def record_daily_history(
    db: DealRadarDB,
    path: Optional[Path] = None,
    today: Optional[str] = None,
) -> dict[str, int]:
    """以「日期＋SKU」為鍵寫入今日快照（同日重跑會覆蓋，不會重複累加）。"""
    p = Path(path) if path else PRICE_HISTORY_CSV
    today = today or datetime.now().astimezone().strftime("%Y-%m-%d")
    cutoff = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")

    rows = {(r["date"], r["sku_id"]): r for r in read_history(p) if r.get("date", "") >= cutoff}
    written = 0
    with db._connect() as conn:  # noqa: SLF001 — 同套件內部使用
        for prod in db.list_products(active_only=True):
            sku = prod["sku_id"]
            snap = conn.execute(
                "SELECT * FROM price_snapshots WHERE sku_id = ? AND source != ? ORDER BY captured_at DESC LIMIT 1",
                (sku, HISTORY_SOURCE),
            ).fetchone()
            bench = conn.execute(
                "SELECT * FROM shopee_benchmarks WHERE sku_id = ? ORDER BY verified_at DESC LIMIT 1",
                (sku,),
            ).fetchone()
            if not snap or snap["is_first_order"]:
                continue
            buy = snap["wow_price"] if snap["wow_price"] is not None else snap["normal_price"]
            if not _f(buy):
                continue
            rows[(today, sku)] = {
                "date": today,
                "sku_id": sku,
                "buy_price": f"{float(buy):.0f}",
                "normal_price": f"{float(snap['normal_price']):.0f}" if _f(snap["normal_price"]) else "",
                "wow_price": f"{float(snap['wow_price']):.0f}" if _f(snap["wow_price"]) else "",
                "competing_low_price": (
                    f"{float(bench['competing_low_price']):.0f}" if bench and _f(bench["competing_low_price"]) else ""
                ),
                "competing_low_channel": (bench["competing_low_channel"] or "") if bench else "",
            }
            written += 1

    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HISTORY_FIELDS)
        w.writeheader()
        for key in sorted(rows):
            w.writerow({k: rows[key].get(k, "") for k in HISTORY_FIELDS})
    return {"written": written, "total_rows": len(rows), "days": len({k[0] for k in rows})}


def load_history_into_db(
    db: DealRadarDB,
    path: Optional[Path] = None,
    today: Optional[str] = None,
) -> dict[str, int]:
    """把歷史 CSV 回灌成 SQLite 快照（冪等）。今天的資料以即時快照為準，不回灌。"""
    today = today or datetime.now().astimezone().strftime("%Y-%m-%d")
    known = {p["sku_id"] for p in db.list_products(active_only=False)}
    inserted = 0
    with db._connect() as conn:  # noqa: SLF001
        existing = {
            (r["sku_id"], r["captured_at"])
            for r in conn.execute(
                "SELECT sku_id, captured_at FROM price_snapshots WHERE source = ?", (HISTORY_SOURCE,)
            ).fetchall()
        }
        for r in read_history(path):
            d, sku = r.get("date", ""), r.get("sku_id", "")
            if not d or d >= today or sku not in known:
                continue
            ts = f"{d}T12:00:00+08:00"
            if (sku, ts) in existing:
                continue
            buy = _f(r.get("buy_price"))
            if not buy:
                continue
            normal = _f(r.get("normal_price"))
            wow = _f(r.get("wow_price"))
            if wow is None and normal is None:
                normal = buy
            conn.execute(
                """
                INSERT INTO price_snapshots (
                    sku_id, source, normal_price, wow_price, promo_tag, is_first_order,
                    sold_ratio, monthly_buyers, review_count, in_stock, captured_at
                ) VALUES (?, ?, ?, ?, '', 0, NULL, NULL, NULL, 1, ?)
                """,
                (sku, HISTORY_SOURCE, normal, wow, ts),
            )
            existing.add((sku, ts))
            inserted += 1
    return {"inserted": inserted}


def history_series(path: Optional[Path] = None, days: int = 30) -> dict[str, list[list[Any]]]:
    """回傳 {sku_id: [[date, buy_price, competing_low_price], ...]}（近 N 天，給前端畫走勢與標示）。"""
    rows = read_history(path)
    if not rows:
        return {}
    last = max(r["date"] for r in rows)
    cutoff = (datetime.strptime(last, "%Y-%m-%d") - timedelta(days=days - 1)).strftime("%Y-%m-%d")
    out: dict[str, list[list[Any]]] = {}
    for r in rows:
        if r["date"] < cutoff:
            continue
        out.setdefault(r["sku_id"], []).append([r["date"], _f(r.get("buy_price")), _f(r.get("competing_low_price"))])
    for v in out.values():
        v.sort(key=lambda x: x[0])
    return out
