"""Final score-band routing between heuristics, auto-accept, and the decision model."""

from __future__ import annotations

from good_old_finder.matchers.decision_model import (
    DEFAULT_POTENTIAL_MIN_NOUL_PROBABILITY,
    DecisionVerifier,
)
from good_old_finder.models import GogFullDetails, MatchDecision, ScoredCandidate

AUTO_ACCEPT_SCORE = 0.95
LOW_SCORE_CUTOFF = 0.20


def _pick_candidate(
    candidates: list[ScoredCandidate], appid: int | None
) -> ScoredCandidate | None:
    if appid is None:
        return None
    for cand in candidates:
        if cand.steam.appid == appid:
            return cand
    return None


def resolve_match_decision(
    gog: GogFullDetails,
    scored_candidates: list[ScoredCandidate],
    decision_verifier: DecisionVerifier | None = None,
    *,
    include_images: bool = True,
    verify_low_score: bool = True,
    auto_accept_score: float = AUTO_ACCEPT_SCORE,
    low_score_cutoff: float = LOW_SCORE_CUTOFF,
    potential_min_noul: float = DEFAULT_POTENTIAL_MIN_NOUL_PROBABILITY,
) -> MatchDecision:
    """Resolve top-K scored Steam candidates into a single final `MatchDecision`."""
    if not scored_candidates:
        return MatchDecision(
            gog_id=gog.gog_id,
            steam_appid=None,
            matched=False,
            match_tier="none",
            combined_score=0.0,
            verifier_scores={},
            decision_verified=(decision_verifier is not None),
            decision_model=("no_candidates" if decision_verifier is not None else None),
            decision_band="no_candidates",
            reason="no Steam candidates found",
        )

    ranked = sorted(
        scored_candidates,
        key=lambda c: (c.decision.matched, c.decision.combined_score),
        reverse=True,
    )
    best = ranked[0]
    best_score = best.decision.combined_score

    if decision_verifier is None:
        if best_score < low_score_cutoff:
            return MatchDecision(
                gog_id=gog.gog_id,
                steam_appid=None,
                matched=False,
                match_tier="none",
                combined_score=best_score,
                verifier_scores=best.decision.verifier_scores,
                decision_verified=False,
                decision_band="heuristic_only",
                reason=f"combined score {best_score:.3f} below cutoff {low_score_cutoff:.2f}",
            )
        return best.decision.model_copy(
            update={
                "match_tier": "primary" if best.decision.matched else "none",
                "decision_verified": False,
                "decision_band": "heuristic_only",
            }
        )

    # Band A: > 0.95 heuristic match -> immediate accept without invoking decision model.
    if best_score > auto_accept_score and best.decision.matched:
        return best.decision.model_copy(
            update={
                "matched": True,
                "match_tier": "primary",
                "decision_verified": True,
                "decision_model": "auto_high_score",
                "decision_confidence": best_score,
                "decision_band": "auto_high_score",
                "reason": f"auto-accepted (score {best_score:.3f} > {auto_accept_score:.2f})",
            }
        )

    # Band C: < 0.20 with > 0 candidates -> double-check with model; rescues go to potential.
    if best_score < low_score_cutoff:
        if not verify_low_score:
            return MatchDecision(
                gog_id=gog.gog_id,
                steam_appid=None,
                matched=False,
                match_tier="none",
                combined_score=best_score,
                verifier_scores=best.decision.verifier_scores,
                decision_verified=True,
                decision_model="low_score_skip",
                decision_confidence=round(1.0 - best_score, 4),
                decision_band="band_c_skipped",
                reason=f"low score {best_score:.3f} < {low_score_cutoff:.2f} (skipped model)",
            )

        verdict = decision_verifier.decide(gog, ranked[:5], include_images=include_images)
        chosen = _pick_candidate(ranked, verdict.selected_appid)
        if verdict.is_match and chosen is not None:
            return MatchDecision(
                gog_id=gog.gog_id,
                steam_appid=chosen.steam.appid,
                matched=False,
                match_tier="potential",
                combined_score=chosen.decision.combined_score,
                verifier_scores=chosen.decision.verifier_scores,
                decision_verified=True,
                decision_model=verdict.model_name,
                decision_confidence=verdict.confidence,
                decision_band="band_c_low_score",
                decision_verdict=verdict,
                reason=f"decision model rescued low-score potential match ({verdict.reason})",
            )
        return MatchDecision(
            gog_id=gog.gog_id,
            steam_appid=None,
            matched=False,
            match_tier="none",
            combined_score=best_score,
            verifier_scores=best.decision.verifier_scores,
            decision_verified=True,
            decision_model=verdict.model_name,
            decision_confidence=verdict.confidence,
            decision_band="band_c_low_score",
            decision_verdict=verdict,
            reason=f"decision model confirmed no match ({verdict.reason})",
        )

    # Band B: uncertain [0.20, 0.95] (or > 0.95 title-guard rejected) -> ask decision model.
    verdict = decision_verifier.decide(gog, ranked[:5], include_images=include_images)
    chosen = _pick_candidate(ranked, verdict.selected_appid)
    if verdict.is_match and chosen is not None:
        return MatchDecision(
            gog_id=gog.gog_id,
            steam_appid=chosen.steam.appid,
            matched=True,
            match_tier="primary",
            combined_score=chosen.decision.combined_score,
            verifier_scores=chosen.decision.verifier_scores,
            decision_verified=True,
            decision_model=verdict.model_name,
            decision_confidence=verdict.confidence,
            decision_band="band_b_uncertain",
            decision_verdict=verdict,
            reason=f"decision model confirmed primary match ({verdict.reason})",
        )

    if (
        not verdict.is_match
        and verdict.candidate_appid is not None
        and (verdict.noul_probability or 0.0) >= potential_min_noul
    ):
        potential_chosen = _pick_candidate(ranked, verdict.candidate_appid)
        if potential_chosen is not None:
            return MatchDecision(
                gog_id=gog.gog_id,
                steam_appid=potential_chosen.steam.appid,
                matched=False,
                match_tier="potential",
                combined_score=potential_chosen.decision.combined_score,
                verifier_scores=potential_chosen.decision.verifier_scores,
                decision_verified=True,
                decision_model=verdict.model_name,
                decision_confidence=verdict.noul_probability,
                decision_band="band_b_uncertain",
                decision_verdict=verdict,
                reason=f"decision model borderline potential match ({verdict.reason})",
            )

    return MatchDecision(
        gog_id=gog.gog_id,
        steam_appid=None,
        matched=False,
        match_tier="none",
        combined_score=best_score,
        verifier_scores=best.decision.verifier_scores,
        decision_verified=True,
        decision_model=verdict.model_name,
        decision_confidence=verdict.confidence,
        decision_band="band_b_uncertain",
        decision_verdict=verdict,
        reason=f"decision model rejected match ({verdict.reason})",
    )
