"""Fallback query builder for Steam's strict token-matching `storesearch` API."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from good_old_finder.matchers.title import normalize_title
from good_old_finder.models import SteamCandidate

if TYPE_CHECKING:
    from good_old_finder.clients.steam import SteamClient

_TRADEMARK_RE = re.compile(r"[™®©]")
_WHITESPACE_RE = re.compile(r"\s+")
_TRAILING_SEP_RE = re.compile(r"[\s:\-–—/+]+$")
_LEADING_SEP_RE = re.compile(r"^[\s:\-–—/+]+")

# GOG frequently appends edition/bundle/pack qualifiers that do not exist in Steam titles
# (e.g. "F.E.A.R. Platinum", "Crusader Kings II: Royal Collection",
# "Highwater Game + Soundtrack Bundle", "The I of the Dragon Digital Deluxe Edition").
_SEARCH_EDITION_SUFFIX_RE = re.compile(
    r"(?:"
    r"\bgame\s*\+.*$"
    r"|\s*\+\s*.*$"
    r"|\b(?:"
    r"digital\s+deluxe(?:\s+edition)?"
    r"|game\s+of\s+the\s+year(?:\s+edition)?"
    r"|goty(?:\s+edition)?"
    r"|definitive(?:\s+edition)?"
    r"|enhanced(?:\s+edition)?"
    r"|complete(?:\s+edition|\s+collection|\s+pack)?"
    r"|anniversary(?:\s+edition)?"
    r"|collector'?s(?:\s+edition)?"
    r"|ultimate(?:\s+edition|\s+collection)?"
    r"|royal\s+collection"
    r"|special(?:\s+edition)?"
    r"|deluxe(?:\s+edition)?"
    r"|gold(?:\s+edition|\s+pack)?"
    r"|platinum(?:\s+edition|\s+pack)?"
    r"|digital(?:\s+edition)?"
    r"|standard(?:\s+edition)?"
    r"|director'?s\s+cut"
    r"|hd\s+remaster(?:ed)?"
    r"|remastered|remake|redux"
    r"|bundle|collection|anthology|trilogy|pack|edition"
    r")\b"
    r")",
    re.IGNORECASE,
)


def strip_search_edition_suffix(title: str) -> str:
    """Strip GOG bundle/edition suffixes while preserving acronyms and Roman numerals."""
    cleaned = _TRADEMARK_RE.sub("", title)
    cleaned = _SEARCH_EDITION_SUFFIX_RE.sub(" ", cleaned)
    cleaned = _LEADING_SEP_RE.sub("", cleaned)
    cleaned = _TRAILING_SEP_RE.sub("", cleaned)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def extract_gog_url_slug_query(gog_url: str | None) -> str | None:
    """Extract a readable search query from a GOG store URL slug (`/game/<slug>`)."""
    if not gog_url:
        return None
    path = urlparse(gog_url).path.rstrip("/")
    if "/game/" not in path:
        return None
    raw_slug = path.split("/game/", 1)[1].strip("/")
    if not raw_slug or "/" in raw_slug:
        return None
    slug_text = _WHITESPACE_RE.sub(" ", raw_slug.replace("_", " ").replace("-", " ")).strip()
    return slug_text or None


def build_steam_search_queries(title: str, gog_url: str | None = None) -> list[str]:
    """Build ordered, deduplicated fallback queries for Steam `storesearch`.

    Steam's `/api/storesearch/` uses strict token matching, so extra GOG edition/bundle
    words or series prefixes (e.g. "Deponia 4: Deponia Doomsday", "F.E.A.R. Platinum",
    "Highwater Game + Soundtrack Bundle") often return 0 results until simplified.
    """
    queries: list[str] = []
    seen: set[str] = set()

    def _add(candidate: str | None) -> None:
        if not candidate:
            return
        cleaned = _WHITESPACE_RE.sub(" ", candidate).strip()
        if len(cleaned) < 2:
            return
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            queries.append(cleaned)

    raw = _TRADEMARK_RE.sub("", title).strip()
    _add(raw)
    _add(strip_search_edition_suffix(raw))
    _add(normalize_title(raw))

    # Dash-delimited bundle/subtitle suffixes (e.g. "Road 96: Mile 0 - Stronger Together Bundle").
    for sep in (" - ", " – ", " — "):
        if sep in raw:
            left = raw.split(sep, 1)[0]
            _add(strip_search_edition_suffix(left))
            _add(left)

    # Canonical GOG URL slug (e.g. ".../game/deponia_doomsday" -> "deponia doomsday").
    slug_query = extract_gog_url_slug_query(gog_url)
    if slug_query:
        _add(strip_search_edition_suffix(slug_query))
        _add(slug_query)

    # Colon-delimited series prefix / subtitle (e.g. "Deponia 4: Deponia Doomsday" or
    # "Crusader Kings II: Royal Collection").
    if ":" in raw:
        left, right = raw.split(":", 1)
        right_clean = strip_search_edition_suffix(right)
        if len(right_clean) >= 6 or len(right_clean.split()) >= 2:
            _add(right_clean)
        _add(strip_search_edition_suffix(left))

    return queries


def search_steam_candidates(
    steam: SteamClient,
    title: str,
    *,
    gog_url: str | None = None,
    top_k: int = 5,
) -> list[SteamCandidate]:
    """Search Steam `storesearch` using progressively simplified fallback queries."""
    queries = build_steam_search_queries(title, gog_url=gog_url)
    if not queries:
        return []

    raw_query = queries[0]
    stripped_query = strip_search_edition_suffix(raw_query)

    candidates: list[SteamCandidate] = []
    seen_appids: set[int] = set()

    def _merge(items: list[SteamCandidate]) -> None:
        for cand in items:
            if cand.appid not in seen_appids:
                seen_appids.add(cand.appid)
                candidates.append(cand)
                if len(candidates) >= top_k:
                    return

    _merge(steam.search_apps(raw_query, limit=top_k))

    # If the title carried an edition/bundle suffix and the raw search returned fewer than
    # `top_k` hits (for example only a Deluxe DLC), also merge candidates for the base title.
    if (
        len(candidates) < top_k
        and stripped_query
        and stripped_query.lower() != raw_query.lower()
    ):
        _merge(steam.search_apps(stripped_query, limit=top_k))

    if candidates:
        return candidates

    tried = {raw_query.lower(), stripped_query.lower()}
    for query in queries[1:]:
        if query.lower() in tried:
            continue
        tried.add(query.lower())
        _merge(steam.search_apps(query, limit=top_k))
        if candidates:
            break
    return candidates
