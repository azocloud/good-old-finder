"""Typer CLI entry point for `gof-pipeline`."""

from __future__ import annotations

import json
import random
import signal
import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from types import FrameType
from typing import Annotated, NoReturn

import typer

from good_old_finder.catalog_audit import sync_missing_catalog_games
from good_old_finder.cli_options import (
    DEFAULT_DECISION_MODEL_SPEC,
    DEFAULT_MIN_NOUL_PROBABILITY,
    CheckpointEveryOpt,
    DecisionApiKeyOpt,
    DecisionDeviceOpt,
    DecisionModelOpt,
    DecisionRpdOpt,
    DecisionRpmOpt,
    DecisionThresholdOpt,
    DecisionTpmOpt,
    LogFileOpt,
    NoImagesOpt,
    NoLogFileOpt,
    QuietOpt,
    UseGpuOpt,
    VerboseOpt,
    VerifyLowScoreOpt,
    WithDecisionModelOpt,
    validate_non_negative,
    validate_non_negative_float,
    validate_score_bound,
)
from good_old_finder.clients.gog import GogClient
from good_old_finder.clients.steam import SteamClient
from good_old_finder.matchers.decision_model import (
    D3DecisionVerifier,
    DecisionVerifier,
    detect_gpu_environment,
)
from good_old_finder.matchers.decision_providers import (
    DecisionVerifierConfig,
    create_decision_verifier,
    parse_decision_model_spec,
)
from good_old_finder.matchers.decision_rate_limiter import DecisionQuotaExhaustedError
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
from good_old_finder.storage.recheck_sampler import (
    DEFAULT_RECHECK_BATCH_SIZE,
    DEFAULT_RECHECK_MAX_SCORE,
    DEFAULT_RECHECK_MIN_SCORE,
    DEFAULT_RECHECK_WEIGHT_POWER,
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


def _build_decision_verifier(
    *,
    with_decision_model: bool,
    decision_model: str,
    decision_threshold: float,
    use_gpu: bool,
    decision_device: str | None,
    decision_rpm: int | None,
    decision_tpm: int | None,
    decision_rpd: int | None,
    decision_api_key: str | None,
    http: PoliteHttpClient,
    reporter: ProgressReporter | None,
) -> DecisionVerifier | None:
    if not with_decision_model:
        if decision_model != DEFAULT_DECISION_MODEL_SPEC and reporter is not None:
            reporter.warning(
                f"--decision-model {decision_model!r} was set without --with-decision-model; "
                "decision model verification is disabled."
            )
        return None

    try:
        spec = parse_decision_model_spec(decision_model)
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    on_status = reporter.info if reporter is not None else None
    if spec.provider == "hf":
        return D3DecisionVerifier(
            model_id=spec.model_id,
            min_noul_probability=decision_threshold,
            use_gpu=use_gpu,
            device=decision_device,
            on_status=on_status,
        )

    return create_decision_verifier(
        DecisionVerifierConfig(
            model_spec=decision_model,
            min_noul_probability=decision_threshold,
            use_gpu=use_gpu,
            device=decision_device,
            api_key=decision_api_key,
            rpm=decision_rpm,
            tpm=decision_tpm,
            rpd=decision_rpd,
            http=http,
            on_status=on_status,
        )
    )


def _build_orchestrator(
    data_dir: Path,
    no_images: bool,
    http: PoliteHttpClient,
    *,
    with_decision_model: bool = False,
    decision_model: str = DEFAULT_DECISION_MODEL_SPEC,
    decision_threshold: float = DEFAULT_MIN_NOUL_PROBABILITY,
    verify_low_score: bool = True,
    use_gpu: bool = False,
    decision_device: str | None = None,
    decision_rpm: int | None = None,
    decision_tpm: int | None = None,
    decision_rpd: int | None = None,
    decision_api_key: str | None = None,
    checkpoint_every: int = 1,
    reporter: ProgressReporter | None = None,
    match_log: MatchAuditLog | None = None,
) -> PipelineOrchestrator:
    decision_verifier = _build_decision_verifier(
        with_decision_model=with_decision_model,
        decision_model=decision_model,
        decision_threshold=decision_threshold,
        use_gpu=use_gpu,
        decision_device=decision_device,
        decision_rpm=decision_rpm,
        decision_tpm=decision_tpm,
        decision_rpd=decision_rpd,
        decision_api_key=decision_api_key,
        http=http,
        reporter=reporter,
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
    no_images: NoImagesOpt = False,
    with_decision_model: WithDecisionModelOpt = False,
    decision_model: DecisionModelOpt = DEFAULT_DECISION_MODEL_SPEC,
    decision_threshold: DecisionThresholdOpt = DEFAULT_MIN_NOUL_PROBABILITY,
    verify_low_score: VerifyLowScoreOpt = True,
    use_gpu: UseGpuOpt = False,
    decision_device: DecisionDeviceOpt = None,
    decision_rpm: DecisionRpmOpt = None,
    decision_tpm: DecisionTpmOpt = None,
    decision_rpd: DecisionRpdOpt = None,
    decision_api_key: DecisionApiKeyOpt = None,
    checkpoint_every: CheckpointEveryOpt = 1,
    resume: Annotated[
        bool,
        typer.Option(
            "--resume/--fresh",
            help="Resume an interrupted seed run from saved sync_state, or start fresh.",
        ),
    ] = True,
    verbose: VerboseOpt = False,
    quiet: QuietOpt = False,
    log_file: LogFileOpt = None,
    no_log_file: NoLogFileOpt = False,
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
                decision_model=decision_model,
                decision_threshold=decision_threshold,
                verify_low_score=verify_low_score,
                use_gpu=use_gpu,
                decision_device=decision_device,
                decision_rpm=decision_rpm,
                decision_tpm=decision_tpm,
                decision_rpd=decision_rpd,
                decision_api_key=decision_api_key,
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
    quota_note = ", quota_exhausted=True" if summary.quota_exhausted else ""
    typer.echo(
        f"Seed complete: processed={summary.processed}, matched={summary.matched}, "
        f"potential={summary.potential_matched}, unmatched={summary.unmatched}, "
        f"excluded={summary.excluded}, output_matches={summary.output_matches}, "
        f"potential_output_matches={summary.potential_output_matches}, "
        f"resumed={summary.resumed}, pages={summary.catalog_pages_fetched}{quota_note}"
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
            "--batch-size",
            "--retry-batch-size",
            callback=validate_non_negative,
            help=(
                "Total games to process per update run: new GOG releases first, then "
                "topped up with the soonest unmatched_gog.json entries by next_check_at "
                "(default: 100; 0 skips processing)."
            ),
        ),
    ] = DEFAULT_RETRY_BATCH_SIZE,
    no_images: NoImagesOpt = False,
    with_decision_model: WithDecisionModelOpt = False,
    decision_model: DecisionModelOpt = DEFAULT_DECISION_MODEL_SPEC,
    decision_threshold: DecisionThresholdOpt = DEFAULT_MIN_NOUL_PROBABILITY,
    verify_low_score: VerifyLowScoreOpt = True,
    use_gpu: UseGpuOpt = False,
    decision_device: DecisionDeviceOpt = None,
    decision_rpm: DecisionRpmOpt = None,
    decision_tpm: DecisionTpmOpt = None,
    decision_rpd: DecisionRpdOpt = None,
    decision_api_key: DecisionApiKeyOpt = None,
    checkpoint_every: CheckpointEveryOpt = 1,
    resume: Annotated[
        bool,
        typer.Option(
            "--resume/--fresh",
            help="Resume an interrupted update run from saved sync_state, or start fresh.",
        ),
    ] = True,
    verbose: VerboseOpt = False,
    quiet: QuietOpt = False,
    log_file: LogFileOpt = None,
    no_log_file: NoLogFileOpt = False,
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
                decision_model=decision_model,
                decision_threshold=decision_threshold,
                verify_low_score=verify_low_score,
                use_gpu=use_gpu,
                decision_device=decision_device,
                decision_rpm=decision_rpm,
                decision_tpm=decision_tpm,
                decision_rpd=decision_rpd,
                decision_api_key=decision_api_key,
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
    quota_note = ", quota_exhausted=True" if summary.quota_exhausted else ""
    typer.echo(
        f"Update complete: processed={summary.processed}, retried={summary.retried}, "
        f"backfilled={summary.decision_backfilled}, matched={summary.matched}, "
        f"potential={summary.potential_matched}, unmatched={summary.unmatched}, "
        f"output_matches={summary.output_matches}, "
        f"potential_output_matches={summary.potential_output_matches}, "
        f"resumed={summary.resumed}, pages={summary.catalog_pages_fetched}{quota_note}"
    )


@app.command("verify-pending")
def verify_pending_cmd(
    data_dir: Annotated[Path, typer.Option("--data-dir", help="Data directory.")] = Path("data"),
    limit: Annotated[
        int | None, typer.Option("--limit", help="Maximum number of entries to backfill.")
    ] = None,
    no_images: NoImagesOpt = False,
    decision_model: DecisionModelOpt = DEFAULT_DECISION_MODEL_SPEC,
    decision_threshold: DecisionThresholdOpt = DEFAULT_MIN_NOUL_PROBABILITY,
    verify_low_score: VerifyLowScoreOpt = True,
    use_gpu: UseGpuOpt = False,
    decision_device: DecisionDeviceOpt = None,
    decision_rpm: DecisionRpmOpt = None,
    decision_tpm: DecisionTpmOpt = None,
    decision_rpd: DecisionRpdOpt = None,
    decision_api_key: DecisionApiKeyOpt = None,
    checkpoint_every: CheckpointEveryOpt = 1,
    verbose: VerboseOpt = False,
    quiet: QuietOpt = False,
    log_file: LogFileOpt = None,
    no_log_file: NoLogFileOpt = False,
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
                decision_model=decision_model,
                decision_threshold=decision_threshold,
                verify_low_score=verify_low_score,
                use_gpu=use_gpu,
                decision_device=decision_device,
                decision_rpm=decision_rpm,
                decision_tpm=decision_tpm,
                decision_rpd=decision_rpd,
                decision_api_key=decision_api_key,
                checkpoint_every=checkpoint_every,
                reporter=reporter,
                match_log=match_log,
            )
            summary = orch.verify_pending(limit=limit, checkpoint_every=checkpoint_every)
    except KeyboardInterrupt:
        _exit_on_interrupt("verify-pending", data_dir)
    quota_note = ", quota_exhausted=True" if summary.quota_exhausted else ""
    typer.echo(
        f"Verify pending complete: backfilled={summary.decision_backfilled}, "
        f"matched={summary.matched}, potential={summary.potential_matched}, "
        f"unmatched={summary.unmatched}, output_matches={summary.output_matches}, "
        f"potential_output_matches={summary.potential_output_matches}{quota_note}"
    )


@app.command("recheck-matched")
def recheck_matched_cmd(
    data_dir: Annotated[Path, typer.Option("--data-dir", help="Data directory.")] = Path("data"),
    batch_size: Annotated[
        int,
        typer.Option(
            "--batch-size",
            callback=validate_non_negative,
            help=(
                "Number of matched games to pre-select and recheck via weighted random "
                f"sampling (default: {DEFAULT_RECHECK_BATCH_SIZE}; 0 skips rechecking)."
            ),
        ),
    ] = DEFAULT_RECHECK_BATCH_SIZE,
    min_score: Annotated[
        float,
        typer.Option(
            "--min-score",
            callback=validate_score_bound,
            help=(
                "Minimum cached match_score (inclusive) eligible for recheck "
                f"(default: {DEFAULT_RECHECK_MIN_SCORE:.2f})."
            ),
        ),
    ] = DEFAULT_RECHECK_MIN_SCORE,
    max_score: Annotated[
        float,
        typer.Option(
            "--max-score",
            callback=validate_score_bound,
            help=(
                "Maximum cached match_score (inclusive) eligible for recheck "
                f"(default: {DEFAULT_RECHECK_MAX_SCORE:.2f})."
            ),
        ),
    ] = DEFAULT_RECHECK_MAX_SCORE,
    exclude_decision_model: Annotated[
        list[str] | None,
        typer.Option(
            "--exclude-decision-model",
            help=(
                "Exclude games already verified by this decision model "
                "(repeatable or comma-separated, e.g. gemini/gemini-decision-2,hf/d3-mini)."
            ),
        ),
    ] = None,
    include_potential: Annotated[
        bool,
        typer.Option(
            "--include-potential/--no-include-potential",
            help="Also include cached potential_match entries alongside matched entries.",
        ),
    ] = False,
    weight_power: Annotated[
        float,
        typer.Option(
            "--weight-power",
            callback=validate_non_negative_float,
            help=(
                "Inverse-score weight exponent p in (1 - score + 0.01)^p "
                f"(default: {DEFAULT_RECHECK_WEIGHT_POWER:.1f}; 0.0 = uniform)."
            ),
        ),
    ] = DEFAULT_RECHECK_WEIGHT_POWER,
    seed: Annotated[
        int | None,
        typer.Option("--seed", help="Optional RNG seed for reproducible batch selection."),
    ] = None,
    no_images: NoImagesOpt = False,
    with_decision_model: WithDecisionModelOpt = False,
    decision_model: DecisionModelOpt = DEFAULT_DECISION_MODEL_SPEC,
    decision_threshold: DecisionThresholdOpt = DEFAULT_MIN_NOUL_PROBABILITY,
    verify_low_score: VerifyLowScoreOpt = True,
    use_gpu: UseGpuOpt = False,
    decision_device: DecisionDeviceOpt = None,
    decision_rpm: DecisionRpmOpt = None,
    decision_tpm: DecisionTpmOpt = None,
    decision_rpd: DecisionRpdOpt = None,
    decision_api_key: DecisionApiKeyOpt = None,
    checkpoint_every: CheckpointEveryOpt = 1,
    verbose: VerboseOpt = False,
    quiet: QuietOpt = False,
    log_file: LogFileOpt = None,
    no_log_file: NoLogFileOpt = False,
) -> None:
    """Recheck a score-weighted random batch of already matched cached games."""
    if min_score > max_score:
        typer.echo(
            f"Error: --min-score ({min_score}) must be <= --max-score ({max_score}).",
            err=True,
        )
        raise typer.Exit(code=2)

    reporter = _make_reporter(verbose=verbose, quiet=quiet)
    resolved_log = _resolve_log_path(log_file, no_log_file, data_dir)
    rng = random.Random(seed) if seed is not None else None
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
                decision_model=decision_model,
                decision_threshold=decision_threshold,
                verify_low_score=verify_low_score,
                use_gpu=use_gpu,
                decision_device=decision_device,
                decision_rpm=decision_rpm,
                decision_tpm=decision_tpm,
                decision_rpd=decision_rpd,
                decision_api_key=decision_api_key,
                checkpoint_every=checkpoint_every,
                reporter=reporter,
                match_log=match_log,
            )
            summary = orch.recheck_matched(
                batch_size=batch_size,
                min_score=min_score,
                max_score=max_score,
                exclude_decision_models=exclude_decision_model,
                include_potential=include_potential,
                weight_power=weight_power,
                checkpoint_every=checkpoint_every,
                rng=rng,
            )
    except KeyboardInterrupt:
        _exit_on_interrupt("recheck-matched", data_dir)
    quota_note = ", quota_exhausted=True" if summary.quota_exhausted else ""
    typer.echo(
        f"Recheck matched complete: eligible={summary.rechecked_eligible}, "
        f"selected={summary.rechecked_selected}, processed={summary.processed}, "
        f"changed={summary.rechecked_changed}, matched={summary.matched}, "
        f"potential={summary.potential_matched}, unmatched={summary.unmatched}, "
        f"output_matches={summary.output_matches}, "
        f"potential_output_matches={summary.potential_output_matches}{quota_note}"
    )


@app.command("sync-missing")
def sync_missing_cmd(
    data_dir: Annotated[Path, typer.Option("--data-dir", help="Data directory.")] = Path("data"),
    max_pages: Annotated[
        int | None, typer.Option("--max-pages", help="Maximum GOG catalog pages to scan.")
    ] = None,
    verbose: VerboseOpt = False,
    quiet: QuietOpt = False,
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
    verbose: VerboseOpt = False,
    quiet: QuietOpt = False,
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
    no_images: NoImagesOpt = False,
    with_decision_model: WithDecisionModelOpt = False,
    decision_model: DecisionModelOpt = DEFAULT_DECISION_MODEL_SPEC,
    decision_threshold: DecisionThresholdOpt = DEFAULT_MIN_NOUL_PROBABILITY,
    verify_low_score: VerifyLowScoreOpt = True,
    use_gpu: UseGpuOpt = False,
    decision_device: DecisionDeviceOpt = None,
    decision_rpm: DecisionRpmOpt = None,
    decision_tpm: DecisionTpmOpt = None,
    decision_rpd: DecisionRpdOpt = None,
    decision_api_key: DecisionApiKeyOpt = None,
    verbose: VerboseOpt = False,
    quiet: QuietOpt = False,
    log_file: Annotated[
        Path | None,
        typer.Option("--log-file", help="Log path (default: <output_dir>/match_log.sqlite3)."),
    ] = None,
    no_log_file: NoLogFileOpt = False,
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
            decision_model=decision_model,
            decision_threshold=decision_threshold,
            verify_low_score=verify_low_score,
            use_gpu=use_gpu,
            decision_device=decision_device,
            decision_rpm=decision_rpm,
            decision_tpm=decision_tpm,
            decision_rpd=decision_rpd,
            decision_api_key=decision_api_key,
            reporter=reporter,
            match_log=match_log,
        )
        summary = orch.demo(limit=limit, output_dir=output_dir, offline=offline)
    quota_note = ", quota_exhausted=True" if summary.quota_exhausted else ""
    typer.echo(
        f"Demo complete ({'offline' if offline else 'live'}): processed={summary.processed}, "
        f"matched={summary.matched}, unmatched={summary.unmatched}, "
        f"potential={summary.potential_matched}, output_matches={summary.output_matches}, "
        f"potential_output_matches={summary.potential_output_matches}, "
        f"output_dir={output_dir}{quota_note}"
    )


@app.command("match-one")
def match_one_cmd(
    gog_id: Annotated[str, typer.Argument(help="GOG product ID to match.")],
    dataset: Annotated[
        Path | None,
        typer.Option("--dataset", help="Optional local Steam dataset CSV/Parquet path."),
    ] = None,
    no_images: NoImagesOpt = False,
    with_decision_model: WithDecisionModelOpt = False,
    decision_model: DecisionModelOpt = DEFAULT_DECISION_MODEL_SPEC,
    decision_threshold: DecisionThresholdOpt = DEFAULT_MIN_NOUL_PROBABILITY,
    verify_low_score: VerifyLowScoreOpt = True,
    use_gpu: UseGpuOpt = False,
    decision_device: DecisionDeviceOpt = None,
    decision_rpm: DecisionRpmOpt = None,
    decision_tpm: DecisionTpmOpt = None,
    decision_rpd: DecisionRpdOpt = None,
    decision_api_key: DecisionApiKeyOpt = None,
    verbose: VerboseOpt = False,
    quiet: QuietOpt = False,
    log_file: LogFileOpt = None,
    no_log_file: NoLogFileOpt = False,
) -> None:
    """Match a single GOG product ID against Steam and print verifier breakdown."""
    reporter = _make_reporter(verbose=verbose, quiet=quiet)
    resolved_log = _resolve_log_path(log_file, no_log_file, Path("data"))
    try:
        with _make_http(reporter) as http, _open_match_log(resolved_log, reporter) as match_log:
            orch = _build_orchestrator(
                data_dir=Path("data"),
                no_images=no_images,
                http=http,
                with_decision_model=with_decision_model,
                decision_model=decision_model,
                decision_threshold=decision_threshold,
                verify_low_score=verify_low_score,
                use_gpu=use_gpu,
                decision_device=decision_device,
                decision_rpm=decision_rpm,
                decision_tpm=decision_tpm,
                decision_rpd=decision_rpd,
                decision_api_key=decision_api_key,
                reporter=reporter,
                match_log=match_log,
            )
            details, decision = orch.match_one(gog_id=gog_id, dataset_path=dataset)
    except DecisionQuotaExhaustedError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2) from exc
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
            help=(
                "Filter by run type "
                "(seed, update, verify-pending, recheck-matched, demo, match-one)."
            ),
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
