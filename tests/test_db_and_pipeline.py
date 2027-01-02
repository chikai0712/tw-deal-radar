from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from tw_deal_radar.content_helper import (
    generate_short_video_script,
    generate_social_deal_post,
)
from tw_deal_radar.db import DealRadarDB
from tw_deal_radar.notifier_line import format_line_alert_text, send_line_push_message
from tw_deal_radar.price_sync import import_prices_from_csv
from tw_deal_radar.web_exporter import export_web_data


class TestDBAndPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test_radar.db"
        self.db = DealRadarDB(self.db_path)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_seed_60_skus_idempotent_and_evaluate(self) -> None:
        res1 = self.db.seed_from_json()
        self.assertEqual(res1["inserted"], 60)
        self.assertEqual(res1["skipped"], 0)

        res2 = self.db.seed_from_json()
        self.assertEqual(res2["inserted"], 0)
        self.assertEqual(res2["skipped"], 60)

        csv_res = import_prices_from_csv(self.db)
        self.assertTrue(csv_res["ok"])
        self.assertGreaterEqual(csv_res["updated_snapshots"], 5)

        evaluated = self.db.evaluate_all_skus(is_promo_day=False)
        # 60 seeded SKUs with CORNING-3L deactivated due to broken Yahoo activity URL
        self.assertEqual(len(evaluated), 59)
        self.assertNotIn("CORNING-3L", {x["product"]["sku_id"] for x in evaluated})

        out_json = Path(self.tmpdir.name) / "data.json"
        web_res = export_web_data(self.db, output_path=out_json)
        self.assertEqual(web_res["sku_count"], 59)
        self.assertTrue(out_json.exists())

        # 驗證 LINE 快報格式化與 Dry-Run 推播
        text = format_line_alert_text(evaluated)
        self.assertIn("TW-DealRadar", text)
        dry = send_line_push_message(text=text, dry_run=True)
        self.assertTrue(dry["ok"])
        self.assertTrue(dry["dry_run"])

        # 驗證 Track C 文案與短影音腳本生成（含合規利益揭露標籤）
        post = generate_social_deal_post(evaluated[0])
        self.assertIn("#合作", post)
        self.assertIn("#分潤連結", post)
        script = generate_short_video_script(evaluated[0])
        self.assertIn("30秒短影音腳本", script)

    def test_30d_median_and_7d_review_delta_and_alert_dedup(self) -> None:
        self.db.seed_from_json()
        now = datetime.now().astimezone()
        ts_10d = (now - timedelta(days=10)).isoformat(timespec="seconds")
        ts_2d = (now - timedelta(days=2)).isoformat(timespec="seconds")

        # 寫入歷史非首購快照與一筆首購干擾快照
        self.db.add_snapshot(
            sku_id="TEFAL-B266S393",
            source="test",
            normal_price=899,
            wow_price=799,
            review_count=1200,
            captured_at=ts_10d,
        )
        self.db.add_snapshot(
            sku_id="TEFAL-B266S393",
            source="test_first_order",
            normal_price=799,
            wow_price=499,
            is_first_order=True,
            review_count=1250,
            captured_at=ts_2d,
        )

        stats = self.db.get_sku_stats("TEFAL-B266S393")
        # 首購 $499 必須被排除，歷史最低非首購價應為 $699
        self.assertEqual(stats["all_time_low_price"], 699.0)
        self.assertEqual(stats["review_delta_7d"], 117)  # 1317 - 1200

        # 驗證警報去重冷卻
        dedup_key = "TEFAL-B266S393:699"
        self.assertTrue(self.db.should_send_alert(dedup_key))
        self.db.log_alert(
            sku_id="TEFAL-B266S393",
            track="TRACK_C_AFFILIATE",
            effective_buy_price=699,
            est_net_profit=50,
            est_net_margin=0.05,
            dedup_key=dedup_key,
        )
        self.assertFalse(self.db.should_send_alert(dedup_key))


if __name__ == "__main__":
    unittest.main()
