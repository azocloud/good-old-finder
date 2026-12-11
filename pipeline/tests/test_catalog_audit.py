"""Unit tests for GOG catalog audit (`sync_missing_catalog_games` & `sync-missing`)."""

from __future__ import annotations

import json
import os
import signal
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from typer.testing import CliRunner

from good_old_finder.catalog_audit import sync_missing_catalog_games
from good_old_finder.cli import app
from good_old_finder.clients.gog import GOG_CATALOG_URL, GogClient
from good_old_finder.clients.steam import SteamClient
from good_old_finder.matchers.scorer import MatchScorer
from good_old_finder.models import (
    CatalogSyncState,
    ExcludeReason,
    ForceMatchEntry,
    GogCatalogCacheData,
    GogCatalogGameEntry,
    InProgressRunState,
    ManualOverridesData,
    SteamToGogData,
    UnmatchedGogData,
    UnmatchedGogEntry,
)
from good_old_finder.orchestrator import PipelineOrchestrator
from good_old_finder.rate_limiter import PerHostRateLimiter, PoliteHttpClient
from good_old_finder.storage.store import (
    assert_no_forbidden_keys,
    load_json_model,
    parse_iso_utc,
    save_json_atomic,
)


def _make_fast_http() -> PoliteHttpClient:
    now = [100.0]

    def clock() -> float:
        return now[0]

    def sleep_fn(seconds: float) -> None:
        now[0] += seconds

    limiter = PerHostRateLimiter(clock=clock, sleep_fn=sleep_fn)
    return PoliteHttpClient(
        rate_limiter=limiter,
        max_retries=1,
        base_backoff=0.1,
        sleep_fn=sleep_fn,
    )


def _catalog_product(gog_id: str, title: str, slug: str) -> dict[str, Any]:
    return {
        "id": gog_id,
        "title": title,
        "slug": slug,
        "storeLink": f"https://www.gog.com/en/game/{slug}",
        "releaseDate": "2020.01.15",
        "developers": ["Studio Test"],
        "publishers": ["Studio Test"],
        "genres": [{"name": "RPG"}],
    }


@respx.mock
def test_sync_missing_skips_known_and_preserves_cache_cursor(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    in_progress = InProgressRunState(
        run_type="seed",
        started_at="2026-12-10T10:00:00Z",
        catalog_page=7,
        catalog_done=False,
    )
    cache = GogCatalogCacheData(
        updated_at="2026-12-10T10:05:00Z",
        sync_state=CatalogSyncState(
            last_completed_seed_at="2026-12-01T00:00:00Z",
            in_progress_run=in_progress,
        ),
        games={
            "100": GogCatalogGameEntry(
                gog_id="100",
                title="Already Cached",
                url="https://www.gog.com/en/game/already_cached",
                first_seen_at="2026-12-01T00:00:00Z",
                last_seen_at="2026-12-01T00:00:00Z",
                status="matched",
                steam_appid=1000,
                match_score=0.98,
                decision_verified=True,
            )
        },
    )
    unmatched = UnmatchedGogData(
        updated_at="2026-12-10T10:05:00Z",
        entries={
            "200": UnmatchedGogEntry(
                gog_id="200",
                title="Already Unmatched",
                url="https://www.gog.com/en/game/already_unmatched",
                first_checked_at="2026-12-05T00:00:00Z",
                last_checked_at="2026-12-05T00:00:00Z",
                check_count=2,
                next_check_at="2026-12-26T00:00:00Z",
                last_best_score=0.42,
            )
        },
    )
    overrides = ManualOverridesData(
        force_exclude_gog={"300": ExcludeReason(reason="soundtrack")},
        force_match={
            "400": ForceMatchEntry(
                steam_appid=4000,
                gog_url="https://www.gog.com/en/game/forced_match",
                reason="manual",
            )
        },
    )
    save_json_atomic(data_dir / "gog_catalog_cache.json", cache)
    save_json_atomic(data_dir / "unmatched_gog.json", unmatched)
    save_json_atomic(data_dir / "manual_overrides.json", overrides)
    cache_before_raw = (data_dir / "gog_catalog_cache.json").read_text(encoding="utf-8")

    catalog_route = respx.get(GOG_CATALOG_URL).mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "pages": 2,
                    "products": [
                        _catalog_product("100", "Already Cached", "already_cached"),
                        _catalog_product("200", "Already Unmatched", "already_unmatched"),
                        _catalog_product("500", "Missing Gem One", "missing_gem_one"),
                    ],
                },
            ),
            httpx.Response(
                200,
                json={
                    "pages": 2,
                    "products": [
                        _catalog_product("300", "Excluded OST", "excluded_ost"),
                        _catalog_product("400", "Forced Match", "forced_match"),
                        _catalog_product("600", "Missing Gem Two", "missing_gem_two"),
                    ],
                },
            ),
        ]
    )

    audit_now = datetime(2026, 12, 11, 15, 0, 0, tzinfo=UTC)
    http = _make_fast_http()
    try:
        summary = sync_missing_catalog_games(data_dir, GogClient(http), now=audit_now)
    finally:
        http.close()

    assert catalog_route.call_count == 2
    assert summary.pages_fetched == 2
    assert summary.catalog_items_seen == 6
    assert summary.already_present == 4
    assert summary.added_to_unmatched == 2
    assert summary.total_unmatched == 3
    assert summary.interrupted is False

    # Cache file and in_progress_run must remain byte-for-byte untouched
    assert (data_dir / "gog_catalog_cache.json").read_text(encoding="utf-8") == cache_before_raw
    reloaded_cache = load_json_model(data_dir / "gog_catalog_cache.json", GogCatalogCacheData)
    assert reloaded_cache.sync_state.in_progress_run == in_progress
    assert set(reloaded_cache.games.keys()) == {"100"}
    assert not (data_dir / "steam_to_gog.json").exists()

    reloaded_unmatched = load_json_model(data_dir / "unmatched_gog.json", UnmatchedGogData)
    assert set(reloaded_unmatched.entries.keys()) == {"200", "500", "600"}
    assert_no_forbidden_keys(
        json.loads((data_dir / "unmatched_gog.json").read_text(encoding="utf-8"))
    )

    # Pre-existing unmatched entry is preserved untouched
    assert reloaded_unmatched.entries["200"].check_count == 2
    assert reloaded_unmatched.entries["200"].next_check_at == "2026-12-26T00:00:00Z"

    # Newly added missing entries are immediately due (check_count == 1, next_check_at <= now)
    for gid in ("500", "600"):
        entry = reloaded_unmatched.entries[gid]
        assert entry.check_count == 1
        assert parse_iso_utc(entry.next_check_at) <= audit_now
        assert entry.last_best_score == 0.0


@respx.mock
def test_subsequent_update_processes_audit_queued_entries(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    prior_time = "2026-12-01T00:00:00Z"
    # Three prior-known games on page 1 trigger update()'s watermark stop before page 2
    cache = GogCatalogCacheData(
        games={
            str(gid): GogCatalogGameEntry(
                gog_id=str(gid),
                title=f"Known Game {gid}",
                url=f"https://www.gog.com/en/game/known_{gid}",
                first_seen_at=prior_time,
                last_seen_at=prior_time,
                status="matched",
                steam_appid=gid * 10,
                match_score=0.99,
                decision_verified=True,
            )
            for gid in (1, 2, 3)
        }
    )
    save_json_atomic(data_dir / "gog_catalog_cache.json", cache)

    page1_products = [
        _catalog_product("1", "Known Game 1", "known_1"),
        _catalog_product("2", "Known Game 2", "known_2"),
        _catalog_product("3", "Known Game 3", "known_3"),
    ]
    page2_products = [
        _catalog_product("777", "Forgotten Classic", "forgotten_classic"),
    ]

    def _catalog_handler(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("page")
        if page == "1":
            return httpx.Response(200, json={"pages": 2, "products": page1_products})
        return httpx.Response(200, json={"pages": 2, "products": page2_products})

    respx.get(GOG_CATALOG_URL).mock(side_effect=_catalog_handler)
    respx.get("https://api.gog.com/products/777").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 777,
                "title": "Forgotten Classic",
                "slug": "forgotten_classic",
                "description": {"lead": "<p>Classic tactical RPG adventure.</p>"},
                "release_date": "2018-04-12",
                "developers": ["Studio Test"],
                "publishers": ["Studio Test"],
                "genres": [{"name": "RPG"}],
            },
        )
    )
    respx.get("https://store.steampowered.com/api/storesearch/").mock(
        return_value=httpx.Response(
            200,
            json={
                "total": 1,
                "items": [{"type": "app", "id": 77700, "name": "Forgotten Classic"}],
            },
        )
    )
    respx.get("https://store.steampowered.com/api/appdetails").mock(
        return_value=httpx.Response(
            200,
            json={
                "77700": {
                    "success": True,
                    "data": {
                        "steam_appid": 77700,
                        "name": "Forgotten Classic",
                        "short_description": "Classic tactical RPG adventure.",
                        "release_date": {"coming_soon": False, "date": "Apr 12, 2018"},
                        "developers": ["Studio Test"],
                        "publishers": ["Studio Test"],
                        "genres": [{"description": "RPG"}],
                    },
                }
            },
        )
    )

    audit_now = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
    http = _make_fast_http()
    try:
        audit_summary = sync_missing_catalog_games(data_dir, GogClient(http), now=audit_now)
        assert audit_summary.added_to_unmatched == 1

        orch = PipelineOrchestrator(
            data_dir=data_dir,
            gog_client=GogClient(http),
            steam_client=SteamClient(http),
            scorer=MatchScorer(enable_images=False),
        )
        update_summary = orch.update(now=audit_now + timedelta(minutes=5))
    finally:
        http.close()

    # Watermark stops update() at page 1, then due-unmatched loop retries & matches 777
    assert update_summary.catalog_pages_fetched == 1
    assert update_summary.retried == 1
    assert update_summary.matched == 1

    final_steam = load_json_model(data_dir / "steam_to_gog.json", SteamToGogData)
    assert "77700" in final_steam.matches
    assert final_steam.matches["77700"].gog_id == "777"

    final_unmatched = load_json_model(data_dir / "unmatched_gog.json", UnmatchedGogData)
    assert "777" not in final_unmatched.entries


@respx.mock
def test_sync_missing_keyboard_interrupt_preserves_completed_pages(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    call_num = 0

    def _interrupt_on_page_2(request: httpx.Request) -> httpx.Response:
        nonlocal call_num
        call_num += 1
        if call_num == 1:
            return httpx.Response(
                200,
                json={
                    "pages": 2,
                    "products": [
                        _catalog_product("801", "Saved Before Interrupt", "saved_before_interrupt")
                    ],
                },
            )
        raise KeyboardInterrupt()

    respx.get(GOG_CATALOG_URL).mock(side_effect=_interrupt_on_page_2)
    http = _make_fast_http()
    try:
        with pytest.raises(KeyboardInterrupt):
            sync_missing_catalog_games(
                data_dir,
                GogClient(http),
                now=datetime(2026, 12, 11, 16, 0, 0, tzinfo=UTC),
            )
    finally:
        http.close()

    saved_unmatched = load_json_model(data_dir / "unmatched_gog.json", UnmatchedGogData)
    assert set(saved_unmatched.entries.keys()) == {"801"}


@respx.mock
def test_cli_sync_missing_and_interrupt_exit_130(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = tmp_path / "cli-data"
    respx.get(GOG_CATALOG_URL).mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "pages": 3,
                    "products": [_catalog_product("901", "CLI Game One", "cli_game_one")],
                },
            ),
            httpx.Response(
                200,
                json={
                    "pages": 3,
                    "products": [_catalog_product("902", "CLI Game Two", "cli_game_two")],
                },
            ),
        ]
    )
    monkeypatch.setattr("good_old_finder.cli._make_http", lambda _reporter: _make_fast_http())

    runner = CliRunner()
    result = runner.invoke(
        app,
        ["sync-missing", "--data-dir", str(data_dir), "--max-pages", "2", "--quiet"],
    )
    assert result.exit_code == 0, result.stdout
    assert (
        "Sync missing complete: pages=2, seen=2, already_present=0, "
        "added_to_unmatched=2, total_unmatched=2"
    ) in result.stdout
    saved = load_json_model(data_dir / "unmatched_gog.json", UnmatchedGogData)
    assert set(saved.entries.keys()) == {"901", "902"}

    # Verify SIGTERM -> exit code 130
    def _interrupt_sync(*_args: Any, **_kwargs: Any) -> Any:
        os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr("good_old_finder.cli.sync_missing_catalog_games", _interrupt_sync)
    int_result = runner.invoke(app, ["sync-missing", "--data-dir", str(data_dir)])
    assert int_result.exit_code == 130
    assert "Interrupted sync-missing" in int_result.stdout
    assert "atomic checkpoint saved" in int_result.stdout
