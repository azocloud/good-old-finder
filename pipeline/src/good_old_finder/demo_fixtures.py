"""Built-in transient sample data used exclusively for `gof-pipeline demo --offline`."""

from __future__ import annotations

from good_old_finder.models import GogFullDetails, SteamFullDetails


def offline_demo_samples() -> list[tuple[GogFullDetails, list[SteamFullDetails]]]:
    """Return synthetic GOG/Steam pairs for offline demonstration."""
    return [
        (
            GogFullDetails(
                gog_id="1207664643",
                title="The Witcher 3: Wild Hunt - Complete Edition",
                url="https://www.gog.com/en/game/the_witcher_3_wild_hunt",
                description=(
                    "<p>Play as Geralt of Rivia, a monster slayer for hire "
                    "in a war-torn world.</p>"
                ),
                release_date="2015-05-18",
                developers=["CD PROJEKT RED"],
                publishers=["CD PROJEKT RED"],
                genres=["RPG", "Adventure"],
            ),
            [
                SteamFullDetails(
                    appid=292030,
                    name="The Witcher 3: Wild Hunt",
                    short_description=(
                        "You are Geralt of Rivia, mercenary monster slayer "
                        "in a war-torn world."
                    ),
                    release_date="May 18, 2015",
                    developers=["CD PROJEKT RED"],
                    publishers=["CD PROJEKT RED"],
                    genres=["RPG"],
                )
            ],
        ),
        (
            GogFullDetails(
                gog_id="1423049311",
                title="Cyberpunk 2077",
                url="https://www.gog.com/en/game/cyberpunk_2077",
                description=(
                    "<p>An open-world action-adventure RPG set in the dark "
                    "future of Night City.</p>"
                ),
                release_date="2020-12-10",
                developers=["CD PROJEKT RED"],
                publishers=["CD PROJEKT RED"],
                genres=["RPG", "Action"],
            ),
            [
                SteamFullDetails(
                    appid=1091500,
                    name="Cyberpunk 2077",
                    short_description=(
                        "Cyberpunk 2077 is an open-world action-adventure RPG "
                        "set in Night City."
                    ),
                    release_date="Dec 10, 2020",
                    developers=["CD PROJEKT RED"],
                    publishers=["CD PROJEKT RED"],
                    genres=["RPG"],
                )
            ],
        ),
        (
            GogFullDetails(
                gog_id="999000001",
                title="GOG Exclusive Classic Quest",
                url="https://www.gog.com/en/game/gog_exclusive_classic_quest",
                description="<p>A rare DRM-free retro classic adventure only available on GOG.</p>",
                release_date="1999-04-01",
                developers=["Retro Studio"],
                publishers=["Retro Pub"],
                genres=["Adventure"],
            ),
            [
                SteamFullDetails(
                    appid=888001,
                    name="Unrelated Modern Racer 2025",
                    short_description=(
                        "High speed arcade racing championship across "
                        "futuristic tracks."
                    ),
                    release_date="Jan 15, 2025",
                    developers=["Speed Works"],
                    publishers=["Speed Pub"],
                    genres=["Racing"],
                )
            ],
        ),
    ]
