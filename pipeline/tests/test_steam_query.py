"""Regression tests for multi-query Steam search, GOG catalog hydration, and recheck swaps."""

from __future__ import annotations

import random
from datetime import UTC, datetime
from pathlib import Path

import httpx
import respx

from good_old_finder.clients.gog import GogClient
from good_old_finder.clients.steam import SteamClient
from good_old_finder.matchers.decision_gemini import build_gemini_request
from good_old_finder.matchers.scorer import MatchScorer
from good_old_finder.matchers.title import normalize_title
from good_old_finder.models import (
    GogCatalogCacheData,
    GogCatalogGameEntry,
    GogFullDetails,
    MatchDecision,
    ScoredCandidate,
    SteamFullDetails,
    SteamToGogData,
    UnmatchedGogData,
    UnmatchedGogEntry,
)
from good_old_finder.orchestrator import PipelineOrchestrator
from good_old_finder.rate_limiter import PerHostRateLimiter, PoliteHttpClient
from good_old_finder.search.steam_query import (
    build_steam_search_queries,
    search_steam_candidates,
    strip_search_edition_suffix,
)
from good_old_finder.storage.match_log import DEFAULT_MATCH_LOG_FILENAME, MatchAuditLog
from good_old_finder.storage.store import DataStore, load_json_model


def _make_fast_http() -> PoliteHttpClient:
    now = [100.0]

    def clock() -> float:
        return now[0]

    def sleep_fn(seconds: float) -> None:
        now[0] += seconds

    return PoliteHttpClient(
        rate_limiter=PerHostRateLimiter(clock=clock, sleep_fn=sleep_fn),
        max_retries=1,
        base_backoff=0.1,
        sleep_fn=sleep_fn,
    )


def test_normalize_title_strips_digital_deluxe_edition() -> None:
    assert normalize_title("The I of the Dragon Digital Deluxe Edition") == "the i of the dragon"


def test_build_steam_search_queries_covers_gog_edition_bundle_and_prefix_variants() -> None:
    assert strip_search_edition_suffix("F.E.A.R. Platinum") == "F.E.A.R."
    assert strip_search_edition_suffix("Crusader Kings II: Royal Collection") == "Crusader Kings II"
    assert strip_search_edition_suffix("Highwater Game + Soundtrack Bundle") == "Highwater"
    assert (
        strip_search_edition_suffix("The I of the Dragon Digital Deluxe Edition")
        == "The I of the Dragon"
    )

    deponia_queries = build_steam_search_queries(
        "Deponia 4: Deponia Doomsday",
        gog_url="https://www.gog.com/en/game/deponia_doomsday",
    )
    assert "deponia doomsday" in [q.lower() for q in deponia_queries]

    road_queries = build_steam_search_queries(
        "Road 96: Mile 0 - Stronger Together Bundle",
        gog_url="https://www.gog.com/en/game/road_96_mile_0_stronger_together_bundle",
    )
    assert "road 96: mile 0" in [q.lower() for q in road_queries]


@respx.mock
def test_search_steam_candidates_falls_back_and_merges_base_title_for_editions() -> None:
    def _storesearch(request: httpx.Request) -> httpx.Response:
        term = request.url.params.get("term", "")
        mapping = {
            # Raw Deluxe query only matches a DLC; stripped base query returns the base game.
            "The I of the Dragon Digital Deluxe Edition": [
                {
                    "id": 986270,
                    "name": "The I of the Dragon - Digital Deluxe Content",
                    "type": "app",
                }
            ],
            "The I of the Dragon": [
                {"id": 279720, "name": "The I of the Dragon", "type": "app"},
                {
                    "id": 986270,
                    "name": "The I of the Dragon - Digital Deluxe Content",
                    "type": "app",
                },
            ],
            # Deponia 4 fails on raw title, succeeds on GOG slug / subtitle.
            "deponia doomsday": [
                {"id": 421050, "name": "Deponia Doomsday", "type": "app"},
            ],
            "F.E.A.R.": [{"id": 21090, "name": "F.E.A.R.", "type": "app"}],
            "Crusader Kings II": [{"id": 203770, "name": "Crusader Kings II", "type": "app"}],
            "Highwater": [{"id": 2000960, "name": "Highwater", "type": "app"}],
            "Road 96: Mile 0": [{"id": 2095340, "name": "Road 96: Mile 0", "type": "app"}],
        }
        return httpx.Response(200, json={"items": mapping.get(term, [])})

    respx.get("https://store.steampowered.com/api/storesearch/").mock(side_effect=_storesearch)

    with _make_fast_http() as http:
        steam = SteamClient(http)

        dragon = search_steam_candidates(
            steam,
            "The I of the Dragon Digital Deluxe Edition",
            gog_url="https://www.gog.com/en/game/the_i_of_the_dragon_digital_deluxe_edition",
        )
        assert {c.appid for c in dragon} == {986270, 279720}

        deponia = search_steam_candidates(
            steam,
            "Deponia 4: Deponia Doomsday",
            gog_url="https://www.gog.com/en/game/deponia_doomsday",
        )
        assert [c.appid for c in deponia] == [421050]

        fear = search_steam_candidates(steam, "F.E.A.R. Platinum")
        assert [c.appid for c in fear] == [21090]

        ck2 = search_steam_candidates(steam, "Crusader Kings II: Royal Collection")
        assert [c.appid for c in ck2] == [203770]

        highwater = search_steam_candidates(steam, "Highwater Game + Soundtrack Bundle")
        assert [c.appid for c in highwater] == [2000960]

        road = search_steam_candidates(steam, "Road 96: Mile 0 - Stronger Together Bundle")
        assert [c.appid for c in road] == [2095340]


@respx.mock
def test_recheck_hydrates_gog_catalog_preserves_existing_match_and_replaces_with_better_match(
    tmp_path: Path,
) -> None:
    store = DataStore(tmp_path)
    cache = GogCatalogCacheData(
        games={
            # 401: live search returns 0, but existing steam_appid 421050 is still evaluated
            # alongside hydrated GOG catalog metadata and remains matched.
            "401": GogCatalogGameEntry(
                gog_id="401",
                title="Obscure Localized Title",
                url="https://www.gog.com/en/game/obscure_localized_title",
                first_seen_at="2026-12-01T00:00:00Z",
                last_seen_at="2026-12-01T00:00:00Z",
                status="matched",
                steam_appid=421050,
                match_score=0.75,
                decision_verified=True,
                decision_model="vllm-sr/d3-mini",
            ),
            # 402: previously matched to wrong/worse Steam AppID 8888, live search finds better
            # Steam AppID 7777 which must replace 8888 in steam_to_gog.json.
            "402": GogCatalogGameEntry(
                gog_id="402",
                title="Starlight Tactics",
                url="https://www.gog.com/en/game/starlight_tactics",
                first_seen_at="2026-12-01T00:00:00Z",
                last_seen_at="2026-12-01T00:00:00Z",
                status="matched",
                steam_appid=8888,
                match_score=0.60,
                decision_verified=True,
                decision_model="vllm-sr/d3-mini",
            ),
        }
    )
    store.save_all(cache, UnmatchedGogData(), SteamToGogData())

    def _gog_catalog(request: httpx.Request) -> httpx.Response:
        query = request.url.params.get("query", "")
        if "Obscure Localized Title" in query:
            return httpx.Response(
                200,
                json={
                    "pages": 1,
                    "products": [
                        {
                            "id": "401",
                            "title": "Obscure Localized Title",
                            "slug": "obscure_localized_title",
                            "releaseDate": "2016.03.01",
                            "developers": ["Daedalic Entertainment"],
                            "publishers": ["Daedalic Entertainment"],
                            "genres": [{"name": "Adventure"}],
                            "features": [{"name": "Single-player"}],
                            "operatingSystems": ["windows"],
                            "price": {
                                "isFree": False,
                                "baseMoney": {"amount": "19.99", "currency": "USD"},
                            },
                        }
                    ],
                },
            )
        return httpx.Response(200, json={"pages": 1, "products": []})

    respx.get("https://catalog.gog.com/v1/catalog").mock(side_effect=_gog_catalog)

    respx.get("https://api.gog.com/products/401").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 401,
                "title": "Obscure Localized Title",
                "links": {"product_card": "https://www.gog.com/en/game/obscure_localized_title"},
                "description": {"lead": "Point and click comedy adventure through time."},
                "screenshots": [],
            },
        )
    )
    respx.get("https://api.gog.com/products/402").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 402,
                "title": "Starlight Tactics",
                "links": {"product_card": "https://www.gog.com/en/game/starlight_tactics"},
                "release_date": "2022-04-15T00:00:00+0000",
                "description": {"lead": "Turn based tactical fleet combat across deep space."},
                "screenshots": [],
            },
        )
    )

    def _storesearch(request: httpx.Request) -> httpx.Response:
        term = request.url.params.get("term", "")
        if term == "Starlight Tactics":
            return httpx.Response(
                200, json={"items": [{"id": 7777, "name": "Starlight Tactics", "type": "app"}]}
            )
        return httpx.Response(200, json={"items": []})

    respx.get("https://store.steampowered.com/api/storesearch/").mock(side_effect=_storesearch)

    appdetails_map = {
        "421050": {
            "success": True,
            "data": {
                "steam_appid": 421050,
                "name": "Obscure Localized Title",
                "short_description": "Point and click comedy adventure through time.",
                "release_date": {"date": "Mar 1, 2016", "coming_soon": False},
                "developers": ["Daedalic Entertainment"],
                "publishers": ["Daedalic Entertainment"],
                "genres": [{"description": "Adventure"}],
                "categories": [{"description": "Single-player"}],
                "platforms": {"windows": True},
                "price_overview": {"currency": "USD", "initial": 1999},
            },
        },
        "7777": {
            "success": True,
            "data": {
                "steam_appid": 7777,
                "name": "Starlight Tactics",
                "short_description": "Turn based tactical fleet combat across deep space.",
                "release_date": {"date": "Apr 15, 2022", "coming_soon": False},
            },
        },
        "8888": {
            "success": True,
            "data": {
                "steam_appid": 8888,
                "name": "Starlight Tactics: Unrelated Soundtrack",
                "type": "music",
                "short_description": "Original soundtrack album.",
                "release_date": {"date": "Jan 1, 2010", "coming_soon": False},
            },
        },
    }

    def _appdetails(request: httpx.Request) -> httpx.Response:
        appid = request.url.params.get("appids", "")
        return httpx.Response(200, json={appid: appdetails_map[appid]})

    respx.get("https://store.steampowered.com/api/appdetails").mock(side_effect=_appdetails)

    log_path = tmp_path / DEFAULT_MATCH_LOG_FILENAME
    with _make_fast_http() as http, MatchAuditLog(log_path) as match_log:
        orch = PipelineOrchestrator(
            data_dir=tmp_path,
            gog_client=GogClient(http),
            steam_client=SteamClient(http),
            scorer=MatchScorer(enable_images=False),
            match_log=match_log,
            rng=random.Random(1),
        )
        summary = orch.recheck_matched(batch_size=10)

    assert summary.processed == 2
    assert summary.matched == 2
    assert summary.rechecked_changed == 1  # 402 swapped 8888 -> 7777; 401 stayed 421050.

    primary = load_json_model(store.steam_to_gog_path, SteamToGogData)
    assert set(primary.matches.keys()) == {"7777", "421050"}
    assert "8888" not in primary.matches
    assert primary.matches["7777"].gog_id == "402"
    assert primary.matches["421050"].gog_id == "401"

    # Confirm hydrated GOG catalog fields enabled metadata, release_date, features, and price!
    with MatchAuditLog(log_path) as match_log:
        rows = match_log.get_by_gog_id("401", limit=1)
        assert len(rows) == 1
        verifiers = {v["name"]: v for v in rows[0]["payload"]["selected_verifiers"]}
        assert verifiers["metadata"]["available"] is True
        assert verifiers["release_date"]["available"] is True
        assert verifiers["features"]["available"] is True
        assert verifiers["price"]["available"] is True


def test_gemini_decision_prompt_distinguishes_full_game_editions_from_standalone_dlcs() -> None:
    gog = GogFullDetails(
        gog_id="1326733857",
        title="Hunter's Moon - Digital Deluxe Edition",
        url="https://www.gog.com/en/game/hunters_moon_deluxe",
    )
    steam = SteamFullDetails(appid=3877790, name="Hunter's Moon")
    cand = ScoredCandidate(
        steam=steam,
        decision=MatchDecision(
            gog_id=gog.gog_id,
            steam_appid=steam.appid,
            matched=False,
            combined_score=0.64,
        ),
    )
    _, questions, _ = build_gemini_request(gog, [cand], include_images=False)
    assert "Deluxe" in questions["best_candidate"]["instructions"]
    assert "Standalone DLCs" in questions["best_candidate"]["instructions"]
    assert "Full-game editions" in questions["is_match"]["instructions"]


@respx.mock
def test_update_unmatched_retry_hydrates_gog_catalog_metadata(tmp_path: Path) -> None:
    store = DataStore(tmp_path)
    old_ts = "2026-12-01T00:00:00Z"
    cache = GogCatalogCacheData(
        games={
            "501": GogCatalogGameEntry(
                gog_id="501",
                title="F.E.A.R. Platinum",
                url="https://www.gog.com/en/game/fear_platinum",
                first_seen_at=old_ts,
                last_seen_at=old_ts,
                status="unmatched",
                steam_appid=None,
                match_score=0.0,
            ),
        }
    )
    unmatched = UnmatchedGogData(
        entries={
            "501": UnmatchedGogEntry(
                gog_id="501",
                title="F.E.A.R. Platinum",
                url="https://www.gog.com/en/game/fear_platinum",
                first_checked_at=old_ts,
                last_checked_at=old_ts,
                check_count=1,
                next_check_at="2026-12-10T00:00:00Z",
                last_best_score=0.0,
            )
        }
    )
    store.save_all(cache, unmatched, SteamToGogData())

    def _gog_catalog(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("query"):
            return httpx.Response(
                200,
                json={
                    "pages": 1,
                    "products": [
                        {
                            "id": "501",
                            "title": "F.E.A.R. Platinum",
                            "slug": "fear_platinum",
                            "releaseDate": "2005.10.17",
                            "developers": ["Monolith"],
                            "publishers": ["Warner Bros."],
                            "genres": [{"name": "Shooter"}],
                            "features": [{"name": "Single-player"}],
                            "operatingSystems": ["windows"],
                            "price": {
                                "isFree": False,
                                "baseMoney": {"amount": "9.99", "currency": "USD"},
                            },
                        }
                    ],
                },
            )
        # Catalog page scan sees already-known 501 and stops immediately at watermark.
        return httpx.Response(
            200,
            json={
                "pages": 1,
                "products": [{"id": "501", "title": "F.E.A.R. Platinum", "slug": "fear_platinum"}],
            },
        )

    respx.get("https://catalog.gog.com/v1/catalog").mock(side_effect=_gog_catalog)
    respx.get("https://api.gog.com/products/501").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 501,
                "title": "F.E.A.R. Platinum",
                "links": {"product_card": "https://www.gog.com/en/game/fear_platinum"},
                "description": {"lead": "Supernatural tactical first person shooter thriller."},
                "screenshots": [],
            },
        )
    )
    respx.get("https://store.steampowered.com/api/storesearch/").mock(
        side_effect=lambda req: httpx.Response(
            200,
            json={
                "items": (
                    [{"id": 21090, "name": "F.E.A.R.", "type": "app"}]
                    if req.url.params.get("term") == "F.E.A.R."
                    else []
                )
            },
        )
    )
    respx.get("https://store.steampowered.com/api/appdetails").mock(
        return_value=httpx.Response(
            200,
            json={
                "21090": {
                    "success": True,
                    "data": {
                        "steam_appid": 21090,
                        "name": "F.E.A.R.",
                        "short_description": "Supernatural tactical first person shooter thriller.",
                        "release_date": {"date": "Oct 17, 2005", "coming_soon": False},
                        "developers": ["Monolith"],
                        "publishers": ["Warner Bros."],
                        "genres": [{"description": "Shooter"}],
                        "categories": [{"description": "Single-player"}],
                        "platforms": {"windows": True},
                        "price_overview": {"currency": "USD", "initial": 999},
                    },
                }
            },
        )
    )

    log_path = tmp_path / DEFAULT_MATCH_LOG_FILENAME
    with _make_fast_http() as http, MatchAuditLog(log_path) as match_log:
        orch = PipelineOrchestrator(
            data_dir=tmp_path,
            gog_client=GogClient(http),
            steam_client=SteamClient(http),
            scorer=MatchScorer(enable_images=False),
            match_log=match_log,
        )
        summary = orch.update(now=datetime(2026, 12, 17, 12, 0, tzinfo=UTC))

    assert summary.retried == 1
    assert summary.matched == 1
    primary = load_json_model(store.steam_to_gog_path, SteamToGogData)
    assert primary.matches["21090"].gog_id == "501"
    with MatchAuditLog(log_path) as match_log:
        rows = match_log.get_by_gog_id("501", limit=1)
        verifiers = {v["name"]: v for v in rows[0]["payload"]["selected_verifiers"]}
        assert verifiers["metadata"]["available"] is True
        assert verifiers["release_date"]["available"] is True
        assert verifiers["features"]["available"] is True
        assert verifiers["price"]["available"] is True


@respx.mock
def test_gog_catalog_page_uses_store_release_date_order() -> None:
    seen_orders: list[str] = []

    def _catalog(request: httpx.Request) -> httpx.Response:
        seen_orders.append(request.url.params.get("order", ""))
        return httpx.Response(200, json={"pages": 1, "products": []})

    respx.get("https://catalog.gog.com/v1/catalog").mock(side_effect=_catalog)
    with _make_fast_http() as http:
        GogClient(http).fetch_catalog_page(page=1)

    assert seen_orders == ["desc:storeReleaseDate"]
