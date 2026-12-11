"""Release date parser and proximity verifier."""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime

from good_old_finder.models import GogFullDetails, SteamFullDetails, VerifierScore

_ISO_DATE_RE = re.compile(r"^(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})(?:[T\s].*)?$")
_YEAR_ONLY_RE = re.compile(r"^(\d{4})$")
_QUARTER_RE = re.compile(r"^(?:q([1-4])\s*(\d{4})|(\d{4})\s*q([1-4]))$", re.IGNORECASE)
_MONTH_YEAR_RE = re.compile(r"^([A-Za-z]+)\s+(\d{4})$")
_DATE_FORMATS = ("%b %d, %Y", "%B %d, %Y", "%d %b, %Y", "%d %B, %Y", "%d %b %Y", "%d %B %Y")


@dataclass(frozen=True)
class ParsedDateRange:
    """Inclusive date span representing day, month, quarter, or year precision."""

    start: date
    end: date
    precision: str


def parse_release_date(raw: str | None) -> ParsedDateRange | None:
    """Parse common GOG/Steam release date strings into an inclusive date span."""
    if not raw:
        return None
    text = raw.strip()
    if not text or text.lower() in {"tba", "tbd", "coming soon", "to be announced"}:
        return None

    iso_match = _ISO_DATE_RE.match(text)
    if iso_match:
        try:
            dt = date(int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3)))
            return ParsedDateRange(start=dt, end=dt, precision="day")
        except ValueError:
            return None

    year_match = _YEAR_ONLY_RE.match(text)
    if year_match:
        year = int(year_match.group(1))
        return ParsedDateRange(start=date(year, 1, 1), end=date(year, 12, 31), precision="year")

    quarter_match = _QUARTER_RE.match(text)
    if quarter_match:
        q = int(quarter_match.group(1) or quarter_match.group(4))
        year = int(quarter_match.group(2) or quarter_match.group(3))
        start_month = (q - 1) * 3 + 1
        end_month = start_month + 2
        end_day = calendar.monthrange(year, end_month)[1]
        return ParsedDateRange(
            start=date(year, start_month, 1),
            end=date(year, end_month, end_day),
            precision="quarter",
        )

    for fmt in _DATE_FORMATS:
        try:
            dt = datetime.strptime(text, fmt).date()
            return ParsedDateRange(start=dt, end=dt, precision="day")
        except ValueError:
            continue

    month_year_match = _MONTH_YEAR_RE.match(text)
    if month_year_match:
        month_name, year_str = month_year_match.group(1), month_year_match.group(2)
        for fmt in ("%b %Y", "%B %Y"):
            try:
                parsed = datetime.strptime(f"{month_name} {year_str}", fmt).date()
                last_day = calendar.monthrange(parsed.year, parsed.month)[1]
                return ParsedDateRange(
                    start=date(parsed.year, parsed.month, 1),
                    end=date(parsed.year, parsed.month, last_day),
                    precision="month",
                )
            except ValueError:
                continue

    return None


def _interval_distance_days(a: ParsedDateRange, b: ParsedDateRange) -> int:
    if a.end < b.start:
        return (b.start - a.end).days
    if b.end < a.start:
        return (a.start - b.end).days
    return 0


def _score_distance_days(days: int, imprecise: bool) -> float:
    if days == 0:
        return 0.88 if imprecise else 1.0
    if days <= 7:
        return 0.98
    if days <= 30:
        return 0.92
    if days <= 90:
        return 0.80
    if days <= 365:
        return 0.60
    if days <= 730:
        return 0.30
    return max(0.0, 0.30 * (1.0 - (days - 730) / 1095.0))


class ReleaseDateVerifier:
    """Verifies release-date proximity, preferring original GOG releaseDate."""

    name: str = "release_date"

    def verify(self, gog: GogFullDetails, steam: SteamFullDetails) -> VerifierScore:
        """Compare parsed GOG and Steam release dates."""
        gog_raw = gog.release_date or gog.store_release_date
        gog_parsed = parse_release_date(gog_raw)
        if gog_parsed is None and gog.release_date and gog.store_release_date:
            gog_parsed = parse_release_date(gog.store_release_date)

        steam_parsed = None if steam.coming_soon and not steam.release_date else parse_release_date(
            steam.release_date
        )

        if gog_parsed is None or steam_parsed is None:
            return VerifierScore(
                name=self.name,
                score=0.0,
                available=False,
                details=f"unparseable dates: gog={gog_raw!r}, steam={steam.release_date!r}",
            )

        distance = _interval_distance_days(gog_parsed, steam_parsed)
        imprecise = gog_parsed.precision != "day" or steam_parsed.precision != "day"
        score = round(max(0.0, min(1.0, _score_distance_days(distance, imprecise))), 4)
        return VerifierScore(
            name=self.name,
            score=score,
            available=True,
            details=f"gap_days={distance} ({gog_raw!r} vs {steam.release_date!r})",
        )
