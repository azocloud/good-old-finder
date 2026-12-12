# Good Old Finder

[![Repository](https://img.shields.io/badge/GitHub-azocloud%2Fgood--old--finder-blue)](https://github.com/azocloud/good-old-finder)

**Good Old Finder** is an open-source browser extension and automated matching pipeline that lets you know when a game on the Steam Store is also available DRM-free on **GOG.com**.

When you visit a matching `store.steampowered.com/app/<id>` page, the extension displays a clean **"Available on GOG"** button right next to Steam's purchase block. When a game is not on GOG, your Steam page is left completely untouched.

---

## Install

[![Install for Firefox](https://img.shields.io/badge/Firefox-Install_Extension-FF7139?style=for-the-badge&logo=firefox-browser&logoColor=white)](https://github.com/azocloud/good-old-finder/releases/latest/download/good-old-finder-firefox.xpi)
[![Download for Chrome](https://img.shields.io/badge/Chrome-Download_ZIP-4285F4?style=for-the-badge&logo=google-chrome&logoColor=white)](https://github.com/azocloud/good-old-finder/releases/latest/download/good-old-finder-chrome.zip)

Direct links: [Firefox `.xpi` (latest)](https://github.com/azocloud/good-old-finder/releases/latest/download/good-old-finder-firefox.xpi) · [Chrome `.zip` (latest)](https://github.com/azocloud/good-old-finder/releases/latest/download/good-old-finder-chrome.zip) · [All Releases](https://github.com/azocloud/good-old-finder/releases)

### Firefox (`>= 140.0`) — Direct Install & Auto-Updates
1. Click **Install for Firefox** above (or download `good-old-finder-firefox.xpi`, open `about:addons`, click the gear icon, and choose **Install Add-on From File…**).
2. Confirm the prompt to add **Good Old Finder**.
3. The Mozilla-signed extension stays installed permanently across browser restarts and **updates automatically** via GitHub Releases.

### Chrome / Chromium — Permanent Developer Mode Install (Manual Updates)
1. Click **Download for Chrome** above (`good-old-finder-chrome.zip`) and extract it to a **permanent folder** on your computer (do not delete or move this folder after loading).
2. Open `chrome://extensions/` and enable **Developer mode** (top right).
3. Click **Load unpacked** and select the extracted folder (containing `manifest.json`).
4. The extension stays installed permanently across browser restarts. When a new release is published, download the latest ZIP, extract it over the same folder, and click **Reload** on `chrome://extensions/` (you can refresh the game catalog anytime in the popup, or opt in to automatic 24-hour updates in **Settings**).

---

## Quickstart

### Prerequisites
- **Python `>= 3.12`** and [`uv`](https://docs.astral.sh/uv/) (for the data pipeline)
- **Node.js `24.14.0`** and **npm `11.9.0`** (for the browser extension; auto-selected if [Volta](https://volta.sh/) is installed)

### Setup & Verify Everything

```bash
# Install pipeline and extension dependencies
make setup

# Run all unit tests & checks
make test
make lint
make check-file-limits

# Build Chrome & Firefox Manifest V3 extension bundles
make build-extension
```

---

## How It Works

1. **Matching Pipeline (`pipeline/`)** — Matches GOG catalog entries to Steam App IDs using official public GOG & Steam APIs and a 10-verifier weighted confidence model with a sequel/DLC hard guard.
2. **Minimal Committed Lookup (`data/`)** — Commits only `data/steam_to_gog.json` (primary Steam App ID → GOG ID + HTTPS URL) and `data/steam_to_gog_potential.json` (optional low-score matches rescued by the Decision 3.0 model) alongside lightweight incremental tracking caches (`data/gog_catalog_cache.json`, `data/unmatched_gog.json`) and `data/manual_overrides.json`.
3. **Cross-Browser Extension (`extension/`)** — Bundles `data/steam_to_gog.json` (and optional `data/steam_to_gog_potential.json`) plus a build-time `data/licenses.json` bundle offline, supports manual popup refreshes and opt-in `24h` background updates via jsDelivr (disabled by default for privacy), and performs instant local lookups on Steam store pages. Wraps the orange button in a Steam-native `.gof-gog-action-bg` (`32px` height / `36px` outer) container inserted before `.game_purchase_action_bg` so it aligns cleanly with Steam's purchase row without hiding OS platform icons. The popup features three accessible WAI-ARIA tabs (**Status** | **Settings** | **Legal & Licenses**) with neutral light/dark themes (OS default + manual override), privacy controls, optional referral link tagging, third-party service disclosures, and bundled licenses.

See [docs/architecture.md](docs/architecture.md) for the full system overview.

---

## Pipeline & Matching Verifiers

For each GOG game, the pipeline gathers up to 5 candidate Steam apps (from a local `kolioaris/steam-games` index during `seed`, or via live Steam Store Search during weekly `update`), fetches transient details in memory from the official public GOG and Steam APIs, and scores each pair across **10 verifiers** (`DEFAULT_WEIGHTS`, sum = `1.00`):

| Verifier | Weight | Signal |
|----------|--------|--------|
| **Title** (`title`) | `0.26` | Normalized title similarity (strips `™®©`, Roman numerals, edition suffixes) |
| **Edition Guard** (`edition_guard`) | `0.12` | Sequel numbers, compatible edition markers, and DLC/soundtrack/demo mismatch guard (`available=False` on plain base games) |
| **Description** (`description`) | `0.18` | HTML-stripped description similarity (Jaccard + TF/bigram cosine) |
| **Release Date** (`release_date`) | `0.10` | Release date proximity across formats (prefers GOG original `releaseDate`) |
| **Metadata** (`metadata`) | `0.10` | Developer/publisher fuzzy match + genre/tag overlap |
| **Images** (`images`) | `0.07` | Perceptual hashing (`phash` + `dhash`) of covers & screenshots (`available=False` if disabled/unavailable) |
| **Platforms** (`platforms`) | `0.05` | Transient OS support overlap (`windows`, `mac`, `linux`) |
| **Features** (`features`) | `0.05` | Canonical capability buckets (`singleplayer`, `multiplayer`, `coop`, `controller`, `achievements`, `cloud_saves`, `leaderboards`, `vr`, `split_screen`) |
| **Languages** (`languages`) | `0.04` | Supported language overlap (GOG languages vs parsed Steam `supported_languages`) |
| **Price** (`price`) | `0.03` | Free-to-play and transient USD base-price ratio |

Weights are normalized over available verifiers. A heuristic match is accepted when `title.score >= 0.55` and `combined_score >= 0.72`, **unless** the hard sequel/edition/content-type guard rejects it (`edition_guard` is `available=True` and `score < 0.25`, forcing `matched=False`).

### Optional Decision 3.0 Final Verifier (`--with-decision-model`)

For higher precision, pass `--with-decision-model` (using `vllm-sr/d3-mini`, the 4B multimodal Decision 3.0 model via `transformers`) to route top-5 Steam candidates by overall score:
- **`> 0.95` (heuristic match)**: Accepted immediately into `data/steam_to_gog.json` without invoking the model (`decision_verified=true`).
- **`0.20 .. 0.95`**: Evaluated in a single `system_one` call across all up-to-5 Steam candidates (choosing at most one Steam App ID); confirmed matches go to `data/steam_to_gog.json`, rejections go to `data/unmatched_gog.json`.
- **`< 0.20` (with `> 0` candidates)**: Double-checked by the model to verify no match was missed; if the model rescues a match here, it is written exclusively to `data/steam_to_gog_potential.json` (opt-in in the extension).

**CPU is the default** (`device="cpu"` is passed explicitly). GPU acceleration (AMD ROCm via HIP and NVIDIA CUDA) is strictly **opt-in**:
- CPU/CUDA dependencies: `make setup-decision-model` (`uv sync --extra decision-model`)
- AMD ROCm PyTorch/Triton wheels: `make setup-decision-model-rocm` (`uv sync --extra decision-model-rocm --reinstall-package triton-rocm`, defaulting to `https://download.pytorch.org/whl/rocm7.2`)
- Check detected backend & GPUs (zero model downloads): `make pipeline-gpu-info` (or `cd pipeline && uv run gof-pipeline gpu-info`)
- Run on GPU: pass `--use-gpu` (or `make pipeline-update-decision-gpu`), or target a device explicitly with `--decision-device` (`cpu`, `rocm`, `rocm:N`, `hip:N`, `cuda:N`, `gpu`).

Weekly `update --with-decision-model` (or `make pipeline-verify-pending`) skips entries already marked `decision_verified=true` and backfills older entries created without the model.

> **Smoke test (bounded to 3 games, never crawls the full catalog):**
> ```bash
> make pipeline-demo
> ```
>
> For step-by-step commands covering initial seeding (`data/all.parquet`), weekly updates, GPU execution, crash recovery, and audit log inspection, see [docs/operations-guide.md](docs/operations-guide.md).

### Local Match Audit Log (`match_log.sqlite3` & `inspect-log`)

By default, `seed`, `update`, `verify-pending`, `demo`, and `match-one` write a local-only SQLite WAL audit log to `<data_dir>/match_log.sqlite3` (`<output_dir>/match_log.sqlite3` for `demo`; gitignored via `data/match_log.sqlite3*` and `*.sqlite3*`). Pass `--log-file PATH` to override or `--no-log-file` to disable.

- **Indexed $O(\log N)$ lookup:** Indexed on `gog_id`, `steam_appid`, and `placement` so any game's full evaluation history can be queried instantaneously without reading the entire log.
- **Diagnostics only:** Stores only pipeline-generated diagnostics (never third-party descriptions, images, prices, or reviews): candidate shortlist, all 10 individual verifier scores/details per candidate, combined scores, Decision 3.0 verdict (`choice_key`, candidate probabilities, `noul` confidence, image count / text-only fallback), exact `decision_band`, `placement` (`steam_to_gog`, `steam_to_gog_potential`, `unmatched_gog`, `excluded`), timestamps, `next_check_at`, and per-game duration.
- **Inspect decisions:**
  ```bash
  # From repository root:
  make pipeline-inspect-log GOG_ID=1207664643

  # Or directly from pipeline/ (--log-file defaults to data/match_log.sqlite3 relative to CWD):
  cd pipeline && uv run gof-pipeline inspect-log 1207664643 --log-file ../data/match_log.sqlite3
  ```
  Supports `[GOG_ID]`, `--steam-appid INT`, `--placement STR` (`steam_to_gog`, `steam_to_gog_potential`, `unmatched_gog`, `excluded`), `--run-type STR`, `--log-file PATH`, `--limit INT`, and `--json` / `--pretty`.

---

## Weekly Incremental Caching, Early-Stop & Resumability

To avoid re-crawling the full GOG/Steam catalogs every week and to make long runs crash-safe:
- `data/gog_catalog_cache.json` records every processed GOG ID and its match status (`matched`, `potential_match`, `unmatched`, or `excluded`) plus a lightweight `sync_state` (`last_completed_seed_at`, `last_completed_update_at`, and `in_progress_run` page cursor). Already matched/excluded titles are skipped in weekly `update` runs.
- **Weekly `update` Watermark Early-Stop:** `update` scans the GOG catalog newest-first (`desc:releaseDate`) and stops automatically once it hits **3 consecutive prior-known GOG games** from earlier runs (`known_streak_stop=3`, or a page with zero new games and at least one prior-known game), never re-downloading the full GOG catalog.
- **Per-Game Atomic Checkpointing & Safe Interruption:** `seed`, `update`, and `verify-pending` flush all `data/*.json` files atomically every `N` finished games (`--checkpoint-every`, default `1`) and on `Ctrl+C` / `SIGTERM` (exiting `130`). `seed` and `update` default to `--resume`, resuming directly from the saved `in_progress_run.catalog_page` without repeating completed games or pages (pass `--fresh` to restart from page `1`); `verify-pending` automatically skips entries already marked `decision_verified=true`.
- `data/unmatched_gog.json` tracks unmatched GOG titles using a **descending retry backoff** (`RETRY_BACKOFF_DAYS = [7, 7, 21, 42, 60]`):
  - Check #1 fails → retry after **7 days**
  - Check #2 fails → retry after **7 days**
  - Check #3 fails → retry after **21 days**
  - Check #4 fails → retry after **42 days**
  - Check #5+ fails → retry every **60 days**

---

## Manual Overrides

To force or exclude a match deterministically without waiting for API updates, edit `data/manual_overrides.json` (`force_match`, `force_exclude_gog`, `force_exclude_steam`) and run:

```bash
make pipeline-overrides
```

See [docs/data-contracts.md](docs/data-contracts.md) for the exact JSON schemas.

---

## Loading the Unpacked Extension

Build both targets first:

```bash
make build-extension
```

### Chrome / Chromium
1. Open `chrome://extensions/`
2. Enable **Developer mode** (top right)
3. Click **Load unpacked** and select `extension/dist/chrome/`

### Firefox (`>= 140.0`)
1. Open `about:debugging#/runtime/this-firefox`
2. Click **Load Temporary Add-on…**
3. Select `extension/dist/firefox/manifest.json`

See [docs/extension.md](docs/extension.md), [docs/PUBLISHING.md](docs/PUBLISHING.md), and [CHROMEWEBSTORE.md](CHROMEWEBSTORE.md) for extension architecture, automated release signing, and store listing details.

---

## Licenses & Data Policy Summary

- **Project License & Notices:** Source code is licensed under the **MIT License** ([LICENSE](LICENSE)). Third-party attributions and independent project/trademark disclaimers live in [NOTICE](NOTICE), with verbatim official license texts committed offline at [licenses/CC-BY-NC-4.0.txt](licenses/CC-BY-NC-4.0.txt) (`kolioaris/steam-games`) and [licenses/APACHE-2.0.txt](licenses/APACHE-2.0.txt) (`vllm-sr/d3-mini`).
- **Automated Extension License Bundle & Legal Tab:** `npm run build` / `make build-extension` automatically runs `extension/scripts/generate-licenses.mjs` (zero network calls) to generate `extension/dist/<target>/data/licenses.json`, which the popup renders in its **Legal & Licenses** tab.
- **Strict Minimal-Cache / No-Redistribution Invariant:** Committed `data/*.json` files NEVER store descriptions, prices, screenshots, reviews, tags, or developer lists. A runtime storage guard rejects any forbidden field before writing, including in the local-only, gitignored `match_log.sqlite3` (`data/match_log.sqlite3*`, `*.sqlite3*`) audit log.
- **Local-Only Dataset (`kolioaris/steam-games`):** Used only locally during `seed` for `(appid, name)` candidate lookup under **CC-BY-NC-4.0**. Datasets (`datasets/`, `*.parquet`, `*.csv`) are gitignored and MUST NEVER be committed or redistributed.
- See [docs/licenses-and-data.md](docs/licenses-and-data.md) for full details.
