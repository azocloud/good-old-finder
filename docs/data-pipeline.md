# Data Pipeline (`pipeline/`)

The Python `>=3.12` data pipeline (`good_old_finder`, managed with `uv`) builds and incrementally updates `data/steam_to_gog.json` by matching GOG catalog entries against Steam games using a multi-verifier confidence scorer.

---

## 1. Matching Workflow

### Stage 1: Candidate Retrieval
- **Initial Seeding (`seed`)**: Uses a local-only copy of `kolioaris/steam-games` (`all.parquet` via Polars or `all_appid_name.csv`). The `local_index` builds a minimal inverted token/trigram index and reranks with `rapidfuzz` using **only `appid` and `name`** to return the top-K (default 5) Steam candidates.
- **Weekly Incremental Update (`update`)**: Queries the live Steam public search API (`storesearch`, top 5) only for **newly seen GOG IDs** and **due entries** in `data/unmatched_gog.json`.

### Stage 2: Transient Detail Fetching
For the GOG game and its top-K Steam candidates, full details are fetched **transiently in memory** from official public APIs:
- **GOG Catalog API**: `https://catalog.gog.com/v1/catalog?limit=48&page={page}&productType=in:game,pack&order=desc:releaseDate`
- **GOG Product API**: `https://api.gog.com/products/{gog_id}?expand=description,screenshots` (resolving `{formatter}` in screenshot URLs to `ggvgm`)
- **Steam Store Search API**: `https://store.steampowered.com/api/storesearch/?term={query}&l=english&cc=US`
- **Steam App Details API**: `https://store.steampowered.com/api/appdetails?appids={appid}&l=english&cc=US`

All requests pass through a polite per-host rate limiter (Steam: `1.5s` min interval; GOG: `0.5s` min interval) with exponential backoff on HTTP `429`/`5xx` respecting `Retry-After`.

### Stage 3: Five-Verifier Weighted Scoring
Each candidate pair is evaluated by five independent verifiers:

| Verifier | Weight | Method |
|----------|--------|--------|
| **Title** | `0.35` | Normalizes trademarks (`™®©`), Roman numerals, and edition suffixes + `rapidfuzz` similarity |
| **Description** | `0.25` | Strips HTML with BeautifulSoup, removes stopwords, blends Jaccard & TF/bigram cosine similarity |
| **Release Date** | `0.15` | Parses dates (`"May 18, 2015"`, `"2016.05.12"`, `"2024"`, `"Q3 2025"`, ISO); prefers GOG original `releaseDate` over `storeReleaseDate` |
| **Metadata** | `0.15` | Fuzzy developer/publisher comparison + genre/tag overlap |
| **Images** | `0.10` | Downloads cover/header/first-2 screenshots; compares perceptual hashes (`phash` + `dhash` via Pillow + `imagehash`) across sizes; gracefully sets `available=False` on network failure or `--no-images` |

**Normalization & Acceptance Guards:**
- Weights are normalized across verifiers with `available=True`.
- Without the decision model, a match is accepted only when both `title.score >= 0.55` and `combined_score >= 0.72` (and rejected below `0.20`).

### Stage 4: Optional Decision 3.0 Final Verifier (`vllm-sr/d3-mini`)
When `--with-decision-model` is enabled, `decision_router.py` routes the top-5 scored Steam candidates by `best_score`:
- **`best_score > 0.95` (and matched)**: Accepted immediately as a primary match (`decision_model="auto_high_score"`, `decision_verified=True`) without calling `d3-mini`.
- **`0.20 <= best_score <= 0.95`** (or `> 0.95` rejected by title guard): Sends structured JSON context + up to 3 store images to `vllm-sr/d3-mini` (`model.system_one(...)`) with a `choice` question over the top-5 Steam candidates (plus `"none"`) and a `noul` confirmation question, selecting at most **one** Steam App ID. Confirmed matches write to `data/steam_to_gog.json`; rejections go to `data/unmatched_gog.json`.
- **`best_score < 0.20` (with `>= 1` Steam candidates)**: Invokes `d3-mini` (unless `--no-verify-low-score`) to verify no match was missed. Confirmed rescues write exclusively to `data/steam_to_gog_potential.json` (`status="potential_match"`), keeping `data/steam_to_gog.json` high-precision.

---

## 2. Weekly Incremental Caching & Descending Retry Backoff

To avoid wasteful re-crawling:
1. `data/gog_catalog_cache.json` tracks every seen GOG ID with its `status` (`"matched"`, `"potential_match"`, `"unmatched"`, `"excluded"`), `steam_appid`, `match_score`, and `decision_verified` (`bool`).
2. Entries already marked `decision_verified: true` are **never re-run** through `d3-mini` on future `--with-decision-model` runs. Entries previously added without `--with-decision-model` (`decision_verified: false`) are automatically backfilled on the next `update --with-decision-model` or `verify-pending` run.
3. Unmatched GOG games are recorded in `data/unmatched_gog.json` with `check_count` and `next_check_at`.
4. Retry intervals follow `RETRY_BACKOFF_DAYS = (7, 7, 21, 42, 60)`:
   - Check #1 fails → retry in **7 days**
   - Check #2 fails → retry in **7 days**
   - Check #3 fails → retry in **21 days**
   - Check #4 fails → retry in **42 days**
   - Check #5+ fails → retry every **60 days** (cap)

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

---

## 5. CLI Reference (`gof-pipeline`)

Run from `pipeline/` via `uv run gof-pipeline <subcommand>` (note: `--data-dir` defaults to `data` relative to the current working directory, so pass `--data-dir ../data` when running inside `pipeline/`):

- `demo [--limit 3] [--output-dir /tmp/gof-demo] [--offline] [--no-images] [--with-decision-model]` — Bounded live or offline smoke check.
- `seed --dataset PATH [--data-dir data] [--max-pages INT] [--limit INT] [--no-images] [--with-decision-model]` — Initial bulk match against a local `kolioaris/steam-games` dataset. *(Never run automatically without explicit intent.)*
- `update [--data-dir data] [--max-pages INT] [--limit INT] [--no-images] [--with-decision-model]` — Weekly incremental update for new GOG catalog entries, due unmatched retries, and (with `--with-decision-model`) unverified cache backfill.
- `verify-pending [--data-dir data] [--limit INT] [--no-images] [--decision-model-id ID]` — Run the Decision 3.0 verifier on cached games that have `decision_verified=false`.
- `apply-overrides [--data-dir data]` — Deterministically regenerate `steam_to_gog.json` and `steam_to_gog_potential.json` from `gog_catalog_cache.json` + `manual_overrides.json`.
- `match-one GOG_ID [--dataset PATH] [--no-images] [--with-decision-model]` — Match or inspect a single GOG product ID against Steam and print the verifier breakdown.

---

## 6. Development & Testing

```bash
cd pipeline
uv sync                  # base pipeline + tests
uv sync --extra decision-model   # optional: installs transformers/torch for vllm-sr/d3-mini
uv run pytest
uv run ruff check .
uv run mypy src
```
