"""Unit tests for atomic storage, dynamic retry scheduling, overrides, and forbidden keys."""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from good_old_finder.models import (
    ExcludeReason,
    ForceMatchEntry,
    GogCatalogCacheData,
    GogCatalogGameEntry,
    ManualOverridesData,
    SteamToGogData,
    SteamToGogEntry,
    UnmatchedGogData,
    UnmatchedGogEntry,
    utc_now_iso,
)
from good_old_finder.storage.store import (
    DEFAULT_RETRY_BATCH_SIZE,
    RETRY_GROWTH_BASE,
    RETRY_MAX_WEEKS,
    RETRY_MIN_COOLDOWN_DAYS,
    RETRY_MIN_WEEKS,
    ForbiddenMetadataError,
    apply_overrides_and_build_output,
    apply_overrides_and_build_outputs,
    assert_no_forbidden_keys,
    compute_next_check_at,
    load_json_model,
    parse_iso_utc,
    sample_retry_wait_weeks,
    save_json_atomic,
    select_unmatched_retry_batch,
)


class _ConstantRng(random.Random):
    def __init__(self, value: float) -> None:
        super().__init__()
        self._value = value

    def random(self) -> float:
        return self._value


def test_probabilistic_retry_schedule_formula_and_bounds() -> None:
    assert RETRY_MIN_WEEKS == 1.0
    assert RETRY_MAX_WEEKS == 50.0
    assert RETRY_GROWTH_BASE == 2.0
    assert RETRY_MIN_COOLDOWN_DAYS == 6.0
    assert DEFAULT_RETRY_BATCH_SIZE == 100

    # Exact formula check: wait = min(50, 1 + -ln(1 - r) * 2^(c - 1))
    r = 0.5
    for check_count in range(1, 9):
        expected = min(50.0, 1.0 + (-math.log(1.0 - r)) * (2.0 ** (check_count - 1)))
        actual = sample_retry_wait_weeks(check_count, rng=_ConstantRng(r))
        assert actual == pytest.approx(expected)

    # Boundary r=0.0 -> u=1.0 -> min_weeks (1.0), even for huge check_count (no 0 * inf NaN)
    assert sample_retry_wait_weeks(1, rng=_ConstantRng(0.0)) == 1.0
    assert sample_retry_wait_weeks(5000, rng=_ConstantRng(0.0)) == 1.0

    # Huge check_count with r > 0 hits max_weeks cap cleanly without OverflowError
    assert sample_retry_wait_weeks(5000, rng=_ConstantRng(0.25)) == 50.0

    # Non-positive check_count clamps safely to check_count=1
    assert sample_retry_wait_weeks(0, rng=_ConstantRng(0.5)) == pytest.approx(
        sample_retry_wait_weeks(1, rng=_ConstantRng(0.5))
    )

    # All samples stay strictly within [1 week, 50 weeks]
    base = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
    rng = random.Random(12345)
    for check_count in (1, 2, 3, 5, 8, 12):
        for _ in range(50):
            next_iso = compute_next_check_at(check_count, base, rng=rng)
            delta = parse_iso_utc(next_iso) - base
            assert timedelta(weeks=1) <= delta <= timedelta(weeks=50)

    with pytest.raises(ValueError):
        sample_retry_wait_weeks(1, min_weeks=-1.0)
    with pytest.raises(ValueError):
        sample_retry_wait_weeks(1, min_weeks=10.0, max_weeks=5.0)
    with pytest.raises(ValueError):
        sample_retry_wait_weeks(1, growth_base=0.0)


def test_probabilistic_retry_distribution_profile() -> None:
    rng = random.Random(2026)
    samples = 4000
    means: dict[int, float] = {}
    cap_rates: dict[int, float] = {}
    for count in (1, 2, 3, 4, 5, 6, 10):
        draws = [sample_retry_wait_weeks(count, rng=rng) for _ in range(samples)]
        means[count] = sum(draws) / samples
        cap_rates[count] = sum(1 for d in draws if d >= 50.0) / samples

    # Means grow monotonically and stay within expected neighborhoods
    assert 1.8 <= means[1] <= 2.2
    assert 2.7 <= means[2] <= 3.3
    assert 4.5 <= means[3] <= 5.5
    assert 8.2 <= means[4] <= 9.8
    assert 15.0 <= means[5] <= 19.0
    assert 23.0 <= means[6] <= 29.0
    assert means[1] < means[2] < means[3] < means[4] < means[5] < means[6] < means[10]
    assert cap_rates[10] > 0.85


def test_select_unmatched_retry_batch_priority_queue_and_cooldown() -> None:
    now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)

    def _entry(
        gog_id: str,
        *,
        last_checked_days_ago: float,
        next_check_days_from_now: float,
        check_count: int = 1,
    ) -> UnmatchedGogEntry:
        last_dt = now - timedelta(days=last_checked_days_ago)
        next_dt = now + timedelta(days=next_check_days_from_now)
        return UnmatchedGogEntry(
            gog_id=gog_id,
            title=f"Game {gog_id}",
            url=f"https://www.gog.com/en/game/game_{gog_id}",
            first_checked_at=utc_now_iso(last_dt),
            last_checked_at=utc_now_iso(last_dt),
            check_count=check_count,
            next_check_at=utc_now_iso(next_dt),
            last_best_score=0.3,
        )

    unmatched = UnmatchedGogData(
        entries={
            # Overdue by 5 days (checked 12 days ago) -> highest priority
            "overdue_oldest": _entry(
                "overdue_oldest", last_checked_days_ago=12, next_check_days_from_now=-5
            ),
            # Immediately due from sync-missing (checked 0.01 days ago, next_check <= now)
            "sync_missing_due": _entry(
                "sync_missing_due", last_checked_days_ago=0.01, next_check_days_from_now=-0.01
            ),
            # Not yet due (+3d), checked 7 days ago -> eligible to fill remaining batch slots
            "upcoming_soon": _entry(
                "upcoming_soon", last_checked_days_ago=7, next_check_days_from_now=3
            ),
            # Not yet due (+20d), checked 10 days ago -> lower priority than upcoming_soon
            "upcoming_later": _entry(
                "upcoming_later", last_checked_days_ago=10, next_check_days_from_now=20
            ),
            # Checked 3 days ago, next_check in future -> BLOCKED by 6-day cooldown guard
            "recent_blocked": _entry(
                "recent_blocked", last_checked_days_ago=3, next_check_days_from_now=4
            ),
            # Excluded via exclude_ids (already processed in same run)
            "already_processed": _entry(
                "already_processed", last_checked_days_ago=15, next_check_days_from_now=-10
            ),
        }
    )

    assert select_unmatched_retry_batch(unmatched, now, batch_size=0) == []

    # Top 3: overdue_oldest -> sync_missing_due -> upcoming_soon (recent_blocked excluded)
    top3 = select_unmatched_retry_batch(
        unmatched, now, batch_size=3, exclude_ids={"already_processed"}
    )
    assert top3 == ["overdue_oldest", "sync_missing_due", "upcoming_soon"]

    # Larger batch pulls upcoming_later too, but STILL never pulls recent_blocked by default
    all_eligible = select_unmatched_retry_batch(
        unmatched, now, batch_size=100, exclude_ids={"already_processed"}
    )
    assert all_eligible == [
        "overdue_oldest",
        "sync_missing_due",
        "upcoming_soon",
        "upcoming_later",
    ]

    # With fill_beyond_cooldown=True, cooldown-eligible entries still come first, then deferred
    # entries top up remaining slots to fulfill batch_size.
    topped_up = select_unmatched_retry_batch(
        unmatched,
        now,
        batch_size=100,
        exclude_ids={"already_processed"},
        fill_beyond_cooldown=True,
    )
    assert topped_up == [
        "overdue_oldest",
        "sync_missing_due",
        "upcoming_soon",
        "upcoming_later",
        "recent_blocked",
    ]

    with pytest.raises(ValueError):
        select_unmatched_retry_batch(unmatched, now, batch_size=-1)


def test_apply_overrides_and_numeric_sorting() -> None:
    cache = GogCatalogCacheData(
        games={
            "100": GogCatalogGameEntry(
                gog_id="100",
                title="Auto High AppId",
                url="https://www.gog.com/en/game/auto_high",
                first_seen_at="2026-12-01T00:00:00Z",
                last_seen_at="2026-12-01T00:00:00Z",
                status="matched",
                steam_appid=1091500,
                match_score=0.95,
            ),
            "200": GogCatalogGameEntry(
                gog_id="200",
                title="Auto Low AppId",
                url="https://www.gog.com/en/game/auto_low",
                first_seen_at="2026-12-01T00:00:00Z",
                last_seen_at="2026-12-01T00:00:00Z",
                status="matched",
                steam_appid=20,
                match_score=0.90,
            ),
            "300": GogCatalogGameEntry(
                gog_id="300",
                title="Excluded GOG",
                url="https://www.gog.com/en/game/excluded_gog",
                first_seen_at="2026-12-01T00:00:00Z",
                last_seen_at="2026-12-01T00:00:00Z",
                status="matched",
                steam_appid=500,
                match_score=0.91,
            ),
            "400": GogCatalogGameEntry(
                gog_id="400",
                title="Excluded Steam",
                url="https://www.gog.com/en/game/excluded_steam",
                first_seen_at="2026-12-01T00:00:00Z",
                last_seen_at="2026-12-01T00:00:00Z",
                status="matched",
                steam_appid=600,
                match_score=0.92,
            ),
        }
    )
    overrides = ManualOverridesData(
        force_match={
            "500": ForceMatchEntry(
                steam_appid=292030,
                gog_url="https://www.gog.com/en/game/the_witcher_3_wild_hunt",
                reason="Verified canonical release",
            )
        },
        force_exclude_gog={"300": ExcludeReason(reason="Wrong edition")},
        force_exclude_steam={"600": ExcludeReason(reason="Demo appid")},
    )

    output = apply_overrides_and_build_output(
        cache, overrides, now=datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
    )
    assert list(output.matches.keys()) == ["20", "292030", "1091500"]
    assert output.matches["292030"].gog_id == "500"
    assert "500" not in output.matches
    assert "600" not in output.matches


def test_forbidden_metadata_guard_rejects_full_metadata() -> None:
    for bad_key in ("description", "price_overview", "screenshots", "developers", "tags"):
        with pytest.raises(ForbiddenMetadataError):
            assert_no_forbidden_keys({"games": {"1": {bad_key: "forbidden"}}})

    # Valid minimal payload passes
    assert_no_forbidden_keys({"version": 1, "matches": {"292030": {"gog_id": "1"}}})


def test_atomic_save_and_load_roundtrip(tmp_path: Path) -> None:
    target = tmp_path / "steam_to_gog.json"
    model = SteamToGogData(
        version=1,
        generated_at="2026-12-11T12:00:00Z",
        matches={
            "292030": SteamToGogEntry(
                gog_id="1207664643",
                url="https://www.gog.com/en/game/the_witcher_3_wild_hunt",
            )
        },
    )
    save_json_atomic(target, model)
    loaded = load_json_model(target, SteamToGogData)
    assert loaded == model


def test_two_file_outputs_exclude_primary_duplicates_from_potential() -> None:
    cache = GogCatalogCacheData(
        games={
            "10": GogCatalogGameEntry(
                gog_id="10",
                title="Primary Game",
                url="https://www.gog.com/en/game/primary_game",
                first_seen_at="2026-12-01T00:00:00Z",
                last_seen_at="2026-12-01T00:00:00Z",
                status="matched",
                steam_appid=100,
                match_score=0.96,
                decision_verified=True,
            ),
            "20": GogCatalogGameEntry(
                gog_id="20",
                title="Duplicate Potential",
                url="https://www.gog.com/en/game/dup_potential",
                first_seen_at="2026-12-01T00:00:00Z",
                last_seen_at="2026-12-01T00:00:00Z",
                status="potential_match",
                steam_appid=100,
                match_score=0.15,
                decision_verified=True,
                decision_confidence=0.80,
            ),
            "30": GogCatalogGameEntry(
                gog_id="30",
                title="Unique Potential",
                url="https://www.gog.com/en/game/unique_potential",
                first_seen_at="2026-12-01T00:00:00Z",
                last_seen_at="2026-12-01T00:00:00Z",
                status="potential_match",
                steam_appid=200,
                match_score=0.14,
                decision_verified=True,
                decision_confidence=0.75,
            ),
        }
    )
    primary, potential = apply_overrides_and_build_outputs(
        cache, ManualOverridesData(), now=datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
    )
    assert list(primary.matches.keys()) == ["100"]
    assert list(potential.matches.keys()) == ["200"]
    assert potential.matches["200"].gog_id == "30"


def test_collision_ranking_prefers_base_edition_and_keeps_sole_special_edition() -> None:
    t = "2026-12-01T00:00:00Z"
    cache = GogCatalogCacheData(
        games={
            # Standard vs Ultimate Edition collision (close scores -> Standard wins)
            "1001": GogCatalogGameEntry(
                gog_id="1001",
                title="Cyberpunk 2077: Ultimate Edition",
                url="https://www.gog.com/en/game/cyberpunk_2077_ultimate_edition",
                first_seen_at=t,
                last_seen_at=t,
                status="matched",
                steam_appid=1091500,
                match_score=0.94,
            ),
            "1002": GogCatalogGameEntry(
                gog_id="1002",
                title="Cyberpunk 2077",
                url="https://www.gog.com/en/game/cyberpunk_2077",
                first_seen_at=t,
                last_seen_at=t,
                status="matched",
                steam_appid=1091500,
                match_score=0.91,
            ),
            # Complete Edition vs non-base DLC pack (Complete Edition wins even with lower score)
            "2001": GogCatalogGameEntry(
                gog_id="2001",
                title="Tunguska: The Visitation - Complete Edition",
                url="https://www.gog.com/en/game/tunguska_complete",
                first_seen_at=t,
                last_seen_at=t,
                status="matched",
                steam_appid=1601970,
                match_score=0.82,
            ),
            "2002": GogCatalogGameEntry(
                gog_id="2002",
                title="Tunguska: The Visitation - All DLCs",
                url="https://www.gog.com/en/game/tunguska_all_dlcs",
                first_seen_at=t,
                last_seen_at=t,
                status="matched",
                steam_appid=1601970,
                match_score=0.90,
            ),
            # Distinct remake with much higher score (> 0.15 gap -> Remake wins over low-score orig)
            "3001": GogCatalogGameEntry(
                gog_id="3001",
                title="Gabriel Knight: Sins of the Fathers - 20th Anniversary Edition",
                url="https://www.gog.com/en/game/gabriel_knight_20th",
                first_seen_at=t,
                last_seen_at=t,
                status="matched",
                steam_appid=262000,
                match_score=0.86,
            ),
            "3002": GogCatalogGameEntry(
                gog_id="3002",
                title="Gabriel Knight: Sins of the Fathers",
                url="https://www.gog.com/en/game/gabriel_knight",
                first_seen_at=t,
                last_seen_at=t,
                status="matched",
                steam_appid=262000,
                match_score=0.47,
            ),
            # Sole special edition on GOG (no collision -> still linked normally)
            "4001": GogCatalogGameEntry(
                gog_id="4001",
                title="F.E.A.R. Platinum",
                url="https://www.gog.com/en/game/fear_platinum",
                first_seen_at=t,
                last_seen_at=t,
                status="matched",
                steam_appid=21090,
                match_score=0.78,
            ),
        }
    )
    primary, _ = apply_overrides_and_build_outputs(
        cache, ManualOverridesData(), now=datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
    )
    assert primary.matches["1091500"].gog_id == "1002"
    assert primary.matches["1601970"].gog_id == "2001"
    assert primary.matches["262000"].gog_id == "3001"
    assert primary.matches["21090"].gog_id == "4001"
