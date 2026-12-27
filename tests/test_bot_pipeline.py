"""單元測試：0-Token 五階段導購管線、跨平台爬蟲解析、分潤轉鏈、台灣合規檢查與週報 CSV 統計。"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts" / "pipeline"

from tw_deal_radar.affiliate import (
    detect_affiliate_key,
    estimate_commission,
    shorten_product_url,
    to_affiliate_url,
)
from tw_deal_radar.compliance_linter import lint_path, lint_text
from tw_deal_radar.notifier_threads import (
    THREADS_MAX_CHARS,
    publish_threads_post_with_reply,
    resolve_threads_credentials,
    split_reply_chunks,
    split_threads_draft,
)
from tw_deal_radar.platform_scrapers import (
    parse_etmall,
    parse_momo,
    parse_pchome,
    parse_shopee,
    parse_yahoo,
)
from tw_deal_radar.report_parser import aggregate_weekly_reports


class TestAffiliateModule(unittest.TestCase):
    def test_detect_and_rewrite_affiliate_url(self) -> None:
        cfg = {
            "templates": {
                "pchome": "https://affiliates.one/r?u={url_encoded}",
                "default": "https://track.example/go?to={url_encoded}",
            }
        }
        url = "https://24h.pchome.com.tw/prod/DEAG12-A900ABC"
        self.assertEqual(detect_affiliate_key(url), "pchome")
        rewritten, applied = to_affiliate_url(url, cfg)
        self.assertTrue(applied)
        self.assertIn("https%3A%2F%2F24h.pchome.com.tw", rewritten)

        # Already-tracked Shopee short link stays untouched but marked applied
        shopee_short = "https://s.shopee.tw/abcd1234"
        rewritten2, applied2 = to_affiliate_url(shopee_short, cfg)
        self.assertTrue(applied2)
        self.assertEqual(rewritten2, shopee_short)

    def test_jd_and_custom_domain_templates_and_no_double_wrap(self) -> None:
        cfg = {
            "templates": {
                "jd": "https://product.mchannles.com/redirect_wa.php?k=TESTK&tourl={url_encoded}",
            },
            "domain_templates": {
                "iherb.com": "https://product.mchannles.com/redirect_wa.php?k=TESTK&tourl={url_encoded}",
            },
        }
        jd_url = "https://item.jd.com/100012043978.html"
        self.assertEqual(detect_affiliate_key(jd_url), "jd")
        rewritten, applied = to_affiliate_url(jd_url, cfg)
        self.assertTrue(applied)
        self.assertIn("product.mchannles.com/redirect_wa.php?k=TESTK&tourl=", rewritten)

        # Already wrapped iChannels URL must not be double-wrapped
        rewritten_again, applied_again = to_affiliate_url(rewritten, cfg)
        self.assertTrue(applied_again)
        self.assertEqual(rewritten_again, rewritten)

        # Custom domain template works without code changes
        iherb_url = "https://tw.iherb.com/pr/example/12345"
        ih_out, ih_applied = to_affiliate_url(iherb_url, cfg)
        self.assertTrue(ih_applied)
        self.assertIn("tw.iherb.com", ih_out)

    def test_shorten_yahoo_slug_before_affiliate_wrap(self) -> None:
        long_yahoo = (
            "https://tw.buy.yahoo.com/gdsale/"
            "Tefal%E6%B3%95%E5%9C%8B%E7%89%B9%E7%A6%8F-%E9%88%A6%E5%8D%87%E7%B4%9A"
            "%E4%B8%8D%E6%B2%BE%E9%8D%8B%E9%9B%99%E9%8D%8B%E7%B5%84-11627634.html"
        )
        shortened = shorten_product_url(long_yahoo)
        self.assertEqual(shortened, "https://tw.buy.yahoo.com/gdsale/gdsale.asp?gdid=11627634")
        # Idempotent on canonical URL and preserves non-slug URLs
        self.assertEqual(shorten_product_url(shortened), shortened)
        self.assertEqual(
            shorten_product_url("https://tw.buy.yahoo.com/gdsale/1.html"),
            "https://tw.buy.yahoo.com/gdsale/1.html",
        )

        cfg = {
            "templates": {
                "yahoo": "https://product.mchannles.com/redirect_wa.php?k=TESTK&tourl={url_encoded}",
            }
        }
        rewritten, applied = to_affiliate_url(long_yahoo, cfg)
        self.assertTrue(applied)
        self.assertIn("gdsale.asp%3Fgdid%3D11627634", rewritten)
        self.assertLessEqual(len(rewritten), 135)

    def test_estimate_commission_handles_percent_and_decimal(self) -> None:
        r1 = estimate_commission(1000, "Shopee", explicit_rate=8.0)
        self.assertEqual(r1["commission_rate"], 0.08)
        self.assertEqual(r1["est_commission_ntd"], 80.0)

        r2 = estimate_commission(2000, "酷澎")
        self.assertEqual(r2["platform_key"], "coupang")
        self.assertEqual(r2["est_commission_ntd"], 80.0)


class TestPlatformScrapers(unittest.TestCase):
    def test_parsers_extract_uniform_schema(self) -> None:
        pchome = parse_pchome({"Prods": [{"Id": "P1", "Name": "特福不沾鍋", "Price": 699, "OriginPrice": 1290}]})
        self.assertEqual(len(pchome), 1)
        self.assertEqual(pchome[0]["platform"], "PChome")
        self.assertEqual(pchome[0]["price"], 699.0)

        momo_html = (
            '<script>self.__next_f.push([1,"{\\"goodsInfoList\\":[{\\"goodsCode\\":\\"M1\\",'
            '\\"goodsName\\":\\"氣炸鍋\\",\\"SALE_PRICE\\":\\"2,990\\",\\"goodsPriceOri\\":\\"4,990\\",'
            '\\"isAdGoods\\":false}]}"])</script>'
        )
        momo = parse_momo(momo_html)
        self.assertEqual(len(momo), 1)
        self.assertEqual(momo[0]["price"], 2990.0)

        yahoo_html = (
            '<script id="isoredux-data">{"search":{"ecsearch":{"hits":['
            '{"ec_productno":"Y1","ec_title":"洗衣球","ec_price":"399","ec_item_url":"https://tw.buy.yahoo.com/gdsale/1.html"}'
            ']}}}</script>'
        )
        yahoo = parse_yahoo(yahoo_html)
        self.assertEqual(len(yahoo), 1)
        self.assertEqual(yahoo[0]["price"], 399.0)

        etmall = parse_etmall({"SearchProductResult": {"products": [{"id": 99, "title": "除濕機", "finalPrice": 8990}]}})
        self.assertEqual(len(etmall), 1)
        self.assertEqual(etmall[0]["platform"], "ETMall")

        shopee = parse_shopee({
            "data": {
                "productOfferV2": {
                    "nodes": [
                        {
                            "itemId": "S1",
                            "productName": "特福平底鍋",
                            "priceMin": "750",
                            "commissionRate": "0.06",
                            "sales": 320,
                            "offerLink": "https://s.shopee.tw/test",
                        }
                    ]
                }
            }
        })
        self.assertEqual(len(shopee), 1)
        self.assertEqual(shopee[0]["commission_rate"], 0.06)


class TestComplianceLinter(unittest.TestCase):
    def test_blocks_medical_mainland_fake_msrp_and_missing_disclosure(self) -> None:
        bad_text = "親們快搶！這台神器保證全網最低，包郵現省 $3,000，還能降血壓根治失眠！"
        res = lint_text(bad_text)
        self.assertFalse(res["passed"])
        rules = {v["rule"] for v in res["violations"]}
        self.assertIn("medical_claim", rules)
        self.assertIn("mainland_jargon", rules)
        self.assertIn("prohibited_diversion", rules)
        self.assertIn("unverified_msrp", rules)
        self.assertIn("missing_disclosure", rules)

    def test_passes_clean_taiwan_copy_with_evidence_and_disclosure(self) -> None:
        good_text = (
            "特福 28cm 不沾平底鍋這波真的划算，酷澎今天 $699，"
            "跨網實測比價他站最低(momo) $899，實實在在現省 $200。\n"
            "※ 部分連結含聯盟分潤，實際售價以結帳頁為準。"
        )
        res = lint_text(good_text)
        self.assertTrue(res["passed"], msg=f"unexpected violations: {res['violations']}")
        self.assertEqual(res["error_count"], 0)


class TestReportParser(unittest.TestCase):
    def test_weekly_csv_cross_shop_attribution_ratio(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "shopee_weekly.csv"
            p.write_text(
                "訂單編號,商品名稱,分類,成交金額,預估佣金,點擊數,歸因類型,訂單狀態\n"
                "ORD1,特福平底鍋,居家廚具,1000,50,100,同店,已完成\n"
                "ORD2,全聯衛生紙箱購,日用耗材,2000,80,50,跨店整車,已完成\n"
                "ORD3,取消的訂單,居家廚具,5000,250,10,跨店,已取消\n",
                encoding="utf-8-sig",
            )
            stats = aggregate_weekly_reports([p], period_label="2026-W52")
            s = stats["summary"]
            self.assertEqual(s["total_orders"], 2)
            self.assertEqual(s["total_gmv"], 3000.0)
            self.assertEqual(s["total_commission"], 130.0)
            self.assertEqual(s["same_shop_orders"], 1)
            self.assertEqual(s["cross_shop_orders"], 1)
            self.assertEqual(s["cross_shop_order_ratio"], 0.5)
            self.assertEqual(round(s["cross_shop_commission_ratio"], 4), round(80.0 / 130.0, 4))


class TestZeroTokenPipelineEndToEnd(unittest.TestCase):
    def test_stage1_to_stage5_pipeline_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "test.db"
            raw_dir = tmp_path / "raw"
            scored_dir = tmp_path / "scored"
            drafts_dir = tmp_path / "drafts"
            drafts_dir.mkdir()

            # Stage 1: offline fetch from seeded SQLite DB
            r1 = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "1_fetch_deals.py"),
                    "--date",
                    "2026-12-26",
                    "--db",
                    str(db_path),
                    "--offline",
                    "--out-dir",
                    str(raw_dir),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            out1 = json.loads(r1.stdout)
            self.assertTrue(out1["ok"])
            self.assertGreater(out1["raw_count"], 0)

            # Stage 2: first precheck -> exit 0 (changed=True)
            r2a = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "2_calc_metrics.py"),
                    "--date",
                    "2026-12-26",
                    "--input",
                    str(raw_dir / "2026-12-26.json"),
                    "--out-dir",
                    str(scored_dir),
                    "--skip-verify",
                    "--precheck",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r2a.returncode, 0, msg=r2a.stdout + r2a.stderr)
            self.assertTrue(json.loads(r2a.stdout)["changed"])

            # Stage 2: second identical precheck -> exit 10 (0-Token skip!)
            r2b = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "2_calc_metrics.py"),
                    "--date",
                    "2026-12-26",
                    "--input",
                    str(raw_dir / "2026-12-26.json"),
                    "--out-dir",
                    str(scored_dir),
                    "--skip-verify",
                    "--precheck",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r2b.returncode, 10, msg=r2b.stdout + r2b.stderr)
            self.assertFalse(json.loads(r2b.stdout)["changed"])

            # Stage 3: compliance lint blocks bad draft (exit 2) and passes clean draft (exit 0)
            bad_draft = drafts_dir / "threads.md"
            bad_draft.write_text("包郵現省 $500！", encoding="utf-8")
            r3_bad = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "3_lint_compliance.py"), str(drafts_dir)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r3_bad.returncode, 2)

            bad_draft.write_text(
                "這波酷澎 $699，他站最低(momo) $899，實省 $200。\n※ 含聯盟分潤連結。",
                encoding="utf-8",
            )
            r3_ok = subprocess.run(
                [sys.executable, str(SCRIPTS_DIR / "3_lint_compliance.py"), str(drafts_dir)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r3_ok.returncode, 0, msg=r3_ok.stdout)

            # Stage 4: publish dry-run passes when drafts are compliant
            r4 = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "4_publish.py"),
                    "--date",
                    "2026-12-26",
                    "--drafts-dir",
                    str(drafts_dir),
                    "--db",
                    str(db_path),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r4.returncode, 0, msg=r4.stdout + r4.stderr)
            self.assertTrue(json.loads(r4.stdout)["dry_run"])

            # Stage 5: weekly CSV parser
            csv_file = tmp_path / "coupang_week.csv"
            csv_file.write_text(
                "order_id,product_name,category,gmv,commission,clicks,attribution\n"
                "C1,廚房紙巾,日用品,800,32,40,cross_shop\n",
                encoding="utf-8",
            )
            weekly_out = tmp_path / "weekly.json"
            r5 = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "5_parse_reports.py"),
                    str(csv_file),
                    "--out",
                    str(weekly_out),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            out5 = json.loads(r5.stdout)
            self.assertEqual(out5["summary"]["cross_shop_order_ratio"], 1.0)
            self.assertTrue(weekly_out.exists())

    def test_affiliate_platform_fetch_gracefully_skips_403_and_dedupes(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("stage1_fetch", SCRIPTS_DIR / "1_fetch_deals.py")
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)

        def fake_momo(kw, pages=1, delay=0):
            raise RuntimeError("HTTP Error 403: Forbidden")

        def fake_yahoo(kw, pages=1, delay=0):
            return [
                {"platform": "Yahoo", "item_id": "Y1", "name": "特福28cm不沾鍋", "price": 799.0, "reviews": 45, "url": "https://tw.buy.yahoo.com/gdsale/1.html", "is_ad": False, "sales_text": "官方旗艦"},
                {"platform": "Yahoo", "item_id": "Y1", "name": "特福28cm不沾鍋", "price": 799.0, "reviews": 45, "url": "https://tw.buy.yahoo.com/gdsale/1.html", "is_ad": False, "sales_text": "重複"},
                {"platform": "Yahoo", "item_id": "Y_AD", "name": "廣告品", "price": 999.0, "reviews": 100, "url": "https://tw.buy.yahoo.com/gdsale/2.html", "is_ad": True, "sales_text": ""},
            ]

        with patch.object(mod, "search_momo", side_effect=fake_momo), patch.object(
            mod, "search_yahoo", side_effect=fake_yahoo
        ), patch.object(mod, "search_shopee", return_value=[]):
            items, counts = mod.fetch_affiliate_platform_deals(["特福"], platforms=("yahoo", "momo", "shopee"))
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["merchant"], "Yahoo 購物")
            self.assertEqual(counts.get("分潤平台(yahoo)"), 1)
            self.assertNotIn("分潤平台(momo)", counts)


class TestThreadsNotifier(unittest.TestCase):
    def test_split_threads_draft_with_reply_marker(self) -> None:
        raw = (
            "這支特福鍋今天實測真的便宜，他站最低(momo) $1,099。\n"
            "---REPLY---\n"
            "連結在這：https://product.mchannles.com/redirect_wa.php?k=TEST&tourl=abc\n"
            "※ 含聯盟分潤連結"
        )
        main, reply = split_threads_draft(raw)
        self.assertNotIn("https://", main)
        self.assertIn("product.mchannles.com", reply)

    def test_resolve_credentials_prefers_local_then_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            local_env = t / ".env"
            fb_env = t / "ai-video.env.local"
            local_env.write_text(f"THREADS_ENV_FALLBACK_PATH={fb_env}\n", encoding="utf-8")
            fb_env.write_text("THREADS_USER_ID=999\nTHREADS_ACCESS_TOKEN=dummy_tok\n", encoding="utf-8")
            with patch.dict("os.environ", {}, clear=True):
                creds = resolve_threads_credentials(env_file=local_env)
                self.assertEqual(creds["user_id"], "999")
                self.assertEqual(creds["access_token"], "dummy_tok")
                self.assertTrue(creds["source"].startswith("fallback:"))

    def test_publish_threads_two_step_main_and_reply(self) -> None:
        calls: list[tuple[str, dict]] = []

        def fake_post(url: str, params: dict, timeout: int = 45) -> dict:
            calls.append((url, params))
            if url.endswith("/threads") and "reply_to_id" not in params:
                return {"id": "c_main_1"}
            if url.endswith("/threads_publish") and params.get("creation_id") == "c_main_1":
                return {"id": "post_100"}
            if url.endswith("/threads") and params.get("reply_to_id") == "post_100":
                return {"id": "c_rep_1"}
            if url.endswith("/threads_publish") and params.get("creation_id") == "c_rep_1":
                return {"id": "reply_200"}
            raise AssertionError((url, params))

        with patch("tw_deal_radar.notifier_threads.resolve_threads_credentials", return_value={
            "access_token": "tok_test",
            "user_id": "uid_123",
            "source": "test",
        }), patch("tw_deal_radar.notifier_threads._post_form", side_effect=fake_post):
            res = publish_threads_post_with_reply(
                main_text="今天實測這支鍋最划算",
                reply_text="連結放這裡（含聯盟分潤）",
                dry_run=False,
                reply_delay_sec=0,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["threads_post_id"], "post_100")
            self.assertEqual(res["threads_reply_id"], "reply_200")
            self.assertEqual(len(calls), 4)

    def test_split_reply_chunks_preserves_all_five_urls_without_truncation(self) -> None:
        urls = [
            "https://product.mchannles.com/redirect_wa.php?k=TESTK&tourl=https%3A%2F%2Fwww.momoshop.com.tw%2Fproduct%2F14503246",
            "https://product.mchannles.com/redirect_wa.php?k=TESTK&tourl=https%3A%2F%2Ftw.buy.yahoo.com%2Fgdsale%2FPanasonic-%E5%9C%8B%E9%9A%9B%E7%89%8C-6L-%E9%99%A4%E6%BF%95%E6%A9%9FF-Y12PM-11819200.html",
            "https://product.mchannles.com/redirect_wa.php?k=TESTK&tourl=https%3A%2F%2Fwww.momoshop.com.tw%2Fproduct%2F12043133",
            "https://product.mchannles.com/redirect_wa.php?k=TESTK&tourl=https%3A%2F%2Ftw.buy.yahoo.com%2Fgdsale%2FTefal%E6%B3%95%E5%9C%8B%E7%89%B9%E7%A6%8F-%E9%88%A6%E5%8D%87%E7%B4%9A%E4%B8%8D%E6%B2%BE%E9%8D%8B%E9%9B%99%E9%8D%8B%E7%B5%84-30%E6%B7%B1%E5%B9%B3%E5%BA%95%E9%8D%8B-24%E5%B9%B3%E5%BA%95%E9%8D%8B-11627634.html",
            "https://product.mchannles.com/redirect_wa.php?k=TESTK&tourl=https%3A%2F%2Ftw.buy.yahoo.com%2Fgdsale%2FTefal%E6%B3%95%E5%9C%8B%E7%89%B9%E7%A6%8F-%E9%A5%97%E6%A8%82%E7%B3%BB%E5%88%97%E4%B8%8D%E6%B2%BE%E9%8D%8B%E5%85%B74%E4%BB%B6%E7%B5%84-28cm%E7%82%92%E9%8D%8B-16cm%E6%B9%AF%E9%8D%8B-16cm%E9%8D%8B%E8%93%8B-%E9%8D%8B%E9%8F%9F-10238240.html",
        ]
        disclosure = "※ 以上為聯盟/分潤導購連結，實際價格以結帳頁為準。"
        reply_text = "\n".join(
            [
                "連結整理在這裡，點進去直接比：",
                f"商品1 {urls[0]}",
                f"商品2 {urls[1]}",
                f"商品3 {urls[2]}",
                f"商品4 {urls[3]}",
                f"商品5 {urls[4]}",
                "",
                disclosure,
            ]
        )
        self.assertGreater(len(reply_text), THREADS_MAX_CHARS)

        chunks = split_reply_chunks(reply_text)
        self.assertGreaterEqual(len(chunks), 3)
        for idx, ch in enumerate(chunks, start=1):
            self.assertLessEqual(len(ch), THREADS_MAX_CHARS)
            self.assertTrue(ch.startswith(f"({idx}/{len(chunks)})\n"))

        joined = "\n".join(chunks)
        for u in urls:
            self.assertIn(u, joined)
        self.assertIn(disclosure, joined)

    def test_rejects_oversized_main_and_unbreakable_url(self) -> None:
        over_main = "甲" * (THREADS_MAX_CHARS + 10)
        res = publish_threads_post_with_reply(main_text=over_main, reply_text="短回覆", dry_run=True)
        self.assertFalse(res["ok"])
        self.assertIn("超過", res["error"])

        huge_url = "https://example.com/" + ("a" * 520)
        with self.assertRaises(ValueError):
            split_reply_chunks(huge_url)

    def test_publish_threads_chains_multiple_reply_chunks(self) -> None:
        reply_parents: list[str] = []
        seq = {"n": 0}

        def fake_post(url: str, params: dict, timeout: int = 45) -> dict:
            if url.endswith("/threads"):
                if "reply_to_id" in params:
                    reply_parents.append(params["reply_to_id"])
                seq["n"] += 1
                return {"id": f"cid_{seq['n']}"}
            if url.endswith("/threads_publish"):
                cid = params["creation_id"]
                return {"id": f"pub_{cid}"}
            raise AssertionError((url, params))

        long_reply = "\n".join(
            f"商品{i} https://product.mchannles.com/redirect_wa.php?k=TESTK&tourl=https%3A%2F%2Fexample.com%2Fitem%2F{i:03d}"
            for i in range(1, 8)
        )
        self.assertGreater(len(long_reply), THREADS_MAX_CHARS)

        with patch("tw_deal_radar.notifier_threads.resolve_threads_credentials", return_value={
            "access_token": "tok_test",
            "user_id": "uid_123",
            "source": "test",
        }), patch("tw_deal_radar.notifier_threads._post_form", side_effect=fake_post):
            res = publish_threads_post_with_reply(
                main_text="今天實測 7 款精選，連結放留言",
                reply_text=long_reply,
                dry_run=False,
                reply_delay_sec=0,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["reply_warning"], "")
            self.assertEqual(res["reply_chunk_count"], len(res["threads_reply_ids"]))
            self.assertGreaterEqual(res["reply_chunk_count"], 2)
            # First reply attaches to main post, second chains onto first reply
            self.assertEqual(reply_parents[0], res["threads_post_id"])
            self.assertEqual(reply_parents[1], res["threads_reply_ids"][0])

    def test_publish_hard_locks_require_draft_sha_and_affiliate_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            drafts_dir = t / "drafts"
            drafts_dir.mkdir()
            (drafts_dir / "threads.md").write_text(
                "這支鍋今天實測最划算，他站最低(momo) $1,099。\n"
                "---REPLY---\n"
                "連結：https://24h.pchome.com.tw/prod/TEST123\n"
                "※ 含聯盟分潤連結。\n",
                encoding="utf-8",
            )
            # 1) Dry-run succeeds and emits draft_sha + affiliate_audit (0 affiliate links)
            r_dry = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "4_publish.py"),
                    "--date",
                    "2026-12-27",
                    "--drafts-dir",
                    str(drafts_dir),
                    "--skip-web",
                    "--push-threads",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_dry.returncode, 0, msg=r_dry.stdout + r_dry.stderr)
            dry_json = json.loads(r_dry.stdout)
            sha = dry_json["draft_sha"]
            self.assertEqual(len(sha), 6)
            self.assertEqual(dry_json["affiliate_audit"]["affiliate_urls_count"], 0)

            # 2) --approve without --confirm-draft-sha MUST be blocked (exit 3)
            r_nosha = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "4_publish.py"),
                    "--date",
                    "2026-12-27",
                    "--drafts-dir",
                    str(drafts_dir),
                    "--skip-web",
                    "--approve",
                    "--push-threads",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_nosha.returncode, 3, msg=r_nosha.stdout)
            self.assertEqual(json.loads(r_nosha.stdout)["blocked_by"], "missing_or_mismatched_draft_sha")

            # 3) --approve with valid sha but 0 affiliate links MUST be blocked (exit 4)
            r_noaff = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "4_publish.py"),
                    "--date",
                    "2026-12-27",
                    "--drafts-dir",
                    str(drafts_dir),
                    "--skip-web",
                    "--approve",
                    "--confirm-draft-sha",
                    sha,
                    "--push-threads",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_noaff.returncode, 4, msg=r_noaff.stdout)
            self.assertEqual(json.loads(r_noaff.stdout)["blocked_by"], "zero_affiliate_links")


if __name__ == "__main__":
    unittest.main()
