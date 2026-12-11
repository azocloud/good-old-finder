"""OS platform compatibility verifier and platform normalizer."""

from __future__ import annotations

from good_old_finder.models import GogFullDetails, SteamFullDetails, VerifierScore

_PLATFORM_ALIASES: dict[str, str] = {
    "win": "windows",
    "windows": "windows",
    "mac": "mac",
    "macos": "mac",
    "mac os": "mac",
    "mac os x": "mac",
    "osx": "mac",
    "os x": "mac",
    "linux": "linux",
    "steamos": "linux",
}
_CANONICAL_ORDER = ("windows", "mac", "linux")


def normalize_platform_name(raw: str) -> str | None:
    """Normalize a platform identifier to 'windows', 'mac', or 'linux'."""
    cleaned = raw.strip().lower()
    if not cleaned:
        return None
    if cleaned in _PLATFORM_ALIASES:
        return _PLATFORM_ALIASES[cleaned]
    if cleaned.startswith("win"):
        return "windows"
    if cleaned.startswith(("mac", "osx", "os x")):
        return "mac"
    if cleaned.startswith(("linux", "steamos")):
        return "linux"
    return None


def normalize_platforms(raw: object) -> list[str]:
    """Extract normalized platform list from a list/set of strings or a bool mapping."""
    found: set[str] = set()
    if isinstance(raw, dict):
        for key, enabled in raw.items():
            if enabled and isinstance(key, str):
                norm = normalize_platform_name(key)
                if norm:
                    found.add(norm)
    elif isinstance(raw, (list, tuple, set, frozenset)):
        for item in raw:
            if isinstance(item, str):
                norm = normalize_platform_name(item)
                if norm:
                    found.add(norm)
    return [p for p in _CANONICAL_ORDER if p in found]


class PlatformVerifier:
    """Compares normalized OS platform support between GOG and Steam."""

    name: str = "platforms"

    def verify(self, gog: GogFullDetails, steam: SteamFullDetails) -> VerifierScore:
        """Compute blended Jaccard and subset containment over normalized platforms."""
        gog_set = set(normalize_platforms(gog.platforms))
        steam_set = set(normalize_platforms(steam.platforms))
        if not gog_set or not steam_set:
            return VerifierScore(
                name=self.name,
                score=0.0,
                available=False,
                details="missing platform metadata",
            )

        intersection = len(gog_set & steam_set)
        union = len(gog_set | steam_set)
        min_len = min(len(gog_set), len(steam_set))
        jaccard = intersection / union if union else 0.0
        containment = intersection / min_len if min_len else 0.0
        score = round(max(0.0, min(1.0, 0.5 * jaccard + 0.5 * containment)), 4)
        return VerifierScore(
            name=self.name,
            score=score,
            available=True,
            details=f"gog={sorted(gog_set)} vs steam={sorted(steam_set)}",
        )
