"""End-to-end CLI and orchestrator tests for MatchAuditLog wiring and inspect-log."""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import polars as pl
import respx
from typer.testing import CliRunner

from good_old_finder.cli import app
from good_old_finder.clients.gog import GogClient
from good_old_finder.clients.steam import SteamClient
from good_old_finder.matchers.scorer import DEFAULT_WEIGHTS, MatchScorer
from good_old_finder.models import (
    DecisionVerdict,
    ExcludeReason,
    ForceMatchEntry,
    GogFullDetails,
    ManualOverridesData,
    ScoredCandidate,
)
from good_old_finder.orchestrator import PipelineOrchestrator
from good_old_finder.rate_limiter import PerHostRateLimiter, PoliteHttpClient
from good_old_finder.storage.match_log import DEFAULT_MATCH_LOG_FILENAME, MatchAuditLog
from good_old_finder.storage.store import (
    DataStore,
    assert_no_forbidden_keys,
    compute_next_check_at,
    save_json_atomic,
)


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


class _StubDecisionVerifier:
    model_name = "vllm-sr/d3-mini"

    def __init__(self, verdicts_by_gog_id: dict[str, DecisionVerdict]) -> None:
        self._verdicts = verdicts_by_gog_id

    def decide(
        self,
        gog: GogFullDetails,
        candidates: list[ScoredCandidate],
        *,
        include_images: bool = True,
    ) -> DecisionVerdict:
        return self._verdicts[gog.gog_id]


def test_cli_demo_creates_match_log_and_inspect_log_works(tmp_path: Path) -> None:
    runner = CliRunner()
    demo_dir = tmp_path / "demo-out"
    res = runner.invoke(
        app,
        ["demo", "--limit", "3", "--output-dir", str(demo_dir), "--offline", "--no-images"],
    )
    assert res.exit_code == 0, res.output

    log_path = demo_dir / DEFAULT_MATCH_LOG_FILENAME
    assert log_path.exists()

    with MatchAuditLog(log_path) as log:
        entries = log.query_entries(limit=10)
        assert len(entries) == 3
        by_gog = {entry["gog_id"]: entry for entry in entries}
        assert set(by_gog) == {"1207664643", "1423049311", "999000001"}
        assert by_gog["1207664643"]["placement"] == "steam_to_gog"
        assert by_gog["1207664643"]["steam_appid"] == 292030
        assert by_gog["999000001"]["placement"] == "unmatched_gog"
        assert by_gog["999000001"]["next_check_at"] is not None

        for entry in entries:
            assert entry["run_type"] == "demo"
            assert entry["search_mode"] == "offline fixtures"
            assert entry["candidate_count"] == 1
            assert entry["duration_ms"] is not None
            payload = entry["payload"]
            assert len(payload["candidates"]) == 1
            cand_verifiers = {v["name"] for v in payload["candidates"][0]["verifiers"]}
            assert cand_verifiers == set(DEFAULT_WEIGHTS)
            selected_verifiers = {v["name"] for v in payload["selected_verifiers"]}
            assert selected_verifiers == set(DEFAULT_WEIGHTS)
            assert_no_forbidden_keys(payload)

    # Pretty mode for single GOG ID
    pretty_res = runner.invoke(
        app,
        ["inspect-log", "1207664643", "--log-file", str(log_path), "--pretty"],
    )
    assert pretty_res.exit_code == 0, pretty_res.output
    assert "GOG 1207664643" in pretty_res.output
    assert "The Witcher 3: Wild Hunt" in pretty_res.output
    assert "Steam 292030" in pretty_res.output
    assert "Placement: steam_to_gog" in pretty_res.output

    # JSON mode with filters
    json_res = runner.invoke(
        app,
        [
            "inspect-log",
            "--placement",
            "unmatched_gog",
            "--run-type",
            "demo",
            "--log-file",
            str(log_path),
            "--json",
        ],
    )
    assert json_res.exit_code == 0, json_res.output
    parsed = json.loads(json_res.output)
    assert len(parsed) == 1
    assert parsed[0]["gog_id"] == "999000001"
    assert parsed[0]["placement"] == "unmatched_gog"

    # Empty filter result message in pretty mode
    empty_res = runner.invoke(
        app,
        ["inspect-log", "nonexistent-id", "--log-file", str(log_path)],
    )
    assert empty_res.exit_code == 0, empty_res.output
    assert "No matching log entries found." in empty_res.output


def test_cli_demo_no_log_file_skips_sqlite_and_missing_inspect_exits_1(tmp_path: Path) -> None:
    runner = CliRunner()
    demo_dir = tmp_path / "demo-no-log"
    res = runner.invoke(
        app,
        [
            "demo",
            "--limit",
            "2",
            "--output-dir",
            str(demo_dir),
            "--offline",
            "--no-images",
            "--no-log-file",
        ],
    )
    assert res.exit_code == 0, res.output
    assert not (demo_dir / DEFAULT_MATCH_LOG_FILENAME).exists()

    missing_log = tmp_path / "does_not_exist.sqlite3"
    inspect_res = runner.invoke(app, ["inspect-log", "--log-file", str(missing_log)])
    assert inspect_res.exit_code == 1
    assert "Match audit log not found" in inspect_res.output


@respx.mock
def test_orchestrator_seed_update_overrides_and_decision_verdict_audit_log(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    dataset_path = tmp_path / "steam.csv"
    pl.DataFrame(
        {
            "appid": [292030, 777001, 888001, 999001],
            "name": [
                "The Witcher 3: Wild Hunt",
                "Star Relic",
                "Space Laser Drift",
                "Excluded Steam Candidate",
            ],
        }
    ).write_csv(dataset_path)

    # Pre-seed manual overrides:
    # - GOG 3003 excluded
    # - GOG 4004 force-matched to Steam 12345
    # - Steam 999001 excluded as candidate
    store = DataStore(data_dir)
    save_json_atomic(
        store.overrides_path,
        ManualOverridesData(
            force_exclude_gog={"3003": ExcludeReason(reason="soundtrack bundle")},
            force_match={
                "4004": ForceMatchEntry(
                    steam_appid=12345,
                    gog_url="https://www.gog.com/en/game/forced_classic",
                    reason="verified manual ID mapping",
                )
            },
            force_exclude_steam={"999001": ExcludeReason(reason="wrong regional app")},
        )
    )

    seed_products = [
        {
            "id": "1207664643",
            "title": "The Witcher 3: Wild Hunt",
            "storeLink": "https://www.gog.com/en/game/the_witcher_3_wild_hunt",
            "releaseDate": "2015.05.18",
            "developers": ["CD PROJEKT RED"],
        },
        {
            "id": "2002",
            "title": "GOG Exclusive Relic",
            "storeLink": "https://www.gog.com/en/game/gog_exclusive_relic",
            "releaseDate": "2002.01.01",
            "developers": ["Retro Devs"],
        },
        {
            "id": "3003",
            "title": "Soundtrack Pack",
            "storeLink": "https://www.gog.com/en/game/soundtrack_pack",
        },
        {
            "id": "4004",
            "title": "Forced Classic",
            "storeLink": "https://www.gog.com/en/game/forced_classic",
        },
    ]
    update_products = [
        {
            "id": "5005",
            "title": "Star Relic",
            "storeLink": "https://www.gog.com/en/game/star_relic",
            "releaseDate": "2020.06.01",
            "developers": ["Cosmic Team"],
        },
        *seed_products,
    ]
    catalog_calls = {"n": 0}

    def _catalog_handler(_request: httpx.Request) -> httpx.Response:
        catalog_calls["n"] += 1
        products = seed_products if catalog_calls["n"] == 1 else update_products
        return httpx.Response(200, json={"pages": 1, "products": products})

    respx.get("https://catalog.gog.com/v1/catalog").mock(side_effect=_catalog_handler)

    gog_details_map = {
        "1207664643": {
            "id": 1207664643,
            "title": "The Witcher 3: Wild Hunt",
            "description": {"lead": "<p>Geralt of Rivia explores kingdoms.</p>"},
        },
        "2002": {
            "id": 2002,
            "title": "GOG Exclusive Relic",
            "description": {"lead": "<p>Rare DRM-free adventure.</p>"},
        },
        "5005": {
            "id": 5005,
            "title": "Star Relic",
            "description": {"lead": "<p>Tactical space exploration RPG.</p>"},
        },
    }
    respx.get(url__regex=r"https://api\.gog\.com/products/.*").mock(
        side_effect=lambda req: httpx.Response(
            200, json=gog_details_map[req.url.path.rsplit("/", 1)[-1]]
        )
    )

    def _storesearch_handler(request: httpx.Request) -> httpx.Response:
        term = (request.url.params.get("term") or "").lower()
        if "star relic" in term:
            items = [
                {"type": "app", "id": 999001, "name": "Excluded Steam Candidate"},
                {"type": "app", "id": 777001, "name": "Star Relic"},
                {"type": "app", "id": 888999, "name": "Missing Details App"},
            ]
        else:
            items = [{"type": "app", "id": 888001, "name": "Space Laser Drift"}]
        return httpx.Response(200, json={"total": len(items), "items": items})

    respx.get("https://store.steampowered.com/api/storesearch/").mock(
        side_effect=_storesearch_handler
    )

    steam_details_map = {
        "292030": {
            "steam_appid": 292030,
            "name": "The Witcher 3: Wild Hunt",
            "short_description": "Geralt of Rivia explores kingdoms.",
            "release_date": {"coming_soon": False, "date": "May 18, 2015"},
            "developers": ["CD PROJEKT RED"],
        },
        "777001": {
            "steam_appid": 777001,
            "name": "Star Relic: Definitive Edition",
            "short_description": "Turn-based strategy across deep space sectors.",
            "release_date": {"coming_soon": False, "date": "Nov 15, 2021"},
            "developers": ["Cosmic Interactive"],
        },
        "888001": {
            "steam_appid": 888001,
            "name": "Space Laser Drift",
            "short_description": "Arcade racing.",
            "release_date": {"coming_soon": False, "date": "Jan 10, 2024"},
            "developers": ["Speed Corp"],
        },
    }

    def _appdetails_handler(request: httpx.Request) -> httpx.Response:
        appid = request.url.params.get("appids") or ""
        if appid not in steam_details_map:
            return httpx.Response(200, json={appid: {"success": False}})
        return httpx.Response(
            200, json={appid: {"success": True, "data": steam_details_map[appid]}}
        )

    respx.get("https://store.steampowered.com/api/appdetails").mock(
        side_effect=_appdetails_handler
    )

    verdicts = {
        "1207664643": DecisionVerdict(
            selected_appid=292030,
            candidate_appid=292030,
            is_match=True,
            confidence=0.94,
            noul_probability=0.94,
            model_name="vllm-sr/d3-mini",
            reason="matched title and developer",
            choice_key="app_292030",
            choice_probabilities={"none": 0.05, "app_292030": 0.94},
            images_sent=0,
            text_only_fallback=True,
        ),
        "2002": DecisionVerdict(
            selected_appid=None,
            candidate_appid=None,
            is_match=False,
            confidence=0.88,
            noul_probability=0.12,
            model_name="vllm-sr/d3-mini",
            reason="different genre and title",
            choice_key="none",
            choice_probabilities={"none": 0.88},
            images_sent=0,
            text_only_fallback=False,
        ),
        "5005": DecisionVerdict(
            selected_appid=777001,
            candidate_appid=777001,
            is_match=True,
            confidence=0.91,
            noul_probability=0.91,
            model_name="vllm-sr/d3-mini",
            reason="exact Star Relic match",
            choice_key="app_777001",
            choice_probabilities={"none": 0.06, "app_777001": 0.91},
            images_sent=0,
            text_only_fallback=False,
        ),
    }

    log_path = data_dir / DEFAULT_MATCH_LOG_FILENAME
    http = _make_fast_http()
    try:
        with MatchAuditLog(log_path) as log:
            seed_rng_val = 99
            orch = PipelineOrchestrator(
                data_dir=data_dir,
                gog_client=GogClient(http),
                steam_client=SteamClient(http),
                scorer=MatchScorer(enable_images=False),
                decision_verifier=_StubDecisionVerifier(verdicts),
                match_log=log,
                rng=random.Random(seed_rng_val),
            )
            expected_rng = random.Random(seed_rng_val)

            t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
            expected_seed_next = compute_next_check_at(1, t0, rng=expected_rng)
            seed_summary = orch.seed(dataset_path=dataset_path, now=t0)
            assert seed_summary.processed == 4

            seed_entries = {e["gog_id"]: e for e in log.query_entries(run_type="seed", limit=10)}
            assert set(seed_entries) == {"1207664643", "2002", "3003", "4004"}
            assert seed_entries["3003"]["placement"] == "excluded"
            assert seed_entries["3003"]["manual_status"] == "excluded"
            assert seed_entries["3003"]["decision_band"] == "manual_override"
            assert seed_entries["3003"]["search_mode"] == "manual_override"

            assert seed_entries["4004"]["placement"] == "steam_to_gog"
            assert seed_entries["4004"]["steam_appid"] == 12345
            assert seed_entries["4004"]["manual_status"] == "matched"
            assert seed_entries["4004"]["decision_verified"] is True
            assert seed_entries["4004"]["decision_model"] == "manual_override"
            assert seed_entries["4004"]["reason"] == "verified manual ID mapping"

            assert seed_entries["2002"]["placement"] == "unmatched_gog"
            assert seed_entries["2002"]["search_mode"] == "local Steam index"
            assert seed_entries["2002"]["next_check_at"] == expected_seed_next

            # Advance 7 days (>= 6-day cooldown) so 2002 is retried alongside new game 5005
            t1 = t0 + timedelta(days=7)
            expected_retry_next = compute_next_check_at(2, t1, rng=expected_rng)
            update_summary = orch.update(now=t1)
            assert update_summary.retried == 1

            update_entries = {
                e["gog_id"]: e for e in log.query_entries(run_type="update", limit=10)
            }
            assert set(update_entries) == {"5005", "2002"}

            e5005 = update_entries["5005"]
            assert e5005["search_mode"] == "Steam storesearch"
            assert e5005["placement"] == "steam_to_gog"
            assert e5005["steam_appid"] == 777001
            assert e5005["decision_verified"] is True
            assert e5005["decision_model"] == "vllm-sr/d3-mini"
            assert e5005["decision_confidence"] == 0.91
            assert e5005["payload"]["excluded_steam_candidates"] == [999001]
            assert e5005["payload"]["steam_details_missing"] == [888999]
            assert e5005["payload"]["decision_verdict"]["choice_key"] == "app_777001"
            assert e5005["payload"]["decision_verdict"]["choice_probabilities"] == {
                "none": 0.06,
                "app_777001": 0.91,
            }

            e2002_retry = update_entries["2002"]
            assert e2002_retry["next_check_at"] == expected_retry_next
            assert e2002_retry["payload"]["decision_verdict"]["choice_key"] == "none"

            # match_one (without local_index) records run_type="match-one" via Steam storesearch
            orch_live = PipelineOrchestrator(
                data_dir=data_dir,
                gog_client=GogClient(http),
                steam_client=SteamClient(http),
                scorer=MatchScorer(enable_images=False),
                decision_verifier=_StubDecisionVerifier(verdicts),
                match_log=log,
            )
            orch_live.match_one("5005")
            m1_entries = log.query_entries(run_type="match-one", limit=5)
            assert len(m1_entries) == 1
            assert m1_entries[0]["gog_id"] == "5005"
            assert m1_entries[0]["search_mode"] == "Steam storesearch"
            assert m1_entries[0]["payload"]["steam_details_missing"] == [999001, 888999]
    finally:
        http.close()
