"""Unit tests for MatchScorer weight normalization and acceptance guards."""

from __future__ import annotations

from dataclasses import dataclass

from good_old_finder.matchers.scorer import DEFAULT_WEIGHTS, MatchScorer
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
    # title=0.26 (0.90), description=0.18 (0.80), release_date=unavailable,
    # metadata=0.10 (0.60), images=unavailable
    # available weight = 0.26 + 0.18 + 0.10 = 0.54
    # weighted sum = 0.234 + 0.144 + 0.060 = 0.438 -> 0.438 / 0.54 = 0.8111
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
    assert decision.combined_score == 0.8111


def test_default_weights_sum_to_one_and_edition_guard_rejects() -> None:
    assert round(sum(DEFAULT_WEIGHTS.values()), 6) == 1.0
    assert set(DEFAULT_WEIGHTS.keys()) == {
        "title",
        "edition_guard",
        "description",
        "release_date",
        "metadata",
        "images",
        "platforms",
        "features",
        "languages",
        "price",
    }

    gog, steam = _sample_pair()
    scorer = MatchScorer(
        verifiers=[
            _StubVerifier("title", 1.0, True),
            _StubVerifier("edition_guard", 0.0, True),
            _StubVerifier("description", 1.0, True),
            _StubVerifier("release_date", 1.0, True),
            _StubVerifier("metadata", 1.0, True),
        ]
    )
    decision = scorer.score(gog, steam)
    assert decision.matched is False
    assert decision.steam_appid is None
    assert decision.reason == "edition/sequel/content-type mismatch"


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
