# AGENTS.md — AI Agent Guide for Good Old Finder

This repository contains **Good Old Finder**: an offline/weekly Python data pipeline that matches GOG games to Steam App IDs, and a TypeScript Manifest V3 browser extension (Chrome & Firefox) that adds an **"Available on GOG"** button on matching Steam store pages.

---

## 1. Repository Architecture

- `pipeline/` — Python `>=3.12` (`uv`) GOG-to-Steam matching pipeline (`gof-pipeline` CLI).
- `extension/` — TypeScript MV3 cross-browser extension (`npm`, `esbuild`, `vitest`).
- `data/` — Minimal committed JSON artifacts (`steam_to_gog.json`, `steam_to_gog_potential.json`, `gog_catalog_cache.json`, `unmatched_gog.json`, `manual_overrides.json`).
- `docs/` — Architecture, pipeline, extension, data contracts, and licensing documentation.
- `Makefile` — Unified entrypoints for setup, testing, linting, building, and checks.

---

## 2. Hard Rules & Invariants

1. **Strict Minimal-Cache / No-Redistribution Rule**
   - Read [docs/data-contracts.md](docs/data-contracts.md) before touching `data/` or storage logic.
   - Committed `data/*.json` files MUST NEVER store third-party metadata fields: `description`, `short_description`, `detailed_description`, `about_the_game`, `lead`, `full`, `whats_cool_about_it`, `price`, `price_overview`, `screenshots`, `header_image`, `capsule_image`, `coverHorizontal`, `coverVertical`, `logo`, `galaxyBackgroundImage`, `images`, `reviews`, `reviewsRating`, `reviewsCount`, `metacritic_score`, `estimated_owners`, `developers`, `publishers`, `tags`, `genres`, `categories`.
   - Full metadata is fetched **only transiently in memory** from official public GOG and Steam APIs during matching.

2. **Never Commit Datasets**
   - Local `kolioaris/steam-games` datasets (`datasets/`, `.data-local/`, `*.parquet`, `*.csv`, `all_appid_name.csv`, `*.db`, `*.sqlite*`) are **CC-BY-NC-4.0** and local-only.
   - Never stage, commit, or bundle raw datasets, `node_modules/`, or `extension/dist/`.

3. **Never Run a Full Catalog Crawl Automatically**
   - Do NOT execute full `seed` or unbounded `update` crawls in automated runs, CI, or verification.
   - For live API smoke tests, always use bounded `demo` mode (`--limit 3` into `/tmp/...`) or mocked unit tests (`pytest` + `respx`).

4. **File Size Limit (< 1000 Lines)**
   - Keep all source files under `pipeline/src/`, `pipeline/tests/`, `extension/src/`, `extension/tests/`, and `extension/scripts/` strictly under **1000 lines** (prefer modular files `< 350` lines).
   - Verify with `make check-file-limits`.

5. **Security & DOM Safety (Extension)**
   - Validate all GOG URLs strictly (`https:` on `gog.com` or `www.gog.com` only).
   - No inline scripts or inline event handlers in MV3 extension pages.
   - Content script injection must be idempotent and perform zero DOM mutations when unmatched or invalid.

---

## 3. Git & Commit Workflow

- **Feature Branch Workflow:** Always work on a dedicated feature branch (e.g., `feat/...`, `fix/...`, `docs/...`) branched from `main`. Never commit unverified work directly to `main`.
- **Conventional Commits:** Use conventional commit messages:
  - `feat: ...`, `fix: ...`, `docs: ...`, `test: ...`, `refactor: ...`, `chore: ...`, `build: ...`.

---

## 4. Exact Commands (Setup, Test, Lint, Build)

| Task | Makefile Target | Direct Command |
|------|-----------------|----------------|
| Setup all | `make setup` | `cd pipeline && uv sync && cd ../extension && npm install` |
| Setup decision model | `make setup-decision-model` | `cd pipeline && uv sync --extra decision-model` |
| Pipeline tests | `make test-pipeline` | `cd pipeline && uv run pytest` |
| Pipeline lint & types | `make lint-pipeline` | `cd pipeline && uv run ruff check . && uv run mypy src` |
| Pipeline smoke demo | `make pipeline-demo` | `cd pipeline && uv run gof-pipeline demo --limit 3 --output-dir /tmp/gof-demo` |
| Weekly update + D3 | `make pipeline-update-decision` | `cd pipeline && uv run gof-pipeline update --data-dir ../data --with-decision-model` |
| Backfill unverified | `make pipeline-verify-pending` | `cd pipeline && uv run gof-pipeline verify-pending --data-dir ../data` |
| Extension tests | `make test-extension` | `cd extension && npm test` |
| Extension lint & types | `make lint-extension` | `cd extension && npm run lint && npm run typecheck` |
| Build Chrome + Firefox | `make build-extension` | `cd extension && npm run build` |
| Build Chrome only | `make build-chrome` | `cd extension && npm run build:chrome` |
| Build Firefox only | `make build-firefox` | `cd extension && npm run build:firefox` |
| Check <1000 line limit | `make check-file-limits` | Checks `pipeline/{src,tests}` and `extension/{src,tests,scripts}` |
| Run all tests | `make test` | Runs `test-pipeline` + `test-extension` |
| Run all linters | `make lint` | Runs `lint-pipeline` + `lint-extension` |
