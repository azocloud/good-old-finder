"""Unit tests for MatchAuditLog, DecisionVerdict fields, and decision_band routing."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from good_old_finder.matchers.decision_model import (
    D3DecisionVerifier,
    parse_d3_response,
)
from good_old_finder.matchers.decision_router import resolve_match_decision
from good_old_finder.matchers.scorer import DEFAULT_WEIGHTS
from good_old_finder.models import (
    DecisionVerdict,
    GogCatalogItem,
    GogFullDetails,
    MatchDecision,
    ScoredCandidate,
    SteamFullDetails,
    VerifierScore,
)
from good_old_finder.storage.match_log import (
    DEFAULT_MATCH_LOG_FILENAME,
    MatchAuditLog,
    format_audit_entry,
)
from good_old_finder.storage.store import ForbiddenMetadataError, assert_no_forbidden_keys


def _catalog_item(gog_id: str = "1001", title: str = "Star Odyssey") -> GogCatalogItem:
    return GogCatalogItem(
        gog_id=gog_id,
        title=title,
        url=f"https://www.gog.com/en/game/{gog_id}",
    )


def _gog_details(gog_id: str = "1001", title: str = "Star Odyssey") -> GogFullDetails:
    return GogFullDetails(
        gog_id=gog_id,
        title=title,
        url=f"https://www.gog.com/en/game/{gog_id}",
        description="Explore distant star systems.",
        cover_url="https://images.gog-statics.com/cover.jpg",
    )


def _all_ten_verifiers(base_score: float = 0.85) -> dict[str, VerifierScore]:
    return {
        name: VerifierScore(
            name=name,
            score=base_score,
            available=True,
            details=f"{name} detail check",
        )
        for name in DEFAULT_WEIGHTS
    }


def _scored_candidate(
    appid: int,
    name: str,
    score: float,
    *,
    matched: bool = False,
    verifiers: dict[str, VerifierScore] | None = None,
) -> ScoredCandidate:
    steam = SteamFullDetails(
        appid=appid,
        name=name,
        short_description="Explore star systems.",
        header_image=f"https://shared.akamai.steamstatic.com/steam/apps/{appid}/header.jpg",
    )
    decision = MatchDecision(
        gog_id="1001",
        steam_appid=appid if matched else None,
        matched=matched,
        match_tier="primary" if matched else "none",
        combined_score=score,
        verifier_scores=verifiers or _all_ten_verifiers(score),
        reason=f"heuristic score {score:.2f}",
    )
    return ScoredCandidate(steam=steam, decision=decision)


class _StubModel:
    def __init__(self, responses: list[dict[str, Any]], *, fail_with_images: bool = False) -> None:
        self._responses = list(responses)
        self._fail_with_images = fail_with_images

    def system_one(
        self,
        *,
        state: Any,
        questions: dict[str, Any],
        images: list[Any] | None = None,
        videos: list[Any] | None = None,
    ) -> dict[str, Any]:
        if self._fail_with_images and images:
            raise RuntimeError("image download error")
        return self._responses.pop(0)


class _FixedVerifier:
    def __init__(self, verdict: DecisionVerdict) -> None:
        self.model_name = verdict.model_name
        self._verdict = verdict
        self.calls = 0

    def decide(
        self,
        gog: GogFullDetails,
        candidates: list[ScoredCandidate],
        *,
        include_images: bool = True,
    ) -> DecisionVerdict:
        self.calls += 1
        return self._verdict


def test_match_audit_log_indexed_lookups_and_placements(tmp_path: Path) -> None:
    db_path = tmp_path / "nested" / DEFAULT_MATCH_LOG_FILENAME
    t1 = datetime(2026, 12, 10, 10, 0, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 11, 10, 0, 0, tzinfo=UTC)
    t3 = datetime(2026, 12, 11, 11, 0, 0, tzinfo=UTC)

    with MatchAuditLog(db_path) as log:
        assert db_path.exists()
        # Attempt 1: unmatched on seed
        id1 = log.record_match(
            "seed",
            _catalog_item("1001", "Star Odyssey"),
            MatchDecision(
                gog_id="1001",
                steam_appid=None,
                matched=False,
                match_tier="none",
                combined_score=0.18,
                decision_band="band_c_low_score",
                decision_verified=True,
                decision_model="vllm-sr/d3-mini",
                decision_confidence=0.85,
                reason="rejected initial attempt",
            ),
            search_mode="local Steam index",
            scored_candidates=[_scored_candidate(500, "Other Game", 0.18)],
            excluded_steam_candidates=[999],
            steam_details_missing=[888],
            next_check_at="2026-12-17T10:00:00Z",
            duration_ms=42.5,
            logged_at=t1,
        )
        # Attempt 2: matched on update for same gog_id
        id2 = log.record_match(
            "update",
            _catalog_item("1001", "Star Odyssey"),
            MatchDecision(
                gog_id="1001",
                steam_appid=292030,
                matched=True,
                match_tier="primary",
                combined_score=0.92,
                verifier_scores=_all_ten_verifiers(0.92),
                decision_band="band_b_uncertain",
                decision_verified=True,
                decision_model="vllm-sr/d3-mini",
                decision_confidence=0.91,
                reason="confirmed primary match",
            ),
            search_mode="Steam storesearch",
            scored_candidates=[_scored_candidate(292030, "Star Odyssey", 0.92, matched=True)],
            duration_ms=115.0,
            logged_at=t2,
        )
        # Potential match for another game
        log.record_match(
            "verify-pending",
            _catalog_item("2002", "Space Relic"),
            MatchDecision(
                gog_id="2002",
                steam_appid=777,
                matched=False,
                match_tier="potential",
                combined_score=0.19,
                decision_band="band_c_low_score",
                decision_verified=True,
                decision_model="vllm-sr/d3-mini",
                decision_confidence=0.72,
                reason="rescued potential match",
            ),
            search_mode="Steam storesearch",
            logged_at=t3,
        )
        # Excluded manual override
        log.record_match(
            "update",
            _catalog_item("3003", "Demo Pack"),
            MatchDecision(gog_id="3003", matched=False, combined_score=0.0, reason="excluded"),
            search_mode="manual_override",
            manual_status="excluded",
            logged_at=t3,
        )

        # Lookup by gog_id returns newest first
        gog_rows = log.get_by_gog_id("1001")
        assert [r["id"] for r in gog_rows] == [id2, id1]
        assert gog_rows[0]["placement"] == "steam_to_gog"
        assert gog_rows[0]["matched"] is True
        assert gog_rows[0]["decision_verified"] is True
        assert gog_rows[1]["placement"] == "unmatched_gog"
        assert gog_rows[1]["next_check_at"] == "2026-12-17T10:00:00Z"
        assert gog_rows[1]["payload"]["excluded_steam_candidates"] == [999]
        assert gog_rows[1]["payload"]["steam_details_missing"] == [888]

        # Limit parameter works
        assert len(log.get_by_gog_id("1001", limit=1)) == 1

        # Lookup by steam_appid
        steam_rows = log.get_by_steam_appid(292030)
        assert len(steam_rows) == 1
        assert steam_rows[0]["gog_id"] == "1001"

        # Query by placement and run_type
        assert len(log.query_entries(placement="steam_to_gog_potential")) == 1
        assert len(log.query_entries(placement="excluded")) == 1
        assert len(log.query_entries(run_type="update")) == 2
        assert len(log.query_entries(placement="steam_to_gog", run_type="update")) == 1


def test_match_audit_log_uses_index_and_wal_mode(tmp_path: Path) -> None:
    db_path = tmp_path / DEFAULT_MATCH_LOG_FILENAME
    with MatchAuditLog(db_path) as log:
        log.record_match(
            "demo",
            _catalog_item("42", "Indexed Game"),
            MatchDecision(gog_id="42", matched=False, combined_score=0.1, reason="none"),
            search_mode="Steam storesearch",
        )

    conn = sqlite3.connect(db_path)
    try:
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(journal_mode).lower() == "wal"

        plan_rows = conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM match_logs WHERE gog_id = ? ORDER BY id DESC LIMIT ?",
            ("42", 20),
        ).fetchall()
        plan_text = " ".join(str(row[-1]) for row in plan_rows)
        assert "idx_match_logs_gog_id" in plan_text
    finally:
        conn.close()


def test_match_audit_log_allows_all_ten_verifiers_and_blocks_forbidden_keys(
    tmp_path: Path,
) -> None:
    all_verifiers = _all_ten_verifiers(0.8)
    assert "images" in all_verifiers
    assert "price" in all_verifiers

    db_path = tmp_path / DEFAULT_MATCH_LOG_FILENAME
    with MatchAuditLog(db_path) as log:
        log.record_match(
            "demo",
            _catalog_item("505", "All Verifiers"),
            MatchDecision(
                gog_id="505",
                steam_appid=1234,
                matched=True,
                match_tier="primary",
                combined_score=0.8,
                verifier_scores=all_verifiers,
                reason="matched",
            ),
            search_mode="Steam storesearch",
            scored_candidates=[
                _scored_candidate(1234, "All Verifiers", 0.8, matched=True, verifiers=all_verifiers)
            ],
        )
        rows = log.get_by_gog_id("505")
        assert len(rows) == 1
        assert len(rows[0]["payload"]["selected_verifiers"]) == 10
        assert len(rows[0]["payload"]["candidates"][0]["verifiers"]) == 10
        assert_no_forbidden_keys(rows[0]["payload"])

        # Injecting a forbidden key via choice_probabilities must trigger ForbiddenMetadataError.
        bad_verdict = DecisionVerdict(
            selected_appid=1234,
            candidate_appid=1234,
            is_match=True,
            confidence=0.9,
            model_name="vllm-sr/d3-mini",
            choice_probabilities={"images": 0.9},
        )
        with pytest.raises(ForbiddenMetadataError):
            log.record_match(
                "demo",
                _catalog_item("506", "Bad Payload"),
                MatchDecision(
                    gog_id="506",
                    steam_appid=1234,
                    matched=True,
                    match_tier="primary",
                    combined_score=0.9,
                    decision_verdict=bad_verdict,
                    reason="bad",
                ),
                search_mode="Steam storesearch",
            )


def test_decision_verdict_fields_and_text_fallback() -> None:
    gog = _gog_details()
    cands = [
        _scored_candidate(111, "Star Odyssey Classic", 0.55),
        _scored_candidate(222, "Star Odyssey II", 0.35),
    ]
    raw_response = {
        "answers": {
            "best_candidate": {
                "type": "choice",
                "choice": "app_111",
                "probabilities": {"none": 0.04, "app_111": 0.91234, "app_222": 0.04766},
            },
            "is_match": {"type": "noul", "noul": 0.87654},
        }
    }

    parsed = parse_d3_response(
        raw_response,
        cands,
        model_name="vllm-sr/d3-mini",
        images_sent=3,
        text_only_fallback=False,
    )
    assert parsed.choice_key == "app_111"
    assert parsed.choice_probabilities == {"none": 0.04, "app_111": 0.9123, "app_222": 0.0477}
    assert parsed.images_sent == 3
    assert parsed.text_only_fallback is False

    # Test D3DecisionVerifier text-only fallback sets images_sent & text_only_fallback=True
    stub = _StubModel([raw_response], fail_with_images=True)
    verifier = D3DecisionVerifier(model=stub)
    verdict = verifier.decide(gog, cands, include_images=True)
    assert verdict.images_sent == 3
    assert verdict.text_only_fallback is True
    assert verdict.choice_key == "app_111"
    assert verdict.choice_probabilities["app_111"] == 0.9123


def test_decision_router_sets_bands_and_verdict_and_formats_entry(tmp_path: Path) -> None:
    gog = _gog_details()

    no_cand = resolve_match_decision(gog, [], decision_verifier=None)
    assert no_cand.decision_band == "no_candidates"
    assert no_cand.decision_verdict is None

    heur_low = resolve_match_decision(
        gog, [_scored_candidate(10, "Low", 0.10)], decision_verifier=None
    )
    assert heur_low.decision_band == "heuristic_only"
    assert heur_low.decision_verdict is None

    heur_ok = resolve_match_decision(
        gog, [_scored_candidate(10, "Ok", 0.80, matched=True)], decision_verifier=None
    )
    assert heur_ok.decision_band == "heuristic_only"
    assert heur_ok.decision_verdict is None

    verdict_yes = DecisionVerdict(
        selected_appid=111,
        candidate_appid=111,
        is_match=True,
        confidence=0.89,
        noul_probability=0.91,
        model_name="vllm-sr/d3-mini",
        reason="selected app_111",
        choice_key="app_111",
        choice_probabilities={"none": 0.05, "app_111": 0.95},
        images_sent=2,
        text_only_fallback=True,
    )
    verifier = _FixedVerifier(verdict_yes)

    auto_high = resolve_match_decision(
        gog,
        [_scored_candidate(111, "Exact", 0.98, matched=True)],
        decision_verifier=verifier,
    )
    assert auto_high.decision_band == "auto_high_score"
    assert auto_high.decision_verdict is None
    assert verifier.calls == 0

    band_c_skip = resolve_match_decision(
        gog,
        [_scored_candidate(111, "Very Low", 0.12)],
        decision_verifier=verifier,
        verify_low_score=False,
    )
    assert band_c_skip.decision_band == "band_c_skipped"
    assert band_c_skip.decision_verdict is None
    assert verifier.calls == 0

    band_c_eval = resolve_match_decision(
        gog,
        [_scored_candidate(111, "Rescued Low", 0.12)],
        decision_verifier=verifier,
        verify_low_score=True,
    )
    assert band_c_eval.decision_band == "band_c_low_score"
    assert band_c_eval.decision_verdict == verdict_yes
    assert verifier.calls == 1

    cand_b = _scored_candidate(111, "Star Odyssey", 0.68)
    band_b_eval = resolve_match_decision(gog, [cand_b], decision_verifier=verifier)
    assert band_b_eval.decision_band == "band_b_uncertain"
    assert band_b_eval.decision_verdict == verdict_yes
    assert verifier.calls == 2

    db_path = tmp_path / DEFAULT_MATCH_LOG_FILENAME
    with MatchAuditLog(db_path) as log:
        log.record_match(
            "update",
            _catalog_item(),
            band_b_eval,
            search_mode="Steam storesearch",
            scored_candidates=[cand_b],
            duration_ms=250.4,
        )
        entries = log.get_by_gog_id("1001")
        assert len(entries) == 1
        formatted = format_audit_entry(entries[0])

    for expected in (
        "steam_to_gog",
        "0.6800",
        "band_b_uncertain",
        "app_111",
        "0.9100",
        "images_sent=2",
        "text_only_fallback=True",
        "Steam 111 (Star Odyssey)",
        "images: 0.6800",
        "price: 0.6800",
        "images detail check",
    ):
        assert expected in formatted
