"""Unit tests for LocalSteamIndex loading CSV/Parquet and searching by name only."""

from __future__ import annotations

from pathlib import Path

import polars as pl
import pytest

from good_old_finder.search.local_index import LocalSteamIndex


def _sample_dataframe() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "appid": [292030, 1091500, 620, 220, 1086940, 413150],
            "name": [
                "The Witcher 3: Wild Hunt",
                "Cyberpunk 2077",
                "Portal 2",
                "Half-Life 2",
                "Baldur's Gate 3",
                "Stardew Valley",
            ],
            # Extra metadata columns that MUST be ignored by LocalSteamIndex
            "description": ["ignore"] * 6,
            "price": [39.99] * 6,
            "genres": ["RPG"] * 6,
        }
    )


def test_local_index_loads_compact_csv_and_ignores_metadata(tmp_path: Path) -> None:
    compact_dir = tmp_path / "compact"
    compact_dir.mkdir()
    csv_path = compact_dir / "all_appid_name.csv"
    _sample_dataframe().write_csv(csv_path)

    index = LocalSteamIndex.from_file(tmp_path)
    assert len(index) == 6

    results = index.search("Witcher 3 Wild Hunt", top_k=3)
    assert len(results) >= 1
    assert results[0].appid == 292030
    assert results[0].name == "The Witcher 3: Wild Hunt"
    assert set(results[0].model_dump().keys()) == {"appid", "name"}


def test_local_index_loads_parquet(tmp_path: Path) -> None:
    parquet_dir = tmp_path / "parquet"
    parquet_dir.mkdir()
    parquet_path = parquet_dir / "all.parquet"
    _sample_dataframe().write_parquet(parquet_path)

    index = LocalSteamIndex.from_file(tmp_path)
    assert len(index) == 6

    results = index.search("Baldurs Gate 3", top_k=2)
    assert len(results) >= 1
    assert results[0].appid == 1086940


def test_local_index_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        LocalSteamIndex.from_file(tmp_path)
