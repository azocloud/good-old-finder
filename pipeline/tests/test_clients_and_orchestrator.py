"""Unit tests for rate-limited HTTP clients, orchestrator workflows, and Typer CLI."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import polars as pl
import pytest
import respx
from typer.testing import CliRunner

from good_old_finder.cli import app
from good_old_finder.clients.gog import GogClient
from good_old_finder.clients.steam import SteamClient
from good_old_finder.matchers.scorer import MatchScorer
from good_old_finder.models import (
    GogCatalogCacheData,
    GogCatalogGameEntry,
    SteamToGogData,
    UnmatchedGogData,
    UnmatchedGogEntry,
    utc_now_iso,
)
from good_old_finder.orchestrator import PipelineOrchestrator
from good_old_finder.rate_limiter import PerHostRateLimiter, PoliteHttpClient
from good_old_finder.storage.store import (
    compute_next_check_at,
    load_json_model,
    parse_iso_utc,
    save_json_atomic,
)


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
    seed_val = 42
    orch = PipelineOrchestrator(
        data_dir=data_dir,
        gog_client=GogClient(http),
        steam_client=SteamClient(http),
        scorer=MatchScorer(enable_images=False),
        rng=random.Random(seed_val),
    )

    expected_rng = random.Random(seed_val)
    t0 = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
    expected_seed_next = compute_next_check_at(1, t0, rng=expected_rng)
    seed_summary = orch.seed(dataset_path=dataset_path, now=t0)
    assert seed_summary.processed == 2
    assert seed_summary.matched == 1
    assert seed_summary.unmatched == 1
    assert seed_summary.output_matches == 1

    unmatched_after_seed = load_json_model(data_dir / "unmatched_gog.json", UnmatchedGogData)
    assert unmatched_after_seed.entries["999999"].check_count == 1
    assert unmatched_after_seed.entries["999999"].next_check_at == expected_seed_next
    seed_wait = parse_iso_utc(unmatched_after_seed.entries["999999"].next_check_at) - t0
    assert timedelta(weeks=1) <= seed_wait <= timedelta(weeks=50)

    # Within 6-day cooldown window, update skips recently checked unmatched entry
    t_early = t0 + timedelta(days=3)
    early_summary = orch.update(now=t_early)
    assert early_summary.retried == 0

    # At day 7 (>= 6-day cooldown), priority queue selects entry and bumps check_count to 2
    t_due = t0 + timedelta(days=7)
    expected_retry_next = compute_next_check_at(2, t_due, rng=expected_rng)
    due_summary = orch.update(now=t_due)
    assert due_summary.retried == 1
    unmatched_after_retry = load_json_model(data_dir / "unmatched_gog.json", UnmatchedGogData)
    assert unmatched_after_retry.entries["999999"].check_count == 2
    assert unmatched_after_retry.entries["999999"].next_check_at == expected_retry_next
    retry_wait = parse_iso_utc(unmatched_after_retry.entries["999999"].next_check_at) - t_due
    assert timedelta(weeks=1) <= retry_wait <= timedelta(weeks=50)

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


@respx.mock
def test_update_retry_batch_size_priority_queue_and_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    data_dir = tmp_path / "data"
    now = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
    prior = "2026-12-01T12:00:00Z"

    # Pre-seed 3 known catalog games so update() stops immediately on catalog page 1
    cache = GogCatalogCacheData(
        games={
            str(gid): GogCatalogGameEntry(
                gog_id=str(gid),
                title=f"Known {gid}",
                url=f"https://www.gog.com/en/game/known_{gid}",
                first_seen_at=prior,
                last_seen_at=prior,
                status="matched",
                steam_appid=gid * 10,
                match_score=0.98,
                decision_verified=True,
            )
            for gid in (1, 2, 3)
        }
    )
    unmatched = UnmatchedGogData(
        entries={
            "u_overdue": UnmatchedGogEntry(
                gog_id="u_overdue",
                title="Overdue Exclusive",
                url="https://www.gog.com/en/game/overdue_exclusive",
                first_checked_at=utc_now_iso(now - timedelta(days=20)),
                last_checked_at=utc_now_iso(now - timedelta(days=20)),
                check_count=2,
                next_check_at=utc_now_iso(now - timedelta(days=4)),
                last_best_score=0.2,
            ),
            "u_soon": UnmatchedGogEntry(
                gog_id="u_soon",
                title="Soon Exclusive",
                url="https://www.gog.com/en/game/soon_exclusive",
                first_checked_at=utc_now_iso(now - timedelta(days=10)),
                last_checked_at=utc_now_iso(now - timedelta(days=10)),
                check_count=1,
                next_check_at=utc_now_iso(now + timedelta(days=2)),
                last_best_score=0.2,
            ),
            "u_later": UnmatchedGogEntry(
                gog_id="u_later",
                title="Later Exclusive",
                url="https://www.gog.com/en/game/later_exclusive",
                first_checked_at=utc_now_iso(now - timedelta(days=10)),
                last_checked_at=utc_now_iso(now - timedelta(days=10)),
                check_count=3,
                next_check_at=utc_now_iso(now + timedelta(days=30)),
                last_best_score=0.2,
            ),
            "u_recent": UnmatchedGogEntry(
                gog_id="u_recent",
                title="Recent Exclusive",
                url="https://www.gog.com/en/game/recent_exclusive",
                first_checked_at=utc_now_iso(now - timedelta(days=2)),
                last_checked_at=utc_now_iso(now - timedelta(days=2)),
                check_count=1,
                next_check_at=utc_now_iso(now + timedelta(days=1)),
                last_best_score=0.2,
            ),
        }
    )
    save_json_atomic(data_dir / "gog_catalog_cache.json", cache)
    save_json_atomic(data_dir / "unmatched_gog.json", unmatched)

    respx.get("https://catalog.gog.com/v1/catalog").mock(
        return_value=httpx.Response(
            200,
            json={
                "pages": 1,
                "products": [
                    {
                        "id": str(gid),
                        "title": f"Known {gid}",
                        "storeLink": f"https://www.gog.com/en/game/known_{gid}",
                    }
                    for gid in (1, 2, 3)
                ],
            },
        )
    )
    fetched_product_ids: list[str] = []

    def _product_handler(request: httpx.Request) -> httpx.Response:
        gid = request.url.path.rsplit("/", 1)[-1]
        fetched_product_ids.append(gid)
        return httpx.Response(200, json={"id": gid, "title": f"Title {gid}", "description": {}})

    respx.get(url__regex=r"https://api\.gog\.com/products/.*").mock(side_effect=_product_handler)
    respx.get("https://store.steampowered.com/api/storesearch/").mock(
        return_value=httpx.Response(200, json={"total": 0, "items": []})
    )

    http, _ = _make_fast_http()
    try:
        orch = PipelineOrchestrator(
            data_dir=data_dir,
            gog_client=GogClient(http),
            steam_client=SteamClient(http),
            scorer=MatchScorer(enable_images=False),
            rng=random.Random(7),
        )
        # batch_size=0 skips unmatched retries completely
        zero_summary = orch.update(now=now, retry_batch_size=0)
        assert zero_summary.retried == 0
        assert fetched_product_ids == []

        # batch_size=2 picks u_overdue (overdue) + u_soon (next soonest), skipping u_recent/u_later
        batch_summary = orch.update(now=now, retry_batch_size=2)
        assert batch_summary.retried == 2
        assert fetched_product_ids == ["u_overdue", "u_soon"]
    finally:
        http.close()

    reloaded = load_json_model(data_dir / "unmatched_gog.json", UnmatchedGogData)
    assert reloaded.entries["u_overdue"].check_count == 3
    assert reloaded.entries["u_soon"].check_count == 2
    assert reloaded.entries["u_later"].check_count == 3  # untouched
    assert reloaded.entries["u_recent"].check_count == 1  # protected by 6-day cooldown

    # Verify CLI --retry-batch-size forwarding and validation
    captured: dict[str, int] = {}

    def _fake_update(self: PipelineOrchestrator, **kwargs: object) -> object:
        assert isinstance(kwargs["retry_batch_size"], int)
        captured["retry_batch_size"] = kwargs["retry_batch_size"]
        return batch_summary

    monkeypatch.setattr(PipelineOrchestrator, "update", _fake_update)
    runner = CliRunner()
    ok_res = runner.invoke(
        app,
        ["update", "--data-dir", str(data_dir), "--retry-batch-size", "500", "--no-log-file"],
    )
    assert ok_res.exit_code == 0, ok_res.output
    assert captured["retry_batch_size"] == 500

    bad_res = runner.invoke(
        app,
        ["update", "--data-dir", str(data_dir), "--retry-batch-size", "-5", "--no-log-file"],
    )
    assert bad_res.exit_code != 0
