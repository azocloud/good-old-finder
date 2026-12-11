"""Minimal local Steam title index using kolioaris/steam-games (AppID + name ONLY)."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import Path

import polars as pl
from rapidfuzz import fuzz

from good_old_finder.models import SteamCandidate

_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")
_WHITESPACE_RE = re.compile(r"\s+")

_CANDIDATE_FILES = (
    Path("compact/all_appid_name.csv"),
    Path("all_appid_name.csv"),
    Path("parquet/all.parquet"),
    Path("all.parquet"),
)
_APPID_COLUMNS = ("appid", "app_id", "steam_appid", "id")
_NAME_COLUMNS = ("name", "title")


def _normalize_for_index(text: str) -> str:
    lowered = text.lower().replace("™", "").replace("®", "").replace("©", "")
    cleaned = _NON_ALNUM_RE.sub(" ", lowered)
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def _extract_trigrams(text: str) -> set[str]:
    padded = f"  {text} "
    if len(padded) < 3:
        return {padded} if padded.strip() else set()
    return {padded[i : i + 3] for i in range(len(padded) - 2)}


def resolve_dataset_path(path: Path) -> Path:
    """Resolve a dataset directory or file path to a CSV or Parquet file."""
    if path.is_file():
        return path
    if path.is_dir():
        for rel in _CANDIDATE_FILES:
            candidate = path / rel
            if candidate.is_file():
                return candidate
    raise FileNotFoundError(
        f"No supported Steam dataset file (all_appid_name.csv / all.parquet) found at {path}"
    )


def _pick_column(columns: list[str], candidates: tuple[str, ...]) -> str:
    lower_map = {col.lower(): col for col in columns}
    for cand in candidates:
        if cand in lower_map:
            return lower_map[cand]
    raise ValueError(f"Expected one of columns {candidates}, found {columns}")


class LocalSteamIndex:
    """Inverted token + trigram index over Steam (appid, name) pairs with rapidfuzz rerank."""

    def __init__(self, entries: list[tuple[int, str]]) -> None:
        self._entries: list[tuple[int, str, str]] = []
        self._token_index: dict[str, list[int]] = defaultdict(list)
        self._trigram_index: dict[str, list[int]] = defaultdict(list)

        for appid, raw_name in entries:
            name = raw_name.strip()
            if not name:
                continue
            norm = _normalize_for_index(name)
            if not norm:
                continue
            idx = len(self._entries)
            self._entries.append((int(appid), name, norm))
            for token in set(norm.split()):
                self._token_index[token].append(idx)
            for tri in _extract_trigrams(norm):
                self._trigram_index[tri].append(idx)

    def __len__(self) -> int:
        return len(self._entries)

    @classmethod
    def from_file(cls, path: Path) -> LocalSteamIndex:
        """Load ONLY appid and name columns from a local CSV or Parquet dataset."""
        resolved = resolve_dataset_path(path)
        suffix = resolved.suffix.lower()
        if suffix == ".csv":
            lf = pl.scan_csv(resolved)
        elif suffix == ".parquet":
            lf = pl.scan_parquet(resolved)
        else:
            raise ValueError(f"Unsupported dataset extension {resolved.suffix!r} for {resolved}")

        schema_names = lf.collect_schema().names()
        appid_col = _pick_column(schema_names, _APPID_COLUMNS)
        name_col = _pick_column(schema_names, _NAME_COLUMNS)

        df = (
            lf.select(
                pl.col(appid_col).cast(pl.Int64, strict=False).alias("appid"),
                pl.col(name_col).cast(pl.Utf8, strict=False).alias("name"),
            )
            .drop_nulls()
            .collect()
        )
        entries: list[tuple[int, str]] = [
            (int(appid), str(name)) for appid, name in df.iter_rows()
        ]
        return cls(entries)

    def search(
        self, query: str, top_k: int = 5, shortlist_size: int = 150
    ) -> list[SteamCandidate]:
        """Return top-K SteamCandidate matches using name similarity only."""
        norm_query = _normalize_for_index(query)
        if not norm_query or not self._entries:
            return []

        hit_counts: Counter[int] = Counter()
        for token in set(norm_query.split()):
            for idx in self._token_index.get(token, ()):
                hit_counts[idx] += 3
        for tri in _extract_trigrams(norm_query):
            for idx in self._trigram_index.get(tri, ()):
                hit_counts[idx] += 1

        if not hit_counts:
            return []

        shortlist = [idx for idx, _ in hit_counts.most_common(shortlist_size)]
        scored: list[tuple[float, int, str]] = []
        for idx in shortlist:
            appid, raw_name, norm_name = self._entries[idx]
            score = 0.6 * fuzz.WRatio(norm_query, norm_name) + 0.4 * fuzz.token_sort_ratio(
                norm_query, norm_name
            )
            scored.append((score, appid, raw_name))

        scored.sort(key=lambda item: (-item[0], item[1]))
        return [
            SteamCandidate(appid=appid, name=raw_name)
            for _, appid, raw_name in scored[:top_k]
        ]
