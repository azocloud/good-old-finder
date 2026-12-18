# Licenses, Data Sources, and Redistribution Policy

This document describes the licensing of **Good Old Finder**, its third-party data sources and models, its automated extension license bundle, and the strict technical controls that prevent unauthorized redistribution of third-party store metadata.

---

## 1. Project & Dependency Licensing

- **Project Source Code (`LICENSE`):** Good Old Finder's software and source code are licensed under the **MIT License** (`Copyright (c) 2026 azocloud`; see [../LICENSE](../LICENSE)).
- **Custom Data (`data/*.json` — `CC-BY-4.0`):** All custom JSON data files in the `data/` directory (`steam_to_gog.json`, `steam_to_gog_potential.json`, `gog_catalog_cache.json`, `unmatched_gog.json`, and `manual_overrides.json`) are licensed under **Creative Commons Attribution 4.0 International (CC BY 4.0)** (`Copyright (c) 2026 azocloud`; verbatim legalcode at [../licenses/CC-BY-4.0.txt](../licenses/CC-BY-4.0.txt)).
- **Third-Party Notices & Trademark Disclaimer (`NOTICE`):** [../NOTICE](../NOTICE) states the MIT/CC BY 4.0 software-vs-data split, summarizes third-party attributions (`kolioaris/steam-games` and `vllm-sr/d3-mini`), and states that Good Old Finder is an independent, unofficial open-source project not affiliated with, endorsed by, or sponsored by Valve Corporation (Steam) or GOG sp. z o.o. (GOG.com).
- **Verbatim Official License Texts (`licenses/`):** Committed offline so builds require zero network requests:
  - [../licenses/CC-BY-4.0.txt](../licenses/CC-BY-4.0.txt) — Verbatim Creative Commons Attribution 4.0 International legalcode governing all custom `data/*.json` files in this repository.
  - [../licenses/CC-BY-NC-4.0.txt](../licenses/CC-BY-NC-4.0.txt) — Verbatim Creative Commons Attribution-NonCommercial 4.0 International legalcode for `kolioaris/steam-games` non-commercial seed attribution.
  - [../licenses/APACHE-2.0.txt](../licenses/APACHE-2.0.txt) — Verbatim Apache License, Version 2.0 text for the optional `vllm-sr/d3-mini` (Decision 3.0) model.
- **Automated Build-Time License Bundle (`dist/<target>/data/licenses.json`):** During `npm run build` / `make build-extension` (and standalone via `npm run generate:licenses`), `extension/scripts/generate-licenses.mjs` reads only local files (`LICENSE`, `NOTICE`, `licenses/*.txt`, `extension/package.json` + `node_modules/`, and `pipeline/pyproject.toml` + `.venv/*.dist-info` with `pipeline/uv.lock` fallback) to emit `dist/chrome/data/licenses.json` and `dist/firefox/data/licenses.json` offline.
- **In-Extension Legal & Licenses Tab:** The browser extension popup provides three accessible WAI-ARIA tabs (**Status** | **Settings** | **Legal & Licenses**). Opening **Legal & Licenses** lazily loads the bundled `data/licenses.json` locally and displays disclaimers, third-party services, data-source attributions, the MIT project license, the CC BY 4.0 custom data license (`data/*.json`), and expandable verbatim licenses for all extension and pipeline dependencies.

---

## 2. Software vs. Data Separation

Good Old Finder separates:
1. **Source code & license assets (MIT)** (`pipeline/`, `extension/`, `Makefile`, `LICENSE`, `NOTICE`, `licenses/`, documentation)
2. **Minimal committed lookup & cache artifacts (CC BY 4.0)** (`data/*.json` — see [../licenses/CC-BY-4.0.txt](../licenses/CC-BY-4.0.txt))
3. **Local-only third-party datasets (CC-BY-NC-4.0)** (`datasets/`, `*.parquet`, `*.csv` — gitignored, never committed)

---

## 3. Third-Party Dataset: `kolioaris/steam-games` (CC-BY-NC-4.0)

During initial bulk catalog seeding (`seed`), the pipeline uses a local copy of the **`kolioaris/steam-games`** dataset (`all.parquet` or `all_appid_name.csv`) solely as a fast offline candidate search index (mapping Steam App IDs to game titles).

- **License:** Creative Commons Attribution-NonCommercial 4.0 International (**CC-BY-NC-4.0** — verbatim legalcode at [../licenses/CC-BY-NC-4.0.txt](../licenses/CC-BY-NC-4.0.txt)).
- **Attribution:** `kolioaris/steam-games` dataset (`https://huggingface.co/datasets/kolioaris/steam-games`).
- **Non-Commercial & Local-Only Policy:**
  - The raw dataset is **strictly local-only** and MUST NEVER be committed to git, pushed to GitHub, or bundled in releases or the browser extension.
  - `.gitignore` explicitly blocks `datasets/`, `.data-local/`, `*.parquet`, `*.csv`, `*.jsonl`, `*.db`, `*.sqlite`, `*.sqlite3`, and `all_appid_name.csv`.
  - Even locally, the pipeline's `local_index` module reads **only `appid` and `name`** from the dataset for candidate lookup. All dataset descriptions, prices, tags, reviews, and media columns are ignored and never used for verification or stored.
  - Because `kolioaris/steam-games` is CC-BY-NC-4.0, using the dataset is restricted to non-commercial workflows and local candidate indexing.

---

## 4. Official Public Store APIs (GOG & Steam)

All verification metadata (descriptions, release dates, developer/publisher names, genres/tags, and cover/screenshot images for perceptual hashing) is fetched **transiently in memory** from official public endpoints:

- **GOG Public APIs:**
  - Catalog endpoint: `https://catalog.gog.com/v1/catalog`
  - Product details endpoint: `https://api.gog.com/products/{gog_id}?expand=description,screenshots`
- **Steam Public Store APIs:**
  - Store search endpoint (used in weekly incremental `update` mode): `https://store.steampowered.com/api/storesearch/`
  - App details endpoint: `https://store.steampowered.com/api/appdetails`

Requests are politely rate-limited per host with backoff on HTTP `429` and `5xx` responses.

---

## 5. Why Committed Caches Store Minimal Information Only

All committed JSON files under `data/` (`steam_to_gog.json`, `gog_catalog_cache.json`, `unmatched_gog.json`, `manual_overrides.json`) are governed by the **Strict No-Redistribution / Minimal-Cache Invariant** defined in [data-contracts.md](./data-contracts.md):

1. **No Third-Party Content Redistribution:** Store descriptions, promotional copy, screenshots, cover artwork, pricing, user reviews, Metacritic scores, owner estimates, developer/publisher lists, tags, genres, and categories remain the intellectual property of their respective publishers and storefronts (Valve/Steam and GOG). Persisting and redistributing those fields in a public Git repository or browser extension bundle would constitute bulk metadata redistribution.
2. **Minimal Footprint for Extension & Incremental Updates:**
   - The browser extension only needs a Steam App ID -> GOG product ID + verified HTTPS GOG store URL mapping (`data/steam_to_gog.json`). Keeping this file minimal keeps the bundled extension small and fast.
   - The weekly pipeline only needs minimal tracking identifiers, timestamps, match status/score, and retry backoff schedules (`data/gog_catalog_cache.json`, `data/unmatched_gog.json`) so it knows which GOG IDs have already been processed or when an unmatched game is due for re-checking.
3. **Automated Runtime Enforcement:** The pipeline's storage layer enforces a runtime guard before writing any `data/*.json` file, rejecting serialization if any forbidden full-metadata field (`description`, `short_description`, `detailed_description`, `about_the_game`, `price`, `price_overview`, `screenshots`, `header_image`, `reviews`, `developers`, `publishers`, `tags`, `genres`, `categories`, etc.) is present.

---

## 6. Browser Extension Privacy & Data Origin

The browser extension:
- Ships with a static snapshot of `data/steam_to_gog.json` (and optional `data/steam_to_gog_potential.json`) plus the build-time `data/licenses.json` bundle inside the extension package.
- Optionally refreshes the Steam-to-GOG mapping JSON from `https://cdn.jsdelivr.net/gh/azocloud/good-old-finder@main/data/steam_to_gog.json` and caches it locally in `storage.local`.
- Performs all Steam App ID lookups and **Legal & Licenses** rendering locally inside the browser and never sends visited Steam URLs, user browsing history, or personal data to any external server.
