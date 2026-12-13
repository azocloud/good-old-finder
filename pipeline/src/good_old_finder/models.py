"""Pydantic v2 models for persisted data contracts and transient matching objects."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator


def utc_now_iso(now: datetime | None = None) -> str:
    """Return a UTC ISO-8601 timestamp formatted as YYYY-MM-DDTHH:MM:SSZ."""
    dt = (now or datetime.now(UTC)).astimezone(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_utc(value: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime."""
    normalized = value.replace("Z", "+00:00")
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def is_valid_gog_url(url: str) -> bool:
    """Validate that a URL uses HTTPS on gog.com or www.gog.com."""
    parsed = urlparse(url)
    return parsed.scheme == "https" and parsed.netloc in {"www.gog.com", "gog.com"}


class SteamToGogEntry(BaseModel):
    """Single Steam-to-GOG mapping entry in data/steam_to_gog.json."""

    gog_id: str
    url: str

    @field_validator("url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        if not is_valid_gog_url(value):
            raise ValueError(f"Invalid GOG store URL: {value!r}")
        return value


class SteamToGogData(BaseModel):
    """Root schema for data/steam_to_gog.json."""

    version: int = 1
    generated_at: str = Field(default_factory=utc_now_iso)
    matches: dict[str, SteamToGogEntry] = Field(default_factory=dict)


class ForceMatchEntry(BaseModel):
    """Manual override forcing a GOG game to map to a specific Steam app ID."""

    steam_appid: int
    gog_url: str
    reason: str

    @field_validator("gog_url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        if not is_valid_gog_url(value):
            raise ValueError(f"Invalid GOG store URL: {value!r}")
        return value


class ExcludeReason(BaseModel):
    """Reason for manually excluding a GOG ID or Steam app ID."""

    reason: str


class ManualOverridesData(BaseModel):
    """Root schema for data/manual_overrides.json."""

    version: int = 1
    force_match: dict[str, ForceMatchEntry] = Field(default_factory=dict)
    force_exclude_gog: dict[str, ExcludeReason] = Field(default_factory=dict)
    force_exclude_steam: dict[str, ExcludeReason] = Field(default_factory=dict)


class UnmatchedGogEntry(BaseModel):
    """Retry-tracked entry for an unmatched GOG game in data/unmatched_gog.json."""

    gog_id: str
    title: str
    url: str
    first_checked_at: str
    last_checked_at: str
    check_count: int = Field(ge=1)
    next_check_at: str
    last_best_score: float = Field(ge=0.0, le=1.0)


class UnmatchedGogData(BaseModel):
    """Root schema for data/unmatched_gog.json."""

    version: int = 1
    updated_at: str = Field(default_factory=utc_now_iso)
    entries: dict[str, UnmatchedGogEntry] = Field(default_factory=dict)


class GogCatalogGameEntry(BaseModel):
    """Minimal persisted catalog entry in data/gog_catalog_cache.json."""

    gog_id: str
    title: str
    url: str
    first_seen_at: str
    last_seen_at: str
    status: Literal["matched", "potential_match", "unmatched", "excluded"]
    steam_appid: int | None = None
    match_score: float | None = None
    decision_verified: bool = False
    decision_model: str | None = None
    decision_verified_at: str | None = None
    decision_confidence: float | None = None


class InProgressRunState(BaseModel):
    """Minimal resumable cursor for an in-progress or interrupted seed/update run."""

    run_type: Literal["seed", "update"]
    started_at: str
    catalog_page: int = Field(ge=1, default=1)
    catalog_done: bool = False


class CatalogSyncState(BaseModel):
    """Minimal sync watermarks and active run cursor persisted in gog_catalog_cache.json."""

    last_completed_seed_at: str | None = None
    last_completed_update_at: str | None = None
    in_progress_run: InProgressRunState | None = None


class GogCatalogCacheData(BaseModel):
    """Root schema for data/gog_catalog_cache.json."""

    version: int = 1
    updated_at: str = Field(default_factory=utc_now_iso)
    sync_state: CatalogSyncState = Field(default_factory=CatalogSyncState)
    games: dict[str, GogCatalogGameEntry] = Field(default_factory=dict)


# --- Transient in-memory models (NEVER persisted to data/*.json) ---


class GogCatalogItem(BaseModel):
    """Transient product summary returned by the GOG catalog API."""

    gog_id: str
    title: str
    url: str
    release_date: str | None = None
    store_release_date: str | None = None
    developers: list[str] = Field(default_factory=list)
    publishers: list[str] = Field(default_factory=list)
    genres: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    cover_url: str | None = None
    screenshots: list[str] = Field(default_factory=list)
    product_type: str = "game"
    platforms: list[str] = Field(default_factory=list)
    features: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    base_price_usd: float | None = None
    is_free: bool | None = None


class GogFullDetails(BaseModel):
    """Transient full GOG product metadata used only in memory during matching."""

    gog_id: str
    title: str
    url: str
    description: str = ""
    release_date: str | None = None
    store_release_date: str | None = None
    developers: list[str] = Field(default_factory=list)
    publishers: list[str] = Field(default_factory=list)
    genres: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    cover_url: str | None = None
    screenshots: list[str] = Field(default_factory=list)
    product_type: str = "game"
    platforms: list[str] = Field(default_factory=list)
    features: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    base_price_usd: float | None = None
    is_free: bool | None = None


class SteamCandidate(BaseModel):
    """Minimal Steam search candidate containing only AppID and name."""

    appid: int
    name: str


class SteamFullDetails(BaseModel):
    """Transient full Steam app metadata used only in memory during matching."""

    appid: int
    name: str
    short_description: str = ""
    detailed_description: str = ""
    about_the_game: str = ""
    release_date: str | None = None
    coming_soon: bool = False
    developers: list[str] = Field(default_factory=list)
    publishers: list[str] = Field(default_factory=list)
    genres: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    header_image: str | None = None
    screenshots: list[str] = Field(default_factory=list)
    app_type: str = "game"
    platforms: list[str] = Field(default_factory=list)
    supported_languages: list[str] = Field(default_factory=list)
    base_price_usd: float | None = None
    is_free: bool | None = None


class VerifierScore(BaseModel):
    """Normalized score produced by an individual matching verifier."""

    name: str
    score: float = Field(ge=0.0, le=1.0)
    available: bool = True
    details: str = ""


class DecisionVerdict(BaseModel):
    """Outcome returned by the multimodal decision model over top-K candidates."""

    selected_appid: int | None = None
    candidate_appid: int | None = None
    is_match: bool
    confidence: float = Field(ge=0.0, le=1.0)
    noul_probability: float | None = Field(default=None, ge=0.0, le=1.0)
    model_name: str
    reason: str = ""
    choice_key: str | None = None
    choice_probabilities: dict[str, float] = Field(default_factory=dict)
    images_sent: int = 0
    text_only_fallback: bool = False


class MatchDecision(BaseModel):
    """Combined matching outcome for a GOG game vs. a Steam candidate."""

    gog_id: str
    steam_appid: int | None = None
    matched: bool
    match_tier: Literal["none", "primary", "potential"] = "none"
    combined_score: float = Field(ge=0.0, le=1.0)
    verifier_scores: dict[str, VerifierScore] = Field(default_factory=dict)
    decision_verified: bool = False
    decision_model: str | None = None
    decision_confidence: float | None = None
    decision_band: str | None = None
    decision_verdict: DecisionVerdict | None = None
    reason: str = ""


class ScoredCandidate(BaseModel):
    """Transient candidate paired with its heuristic MatchDecision."""

    steam: SteamFullDetails
    decision: MatchDecision
