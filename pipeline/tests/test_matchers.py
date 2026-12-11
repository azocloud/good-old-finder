"""Unit tests for all individual matching verifiers (title, description, date, metadata, images)."""

from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageDraw

from good_old_finder.matchers.description import DescriptionVerifier
from good_old_finder.matchers.images import ImageVerifier
from good_old_finder.matchers.metadata import MetadataVerifier
from good_old_finder.matchers.release_date import ReleaseDateVerifier, parse_release_date
from good_old_finder.matchers.title import TitleVerifier, normalize_title
from good_old_finder.models import GogFullDetails, SteamFullDetails


def _make_gog(**kwargs: object) -> GogFullDetails:
    defaults: dict[str, object] = {
        "gog_id": "1207664643",
        "title": "The Witcher 3: Wild Hunt",
        "url": "https://www.gog.com/en/game/the_witcher_3_wild_hunt",
    }
    defaults.update(kwargs)
    return GogFullDetails(**defaults)  # type: ignore[arg-type]


def _make_steam(**kwargs: object) -> SteamFullDetails:
    defaults: dict[str, object] = {
        "appid": 292030,
        "name": "The Witcher 3: Wild Hunt",
    }
    defaults.update(kwargs)
    return SteamFullDetails(**defaults)  # type: ignore[arg-type]


def _synthetic_artwork_bytes(size: tuple[int, int], variant: str = "scene") -> bytes:
    """Create a deterministic multi-element synthetic image in memory."""
    img = Image.new("RGB", (640, 360), (24, 34, 58) if variant == "scene" else (240, 220, 40))
    draw = ImageDraw.Draw(img)
    if variant == "scene":
        draw.rectangle([40, 60, 260, 300], fill=(210, 80, 45))
        draw.ellipse([320, 40, 580, 280], fill=(70, 190, 140))
        draw.polygon([(100, 340), (320, 120), (540, 340)], fill=(240, 210, 90))
    else:
        for i in range(0, 640, 40):
            draw.line([(i, 0), (640 - i, 360)], fill=(20, 20, 20), width=6)
        draw.rectangle([200, 80, 440, 280], fill=(30, 60, 200))
    resized = img.resize(size, Image.Resampling.LANCZOS)
    buf = BytesIO()
    resized.save(buf, format="PNG")
    return buf.getvalue()


def test_title_normalizer_and_verifier() -> None:
    assert normalize_title("The Witcher™ III: Wild Hunt - Complete Edition®") == (
        "the witcher 3 wild hunt"
    )
    assert normalize_title("Cyberpunk 2077© (Remastered)") == "cyberpunk 2077"

    verifier = TitleVerifier()
    exact = verifier.verify(
        _make_gog(title="The Witcher 3: Wild Hunt - GOTY Edition™"),
        _make_steam(name="The Witcher 3: Wild Hunt — Remastered"),
    )
    assert exact.available is True
    assert exact.score == 1.0

    sequel_mismatch = verifier.verify(
        _make_gog(title="Fallout 2"),
        _make_steam(name="Fallout 3"),
    )
    assert sequel_mismatch.score < 0.72

    empty = verifier.verify(_make_gog(title="™®"), _make_steam(name="Valid"))
    assert empty.available is False


def test_description_verifier() -> None:
    verifier = DescriptionVerifier()
    gog = _make_gog(
        description=(
            "<p>Play as <strong>Geralt of Rivia</strong>, a professional monster slayer "
            "exploring war-torn Northern Kingdoms and hunting dangerous beasts.</p>"
        )
    )
    steam_match = _make_steam(
        short_description=(
            "You are Geralt of Rivia, mercenary monster slayer exploring the "
            "war-torn Northern Kingdoms to hunt dangerous beasts."
        )
    )
    steam_other = _make_steam(
        short_description="Build modern skyscrapers, manage city traffic, and expand transit lines."
    )

    high = verifier.verify(gog, steam_match)
    low = verifier.verify(gog, steam_other)
    assert high.available is True
    assert high.score > 0.45
    assert low.score < 0.15

    missing = verifier.verify(_make_gog(description="<p>Short</p>"), steam_match)
    assert missing.available is False


def test_release_date_parser_and_verifier() -> None:
    assert parse_release_date("May 18, 2015") is not None
    assert parse_release_date("2016.05.12") is not None
    assert parse_release_date("2024") is not None
    assert parse_release_date("Q3 2025") is not None
    assert parse_release_date("2015-05-18T12:00:00Z") is not None
    assert parse_release_date("Coming Soon") is None

    verifier = ReleaseDateVerifier()
    # Prefers original release_date over store_release_date
    same = verifier.verify(
        _make_gog(release_date="2015.05.18", store_release_date="2020.01.01"),
        _make_steam(release_date="May 18, 2015"),
    )
    assert same.available is True
    assert same.score == 1.0

    quarter_overlap = verifier.verify(
        _make_gog(release_date="Q3 2025"),
        _make_steam(release_date="Aug 14, 2025"),
    )
    assert quarter_overlap.available is True
    assert quarter_overlap.score >= 0.85

    far_apart = verifier.verify(
        _make_gog(release_date="2005"),
        _make_steam(release_date="2024"),
    )
    assert far_apart.score == 0.0

    unavailable = verifier.verify(
        _make_gog(release_date=None, store_release_date=None),
        _make_steam(release_date="May 18, 2015"),
    )
    assert unavailable.available is False


def test_metadata_verifier() -> None:
    verifier = MetadataVerifier()
    match = verifier.verify(
        _make_gog(
            developers=["Larian Studios Inc."],
            publishers=["Larian Studios"],
            genres=["Role-Playing", "Adventure"],
            tags=["Single-player"],
        ),
        _make_steam(
            developers=["Larian Studios"],
            publishers=["Larian Studios GmbH"],
            genres=["RPG", "Adventure"],
            categories=["Single-player", "Steam Cloud"],
        ),
    )
    assert match.available is True
    assert match.score > 0.90

    mismatch = verifier.verify(
        _make_gog(developers=["Alpha Studio"], publishers=["Alpha Pub"], genres=["Racing"]),
        _make_steam(developers=["Omega Works"], publishers=["Omega Pub"], genres=["Puzzle"]),
    )
    assert mismatch.available is True
    assert mismatch.score < 0.30

    empty = verifier.verify(_make_gog(), _make_steam())
    assert empty.available is False


def test_image_verifier_multi_size_and_failures() -> None:
    gog_cover = _synthetic_artwork_bytes((600, 338), variant="scene")
    steam_header = _synthetic_artwork_bytes((460, 215), variant="scene")
    steam_ss1 = _synthetic_artwork_bytes((1920, 1080), variant="scene")
    other_img = _synthetic_artwork_bytes((600, 338), variant="other")

    fixtures = {
        "https://images.gog-statics.com/cover.png": gog_cover,
        "https://images.gog-statics.com/ss1_ggvgm.jpg": gog_cover,
        "https://shared.akamai.steamstatic.com/header.jpg": steam_header,
        "https://shared.akamai.steamstatic.com/ss1.jpg": steam_ss1,
        "https://shared.akamai.steamstatic.com/other.jpg": other_img,
        "https://shared.akamai.steamstatic.com/broken.jpg": b"not-an-image",
    }

    verifier = ImageVerifier(enabled=True, fetcher=lambda url: fixtures.get(url))
    matched = verifier.verify(
        _make_gog(
            cover_url="https://images.gog-statics.com/cover.png",
            screenshots=["https://images.gog-statics.com/ss1_ggvgm.jpg"],
        ),
        _make_steam(
            header_image="https://shared.akamai.steamstatic.com/header.jpg",
            screenshots=["https://shared.akamai.steamstatic.com/ss1.jpg"],
        ),
    )
    assert matched.available is True
    assert matched.score >= 0.85

    mismatched = verifier.verify(
        _make_gog(cover_url="https://images.gog-statics.com/cover.png"),
        _make_steam(header_image="https://shared.akamai.steamstatic.com/other.jpg"),
    )
    assert mismatched.available is True
    assert mismatched.score < 0.70

    broken = verifier.verify(
        _make_gog(cover_url="https://images.gog-statics.com/cover.png"),
        _make_steam(header_image="https://shared.akamai.steamstatic.com/broken.jpg"),
    )
    assert broken.available is False

    disabled = ImageVerifier(enabled=False, fetcher=lambda url: fixtures.get(url))
    disabled_res = disabled.verify(
        _make_gog(cover_url="https://images.gog-statics.com/cover.png"),
        _make_steam(header_image="https://shared.akamai.steamstatic.com/header.jpg"),
    )
    assert disabled_res.available is False
