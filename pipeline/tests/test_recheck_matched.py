"""Tests for score-weighted matched-game recheck sampling, orchestration, and CLI."""

from __future__ import annotations

import json
import random
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from good_old_finder.cli import app
from good_old_finder.clients.gog import GogClient
from good_old_finder.clients.steam import SteamClient
from good_old_finder.matchers.decision_rate_limiter import DecisionQuotaExhaustedError
from good_old_finder.matchers.scorer import MatchScorer
from good_old_finder.models import (
    CatalogSyncState,
    DecisionVerdict,
    ForceMatchEntry,
    GogCatalogCacheData,
    GogCatalogGameEntry,
    GogFullDetails,
    InProgressRunState,
    ManualOverridesData,
    ScoredCandidate,
    SteamToGogData,
    UnmatchedGogData,
)
from good_old_finder.orchestrator import PipelineOrchestrator
from good_old_finder.rate_limiter import PerHostRateLimiter, PoliteHttpClient
from good_old_finder.storage.match_log import DEFAULT_MATCH_LOG_FILENAME, MatchAuditLog
from good_old_finder.storage.recheck_sampler import (
    compute_recheck_weight,
    normalize_excluded_decision_models,
    select_matched_recheck_batch,
)
from good_old_finder.storage.store import DataStore, assert_no_forbidden_keys, load_json_model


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


def _entry(
    gog_id: str,
    *,
    title: str = "Game",
    status: str = "matched",
    steam_appid: int | None = 1000,
    match_score: float | None = 0.75,
    decision_verified: bool = True,
    decision_model: str | None = "vllm-sr/d3-mini",
) -> GogCatalogGameEntry:
    return GogCatalogGameEntry(
        gog_id=gog_id,
        title=title,
        url=f"https://www.gog.com/en/game/game_{gog_id}",
        first_seen_at="2026-12-01T00:00:00Z",
        last_seen_at="2026-12-01T00:00:00Z",
        status=status,  # type: ignore[arg-type]
        steam_appid=steam_appid,
        match_score=match_score,
        decision_verified=decision_verified,
        decision_model=decision_model,
        decision_verified_at="2026-12-01T00:00:00Z" if decision_verified else None,
        decision_confidence=0.9 if decision_verified else None,
    )


def test_compute_recheck_weight_strictly_decreases_with_score() -> None:
    scores = [0.0, 0.3, 0.5, 0.7, 0.8, 0.9, 0.95, 1.0]
    weights = [compute_recheck_weight(s) for s in scores]
    assert all(w > 0.0 for w in weights)
    for earlier, later in zip(weights[:-1], weights[1:], strict=True):
        assert earlier > later

    # Lower-scoring matches have dramatically higher selection weight than 0.90+ matches.
    assert compute_recheck_weight(0.50) / compute_recheck_weight(0.90) > 80.0
    assert compute_recheck_weight(0.50) / compute_recheck_weight(0.95) > 500.0

    # weight_power == 0.0 yields uniform weights.
    assert compute_recheck_weight(0.2, weight_power=0.0) == pytest.approx(1.0)
    assert compute_recheck_weight(0.99, weight_power=0.0) == pytest.approx(1.0)

    with pytest.raises(ValueError, match="weight_power"):
        compute_recheck_weight(0.5, weight_power=-1.0)
    with pytest.raises(ValueError, match="epsilon"):
        compute_recheck_weight(0.5, epsilon=0.0)


def test_sampler_is_position_independent_across_entire_cache() -> None:
    # 1000 identical-score games split into first half and second half.
    cache = GogCatalogCacheData(
        games={
            f"{i:04d}": _entry(f"{i:04d}", match_score=0.75)
            for i in range(1000)
        }
    )
    rng = random.Random(2026)
    first_half_picks = 0
    second_half_picks = 0
    trials = 300
    batch_size = 50
    for _ in range(trials):
        sel = select_matched_recheck_batch(cache, batch_size=batch_size, rng=rng)
        assert sel.eligible_count == 1000
        assert len(sel.selected_ids) == batch_size
        assert len(set(sel.selected_ids)) == batch_size
        for gid in sel.selected_ids:
            if int(gid) < 500:
                first_half_picks += 1
            else:
                second_half_picks += 1

    total = first_half_picks + second_half_picks
    second_half_ratio = second_half_picks / total
    # True expectation is 0.50; allow generous Monte Carlo margin [0.47, 0.53].
    assert 0.47 <= second_half_ratio <= 0.53

    # Reversing cache JSON dict order produces the exact same sample for a fixed RNG seed.
    reversed_cache = GogCatalogCacheData(
        games=dict(reversed(list(cache.games.items())))
    )
    sel_a = select_matched_recheck_batch(cache, batch_size=25, rng=random.Random(77))
    sel_b = select_matched_recheck_batch(reversed_cache, batch_size=25, rng=random.Random(77))
    assert sel_a.selected_ids == sel_b.selected_ids


def test_sampler_strongly_prefers_lower_scores_over_higher_scores() -> None:
    games: dict[str, GogCatalogGameEntry] = {}
    for i in range(50):
        games[f"low_{i:02d}"] = _entry(f"low_{i:02d}", match_score=0.50)
        games[f"high_{i:02d}"] = _entry(f"high_{i:02d}", match_score=0.90)
    cache = GogCatalogCacheData(games=games)

    rng = random.Random(99)
    counts: Counter[str] = Counter()
    for _ in range(400):
        sel = select_matched_recheck_batch(cache, batch_size=10, rng=rng)
        for gid in sel.selected_ids:
            counts["low" if gid.startswith("low_") else "high"] += 1

    assert counts["low"] + counts["high"] == 4000
    assert counts["low"] > 3800
    assert counts["high"] > 0  # High-score matches remain non-zero probability


def test_sampler_filters_score_range_status_and_excluded_models() -> None:
    cache = GogCatalogCacheData(
        games={
            "g_low": _entry("g_low", match_score=0.55, decision_model="vllm-sr/d3-mini"),
            "g_mid_d3": _entry("g_mid_d3", match_score=0.65, decision_model="vllm-sr/d3-mini"),
            "g_mid_gem": _entry(
                "g_mid_gem", match_score=0.70, decision_model="gemini/gemini-decision-2"
            ),
            "g_mid_unver": _entry(
                "g_mid_unver", match_score=0.75, decision_verified=False, decision_model=None
            ),
            "g_high_edge": _entry(
                "g_high_edge", match_score=0.80, decision_model="auto_high_score"
            ),
            "g_too_high": _entry("g_too_high", match_score=0.98, decision_model="auto_high_score"),
            "g_potential": _entry(
                "g_potential",
                status="potential_match",
                match_score=0.68,
                decision_model="vllm-sr/d3-mini",
            ),
            "g_unmatched": _entry(
                "g_unmatched", status="unmatched", steam_appid=None, match_score=0.65
            ),
            "g_excluded": _entry(
                "g_excluded", status="excluded", steam_appid=None, match_score=None
            ),
        }
    )

    # Default range [0.0, 0.95] excludes > 0.95, potential_match, unmatched, excluded.
    sel_default = select_matched_recheck_batch(cache, batch_size=50, rng=random.Random(1))
    assert set(sel_default.selected_ids) == {
        "g_low",
        "g_mid_d3",
        "g_mid_gem",
        "g_mid_unver",
        "g_high_edge",
    }

    # Range [0.6, 0.8] inclusive + exclude hf/d3-mini (alias for vllm-sr/d3-mini) & gemini.
    sel_filtered = select_matched_recheck_batch(
        cache,
        batch_size=50,
        min_score=0.6,
        max_score=0.8,
        exclude_decision_models=["hf/d3-mini", "gemini/gemini-decision-2"],
        rng=random.Random(1),
    )
    assert set(sel_filtered.selected_ids) == {"g_mid_unver", "g_high_edge"}

    # Comma-separated exclusion including sentinel auto_high_score + include_potential=True.
    sel_csv = select_matched_recheck_batch(
        cache,
        batch_size=50,
        min_score=0.6,
        max_score=0.8,
        exclude_decision_models=["gemini/gemini-decision-2,auto_high_score"],
        include_potential=True,
        rng=random.Random(1),
    )
    assert set(sel_csv.selected_ids) == {"g_mid_d3", "g_mid_unver", "g_potential"}

    # Alias normalization sanity check.
    norm = normalize_excluded_decision_models(["hf/d3-mini, gemini/gemini-decision-2"])
    assert "vllm-sr/d3-mini" in norm
    assert "gemini/gemini-decision-2" in norm

    # Validation errors.
    with pytest.raises(ValueError, match="batch_size"):
        select_matched_recheck_batch(cache, batch_size=-1)
    with pytest.raises(ValueError, match="min_score"):
        select_matched_recheck_batch(cache, min_score=0.8, max_score=0.6)
    with pytest.raises(ValueError, match="max_score"):
        select_matched_recheck_batch(cache, max_score=1.5)


class _StubVerifier:
    def __init__(self, model_name: str, verdicts: dict[str, DecisionVerdict | Exception]) -> None:
        self.model_name = model_name
        self._verdicts = verdicts
        self.calls: list[str] = []

    def decide(
        self,
        gog: GogFullDetails,
        candidates: list[ScoredCandidate],
        *,
        include_images: bool = True,
    ) -> DecisionVerdict:
        self.calls.append(gog.gog_id)
        outcome = self._verdicts[gog.gog_id]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@respx.mock
def test_orchestrator_recheck_matched_updates_cache_preserves_sync_state_and_logs(
    tmp_path: Path,
) -> None:
    store = DataStore(tmp_path)
    active_run = InProgressRunState(
        run_type="update",
        started_at="2026-12-10T00:00:00Z",
        catalog_page=4,
        catalog_done=False,
    )
    cache = GogCatalogCacheData(
        updated_at="2026-12-10T00:00:00Z",
        sync_state=CatalogSyncState(in_progress_run=active_run),
        games={
            "101": _entry(
                "101",
                title="Witcher Three",
                steam_appid=292030,
                match_score=0.80,
                decision_model="vllm-sr/d3-mini",
            ),
            "102": _entry(
                "102",
                title="False Positive Classic",
                steam_appid=999999,
                match_score=0.55,
                decision_model="vllm-sr/d3-mini",
            ),
            "103": _entry(
                "103",
                title="Pinned Manual Game",
                steam_appid=555555,
                match_score=0.60,
                decision_model="manual_override",
            ),
        },
    )
    overrides = ManualOverridesData(
        force_match={
            "103": ForceMatchEntry(
                steam_appid=555555,
                gog_url="https://www.gog.com/en/game/game_103",
                reason="pinned",
            )
        }
    )
    store.save_all(cache, UnmatchedGogData(), SteamToGogData(), overrides=overrides)

    # Mock live GOG + Steam APIs for 101 (remains matched) and 102 (becomes unmatched).
    respx.get("https://catalog.gog.com/v1/catalog").mock(
        return_value=httpx.Response(200, json={"pages": 1, "products": []})
    )
    respx.get("https://api.gog.com/products/101").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 101,
                "title": "Witcher Three",
                "links": {"product_card": "https://www.gog.com/en/game/game_101"},
                "release_date": "2015-05-18T00:00:00+0000",
                "description": {"lead": "Play as Geralt of Rivia in a vast fantasy RPG world."},
                "screenshots": [],
            },
        )
    )
    respx.get(
        "https://store.steampowered.com/api/storesearch/",
        params={"term": "Witcher Three", "l": "english", "cc": "US"},
    ).mock(
        return_value=httpx.Response(
            200, json={"items": [{"id": 292030, "name": "Witcher Three"}]}
        )
    )
    respx.get(
        "https://store.steampowered.com/api/appdetails",
        params={"appids": "292030", "l": "english", "cc": "US"},
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "292030": {
                    "success": True,
                    "data": {
                        "steam_appid": 292030,
                        "name": "Witcher Three",
                        "short_description": "Play as Geralt of Rivia in a vast fantasy RPG world.",
                        "release_date": {"date": "May 18, 2015", "coming_soon": False},
                    },
                }
            },
        )
    )

    respx.get("https://api.gog.com/products/102").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 102,
                "title": "False Positive Classic",
                "links": {"product_card": "https://www.gog.com/en/game/game_102"},
                "release_date": "1998-05-01T00:00:00+0000",
                "description": {"lead": "Old school space strategy game."},
                "screenshots": [],
            },
        )
    )
    respx.get(
        "https://store.steampowered.com/api/storesearch/",
        params={"term": "False Positive Classic", "l": "english", "cc": "US"},
    ).mock(return_value=httpx.Response(200, json={"items": []}))
    respx.get(
        "https://store.steampowered.com/api/storesearch/",
        params={"term": "false positive classic", "l": "english", "cc": "US"},
    ).mock(return_value=httpx.Response(200, json={"items": []}))
    respx.get(
        "https://store.steampowered.com/api/storesearch/",
        params={"term": "game 102", "l": "english", "cc": "US"},
    ).mock(return_value=httpx.Response(200, json={"items": []}))
    respx.get(
        "https://store.steampowered.com/api/appdetails",
        params={"appids": "999999", "l": "english", "cc": "US"},
    ).mock(return_value=httpx.Response(200, json={"999999": {"success": False}}))

    log_path = tmp_path / DEFAULT_MATCH_LOG_FILENAME
    ref_now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    with _make_fast_http() as http, MatchAuditLog(log_path) as match_log:
        orch = PipelineOrchestrator(
            data_dir=tmp_path,
            gog_client=GogClient(http),
            steam_client=SteamClient(http),
            scorer=MatchScorer(enable_images=False),
            match_log=match_log,
            rng=random.Random(42),
        )
        summary = orch.recheck_matched(batch_size=10, now=ref_now)

    # Manual-pinned 103 is excluded from eligibility; 101 & 102 are both processed.
    assert summary.rechecked_eligible == 2
    assert summary.rechecked_selected == 2
    assert summary.processed == 2
    assert summary.matched == 1
    assert summary.unmatched == 1
    assert summary.rechecked_changed == 1
    assert summary.output_matches == 2  # 101 (matched) + 103 (manual force_match)

    reloaded_cache, reloaded_unmatched, _ = store.load_all()
    assert reloaded_cache.sync_state.in_progress_run == active_run
    assert reloaded_cache.games["101"].status == "matched"
    assert reloaded_cache.games["101"].first_seen_at == "2026-12-01T00:00:00Z"
    assert reloaded_cache.games["101"].last_seen_at == "2026-12-17T12:00:00Z"
    assert reloaded_cache.games["102"].status == "unmatched"
    assert reloaded_cache.games["102"].steam_appid is None
    assert "102" in reloaded_unmatched.entries

    primary = load_json_model(store.steam_to_gog_path, SteamToGogData)
    assert set(primary.matches.keys()) == {"292030", "555555"}
    assert_no_forbidden_keys(json.loads(store.catalog_cache_path.read_text(encoding="utf-8")))

    with MatchAuditLog(log_path) as match_log:
        rows = match_log.query_entries(run_type="recheck-matched", limit=10)
        assert {row["gog_id"] for row in rows} == {"101", "102"}


@respx.mock
def test_orchestrator_recheck_matched_decision_model_and_quota_checkpoint(tmp_path: Path) -> None:
    store = DataStore(tmp_path)
    cache = GogCatalogCacheData(
        games={
            "201": _entry("201", title="Alpha Game", steam_appid=111, match_score=0.55),
            "202": _entry("202", title="Beta Game", steam_appid=222, match_score=0.55),
        }
    )
    store.save_all(cache, UnmatchedGogData(), SteamToGogData())

    respx.get("https://catalog.gog.com/v1/catalog").mock(
        return_value=httpx.Response(200, json={"pages": 1, "products": []})
    )
    for gog_id, title, appid in [("201", "Alpha Game", 111), ("202", "Beta Game", 222)]:
        respx.get(f"https://api.gog.com/products/{gog_id}").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": int(gog_id),
                    "title": title,
                    "links": {"product_card": f"https://www.gog.com/en/game/game_{gog_id}"},
                    "description": {"lead": "Different text so heuristic score lands in Band B."},
                    "screenshots": [],
                },
            )
        )
        respx.get(
            "https://store.steampowered.com/api/storesearch/",
            params={"term": title, "l": "english", "cc": "US"},
        ).mock(return_value=httpx.Response(200, json={"items": [{"id": appid, "name": title}]}))
        respx.get(
            "https://store.steampowered.com/api/appdetails",
            params={"appids": str(appid), "l": "english", "cc": "US"},
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    str(appid): {
                        "success": True,
                        "data": {
                            "steam_appid": appid,
                            "name": title,
                            "short_description": "Completely unrelated steam blurb for band B.",
                        },
                    }
                },
            )
        )

    # First selected game succeeds with Gemini; second hits per-run quota.
    rng_probe = random.Random(5)
    order = select_matched_recheck_batch(cache, batch_size=2, rng=rng_probe).selected_ids
    first_id, second_id = order[0], order[1]
    first_appid = 111 if first_id == "201" else 222

    verifier = _StubVerifier(
        model_name="gemini/gemini-decision-2",
        verdicts={
            first_id: DecisionVerdict(
                selected_appid=first_appid,
                candidate_appid=first_appid,
                is_match=True,
                confidence=0.92,
                noul_probability=0.92,
                model_name="gemini/gemini-decision-2",
                reason="confirmed by gemini",
            ),
            second_id: DecisionQuotaExhaustedError(
                requests_used=1,
                rpd_limit=1,
                model_name="gemini/gemini-decision-2",
            ),
        },
    )

    with _make_fast_http() as http:
        orch = PipelineOrchestrator(
            data_dir=tmp_path,
            gog_client=GogClient(http),
            steam_client=SteamClient(http),
            scorer=MatchScorer(enable_images=False),
            decision_verifier=verifier,
        )
        summary = orch.recheck_matched(batch_size=2, rng=random.Random(5))

    assert summary.quota_exhausted is True
    assert summary.processed == 1
    reloaded_cache, _, _ = store.load_all()
    assert reloaded_cache.games[first_id].decision_model == "gemini/gemini-decision-2"
    assert reloaded_cache.games[second_id].decision_model == "vllm-sr/d3-mini"


def test_orchestrator_recheck_matched_empty_or_zero_batch_does_not_touch_disk(
    tmp_path: Path,
) -> None:
    store = DataStore(tmp_path)
    cache = GogCatalogCacheData(
        updated_at="2026-12-01T00:00:00Z",
        games={"101": _entry("101", match_score=0.70)},
    )
    store.save_all(cache, UnmatchedGogData(), SteamToGogData())
    before_text = store.catalog_cache_path.read_text(encoding="utf-8")

    with _make_fast_http() as http:
        orch = PipelineOrchestrator(
            data_dir=tmp_path,
            gog_client=GogClient(http),
            steam_client=SteamClient(http),
            scorer=MatchScorer(enable_images=False),
        )
        summary = orch.recheck_matched(batch_size=0)

    assert summary.rechecked_eligible == 1
    assert summary.rechecked_selected == 0
    assert summary.processed == 0
    assert store.catalog_cache_path.read_text(encoding="utf-8") == before_text


@respx.mock
def test_cli_recheck_matched_and_validation(tmp_path: Path) -> None:
    runner = CliRunner()

    # Invalid score range fails fast with exit code 2.
    bad_res = runner.invoke(
        app,
        [
            "recheck-matched",
            "--data-dir",
            str(tmp_path),
            "--min-score",
            "0.9",
            "--max-score",
            "0.5",
        ],
    )
    assert bad_res.exit_code == 2
    assert "--min-score" in bad_res.output

    # Seed two matched games; exclude one via --exclude-decision-model.
    store = DataStore(tmp_path)
    cache = GogCatalogCacheData(
        games={
            "301": _entry(
                "301",
                title="Target Indie",
                steam_appid=3010,
                match_score=0.72,
                decision_model="vllm-sr/d3-mini",
            ),
            "302": _entry(
                "302",
                title="Already Gemini",
                steam_appid=3020,
                match_score=0.62,
                decision_model="gemini/gemini-decision-2",
            ),
        }
    )
    store.save_all(cache, UnmatchedGogData(), SteamToGogData())

    respx.get("https://catalog.gog.com/v1/catalog").mock(
        return_value=httpx.Response(200, json={"pages": 1, "products": []})
    )
    respx.get("https://api.gog.com/products/301").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 301,
                "title": "Target Indie",
                "links": {"product_card": "https://www.gog.com/en/game/game_301"},
                "release_date": "2020-01-10T00:00:00+0000",
                "description": {"lead": "A charming puzzle adventure in a sunken city."},
                "screenshots": [],
            },
        )
    )
    respx.get(
        "https://store.steampowered.com/api/storesearch/",
        params={"term": "Target Indie", "l": "english", "cc": "US"},
    ).mock(
        return_value=httpx.Response(
            200, json={"items": [{"id": 3010, "name": "Target Indie"}]}
        )
    )
    respx.get(
        "https://store.steampowered.com/api/appdetails",
        params={"appids": "3010", "l": "english", "cc": "US"},
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "3010": {
                    "success": True,
                    "data": {
                        "steam_appid": 3010,
                        "name": "Target Indie",
                        "short_description": "A charming puzzle adventure in a sunken city.",
                        "release_date": {"date": "Jan 10, 2020", "coming_soon": False},
                    },
                }
            },
        )
    )

    res = runner.invoke(
        app,
        [
            "recheck-matched",
            "--data-dir",
            str(tmp_path),
            "--batch-size",
            "10",
            "--min-score",
            "0.6",
            "--max-score",
            "0.8",
            "--exclude-decision-model",
            "gemini/gemini-decision-2",
            "--seed",
            "123",
            "--no-images",
            "--quiet",
        ],
    )
    assert res.exit_code == 0, res.output
    assert "eligible=1, selected=1, processed=1" in res.output

    # Verify inspect-log finds the recheck-matched entry.
    log_path = tmp_path / DEFAULT_MATCH_LOG_FILENAME
    inspect_res = runner.invoke(
        app,
        [
            "inspect-log",
            "--run-type",
            "recheck-matched",
            "--log-file",
            str(log_path),
            "--json",
        ],
    )
    assert inspect_res.exit_code == 0, inspect_res.output
    rows = json.loads(inspect_res.output)
    assert len(rows) == 1
    assert rows[0]["gog_id"] == "301"
    assert rows[0]["run_type"] == "recheck-matched"
