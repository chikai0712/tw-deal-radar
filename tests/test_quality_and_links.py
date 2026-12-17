import csv
import sqlite3
import tempfile
import unittest
from pathlib import Path

from tw_deal_radar.db import DealRadarDB
from tw_deal_radar.link_guard import (
    apply_links_to_digest_items,
    build_search_url,
    clean_search_keyword,
    detect_platform,
    fix_url,
    load_affiliate_map,
    sanitize_url,
    write_missing_affiliate_template,
)
from tw_deal_radar.notifier_line import find_new_all_time_lows
from tw_deal_radar.price_history import (
    history_series,
    load_history_into_db,
    record_daily_history,
)
from tw_deal_radar.profit_engine import classify_opportunity


class LinkGuardTests(unittest.TestCase):
    def test_fix_ptt_typo(self):
        self.assertEqual(fix_url("https://www.ppt.cc/bbs/Lifeismoney/M.1.A.html"), "https://www.ptt.cc/bbs/Lifeismoney/M.1.A.html")

    def test_sanitize_drops_unknown_domain(self):
        self.assertEqual(sanitize_url("https://evil.example.xyz/deal"), "")
        self.assertEqual(sanitize_url("javascript:alert(1)"), "")
        self.assertTrue(sanitize_url("https://order.kfc.com.tw/promo"))
        self.assertTrue(sanitize_url("https://news.google.com/rss/articles/abc"))

    def test_detect_platform(self):
        self.assertEqual(detect_platform("https://www.tw.coupang.com/products/1"), "coupang")
        self.assertEqual(detect_platform("https://tw.buy.yahoo.com/gdsale/x"), "yahoo")
        self.assertEqual(detect_platform("https://www.neoflam.com.tw/x"), "brand")

    def test_clean_search_keyword(self):
        kw = clean_search_keyword("月月慶披薩 $199、炸雞 $209 12/")
        self.assertNotIn("$", kw)
        self.assertNotIn("12/", kw)
        self.assertIn("披薩", kw)
        self.assertNotIn("★", clean_search_keyword("★Tefal法國特福 彩盒包裝爵士系列不沾鍋"))
        url = build_search_url("shopee", "★Tefal法國特福 彩盒包裝")
        self.assertTrue(url.startswith("https://shopee.tw/search?keyword="))
        self.assertNotIn("%E2%98%85", url)

    def test_apply_links_dedupes_and_affiliates(self):
        items = [
            {"title": "A 鍋", "url": "https://www.tw.coupang.com/products/1?utm_source=x"},
            {"title": "A 鍋", "url": "https://www.tw.coupang.com/products/1"},
            {"title": "GTA6", "url": "https://www.ppt.cc/bbs/x.html"},
        ]
        aff = {"https://www.tw.coupang.com/products/1": "https://link.coupang.com/a/abc"}
        stats = apply_links_to_digest_items(items, aff_map=aff)
        self.assertEqual(len(items), 2)
        self.assertEqual(stats["deduped"], 1)
        self.assertEqual(items[0]["affiliate_url"], "https://link.coupang.com/a/abc")
        self.assertEqual(items[1]["url"], "https://www.ptt.cc/bbs/x.html")

    def test_affiliate_template_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "aff.csv"
            res = write_missing_affiliate_template(
                [("https://www.tw.coupang.com/products/9", "SKU X"), ("https://www.ptt.cc/x", "ptt")], path=p
            )
            self.assertEqual(res["added"], 1)
            rows = list(csv.DictReader(p.open(encoding="utf-8")))
            rows[0]["affiliate_url"] = "https://link.coupang.com/a/zzz"
            with p.open("w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                w.writeheader()
                w.writerows(rows)
            m = load_affiliate_map(p)
            self.assertEqual(m["https://www.tw.coupang.com/products/9"], "https://link.coupang.com/a/zzz")


class QualityRuleTests(unittest.TestCase):
    def test_cheaper_elsewhere_downgrades(self):
        dec = classify_opportunity(
            purchase_price=3999,
            benchmark_sell_price=4299,
            package_size_tier="home_delivery",
            competing_low_price=3222,
            competing_low_channel="PChome (12/17)",
            monthly_buyers=500,
        )
        self.assertEqual(dec.track, "CHEAPER_ELSEWHERE")
        self.assertIn("CHEAPER_ELSEWHERE", dec.flags)
        self.assertIn("PChome", dec.reason)
        self.assertLessEqual(dec.score, 15)

    def test_msrp_suspect_ignores_fake_discount(self):
        fake = classify_opportunity(
            purchase_price=1000, benchmark_sell_price=1050, normal_price=5000
        )
        self.assertIn("MSRP_SUSPECT", fake.flags)
        self.assertEqual(fake.track, "WATCHLIST")  # 灌水原價不能讓它被誤判成 Track C
        real = classify_opportunity(
            purchase_price=1000, benchmark_sell_price=1050, normal_price=1300
        )
        self.assertEqual(real.flags, [])
        self.assertEqual(real.track, "TRACK_C_AFFILIATE")


class PriceHistoryTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.db = DealRadarDB(Path(self.td.name) / "t.db")
        self.db.seed_from_json()
        self.csv = Path(self.td.name) / "hist.csv"

    def tearDown(self):
        self.td.cleanup()

    def test_record_is_idempotent_per_day(self):
        r1 = record_daily_history(self.db, path=self.csv, today="2026-12-01")
        r2 = record_daily_history(self.db, path=self.csv, today="2026-12-01")
        self.assertEqual(r1["total_rows"], r2["total_rows"])
        record_daily_history(self.db, path=self.csv, today="2026-12-02")
        self.assertEqual(record_daily_history(self.db, path=self.csv, today="2026-12-02")["days"], 2)

    def test_history_feeds_stats_and_new_low_alert(self):
        sku = next(
            x["product"]["sku_id"]
            for x in self.db.evaluate_all_skus()
            if x["decision"].track not in ("CHEAPER_ELSEWHERE", "EXCLUDE_FIRST_ORDER")
        )
        with self.csv.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["date", "sku_id", "buy_price", "normal_price", "wow_price", "competing_low_price", "competing_low_channel"])
            for d in range(1, 11):
                w.writerow([f"2026-12-{d:02d}", sku, "100000", "100000", "", "", ""])
        res = load_history_into_db(self.db, path=self.csv, today="2026-12-17")
        self.assertEqual(res["inserted"], 10)
        self.assertEqual(load_history_into_db(self.db, path=self.csv, today="2026-12-17")["inserted"], 0)

        stats = self.db.get_sku_stats(sku)
        self.assertGreaterEqual(stats["snapshot_count"], 11)
        self.assertGreater(stats["median_30d_price"], 1000)

        lows = find_new_all_time_lows(self.db.evaluate_all_skus())
        self.assertIn(sku, [x["product"]["sku_id"] for x in lows])
        self.assertEqual(len(history_series(self.csv)[sku]), 10)

    def test_history_today_not_backfilled(self):
        sku = self.db.list_products()[0]["sku_id"]
        with self.csv.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["date", "sku_id", "buy_price"])
            w.writerow(["2026-12-17", sku, "1"])
        self.assertEqual(load_history_into_db(self.db, path=self.csv, today="2026-12-17")["inserted"], 0)


if __name__ == "__main__":
    unittest.main()
