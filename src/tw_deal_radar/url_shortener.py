"""Pluggable URL shortener for verified affiliate links (0-Token deterministic module).

Security & Reliability Principles:
  1. Affiliate-only gate: NEVER shortens unverified / 0-affiliate URLs, preventing
     accidental bypass of Stage 4's zero-affiliate hard lock (exit 4).
  2. Persistent local audit & cache store (default: data/short_links.json, gitignored):
     Records full `short_url <-> original_affiliate_url` mapping across provider switches
     so Stage 4 can re-verify every short link back to its original affiliate URL.
  3. Validation & fail-safe degradation: Validates every provider response is a clean,
     shorter HTTP(S) URL; retries transient failures; falls back cleanly with explicit
     error details rather than injecting broken links.

Supported providers:
  - none              : Disabled (default; returns original affiliate URL untouched)
  - cloudflare_worker : Self-hosted Cloudflare Pages Function (/api/shorten + /r/<code>)
  - short_io          : Short.io REST API (supports custom domains, permanent links)
  - dub               : Dub.co REST API (supports custom domains, permanent links)
  - tinyurl           : Transitional public API (no key; shared domain carries Meta risk)
  - is_gd             : Transitional public API (no key; higher Meta block risk)
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional, Protocol

from .affiliate import DEFAULT_AFFILIATE_CONFIG_PATH, is_affiliate_url
from .config import PROJECT_ROOT

DEFAULT_SHORT_LINKS_CACHE_PATH = PROJECT_ROOT / "data" / "short_links.json"
DEFAULT_MIN_SHORTEN_LENGTH = 45
# Native platform-issued short affiliate links that should never be double-shortened or lengthened.
NATIVE_SHORT_AFFILIATE_HOSTS: tuple[str, ...] = (
    "s.shopee.tw",
    "shope.ee",
    "link.coupang.com",
    "coupa.ng",
)
NATIVE_SHORT_MAX_LENGTH = 60
SUPPORTED_PROVIDERS: tuple[str, ...] = (
    "none",
    "cloudflare_worker",
    "short_io",
    "dub",
    "tinyurl",
    "is_gd",
)

_URL_RE = re.compile(r"https?://[^\s<>\"'）)」】]+")
_TRAILING_PUNCT = ".,;)"


class ShortenerError(RuntimeError):
    """Raised when a URL shortener provider fails or returns an invalid result."""


class NonAffiliateUrlError(ValueError):
    """Raised when attempting to shorten a URL that is not a verified affiliate link."""


@dataclass(frozen=True)
class ShortenerConfig:
    provider: str = "none"
    endpoint: str = ""
    api_key: str = ""
    domain: str = ""
    cache_path: Path = DEFAULT_SHORT_LINKS_CACHE_PATH
    timeout_sec: float = 12.0
    retries: int = 2
    retry_backoff_sec: float = 0.6
    min_length: int = DEFAULT_MIN_SHORTEN_LENGTH
    enabled_in_stage2: bool = False
    extra_tracked_hosts: tuple[str, ...] = ()


@dataclass(frozen=True)
class ShortenResult:
    ok: bool
    original_url: str
    short_url: str
    final_url: str
    provider: str
    cached: bool = False
    skipped_reason: str = ""
    fallback_used: bool = False
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ShortenerProvider(Protocol):
    name: str

    def shorten(self, url: str) -> str:
        ...


def _clean_url_token(raw: str) -> tuple[str, str]:
    """Split trailing punctuation from a matched URL token."""
    cleaned = raw.rstrip(_TRAILING_PUNCT)
    suffix = raw[len(cleaned):]
    return cleaned, suffix


def validate_short_url(short_url: str, original_url: str) -> str:
    """Validate that a provider returned a clean, well-formed, strictly shorter HTTP(S) URL."""
    candidate = (short_url or "").strip()
    if not candidate:
        raise ShortenerError("短網址服務回傳空字串")
    if any(ch.isspace() for ch in candidate) or "<" in candidate or ">" in candidate:
        raise ShortenerError(f"短網址格式異常（含空白或 HTML）：{candidate[:80]}")
    try:
        parsed = urllib.parse.urlsplit(candidate)
    except ValueError as exc:
        raise ShortenerError(f"短網址無法解析：{candidate[:80]}") from exc
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc or "." not in parsed.netloc:
        raise ShortenerError(f"短網址缺少合法協定或網域：{candidate[:80]}")
    if len(candidate) >= len(original_url):
        raise ShortenerError(
            f"短網址未實際縮短（原長 {len(original_url)} → 回傳 {len(candidate)}）：{candidate}"
        )
    return candidate


# ---------------------------------------------------------------------------
# Persistent Local Cache & Audit Mapping Store
# ---------------------------------------------------------------------------

class ShortLinkStore:
    """Persistent local mapping between shortened URLs and verified original affiliate URLs.

    Layout:
      {
        "version": 1,
        "by_provider": {
          "<provider>": { "<original_url>": "<short_url>" }
        },
        "by_short": {
          "<short_url>": {
            "original_url": "<original_url>",
            "provider": "<provider>",
            "created_at": "2026-12-27T12:00:00",
            "affiliate_verified": true,
            "original_host": "product.mchannles.com"
          }
        }
      }
    """

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else DEFAULT_SHORT_LINKS_CACHE_PATH
        self._data: dict[str, Any] = {"version": 1, "by_provider": {}, "by_short": {}}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return
        by_provider = raw.get("by_provider")
        by_short = raw.get("by_short")
        self._data = {
            "version": 1,
            "by_provider": by_provider if isinstance(by_provider, dict) else {},
            "by_short": by_short if isinstance(by_short, dict) else {},
        }

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_path.replace(self.path)

    def get_cached_short_url(self, provider: str, original_url: str) -> str:
        prov_map = self._data["by_provider"].get(provider)
        if not isinstance(prov_map, dict):
            return ""
        short_url = str(prov_map.get(original_url) or "").strip()
        if not short_url:
            return ""
        rec = self._data["by_short"].get(short_url)
        if isinstance(rec, dict) and rec.get("original_url") == original_url:
            return short_url
        return ""

    def lookup_short_url(self, short_url: str) -> Optional[dict[str, Any]]:
        rec = self._data["by_short"].get((short_url or "").strip())
        return dict(rec) if isinstance(rec, dict) else None

    def resolve_verified_affiliate_short_url(
        self,
        short_url: str,
        *,
        extra_tracked_hosts: tuple[str, ...] = (),
    ) -> Optional[dict[str, Any]]:
        """Resolve a short URL ONLY if it maps to a re-verified affiliate original URL."""
        rec = self.lookup_short_url(short_url)
        if not rec:
            return None
        orig = str(rec.get("original_url") or "").strip()
        if not rec.get("affiliate_verified"):
            return None
        if not is_affiliate_url(orig, extra_hosts=extra_tracked_hosts):
            return None
        return {
            "short_url": (short_url or "").strip(),
            "original_url": orig,
            "provider": str(rec.get("provider") or ""),
            "created_at": str(rec.get("created_at") or ""),
            "original_host": str(rec.get("original_host") or ""),
        }

    def record(
        self,
        *,
        provider: str,
        original_url: str,
        short_url: str,
        extra_tracked_hosts: tuple[str, ...] = (),
    ) -> None:
        if not is_affiliate_url(original_url, extra_hosts=extra_tracked_hosts):
            raise NonAffiliateUrlError(f"拒絕寫入非分潤連結至短網址對照表：{original_url}")
        host = (urllib.parse.urlsplit(original_url).hostname or "").lower()
        self._data["by_provider"].setdefault(provider, {})[original_url] = short_url
        self._data["by_short"][short_url] = {
            "original_url": original_url,
            "provider": provider,
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "affiliate_verified": True,
            "original_host": host,
        }
        self.save()


# ---------------------------------------------------------------------------
# Provider Implementations (Pluggable)
# ---------------------------------------------------------------------------

def _http_request_text(
    req: urllib.request.Request,
    *,
    timeout: float = 12.0,
) -> str:
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace").strip()
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8", errors="replace")[:300]
        raise ShortenerError(f"HTTP {err.code}: {body}") from err
    except urllib.error.URLError as err:
        raise ShortenerError(f"網路連線錯誤：{err.reason}") from err


class NoopShortenerProvider:
    name = "none"

    def shorten(self, url: str) -> str:
        return url


class CloudflareWorkerProvider:
    """Self-hosted Cloudflare Pages Functions / Worker URL shortener (/api/shorten)."""

    name = "cloudflare_worker"

    def __init__(self, endpoint: str, api_key: str, *, timeout_sec: float = 12.0) -> None:
        self.endpoint = (endpoint or "").strip()
        self.api_key = (api_key or "").strip()
        self.timeout_sec = timeout_sec

    def shorten(self, url: str) -> str:
        if not self.endpoint:
            raise ShortenerError("未設定 cloudflare_worker 短網址端點（URL_SHORTENER_ENDPOINT）")
        if not self.api_key:
            raise ShortenerError("未設定 cloudflare_worker API 金鑰（URL_SHORTENER_API_KEY）")
        payload = json.dumps({"url": url}).encode("utf-8")
        req = urllib.request.Request(
            self.endpoint,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "User-Agent": "tw-deal-radar/1.0",
            },
        )
        raw = _http_request_text(req, timeout=self.timeout_sec)
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ShortenerError(f"cloudflare_worker 回傳非 JSON：{raw[:120]}") from exc
        if not isinstance(data, dict) or not data.get("short_url"):
            raise ShortenerError(f"cloudflare_worker 回傳缺少 short_url：{raw[:160]}")
        return str(data["short_url"]).strip()


class ShortIoProvider:
    """Short.io REST API provider (recommended mature hosted API with custom domain)."""

    name = "short_io"
    API_URL = "https://api.short.io/links"

    def __init__(self, api_key: str, domain: str, *, timeout_sec: float = 12.0) -> None:
        self.api_key = (api_key or "").strip()
        self.domain = (domain or "").strip()
        self.timeout_sec = timeout_sec

    def shorten(self, url: str) -> str:
        if not self.api_key or not self.domain:
            raise ShortenerError("未設定 Short.io API 金鑰或自訂網域（SHORT_IO_API_KEY / SHORT_IO_DOMAIN）")
        payload = json.dumps({"originalURL": url, "domain": self.domain}).encode("utf-8")
        req = urllib.request.Request(
            self.API_URL,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": self.api_key,
                "User-Agent": "tw-deal-radar/1.0",
            },
        )
        raw = _http_request_text(req, timeout=self.timeout_sec)
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ShortenerError(f"Short.io 回傳非 JSON：{raw[:120]}") from exc
        short_url = str(data.get("shortURL") or data.get("secureShortURL") or "").strip()
        if not short_url:
            raise ShortenerError(f"Short.io 回傳缺少 shortURL：{raw[:160]}")
        return short_url


class DubProvider:
    """Dub.co REST API provider."""

    name = "dub"
    API_URL = "https://api.dub.co/links"

    def __init__(self, api_key: str, domain: str = "", *, timeout_sec: float = 12.0) -> None:
        self.api_key = (api_key or "").strip()
        self.domain = (domain or "").strip()
        self.timeout_sec = timeout_sec

    def shorten(self, url: str) -> str:
        if not self.api_key:
            raise ShortenerError("未設定 Dub.co API 金鑰（DUB_API_KEY）")
        body: dict[str, Any] = {"url": url}
        if self.domain:
            body["domain"] = self.domain
        payload = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            self.API_URL,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "User-Agent": "tw-deal-radar/1.0",
            },
        )
        raw = _http_request_text(req, timeout=self.timeout_sec)
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ShortenerError(f"Dub.co 回傳非 JSON：{raw[:120]}") from exc
        short_url = str(data.get("shortLink") or "").strip()
        if not short_url:
            raise ShortenerError(f"Dub.co 回傳缺少 shortLink：{raw[:160]}")
        return short_url


class TinyUrlProvider:
    """Transitional public TinyURL endpoint (no API key; shared domain has Meta risk)."""

    name = "tinyurl"
    API_URL = "https://tinyurl.com/api-create.php"

    def __init__(self, *, timeout_sec: float = 12.0) -> None:
        self.timeout_sec = timeout_sec

    def shorten(self, url: str) -> str:
        endpoint = f"{self.API_URL}?url={urllib.parse.quote(url, safe='')}"
        req = urllib.request.Request(endpoint, headers={"User-Agent": "tw-deal-radar/1.0"})
        return _http_request_text(req, timeout=self.timeout_sec)


class IsGdProvider:
    """Transitional public is.gd endpoint (no API key; higher Meta block risk)."""

    name = "is_gd"
    API_URL = "https://is.gd/create.php"

    def __init__(self, *, timeout_sec: float = 12.0) -> None:
        self.timeout_sec = timeout_sec

    def shorten(self, url: str) -> str:
        endpoint = f"{self.API_URL}?format=simple&url={urllib.parse.quote(url, safe='')}"
        req = urllib.request.Request(endpoint, headers={"User-Agent": "tw-deal-radar/1.0"})
        return _http_request_text(req, timeout=self.timeout_sec)


# ---------------------------------------------------------------------------
# Configuration & Orchestrator
# ---------------------------------------------------------------------------

def load_shortener_config(
    *,
    config_path: Optional[Path] = None,
    provider_override: Optional[str] = None,
    cache_path_override: Optional[Path] = None,
) -> ShortenerConfig:
    """Load shortener settings from config/affiliate.json and environment overrides."""
    cfg_path = config_path or DEFAULT_AFFILIATE_CONFIG_PATH
    section: dict[str, Any] = {}
    if cfg_path.exists():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("shortener"), dict):
                section = raw["shortener"]
        except (OSError, json.JSONDecodeError):
            section = {}

    provider = (
        (provider_override or "").strip()
        or os.getenv("URL_SHORTENER_PROVIDER", "").strip()
        or str(section.get("provider") or "none").strip()
    ).lower()
    if provider not in SUPPORTED_PROVIDERS:
        raise ValueError(f"不支援的短網址 provider：{provider}（支援：{', '.join(SUPPORTED_PROVIDERS)}）")

    endpoint = os.getenv("URL_SHORTENER_ENDPOINT", "").strip() or str(section.get("endpoint") or "").strip()

    api_key = ""
    if provider == "short_io":
        api_key = os.getenv("SHORT_IO_API_KEY", "").strip() or os.getenv("URL_SHORTENER_API_KEY", "").strip()
    elif provider == "dub":
        api_key = os.getenv("DUB_API_KEY", "").strip() or os.getenv("URL_SHORTENER_API_KEY", "").strip()
    else:
        api_key = os.getenv("URL_SHORTENER_API_KEY", "").strip()
    if not api_key:
        api_key = str(section.get("api_key") or "").strip()

    domain = ""
    if provider == "short_io":
        domain = os.getenv("SHORT_IO_DOMAIN", "").strip() or os.getenv("URL_SHORTENER_DOMAIN", "").strip()
    elif provider == "dub":
        domain = os.getenv("DUB_DOMAIN", "").strip() or os.getenv("URL_SHORTENER_DOMAIN", "").strip()
    else:
        domain = os.getenv("URL_SHORTENER_DOMAIN", "").strip()
    if not domain:
        domain = str(section.get("domain") or "").strip()

    if cache_path_override is not None:
        cache_path = Path(cache_path_override)
    else:
        raw_cache = os.getenv("URL_SHORTENER_CACHE_PATH", "").strip() or str(section.get("cache_path") or "").strip()
        if raw_cache:
            p = Path(raw_cache)
            cache_path = p if p.is_absolute() else PROJECT_ROOT / p
        else:
            cache_path = DEFAULT_SHORT_LINKS_CACHE_PATH

    def _int_val(env_key: str, cfg_key: str, default: int) -> int:
        raw_v = os.getenv(env_key, "").strip()
        if raw_v:
            try:
                return int(raw_v)
            except ValueError:
                pass
        try:
            return int(section.get(cfg_key, default))
        except (TypeError, ValueError):
            return default

    def _float_val(env_key: str, cfg_key: str, default: float) -> float:
        raw_v = os.getenv(env_key, "").strip()
        if raw_v:
            try:
                return float(raw_v)
            except ValueError:
                pass
        try:
            return float(section.get(cfg_key, default))
        except (TypeError, ValueError):
            return default

    extra_hosts_raw = section.get("extra_tracked_hosts") or []
    extra_hosts = tuple(str(h).strip().lower() for h in extra_hosts_raw if str(h).strip())

    return ShortenerConfig(
        provider=provider,
        endpoint=endpoint,
        api_key=api_key,
        domain=domain,
        cache_path=cache_path,
        timeout_sec=_float_val("URL_SHORTENER_TIMEOUT_SEC", "timeout_sec", 12.0),
        retries=_int_val("URL_SHORTENER_RETRIES", "retries", 2),
        retry_backoff_sec=_float_val("URL_SHORTENER_RETRY_BACKOFF_SEC", "retry_backoff_sec", 0.6),
        min_length=_int_val("URL_SHORTENER_MIN_LENGTH", "min_length", DEFAULT_MIN_SHORTEN_LENGTH),
        enabled_in_stage2=bool(section.get("enabled_in_stage2", False)),
        extra_tracked_hosts=extra_hosts,
    )


def build_provider(cfg: ShortenerConfig) -> ShortenerProvider:
    if cfg.provider == "none":
        return NoopShortenerProvider()
    if cfg.provider == "cloudflare_worker":
        return CloudflareWorkerProvider(cfg.endpoint, cfg.api_key, timeout_sec=cfg.timeout_sec)
    if cfg.provider == "short_io":
        return ShortIoProvider(cfg.api_key, cfg.domain, timeout_sec=cfg.timeout_sec)
    if cfg.provider == "dub":
        return DubProvider(cfg.api_key, cfg.domain, timeout_sec=cfg.timeout_sec)
    if cfg.provider == "tinyurl":
        return TinyUrlProvider(timeout_sec=cfg.timeout_sec)
    if cfg.provider == "is_gd":
        return IsGdProvider(timeout_sec=cfg.timeout_sec)
    raise ValueError(f"不支援的短網址 provider：{cfg.provider}")


class AffiliateUrlShortener:
    """High-level affiliate URL shortener with strict affiliate guard, cache, retry, and fail-safe."""

    def __init__(
        self,
        config: ShortenerConfig,
        *,
        provider: Optional[ShortenerProvider] = None,
        store: Optional[ShortLinkStore] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.config = config
        self.provider = provider or build_provider(config)
        self.store = store or ShortLinkStore(config.cache_path)
        self._sleep = sleep_fn

    def shorten_affiliate_url(
        self,
        url: str,
        *,
        fail_safe: bool = True,
        raise_on_non_affiliate: bool = False,
    ) -> ShortenResult:
        """Shorten a single verified affiliate URL.

        - Non-affiliate URLs are NEVER shortened (raises NonAffiliateUrlError if requested,
          or returns skipped_reason='not_affiliate_url' with final_url=original).
        - Already-verified short URLs in ShortLinkStore are returned idempotently.
        - Already-short affiliate URLs (< min_length, e.g. s.shopee.tw/...) are left untouched.
        """
        raw = (url or "").strip()
        if not raw:
            return ShortenResult(
                ok=False,
                original_url="",
                short_url="",
                final_url="",
                provider=self.provider.name,
                skipped_reason="empty_url",
                error="空網址",
            )

        # 1. If already a verified short link recorded in our local store, keep it idempotently.
        existing_verified = self.store.resolve_verified_affiliate_short_url(
            raw,
            extra_tracked_hosts=self.config.extra_tracked_hosts,
        )
        if existing_verified:
            return ShortenResult(
                ok=True,
                original_url=existing_verified["original_url"],
                short_url=raw,
                final_url=raw,
                provider=existing_verified["provider"] or self.provider.name,
                cached=True,
                skipped_reason="already_shortened_verified",
            )

        # 2. Strict affiliate-only gate: NEVER wrap a 0-affiliate URL.
        if not is_affiliate_url(raw, extra_hosts=self.config.extra_tracked_hosts):
            if raise_on_non_affiliate:
                raise NonAffiliateUrlError(f"拒絕壓縮非分潤連結（避免繞過 0 分潤防護）：{raw}")
            return ShortenResult(
                ok=False,
                original_url=raw,
                short_url="",
                final_url=raw,
                provider=self.provider.name,
                skipped_reason="not_affiliate_url",
                error="非分潤追蹤連結，拒絕壓縮",
            )

        # 3. Provider disabled -> pass through safely.
        if self.provider.name == "none":
            return ShortenResult(
                ok=True,
                original_url=raw,
                short_url="",
                final_url=raw,
                provider="none",
                skipped_reason="provider_disabled",
            )

        # 4. Already short affiliate URL (e.g. https://s.shopee.tw/abcd1234, https://link.coupang.com/a/..., https://coupa.ng/...).
        raw_host = (urllib.parse.urlsplit(raw).hostname or "").lower()
        is_native_short = any(
            raw_host == h or raw_host.endswith("." + h)
            for h in NATIVE_SHORT_AFFILIATE_HOSTS
        )
        if len(raw) <= self.config.min_length or (
            is_native_short and len(raw) <= max(self.config.min_length, NATIVE_SHORT_MAX_LENGTH)
        ):
            return ShortenResult(
                ok=True,
                original_url=raw,
                short_url="",
                final_url=raw,
                provider=self.provider.name,
                skipped_reason="already_short_enough",
            )

        # 5. Cache hit for current provider.
        cached_short = self.store.get_cached_short_url(self.provider.name, raw)
        if cached_short:
            return ShortenResult(
                ok=True,
                original_url=raw,
                short_url=cached_short,
                final_url=cached_short,
                provider=self.provider.name,
                cached=True,
            )

        # 6. Call provider with bounded retries + strict output validation.
        last_error: Optional[Exception] = None
        attempts = max(1, int(self.config.retries) + 1)
        for attempt in range(attempts):
            try:
                candidate = self.provider.shorten(raw)
                short_url = validate_short_url(candidate, raw)
                self.store.record(
                    provider=self.provider.name,
                    original_url=raw,
                    short_url=short_url,
                    extra_tracked_hosts=self.config.extra_tracked_hosts,
                )
                return ShortenResult(
                    ok=True,
                    original_url=raw,
                    short_url=short_url,
                    final_url=short_url,
                    provider=self.provider.name,
                    cached=False,
                )
            except Exception as exc:
                last_error = exc
                if attempt + 1 < attempts and self.config.retry_backoff_sec > 0:
                    self._sleep(self.config.retry_backoff_sec * (attempt + 1))

        err_msg = f"{self.provider.name} 縮網址失敗：{last_error}"
        if not fail_safe:
            raise ShortenerError(err_msg) from last_error
        return ShortenResult(
            ok=False,
            original_url=raw,
            short_url="",
            final_url=raw,
            provider=self.provider.name,
            fallback_used=True,
            error=err_msg,
        )

    def shorten_affiliate_urls_in_text(
        self,
        text: str,
        *,
        fail_safe: bool = True,
    ) -> tuple[str, dict[str, Any]]:
        """Replace only verified affiliate URLs inside text with shortened URLs.

        Non-affiliate URLs are left untouched and explicitly counted in `skipped_non_affiliate`.
        """
        content = text or ""
        records: list[dict[str, Any]] = []
        seen_results: dict[str, ShortenResult] = {}
        stats = {
            "provider": self.provider.name,
            "before_chars": len(content),
            "after_chars": len(content),
            "total_urls_found": 0,
            "shortened_count": 0,
            "cached_count": 0,
            "skipped_short_enough": 0,
            "skipped_non_affiliate": 0,
            "failed_count": 0,
            "links": records,
        }

        def _replace(match: re.Match[str]) -> str:
            token = match.group(0)
            url, suffix = _clean_url_token(token)
            if url not in seen_results:
                res = self.shorten_affiliate_url(url, fail_safe=fail_safe)
                seen_results[url] = res
                stats["total_urls_found"] += 1
                if res.skipped_reason == "not_affiliate_url":
                    stats["skipped_non_affiliate"] += 1
                elif res.skipped_reason in ("already_short_enough", "provider_disabled"):
                    stats["skipped_short_enough"] += 1
                elif res.ok and res.short_url:
                    stats["shortened_count"] += 1
                    if res.cached:
                        stats["cached_count"] += 1
                elif not res.ok:
                    stats["failed_count"] += 1
                records.append(res.to_dict())
            else:
                res = seen_results[url]
            return res.final_url + suffix

        updated = _URL_RE.sub(_replace, content)
        stats["after_chars"] = len(updated)
        return updated, stats
