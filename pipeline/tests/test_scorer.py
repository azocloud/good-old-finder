"""Unit tests for MatchScorer weight normalization and acceptance guards."""

from __future__ import annotations

from dataclasses import dataclass

from good_old_finder.matchers.scorer import MatchScorer
from good_old_finder.models import GogFullDetails, SteamFullDetails, VerifierScore


@dataclass
class _StubVerifier:
    name: str
    score: float
    available: bool = True

    def verify(self, gog: GogFullDetails, steam: SteamFullDetails) -> VerifierScore:
        return VerifierScore(name=self.name, score=self.score, available=self.available)


def _sample_pair() -> tuple[GogFullDetails, SteamFullDetails]:
    return (
        GogFullDetails(
            gog_id="1",
            title="Test Game",
            url="https://www.gog.com/en/game/test_game",
        ),
        SteamFullDetails(appid=100, name="Test Game"),
    )


def test_scorer_normalizes_weights_over_available_verifiers() -> None:
    gog, steam = _sample_pair()
    # title=0.35 (0.90), description=0.25 (0.80), release_date=unavailable,
    # metadata=0.15 (0.60), images=unavailable
    # available weight = 0.35 + 0.25 + 0.15 = 0.75
    # weighted sum = 0.315 + 0.200 + 0.090 = 0.605 -> 0.605 / 0.75 = 0.8067
    scorer = MatchScorer(
        verifiers=[
            _StubVerifier("title", 0.90, True),
            _StubVerifier("description", 0.80, True),
            _StubVerifier("release_date", 0.0, False),
            _StubVerifier("metadata", 0.60, True),
            _StubVerifier("images", 0.0, False),
        ]
    )
    decision = scorer.score(gog, steam)
    assert decision.matched is True
    assert decision.steam_appid == 100
    assert decision.combined_score == 0.8067


def test_scorer_rejects_when_title_below_guard() -> None:
    gog, steam = _sample_pair()
    scorer = MatchScorer(
        verifiers=[
            _StubVerifier("title", 0.54, True),
            _StubVerifier("description", 1.0, True),
            _StubVerifier("release_date", 1.0, True),
            _StubVerifier("metadata", 1.0, True),
            _StubVerifier("images", 1.0, True),
        ]
    )
    decision = scorer.score(gog, steam)
    assert decision.combined_score > 0.72
    assert decision.matched is False
    assert decision.steam_appid is None


def test_scorer_rejects_when_combined_below_guard() -> None:
    gog, steam = _sample_pair()
    scorer = MatchScorer(
        verifiers=[
            _StubVerifier("title", 0.80, True),
            _StubVerifier("description", 0.50, True),
            _StubVerifier("release_date", 0.50, True),
            _StubVerifier("metadata", 0.50, True),
            _StubVerifier("images", 0.50, True),
        ]
    )
    decision = scorer.score(gog, steam)
    assert decision.combined_score < 0.72
    assert decision.matched is False
    assert decision.steam_appid is None
