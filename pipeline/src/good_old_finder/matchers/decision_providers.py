"""Provider registry and `<provider>/<model>` factory for decision model verifiers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from good_old_finder.matchers.decision_gemini import (
    DEFAULT_GEMINI_MODEL_ID,
    DEFAULT_GEMINI_RPD,
    DEFAULT_GEMINI_RPM,
    DEFAULT_GEMINI_TPM,
    GeminiDecisionVerifier,
)
from good_old_finder.matchers.decision_model import (
    DEFAULT_DECISION_MODEL_ID,
    DEFAULT_MIN_NOUL_PROBABILITY,
    D3DecisionVerifier,
    DecisionVerifier,
)
from good_old_finder.rate_limiter import PoliteHttpClient

DEFAULT_DECISION_MODEL_SPEC = "hf/d3-mini"
HF_MODEL_ALIASES: dict[str, str] = {
    "d3-mini": DEFAULT_DECISION_MODEL_ID,
}


@dataclass(frozen=True)
class DecisionModelSpec:
    """Parsed `<provider>/<model>` specifier."""

    provider: str
    model_id: str
    canonical_name: str
    raw: str


@dataclass(frozen=True)
class DecisionVerifierConfig:
    """Provider-agnostic configuration for instantiating a decision verifier."""

    model_spec: str = DEFAULT_DECISION_MODEL_SPEC
    min_noul_probability: float = DEFAULT_MIN_NOUL_PROBABILITY
    use_gpu: bool = False
    device: str | None = None
    api_key: str | None = None
    rpm: int | None = None
    tpm: int | None = None
    rpd: int | None = None
    http: PoliteHttpClient | None = None
    on_status: Callable[[str], None] | None = None


ProviderFactory = Callable[[DecisionModelSpec, DecisionVerifierConfig], DecisionVerifier]

_PROVIDER_FACTORIES: dict[str, ProviderFactory] = {}


def register_decision_provider(name: str, factory: ProviderFactory) -> None:
    """Register a decision model provider factory under a lowercase provider prefix."""
    normalized = name.strip().lower()
    if not normalized or "/" in normalized:
        raise ValueError(f"Invalid provider name {name!r}: expected non-empty name without '/'.")
    _PROVIDER_FACTORIES[normalized] = factory


def supported_decision_providers() -> tuple[str, ...]:
    """Return sorted registered provider prefixes (e.g. `('gemini', 'hf')`)."""
    return tuple(sorted(_PROVIDER_FACTORIES.keys()))


def parse_decision_model_spec(spec: str) -> DecisionModelSpec:
    """Parse `<provider>/<model>` (plus legacy `d3-mini` / `vllm-sr/d3-mini` aliases)."""
    raw = spec.strip()
    if not raw:
        raise ValueError(
            "Decision model specifier cannot be empty. "
            f"Examples: '{DEFAULT_DECISION_MODEL_SPEC}', 'gemini/{DEFAULT_GEMINI_MODEL_ID}'."
        )

    if raw == DEFAULT_DECISION_MODEL_ID or raw in HF_MODEL_ALIASES:
        resolved = HF_MODEL_ALIASES.get(raw, raw)
        return DecisionModelSpec(
            provider="hf",
            model_id=resolved,
            canonical_name=resolved,
            raw=raw,
        )

    if "/" not in raw:
        providers = ", ".join(supported_decision_providers())
        raise ValueError(
            f"Invalid decision model specifier {spec!r}: expected '<provider>/<model>'. "
            f"Supported providers: {providers}. "
            f"Examples: '{DEFAULT_DECISION_MODEL_SPEC}', 'gemini/{DEFAULT_GEMINI_MODEL_ID}'."
        )

    provider_part, model_part = raw.split("/", 1)
    provider = provider_part.strip().lower()
    model_part = model_part.strip()

    if provider not in _PROVIDER_FACTORIES:
        providers = ", ".join(supported_decision_providers())
        raise ValueError(
            f"Unsupported decision model provider {provider!r} in {spec!r}. "
            f"Supported providers: {providers}. "
            f"Examples: '{DEFAULT_DECISION_MODEL_SPEC}', 'gemini/{DEFAULT_GEMINI_MODEL_ID}'."
        )

    if not model_part:
        raise ValueError(
            f"Missing model name after provider '{provider}/' in {spec!r}."
        )

    if provider == "hf":
        resolved_hf = HF_MODEL_ALIASES.get(model_part, model_part)
        return DecisionModelSpec(
            provider="hf",
            model_id=resolved_hf,
            canonical_name=resolved_hf,
            raw=raw,
        )

    return DecisionModelSpec(
        provider=provider,
        model_id=model_part,
        canonical_name=f"{provider}/{model_part}",
        raw=raw,
    )


def _build_hf_verifier(
    spec: DecisionModelSpec, config: DecisionVerifierConfig
) -> DecisionVerifier:
    return D3DecisionVerifier(
        model_id=spec.model_id,
        min_noul_probability=config.min_noul_probability,
        use_gpu=config.use_gpu,
        device=config.device,
        on_status=config.on_status,
    )


def _build_gemini_verifier(
    spec: DecisionModelSpec, config: DecisionVerifierConfig
) -> DecisionVerifier:
    return GeminiDecisionVerifier(
        model_id=spec.model_id,
        min_noul_probability=config.min_noul_probability,
        api_key=config.api_key,
        rpm=DEFAULT_GEMINI_RPM if config.rpm is None else config.rpm,
        tpm=DEFAULT_GEMINI_TPM if config.tpm is None else config.tpm,
        rpd=DEFAULT_GEMINI_RPD if config.rpd is None else config.rpd,
        http=config.http,
        on_status=config.on_status,
    )


register_decision_provider("hf", _build_hf_verifier)
register_decision_provider("gemini", _build_gemini_verifier)


def create_decision_verifier(config: DecisionVerifierConfig) -> DecisionVerifier:
    """Resolve `config.model_spec` and construct the matching provider verifier."""
    spec = parse_decision_model_spec(config.model_spec)
    factory = _PROVIDER_FACTORIES[spec.provider]
    return factory(spec, config)
