"""Unit tests for atomic storage, 7->7->21->42->60 backoff, overrides, and forbidden keys."""

from __future__ import annotations

from datetime import UTC, datetime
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
)
from good_old_finder.storage.store import (
    RETRY_BACKOFF_DAYS,
    ForbiddenMetadataError,
    apply_overrides_and_build_output,
    apply_overrides_and_build_outputs,
    assert_no_forbidden_keys,
    backoff_days_for_check,
    compute_next_check_at,
    load_json_model,
    save_json_atomic,
)


def test_retry_backoff_schedule() -> None:
    assert RETRY_BACKOFF_DAYS == (7, 7, 21, 42, 60)
    assert [backoff_days_for_check(i) for i in range(1, 8)] == [7, 7, 21, 42, 60, 60, 60]

    base = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
    assert compute_next_check_at(1, base) == "2026-12-18T12:00:00Z"
    assert compute_next_check_at(2, base) == "2026-12-18T12:00:00Z"
    assert compute_next_check_at(3, base) == "2027-01-01T12:00:00Z"
    assert compute_next_check_at(4, base) == "2027-01-22T12:00:00Z"
    assert compute_next_check_at(5, base) == "2027-02-09T12:00:00Z"
    assert compute_next_check_at(9, base) == "2027-02-09T12:00:00Z"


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
