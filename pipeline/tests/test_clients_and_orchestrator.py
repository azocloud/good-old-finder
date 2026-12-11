"""Unit tests for rate-limited HTTP clients, orchestrator workflows, and Typer CLI."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import polars as pl
import respx
from typer.testing import CliRunner

from good_old_finder.cli import app
from good_old_finder.clients.gog import GogClient
from good_old_finder.clients.steam import SteamClient
from good_old_finder.matchers.scorer import MatchScorer
from good_old_finder.models import GogCatalogCacheData, SteamToGogData, UnmatchedGogData
from good_old_finder.orchestrator import PipelineOrchestrator
from good_old_finder.rate_limiter import PerHostRateLimiter, PoliteHttpClient
from good_old_finder.storage.store import load_json_model


def _make_fast_http() -> tuple[PoliteHttpClient, list[float]]:
    sleeps: list[float] = []
    now = [100.0]

    def clock() -> float:
        return now[0]

    def sleep_fn(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    limiter = PerHostRateLimiter(clock=clock, sleep_fn=sleep_fn)
    http = PoliteHttpClient(
        rate_limiter=limiter,
        max_retries=2,
        base_backoff=1.0,
        sleep_fn=sleep_fn,
    )
    return http, sleeps


@respx.mock
def test_rate_limiter_intervals_and_429_retry_after() -> None:
    http, sleeps = _make_fast_http()

    gog_route = respx.get("https://catalog.gog.com/v1/catalog").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "3"}),
            httpx.Response(
                200,
                json={
                    "pages": 1,
                    "products": [
                        {
                            "id": "1207664643",
                            "title": "The Witcher 3: Wild Hunt",
                            "slug": "the_witcher_3_wild_hunt",
                            "storeLink": "https://www.gog.com/en/game/the_witcher_3_wild_hunt",
                            "screenshots": [
                                "https://images.gog-statics.com/abc_{formatter}.jpg"
                            ],
                        }
                    ],
                },
            ),
        ]
    )
    steam_route = respx.get("https://store.steampowered.com/api/storesearch/").mock(
        return_value=httpx.Response(
            200,
            json={"total": 1, "items": [{"type": "app", "id": 292030, "name": "The Witcher 3"}]},
        )
    )

    gog = GogClient(http)
    steam = SteamClient(http)

    items, total_pages = gog.fetch_catalog_page(page=1)
    assert gog_route.call_count == 2
    assert total_pages == 1
    assert items[0].screenshots == ["https://images.gog-statics.com/abc_ggvgm.jpg"]
    assert 3.0 in sleeps

    sleeps.clear()
    c1 = steam.search_apps("Witcher 3")
    c2 = steam.search_apps("Witcher 3")
    assert steam_route.call_count == 2
    assert len(c1) == 1 and c2[0].appid == 292030
    assert 1.5 in sleeps
    http.close()


@respx.mock
def test_orchestrator_seed_and_incremental_update(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    dataset_path = tmp_path / "all_appid_name.csv"
    pl.DataFrame(
        {
            "appid": [292030, 888001],
            "name": ["The Witcher 3: Wild Hunt", "Completely Unrelated Game"],
        }
    ).write_csv(dataset_path)

    # Mock catalog: page 1 has Witcher 3 (matches) and GOG Exclusive (fails)
    respx.get("https://catalog.gog.com/v1/catalog").mock(
        return_value=httpx.Response(
            200,
            json={
                "pages": 1,
                "products": [
                    {
                        "id": "1207664643",
                        "title": "The Witcher 3: Wild Hunt",
                        "storeLink": "https://www.gog.com/en/game/the_witcher_3_wild_hunt",
                        "releaseDate": "2015.05.18",
                        "developers": ["CD PROJEKT RED"],
                        "publishers": ["CD PROJEKT RED"],
                        "genres": [{"name": "RPG"}],
                    },
                    {
                        "id": "999999",
                        "title": "GOG Exclusive Adventure",
                        "storeLink": "https://www.gog.com/en/game/gog_exclusive_adventure",
                        "releaseDate": "2001.03.10",
                        "developers": ["Classic Studio"],
                        "genres": [{"name": "Adventure"}],
                    },
                ],
            },
        )
    )
    respx.get("https://api.gog.com/products/1207664643").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 1207664643,
                "title": "The Witcher 3: Wild Hunt",
                "description": {"lead": "<p>Monster slayer Geralt of Rivia explores kingdoms.</p>"},
                "screenshots": [
                    {"formatter_template_url": "https://images.gog-statics.com/s1_{formatter}.png"}
                ],
            },
        )
    )
    respx.get("https://api.gog.com/products/999999").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 999999,
                "title": "GOG Exclusive Adventure",
                "description": {"lead": "<p>Classic point and click DRM-free quest.</p>"},
            },
        )
    )
    respx.get("https://store.steampowered.com/api/storesearch/").mock(
        return_value=httpx.Response(
            200,
            json={
                "total": 1,
                "items": [{"type": "app", "id": 888001, "name": "Space Laser Drift"}],
            },
        )
    )
    respx.get("https://store.steampowered.com/api/appdetails").mock(
        side_effect=lambda request: httpx.Response(
            200,
            json=(
                {
                    "292030": {
                        "success": True,
                        "data": {
                            "steam_appid": 292030,
                            "name": "The Witcher 3: Wild Hunt",
                            "short_description": (
                                "Monster slayer Geralt of Rivia explores kingdoms."
                            ),
                            "release_date": {"coming_soon": False, "date": "May 18, 2015"},
                            "developers": ["CD PROJEKT RED"],
                            "publishers": ["CD PROJEKT RED"],
                            "genres": [{"description": "RPG"}],
                        },
                    }
                }
                if request.url.params.get("appids") == "292030"
                else {
                    "888001": {
                        "success": True,
                        "data": {
                            "steam_appid": 888001,
                            "name": "Space Laser Drift",
                            "short_description": "Futuristic arcade racing game.",
                            "release_date": {"coming_soon": False, "date": "Jan 10, 2024"},
                            "developers": ["Speed Corp"],
                            "genres": [{"description": "Racing"}],
                        },
                    }
                }
            ),
        )
    )

    http, _ = _make_fast_http()
    orch = PipelineOrchestrator(
        data_dir=data_dir,
        gog_client=GogClient(http),
        steam_client=SteamClient(http),
        scorer=MatchScorer(enable_images=False),
    )

    t0 = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
    seed_summary = orch.seed(dataset_path=dataset_path, now=t0)
    assert seed_summary.processed == 2
    assert seed_summary.matched == 1
    assert seed_summary.unmatched == 1
    assert seed_summary.output_matches == 1

    unmatched_after_seed = load_json_model(data_dir / "unmatched_gog.json", UnmatchedGogData)
    assert unmatched_after_seed.entries["999999"].check_count == 1
    assert unmatched_after_seed.entries["999999"].next_check_at == "2026-12-18T12:00:00Z"

    # Before 7 days pass, update skips non-due unmatched entry
    t_early = t0 + timedelta(days=3)
    early_summary = orch.update(now=t_early)
    assert early_summary.retried == 0

    # At day 7, update retries due unmatched entry and bumps backoff to check #2 (still 7d)
    t_due = t0 + timedelta(days=7)
    due_summary = orch.update(now=t_due)
    assert due_summary.retried == 1
    unmatched_after_retry = load_json_model(data_dir / "unmatched_gog.json", UnmatchedGogData)
    assert unmatched_after_retry.entries["999999"].check_count == 2
    assert unmatched_after_retry.entries["999999"].next_check_at == "2026-12-25T12:00:00Z"

    # Verify match_one works cleanly
    details, decision = orch.match_one("1207664643", dataset_path=dataset_path)
    assert details.gog_id == "1207664643"
    assert decision.matched is True and decision.steam_appid == 292030
    http.close()


def test_cli_offline_demo_and_apply_overrides(tmp_path: Path) -> None:
    runner = CliRunner()
    demo_dir = tmp_path / "demo"
    res = runner.invoke(
        app,
        ["demo", "--limit", "3", "--output-dir", str(demo_dir), "--offline", "--no-images"],
    )
    assert res.exit_code == 0, res.output
    assert "Demo complete (offline): processed=3, matched=2, unmatched=1" in res.output

    steam_to_gog = load_json_model(demo_dir / "steam_to_gog.json", SteamToGogData)
    cache = load_json_model(demo_dir / "gog_catalog_cache.json", GogCatalogCacheData)
    assert set(steam_to_gog.matches.keys()) == {"292030", "1091500"}
    assert len(cache.games) == 3

    overrides_res = runner.invoke(app, ["apply-overrides", "--data-dir", str(demo_dir)])
    assert overrides_res.exit_code == 0, overrides_res.output
