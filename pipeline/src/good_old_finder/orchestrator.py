"""Pipeline orchestrator for seed, weekly incremental update, overrides, and demo."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from good_old_finder.clients.gog import GogClient
from good_old_finder.clients.steam import SteamClient
from good_old_finder.demo_fixtures import offline_demo_samples
from good_old_finder.matchers.decision_model import DecisionVerifier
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
    SteamToGogData,
    UnmatchedGogData,
    utc_now_iso,
)
from good_old_finder.search.local_index import LocalSteamIndex
from good_old_finder.storage.cache_ops import (
    apply_manual_override_status,
    record_match_decision,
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
    output_matches: int = 0
    potential_output_matches: int = 0
    resumed: bool = False
    interrupted: bool = False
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

    def match_details(
        self,
        gog_details: GogFullDetails,
        excluded_steam: set[str] | None = None,
        use_live_search: bool = True,
        top_k: int = 5,
    ) -> MatchDecision:
        """Find candidates and resolve a single final MatchDecision for a GOG game."""
        candidates = self._find_candidates(
            gog_details.title, use_live_search=use_live_search, top_k=top_k
        )
        excluded = excluded_steam or set()
        scored_candidates: list[ScoredCandidate] = []

        for candidate in candidates:
            if str(candidate.appid) in excluded:
                continue
            steam_details = self.steam.fetch_app_details(candidate.appid)
            if steam_details is None:
                continue
            decision = self.scorer.score(gog_details, steam_details)
            scored_candidates.append(ScoredCandidate(steam=steam_details, decision=decision))

        return resolve_match_decision(
            gog_details,
            scored_candidates,
            decision_verifier=self.decision_verifier,
            include_images=self.include_decision_images,
            verify_low_score=self.verify_low_score,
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
    ) -> None:
        now_iso = utc_now_iso(ref_now)
        manual_status = apply_manual_override_status(
            item, cache, unmatched, overrides, now_iso
        )
        if manual_status == "excluded":
            summary.excluded += 1
            summary.processed += 1
            return
        if manual_status == "matched":
            summary.matched += 1
            summary.processed += 1
            return

        details = self.gog.fetch_product_details(item.gog_id, catalog_item=item)
        decision = self.match_details(
            details, excluded_steam=excluded_steam, use_live_search=use_live_search
        )
        record_match_decision(item, decision, cache, unmatched, ref_now)
        summary.processed += 1
        if decision.match_tier == "primary" or decision.matched:
            summary.matched += 1
        elif decision.match_tier == "potential":
            summary.potential_matched += 1
        else:
            summary.unmatched += 1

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
        self.local_index = LocalSteamIndex.from_file(dataset_path)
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
        else:
            in_progress = InProgressRunState(
                run_type="seed",
                started_at=now_iso,
                catalog_page=1,
                catalog_done=False,
            )
            cache.sync_state.in_progress_run = in_progress
            start_page = 1

        games_since_save = 0
        hit_limit = False
        truncated_by_max_pages = False
        page = start_page

        try:
            while True:
                if limit is not None and summary.processed >= limit:
                    hit_limit = True
                    break
                items, total_pages = self.gog.fetch_catalog_page(page=page)
                summary.catalog_pages_fetched += 1
                for item in items:
                    if limit is not None and summary.processed >= limit:
                        hit_limit = True
                        break
                    if item.gog_id in cache.games:
                        cache.games[item.gog_id].last_seen_at = now_iso
                        continue
                    self._process_item(
                        item, cache, unmatched, overrides, excluded_steam, False, ref_now, summary
                    )
                    games_since_save += 1
                    games_since_save = self._maybe_checkpoint(
                        games_since_save,
                        effective_checkpoint_every,
                        cache,
                        unmatched,
                        overrides,
                        ref_now,
                        summary,
                    )

                if hit_limit:
                    break
                if page >= total_pages:
                    in_progress.catalog_done = True
                    break
                if max_pages is not None and page >= max_pages:
                    in_progress.catalog_page = page + 1
                    truncated_by_max_pages = True
                    games_since_save = self._maybe_checkpoint(
                        games_since_save,
                        effective_checkpoint_every,
                        cache,
                        unmatched,
                        overrides,
                        ref_now,
                        summary,
                        force=True,
                    )
                    break

                in_progress.catalog_page = page + 1
                games_since_save = self._maybe_checkpoint(
                    games_since_save,
                    effective_checkpoint_every,
                    cache,
                    unmatched,
                    overrides,
                    ref_now,
                    summary,
                    force=True,
                )
                page += 1

            if not hit_limit and not truncated_by_max_pages:
                cache.sync_state.in_progress_run = None
                cache.sync_state.last_completed_seed_at = utc_now_iso(ref_now)
        except KeyboardInterrupt:
            summary.interrupted = True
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
        hit_limit = False
        for gog_id in pending_ids:
            if limit is not None and summary.processed >= limit:
                hit_limit = True
                break
            entry = cache.games[gog_id]
            stub = GogCatalogItem(gog_id=entry.gog_id, title=entry.title, url=entry.url)
            before = summary.processed
            self._process_item(
                stub, cache, unmatched, overrides, excluded_steam, use_live_search, ref_now, summary
            )
            if (
                summary.processed > before
                and gog_id not in overrides.force_match
                and gog_id not in overrides.force_exclude_gog
            ):
                summary.decision_backfilled += 1
            if summary.processed > before:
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
    ) -> RunSummary:
        """Weekly incremental update for new GOG IDs, due retries, and unverified entries."""
        effective_checkpoint_every = self._resolve_checkpoint_every(checkpoint_every)
        if known_streak_stop < 1:
            raise ValueError("known_streak_stop must be >= 1")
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
        else:
            run_started_at = ref_now
            in_progress = InProgressRunState(
                run_type="update",
                started_at=now_iso,
                catalog_page=1,
                catalog_done=False,
            )
            cache.sync_state.in_progress_run = in_progress

        games_since_save = 0
        hit_limit = False

        try:
            if not in_progress.catalog_done:
                page = in_progress.catalog_page
                consecutive_prior_known = 0
                while True:
                    if limit is not None and summary.processed >= limit:
                        hit_limit = True
                        break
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
                        self._process_item(
                            item,
                            cache,
                            unmatched,
                            overrides,
                            excluded_steam,
                            True,
                            ref_now,
                            summary,
                        )
                        games_since_save += 1
                        games_since_save = self._maybe_checkpoint(
                            games_since_save,
                            effective_checkpoint_every,
                            cache,
                            unmatched,
                            overrides,
                            ref_now,
                            summary,
                        )

                    if hit_limit:
                        break
                    if (
                        max_pages is None
                        and not saw_new_on_page
                        and saw_prior_known_on_page
                    ):
                        reached_watermark = True

                    if (
                        reached_watermark
                        or page >= total_pages
                        or (max_pages is not None and page >= max_pages)
                    ):
                        in_progress.catalog_done = True
                        games_since_save = self._maybe_checkpoint(
                            games_since_save,
                            effective_checkpoint_every,
                            cache,
                            unmatched,
                            overrides,
                            ref_now,
                            summary,
                            force=True,
                        )
                        break

                    in_progress.catalog_page = page + 1
                    games_since_save = self._maybe_checkpoint(
                        games_since_save,
                        effective_checkpoint_every,
                        cache,
                        unmatched,
                        overrides,
                        ref_now,
                        summary,
                        force=True,
                    )
                    page += 1

            due_ids = [
                gid
                for gid, entry in unmatched.entries.items()
                if gid not in processed_ids and parse_iso_utc(entry.next_check_at) <= ref_now
            ]
            for gog_id in due_ids:
                if limit is not None and summary.processed >= limit:
                    hit_limit = True
                    break
                entry = unmatched.entries[gog_id]
                stub = GogCatalogItem(gog_id=entry.gog_id, title=entry.title, url=entry.url)
                before_processed = summary.processed
                processed_ids.add(gog_id)
                self._process_item(
                    stub, cache, unmatched, overrides, excluded_steam, True, ref_now, summary
                )
                if (
                    summary.processed > before_processed
                    and gog_id not in overrides.force_match
                    and gog_id not in overrides.force_exclude_gog
                ):
                    summary.retried += 1
                if summary.processed > before_processed:
                    games_since_save += 1
                    games_since_save = self._maybe_checkpoint(
                        games_since_save,
                        effective_checkpoint_every,
                        cache,
                        unmatched,
                        overrides,
                        ref_now,
                        summary,
                    )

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
            )
            hit_limit = hit_limit or backfill_hit_limit

            if not hit_limit:
                cache.sync_state.in_progress_run = None
                cache.sync_state.last_completed_update_at = utc_now_iso(ref_now)
        except KeyboardInterrupt:
            summary.interrupted = True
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
            )
        except KeyboardInterrupt:
            summary.interrupted = True
            raise
        finally:
            self._save_outputs(cache, unmatched, overrides, ref_now, summary)
        return summary

    def apply_overrides(self, now: datetime | None = None) -> SteamToGogData:
        """Apply manual_overrides.json deterministically over cached matches."""
        ref_now = (now or datetime.now(UTC)).astimezone(UTC)
        now_iso = utc_now_iso(ref_now)
        cache, unmatched, overrides = self.store.load_all()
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

        primary, _ = self._save_outputs(cache, unmatched, overrides, ref_now)
        return primary

    def match_one(
        self, gog_id: str, dataset_path: Path | None = None
    ) -> tuple[GogFullDetails, MatchDecision]:
        """Run matching for a single GOG product ID without writing cache files."""
        if dataset_path is not None:
            self.local_index = LocalSteamIndex.from_file(dataset_path)
        details = self.gog.fetch_product_details(gog_id)
        decision = self.match_details(details, use_live_search=(self.local_index is None))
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

        if offline:
            pairs = offline_demo_samples()[:limit]
        else:
            items, _ = self.gog.fetch_catalog_page(page=1, limit=max(limit, 3))
            pairs = []
            for item in items[:limit]:
                details = self.gog.fetch_product_details(item.gog_id, catalog_item=item)
                cands = self._find_candidates(details.title, use_live_search=True)
                steam_list = [
                    sd
                    for c in cands
                    if (sd := self.steam.fetch_app_details(c.appid)) is not None
                ]
                pairs.append((details, steam_list))

        for gog_details, steam_list in pairs:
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
            record_match_decision(item, best, cache, unmatched, ref_now)
            summary.processed += 1
            if best.match_tier == "primary" or best.matched:
                summary.matched += 1
            elif best.match_tier == "potential":
                summary.potential_matched += 1
            else:
                summary.unmatched += 1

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
        return summary
