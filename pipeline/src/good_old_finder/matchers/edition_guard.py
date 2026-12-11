"""Series/sequel, edition marker, and content-type guard verifier."""

from __future__ import annotations

import re

from good_old_finder.models import GogFullDetails, SteamFullDetails, VerifierScore

_NON_GAME_STEAM_TYPES = frozenset({"dlc", "music", "demo", "video", "mod", "hardware"})
_NON_GAME_GOG_TYPES = frozenset({"dlc", "music", "soundtrack", "demo", "video", "mod"})

_NON_GAME_KEYWORD_RE = re.compile(
    r"\b(?:soundtrack|ost|artbook|demo|season\s+pass|expansion\s+pass|wallpapers?)\b",
    re.IGNORECASE,
)

_EDITION_MARKER_RE = re.compile(
    r"\b(?:"
    r"goty|game\s+of\s+the\s+year|enhanced|definitive|remastered|"
    r"complete|director'?s\s+cut|gold|ultimate"
    r")\b",
    re.IGNORECASE,
)

# Strip 2D / 3D / 2-D / 3-D tokens so "3-D" does not produce standalone "3".
_DIMENSION_TOKEN_RE = re.compile(r"\b[23]-?d\b", re.IGNORECASE)
_ARABIC_NUMBER_RE = re.compile(r"\b(\d+)\b")

_MULTI_ROMAN_VALUES: dict[str, int] = {
    "ii": 2,
    "iii": 3,
    "iv": 4,
    "vi": 6,
    "vii": 7,
    "viii": 8,
    "ix": 9,
    "xi": 11,
    "xii": 12,
    "xiii": 13,
    "xiv": 14,
    "xv": 15,
}
_MULTI_ROMAN_RE = re.compile(
    r"\b(" + "|".join(_MULTI_ROMAN_VALUES.keys()) + r")\b",
    re.IGNORECASE,
)
# Require uppercase V / X so lowercase "v" (versus) or "x" (crossover) is ignored.
_SINGLE_ROMAN_RE = re.compile(r"(?<!-)\b([VX])\b(?!-[A-Za-z])")
_SINGLE_ROMAN_VALUES: dict[str, int] = {"V": 5, "X": 10}


def extract_series_numbers(title: str) -> tuple[int, ...]:
    """Extract ordered sequel/series numbers (2..20 / Roman II..XV), ignoring years/3D."""
    cleaned = _DIMENSION_TOKEN_RE.sub(" ", title)
    indexed: list[tuple[int, int]] = []

    for match in _ARABIC_NUMBER_RE.finditer(cleaned):
        val = int(match.group(1))
        if 1970 <= val <= 2099:
            continue
        if 2 <= val <= 20:
            indexed.append((match.start(), val))

    for match in _MULTI_ROMAN_RE.finditer(cleaned):
        indexed.append((match.start(), _MULTI_ROMAN_VALUES[match.group(1).lower()]))

    for match in _SINGLE_ROMAN_RE.finditer(cleaned):
        indexed.append((match.start(), _SINGLE_ROMAN_VALUES[match.group(1)]))

    indexed.sort(key=lambda pair: pair[0])
    return tuple(val for _, val in indexed)


def _has_asymmetric_non_game_keyword(gog_title: str, steam_title: str) -> set[str]:
    gog_kw = {m.group(0).lower() for m in _NON_GAME_KEYWORD_RE.finditer(gog_title)}
    steam_kw = {m.group(0).lower() for m in _NON_GAME_KEYWORD_RE.finditer(steam_title)}
    return gog_kw ^ steam_kw


class SeriesAndEditionVerifier:
    """Guards against sequel mismatches, DLC/soundtrack artifacts, and edition deltas."""

    name: str = "edition_guard"

    def verify(self, gog: GogFullDetails, steam: SteamFullDetails) -> VerifierScore:
        """Score series/edition/content-type compatibility or abstain on plain titles."""
        gog_type = (gog.product_type or "game").strip().lower()
        steam_type = (steam.app_type or "game").strip().lower()

        if gog_type == "game" and steam_type in _NON_GAME_STEAM_TYPES:
            return VerifierScore(
                name=self.name,
                score=0.0,
                available=True,
                details=f"content-type mismatch: gog={gog_type} vs steam={steam_type}",
            )
        if steam_type == "game" and gog_type in _NON_GAME_GOG_TYPES:
            return VerifierScore(
                name=self.name,
                score=0.0,
                available=True,
                details=f"content-type mismatch: gog={gog_type} vs steam={steam_type}",
            )

        asymmetric_kw = _has_asymmetric_non_game_keyword(gog.title, steam.name)
        if asymmetric_kw:
            return VerifierScore(
                name=self.name,
                score=0.0,
                available=True,
                details=f"asymmetric non-game keyword(s): {sorted(asymmetric_kw)}",
            )

        gog_nums = extract_series_numbers(gog.title)
        steam_nums = extract_series_numbers(steam.name)
        if gog_nums or steam_nums:
            if gog_nums == steam_nums:
                return VerifierScore(
                    name=self.name,
                    score=1.0,
                    available=True,
                    details=f"matching series number(s): {gog_nums}",
                )
            return VerifierScore(
                name=self.name,
                score=0.0,
                available=True,
                details=f"series number mismatch: gog={gog_nums} vs steam={steam_nums}",
            )

        gog_editions = {m.group(0).lower() for m in _EDITION_MARKER_RE.finditer(gog.title)}
        steam_editions = {m.group(0).lower() for m in _EDITION_MARKER_RE.finditer(steam.name)}
        if gog_editions or steam_editions:
            return VerifierScore(
                name=self.name,
                score=0.90,
                available=True,
                details=f"compatible edition marker(s): {sorted(gog_editions | steam_editions)}",
            )

        return VerifierScore(
            name=self.name,
            score=0.0,
            available=False,
            details="no series, edition, or artifact signals",
        )
