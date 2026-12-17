"""Probabilistic unmatched retry scheduling and priority-queue batch selection."""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime, timedelta

from good_old_finder.models import UnmatchedGogData, parse_iso_utc, utc_now_iso

RETRY_MIN_WEEKS: float = 1.0
RETRY_MAX_WEEKS: float = 50.0
RETRY_GROWTH_BASE: float = 2.0
RETRY_MIN_COOLDOWN_DAYS: float = 6.0
DEFAULT_RETRY_BATCH_SIZE: int = 100


def sample_retry_wait_weeks(
    check_count: int,
    *,
    rng: random.Random | None = None,
    min_weeks: float = RETRY_MIN_WEEKS,
    max_weeks: float = RETRY_MAX_WEEKS,
    growth_base: float = RETRY_GROWTH_BASE,
) -> float:
    """Sample wait duration in weeks from a shifted exponential distribution capped at `max_weeks`.

    Formula (for 1-indexed ``check_count``):
        wait_weeks = min(max_weeks, min_weeks + Exp(mean = growth_base ** (check_count - 1)))
    """
    if min_weeks < 0.0:
        raise ValueError("min_weeks must be >= 0")
    if max_weeks < min_weeks:
        raise ValueError("max_weeks must be >= min_weeks")
    if growth_base <= 0.0:
        raise ValueError("growth_base must be > 0")

    effective_count = max(1, check_count)
    # 1.0 - random() maps [0.0, 1.0) -> (0.0, 1.0], preventing math.log(0).
    u = 1.0 - (rng.random() if rng is not None else random.random())
    if u >= 1.0:
        return min(max_weeks, min_weeks)

    try:
        mean_extra_weeks = growth_base ** (effective_count - 1)
    except OverflowError:
        return max_weeks

    extra_weeks = -math.log(u) * mean_extra_weeks
    return min(max_weeks, min_weeks + extra_weeks)


def compute_next_check_at(
    check_count: int,
    checked_at: datetime | None = None,
    *,
    rng: random.Random | None = None,
    min_weeks: float = RETRY_MIN_WEEKS,
    max_weeks: float = RETRY_MAX_WEEKS,
    growth_base: float = RETRY_GROWTH_BASE,
) -> str:
    """Compute UTC ISO-8601 `next_check_at` timestamp using probabilistic exponential backoff."""
    base = (checked_at or datetime.now(UTC)).astimezone(UTC)
    wait_weeks = sample_retry_wait_weeks(
        check_count,
        rng=rng,
        min_weeks=min_weeks,
        max_weeks=max_weeks,
        growth_base=growth_base,
    )
    return utc_now_iso(base + timedelta(weeks=wait_weeks))


def select_unmatched_retry_batch(
    unmatched: UnmatchedGogData,
    now: datetime,
    *,
    batch_size: int = DEFAULT_RETRY_BATCH_SIZE,
    exclude_ids: set[str] | None = None,
    min_cooldown_days: float = RETRY_MIN_COOLDOWN_DAYS,
    fill_beyond_cooldown: bool = False,
) -> list[str]:
    """Select up to `batch_size` most urgent unmatched GOG IDs ordered by `next_check_at ASC`.

    Primary eligible entries satisfy either:
    - ``last_checked_at <= now - min_cooldown_days`` (avoids same-week double-checks), or
    - ``next_check_at <= now`` (explicitly due now, such as entries queued by ``sync-missing``).

    Overdue entries naturally sort first; remaining slots up to ``batch_size`` are smoothly filled
    with the next soonest entries. When ``fill_beyond_cooldown=True`` and fewer than
    ``batch_size`` primary-eligible entries exist, remaining slots are topped up from the rest of
    ``unmatched.entries`` ordered by ``next_check_at ASC`` (still excluding ``exclude_ids``) so
    the requested batch size is always fulfilled whenever enough unmatched entries exist.
    """
    if batch_size < 0:
        raise ValueError("batch_size must be >= 0")
    if min_cooldown_days < 0.0:
        raise ValueError("min_cooldown_days must be >= 0")
    if batch_size == 0 or not unmatched.entries:
        return []

    ref_now = now.astimezone(UTC)
    cooldown_cutoff = ref_now - timedelta(days=min_cooldown_days)
    excluded = exclude_ids or set()

    eligible: list[tuple[datetime, datetime, int, str]] = []
    deferred: list[tuple[datetime, datetime, int, str]] = []
    for gog_id, entry in unmatched.entries.items():
        if gog_id in excluded:
            continue
        last_checked = parse_iso_utc(entry.last_checked_at)
        next_check = parse_iso_utc(entry.next_check_at)
        row = (next_check, last_checked, entry.check_count, gog_id)
        if last_checked <= cooldown_cutoff or next_check <= ref_now:
            eligible.append(row)
        elif fill_beyond_cooldown:
            deferred.append(row)

    eligible.sort()
    selected = [gog_id for _, _, _, gog_id in eligible[:batch_size]]
    if fill_beyond_cooldown and len(selected) < batch_size and deferred:
        deferred.sort()
        remaining = batch_size - len(selected)
        selected.extend(gog_id for _, _, _, gog_id in deferred[:remaining])
    return selected
