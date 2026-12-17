import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from tw_deal_radar import ai_editor, digest_exporter, multi_sources
from tw_deal_radar.db import DealRadarDB


SAMPLE_PTT_LIST = """
<div class="r-ent">
  <div class="nrec"><span class="hl f1">爆</span></div>
  <div class="title"><a href="/bbs/Lifeismoney/M.1797471631.A.505.html">[情報] 7-11 限量15萬杯免費中熱拿</a></div>
  <div class="date">12/17</div>
</div>
"""

SAMPLE_PTT_ART = """
<div id="main-content">活動至 12/22，會員登入即可領取，外送不適用。https://example.com/711
<span class="f2">※ 發信站</span></div>
"""

SAMPLE_PCHOME = json.dumps({
    "data": [{
        "slot": "1",
        "status": "now",
        "endTime": "2026-12-17T23:59:59",
        "products": [{
            "id": "DGAFBG-A900KGZ1Q",
            "name": "DJI MIC MINI 2S 無線麥克風",
            "price": {"origin": 5390, "onsale": 3990},
            "url": "https://24h.pchome.com.tw/prod/DGAFBG-A900KGZ1Q",
        }],
    }]
})

SAMPLE_ETMALL = json.dumps({
    "SearchProductResult": {
        "products": [{
            "id": 7580804,
            "title": "小米 Xiaomi 智慧氣炸鍋 4.5L",
            "finalPrice": 1899,
            "marketingPrice": 2499,
            "pageLink": "/i/7580804",
            "advertisementId": None,
        }]
    }
})

SAMPLE_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <item>
    <title>85\xe5\xba\xa6C\xe5\xb9\xb3\xe5\xae\x89\xe5\xa4\x9c\xe5\x92\x96\xe5\x95\xa1\xe7\xac\xac\xe4\xba\x8c\xe6\x9d\xaf30\xe5\x85\x83 - ETtoday</title>
    <link>https://news.example.com/85c</link>
    <pubDate>Thu, 17 Dec 2026 06:52:00 GMT</pubDate>
  </item>
</channel></rss>
"""

MOCK_AI_OUTPUT = {
    "editor_note": "今日必搶 7-11 免費中熱拿與 DJI 麥克風 75 折！",
    "items": [
        {
            "merchant": "7-11",
            "source_platform": "PTT Lifeismoney",
            "category": "featured",
            "title": "限量 15 萬杯免費中熱拿",
            "price_highlight": "免費",
            "original_price": "",
            "badge_type": "points",
            "expiry": "至 12/22",
            "conditions": "會員登入領取，外送不適用。",
            "url": "https://example.com/711",
            "score": 96,
        },
        {
            "merchant": "PChome 24h",
            "source_platform": "PChome 限時瘋搶",
            "category": "flash_sale",
            "title": "DJI MIC MINI 2S 無線麥克風",
            "price_highlight": "$3,990",
            "original_price": "原價 $5,390",
            "badge_type": "price",
            "expiry": "至 12/17 23:59",
            "conditions": "限時瘋搶 75 折。",
            "url": "https://24h.pchome.com.tw/prod/DGAFBG-A900KGZ1Q",
            "score": 90,
        },
    ],
}


class TestMultiPlatformDigest(unittest.TestCase):
    def test_multi_source_parsers(self):
        def fake_text(url, cookies=None, timeout=15):
            if "index.html" in url:
                return SAMPLE_PTT_LIST
            if "M.1797" in url:
                return SAMPLE_PTT_ART
            if "fsapi/cms/onsale" in url:
                return SAMPLE_PCHOME
            if "etmall.com.tw" in url:
                return SAMPLE_ETMALL
            raise AssertionError(url)

        with mock.patch.object(multi_sources, "_http_get_text", fake_text), \
             mock.patch.object(multi_sources, "_http_get_bytes", lambda url, **kw: SAMPLE_RSS), \
             mock.patch.object(multi_sources.time, "sleep", lambda s: None):
            ptt = multi_sources.fetch_ptt_board("Lifeismoney", pages=1, fetch_body_top_n=1)
            self.assertEqual(len(ptt), 1)
            self.assertEqual(ptt[0]["popularity"], 100)
            self.assertEqual(ptt[0]["url"], "https://example.com/711")

            onsale = multi_sources.fetch_pchome_onsale(10)
            self.assertEqual(len(onsale), 1)
            self.assertEqual(onsale[0]["price_text"], "$3,990")

            etm = multi_sources.fetch_etmall_deals(["氣炸鍋"], max_items=5)
            self.assertEqual(len(etm), 1)
            self.assertEqual(etm[0]["url"], "https://www.etmall.com.tw/i/7580804")

            news = multi_sources.fetch_google_news_deals(["買一送一"], max_items=5)
            self.assertEqual(len(news), 1)
            self.assertEqual(news[0]["merchant"], "ETtoday")

    def test_desktop_claude_cli_provider(self):
        fake_proc = mock.Mock(returncode=0, stdout=json.dumps(MOCK_AI_OUTPUT, ensure_ascii=False), stderr="")
        raw = [{"source_platform": "PTT Lifeismoney", "title": "7-11 免費", "raw_text": "免費", "url": "https://example.com/711"}]
        with mock.patch.object(ai_editor, "find_desktop_cli", lambda name: "/usr/local/bin/claude" if name == "claude" else None), \
             mock.patch.object(ai_editor.subprocess, "run", return_value=fake_proc) as mock_run:
            res = ai_editor.edit_deals_with_ai(raw, provider="auto")
            self.assertEqual(res["engine"], "claude-cli")
            self.assertEqual(len(res["items"]), 2)
            cmd = mock_run.call_args[0][0]
            self.assertEqual(cmd[0], "/usr/local/bin/claude")
            self.assertIn("-p", cmd)

    def test_rules_fallback_and_digest_export(self):
        tmp = Path(tempfile.mkdtemp())
        db = DealRadarDB(tmp / "test.db")
        db.seed_from_json()
        fake_raw = [
            {
                "source_platform": "PTT Lifeismoney",
                "merchant": "7-11",
                "title": "[情報] 7-11 免費中熱拿",
                "raw_text": "活動至 12/22 免費領取",
                "price_text": "免費",
                "orig_price_text": "",
                "expiry": "至 12/22",
                "url": "https://example.com/711",
                "popularity": 100,
            },
            {
                "source_platform": "PChome 限時瘋搶",
                "merchant": "PChome 24h",
                "title": "DJI MIC MINI 2S",
                "raw_text": "特價 $3,990 原價 $5,390",
                "price_text": "$3,990",
                "orig_price_text": "原價 $5,390",
                "discount_pct": 26.0,
                "expiry": "限時至 12/17",
                "url": "https://24h.pchome.com.tw/prod/1",
                "popularity": 26,
            },
        ]
        with mock.patch.object(
            digest_exporter,
            "collect_multi_platform_deals",
            return_value=(fake_raw, {"PTT 省錢板": 1, "PChome 限時瘋搶": 1}),
        ):
            res = digest_exporter.build_and_export_digest(
                db=db,
                web_dir=tmp / "web",
                provider="rules",
                verify_prices=False,
                now=datetime(2026, 12, 17, 19, 0),
            )
        self.assertEqual(res["engine"], "rules")
        self.assertEqual(res["item_count"], 2)
        self.assertTrue((tmp / "web" / "digest.json").exists())
        self.assertTrue((tmp / "web" / "digest.html").exists())
        self.assertTrue((tmp / "web" / "digest_archive" / "2026-12-17.json").exists())
        html_txt = (tmp / "web" / "digest.html").read_text(encoding="utf-8")
        self.assertIn("12/17 刊", html_txt)
        self.assertIn("7-11 免費中熱拿", html_txt)

    def test_sync_competing_market_prices_filters_outliers(self):
        from tw_deal_radar import price_sync

        tmp = Path(tempfile.mkdtemp())
        db = DealRadarDB(tmp / "test_mkt.db")
        db.seed_from_json()

        first_sku = db.list_products(active_only=True)[0]
        b = first_sku["brand"].split()[0]
        m = first_sku.get("model_no") or first_sku["name"][:6]
        ref = db.get_latest_benchmark(first_sku["sku_id"])["benchmark_price"]

        def fake_pchome(query, timeout=12):
            return [
                {"channel": "PChome", "name": f"{b} 配件 {m}", "price": round(ref * 0.1)},  # 過低配件應被濾除
                {"channel": "PChome", "name": f"{b} {first_sku['name']} {m}", "price": round(ref * 0.8)},
            ]

        def fake_etmall(query, timeout=12):
            return [
                {"channel": "ETMall", "name": f"{b} {first_sku['name']} {m}", "price": round(ref * 0.88)},
            ]

        with mock.patch.object(price_sync, "_search_pchome_candidates", fake_pchome), \
             mock.patch.object(price_sync, "_search_etmall_candidates", fake_etmall):
            res = price_sync.sync_competing_market_prices(db, limit=1, delay_seconds=0)

        self.assertEqual(res["updated"], 1)
        self.assertEqual(res["matched_pchome"], 1)
        latest = db.get_latest_benchmark(first_sku["sku_id"])
        self.assertEqual(latest["competing_low_price"], float(round(ref * 0.8)))
        self.assertIn("PChome", latest["competing_low_channel"])

    def test_enrich_profit_metrics_and_summary(self):
        raw = [
            {
                "source_platform": "酷澎套利雷達（SKU庫）",
                "merchant": "酷澎 Coupang",
                "title": "測試不沾鍋套組",
                "price_text": "$599",
                "orig_price_text": "市價 $1,199",
                "buy_price": 599.0,
                "ref_price": 1199.0,
                "spread_amount": 600.0,
                "discount_pct": 50.0,
                "est_net_profit": 420.0,
                "est_net_margin_pct": 35.0,
                "best_channel": "7-11 賣貨便",
                "action_tag": "🟢 賣貨便可套利",
                "url": "https://www.tw.coupang.com/products/999",
                "popularity": 95,
            }
        ]
        ai_items = [
            {
                "merchant": "PChome 24h",
                "source_platform": "PChome 限時瘋搶",
                "category": "featured",
                "title": "行李箱特價",
                "price_highlight": "$3,000",
                "original_price": "原價 $12,000",
                "badge_type": "price",
                "expiry": "至 12/18",
                "conditions": "限時下殺",
                "url": "https://24h.pchome.com.tw/prod/X",
                "score": 90,
            }
        ]
        enriched = ai_editor.enrich_profit_metrics(ai_items, raw, min_arbitrage_cards=1)
        self.assertEqual(len(enriched), 2)  # 原有 1 筆 + 自動補進高淨利套利 SKU 1 筆
        self.assertEqual(enriched[0]["spread_amount"], 9000.0)
        self.assertEqual(enriched[0]["discount_zh"], "2.5 折")
        self.assertEqual(enriched[1]["est_net_profit"], 420.0)
        # 未核實商品不計入全站 top_spread_amount（只計入已精算套利 SKU 的 $600）
        summary = digest_exporter.compute_profit_summary(enriched)
        self.assertEqual(summary["arbitrage_count"], 1)
        self.assertEqual(summary["top_net_profit"], 420)
        self.assertEqual(summary["top_spread_amount"], 600)
        # 標記為跨網核實後，才納入 top_spread_amount
        enriched[0]["verification_status"] = "verified_cheaper"
        summary2 = digest_exporter.compute_profit_summary(enriched)
        self.assertEqual(summary2["top_spread_amount"], 9000)

    def test_price_verifier_drops_overpriced_and_recomputes_real_spread(self):
        from tw_deal_radar import price_verifier

        items = [
            {
                "merchant": "PChome 24h",
                "source_platform": "PChome 限時瘋搶",
                "category": "featured",
                "title": "石頭科技 Qrevo Curv 2 Flow 掃拖機器人",
                "price_highlight": "$16,912",
                "original_price": "原價$59,999",
                "buy_price": 16912.0,
                "ref_price": 59999.0,
                "spread_amount": 43087.0,
                "discount_pct": 71.8,
                "url": "https://24h.pchome.com.tw/prod/1",
            },
            {
                "merchant": "PChome 24h",
                "source_platform": "PChome 限時瘋搶",
                "category": "featured",
                "title": "海洋拉娜經典乳霜 100ml",
                "price_highlight": "$7,299",
                "original_price": "原價$20,600",
                "buy_price": 7299.0,
                "ref_price": 20600.0,
                "spread_amount": 13301.0,
                "discount_pct": 64.6,
                "url": "https://24h.pchome.com.tw/prod/2",
            },
            {
                "merchant": "ETMall 東森",
                "source_platform": "ETMall 限時下殺",
                "category": "flash_sale",
                "title": "獨家冷門特價商品XYZ999",
                "price_highlight": "$999",
                "original_price": "原價$3,999",
                "buy_price": 999.0,
                "ref_price": 3999.0,
                "spread_amount": 3000.0,
                "discount_pct": 75.0,
                "url": "https://www.etmall.com.tw/i/999",
            },
        ]

        def fake_feebee(query, min_price, max_price, timeout=8):
            if "Qrevo" in query:
                return [
                    {"store": "momo", "price": 15912.0, "title": "Roborock 石頭科技 Qrevo Curv 2 Flow 掃拖機器人"},
                    {"store": "蝦皮", "price": 16800.0, "title": "石頭科技 Qrevo Curv 2 Flow 掃拖機器人"},
                ]
            if "海洋拉娜" in query:
                return [
                    {"store": "蝦皮", "price": 11900.0, "title": "海洋拉娜 經典乳霜 100ml 公司貨"},
                    {"store": "momo", "price": 12500.0, "title": "海洋拉娜 經典乳霜 100ml"},
                ]
            return []

        with mock.patch.object(price_verifier, "fetch_feebee_prices", fake_feebee):
            kept, stats = price_verifier.verify_digest_deals(items, drop_fake_deals=True, max_workers=1)

        # 1) 石頭 $16,912 因 momo $15,912 更便宜 → 自動剔除
        self.assertEqual(stats["rejected_fake_or_overpriced"], 1)
        self.assertEqual(len(kept), 2)
        # 2) 海洋拉娜改以「蝦皮實測 $11,900」重算真實價差 $4,601，而非灌水原價 $20,600
        lamer = kept[0]
        self.assertEqual(lamer["verification_status"], "verified_cheaper")
        self.assertEqual(lamer["ref_price"], 11900.0)
        self.assertEqual(lamer["spread_amount"], 4601.0)
        self.assertEqual(len(lamer["market_comparisons"]), 2)
        # 3) 查無他站比價的冷門品 → 清空灌水原價與假現省金額
        unver = kept[1]
        self.assertEqual(unver["verification_status"], "unverified")
        self.assertIsNone(unver["spread_amount"])
        self.assertEqual(unver["original_price"], "")

    def test_url_grounding_and_promo_code_extraction(self):
        raw = [
            {
                "source_platform": "PTT fastfood",
                "title": "[情報] 肯德基紙包雞買一送一 代碼50550",
                "raw_text": "限今日 22:00 前輸入代碼 50550 享買一送一",
                "url": "https://www.ptt.cc/bbs/fastfood/M.1797000001.A.111.html",
                "article_url": "https://www.ptt.cc/bbs/fastfood/M.1797000001.A.111.html",
            },
            {
                "source_platform": "PTT Lifeismoney",
                "title": "[情報] GoShare 騎乘金25",
                "raw_text": "輸入優惠碼：一起金GO盃 即可領取 $25",
                "url": "https://www.ptt.cc/bbs/Lifeismoney/M.1797000002.A.222.html",
                "article_url": "https://www.ptt.cc/bbs/Lifeismoney/M.1797000002.A.222.html",
            },
        ]
        ai_hallucinated = [
            {
                "source_idx": 1,
                "merchant": "肯德基",
                "source_platform": "PTT fastfood",
                "category": "coupon",
                "title": "肯德基紙包雞買一送一（代碼50550）",
                "price_highlight": "買一送一",
                "original_price": "",
                "badge_type": "percent",
                "expiry": "今日截止",
                "conditions": "官網輸入代碼50550",
                "url": "https://www.kfc.com.tw/",  # AI 擅自改成首頁，必須被還原
                "score": 90,
            },
            {
                "source_idx": 2,
                "merchant": "GoShare",
                "source_platform": "PTT Lifeismoney",
                "category": "points",
                "title": "GoShare 騎乘金 $25",
                "price_highlight": "$25",
                "original_price": "",
                "badge_type": "points",
                "expiry": "效期未標示",
                "conditions": "輸入優惠碼：一起金GO盃",
                "url": "https://www.ppt.cc/bbs/Lifeismoney/M.1797000002.A.222.html",  # AI 錯拼 ppt.cc，必須被還原
                "score": 85,
            },
        ]
        enriched = ai_editor.enrich_profit_metrics(ai_hallucinated, raw, trimmed_items=raw, min_arbitrage_cards=0)
        self.assertEqual(enriched[0]["url"], "https://www.ptt.cc/bbs/fastfood/M.1797000001.A.111.html")
        self.assertEqual(enriched[0]["promo_code"], "50550")
        self.assertEqual(enriched[1]["url"], "https://www.ptt.cc/bbs/Lifeismoney/M.1797000002.A.222.html")
        self.assertEqual(enriched[1]["promo_code"], "一起金GO盃")

    def test_second_cup_not_miscomputed_and_tag_new_today(self):
        from tw_deal_radar import price_verifier

        cup = {
            "merchant": "7-ELEVEN",
            "source_platform": "媒體優惠",
            "category": "coupon",
            "title": "7-11 咖啡第2杯$10",
            "price_highlight": "第2杯$10",
            "original_price": "原價$55",
            "buy_price": 10.0,
            "ref_price": 55.0,
            "spread_amount": 45.0,
            "discount_pct": 81.8,
            "url": "https://news.example.com/711",
        }
        checked = price_verifier.verify_single_deal(cup)
        self.assertEqual(checked["verification_status"], "non_ecommerce")
        self.assertIsNone(checked["discount_pct"])
        self.assertEqual(checked["discount_zh"], "")

        summary = digest_exporter.compute_profit_summary([checked])
        self.assertEqual(summary["best_discount_zh"], "")

        # 測試跨日比對「🆕 今日新上榜」
        tmp = Path(tempfile.mkdtemp())
        (tmp / "2026-12-16.json").write_text(
            json.dumps({"items": [{"title": "舊優惠商品A", "url": "https://example.com/old"}]}),
            encoding="utf-8",
        )
        tagged = digest_exporter.tag_new_today(
            [
                {"title": "舊優惠商品A", "url": "https://example.com/old"},
                {"title": "全新優惠商品B", "url": "https://example.com/new"},
            ],
            arch_dir=tmp,
            today_date="2026-12-17",
        )
        self.assertFalse(tagged[0]["is_new_today"])
        self.assertTrue(tagged[1]["is_new_today"])


if __name__ == "__main__":
    unittest.main()
