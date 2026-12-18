# Data Contracts & Minimal-Cache Invariants

All pipeline outputs, caches, and extension assets under `data/` MUST conform to the schemas and privacy/non-redistribution invariants defined in this document.

> **Data License:** All committed JSON files under `data/` (`data/*.json`) are licensed under **Creative Commons Attribution 4.0 International (CC BY 4.0)** — see [../licenses/CC-BY-4.0.txt](../licenses/CC-BY-4.0.txt) and [licenses-and-data.md](./licenses-and-data.md).

## Strict No-Redistribution / Minimal-Cache Invariant

Committed JSON files under `data/` MUST NOT store full third-party game metadata.
Specifically, NO committed `data/*.json` file may ever contain any of the following fields:
- `description`, `short_description`, `detailed_description`, `about_the_game`, `lead`, `full`, `whats_cool_about_it`
- `price`, `price_overview`
- `screenshots`, `header_image`, `capsule_image`, `coverHorizontal`, `coverVertical`, `logo`, `galaxyBackgroundImage`, `images`
- `reviews`, `reviewsRating`, `reviewsCount`, `metacritic_score`, `estimated_owners`
- `developers`, `publishers`, `tags`, `genres`, `categories`

Full metadata is ONLY fetched transiently in memory from the official public GOG and Steam APIs during matching and is never persisted to disk.

---

## 1. `data/steam_to_gog.json` (Primary Extension Static Asset)

Single primary lookup file served to and bundled with the browser extension.

```json
{
  "version": 1,
  "generated_at": "2026-12-11T12:00:00Z",
  "matches": {
    "292030": {
      "gog_id": "1207664643",
      "url": "https://www.gog.com/en/game/the_witcher_3_wild_hunt"
    }
  }
}
```

- `version`: integer (`1`).
- `generated_at`: UTC ISO-8601 timestamp (`YYYY-MM-DDTHH:MM:SSZ`).
- `matches`: object keyed by Steam `app_id` string, sorted numerically (`int(appid)` ascending). When multiple GOG catalog entries map to the same Steam `app_id` (e.g., Standard vs. Deluxe/Ultimate editions), full-game entries outrank non-base artifacts (demos/upgrades/DLCs) and standard/base GOG editions receive a `+0.15` preference bonus over special/bundle editions while sole special editions remain linked normally.
  - `gog_id`: string GOG product ID.
  - `url`: validated `https://www.gog.com/...` or `https://gog.com/...` store URL.

---

## 1b. `data/steam_to_gog_potential.json` (Optional Potential Matches Asset)

Secondary static lookup file using the exact same minimal schema as `data/steam_to_gog.json`.

- Holds lower-confidence matches whose heuristic score was `< 0.20` (`> 0` Steam candidates evaluated) or borderline Band B matches (`0.35 <= noul < 0.55`) verified by the optional decision model (e.g., `hf/d3-mini` or `gemini/gemini-decision-2`).
- NEVER contains any Steam `app_id` already present in `data/steam_to_gog.json`.
- Excluded from default extension lookups unless the user opts in via the popup toggle ("Include potential matches").

---

## 2. `data/manual_overrides.json`

Human-curated corrections applied deterministically over automated matches.

```json
{
  "version": 1,
  "force_match": {
    "1207664643": {
      "steam_appid": 292030,
      "gog_url": "https://www.gog.com/en/game/the_witcher_3_wild_hunt",
      "reason": "Verified canonical release"
    }
  },
  "force_exclude_gog": {},
  "force_exclude_steam": {}
}
```

- `force_match`: keyed by `gog_id` string -> `{ "steam_appid": int, "gog_url": str, "reason": str }`. Takes precedence over auto-matcher and `unmatched_gog.json`.
- `force_exclude_gog`: keyed by `gog_id` string -> `{ "reason": str }`. Excludes a GOG ID from matching/output.
- `force_exclude_steam`: keyed by `steam_appid` string -> `{ "reason": str }`. Excludes a Steam App ID from matching/output.

---

## 3. `data/unmatched_gog.json`

Tracks GOG games that did not yet match a Steam game, using descending-importance retry backoff.

```json
{
  "version": 1,
  "updated_at": "2026-12-11T12:00:00Z",
  "entries": {
    "1234567890": {
      "gog_id": "1234567890",
      "title": "Example GOG Exclusive",
      "url": "https://www.gog.com/en/game/example_gog_exclusive",
      "first_checked_at": "2026-12-11T12:00:00Z",
      "last_checked_at": "2026-12-11T12:00:00Z",
      "check_count": 1,
      "next_check_at": "2026-12-18T12:00:00Z",
      "last_best_score": 0.42
    }
  }
}
```

- Dynamic probabilistic retry schedule (shifted exponential distribution capped at 50 weeks, written on every unmatched check during `seed`, `update`, `verify-pending`, and `demo`):
  - For 1-indexed `check_count` ($n$) after a failed check:
    $$\Delta t = \min\Big(50, 1 + \text{Exp}\big(\text{mean} = 2^{n - 1}\big)\Big) \quad \text{(weeks)}$$
  - Constants: `RETRY_MIN_WEEKS = 1.0`, `RETRY_MAX_WEEKS = 50.0`, `RETRY_GROWTH_BASE = 2.0`.
  - Every unmatched entry waits at least **1 week** and at most **50 weeks** (guaranteeing re-evaluation within a year while naturally spreading retries over time as `check_count` grows).
- Weekly priority-queue batch selection (`update --batch-size N` / `--retry-batch-size N`, default `100`):
  - `update` treats `--batch-size` as the **exact total budget** for the run (new GOG releases first, then topped up with remaining slots `batch_size - new_games` from `unmatched_gog.json`, never exceeding `batch_size` and always filling up to `batch_size` unless fewer total games are available).
  - Unmatched retries prioritize entries past the 6-day cooldown (`last_checked_at <= now - 6 days`) or explicitly already due (`next_check_at <= now`, e.g., queued by `sync-missing`) ordered by `next_check_at ASC`, and top up any still-unfilled slots from the remaining entries in `unmatched_gog.json` ordered by `next_check_at ASC` (excluding entries already processed in the same run).

---

## 4. `data/gog_catalog_cache.json`

Minimal catalog index used for weekly incremental updates so previously processed GOG games do not need to be re-matched unless newly seen or due for retry.

```json
{
  "version": 1,
  "updated_at": "2026-12-11T12:00:00Z",
  "sync_state": {
    "last_completed_seed_at": "2026-12-11T12:00:00Z",
    "last_completed_update_at": "2026-12-18T12:00:00Z",
    "in_progress_run": null
  },
  "games": {
    "1207664643": {
      "gog_id": "1207664643",
      "title": "The Witcher 3: Wild Hunt",
      "url": "https://www.gog.com/en/game/the_witcher_3_wild_hunt",
      "first_seen_at": "2026-12-11T12:00:00Z",
      "last_seen_at": "2026-12-11T12:00:00Z",
      "status": "matched",
      "steam_appid": 292030,
      "match_score": 0.96,
      "decision_verified": true,
      "decision_model": "auto_high_score",
      "decision_verified_at": "2026-12-11T12:00:00Z",
      "decision_confidence": 0.96
    }
  }
}
```

- `sync_state`: optional on read (defaults to empty state for backwards compatibility) and contains zero third-party metadata keys:
  - `last_completed_seed_at`: UTC ISO-8601 timestamp `str | null` of the most recent cleanly completed `seed` run.
  - `last_completed_update_at`: UTC ISO-8601 timestamp `str | null` of the most recent cleanly completed `update` run.
  - `in_progress_run`: `null` when idle, or `{ "run_type": "seed" | "update", "started_at": str, "catalog_page": int (>= 1), "catalog_done": bool }` recording the exact atomic resume cursor when a run is interrupted or truncated.
- `status`: `"matched" | "potential_match" | "unmatched" | "excluded"`.
- `steam_appid`: `int | null`.
- `match_score`: `float | null`.
- `decision_verified`: `bool` (default `false`). When `true`, weekly `--with-decision-model` runs skip re-verifying this entry.
- `decision_model`: `str | null` (e.g. `"vllm-sr/d3-mini"`, `"gemini/gemini-decision-2"`, `"auto_high_score"`, `"manual_override"`, `"no_candidates"`, `"low_score_skip"`, or `null`).
- `decision_verified_at`: UTC ISO-8601 timestamp `str | null`.
- `decision_confidence`: `float | null`.

---

## 5. Local-Only Match Audit Log (`<data_dir>/match_log.sqlite3`)

By default, `seed`, `update`, `verify-pending`, `recheck-matched`, `demo`, and `match-one` write a structured per-game audit trail to `<data_dir>/match_log.sqlite3` (or `<output_dir>/match_log.sqlite3` for `demo`; configurable via `--log-file PATH` or disabled with `--no-log-file`).

- **Never committed / local-only:** Excluded from Git via `data/match_log.sqlite3*` and `*.sqlite3*` (including WAL/SHM sidecar files) so it is never staged or redistributed.
- **SQLite WAL & $O(\log N)$ indexed lookups:** Opened in SQLite WAL mode (`PRAGMA journal_mode=WAL`) with indexes on `gog_id`, `steam_appid`, and `placement` for instant $O(\log N)$ lookup by GOG ID (via `gof-pipeline inspect-log`) without scanning the entire log file.
- **Strict pipeline-diagnostics-only invariant:** Passes the same runtime forbidden-key guard before serialization and stores **only** pipeline-generated diagnostics — **never** third-party descriptions, images, prices, reviews, tags, or developer/publisher lists:
  - Run & identity metadata: `logged_at` timestamp, `run_type` (`seed`, `update`, `verify-pending`, `recheck-matched`, `demo`, `match-one`), `gog_id`, `gog_title`, `gog_url`, `search_mode`, and per-game `duration_ms`.
  - Routing & outcome: `placement` (`steam_to_gog`, `steam_to_gog_potential`, `unmatched_gog`, `excluded`), `matched`, `match_tier`, `steam_appid`, `combined_score`, `decision_band` (`no_candidates`, `heuristic_only`, `auto_high_score`, `band_b_uncertain`, `band_c_low_score`, `band_c_skipped`), `decision_verified`, `decision_model`, `decision_confidence`, `manual_status`, `next_check_at`, `reason`, and `candidate_count`.
  - Structured diagnostics payload (`payload_json`): candidate shortlist, all **10** individual verifier scores and details per candidate (stored as `{name, score, available, details}` lists), selected verifiers, decision model verdict (`choice_key`, candidate `choice_probabilities`, `noul` confidence/probability, `images_sent` count, and `text_only_fallback` flag), `excluded_steam_candidates`, and `steam_details_missing`.
