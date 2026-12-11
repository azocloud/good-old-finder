"""Unit tests for the 5 extra matchers, transient client extraction, and scorer guards."""

from __future__ import annotations

import httpx
import pytest
import respx

from good_old_finder.clients.gog import GogClient
from good_old_finder.clients.steam import SteamClient
from good_old_finder.matchers import (
    FeatureVerifier,
    LanguageVerifier,
    MatchScorer,
    PlatformVerifier,
    PriceAndFreeVerifier,
    SeriesAndEditionVerifier,
)
from good_old_finder.models import (
    GogCatalogGameEntry,
    GogFullDetails,
    SteamFullDetails,
    SteamToGogEntry,
    UnmatchedGogEntry,
)
from good_old_finder.rate_limiter import PerHostRateLimiter, PoliteHttpClient


def _gog(**kwargs: object) -> GogFullDetails:
    defaults: dict[str, object] = {
        "gog_id": "100",
        "title": "Example Game",
        "url": "https://www.gog.com/en/game/example_game",
    }
    defaults.update(kwargs)
    return GogFullDetails(**defaults)  # type: ignore[arg-type]


def _steam(**kwargs: object) -> SteamFullDetails:
    defaults: dict[str, object] = {"appid": 200, "name": "Example Game"}
    defaults.update(kwargs)
    return SteamFullDetails(**defaults)  # type: ignore[arg-type]


def test_series_and_edition_verifier_cases() -> None:
    verifier = SeriesAndEditionVerifier()

    # Plain titles abstain so unrelated pairs are not inflated
    plain = verifier.verify(
        _gog(title="Star Odyssey"),
        _steam(name="Space Laser Drift"),
    )
    assert plain.available is False

    # Years, 3D, 64, HD, 2077 are ignored
    year_game = verifier.verify(
        _gog(title="Cyberpunk 2077"),
        _steam(name="Cyberpunk 2077"),
    )
    assert year_game.available is False

    retro = verifier.verify(
        _gog(title="Duke Nukem 3D"),
        _steam(name="Doom 64"),
    )
    assert retro.available is False

    # Matching series numbers (Arabic & Roman)
    same_arabic = verifier.verify(
        _gog(title="The Witcher 3: Wild Hunt - Complete Edition"),
        _steam(name="The Witcher 3: Wild Hunt"),
    )
    assert same_arabic.available is True
    assert same_arabic.score == 1.0

    roman_vs_arabic = verifier.verify(
        _gog(title="Final Fantasy VII"),
        _steam(name="Final Fantasy 7"),
    )
    assert roman_vs_arabic.available is True
    assert roman_vs_arabic.score == 1.0

    # Sequel mismatches
    seq_mismatch = verifier.verify(
        _gog(title="The Witcher 2: Assassins of Kings"),
        _steam(name="The Witcher 3: Wild Hunt"),
    )
    assert seq_mismatch.available is True
    assert seq_mismatch.score == 0.0

    base_vs_sequel = verifier.verify(
        _gog(title="Doom"),
        _steam(name="Doom II"),
    )
    assert base_vs_sequel.available is True
    assert base_vs_sequel.score == 0.0

    # Content-type & asymmetric artifact keywords
    for bad_type in ("dlc", "music", "demo", "video", "mod", "hardware"):
        res = verifier.verify(
            _gog(title="Hollow Knight", product_type="game"),
            _steam(name="Hollow Knight", app_type=bad_type),
        )
        assert res.available is True
        assert res.score == 0.0

    soundtrack = verifier.verify(
        _gog(title="Hollow Knight"),
        _steam(name="Hollow Knight - Official Soundtrack"),
    )
    assert soundtrack.available is True
    assert soundtrack.score == 0.0

    # Compatible edition markers
    edition = verifier.verify(
        _gog(title="Divinity: Original Sin - Enhanced Edition"),
        _steam(name="Divinity: Original Sin"),
    )
    assert edition.available is True
    assert edition.score == 0.90

    directors_cut = verifier.verify(
        _gog(title="Deus Ex: Human Revolution - Director's Cut"),
        _steam(name="Deus Ex: Human Revolution"),
    )
    assert directors_cut.available is True
    assert directors_cut.score == 0.90


def test_platform_verifier() -> None:
    verifier = PlatformVerifier()

    empty = verifier.verify(_gog(platforms=[]), _steam(platforms=["windows"]))
    assert empty.available is False

    exact = verifier.verify(
        _gog(platforms=["win", "osx", "steamos"]),
        _steam(platforms=["windows", "mac", "linux"]),
    )
    assert exact.available is True
    assert exact.score == 1.0

    subset = verifier.verify(
        _gog(platforms=["windows"]),
        _steam(platforms=["windows", "macos", "linux"]),
    )
    assert subset.available is True
    # 0.5 * (1/3) + 0.5 * (1/1) = 0.6667
    assert subset.score == pytest.approx(0.6667, abs=1e-4)

    disjoint = verifier.verify(
        _gog(platforms=["windows"]),
        _steam(platforms=["linux"]),
    )
    assert disjoint.available is True
    assert disjoint.score == 0.0


def test_feature_verifier() -> None:
    verifier = FeatureVerifier()

    empty = verifier.verify(_gog(features=[]), _steam(categories=["Single-player"]))
    assert empty.available is False

    matched = verifier.verify(
        _gog(features=["Single-player", "Achievements", "Cloud saves", "Controller support"]),
        _steam(
            categories=[
                "Single-player",
                "Steam Achievements",
                "Steam Cloud",
                "Full controller support",
            ]
        ),
    )
    assert matched.available is True
    assert matched.score == 1.0

    partial = verifier.verify(
        _gog(features=["Single-player", "Co-op"]),
        _steam(
            categories=[
                "Single-player",
                "Shared/Split Screen Co-op",
                "Leaderboards",
                "VR Support",
            ]
        ),
    )
    assert partial.available is True
    # gog={singleplayer, coop}, steam={singleplayer, split_screen, coop, leaderboards, vr}
    # jaccard = 2/5 = 0.4, overlap = 2/2 = 1.0 -> 0.70
    assert partial.score == pytest.approx(0.70, abs=1e-4)


def test_language_verifier() -> None:
    verifier = LanguageVerifier()

    empty = verifier.verify(_gog(languages=[]), _steam(supported_languages=["English"]))
    assert empty.available is False

    matched = verifier.verify(
        _gog(languages=["en", "Deutsch", "français", "中文(简体)"]),
        _steam(
            supported_languages=[
                "English<strong>*</strong>, German, French, Simplified Chinese"
                "<br><strong>*</strong>languages with full audio support"
            ]
        ),
    )
    assert matched.available is True
    assert matched.score == 1.0

    partial = verifier.verify(
        _gog(languages=["English", "Polish"]),
        _steam(supported_languages=["English", "German", "Spanish - Spain", "Japanese"]),
    )
    assert partial.available is True
    # jaccard = 1/5 = 0.20, overlap = 1/2 = 0.50 -> 0.35
    assert partial.score == pytest.approx(0.35, abs=1e-4)


def test_price_and_free_verifier() -> None:
    verifier = PriceAndFreeVerifier()

    both_free = verifier.verify(_gog(is_free=True), _steam(is_free=True))
    assert both_free.available is True
    assert both_free.score == 1.0

    free_vs_paid = verifier.verify(
        _gog(is_free=True), _steam(is_free=False, base_price_usd=19.99)
    )
    assert free_vs_paid.available is True
    assert free_vs_paid.score == 0.10

    close_price = verifier.verify(
        _gog(base_price_usd=19.99, is_free=False),
        _steam(base_price_usd=24.99, is_free=False),
    )
    assert close_price.available is True
    assert close_price.score == 0.95

    mid_price = verifier.verify(
        _gog(base_price_usd=10.0, is_free=False),
        _steam(base_price_usd=19.99, is_free=False),
    )
    assert mid_price.score == 0.75

    low_ratio = verifier.verify(
        _gog(base_price_usd=6.0, is_free=False),
        _steam(base_price_usd=19.99, is_free=False),
    )
    assert low_ratio.score == 0.45

    huge_gap = verifier.verify(
        _gog(base_price_usd=4.99, is_free=False),
        _steam(base_price_usd=39.99, is_free=False),
    )
    assert huge_gap.score == 0.20

    unavailable = verifier.verify(_gog(base_price_usd=None), _steam(base_price_usd=19.99))
    assert unavailable.available is False


@respx.mock
def test_transient_client_extraction_and_persisted_models() -> None:
    now = [0.0]
    limiter = PerHostRateLimiter(
        clock=lambda: now[0],
        sleep_fn=lambda s: now.__setitem__(0, now[0] + s),
    )
    http = PoliteHttpClient(rate_limiter=limiter, sleep_fn=lambda s: now.__setitem__(0, now[0] + s))

    respx.get("https://catalog.gog.com/v1/catalog").mock(
        return_value=httpx.Response(
            200,
            json={
                "pages": 1,
                "products": [
                    {
                        "id": "1423049311",
                        "title": "Cyberpunk 2077",
                        "slug": "cyberpunk_2077",
                        "productType": "game",
                        "operatingSystems": ["windows", "osx"],
                        "features": [{"name": "Single-player"}, {"name": "Cloud saves"}],
                        "userPreferredLanguage": {"code": "en", "name": "English"},
                        "price": {
                            "baseMoney": {"amount": "59.99", "currency": "USD"},
                            "finalMoney": {"amount": "29.99", "currency": "USD"},
                            "isFree": False,
                        },
                    }
                ],
            },
        )
    )
    respx.get("https://api.gog.com/products/1423049311").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 1423049311,
                "title": "Cyberpunk 2077",
                "game_type": "game",
                "content_system_compatibility": {"windows": True, "osx": False, "linux": False},
                "languages": {"en": "English", "pl": "polski", "de": "Deutsch"},
                "description": {"lead": "Open-world RPG."},
            },
        )
    )
    respx.get("https://store.steampowered.com/api/appdetails").mock(
        return_value=httpx.Response(
            200,
            json={
                "1091500": {
                    "success": True,
                    "data": {
                        "steam_appid": 1091500,
                        "name": "Cyberpunk 2077",
                        "type": "game",
                        "platforms": {"windows": True, "mac": False, "linux": False},
                        "supported_languages": (
                            "English<strong>*</strong>, Polish<strong>*</strong>, German"
                            "<br><strong>*</strong>languages with full audio support"
                        ),
                        "is_free": False,
                        "price_overview": {"currency": "USD", "initial": 5999},
                    },
                }
            },
        )
    )

    gog_client = GogClient(http)
    steam_client = SteamClient(http)

    items, _ = gog_client.fetch_catalog_page(page=1)
    assert len(items) == 1
    assert items[0].product_type == "game"
    assert items[0].platforms == ["windows", "mac"]
    assert items[0].features == ["Single-player", "Cloud saves"]
    assert items[0].languages == ["English"]
    assert items[0].base_price_usd == 59.99
    assert items[0].is_free is False

    gog_details = gog_client.fetch_product_details("1423049311", catalog_item=items[0])
    assert gog_details.platforms == ["windows"]
    assert gog_details.features == ["Single-player", "Cloud saves"]
    assert gog_details.languages == ["English", "polski", "Deutsch"]
    assert gog_details.base_price_usd == 59.99
    assert gog_details.is_free is False

    steam_details = steam_client.fetch_app_details(1091500)
    assert steam_details is not None
    assert steam_details.app_type == "game"
    assert steam_details.platforms == ["windows"]
    assert steam_details.supported_languages == ["English", "Polish", "German"]
    assert steam_details.base_price_usd == 59.99
    assert steam_details.is_free is False

    # Transient fields MUST NOT exist on persisted data/*.json schemas
    transient_only = {
        "platforms",
        "features",
        "languages",
        "supported_languages",
        "base_price_usd",
        "is_free",
    }
    for model_cls in (GogCatalogGameEntry, SteamToGogEntry, UnmatchedGogEntry):
        assert not (transient_only & set(model_cls.model_fields.keys()))
    http.close()


def test_scorer_rejects_sequel_and_soundtrack_mismatches() -> None:
    scorer = MatchScorer(enable_images=False)

    sequel_decision = scorer.score(
        _gog(
            title="The Witcher 2: Assassins of Kings Enhanced Edition",
            description="Geralt of Rivia investigates royal assassinations across Temeria.",
            release_date="2011-05-17",
            developers=["CD PROJEKT RED"],
            publishers=["CD PROJEKT RED"],
            genres=["RPG"],
            platforms=["windows"],
            languages=["English", "Polish"],
            base_price_usd=19.99,
            is_free=False,
        ),
        _steam(
            name="The Witcher 3: Wild Hunt",
            short_description="Geralt of Rivia explores the Northern Kingdoms.",
            release_date="May 18, 2015",
            developers=["CD PROJEKT RED"],
            publishers=["CD PROJEKT RED"],
            genres=["RPG"],
            platforms=["windows"],
            supported_languages=["English, Polish"],
            base_price_usd=39.99,
            is_free=False,
        ),
    )
    assert sequel_decision.matched is False
    assert sequel_decision.steam_appid is None
    assert sequel_decision.reason == "edition/sequel/content-type mismatch"

    ost_decision = scorer.score(
        _gog(
            title="Hollow Knight",
            description="Forge your own path in Hallownest, a vast ruined kingdom of insects.",
            release_date="2017-02-24",
            developers=["Team Cherry"],
            publishers=["Team Cherry"],
            genres=["Action", "Adventure"],
        ),
        _steam(
            name="Hollow Knight - Official Soundtrack",
            app_type="music",
            short_description="Original soundtrack for Hollow Knight by Christopher Larkin.",
            release_date="Feb 24, 2017",
            developers=["Team Cherry"],
            publishers=["Team Cherry"],
            genres=["Action", "Adventure"],
        ),
    )
    assert ost_decision.matched is False
    assert ost_decision.reason == "edition/sequel/content-type mismatch"

    unrelated_decision = scorer.score(
        _gog(
            title="Star Odyssey",
            description="Turn-based fleet tactics across deep space sectors.",
            release_date="2010-01-01",
            developers=["Nebula Works"],
            genres=["Strategy"],
        ),
        _steam(
            name="Space Laser Drift",
            short_description="Arcade neon car racing with synthwave tracks.",
            release_date="Jan 10, 2024",
            developers=["Speed Corp"],
            genres=["Racing"],
        ),
    )
    assert unrelated_decision.matched is False
    assert unrelated_decision.combined_score < 0.20
