"""Title normalization and fuzzy title verifier."""

from __future__ import annotations

import re

from rapidfuzz import fuzz

from good_old_finder.models import GogFullDetails, SteamFullDetails, VerifierScore

_TRADEMARK_RE = re.compile(r"[™®©]")
_WHITESPACE_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[:\-–—_/|,.!?()\[\]\"']+")
_NUMBER_RE = re.compile(r"\b\d+\b")

_EDITION_PATTERNS = (
    r"\bgame of the year edition\b",
    r"\bgoty edition\b",
    r"\bgoty\b",
    r"\bdefinitive edition\b",
    r"\benhanced edition\b",
    r"\bcomplete edition\b",
    r"\banniversary edition\b",
    r"\bcollector'?s edition\b",
    r"\bultimate edition\b",
    r"\bspecial edition\b",
    r"\bdigital deluxe edition\b",
    r"\bdeluxe edition\b",
    r"\bgold edition\b",
    r"\bdigital edition\b",
    r"\bstandard edition\b",
    r"\bdirector'?s cut\b",
    r"\bhd remaster(?:ed)?\b",
    r"\bremastered\b",
    r"\bremake\b",
    r"\bredux\b",
    r"\bedition\b",
)
_EDITION_RE = re.compile("|".join(_EDITION_PATTERNS), re.IGNORECASE)

_ROMAN_MAP: dict[str, str] = {
    "ii": "2",
    "iii": "3",
    "iv": "4",
    "v": "5",
    "vi": "6",
    "vii": "7",
    "viii": "8",
    "ix": "9",
    "x": "10",
    "xi": "11",
    "xii": "12",
    "xiii": "13",
    "xiv": "14",
    "xv": "15",
}
_ROMAN_TOKEN_RE = re.compile(r"\b(" + "|".join(_ROMAN_MAP.keys()) + r")\b", re.IGNORECASE)
_TRAILING_ROMAN_I_RE = re.compile(r"(?<=\s)i(?=$|\s*[:\-–—])", re.IGNORECASE)


def normalize_title(title: str) -> str:
    """Normalize a game title by stripping trademarks, editions, and Roman numerals."""
    text = _TRADEMARK_RE.sub("", title).lower()
    text = text.replace("&", " and ")
    text = _EDITION_RE.sub(" ", text)
    text = _TRAILING_ROMAN_I_RE.sub("1", text)
    text = _ROMAN_TOKEN_RE.sub(lambda m: _ROMAN_MAP[m.group(1).lower()], text)
    text = _PUNCT_RE.sub(" ", text)
    return _WHITESPACE_RE.sub(" ", text).strip()


class TitleVerifier:
    """Fuzzy game title verifier with trademark/edition/Roman-numeral normalization."""

    name: str = "title"

    def verify(self, gog: GogFullDetails, steam: SteamFullDetails) -> VerifierScore:
        """Compare normalized GOG and Steam titles using rapidfuzz."""
        norm_gog = normalize_title(gog.title)
        norm_steam = normalize_title(steam.name)

        if not norm_gog or not norm_steam:
            return VerifierScore(
                name=self.name,
                score=0.0,
                available=False,
                details="empty normalized title",
            )

        if norm_gog == norm_steam:
            return VerifierScore(
                name=self.name,
                score=1.0,
                available=True,
                details=f"exact normalized match: {norm_gog!r}",
            )

        token_sort = fuzz.token_sort_ratio(norm_gog, norm_steam) / 100.0
        w_ratio = fuzz.WRatio(norm_gog, norm_steam) / 100.0
        simple = fuzz.ratio(norm_gog, norm_steam) / 100.0
        score = 0.45 * token_sort + 0.35 * w_ratio + 0.20 * simple

        gog_nums = set(_NUMBER_RE.findall(norm_gog))
        steam_nums = set(_NUMBER_RE.findall(norm_steam))
        if gog_nums and steam_nums and gog_nums != steam_nums:
            score *= 0.65

        score = max(0.0, min(1.0, score))
        return VerifierScore(
            name=self.name,
            score=round(score, 4),
            available=True,
            details=f"{norm_gog!r} vs {norm_steam!r}",
        )
