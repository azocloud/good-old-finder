"""Perceptual image similarity verifier using Pillow and imagehash (pHash + dHash)."""

from __future__ import annotations

from collections.abc import Callable
from io import BytesIO

import httpx
import imagehash
from PIL import Image, UnidentifiedImageError

from good_old_finder.models import GogFullDetails, SteamFullDetails, VerifierScore
from good_old_finder.rate_limiter import PoliteHttpClient


def _default_fetch(http: PoliteHttpClient | None, url: str) -> bytes | None:
    try:
        if http is not None:
            return http.get(url).content
        with httpx.Client(timeout=15.0, follow_redirects=True) as client:
            resp = client.get(url)
            resp.raise_for_status()
            return resp.content
    except (httpx.HTTPError, ValueError):
        return None


def _compute_hashes(image_bytes: bytes) -> tuple[imagehash.ImageHash, imagehash.ImageHash] | None:
    try:
        with Image.open(BytesIO(image_bytes)) as img:
            rgb = img.convert("RGB")
            return imagehash.phash(rgb), imagehash.dhash(rgb)
    except (UnidentifiedImageError, OSError, ValueError):
        return None


def _hash_similarity(
    pair_a: tuple[imagehash.ImageHash, imagehash.ImageHash],
    pair_b: tuple[imagehash.ImageHash, imagehash.ImageHash],
) -> float:
    p_a, d_a = pair_a
    p_b, d_b = pair_b
    p_bits = len(p_a.hash.flatten())
    d_bits = len(d_a.hash.flatten())
    p_sim = 1.0 - (int(p_a - p_b) / p_bits) if p_bits else 0.0
    d_sim = 1.0 - (int(d_a - d_b) / d_bits) if d_bits else 0.0
    raw = 0.5 * p_sim + 0.5 * d_sim
    calibrated = (raw - 0.55) / 0.45
    return max(0.0, min(1.0, calibrated))


def _unique_urls(urls: list[str | None], limit: int = 3) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for url in urls:
        if url and url not in seen:
            seen.add(url)
            result.append(url)
            if len(result) >= limit:
                break
    return result


class ImageVerifier:
    """Downloads cover/header + first-2 screenshots and compares pHash/dHash."""

    name: str = "images"

    def __init__(
        self,
        http: PoliteHttpClient | None = None,
        enabled: bool = True,
        fetcher: Callable[[str], bytes | None] | None = None,
    ) -> None:
        self._http = http
        self._enabled = enabled
        self._fetcher = fetcher

    def _download_hashes(
        self, urls: list[str]
    ) -> list[tuple[imagehash.ImageHash, imagehash.ImageHash]]:
        hashes: list[tuple[imagehash.ImageHash, imagehash.ImageHash]] = []
        for url in urls:
            raw = self._fetcher(url) if self._fetcher else _default_fetch(self._http, url)
            if not raw:
                continue
            computed = _compute_hashes(raw)
            if computed is not None:
                hashes.append(computed)
        return hashes

    def verify(self, gog: GogFullDetails, steam: SteamFullDetails) -> VerifierScore:
        """Compare perceptual hashes of GOG and Steam covers/headers and screenshots."""
        if not self._enabled:
            return VerifierScore(
                name=self.name,
                score=0.0,
                available=False,
                details="disabled via --no-images",
            )

        gog_urls = _unique_urls([gog.cover_url, *gog.screenshots[:2]], limit=3)
        steam_urls = _unique_urls([steam.header_image, *steam.screenshots[:2]], limit=3)
        if not gog_urls or not steam_urls:
            return VerifierScore(
                name=self.name,
                score=0.0,
                available=False,
                details="missing image URLs",
            )

        gog_hashes = self._download_hashes(gog_urls)
        steam_hashes = self._download_hashes(steam_urls)
        if not gog_hashes or not steam_hashes:
            return VerifierScore(
                name=self.name,
                score=0.0,
                available=False,
                details="failed to download or decode images",
            )

        pair_scores = sorted(
            (
                _hash_similarity(gh, sh)
                for gh in gog_hashes
                for sh in steam_hashes
            ),
            reverse=True,
        )
        if len(pair_scores) >= 2:
            score = 0.7 * pair_scores[0] + 0.3 * pair_scores[1]
        else:
            score = pair_scores[0]

        return VerifierScore(
            name=self.name,
            score=round(max(0.0, min(1.0, score)), 4),
            available=True,
            details=f"best={pair_scores[0]:.3f}, compared={len(gog_hashes)}x{len(steam_hashes)}",
        )
