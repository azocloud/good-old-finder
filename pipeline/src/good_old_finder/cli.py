"""Typer CLI entry point for `gof-pipeline`."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from good_old_finder.clients.gog import GogClient
from good_old_finder.clients.steam import SteamClient
from good_old_finder.matchers.scorer import MatchScorer
from good_old_finder.orchestrator import PipelineOrchestrator
from good_old_finder.rate_limiter import PoliteHttpClient

app = typer.Typer(
    name="gof-pipeline",
    help="Good Old Finder: GOG-to-Steam matching and minimal-cache pipeline.",
    no_args_is_help=True,
)


def _build_orchestrator(
    data_dir: Path, no_images: bool, http: PoliteHttpClient
) -> PipelineOrchestrator:
    return PipelineOrchestrator(
        data_dir=data_dir,
        gog_client=GogClient(http),
        steam_client=SteamClient(http),
        scorer=MatchScorer(enable_images=not no_images, http=http),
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
) -> None:
    """Initial seed matching GOG catalog games against a local Steam title index."""
    with PoliteHttpClient() as http:
        orch = _build_orchestrator(data_dir=data_dir, no_images=no_images, http=http)
        summary = orch.seed(dataset_path=dataset, max_pages=max_pages, limit=limit)
    typer.echo(
        f"Seed complete: processed={summary.processed}, matched={summary.matched}, "
        f"unmatched={summary.unmatched}, excluded={summary.excluded}, "
        f"output_matches={summary.output_matches}"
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
) -> None:
    """Weekly incremental update: match new GOG IDs and due unmatched retries."""
    with PoliteHttpClient() as http:
        orch = _build_orchestrator(data_dir=data_dir, no_images=no_images, http=http)
        summary = orch.update(max_pages=max_pages, limit=limit)
    typer.echo(
        f"Update complete: processed={summary.processed}, retried={summary.retried}, "
        f"matched={summary.matched}, unmatched={summary.unmatched}, "
        f"output_matches={summary.output_matches}"
    )


@app.command("apply-overrides")
def apply_overrides_cmd(
    data_dir: Annotated[Path, typer.Option("--data-dir", help="Data directory.")] = Path("data"),
) -> None:
    """Recompute data/steam_to_gog.json by applying data/manual_overrides.json."""
    with PoliteHttpClient() as http:
        orch = _build_orchestrator(data_dir=data_dir, no_images=True, http=http)
        output = orch.apply_overrides()
    out_path = data_dir / "steam_to_gog.json"
    typer.echo(f"Applied overrides: {len(output.matches)} matches in {out_path}")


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
) -> None:
    """Run a small bounded matching demo (never runs a full catalog crawl)."""
    with PoliteHttpClient() as http:
        orch = _build_orchestrator(data_dir=output_dir, no_images=no_images, http=http)
        summary = orch.demo(limit=limit, output_dir=output_dir, offline=offline)
    typer.echo(
        f"Demo complete ({'offline' if offline else 'live'}): processed={summary.processed}, "
        f"matched={summary.matched}, unmatched={summary.unmatched}, "
        f"output_matches={summary.output_matches}, output_dir={output_dir}"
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
) -> None:
    """Match a single GOG product ID against Steam and print verifier breakdown."""
    with PoliteHttpClient() as http:
        orch = _build_orchestrator(data_dir=Path("data"), no_images=no_images, http=http)
        details, decision = orch.match_one(gog_id=gog_id, dataset_path=dataset)
    typer.echo(f"GOG {details.gog_id} ({details.title!r}): matched={decision.matched}")
    typer.echo(f"  steam_appid={decision.steam_appid}, score={decision.combined_score:.4f}")
    typer.echo(f"  reason={decision.reason}")
    for name, vscore in decision.verifier_scores.items():
        typer.echo(
            f"  - {name}: score={vscore.score:.4f} available={vscore.available} ({vscore.details})"
        )


def main() -> None:
    """CLI entry point."""
    app()


if __name__ == "__main__":
    main()
