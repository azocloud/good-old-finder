"""Tests for Decision 3.0 (d3-mini) verifier, score-band routing, and backfill."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from good_old_finder.clients.gog import GogClient
from good_old_finder.clients.steam import SteamClient
from good_old_finder.matchers.decision_model import (
    D3DecisionVerifier,
    build_d3_request,
    parse_d3_response,
)
from good_old_finder.matchers.decision_router import resolve_match_decision
from good_old_finder.matchers.scorer import MatchScorer
from good_old_finder.models import (
    DecisionVerdict,
    GogFullDetails,
    MatchDecision,
    ScoredCandidate,
    SteamFullDetails,
    SteamToGogData,
)
from good_old_finder.orchestrator import PipelineOrchestrator
from good_old_finder.rate_limiter import PerHostRateLimiter, PoliteHttpClient
from good_old_finder.storage.store import load_json_model


def _sample_gog(gog_id: str = "1001", title: str = "Star Odyssey") -> GogFullDetails:
    return GogFullDetails(
        gog_id=gog_id,
        title=title,
        url="https://www.gog.com/en/game/star_odyssey",
        description="<p>Explore distant star systems and build ships.</p>",
        release_date="2020-05-10",
        developers=["Nebula Works"],
        publishers=["Nebula Publishing"],
        genres=["Strategy", "RPG"],
        cover_url="https://images.gog-statics.com/cover.jpg",
    )


def _sample_candidate(
    appid: int,
    name: str,
    combined_score: float,
    *,
    matched: bool = False,
) -> ScoredCandidate:
    steam = SteamFullDetails(
        appid=appid,
        name=name,
        short_description="Explore star systems and build starships.",
        release_date="May 10, 2020",
        developers=["Nebula Works"],
        publishers=["Nebula Publishing"],
        genres=["Strategy", "RPG"],
        header_image=f"https://shared.akamai.steamstatic.com/steam/apps/{appid}/header.jpg",
    )
    decision = MatchDecision(
        gog_id="1001",
        steam_appid=appid if matched else None,
        matched=matched,
        match_tier="primary" if matched else "none",
        combined_score=combined_score,
        reason="heuristic",
    )
    return ScoredCandidate(steam=steam, decision=decision)


class _StubModel:
    def __init__(self, responses: list[dict[str, Any]], *, fail_with_images: bool = False) -> None:
        self._responses = list(responses)
        self._fail_with_images = fail_with_images
        self.calls: list[dict[str, Any]] = []

    def system_one(
        self,
        *,
        state: Any,
        questions: dict[str, Any],
        images: list[Any] | None = None,
        videos: list[Any] | None = None,
    ) -> dict[str, Any]:
        self.calls.append({"state": state, "questions": questions, "images": images})
        if self._fail_with_images and images:
            raise RuntimeError("image download failed")
        return self._responses.pop(0)


class _RecordingVerifier:
    def __init__(self, verdict: DecisionVerdict) -> None:
        self.model_name = verdict.model_name
        self._verdict = verdict
        self.call_count = 0

    def decide(
        self,
        gog: GogFullDetails,
        candidates: list[ScoredCandidate],
        *,
        include_images: bool = True,
    ) -> DecisionVerdict:
        self.call_count += 1
        return self._verdict


def test_build_and_parse_d3_request_and_image_fallback() -> None:
    gog = _sample_gog()
    cands = [
        _sample_candidate(111, "Star Odyssey Classic", 0.50),
        _sample_candidate(222, "Star Odyssey II", 0.45),
    ]
    state, questions, images = build_d3_request(gog, cands, include_images=True)
    assert state["gog_game"]["title"] == "Star Odyssey"
    assert len(state["steam_candidates"]) == 2
    assert set(questions.keys()) == {"best_candidate", "is_match"}
    assert "app_111" in questions["best_candidate"]["criteria"]
    assert "none" in questions["best_candidate"]["criteria"]
    assert len(images) == 3

    stub = _StubModel(
        [
            {
                "model": "vllm-sr/d3-mini",
                "answers": {
                    "best_candidate": {
                        "type": "choice",
                        "choice": "app_111",
                        "probabilities": {"none": 0.05, "app_111": 0.90, "app_222": 0.05},
                    },
                    "is_match": {"type": "noul", "noul": 0.88},
                },
            }
        ],
        fail_with_images=True,
    )
    verifier = D3DecisionVerifier(model=stub)
    verdict = verifier.decide(gog, cands, include_images=True)
    assert len(stub.calls) == 2
    assert stub.calls[0]["images"] is not None
    assert stub.calls[1]["images"] is None
    assert verdict.is_match is True
    assert verdict.selected_appid == 111
    assert verdict.confidence == 0.88

    err_verdict = parse_d3_response(
        {"answers": {"best_candidate": {"error": "max_length_exceeded", "message": "too long"}}},
        cands,
        model_name="vllm-sr/d3-mini",
    )
    assert err_verdict.is_match is False
    assert err_verdict.selected_appid is None


def test_d3_missing_dependency_error_is_actionable(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real_import = builtins.__import__

    def _block_transformers(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "transformers":
            raise ImportError("No module named 'transformers'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_transformers)
    verifier = D3DecisionVerifier()
    with pytest.raises(RuntimeError, match="decision-model"):
        verifier.decide(_sample_gog(), [_sample_candidate(111, "Star Odyssey", 0.6)])


def test_resolve_match_decision_score_bands() -> None:
    gog = _sample_gog()

    # 1) > 0.95 auto-accept skips decision model
    v_high = _RecordingVerifier(
        DecisionVerdict(
            selected_appid=111, is_match=True, confidence=0.9, model_name="vllm-sr/d3-mini"
        )
    )
    res_high = resolve_match_decision(
        gog, [_sample_candidate(111, "Star Odyssey", 0.97, matched=True)], v_high
    )
    assert v_high.call_count == 0
    assert res_high.matched is True
    assert res_high.match_tier == "primary"
    assert res_high.decision_verified is True
    assert res_high.decision_model == "auto_high_score"

    # 2) 0.20..0.95 asks decision model and chooses single AppID among candidates
    v_mid = _RecordingVerifier(
        DecisionVerdict(
            selected_appid=222, is_match=True, confidence=0.81, model_name="vllm-sr/d3-mini"
        )
    )
    res_mid = resolve_match_decision(
        gog,
        [
            _sample_candidate(111, "Wrong Candidate", 0.62),
            _sample_candidate(222, "Star Odyssey", 0.58),
        ],
        v_mid,
    )
    assert v_mid.call_count == 1
    assert res_mid.matched is True
    assert res_mid.match_tier == "primary"
    assert res_mid.steam_appid == 222
    assert res_mid.decision_verified is True

    # 3) < 0.20 with >= 1 candidate rescued by decision model goes to potential ONLY
    v_low = _RecordingVerifier(
        DecisionVerdict(
            selected_appid=333, is_match=True, confidence=0.72, model_name="vllm-sr/d3-mini"
        )
    )
    res_low = resolve_match_decision(
        gog, [_sample_candidate(333, "Localized Alias Title", 0.14)], v_low
    )
    assert v_low.call_count == 1
    assert res_low.matched is False
    assert res_low.match_tier == "potential"
    assert res_low.steam_appid == 333
    assert res_low.decision_verified is True

    # 4) 0 candidates skips decision model
    v_empty = _RecordingVerifier(
        DecisionVerdict(
            selected_appid=None, is_match=False, confidence=1.0, model_name="vllm-sr/d3-mini"
        )
    )
    res_empty = resolve_match_decision(gog, [], v_empty)
    assert v_empty.call_count == 0
    assert res_empty.match_tier == "none"
    assert res_empty.decision_verified is True


@respx.mock
def test_weekly_backfill_only_rechecks_unverified_entries(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    now = [100.0]
    limiter = PerHostRateLimiter(
        clock=lambda: now[0],
        sleep_fn=lambda s: now.__setitem__(0, now[0] + s),
    )
    http = PoliteHttpClient(rate_limiter=limiter, sleep_fn=lambda s: now.__setitem__(0, now[0] + s))

    catalog_state = {
        "products": [
            {
                "id": "10",
                "title": "Verified Classic",
                "storeLink": "https://www.gog.com/en/game/verified_classic",
                "releaseDate": "2018.01.01",
                "developers": ["Studio A"],
                "publishers": ["Studio A"],
                "genres": [{"name": "RPG"}],
            }
        ]
    }
    respx.get("https://catalog.gog.com/v1/catalog").mock(
        side_effect=lambda req: httpx.Response(
            200, json={"pages": 1, "products": catalog_state["products"]}
        )
    )
    respx.get("https://api.gog.com/products/10").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 10,
                "title": "Verified Classic",
                "description": {"lead": "Epic classic RPG adventure."},
            },
        )
    )
    respx.get("https://api.gog.com/products/20").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 20,
                "title": "Needs Verification",
                "description": {"lead": "Space puzzle adventure."},
            },
        )
    )
    respx.get("https://api.gog.com/products/30").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 30,
                "title": "Xyzzy",
                "description": {"lead": "Klingon poetry anthology interactive novel."},
            },
        )
    )

    def _steam_search(request: httpx.Request) -> httpx.Response:
        term = request.url.params.get("term", "")
        if "Verified" in term:
            items = [{"id": 10010, "name": "Verified Classic"}]
        elif "Needs" in term:
            items = [{"id": 10020, "name": "Needs Verification"}]
        else:
            items = [{"id": 10030, "name": "0000011111"}]
        return httpx.Response(200, json={"total": len(items), "items": items})

    respx.get("https://store.steampowered.com/api/storesearch/").mock(side_effect=_steam_search)
    respx.get("https://store.steampowered.com/api/appdetails").mock(
        side_effect=lambda req: httpx.Response(
            200,
            json={
                req.url.params["appids"]: {
                    "success": True,
                    "data": (
                        {
                            "name": "Verified Classic",
                            "short_description": "Epic classic RPG adventure.",
                            "release_date": {"coming_soon": False, "date": "Jan 1, 2018"},
                            "developers": ["Studio A"],
                            "publishers": ["Studio A"],
                            "genres": [{"description": "RPG"}],
                        }
                        if req.url.params["appids"] == "10010"
                        else (
                            {
                                "name": "Needs Verification",
                                "short_description": "Space puzzle adventure.",
                                "release_date": {"coming_soon": False, "date": "May 1, 2021"},
                                "developers": ["Studio B"],
                                "publishers": ["Studio B"],
                                "genres": [{"description": "Puzzle"}],
                            }
                            if req.url.params["appids"] == "10020"
                            else {
                                "name": "0000011111",
                                "short_description": "Unrelated words here.",
                                "release_date": {"coming_soon": False, "date": "Jan 1, 1998"},
                                "developers": ["Other Dev"],
                                "publishers": ["Other Pub"],
                                "genres": [{"description": "Sports"}],
                            }
                        )
                    ),
                }
            },
        )
    )

    class _DynamicVerifier:
        model_name = "vllm-sr/d3-mini"

        def __init__(self) -> None:
            self.seen_gog_ids: list[str] = []

        def decide(
            self,
            gog: GogFullDetails,
            candidates: list[ScoredCandidate],
            *,
            include_images: bool = True,
        ) -> DecisionVerdict:
            self.seen_gog_ids.append(gog.gog_id)
            appid = candidates[0].steam.appid
            return DecisionVerdict(
                selected_appid=appid,
                is_match=True,
                confidence=0.78,
                model_name=self.model_name,
                reason="confirmed",
            )

    scorer = MatchScorer(enable_images=False, http=http)
    gog_client = GogClient(http)
    steam_client = SteamClient(http)

    # Week 1: WITH decision model (10 auto-accepted > 0.95 -> decision_verified=True)
    v1 = _DynamicVerifier()
    orch_with = PipelineOrchestrator(
        data_dir, gog_client, steam_client, scorer, decision_verifier=v1
    )
    w1_time = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
    orch_with.update(now=w1_time)
    assert v1.seen_gog_ids == []

    # Week 2: WITHOUT decision model -> add GOG 20 (matched) and GOG 30 (<0.20, unmatched)
    catalog_state["products"].extend(
        [
            {
                "id": "20",
                "title": "Needs Verification",
                "storeLink": "https://www.gog.com/en/game/needs_verification",
                "releaseDate": "2021.05.01",
                "developers": ["Studio B"],
                "publishers": ["Studio B"],
                "genres": [{"name": "Puzzle"}],
            },
            {
                "id": "30",
                "title": "Xyzzy",
                "storeLink": "https://www.gog.com/en/game/xyzzy",
                "releaseDate": "2024.08.15",
                "developers": ["Alpha Dev"],
                "publishers": ["Alpha Pub"],
                "genres": [{"name": "Visual Novel"}],
            },
        ]
    )
    orch_no = PipelineOrchestrator(
        data_dir, gog_client, steam_client, scorer, decision_verifier=None
    )
    orch_no.update(now=w1_time + timedelta(days=7))

    # Week 3 (only 2 days later, so GOG 30 isn't due by backoff yet, but IS unverified):
    # WITH decision model -> skips GOG 10 (already verified), backfills GOG 20 & 30!
    v3 = _DynamicVerifier()
    orch_w3 = PipelineOrchestrator(
        data_dir, gog_client, steam_client, scorer, decision_verifier=v3
    )
    s3 = orch_w3.update(now=w1_time + timedelta(days=9))
    assert s3.decision_backfilled == 2
    assert "10" not in v3.seen_gog_ids
    assert set(v3.seen_gog_ids) == {"30"} or "30" in v3.seen_gog_ids

    primary = load_json_model(data_dir / "steam_to_gog.json", SteamToGogData)
    potential = load_json_model(data_dir / "steam_to_gog_potential.json", SteamToGogData)
    assert set(primary.matches.keys()) == {"10010", "10020"}
    assert set(potential.matches.keys()) == {"10030"}
    http.close()
