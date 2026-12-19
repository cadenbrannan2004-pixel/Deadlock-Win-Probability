"""One cached, retrying, rate-limited httpx client for api.deadlock-api.com."""

import hashlib
import json
import logging
import math
import os
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx

from soulledger import config

DEFAULT_TTL_S = 3600.0
RETRY_STATUSES = {429, 500, 502, 503, 504}
_MISS = object()
logger = logging.getLogger(__name__)


class DeadlockAPIError(Exception):
    def __init__(
        self, message: str, *, status_code: int | None = None, url: str | None = None
    ):
        super().__init__(message)
        self.status_code = status_code
        self.url = url


class RateLimitError(DeadlockAPIError):
    def __init__(self, message: str, *, retry_after: float | None = None, **kwargs):
        super().__init__(message, **kwargs)
        self.retry_after = retry_after


def canonical_params(params: dict[str, Any] | None) -> list[tuple[str, str]]:
    """Drop None values, expand lists, stringify (bools as true/false) and sort."""
    pairs = []
    for key, value in (params or {}).items():
        for v in value if isinstance(value, (list, tuple)) else [value]:
            if v is not None:
                pairs.append((key, str(v).lower() if isinstance(v, bool) else str(v)))
    return sorted(pairs)


def split_request(
    path: str, params: dict[str, Any] | None
) -> tuple[str, list[tuple[str, str]]]:
    """Normalize a path and merge any query string in it with params, sorted."""
    split = urlsplit(path)
    query = parse_qsl(split.query, keep_blank_values=True) + canonical_params(params)
    return "/" + split.path.lstrip("/"), sorted(query)


def parse_retry_after(value: str | None, now: float) -> float | None:
    """Seconds to wait from a Retry-After header (delay seconds or an HTTP date)."""
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            dt = parsedate_to_datetime(value)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            seconds = dt.timestamp() - now
        except (TypeError, ValueError, OverflowError, OSError):
            return None
    return max(0.0, seconds) if math.isfinite(seconds) else None


class DeadlockAPIClient:
    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        cache_dir: Path | None = None,
        timeout: float = 30.0,
        max_retries: int = 3,
        backoff_base_s: float = 0.5,
        max_backoff_s: float = 60.0,
        min_interval_s: float = 0.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
    ):
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        api_key = (api_key if api_key is not None else config.API_KEY or "").strip()
        self.base_url = (base_url or config.API_BASE_URL).rstrip("/")
        self.cache_dir = Path(cache_dir or config.CACHE_DIR)
        self.max_retries = max_retries
        self.backoff_base_s = backoff_base_s
        self.max_backoff_s = max_backoff_s
        self.min_interval_s = min_interval_s
        self._timeout = timeout
        self._sleep = sleep
        self._clock = clock
        self._last_request: float | None = None
        # The key only ever travels in this header: never in URLs, cache keys or cache files.
        self._http = httpx.Client(
            base_url=self.base_url,
            headers={"X-API-KEY": api_key} if api_key else {},
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )

    def __enter__(self) -> "DeadlockAPIClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    # --- cache ---

    @staticmethod
    def _request_id(path: str, query: list[tuple[str, str]]) -> str:
        return f"{path}?{urlencode(query)}" if query else path

    def _cache_path(self, request_id: str) -> Path:
        key = f"GET {self.base_url}{request_id}".encode()
        return self.cache_dir / f"{hashlib.sha256(key).hexdigest()}.json"

    def _read_cache(self, path: Path, ttl_s: float | None) -> tuple[Any, bool]:
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            fresh = ttl_s is None or self._clock() - entry["cached_at"] < ttl_s
            return entry["data"], fresh
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            return _MISS, False  # missing or corrupt: refetch

    def _write_cache(
        self, path: Path, request_id: str, response: httpx.Response, data: Any
    ):
        entry = {
            "cached_at": self._clock(),
            "status_code": response.status_code,
            "url": request_id,
            "etag": response.headers.get("etag"),
            "data": data,
        }
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.cache_dir, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(entry, f)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    # --- requests ---

    def _pace(self) -> None:
        if self.min_interval_s > 0 and self._last_request is not None:
            wait = self._last_request + self.min_interval_s - self._clock()
            if wait > 0:
                self._sleep(wait)
        self._last_request = self._clock()

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        delay = (
            retry_after if retry_after is not None else self.backoff_base_s * 2**attempt
        )
        return min(max(0.0, delay), self.max_backoff_s)

    def _error(self, response: httpx.Response) -> DeadlockAPIError:
        status, url = response.status_code, str(response.request.url)
        msg = f"GET {url} returned {status}: {response.text[:200]}"
        if status == 429:
            retry_after = parse_retry_after(
                response.headers.get("retry-after"), self._clock()
            )
            return RateLimitError(
                msg, retry_after=retry_after, status_code=status, url=url
            )
        return DeadlockAPIError(msg, status_code=status, url=url)

    def _get(self, path: str, query: list[tuple[str, str]]) -> httpx.Response:
        for attempt in range(self.max_retries + 1):
            last = attempt == self.max_retries
            self._pace()
            try:
                response = self._http.get(path, params=query)
            except httpx.TransportError as exc:
                if last:
                    url = f"{self.base_url}{self._request_id(path, query)}"
                    raise DeadlockAPIError(
                        f"GET {url} failed: {exc!r}", url=url
                    ) from exc
                self._sleep(self._backoff(attempt, None))
                continue
            if response.status_code < 400:
                return response
            if response.status_code in RETRY_STATUSES and not last:
                retry_after = parse_retry_after(
                    response.headers.get("retry-after"), self._clock()
                )
                response.close()
                self._sleep(self._backoff(attempt, retry_after))
                continue
            raise self._error(response)
        raise AssertionError("unreachable")

    def get_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        ttl_s: float | None = DEFAULT_TTL_S,
        use_cache: bool = True,
        parse: Callable[[Any], Any] = lambda data: data,
        force_refresh: bool = False,
        stale_if_error: bool = False,
    ) -> Any:
        """GET a JSON endpoint.

        ttl_s=None never expires; ttl_s <= 0 or use_cache=False skips the cache.
        parse runs on cache hits and before writes. Raise ValueError for invalid data.
        force_refresh bypasses freshness. stale_if_error allows a validated fallback.
        """
        path, query = split_request(path, params)
        request_id = self._request_id(path, query)
        cache_path = self._cache_path(request_id)
        cached = use_cache and (ttl_s is None or ttl_s > 0)
        previous = _MISS
        if cached:
            previous, fresh = self._read_cache(cache_path, ttl_s)
            if fresh and not force_refresh:
                try:
                    return parse(previous)
                except ValueError as exc:
                    logger.warning("Ignoring invalid cache for %s: %s", path, exc)
                    previous = _MISS

        try:
            response, data = self._fetch_json(path, query)
            result = parse(data)
            if cached:
                self._write_cache(cache_path, request_id, response, data)
            return result
        except (DeadlockAPIError, OSError, ValueError) as exc:
            if not stale_if_error or previous is _MISS:
                raise
            fallback = parse(previous)
            logger.warning("Refresh failed for %s, using cached data: %s", path, exc)
            return fallback

    def _fetch_json(
        self, path: str, query: list[tuple[str, str]]
    ) -> tuple[httpx.Response, Any]:
        try:
            response = self._get(path, query)
        except httpx.RequestError as exc:
            # Non-transport failures such as malformed content encoding.
            raise DeadlockAPIError(f"GET {path} failed: {exc}") from exc
        try:
            return response, response.json()
        except (ValueError, RecursionError) as exc:
            raise DeadlockAPIError(
                f"GET {response.request.url} did not return JSON",
                status_code=response.status_code,
                url=str(response.request.url),
            ) from exc

    @contextmanager
    def stream(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | httpx.Timeout | None = None,
    ) -> Iterator[httpx.Response]:
        """Open an uncached streaming GET (e.g. the live SSE query).

        No retries: callers reconnect. The default timeout keeps the client's connect,
        write and pool limits but never times out waiting for the next chunk.
        """
        if timeout is None:
            timeout = httpx.Timeout(self._timeout, read=None)
        path, query = split_request(path, params)
        url = f"{self.base_url}{self._request_id(path, query)}"
        self._pace()
        try:
            with self._http.stream(
                "GET", path, params=query, headers=headers, timeout=timeout
            ) as r:
                if r.status_code >= 400:
                    r.read()
                    raise self._error(r)
                yield r
        except httpx.TransportError as exc:
            raise DeadlockAPIError(
                f"GET {url} stream failed: {exc!r}", url=url
            ) from exc
