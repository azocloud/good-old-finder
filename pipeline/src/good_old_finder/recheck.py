"""Weighted-random recheck workflow for already matched GOG catalog games."""

from __future__ import annotations

import random
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from good_old_finder.matchers.decision_rate_limiter import DecisionQuotaExhaustedError
from good_old_finder.models import GogCatalogItem
from good_old_finder.storage.recheck_sampler import (
    DEFAULT_RECHECK_BATCH_SIZE,
    DEFAULT_RECHECK_MAX_SCORE,
    DEFAULT_RECHECK_MIN_SCORE,
    DEFAULT_RECHECK_WEIGHT_POWER,
    select_matched_recheck_batch,
)
from good_old_finder.storage.store import apply_overrides_and_build_outputs

if TYPE_CHECKING:
    from good_old_finder.orchestrator import PipelineOrchestrator, RunSummary


def run_recheck_matched(
    orch: PipelineOrchestrator,
    summary: RunSummary,
    *,
    batch_size: int = DEFAULT_RECHECK_BATCH_SIZE,
    min_score: float = DEFAULT_RECHECK_MIN_SCORE,
    max_score: float = DEFAULT_RECHECK_MAX_SCORE,
    exclude_decision_models: Sequence[str] | None = None,
    include_potential: bool = False,
    weight_power: float = DEFAULT_RECHECK_WEIGHT_POWER,
    now: datetime | None = None,
    checkpoint_every: int | None = None,
    rng: random.Random | None = None,
) -> RunSummary:
    """Pre-select a score-weighted random batch of cached matched games and recheck them.

    Selection happens upfront across the entire eligible population in
    `gog_catalog_cache.json` (position-independent weighted sampling without replacement),
    then each selected game is re-verified one by one against live GOG and Steam APIs
    (with optional decision model verification and per-game atomic checkpoints).

    Never mutates `sync_state.in_progress_run`, so interrupted `seed`/`update` runs
    remain safely resumable.
    """
    effective_checkpoint_every = orch._resolve_checkpoint_every(checkpoint_every)
    ref_now = (now or datetime.now(UTC)).astimezone(UTC)
    cache, unmatched, overrides = orch.store.load_all()
    excluded_steam = set(overrides.force_exclude_steam.keys())
    manual_pinned_ids = set(overrides.force_match.keys()) | set(
        overrides.force_exclude_gog.keys()
    )

    selection = select_matched_recheck_batch(
        cache,
        batch_size=batch_size,
        min_score=min_score,
        max_score=max_score,
        exclude_decision_models=exclude_decision_models,
        include_potential=include_potential,
        exclude_ids=manual_pinned_ids,
        weight_power=weight_power,
        rng=rng if rng is not None else orch.rng,
    )
    summary.rechecked_eligible = selection.eligible_count
    summary.rechecked_selected = len(selection.selected_ids)

    excluded_desc = (
        f", exclude_models={list(exclude_decision_models)}"
        if exclude_decision_models
        else ""
    )
    potential_desc = ", include_potential=True" if include_potential else ""
    orch.reporter.info(
        f"Selected {summary.rechecked_selected}/{summary.rechecked_eligible} eligible "
        f"matched game(s) from {len(cache.games)} cached entries "
        f"(batch_size={batch_size}, score=[{min_score:.2f}, {max_score:.2f}], "
        f"weight_power={weight_power:.2f}{potential_desc}{excluded_desc})"
    )

    if not selection.selected_ids:
        primary, potential = apply_overrides_and_build_outputs(
            cache, overrides, now=ref_now
        )
        summary.output_matches = len(primary.matches)
        summary.potential_output_matches = len(potential.matches)
        orch.reporter.info("No matched games selected for recheck; nothing to do.")
        return summary

    games_since_save = 0
    phase_label = (
        f"Rechecking matched games ({orch.decision_verifier.model_name})"
        if orch.decision_verifier is not None
        else "Rechecking matched games"
    )
    try:
        with orch.reporter.phase(phase_label, total=len(selection.selected_ids)) as bar:
            for gog_id in selection.selected_ids:
                entry = cache.games[gog_id]
                prev_status = entry.status
                prev_appid = entry.steam_appid
                prev_score = entry.match_score
                hydrated = orch.gog.fetch_catalog_item(entry.gog_id, entry.title)
                stub = hydrated or GogCatalogItem(
                    gog_id=entry.gog_id, title=entry.title, url=entry.url
                )
                extra_appids = [entry.steam_appid] if entry.steam_appid is not None else None
                bar.set_status(orch._status_line(summary, stub.title))
                orch._process_item(
                    stub,
                    cache,
                    unmatched,
                    overrides,
                    excluded_steam,
                    True,
                    ref_now,
                    summary,
                    run_type="recheck-matched",
                    extra_candidate_appids=extra_appids,
                )
                updated = cache.games[gog_id]
                if (updated.status, updated.steam_appid) != (prev_status, prev_appid):
                    summary.rechecked_changed += 1
                    prev_score_s = f"{prev_score:.3f}" if prev_score is not None else "none"
                    new_score_s = (
                        f"{updated.match_score:.3f}"
                        if updated.match_score is not None
                        else "none"
                    )
                    orch.reporter.info(
                        f"Recheck changed GOG {gog_id} ({stub.title}): "
                        f"{prev_status}(steam={prev_appid}, score={prev_score_s}) -> "
                        f"{updated.status}(steam={updated.steam_appid}, score={new_score_s})"
                    )
                bar.advance(1, status=orch._status_line(summary, stub.title))
                games_since_save = orch._maybe_checkpoint(
                    games_since_save + 1,
                    effective_checkpoint_every,
                    cache,
                    unmatched,
                    overrides,
                    ref_now,
                    summary,
                )
    except DecisionQuotaExhaustedError as exc:
        summary.quota_exhausted = True
        orch.reporter.warning(str(exc))
    except KeyboardInterrupt:
        summary.interrupted = True
        orch.reporter.warning("Recheck interrupted; flushing final checkpoint...")
        raise
    finally:
        if summary.processed > 0:
            orch._save_outputs(cache, unmatched, overrides, ref_now, summary)
        else:
            primary, potential = apply_overrides_and_build_outputs(
                cache, overrides, now=ref_now
            )
            summary.output_matches = len(primary.matches)
            summary.potential_output_matches = len(potential.matches)

    return summary
