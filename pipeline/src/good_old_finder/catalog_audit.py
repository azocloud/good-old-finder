"""Full GOG catalog audit to queue missing entries into unmatched_gog.json."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from good_old_finder.clients.gog import GogClient
from good_old_finder.models import UnmatchedGogEntry, utc_now_iso
from good_old_finder.progress import NullProgressReporter, ProgressReporter
from good_old_finder.storage.store import DataStore, save_json_atomic


@dataclass
class CatalogAuditSummary:
    """Summary counters returned by `sync_missing_catalog_games`."""

    pages_fetched: int = 0
    catalog_items_seen: int = 0
    already_present: int = 0
    added_to_unmatched: int = 0
    total_unmatched: int = 0
    interrupted: bool = False


def sync_missing_catalog_games(
    data_dir: Path,
    gog_client: GogClient,
    *,
    max_pages: int | None = None,
    now: datetime | None = None,
    reporter: ProgressReporter | None = None,
) -> CatalogAuditSummary:
    """Scan GOG catalog pages and queue any uncached IDs into `unmatched_gog.json`.

    Never modifies `cache.games`, `cache.sync_state.in_progress_run`, or rewrites
    `gog_catalog_cache.json` / `steam_to_gog*.json` so interrupted seed/update
    cursors remain intact.
    """
    active_reporter: ProgressReporter = reporter or NullProgressReporter()
    ref_now = (now or datetime.now(UTC)).astimezone(UTC)
    now_iso = utc_now_iso(ref_now)

    store = DataStore(data_dir)
    cache, unmatched, overrides = store.load_all()
    summary = CatalogAuditSummary()

    if max_pages is not None and max_pages <= 0:
        summary.total_unmatched = len(unmatched.entries)
        return summary

    active_reporter.info(
        f"Auditing GOG catalog ({len(cache.games)} cached, "
        f"{len(unmatched.entries)} unmatched tracked)"
    )

    unsaved_changes = False
    page = 1
    try:
        with active_reporter.phase("Auditing GOG catalog", total=max_pages) as bar:
            while True:
                active_reporter.info(f"Fetching GOG catalog page {page}...")
                items, total_pages = gog_client.fetch_catalog_page(page=page)
                summary.pages_fetched += 1

                target_pages = (
                    min(total_pages, max_pages) if max_pages is not None else total_pages
                )
                if target_pages >= 1:
                    bar.set_total(target_pages)

                added_before_page = summary.added_to_unmatched
                for item in items:
                    summary.catalog_items_seen += 1
                    if (
                        item.gog_id in cache.games
                        or item.gog_id in unmatched.entries
                        or item.gog_id in overrides.force_exclude_gog
                        or item.gog_id in overrides.force_match
                    ):
                        summary.already_present += 1
                        continue

                    unmatched.entries[item.gog_id] = UnmatchedGogEntry(
                        gog_id=item.gog_id,
                        title=item.title,
                        url=item.url,
                        first_checked_at=now_iso,
                        last_checked_at=now_iso,
                        check_count=1,
                        next_check_at=now_iso,
                        last_best_score=0.0,
                    )
                    summary.added_to_unmatched += 1
                    unsaved_changes = True
                    active_reporter.detail(
                        f"Queued missing GOG {item.gog_id} ({item.title}) for unmatched retry"
                    )

                if summary.added_to_unmatched > added_before_page:
                    unmatched.updated_at = now_iso
                    save_json_atomic(store.unmatched_path, unmatched)
                    unsaved_changes = False
                    added_on_page = summary.added_to_unmatched - added_before_page
                    active_reporter.detail(
                        f"Page {page}/{target_pages}: saved {added_on_page} "
                        f"missing entry(ies) ({len(unmatched.entries)} total unmatched)"
                    )

                bar.advance(
                    1,
                    status=f"page {page}/{target_pages} | added={summary.added_to_unmatched}",
                )

                if page >= total_pages or (max_pages is not None and page >= max_pages):
                    break
                page += 1
    except KeyboardInterrupt:
        summary.interrupted = True
        active_reporter.warning("Catalog audit interrupted; flushing queued entries...")
        raise
    finally:
        if unsaved_changes:
            unmatched.updated_at = now_iso
            save_json_atomic(store.unmatched_path, unmatched)
        summary.total_unmatched = len(unmatched.entries)

    return summary
