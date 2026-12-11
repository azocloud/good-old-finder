# Data Contracts & Minimal-Cache Invariants

All pipeline outputs, caches, and extension assets under `data/` MUST conform to the schemas and privacy/non-redistribution invariants defined in this document.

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

## 1. `data/steam_to_gog.json` (Extension Static Asset)

Single static lookup file served to and bundled with the browser extension.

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
- `matches`: object keyed by Steam `app_id` string, sorted numerically (`int(appid)` ascending).
  - `gog_id`: string GOG product ID.
  - `url`: validated `https://www.gog.com/...` or `https://gog.com/...` store URL.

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

- Retry backoff intervals in days by `check_count` (1-indexed after each failed check):
  - `RETRY_BACKOFF_DAYS = [7, 7, 21, 42, 60]`
  - Check #1 fails -> retry in **7 days** (1 week)
  - Check #2 fails -> retry in **7 days** (1 week)
  - Check #3 fails -> retry in **21 days** (3 weeks)
  - Check #4 fails -> retry in **42 days** (6 weeks)
  - Check #5+ fails -> retry every **60 days** (2 months cap)

---

## 4. `data/gog_catalog_cache.json`

Minimal catalog index used for weekly incremental updates so previously processed GOG games do not need to be re-matched unless newly seen or due for retry.

```json
{
  "version": 1,
  "updated_at": "2026-12-11T12:00:00Z",
  "games": {
    "1207664643": {
      "gog_id": "1207664643",
      "title": "The Witcher 3: Wild Hunt",
      "url": "https://www.gog.com/en/game/the_witcher_3_wild_hunt",
      "first_seen_at": "2026-12-11T12:00:00Z",
      "last_seen_at": "2026-12-11T12:00:00Z",
      "status": "matched",
      "steam_appid": 292030,
      "match_score": 0.96
    }
  }
}
```

- `status`: `"matched" | "unmatched" | "excluded"`.
- `steam_appid`: `int | null`.
- `match_score`: `float | null`.
