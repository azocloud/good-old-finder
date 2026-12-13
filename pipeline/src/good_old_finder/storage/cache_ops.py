"""Cache state mutation helpers for catalog cache and unmatched retry tracking."""

from __future__ import annotations

import random
from datetime import datetime

from good_old_finder.models import (
    GogCatalogCacheData,
    GogCatalogGameEntry,
    GogCatalogItem,
    ManualOverridesData,
    MatchDecision,
    UnmatchedGogData,
    UnmatchedGogEntry,
    utc_now_iso,
)
from good_old_finder.storage.store import compute_next_check_at


def record_match_decision(
    item: GogCatalogItem,
    decision: MatchDecision,
    cache: GogCatalogCacheData,
    unmatched: UnmatchedGogData,
    now: datetime,
    *,
    rng: random.Random | None = None,
) -> None:
    """Record primary, potential, or unmatched decision into cache and unmatched_gog."""
    now_iso = utc_now_iso(now)
    existing_cache = cache.games.get(item.gog_id)
    first_seen = existing_cache.first_seen_at if existing_cache else now_iso
    verified_at = now_iso if decision.decision_verified else None

    if (decision.match_tier == "primary" or decision.matched) and decision.steam_appid is not None:
        cache.games[item.gog_id] = GogCatalogGameEntry(
            gog_id=item.gog_id,
            title=item.title,
            url=item.url,
            first_seen_at=first_seen,
            last_seen_at=now_iso,
            status="matched",
            steam_appid=decision.steam_appid,
            match_score=decision.combined_score,
            decision_verified=decision.decision_verified,
            decision_model=decision.decision_model,
            decision_verified_at=verified_at,
            decision_confidence=decision.decision_confidence,
        )
        unmatched.entries.pop(item.gog_id, None)
        return

    if decision.match_tier == "potential" and decision.steam_appid is not None:
        cache.games[item.gog_id] = GogCatalogGameEntry(
            gog_id=item.gog_id,
            title=item.title,
            url=item.url,
            first_seen_at=first_seen,
            last_seen_at=now_iso,
            status="potential_match",
            steam_appid=decision.steam_appid,
            match_score=decision.combined_score,
            decision_verified=True,
            decision_model=decision.decision_model,
            decision_verified_at=now_iso,
            decision_confidence=decision.decision_confidence,
        )
        unmatched.entries.pop(item.gog_id, None)
        return

    cache.games[item.gog_id] = GogCatalogGameEntry(
        gog_id=item.gog_id,
        title=item.title,
        url=item.url,
        first_seen_at=first_seen,
        last_seen_at=now_iso,
        status="unmatched",
        steam_appid=None,
        match_score=decision.combined_score,
        decision_verified=decision.decision_verified,
        decision_model=decision.decision_model,
        decision_verified_at=verified_at,
        decision_confidence=decision.decision_confidence,
    )
    prev = unmatched.entries.get(item.gog_id)
    check_count = (prev.check_count + 1) if prev else 1
    first_checked = prev.first_checked_at if prev else now_iso
    unmatched.entries[item.gog_id] = UnmatchedGogEntry(
        gog_id=item.gog_id,
        title=item.title,
        url=item.url,
        first_checked_at=first_checked,
        last_checked_at=now_iso,
        check_count=check_count,
        next_check_at=compute_next_check_at(check_count, now, rng=rng),
        last_best_score=decision.combined_score,
    )


def apply_manual_override_status(
    item: GogCatalogItem,
    cache: GogCatalogCacheData,
    unmatched: UnmatchedGogData,
    overrides: ManualOverridesData,
    now_iso: str,
) -> str | None:
    """Apply force_exclude_gog or force_match for an item if present in overrides."""
    existing = cache.games.get(item.gog_id)
    first_seen = existing.first_seen_at if existing else now_iso
    if item.gog_id in overrides.force_exclude_gog:
        cache.games[item.gog_id] = GogCatalogGameEntry(
            gog_id=item.gog_id,
            title=item.title,
            url=item.url,
            first_seen_at=first_seen,
            last_seen_at=now_iso,
            status="excluded",
            steam_appid=None,
            match_score=None,
            decision_verified=True,
            decision_model="manual_override",
            decision_verified_at=now_iso,
            decision_confidence=1.0,
        )
        unmatched.entries.pop(item.gog_id, None)
        return "excluded"
    if item.gog_id in overrides.force_match:
        fm = overrides.force_match[item.gog_id]
        cache.games[item.gog_id] = GogCatalogGameEntry(
            gog_id=item.gog_id,
            title=item.title,
            url=fm.gog_url,
            first_seen_at=first_seen,
            last_seen_at=now_iso,
            status="matched",
            steam_appid=fm.steam_appid,
            match_score=1.0,
            decision_verified=True,
            decision_model="manual_override",
            decision_verified_at=now_iso,
            decision_confidence=1.0,
        )
        unmatched.entries.pop(item.gog_id, None)
        return "matched"
    return None
