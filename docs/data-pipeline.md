# Data Pipeline (`pipeline/`)

The Python `>=3.12` data pipeline (`good_old_finder`, managed with `uv`) builds and incrementally updates `data/steam_to_gog.json` by matching GOG catalog entries against Steam games using a 10-verifier confidence scorer and an optional pluggable decision model final verifier (`hf/d3-mini` local or REST API providers such as `gemini/gemini-decision-2`).

---

## 1. Matching Workflow

### Stage 1: Candidate Retrieval
- **Initial Seeding (`seed`)**: Uses a local-only copy of `kolioaris/steam-games` (`all.parquet` via Polars or `all_appid_name.csv`). The `local_index` builds a minimal inverted token/trigram index and reranks with `rapidfuzz` using **only `appid` and `name`** to return the top-K (default 5) Steam candidates.
- **Weekly Incremental Update (`update`)**: Queries the live Steam public search API (`storesearch`, top 5, with progressive edition/bundle/subtitle/GOG-slug fallback queries) up to an exact total `--batch-size` (alias `--retry-batch-size`, default `100`): newly seen GOG IDs first, topped up with the soonest entries from `data/unmatched_gog.json` (`next_check_at ASC`). Unmatched retries and `verify-pending` backfill hydrate transient GOG metadata from `catalog.gog.com` so all 10 verifiers remain active.
- **Periodic Matched-Game Recheck (`recheck-matched`)**: Pre-selects a score-weighted random batch (`--batch-size`, default `100`) of already matched games from `data/gog_catalog_cache.json` and re-verifies each game one by one against live GOG and Steam APIs (optionally with `--with-decision-model`).

### Stage 2: Transient Detail Fetching
For the GOG game and its top-K Steam candidates, full details are fetched **transiently in memory** from official public APIs:
- **GOG Catalog API**: `https://catalog.gog.com/v1/catalog?limit=48&page={page}&productType=in:game,pack&order=desc:storeReleaseDate`
- **GOG Product API**: `https://api.gog.com/products/{gog_id}?expand=description,screenshots` (resolving `{formatter}` in screenshot URLs to `ggvgm`)
- **Steam Store Search API**: `https://store.steampowered.com/api/storesearch/?term={query}&l=english&cc=US`
- **Steam App Details API**: `https://store.steampowered.com/api/appdetails?appids={appid}&l=english&cc=US`

All requests pass through a polite per-host rate limiter (Steam: `1.5s` min interval; GOG: `0.5s` min interval) with exponential backoff on HTTP `429`/`5xx` respecting `Retry-After`. Transient-only matching fields (`product_type`/`app_type`, `platforms`, `features`, `languages`/`supported_languages`, `base_price_usd`, `is_free`) are extracted strictly on in-memory models (`GogCatalogItem`, `GogFullDetails`, `SteamFullDetails`) and are never persisted to `data/*.json`.

### Stage 3: Ten-Verifier Weighted Scoring
Each candidate pair is evaluated by ten independent verifiers (`DEFAULT_WEIGHTS`, sum = `1.00`):

| Verifier | Name | Class (Module) | Weight | Method |
|----------|------|----------------|--------|--------|
| **Title** | `title` | `TitleVerifier` (`title.py`) | `0.26` | Normalizes trademarks (`™®©`), Roman numerals, and edition suffixes + `rapidfuzz` similarity |
| **Edition Guard** | `edition_guard` | `SeriesAndEditionVerifier` (`edition_guard.py`) | `0.12` | Checks DLC/soundtrack/demo mismatches, sequel Arabic/Roman numbers, and compatible edition markers; returns `available=False` for plain base games without signals |
| **Description** | `description` | `DescriptionVerifier` (`description.py`) | `0.18` | Strips HTML with BeautifulSoup, removes stopwords, blends Jaccard & TF/bigram cosine similarity |
| **Release Date** | `release_date` | `ReleaseDateVerifier` (`release_date.py`) | `0.10` | Parses dates (`"May 18, 2015"`, `"2016.05.12"`, `"2024"`, `"Q3 2025"`, ISO); prefers GOG original `releaseDate` over `storeReleaseDate` |
| **Metadata** | `metadata` | `MetadataVerifier` (`metadata.py`) | `0.10` | Fuzzy developer/publisher comparison + genre/tag overlap |
| **Images** | `images` | `ImageVerifier` (`images.py`) | `0.07` | Downloads cover/header/first-2 screenshots; compares perceptual hashes (`phash` + `dhash` via Pillow + `imagehash`) across sizes; gracefully sets `available=False` on network failure or `--no-images` |
| **Platforms** | `platforms` | `PlatformVerifier` (`platforms.py`) | `0.05` | Normalizes `windows`, `mac`, `linux` OS lists; blended `0.5 * jaccard + 0.5 * subset_containment` |
| **Features** | `features` | `FeatureVerifier` (`features.py`) | `0.05` | Maps GOG features & Steam categories to canonical buckets (`singleplayer`, `multiplayer`, `coop`, `controller`, `achievements`, `cloud_saves`, `leaderboards`, `vr`, `split_screen`) |
| **Languages** | `languages` | `LanguageVerifier` (`languages.py`) | `0.04` | Normalizes GOG languages vs HTML-stripped Steam `supported_languages` (`0.5 * jaccard + 0.5 * overlap`) |
| **Price** | `price` | `PriceAndFreeVerifier` (`price.py`) | `0.03` | Compares `is_free` flags and transient USD base-price ratios (`min / max`) |

**Normalization & Acceptance Guards:**
- Weights are normalized across verifiers with `available=True`.
- **Hard Sequel / Edition / Content-Type Guard:** If `edition_guard` is `available=True` and `edition_guard.score < 0.25`, `MatchScorer` forces `matched = False` with `reason="edition/sequel/content-type mismatch"` (preventing sequel mismatches such as *Witcher 2* vs *Witcher 3* or soundtrack/DLC false positives). Plain base games return `available=False` so unrelated pairs are never artificially inflated above `0.20`.
- Without the decision model, a match is accepted only when `edition_guard` passes, `title.score >= 0.55`, and `combined_score >= 0.72` (and rejected below `0.20`).

### Stage 4: Optional Decision Model Final Verifier (`<provider>/<model>`)
When `--with-decision-model` is enabled, `decision_router.py` routes the top-5 scored Steam candidates by `best_score`:
- **`best_score > 0.95` (and matched)**: Accepted immediately as a primary match (`decision_model="auto_high_score"`, `decision_verified=True`) without calling the decision model.
- **`0.20 <= best_score <= 0.95`** (or `> 0.95` rejected by title/edition guard): Sends structured JSON context + up to **6** labeled store images (1 GOG cover/screenshot + up to 5 Steam candidate headers/screenshots) to the selected decision model with a `choice` question over the top-5 Steam candidates (plus `"none"`) and a `noul` (yes/no) confirmation question, selecting at most **one** Steam App ID.
  - Confirmed matches (`noul >= 0.55`, configurable via `--decision-threshold`) write to `data/steam_to_gog.json`.
  - Borderline candidates (`0.35 <= noul < 0.55` with a non-`"none"` choice) write to `data/steam_to_gog_potential.json`.
  - Rejections go to `data/unmatched_gog.json`.
- **`best_score < 0.20` (with `>= 1` Steam candidates)**: Invokes the decision model (unless `--no-verify-low-score`) to verify no match was missed. Confirmed rescues write exclusively to `data/steam_to_gog_potential.json` (`status="potential_match"`), keeping `data/steam_to_gog.json` high-precision.

#### Supported Providers (`--decision-model <provider>/<model>`)

Select the decision model with `--decision-model` (alias `--decision-model-id`, default `hf/d3-mini`). The prefix before `/` selects the provider backend from the extensible registry (`decision_providers.py`, `register_decision_provider(...)`):

| Provider Prefix | Backend | Example Model Specifiers | Credentials / Hardware |
|-----------------|---------|--------------------------|------------------------|
| `hf` *(default)* | Local HuggingFace Transformers (`D3DecisionVerifier`) | `hf/d3-mini` *(default, resolves to `vllm-sr/d3-mini`)*, `hf/vllm-sr/d3-mini`, `hf/<org>/<repo>` | Offline local inference; CPU default, opt-in ROCm/CUDA GPU (`--use-gpu` / `--decision-device`) |
| `gemini` | Google Gemini Decisions API via official `google-genai>=3.2.0` SDK on `v1beta` (`GeminiDecisionVerifier`) | `gemini/gemini-decision-2`, `gemini/gemini-decision-1` | `GEMINI_API_KEY` env var (fallback `GOOGLE_API_KEY`, or `--decision-api-key`) |

Legacy unprefixed aliases (`d3-mini`, `vllm-sr/d3-mini`) remain supported and resolve to `hf/d3-mini`.

**Local HuggingFace (`hf`) — CPU Default & Opt-In AMD ROCm / CUDA GPU Execution:**
- **CPU is strictly the default:** `D3DecisionVerifier` defaults to `use_gpu=False, device=None`, resolving to `DeviceSelection(device="cpu", backend="cpu", device_name=None)` and explicitly passing `device="cpu"` to `AutoModel.from_pretrained(...)` (avoiding `vllm-sr/d3-mini`'s silent `cuda:0` default when `device=None`).
- **Opt-in GPU flags:** Pass `--use-gpu` (or `--decision-device <DEVICE>`) to run on a GPU. Supported aliases: `gpu`, `rocm`, `hip`, `cuda` → `cuda:0`; `rocm:N`, `hip:N`, `cuda:N` → `cuda:N`; `cpu` → `cpu`.
- **AMD ROCm support:** PyTorch ROCm exposes AMD GPUs through HIP via `torch.cuda.*` and sets `torch.version.hip`. When `--use-gpu` or a GPU device is requested without a visible ROCm/CUDA GPU, `resolve_decision_device()` raises an actionable `RuntimeError` instructing AMD GPU users to run `make setup-decision-model-rocm` (or omit `--use-gpu` for CPU).
- **Environment inspection:** Run `uv run gof-pipeline gpu-info` (or `make pipeline-gpu-info`) to check `torch_installed`, `transformers_installed`, `flash_linear_attention_installed`, `gpu_available`, `backend`, `hip_version`, `cuda_version`, `triton_ok`, `triton_issue`, `device_count`, and `devices` without downloading model weights. On `rocm` backends, `check_triton_health("rocm")` also verifies before loading model weights that PyPI `triton` and `triton-rocm` are not both installed in the same environment, and `decision-model-rocm` installs `flash-linear-attention` for GPU Triton `chunk_gated_delta_rule` acceleration.

**REST API Providers (`gemini`) — Free-Tier Rate Limits (RPM / TPM / RPD):**
- `GeminiDecisionVerifier` uses the official `google-genai` SDK (`client.decisions.create(...)` on `v1beta`), validates and encodes up to 6 inline images via Pillow at `resolution="low"` (falling back to text-only on image/media errors), retries transient HTTP `429`/`5xx` responses with exponential backoff, and handles content safety blocks gracefully.
- To stay safely inside free-tier limits, `DecisionRateLimiter` (`decision_rate_limiter.py`) enforces three configurable ceilings (defaults for `gemini` match Gemini Decision 2's Free Tier; pass `0` to disable any individual cap):
  - `--decision-rpm` (default `200`): sliding 60-second window on outbound requests per minute.
  - `--decision-tpm` (default `50000`): sliding 60-second window tracked from actual `usage.total_tokens` returned in API responses (no unreliable pre-estimation required).
  - `--decision-rpd` (default `10000`): per-run request ceiling (each run starts at `0` independently and will never send more than `--decision-rpd` requests). When reached, `DecisionQuotaExhaustedError` stops the run cleanly, flushes atomic checkpoints, preserves `sync_state.in_progress_run`, and reports `quota_exhausted=True` so the next run resumes seamlessly.

#### Conceptual Decision Model Input Payload

The JSON below represents the **logical input handed to any decision model** when a game enters Band B (`0.20..0.95`) or Band C (`< 0.20`). It is provider-agnostic — each provider adapter translates this structure into its native wire format (e.g., `model.system_one(state=..., questions=..., images=...)` for `hf`, or `client.decisions.create(model=..., input=[text/image blocks], questions=...)` with `true_description`/`false_description` for `gemini`). Image payloads are represented as empty string (`""`) placeholders below:

```json
{
  "state": {
    "gog_game": {
      "gog_id": "1207664643",
      "title": "The Witcher 3: Wild Hunt - Complete Edition",
      "url": "https://www.gog.com/en/game/the_witcher_3_wild_hunt",
      "release_date": "2015-05-18",
      "developers": ["CD PROJEKT RED"],
      "publishers": ["CD PROJEKT RED"],
      "genres": ["RPG", "Adventure"],
      "tags": ["Open World", "Fantasy", "Story Rich"],
      "description": "Play as Geralt of Rivia, a monster slayer for hire in a war-torn world..."
    },
    "steam_candidates": [
      {
        "option_key": "app_292030",
        "appid": 292030,
        "name": "The Witcher 3: Wild Hunt",
        "release_date": "May 18, 2015",
        "developers": ["CD PROJEKT RED"],
        "publishers": ["CD PROJEKT RED"],
        "genres": ["RPG"],
        "description": "You are Geralt of Rivia, mercenary monster slayer in a war-torn world...",
        "heuristic_combined_score": 0.7638,
        "verifier_scores": {
          "title": 1.0,
          "edition_guard": 1.0,
          "description": 0.62,
          "release_date": 0.98,
          "images": 0.9792,
          "platforms": 1.0,
          "languages": 0.7444
        }
      },
      {
        "option_key": "app_1229320",
        "appid": 1229320,
        "name": "The Witcher 3: Wild Hunt - Soundtrack",
        "release_date": "Feb 10, 2020",
        "developers": ["CD PROJEKT RED"],
        "publishers": ["CD PROJEKT RED"],
        "genres": [],
        "description": "Original game soundtrack...",
        "heuristic_combined_score": 0.4364,
        "verifier_scores": {
          "title": 0.8571,
          "edition_guard": 0.0,
          "release_date": 0.0266,
          "images": 0.9792,
          "platforms": 0.6667
        }
      }
    ],
    "attached_images": [
      {
        "image_number": 1,
        "entity": "gog_game",
        "title": "The Witcher 3: Wild Hunt - Complete Edition"
      },
      {
        "image_number": 2,
        "entity": "steam_candidate",
        "option_key": "app_292030",
        "name": "The Witcher 3: Wild Hunt"
      },
      {
        "image_number": 3,
        "entity": "steam_candidate",
        "option_key": "app_1229320",
        "name": "The Witcher 3: Wild Hunt - Soundtrack"
      }
    ]
  },
  "images": [
    "",
    "",
    ""
  ],
  "questions": {
    "best_candidate": {
      "type": "choice",
      "instructions": "Select the single Steam candidate that is the same video game as the GOG game, or 'none' if none of the candidates is the same game. Full-game editions or bundles on GOG (such as Deluxe, Digital Deluxe, Complete, Ultimate, GOTY, Gold, Platinum, Definitive, Enhanced, or Anthology editions that include the base game) SHOULD match the corresponding base game's Steam AppID, because Steam sells those editions as store bundles on the base game page rather than separate AppIDs. Standalone DLCs, supporter/upgrade packs, skin/item packs, demos, soundtracks, artbooks, and sequels MUST be rejected ('none'). When `attached_images` are provided, use them to compare cover/header/screenshot artwork carefully even when aspect ratios or screenshot orders differ.",
      "criteria": {
        "none": "None of the Steam candidates is the same video game as the GOG game.",
        "app_292030": "Steam AppID 292030: The Witcher 3: Wild Hunt (heuristic score 0.76)",
        "app_1229320": "Steam AppID 1229320: The Witcher 3: Wild Hunt - Soundtrack (heuristic score 0.44)"
      }
    },
    "is_match": {
      "type": "noul",
      "instructions": "Is the best matching Steam candidate genuinely the same video game as the GOG game? Full-game editions or bundles on GOG (Deluxe, Digital Deluxe, Complete, Ultimate, GOTY, Gold, Platinum, Definitive, Enhanced, Anthology) count as a match to the Steam base game AppID, whereas standalone DLCs, upgrade/skin/item packs, demos, soundtracks, artbooks, sequels, or unrelated games do NOT. When `attached_images` are provided, verify visual artwork consistency even across different aspect ratios or screenshot orders.",
      "criteria": {
        "true": "Yes, the selected Steam candidate is genuinely the same video game.",
        "false": "No, none of the Steam candidates is the same video game as the GOG game."
      }
    }
  }
}
```

> **Notes:**
> - `description` fields are HTML-stripped and truncated to `800` characters (`DEFAULT_MAX_DESCRIPTION_CHARS`), and GOG `tags` are capped at the first `10`.
> - Only verifiers with `available=True` are included in `verifier_scores`.
> - When `--no-images` is passed (or when no images can be loaded / image context falls back to text-only), `attached_images` and `images` are omitted.
> - None of this transient payload is ever written to committed `data/*.json` files or `match_log.sqlite3`.

---

## 2. Weekly Incremental Caching, Early-Stop & Resumability

To avoid wasteful re-crawling and ensure long runs survive interruptions without redoing completed work:
1. `data/gog_catalog_cache.json` tracks every seen GOG ID with its `status` (`"matched"`, `"potential_match"`, `"unmatched"`, `"excluded"`), `steam_appid`, `match_score`, `first_seen_at`, `last_seen_at`, and `decision_verified` (`bool`).
2. Entries already marked `decision_verified: true` are **never re-run** through the decision model on future `--with-decision-model` runs. Entries previously added without `--with-decision-model` (`decision_verified: false`) are automatically backfilled on the next `update --with-decision-model` or `verify-pending` run.
3. Unmatched GOG games are recorded in `data/unmatched_gog.json` with `check_count`, `last_checked_at`, and `next_check_at`.
4. **Probabilistic Retry Scheduling (Write-Time):** Whenever a game finishes unmatched (during `seed`, `update`, `verify-pending`, or `demo`), `next_check_at` is sampled from a shifted exponential distribution capped at 50 weeks:
   - $\Delta t = \min\big(50, 1 + \text{Exp}(\text{mean} = 2^{n - 1})\big)$ weeks, where $n$ is `check_count` (`RETRY_MIN_WEEKS = 1.0`, `RETRY_MAX_WEEKS = 50.0`, `RETRY_GROWTH_BASE = 2.0`).
   - Spreads retries organically across the year while guaranteeing every unmatched entry is re-checked within 50 weeks and progressively less often as `check_count` grows.
5. **Exact Total Batch Filling (Read-Time):** During `update`, `--batch-size` (alias `--retry-batch-size`, default `100`; `0` skips processing) acts as the exact total game budget for the run:
   - New GOG catalog entries are processed first (stopping if `batch_size` is reached and saving `in_progress_run` so the next run picks up remaining new games).
   - Remaining slots (`batch_size - new_games_processed`) are filled from `unmatched_gog.json` via `select_unmatched_retry_batch(..., fill_beyond_cooldown=True)` ordered by `next_check_at ASC` (prioritizing overdue and `>= 6`-day-old entries first, then topping up from the remaining soonest entries if needed so the full batch size is always fulfilled whenever enough unmatched entries exist, without double-checking any game within the same run).
   - If `--with-decision-model` is set and slots still remain after new games + unmatched retries, unverified cache backfill uses up to the remaining slots.

### Score-Weighted Recheck of Existing Matched Games (`recheck-matched`)

Because `update` only checks new GOG releases and unmatched retries, `recheck-matched` periodically audits already matched games in `data/gog_catalog_cache.json` against fresh live GOG & Steam API data (with optional `--with-decision-model`):

- **Eligibility Filters:**
  - Selects cached entries with `status == "matched"` (add `--include-potential` to also include `potential_match` entries), skipping human-pinned `manual_overrides.json` entries (`force_match` / `force_exclude_gog`).
  - Filters by cached `match_score` range `[--min-score, --max-score]` (default **`[0.00, 0.95]`**, covering all non-auto-accept matches below `AUTO_ACCEPT_SCORE = 0.95`; pass `--max-score 1.0` to include auto-accepted scores too).
  - Supports `--exclude-decision-model` (repeatable or comma-separated, e.g. `--exclude-decision-model gemini/gemini-decision-2 --exclude-decision-model hf/d3-mini`) to skip entries already verified (`decision_verified: true`) by specific models. Aliases resolve to canonical stored names (`hf/d3-mini` and `d3-mini` both match cached `vllm-sr/d3-mini`), and sentinel values like `auto_high_score` are also supported.
- **Inverse-Score Weight Function (`storage/recheck_sampler.py`):**
  - Each eligible entry receives a strictly positive sampling weight based solely on its cached `match_score`:
    $$w(s) = (1 - \operatorname{clamp}(s, 0, 1) + 0.01)^p \quad (\text{default } p = 3.0\text{ via }\texttt{--weight-power})$$
  - Lower-confidence matches have dramatically higher selection probability than near-`0.95` matches (e.g., at $p=3.0$, a `0.50` match is ~100x more likely to be picked than a `0.90` match and ~600x more likely than a `0.95` match; `--weight-power 0.0` samples uniformly).
- **Position-Independent Pre-Selection (Efraimidis–Spirakis Sampling Without Replacement):**
  - Before making any API call, every eligible game across the entire `gog_catalog_cache.json` draws an independent exponential priority key $E_i = -\ln(U_i) / w(s_i)$ with $U_i \sim \text{Uniform}(0, 1]$.
  - Taking the `batch_size` smallest keys is mathematically identical to sequential weighted sampling without replacement and guarantees **zero positional bias** — entries near the end of the cache have the exact same selection probability as identical-score entries at the start.
- **Sequential Live Verification & Safe State:**
  - Each pre-selected game is hydrated from `catalog.gog.com` (restoring transient `developers`, `publishers`, `genres`, `tags`, original `releaseDate`, `features`, and `price` so all 10 verifiers remain active) and re-checked 1 by 1 via live GOG product details + multi-query Steam `storesearch` (with edition/bundle/subtitle/GOG-slug fallbacks) + `appdetails`, while also evaluating the previously matched `steam_appid` head-to-head alongside any newly discovered Steam candidates.
  - Checkpoints atomically after every finished game (`--checkpoint-every 1`), writes `match_log.sqlite3` audit entries (`run_type="recheck-matched"`), handles `Ctrl+C`/`SIGTERM`/API-quota (`--decision-rpd`) stops cleanly, and leaves `sync_state.in_progress_run` untouched so interrupted `seed`/`update` runs remain resumable.

### Weekly `update` Watermark Early-Stop
`update` scans the GOG catalog ordered by GOG store addition date newest-first (`desc:storeReleaseDate`, rather than original historical `releaseDate`, so newly added classic games and bundles with `releaseDate: null` appear at the top of page 1 instead of behind upcoming placeholders) and never re-downloads the entire catalog once caught up:
- Each GOG catalog entry checks whether its `first_seen_at` timestamp predates `in_progress_run.started_at` (ignoring games already processed earlier within the **same** interrupted run).
- When `max_pages` is unset, scanning stops immediately (`reached_watermark = True`) as soon as it sees **`known_streak_stop = 3` consecutive prior-known GOG games** (or finishes a page containing zero new games and at least one prior-known game).
- Once the watermark or final page is reached, `in_progress_run.catalog_done` is set to `true` and saved so any subsequent resume jumps straight to due unmatched retries and `--with-decision-model` backfill without re-scanning catalog pages.

### Per-Game Atomic Checkpointing, Signal Handling & `--resume` / `--fresh`
- **Atomic Checkpointing (`--checkpoint-every`, default `1`):** `PipelineOrchestrator` flushes `gog_catalog_cache.json`, `unmatched_gog.json`, `steam_to_gog.json`, and `steam_to_gog_potential.json` atomically after every `N` finished games (`_maybe_checkpoint`) and at page boundaries across `seed`, `update`, and `verify-pending`.
- **Safe `Ctrl+C` / `SIGTERM` Interruption:** `cli.py` converts `SIGTERM` to `KeyboardInterrupt`, while `try ... finally` blocks inside `seed()`, `update()`, and `verify_pending()` atomically flush every completed game and the current `sync_state` before printing resume instructions and exiting with code **`130`**.
- **Exact Page Cursor (`sync_state`):** `data/gog_catalog_cache.json` persists `sync_state` (`last_completed_seed_at`, `last_completed_update_at`, and `in_progress_run` containing `run_type`, `started_at`, `catalog_page`, `catalog_done`). See [data-contracts.md](./data-contracts.md).
- **`--resume` (Default) vs. `--fresh`:** By default (`--resume`), `seed` and `update` resume directly at `in_progress_run.catalog_page` (never re-fetching pages `1 .. catalog_page - 1`) and skip already-completed GOG IDs. Pass `--fresh` to discard `in_progress_run` and start from page `1`. `in_progress_run` is cleared (`null`) only when a full run finishes cleanly without interruption or `limit`/`max_pages` truncation. `verify-pending` automatically skips entries with `decision_verified=true` when re-run.

For a complete step-by-step runbook covering initial seeding (`data/all.parquet`), weekly updates (with and without GPU), and crash/stop recovery, see [operations-guide.md](./operations-guide.md).

---

## 3. Manual Overrides

`data/manual_overrides.json` applies deterministic human-curated corrections on top of automated matches:
- `force_match` (keyed by `gog_id`): forces a specific `steam_appid` and `gog_url` with a `reason`. Overrides both automated matches and `unmatched_gog.json`.
- `force_exclude_gog` (keyed by `gog_id`): removes a GOG game from matching/output.
- `force_exclude_steam` (keyed by `steam_appid`): prevents a Steam App ID from appearing in `steam_to_gog.json`.

Apply overrides without making any network requests via `gof-pipeline apply-overrides` (or `make pipeline-overrides`).

---

## 4. Storage Safety & Minimal-Cache Guard

Every write to `data/*.json` uses atomic file replacement and passes through a **runtime forbidden-key guard** that raises an error if any full-metadata field (`description`, `price_overview`, `screenshots`, `reviews`, `developers`, `tags`, etc.) appears anywhere in the serialized payload. See [data-contracts.md](./data-contracts.md).

### Local-Only SQLite Match Audit Log (`match_log.sqlite3`)

By default, `seed`, `update`, `verify-pending`, `recheck-matched`, `demo`, and `match-one` append structured per-game diagnostics to `<data_dir>/match_log.sqlite3` (`<output_dir>/match_log.sqlite3` for `demo`). Pass `--log-file PATH` to override the path or `--no-log-file` to disable audit logging.

- **Local-only & gitignored:** Excluded via `data/match_log.sqlite3*` and `*.sqlite3*` so it is never committed.
- **SQLite WAL & $O(\log N)$ lookup:** Uses SQLite WAL mode with indexes on `gog_id`, `steam_appid`, and `placement` for instant $O(\log N)$ lookup by GOG ID without reading the whole log file.
- **Pipeline-generated diagnostics only:** Passes the runtime forbidden-key guard (no third-party descriptions, images, prices, reviews, etc.) and records: candidate shortlist, all 10 individual verifier scores/details per candidate, combined scores, decision model verdict (`choice_key`, candidate probabilities, `noul` confidence, image count / text-only fallback), exact `decision_band`, `placement` (`steam_to_gog`, `steam_to_gog_potential`, `unmatched_gog`, `excluded`), timestamps, `next_check_at`, and per-game duration (`duration_ms`).

---

## 5. CLI Reference (`gof-pipeline`)

Run from `pipeline/` via `uv run gof-pipeline <subcommand>` (note: `--data-dir` and `inspect-log`'s `--log-file` default to `data` and `data/match_log.sqlite3` relative to the current working directory, so pass `--data-dir ../data` / `--log-file ../data/match_log.sqlite3` when running inside `pipeline/`):

Shared decision model options accepted by `demo`, `seed`, `update`, `verify-pending` (always enabled), `recheck-matched`, and `match-one`:
- `--decision-model SPEC` (alias `--decision-model-id`, default `hf/d3-mini`) — `<provider>/<model>` specifier (e.g., `hf/d3-mini`, `hf/vllm-sr/d3-mini`, `gemini/gemini-decision-2`).
- `--decision-threshold FLOAT` (default `0.55`) — Minimum `noul` probability to accept a primary match.
- `--verify-low-score / --no-verify-low-score` (default enabled) — Also query the decision model on `< 0.20` heuristic scores to populate `steam_to_gog_potential.json`.
- `--use-gpu / --no-use-gpu` and `--decision-device DEVICE` — Local `hf` provider GPU execution options (CPU default).
- `--decision-rpm INT`, `--decision-tpm INT`, `--decision-rpd INT` — REST API rate-limit ceilings (Gemini defaults: `200`, `50000`, `10000`; `0` disables a cap).
- `--decision-api-key STR` — Optional API key override for REST providers (prefer `GEMINI_API_KEY` / `GOOGLE_API_KEY` env vars).

Commands:
- `demo [--limit 3] [--output-dir /tmp/gof-demo] [--offline] [--no-images] [--with-decision-model] [DECISION OPTIONS] [--log-file PATH] [--no-log-file] [-v|--verbose] [-q|--quiet]` — Bounded live or offline smoke check (defaults match audit log to `<output_dir>/match_log.sqlite3`).
- `seed --dataset PATH [--data-dir data] [--max-pages INT] [--limit INT] [--no-images] [--with-decision-model] [DECISION OPTIONS] [--checkpoint-every INT] [--resume|--fresh] [--log-file PATH] [--no-log-file] [-v|--verbose] [-q|--quiet]` — Initial bulk match against a local `kolioaris/steam-games` dataset. Checkpoints every `N` games (`--checkpoint-every`, default `1`) and resumes from `sync_state.in_progress_run` by default (`--resume`; pass `--fresh` to restart from page `1`). *(Never run automatically without explicit intent.)*
- `update [--data-dir data] [--max-pages INT] [--limit INT] [--batch-size|--retry-batch-size INT] [--no-images] [--with-decision-model] [DECISION OPTIONS] [--checkpoint-every INT] [--resume|--fresh] [--log-file PATH] [--no-log-file] [-v|--verbose] [-q|--quiet]` — Weekly incremental update filling an exact total batch (default `100`): newly released GOG catalog entries first (`desc:storeReleaseDate`, stopping early at `known_streak_stop=3` prior-known games), then topped up with the soonest `unmatched_gog.json` retries (`next_check_at ASC`), and (with `--with-decision-model`) unverified cache backfill if slots remain. Resumes from `sync_state.in_progress_run` by default (`--resume`; pass `--fresh` to restart).
- `verify-pending [--data-dir data] [--limit INT] [--no-images] [DECISION OPTIONS] [--checkpoint-every INT] [--log-file PATH] [--no-log-file] [-v|--verbose] [-q|--quiet]` — Run the selected decision model verifier on cached games that have `decision_verified=false`, checkpointing every `N` games (default `1`).
- `recheck-matched [--data-dir data] [--batch-size INT] [--min-score FLOAT] [--max-score FLOAT] [--exclude-decision-model STR ...] [--include-potential|--no-include-potential] [--weight-power FLOAT] [--seed INT] [--no-images] [--with-decision-model] [DECISION OPTIONS] [--checkpoint-every INT] [--log-file PATH] [--no-log-file] [-v|--verbose] [-q|--quiet]` — Pre-select a position-independent, inverse-score weighted random batch of already matched cached games (default `--batch-size 100`, score range `[0.0, 0.95]`, weight power `3.0`) and re-verify each one against live GOG & Steam APIs (with optional decision model and per-game atomic checkpointing).
- `sync-missing [--data-dir data] [--max-pages INT] [-v|--verbose] [-q|--quiet]` — Audit GOG catalog index pages (`catalog.gog.com` only) and queue any GOG IDs absent from `gog_catalog_cache.json`, `unmatched_gog.json`, and `manual_overrides.json` into `unmatched_gog.json` (`check_count=1`, immediately due) for the next `update` run, leaving `gog_catalog_cache.json` and `sync_state.in_progress_run` untouched. Also available via `make pipeline-sync-missing`.
- `apply-overrides [--data-dir data] [-v|--verbose] [-q|--quiet]` — Deterministically regenerate `steam_to_gog.json` and `steam_to_gog_potential.json` from `gog_catalog_cache.json` + `manual_overrides.json`.
- `match-one GOG_ID [--dataset PATH] [--no-images] [--with-decision-model] [DECISION OPTIONS] [--log-file PATH] [--no-log-file] [-v|--verbose] [-q|--quiet]` — Match or inspect a single GOG product ID against Steam and print the verifier breakdown.
- `inspect-log [GOG_ID] [--steam-appid INT] [--placement STR] [--run-type STR] [--log-file PATH] [--limit INT] [--json|--pretty]` — Query `<data_dir>/match_log.sqlite3` using indexed lookups (`O(log N)` by `GOG_ID`, `--steam-appid`, or `--placement` in `steam_to_gog`, `steam_to_gog_potential`, `unmatched_gog`, `excluded`; also filterable by `--run-type` and `--limit`). Defaults `--log-file` to `data/match_log.sqlite3` relative to CWD (pass `--log-file ../data/match_log.sqlite3` from `pipeline/`, or use `make pipeline-inspect-log GOG_ID=<id>` from the repo root).
- `gpu-info` — Print PyTorch/Transformers availability, ROCm HIP vs CUDA backend, and visible GPU device names (zero model downloads).

All pipeline commands print live Rich progress bars (on interactive terminals) and step-by-step per-game match logs by default (`--verbose` / `-v` adds candidate shortlists, verifier breakdowns, and checkpoint notices; `--quiet` / `-q` suppresses intermediate logs for cron jobs). Interrupting `seed`, `update`, `verify-pending`, `recheck-matched`, or `sync-missing` with `Ctrl+C` or `SIGTERM` flushes the latest atomic checkpoint, prints how to resume/continue, and exits with status `130`.

---

## 6. Development & Testing

```bash
cd pipeline
uv sync                               # base pipeline + tests
uv sync --extra decision-model        # optional: transformers/torch for vllm-sr/d3-mini (CPU/CUDA)
# Optional AMD ROCm GPU PyTorch/Triton wheels (mutually exclusive with `decision-model`, or run `make setup-decision-model-rocm`):
# uv sync --extra decision-model-rocm --reinstall-package triton-rocm
uv run gof-pipeline gpu-info
uv run pytest
uv run ruff check .
uv run mypy src
```
