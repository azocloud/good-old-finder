"""Typer CLI entry point for `gof-pipeline`."""

from __future__ import annotations

import json
import signal
import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from types import FrameType
from typing import Annotated, NoReturn

import typer

from good_old_finder.catalog_audit import sync_missing_catalog_games
from good_old_finder.clients.gog import GogClient
from good_old_finder.clients.steam import SteamClient
from good_old_finder.matchers.decision_model import (
    DEFAULT_DECISION_MODEL_ID,
    DEFAULT_MIN_NOUL_PROBABILITY,
    D3DecisionVerifier,
    detect_gpu_environment,
)
from good_old_finder.matchers.scorer import MatchScorer
from good_old_finder.models import SteamToGogData
from good_old_finder.orchestrator import PipelineOrchestrator
from good_old_finder.progress import ProgressReporter, RichProgressReporter
from good_old_finder.rate_limiter import PoliteHttpClient
from good_old_finder.storage.match_log import (
    DEFAULT_MATCH_LOG_FILENAME,
    MatchAuditLog,
    format_audit_entry,
)
from good_old_finder.storage.retry_schedule import DEFAULT_RETRY_BATCH_SIZE
from good_old_finder.storage.store import DataStore, load_json_model

app = typer.Typer(
    name="gof-pipeline",
    help="Good Old Finder: GOG-to-Steam matching and minimal-cache pipeline.",
    no_args_is_help=True,
)


@contextmanager
def _sigterm_as_keyboard_interrupt() -> Iterator[None]:
    """Translate SIGTERM into KeyboardInterrupt so finally blocks flush checkpoints."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def _handle_sigterm(_signum: int, _frame: FrameType | None) -> None:
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, _handle_sigterm)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def _validate_checkpoint_every(value: int) -> int:
    if value < 1:
        raise typer.BadParameter("must be >= 1")
    return value


def _validate_non_negative(value: int) -> int:
    if value < 0:
        raise typer.BadParameter("must be >= 0")
    return value


def _exit_on_interrupt(command_name: str, data_dir: Path) -> NoReturn:
    resume_cmd = f"gof-pipeline {command_name} --data-dir {data_dir}"
    if command_name in {"seed", "update"}:
        typer.echo(
            f"\nInterrupted {command_name}: atomic checkpoint saved in {data_dir}. "
            f"Re-run `{resume_cmd}` to resume (or pass `--fresh` to restart)."
        )
    else:
        typer.echo(
            f"\nInterrupted {command_name}: atomic checkpoint saved in {data_dir}. "
            f"Re-run `{resume_cmd}` to continue."
        )
    raise typer.Exit(code=130)


def _make_reporter(verbose: bool, quiet: bool) -> RichProgressReporter:
    return RichProgressReporter(verbose=verbose, quiet=quiet)


def _make_http(reporter: ProgressReporter) -> PoliteHttpClient:
    def _on_retry(
        host: str, status_code: int, delay: float, attempt: int, max_retries: int
    ) -> None:
        reason = f"HTTP {status_code}" if status_code else "network error"
        reporter.warning(
            f"{host} returned {reason}; retrying in {delay:.1f}s ({attempt}/{max_retries})"
        )

    return PoliteHttpClient(on_retry=_on_retry)


def _open_match_log(
    log_path: Path | None, reporter: ProgressReporter
) -> AbstractContextManager[MatchAuditLog | None]:
    if log_path is None:
        return nullcontext(None)
    reporter.info(f"Detailed match audit log: {log_path}")
    return MatchAuditLog(log_path)


def _resolve_log_path(log_file: Path | None, no_log_file: bool, default_dir: Path) -> Path | None:
    if no_log_file:
        return None
    return log_file or (default_dir / DEFAULT_MATCH_LOG_FILENAME)


def _build_orchestrator(
    data_dir: Path,
    no_images: bool,
    http: PoliteHttpClient,
    *,
    with_decision_model: bool = False,
    decision_model_id: str = DEFAULT_DECISION_MODEL_ID,
    decision_threshold: float = DEFAULT_MIN_NOUL_PROBABILITY,
    verify_low_score: bool = True,
    use_gpu: bool = False,
    decision_device: str | None = None,
    checkpoint_every: int = 1,
    reporter: ProgressReporter | None = None,
    match_log: MatchAuditLog | None = None,
) -> PipelineOrchestrator:
    decision_verifier = (
        D3DecisionVerifier(
            model_id=decision_model_id,
            min_noul_probability=decision_threshold,
            use_gpu=use_gpu,
            device=decision_device,
            on_status=(reporter.info if reporter is not None else None),
        )
        if with_decision_model
        else None
    )
    return PipelineOrchestrator(
        data_dir=data_dir,
        gog_client=GogClient(http),
        steam_client=SteamClient(http),
        scorer=MatchScorer(enable_images=not no_images, http=http),
        decision_verifier=decision_verifier,
        verify_low_score=verify_low_score,
        include_decision_images=not no_images,
        checkpoint_every=checkpoint_every,
        reporter=reporter,
        match_log=match_log,
    )


@app.command()
def seed(
    dataset: Annotated[
        Path,
        typer.Option("--dataset", help="Path to local kolioaris/steam-games CSV or Parquet."),
    ],
    data_dir: Annotated[Path, typer.Option("--data-dir", help="Data output directory.")] = Path(
        "data"
    ),
    max_pages: Annotated[
        int | None, typer.Option("--max-pages", help="Maximum GOG catalog pages to fetch.")
    ] = None,
    limit: Annotated[
        int | None, typer.Option("--limit", help="Maximum number of games to process.")
    ] = None,
    no_images: Annotated[
        bool, typer.Option("--no-images", help="Disable image perceptual hash verifier.")
    ] = False,
    with_decision_model: Annotated[
        bool,
        typer.Option(
            "--with-decision-model",
            help="Enable Decision 3.0 (d3-mini 4B) verification for uncertain/low matches.",
        ),
    ] = False,
    decision_model_id: Annotated[
        str,
        typer.Option("--decision-model-id", help="HuggingFace model ID for decision model."),
    ] = DEFAULT_DECISION_MODEL_ID,
    decision_threshold: Annotated[
        float,
        typer.Option("--decision-threshold", help="Minimum noul probability to accept match."),
    ] = DEFAULT_MIN_NOUL_PROBABILITY,
    verify_low_score: Annotated[
        bool,
        typer.Option(
            "--verify-low-score/--no-verify-low-score",
            help="Also ask decision model on < 0.20 matches to populate potential matches.",
        ),
    ] = True,
    use_gpu: Annotated[
        bool,
        typer.Option(
            "--use-gpu/--no-use-gpu",
            help="Run Decision 3.0 model on GPU (ROCm/CUDA) instead of CPU (opt-in).",
        ),
    ] = False,
    decision_device: Annotated[
        str | None,
        typer.Option(
            "--decision-device",
            help="Explicit Decision 3.0 device override (e.g. cpu, rocm, rocm:0, cuda:0).",
        ),
    ] = None,
    checkpoint_every: Annotated[
        int,
        typer.Option(
            "--checkpoint-every",
            callback=_validate_checkpoint_every,
            help="Atomically flush checkpoints every N finished games.",
        ),
    ] = 1,
    resume: Annotated[
        bool,
        typer.Option(
            "--resume/--fresh",
            help="Resume an interrupted seed run from saved sync_state, or start fresh.",
        ),
    ] = True,
    verbose: Annotated[
        bool,
        typer.Option("--verbose", "-v", help="Show detailed candidate and verifier logs."),
    ] = False,
    quiet: Annotated[
        bool,
        typer.Option("--quiet", "-q", help="Suppress progress bar and intermediate logs."),
    ] = False,
    log_file: Annotated[
        Path | None,
        typer.Option("--log-file", help="Audit log path (default: <data_dir>/match_log.sqlite3)."),
    ] = None,
    no_log_file: Annotated[
        bool, typer.Option("--no-log-file", help="Disable local SQLite match audit logging.")
    ] = False,
) -> None:
    """Initial seed matching GOG catalog games against a local Steam title index."""
    reporter = _make_reporter(verbose=verbose, quiet=quiet)
    resolved_log = _resolve_log_path(log_file, no_log_file, data_dir)
    try:
        with (
            _sigterm_as_keyboard_interrupt(),
            _make_http(reporter) as http,
            _open_match_log(resolved_log, reporter) as match_log,
        ):
            orch = _build_orchestrator(
                data_dir=data_dir,
                no_images=no_images,
                http=http,
                with_decision_model=with_decision_model,
                decision_model_id=decision_model_id,
                decision_threshold=decision_threshold,
                verify_low_score=verify_low_score,
                use_gpu=use_gpu,
                decision_device=decision_device,
                checkpoint_every=checkpoint_every,
                reporter=reporter,
                match_log=match_log,
            )
            summary = orch.seed(
                dataset_path=dataset,
                max_pages=max_pages,
                limit=limit,
                resume=resume,
                checkpoint_every=checkpoint_every,
            )
    except KeyboardInterrupt:
        _exit_on_interrupt("seed", data_dir)
    typer.echo(
        f"Seed complete: processed={summary.processed}, matched={summary.matched}, "
        f"potential={summary.potential_matched}, unmatched={summary.unmatched}, "
        f"excluded={summary.excluded}, output_matches={summary.output_matches}, "
        f"potential_output_matches={summary.potential_output_matches}, "
        f"resumed={summary.resumed}, pages={summary.catalog_pages_fetched}"
    )


@app.command()
def update(
    data_dir: Annotated[Path, typer.Option("--data-dir", help="Data directory.")] = Path("data"),
    max_pages: Annotated[
        int | None, typer.Option("--max-pages", help="Maximum GOG catalog pages to scan.")
    ] = None,
    limit: Annotated[
        int | None, typer.Option("--limit", help="Maximum number of games to process.")
    ] = None,
    retry_batch_size: Annotated[
        int,
        typer.Option(
            "--retry-batch-size",
            callback=_validate_non_negative,
            help=(
                "Max unmatched GOG games to retry per update run via priority queue "
                "(default: 100; 0 skips retries)."
            ),
        ),
    ] = DEFAULT_RETRY_BATCH_SIZE,
    no_images: Annotated[
        bool, typer.Option("--no-images", help="Disable image perceptual hash verifier.")
    ] = False,
    with_decision_model: Annotated[
        bool,
        typer.Option(
            "--with-decision-model",
            help="Enable Decision 3.0 (d3-mini 4B) verification & backfill unverified cache.",
        ),
    ] = False,
    decision_model_id: Annotated[
        str,
        typer.Option("--decision-model-id", help="HuggingFace model ID for decision model."),
    ] = DEFAULT_DECISION_MODEL_ID,
    decision_threshold: Annotated[
        float,
        typer.Option("--decision-threshold", help="Minimum noul probability to accept match."),
    ] = DEFAULT_MIN_NOUL_PROBABILITY,
    verify_low_score: Annotated[
        bool,
        typer.Option(
            "--verify-low-score/--no-verify-low-score",
            help="Also ask decision model on < 0.20 matches to populate potential matches.",
        ),
    ] = True,
    use_gpu: Annotated[
        bool,
        typer.Option(
            "--use-gpu/--no-use-gpu",
            help="Run Decision 3.0 model on GPU (ROCm/CUDA) instead of CPU (opt-in).",
        ),
    ] = False,
    decision_device: Annotated[
        str | None,
        typer.Option(
            "--decision-device",
            help="Explicit Decision 3.0 device override (e.g. cpu, rocm, rocm:0, cuda:0).",
        ),
    ] = None,
    checkpoint_every: Annotated[
        int,
        typer.Option(
            "--checkpoint-every",
            callback=_validate_checkpoint_every,
            help="Atomically flush checkpoints every N finished games.",
        ),
    ] = 1,
    resume: Annotated[
        bool,
        typer.Option(
            "--resume/--fresh",
            help="Resume an interrupted update run from saved sync_state, or start fresh.",
        ),
    ] = True,
    verbose: Annotated[
        bool,
        typer.Option("--verbose", "-v", help="Show detailed candidate and verifier logs."),
    ] = False,
    quiet: Annotated[
        bool,
        typer.Option("--quiet", "-q", help="Suppress progress bar and intermediate logs."),
    ] = False,
    log_file: Annotated[
        Path | None,
        typer.Option("--log-file", help="Audit log path (default: <data_dir>/match_log.sqlite3)."),
    ] = None,
    no_log_file: Annotated[
        bool, typer.Option("--no-log-file", help="Disable local SQLite match audit logging.")
    ] = False,
) -> None:
    """Weekly incremental update: match new GOG IDs, retry unmatched batch, and backfill."""
    reporter = _make_reporter(verbose=verbose, quiet=quiet)
    resolved_log = _resolve_log_path(log_file, no_log_file, data_dir)
    try:
        with (
            _sigterm_as_keyboard_interrupt(),
            _make_http(reporter) as http,
            _open_match_log(resolved_log, reporter) as match_log,
        ):
            orch = _build_orchestrator(
                data_dir=data_dir,
                no_images=no_images,
                http=http,
                with_decision_model=with_decision_model,
                decision_model_id=decision_model_id,
                decision_threshold=decision_threshold,
                verify_low_score=verify_low_score,
                use_gpu=use_gpu,
                decision_device=decision_device,
                checkpoint_every=checkpoint_every,
                reporter=reporter,
                match_log=match_log,
            )
            summary = orch.update(
                max_pages=max_pages,
                limit=limit,
                resume=resume,
                checkpoint_every=checkpoint_every,
                retry_batch_size=retry_batch_size,
            )
    except KeyboardInterrupt:
        _exit_on_interrupt("update", data_dir)
    typer.echo(
        f"Update complete: processed={summary.processed}, retried={summary.retried}, "
        f"backfilled={summary.decision_backfilled}, matched={summary.matched}, "
        f"potential={summary.potential_matched}, unmatched={summary.unmatched}, "
        f"output_matches={summary.output_matches}, "
        f"potential_output_matches={summary.potential_output_matches}, "
        f"resumed={summary.resumed}, pages={summary.catalog_pages_fetched}"
    )


@app.command("verify-pending")
def verify_pending_cmd(
    data_dir: Annotated[Path, typer.Option("--data-dir", help="Data directory.")] = Path("data"),
    limit: Annotated[
        int | None, typer.Option("--limit", help="Maximum number of entries to backfill.")
    ] = None,
    no_images: Annotated[
        bool, typer.Option("--no-images", help="Disable image perceptual hash & context images.")
    ] = False,
    decision_model_id: Annotated[
        str,
        typer.Option("--decision-model-id", help="HuggingFace model ID for decision model."),
    ] = DEFAULT_DECISION_MODEL_ID,
    decision_threshold: Annotated[
        float,
        typer.Option("--decision-threshold", help="Minimum noul probability to accept match."),
    ] = DEFAULT_MIN_NOUL_PROBABILITY,
    verify_low_score: Annotated[
        bool,
        typer.Option(
            "--verify-low-score/--no-verify-low-score",
            help="Also ask decision model on < 0.20 matches to populate potential matches.",
        ),
    ] = True,
    use_gpu: Annotated[
        bool,
        typer.Option(
            "--use-gpu/--no-use-gpu",
            help="Run Decision 3.0 model on GPU (ROCm/CUDA) instead of CPU (opt-in).",
        ),
    ] = False,
    decision_device: Annotated[
        str | None,
        typer.Option(
            "--decision-device",
            help="Explicit Decision 3.0 device override (e.g. cpu, rocm, rocm:0, cuda:0).",
        ),
    ] = None,
    checkpoint_every: Annotated[
        int,
        typer.Option(
            "--checkpoint-every",
            callback=_validate_checkpoint_every,
            help="Atomically flush checkpoints every N finished games.",
        ),
    ] = 1,
    verbose: Annotated[
        bool,
        typer.Option("--verbose", "-v", help="Show detailed candidate and verifier logs."),
    ] = False,
    quiet: Annotated[
        bool,
        typer.Option("--quiet", "-q", help="Suppress progress bar and intermediate logs."),
    ] = False,
    log_file: Annotated[
        Path | None,
        typer.Option("--log-file", help="Audit log path (default: <data_dir>/match_log.sqlite3)."),
    ] = None,
    no_log_file: Annotated[
        bool, typer.Option("--no-log-file", help="Disable local SQLite match audit logging.")
    ] = False,
) -> None:
    """Verify cached games previously added without the decision model."""
    reporter = _make_reporter(verbose=verbose, quiet=quiet)
    resolved_log = _resolve_log_path(log_file, no_log_file, data_dir)
    try:
        with (
            _sigterm_as_keyboard_interrupt(),
            _make_http(reporter) as http,
            _open_match_log(resolved_log, reporter) as match_log,
        ):
            orch = _build_orchestrator(
                data_dir=data_dir,
                no_images=no_images,
                http=http,
                with_decision_model=True,
                decision_model_id=decision_model_id,
                decision_threshold=decision_threshold,
                verify_low_score=verify_low_score,
                use_gpu=use_gpu,
                decision_device=decision_device,
                checkpoint_every=checkpoint_every,
                reporter=reporter,
                match_log=match_log,
            )
            summary = orch.verify_pending(limit=limit, checkpoint_every=checkpoint_every)
    except KeyboardInterrupt:
        _exit_on_interrupt("verify-pending", data_dir)
    typer.echo(
        f"Verify pending complete: backfilled={summary.decision_backfilled}, "
        f"matched={summary.matched}, potential={summary.potential_matched}, "
        f"unmatched={summary.unmatched}, output_matches={summary.output_matches}, "
        f"potential_output_matches={summary.potential_output_matches}"
    )


@app.command("sync-missing")
def sync_missing_cmd(
    data_dir: Annotated[Path, typer.Option("--data-dir", help="Data directory.")] = Path("data"),
    max_pages: Annotated[
        int | None, typer.Option("--max-pages", help="Maximum GOG catalog pages to scan.")
    ] = None,
    verbose: Annotated[
        bool,
        typer.Option("--verbose", "-v", help="Show detailed queued entry logs."),
    ] = False,
    quiet: Annotated[
        bool,
        typer.Option("--quiet", "-q", help="Suppress progress bar and intermediate logs."),
    ] = False,
) -> None:
    """Audit GOG catalog pages and queue missing IDs into unmatched_gog.json."""
    reporter = _make_reporter(verbose=verbose, quiet=quiet)
    try:
        with _sigterm_as_keyboard_interrupt(), _make_http(reporter) as http:
            summary = sync_missing_catalog_games(
                data_dir=data_dir,
                gog_client=GogClient(http),
                max_pages=max_pages,
                reporter=reporter,
            )
    except KeyboardInterrupt:
        _exit_on_interrupt("sync-missing", data_dir)
    typer.echo(
        f"Sync missing complete: pages={summary.pages_fetched}, "
        f"seen={summary.catalog_items_seen}, "
        f"already_present={summary.already_present}, "
        f"added_to_unmatched={summary.added_to_unmatched}, "
        f"total_unmatched={summary.total_unmatched}"
    )


@app.command("apply-overrides")
def apply_overrides_cmd(
    data_dir: Annotated[Path, typer.Option("--data-dir", help="Data directory.")] = Path("data"),
    verbose: Annotated[
        bool,
        typer.Option("--verbose", "-v", help="Show detailed logs."),
    ] = False,
    quiet: Annotated[
        bool,
        typer.Option("--quiet", "-q", help="Suppress intermediate logs."),
    ] = False,
) -> None:
    """Recompute primary and potential Steam-to-GOG JSONs using manual_overrides.json."""
    reporter = _make_reporter(verbose=verbose, quiet=quiet)
    with _make_http(reporter) as http:
        orch = _build_orchestrator(
            data_dir=data_dir, no_images=True, http=http, reporter=reporter
        )
        output = orch.apply_overrides()
    store = DataStore(data_dir)
    potential_data = load_json_model(store.potential_steam_to_gog_path, SteamToGogData)
    typer.echo(
        f"Applied overrides: {len(output.matches)} primary matches in {store.steam_to_gog_path}, "
        f"{len(potential_data.matches)} potential matches in {store.potential_steam_to_gog_path}"
    )


@app.command()
def demo(
    limit: Annotated[int, typer.Option("--limit", help="Number of games to process.")] = 3,
    output_dir: Annotated[
        Path, typer.Option("--output-dir", help="Directory for demo JSON outputs.")
    ] = Path("/tmp/gof-demo"),
    offline: Annotated[
        bool, typer.Option("--offline", help="Run using built-in offline fixtures (no network).")
    ] = False,
    no_images: Annotated[
        bool, typer.Option("--no-images", help="Disable image perceptual hash verifier.")
    ] = False,
    with_decision_model: Annotated[
        bool,
        typer.Option(
            "--with-decision-model",
            help="Enable Decision 3.0 (d3-mini 4B) verification in demo mode.",
        ),
    ] = False,
    decision_model_id: Annotated[
        str,
        typer.Option("--decision-model-id", help="HuggingFace model ID for decision model."),
    ] = DEFAULT_DECISION_MODEL_ID,
    decision_threshold: Annotated[
        float,
        typer.Option("--decision-threshold", help="Minimum noul probability to accept match."),
    ] = DEFAULT_MIN_NOUL_PROBABILITY,
    verify_low_score: Annotated[
        bool,
        typer.Option(
            "--verify-low-score/--no-verify-low-score",
            help="Also ask decision model on < 0.20 matches to populate potential matches.",
        ),
    ] = True,
    use_gpu: Annotated[
        bool,
        typer.Option(
            "--use-gpu/--no-use-gpu",
            help="Run Decision 3.0 model on GPU (ROCm/CUDA) instead of CPU (opt-in).",
        ),
    ] = False,
    decision_device: Annotated[
        str | None,
        typer.Option(
            "--decision-device",
            help="Explicit Decision 3.0 device override (e.g. cpu, rocm, rocm:0, cuda:0).",
        ),
    ] = None,
    verbose: Annotated[
        bool,
        typer.Option("--verbose", "-v", help="Show detailed candidate and verifier logs."),
    ] = False,
    quiet: Annotated[
        bool,
        typer.Option("--quiet", "-q", help="Suppress progress bar and intermediate logs."),
    ] = False,
    log_file: Annotated[
        Path | None,
        typer.Option("--log-file", help="Log path (default: <output_dir>/match_log.sqlite3)."),
    ] = None,
    no_log_file: Annotated[
        bool, typer.Option("--no-log-file", help="Disable local SQLite match audit logging.")
    ] = False,
) -> None:
    """Run a small bounded matching demo (never runs a full catalog crawl)."""
    reporter = _make_reporter(verbose=verbose, quiet=quiet)
    resolved_log = _resolve_log_path(log_file, no_log_file, output_dir)
    with _make_http(reporter) as http, _open_match_log(resolved_log, reporter) as match_log:
        orch = _build_orchestrator(
            data_dir=output_dir,
            no_images=no_images,
            http=http,
            with_decision_model=with_decision_model,
            decision_model_id=decision_model_id,
            decision_threshold=decision_threshold,
            verify_low_score=verify_low_score,
            use_gpu=use_gpu,
            decision_device=decision_device,
            reporter=reporter,
            match_log=match_log,
        )
        summary = orch.demo(limit=limit, output_dir=output_dir, offline=offline)
    typer.echo(
        f"Demo complete ({'offline' if offline else 'live'}): processed={summary.processed}, "
        f"matched={summary.matched}, unmatched={summary.unmatched}, "
        f"potential={summary.potential_matched}, output_matches={summary.output_matches}, "
        f"potential_output_matches={summary.potential_output_matches}, output_dir={output_dir}"
    )


@app.command("match-one")
def match_one_cmd(
    gog_id: Annotated[str, typer.Argument(help="GOG product ID to match.")],
    dataset: Annotated[
        Path | None,
        typer.Option("--dataset", help="Optional local Steam dataset CSV/Parquet path."),
    ] = None,
    no_images: Annotated[
        bool, typer.Option("--no-images", help="Disable image perceptual hash verifier.")
    ] = False,
    with_decision_model: Annotated[
        bool,
        typer.Option(
            "--with-decision-model",
            help="Enable Decision 3.0 (d3-mini 4B) verification on candidates.",
        ),
    ] = False,
    decision_model_id: Annotated[
        str,
        typer.Option("--decision-model-id", help="HuggingFace model ID for decision model."),
    ] = DEFAULT_DECISION_MODEL_ID,
    decision_threshold: Annotated[
        float,
        typer.Option("--decision-threshold", help="Minimum noul probability to accept match."),
    ] = DEFAULT_MIN_NOUL_PROBABILITY,
    verify_low_score: Annotated[
        bool,
        typer.Option(
            "--verify-low-score/--no-verify-low-score",
            help="Also ask decision model on < 0.20 matches to populate potential matches.",
        ),
    ] = True,
    use_gpu: Annotated[
        bool,
        typer.Option(
            "--use-gpu/--no-use-gpu",
            help="Run Decision 3.0 model on GPU (ROCm/CUDA) instead of CPU (opt-in).",
        ),
    ] = False,
    decision_device: Annotated[
        str | None,
        typer.Option(
            "--decision-device",
            help="Explicit Decision 3.0 device override (e.g. cpu, rocm, rocm:0, cuda:0).",
        ),
    ] = None,
    verbose: Annotated[
        bool,
        typer.Option("--verbose", "-v", help="Show detailed candidate and verifier logs."),
    ] = False,
    quiet: Annotated[
        bool,
        typer.Option("--quiet", "-q", help="Suppress intermediate logs."),
    ] = False,
    log_file: Annotated[
        Path | None,
        typer.Option("--log-file", help="SQLite audit log path (default: data/match_log.sqlite3)."),
    ] = None,
    no_log_file: Annotated[
        bool, typer.Option("--no-log-file", help="Disable local SQLite match audit logging.")
    ] = False,
) -> None:
    """Match a single GOG product ID against Steam and print verifier breakdown."""
    reporter = _make_reporter(verbose=verbose, quiet=quiet)
    resolved_log = _resolve_log_path(log_file, no_log_file, Path("data"))
    with _make_http(reporter) as http, _open_match_log(resolved_log, reporter) as match_log:
        orch = _build_orchestrator(
            data_dir=Path("data"),
            no_images=no_images,
            http=http,
            with_decision_model=with_decision_model,
            decision_model_id=decision_model_id,
            decision_threshold=decision_threshold,
            verify_low_score=verify_low_score,
            use_gpu=use_gpu,
            decision_device=decision_device,
            reporter=reporter,
            match_log=match_log,
        )
        details, decision = orch.match_one(gog_id=gog_id, dataset_path=dataset)
    typer.echo(
        f"GOG {details.gog_id} ({details.title!r}): matched={decision.matched} "
        f"tier={decision.match_tier}"
    )
    typer.echo(
        f"  steam_appid={decision.steam_appid}, score={decision.combined_score:.4f}, "
        f"decision_verified={decision.decision_verified} ({decision.decision_model})"
    )
    typer.echo(f"  reason={decision.reason}")
    for name, vscore in decision.verifier_scores.items():
        typer.echo(
            f"  - {name}: score={vscore.score:.4f} available={vscore.available} ({vscore.details})"
        )


@app.command("inspect-log")
def inspect_log_cmd(
    gog_id: Annotated[str | None, typer.Argument(help="GOG product ID to inspect.")] = None,
    steam_appid: Annotated[
        int | None, typer.Option("--steam-appid", help="Filter by matched Steam App ID.")
    ] = None,
    placement: Annotated[
        str | None,
        typer.Option(
            "--placement",
            help=(
                "Filter by placement "
                "(steam_to_gog, steam_to_gog_potential, unmatched_gog, excluded)."
            ),
        ),
    ] = None,
    run_type: Annotated[
        str | None,
        typer.Option(
            "--run-type",
            help="Filter by run type (seed, update, verify-pending, demo, match-one).",
        ),
    ] = None,
    log_file: Annotated[
        Path, typer.Option("--log-file", help="Path to SQLite match audit log.")
    ] = Path("data") / DEFAULT_MATCH_LOG_FILENAME,
    limit: Annotated[
        int, typer.Option("--limit", help="Maximum entries to return.")
    ] = 10,
    json_output: Annotated[
        bool,
        typer.Option("--json/--pretty", help="Emit raw JSON instead of formatted summary."),
    ] = False,
) -> None:
    """Query the local SQLite match audit log for per-game matching diagnostics."""
    if not log_file.exists():
        typer.echo(f"Match audit log not found: {log_file}")
        raise typer.Exit(code=1)
    with MatchAuditLog(log_file) as log:
        entries = log.query_entries(
            gog_id=gog_id,
            steam_appid=steam_appid,
            placement=placement,
            run_type=run_type,
            limit=limit,
        )
    if json_output:
        typer.echo(json.dumps(entries, indent=2, ensure_ascii=False))
        return
    if not entries:
        typer.echo("No matching log entries found.")
        return
    typer.echo("\n\n".join(format_audit_entry(entry) for entry in entries))


@app.command("gpu-info")
def gpu_info_cmd() -> None:
    """Inspect PyTorch/Transformers availability and ROCm/CUDA GPU devices (no downloads)."""
    info = detect_gpu_environment()
    typer.echo(f"torch_installed: {info['torch_installed']}")
    typer.echo(f"transformers_installed: {info['transformers_installed']}")
    typer.echo(
        f"flash_linear_attention_installed: {info['flash_linear_attention_installed']}"
    )
    typer.echo(f"gpu_available: {info['gpu_available']}")
    typer.echo(f"backend: {info['backend']}")
    typer.echo(f"hip_version: {info['hip_version'] or 'none'}")
    typer.echo(f"cuda_version: {info['cuda_version'] or 'none'}")
    typer.echo(f"triton_ok: {info['triton_ok']}")
    if info["triton_issue"]:
        typer.echo(f"triton_issue: {info['triton_issue']}")
    typer.echo(f"device_count: {info['device_count']}")
    devices = info["devices"]
    if devices:
        for idx, name in enumerate(devices):
            typer.echo(f"  - cuda:{idx} ({name})")
    else:
        typer.echo("devices: none (CPU default)")


def main() -> None:
    """CLI entry point."""
    app()


if __name__ == "__main__":
    main()
