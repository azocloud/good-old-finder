"""USD base price and free-to-play parity verifier."""

from __future__ import annotations

from good_old_finder.models import GogFullDetails, SteamFullDetails, VerifierScore


class PriceAndFreeVerifier:
    """Compares free-to-play status and USD base price ratio between GOG and Steam."""

    name: str = "price"

    def verify(self, gog: GogFullDetails, steam: SteamFullDetails) -> VerifierScore:
        """Score price parity, returning available=False when USD price/free data is absent."""
        if gog.is_free is True and steam.is_free is True:
            return VerifierScore(
                name=self.name,
                score=1.0,
                available=True,
                details="both free",
            )

        if gog.is_free is True and (steam.base_price_usd or 0.0) >= 5.0:
            return VerifierScore(
                name=self.name,
                score=0.10,
                available=True,
                details=f"gog free vs steam ${steam.base_price_usd:.2f}",
            )

        if steam.is_free is True and (gog.base_price_usd or 0.0) >= 5.0:
            return VerifierScore(
                name=self.name,
                score=0.10,
                available=True,
                details=f"steam free vs gog ${gog.base_price_usd:.2f}",
            )

        gog_price = gog.base_price_usd
        steam_price = steam.base_price_usd
        if (
            gog_price is not None
            and steam_price is not None
            and gog_price > 0.0
            and steam_price > 0.0
        ):
            ratio = min(gog_price, steam_price) / max(gog_price, steam_price)
            if ratio >= 0.75:
                score = 0.95
            elif ratio >= 0.50:
                score = 0.75
            elif ratio >= 0.30:
                score = 0.45
            else:
                score = 0.20
            return VerifierScore(
                name=self.name,
                score=score,
                available=True,
                details=f"gog=${gog_price:.2f} vs steam=${steam_price:.2f} (r={ratio:.2f})",
            )

        return VerifierScore(
            name=self.name,
            score=0.0,
            available=False,
            details="insufficient USD price or free-to-play metadata",
        )
