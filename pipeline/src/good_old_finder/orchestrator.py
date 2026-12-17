"""Pipeline orchestrator for seed, weekly incremental update, overrides, and demo."""

from __future__ import annotations

import random
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from good_old_finder.clients.gog import GogClient
from good_old_finder.clients.steam import SteamClient
from good_old_finder.demo_fixtures import offline_demo_samples
from good_old_finder.matchers.decision_model import DecisionVerifier
from good_old_finder.matchers.decision_rate_limiter import DecisionQuotaExhaustedError
from good_old_finder.matchers.decision_router import resolve_match_decision
from good_old_finder.matchers.scorer import MatchScorer
from good_old_finder.matchers.title import normalize_title
from good_old_finder.models import (
    GogCatalogCacheData,
    GogCatalogItem,
    GogFullDetails,
    InProgressRunState,
    ManualOverridesData,
    MatchDecision,
    ScoredCandidate,
    SteamCandidate,
    SteamFullDetails,
    SteamToGogData,
    UnmatchedGogData,
    utc_now_iso,
)
from good_old_finder.progress import NullProgressReporter, ProgressReporter
from good_old_finder.recheck import run_recheck_matched
from good_old_finder.search.local_index import LocalSteamIndex
from good_old_finder.storage.cache_ops import (
    apply_manual_override_status,
    record_match_decision,
)
from good_old_finder.storage.match_log import MatchAuditLog
from good_old_finder.storage.recheck_sampler import (
    DEFAULT_RECHECK_BATCH_SIZE,
    DEFAULT_RECHECK_MAX_SCORE,
    DEFAULT_RECHECK_MIN_SCORE,
    DEFAULT_RECHECK_WEIGHT_POWER,
)
from good_old_finder.storage.retry_schedule import (
    DEFAULT_RETRY_BATCH_SIZE,
    select_unmatched_retry_batch,
)
from good_old_finder.storage.store import (
    DataStore,
    apply_overrides_and_build_outputs,
    parse_iso_utc,
)


@dataclass
class RunSummary:
    """Summary counters returned by pipeline runs."""

    processed: int = 0
    matched: int = 0
    potential_matched: int = 0
    unmatched: int = 0
    excluded: int = 0
    retried: int = 0
    decision_backfilled: int = 0
    rechecked_eligible: int = 0
    rechecked_selected: int = 0
    rechecked_changed: int = 0
    output_matches: int = 0
    potential_output_matches: int = 0
    resumed: bool = False
    interrupted: bool = False
    quota_exhausted: bool = False
    catalog_pages_fetched: int = 0


class PipelineOrchestrator:
    """Coordinates GOG/Steam fetching, candidate generation, verification, and caching."""

    def __init__(
        self,
        data_dir: Path,
        gog_client: GogClient,
        steam_client: SteamClient,
        scorer: MatchScorer,
        local_index: LocalSteamIndex | None = None,
        decision_verifier: DecisionVerifier | None = None,
        verify_low_score: bool = True,
        include_decision_images: bool = True,
        checkpoint_every: int = 1,
        reporter: ProgressReporter | None = None,
        match_log: MatchAuditLog | None = None,
        rng: random.Random | None = None,
    ) -> None:
        if checkpoint_every < 1:
            raise ValueError("checkpoint_every must be >= 1")
        self.store = DataStore(data_dir)
        self.gog = gog_client
        self.steam = steam_client
        self.scorer = scorer
        self.local_index = local_index
        self.decision_verifier = decision_verifier
        self.verify_low_score = verify_low_score
        self.include_decision_images = include_decision_images
        self.checkpoint_every = checkpoint_every
        self.reporter: ProgressReporter = reporter or NullProgressReporter()
        self.match_log = match_log
        self.rng = rng

    def _find_candidates(
        self, title: str, use_live_search: bool, top_k: int = 5
    ) -> list[SteamCandidate]:
        if not use_live_search and self.local_index is not None:
            return self.local_index.search(title, top_k=top_k)
        candidates = self.steam.search_apps(title, limit=top_k)
        if not candidates:
            normalized = normalize_title(title)
            if normalized and normalized != title.lower():
                candidates = self.steam.search_apps(normalized, limit=top_k)
        return candidates

    def _match_details_with_trace(
        self,
        gog_details: GogFullDetails,
        excluded_steam: set[str] | None = None,
        use_live_search: bool = True,
        top_k: int = 5,
    ) -> tuple[MatchDecision, str, list[ScoredCandidate], list[int], list[int]]:
        """Find candidates, score them, and return final MatchDecision plus audit trace."""
        search_mode = (
            "Steam storesearch"
            if (use_live_search or self.local_index is None)
            else "local Steam index"
        )
        candidates = self._find_candidates(
            gog_details.title, use_live_search=use_live_search, top_k=top_k
        )
        self.reporter.detail(
            f"GOG {gog_details.gog_id} ({gog_details.title}): "
            f"{len(candidates)} candidate(s) via {search_mode}"
        )
        excluded = excluded_steam or set()
        scored_candidates: list[ScoredCandidate] = []
        excluded_candidates: list[int] = []
        missing_details: list[int] = []

        for candidate in candidates:
            if str(candidate.appid) in excluded:
                excluded_candidates.append(candidate.appid)
                self.reporter.detail(f"Skipping excluded Steam AppID {candidate.appid}")
                continue
            self.reporter.detail(
                f"Fetching Steam appdetails for {candidate.appid} ({candidate.name})"
            )
            steam_details = self.steam.fetch_app_details(candidate.appid)
            if steam_details is None:
                missing_details.append(candidate.appid)
                continue
            decision = self.scorer.score(gog_details, steam_details)
            scored_candidates.append(ScoredCandidate(steam=steam_details, decision=decision))

        final = resolve_match_decision(
            gog_details,
            scored_candidates,
            decision_verifier=self.decision_verifier,
            include_images=self.include_decision_images,
            verify_low_score=self.verify_low_score,
        )
        return final, search_mode, scored_candidates, excluded_candidates, missing_details

    def match_details(
        self,
        gog_details: GogFullDetails,
        excluded_steam: set[str] | None = None,
        use_live_search: bool = True,
        top_k: int = 5,
    ) -> MatchDecision:
        """Find candidates and resolve a single final MatchDecision for a GOG game."""
        return self._match_details_with_trace(
            gog_details,
            excluded_steam=excluded_steam,
            use_live_search=use_live_search,
            top_k=top_k,
        )[0]

    def _log_outcome(
        self,
        run_type: str,
        item: GogCatalogItem,
        decision: MatchDecision,
        t0: float,
        *,
        search_mode: str,
        scored_candidates: list[ScoredCandidate] | None = None,
        excluded_candidates: list[int] | None = None,
        missing_details: list[int] | None = None,
        manual_status: str | None = None,
        next_check_at: str | None = None,
    ) -> None:
        if self.match_log is None:
            return
        self.match_log.record_match(
            run_type,
            item,
            decision,
            search_mode=search_mode,
            scored_candidates=scored_candidates,
            excluded_steam_candidates=excluded_candidates,
            steam_details_missing=missing_details,
            manual_status=manual_status,
            next_check_at=next_check_at,
            duration_ms=(time.monotonic() - t0) * 1000.0,
        )

    def _process_item(
        self,
        item: GogCatalogItem,
        cache: GogCatalogCacheData,
        unmatched: UnmatchedGogData,
        overrides: ManualOverridesData,
        excluded_steam: set[str],
        use_live_search: bool,
        ref_now: datetime,
        summary: RunSummary,
        run_type: str = "update",
    ) -> None:
        t0 = time.monotonic()
        now_iso = utc_now_iso(ref_now)
        manual_status = apply_manual_override_status(item, cache, unmatched, overrides, now_iso)
        if manual_status in {"excluded", "matched"}:
            summary.processed += 1
            if manual_status == "excluded":
                summary.excluded += 1
                decision = MatchDecision(
                    gog_id=item.gog_id,
                    matched=False,
                    combined_score=0.0,
                    decision_band="manual_override",
                    reason="manual exclude override",
                )
            else:
                fm = overrides.force_match[item.gog_id]
                summary.matched += 1
                decision = MatchDecision(
                    gog_id=item.gog_id,
                    steam_appid=fm.steam_appid,
                    matched=True,
                    match_tier="primary",
                    combined_score=1.0,
                    decision_band="manual_override",
                    decision_model="manual_override",
                    decision_verified=True,
                    decision_confidence=1.0,
                    reason=fm.reason or "manual match override",
                )
            self.reporter.log_decision(item, decision, manual_status=manual_status)
            self._log_outcome(
                run_type, item, decision, t0,
                search_mode="manual_override", manual_status=manual_status,
            )
            return

        self.reporter.detail(f"Fetching GOG product details for {item.gog_id} ({item.title})")
        details = self.gog.fetch_product_details(item.gog_id, catalog_item=item)
        decision, search_mode, scored, excluded_cands, missing_details = (
            self._match_details_with_trace(
                details, excluded_steam=excluded_steam, use_live_search=use_live_search
            )
        )
        record_match_decision(item, decision, cache, unmatched, ref_now, rng=self.rng)
        summary.processed += 1
        if decision.match_tier == "primary" or decision.matched:
            summary.matched += 1
        elif decision.match_tier == "potential":
            summary.potential_matched += 1
        else:
            summary.unmatched += 1
        unmatched_entry = unmatched.entries.get(item.gog_id)
        next_check_at = unmatched_entry.next_check_at if unmatched_entry else None
        self.reporter.log_decision(item, decision, next_check_at=next_check_at)
        self._log_outcome(
            run_type, item, decision, t0, search_mode=search_mode,
            scored_candidates=scored, excluded_candidates=excluded_cands,
            missing_details=missing_details, next_check_at=next_check_at,
        )

    def _status_line(self, summary: RunSummary, current_title: str = "") -> str:
        counts = (
            f"matched={summary.matched} potential={summary.potential_matched} "
            f"unmatched={summary.unmatched}"
        )
        if not current_title:
            return counts
        short_title = current_title[:28] + ("..." if len(current_title) > 28 else "")
        return f"{counts} | {short_title}"

    def _resolve_checkpoint_every(self, checkpoint_every: int | None) -> int:
        value = self.checkpoint_every if checkpoint_every is None else checkpoint_every
        if value < 1:
            raise ValueError("checkpoint_every must be >= 1")
        return value

    def _maybe_checkpoint(
        self,
        games_since_save: int,
        checkpoint_every: int,
        cache: GogCatalogCacheData,
        unmatched: UnmatchedGogData,
        overrides: ManualOverridesData,
        ref_now: datetime,
        summary: RunSummary | None = None,
        *,
        force: bool = False,
    ) -> int:
        if force or games_since_save >= checkpoint_every:
            self._save_outputs(cache, unmatched, overrides, ref_now, summary)
            self.reporter.detail(
                f"Checkpoint saved ({len(cache.games)} cached, {len(unmatched.entries)} unmatched)"
            )
            return 0
        return games_since_save

    def _save_outputs(
        self,
        cache: GogCatalogCacheData,
        unmatched: UnmatchedGogData,
        overrides: ManualOverridesData,
        ref_now: datetime,
        summary: RunSummary | None = None,
    ) -> tuple[SteamToGogData, SteamToGogData]:
        now_iso = utc_now_iso(ref_now)
        cache.updated_at = now_iso
        unmatched.updated_at = now_iso
        primary, potential = apply_overrides_and_build_outputs(cache, overrides, now=ref_now)
        self.store.save_all(cache, unmatched, primary, potential_steam_to_gog=potential)
        if summary is not None:
            summary.output_matches = len(primary.matches)
            summary.potential_output_matches = len(potential.matches)
        return primary, potential

    def seed(
        self,
        dataset_path: Path,
        max_pages: int | None = None,
        limit: int | None = None,
        now: datetime | None = None,
        resume: bool = True,
        checkpoint_every: int | None = None,
    ) -> RunSummary:
        """Initial bulk seed matching GOG catalog against local Steam title index."""
        effective_checkpoint_every = self._resolve_checkpoint_every(checkpoint_every)
        self.reporter.info(f"Loading local Steam dataset from {dataset_path}...")
        t0 = time.monotonic()
        self.local_index = LocalSteamIndex.from_file(dataset_path)
        self.reporter.info(
            f"Indexed {len(self.local_index):,} Steam titles in {time.monotonic() - t0:.2f}s"
        )
        ref_now = (now or datetime.now(UTC)).astimezone(UTC)
        now_iso = utc_now_iso(ref_now)
        cache, unmatched, overrides = self.store.load_all()
        excluded_steam = set(overrides.force_exclude_steam.keys())
        summary = RunSummary()

        existing_run = cache.sync_state.in_progress_run
        if resume and existing_run is not None and existing_run.run_type == "seed":
            in_progress = existing_run
            start_page = in_progress.catalog_page
            summary.resumed = True
            self.reporter.info(
                f"Resuming interrupted seed at GOG catalog page {start_page} "
                f"({len(cache.games)} already cached)"
            )
        else:
            in_progress = InProgressRunState(
                run_type="seed",
                started_at=now_iso,
                catalog_page=1,
                catalog_done=False,
            )
            cache.sync_state.in_progress_run = in_progress
            start_page = 1
            self.reporter.info(
                f"Starting fresh seed ({len(cache.games)} already cached, "
                f"checkpoint_every={effective_checkpoint_every})"
            )

        games_since_save = 0
        hit_limit = False
        truncated_by_max_pages = False
        page = start_page
        estimated_total: int | None = limit

        try:
            with self.reporter.phase("Seeding GOG catalog", total=estimated_total) as bar:
                while True:
                    if limit is not None and summary.processed >= limit:
                        hit_limit = True
                        break
                    self.reporter.info(f"Fetching GOG catalog page {page}...")
                    items, total_pages = self.gog.fetch_catalog_page(page=page)
                    summary.catalog_pages_fetched += 1
                    if limit is None and estimated_total is None and items:
                        remaining_pages = (
                            (max_pages if max_pages is not None else total_pages) - page + 1
                        )
                        estimated_total = max(1, remaining_pages * len(items))
                        bar.set_total(estimated_total)
                    self.reporter.detail(
                        f"Page {page}/{total_pages}: {len(items)} item(s) returned"
                    )
                    skipped_on_page = 0
                    for item in items:
                        if limit is not None and summary.processed >= limit:
                            hit_limit = True
                            break
                        if item.gog_id in cache.games:
                            cache.games[item.gog_id].last_seen_at = now_iso
                            skipped_on_page += 1
                            continue
                        bar.set_status(self._status_line(summary, item.title))
                        self._process_item(
                            item, cache, unmatched, overrides, excluded_steam,
                            False, ref_now, summary, run_type="seed",
                        )
                        bar.advance(1, status=self._status_line(summary, item.title))
                        games_since_save = self._maybe_checkpoint(
                            games_since_save + 1, effective_checkpoint_every,
                            cache, unmatched, overrides, ref_now, summary,
                        )

                    if skipped_on_page:
                        self.reporter.detail(
                            f"Page {page}: skipped {skipped_on_page} already-cached GOG game(s)"
                        )
                    if hit_limit:
                        self.reporter.info(f"Reached --limit={limit}; stopping seed run.")
                        break
                    if page >= total_pages:
                        in_progress.catalog_done = True
                        break
                    if max_pages is not None and page >= max_pages:
                        in_progress.catalog_page = page + 1
                        truncated_by_max_pages = True
                        games_since_save = self._maybe_checkpoint(
                            games_since_save, effective_checkpoint_every,
                            cache, unmatched, overrides, ref_now, summary, force=True,
                        )
                        self.reporter.info(f"Reached --max-pages={max_pages}; checkpoint saved.")
                        break

                    in_progress.catalog_page = page + 1
                    games_since_save = self._maybe_checkpoint(
                        games_since_save, effective_checkpoint_every,
                        cache, unmatched, overrides, ref_now, summary, force=True,
                    )
                    page += 1

            if not hit_limit and not truncated_by_max_pages:
                cache.sync_state.in_progress_run = None
                cache.sync_state.last_completed_seed_at = utc_now_iso(ref_now)
                self.reporter.info("Completed full seed catalog scan; cleared in_progress_run.")
        except DecisionQuotaExhaustedError as exc:
            summary.quota_exhausted = True
            self.reporter.warning(str(exc))
        except KeyboardInterrupt:
            summary.interrupted = True
            self.reporter.warning("Seed interrupted; flushing final checkpoint...")
            raise
        finally:
            self._save_outputs(cache, unmatched, overrides, ref_now, summary)
        return summary

    def _run_decision_backfill(
        self,
        cache: GogCatalogCacheData,
        unmatched: UnmatchedGogData,
        overrides: ManualOverridesData,
        excluded_steam: set[str],
        already_processed: set[str],
        use_live_search: bool,
        limit: int | None,
        ref_now: datetime,
        summary: RunSummary,
        *,
        checkpoint_every: int = 1,
        games_since_save: int = 0,
        run_type: str = "update",
    ) -> tuple[int, bool]:
        if self.decision_verifier is None:
            return games_since_save, False
        pending_ids = [
            gid
            for gid, entry in cache.games.items()
            if gid not in already_processed
            and not entry.decision_verified
            and entry.status in {"matched", "unmatched"}
        ]
        if not pending_ids:
            self.reporter.detail("No unverified cache entries pending decision model backfill.")
            return games_since_save, False

        remaining_budget = (
            max(0, limit - summary.processed) if limit is not None else len(pending_ids)
        )
        bar_total = min(len(pending_ids), remaining_budget)
        model_label = self.decision_verifier.model_name
        self.reporter.info(
            f"Backfilling {len(pending_ids)} unverified game(s) with {model_label}..."
        )
        hit_limit = False
        with self.reporter.phase(f"Decision backfill ({model_label})", total=bar_total) as bar:
            for gog_id in pending_ids:
                if limit is not None and summary.processed >= limit:
                    hit_limit = True
                    break
                entry = cache.games[gog_id]
                stub = GogCatalogItem(gog_id=entry.gog_id, title=entry.title, url=entry.url)
                before = summary.processed
                bar.set_status(self._status_line(summary, stub.title))
                self._process_item(
                    stub, cache, unmatched, overrides, excluded_steam,
                    use_live_search, ref_now, summary, run_type=run_type,
                )
                if (
                    summary.processed > before
                    and gog_id not in overrides.force_match
                    and gog_id not in overrides.force_exclude_gog
                ):
                    summary.decision_backfilled += 1
                if summary.processed > before:
                    bar.advance(1, status=self._status_line(summary, stub.title))
                    games_since_save += 1
                    games_since_save = self._maybe_checkpoint(
                        games_since_save,
                        checkpoint_every,
                        cache,
                        unmatched,
                        overrides,
                        ref_now,
                        summary,
                    )
        return games_since_save, hit_limit

    def update(
        self,
        max_pages: int | None = None,
        limit: int | None = None,
        now: datetime | None = None,
        resume: bool = True,
        checkpoint_every: int | None = None,
        known_streak_stop: int = 3,
        retry_batch_size: int = DEFAULT_RETRY_BATCH_SIZE,
    ) -> RunSummary:
        """Weekly incremental update for new GOG IDs, unmatched retries, and unverified entries."""
        effective_checkpoint_every = self._resolve_checkpoint_every(checkpoint_every)
        if known_streak_stop < 1:
            raise ValueError("known_streak_stop must be >= 1")
        if retry_batch_size < 0:
            raise ValueError("retry_batch_size must be >= 0")
        ref_now = (now or datetime.now(UTC)).astimezone(UTC)
        now_iso = utc_now_iso(ref_now)
        cache, unmatched, overrides = self.store.load_all()
        excluded_steam = set(overrides.force_exclude_steam.keys())
        summary = RunSummary()
        processed_ids: set[str] = set()

        existing_run = cache.sync_state.in_progress_run
        if resume and existing_run is not None and existing_run.run_type == "update":
            in_progress = existing_run
            run_started_at = parse_iso_utc(in_progress.started_at)
            summary.resumed = True
            self.reporter.info(
                f"Resuming interrupted update at page {in_progress.catalog_page} "
                f"(catalog_done={in_progress.catalog_done}, {len(cache.games)} cached)"
            )
        else:
            run_started_at = ref_now
            in_progress = InProgressRunState(
                run_type="update",
                started_at=now_iso,
                catalog_page=1,
                catalog_done=False,
            )
            cache.sync_state.in_progress_run = in_progress
            self.reporter.info(
                f"Starting weekly update ({len(cache.games)} cached, "
                f"{len(unmatched.entries)} unmatched tracked)"
            )

        games_since_save = 0
        hit_limit = False

        try:
            if not in_progress.catalog_done:
                page = in_progress.catalog_page
                consecutive_prior_known = 0
                with self.reporter.phase("Weekly update: new GOG games", total=limit) as bar:
                    while True:
                        if limit is not None and summary.processed >= limit:
                            hit_limit = True
                            break
                        self.reporter.info(f"Fetching GOG catalog page {page}...")
                        items, total_pages = self.gog.fetch_catalog_page(page=page)
                        summary.catalog_pages_fetched += 1
                        saw_new_on_page = False
                        saw_prior_known_on_page = False
                        reached_watermark = False

                        for item in items:
                            if limit is not None and summary.processed >= limit:
                                hit_limit = True
                                break
                            if item.gog_id in cache.games:
                                cache.games[item.gog_id].last_seen_at = now_iso
                                entry_first_seen = parse_iso_utc(
                                    cache.games[item.gog_id].first_seen_at
                                )
                                if entry_first_seen < run_started_at:
                                    saw_prior_known_on_page = True
                                    consecutive_prior_known += 1
                                    if (
                                        max_pages is None
                                        and consecutive_prior_known >= known_streak_stop
                                    ):
                                        reached_watermark = True
                                        break
                                continue

                            saw_new_on_page = True
                            consecutive_prior_known = 0
                            processed_ids.add(item.gog_id)
                            bar.set_status(self._status_line(summary, item.title))
                            self._process_item(
                                item, cache, unmatched, overrides, excluded_steam,
                                True, ref_now, summary, run_type="update",
                            )
                            bar.advance(1, status=self._status_line(summary, item.title))
                            games_since_save = self._maybe_checkpoint(
                                games_since_save + 1, effective_checkpoint_every,
                                cache, unmatched, overrides, ref_now, summary,
                            )

                        if hit_limit:
                            self.reporter.info(f"Reached --limit={limit}; stopping update.")
                            break
                        if (
                            max_pages is None
                            and not saw_new_on_page
                            and saw_prior_known_on_page
                        ):
                            reached_watermark = True

                        if reached_watermark:
                            self.reporter.info(
                                f"Reached prior-run watermark on page {page} — "
                                "stopping GOG catalog scan early."
                            )
                        if (
                            reached_watermark
                            or page >= total_pages
                            or (max_pages is not None and page >= max_pages)
                        ):
                            in_progress.catalog_done = True
                            games_since_save = self._maybe_checkpoint(
                                games_since_save, effective_checkpoint_every,
                                cache, unmatched, overrides, ref_now, summary, force=True,
                            )
                            break

                        in_progress.catalog_page = page + 1
                        games_since_save = self._maybe_checkpoint(
                            games_since_save, effective_checkpoint_every,
                            cache, unmatched, overrides, ref_now, summary, force=True,
                        )
                        page += 1
            else:
                self.reporter.info(
                    "Catalog scan already marked done for this run; "
                    "skipping to retries/backfill."
                )

            retry_ids = select_unmatched_retry_batch(
                unmatched,
                ref_now,
                batch_size=retry_batch_size,
                exclude_ids=processed_ids,
            )
            if retry_ids and not hit_limit:
                remaining_budget = (
                    max(0, limit - summary.processed) if limit is not None else len(retry_ids)
                )
                overdue_count = sum(
                    1
                    for gid in retry_ids
                    if parse_iso_utc(unmatched.entries[gid].next_check_at) <= ref_now
                )
                self.reporter.info(
                    f"Retrying {len(retry_ids)} unmatched GOG game(s) "
                    f"(batch_size={retry_batch_size}, overdue={overdue_count})..."
                )
                with self.reporter.phase(
                    "Retrying unmatched batch", total=min(len(retry_ids), remaining_budget)
                ) as retry_bar:
                    for gog_id in retry_ids:
                        if limit is not None and summary.processed >= limit:
                            hit_limit = True
                            break
                        entry = unmatched.entries[gog_id]
                        stub = GogCatalogItem(
                            gog_id=entry.gog_id, title=entry.title, url=entry.url
                        )
                        before_processed = summary.processed
                        processed_ids.add(gog_id)
                        retry_bar.set_status(self._status_line(summary, stub.title))
                        self._process_item(
                            stub, cache, unmatched, overrides, excluded_steam,
                            True, ref_now, summary, run_type="update",
                        )
                        if (
                            summary.processed > before_processed
                            and gog_id not in overrides.force_match
                            and gog_id not in overrides.force_exclude_gog
                        ):
                            summary.retried += 1
                        if summary.processed > before_processed:
                            retry_bar.advance(1, status=self._status_line(summary, stub.title))
                            games_since_save = self._maybe_checkpoint(
                                games_since_save + 1, effective_checkpoint_every,
                                cache, unmatched, overrides, ref_now, summary,
                            )

            if not hit_limit:
                games_since_save, backfill_hit_limit = self._run_decision_backfill(
                    cache,
                    unmatched,
                    overrides,
                    excluded_steam,
                    processed_ids,
                    use_live_search=True,
                    limit=limit,
                    ref_now=ref_now,
                    summary=summary,
                    checkpoint_every=effective_checkpoint_every,
                    games_since_save=games_since_save,
                    run_type="update",
                )
                hit_limit = hit_limit or backfill_hit_limit

            if not hit_limit:
                cache.sync_state.in_progress_run = None
                cache.sync_state.last_completed_update_at = utc_now_iso(ref_now)
                self.reporter.info("Weekly update finished cleanly; cleared in_progress_run.")
        except DecisionQuotaExhaustedError as exc:
            summary.quota_exhausted = True
            self.reporter.warning(str(exc))
        except KeyboardInterrupt:
            summary.interrupted = True
            self.reporter.warning("Update interrupted; flushing final checkpoint...")
            raise
        finally:
            self._save_outputs(cache, unmatched, overrides, ref_now, summary)
        return summary

    def verify_pending(
        self,
        limit: int | None = None,
        now: datetime | None = None,
        checkpoint_every: int | None = None,
    ) -> RunSummary:
        """Verify cached entries that were previously added without the decision model."""
        if self.decision_verifier is None:
            raise ValueError("verify_pending requires a configured decision_verifier")
        effective_checkpoint_every = self._resolve_checkpoint_every(checkpoint_every)
        ref_now = (now or datetime.now(UTC)).astimezone(UTC)
        cache, unmatched, overrides = self.store.load_all()
        excluded_steam = set(overrides.force_exclude_steam.keys())
        summary = RunSummary()
        self.reporter.info(f"Loaded {len(cache.games)} cached entries for pending verification")

        try:
            self._run_decision_backfill(
                cache,
                unmatched,
                overrides,
                excluded_steam,
                set(),
                use_live_search=(self.local_index is None),
                limit=limit,
                ref_now=ref_now,
                summary=summary,
                checkpoint_every=effective_checkpoint_every,
                run_type="verify-pending",
            )
        except DecisionQuotaExhaustedError as exc:
            summary.quota_exhausted = True
            self.reporter.warning(str(exc))
        except KeyboardInterrupt:
            summary.interrupted = True
            self.reporter.warning("Verification interrupted; flushing final checkpoint...")
            raise
        finally:
            self._save_outputs(cache, unmatched, overrides, ref_now, summary)
        return summary

    def recheck_matched(
        self,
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
        """Recheck a score-weighted random batch of already matched cached games."""
        return run_recheck_matched(
            self,
            RunSummary(),
            batch_size=batch_size,
            min_score=min_score,
            max_score=max_score,
            exclude_decision_models=exclude_decision_models,
            include_potential=include_potential,
            weight_power=weight_power,
            now=now,
            checkpoint_every=checkpoint_every,
            rng=rng,
        )

    def apply_overrides(self, now: datetime | None = None) -> SteamToGogData:
        """Apply manual_overrides.json deterministically over cached matches."""
        ref_now = (now or datetime.now(UTC)).astimezone(UTC)
        now_iso = utc_now_iso(ref_now)
        cache, unmatched, overrides = self.store.load_all()
        self.reporter.info(
            f"Applying manual overrides (force_match={len(overrides.force_match)}, "
            f"exclude_gog={len(overrides.force_exclude_gog)}, "
            f"exclude_steam={len(overrides.force_exclude_steam)})..."
        )
        for gog_id in overrides.force_exclude_gog:
            if gog_id in cache.games:
                cache.games[gog_id].status = "excluded"
                cache.games[gog_id].steam_appid = None
                cache.games[gog_id].match_score = None
                cache.games[gog_id].decision_verified = True
                cache.games[gog_id].decision_model = "manual_override"
                cache.games[gog_id].decision_verified_at = now_iso
            unmatched.entries.pop(gog_id, None)
        for gog_id, fm in overrides.force_match.items():
            if gog_id in overrides.force_exclude_gog:
                continue
            existing = cache.games.get(gog_id)
            if existing:
                existing.status = "matched"
                existing.steam_appid = fm.steam_appid
                existing.url = fm.gog_url
                existing.match_score = 1.0
                existing.decision_verified = True
                existing.decision_model = "manual_override"
                existing.decision_verified_at = now_iso
                existing.decision_confidence = 1.0
            unmatched.entries.pop(gog_id, None)

        primary, potential = self._save_outputs(cache, unmatched, overrides, ref_now)
        self.reporter.info(
            f"Saved {len(primary.matches)} primary and {len(potential.matches)} potential matches"
        )
        return primary

    def match_one(
        self, gog_id: str, dataset_path: Path | None = None
    ) -> tuple[GogFullDetails, MatchDecision]:
        """Run matching for a single GOG product ID without writing cache files."""
        t0 = time.monotonic()
        if dataset_path is not None:
            self.reporter.info(f"Loading local Steam dataset from {dataset_path}...")
            self.local_index = LocalSteamIndex.from_file(dataset_path)
            self.reporter.info(f"Indexed {len(self.local_index):,} Steam titles")
        self.reporter.info(f"Fetching GOG product details for {gog_id}...")
        details = self.gog.fetch_product_details(gog_id)
        decision, search_mode, scored, excluded_cands, missing_details = (
            self._match_details_with_trace(details, use_live_search=(self.local_index is None))
        )
        if self.match_log is not None:
            item = GogCatalogItem(gog_id=details.gog_id, title=details.title, url=details.url)
            self._log_outcome(
                "match-one", item, decision, t0, search_mode=search_mode,
                scored_candidates=scored, excluded_candidates=excluded_cands,
                missing_details=missing_details,
            )
        return details, decision

    def demo(
        self,
        limit: int = 3,
        output_dir: Path | None = None,
        offline: bool = False,
        now: datetime | None = None,
    ) -> RunSummary:
        """Run a small end-to-end matching demo writing outputs to `output_dir`."""
        target_store = DataStore(output_dir) if output_dir else self.store
        ref_now = (now or datetime.now(UTC)).astimezone(UTC)
        now_iso = utc_now_iso(ref_now)
        cache = GogCatalogCacheData(updated_at=now_iso)
        unmatched = UnmatchedGogData(updated_at=now_iso)
        overrides = ManualOverridesData()
        summary = RunSummary()

        demo_rows: list[tuple[GogFullDetails, list[SteamFullDetails], list[int]]] = []
        if offline:
            self.reporter.info(f"Running offline demo with up to {limit} fixture game(s)...")
            demo_rows = [(d, sl, []) for d, sl in offline_demo_samples()[:limit]]
        else:
            self.reporter.info(
                f"Running live demo (limit={limit}); fetching GOG catalog page 1..."
            )
            items, _ = self.gog.fetch_catalog_page(page=1, limit=max(limit, 3))
            for item in items[:limit]:
                self.reporter.detail(f"Fetching live details/candidates for {item.title}...")
                details = self.gog.fetch_product_details(item.gog_id, catalog_item=item)
                cands = self._find_candidates(details.title, use_live_search=True)
                steam_list: list[SteamFullDetails] = []
                missing_cands: list[int] = []
                for c in cands:
                    sd = self.steam.fetch_app_details(c.appid)
                    (missing_cands.append(c.appid) if sd is None else steam_list.append(sd))
                demo_rows.append((details, steam_list, missing_cands))

        try:
            with self.reporter.phase("Demo matching", total=len(demo_rows)) as bar:
                for gog_details, steam_list, missing_cands in demo_rows:
                    t_item = time.monotonic()
                    bar.set_status(self._status_line(summary, gog_details.title))
                    scored = [
                        ScoredCandidate(steam=sd, decision=self.scorer.score(gog_details, sd))
                        for sd in steam_list
                    ]
                    best = resolve_match_decision(
                        gog_details,
                        scored,
                        decision_verifier=self.decision_verifier,
                        include_images=self.include_decision_images,
                        verify_low_score=self.verify_low_score,
                    )
                    item = GogCatalogItem(
                        gog_id=gog_details.gog_id, title=gog_details.title, url=gog_details.url
                    )
                    record_match_decision(item, best, cache, unmatched, ref_now, rng=self.rng)
                    summary.processed += 1
                    if best.match_tier == "primary" or best.matched:
                        summary.matched += 1
                    elif best.match_tier == "potential":
                        summary.potential_matched += 1
                    else:
                        summary.unmatched += 1
                    unmatched_entry = unmatched.entries.get(item.gog_id)
                    next_check_at = unmatched_entry.next_check_at if unmatched_entry else None
                    self.reporter.log_decision(item, best, next_check_at=next_check_at)
                    self._log_outcome(
                        "demo", item, best, t_item,
                        search_mode="offline fixtures" if offline else "Steam storesearch",
                        scored_candidates=scored, missing_details=missing_cands,
                        next_check_at=next_check_at,
                    )
                    bar.advance(1, status=self._status_line(summary, gog_details.title))
        except DecisionQuotaExhaustedError as exc:
            summary.quota_exhausted = True
            self.reporter.warning(str(exc))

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
        self.reporter.info(f"Demo outputs written to {target_store.data_dir}")
        return summary
