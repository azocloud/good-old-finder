"""Typer CLI entry point for `gof-pipeline`."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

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
from good_old_finder.rate_limiter import PoliteHttpClient
from good_old_finder.storage.store import DataStore, load_json_model

app = typer.Typer(
    name="gof-pipeline",
    help="Good Old Finder: GOG-to-Steam matching and minimal-cache pipeline.",
    no_args_is_help=True,
)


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
) -> PipelineOrchestrator:
    decision_verifier = (
        D3DecisionVerifier(
            model_id=decision_model_id,
            min_noul_probability=decision_threshold,
            use_gpu=use_gpu,
            device=decision_device,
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
) -> None:
    """Initial seed matching GOG catalog games against a local Steam title index."""
    with PoliteHttpClient() as http:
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
        )
        summary = orch.seed(dataset_path=dataset, max_pages=max_pages, limit=limit)
    typer.echo(
        f"Seed complete: processed={summary.processed}, matched={summary.matched}, "
        f"potential={summary.potential_matched}, unmatched={summary.unmatched}, "
        f"excluded={summary.excluded}, output_matches={summary.output_matches}, "
        f"potential_output_matches={summary.potential_output_matches}"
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
) -> None:
    """Weekly incremental update: match new GOG IDs, due retries, and unverified entries."""
    with PoliteHttpClient() as http:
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
        )
        summary = orch.update(max_pages=max_pages, limit=limit)
    typer.echo(
        f"Update complete: processed={summary.processed}, retried={summary.retried}, "
        f"backfilled={summary.decision_backfilled}, matched={summary.matched}, "
        f"potential={summary.potential_matched}, unmatched={summary.unmatched}, "
        f"output_matches={summary.output_matches}, "
        f"potential_output_matches={summary.potential_output_matches}"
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
) -> None:
    """Verify cached games previously added without the decision model."""
    with PoliteHttpClient() as http:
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
        )
        summary = orch.verify_pending(limit=limit)
    typer.echo(
        f"Verify pending complete: backfilled={summary.decision_backfilled}, "
        f"matched={summary.matched}, potential={summary.potential_matched}, "
        f"unmatched={summary.unmatched}, output_matches={summary.output_matches}, "
        f"potential_output_matches={summary.potential_output_matches}"
    )


@app.command("apply-overrides")
def apply_overrides_cmd(
    data_dir: Annotated[Path, typer.Option("--data-dir", help="Data directory.")] = Path("data"),
) -> None:
    """Recompute primary and potential Steam-to-GOG JSONs using manual_overrides.json."""
    with PoliteHttpClient() as http:
        orch = _build_orchestrator(data_dir=data_dir, no_images=True, http=http)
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
) -> None:
    """Run a small bounded matching demo (never runs a full catalog crawl)."""
    with PoliteHttpClient() as http:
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
) -> None:
    """Match a single GOG product ID against Steam and print verifier breakdown."""
    with PoliteHttpClient() as http:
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


@app.command("gpu-info")
def gpu_info_cmd() -> None:
    """Inspect PyTorch/Transformers availability and ROCm/CUDA GPU devices (no downloads)."""
    info = detect_gpu_environment()
    typer.echo(f"torch_installed: {info['torch_installed']}")
    typer.echo(f"transformers_installed: {info['transformers_installed']}")
    typer.echo(f"gpu_available: {info['gpu_available']}")
    typer.echo(f"backend: {info['backend']}")
    typer.echo(f"hip_version: {info['hip_version'] or 'none'}")
    typer.echo(f"cuda_version: {info['cuda_version'] or 'none'}")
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
