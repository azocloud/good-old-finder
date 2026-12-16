"""Multi-verifier matching modules and weighted scorer."""

from good_old_finder.matchers.base import MatchVerifier, VerifierScore
from good_old_finder.matchers.decision_gemini import GeminiDecisionVerifier
from good_old_finder.matchers.decision_model import D3DecisionVerifier, DecisionVerifier
from good_old_finder.matchers.decision_providers import (
    DEFAULT_DECISION_MODEL_SPEC,
    DecisionModelSpec,
    DecisionVerifierConfig,
    create_decision_verifier,
    parse_decision_model_spec,
    register_decision_provider,
    supported_decision_providers,
)
from good_old_finder.matchers.decision_rate_limiter import (
    DecisionQuotaExhaustedError,
    DecisionRateLimitConfig,
    DecisionRateLimiter,
)
from good_old_finder.matchers.decision_router import resolve_match_decision
from good_old_finder.matchers.description import DescriptionVerifier
from good_old_finder.matchers.edition_guard import SeriesAndEditionVerifier
from good_old_finder.matchers.features import FeatureVerifier
from good_old_finder.matchers.images import ImageVerifier
from good_old_finder.matchers.languages import LanguageVerifier
from good_old_finder.matchers.metadata import MetadataVerifier
from good_old_finder.matchers.platforms import PlatformVerifier
from good_old_finder.matchers.price import PriceAndFreeVerifier
from good_old_finder.matchers.release_date import ReleaseDateVerifier
from good_old_finder.matchers.scorer import MatchScorer
from good_old_finder.matchers.title import TitleVerifier, normalize_title

__all__ = [
    "DEFAULT_DECISION_MODEL_SPEC",
    "D3DecisionVerifier",
    "DecisionModelSpec",
    "DecisionQuotaExhaustedError",
    "DecisionRateLimitConfig",
    "DecisionRateLimiter",
    "DecisionVerifier",
    "DecisionVerifierConfig",
    "DescriptionVerifier",
    "FeatureVerifier",
    "GeminiDecisionVerifier",
    "ImageVerifier",
    "LanguageVerifier",
    "MatchScorer",
    "MatchVerifier",
    "MetadataVerifier",
    "PlatformVerifier",
    "PriceAndFreeVerifier",
    "ReleaseDateVerifier",
    "SeriesAndEditionVerifier",
    "TitleVerifier",
    "VerifierScore",
    "create_decision_verifier",
    "normalize_title",
    "parse_decision_model_spec",
    "register_decision_provider",
    "resolve_match_decision",
    "supported_decision_providers",
]
