"""Shared Typer CLI option type aliases and validators for `gof-pipeline`."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Annotated

import typer

from good_old_finder.matchers.decision_gemini import (
    DEFAULT_GEMINI_RPD,
    DEFAULT_GEMINI_RPM,
    DEFAULT_GEMINI_TPM,
)
from good_old_finder.matchers.decision_model import DEFAULT_MIN_NOUL_PROBABILITY
from good_old_finder.matchers.decision_providers import DEFAULT_DECISION_MODEL_SPEC


def validate_checkpoint_every(value: int) -> int:
    """Ensure checkpoint interval is at least 1."""
    if value < 1:
        raise typer.BadParameter("must be >= 1")
    return value


def validate_non_negative(value: int) -> int:
    """Ensure integer option is >= 0."""
    if value < 0:
        raise typer.BadParameter("must be >= 0")
    return value


def validate_optional_non_negative(value: int | None) -> int | None:
    """Ensure optional integer option is None or >= 0."""
    if value is not None and value < 0:
        raise typer.BadParameter("must be >= 0")
    return value


def validate_score_bound(value: float) -> float:
    """Ensure score bound is a finite float in [0.0, 1.0]."""
    if not math.isfinite(value) or not (0.0 <= value <= 1.0):
        raise typer.BadParameter("must be between 0.0 and 1.0")
    return value


def validate_non_negative_float(value: float) -> float:
    """Ensure float option is finite and >= 0.0."""
    if not math.isfinite(value) or value < 0.0:
        raise typer.BadParameter("must be >= 0.0")
    return value


NoImagesOpt = Annotated[
    bool,
    typer.Option("--no-images", help="Disable image perceptual hash & context images."),
]
WithDecisionModelOpt = Annotated[
    bool,
    typer.Option(
        "--with-decision-model",
        help="Enable decision model verification for uncertain/low matches.",
    ),
]
DecisionModelOpt = Annotated[
    str,
    typer.Option(
        "--decision-model",
        "--decision-model-id",
        help=(
            "Decision model as <provider>/<model> "
            "(e.g. hf/d3-mini, hf/vllm-sr/d3-mini, gemini/gemini-decision-2)."
        ),
    ),
]
DecisionThresholdOpt = Annotated[
    float,
    typer.Option("--decision-threshold", help="Minimum noul probability to accept match."),
]
VerifyLowScoreOpt = Annotated[
    bool,
    typer.Option(
        "--verify-low-score/--no-verify-low-score",
        help="Also ask decision model on < 0.20 matches to populate potential matches.",
    ),
]
UseGpuOpt = Annotated[
    bool,
    typer.Option(
        "--use-gpu/--no-use-gpu",
        help="Run local HF decision model on GPU (ROCm/CUDA) instead of CPU (opt-in).",
    ),
]
DecisionDeviceOpt = Annotated[
    str | None,
    typer.Option(
        "--decision-device",
        help="Explicit local HF device override (e.g. cpu, rocm, rocm:0, cuda:0).",
    ),
]
DecisionRpmOpt = Annotated[
    int | None,
    typer.Option(
        "--decision-rpm",
        callback=validate_optional_non_negative,
        help=(
            "Max REST decision API requests per minute "
            f"(Gemini free-tier default: {DEFAULT_GEMINI_RPM}; 0 disables)."
        ),
    ),
]
DecisionTpmOpt = Annotated[
    int | None,
    typer.Option(
        "--decision-tpm",
        callback=validate_optional_non_negative,
        help=(
            "Max REST decision API tokens per minute "
            f"(Gemini free-tier default: {DEFAULT_GEMINI_TPM}; 0 disables)."
        ),
    ),
]
DecisionRpdOpt = Annotated[
    int | None,
    typer.Option(
        "--decision-rpd",
        callback=validate_optional_non_negative,
        help=(
            "Max REST decision API requests per run/day "
            f"(Gemini free-tier default: {DEFAULT_GEMINI_RPD}; 0 disables)."
        ),
    ),
]
DecisionApiKeyOpt = Annotated[
    str | None,
    typer.Option(
        "--decision-api-key",
        help="API key override for REST decision providers (prefer GEMINI_API_KEY env var).",
    ),
]
CheckpointEveryOpt = Annotated[
    int,
    typer.Option(
        "--checkpoint-every",
        callback=validate_checkpoint_every,
        help="Atomically flush checkpoints every N finished games.",
    ),
]
VerboseOpt = Annotated[
    bool,
    typer.Option("--verbose", "-v", help="Show detailed candidate and verifier logs."),
]
QuietOpt = Annotated[
    bool,
    typer.Option("--quiet", "-q", help="Suppress progress bar and intermediate logs."),
]
LogFileOpt = Annotated[
    Path | None,
    typer.Option("--log-file", help="Audit log path (default: <data_dir>/match_log.sqlite3)."),
]
NoLogFileOpt = Annotated[
    bool,
    typer.Option("--no-log-file", help="Disable local SQLite match audit logging."),
]

__all__ = [
    "DEFAULT_DECISION_MODEL_SPEC",
    "DEFAULT_MIN_NOUL_PROBABILITY",
    "CheckpointEveryOpt",
    "DecisionApiKeyOpt",
    "DecisionDeviceOpt",
    "DecisionModelOpt",
    "DecisionRpdOpt",
    "DecisionRpmOpt",
    "DecisionThresholdOpt",
    "DecisionTpmOpt",
    "LogFileOpt",
    "NoImagesOpt",
    "NoLogFileOpt",
    "QuietOpt",
    "UseGpuOpt",
    "VerboseOpt",
    "VerifyLowScoreOpt",
    "WithDecisionModelOpt",
    "validate_checkpoint_every",
    "validate_non_negative",
    "validate_non_negative_float",
    "validate_optional_non_negative",
    "validate_score_bound",
]
