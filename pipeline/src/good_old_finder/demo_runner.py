"""Bounded live/offline demo runner delegated by `PipelineOrchestrator.demo`."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from good_old_finder.demo_fixtures import offline_demo_samples
from good_old_finder.matchers.decision_rate_limiter import DecisionQuotaExhaustedError
from good_old_finder.matchers.decision_router import resolve_match_decision
from good_old_finder.models import (
    GogCatalogCacheData,
    GogCatalogItem,
    GogFullDetails,
    ManualOverridesData,
    ScoredCandidate,
    SteamFullDetails,
    UnmatchedGogData,
    utc_now_iso,
)
from good_old_finder.storage.cache_ops import record_match_decision
from good_old_finder.storage.store import DataStore, apply_overrides_and_build_outputs

if TYPE_CHECKING:
    from good_old_finder.orchestrator import PipelineOrchestrator, RunSummary


def run_demo(
    orch: PipelineOrchestrator,
    summary: RunSummary,
    *,
    limit: int = 3,
    output_dir: Path | None = None,
    offline: bool = False,
    now: datetime | None = None,
) -> RunSummary:
    """Run a small end-to-end matching demo writing outputs to `output_dir`."""
    target_store = DataStore(output_dir) if output_dir else orch.store
    ref_now = (now or datetime.now(UTC)).astimezone(UTC)
    now_iso = utc_now_iso(ref_now)
    cache = GogCatalogCacheData(updated_at=now_iso)
    unmatched = UnmatchedGogData(updated_at=now_iso)
    overrides = ManualOverridesData()

    demo_rows: list[tuple[GogFullDetails, list[SteamFullDetails], list[int]]] = []
    if offline:
        orch.reporter.info(f"Running offline demo with up to {limit} fixture game(s)...")
        demo_rows = [(d, sl, []) for d, sl in offline_demo_samples()[:limit]]
    else:
        orch.reporter.info(
            f"Running live demo (limit={limit}); fetching GOG catalog page 1..."
        )
        items, _ = orch.gog.fetch_catalog_page(page=1, limit=max(limit, 3))
        for item in items[:limit]:
            orch.reporter.detail(f"Fetching live details/candidates for {item.title}...")
            details = orch.gog.fetch_product_details(item.gog_id, catalog_item=item)
            cands = orch._find_candidates(
                details.title, use_live_search=True, gog_url=details.url
            )
            steam_list: list[SteamFullDetails] = []
            missing_cands: list[int] = []
            for c in cands:
                sd = orch.steam.fetch_app_details(c.appid)
                (missing_cands.append(c.appid) if sd is None else steam_list.append(sd))
            demo_rows.append((details, steam_list, missing_cands))

    try:
        with orch.reporter.phase("Demo matching", total=len(demo_rows)) as bar:
            for gog_details, steam_list, missing_cands in demo_rows:
                t_item = time.monotonic()
                bar.set_status(orch._status_line(summary, gog_details.title))
                scored = [
                    ScoredCandidate(steam=sd, decision=orch.scorer.score(gog_details, sd))
                    for sd in steam_list
                ]
                best = resolve_match_decision(
                    gog_details,
                    scored,
                    decision_verifier=orch.decision_verifier,
                    include_images=orch.include_decision_images,
                    verify_low_score=orch.verify_low_score,
                )
                item = GogCatalogItem(
                    gog_id=gog_details.gog_id, title=gog_details.title, url=gog_details.url
                )
                record_match_decision(item, best, cache, unmatched, ref_now, rng=orch.rng)
                summary.processed += 1
                if best.match_tier == "primary" or best.matched:
                    summary.matched += 1
                elif best.match_tier == "potential":
                    summary.potential_matched += 1
                else:
                    summary.unmatched += 1
                unmatched_entry = unmatched.entries.get(item.gog_id)
                next_check_at = unmatched_entry.next_check_at if unmatched_entry else None
                orch.reporter.log_decision(item, best, next_check_at=next_check_at)
                orch._log_outcome(
                    "demo",
                    item,
                    best,
                    t_item,
                    search_mode="offline fixtures" if offline else "Steam storesearch",
                    scored_candidates=scored,
                    missing_details=missing_cands,
                    next_check_at=next_check_at,
                )
                bar.advance(1, status=orch._status_line(summary, gog_details.title))
    except DecisionQuotaExhaustedError as exc:
        summary.quota_exhausted = True
        orch.reporter.warning(str(exc))

    primary, potential = apply_overrides_and_build_outputs(cache, overrides, now=ref_now)
    target_store.save_all(
        cache,
        unmatched,
        primary,
        overrides=overrides,
        potential_steam_to_gog=potential,
    )
    summary.output_matches = len(primary.matches)
    summary.potential_output_matches = len(potential.matches)
    orch.reporter.info(f"Demo outputs written to {target_store.data_dir}")
    return summary
