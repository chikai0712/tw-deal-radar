"""Unit tests for non-product e-commerce URL guards and CORNING-3L SKU deactivation."""
from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tw_deal_radar import multi_sources, price_verifier
from tw_deal_radar.config import SEED_SKUS_PATH
from tw_deal_radar.coupang_api import is_coupang_product_url
from tw_deal_radar.db import DealRadarDB
from tw_deal_radar.link_guard import is_non_product_ecommerce_url, non_product_page_reason
from tw_deal_radar.platform_scrapers import parse_yahoo

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts" / "pipeline"
YAHOO_ACTIVITY_URL = "https://tw.buy.yahoo.com/activity/activity950?p=all2-00-220322-life"


def _load_script_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


class TestNonProductUrlGuard(unittest.TestCase):
    def test_detects_generic_non_product_ecommerce_pages(self) -> None:
        cases = [
            (YAHOO_ACTIVITY_URL, "yahoo_activity_page"),
            ("https://tw.buy.yahoo.com/brands/41166835", "yahoo_brand_page"),
            ("https://tw.buy.yahoo.com/category/2_914?pcid=4387690", "yahoo_category_page"),
            ("https://tw.buy.yahoo.com/search/product?p=康寧鍋", "yahoo_search_page"),
            ("https://tw.buy.yahoo.com/", "yahoo_homepage"),
            ("https://www.tw.coupang.com/", "coupang_homepage"),
            ("https://www.tw.coupang.com/srp/tefal%E9%8D%8B", "coupang_search_page"),
            ("https://www.momoshop.com.tw/search/searchShop.jsp?keyword=鍋", "momo_search_page"),
            ("https://www.momoshop.com.tw/edm/cmmedm.jsp?lpn=O123", "momo_activity_or_category_page"),
            ("https://24h.pchome.com.tw/search/?q=康寧鍋", "pchome_search_page"),
            ("https://24h.pchome.com.tw/onsale/", "pchome_activity_or_category_page"),
            ("https://www.etmall.com.tw/Search?keyword=康寧鍋", "etmall_search_page"),
            ("https://www.etmall.com.tw/Activity/dl/12345", "etmall_activity_or_category_page"),
            ("https://shopee.tw/search?keyword=康寧鍋", "shopee_search_page"),
            ("https://shopee.tw/m/double-12", "shopee_activity_page"),
            ("https://www.findprice.com.tw/g/neoflam%20momo", "aggregator_search_page"),
            ("https://www.neoflam.com.tw/zh-hant/categories/sales", "generic_category_page"),
        ]
        for url, expected_reason in cases:
            with self.subTest(url=url):
                self.assertEqual(non_product_page_reason(url), expected_reason)
                self.assertTrue(is_non_product_ecommerce_url(url))

    def test_allows_direct_product_tracked_and_informational_urls(self) -> None:
        allowed = [
            "https://tw.buy.yahoo.com/gdsale/gdsale.asp?gdid=11627634",
            "https://tw.buy.yahoo.com/gdsale/Corningware-3L-11888888.html",
            "https://www.tw.coupang.com/products/164221396434950",
            "https://www.coupang.com/vp/products/123456",
            "https://www.momoshop.com.tw/goods/GoodsDetail.jsp?i_code=12345678",
            "https://24h.pchome.com.tw/prod/DEAG12-A900ABC",
            "https://www.etmall.com.tw/i/7580804",
            "https://s.shopee.tw/abcd1234",
            "https://link.coupang.com/a/valid123",
            "https://coupa.ng/cb1234",
            "https://www.ptt.cc/bbs/Lifeismoney/M.1797471631.A.505.html",
            "https://order.kfc.com.tw/promo",
        ]
        for url in allowed:
            with self.subTest(url=url):
                self.assertEqual(non_product_page_reason(url), "")
                self.assertFalse(is_non_product_ecommerce_url(url))

    def test_coupang_product_url_rejects_homepage_and_search(self) -> None:
        self.assertTrue(is_coupang_product_url("https://www.tw.coupang.com/products/164221396434950"))
        self.assertFalse(is_coupang_product_url("https://www.tw.coupang.com/"))
        self.assertFalse(is_coupang_product_url("https://www.tw.coupang.com/srp/tefal%E9%8D%8B"))

    def test_price_verifier_rejects_yahoo_activity_page_without_verified_cheaper(self) -> None:
        bad_deal = {
            "source_platform": "酷澎套利雷達（SKU庫）",
            "merchant": "酷澎 Coupang",
            "title": "康寧 Corningware 經典康寧鍋 3L",
            "buy_price": 1999.0,
            "ref_price": 2190.0,
            "spread_amount": 191.0,
            "discount_pct": 8.7,
            "est_net_profit": 100.0,
            "url": YAHOO_ACTIVITY_URL,
        }
        good_deal = {
            "source_platform": "Yahoo 購物搜尋",
            "merchant": "Yahoo 購物",
            "title": "海洋拉娜經典乳霜 100ml",
            "buy_price": 7299.0,
            "url": "https://tw.buy.yahoo.com/gdsale/gdsale.asp?gdid=11819200",
        }

        feebee_calls: list[str] = []

        def fake_feebee(query: str, min_price: int, max_price: int, timeout: int = 8):
            feebee_calls.append(query)
            if "康寧" in query or "Corningware" in query:
                # Even if Feebee returned higher prices, the activity page must NEVER pass
                return [{"store": "momo", "price": 2590.0, "title": "康寧 Corningware 經典康寧鍋 3L"}]
            return [{"store": "momo", "price": 11900.0, "title": "海洋拉娜 經典乳霜 100ml"}]

        with patch.object(price_verifier, "fetch_feebee_prices", side_effect=fake_feebee):
            checked_bad = price_verifier.verify_single_deal(bad_deal)
            self.assertEqual(checked_bad["verification_status"], "invalid_non_product_url")
            self.assertNotEqual(checked_bad["verification_status"], "verified_cheaper")
            self.assertEqual(checked_bad["non_product_url_reason"], "yahoo_activity_page")
            self.assertIsNone(checked_bad["spread_amount"])
            self.assertIsNone(checked_bad["est_net_profit"])
            self.assertEqual(feebee_calls, [])  # Short-circuited before Feebee call

            kept, stats = price_verifier.verify_digest_deals([bad_deal, good_deal], drop_fake_deals=True, max_workers=1)

        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["title"], "海洋拉娜經典乳霜 100ml")
        self.assertEqual(kept[0]["verification_status"], "verified_cheaper")
        self.assertEqual(stats["verified_cheaper"], 1)
        self.assertEqual(stats["rejected_non_product_url"], 1)
        self.assertEqual(stats["rejected_fake_or_overpriced"], 1)

    def test_stage2_score_deals_blocks_yahoo_activity_page_in_both_live_and_skip_verify_modes(self) -> None:
        stage2 = _load_script_module("stage2_non_prod_test", "2_calc_metrics.py")
        aff_cfg = {
            "templates": {
                "yahoo": "https://product.mchannles.com/redirect_wa.php?k=TESTK&tourl={url_encoded}",
            },
            "commission_rates": {"yahoo": 0.03},
        }
        raw_items = [
            {
                "id": "bad_corning",
                "source_platform": "酷澎套利雷達（SKU庫）",
                "merchant": "酷澎 Coupang",
                "title": "康寧 Corningware 經典康寧鍋 3L",
                "buy_price": 1999.0,
                "url": YAHOO_ACTIVITY_URL,
                # Even if an upstream source pre-tagged verified_cheaper, Stage 2 must reject it
                "verification_status": "verified_cheaper",
            },
            {
                "id": "good_yahoo",
                "source_platform": "Yahoo 購物搜尋",
                "merchant": "Yahoo 購物",
                "title": "Panasonic 國際牌 6L 除濕機 F-Y12PM",
                "buy_price": 5990.0,
                "url": "https://tw.buy.yahoo.com/gdsale/gdsale.asp?gdid=11819200",
                "verification_status": "verified_cheaper",
            },
        ]

        # Mode A: skip_verify=True
        res_skip = stage2.score_deals(raw_items, skip_verify=True, aff_cfg=aff_cfg, top_n=10, enable_coupang_api=False)
        self.assertEqual([it["id"] for it in res_skip["items"]], ["good_yahoo"])
        self.assertEqual(res_skip["verification_stats"]["verified_cheaper"], 1)
        self.assertEqual(res_skip["verification_stats"]["rejected_non_product_url"], 1)

        # Mode B: live verify_digest_deals with mocked Feebee returning higher prices for both
        def fake_feebee(query: str, min_price: int, max_price: int, timeout: int = 8):
            if "F-Y12PM" in query or "除濕機" in query:
                return [{"store": "momo", "price": 6990.0, "title": "Panasonic 國際牌 6L 除濕機 F-Y12PM"}]
            return [{"store": "momo", "price": 2590.0, "title": "康寧 Corningware 經典康寧鍋 3L"}]

        with patch.object(price_verifier, "fetch_feebee_prices", side_effect=fake_feebee):
            res_live = stage2.score_deals(raw_items, skip_verify=False, aff_cfg=aff_cfg, top_n=10, enable_coupang_api=False)
        self.assertEqual([it["id"] for it in res_live["items"]], ["good_yahoo"])
        self.assertEqual(res_live["verification_stats"]["verified_cheaper"], 1)
        self.assertEqual(res_live["verification_stats"]["rejected_non_product_url"], 1)

    def test_stage1_scrapers_filter_out_yahoo_activity_urls(self) -> None:
        yahoo_html = (
            '<script id="isoredux-data">{"search":{"ecsearch":{"hits":['
            '{"ec_productno":"ACT1","ec_title":"居家餐廚3折起","ec_price":"1999",'
            f'"ec_item_url":"{YAHOO_ACTIVITY_URL}"}},'
            '{"ec_productno":"Y2","ec_title":"康寧鍋3L單品","ec_price":"1499",'
            '"ec_item_url":"https://tw.buy.yahoo.com/gdsale/gdsale.asp?gdid=11999999"}'
            ']}}}</script>'
        )
        parsed = parse_yahoo(yahoo_html)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["item_id"], "Y2")

        stage1 = _load_script_module("stage1_non_prod_test", "1_fetch_deals.py")
        fake_rows = [
            {"platform": "Yahoo", "item_id": "ACT1", "name": "康寧鍋活動頁", "price": 1999.0, "reviews": 100, "url": YAHOO_ACTIVITY_URL, "is_ad": False, "sales_text": ""},
            {"platform": "Yahoo", "item_id": "Y2", "name": "康寧鍋單品", "price": 1499.0, "reviews": 10, "url": "https://tw.buy.yahoo.com/gdsale/gdsale.asp?gdid=11999999", "is_ad": False, "sales_text": ""},
        ]
        with patch.object(stage1, "search_yahoo", return_value=fake_rows):
            items, _ = stage1.fetch_affiliate_platform_deals(["康寧鍋"], platforms=("yahoo",))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], "https://tw.buy.yahoo.com/gdsale/gdsale.asp?gdid=11999999")

    def test_corning_3l_deactivated_in_seed_and_legacy_db_healed(self) -> None:
        seed_items = json.loads(SEED_SKUS_PATH.read_text(encoding="utf-8"))
        # Zero occurrences of the broken Yahoo activity950 URL in seed_skus.json
        for sku in seed_items:
            self.assertNotIn("activity950", sku.get("coupang_url") or "")

        corning = next(s for s in seed_items if s["sku_id"] == "CORNING-3L")
        self.assertFalse(corning.get("active", True))
        self.assertEqual(corning.get("coupang_url"), "")

        with tempfile.TemporaryDirectory() as tmp:
            db = DealRadarDB(Path(tmp) / "legacy.db")
            # Simulate a pre-existing DB that still has CORNING-3L active with the bad Yahoo activity URL
            db.add_product({
                "sku_id": "CORNING-3L",
                "brand": "康寧 Corningware",
                "name": "經典康寧鍋 3L",
                "model_no": "CORNING-3L",
                "category": "cookware",
                "package_size_tier": "home_delivery",
                "coupang_url": YAHOO_ACTIVITY_URL,
                "track_priority": 3,
                "target_buy_price": 1299,
            })
            db.add_snapshot("CORNING-3L", source="yahoo_top", normal_price=2490, wow_price=1999)
            db.add_benchmark("CORNING-3L", benchmark_price=2190, competing_low_price=1999, competing_low_channel="Yahoo購物")

            # Re-seeding heals the legacy row (deactivates CORNING-3L and clears the activity URL)
            db.seed_from_json()
            all_prods = {p["sku_id"]: p for p in db.list_products(active_only=False)}
            self.assertEqual(all_prods["CORNING-3L"]["active"], 0)
            self.assertEqual(all_prods["CORNING-3L"]["coupang_url"], "")

            active_ids = {p["sku_id"] for p in db.list_products(active_only=True)}
            self.assertNotIn("CORNING-3L", active_ids)

            # Radar SKU deals must not contain CORNING-3L or any non-product URL
            deals = multi_sources.fetch_radar_sku_deals(db, max_items=60)
            self.assertGreater(len(deals), 0)
            for d in deals:
                self.assertNotIn("康寧", d["title"])
                self.assertFalse(is_non_product_ecommerce_url(d["url"]), msg=f"unexpected non-product url: {d}")


if __name__ == "__main__":
    unittest.main()
