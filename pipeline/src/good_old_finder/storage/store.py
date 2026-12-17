"""Atomic JSON persistence, retry backoff, override merging, and minimal-cache guards."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from good_old_finder.models import (
    GogCatalogCacheData,
    ManualOverridesData,
    SteamToGogData,
    SteamToGogEntry,
    UnmatchedGogData,
    parse_iso_utc,
    utc_now_iso,
)
from good_old_finder.storage.retry_schedule import (
    DEFAULT_RETRY_BATCH_SIZE,
    RETRY_GROWTH_BASE,
    RETRY_MAX_WEEKS,
    RETRY_MIN_COOLDOWN_DAYS,
    RETRY_MIN_WEEKS,
    compute_next_check_at,
    sample_retry_wait_weeks,
    select_unmatched_retry_batch,
)

FORBIDDEN_PERSISTENCE_KEYS: frozenset[str] = frozenset(
    {
        "description",
        "short_description",
        "detailed_description",
        "about_the_game",
        "lead",
        "full",
        "whats_cool_about_it",
        "price",
        "price_overview",
        "screenshots",
        "header_image",
        "capsule_image",
        "coverHorizontal",
        "coverVertical",
        "logo",
        "galaxyBackgroundImage",
        "images",
        "reviews",
        "reviewsRating",
        "reviewsCount",
        "metacritic_score",
        "estimated_owners",
        "developers",
        "publishers",
        "tags",
        "genres",
        "categories",
    }
)

class ForbiddenMetadataError(ValueError):
    """Raised when serialized data/*.json contains forbidden third-party metadata keys."""


_NON_BASE_TITLE_RE = re.compile(
    r"\b("
    r"demo|prologue|playtest|trial|beta|upgrade|soundtrack|ost|artbook|"
    r"season\s+pass|dlcs?|expansion|item\s+set|skin\s+pack|skins"
    r")\b",
    re.IGNORECASE,
)
_SPECIAL_EDITION_TITLE_RE = re.compile(
    r"(?:\+|\b("
    r"deluxe|ultimate|complete|goty|game\s+of\s+the\s+year|gold|platinum|"
    r"definitive|enhanced|anniversary|collector'?s|special|premium|starter|"
    r"royal|anthology|trilogy|collection|bundle|pack|edition|supporter|director'?s\s+cut"
    r")\b)",
    re.IGNORECASE,
)
BASE_EDITION_COLLISION_BONUS: float = 0.15


def _steam_collision_rank(title: str, score: float) -> tuple[int, float, float]:
    """Rank colliding GOG entries mapped to the same Steam AppID.

    1. Non-base artifacts (demos, upgrades, DLCs, soundtracks, artbooks) always lose to
       full-game releases.
    2. Among full-game releases, standard/base GOG editions get a +0.15 effective score
       bonus over special/bundle editions (Deluxe, Ultimate, Complete, GOTY, etc.), so
       Steam links to the standard GOG edition when both exist while still allowing a
       much higher-scoring special edition (e.g. a distinct remake) or sole edition to win.
    """
    if _NON_BASE_TITLE_RE.search(title):
        return (0, score, score)
    is_special = bool(_SPECIAL_EDITION_TITLE_RE.search(title))
    effective_score = score if is_special else (score + BASE_EDITION_COLLISION_BONUS)
    return (1, effective_score, score)


def assert_no_forbidden_keys(payload: Any, path: str = "$") -> None:
    """Recursively ensure no forbidden full-metadata keys appear in persisted JSON."""
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key in FORBIDDEN_PERSISTENCE_KEYS:
                raise ForbiddenMetadataError(
                    f"Forbidden metadata key {key!r} detected at {path}.{key}"
                )
            assert_no_forbidden_keys(value, f"{path}.{key}")
    elif isinstance(payload, list):
        for idx, item in enumerate(payload):
            assert_no_forbidden_keys(item, f"{path}[{idx}]")


__all__ = [
    "DEFAULT_RETRY_BATCH_SIZE",
    "DataStore",
    "FORBIDDEN_PERSISTENCE_KEYS",
    "ForbiddenMetadataError",
    "RETRY_GROWTH_BASE",
    "RETRY_MAX_WEEKS",
    "RETRY_MIN_COOLDOWN_DAYS",
    "RETRY_MIN_WEEKS",
    "apply_overrides_and_build_output",
    "apply_overrides_and_build_outputs",
    "assert_no_forbidden_keys",
    "compute_next_check_at",
    "load_json_model",
    "parse_iso_utc",
    "sample_retry_wait_weeks",
    "save_json_atomic",
    "select_unmatched_retry_batch",
]


def load_json_model[TModel: BaseModel](path: Path, model_cls: type[TModel]) -> TModel:
    """Load and validate a Pydantic model from JSON, or return defaults if missing."""
    if not path.exists():
        return model_cls()
    raw = json.loads(path.read_text(encoding="utf-8"))
    return model_cls.model_validate(raw)


def save_json_atomic(path: Path, model: BaseModel) -> None:
    """Validate minimal-cache invariants and write JSON atomically to `path`."""
    payload = model.model_dump(mode="json")
    assert_no_forbidden_keys(payload)
    serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def apply_overrides_and_build_outputs(
    cache: GogCatalogCacheData,
    overrides: ManualOverridesData,
    now: datetime | None = None,
) -> tuple[SteamToGogData, SteamToGogData]:
    """Build primary (`steam_to_gog.json`) and potential (`steam_to_gog_potential.json`)."""
    excluded_gog = set(overrides.force_exclude_gog.keys())
    excluded_steam = set(overrides.force_exclude_steam.keys())
    generated_at = utc_now_iso(now)

    # Track best automated match per Steam appid (prefer standard base GOG edition on collision).
    best_by_steam: dict[str, tuple[tuple[int, float, float], SteamToGogEntry]] = {}
    for gog_id, game in cache.games.items():
        if gog_id in excluded_gog or gog_id in overrides.force_match:
            continue
        if game.status != "matched" or game.steam_appid is None:
            continue
        steam_key = str(game.steam_appid)
        if steam_key in excluded_steam:
            continue
        score = game.match_score if game.match_score is not None else 0.0
        rank = _steam_collision_rank(game.title, score)
        entry = SteamToGogEntry(gog_id=gog_id, url=game.url)
        existing = best_by_steam.get(steam_key)
        if existing is None or rank > existing[0]:
            best_by_steam[steam_key] = (rank, entry)

    matches: dict[str, SteamToGogEntry] = {
        steam_key: entry for steam_key, (_, entry) in best_by_steam.items()
    }

    # Manual force_match entries take deterministic precedence.
    for gog_id, override in overrides.force_match.items():
        if gog_id in excluded_gog:
            continue
        steam_key = str(override.steam_appid)
        if steam_key in excluded_steam:
            continue
        matches[steam_key] = SteamToGogEntry(gog_id=gog_id, url=override.gog_url)

    sorted_matches = dict(sorted(matches.items(), key=lambda kv: int(kv[0])))
    primary_data = SteamToGogData(
        version=1,
        generated_at=generated_at,
        matches=sorted_matches,
    )

    # Potential matches: only entries with status == "potential_match" not present in primary.
    best_potential_by_steam: dict[str, tuple[tuple[int, float, float], SteamToGogEntry]] = {}
    for gog_id, game in cache.games.items():
        if gog_id in excluded_gog or gog_id in overrides.force_match:
            continue
        if game.status != "potential_match" or game.steam_appid is None:
            continue
        steam_key = str(game.steam_appid)
        if steam_key in excluded_steam or steam_key in sorted_matches:
            continue
        rank_score = (
            game.decision_confidence
            if game.decision_confidence is not None
            else (game.match_score if game.match_score is not None else 0.0)
        )
        rank = _steam_collision_rank(game.title, rank_score)
        entry = SteamToGogEntry(gog_id=gog_id, url=game.url)
        existing_pot = best_potential_by_steam.get(steam_key)
        if existing_pot is None or rank > existing_pot[0]:
            best_potential_by_steam[steam_key] = (rank, entry)

    potential_matches = {
        steam_key: entry
        for steam_key, (_, entry) in sorted(
            best_potential_by_steam.items(), key=lambda kv: int(kv[0])
        )
    }
    potential_data = SteamToGogData(
        version=1,
        generated_at=generated_at,
        matches=potential_matches,
    )
    return primary_data, potential_data


def apply_overrides_and_build_output(
    cache: GogCatalogCacheData,
    overrides: ManualOverridesData,
    now: datetime | None = None,
) -> SteamToGogData:
    """Merge automated cache matches with manual overrides into sorted steam_to_gog.json."""
    return apply_overrides_and_build_outputs(cache, overrides, now=now)[0]


class DataStore:
    """Convenience accessor for the JSON artifacts under `data_dir`."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.steam_to_gog_path = data_dir / "steam_to_gog.json"
        self.potential_steam_to_gog_path = data_dir / "steam_to_gog_potential.json"
        self.overrides_path = data_dir / "manual_overrides.json"
        self.unmatched_path = data_dir / "unmatched_gog.json"
        self.catalog_cache_path = data_dir / "gog_catalog_cache.json"

    def load_all(
        self,
    ) -> tuple[GogCatalogCacheData, UnmatchedGogData, ManualOverridesData]:
        """Load catalog cache, unmatched tracker, and manual overrides."""
        return (
            load_json_model(self.catalog_cache_path, GogCatalogCacheData),
            load_json_model(self.unmatched_path, UnmatchedGogData),
            load_json_model(self.overrides_path, ManualOverridesData),
        )

    def save_all(
        self,
        cache: GogCatalogCacheData,
        unmatched: UnmatchedGogData,
        steam_to_gog: SteamToGogData,
        overrides: ManualOverridesData | None = None,
        potential_steam_to_gog: SteamToGogData | None = None,
    ) -> None:
        """Atomically persist pipeline JSON artifacts with forbidden-key enforcement."""
        save_json_atomic(self.catalog_cache_path, cache)
        save_json_atomic(self.unmatched_path, unmatched)
        save_json_atomic(self.steam_to_gog_path, steam_to_gog)
        if potential_steam_to_gog is not None:
            save_json_atomic(self.potential_steam_to_gog_path, potential_steam_to_gog)
        if overrides is not None:
            save_json_atomic(self.overrides_path, overrides)
