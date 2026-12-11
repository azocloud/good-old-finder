"""Supported language normalization, Steam HTML parsing, and overlap verifier."""

from __future__ import annotations

import html
import re
from collections.abc import Iterable

from good_old_finder.models import GogFullDetails, SteamFullDetails, VerifierScore

_AUDIO_FOOTNOTE_RE = re.compile(
    r"<br\s*/?>\s*(?:<[^>]+>)*\s*\*?\s*languages\s+with\s+full\s+audio\s+support.*$",
    re.IGNORECASE | re.DOTALL,
)
_BR_TAG_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")

_LANGUAGE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("english", ("en", "en-us", "en-gb", "english")),
    ("german", ("de", "de-de", "deutsch", "german")),
    ("french", ("fr", "fr-fr", "français", "francais", "french")),
    ("spanish", ("es", "es-es", "es-419", "español", "espanol", "spanish",
                 "spanish - spain", "spanish - latin america")),
    ("italian", ("it", "italiano", "italian")),
    ("polish", ("pl", "polski", "polish")),
    ("russian", ("ru", "русский", "russian")),
    ("portuguese", ("pt", "pt-pt", "pt-br", "português", "portugues",
                    "português do brasil", "portuguese", "portuguese - brazil",
                    "portuguese - portugal")),
    ("japanese", ("ja", "jp", "日本語", "japanese")),
    ("korean", ("ko", "kr", "한국어", "korean")),
    ("chinese", ("zh", "cn", "chinese")),
    ("simplified chinese", ("zh-cn", "zh-hans", "simplified chinese",
                            "chinese (simplified)", "中文(简体)", "简体中文")),
    ("traditional chinese", ("zh-tw", "zh-hant", "traditional chinese",
                             "chinese (traditional)", "中文(繁體)", "繁體中文")),
    ("dutch", ("nl", "nederlands", "dutch")),
    ("czech", ("cs", "cz", "čeština", "cestina", "czech")),
    ("hungarian", ("hu", "magyar", "hungarian")),
    ("turkish", ("tr", "türkçe", "turkce", "turkish")),
    ("ukrainian", ("uk", "українська", "ukrainian")),
    ("swedish", ("sv", "svenska", "swedish")),
    ("danish", ("da", "dansk", "danish")),
    ("finnish", ("fi", "suomi", "finnish")),
    ("norwegian", ("no", "nb", "nn", "norsk", "norwegian")),
    ("arabic", ("ar", "العربية", "arabic")),
    ("thai", ("th", "ไทย", "thai")),
    ("vietnamese", ("vi", "tiếng việt", "vietnamese")),
    ("romanian", ("ro", "română", "romanian")),
    ("greek", ("el", "ελληνικά", "greek")),
    ("bulgarian", ("bg", "български", "bulgarian")),
)
_LANGUAGE_ALIASES: dict[str, str] = {
    alias: canonical
    for canonical, aliases in _LANGUAGE_GROUPS
    for alias in aliases
}


def parse_steam_supported_languages(raw: str | None) -> list[str]:
    """Parse Steam `supported_languages` HTML string into clean language names."""
    if not raw or not isinstance(raw, str):
        return []
    text = html.unescape(raw)
    text = _AUDIO_FOOTNOTE_RE.sub("", text)
    text = _BR_TAG_RE.sub(",", text)
    text = _HTML_TAG_RE.sub("", text)
    text = text.replace("*", "")
    languages: list[str] = []
    seen: set[str] = set()
    for part in text.split(","):
        cleaned = " ".join(part.split()).strip()
        if not cleaned or "languages with full audio support" in cleaned.lower():
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            languages.append(cleaned)
    return languages


def normalize_language(raw: str) -> str | None:
    """Normalize a language code or name to a canonical lowercase language identifier."""
    cleaned = " ".join(raw.replace("*", "").split()).strip().lower()
    if not cleaned:
        return None
    if cleaned in _LANGUAGE_ALIASES:
        return _LANGUAGE_ALIASES[cleaned]
    if " - " in cleaned:
        base = cleaned.split(" - ", 1)[0].strip()
        if base in _LANGUAGE_ALIASES:
            return _LANGUAGE_ALIASES[base]
    return cleaned


def normalize_languages(items: Iterable[str]) -> set[str]:
    """Normalize a collection of raw language strings (including raw Steam HTML)."""
    result: set[str] = set()
    for item in items:
        parts = parse_steam_supported_languages(item) if "<" in item or "," in item else [item]
        for part in parts:
            norm = normalize_language(part)
            if norm:
                result.add(norm)
    return result


class LanguageVerifier:
    """Compares normalized supported languages between GOG and Steam."""

    name: str = "languages"

    def verify(self, gog: GogFullDetails, steam: SteamFullDetails) -> VerifierScore:
        """Compute blended Jaccard and overlap similarity over normalized languages."""
        gog_langs = normalize_languages(gog.languages)
        steam_langs = normalize_languages(steam.supported_languages)
        if not gog_langs or not steam_langs:
            return VerifierScore(
                name=self.name,
                score=0.0,
                available=False,
                details="missing language metadata",
            )

        intersection = len(gog_langs & steam_langs)
        union = len(gog_langs | steam_langs)
        min_len = min(len(gog_langs), len(steam_langs))
        jaccard = intersection / union if union else 0.0
        overlap = intersection / min_len if min_len else 0.0
        score = round(max(0.0, min(1.0, 0.5 * jaccard + 0.5 * overlap)), 4)
        return VerifierScore(
            name=self.name,
            score=score,
            available=True,
            details=f"overlap={intersection}, gog={len(gog_langs)}, steam={len(steam_langs)}",
        )
