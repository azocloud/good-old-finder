"""Weighted multi-verifier scorer and match decision guards."""

from __future__ import annotations

from good_old_finder.matchers.base import MatchVerifier
from good_old_finder.matchers.description import DescriptionVerifier
from good_old_finder.matchers.images import ImageVerifier
from good_old_finder.matchers.metadata import MetadataVerifier
from good_old_finder.matchers.release_date import ReleaseDateVerifier
from good_old_finder.matchers.title import TitleVerifier
from good_old_finder.models import (
    GogFullDetails,
    MatchDecision,
    SteamFullDetails,
    VerifierScore,
)
from good_old_finder.rate_limiter import PoliteHttpClient

DEFAULT_WEIGHTS: dict[str, float] = {
    "title": 0.35,
    "description": 0.25,
    "release_date": 0.15,
    "metadata": 0.15,
    "images": 0.10,
}
MIN_TITLE_SCORE = 0.55
MIN_COMBINED_SCORE = 0.72


class MatchScorer:
    """Aggregates verifier scores using normalized weights over available verifiers."""

    def __init__(
        self,
        verifiers: list[MatchVerifier] | None = None,
        weights: dict[str, float] | None = None,
        min_title_score: float = MIN_TITLE_SCORE,
        min_combined_score: float = MIN_COMBINED_SCORE,
        enable_images: bool = True,
        http: PoliteHttpClient | None = None,
    ) -> None:
        self._verifiers: list[MatchVerifier] = verifiers or [
            TitleVerifier(),
            DescriptionVerifier(),
            ReleaseDateVerifier(),
            MetadataVerifier(),
            ImageVerifier(http=http, enabled=enable_images),
        ]
        self._weights = dict(weights or DEFAULT_WEIGHTS)
        self._min_title_score = min_title_score
        self._min_combined_score = min_combined_score

    def score(self, gog: GogFullDetails, steam: SteamFullDetails) -> MatchDecision:
        """Evaluate all verifiers and return a MatchDecision with guard checks."""
        verifier_scores: dict[str, VerifierScore] = {}
        weighted_sum = 0.0
        available_weight = 0.0

        for verifier in self._verifiers:
            result = verifier.verify(gog, steam)
            verifier_scores[verifier.name] = result
            weight = self._weights.get(verifier.name, 0.0)
            if result.available and weight > 0.0:
                weighted_sum += weight * result.score
                available_weight += weight

        combined = (weighted_sum / available_weight) if available_weight > 0.0 else 0.0
        combined = round(max(0.0, min(1.0, combined)), 4)

        title_res = verifier_scores.get("title")
        title_ok = bool(
            title_res and title_res.available and title_res.score >= self._min_title_score
        )
        combined_ok = combined >= self._min_combined_score
        matched = available_weight > 0.0 and title_ok and combined_ok

        if not title_ok:
            reason = f"title score below threshold ({self._min_title_score})"
        elif not combined_ok:
            reason = f"combined score {combined:.3f} below threshold {self._min_combined_score}"
        else:
            reason = f"matched with combined score {combined:.3f}"

        return MatchDecision(
            gog_id=gog.gog_id,
            steam_appid=steam.appid if matched else None,
            matched=matched,
            match_tier="primary" if matched else "none",
            combined_score=combined,
            verifier_scores=verifier_scores,
            reason=reason,
        )
