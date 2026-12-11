"""Verifier base protocol and match scoring exports."""

from __future__ import annotations

from typing import Protocol

from good_old_finder.models import GogFullDetails, SteamFullDetails, VerifierScore


class MatchVerifier(Protocol):
    """Protocol implemented by all GOG-to-Steam match verifiers."""

    name: str

    def verify(self, gog: GogFullDetails, steam: SteamFullDetails) -> VerifierScore:
        """Compute a normalized confidence score between GOG and Steam details."""
        ...


__all__ = ["MatchVerifier", "VerifierScore"]
