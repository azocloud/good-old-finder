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

2. **Never Commit Datasets or Local Audit Logs**
   - Local `kolioaris/steam-games` datasets (`datasets/`, `.data-local/`, `*.parquet`, `*.csv`, `all_appid_name.csv`, `*.db`, `*.sqlite*`) are **CC-BY-NC-4.0** and local-only.
   - The default SQLite WAL match audit log (`<data_dir>/match_log.sqlite3`, or `<output_dir>/match_log.sqlite3` for `demo`) is local-only and gitignored via `data/match_log.sqlite3*` and `*.sqlite3*`; it records only pipeline-generated diagnostics (no third-party descriptions, images, prices, reviews, etc.).
   - Never stage, commit, or bundle raw datasets, `match_log.sqlite3*`, `node_modules/`, or `extension/dist/`.

3. **Never Run a Full Catalog Crawl Automatically**
   - Do NOT execute full `seed` or unbounded `update` crawls in automated runs, CI, or verification.
   - For live API smoke tests, always use bounded `demo` mode (`--limit 3` into `/tmp/...`) or mocked unit tests (`pytest` + `respx`).

4. **File Size Limit (< 1000 Lines)**
   - Keep all source files under `pipeline/src/`, `pipeline/tests/`, `extension/src/`, `extension/tests/`, and `extension/scripts/` strictly under **1000 lines** (prefer modular files `< 350` lines).
   - Verify with `make check-file-limits`.

5. **Security & DOM Safety (Extension)**
   - Validate all GOG URLs strictly (`https:` on `gog.com` or `www.gog.com` only).
   - No inline scripts or inline event handlers in MV3 extension pages.
   - Content script injection must be idempotent, wrap the link in `.gof-gog-action-bg` (`32px` height / `36px` outer) inserted before `.game_purchase_action_bg`, and perform zero DOM mutations when unmatched or invalid.

6. **Opt-In GPU Execution (Decision 3.0 `vllm-sr/d3-mini`)**
   - Decision 3.0 runs on **CPU by default** (`device="cpu"` explicitly passed because `d3-mini` defaults to `cuda:0` when `device=None`).
   - AMD ROCm (via HIP) and CUDA GPU inference are strictly opt-in via `--use-gpu` or `--decision-device` (`cpu`, `rocm`, `rocm:N`, `hip:N`, `cuda:N`, `gpu`).

7. **Resumable Checkpointing & Weekly Watermark Early-Stop**
   - `seed`, `update`, and `verify-pending` flush checkpoints atomically every `--checkpoint-every` games (default `1`) and on `Ctrl+C` / `SIGTERM` (exiting `130`), persisting `sync_state` (`in_progress_run` with `run_type`, `started_at`, `catalog_page`, `catalog_done`) in `data/gog_catalog_cache.json`.
   - `seed` and `update` default to `--resume` (resuming directly at `in_progress_run.catalog_page` without repeating completed pages or games; pass `--fresh` to restart from page `1`).
   - Weekly `update` scans `desc:releaseDate` and stops automatically on consecutive prior-known GOG games (`known_streak_stop=3`), never re-downloading the full GOG catalog.

---

## 3. Git & Commit Workflow

- **Feature Branch Workflow (Never Commit on `main`):** Always work on a dedicated feature branch (e.g., `feat/...`, `fix/...`, `docs/...`) branched from the current state of `main`. **Never** commit directly on the `main` branch.
- **Always Commit Your Work Automatically (Conventional Commits):** Once your changes are complete and verified, **always commit them automatically** on your feature branch without waiting to be asked, using Conventional Commits:
  - `feat: ...`, `fix: ...`, `docs: ...`, `test: ...`, `refactor: ...`, `chore: ...`, `build: ...`.
- **Commit Only Agent-Authored Changes:** **Never** stage or commit changes that were not produced by you (e.g., pre-existing uncommitted edits or untracked files created by the user or someone else). Always inspect `git status` and explicitly stage only the exact files you created or modified for the task (avoid blind `git add -A` / `git add .`).

---

## 4. Exact Commands (Setup, Test, Lint, Build)

| Task | Makefile Target | Direct Command |
|------|-----------------|----------------|
| Setup all | `make setup` | `cd pipeline && uv sync && cd ../extension && npm install` |
| Setup decision model (CPU) | `make setup-decision-model` | `cd pipeline && uv sync --extra decision-model` |
| Setup decision model (ROCm) | `make setup-decision-model-rocm` | `cd pipeline && uv sync --extra decision-model-rocm --reinstall-package triton-rocm` |
| Inspect GPU environment | `make pipeline-gpu-info` | `cd pipeline && uv run gof-pipeline gpu-info` |
| Pipeline tests | `make test-pipeline` | `cd pipeline && uv run pytest` |
| Pipeline lint & types | `make lint-pipeline` | `cd pipeline && uv run ruff check . && uv run mypy src` |
| Pipeline smoke demo | `make pipeline-demo` | `cd pipeline && uv run gof-pipeline demo --limit 3 --output-dir /tmp/gof-demo` |
| Weekly update + D3 (CPU) | `make pipeline-update-decision` | `cd pipeline && uv run gof-pipeline update --data-dir ../data --with-decision-model` (supports `--resume`/`--fresh`, `--checkpoint-every 1`) |
| Weekly update + D3 (GPU) | `make pipeline-update-decision-gpu` | `cd pipeline && uv run gof-pipeline update --data-dir ../data --with-decision-model --use-gpu` |
| Backfill unverified | `make pipeline-verify-pending` | `cd pipeline && uv run gof-pipeline verify-pending --data-dir ../data` (supports `--checkpoint-every 1`) |
| Audit missing catalog | `make pipeline-sync-missing` | `cd pipeline && uv run gof-pipeline sync-missing --data-dir ../data` (queues missing IDs in `data/unmatched_gog.json`) |
| Inspect match audit log | `make pipeline-inspect-log GOG_ID=<id>` | `cd pipeline && uv run gof-pipeline inspect-log <GOG_ID> --log-file ../data/match_log.sqlite3` (supports `--steam-appid`, `--placement`, `--run-type`, `--limit`, `--json`/`--pretty`) |
| Extension tests | `make test-extension` | `cd extension && npm test` |
| Extension lint & types | `make lint-extension` | `cd extension && npm run lint && npm run typecheck` |
| Build Chrome + Firefox | `make build-extension` | `cd extension && npm run build` |
| Build Chrome only | `make build-chrome` | `cd extension && npm run build:chrome` |
| Build Firefox only | `make build-firefox` | `cd extension && npm run build:firefox` |
| Check <1000 line limit | `make check-file-limits` | Checks `pipeline/{src,tests}` and `extension/{src,tests,scripts}` |
| Run all tests | `make test` | Runs `test-pipeline` + `test-extension` |
| Run all linters | `make lint` | Runs `lint-pipeline` + `lint-extension` |

> Note: `seed`, `update`, `verify-pending`, `demo`, and `match-one` record per-game diagnostics to `<data_dir>/match_log.sqlite3` (`<output_dir>/match_log.sqlite3` for `demo`) by default and accept `--log-file PATH` or `--no-log-file`. `inspect-log`'s `--log-file` defaults to `data/match_log.sqlite3` relative to CWD, so pass `--log-file ../data/match_log.sqlite3` when running from `pipeline/`.
