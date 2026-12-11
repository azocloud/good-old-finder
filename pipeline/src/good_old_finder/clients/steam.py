"""Official public Steam Storefront API client (storesearch & appdetails)."""

from __future__ import annotations

from typing import Any

from good_old_finder.matchers.languages import parse_steam_supported_languages
from good_old_finder.matchers.platforms import normalize_platforms
from good_old_finder.models import SteamCandidate, SteamFullDetails
from good_old_finder.rate_limiter import PoliteHttpClient

STEAM_SEARCH_URL = "https://store.steampowered.com/api/storesearch/"
STEAM_APPDETAILS_URL = "https://store.steampowered.com/api/appdetails"


def _extract_descriptions(items: object) -> list[str]:
    if not isinstance(items, list):
        return []
    result: list[str] = []
    for item in items:
        if isinstance(item, dict):
            desc = item.get("description")
            if isinstance(desc, str) and desc.strip():
                result.append(desc.strip())
    return result


class SteamClient:
    """Client for official public Steam storesearch and appdetails endpoints."""

    def __init__(self, http: PoliteHttpClient) -> None:
        self._http = http

    def search_apps(self, query: str, limit: int = 5) -> list[SteamCandidate]:
        """Search Steam store apps by title query, returning up to `limit` candidates."""
        if not query.strip():
            return []
        resp = self._http.get(
            STEAM_SEARCH_URL,
            params={"term": query.strip(), "l": "english", "cc": "US"},
        )
        payload: dict[str, Any] = resp.json()
        raw_items = payload.get("items") or []
        candidates: list[SteamCandidate] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            item_type = item.get("type")
            if item_type is not None and item_type != "app":
                continue
            app_id = item.get("id")
            name = item.get("name")
            if isinstance(app_id, int) and isinstance(name, str) and name.strip():
                candidates.append(SteamCandidate(appid=app_id, name=name.strip()))
                if len(candidates) >= limit:
                    break
        return candidates

    def fetch_app_details(self, appid: int) -> SteamFullDetails | None:
        """Fetch full transient Steam app metadata, or None if unavailable."""
        resp = self._http.get(
            STEAM_APPDETAILS_URL,
            params={"appids": str(appid), "l": "english", "cc": "US"},
        )
        payload: dict[str, Any] = resp.json()
        entry = payload.get(str(appid))
        if not isinstance(entry, dict) or not entry.get("success"):
            return None
        data = entry.get("data")
        if not isinstance(data, dict):
            return None

        release_obj = data.get("release_date") or {}
        release_date = release_obj.get("date")
        coming_soon = bool(release_obj.get("coming_soon", False))

        screenshots: list[str] = []
        for ss in data.get("screenshots") or []:
            if isinstance(ss, dict):
                ss_url = ss.get("path_thumbnail") or ss.get("path_full")
                if isinstance(ss_url, str) and ss_url.strip():
                    screenshots.append(ss_url.strip())

        developers = [
            str(d).strip() for d in (data.get("developers") or []) if str(d).strip()
        ]
        publishers = [
            str(p).strip() for p in (data.get("publishers") or []) if str(p).strip()
        ]
        app_type = str(data.get("type") or "game").strip().lower() or "game"
        platforms = normalize_platforms(data.get("platforms"))
        supported_languages = parse_steam_supported_languages(
            data.get("supported_languages")
        )
        is_free = data.get("is_free") if isinstance(data.get("is_free"), bool) else None
        base_price_usd: float | None = None
        price_overview = data.get("price_overview")
        if isinstance(price_overview, dict):
            currency = str(price_overview.get("currency") or "").strip().upper()
            initial = price_overview.get("initial")
            if (
                currency == "USD"
                and isinstance(initial, (int, float))
                and not isinstance(initial, bool)
                and initial >= 0
            ):
                base_price_usd = round(float(initial) / 100.0, 2)
                if is_free is None:
                    is_free = base_price_usd == 0.0

        return SteamFullDetails(
            appid=int(data.get("steam_appid") or appid),
            name=str(data.get("name") or "").strip(),
            short_description=str(data.get("short_description") or ""),
            detailed_description=str(data.get("detailed_description") or ""),
            about_the_game=str(data.get("about_the_game") or ""),
            release_date=str(release_date).strip() if release_date else None,
            coming_soon=coming_soon,
            developers=developers,
            publishers=publishers,
            genres=_extract_descriptions(data.get("genres")),
            categories=_extract_descriptions(data.get("categories")),
            header_image=data.get("header_image"),
            screenshots=screenshots,
            app_type=app_type,
            platforms=platforms,
            supported_languages=supported_languages,
            base_price_usd=base_price_usd,
            is_free=is_free,
        )
