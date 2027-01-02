from __future__ import annotations

import json
import sqlite3
import statistics
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from .config import SEED_SKUS_PATH, get_db_path
from .link_guard import is_non_product_ecommerce_url
from .profit_engine import RoutingDecision, classify_opportunity

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS products (
    sku_id TEXT PRIMARY KEY,
    gtin_ean TEXT DEFAULT '',
    brand TEXT NOT NULL,
    name TEXT NOT NULL,
    model_no TEXT DEFAULT '',
    spec_normalized TEXT DEFAULT '',
    category TEXT NOT NULL,
    package_size_tier TEXT DEFAULT 'convenience_store',
    coupang_product_id TEXT DEFAULT '',
    coupang_url TEXT DEFAULT '',
    track_priority INTEGER DEFAULT 2,
    target_buy_price REAL DEFAULT 0,
    active INTEGER DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS price_snapshots (
    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku_id TEXT NOT NULL,
    source TEXT NOT NULL,
    normal_price REAL,
    wow_price REAL,
    promo_tag TEXT DEFAULT '',
    is_first_order INTEGER DEFAULT 0,
    sold_ratio INTEGER,
    monthly_buyers INTEGER,
    review_count INTEGER,
    in_stock INTEGER DEFAULT 1,
    captured_at TEXT NOT NULL,
    FOREIGN KEY (sku_id) REFERENCES products(sku_id)
);

CREATE INDEX IF NOT EXISTS idx_snapshots_sku_time
    ON price_snapshots(sku_id, captured_at DESC);

CREATE TABLE IF NOT EXISTS shopee_benchmarks (
    benchmark_id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku_id TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT 'shopee',
    benchmark_price REAL NOT NULL,
    competing_low_price REAL,
    competing_low_channel TEXT DEFAULT '',
    monthly_sold_est INTEGER,
    verified INTEGER DEFAULT 0,
    notes TEXT DEFAULT '',
    verified_at TEXT NOT NULL,
    FOREIGN KEY (sku_id) REFERENCES products(sku_id)
);

CREATE INDEX IF NOT EXISTS idx_benchmarks_sku_time
    ON shopee_benchmarks(sku_id, verified_at DESC);

CREATE TABLE IF NOT EXISTS alerts_and_decisions (
    alert_id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku_id TEXT NOT NULL,
    track TEXT NOT NULL,
    effective_buy_price REAL NOT NULL,
    est_net_profit REAL NOT NULL,
    est_net_margin REAL NOT NULL,
    sent_channel TEXT DEFAULT 'line',
    dedup_key TEXT NOT NULL,
    user_action TEXT DEFAULT 'pending',
    actual_profit REAL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (sku_id) REFERENCES products(sku_id)
);

CREATE INDEX IF NOT EXISTS idx_alerts_dedup
    ON alerts_and_decisions(dedup_key, created_at DESC);
"""


def utc_now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class DealRadarDB:
    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path else get_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def seed_from_json(self, seed_path: Optional[Path] = None) -> dict[str, int]:
        """從 seed_skus.json 冪等匯入種子 SKU、初始價格快照與市場基準。"""
        path = Path(seed_path) if seed_path else SEED_SKUS_PATH
        items = json.loads(path.read_text(encoding="utf-8"))
        now = utc_now_iso()
        inserted = 0
        skipped = 0

        with self._connect() as conn:
            for item in items:
                sku_id = item["sku_id"]
                seed_active = 1 if item.get("active", True) else 0
                seed_url = item.get("coupang_url", "")
                exists = conn.execute(
                    "SELECT active, coupang_url FROM products WHERE sku_id = ?", (sku_id,)
                ).fetchone()
                if exists:
                    # Sync seed deactivations and clear legacy generic non-product URLs on existing DBs
                    updates: list[str] = []
                    params: list[Any] = []
                    if seed_active == 0 and int(exists["active"]) != 0:
                        updates.append("active = 0")
                    existing_url = (exists["coupang_url"] or "").strip()
                    if existing_url and is_non_product_ecommerce_url(existing_url) and seed_url != existing_url:
                        updates.append("coupang_url = ?")
                        params.append(seed_url)
                    if updates:
                        updates.append("updated_at = ?")
                        params.append(now)
                        params.append(sku_id)
                        conn.execute(
                            f"UPDATE products SET {', '.join(updates)} WHERE sku_id = ?",
                            params,
                        )
                    skipped += 1
                    continue

                conn.execute(
                    """
                    INSERT INTO products (
                        sku_id, gtin_ean, brand, name, model_no, spec_normalized,
                        category, package_size_tier, coupang_product_id, coupang_url,
                        track_priority, target_buy_price, active, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sku_id,
                        item.get("gtin_ean", ""),
                        item["brand"],
                        item["name"],
                        item.get("model_no", ""),
                        item.get("spec_normalized", ""),
                        item.get("category", "other"),
                        item.get("package_size_tier", "convenience_store"),
                        item.get("coupang_product_id", ""),
                        seed_url,
                        int(item.get("track_priority", 2)),
                        float(item.get("target_buy_price", 0)),
                        seed_active,
                        now,
                        now,
                    ),
                )

                snap = item.get("initial_snapshot")
                if snap:
                    conn.execute(
                        """
                        INSERT INTO price_snapshots (
                            sku_id, source, normal_price, wow_price, promo_tag,
                            is_first_order, sold_ratio, monthly_buyers, review_count,
                            in_stock, captured_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            sku_id,
                            snap.get("source", "seed"),
                            snap.get("normal_price"),
                            snap.get("wow_price"),
                            snap.get("promo_tag", ""),
                            1 if snap.get("is_first_order") else 0,
                            snap.get("sold_ratio"),
                            snap.get("monthly_buyers"),
                            snap.get("review_count"),
                            1 if snap.get("in_stock", True) else 0,
                            now,
                        ),
                    )

                bench = item.get("initial_benchmark")
                if bench:
                    conn.execute(
                        """
                        INSERT INTO shopee_benchmarks (
                            sku_id, channel, benchmark_price, competing_low_price,
                            competing_low_channel, monthly_sold_est, verified, notes,
                            verified_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            sku_id,
                            bench.get("channel", "shopee"),
                            float(bench["benchmark_price"]),
                            bench.get("competing_low_price"),
                            bench.get("competing_low_channel", ""),
                            bench.get("monthly_sold_est"),
                            1 if bench.get("verified") else 0,
                            bench.get("notes", ""),
                            now,
                        ),
                    )
                inserted += 1

        return {"inserted": inserted, "skipped": skipped, "total_in_seed": len(items)}

    def add_product(self, product: dict[str, Any]) -> None:
        now = utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO products (
                    sku_id, gtin_ean, brand, name, model_no, spec_normalized,
                    category, package_size_tier, coupang_product_id, coupang_url,
                    track_priority, target_buy_price, active, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT(sku_id) DO UPDATE SET
                    gtin_ean=excluded.gtin_ean,
                    brand=excluded.brand,
                    name=excluded.name,
                    model_no=excluded.model_no,
                    spec_normalized=excluded.spec_normalized,
                    category=excluded.category,
                    package_size_tier=excluded.package_size_tier,
                    coupang_product_id=excluded.coupang_product_id,
                    coupang_url=excluded.coupang_url,
                    track_priority=excluded.track_priority,
                    target_buy_price=excluded.target_buy_price,
                    updated_at=excluded.updated_at
                """,
                (
                    product["sku_id"],
                    product.get("gtin_ean", ""),
                    product["brand"],
                    product["name"],
                    product.get("model_no", ""),
                    product.get("spec_normalized", ""),
                    product.get("category", "other"),
                    product.get("package_size_tier", "convenience_store"),
                    product.get("coupang_product_id", ""),
                    product.get("coupang_url", ""),
                    int(product.get("track_priority", 2)),
                    float(product.get("target_buy_price", 0)),
                    now,
                    now,
                ),
            )

    def add_snapshot(
        self,
        sku_id: str,
        source: str,
        normal_price: Optional[float],
        wow_price: Optional[float],
        promo_tag: str = "",
        is_first_order: bool = False,
        sold_ratio: Optional[int] = None,
        monthly_buyers: Optional[int] = None,
        review_count: Optional[int] = None,
        in_stock: bool = True,
        captured_at: Optional[str] = None,
    ) -> int:
        ts = captured_at or utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO price_snapshots (
                    sku_id, source, normal_price, wow_price, promo_tag,
                    is_first_order, sold_ratio, monthly_buyers, review_count,
                    in_stock, captured_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sku_id,
                    source,
                    normal_price,
                    wow_price,
                    promo_tag,
                    1 if is_first_order else 0,
                    sold_ratio,
                    monthly_buyers,
                    review_count,
                    1 if in_stock else 0,
                    ts,
                ),
            )
            return int(cur.lastrowid)

    def add_benchmark(
        self,
        sku_id: str,
        benchmark_price: float,
        channel: str = "shopee",
        competing_low_price: Optional[float] = None,
        competing_low_channel: str = "",
        monthly_sold_est: Optional[int] = None,
        verified: bool = True,
        notes: str = "",
        verified_at: Optional[str] = None,
    ) -> int:
        ts = verified_at or utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO shopee_benchmarks (
                    sku_id, channel, benchmark_price, competing_low_price,
                    competing_low_channel, monthly_sold_est, verified, notes,
                    verified_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sku_id,
                    channel,
                    benchmark_price,
                    competing_low_price,
                    competing_low_channel,
                    monthly_sold_est,
                    1 if verified else 0,
                    notes,
                    ts,
                ),
            )
            return int(cur.lastrowid)

    def list_products(self, active_only: bool = True) -> list[dict[str, Any]]:
        query = "SELECT * FROM products"
        if active_only:
            query += " WHERE active = 1"
        query += " ORDER BY track_priority ASC, sku_id ASC"
        with self._connect() as conn:
            return [dict(row) for row in conn.execute(query).fetchall()]

    def get_latest_benchmark(self, sku_id: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM shopee_benchmarks WHERE sku_id = ? ORDER BY verified_at DESC, rowid DESC LIMIT 1",
                (sku_id,),
            ).fetchone()
            return dict(row) if row else None

    def get_sku_history(self, sku_id: str, limit: int = 90) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM price_snapshots
                WHERE sku_id = ?
                ORDER BY captured_at DESC
                LIMIT ?
                """,
                (sku_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_sku_stats(self, sku_id: str) -> dict[str, Any]:
        """計算單一 SKU 的近 30 日中位數、歷史低價（排除首購）與 7 日評價增量。"""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT normal_price, wow_price, is_first_order, review_count, captured_at
                FROM price_snapshots
                WHERE sku_id = ?
                ORDER BY captured_at DESC
                """,
                (sku_id,),
            ).fetchall()

        now = datetime.now().astimezone()
        cutoff_30d = now - timedelta(days=30)
        cutoff_7d = now - timedelta(days=7)

        all_valid_prices: list[float] = []
        recent_30d_prices: list[float] = []
        latest_review: Optional[int] = None
        review_7d_ago: Optional[int] = None

        for row in rows:
            if row["is_first_order"]:
                continue
            eff_price = row["wow_price"] if row["wow_price"] is not None else row["normal_price"]
            if eff_price is not None and eff_price > 0:
                all_valid_prices.append(float(eff_price))
                try:
                    dt = datetime.fromisoformat(row["captured_at"])
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=now.tzinfo)
                    if dt >= cutoff_30d:
                        recent_30d_prices.append(float(eff_price))
                except ValueError:
                    recent_30d_prices.append(float(eff_price))

            rc = row["review_count"]
            if rc is not None:
                if latest_review is None:
                    latest_review = int(rc)
                try:
                    dt = datetime.fromisoformat(row["captured_at"])
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=now.tzinfo)
                    if dt <= cutoff_7d and review_7d_ago is None:
                        review_7d_ago = int(rc)
                except ValueError:
                    pass

        median_30d = round(statistics.median(recent_30d_prices), 2) if recent_30d_prices else None
        all_time_low = min(all_valid_prices) if all_valid_prices else None
        review_delta_7d = (
            (latest_review - review_7d_ago)
            if (latest_review is not None and review_7d_ago is not None)
            else None
        )
        return {
            "median_30d_price": median_30d,
            "all_time_low_price": all_time_low,
            "snapshot_count": len(rows),
            "review_delta_7d": review_delta_7d,
        }

    def evaluate_all_skus(self, is_promo_day: bool = False) -> list[dict[str, Any]]:
        """對全庫 SKU 執行 2026 多通路試算與雙軌分流，回傳依評分排序的評估清單。"""
        products = self.list_products(active_only=True)
        evaluated: list[dict[str, Any]] = []

        with self._connect() as conn:
            for prod in products:
                sku_id = prod["sku_id"]
                snap = conn.execute(
                    """
                    SELECT * FROM price_snapshots
                    WHERE sku_id = ?
                    ORDER BY captured_at DESC
                    LIMIT 1
                    """,
                    (sku_id,),
                ).fetchone()
                bench = conn.execute(
                    """
                    SELECT * FROM shopee_benchmarks
                    WHERE sku_id = ?
                    ORDER BY verified_at DESC
                    LIMIT 1
                    """,
                    (sku_id,),
                ).fetchone()
                if not snap or not bench:
                    continue

                buy_price = (
                    float(snap["wow_price"])
                    if snap["wow_price"] is not None
                    else float(snap["normal_price"] or 0)
                )
                if buy_price <= 0:
                    continue

                stats = self.get_sku_stats(sku_id)
                decision: RoutingDecision = classify_opportunity(
                    purchase_price=buy_price,
                    benchmark_sell_price=float(bench["benchmark_price"]),
                    package_size_tier=prod["package_size_tier"],
                    is_first_order=bool(snap["is_first_order"]),
                    normal_price=float(snap["normal_price"]) if snap["normal_price"] else None,
                    median_30d_price=stats["median_30d_price"],
                    sold_ratio=snap["sold_ratio"],
                    monthly_buyers=snap["monthly_buyers"],
                    competing_low_price=(
                        float(bench["competing_low_price"])
                        if bench["competing_low_price"]
                        else None
                    ),
                    is_promo_day=is_promo_day,
                    competing_low_channel=bench["competing_low_channel"] or "",
                )

                evaluated.append(
                    {
                        "product": prod,
                        "snapshot": dict(snap),
                        "benchmark": dict(bench),
                        "stats": stats,
                        "effective_buy_price": buy_price,
                        "decision": decision,
                    }
                )

        evaluated.sort(key=lambda x: x["decision"].score, reverse=True)
        return evaluated

    def should_send_alert(self, dedup_key: str, cooldown_hours: int = 12) -> bool:
        """零雜訊防重發檢查：相同 SKU + 價位在冷卻時間內不重複推播。"""
        cutoff = (datetime.now().astimezone() - timedelta(hours=cooldown_hours)).isoformat(
            timespec="seconds"
        )
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM alerts_and_decisions
                WHERE dedup_key = ? AND created_at >= ?
                LIMIT 1
                """,
                (dedup_key, cutoff),
            ).fetchone()
            return row is None

    def log_alert(
        self,
        sku_id: str,
        track: str,
        effective_buy_price: float,
        est_net_profit: float,
        est_net_margin: float,
        dedup_key: str,
        sent_channel: str = "line",
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO alerts_and_decisions (
                    sku_id, track, effective_buy_price, est_net_profit,
                    est_net_margin, sent_channel, dedup_key, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sku_id,
                    track,
                    effective_buy_price,
                    est_net_profit,
                    est_net_margin,
                    sent_channel,
                    dedup_key,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)
