"""Coupang Partners Deeplink API client (0-Token deterministic module).

Implements Taiwan Coupang Partners Official Deeplink API:
  POST https://api-gateway.tw.coupang.com/v2/providers/affiliate_open_api/apis/openapi/v1/deeplink

Features:
  - Standard CEA HMAC-SHA256 request signing (GMT yyMMddTHHmmssZ, datetime+method+path+query).
  - Batch chunking (default 20 URLs/request) with optional subId.
  - Conservative rate-limit throttling (default >= 1.2s between batch requests, ~50 req/min max).
  - Bounded exponential backoff retries for HTTP 429 and transient 5xx/network errors
    (respecting Retry-After header when provided) with fail-safe degradation.
  - Persistent local cache (default data/coupang_deeplinks.json, gitignored) so repeated URLs
    never hit the API twice.
  - Strict output validation via is_affiliate_url() before accepting any returned shortenUrl.
"""
from __future__ import annotations

import email.utils
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from .affiliate import (
    DEFAULT_AFFILIATE_CONFIG_PATH,
    detect_affiliate_key,
    is_affiliate_url,
)
from .config import (
    COUPANG_DEEPLINK_API_PATH,
    DEFAULT_COUPANG_API_BASE_URL,
    DEFAULT_COUPANG_DEEPLINK_CACHE_PATH,
    PROJECT_ROOT,
    get_coupang_api_env,
)
from .link_guard import is_non_product_ecommerce_url, normalize_url_key

DEFAULT_BATCH_SIZE = 20
DEFAULT_MIN_INTERVAL_SEC = 1.2
DEFAULT_TIMEOUT_SEC = 15.0
DEFAULT_MAX_RETRIES = 3
DEFAULT_RETRY_BACKOFF_SEC = 1.5
DEFAULT_MAX_RETRY_WAIT_SEC = 30.0
RETRYABLE_HTTP_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
AUTH_ERROR_STATUS_CODES: frozenset[int] = frozenset({401, 403})


class CoupangApiError(RuntimeError):
    """Raised internally on Coupang Partners API HTTP/protocol failures."""

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        r_code: Optional[str] = None,
        retries_used: int = 0,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.r_code = r_code
        self.retries_used = retries_used


class CoupangCredentialsMissingError(CoupangApiError):
    """Raised when required Coupang Partners API environment variables are missing."""

    def __init__(self, message: str, *, missing_keys: list[str]) -> None:
        super().__init__(message)
        self.missing_keys = list(missing_keys)


@dataclass(frozen=True)
class CoupangApiConfig:
    access_key: str = ""
    secret_key: str = ""
    sub_id: str = ""
    base_url: str = DEFAULT_COUPANG_API_BASE_URL
    cache_path: Path = DEFAULT_COUPANG_DEEPLINK_CACHE_PATH
    batch_size: int = DEFAULT_BATCH_SIZE
    min_interval_sec: float = DEFAULT_MIN_INTERVAL_SEC
    timeout_sec: float = DEFAULT_TIMEOUT_SEC
    max_retries: int = DEFAULT_MAX_RETRIES
    retry_backoff_sec: float = DEFAULT_RETRY_BACKOFF_SEC
    max_retry_wait_sec: float = DEFAULT_MAX_RETRY_WAIT_SEC

    @property
    def missing_credential_keys(self) -> list[str]:
        missing: list[str] = []
        if not self.access_key:
            missing.append("COUPANG_ACCESS_KEY")
        if not self.secret_key:
            missing.append("COUPANG_SECRET_KEY")
        return missing

    @property
    def is_configured(self) -> bool:
        return bool(self.access_key and self.secret_key)


@dataclass
class DeeplinkBatchResult:
    status: str  # ok | partial | cached_only | no_candidates | missing_credentials | failed
    url_map: dict[str, str]
    item_errors: dict[str, str]
    missing_env_keys: list[str]
    errors: list[str]
    candidate_count: int = 0
    resolved_count: int = 0
    cache_hits: int = 0
    api_fetched: int = 0
    invalid_rejected: int = 0
    failed_count: int = 0
    batches_sent: int = 0
    retries_used: int = 0

    def to_stats_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "candidate_count": self.candidate_count,
            "resolved_count": self.resolved_count,
            "cache_hits": self.cache_hits,
            "api_fetched": self.api_fetched,
            "invalid_rejected": self.invalid_rejected,
            "failed_count": self.failed_count,
            "batches_sent": self.batches_sent,
            "retries_used": self.retries_used,
            "missing_env_keys": list(self.missing_env_keys),
            "errors": list(self.errors),
        }


# ---------------------------------------------------------------------------
# HMAC-SHA256 Signing
# ---------------------------------------------------------------------------

def format_coupang_signed_date(dt: Optional[datetime] = None) -> str:
    """Format a timestamp into Coupang Partners GMT signed-date format: yyMMddTHHmmssZ."""
    if dt is None:
        utc_dt = datetime.now(timezone.utc)
    elif dt.tzinfo is None:
        utc_dt = dt.replace(tzinfo=timezone.utc)
    else:
        utc_dt = dt.astimezone(timezone.utc)
    return utc_dt.strftime("%y%m%dT%H%M%SZ")


def generate_coupang_hmac_signature(
    method: str,
    path: str,
    secret_key: str,
    *,
    query: str = "",
    signed_date: Optional[str] = None,
    dt: Optional[datetime] = None,
) -> tuple[str, str]:
    """Compute (signed_date, hex_signature) for Coupang Partners API.

    Signing string: datetime + method + path + query
      - datetime: GMT yyMMddTHHmmssZ
      - method: uppercase HTTP verb (e.g. POST)
      - path: URL path (e.g. /v2/providers/affiliate_open_api/apis/openapi/v1/deeplink)
      - query: query string without leading '?' (empty string if none)
    """
    if not secret_key:
        raise CoupangCredentialsMissingError(
            "缺少環境變數 COUPANG_SECRET_KEY",
            missing_keys=["COUPANG_SECRET_KEY"],
        )
    clean_path = (path or "").strip()
    clean_query = (query or "").strip().lstrip("?")
    if "?" in clean_path and not clean_query:
        clean_path, clean_query = clean_path.split("?", 1)
    date_str = (signed_date or "").strip() or format_coupang_signed_date(dt)
    method_upper = (method or "GET").strip().upper()
    message = f"{date_str}{method_upper}{clean_path}{clean_query}"
    signature = hmac.new(
        secret_key.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return date_str, signature


def generate_coupang_authorization(
    method: str,
    path: str,
    access_key: str,
    secret_key: str,
    *,
    query: str = "",
    signed_date: Optional[str] = None,
    dt: Optional[datetime] = None,
) -> str:
    """Build the Coupang Partners Authorization header value.

    Format:
      CEA algorithm=HmacSHA256, access-key=<ACCESS_KEY>, signed-date=<DATETIME>, signature=<SIGNATURE>
    """
    missing: list[str] = []
    if not (access_key or "").strip():
        missing.append("COUPANG_ACCESS_KEY")
    if not (secret_key or "").strip():
        missing.append("COUPANG_SECRET_KEY")
    if missing:
        raise CoupangCredentialsMissingError(
            f"缺少環境變數 {', '.join(missing)}",
            missing_keys=missing,
        )
    date_str, signature = generate_coupang_hmac_signature(
        method=method,
        path=path,
        secret_key=secret_key.strip(),
        query=query,
        signed_date=signed_date,
        dt=dt,
    )
    return (
        f"CEA algorithm=HmacSHA256, "
        f"access-key={access_key.strip()}, "
        f"signed-date={date_str}, "
        f"signature={signature}"
    )


# ---------------------------------------------------------------------------
# URL Classification & Config Loader
# ---------------------------------------------------------------------------

def is_coupang_product_url(url: str) -> bool:
    """Return True if url is a raw Coupang single-product URL needing Deeplink conversion."""
    raw = (url or "").strip()
    if not raw:
        return False
    if is_affiliate_url(raw):
        return False
    if is_non_product_ecommerce_url(raw):
        return False
    return detect_affiliate_key(raw) == "coupang"


def load_coupang_api_config(
    *,
    config_path: Optional[Path] = None,
    cache_path_override: Optional[Path] = None,
    batch_size_override: Optional[int] = None,
    min_interval_override: Optional[float] = None,
) -> CoupangApiConfig:
    """Load Coupang Partners Deeplink API configuration from env vars and optional JSON defaults.

    Note: Access Key and Secret Key are ONLY read from environment variables (.env),
    never persisted inside config/affiliate.json.
    """
    cfg_path = config_path or DEFAULT_AFFILIATE_CONFIG_PATH
    section: dict[str, Any] = {}
    if cfg_path.exists():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("coupang_api"), dict):
                section = raw["coupang_api"]
        except (OSError, json.JSONDecodeError):
            section = {}

    env = get_coupang_api_env()
    sub_id = env["sub_id"] or str(section.get("sub_id") or "").strip()
    env_base_url = os.getenv("COUPANG_API_BASE_URL", "").strip()
    base_url = (
        env_base_url
        or str(section.get("base_url") or "").strip()
        or DEFAULT_COUPANG_API_BASE_URL
    ).rstrip("/")

    if cache_path_override is not None:
        cache_path = Path(cache_path_override)
    else:
        raw_cache = (
            os.getenv("COUPANG_DEEPLINK_CACHE_PATH", "").strip()
            or str(section.get("cache_path") or "").strip()
        )
        if raw_cache:
            p = Path(raw_cache)
            cache_path = p if p.is_absolute() else PROJECT_ROOT / p
        else:
            cache_path = DEFAULT_COUPANG_DEEPLINK_CACHE_PATH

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

    batch_size = (
        int(batch_size_override)
        if batch_size_override is not None
        else _int_val("COUPANG_API_BATCH_SIZE", "batch_size", DEFAULT_BATCH_SIZE)
    )
    batch_size = max(1, min(batch_size, 100))

    min_interval = (
        float(min_interval_override)
        if min_interval_override is not None
        else _float_val("COUPANG_API_MIN_INTERVAL_SEC", "min_interval_sec", DEFAULT_MIN_INTERVAL_SEC)
    )
    min_interval = max(0.0, min_interval)

    timeout_sec = max(1.0, _float_val("COUPANG_API_TIMEOUT_SEC", "timeout_sec", DEFAULT_TIMEOUT_SEC))
    max_retries = max(0, _int_val("COUPANG_API_MAX_RETRIES", "max_retries", DEFAULT_MAX_RETRIES))
    retry_backoff_sec = max(0.0, _float_val("COUPANG_API_RETRY_BACKOFF_SEC", "retry_backoff_sec", DEFAULT_RETRY_BACKOFF_SEC))
    max_retry_wait_sec = max(0.0, _float_val("COUPANG_API_MAX_RETRY_WAIT_SEC", "max_retry_wait_sec", DEFAULT_MAX_RETRY_WAIT_SEC))

    return CoupangApiConfig(
        access_key=env["access_key"],
        secret_key=env["secret_key"],
        sub_id=sub_id,
        base_url=base_url,
        cache_path=cache_path,
        batch_size=batch_size,
        min_interval_sec=min_interval,
        timeout_sec=timeout_sec,
        max_retries=max_retries,
        retry_backoff_sec=retry_backoff_sec,
        max_retry_wait_sec=max_retry_wait_sec,
    )


# ---------------------------------------------------------------------------
# Persistent Local Cache (data/coupang_deeplinks.json, gitignored)
# ---------------------------------------------------------------------------

class CoupangDeeplinkCache:
    """Persistent local mapping of Coupang originalUrl -> verified affiliate shortenUrl."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else DEFAULT_COUPANG_DEEPLINK_CACHE_PATH
        self._data: dict[str, Any] = {"version": 1, "entries": {}}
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
        entries = raw.get("entries")
        self._data = {
            "version": 1,
            "entries": entries if isinstance(entries, dict) else {},
        }

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp_path.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_path.replace(self.path)

    def _cache_key(self, url: str) -> str:
        return normalize_url_key(url) or (url or "").strip()

    def get(self, url: str, *, sub_id: Optional[str] = None) -> str:
        """Return verified cached shortenUrl for url, or '' on cache miss / invalid entry."""
        entries = self._data["entries"]
        candidates = [self._cache_key(url), (url or "").strip()]
        for key in candidates:
            if not key:
                continue
            rec = entries.get(key)
            if not isinstance(rec, dict):
                continue
            if sub_id is not None and str(rec.get("sub_id") or "") != sub_id:
                continue
            shorten_url = str(rec.get("shorten_url") or "").strip()
            if shorten_url and is_affiliate_url(shorten_url):
                return shorten_url
        return ""

    def put(
        self,
        original_url: str,
        shorten_url: str,
        *,
        landing_url: str = "",
        sub_id: str = "",
        autosave: bool = False,
    ) -> bool:
        """Store a verified affiliate shortenUrl in cache. Refuses non-affiliate URLs."""
        clean_orig = (original_url or "").strip()
        clean_short = (shorten_url or "").strip()
        if not clean_orig or not clean_short or not is_affiliate_url(clean_short):
            return False
        key = self._cache_key(clean_orig)
        if not key:
            return False
        self._data["entries"][key] = {
            "original_url": clean_orig,
            "shorten_url": clean_short,
            "landing_url": (landing_url or "").strip(),
            "sub_id": (sub_id or "").strip(),
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }
        if autosave:
            self.save()
        return True

    def __len__(self) -> int:
        return len(self._data["entries"])


# ---------------------------------------------------------------------------
# Retry-After Parsing & Batch Deeplink API Client
# ---------------------------------------------------------------------------

def _parse_retry_after_seconds(headers: Any, *, now_utc: Optional[datetime] = None) -> Optional[float]:
    """Parse HTTP Retry-After header (delta-seconds or HTTP-date) into non-negative seconds."""
    if headers is None:
        return None
    raw_val = None
    if hasattr(headers, "get"):
        raw_val = headers.get("Retry-After") or headers.get("retry-after")
    if raw_val is None:
        return None
    text = str(raw_val).strip()
    if not text:
        return None
    try:
        secs = float(text)
        return max(0.0, secs)
    except ValueError:
        pass
    try:
        target_dt = email.utils.parsedate_to_datetime(text)
        if target_dt.tzinfo is None:
            target_dt = target_dt.replace(tzinfo=timezone.utc)
        base_now = now_utc or datetime.now(timezone.utc)
        return max(0.0, (target_dt - base_now).total_seconds())
    except (TypeError, ValueError):
        return None


class CoupangDeeplinkClient:
    """Batch Coupang Partners Deeplink API client with cache, throttling, retry, and fail-safe."""

    def __init__(
        self,
        config: Optional[CoupangApiConfig] = None,
        *,
        cache: Optional[CoupangDeeplinkCache] = None,
        urlopen_fn: Optional[Callable[..., Any]] = None,
        time_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
        now_fn: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self.config = config or load_coupang_api_config()
        self.cache = cache or CoupangDeeplinkCache(self.config.cache_path)
        self._urlopen = urlopen_fn or urllib.request.urlopen
        self._time = time_fn
        self._sleep = sleep_fn
        self._now = now_fn
        self._last_request_at: Optional[float] = None

    def _throttle_if_needed(self) -> None:
        if self._last_request_at is None or self.config.min_interval_sec <= 0:
            return
        elapsed = self._time() - self._last_request_at
        wait = self.config.min_interval_sec - elapsed
        if wait > 0:
            self._sleep(wait)

    def _compute_retry_wait(self, headers: Any, attempt: int) -> float:
        backoff = self.config.retry_backoff_sec * (2 ** attempt)
        retry_after = _parse_retry_after_seconds(headers, now_utc=self._now())
        if retry_after is not None and retry_after > 0:
            wait = max(retry_after, backoff)
        else:
            wait = backoff
        if self.config.max_retry_wait_sec > 0:
            wait = min(wait, self.config.max_retry_wait_sec)
        return max(0.0, wait)

    def _request_batch(self, coupang_urls: list[str]) -> tuple[list[dict[str, Any]], int]:
        """Send one chunked POST request to Coupang Deeplink API with bounded retry/backoff."""
        body_obj: dict[str, Any] = {"coupangUrls": list(coupang_urls)}
        if self.config.sub_id:
            body_obj["subId"] = self.config.sub_id
        payload = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")

        endpoint = f"{self.config.base_url.rstrip('/')}{COUPANG_DEEPLINK_API_PATH}"
        parsed_ep = urllib.parse.urlsplit(endpoint)
        sign_path = parsed_ep.path or COUPANG_DEEPLINK_API_PATH
        sign_query = parsed_ep.query

        retries_used = 0
        max_attempts = max(1, int(self.config.max_retries) + 1)
        last_exc: Optional[Exception] = None

        for attempt in range(max_attempts):
            if attempt == 0:
                self._throttle_if_needed()

            auth_header = generate_coupang_authorization(
                method="POST",
                path=sign_path,
                query=sign_query,
                access_key=self.config.access_key,
                secret_key=self.config.secret_key,
                dt=self._now(),
            )
            req = urllib.request.Request(
                endpoint,
                data=payload,
                method="POST",
                headers={
                    "Content-Type": "application/json;charset=UTF-8",
                    "Accept": "application/json",
                    "Authorization": auth_header,
                    "User-Agent": "tw-deal-radar/1.0",
                },
            )
            self._last_request_at = self._time()
            try:
                with self._urlopen(req, timeout=self.config.timeout_sec) as resp:
                    raw_text = resp.read().decode("utf-8", errors="replace").strip()
            except urllib.error.HTTPError as err:
                try:
                    err_body = err.read().decode("utf-8", errors="replace").strip()[:240]
                except Exception:
                    err_body = ""
                if err.code in RETRYABLE_HTTP_STATUS_CODES and attempt + 1 < max_attempts:
                    wait = self._compute_retry_wait(err.headers, attempt)
                    if wait > 0:
                        self._sleep(wait)
                    retries_used += 1
                    last_exc = err
                    continue
                raise CoupangApiError(
                    f"HTTP {err.code}: {err_body or err.reason}",
                    status_code=err.code,
                    retries_used=retries_used,
                ) from err
            except (urllib.error.URLError, TimeoutError, OSError) as err:
                if attempt + 1 < max_attempts:
                    wait = self._compute_retry_wait(None, attempt)
                    if wait > 0:
                        self._sleep(wait)
                    retries_used += 1
                    last_exc = err
                    continue
                reason = getattr(err, "reason", err)
                raise CoupangApiError(f"網路連線錯誤：{reason}", retries_used=retries_used) from err

            try:
                doc = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                raise CoupangApiError(f"Coupang API 回傳非 JSON：{raw_text[:160]}") from exc

            if not isinstance(doc, dict):
                raise CoupangApiError("Coupang API 回傳格式異常（預期 JSON 物件）")

            r_code = doc.get("rCode")
            if r_code is not None and str(r_code).strip() != "0":
                r_msg = str(doc.get("rMessage") or "").strip()
                raise CoupangApiError(
                    f"Coupang API 錯誤 rCode={r_code}: {r_msg}",
                    r_code=str(r_code),
                )

            data = doc.get("data")
            if not isinstance(data, list):
                raise CoupangApiError("Coupang API 回傳缺少 data 陣列")
            return [row for row in data if isinstance(row, dict)], retries_used

        raise CoupangApiError(f"Coupang API 重試耗盡：{last_exc}")

    def convert_urls(self, urls: Iterable[str]) -> DeeplinkBatchResult:
        """Batch-convert Coupang product URLs into verified affiliate shortenUrls.

        Safe degradation: NEVER raises on network, HTTP, rate-limit, or missing-credential errors.
        """
        # 1. Deduplicate valid Coupang product URLs by normalized key while preserving original raw URLs.
        canonical_by_key: dict[str, str] = {}
        raw_variants_by_key: dict[str, list[str]] = {}
        for u in urls:
            raw = (u or "").strip()
            if not is_coupang_product_url(raw):
                continue
            key = normalize_url_key(raw) or raw
            if key not in canonical_by_key:
                canonical_by_key[key] = raw
                raw_variants_by_key[key] = [raw]
            elif raw not in raw_variants_by_key[key]:
                raw_variants_by_key[key].append(raw)

        candidate_count = len(canonical_by_key)
        if candidate_count == 0:
            return DeeplinkBatchResult(
                status="no_candidates",
                url_map={},
                item_errors={},
                missing_env_keys=[],
                errors=[],
                candidate_count=0,
            )

        # 2. Check credentials upfront (never leak key values).
        missing_keys = self.config.missing_credential_keys
        if missing_keys:
            return DeeplinkBatchResult(
                status="missing_credentials",
                url_map={},
                item_errors={},
                missing_env_keys=missing_keys,
                errors=[f"缺少環境變數 {', '.join(missing_keys)}"],
                candidate_count=candidate_count,
                failed_count=candidate_count,
            )

        # 3. Check persistent local cache before issuing any API calls.
        url_map: dict[str, str] = {}
        item_errors: dict[str, str] = {}
        errors: list[str] = []
        pending: list[tuple[str, str]] = []
        cache_hits = 0

        for key, raw in canonical_by_key.items():
            cached_short = self.cache.get(raw, sub_id=self.config.sub_id)
            if cached_short:
                url_map[key] = cached_short
                for variant in raw_variants_by_key[key]:
                    url_map[variant] = cached_short
                cache_hits += 1
            else:
                pending.append((key, raw))

        if not pending:
            return DeeplinkBatchResult(
                status="cached_only",
                url_map=url_map,
                item_errors={},
                missing_env_keys=[],
                errors=[],
                candidate_count=candidate_count,
                resolved_count=cache_hits,
                cache_hits=cache_hits,
            )

        # 4. Chunk pending URLs and call Deeplink API with conservative throttling.
        api_fetched = 0
        invalid_rejected = 0
        failed_count = 0
        batches_sent = 0
        retries_used = 0
        auth_aborted_reason = ""
        batch_size = max(1, int(self.config.batch_size))

        for start in range(0, len(pending), batch_size):
            chunk = pending[start : start + batch_size]
            if auth_aborted_reason:
                for key, _ in chunk:
                    item_errors[key] = auth_aborted_reason
                    failed_count += 1
                continue

            chunk_raw_urls = [raw for _, raw in chunk]
            batches_sent += 1
            try:
                rows, batch_retries = self._request_batch(chunk_raw_urls)
                retries_used += batch_retries
            except CoupangApiError as exc:
                retries_used += exc.retries_used
                err_text = str(exc)
                errors.append(err_text)
                short_reason = (
                    f"http_{exc.status_code}"
                    if exc.status_code is not None
                    else (f"rcode_{exc.r_code}" if exc.r_code is not None else "request_failed")
                )
                for key, _ in chunk:
                    item_errors[key] = short_reason
                    failed_count += 1
                if exc.status_code in AUTH_ERROR_STATUS_CODES:
                    auth_aborted_reason = short_reason
                continue

            # Index response records by both exact originalUrl and normalized key.
            by_exact: dict[str, dict[str, Any]] = {}
            by_norm: dict[str, dict[str, Any]] = {}
            for row in rows:
                orig = str(row.get("originalUrl") or "").strip()
                if not orig:
                    continue
                by_exact[orig] = row
                nk = normalize_url_key(orig)
                if nk:
                    by_norm[nk] = row

            for key, raw in chunk:
                rec = by_exact.get(raw) or by_norm.get(key)
                if rec is None:
                    item_errors[key] = "missing_in_response"
                    failed_count += 1
                    continue
                shorten_url = str(rec.get("shortenUrl") or "").strip()
                landing_url = str(rec.get("landingUrl") or "").strip()
                if not shorten_url:
                    item_errors[key] = "empty_shorten_url"
                    failed_count += 1
                    continue
                if not is_affiliate_url(shorten_url):
                    item_errors[key] = "invalid_affiliate_url"
                    invalid_rejected += 1
                    failed_count += 1
                    continue

                url_map[key] = shorten_url
                for variant in raw_variants_by_key[key]:
                    url_map[variant] = shorten_url
                self.cache.put(
                    raw,
                    shorten_url,
                    landing_url=landing_url,
                    sub_id=self.config.sub_id,
                    autosave=False,
                )
                api_fetched += 1

        if api_fetched > 0:
            self.cache.save()

        resolved_count = cache_hits + api_fetched
        if failed_count == 0 and resolved_count > 0:
            status = "ok"
        elif resolved_count > 0:
            status = "partial"
        else:
            status = "failed"

        return DeeplinkBatchResult(
            status=status,
            url_map=url_map,
            item_errors=item_errors,
            missing_env_keys=[],
            errors=errors,
            candidate_count=candidate_count,
            resolved_count=resolved_count,
            cache_hits=cache_hits,
            api_fetched=api_fetched,
            invalid_rejected=invalid_rejected,
            failed_count=failed_count,
            batches_sent=batches_sent,
            retries_used=retries_used,
        )
