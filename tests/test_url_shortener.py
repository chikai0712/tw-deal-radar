"""Unit tests for pluggable affiliate URL shortener, cache audit map, pipeline integration, and publish gates."""
from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts" / "pipeline"

from tw_deal_radar.affiliate import is_affiliate_url
from tw_deal_radar.compliance_linter import lint_text
from tw_deal_radar.notifier_threads import THREADS_MAX_CHARS
from tw_deal_radar.url_shortener import (
    AffiliateUrlShortener,
    CloudflareWorkerProvider,
    DubProvider,
    IsGdProvider,
    NonAffiliateUrlError,
    ShortIoProvider,
    ShortLinkStore,
    ShortenerConfig,
    ShortenerError,
    TinyUrlProvider,
    load_shortener_config,
    validate_short_url,
)


def _load_script_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeHTTPResponse:
    def __init__(self, body: str) -> None:
        self._buf = io.BytesIO(body.encode("utf-8"))

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, *args: Any) -> None:
        return None


class _MockShortenerProvider:
    def __init__(self, name: str = "cloudflare_worker", prefix: str = "https://tw-deal-radar.pages.dev/r/") -> None:
        self.name = name
        self.prefix = prefix
        self.calls: list[str] = []

    def shorten(self, url: str) -> str:
        self.calls.append(url)
        idx = len(self.calls)
        return f"{self.prefix}aB3x{idx:02d}"


def _sample_six_long_affiliate_urls() -> list[tuple[str, str]]:
    """Build 6 realistic long momo/Yahoo/Taobao affiliate redirect URLs with encoded Traditional Chinese."""
    raw_targets = [
        (
            "國際牌 11L 一級能效除濕機",
            "https://www.momoshop.com.tw/goods/GoodsDetail.jsp?i_code=12345678&str_category_code=2900400051&sourcePageType=4&keyword=國際牌除濕機清淨一級能效",
        ),
        (
            "特福 28cm 不沾平底鍋含蓋",
            "https://www.momoshop.com.tw/goods/GoodsDetail.jsp?i_code=98765432&str_category_code=1700800123&sourcePageType=4&keyword=法國特福不沾鍋具電磁爐適用",
        ),
        (
            "飛利浦健康氣炸鍋 4.1L",
            "https://tw.buy.yahoo.com/gdsale/飛利浦-Philips-健康氣炸鍋-4-1L-星視界不沾塗層-10456789.html?co_servername=abc123&c2=def456",
        ),
        (
            "Dyson 輕量吹風機平輸組",
            "https://tw.buy.yahoo.com/gdsale/國際大牌-高速負離子吹風機-恆溫護髮輕量設計-10987654.html?co_servername=xyz789&c2=uvw321",
        ),
        (
            "無線手持靜音吸塵器（淘寶）",
            "https://item.taobao.com/item.htm?id=789012345678&spm=a21n57.1.hoverItem.2&ns=1&abbucket=15&q=無線手持吸塵器超強吸力靜音家用",
        ),
        (
            "磁吸折疊桌燈充電款（淘寶）",
            "https://item.taobao.com/item.htm?id=654321987654&spm=a21n57.1.hoverItem.9&ns=1&abbucket=15&q=護眼磁吸折疊檯燈無段調光宿舍學習",
        ),
    ]
    out: list[tuple[str, str]] = []
    for label, target in raw_targets:
        encoded = urllib.parse.quote(target, safe="")
        aff_url = f"https://product.mchannles.com/redirect_wa.php?k=DUMMYKEY123&tourl={encoded}"
        out.append((label, aff_url))
    return out


class TestAffiliateUrlGuardAndValidation(unittest.TestCase):
    def test_is_affiliate_url_identifies_tracked_and_rejects_raw(self) -> None:
        self.assertTrue(is_affiliate_url("https://product.mchannles.com/redirect_wa.php?k=X&tourl=abc"))
        self.assertTrue(is_affiliate_url("https://vbtrax.com/track/clicks/123/abc?t=xyz"))
        self.assertTrue(is_affiliate_url("https://s.shopee.tw/abcd1234"))
        self.assertTrue(is_affiliate_url("https://shoppingfun.co/31AbC"))
        self.assertTrue(is_affiliate_url("https://link.coupang.com/a/abc123"))

        self.assertFalse(is_affiliate_url("https://24h.pchome.com.tw/prod/DEAG12-A900ABC"))
        self.assertFalse(is_affiliate_url("https://www.momoshop.com.tw/goods/GoodsDetail.jsp?i_code=123"))
        self.assertFalse(is_affiliate_url("https://tinyurl.com/23yrtuq7"))
        self.assertFalse(is_affiliate_url("javascript:alert(1)"))
        self.assertFalse(is_affiliate_url(""))

    def test_validate_short_url_rejects_invalid_and_non_shorter_outputs(self) -> None:
        orig = "https://product.mchannles.com/redirect_wa.php?k=TEST&tourl=" + "a" * 120
        self.assertEqual(
            validate_short_url("https://tw-deal-radar.pages.dev/r/aB3x9K", orig),
            "https://tw-deal-radar.pages.dev/r/aB3x9K",
        )
        with self.assertRaises(ShortenerError):
            validate_short_url("", orig)
        with self.assertRaises(ShortenerError):
            validate_short_url("<html>Error 502</html>", orig)
        with self.assertRaises(ShortenerError):
            validate_short_url("ftp://tw-deal-radar.pages.dev/r/abc", orig)
        with self.assertRaises(ShortenerError):
            # Longer than or equal to original URL
            validate_short_url("https://short.example/" + "x" * 200, orig)

    def test_affiliate_only_gate_refuses_zero_affiliate_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ShortLinkStore(Path(tmp) / "short_links.json")
            mock_prov = _MockShortenerProvider()
            shortener = AffiliateUrlShortener(
                ShortenerConfig(provider="cloudflare_worker", cache_path=store.path),
                provider=mock_prov,
                store=store,
                sleep_fn=lambda _: None,
            )
            raw_non_aff = "https://24h.pchome.com.tw/prod/DEAG12-A900ABC?very_long_param=" + "1" * 80

            with self.assertRaises(NonAffiliateUrlError):
                shortener.shorten_affiliate_url(raw_non_aff, raise_on_non_affiliate=True)

            res = shortener.shorten_affiliate_url(raw_non_aff, fail_safe=True)
            self.assertFalse(res.ok)
            self.assertEqual(res.skipped_reason, "not_affiliate_url")
            self.assertEqual(res.short_url, "")
            self.assertEqual(res.final_url, raw_non_aff)
            self.assertEqual(len(mock_prov.calls), 0)

            with self.assertRaises(NonAffiliateUrlError):
                store.record(
                    provider="cloudflare_worker",
                    original_url=raw_non_aff,
                    short_url="https://tw-deal-radar.pages.dev/r/bad001",
                )

    def test_already_short_affiliate_url_is_not_double_shortened(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = ShortLinkStore(Path(tmp) / "short_links.json")
            mock_prov = _MockShortenerProvider()
            shortener = AffiliateUrlShortener(
                ShortenerConfig(provider="cloudflare_worker", cache_path=store.path, min_length=45),
                provider=mock_prov,
                store=store,
                sleep_fn=lambda _: None,
            )
            shopee_short = "https://s.shopee.tw/abcd1234"
            res = shortener.shorten_affiliate_url(shopee_short)
            self.assertTrue(res.ok)
            self.assertEqual(res.skipped_reason, "already_short_enough")
            self.assertEqual(res.final_url, shopee_short)
            self.assertEqual(len(mock_prov.calls), 0)


class TestProvidersCacheAndFailSafe(unittest.TestCase):
    def test_all_http_providers_with_mocked_urlopen(self) -> None:
        long_url = _sample_six_long_affiliate_urls()[0][1]
        captured: list[tuple[str, dict[str, str], bytes | None]] = []

        def fake_urlopen(req, timeout=12.0):
            captured.append((req.full_url, dict(req.header_items()), req.data))
            if "pages.dev/api/shorten" in req.full_url:
                return _FakeHTTPResponse(json.dumps({"ok": True, "short_url": "https://tw-deal-radar.pages.dev/r/cf1234"}))
            if "api.short.io/links" in req.full_url:
                return _FakeHTTPResponse(json.dumps({"shortURL": "https://go.deal.tw/sio123"}))
            if "api.dub.co/links" in req.full_url:
                return _FakeHTTPResponse(json.dumps({"shortLink": "https://go.deal.tw/dub123"}))
            if "tinyurl.com/api-create.php" in req.full_url:
                return _FakeHTTPResponse("https://tinyurl.com/23yrtuq7")
            if "is.gd/create.php" in req.full_url:
                return _FakeHTTPResponse("https://is.gd/cWwYZ5")
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            cf = CloudflareWorkerProvider("https://tw-deal-radar.pages.dev/api/shorten", "secret-cf")
            self.assertEqual(cf.shorten(long_url), "https://tw-deal-radar.pages.dev/r/cf1234")
            self.assertEqual(captured[-1][1].get("Authorization"), "Bearer secret-cf")

            sio = ShortIoProvider("secret-sio", "go.deal.tw")
            self.assertEqual(sio.shorten(long_url), "https://go.deal.tw/sio123")
            self.assertEqual(captured[-1][1].get("Authorization"), "secret-sio")

            dub = DubProvider("secret-dub", "go.deal.tw")
            self.assertEqual(dub.shorten(long_url), "https://go.deal.tw/dub123")
            self.assertEqual(captured[-1][1].get("Authorization"), "Bearer secret-dub")

            tu = TinyUrlProvider()
            self.assertEqual(tu.shorten(long_url), "https://tinyurl.com/23yrtuq7")

            ig = IsGdProvider()
            self.assertEqual(ig.shorten(long_url), "https://is.gd/cWwYZ5")

    def test_persistent_cache_hit_and_provider_migration_audit(self) -> None:
        long_url = _sample_six_long_affiliate_urls()[0][1]
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "short_links.json"

            # 1) First run with transitional tinyurl
            prov_tu = _MockShortenerProvider(name="tinyurl", prefix="https://tinyurl.com/")
            s1 = AffiliateUrlShortener(
                ShortenerConfig(provider="tinyurl", cache_path=cache_file),
                provider=prov_tu,
                sleep_fn=lambda _: None,
            )
            r1 = s1.shorten_affiliate_url(long_url)
            self.assertTrue(r1.ok)
            self.assertFalse(r1.cached)
            self.assertEqual(len(prov_tu.calls), 1)

            # 2) Second run with same provider hits disk cache (0 new calls)
            s1_reload = AffiliateUrlShortener(
                ShortenerConfig(provider="tinyurl", cache_path=cache_file),
                provider=prov_tu,
                sleep_fn=lambda _: None,
            )
            r2 = s1_reload.shorten_affiliate_url(long_url)
            self.assertTrue(r2.ok)
            self.assertTrue(r2.cached)
            self.assertEqual(r2.short_url, r1.short_url)
            self.assertEqual(len(prov_tu.calls), 1)

            # 3) Switching to cloudflare_worker mints self-hosted link while keeping old tinyurl auditable!
            prov_cf = _MockShortenerProvider(name="cloudflare_worker", prefix="https://tw-deal-radar.pages.dev/r/")
            s2 = AffiliateUrlShortener(
                ShortenerConfig(provider="cloudflare_worker", cache_path=cache_file),
                provider=prov_cf,
                sleep_fn=lambda _: None,
            )
            r3 = s2.shorten_affiliate_url(long_url)
            self.assertTrue(r3.ok)
            self.assertNotEqual(r3.short_url, r1.short_url)
            self.assertTrue(r3.short_url.startswith("https://tw-deal-radar.pages.dev/r/"))

            store = ShortLinkStore(cache_file)
            old_audit = store.resolve_verified_affiliate_short_url(r1.short_url)
            new_audit = store.resolve_verified_affiliate_short_url(r3.short_url)
            self.assertIsNotNone(old_audit)
            self.assertIsNotNone(new_audit)
            assert old_audit and new_audit
            self.assertEqual(old_audit["original_url"], long_url)
            self.assertEqual(new_audit["original_url"], long_url)

            # 4) Passing already-shortened verified link is idempotent
            r_idem = s2.shorten_affiliate_url(r3.short_url)
            self.assertTrue(r_idem.ok)
            self.assertEqual(r_idem.final_url, r3.short_url)
            self.assertEqual(r_idem.skipped_reason, "already_shortened_verified")

    def test_retry_and_fail_safe_degradation(self) -> None:
        long_url = _sample_six_long_affiliate_urls()[0][1]
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = Path(tmp) / "short_links.json"

            # Transient failure then success
            class FlakyProvider:
                name = "cloudflare_worker"

                def __init__(self) -> None:
                    self.attempts = 0

                def shorten(self, url: str) -> str:
                    self.attempts += 1
                    if self.attempts == 1:
                        raise ShortenerError("HTTP 503: temporary")
                    return "https://tw-deal-radar.pages.dev/r/ok9999"

            flaky = FlakyProvider()
            s_ok = AffiliateUrlShortener(
                ShortenerConfig(provider="cloudflare_worker", cache_path=cache_file, retries=2),
                provider=flaky,
                sleep_fn=lambda _: None,
            )
            res_ok = s_ok.shorten_affiliate_url(long_url)
            self.assertTrue(res_ok.ok)
            self.assertEqual(flaky.attempts, 2)
            self.assertEqual(res_ok.short_url, "https://tw-deal-radar.pages.dev/r/ok9999")

            # Persistent failure degrades safely without corrupting text
            class BrokenProvider:
                name = "short_io"

                def shorten(self, url: str) -> str:
                    raise ShortenerError("HTTP 500: down")

            s_fail = AffiliateUrlShortener(
                ShortenerConfig(provider="short_io", cache_path=cache_file, retries=1),
                provider=BrokenProvider(),
                sleep_fn=lambda _: None,
            )
            res_fail = s_fail.shorten_affiliate_url(long_url, fail_safe=True)
            self.assertFalse(res_fail.ok)
            self.assertTrue(res_fail.fallback_used)
            self.assertEqual(res_fail.final_url, long_url)
            self.assertIn("HTTP 500", res_fail.error)

            with self.assertRaises(ShortenerError):
                s_fail.shorten_affiliate_url(long_url, fail_safe=False)

    def test_load_shortener_config_reads_file_and_env_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "affiliate.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "shortener": {
                            "provider": "cloudflare_worker",
                            "endpoint": "https://tw-deal-radar.pages.dev/api/shorten",
                            "min_length": 50,
                        }
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict("os.environ", {"URL_SHORTENER_API_KEY": "env_secret_key"}, clear=True):
                cfg = load_shortener_config(config_path=cfg_file)
                self.assertEqual(cfg.provider, "cloudflare_worker")
                self.assertEqual(cfg.api_key, "env_secret_key")
                self.assertEqual(cfg.min_length, 50)


class TestSixProductCompressionAndPublishGates(unittest.TestCase):
    def test_six_product_threads_reply_compresses_under_500_chars(self) -> None:
        six_items = _sample_six_long_affiliate_urls()
        reply_lines = [f"{idx}. {label}\n{url}" for idx, (label, url) in enumerate(six_items, start=1)]
        reply_lines.append("※ 以上含聯盟分潤連結，價格以結帳頁為準；淘寶屬跨境購物，請留意關稅與海關實名認證（EZ WAY）。")
        raw_reply = "\n".join(reply_lines)

        # Before shortening: >1,700 chars (reproducing today's exact overflow problem)
        raw_urls_total = sum(len(u) for _, u in six_items)
        self.assertGreater(raw_urls_total, 1435)
        self.assertGreater(len(raw_reply), 1700)

        with tempfile.TemporaryDirectory() as tmp:
            # 1) Self-hosted Cloudflare Pages Functions (40 chars/URL: https://tw-deal-radar.pages.dev/r/aB3x01)
            cf_store = ShortLinkStore(Path(tmp) / "cf_links.json")
            cf_prov = _MockShortenerProvider(name="cloudflare_worker", prefix="https://tw-deal-radar.pages.dev/r/")
            cf_shortener = AffiliateUrlShortener(
                ShortenerConfig(provider="cloudflare_worker", cache_path=cf_store.path),
                provider=cf_prov,
                store=cf_store,
                sleep_fn=lambda _: None,
            )
            cf_reply, cf_stats = cf_shortener.shorten_affiliate_urls_in_text(raw_reply)
            self.assertEqual(cf_stats["shortened_count"], 6)
            self.assertEqual(cf_stats["skipped_non_affiliate"], 0)
            self.assertLessEqual(
                len(cf_reply),
                THREADS_MAX_CHARS,
                msg=f"CF shortened reply still too long: {len(cf_reply)} chars",
            )
            self.assertTrue(lint_text(cf_reply, require_price_evidence=False)["passed"])

            # 2) Transitional TinyURL (28 chars/URL: https://tinyurl.com/aB3x01xx)
            tu_store = ShortLinkStore(Path(tmp) / "tu_links.json")
            tu_prov = _MockShortenerProvider(name="tinyurl", prefix="https://tinyurl.com/2x")
            tu_shortener = AffiliateUrlShortener(
                ShortenerConfig(provider="tinyurl", cache_path=tu_store.path),
                provider=tu_prov,
                store=tu_store,
                sleep_fn=lambda _: None,
            )
            tu_reply, tu_stats = tu_shortener.shorten_affiliate_urls_in_text(raw_reply)
            self.assertEqual(tu_stats["shortened_count"], 6)
            self.assertLessEqual(len(tu_reply), THREADS_MAX_CHARS)

    def test_stage4_publish_gate_verifies_short_links_and_blocks_tampered_or_unregistered(self) -> None:
        stage4 = _load_script_module("stage4_publish", "4_publish.py")
        six_items = _sample_six_long_affiliate_urls()
        main_post = "今天整理 6 款跨平台實測有降價的居家家電，他站最低(momo) $7,990，實省 $1,000，購買連結放留言區。"
        reply_body = "\n".join(f"{i}. {lbl}\n{url}" for i, (lbl, url) in enumerate(six_items, start=1)) + (
            "\n※ 以上含聯盟分潤連結，價格以結帳頁為準；海外商品請留意 EZ WAY 實名認證。"
        )

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            drafts_dir = t / "drafts"
            drafts_dir.mkdir()
            cache_path = t / "short_links.json"
            threads_md = drafts_dir / "threads.md"
            threads_md.write_text(f"{main_post}\n---REPLY---\n{reply_body}\n", encoding="utf-8")

            # Compress drafts using mocked cloudflare_worker
            store = ShortLinkStore(cache_path)
            shortener = AffiliateUrlShortener(
                ShortenerConfig(provider="cloudflare_worker", cache_path=cache_path),
                provider=_MockShortenerProvider(name="cloudflare_worker"),
                store=store,
                sleep_fn=lambda _: None,
            )
            shorten_res = stage4.shorten_drafts_in_dir(drafts_dir, shortener, dry_run_write=False)
            self.assertEqual(shorten_res["shortened_count"], 6)

            # Dry-run 4_publish.py must recognize all 6 shortened links as verified affiliate links
            # AND report reply fits <= 500 chars
            r_dry = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "4_publish.py"),
                    "--date",
                    "2026-12-27",
                    "--drafts-dir",
                    str(drafts_dir),
                    "--short-links-cache",
                    str(cache_path),
                    "--skip-web",
                    "--push-threads",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_dry.returncode, 0, msg=r_dry.stdout + r_dry.stderr)
            dry_out = json.loads(r_dry.stdout)
            self.assertEqual(dry_out["affiliate_audit"]["affiliate_urls_count"], 6)
            self.assertEqual(dry_out["affiliate_audit"]["shortened_affiliate_urls_count"], 6)
            self.assertEqual(len(dry_out["affiliate_audit"]["resolved_short_links"]), 6)
            self.assertFalse(dry_out["threads_length_check"]["reply_exceeds_limit"])
            sha = dry_out["draft_sha"]
            self.assertEqual(len(sha), 6)

            # --approve + --shorten-drafts MUST be blocked (exit 3) to protect draft_sha integrity
            r_forbid = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "4_publish.py"),
                    "--date",
                    "2026-12-27",
                    "--drafts-dir",
                    str(drafts_dir),
                    "--short-links-cache",
                    str(cache_path),
                    "--skip-web",
                    "--approve",
                    "--shorten-drafts",
                    "--confirm-draft-sha",
                    sha,
                    "--push-threads",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_forbid.returncode, 3, msg=r_forbid.stdout)
            self.assertEqual(json.loads(r_forbid.stdout)["blocked_by"], "shorten_drafts_forbidden_on_approve")

            # Unregistered third-party short link MUST still be blocked with exit 4!
            unreg_dir = t / "drafts_unreg"
            unreg_dir.mkdir()
            (unreg_dir / "threads.md").write_text(
                "這支鍋今天實測最划算，他站最低(momo) $1,099。\n"
                "---REPLY---\n"
                "連結：https://tinyurl.com/unregistered99\n"
                "※ 含聯盟分潤連結。\n",
                encoding="utf-8",
            )
            unreg_sha = stage4.compute_draft_sha(unreg_dir)
            r_unreg = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "4_publish.py"),
                    "--date",
                    "2026-12-27",
                    "--drafts-dir",
                    str(unreg_dir),
                    "--short-links-cache",
                    str(cache_path),
                    "--skip-web",
                    "--approve",
                    "--confirm-draft-sha",
                    unreg_sha,
                    "--push-threads",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_unreg.returncode, 4, msg=r_unreg.stdout)
            self.assertEqual(json.loads(r_unreg.stdout)["blocked_by"], "zero_affiliate_links")

            # Tampered cache entry mapping a short URL to a 0-affiliate URL MUST ALSO be blocked (exit 4)!
            tampered_cache = t / "tampered_links.json"
            tampered_cache.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "by_provider": {},
                        "by_short": {
                            "https://tinyurl.com/unregistered99": {
                                "original_url": "https://24h.pchome.com.tw/prod/RAW_NO_AFF",
                                "provider": "tinyurl",
                                "created_at": "2026-12-27T12:00:00",
                                "affiliate_verified": True,
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            r_tampered = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "4_publish.py"),
                    "--date",
                    "2026-12-27",
                    "--drafts-dir",
                    str(unreg_dir),
                    "--short-links-cache",
                    str(tampered_cache),
                    "--skip-web",
                    "--approve",
                    "--confirm-draft-sha",
                    unreg_sha,
                    "--push-threads",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_tampered.returncode, 4, msg=r_tampered.stdout)
            self.assertEqual(json.loads(r_tampered.stdout)["blocked_by"], "zero_affiliate_links")

    def test_stage2_score_deals_shortens_only_top_affiliate_items_and_keeps_anti_msrp(self) -> None:
        stage2 = _load_script_module("stage2_calc", "2_calc_metrics.py")
        aff_cfg = {
            "templates": {
                "momo": "https://product.mchannles.com/redirect_wa.php?k=TESTK&tourl={url_encoded}",
            },
            "commission_rates": {"momo": 0.03, "pchome": 0.02},
        }
        raw_items = [
            {
                "id": "m1",
                "merchant": "momo 購物網",
                "title": "國際牌 11L 一級能效除濕機",
                "buy_price": 6990,
                "original_price": "19990",  # Inflated MSRP must still be wiped!
                "discount_pct": 65,
                "url": "https://www.momoshop.com.tw/goods/GoodsDetail.jsp?i_code=12345678&keyword=國際牌除濕機清淨一級能效",
                "verification_status": "verified_cheaper",
            },
            {
                "id": "p1",
                "merchant": "PChome",
                "title": "無分潤測試品",
                "buy_price": 500,
                "url": "https://24h.pchome.com.tw/prod/DEAG12-NOAFF",
                "verification_status": "unverified",
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "short_links.json"
            prov = _MockShortenerProvider(name="cloudflare_worker")
            shortener = AffiliateUrlShortener(
                ShortenerConfig(provider="cloudflare_worker", cache_path=cache_path),
                provider=prov,
                sleep_fn=lambda _: None,
            )
            res = stage2.score_deals(
                raw_items,
                skip_verify=True,
                top_n=10,
                aff_cfg=aff_cfg,
                shortener=shortener,
                shorten_urls=True,
            )
            by_id = {it["id"]: it for it in res["items"]}

            # Affiliate item gets short_url + publish_url while preserving original affiliate_url & wiping inflated MSRP
            m1 = by_id["m1"]
            self.assertTrue(m1["affiliate_applied"])
            self.assertTrue(m1["affiliate_url"].startswith("https://product.mchannles.com/redirect_wa.php"))
            self.assertEqual(m1["short_url"], "https://tw-deal-radar.pages.dev/r/aB3x01")
            self.assertEqual(m1["publish_url"], m1["short_url"])
            self.assertEqual(m1["original_price"], "")
            self.assertIsNone(m1["discount_pct"])

            # Non-affiliate item is NEVER shortened
            p1 = by_id["p1"]
            self.assertFalse(p1["affiliate_applied"])
            self.assertEqual(p1["short_url"], "")
            self.assertEqual(p1["publish_url"], p1["url"])
            self.assertEqual(res["shortener_stats"]["shortened_count"], 1)
            self.assertEqual(res["shortener_stats"]["skipped_non_affiliate"], 1)
            self.assertEqual(len(prov.calls), 1)

    def test_shorten_draft_links_cli_compresses_draft_and_reports_metrics(self) -> None:
        shorten_cli = _load_script_module("shorten_cli", "shorten_draft_links.py")
        six_items = _sample_six_long_affiliate_urls()
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            drafts_dir = t / "drafts"
            drafts_dir.mkdir()
            cache_path = t / "short_links.json"
            reply_lines = [f"{i}. {lbl}\n{url}" for i, (lbl, url) in enumerate(six_items, start=1)]
            reply_lines.append("※ 以上含聯盟分潤連結，跨境商品請留意海關實名認證。")
            (drafts_dir / "threads.md").write_text(
                "今天 6 款居家好物實測整理！\n---REPLY---\n" + "\n".join(reply_lines) + "\n",
                encoding="utf-8",
            )
            shortener = AffiliateUrlShortener(
                ShortenerConfig(provider="cloudflare_worker", cache_path=cache_path),
                provider=_MockShortenerProvider(name="cloudflare_worker"),
                sleep_fn=lambda _: None,
            )
            report = shorten_cli.compress_drafts_dir(drafts_dir, shortener, dry_run=False)
            self.assertTrue(report["ok"])
            self.assertEqual(report["shortened_count"], 6)
            self.assertGreater(report["threads_chars"]["before"]["reply_chars"], 1700)
            self.assertLessEqual(report["threads_chars"]["after"]["reply_chars"], THREADS_MAX_CHARS)
            self.assertTrue(report["threads_chars"]["after"]["reply_fits_500"])
            self.assertEqual(len(report["draft_sha"]), 6)


if __name__ == "__main__":
    unittest.main()
