"""Pipeline orchestrator for seed, weekly incremental update, overrides, and demo."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from good_old_finder.clients.gog import GogClient
from good_old_finder.clients.steam import SteamClient
from good_old_finder.demo_fixtures import offline_demo_samples
from good_old_finder.matchers.scorer import MatchScorer
from good_old_finder.matchers.title import normalize_title
from good_old_finder.models import (
    GogCatalogCacheData,
    GogCatalogItem,
    GogFullDetails,
    ManualOverridesData,
    MatchDecision,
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
    apply_overrides_and_build_output,
    parse_iso_utc,
)


@dataclass
class RunSummary:
    """Summary counters returned by pipeline runs."""

    processed: int = 0
    matched: int = 0
    unmatched: int = 0
    excluded: int = 0
    retried: int = 0
    output_matches: int = 0


class PipelineOrchestrator:
    """Coordinates GOG/Steam fetching, candidate generation, verification, and caching."""

    def __init__(
        self,
        data_dir: Path,
        gog_client: GogClient,
        steam_client: SteamClient,
        scorer: MatchScorer,
        local_index: LocalSteamIndex | None = None,
    ) -> None:
        self.store = DataStore(data_dir)
        self.gog = gog_client
        self.steam = steam_client
        self.scorer = scorer
        self.local_index = local_index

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
        """Find candidates and return the highest-scoring MatchDecision for a GOG game."""
        candidates = self._find_candidates(
            gog_details.title, use_live_search=use_live_search, top_k=top_k
        )
        excluded = excluded_steam or set()
        best_decision: MatchDecision | None = None

        for candidate in candidates:
            if str(candidate.appid) in excluded:
                continue
            steam_details = self.steam.fetch_app_details(candidate.appid)
            if steam_details is None:
                continue
            decision = self.scorer.score(gog_details, steam_details)
            if best_decision is None or (decision.matched, decision.combined_score) > (
                best_decision.matched,
                best_decision.combined_score,
            ):
                best_decision = decision

        if best_decision is not None:
            return best_decision
        return MatchDecision(
            gog_id=gog_details.gog_id,
            steam_appid=None,
            matched=False,
            combined_score=0.0,
            verifier_scores={},
            reason="no Steam candidates found",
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
        if decision.matched:
            summary.matched += 1
        else:
            summary.unmatched += 1

    def seed(
        self,
        dataset_path: Path,
        max_pages: int | None = None,
        limit: int | None = None,
        now: datetime | None = None,
    ) -> RunSummary:
        """Initial bulk seed matching GOG catalog against local Steam title index."""
        self.local_index = LocalSteamIndex.from_file(dataset_path)
        ref_now = (now or datetime.now(UTC)).astimezone(UTC)
        now_iso = utc_now_iso(ref_now)
        cache, unmatched, overrides = self.store.load_all()
        excluded_steam = set(overrides.force_exclude_steam.keys())
        summary = RunSummary()

        for item in self.gog.iter_catalog(max_pages=max_pages):
            if limit is not None and summary.processed >= limit:
                break
            if item.gog_id in cache.games:
                cache.games[item.gog_id].last_seen_at = now_iso
                continue
            self._process_item(
                item, cache, unmatched, overrides, excluded_steam, False, ref_now, summary
            )

        cache.updated_at = now_iso
        unmatched.updated_at = now_iso
        steam_to_gog = apply_overrides_and_build_output(cache, overrides, now=ref_now)
        self.store.save_all(cache, unmatched, steam_to_gog)
        summary.output_matches = len(steam_to_gog.matches)
        return summary

    def update(
        self,
        max_pages: int | None = None,
        limit: int | None = None,
        now: datetime | None = None,
    ) -> RunSummary:
        """Weekly incremental update for new GOG IDs and due unmatched retries via live APIs."""
        ref_now = (now or datetime.now(UTC)).astimezone(UTC)
        now_iso = utc_now_iso(ref_now)
        cache, unmatched, overrides = self.store.load_all()
        excluded_steam = set(overrides.force_exclude_steam.keys())
        summary = RunSummary()

        page = 1
        while True:
            items, total_pages = self.gog.fetch_catalog_page(page=page)
            saw_new = False
            for item in items:
                if limit is not None and summary.processed >= limit:
                    break
                if item.gog_id in cache.games:
                    cache.games[item.gog_id].last_seen_at = now_iso
                    continue
                saw_new = True
                self._process_item(
                    item, cache, unmatched, overrides, excluded_steam, True, ref_now, summary
                )

            if (limit is not None and summary.processed >= limit) or page >= total_pages:
                break
            if max_pages is not None and page >= max_pages:
                break
            if max_pages is None and not saw_new:
                break
            page += 1

        due_ids = [
            gid
            for gid, entry in unmatched.entries.items()
            if parse_iso_utc(entry.next_check_at) <= ref_now
        ]
        for gog_id in due_ids:
            if limit is not None and summary.processed >= limit:
                break
            entry = unmatched.entries[gog_id]
            stub = GogCatalogItem(gog_id=entry.gog_id, title=entry.title, url=entry.url)
            before_processed = summary.processed
            self._process_item(
                stub, cache, unmatched, overrides, excluded_steam, True, ref_now, summary
            )
            if (
                summary.processed > before_processed
                and gog_id not in overrides.force_match
                and gog_id not in overrides.force_exclude_gog
            ):
                summary.retried += 1

        cache.updated_at = now_iso
        unmatched.updated_at = now_iso
        steam_to_gog = apply_overrides_and_build_output(cache, overrides, now=ref_now)
        self.store.save_all(cache, unmatched, steam_to_gog)
        summary.output_matches = len(steam_to_gog.matches)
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
            unmatched.entries.pop(gog_id, None)

        cache.updated_at = now_iso
        unmatched.updated_at = now_iso
        steam_to_gog = apply_overrides_and_build_output(cache, overrides, now=ref_now)
        self.store.save_all(cache, unmatched, steam_to_gog)
        return steam_to_gog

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
            best = max(
                (self.scorer.score(gog_details, sd) for sd in steam_list),
                key=lambda d: (d.matched, d.combined_score),
                default=MatchDecision(
                    gog_id=gog_details.gog_id,
                    matched=False,
                    combined_score=0.0,
                    reason="no Steam candidates found",
                ),
            )
            item = GogCatalogItem(
                gog_id=gog_details.gog_id, title=gog_details.title, url=gog_details.url
            )
            record_match_decision(item, best, cache, unmatched, ref_now)
            summary.processed += 1
            summary.matched += int(best.matched)
            summary.unmatched += int(not best.matched)

        steam_to_gog = apply_overrides_and_build_output(cache, overrides, now=ref_now)
        target_store.save_all(cache, unmatched, steam_to_gog, overrides=overrides)
        summary.output_matches = len(steam_to_gog.matches)
        return summary
