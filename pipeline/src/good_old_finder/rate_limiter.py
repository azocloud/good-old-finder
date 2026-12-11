"""Per-host polite rate limiting and exponential-backoff HTTP client."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import httpx

RetryCallback = Callable[[str, int, float, int, int], None]

DEFAULT_HOST_INTERVALS: dict[str, float] = {
    "store.steampowered.com": 1.5,
    "catalog.gog.com": 0.5,
    "api.gog.com": 0.5,
}
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
USER_AGENT = "GoodOldFinder/0.1 (+https://github.com/azocloud/good-old-finder)"


def parse_retry_after(header_value: str | None, now: datetime | None = None) -> float | None:
    """Parse an HTTP Retry-After header (seconds or HTTP-date) into delay seconds."""
    if not header_value:
        return None
    text = header_value.strip()
    try:
        seconds = float(text)
        return max(0.0, seconds)
    except ValueError:
        pass
    try:
        target = parsedate_to_datetime(text)
        if target.tzinfo is None:
            target = target.replace(tzinfo=UTC)
        ref = now or datetime.now(UTC)
        return max(0.0, (target - ref).total_seconds())
    except (TypeError, ValueError):
        return None


class PerHostRateLimiter:
    """Enforces minimum per-host intervals between outbound requests."""

    def __init__(
        self,
        host_intervals: dict[str, float] | None = None,
        default_interval: float = 0.5,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._intervals = dict(DEFAULT_HOST_INTERVALS)
        if host_intervals:
            self._intervals.update(host_intervals)
        self._default_interval = default_interval
        self._clock = clock
        self._sleep = sleep_fn
        self._last_request_at: dict[str, float] = {}

    def interval_for(self, host: str) -> float:
        """Return the minimum interval in seconds for the given hostname."""
        host_lower = host.lower()
        if host_lower in self._intervals:
            return self._intervals[host_lower]
        if "steampowered.com" in host_lower:
            return self._intervals.get("store.steampowered.com", 1.5)
        if "gog.com" in host_lower or "gog-statics.com" in host_lower:
            return 0.5
        return self._default_interval

    def wait_for(self, url: str) -> float:
        """Sleep if needed to satisfy the minimum interval for the URL's host."""
        host = urlparse(url).netloc.lower()
        interval = self.interval_for(host)
        now = self._clock()
        last = self._last_request_at.get(host)
        slept = 0.0
        if last is not None and interval > 0:
            remaining = interval - (now - last)
            if remaining > 0:
                self._sleep(remaining)
                slept = remaining
                now = self._clock()
        self._last_request_at[host] = now
        return slept


class PoliteHttpClient:
    """HTTP GET wrapper combining per-host rate limiting with 429/5xx retries."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        rate_limiter: PerHostRateLimiter | None = None,
        max_retries: int = 3,
        base_backoff: float = 1.0,
        max_backoff: float = 60.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        timeout: float = 20.0,
        on_retry: RetryCallback | None = None,
    ) -> None:
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=timeout,
            headers={"User-Agent": USER_AGENT},
            follow_redirects=True,
        )
        self._limiter = rate_limiter or PerHostRateLimiter(sleep_fn=sleep_fn)
        self._max_retries = max_retries
        self._base_backoff = base_backoff
        self._max_backoff = max_backoff
        self._sleep = sleep_fn
        self._on_retry = on_retry

    def close(self) -> None:
        """Close the underlying httpx.Client if owned by this instance."""
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> PoliteHttpClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def get(self, url: str, params: dict[str, str | int] | None = None) -> httpx.Response:
        """Issue a rate-limited GET request, retrying on 429/5xx and transport errors."""
        last_error: Exception | None = None
        host = urlparse(url).netloc.lower()
        for attempt in range(self._max_retries + 1):
            self._limiter.wait_for(url)
            try:
                response = self._client.get(url, params=params)
            except httpx.RequestError as exc:
                last_error = exc
                if attempt >= self._max_retries:
                    raise
                delay = min(self._max_backoff, self._base_backoff * (2**attempt))
                if self._on_retry is not None:
                    self._on_retry(host, 0, delay, attempt + 1, self._max_retries)
                self._sleep(delay)
                continue

            if response.status_code not in RETRYABLE_STATUS_CODES:
                response.raise_for_status()
                return response

            if attempt >= self._max_retries:
                response.raise_for_status()

            retry_after = parse_retry_after(response.headers.get("Retry-After"))
            backoff = min(self._max_backoff, self._base_backoff * (2**attempt))
            delay = min(self._max_backoff, retry_after if retry_after is not None else backoff)
            if self._on_retry is not None:
                self._on_retry(
                    host, response.status_code, delay, attempt + 1, self._max_retries
                )
            self._sleep(delay)

        assert last_error is not None
        raise last_error
