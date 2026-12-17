# Operations Guide: Initial Seed, Weekly Updates & Crash Recovery

This step-by-step runbook covers running the **initial catalog seed** (using a manually downloaded `data/all.parquet`), running **weekly incremental updates**, and **recovering safely after a crash, interruption, or API quota stop** — **without** a decision model, with the **offline local `hf` provider** (`hf/d3-mini`, CPU or GPU), or with an **online API provider** (`gemini/gemini-decision-2`).

---

## 0. Prerequisites & One-Time Setup

Run all commands from the repository root unless noted otherwise (`cd pipeline && ...`).

### 0.1 Install Pipeline & Extension Dependencies

```bash
make setup
```

### 0.2 Optional: Decision Model Setup (Offline `hf` vs. Online `gemini`)

Pick whichever decision model provider you plan to use (you can switch between them anytime with `--decision-model <provider>/<model>`):

- **Offline Local HuggingFace (`hf/d3-mini` — AMD ROCm GPU, e.g. Radeon RX 9070 XT / ROCm 7.2):**
  ```bash
  make setup-decision-model-rocm
  # Direct uv equivalent:
  # cd pipeline && uv sync --extra decision-model-rocm --reinstall-package triton-rocm
  # Optional override for a different ROCm PyTorch wheel index:
  # make setup-decision-model-rocm ROCM_INDEX_URL=https://download.pytorch.org/whl/rocm7.1
  ```
- **Offline Local HuggingFace (`hf/d3-mini` — NVIDIA CUDA GPU / CPU):**
  ```bash
  make setup-decision-model
  ```
- **Online Google Gemini Decisions API (`gemini/gemini-decision-2`):**
  The official `google-genai` SDK is already installed by `make setup` / `uv sync` — no GPU or local model weights required. Export your API key and run the 3-game offline fixture smoke check:
  ```bash
  export GEMINI_API_KEY="your-gemini-api-key"
  make pipeline-demo-gemini DECISION_RPD=10
  ```
  > [!TIP]
  > Gemini defaults automatically to Free Tier ceilings (`--decision-rpm 200`, `--decision-tpm 50000`, `--decision-rpd 10000`). Pass `DECISION_RPM`, `DECISION_TPM`, or `DECISION_RPD` (or the matching CLI flags) to customize them, or `0` to disable an individual cap.

### 0.3 Verify GPU Detection (Zero Model Downloads)

```bash
make pipeline-gpu-info
# Direct CLI equivalent:
# cd pipeline && uv run gof-pipeline gpu-info
```

Confirm `"gpu_available": true`, `"triton_ok": true`, `"flash_linear_attention_installed": true`, and your GPU name under `"devices"` (e.g., `backend: rocm` or `cuda`) before running `--use-gpu`.

> [!NOTE]
> - **`flash-linear-attention` is GPU-only:** `make setup-decision-model-rocm` installs `flash-linear-attention` for faster Triton `chunk_gated_delta_rule` kernels on GPU. Because `vllm-sr/d3-mini` treats `flash-linear-attention` as GPU-only, always pass `--use-gpu` in that environment (or run `make setup-decision-model` for CPU-only runs).
> - **Benign `causal_conv1d` warning:** If you see `[transformers] causal_conv1d_fn is falling back to its reference PyTorch implementation`, you can safely ignore it on consumer AMD GPUs (e.g., RX 9070 XT).
> - **Troubleshooting ROCm Triton circular `ImportError`:** If an older two-step install left both `triton` (PyPI CUDA) and `triton-rocm` installed in `pipeline/.venv`, `gpu-info` reports `triton_ok: false` and `gof-pipeline` fails fast before loading model weights. Re-run `make setup-decision-model-rocm` (or `cd pipeline && uv sync --extra decision-model-rocm --reinstall-package triton-rocm`) to restore a clean ROCm-only `triton-rocm` environment. Also note that the very first run downloads `vllm-sr/d3-mini` (~9 GB) once into the Hugging Face cache; subsequent runs reuse the local cache and load quickly.

### 0.4 Place & Verify `data/all.parquet` (Initial Seed Only)

1. Download `parquet/all.parquet` manually from [`kolioaris/steam-games`](https://huggingface.co/datasets/kolioaris/steam-games) (licensed **CC-BY-NC-4.0**).
2. Save it at `data/all.parquet`.
3. Verify Git ignores it (`.gitignore` excludes `*.parquet` so it is never committed):
   ```bash
   ls -lh data/all.parquet
   git check-ignore -v data/all.parquet
   ```
   Expected `git check-ignore` output includes `.gitignore:24:*.parquet	data/all.parquet`.

> [!WARNING]
> Never force-add or commit `data/all.parquet` (or any `*.parquet` / `*.csv` file). Only the minimal `data/*.json` files are tracked in Git.

---

## 1. Initial Seed (Using `data/all.parquet`)

`seed` scans the full GOG game catalog, searches `data/all.parquet` locally by **title only** (`appid` + `name`) for the top 5 Steam candidates, fetches full metadata **transiently in memory** from official GOG & Steam APIs, scores each candidate, and checkpoints progress atomically after every finished game (`--checkpoint-every 1` by default).

### Step 1.1: Optional Quick Sanity Run (5 Games)

Before starting a multi-hour full crawl, verify API connectivity on a small bounded slice:

```bash
# Without decision model:
cd pipeline && uv run gof-pipeline seed --dataset ../data/all.parquet --data-dir ../data --limit 5

# Or with decision model on GPU:
cd pipeline && uv run gof-pipeline seed --dataset ../data/all.parquet --data-dir ../data --with-decision-model --use-gpu --limit 5
```

### Step 1.2: Run the Full Initial Seed

Pick **one** of the two modes below:

#### Option A — Initial Seed WITHOUT Decision Model (Heuristics Only, Fastest)

```bash
# Via Makefile (DATASET defaults to data/all.parquet):
make pipeline-seed DATASET=data/all.parquet

# Or direct CLI:
cd pipeline && uv run gof-pipeline seed --dataset ../data/all.parquet --data-dir ../data
```

#### Option B — Initial Seed WITH Decision Model on GPU (`vllm-sr/d3-mini`)

Uses heuristic scoring + `vllm-sr/d3-mini` on GPU for uncertain matches (`0.20 .. 0.95`) and low-score rescue verification (`< 0.20` -> `data/steam_to_gog_potential.json`), while auto-accepting `> 0.95` matches without calling the model:

```bash
# Via Makefile (uses --with-decision-model --use-gpu):
make pipeline-seed-decision-gpu DATASET=data/all.parquet

# Or direct CLI:
cd pipeline && uv run gof-pipeline seed --dataset ../data/all.parquet --data-dir ../data --with-decision-model --use-gpu
```

If you have multiple GPUs or want to target AMD ROCm / a specific device explicitly:

```bash
cd pipeline && uv run gof-pipeline seed \
  --dataset ../data/all.parquet \
  --data-dir ../data \
  --with-decision-model \
  --use-gpu \
  --decision-device rocm:0
```

> [!TIP]
> All `gof-pipeline` commands display a live progress bar, step logs (dataset load, catalog page fetches, `[MATCH]`/`[POTENTIAL]`/`[UNMATCHED]`/`[EXCLUDED]` outcomes, and HTTP retry backoff waits) by default. Pass `--verbose` (`-v`) for candidate shortlists, per-verifier scores, and checkpoint notices, or `--quiet` (`-q`) for cron jobs. If you do **not** want the decision model to double-check `< 0.20` candidates into `data/steam_to_gog_potential.json`, add `--no-verify-low-score`.

### Step 1.3: Post-Seed Overrides, Extension Rebuild & Commit

1. Apply any corrections in `data/manual_overrides.json` (zero API requests):
   ```bash
   make pipeline-overrides
   ```
2. Rebuild Chrome and Firefox extension bundles with the updated `data/steam_to_gog*.json` and `licenses.json`:
   ```bash
   make build-extension
   ```
3. Run tests & verify `data/all.parquet` is not tracked:
   ```bash
   make test
   git status
   ```
4. Commit only the generated minimal JSON artifacts (never commit `data/all.parquet` or `data/match_log.sqlite3*` — both are gitignored):
   ```bash
   git add data/steam_to_gog.json data/steam_to_gog_potential.json data/gog_catalog_cache.json data/unmatched_gog.json data/manual_overrides.json
   git commit -m "chore(data): update initial seed matches"
   ```

---

## 2. Crash / Stop Recovery During Initial Seed

### What Happens Automatically on `Ctrl+C`, `SIGTERM`, or Crash

- Every finished game is written atomically to `data/gog_catalog_cache.json`, `data/unmatched_gog.json`, `data/steam_to_gog.json`, and `data/steam_to_gog_potential.json` immediately after completion (`--checkpoint-every 1`).
- `data/gog_catalog_cache.json` persists `sync_state.in_progress_run` with:
  - `run_type`: `"seed"`
  - `started_at`: UTC timestamp of the run
  - `catalog_page`: next/current GOG catalog page cursor
  - `catalog_done`: `false` until the last catalog page completes
- Pressing `Ctrl+C` (`SIGINT`) or sending `SIGTERM` flushes the latest completed game + `sync_state` atomically and exits with code **`130`**. Only the single in-flight game at the instant of termination is discarded.

### Step-by-Step Seed Recovery

1. **(Optional) Inspect the saved checkpoint cursor:**
   ```bash
   python3 -c "import json; print(json.dumps(json.load(open('data/gog_catalog_cache.json')).get('sync_state'), indent=2))"
   ```
   You will see `"in_progress_run": { "run_type": "seed", "catalog_page": <N>, ... }`.

2. **Resume from the exact interrupted page** (re-run the same command — `--resume` is enabled by default):
   ```bash
   # If seeding WITHOUT the decision model:
   cd pipeline && uv run gof-pipeline seed --dataset ../data/all.parquet --data-dir ../data

   # If seeding WITH the decision model on GPU:
   cd pipeline && uv run gof-pipeline seed --dataset ../data/all.parquet --data-dir ../data --with-decision-model --use-gpu
   ```
   Pages `1 .. N-1` are **not** re-fetched, already-cached `gog_id`s on page `N` are skipped immediately, and `in_progress_run` resets to `null` once the final page completes cleanly.

3. **If you seeded without the decision model earlier and want to verify unverified games on GPU afterward:**
   ```bash
   make pipeline-verify-pending-gpu
   # Direct CLI:
   # cd pipeline && uv run gof-pipeline verify-pending --data-dir ../data --use-gpu
   ```
   Entries already marked `decision_verified: true` (including `> 0.95` auto-accepts and manual overrides) are skipped automatically.

4. **Force a full rescan from page 1 (rarely needed):**
   Pass `--fresh` to discard `in_progress_run.catalog_page` and scan from page `1` (already-cached `gog_id`s are still skipped):
   ```bash
   cd pipeline && uv run gof-pipeline seed --dataset ../data/all.parquet --data-dir ../data --fresh
   ```

---

## 3. Weekly Updates (Incremental, No Dataset Required)

Weekly `update` does **not** use `data/all.parquet` (which becomes stale over time). Instead it:
1. Scans the GOG catalog ordered by GOG store release date newest-first (`desc:storeReleaseDate`, so newly added classic games and `releaseDate: null` bundles land on page 1 instead of behind future placeholders) and **stops automatically once it sees `3` consecutive prior-known GOG games** from earlier runs (`known_streak_stop=3`, or a zero-new page) — never re-downloading the full GOG catalog.
2. Uses the live Steam Store Search API (`storesearch`) + App Details API (`appdetails`) to fill an exact total `--batch-size` (alias `--retry-batch-size`, default `100`): newly added GOG games first, then topped up with the soonest entries in `data/unmatched_gog.json` ordered by `next_check_at ASC` (probabilistic `min(50, 1 + Exp(mean = 2^(c-1)))` weeks schedule; prioritizes overdue / `>= 6`-day-old entries first and tops up from remaining unmatched entries if needed to reach the full batch size).
3. When `--with-decision-model` is passed, also backfills any cached entries with `decision_verified: false`, while skipping entries already verified in prior weeks.

### Step 3.1: Run the Weekly Update

Pick **one** of the three modes below:

#### Option A — Weekly Update WITHOUT Decision Model (Heuristics Only)

```bash
# Via Makefile (override UPDATE_BATCH_SIZE=100 or RETRY_BATCH_SIZE=100 as needed, e.g. 500):
make pipeline-update
make pipeline-update UPDATE_BATCH_SIZE=500

# Or direct CLI:
cd pipeline && uv run gof-pipeline update --data-dir ../data --batch-size 100
```

#### Option B — Weekly Update WITH Offline Local Decision Model (`hf` Provider: `hf/d3-mini`)

Runs local Transformers inference (`hf/d3-mini` -> `vllm-sr/d3-mini`, the default `--decision-model`).

```bash
# Via Makefile — CPU default:
make pipeline-update-decision
make pipeline-update-decision DECISION_MODEL=hf/d3-mini RETRY_BATCH_SIZE=200

# Via Makefile — Opt-in ROCm / CUDA GPU:
make pipeline-update-decision-gpu
make pipeline-update-decision-gpu RETRY_BATCH_SIZE=500

# Direct CLI — CPU:
cd pipeline && uv run gof-pipeline update \
  --data-dir ../data \
  --with-decision-model \
  --decision-model hf/d3-mini \
  --retry-batch-size 100

# Direct CLI — Explicit AMD ROCm GPU device:
cd pipeline && uv run gof-pipeline update \
  --data-dir ../data \
  --with-decision-model \
  --decision-model hf/d3-mini \
  --use-gpu \
  --decision-device rocm:0 \
  --retry-batch-size 100
```

#### Option C — Weekly Update WITH Online API Decision Model (`gemini` Provider: `gemini/gemini-decision-2`)

Uses the official `google-genai` Decisions API (`v1beta`) with built-in Free Tier rate limiting (`rpm=200`, `tpm=50000`, `rpd=10000` by default; RPD applies per run). Requires `GEMINI_API_KEY` (or `GOOGLE_API_KEY`) in your environment:

```bash
export GEMINI_API_KEY="your-gemini-api-key"

# Via Makefile (defaults to gemini/gemini-decision-2 and Free Tier limits 200 / 50000 / 10000):
make pipeline-update-decision-gemini
make pipeline-update-decision-gemini RETRY_BATCH_SIZE=500 DECISION_RPM=200 DECISION_TPM=50000 DECISION_RPD=10000

# Or via generic Makefile target with DECISION_MODEL override:
make pipeline-update-decision DECISION_MODEL=gemini/gemini-decision-2 DECISION_RPD=1000

# Direct CLI:
cd pipeline && uv run gof-pipeline update \
  --data-dir ../data \
  --with-decision-model \
  --decision-model gemini/gemini-decision-2 \
  --decision-rpm 200 \
  --decision-tpm 50000 \
  --decision-rpd 10000 \
  --retry-batch-size 100
```

#### Optional: Standalone Backfill (`verify-pending`)

If a previous run ran without `--with-decision-model` and you want to verify only pending (`decision_verified: false`) entries without scanning the GOG catalog:

```bash
# Offline local `hf/d3-mini` on GPU (or omit -gpu for CPU):
make pipeline-verify-pending-gpu
# cd pipeline && uv run gof-pipeline verify-pending --data-dir ../data --decision-model hf/d3-mini --use-gpu

# Online `gemini/gemini-decision-2` (respects GEMINI_API_KEY & Free Tier limits):
make pipeline-verify-pending-gemini DECISION_RPM=200 DECISION_TPM=50000 DECISION_RPD=10000
# cd pipeline && uv run gof-pipeline verify-pending --data-dir ../data --decision-model gemini/gemini-decision-2 --decision-rpm 200 --decision-tpm 50000 --decision-rpd 10000
```

#### Optional: Recheck Existing Matched Games (`recheck-matched`)

To periodically audit already matched games in `data/gog_catalog_cache.json` against fresh live GOG & Steam API data (with lower-scoring matches weighted much more heavily than high-scoring matches, using position-independent Efraimidis–Spirakis weighted sampling without replacement across the full cache):

```bash
# Heuristics only (defaults: batch_size=100, score=[0.0, 0.95], weight_power=3.0):
make pipeline-recheck-matched
make pipeline-recheck-matched RECHECK_BATCH_SIZE=50 RECHECK_MIN_SCORE=0.5 RECHECK_MAX_SCORE=0.85

# With local HF decision model (CPU or GPU):
make pipeline-recheck-matched-decision RECHECK_BATCH_SIZE=100
make pipeline-recheck-matched-decision-gpu RECHECK_BATCH_SIZE=100 RECHECK_EXCLUDE_MODELS=gemini/gemini-decision-2

# With Gemini Decisions API, skipping games already verified by Gemini or auto_high_score:
export GEMINI_API_KEY="your-gemini-api-key"
make pipeline-recheck-matched-decision-gemini \
  RECHECK_BATCH_SIZE=100 \
  RECHECK_MIN_SCORE=0.4 \
  RECHECK_MAX_SCORE=0.85 \
  RECHECK_EXCLUDE_MODELS=gemini/gemini-decision-2,auto_high_score \
  DECISION_RPD=1000

# Direct CLI (repeatable --exclude-decision-model, optional --include-potential / --seed):
cd pipeline && uv run gof-pipeline recheck-matched \
  --data-dir ../data \
  --batch-size 100 \
  --min-score 0.5 \
  --max-score 0.85 \
  --exclude-decision-model gemini/gemini-decision-2 \
  --exclude-decision-model hf/d3-mini \
  --with-decision-model \
  --decision-model gemini/gemini-decision-2
```

> [!TIP]
> - The entire batch is pre-selected across all eligible entries in `data/gog_catalog_cache.json` before any API call is made, so games near the end of the cache have the exact same selection probability as identical-score games at the beginning.
> - `--exclude-decision-model` normalizes model aliases (`hf/d3-mini` and `d3-mini` match cached `vllm-sr/d3-mini`) and accepts either repeated flags or comma-separated values.
> - Progress is checkpointed atomically after every finished game (`--checkpoint-every 1`), audit entries are written to `data/match_log.sqlite3` with `run_type="recheck-matched"`, and `sync_state.in_progress_run` is never modified.

#### Optional: Audit & Queue Missing GOG Catalog Entries (`sync-missing`)

If an interrupted `seed` or historical gap left older GOG catalog titles missing from `data/gog_catalog_cache.json`, run `sync-missing` to scan the GOG catalog index (`catalog.gog.com` only; no `/products/{id}` or Steam API calls) and queue any missing GOG IDs into `data/unmatched_gog.json` as immediately due without modifying `data/gog_catalog_cache.json` or `sync_state.in_progress_run`:

```bash
make pipeline-sync-missing
# Direct CLI:
# cd pipeline && uv run gof-pipeline sync-missing --data-dir ../data
```

On the next `update` run (`make pipeline-update` or `make pipeline-update-decision-gpu`), those newly queued entries are processed automatically during the due-unmatched retry loop.

### Step 3.2: Post-Update Overrides, Extension Rebuild & Commit

1. If you edited `data/manual_overrides.json`, regenerate outputs deterministically:
   ```bash
   make pipeline-overrides
   ```
2. Rebuild Chrome & Firefox extension bundles:
   ```bash
   make build-extension
   ```
3. Verify tests & commit updated `data/*.json`:
   ```bash
   make test
   git status
   git add data/steam_to_gog.json data/steam_to_gog_potential.json data/gog_catalog_cache.json data/unmatched_gog.json data/manual_overrides.json
   git commit -m "chore(data): weekly GOG-to-Steam index update"
   ```

---

## 4. Crash, Stop & Quota Recovery During Weekly Updates

### How Interrupted `update` & `verify-pending` Resume Safely

- Progress is checkpointed atomically after every finished game across all three phases of `update`:
  1. New GOG catalog pages (`catalog_page` cursor + `catalog_done` flag)
  2. Due `unmatched_gog.json` retries
  3. `--with-decision-model` backfill of `decision_verified: false` entries
- **Per-run API RPD limit stops (`quota_exhausted=True`):** When using a REST API provider such as `gemini/gemini-decision-2`, reaching `--decision-rpd` stops the run cleanly before sending another request, leaves the unverified game untouched (never falsely marked unmatched), preserves `sync_state.in_progress_run`, and flushes all completed games atomically. Re-running the same command in the next quota window starts a fresh per-run RPD counter at `0` and resumes right where it stopped.
- Games processed earlier in the **same** interrupted `update` run have `first_seen_at >= in_progress_run.started_at`, so resuming does **not** falsely trigger the 3-known watermark early-stop — it skips already-finished games from this run, finishes the remaining new pages until it hits games from **earlier** runs, and then proceeds to due retries and decision backfill.
- If the catalog scan already finished before the crash (`"catalog_done": true`), resuming skips GOG catalog downloads completely and jumps straight to remaining due retries and decision backfill.

### Step-by-Step Weekly Update Recovery

1. **(Optional) Inspect `sync_state`:**
   ```bash
   python3 -c "import json; print(json.dumps(json.load(open('data/gog_catalog_cache.json')).get('sync_state'), indent=2))"
   ```

2. **Resume the interrupted `update`** (re-run the exact same command; `--resume` is the default):
   ```bash
   # Without decision model:
   cd pipeline && uv run gof-pipeline update --data-dir ../data

   # With offline local `hf/d3-mini` on GPU:
   cd pipeline && uv run gof-pipeline update --data-dir ../data --with-decision-model --decision-model hf/d3-mini --use-gpu

   # With online `gemini/gemini-decision-2` (next quota window):
   cd pipeline && uv run gof-pipeline update --data-dir ../data --with-decision-model --decision-model gemini/gemini-decision-2
   ```

3. **If you interrupted `verify-pending` (or hit `--decision-rpd`):**
   Simply re-run it — every completed game already has `decision_verified: true` in `data/gog_catalog_cache.json` and is skipped automatically:
   ```bash
   cd pipeline && uv run gof-pipeline verify-pending --data-dir ../data --decision-model hf/d3-mini --use-gpu
   # Or with Gemini:
   cd pipeline && uv run gof-pipeline verify-pending --data-dir ../data --decision-model gemini/gemini-decision-2
   ```

4. **Mixed-mode recovery tip:**
   If you started an `update` *without* `--with-decision-model`, stopped it partway, and resume with `--with-decision-model --use-gpu`, the resumed run continues from `catalog_page` and also backfills the unverified games from the first part of the run.

5. **Force a fresh update scan from page 1 (`--fresh`):**
   Only needed if you want to discard `in_progress_run` and restart catalog scanning from page `1` (the 3-known watermark still prevents a full catalog crawl):
   ```bash
   cd pipeline && uv run gof-pipeline update --data-dir ../data --fresh
   ```

---

## 5. Inspecting Match Decisions (`match_log.sqlite3` & `inspect-log`)

By default, `seed`, `update`, `verify-pending`, `recheck-matched`, `demo`, and `match-one` automatically append a structured per-game audit log to `<data_dir>/match_log.sqlite3` (for `demo`, `<output_dir>/match_log.sqlite3`).

- **Local-only & gitignored:** Excluded from Git via `data/match_log.sqlite3*` and `*.sqlite3*` (including WAL/SHM files) so it is never committed.
- **SQLite WAL & $O(\log N)$ lookup:** Uses SQLite WAL mode with indexes on `gog_id`, `steam_appid`, and `placement` for instant $O(\log N)$ lookup by GOG ID without reading the whole log file.
- **Pipeline-generated diagnostics only:** Enforces the same forbidden-key guard as `data/*.json` (no third-party descriptions, images, prices, reviews, etc.) and records: candidate shortlist, all **10** individual verifier scores/details per candidate, combined scores, decision model verdict (`choice_key`, candidate probabilities, `noul` confidence, image count / text-only fallback), exact `decision_band`, `placement` (`steam_to_gog`, `steam_to_gog_potential`, `unmatched_gog`, `excluded`), timestamps, `next_check_at`, and per-game duration.
- **Override or disable logging:** Pass `--log-file PATH` to write to a custom SQLite path or `--no-log-file` to disable audit logging on `seed`, `update`, `verify-pending`, `recheck-matched`, `demo`, and `match-one`.

### Querying the Audit Log (`inspect-log`)

Look up why any GOG game matched, became a potential match, remained unmatched, or was excluded:

```bash
# Makefile shortcut (from repo root):
make pipeline-inspect-log GOG_ID=1207664643

# Direct CLI (from pipeline/; --log-file defaults to data/match_log.sqlite3 relative to CWD):
cd pipeline && uv run gof-pipeline inspect-log 1207664643 --log-file ../data/match_log.sqlite3

# Filter by Steam App ID, placement, or run type, or emit JSON:
cd pipeline && uv run gof-pipeline inspect-log --steam-appid 292030 --log-file ../data/match_log.sqlite3
cd pipeline && uv run gof-pipeline inspect-log --placement steam_to_gog_potential --limit 10 --log-file ../data/match_log.sqlite3
cd pipeline && uv run gof-pipeline inspect-log --run-type recheck-matched --limit 10 --log-file ../data/match_log.sqlite3
cd pipeline && uv run gof-pipeline inspect-log 1207664643 --json --log-file ../data/match_log.sqlite3
```

**Supported `inspect-log` options:** `[GOG_ID]`, `--steam-appid INT`, `--placement STR` (`steam_to_gog`, `steam_to_gog_potential`, `unmatched_gog`, `excluded`), `--run-type STR`, `--log-file PATH` (defaults to `data/match_log.sqlite3` relative to CWD, so pass `--log-file ../data/match_log.sqlite3` when running from `pipeline/`), `--limit INT`, and `--json` / `--pretty`.
