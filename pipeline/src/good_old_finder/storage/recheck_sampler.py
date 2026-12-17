"""Position-independent inverse-score weighted sampling for rechecking matched games."""

from __future__ import annotations

import heapq
import math
import random
from collections.abc import Sequence
from dataclasses import dataclass

from good_old_finder.matchers.decision_providers import parse_decision_model_spec
from good_old_finder.matchers.decision_router import AUTO_ACCEPT_SCORE
from good_old_finder.models import GogCatalogCacheData, GogCatalogGameEntry

DEFAULT_RECHECK_BATCH_SIZE: int = 100
DEFAULT_RECHECK_MIN_SCORE: float = 0.0
DEFAULT_RECHECK_MAX_SCORE: float = AUTO_ACCEPT_SCORE
DEFAULT_RECHECK_WEIGHT_POWER: float = 3.0
RECHECK_WEIGHT_EPSILON: float = 0.01


@dataclass(frozen=True)
class RecheckSelection:
    """Result of pre-selecting a weighted-random batch of cached matched games."""

    eligible_count: int
    selected_ids: list[str]


def normalize_excluded_decision_models(models: Sequence[str] | None) -> frozenset[str]:
    """Normalize excluded decision model identifiers (supporting aliases and CSV values).

    Supports both repeated CLI values (`['hf/d3-mini', 'gemini/gemini-decision-2']`)
    and comma-separated strings (`['hf/d3-mini,gemini/gemini-decision-2']`), as well as
    non-provider sentinel strings stored in cache (`'auto_high_score'`, `'manual_override'`).
    """
    if not models:
        return frozenset()

    normalized: set[str] = set()
    for raw_item in models:
        for part in raw_item.split(","):
            token = part.strip()
            if not token:
                continue
            normalized.add(token.lower())
            try:
                spec = parse_decision_model_spec(token)
            except ValueError:
                continue
            normalized.add(spec.canonical_name.lower())
            if spec.provider == "hf":
                normalized.add(f"hf/{spec.model_id}".lower())
    return frozenset(normalized)


def _is_excluded_by_decision_model(
    entry: GogCatalogGameEntry, excluded_models: frozenset[str]
) -> bool:
    """Return True if `entry` was decision-verified by any model in `excluded_models`."""
    if not excluded_models or not entry.decision_verified or not entry.decision_model:
        return False
    raw_model = entry.decision_model.strip()
    if not raw_model:
        return False
    if raw_model.lower() in excluded_models:
        return True
    try:
        spec = parse_decision_model_spec(raw_model)
    except ValueError:
        return False
    return spec.canonical_name.lower() in excluded_models


def compute_recheck_weight(
    match_score: float,
    *,
    weight_power: float = DEFAULT_RECHECK_WEIGHT_POWER,
    epsilon: float = RECHECK_WEIGHT_EPSILON,
) -> float:
    """Compute strictly positive sampling weight favoring lower match scores.

    Formula:
        w(s) = (1 - clamp(s, 0, 1) + epsilon) ** weight_power

    Higher `match_score` yields dramatically smaller weight while remaining strictly > 0
    even at score == 1.0. Setting `weight_power=0.0` yields uniform weight 1.0.
    """
    if not math.isfinite(match_score):
        raise ValueError("match_score must be finite")
    if not math.isfinite(weight_power) or weight_power < 0.0:
        raise ValueError("weight_power must be finite and >= 0")
    if not math.isfinite(epsilon) or epsilon <= 0.0:
        raise ValueError("epsilon must be finite and > 0")

    clamped = min(1.0, max(0.0, float(match_score)))
    return float((1.0 - clamped + epsilon) ** weight_power)


def select_matched_recheck_batch(
    cache: GogCatalogCacheData,
    *,
    batch_size: int = DEFAULT_RECHECK_BATCH_SIZE,
    min_score: float = DEFAULT_RECHECK_MIN_SCORE,
    max_score: float = DEFAULT_RECHECK_MAX_SCORE,
    exclude_decision_models: Sequence[str] | None = None,
    include_potential: bool = False,
    exclude_ids: set[str] | None = None,
    weight_power: float = DEFAULT_RECHECK_WEIGHT_POWER,
    rng: random.Random | None = None,
) -> RecheckSelection:
    """Pre-select up to `batch_size` matched GOG IDs via weighted sampling without replacement.

    Uses Efraimidis-Spirakis exponential-key sampling over the ENTIRE eligible population
    before truncating to `batch_size`:
        E_i = -ln(U_i) / w(score_i),   U_i ~ Uniform(0, 1]
    Taking the `batch_size` entries with the smallest E_i is distributionally identical to
    sequential weighted sampling without replacement and is strictly independent of entry
    position in `gog_catalog_cache.json`.
    """
    if batch_size < 0:
        raise ValueError("batch_size must be >= 0")
    if not math.isfinite(min_score) or not (0.0 <= min_score <= 1.0):
        raise ValueError("min_score must be within [0.0, 1.0]")
    if not math.isfinite(max_score) or not (0.0 <= max_score <= 1.0):
        raise ValueError("max_score must be within [0.0, 1.0]")
    if min_score > max_score:
        raise ValueError(f"min_score ({min_score}) must be <= max_score ({max_score})")
    if not math.isfinite(weight_power) or weight_power < 0.0:
        raise ValueError("weight_power must be finite and >= 0")

    allowed_statuses = {"matched", "potential_match"} if include_potential else {"matched"}
    excluded_id_set = exclude_ids or set()
    excluded_models = normalize_excluded_decision_models(exclude_decision_models)

    eligible: list[tuple[str, float]] = []
    for gog_id in sorted(cache.games.keys()):
        if gog_id in excluded_id_set:
            continue
        entry = cache.games[gog_id]
        if entry.status not in allowed_statuses:
            continue
        if entry.match_score is None:
            continue
        if not (min_score <= entry.match_score <= max_score):
            continue
        if _is_excluded_by_decision_model(entry, excluded_models):
            continue
        eligible.append((gog_id, entry.match_score))

    eligible_count = len(eligible)
    if batch_size == 0 or eligible_count == 0:
        return RecheckSelection(eligible_count=eligible_count, selected_ids=[])

    rand = rng.random if rng is not None else random.random
    keyed: list[tuple[float, float, str]] = []
    for gog_id, score in eligible:
        weight = compute_recheck_weight(score, weight_power=weight_power)
        # 1.0 - rand() maps [0.0, 1.0) -> (0.0, 1.0], preventing math.log(0).
        u = 1.0 - rand()
        exp_key = 0.0 if u >= 1.0 else (-math.log(u) / weight)
        keyed.append((exp_key, rand(), gog_id))

    k = min(batch_size, eligible_count)
    chosen = heapq.nsmallest(k, keyed, key=lambda row: (row[0], row[1]))
    return RecheckSelection(
        eligible_count=eligible_count,
        selected_ids=[gog_id for _, _, gog_id in chosen],
    )
