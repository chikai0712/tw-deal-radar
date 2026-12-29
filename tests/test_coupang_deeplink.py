"""Offline unit tests for Coupang Partners Deeplink API, Stage 2 integration, and Stage 4/shortener compatibility.

All tests run 100% offline with fake credentials and mocked HTTP responses (zero external network calls).
"""
from __future__ import annotations

import hashlib
import hmac
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts" / "pipeline"

from tw_deal_radar.affiliate import (
    ALL_TRACKED_AFFILIATE_HOSTS,
    detect_affiliate_key,
    is_affiliate_url,
    load_affiliate_config,
    resolve_affiliate_url,
)
from tw_deal_radar.coupang_api import (
    COUPANG_DEEPLINK_API_PATH,
    CoupangApiConfig,
    CoupangCredentialsMissingError,
    CoupangDeeplinkCache,
    CoupangDeeplinkClient,
    format_coupang_signed_date,
    generate_coupang_authorization,
    generate_coupang_hmac_signature,
    is_coupang_product_url,
    load_coupang_api_config,
)
from tw_deal_radar.url_shortener import (
    AffiliateUrlShortener,
    ShortLinkStore,
    ShortenerConfig,
)


def _load_script_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeHTTPResponse:
    def __init__(self, body: Any) -> None:
        raw = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
        self._buf = io.BytesIO(raw.encode("utf-8"))

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, *args: Any) -> None:
        return None


def _make_http_error(code: int, body: str = "", headers: dict[str, str] | None = None) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url="https://api-gateway.tw.coupang.com" + COUPANG_DEEPLINK_API_PATH,
        code=code,
        msg=f"HTTP {code}",
        hdrs=headers or {},
        fp=io.BytesIO(body.encode("utf-8")),
    )


class TestCoupangHmacSignature(unittest.TestCase):
    def test_signed_date_format_converts_timezone_to_utc(self) -> None:
        dt_utc = datetime(2026, 12, 30, 0, 5, 25, tzinfo=timezone.utc)
        self.assertEqual(format_coupang_signed_date(dt_utc), "261230T000525Z")

        # +08:00 local time 08:05:25 equals 00:05:25 UTC
        tz_tw = timezone(timedelta(hours=8))
        dt_tw = datetime(2026, 12, 30, 8, 5, 25, tzinfo=tz_tw)
        self.assertEqual(format_coupang_signed_date(dt_tw), "261230T000525Z")

    def test_hmac_sha256_signature_and_authorization_header_exact_match(self) -> None:
        access_key = "fake-access-key-001"
        secret_key = "fake-secret-key-xyz"
        fixed_dt = datetime(2026, 12, 30, 1, 2, 3, tzinfo=timezone.utc)
        expected_date = "261230T010203Z"

        # 1) POST deeplink without query string
        expected_msg = f"{expected_date}POST{COUPANG_DEEPLINK_API_PATH}"
        expected_sig = hmac.new(
            secret_key.encode("utf-8"),
            expected_msg.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        date_str, sig = generate_coupang_hmac_signature(
            method="post",
            path=COUPANG_DEEPLINK_API_PATH,
            secret_key=secret_key,
            dt=fixed_dt,
        )
        self.assertEqual(date_str, expected_date)
        self.assertEqual(sig, expected_sig)

        auth = generate_coupang_authorization(
            method="POST",
            path=COUPANG_DEEPLINK_API_PATH,
            access_key=access_key,
            secret_key=secret_key,
            dt=fixed_dt,
        )
        self.assertEqual(
            auth,
            f"CEA algorithm=HmacSHA256, access-key={access_key}, signed-date={expected_date}, signature={expected_sig}",
        )

        # 2) Method + path + query string (without leading '?')
        query = "limit=10&subId=dealradar"
        expected_msg_q = f"{expected_date}GET/v2/providers/affiliate_open_api/apis/openapi/v1/products/search{query}"
        expected_sig_q = hmac.new(
            secret_key.encode("utf-8"),
            expected_msg_q.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        auth_q = generate_coupang_authorization(
            method="GET",
            path="/v2/providers/affiliate_open_api/apis/openapi/v1/products/search",
            query="?" + query,
            access_key=access_key,
            secret_key=secret_key,
            signed_date=expected_date,
        )
        self.assertEqual(
            auth_q,
            f"CEA algorithm=HmacSHA256, access-key={access_key}, signed-date={expected_date}, signature={expected_sig_q}",
        )

    def test_authorization_rejects_missing_credentials_without_leaking_values(self) -> None:
        with self.assertRaises(CoupangCredentialsMissingError) as ctx:
            generate_coupang_authorization(
                method="POST",
                path=COUPANG_DEEPLINK_API_PATH,
                access_key="DO_NOT_LEAK_ACCESS_KEY",
                secret_key="",
            )
        self.assertEqual(ctx.exception.missing_keys, ["COUPANG_SECRET_KEY"])
        self.assertNotIn("DO_NOT_LEAK_ACCESS_KEY", str(ctx.exception))


class TestCoupangDeeplinkBatchThrottleRetryCache(unittest.TestCase):
    def test_batch_chunking_subid_partial_failure_and_url_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "coupang_deeplinks.json"
            fixed_dt = datetime(2026, 12, 30, 4, 5, 6, tzinfo=timezone.utc)
            captured_requests: list[dict[str, Any]] = []

            urls = [
                "https://tw.coupang.com/products/1001",
                "https://www.tw.coupang.com/products/1002",
                "https://www.coupang.com/vp/products/1003",
                "https://m.coupang.com/vm/products/1004",
                "https://tw.coupang.com/products/1005",
            ]

            def fake_urlopen(req, timeout=15.0):
                body = json.loads(req.data.decode("utf-8"))
                headers = {k.lower(): v for k, v in req.header_items()}
                captured_requests.append({"url": req.full_url, "body": body, "headers": headers})
                batch_urls = body["coupangUrls"]

                # Batch 1: rCode as string "0", 1 valid link.coupang.com + 1 valid coupa.ng
                if batch_urls[0].endswith("/1001"):
                    return _FakeHTTPResponse(
                        {
                            "rCode": "0",
                            "rMessage": "",
                            "data": [
                                {
                                    "originalUrl": batch_urls[0],
                                    "shortenUrl": "https://link.coupang.com/a/c1001",
                                    "landingUrl": "https://link.coupang.com/re/AFFSDP?lptag=AF1",
                                },
                                {
                                    "originalUrl": batch_urls[1],
                                    "shortenUrl": "https://coupa.ng/c1002",
                                    "landingUrl": "https://link.coupang.com/re/AFFSDP?lptag=AF2",
                                },
                            ],
                        }
                    )
                # Batch 2: rCode as int 0, 1 invalid non-affiliate URL + 1 empty shortenUrl (partial failure)
                if batch_urls[0].endswith("/1003"):
                    return _FakeHTTPResponse(
                        {
                            "rCode": 0,
                            "rMessage": "",
                            "data": [
                                {
                                    "originalUrl": batch_urls[0],
                                    "shortenUrl": "https://evil.example/not-affiliate",
                                },
                                {
                                    "originalUrl": batch_urls[1],
                                    "shortenUrl": "",
                                },
                            ],
                        }
                    )
                # Batch 3: single remaining URL succeeds
                return _FakeHTTPResponse(
                    {
                        "rCode": "0",
                        "rMessage": "",
                        "data": [
                            {
                                "originalUrl": batch_urls[0],
                                "shortenUrl": "https://link.coupang.com/a/c1005",
                            }
                        ],
                    }
                )

            cfg = CoupangApiConfig(
                access_key="fake-ak",
                secret_key="fake-sk",
                sub_id="twdealradar",
                base_url="https://mock-gateway.tw.coupang.com",
                cache_path=cache_path,
                batch_size=2,
                min_interval_sec=0.0,
            )
            client = CoupangDeeplinkClient(
                cfg,
                urlopen_fn=fake_urlopen,
                sleep_fn=lambda _: None,
                now_fn=lambda: fixed_dt,
            )
            res = client.convert_urls(urls)

            # 5 URLs with batch_size=2 -> 3 HTTP requests: [2, 2, 1]
            self.assertEqual(len(captured_requests), 3)
            self.assertEqual([len(r["body"]["coupangUrls"]) for r in captured_requests], [2, 2, 1])
            for req_info in captured_requests:
                self.assertEqual(
                    req_info["url"],
                    "https://mock-gateway.tw.coupang.com" + COUPANG_DEEPLINK_API_PATH,
                )
                self.assertEqual(req_info["body"]["subId"], "twdealradar")
                self.assertTrue(req_info["headers"]["authorization"].startswith("CEA algorithm=HmacSHA256, access-key=fake-ak, signed-date=261230T040506Z, signature="))

            # Partial success: 3 valid resolved, 2 rejected (1 invalid affiliate URL, 1 empty)
            self.assertEqual(res.status, "partial")
            self.assertEqual(res.candidate_count, 5)
            self.assertEqual(res.resolved_count, 3)
            self.assertEqual(res.api_fetched, 3)
            self.assertEqual(res.invalid_rejected, 1)
            self.assertEqual(res.failed_count, 2)
            self.assertEqual(res.batches_sent, 3)
            self.assertEqual(res.url_map["https://tw.coupang.com/products/1001"], "https://link.coupang.com/a/c1001")
            self.assertEqual(res.url_map["https://www.tw.coupang.com/products/1002"], "https://coupa.ng/c1002")
            self.assertEqual(res.url_map["https://tw.coupang.com/products/1005"], "https://link.coupang.com/a/c1005")
            self.assertNotIn("https://www.coupang.com/vp/products/1003", res.url_map)
            self.assertNotIn("https://m.coupang.com/vm/products/1004", res.url_map)

            # Only the 3 valid affiliate URLs were persisted to cache
            reloaded_cache = CoupangDeeplinkCache(cache_path)
            self.assertEqual(len(reloaded_cache), 3)
            self.assertEqual(reloaded_cache.get("https://www.tw.coupang.com/products/1001", sub_id="twdealradar"), "https://link.coupang.com/a/c1001")
            self.assertEqual(reloaded_cache.get("https://www.coupang.com/vp/products/1003", sub_id="twdealradar"), "")

    def test_conservative_rate_limit_throttle_and_persistent_cache_hit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "coupang_deeplinks.json"
            clock = {"t": 100.0}
            sleeps: list[float] = []
            api_calls: list[list[str]] = []

            def fake_time() -> float:
                return clock["t"]

            def fake_sleep(sec: float) -> None:
                sleeps.append(round(sec, 4))
                clock["t"] += sec

            def fake_urlopen(req, timeout=15.0):
                body = json.loads(req.data.decode("utf-8"))
                batch = body["coupangUrls"]
                api_calls.append(batch)
                # Simulate 0.2s HTTP latency per request
                clock["t"] += 0.2
                return _FakeHTTPResponse(
                    {
                        "rCode": "0",
                        "rMessage": "",
                        "data": [
                            {
                                "originalUrl": u,
                                "shortenUrl": f"https://link.coupang.com/a/id{idx}_{len(api_calls)}",
                            }
                            for idx, u in enumerate(batch, start=1)
                        ],
                    }
                )

            cfg = CoupangApiConfig(
                access_key="fake-ak",
                secret_key="fake-sk",
                cache_path=cache_path,
                batch_size=1,
                min_interval_sec=1.2,
            )
            client1 = CoupangDeeplinkClient(
                cfg,
                urlopen_fn=fake_urlopen,
                time_fn=fake_time,
                sleep_fn=fake_sleep,
            )
            urls = [
                "https://tw.coupang.com/products/2001",
                "https://tw.coupang.com/products/2002",
                "https://tw.coupang.com/products/2003",
            ]
            r1 = client1.convert_urls(urls)
            self.assertEqual(r1.status, "ok")
            self.assertEqual(r1.batches_sent, 3)
            self.assertEqual(len(api_calls), 3)
            # 2nd and 3rd batches each wait (1.2 - 0.2) = 1.0s to maintain >= 1.2s interval
            self.assertEqual(sleeps, [1.0, 1.0])

            # Second client instance reloads disk cache -> 0 new API calls (even with UTM params / www variant)
            client2 = CoupangDeeplinkClient(
                cfg,
                urlopen_fn=fake_urlopen,
                time_fn=fake_time,
                sleep_fn=fake_sleep,
            )
            r2 = client2.convert_urls(
                [
                    "https://www.tw.coupang.com/products/2001?utm_source=threads",
                    "https://tw.coupang.com/products/2002",
                    "https://tw.coupang.com/products/2003",
                ]
            )
            self.assertEqual(r2.status, "cached_only")
            self.assertEqual(r2.cache_hits, 3)
            self.assertEqual(r2.api_fetched, 0)
            self.assertEqual(r2.batches_sent, 0)
            self.assertEqual(len(api_calls), 3)

    def test_http_429_retry_with_retry_after_and_exhausted_degradation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "coupang_deeplinks.json"
            sleeps: list[float] = []
            attempts = {"n": 0}

            def fake_urlopen_recover(req, timeout=15.0):
                attempts["n"] += 1
                if attempts["n"] == 1:
                    raise _make_http_error(429, "rate limited", headers={"Retry-After": "4"})
                if attempts["n"] == 2:
                    raise _make_http_error(503, "service unavailable")
                body = json.loads(req.data.decode("utf-8"))
                return _FakeHTTPResponse(
                    {
                        "rCode": "0",
                        "data": [
                            {
                                "originalUrl": body["coupangUrls"][0],
                                "shortenUrl": "https://link.coupang.com/a/recovered1",
                            }
                        ],
                    }
                )

            cfg = CoupangApiConfig(
                access_key="fake-ak",
                secret_key="fake-sk",
                cache_path=cache_path,
                min_interval_sec=0.0,
                max_retries=3,
                retry_backoff_sec=1.5,
                max_retry_wait_sec=20.0,
            )
            client = CoupangDeeplinkClient(
                cfg,
                urlopen_fn=fake_urlopen_recover,
                sleep_fn=lambda s: sleeps.append(round(s, 2)),
            )
            res = client.convert_urls(["https://tw.coupang.com/products/3001"])
            self.assertEqual(res.status, "ok")
            self.assertEqual(res.retries_used, 2)
            self.assertEqual(res.url_map["https://tw.coupang.com/products/3001"], "https://link.coupang.com/a/recovered1")
            # Attempt 0 -> 429 Retry-After=4 (> 1.5), Attempt 1 -> 503 exponential backoff 1.5 * 2^1 = 3.0
            self.assertEqual(sleeps, [4.0, 3.0])

            # Exhausted retries must degrade safely without raising!
            exhausted_sleeps: list[float] = []
            exhausted_calls = {"n": 0}

            def fake_urlopen_always_429(req, timeout=15.0):
                exhausted_calls["n"] += 1
                raise _make_http_error(429, "too many requests")

            cfg_fail = CoupangApiConfig(
                access_key="fake-ak",
                secret_key="fake-sk",
                cache_path=Path(tmp) / "cache_fail.json",
                min_interval_sec=0.0,
                max_retries=2,
                retry_backoff_sec=1.0,
                max_retry_wait_sec=10.0,
            )
            client_fail = CoupangDeeplinkClient(
                cfg_fail,
                urlopen_fn=fake_urlopen_always_429,
                sleep_fn=lambda s: exhausted_sleeps.append(round(s, 2)),
            )
            res_fail = client_fail.convert_urls(["https://tw.coupang.com/products/3002"])
            self.assertEqual(res_fail.status, "failed")
            self.assertEqual(exhausted_calls["n"], 3)  # 1 initial + 2 retries
            self.assertEqual(res_fail.retries_used, 2)
            self.assertEqual(exhausted_sleeps, [1.0, 2.0])
            self.assertEqual(res_fail.resolved_count, 0)
            self.assertEqual(res_fail.failed_count, 1)
            self.assertTrue(any("429" in e for e in res_fail.errors))
            self.assertEqual(
                res_fail.item_errors.get("https://www.tw.coupang.com/products/3002"),
                "http_429",
            )

    def test_load_config_reads_canonical_and_legacy_env_vars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "affiliate.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "coupang_api": {
                            "base_url": "https://api-gateway.tw.coupang.com",
                            "batch_size": 15,
                            "min_interval_sec": 1.5,
                        }
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(
                "os.environ",
                {
                    "COUPANG_ACCESS_KEY": "ak_new",
                    "COUPANG_SECRET_KEY": "sk_new",
                    "COUPANG_SUB_ID": "threads_bot",
                    "COUPANG_API_BASE_URL": "https://custom.tw.coupang.com/",
                },
                clear=True,
            ):
                cfg = load_coupang_api_config(config_path=cfg_file)
                self.assertTrue(cfg.is_configured)
                self.assertEqual(cfg.access_key, "ak_new")
                self.assertEqual(cfg.secret_key, "sk_new")
                self.assertEqual(cfg.sub_id, "threads_bot")
                self.assertEqual(cfg.base_url, "https://custom.tw.coupang.com")
                self.assertEqual(cfg.batch_size, 15)
                self.assertEqual(cfg.min_interval_sec, 1.5)

            # Backward-compatible fallback to COUPANG_PARTNERS_* keys
            with patch.dict(
                "os.environ",
                {
                    "COUPANG_PARTNERS_ACCESS_KEY": "ak_legacy",
                    "COUPANG_PARTNERS_SECRET_KEY": "sk_legacy",
                },
                clear=True,
            ):
                cfg_legacy = load_coupang_api_config(config_path=cfg_file)
                self.assertTrue(cfg_legacy.is_configured)
                self.assertEqual(cfg_legacy.access_key, "ak_legacy")
                self.assertEqual(cfg_legacy.secret_key, "sk_legacy")

    def test_auth_401_aborts_remaining_batches_nonzero_rcode_and_tampered_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1) 401 auth error must NOT retry and must abort remaining chunks immediately
            calls = {"n": 0}

            def fake_401(req, timeout=15.0):
                calls["n"] += 1
                raise _make_http_error(401, "Unauthorized")

            cfg_401 = CoupangApiConfig(
                access_key="fake-ak",
                secret_key="fake-sk",
                cache_path=Path(tmp) / "c401.json",
                batch_size=1,
                min_interval_sec=0.0,
                max_retries=3,
            )
            res_401 = CoupangDeeplinkClient(cfg_401, urlopen_fn=fake_401, sleep_fn=lambda _: None).convert_urls(
                [
                    "https://tw.coupang.com/products/6001",
                    "https://tw.coupang.com/products/6002",
                ]
            )
            self.assertEqual(calls["n"], 1)
            self.assertEqual(res_401.status, "failed")
            self.assertEqual(res_401.retries_used, 0)
            self.assertEqual(res_401.failed_count, 2)
            self.assertEqual(res_401.item_errors["https://www.tw.coupang.com/products/6002"], "http_401")

            # 2) Non-zero rCode degrades safely
            cfg_rc = CoupangApiConfig(
                access_key="fake-ak",
                secret_key="fake-sk",
                cache_path=Path(tmp) / "crc.json",
                min_interval_sec=0.0,
            )
            res_rc = CoupangDeeplinkClient(
                cfg_rc,
                urlopen_fn=lambda req, timeout=15.0: _FakeHTTPResponse({"rCode": "-1", "rMessage": "Invalid parameter"}),
                sleep_fn=lambda _: None,
            ).convert_urls(["https://tw.coupang.com/products/6003"])
            self.assertEqual(res_rc.status, "failed")
            self.assertEqual(res_rc.item_errors["https://www.tw.coupang.com/products/6003"], "rcode_-1")

            # 3) Tampered non-affiliate cache entry is ignored and subId mismatch does not return stale entry
            tampered_path = Path(tmp) / "tampered.json"
            tampered_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "entries": {
                            "https://www.tw.coupang.com/products/7001": {
                                "original_url": "https://tw.coupang.com/products/7001",
                                "shorten_url": "https://evil.example/hijack",
                                "sub_id": "",
                            },
                            "https://www.tw.coupang.com/products/7002": {
                                "original_url": "https://tw.coupang.com/products/7002",
                                "shorten_url": "https://link.coupang.com/a/subA",
                                "sub_id": "subA",
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            cache = CoupangDeeplinkCache(tampered_path)
            self.assertEqual(cache.get("https://tw.coupang.com/products/7001", sub_id=""), "")
            self.assertEqual(cache.get("https://tw.coupang.com/products/7002", sub_id="subA"), "https://link.coupang.com/a/subA")
            self.assertEqual(cache.get("https://tw.coupang.com/products/7002", sub_id="subB"), "")


class TestResolveAndStage2Integration(unittest.TestCase):
    def test_resolve_priority_order_already_tracked_csv_template_then_api(self) -> None:
        cfg = {
            "templates": {"coupang": ""},
            "domain_templates": {},
            "manual_links": {
                "https://www.tw.coupang.com/products/111": "https://link.coupang.com/a/from_csv",
            },
            "coupang_deeplinks": {
                "https://www.tw.coupang.com/products/111": "https://link.coupang.com/a/from_api_lower_prio",
                "https://www.tw.coupang.com/products/222": "https://coupa.ng/from_api_222",
                "https://www.tw.coupang.com/products/333": "https://not-affiliate.example/bad",
            },
            "commission_rates": {"coupang": 0.04},
        }

        # 1) Already tracked link.coupang.com / coupa.ng stays untouched
        r_tracked = resolve_affiliate_url("https://coupa.ng/already1", cfg)
        self.assertTrue(r_tracked["applied"])
        self.assertEqual(r_tracked["source"], "already_tracked")
        self.assertEqual(r_tracked["platform_key"], "coupang")

        # 2) affiliate_links.csv overrides Coupang Deeplink API
        r_csv = resolve_affiliate_url("https://tw.coupang.com/products/111", cfg)
        self.assertTrue(r_csv["applied"])
        self.assertEqual(r_csv["source"], "csv_map")
        self.assertEqual(r_csv["affiliate_url"], "https://link.coupang.com/a/from_csv")

        # 3) Static template overrides Coupang Deeplink API when configured
        cfg_with_tmpl = dict(cfg)
        cfg_with_tmpl["templates"] = {"coupang": "https://affiliates.one/r?u={url_encoded}"}
        r_tmpl = resolve_affiliate_url("https://tw.coupang.com/products/222", cfg_with_tmpl)
        self.assertTrue(r_tmpl["applied"])
        self.assertEqual(r_tmpl["source"], "platform_template")
        self.assertIn("affiliates.one", r_tmpl["affiliate_url"])

        # 4) Coupang Deeplink API applies when no higher-priority rule matches
        r_api = resolve_affiliate_url("https://tw.coupang.com/products/222", cfg)
        self.assertTrue(r_api["applied"])
        self.assertEqual(r_api["source"], "coupang_deeplink_api")
        self.assertEqual(r_api["affiliate_url"], "https://coupa.ng/from_api_222")

        # Non-affiliate URL returned in coupang_deeplinks map is rejected
        r_bad = resolve_affiliate_url("https://tw.coupang.com/products/333", cfg)
        self.assertFalse(r_bad["applied"])

    def test_stage2_end_to_end_with_keys_csv_priority_missing_keys_and_api_failure(self) -> None:
        stage2 = _load_script_module("stage2_coupang_test", "2_calc_metrics.py")
        raw_items = [
            {
                "id": "cp_csv",
                "merchant": "酷澎 Coupang",
                "title": "特福 28cm 平底鍋（手動表優先）",
                "buy_price": 700.0,
                "original_price": "1999",  # Must still be wiped by anti-MSRP rule
                "discount_pct": 65,
                "url": "https://tw.coupang.com/products/5001",
                "verification_status": "verified_cheaper",
            },
            {
                "id": "cp_api",
                "merchant": "酷澎 Coupang",
                "title": "象印保溫瓶（API 轉鏈）",
                "buy_price": 1000.0,
                "url": "https://www.tw.coupang.com/products/5002",
                "verification_status": "verified_cheaper",
            },
            {
                "id": "cp_api_mobile",
                "merchant": "酷澎 Coupang",
                "title": "洗衣球箱購（行動版網址 API 轉鏈）",
                "buy_price": 500.0,
                "url": "https://m.coupang.com/vm/products/5003",
                "verification_status": "unverified",
            },
        ]

        aff_cfg = {
            "templates": {"coupang": ""},
            "domain_templates": {},
            "manual_links": {
                "https://www.tw.coupang.com/products/5001": "https://link.coupang.com/a/manual5001",
            },
            "commission_rates": {"coupang": 0.04},
        }

        with tempfile.TemporaryDirectory() as tmp:
            api_batches_seen: list[list[str]] = []

            def fake_urlopen(req, timeout=15.0):
                body = json.loads(req.data.decode("utf-8"))
                batch = body["coupangUrls"]
                api_batches_seen.append(batch)
                return _FakeHTTPResponse(
                    {
                        "rCode": "0",
                        "rMessage": "",
                        "data": [
                            {
                                "originalUrl": u,
                                "shortenUrl": "https://link.coupang.com/a/api5002"
                                if "5002" in u
                                else "https://coupa.ng/api5003",
                            }
                            for u in batch
                        ],
                    }
                )

            cp_cfg = CoupangApiConfig(
                access_key="fake-ak",
                secret_key="fake-sk",
                cache_path=Path(tmp) / "cp_cache.json",
                min_interval_sec=0.0,
            )
            client = CoupangDeeplinkClient(cp_cfg, urlopen_fn=fake_urlopen, sleep_fn=lambda _: None)

            # A) With credentials: CSV item skips API, remaining 2 Coupang items converted in 1 batch!
            res_ok = stage2.score_deals(
                raw_items,
                skip_verify=True,
                aff_cfg=aff_cfg,
                coupang_client=client,
                top_n=10,
            )
            self.assertEqual(len(api_batches_seen), 1)
            self.assertEqual(len(api_batches_seen[0]), 2)
            self.assertTrue(all("5001" not in u for u in api_batches_seen[0]))
            self.assertEqual(res_ok["coupang_deeplink_stats"]["status"], "ok")
            self.assertEqual(res_ok["coupang_deeplink_stats"]["api_fetched"], 2)

            by_id = {it["id"]: it for it in res_ok["items"]}
            self.assertEqual(by_id["cp_csv"]["affiliate_source"], "csv_map")
            self.assertEqual(by_id["cp_csv"]["affiliate_url"], "https://link.coupang.com/a/manual5001")
            self.assertEqual(by_id["cp_csv"]["original_price"], "")  # Anti-MSRP preserved

            self.assertTrue(by_id["cp_api"]["affiliate_applied"])
            self.assertEqual(by_id["cp_api"]["affiliate_source"], "coupang_deeplink_api")
            self.assertEqual(by_id["cp_api"]["affiliate_url"], "https://link.coupang.com/a/api5002")
            self.assertEqual(by_id["cp_api"]["commission_rate"], 0.04)
            self.assertEqual(by_id["cp_api"]["est_commission_ntd"], 40.0)

            self.assertTrue(by_id["cp_api_mobile"]["affiliate_applied"])
            self.assertEqual(by_id["cp_api_mobile"]["affiliate_source"], "coupang_deeplink_api")
            self.assertEqual(by_id["cp_api_mobile"]["affiliate_url"], "https://coupa.ng/api5003")
            self.assertEqual(by_id["cp_api_mobile"]["est_commission_ntd"], 20.0)

            # B) Without credentials (only access_key set, secret missing): honest 0 commission + clear miss_reason + no secret leak
            raw_file = Path(tmp) / "raw.json"
            raw_file.write_text(json.dumps({"items": raw_items}, ensure_ascii=False), encoding="utf-8")
            out_dir = Path(tmp) / "scored"
            err_buf = io.StringIO()
            out_buf = io.StringIO()

            with patch.dict(
                "os.environ",
                {"COUPANG_ACCESS_KEY": "SENSITIVE_ACCESS_KEY_NEVER_LOG"},
                clear=True,
            ), patch.object(
                stage2,
                "load_affiliate_config",
                return_value=aff_cfg,
            ), redirect_stderr(err_buf), redirect_stdout(out_buf):
                rc = stage2.main(
                    [
                        "--date",
                        "2026-12-30",
                        "--input",
                        str(raw_file),
                        "--out-dir",
                        str(out_dir),
                        "--skip-verify",
                        "--coupang-cache",
                        str(Path(tmp) / "no_creds_cache.json"),
                    ]
                )

            self.assertEqual(rc, 0)
            stderr_text = err_buf.getvalue()
            stdout_doc = json.loads(out_buf.getvalue())
            self.assertIn("COUPANG_SECRET_KEY", stderr_text)
            self.assertNotIn("SENSITIVE_ACCESS_KEY_NEVER_LOG", stderr_text)
            self.assertEqual(stdout_doc["coupang_deeplink_stats"]["status"], "missing_credentials")
            self.assertEqual(stdout_doc["coupang_deeplink_stats"]["missing_env_keys"], ["COUPANG_SECRET_KEY"])

            scored_doc = json.loads((out_dir / "2026-12-30.json").read_text(encoding="utf-8"))
            by_id_nocred = {it["id"]: it for it in scored_doc["items"]}
            self.assertTrue(by_id_nocred["cp_csv"]["affiliate_applied"])
            self.assertFalse(by_id_nocred["cp_api"]["affiliate_applied"])
            self.assertEqual(by_id_nocred["cp_api"]["commission_rate"], 0.0)
            self.assertEqual(by_id_nocred["cp_api"]["est_commission_ntd"], 0.0)
            self.assertEqual(by_id_nocred["cp_api"]["theoretical_est_commission_ntd"], 40.0)
            self.assertEqual(
                by_id_nocred["cp_api"]["affiliate_miss_reason"],
                "missing_template:coupang(missing_env:COUPANG_SECRET_KEY)",
            )

            # C) API failure degrades safely without crashing Stage 2
            failing_client = CoupangDeeplinkClient(
                CoupangApiConfig(
                    access_key="fake-ak",
                    secret_key="fake-sk",
                    cache_path=Path(tmp) / "fail_cache.json",
                    min_interval_sec=0.0,
                    max_retries=1,
                    retry_backoff_sec=0.0,
                ),
                urlopen_fn=lambda req, timeout=15.0: (_ for _ in ()).throw(_make_http_error(429, "limit")),
                sleep_fn=lambda _: None,
            )
            res_fail = stage2.score_deals(
                raw_items,
                skip_verify=True,
                aff_cfg=aff_cfg,
                coupang_client=failing_client,
                top_n=10,
            )
            by_id_fail = {it["id"]: it for it in res_fail["items"]}
            self.assertEqual(res_fail["coupang_deeplink_stats"]["status"], "failed")
            self.assertFalse(by_id_fail["cp_api"]["affiliate_applied"])
            self.assertEqual(by_id_fail["cp_api"]["est_commission_ntd"], 0.0)
            self.assertEqual(by_id_fail["cp_api"]["affiliate_miss_reason"], "coupang_deeplink_api_error:http_429")


class TestStage4AndShortenerCompatibility(unittest.TestCase):
    def test_coupang_tracked_hosts_and_stage4_publish_gate_pass(self) -> None:
        self.assertIn("link.coupang.com", ALL_TRACKED_AFFILIATE_HOSTS)
        self.assertIn("coupa.ng", ALL_TRACKED_AFFILIATE_HOSTS)

        self.assertTrue(is_affiliate_url("https://link.coupang.com/a/cB1234"))
        self.assertTrue(is_affiliate_url("https://coupa.ng/cb1234"))
        self.assertEqual(detect_affiliate_key("https://coupa.ng/cb1234"), "coupang")

        # Raw Coupang URLs remain unverified / non-affiliate (must NOT bypass exit 4)
        self.assertFalse(is_affiliate_url("https://tw.coupang.com/products/123456"))
        self.assertFalse(is_affiliate_url("https://www.tw.coupang.com/products/123456"))
        self.assertFalse(is_affiliate_url("https://www.coupang.com/vp/products/123456"))
        self.assertFalse(is_affiliate_url("https://m.coupang.com/vm/products/123456"))
        self.assertTrue(is_coupang_product_url("https://tw.coupang.com/products/123456"))
        self.assertFalse(is_coupang_product_url("https://link.coupang.com/a/cB1234"))
        self.assertFalse(is_coupang_product_url("https://coupa.ng/cb1234"))

        # Stage 4 inspect_affiliate_links & dry-run CLI accept link.coupang.com and coupa.ng
        stage4 = _load_script_module("stage4_coupang_test", "4_publish.py")
        draft_text = (
            "特福 28cm 平底鍋酷澎今天 $699，他站最低(momo) $899，實省 $200。\n"
            "---REPLY---\n"
            "1. 特福平底鍋 https://link.coupang.com/a/cB1234\n"
            "2. 洗衣球箱購 https://coupa.ng/cb5678\n"
            "※ 以上含聯盟分潤連結，價格以結帳頁為準。\n"
        )
        audit = stage4.inspect_affiliate_links([draft_text])
        self.assertEqual(audit["total_urls"], 2)
        self.assertEqual(audit["affiliate_urls_count"], 2)
        self.assertEqual(audit["direct_affiliate_urls_count"], 2)
        self.assertEqual(audit["non_affiliate_urls_count"], 0)

        with tempfile.TemporaryDirectory() as tmp:
            drafts_dir = Path(tmp) / "drafts"
            drafts_dir.mkdir()
            (drafts_dir / "threads.md").write_text(draft_text, encoding="utf-8")
            r_dry = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "4_publish.py"),
                    "--date",
                    "2026-12-30",
                    "--drafts-dir",
                    str(drafts_dir),
                    "--skip-web",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(r_dry.returncode, 0, msg=r_dry.stdout + r_dry.stderr)
            dry_out = json.loads(r_dry.stdout)
            self.assertTrue(dry_out["ok"])
            self.assertTrue(dry_out["dry_run"])
            self.assertEqual(dry_out["affiliate_audit"]["affiliate_urls_count"], 2)
            self.assertEqual(dry_out["affiliate_audit"]["non_affiliate_urls_count"], 0)

    def test_url_shortener_preserves_short_coupang_deeplinks_without_corrupting_or_lengthening(self) -> None:
        class _CountingProvider:
            name = "cloudflare_worker"

            def __init__(self) -> None:
                self.calls: list[str] = []

            def shorten(self, url: str) -> str:
                self.calls.append(url)
                return "https://tw-deal-radar.pages.dev/r/ab12cd"

        with tempfile.TemporaryDirectory() as tmp:
            store = ShortLinkStore(Path(tmp) / "short_links.json")
            prov = _CountingProvider()
            shortener = AffiliateUrlShortener(
                ShortenerConfig(provider="cloudflare_worker", cache_path=store.path, min_length=25),
                provider=prov,
                store=store,
                sleep_fn=lambda _: None,
            )
            samples = [
                "https://coupa.ng/cb1234",
                "https://link.coupang.com/a/cB123456",
                "https://link.coupang.com/a/cB12345678901234567890",  # 49 chars native short link
            ]
            for link in samples:
                res = shortener.shorten_affiliate_url(link)
                self.assertTrue(res.ok)
                self.assertEqual(res.skipped_reason, "already_short_enough")
                self.assertEqual(res.final_url, link)
                self.assertLessEqual(len(res.final_url), len(link))
            self.assertEqual(len(prov.calls), 0)


if __name__ == "__main__":
    unittest.main()
