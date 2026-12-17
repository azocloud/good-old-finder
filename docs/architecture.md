# Architecture Overview

**Good Old Finder** connects Steam store pages to DRM-free GOG releases through a two-part architecture: an offline/weekly **GOG-to-Steam matching pipeline** and a lightweight **Manifest V3 browser extension**.

---

## System Diagram

```
+-------------------------------------------------------------------------+
|                        Offline / Weekly Pipeline                         |
|                                                                         |
|  Local Steam Index (seed)      Official Public APIs (transient RAM)     |
|  kolioaris/steam-games         - GOG Catalog & Product API              |
|  (appid + name ONLY)           - Steam Storesearch & Appdetails API     |
|             \                             /                             |
|              v                           v                              |
|         Candidate Retrieval  --->  10-Verifier Weighted Matcher         |
|         (Top-K = 5)                (+ Sequel/DLC/Edition Hard Guard)      |
|                                          |                              |
|                                          v                              |
|                       Optional Decision Model Verifier                    |
|                       (hf/d3-mini local CPU/GPU | gemini/... REST API)  |
|                       (>0.95 auto | 0.20-0.95 DM | <0.20 potential)     |
|                                          |                              |
|                                          v                              |
|                     Deterministic Override & Storage Layer              |
|                     (Runtime forbidden-key guard + atomic write)        |
+-------------------------------------------------------------------------+
                                           |
          commits minimal JSON             v
      +-------------------------------------------------------------------+
      |  data/                                                            |
      |  - steam_to_gog.json           (Primary lookup: appid -> url)     |
      |  - steam_to_gog_potential.json (Opt-in AI-rescued low-score map)  |
      |  - gog_catalog_cache.json      (Processed GOG IDs & verified flag)|
      |  - unmatched_gog.json          (Probabilistic retry queue: 1-50w) |
      |  - manual_overrides.json       (Human force_match / force_exclude)|
      +-------------------------------------------------------------------+
                                           |
         bundled at build + optional 24h   v
         jsDelivr CDN refresh
      +-------------------------------------------------------------------+
      |                    Browser Extension (Chrome & Firefox MV3)       |
      |                                                                   |
      |  Background Service Worker / Script                               |
      |   - Stores game index in IndexedDB (full replace on update)       |
      |   - Optional opt-in refresh from cdn.jsdelivr.net (@main)         |
      |                                                                   |
      |  Content Script (store.steampowered.com/app/*)                    |
      |   - Extracts Steam App ID                                         |
      |   - Queries background via LOOKUP_APP                             |
      |   - Idempotently injects .gof-gog-action-bg (32px / 36px outer)   |
      |     before .game_purchase_action_bg (preserves OS platform icons) |
      |                                                                   |
      |  Popup UI                                                         |
      |   - Displays indexed count, sync timestamp, source, Refresh btn   |
      +-------------------------------------------------------------------+
```

---

## Core Design Principles

1. **Static Lookup at Runtime (Zero Store Scraping in Browser)**
   - The browser extension never calls Steam or GOG APIs and never sends user browsing activity to any server.
   - All matching happens ahead of time in the Python pipeline; the extension performs instant O(1) dictionary lookups against `data/steam_to_gog.json` (and optionally `data/steam_to_gog_potential.json` if enabled by the user).

2. **Minimal-Cache / No-Redistribution Invariant**
   - Full third-party game details (descriptions, screenshots, pricing, reviews, tags, developers, platforms, features, supported languages) are fetched transiently in memory for verification and immediately discarded.
   - Committed JSON files under `data/` contain only IDs, titles/URLs where specified by contract, timestamps, match status/scores, and retry schedules. See [data-contracts.md](./data-contracts.md) and [licenses-and-data.md](./licenses-and-data.md).

3. **Weekly Incremental Updates, Probabilistic Retry Queue & Matched Rechecking**
   - Rather than re-crawling all Steam/GOG titles every week, `gog_catalog_cache.json` tracks already-processed GOG IDs and `unmatched_gog.json` schedules dynamic retries (`min(50, 1 + Exp(mean = 2^(c-1)))` weeks) drained by a weekly priority queue that tops up each `update` run to an exact total `--batch-size` (default `100`: new GOG games first, then soonest unmatched entries by `next_check_at ASC`).
   - Existing matched entries can also be periodically re-verified in bounded batches via `recheck-matched` using position-independent, inverse-score weighted random sampling (`(1 - score + 0.01)^p`) with configurable score bounds and decision-model exclusions.

4. **Human-in-the-Loop Determinism**
   - Edge cases (editions, bundles, false positives, regional variants) are resolved deterministically via `data/manual_overrides.json` without modifying matcher heuristics or re-running API scrapes.

---

## Related Documentation

- [Data Contracts & Minimal-Cache Invariants](./data-contracts.md)
- [Data Pipeline](./data-pipeline.md)
- [Operations Guide (Seed, Weekly Updates & Recovery)](./operations-guide.md)
- [Browser Extension](./extension.md)
- [Licenses, Data Sources, and Redistribution Policy](./licenses-and-data.md)
