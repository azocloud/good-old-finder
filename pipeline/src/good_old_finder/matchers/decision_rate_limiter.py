"""Per-run rate limiter (RPM, TPM, RPD) for REST API decision model providers."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass


class DecisionQuotaExhaustedError(RuntimeError):
    """Raised when a REST decision model hits its configured per-run RPD limit."""

    def __init__(
        self,
        *,
        requests_used: int,
        rpd_limit: int,
        model_name: str,
    ) -> None:
        self.requests_used = requests_used
        self.rpd_limit = rpd_limit
        self.model_name = model_name
        super().__init__(
            f"Decision API per-run RPD limit reached "
            f"({requests_used}/{rpd_limit} requests for {model_name}). "
            "Checkpoints are preserved; re-run in the next quota window to continue."
        )


@dataclass(frozen=True)
class DecisionRateLimitConfig:
    """Rate limit ceilings for REST API decision providers (`None` or `0` disables a cap)."""

    rpm: int | None = None
    tpm: int | None = None
    rpd: int | None = None


def _normalize_limit(name: str, value: int | None) -> int | None:
    if value is None:
        return None
    if value < 0:
        raise ValueError(f"{name} must be >= 0 (got {value})")
    return None if value == 0 else value


class DecisionRateLimiter:
    """Enforces per-run RPD, rolling-minute RPM, and response-tracked rolling-minute TPM."""

    def __init__(
        self,
        *,
        rpm: int | None = None,
        tpm: int | None = None,
        rpd: int | None = None,
        model_name: str = "decision-api",
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
        on_wait: Callable[[str], None] | None = None,
    ) -> None:
        if window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")
        self.rpm = _normalize_limit("rpm", rpm)
        self.tpm = _normalize_limit("tpm", tpm)
        self.rpd = _normalize_limit("rpd", rpd)
        self.model_name = model_name
        self._window_seconds = window_seconds
        self._clock = clock
        self._sleep = sleep_fn
        self._on_wait = on_wait

        self.requests_used: int = 0
        self.total_tokens_used: int = 0
        self._last_request_tokens: int = 0
        self._request_times: deque[float] = deque()
        self._token_events: deque[tuple[float, int]] = deque()

    def _prune(self, now: float) -> None:
        cutoff = now - self._window_seconds
        while self._request_times and self._request_times[0] <= cutoff:
            self._request_times.popleft()
        while self._token_events and self._token_events[0][0] <= cutoff:
            self._token_events.popleft()

    def _compute_wait(self, now: float) -> tuple[float, list[str]]:
        self._prune(now)
        reasons: list[str] = []
        rpm_wait = 0.0
        if self.rpm is not None and len(self._request_times) >= self.rpm:
            rpm_wait = max(0.0, (self._request_times[0] + self._window_seconds) - now)
            if rpm_wait > 0:
                reasons.append(f"RPM {self.rpm}")

        tpm_wait = 0.0
        if self.tpm is not None and self._token_events:
            used_tokens = sum(tok for _, tok in self._token_events)
            projected = used_tokens + self._last_request_tokens
            excess = projected - self.tpm
            if excess > 0:
                freed = 0
                expire_at = self._token_events[0][0] + self._window_seconds
                for ts, tok in self._token_events:
                    freed += tok
                    expire_at = ts + self._window_seconds
                    if freed >= excess:
                        break
                tpm_wait = max(0.0, expire_at - now)
                if tpm_wait > 0:
                    reasons.append(f"TPM {self.tpm:,}")

        return max(rpm_wait, tpm_wait), reasons

    def acquire(self) -> float:
        """Reserve one request slot, sleeping for RPM/TPM windows or raising on RPD exhaustion."""
        if self.rpd is not None and self.requests_used >= self.rpd:
            raise DecisionQuotaExhaustedError(
                requests_used=self.requests_used,
                rpd_limit=self.rpd,
                model_name=self.model_name,
            )

        total_slept = 0.0
        while True:
            now = self._clock()
            wait_seconds, reasons = self._compute_wait(now)
            if wait_seconds <= 0:
                break
            if self._on_wait is not None:
                reason_str = "/".join(reasons) if reasons else "rate limit"
                self._on_wait(
                    f"Decision API {reason_str} ceiling reached for {self.model_name}; "
                    f"waiting {wait_seconds:.1f}s..."
                )
            self._sleep(wait_seconds)
            total_slept += wait_seconds
            after = self._clock()
            if after <= now:
                # Defensive guard for non-advancing custom clocks in tests.
                break

        self._request_times.append(self._clock())
        self.requests_used += 1
        return total_slept

    def record_tokens(self, total_tokens: int | None) -> None:
        """Record actual token count returned by the provider for rolling TPM tracking."""
        if total_tokens is None or total_tokens <= 0:
            return
        self.total_tokens_used += total_tokens
        self._last_request_tokens = total_tokens
        self._token_events.append((self._clock(), total_tokens))
