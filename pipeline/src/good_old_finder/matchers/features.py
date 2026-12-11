"""GOG features vs Steam categories canonical bucket verifier."""

from __future__ import annotations

import re
from collections.abc import Iterable

from good_old_finder.models import GogFullDetails, SteamFullDetails, VerifierScore

_FEATURE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("singleplayer", re.compile(r"\bsingle[\s\-]?player\b", re.IGNORECASE)),
    (
        "multiplayer",
        re.compile(r"\b(?:multi[\s\-]?player|pvp|mmo|massively\s+multiplayer)\b", re.IGNORECASE),
    ),
    ("coop", re.compile(r"\b(?:co[\s\-]?op|cooperative)\b", re.IGNORECASE)),
    ("controller", re.compile(r"\b(?:controller|gamepad|steam\s+input)\b", re.IGNORECASE)),
    ("achievements", re.compile(r"\bachievements?\b", re.IGNORECASE)),
    (
        "cloud_saves",
        re.compile(r"\b(?:cloud\s+saves?|steam\s+cloud|cross[\s\-]?save)\b", re.IGNORECASE),
    ),
    ("leaderboards", re.compile(r"\bleaderboards?\b", re.IGNORECASE)),
    ("vr", re.compile(r"\b(?:vr|virtual\s+reality)\b", re.IGNORECASE)),
    (
        "split_screen",
        re.compile(r"\b(?:split[\s\-]?screen|shared/split\s+screen)\b", re.IGNORECASE),
    ),
)


def normalize_features(items: Iterable[str]) -> set[str]:
    """Map raw GOG feature / Steam category strings into canonical feature buckets."""
    buckets: set[str] = set()
    for raw in items:
        text = raw.strip()
        if not text:
            continue
        for bucket, pattern in _FEATURE_PATTERNS:
            if pattern.search(text):
                buckets.add(bucket)
    return buckets


class FeatureVerifier:
    """Compares canonical gameplay/platform feature buckets between GOG and Steam."""

    name: str = "features"

    def verify(self, gog: GogFullDetails, steam: SteamFullDetails) -> VerifierScore:
        """Compute blended Jaccard and overlap similarity over canonical feature buckets."""
        gog_buckets = normalize_features(gog.features)
        steam_buckets = normalize_features(steam.categories)
        if not gog_buckets or not steam_buckets:
            return VerifierScore(
                name=self.name,
                score=0.0,
                available=False,
                details="missing feature or category metadata",
            )

        intersection = len(gog_buckets & steam_buckets)
        union = len(gog_buckets | steam_buckets)
        min_len = min(len(gog_buckets), len(steam_buckets))
        jaccard = intersection / union if union else 0.0
        overlap = intersection / min_len if min_len else 0.0
        score = round(max(0.0, min(1.0, 0.5 * jaccard + 0.5 * overlap)), 4)
        return VerifierScore(
            name=self.name,
            score=score,
            available=True,
            details=f"gog={sorted(gog_buckets)} vs steam={sorted(steam_buckets)}",
        )
