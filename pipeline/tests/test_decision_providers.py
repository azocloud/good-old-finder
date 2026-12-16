"""Tests for decision model providers, Gemini Decisions API verifier, and RPM/TPM/RPD limits."""

from __future__ import annotations

import json
import sys
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx
from PIL import Image
from pydantic import TypeAdapter
from typer.testing import CliRunner

from good_old_finder.cli import app
from good_old_finder.clients.gog import GogClient
from good_old_finder.clients.steam import SteamClient
from good_old_finder.matchers.decision_gemini import (
    DEFAULT_GEMINI_RPD,
    DEFAULT_GEMINI_RPM,
    DEFAULT_GEMINI_TPM,
    GeminiDecisionVerifier,
    build_gemini_request,
    parse_gemini_response,
    resolve_gemini_api_key,
)
from good_old_finder.matchers.decision_model import D3DecisionVerifier
from good_old_finder.matchers.decision_providers import (
    _PROVIDER_FACTORIES,
    DecisionModelSpec,
    DecisionVerifierConfig,
    create_decision_verifier,
    parse_decision_model_spec,
    register_decision_provider,
    supported_decision_providers,
)
from good_old_finder.matchers.decision_rate_limiter import (
    DecisionQuotaExhaustedError,
    DecisionRateLimiter,
)
from good_old_finder.matchers.scorer import MatchScorer
from good_old_finder.models import (
    DecisionVerdict,
    GogCatalogCacheData,
    GogFullDetails,
    MatchDecision,
    ScoredCandidate,
    SteamFullDetails,
)
from good_old_finder.orchestrator import PipelineOrchestrator
from good_old_finder.rate_limiter import PerHostRateLimiter, PoliteHttpClient
from good_old_finder.storage.store import load_json_model


def _make_png_bytes(color: tuple[int, int, int] = (40, 120, 200)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (8, 8), color=color).save(buf, format="PNG")
    return buf.getvalue()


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
        cover_url="https://images.gog-statics.com/cover.png",
    )


def _sample_candidate(appid: int, name: str, combined_score: float) -> ScoredCandidate:
    steam = SteamFullDetails(
        appid=appid,
        name=name,
        short_description="Explore star systems and build starships.",
        release_date="May 10, 2020",
        developers=["Nebula Works"],
        publishers=["Nebula Publishing"],
        genres=["Strategy", "RPG"],
        header_image=f"https://shared.akamai.steamstatic.com/steam/apps/{appid}/header.png",
    )
    decision = MatchDecision(
        gog_id="1001",
        steam_appid=None,
        matched=False,
        match_tier="none",
        combined_score=combined_score,
        reason="heuristic",
    )
    return ScoredCandidate(steam=steam, decision=decision)


class _FakeApiError(Exception):
    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        response_json: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.response_json = response_json


def test_parse_decision_model_spec_and_provider_registry() -> None:
    assert set(supported_decision_providers()) >= {"gemini", "hf"}

    assert parse_decision_model_spec("hf/d3-mini") == DecisionModelSpec(
        provider="hf",
        model_id="vllm-sr/d3-mini",
        canonical_name="vllm-sr/d3-mini",
        raw="hf/d3-mini",
    )
    assert parse_decision_model_spec("HF/vllm-sr/d3-mini") == DecisionModelSpec(
        provider="hf",
        model_id="vllm-sr/d3-mini",
        canonical_name="vllm-sr/d3-mini",
        raw="HF/vllm-sr/d3-mini",
    )
    assert parse_decision_model_spec("hf/my-org/custom-d3") == DecisionModelSpec(
        provider="hf",
        model_id="my-org/custom-d3",
        canonical_name="my-org/custom-d3",
        raw="hf/my-org/custom-d3",
    )
    assert parse_decision_model_spec("vllm-sr/d3-mini").provider == "hf"
    assert parse_decision_model_spec("d3-mini").model_id == "vllm-sr/d3-mini"

    assert parse_decision_model_spec("gemini/gemini-decision-2") == DecisionModelSpec(
        provider="gemini",
        model_id="gemini-decision-2",
        canonical_name="gemini/gemini-decision-2",
        raw="gemini/gemini-decision-2",
    )
    assert parse_decision_model_spec("GEMINI/gemini-decision-1").model_id == "gemini-decision-1"

    for invalid in ("", "   ", "unknown-model", "openai/gpt-5", "gemini/", "hf/"):
        with pytest.raises(ValueError):
            parse_decision_model_spec(invalid)

    # Factory creates HF and Gemini verifiers with proper defaults and overrides
    hf_verifier = create_decision_verifier(DecisionVerifierConfig(model_spec="hf/d3-mini"))
    assert isinstance(hf_verifier, D3DecisionVerifier)
    assert hf_verifier.model_name == "vllm-sr/d3-mini"

    gemini_default = create_decision_verifier(
        DecisionVerifierConfig(model_spec="gemini/gemini-decision-2")
    )
    assert isinstance(gemini_default, GeminiDecisionVerifier)
    assert gemini_default.model_name == "gemini/gemini-decision-2"
    assert gemini_default.rate_limiter.rpm == DEFAULT_GEMINI_RPM
    assert gemini_default.rate_limiter.tpm == DEFAULT_GEMINI_TPM
    assert gemini_default.rate_limiter.rpd == DEFAULT_GEMINI_RPD

    gemini_custom = create_decision_verifier(
        DecisionVerifierConfig(
            model_spec="gemini/gemini-decision-2",
            rpm=60,
            tpm=0,
            rpd=250,
            api_key="test-key",
        )
    )
    assert isinstance(gemini_custom, GeminiDecisionVerifier)
    assert gemini_custom.rate_limiter.rpm == 60
    assert gemini_custom.rate_limiter.tpm is None
    assert gemini_custom.rate_limiter.rpd == 250

    # Extensibility: register a custom provider and verify dispatch
    class _CustomVerifier:
        def __init__(self, name: str) -> None:
            self.model_name = name

        def decide(
            self,
            gog: GogFullDetails,
            candidates: list[ScoredCandidate],
            *,
            include_images: bool = True,
        ) -> DecisionVerdict:
            return DecisionVerdict(
                selected_appid=None, is_match=False, confidence=1.0, model_name=self.model_name
            )

    try:
        register_decision_provider(
            "mockapi", lambda spec, _cfg: _CustomVerifier(spec.canonical_name)
        )
        created = create_decision_verifier(DecisionVerifierConfig(model_spec="mockapi/v1"))
        assert created.model_name == "mockapi/v1"
    finally:
        _PROVIDER_FACTORIES.pop("mockapi", None)


def test_decision_rate_limiter_enforces_rpm_tpm_and_per_run_rpd() -> None:
    now = [1000.0]
    sleeps: list[float] = []
    waits: list[str] = []

    def _sleep(sec: float) -> None:
        sleeps.append(sec)
        now[0] += sec

    # 1) RPM sliding window + RPD per-run cap
    limiter = DecisionRateLimiter(
        rpm=2,
        tpm=0,
        rpd=3,
        model_name="gemini/gemini-decision-2",
        clock=lambda: now[0],
        sleep_fn=_sleep,
        on_wait=waits.append,
    )
    assert limiter.acquire() == 0.0
    now[0] += 10.0
    assert limiter.acquire() == 0.0
    now[0] += 5.0
    # 3rd request within 15s exceeds RPM=2 -> sleeps 45.0s until 1st request ages out
    slept = limiter.acquire()
    assert slept == pytest.approx(45.0)
    assert sleeps == [pytest.approx(45.0)]
    assert any("RPM 2" in msg for msg in waits)
    assert limiter.requests_used == 3

    # 4th request exceeds per-run RPD=3 -> raises immediately without sleeping
    with pytest.raises(DecisionQuotaExhaustedError) as exc_info:
        limiter.acquire()
    assert exc_info.value.requests_used == 3
    assert exc_info.value.rpd_limit == 3
    assert limiter.requests_used == 3
    assert len(sleeps) == 1

    # Next run gets a fresh limiter starting at 0 requests
    next_run_limiter = DecisionRateLimiter(rpm=2, rpd=3, clock=lambda: now[0], sleep_fn=_sleep)
    assert next_run_limiter.acquire() == 0.0
    assert next_run_limiter.requests_used == 1

    # 2) TPM rolling 60s window using actual reported usage
    now_tpm = [2000.0]
    tpm_sleeps: list[float] = []

    def _sleep_tpm(sec: float) -> None:
        tpm_sleeps.append(sec)
        now_tpm[0] += sec

    tpm_limiter = DecisionRateLimiter(
        rpm=200,
        tpm=5_000,
        rpd=100,
        model_name="gemini/gemini-decision-2",
        clock=lambda: now_tpm[0],
        sleep_fn=_sleep_tpm,
    )
    assert tpm_limiter.acquire() == 0.0
    tpm_limiter.record_tokens(3_000)
    now_tpm[0] += 10.0
    # Next projected total is 3000 + 3000 = 6000 > 5000 -> waits 50s for first entry to expire
    assert tpm_limiter.acquire() == pytest.approx(50.0)
    assert tpm_sleeps == [pytest.approx(50.0)]
    assert tpm_limiter.total_tokens_used == 3_000

    # Validation rejects negative caps
    with pytest.raises(ValueError, match="rpm"):
        DecisionRateLimiter(rpm=-1)
    with pytest.raises(ValueError, match="tpm"):
        DecisionRateLimiter(tpm=-5)
    with pytest.raises(ValueError, match="rpd"):
        DecisionRateLimiter(rpd=-2)


def test_build_gemini_request_conforms_to_official_sdk_schema() -> None:
    from google.genai._gaos.types.decisions.choicequestion import ChoiceQuestion
    from google.genai._gaos.types.decisions.noulquestion import NoulQuestion
    from google.genai._gaos.types.interactions.imagecontent import ImageContent
    from google.genai._gaos.types.interactions.textcontent import TextContent

    gog = _sample_gog()
    cands = [
        _sample_candidate(111, "Star Odyssey", 0.65),
        _sample_candidate(222, "Star Odyssey II", 0.40),
    ]
    png_bytes = _make_png_bytes()

    def _fetcher(url: str) -> bytes | None:
        if "222" in url:
            return None  # simulate one failed download; numbering must stay contiguous
        return png_bytes

    blocks, questions, images_sent = build_gemini_request(
        gog,
        cands,
        include_images=True,
        image_fetcher=_fetcher,
    )
    assert images_sent == 2
    state_payload = json.loads(blocks[0]["text"])
    assert len(state_payload["attached_images"]) == 2
    assert [m["image_number"] for m in state_payload["attached_images"]] == [1, 2]

    # Validate every content block against real google-genai Pydantic models
    content_adapter: TypeAdapter[TextContent | ImageContent] = TypeAdapter(
        TextContent | ImageContent
    )
    for block in blocks:
        validated_block = content_adapter.validate_python(block)
        if block["type"] == "image":
            assert isinstance(validated_block, ImageContent)
            assert validated_block.mime_type == "image/png"
            assert validated_block.resolution == "low"

    # Validate both questions against real google-genai Pydantic models
    choice_q = ChoiceQuestion.model_validate(questions["best_candidate"])
    assert set(choice_q.criteria.keys()) == {"none", "app_111", "app_222"}

    noul_q = NoulQuestion.model_validate(questions["is_match"])
    assert noul_q.criteria is not None
    assert noul_q.criteria.true_description
    assert noul_q.criteria.false_description


def test_resolve_gemini_api_key_precedence_and_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        resolve_gemini_api_key()

    monkeypatch.setenv("GOOGLE_API_KEY", "google-fallback-key")
    assert resolve_gemini_api_key() == "google-fallback-key"

    monkeypatch.setenv("GEMINI_API_KEY", "gemini-primary-key")
    assert resolve_gemini_api_key() == "gemini-primary-key"
    assert resolve_gemini_api_key("explicit-key") == "explicit-key"


def test_gemini_verifier_sdk_objects_retries_image_fallback_and_safety(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gog = _sample_gog()
    cands = [_sample_candidate(111, "Star Odyssey", 0.65)]
    png_bytes = _make_png_bytes()

    # 1) Parse typed SDK-style response including Gemini Decision 2 full [0, 1] range
    sdk_response = SimpleNamespace(
        answers={
            "best_candidate": SimpleNamespace(
                type="choice",
                choice="app_111",
                probabilities={"app_111": 0.997, "none": 0.003},
                confidence=0.997,
            ),
            "is_match": SimpleNamespace(
                type="noul",
                noul=0.996,
                confidence=0.996,
            ),
        },
        usage=SimpleNamespace(total_input_tokens=420, total_output_tokens=0, total_tokens=420),
    )
    verdict, tokens = parse_gemini_response(
        sdk_response,
        cands,
        model_name="gemini/gemini-decision-2",
        images_sent=2,
    )
    assert tokens == 420
    assert verdict.is_match is True
    assert verdict.selected_appid == 111
    assert verdict.noul_probability == 0.996
    assert verdict.confidence == 0.996
    assert verdict.model_name == "gemini/gemini-decision-2"

    # 2) End-to-end client init via genai.Client(http_options={'api_version': 'v1beta'})
    init_calls: list[dict[str, Any]] = []
    create_calls: list[dict[str, Any]] = []

    class _FakeDecisions:
        def create(self, **kwargs: Any) -> Any:
            create_calls.append(kwargs)
            if len(create_calls) == 1:
                raise _FakeApiError("Rate limited", code=429)
            return sdk_response

    class _FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            init_calls.append(kwargs)
            self.decisions = _FakeDecisions()

    monkeypatch.setitem(sys.modules, "google.genai", SimpleNamespace(Client=_FakeClient))
    monkeypatch.setitem(sys.modules, "google", SimpleNamespace(genai=sys.modules["google.genai"]))
    monkeypatch.setenv("GEMINI_API_KEY", "secret-test-key")

    sleeps: list[float] = []
    verifier = GeminiDecisionVerifier(
        model_id="gemini-decision-2",
        rpm=200,
        tpm=50_000,
        rpd=10,
        image_fetcher=lambda _url: png_bytes,
        sleep_fn=sleeps.append,
    )
    res = verifier.decide(gog, cands, include_images=True)
    assert res.is_match is True
    assert res.selected_appid == 111
    assert init_calls == [
        {"api_key": "secret-test-key", "http_options": {"api_version": "v1beta"}}
    ]
    assert len(create_calls) == 2  # 1 retry on 429 + 1 success
    assert create_calls[0]["model"] == "gemini-decision-2"
    assert sleeps == [2.0]
    assert verifier.rate_limiter.requests_used == 2
    assert verifier.rate_limiter.total_tokens_used == 420

    # 3) Image safety error retries text-only and succeeds
    fallback_calls: list[dict[str, Any]] = []

    class _ImageFailClient:
        class _Dec:
            def create(self, **kwargs: Any) -> Any:
                fallback_calls.append(kwargs)
                has_img = any(b.get("type") == "image" for b in kwargs["input"])
                if has_img:
                    raise _FakeApiError(
                        "blocked image",
                        code=400,
                        response_json={"error": {"code": "image_safety", "message": "blocked"}},
                    )
                return sdk_response

        decisions = _Dec()

    v_fallback = GeminiDecisionVerifier(
        client=_ImageFailClient(),
        image_fetcher=lambda _url: png_bytes,
    )
    res_fb = v_fallback.decide(gog, cands, include_images=True)
    assert res_fb.is_match is True
    assert res_fb.text_only_fallback is True
    assert len(fallback_calls) == 2

    # 4) Text-only safety block returns rejected verdict instead of crashing batch
    class _SafetyBlockClient:
        class _Dec:
            def create(self, **kwargs: Any) -> Any:
                raise _FakeApiError(
                    "Request blocked",
                    code=400,
                    response_json={"error": {"code": "safety", "message": "harmful content"}},
                )

        decisions = _Dec()

    v_safety = GeminiDecisionVerifier(client=_SafetyBlockClient())
    res_safety = v_safety.decide(gog, cands, include_images=False)
    assert res_safety.is_match is False
    assert res_safety.selected_appid is None
    assert "safety" in res_safety.reason

    # 5) Fatal auth error (401) raises immediately without falling back to text-only
    auth_calls = [0]

    class _AuthFailClient:
        class _Dec:
            def create(self, **kwargs: Any) -> Any:
                auth_calls[0] += 1
                raise _FakeApiError("Unauthorized", code=401)

        decisions = _Dec()

    v_auth = GeminiDecisionVerifier(
        client=_AuthFailClient(),
        image_fetcher=lambda _url: png_bytes,
    )
    with pytest.raises(_FakeApiError, match="Unauthorized"):
        v_auth.decide(gog, cands, include_images=True)
    assert auth_calls[0] == 1


@respx.mock
def test_orchestrator_checkpoints_and_stops_cleanly_on_rpd_exhaustion(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    now = [100.0]
    limiter = PerHostRateLimiter(
        clock=lambda: now[0],
        sleep_fn=lambda s: now.__setitem__(0, now[0] + s),
    )
    http = PoliteHttpClient(rate_limiter=limiter, sleep_fn=lambda s: now.__setitem__(0, now[0] + s))

    respx.get("https://catalog.gog.com/v1/catalog").mock(
        return_value=httpx.Response(
            200,
            json={
                "pages": 1,
                "products": [
                    {
                        "id": "101",
                        "title": "Nebula Quest",
                        "storeLink": "https://www.gog.com/en/game/nebula_quest",
                        "releaseDate": "2022.01.01",
                    },
                    {
                        "id": "102",
                        "title": "Orbit Tactician",
                        "storeLink": "https://www.gog.com/en/game/orbit_tactician",
                        "releaseDate": "2022.02.01",
                    },
                ],
            },
        )
    )
    respx.get("https://api.gog.com/products/101").mock(
        return_value=httpx.Response(
            200, json={"id": 101, "title": "Nebula Quest", "description": {"lead": "Space game."}}
        )
    )
    respx.get("https://api.gog.com/products/102").mock(
        return_value=httpx.Response(
            200,
            json={"id": 102, "title": "Orbit Tactician", "description": {"lead": "Tactics game."}},
        )
    )
    respx.get("https://store.steampowered.com/api/storesearch/").mock(
        side_effect=lambda req: httpx.Response(
            200,
            json={
                "total": 1,
                "items": (
                    [{"id": 50101, "name": "Nebula Quest Classic"}]
                    if "Nebula" in req.url.params.get("term", "")
                    else [{"id": 50102, "name": "Orbit Tactician Classic"}]
                ),
            },
        )
    )
    respx.get("https://store.steampowered.com/api/appdetails").mock(
        side_effect=lambda req: httpx.Response(
            200,
            json={
                req.url.params["appids"]: {
                    "success": True,
                    "data": {
                        "name": (
                            "Nebula Quest Classic"
                            if req.url.params["appids"] == "50101"
                            else "Orbit Tactician Classic"
                        ),
                        "short_description": "Space adventure.",
                        "release_date": {"coming_soon": False, "date": "Jan 1, 2022"},
                    },
                }
            },
        )
    )

    class _OneShotGeminiClient:
        class _Dec:
            def create(self, **kwargs: Any) -> Any:
                return {
                    "answers": {
                        "best_candidate": {
                            "type": "choice",
                            "choice": "app_50101",
                            "probabilities": {"app_50101": 0.92, "none": 0.08},
                            "confidence": 0.92,
                        },
                        "is_match": {"type": "noul", "noul": 0.91, "confidence": 0.91},
                    },
                    "usage": {"total_tokens": 250},
                }

        decisions = _Dec()

    verifier = GeminiDecisionVerifier(
        model_id="gemini-decision-2",
        rpd=1,
        client=_OneShotGeminiClient(),
    )
    orch = PipelineOrchestrator(
        data_dir=data_dir,
        gog_client=GogClient(http),
        steam_client=SteamClient(http),
        scorer=MatchScorer(enable_images=False, http=http),
        decision_verifier=verifier,
        include_decision_images=False,
    )
    summary = orch.update()
    assert summary.quota_exhausted is True
    assert summary.processed == 1
    assert summary.matched == 1
    assert verifier.rate_limiter.requests_used == 1

    cache = load_json_model(data_dir / "gog_catalog_cache.json", GogCatalogCacheData)
    assert "101" in cache.games
    assert cache.games["101"].decision_model == "gemini/gemini-decision-2"
    # Second game was NOT processed or wrongly marked unmatched, and run stays resumable
    assert "102" not in cache.games
    assert cache.sync_state.in_progress_run is not None
    http.close()


def test_cli_wires_decision_provider_and_rate_limit_flags(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runner = CliRunner()

    for subcmd in ("seed", "update", "verify-pending", "demo", "match-one"):
        help_res = runner.invoke(app, [subcmd, "--help"])
        assert help_res.exit_code == 0, help_res.stdout
        assert "--decision-model" in help_res.stdout
        assert "--decision-rpm" in help_res.stdout
        assert "--decision-tpm" in help_res.stdout
        assert "--decision-rpd" in help_res.stdout
        assert "--decision-api-key" in help_res.stdout

    # Invalid provider exits cleanly with exit code 2
    bad_res = runner.invoke(
        app,
        [
            "demo",
            "--offline",
            "--limit",
            "1",
            "--output-dir",
            str(tmp_path / "bad"),
            "--with-decision-model",
            "--decision-model",
            "unsupported/foo",
        ],
    )
    assert bad_res.exit_code == 2
    assert "Unsupported decision model provider" in (bad_res.output or "")

    # Valid gemini/gemini-decision-2 wires model + RPM/TPM/RPD/API key into GeminiDecisionVerifier
    captured_configs: list[DecisionVerifierConfig] = []

    class _StubGeminiVerifier:
        model_name = "gemini/gemini-decision-2"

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
                confidence=0.95,
                model_name=self.model_name,
            )

    def _fake_create(config: DecisionVerifierConfig) -> _StubGeminiVerifier:
        captured_configs.append(config)
        return _StubGeminiVerifier()

    monkeypatch.setattr("good_old_finder.cli.create_decision_verifier", _fake_create)
    ok_res = runner.invoke(
        app,
        [
            "demo",
            "--offline",
            "--limit",
            "1",
            "--output-dir",
            str(tmp_path / "ok"),
            "--with-decision-model",
            "--decision-model",
            "gemini/gemini-decision-2",
            "--decision-rpm",
            "150",
            "--decision-tpm",
            "40000",
            "--decision-rpd",
            "500",
            "--decision-api-key",
            "demo-key",
        ],
    )
    assert ok_res.exit_code == 0, ok_res.output
    assert len(captured_configs) == 1
    cfg = captured_configs[0]
    assert cfg.model_spec == "gemini/gemini-decision-2"
    assert cfg.rpm == 150
    assert cfg.tpm == 40000
    assert cfg.rpd == 500
    assert cfg.api_key == "demo-key"
