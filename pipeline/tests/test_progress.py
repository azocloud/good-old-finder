"""Tests for Rich progress bars, verbose/quiet logging, and orchestrator instrumentation."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from io import StringIO
from pathlib import Path

import httpx
import polars as pl
import respx
from rich.console import Console
from typer.testing import CliRunner

from good_old_finder.cli import app
from good_old_finder.clients.gog import GogClient
from good_old_finder.clients.steam import SteamClient
from good_old_finder.matchers.scorer import MatchScorer
from good_old_finder.models import (
    DecisionVerdict,
    GogCatalogItem,
    GogFullDetails,
    MatchDecision,
    ScoredCandidate,
    VerifierScore,
)
from good_old_finder.orchestrator import PipelineOrchestrator
from good_old_finder.progress import PhaseHandle, RichProgressReporter
from good_old_finder.rate_limiter import PerHostRateLimiter, PoliteHttpClient


class _RecordingPhase:
    def __init__(self, label: str, total: int | None, events: list[str]) -> None:
        self._label = label
        self._events = events
        self.advances = 0
        self.totals: list[int | None] = [total]

    def advance(self, amount: int = 1, *, status: str | None = None) -> None:
        self.advances += amount
        if status:
            self._events.append(f"advance:{self._label}:{status}")

    def set_total(self, total: int | None) -> None:
        self.totals.append(total)

    def set_status(self, status: str) -> None:
        self._events.append(f"status:{self._label}:{status}")


class _RecordingReporter:
    def __init__(self) -> None:
        self.infos: list[str] = []
        self.details: list[str] = []
        self.warnings: list[str] = []
        self.decisions: list[tuple[str, str]] = []
        self.phases: list[tuple[str, _RecordingPhase]] = []
        self.events: list[str] = []

    def info(self, message: str) -> None:
        self.infos.append(message)

    def detail(self, message: str) -> None:
        self.details.append(message)

    def warning(self, message: str) -> None:
        self.warnings.append(message)

    def log_decision(
        self,
        item: GogCatalogItem,
        decision: MatchDecision,
        *,
        manual_status: str | None = None,
        next_check_at: str | None = None,
    ) -> None:
        tag = manual_status or decision.match_tier
        self.decisions.append((item.gog_id, tag))

    @contextmanager
    def phase(self, label: str, total: int | None = None) -> Iterator[PhaseHandle]:
        handle = _RecordingPhase(label, total, self.events)
        self.phases.append((label, handle))
        yield handle


def test_rich_progress_reporter_modes() -> None:
    buf = StringIO()
    console = Console(file=buf, force_terminal=False, color_system=None, width=120)
    reporter = RichProgressReporter(verbose=False, quiet=False, console=console)

    item = GogCatalogItem(
        gog_id="1207664643",
        title="Game [Deluxe]",
        url="https://www.gog.com/en/game/game_deluxe",
    )
    match = MatchDecision(
        gog_id="1207664643",
        steam_appid=292030,
        matched=True,
        match_tier="primary",
        combined_score=0.94,
        decision_verified=True,
        decision_model="vllm-sr/d3-mini",
        verifier_scores={"title": VerifierScore(name="title", score=0.98)},
    )
    unmatched = MatchDecision(
        gog_id="99",
        steam_appid=None,
        matched=False,
        match_tier="none",
        combined_score=0.12,
        reason="no Steam candidates found",
    )
    with reporter.phase("Seeding GOG catalog", total=2) as bar:
        reporter.info("Fetching GOG catalog page 1...")
        reporter.detail("hidden unless verbose")
        reporter.warning("store.steampowered.com returned HTTP 429; retrying in 1.0s (1/3)")
        reporter.log_decision(item, match)
        bar.advance(1, status="matched=1")
        reporter.log_decision(
            GogCatalogItem(gog_id="99", title="GOG Only", url="https://www.gog.com/en/game/only"),
            unmatched,
            next_check_at="2026-12-18T12:00:00Z",
        )
        bar.advance(1, status="matched=1 unmatched=1")

    out = buf.getvalue()
    assert "[info] Fetching GOG catalog page 1..." in out
    assert "[warn] store.steampowered.com returned HTTP 429" in out
    assert "[MATCH] GOG 1207664643 (Game [Deluxe]) -> Steam 292030" in out
    assert "via vllm-sr/d3-mini" in out
    assert "[UNMATCHED] GOG 99 (GOG Only)" in out
    assert "next_check=2026-12-18T12:00:00Z" in out
    assert "hidden unless verbose" not in out
    assert "verifiers:" not in out

    # Verbose mode prints details and verifier scores
    vbuf = StringIO()
    vconsole = Console(file=vbuf, force_terminal=False, color_system=None, width=120)
    vreporter = RichProgressReporter(verbose=True, quiet=False, console=vconsole)
    vreporter.detail("candidate shortlist: 3")
    vreporter.log_decision(item, match)
    vout = vbuf.getvalue()
    assert "candidate shortlist: 3" in vout
    assert "verifiers: title=0.98" in vout

    # Quiet mode suppresses everything
    qbuf = StringIO()
    qconsole = Console(file=qbuf, force_terminal=False, color_system=None, width=120)
    qreporter = RichProgressReporter(verbose=True, quiet=True, console=qconsole)
    with qreporter.phase("Quiet", total=1) as qbar:
        qreporter.info("ignored")
        qreporter.warning("ignored")
        qreporter.detail("ignored")
        qreporter.log_decision(item, match)
        qbar.advance(1, status="x")
    assert qbuf.getvalue() == ""


@respx.mock
def test_orchestrator_emits_progress_and_http_retry_warnings(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    dataset_path = tmp_path / "all_appid_name.csv"
    pl.DataFrame({"appid": [292030], "name": ["The Witcher 3: Wild Hunt"]}).write_csv(dataset_path)

    respx.get("https://catalog.gog.com/v1/catalog").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "2"}),
            httpx.Response(
                200,
                json={
                    "pages": 1,
                    "products": [
                        {
                            "id": "1207664643",
                            "title": "The Witcher 3: Wild Hunt",
                            "storeLink": "https://www.gog.com/en/game/the_witcher_3_wild_hunt",
                            "releaseDate": "2015.05.18",
                            "developers": ["CD PROJEKT RED"],
                            "publishers": ["CD PROJEKT RED"],
                            "genres": [{"name": "RPG"}],
                        }
                    ],
                },
            ),
        ]
    )
    respx.get("https://api.gog.com/products/1207664643").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 1207664643,
                "title": "The Witcher 3: Wild Hunt",
                "description": {"lead": "Open world monster hunting RPG."},
            },
        )
    )
    respx.get("https://store.steampowered.com/api/appdetails").mock(
        return_value=httpx.Response(
            200,
            json={
                "292030": {
                    "success": True,
                    "data": {
                        "name": "The Witcher 3: Wild Hunt",
                        "short_description": "Open world monster hunting RPG.",
                        "release_date": {"coming_soon": False, "date": "May 18, 2015"},
                        "developers": ["CD PROJEKT RED"],
                        "publishers": ["CD PROJEKT RED"],
                        "genres": [{"description": "RPG"}],
                    },
                }
            },
        )
    )

    reporter = _RecordingReporter()
    now = [100.0]
    limiter = PerHostRateLimiter(
        clock=lambda: now[0],
        sleep_fn=lambda s: now.__setitem__(0, now[0] + s),
    )
    http = PoliteHttpClient(
        rate_limiter=limiter,
        sleep_fn=lambda s: now.__setitem__(0, now[0] + s),
        on_retry=lambda host, status, delay, attempt, max_r: reporter.warning(
            f"{host} HTTP {status} retry {attempt}/{max_r} in {delay:.1f}s"
        ),
    )

    class _DummyVerifier:
        model_name = "vllm-sr/d3-mini"

        def decide(
            self,
            gog: GogFullDetails,
            candidates: list[ScoredCandidate],
            *,
            include_images: bool = True,
        ) -> DecisionVerdict:
            return DecisionVerdict(
                selected_appid=candidates[0].steam.appid,
                is_match=True,
                confidence=0.9,
                model_name=self.model_name,
            )

    orch = PipelineOrchestrator(
        data_dir=data_dir,
        gog_client=GogClient(http),
        steam_client=SteamClient(http),
        scorer=MatchScorer(enable_images=False, http=http),
        reporter=reporter,
    )
    orch.seed(dataset_path=dataset_path)

    assert any("HTTP 429" in w for w in reporter.warnings)
    assert any("Indexed 1 Steam titles" in msg for msg in reporter.infos)
    assert reporter.phases[0][0] == "Seeding GOG catalog"
    assert reporter.phases[0][1].advances == 1
    assert reporter.decisions == [("1207664643", "primary")]

    # Backfill verify_pending also opens Decision 3.0 backfill phase
    orch.decision_verifier = _DummyVerifier()
    orch.verify_pending()
    # 1207664643 was matched without decision model -> decision_verified=False -> backfilled
    assert any(label == "Decision backfill (vllm-sr/d3-mini)" for label, _ in reporter.phases)
    http.close()


def test_cli_demo_prints_progress_by_default_and_respects_quiet(tmp_path: Path) -> None:
    runner = CliRunner()
    d1 = tmp_path / "demo_verbose"
    res_default = runner.invoke(
        app,
        ["demo", "--limit", "2", "--output-dir", str(d1), "--offline", "--no-images"],
    )
    assert res_default.exit_code == 0, res_default.output
    assert "[info]" in res_default.output
    assert "[MATCH]" in res_default.output
    assert "Demo complete (offline): processed=2" in res_default.output

    d2 = tmp_path / "demo_quiet"
    res_quiet = runner.invoke(
        app,
        ["demo", "--limit", "2", "--output-dir", str(d2), "--offline", "--no-images", "--quiet"],
    )
    assert res_quiet.exit_code == 0, res_quiet.output
    assert "[info]" not in res_quiet.output
    assert "[MATCH]" not in res_quiet.output
    assert "Demo complete (offline): processed=2" in res_quiet.output


# Keep unused typing import clean if needed
assert AbstractContextManager is not None
