"""Developer, publisher, and genre/tag overlap verifier."""

from __future__ import annotations

import re

from rapidfuzz import fuzz

from good_old_finder.models import GogFullDetails, SteamFullDetails, VerifierScore

_LEGAL_SUFFIX_RE = re.compile(
    r"\b(?:inc|llc|ltd|gmbh|corp|corporation|co|s\.a|sas|ab|oy|b\.v)\b\.?",
    re.IGNORECASE,
)
_PUNCT_RE = re.compile(r"[^a-z0-9\s]+")
_WHITESPACE_RE = re.compile(r"\s+")

_GENRE_SYNONYMS: dict[str, str] = {
    "role-playing": "rpg",
    "role playing": "rpg",
    "rpg": "rpg",
    "action-adventure": "action adventure",
    "single-player": "singleplayer",
    "single player": "singleplayer",
    "multi-player": "multiplayer",
    "multi player": "multiplayer",
    "co-op": "coop",
}


def normalize_company(name: str) -> str:
    """Normalize developer/publisher names by stripping legal suffixes and punctuation."""
    text = _LEGAL_SUFFIX_RE.sub(" ", name.lower())
    text = _PUNCT_RE.sub(" ", text)
    return _WHITESPACE_RE.sub(" ", text).strip()


def _best_company_match(gog_names: list[str], steam_names: list[str]) -> float | None:
    norm_gog = [normalize_company(n) for n in gog_names if normalize_company(n)]
    norm_steam = [normalize_company(n) for n in steam_names if normalize_company(n)]
    if not norm_gog or not norm_steam:
        return None
    best_scores = [
        max(fuzz.token_sort_ratio(g, s) / 100.0 for s in norm_steam) for g in norm_gog
    ]
    return sum(best_scores) / len(best_scores)


def _normalize_tags(items: list[str]) -> set[str]:
    result: set[str] = set()
    for item in items:
        cleaned = _WHITESPACE_RE.sub(" ", _PUNCT_RE.sub(" ", item.lower())).strip()
        if not cleaned:
            continue
        result.add(_GENRE_SYNONYMS.get(cleaned, cleaned))
    return result


def _tag_similarity(gog_tags: set[str], steam_tags: set[str]) -> float | None:
    if not gog_tags or not steam_tags:
        return None
    intersection = len(gog_tags & steam_tags)
    union = len(gog_tags | steam_tags)
    min_len = min(len(gog_tags), len(steam_tags))
    jaccard = intersection / union if union else 0.0
    overlap = intersection / min_len if min_len else 0.0
    return 0.5 * jaccard + 0.5 * overlap


class MetadataVerifier:
    """Compares developers, publishers, and genres/tags between GOG and Steam."""

    name: str = "metadata"

    def verify(self, gog: GogFullDetails, steam: SteamFullDetails) -> VerifierScore:
        """Compute weighted similarity across developers, publishers, and genres/tags."""
        signals: list[tuple[float, float, str]] = []

        dev_score = _best_company_match(gog.developers, steam.developers)
        if dev_score is not None:
            signals.append((0.45, dev_score, f"dev={dev_score:.2f}"))

        pub_score = _best_company_match(gog.publishers, steam.publishers)
        if pub_score is not None:
            signals.append((0.30, pub_score, f"pub={pub_score:.2f}"))

        genre_score = _tag_similarity(
            _normalize_tags(gog.genres + gog.tags),
            _normalize_tags(steam.genres + steam.categories),
        )
        if genre_score is not None:
            signals.append((0.25, genre_score, f"genres={genre_score:.2f}"))

        if not signals:
            return VerifierScore(
                name=self.name,
                score=0.0,
                available=False,
                details="no overlapping metadata fields",
            )

        total_w = sum(w for w, _, _ in signals)
        combined = sum(w * s for w, s, _ in signals) / total_w
        details = ", ".join(label for _, _, label in signals)
        return VerifierScore(
            name=self.name,
            score=round(max(0.0, min(1.0, combined)), 4),
            available=True,
            details=details,
        )
