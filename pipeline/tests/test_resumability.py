"""Unit tests for incremental checkpointing, crash/interrupt resumability, and early-stop."""

from __future__ import annotations

import json
import os
import signal
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from typer.testing import CliRunner

from good_old_finder.cli import app
from good_old_finder.matchers.scorer import MatchScorer
from good_old_finder.models import (
    CatalogSyncState,
    DecisionVerdict,
    GogCatalogCacheData,
    GogCatalogGameEntry,
    GogCatalogItem,
    GogFullDetails,
    InProgressRunState,
    ScoredCandidate,
    SteamCandidate,
    SteamFullDetails,
    SteamToGogData,
    UnmatchedGogData,
)
from good_old_finder.orchestrator import PipelineOrchestrator
from good_old_finder.storage.store import (
    assert_no_forbidden_keys,
    load_json_model,
    save_json_atomic,
)


class _FakeGogClient:
    """In-memory paginated GOG client supporting failure injection."""

    def __init__(
        self,
        pages: dict[int, list[GogCatalogItem]],
        details_by_id: dict[str, GogFullDetails] | None = None,
        total_pages: int | None = None,
        fail_on_detail_id: str | None = None,
        fail_exc: BaseException | None = None,
    ) -> None:
        self.pages = pages
        self.total_pages = total_pages if total_pages is not None else max(pages.keys(), default=1)
        self.details_by_id = details_by_id or {}
        self.fail_on_detail_id = fail_on_detail_id
        self.fail_exc = fail_exc or KeyboardInterrupt()
        self.fetched_pages: list[int] = []
        self.fetched_details: list[str] = []

    def fetch_catalog_page(
        self, page: int = 1, limit: int = 48
    ) -> tuple[list[GogCatalogItem], int]:
        del limit
        self.fetched_pages.append(page)
        return list(self.pages.get(page, [])), self.total_pages

    def fetch_product_details(
        self, gog_id: str, catalog_item: GogCatalogItem | None = None
    ) -> GogFullDetails:
        if self.fail_on_detail_id == gog_id:
            self.fail_on_detail_id = None
            raise self.fail_exc
        self.fetched_details.append(gog_id)
        if gog_id in self.details_by_id:
            return self.details_by_id[gog_id]
        title = catalog_item.title if catalog_item else f"Game {gog_id}"
        url = catalog_item.url if catalog_item else f"https://www.gog.com/en/game/game_{gog_id}"
        return GogFullDetails(
            gog_id=gog_id,
            title=title,
            url=url,
            description=f"Full adventure description for {title}.",
            developers=["Studio One"],
            publishers=["Studio One"],
            genres=["RPG"],
            release_date="2022.05.01",
        )


class _FakeSteamClient:
    """In-memory Steam client mapping exact game titles to Steam App IDs."""

    def __init__(self, by_title: dict[str, SteamFullDetails]) -> None:
        self.by_title = by_title
        self.by_appid = {d.appid: d for d in by_title.values()}

    def search_apps(self, query: str, limit: int = 5) -> list[SteamCandidate]:
        del limit
        found = self.by_title.get(query)
        return [SteamCandidate(appid=found.appid, name=found.name)] if found else []

    def fetch_app_details(self, appid: int) -> SteamFullDetails | None:
        return self.by_appid.get(appid)


def _make_item(gog_id: str, title: str) -> GogCatalogItem:
    slug = title.lower().replace(" ", "_").replace(":", "")
    return GogCatalogItem(
        gog_id=gog_id,
        title=title,
        url=f"https://www.gog.com/en/game/{slug}",
        release_date="2022.05.01",
        developers=["Studio One"],
        publishers=["Studio One"],
        genres=["RPG"],
    )


def _make_steam(appid: int, title: str) -> SteamFullDetails:
    return SteamFullDetails(
        appid=appid,
        name=title,
        short_description=f"Full adventure description for {title}.",
        developers=["Studio One"],
        publishers=["Studio One"],
        genres=["RPG"],
        release_date="May 1, 2022",
    )


def _make_dataset(tmp_path: Path, entries: list[tuple[int, str]]) -> Path:
    dataset_path = tmp_path / "all_appid_name.csv"
    pl.DataFrame(
        {
            "appid": [appid for appid, _ in entries],
            "name": [name for _, name in entries],
        }
    ).write_csv(dataset_path)
    return dataset_path


def test_seed_resume_skips_completed_pages_and_games(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    pages = {
        1: [_make_item("101", "Alpha Quest"), _make_item("102", "Beta Tactics")],
        2: [_make_item("103", "Gamma Drift"), _make_item("104", "Delta Forge")],
    }
    steam_map = {
        "Alpha Quest": _make_steam(1001, "Alpha Quest"),
        "Beta Tactics": _make_steam(1002, "Beta Tactics"),
        "Gamma Drift": _make_steam(1003, "Gamma Drift"),
        "Delta Forge": _make_steam(1004, "Delta Forge"),
    }
    dataset = _make_dataset(
        tmp_path, [(d.appid, d.name) for d in steam_map.values()]
    )

    gog1 = _FakeGogClient(pages, fail_on_detail_id="104", fail_exc=KeyboardInterrupt())
    orch1 = PipelineOrchestrator(
        data_dir=data_dir,
        gog_client=gog1,  # type: ignore[arg-type]
        steam_client=_FakeSteamClient(steam_map),  # type: ignore[arg-type]
        scorer=MatchScorer(enable_images=False),
        checkpoint_every=1,
    )
    t0 = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
    with pytest.raises(KeyboardInterrupt):
        orch1.seed(dataset_path=dataset, now=t0)

    # Page 1 + first item of page 2 were atomically flushed before interrupt
    mid_cache = load_json_model(data_dir / "gog_catalog_cache.json", GogCatalogCacheData)
    mid_steam = load_json_model(data_dir / "steam_to_gog.json", SteamToGogData)
    assert set(mid_cache.games.keys()) == {"101", "102", "103"}
    assert set(mid_steam.matches.keys()) == {"1001", "1002", "1003"}
    assert mid_cache.sync_state.last_completed_seed_at is None
    assert mid_cache.sync_state.in_progress_run == InProgressRunState(
        run_type="seed",
        started_at="2026-12-11T12:00:00Z",
        catalog_page=2,
        catalog_done=False,
    )

    # Resume: skips page 1 completely and skips already-done 103 on page 2
    gog2 = _FakeGogClient(pages)
    orch2 = PipelineOrchestrator(
        data_dir=data_dir,
        gog_client=gog2,  # type: ignore[arg-type]
        steam_client=_FakeSteamClient(steam_map),  # type: ignore[arg-type]
        scorer=MatchScorer(enable_images=False),
    )
    t1 = t0 + timedelta(minutes=10)
    summary = orch2.seed(dataset_path=dataset, now=t1)
    assert summary.resumed is True
    assert summary.catalog_pages_fetched == 1
    assert gog2.fetched_pages == [2]
    assert gog2.fetched_details == ["104"]
    assert summary.processed == 1
    assert summary.output_matches == 4

    final_cache = load_json_model(data_dir / "gog_catalog_cache.json", GogCatalogCacheData)
    assert final_cache.sync_state.in_progress_run is None
    assert final_cache.sync_state.last_completed_seed_at == "2026-12-11T12:10:00Z"


def test_seed_fresh_restarts_and_http_error_still_checkpoints(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    pages = {
        1: [_make_item("101", "Alpha Quest")],
        2: [_make_item("102", "Beta Tactics")],
    }
    steam_map = {
        "Alpha Quest": _make_steam(1001, "Alpha Quest"),
        "Beta Tactics": _make_steam(1002, "Beta Tactics"),
    }
    dataset = _make_dataset(tmp_path, [(1001, "Alpha Quest"), (1002, "Beta Tactics")])

    gog_err = _FakeGogClient(pages, fail_on_detail_id="102", fail_exc=RuntimeError("boom"))
    orch1 = PipelineOrchestrator(
        data_dir=data_dir,
        gog_client=gog_err,  # type: ignore[arg-type]
        steam_client=_FakeSteamClient(steam_map),  # type: ignore[arg-type]
        scorer=MatchScorer(enable_images=False),
        checkpoint_every=5,  # larger than 1, so finally must still flush item 101
    )
    with pytest.raises(RuntimeError, match="boom"):
        orch1.seed(dataset_path=dataset, now=datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC))

    assert (data_dir / "steam_to_gog.json").exists()
    assert (data_dir / "steam_to_gog_potential.json").exists()
    assert (data_dir / "unmatched_gog.json").exists()
    mid_cache = load_json_model(data_dir / "gog_catalog_cache.json", GogCatalogCacheData)
    assert set(mid_cache.games.keys()) == {"101"}
    assert mid_cache.sync_state.in_progress_run is not None
    assert mid_cache.sync_state.in_progress_run.catalog_page == 2

    # --fresh (resume=False) starts back at page 1
    gog_fresh = _FakeGogClient(pages)
    orch2 = PipelineOrchestrator(
        data_dir=data_dir,
        gog_client=gog_fresh,  # type: ignore[arg-type]
        steam_client=_FakeSteamClient(steam_map),  # type: ignore[arg-type]
        scorer=MatchScorer(enable_images=False),
    )
    summary = orch2.seed(
        dataset_path=dataset,
        now=datetime(2026, 12, 11, 13, 0, 0, tzinfo=UTC),
        resume=False,
    )
    assert summary.resumed is False
    assert gog_fresh.fetched_pages == [1, 2]
    assert gog_fresh.fetched_details == ["102"]


def test_update_resume_avoids_false_watermark_on_same_run_games(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    t_old = "2026-12-01T12:00:00Z"
    prior_games = {
        f"old{i}": GogCatalogGameEntry(
            gog_id=f"old{i}",
            title=f"Old Game {i}",
            url=f"https://www.gog.com/en/game/old_{i}",
            first_seen_at=t_old,
            last_seen_at=t_old,
            status="matched",
            steam_appid=9000 + i,
            match_score=0.98,
        )
        for i in range(1, 7)
    }
    save_json_atomic(
        data_dir / "gog_catalog_cache.json",
        GogCatalogCacheData(games=prior_games),
    )

    pages = {
        1: [_make_item("new1", "New Release 1"), _make_item("new2", "New Release 2")],
        # 4 new items on page 2 -> interrupt on 4th item after 3 items are already cached
        2: [
            _make_item("new3", "New Release 3"),
            _make_item("new4", "New Release 4"),
            _make_item("new5", "New Release 5"),
            _make_item("new6", "New Release 6"),
        ],
        3: [
            _make_item("new7", "New Release 7"),
            _make_item("old1", "Old Game 1"),
            _make_item("old2", "Old Game 2"),
            _make_item("old3", "Old Game 3"),
            _make_item("new_after_watermark", "Should Not Reach"),
        ],
        4: [_make_item("old4", "Old Game 4"), _make_item("old5", "Old Game 5")],
    }
    steam_map = {
        f"New Release {i}": _make_steam(2000 + i, f"New Release {i}") for i in range(1, 8)
    }

    gog1 = _FakeGogClient(pages, fail_on_detail_id="new6", fail_exc=KeyboardInterrupt())
    orch1 = PipelineOrchestrator(
        data_dir=data_dir,
        gog_client=gog1,  # type: ignore[arg-type]
        steam_client=_FakeSteamClient(steam_map),  # type: ignore[arg-type]
        scorer=MatchScorer(enable_images=False),
    )
    t_run = datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC)
    with pytest.raises(KeyboardInterrupt):
        orch1.update(now=t_run)

    mid_cache = load_json_model(data_dir / "gog_catalog_cache.json", GogCatalogCacheData)
    assert {"new1", "new2", "new3", "new4", "new5"}.issubset(mid_cache.games.keys())
    assert "new6" not in mid_cache.games
    assert mid_cache.sync_state.in_progress_run is not None
    assert mid_cache.sync_state.in_progress_run.catalog_page == 2
    assert mid_cache.sync_state.in_progress_run.started_at == "2026-12-11T12:00:00Z"

    # Resume later: skip page 1, do not false-stop on new3..new5 (first_seen_at == started_at),
    # finish new6 on page 2, process new7 on page 3, stop at 3-known watermark, never fetch page 4!
    gog2 = _FakeGogClient(pages)
    orch2 = PipelineOrchestrator(
        data_dir=data_dir,
        gog_client=gog2,  # type: ignore[arg-type]
        steam_client=_FakeSteamClient(steam_map),  # type: ignore[arg-type]
        scorer=MatchScorer(enable_images=False),
    )
    summary = orch2.update(now=t_run + timedelta(minutes=5))
    assert summary.resumed is True
    assert gog2.fetched_pages == [2, 3]
    assert gog2.fetched_details == ["new6", "new7"]
    assert summary.processed == 2

    final_cache = load_json_model(data_dir / "gog_catalog_cache.json", GogCatalogCacheData)
    assert "new_after_watermark" not in final_cache.games
    assert final_cache.sync_state.in_progress_run is None
    assert final_cache.sync_state.last_completed_update_at == "2026-12-11T12:05:00Z"


def test_weekly_update_early_stop_fetches_only_page_1_of_100(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    t_old = "2026-12-01T12:00:00Z"
    prior_games = {
        f"old{i}": GogCatalogGameEntry(
            gog_id=f"old{i}",
            title=f"Old Game {i}",
            url=f"https://www.gog.com/en/game/old_{i}",
            first_seen_at=t_old,
            last_seen_at=t_old,
            status="matched",
            steam_appid=5000 + i,
            match_score=0.98,
        )
        for i in range(1, 5)
    }
    save_json_atomic(
        data_dir / "gog_catalog_cache.json",
        GogCatalogCacheData(games=prior_games),
    )

    pages = {
        1: [
            _make_item("new1", "Fresh Weekly Drop"),
            _make_item("old1", "Old Game 1"),
            _make_item("old2", "Old Game 2"),
            _make_item("old3", "Old Game 3"),
        ],
        2: [_make_item("should_not_fetch", "Should Not Fetch")],
    }
    steam_map = {"Fresh Weekly Drop": _make_steam(6001, "Fresh Weekly Drop")}
    gog = _FakeGogClient(pages, total_pages=100)
    orch = PipelineOrchestrator(
        data_dir=data_dir,
        gog_client=gog,  # type: ignore[arg-type]
        steam_client=_FakeSteamClient(steam_map),  # type: ignore[arg-type]
        scorer=MatchScorer(enable_images=False),
    )
    summary = orch.update(now=datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC))
    assert summary.catalog_pages_fetched == 1
    assert gog.fetched_pages == [1]
    assert summary.processed == 1
    assert summary.matched == 1


def test_update_resume_skips_catalog_scan_when_catalog_done(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    cache = GogCatalogCacheData(
        sync_state=CatalogSyncState(
            in_progress_run=InProgressRunState(
                run_type="update",
                started_at="2026-12-11T12:00:00Z",
                catalog_page=4,
                catalog_done=True,
            )
        ),
        games={
            "50": GogCatalogGameEntry(
                gog_id="50",
                title="Pending Game",
                url="https://www.gog.com/en/game/pending_game",
                first_seen_at="2026-12-01T12:00:00Z",
                last_seen_at="2026-12-01T12:00:00Z",
                status="matched",
                steam_appid=7050,
                match_score=0.70,
                decision_verified=False,
            )
        },
    )
    save_json_atomic(data_dir / "gog_catalog_cache.json", cache)
    gog = _FakeGogClient({1: [_make_item("999", "Never Fetched")]})
    orch = PipelineOrchestrator(
        data_dir=data_dir,
        gog_client=gog,  # type: ignore[arg-type]
        steam_client=_FakeSteamClient({}),  # type: ignore[arg-type]
        scorer=MatchScorer(enable_images=False),
    )
    summary = orch.update(now=datetime(2026, 12, 11, 12, 5, 0, tzinfo=UTC))
    assert summary.resumed is True
    assert summary.catalog_pages_fetched == 0
    assert gog.fetched_pages == []
    final_cache = load_json_model(data_dir / "gog_catalog_cache.json", GogCatalogCacheData)
    assert final_cache.sync_state.in_progress_run is None


def test_verify_pending_resumes_only_unverified_entries(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    t_old = "2026-12-01T12:00:00Z"
    cache = GogCatalogCacheData(
        games={
            "10": GogCatalogGameEntry(
                gog_id="10",
                title="Pending Alpha",
                url="https://www.gog.com/en/game/pending_alpha",
                first_seen_at=t_old,
                last_seen_at=t_old,
                status="matched",
                steam_appid=7010,
                match_score=0.80,
                decision_verified=False,
            ),
            "20": GogCatalogGameEntry(
                gog_id="20",
                title="Pending Beta",
                url="https://www.gog.com/en/game/pending_beta",
                first_seen_at=t_old,
                last_seen_at=t_old,
                status="matched",
                steam_appid=7020,
                match_score=0.80,
                decision_verified=False,
            ),
        }
    )
    save_json_atomic(data_dir / "gog_catalog_cache.json", cache)

    class _InterruptingVerifier:
        model_name = "vllm-sr/d3-mini"

        def __init__(self, fail_on_id: str | None = None) -> None:
            self.fail_on_id = fail_on_id
            self.called_ids: list[str] = []

        def decide(
            self,
            gog: GogFullDetails,
            candidates: list[ScoredCandidate],
            *,
            include_images: bool = True,
        ) -> DecisionVerdict:
            del include_images
            if gog.gog_id == self.fail_on_id:
                raise KeyboardInterrupt()
            self.called_ids.append(gog.gog_id)
            return DecisionVerdict(
                selected_appid=candidates[0].steam.appid,
                is_match=True,
                confidence=0.88,
                model_name=self.model_name,
                reason="confirmed",
            )

    steam_map = {
        "Pending Alpha": SteamFullDetails(
            appid=7010,
            name="Pending Alpha",
            short_description="Completely different summary text.",
            developers=["Different Studio"],
            publishers=["Different Pub"],
            genres=["Puzzle"],
            release_date="Jan 1, 2019",
        ),
        "Pending Beta": SteamFullDetails(
            appid=7020,
            name="Pending Beta",
            short_description="Completely different summary text.",
            developers=["Different Studio"],
            publishers=["Different Pub"],
            genres=["Puzzle"],
            release_date="Jan 1, 2019",
        ),
    }
    v1 = _InterruptingVerifier(fail_on_id="20")
    orch1 = PipelineOrchestrator(
        data_dir=data_dir,
        gog_client=_FakeGogClient({}),  # type: ignore[arg-type]
        steam_client=_FakeSteamClient(steam_map),  # type: ignore[arg-type]
        scorer=MatchScorer(enable_images=False),
        decision_verifier=v1,
    )
    with pytest.raises(KeyboardInterrupt):
        orch1.verify_pending(now=datetime(2026, 12, 11, 12, 0, 0, tzinfo=UTC))

    assert v1.called_ids == ["10"]
    mid_cache = load_json_model(data_dir / "gog_catalog_cache.json", GogCatalogCacheData)
    assert mid_cache.games["10"].decision_verified is True
    assert mid_cache.games["20"].decision_verified is False

    # Resume verify_pending: must skip "10" and verify only "20"
    v2 = _InterruptingVerifier(fail_on_id=None)
    orch2 = PipelineOrchestrator(
        data_dir=data_dir,
        gog_client=_FakeGogClient({}),  # type: ignore[arg-type]
        steam_client=_FakeSteamClient(steam_map),  # type: ignore[arg-type]
        scorer=MatchScorer(enable_images=False),
        decision_verifier=v2,
    )
    summary = orch2.verify_pending(now=datetime(2026, 12, 11, 12, 1, 0, tzinfo=UTC))
    assert v2.called_ids == ["20"]
    assert summary.decision_backfilled == 1


def test_sync_state_forbidden_keys_and_backwards_compat(tmp_path: Path) -> None:
    # Backwards-compatible load of cache JSON lacking sync_state
    legacy_path = tmp_path / "legacy_cache.json"
    legacy_path.write_text(
        json.dumps(
            {
                "version": 1,
                "updated_at": "2026-12-11T12:00:00Z",
                "games": {},
            }
        ),
        encoding="utf-8",
    )
    loaded = load_json_model(legacy_path, GogCatalogCacheData)
    assert loaded.sync_state == CatalogSyncState()

    cache_with_state = GogCatalogCacheData(
        sync_state=CatalogSyncState(
            last_completed_seed_at="2026-12-10T12:00:00Z",
            last_completed_update_at="2026-12-11T12:00:00Z",
            in_progress_run=InProgressRunState(
                run_type="update",
                started_at="2026-12-12T12:00:00Z",
                catalog_page=3,
                catalog_done=False,
            ),
        )
    )
    out_path = tmp_path / "gog_catalog_cache.json"
    save_json_atomic(out_path, cache_with_state)
    raw = json.loads(out_path.read_text(encoding="utf-8"))
    assert_no_forbidden_keys(raw)
    assert raw["sync_state"]["in_progress_run"]["catalog_page"] == 3


def test_cli_resumability_flags_and_interrupt_exit_130(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runner = CliRunner()
    for subcmd in ("seed", "update"):
        help_res = runner.invoke(app, [subcmd, "--help"])
        assert help_res.exit_code == 0, help_res.stdout
        assert "--checkpoint-every" in help_res.stdout
        assert "--resume" in help_res.stdout
        assert "--fresh" in help_res.stdout

    vp_help = runner.invoke(app, ["verify-pending", "--help"])
    assert vp_help.exit_code == 0, vp_help.stdout
    assert "--checkpoint-every" in vp_help.stdout

    # Validation rejects --checkpoint-every 0
    bad_res = runner.invoke(app, ["update", "--checkpoint-every", "0"])
    assert bad_res.exit_code != 0

    # Interrupt (SIGTERM -> KeyboardInterrupt) exits 130 with resume instructions
    data_dir = tmp_path / "cli-data"

    class _InterruptOrch:
        def update(self, **kwargs: Any) -> Any:
            assert kwargs["checkpoint_every"] == 2
            assert kwargs["resume"] is False
            os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(
        "good_old_finder.cli._build_orchestrator", lambda *a, **kw: _InterruptOrch()
    )
    res = runner.invoke(
        app,
        [
            "update",
            "--data-dir",
            str(data_dir),
            "--checkpoint-every",
            "2",
            "--fresh",
        ],
    )
    assert res.exit_code == 130
    assert "Interrupted update" in res.stdout
    assert "atomic checkpoint saved" in res.stdout
    assert "--fresh" in res.stdout

    # Ensure UnmatchedGogData model load works cleanly when empty
    assert load_json_model(data_dir / "unmatched_gog.json", UnmatchedGogData).entries == {}
