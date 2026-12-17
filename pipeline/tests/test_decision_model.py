"""Tests for Decision 3.0 (d3-mini) verifier, score-band routing, and backfill."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx
from typer.testing import CliRunner

from good_old_finder.cli import app
from good_old_finder.clients.gog import GogClient
from good_old_finder.clients.steam import SteamClient
from good_old_finder.matchers.decision_model import (
    D3DecisionVerifier,
    DeviceSelection,
    build_d3_request,
    check_triton_health,
    detect_gpu_environment,
    parse_d3_response,
    resolve_decision_device,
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
        _sample_candidate(333, "Star Odyssey III", 0.40),
        _sample_candidate(444, "Star Odyssey IV", 0.35),
        _sample_candidate(555, "Star Odyssey V", 0.30),
    ]
    state, questions, images = build_d3_request(gog, cands, include_images=True)
    assert state["gog_game"]["title"] == "Star Odyssey"
    assert len(state["steam_candidates"]) == 5
    assert set(questions.keys()) == {"best_candidate", "is_match"}
    assert "app_111" in questions["best_candidate"]["criteria"]
    assert "none" in questions["best_candidate"]["criteria"]
    assert "attached_images" in questions["best_candidate"]["instructions"]
    assert "attached_images" in questions["is_match"]["instructions"]
    assert "Deluxe" in questions["best_candidate"]["instructions"]
    assert "Standalone DLCs" in questions["best_candidate"]["instructions"]
    assert "Full-game editions" in questions["is_match"]["instructions"]
    assert len(images) == 6
    assert state["attached_images"] == [
        {"image_number": 1, "entity": "gog_game", "title": "Star Odyssey"},
        {
            "image_number": 2,
            "entity": "steam_candidate",
            "option_key": "app_111",
            "name": "Star Odyssey Classic",
        },
        {
            "image_number": 3,
            "entity": "steam_candidate",
            "option_key": "app_222",
            "name": "Star Odyssey II",
        },
        {
            "image_number": 4,
            "entity": "steam_candidate",
            "option_key": "app_333",
            "name": "Star Odyssey III",
        },
        {
            "image_number": 5,
            "entity": "steam_candidate",
            "option_key": "app_444",
            "name": "Star Odyssey IV",
        },
        {
            "image_number": 6,
            "entity": "steam_candidate",
            "option_key": "app_555",
            "name": "Star Odyssey V",
        },
    ]

    state_no_img, _, images_no_img = build_d3_request(gog, cands, include_images=False)
    assert images_no_img == []
    assert "attached_images" not in state_no_img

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
    assert verdict.candidate_appid == 111
    assert verdict.noul_probability == 0.88
    assert verdict.confidence == 0.88

    borderline_verdict = parse_d3_response(
        {
            "answers": {
                "best_candidate": {
                    "type": "choice",
                    "choice": "app_222",
                    "probabilities": {"none": 0.15, "app_222": 0.70},
                },
                "is_match": {"type": "noul", "noul": 0.42},
            }
        },
        cands,
        model_name="vllm-sr/d3-mini",
    )
    assert borderline_verdict.is_match is False
    assert borderline_verdict.selected_appid is None
    assert borderline_verdict.candidate_appid == 222
    assert borderline_verdict.noul_probability == 0.42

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

    # 5) Band B borderline reject (0.35 <= yes < 0.55) with selected candidate -> potential
    v_borderline = _RecordingVerifier(
        DecisionVerdict(
            selected_appid=None,
            candidate_appid=222,
            is_match=False,
            confidence=0.58,
            noul_probability=0.42,
            model_name="vllm-sr/d3-mini",
            reason="rejected (choice='app_222', yes=0.42 < 0.55)",
        )
    )
    res_borderline = resolve_match_decision(
        gog,
        [
            _sample_candidate(111, "Wrong Candidate", 0.62),
            _sample_candidate(222, "Star Odyssey", 0.58),
        ],
        v_borderline,
    )
    assert v_borderline.call_count == 1
    assert res_borderline.matched is False
    assert res_borderline.match_tier == "potential"
    assert res_borderline.steam_appid == 222
    assert res_borderline.decision_verified is True
    assert res_borderline.decision_confidence == 0.42
    assert "borderline potential match" in res_borderline.reason

    # 6) Band B reject with choice="none" (candidate_appid=None) or yes < 0.35 -> none
    v_none_choice = _RecordingVerifier(
        DecisionVerdict(
            selected_appid=None,
            candidate_appid=None,
            is_match=False,
            confidence=0.55,
            noul_probability=0.45,
            model_name="vllm-sr/d3-mini",
            reason="rejected (choice='none', yes=0.45 < 0.55)",
        )
    )
    res_none_choice = resolve_match_decision(
        gog, [_sample_candidate(222, "Star Odyssey", 0.58)], v_none_choice
    )
    assert res_none_choice.match_tier == "none"
    assert res_none_choice.steam_appid is None

    v_too_low = _RecordingVerifier(
        DecisionVerdict(
            selected_appid=None,
            candidate_appid=222,
            is_match=False,
            confidence=0.70,
            noul_probability=0.30,
            model_name="vllm-sr/d3-mini",
            reason="rejected (choice='app_222', yes=0.30 < 0.55)",
        )
    )
    res_too_low = resolve_match_decision(
        gog, [_sample_candidate(222, "Star Odyssey", 0.58)], v_too_low
    )
    assert res_too_low.match_tier == "none"
    assert res_too_low.steam_appid is None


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

    # Week 3: WITH decision model -> skips GOG 10 (already verified),
    # retries GOG 30 (from unmatched) and backfills GOG 20 (unverified matched)!
    v3 = _DynamicVerifier()
    orch_w3 = PipelineOrchestrator(
        data_dir, gog_client, steam_client, scorer, decision_verifier=v3
    )
    s3 = orch_w3.update(now=w1_time + timedelta(days=9))
    assert s3.retried == 1
    assert s3.decision_backfilled == 1
    assert s3.processed == 2
    assert "10" not in v3.seen_gog_ids
    assert set(v3.seen_gog_ids) == {"30"} or "30" in v3.seen_gog_ids

    primary = load_json_model(data_dir / "steam_to_gog.json", SteamToGogData)
    potential = load_json_model(data_dir / "steam_to_gog_potential.json", SteamToGogData)
    assert set(primary.matches.keys()) == {"10010", "10020"}
    assert set(potential.matches.keys()) == {"10030"}
    http.close()


def _make_fake_torch(
    *,
    available: bool,
    hip: str | None = None,
    cuda: str | None = None,
    device_names: list[str] | None = None,
) -> SimpleNamespace:
    names = device_names if device_names is not None else []
    return SimpleNamespace(
        version=SimpleNamespace(hip=hip, cuda=cuda),
        cuda=SimpleNamespace(
            is_available=lambda: available,
            device_count=lambda: len(names),
            get_device_name=lambda idx: names[idx],
        ),
    )


def test_resolve_decision_device_cpu_default_and_rocm_aliases() -> None:
    # Default: strictly CPU without touching torch
    cpu_sel = resolve_decision_device()
    assert cpu_sel == DeviceSelection(device="cpu", backend="cpu", device_name=None)

    # Explicit "cpu" overrides use_gpu=True
    assert resolve_decision_device(use_gpu=True, requested_device="cpu") == DeviceSelection(
        device="cpu", backend="cpu", device_name=None
    )

    rocm_torch = _make_fake_torch(
        available=True,
        hip="7.2.4",
        cuda=None,
        device_names=["AMD Radeon RX 9070 XT", "AMD Radeon RX 7900 XTX"],
    )
    sel0 = resolve_decision_device(use_gpu=True, torch_module=rocm_torch)
    assert sel0 == DeviceSelection(
        device="cuda:0", backend="rocm", device_name="AMD Radeon RX 9070 XT"
    )

    sel1 = resolve_decision_device(requested_device="rocm:1", torch_module=rocm_torch)
    assert sel1 == DeviceSelection(
        device="cuda:1", backend="rocm", device_name="AMD Radeon RX 7900 XTX"
    )

    assert resolve_decision_device(requested_device="hip", torch_module=rocm_torch).device == (
        "cuda:0"
    )
    assert resolve_decision_device(requested_device="hip:1", torch_module=rocm_torch).device == (
        "cuda:1"
    )
    assert resolve_decision_device(requested_device="gpu", torch_module=rocm_torch).device == (
        "cuda:0"
    )

    cuda_torch = _make_fake_torch(
        available=True, hip=None, cuda="12.4", device_names=["NVIDIA RTX 4090"]
    )
    assert resolve_decision_device(use_gpu=True, torch_module=cuda_torch) == DeviceSelection(
        device="cuda:0", backend="cuda", device_name="NVIDIA RTX 4090"
    )


def test_resolve_decision_device_errors_when_gpu_unavailable_or_invalid() -> None:
    no_gpu_torch = _make_fake_torch(available=False, hip=None, cuda=None, device_names=[])
    with pytest.raises(RuntimeError, match="make setup-decision-model-rocm"):
        resolve_decision_device(use_gpu=True, torch_module=no_gpu_torch)

    one_gpu_torch = _make_fake_torch(
        available=True, hip="7.2.4", device_names=["AMD Radeon RX 9070 XT"]
    )
    with pytest.raises(RuntimeError, match="sees 1 GPU"):
        resolve_decision_device(requested_device="rocm:1", torch_module=one_gpu_torch)

    with pytest.raises(ValueError, match="Unsupported decision device"):
        resolve_decision_device(requested_device="tpu:0", torch_module=one_gpu_torch)


def test_d3_load_model_passes_explicit_device_and_falls_back_on_typeerror(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded_calls: list[dict[str, Any]] = []

    class _FakeModel:
        def __init__(self) -> None:
            self.moved_to: str | None = None

        def to(self, device: str) -> _FakeModel:
            self.moved_to = device
            return self

    class _FakeAutoModel:
        @staticmethod
        def from_pretrained(model_id: str, **kwargs: Any) -> _FakeModel:
            recorded_calls.append({"model_id": model_id, **kwargs})
            return _FakeModel()

    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(AutoModel=_FakeAutoModel))

    # Default use_gpu=False MUST explicitly pass device="cpu" (never None)
    verifier_cpu = D3DecisionVerifier()
    verifier_cpu._load_model()
    assert recorded_calls[-1]["device"] == "cpu"
    assert recorded_calls[-1]["trust_remote_code"] is True

    # ROCm GPU selection passes device="cuda:0"
    rocm_torch = _make_fake_torch(
        available=True, hip="7.2.4", device_names=["AMD Radeon RX 9070 XT"]
    )
    monkeypatch.setitem(sys.modules, "torch", rocm_torch)
    verifier_gpu = D3DecisionVerifier(use_gpu=True)
    verifier_gpu._load_model()
    assert recorded_calls[-1]["device"] == "cuda:0"
    assert verifier_gpu.device_selection == DeviceSelection(
        device="cuda:0", backend="rocm", device_name="AMD Radeon RX 9070 XT"
    )

    # Custom model rejecting `device` kwarg falls back to `.to(selection.device)`
    class _LegacyAutoModel:
        @staticmethod
        def from_pretrained(model_id: str, trust_remote_code: bool = False) -> _FakeModel:
            assert trust_remote_code is True
            return _FakeModel()

    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(AutoModel=_LegacyAutoModel))
    verifier_legacy = D3DecisionVerifier(device="rocm:0")
    loaded = verifier_legacy._load_model()
    assert loaded.moved_to == "cuda:0"


def test_detect_gpu_environment_and_cli_gpu_info(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rocm_torch = _make_fake_torch(
        available=True, hip="7.2.4", device_names=["AMD Radeon RX 9070 XT"]
    )
    monkeypatch.setitem(sys.modules, "torch", rocm_torch)
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "fla", SimpleNamespace())

    env = detect_gpu_environment()
    assert env == {
        "torch_installed": True,
        "transformers_installed": True,
        "flash_linear_attention_installed": True,
        "gpu_available": True,
        "backend": "rocm",
        "hip_version": "7.2.4",
        "cuda_version": None,
        "device_count": 1,
        "devices": ["AMD Radeon RX 9070 XT"],
        "triton_ok": env["triton_ok"],
        "triton_issue": env["triton_issue"],
    }
    assert isinstance(env["triton_ok"], bool)

    runner = CliRunner()
    res = runner.invoke(app, ["gpu-info"])
    assert res.exit_code == 0
    assert "backend: rocm" in res.stdout
    assert "flash_linear_attention_installed: True" in res.stdout
    assert "triton_ok:" in res.stdout
    assert "AMD Radeon RX 9070 XT" in res.stdout

    # Also verify all GPU-aware commands advertise --use-gpu / --no-use-gpu and --decision-device
    for subcmd in ("seed", "update", "verify-pending", "demo", "match-one"):
        help_res = runner.invoke(app, [subcmd, "--help"])
        assert help_res.exit_code == 0, help_res.stdout
        assert "--use-gpu" in help_res.stdout
        assert "--no-use-gpu" in help_res.stdout
        assert "--decision-device" in help_res.stdout

    # Verify CLI --use-gpu / --decision-device flags wire into D3DecisionVerifier
    captured_kwargs: list[dict[str, Any]] = []

    class _StubVerifier:
        model_name = "vllm-sr/d3-mini"

        def __init__(self, **kwargs: Any) -> None:
            captured_kwargs.append(kwargs)

        def decide(
            self,
            gog: GogFullDetails,
            candidates: list[ScoredCandidate],
            *,
            include_images: bool = True,
        ) -> DecisionVerdict:
            return DecisionVerdict(
                selected_appid=candidates[0].steam.appid if candidates else None,
                is_match=bool(candidates),
                confidence=0.9,
                model_name=self.model_name,
            )

    monkeypatch.setattr("good_old_finder.cli.D3DecisionVerifier", _StubVerifier)
    demo_out = tmp_path / "demo-out"
    demo_res = runner.invoke(
        app,
        [
            "demo",
            "--offline",
            "--limit",
            "1",
            "--output-dir",
            str(demo_out),
            "--with-decision-model",
            "--use-gpu",
            "--decision-device",
            "rocm:0",
        ],
    )
    assert demo_res.exit_code == 0, demo_res.stdout
    assert captured_kwargs[-1]["use_gpu"] is True
    assert captured_kwargs[-1]["device"] == "rocm:0"


def test_check_triton_health_and_import_error_not_swallowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert (
        check_triton_health("cpu", installed_packages={"triton": "3.9.0", "triton-rocm": "3.8.0"})
        is None
    )
    assert check_triton_health("cuda", installed_packages={"triton": "3.9.0"}) is None

    conflict_msg = check_triton_health(
        "rocm",
        installed_packages={"triton": "3.9.0", "triton-rocm": "3.8.0"},
    )
    assert conflict_msg is not None
    assert "Conflicting Triton packages" in conflict_msg
    assert "make setup-decision-model-rocm" in conflict_msg

    def _failing_import(_mod: str) -> Any:
        raise ImportError(
            "cannot import name '__all__' from partially initialized module "
            "'triton.experimental.gluon.amd.gfx1250'"
        )

    broken_msg = check_triton_health(
        "rocm",
        installed_packages={"triton-rocm": "3.8.0"},
        probe_import=_failing_import,
    )
    assert broken_msg is not None
    assert "make setup-decision-model-rocm" in broken_msg

    ok_msg = check_triton_health(
        "rocm",
        installed_packages={"triton-rocm": "3.8.0"},
        probe_import=lambda _mod: SimpleNamespace(),
    )
    assert ok_msg is None

    # D3DecisionVerifier.decide() must propagate ImportError immediately without text-only retry
    class _ImportFailingModel:
        def __init__(self) -> None:
            self.calls = 0

        def system_one(self, **_kwargs: Any) -> dict[str, Any]:
            self.calls += 1
            raise ImportError("triton circular import")

    failing_model = _ImportFailingModel()
    verifier = D3DecisionVerifier(model=failing_model)
    with pytest.raises(ImportError, match="triton circular import"):
        verifier.decide(
            _sample_gog(),
            [_sample_candidate(111, "Star Odyssey", 0.5)],
            include_images=True,
        )
    assert failing_model.calls == 1

    # D3DecisionVerifier._load_model() fails fast before touching AutoModel on Triton conflict
    rocm_torch = _make_fake_torch(
        available=True, hip="7.2.4", device_names=["AMD Radeon RX 9070 XT"]
    )
    monkeypatch.setitem(sys.modules, "torch", rocm_torch)
    monkeypatch.setattr(
        "good_old_finder.matchers.decision_model.check_triton_health",
        lambda backend: "Conflicting Triton packages; run make setup-decision-model-rocm"
        if backend == "rocm"
        else None,
    )
    with pytest.raises(RuntimeError, match="make setup-decision-model-rocm"):
        D3DecisionVerifier(use_gpu=True)._load_model()
