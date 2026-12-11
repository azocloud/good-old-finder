# Good Old Finder

[![Repository](https://img.shields.io/badge/GitHub-azocloud%2Fgood--old--finder-blue)](https://github.com/azocloud/good-old-finder)

**Good Old Finder** is an open-source browser extension and automated matching pipeline that lets you know when a game on the Steam Store is also available DRM-free on **GOG.com**.

When you visit a matching `store.steampowered.com/app/<id>` page, the extension displays a clean **"Available on GOG"** button right next to Steam's purchase block. When a game is not on GOG, your Steam page is left completely untouched.

---

## Quickstart

### Prerequisites
- **Python `>= 3.12`** and [`uv`](https://docs.astral.sh/uv/) (for the data pipeline)
- **Node.js `>= 20`** and `npm` (for the browser extension)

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
3. **Cross-Browser Extension (`extension/`)** — Bundles `data/steam_to_gog.json` (and optional `data/steam_to_gog_potential.json`) offline, refreshes optionally from GitHub (`24h` TTL or manual popup refresh), and performs instant local lookups on Steam store pages. Wraps the button in a Steam-native `.gof-gog-action-bg` (`32px` height / `36px` outer) container inserted before `.game_purchase_action_bg` so it aligns cleanly with Steam's purchase row without hiding OS platform icons. Users can opt into potential matches via the popup toggle.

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
- CPU dependencies: `make setup-decision-model`
- AMD ROCm PyTorch wheels: `make setup-decision-model-rocm` (defaults to `https://download.pytorch.org/whl/rocm7.2`)
- Check detected backend & GPUs (zero model downloads): `make pipeline-gpu-info` (or `cd pipeline && uv run gof-pipeline gpu-info`)
- Run on GPU: pass `--use-gpu` (or `make pipeline-update-decision-gpu`), or target a device explicitly with `--decision-device` (`cpu`, `rocm`, `rocm:N`, `hip:N`, `cuda:N`, `gpu`).

Weekly `update --with-decision-model` (or `make pipeline-verify-pending`) skips entries already marked `decision_verified=true` and backfills older entries created without the model.

> **Smoke test (bounded to 3 games, never crawls the full catalog):**
> ```bash
> make pipeline-demo
> ```

---

## Weekly Incremental Caching & Descending Retry Backoff

To avoid re-crawling the full GOG/Steam catalogs every week:
- `data/gog_catalog_cache.json` records every processed GOG ID and its match status (`matched`, `unmatched`, or `excluded`). Already matched/excluded titles are skipped in weekly `update` runs.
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

### Firefox (`>= 121.0`)
1. Open `about:debugging#/runtime/this-firefox`
2. Click **Load Temporary Add-on…**
3. Select `extension/dist/firefox/manifest.json`

See [docs/extension.md](docs/extension.md) and [CHROMEWEBSTORE.md](CHROMEWEBSTORE.md) for extension architecture and store listing details.

---

## Licenses & Data Policy Summary

- **Strict Minimal-Cache / No-Redistribution Invariant:** Committed `data/*.json` files NEVER store descriptions, prices, screenshots, reviews, tags, or developer lists. A runtime storage guard rejects any forbidden field before writing.
- **Local-Only Dataset (`kolioaris/steam-games`):** Used only locally during `seed` for `(appid, name)` candidate lookup under **CC-BY-NC-4.0**. Datasets (`datasets/`, `*.parquet`, `*.csv`) are gitignored and MUST NEVER be committed or redistributed.
- See [docs/licenses-and-data.md](docs/licenses-and-data.md) for full details.
