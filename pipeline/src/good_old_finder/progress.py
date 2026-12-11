"""Rich progress bars and structured step-by-step console logging."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Protocol

from rich.console import Console
from rich.markup import escape
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TaskID,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)

from good_old_finder.models import GogCatalogItem, MatchDecision


class PhaseHandle(Protocol):
    """Handle for advancing and updating the active progress bar."""

    def advance(self, amount: int = 1, *, status: str | None = None) -> None:
        """Advance progress by `amount` items and optionally update status text."""
        ...

    def set_total(self, total: int | None) -> None:
        """Set or refine the total item count for the active progress bar."""
        ...

    def set_status(self, status: str) -> None:
        """Update the trailing status text without advancing progress."""
        ...


class ProgressReporter(Protocol):
    """Protocol for pipeline progress bars and step-by-step logging."""

    def info(self, message: str) -> None:
        """Log a high-level pipeline step message."""
        ...

    def detail(self, message: str) -> None:
        """Log verbose diagnostic details (hidden unless --verbose)."""
        ...

    def warning(self, message: str) -> None:
        """Log a warning message (e.g. HTTP rate-limit retry waits)."""
        ...

    def log_decision(
        self,
        item: GogCatalogItem,
        decision: MatchDecision,
        *,
        manual_status: str | None = None,
        next_check_at: str | None = None,
    ) -> None:
        """Log the per-game matching outcome."""
        ...

    def phase(
        self, label: str, total: int | None = None
    ) -> AbstractContextManager[PhaseHandle]:
        """Open a progress-tracked phase context."""
        ...


class _NullPhaseHandle:
    def advance(self, amount: int = 1, *, status: str | None = None) -> None:
        return None

    def set_total(self, total: int | None) -> None:
        return None

    def set_status(self, status: str) -> None:
        return None


class NullProgressReporter:
    """Silent no-op reporter used by default in unit tests."""

    def info(self, message: str) -> None:
        return None

    def detail(self, message: str) -> None:
        return None

    def warning(self, message: str) -> None:
        return None

    def log_decision(
        self,
        item: GogCatalogItem,
        decision: MatchDecision,
        *,
        manual_status: str | None = None,
        next_check_at: str | None = None,
    ) -> None:
        return None

    @contextmanager
    def phase(self, label: str, total: int | None = None) -> Iterator[PhaseHandle]:
        yield _NullPhaseHandle()


class _RichPhaseHandle:
    def __init__(self, progress: Progress, task_id: TaskID) -> None:
        self._progress = progress
        self._task_id = task_id

    def advance(self, amount: int = 1, *, status: str | None = None) -> None:
        if status is not None:
            self._progress.update(self._task_id, advance=amount, status=escape(status))
        else:
            self._progress.update(self._task_id, advance=amount)

    def set_total(self, total: int | None) -> None:
        self._progress.update(self._task_id, total=total)

    def set_status(self, status: str) -> None:
        self._progress.update(self._task_id, status=escape(status))


class RichProgressReporter:
    """Interactive Rich progress bar and console logger for CLI commands."""

    def __init__(
        self,
        *,
        verbose: bool = False,
        quiet: bool = False,
        console: Console | None = None,
    ) -> None:
        self.verbose = verbose
        self.quiet = quiet
        self.console = console or Console(stderr=True)
        self._active_progress: Progress | None = None

    def _print(self, markup: str) -> None:
        if self.quiet:
            return
        if self._active_progress is not None:
            self._active_progress.console.print(markup)
        else:
            self.console.print(markup)

    def info(self, message: str) -> None:
        """Emit an informational step message."""
        self._print(f"[cyan]\\[info][/cyan] {escape(message)}")

    def detail(self, message: str) -> None:
        """Emit a verbose diagnostic message when verbose=True."""
        if not self.verbose:
            return
        self._print(f"[dim]  · {escape(message)}[/dim]")

    def warning(self, message: str) -> None:
        """Emit a warning message."""
        self._print(f"[yellow]\\[warn][/yellow] {escape(message)}")

    def log_decision(
        self,
        item: GogCatalogItem,
        decision: MatchDecision,
        *,
        manual_status: str | None = None,
        next_check_at: str | None = None,
    ) -> None:
        """Emit a concise, color-coded per-game outcome line."""
        if self.quiet:
            return
        safe_title = escape(item.title)
        if manual_status == "excluded":
            self._print(
                f"[cyan]\\[EXCLUDED][/cyan] GOG {escape(item.gog_id)} "
                f"({safe_title}) via manual override"
            )
            return
        if manual_status == "matched":
            self._print(
                f"[green]\\[MATCH][/green] GOG {escape(item.gog_id)} "
                f"({safe_title}) -> Steam {decision.steam_appid} (manual override)"
            )
            return

        if decision.match_tier == "primary" or decision.matched:
            d3_note = (
                f" via {escape(decision.decision_model)}"
                if decision.decision_verified and decision.decision_model
                else ""
            )
            self._print(
                f"[green]\\[MATCH][/green] GOG {escape(item.gog_id)} ({safe_title}) -> "
                f"Steam {decision.steam_appid} (score={decision.combined_score:.2f}{d3_note})"
            )
        elif decision.match_tier == "potential":
            self._print(
                f"[yellow]\\[POTENTIAL][/yellow] GOG {escape(item.gog_id)} ({safe_title}) -> "
                f"Steam {decision.steam_appid} (score={decision.combined_score:.2f}, "
                f"reason={escape(decision.reason)})"
            )
        else:
            retry_note = f", next_check={escape(next_check_at)}" if next_check_at else ""
            self._print(
                f"[dim]\\[UNMATCHED][/dim] GOG {escape(item.gog_id)} ({safe_title}) "
                f"(best={decision.combined_score:.2f}, "
                f"{escape(decision.reason)}{retry_note})"
            )

        if self.verbose and decision.verifier_scores:
            parts = [
                f"{name}={vs.score:.2f}"
                for name, vs in decision.verifier_scores.items()
                if vs.available
            ]
            if parts:
                self.detail("verifiers: " + ", ".join(parts))

    @contextmanager
    def phase(self, label: str, total: int | None = None) -> Iterator[PhaseHandle]:
        """Display a live Rich progress bar on TTYs, or silent bar on pipes/quiet."""
        if self.quiet:
            yield _NullPhaseHandle()
            return

        disable_bar = not self.console.is_terminal
        progress = Progress(
            SpinnerColumn(),
            TextColumn("[bold blue]{task.description}"),
            BarColumn(bar_width=24),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
            TimeRemainingColumn(),
            TextColumn("{task.fields[status]}"),
            console=self.console,
            transient=False,
            disable=disable_bar,
        )
        with progress:
            task_id = progress.add_task(escape(label), total=total, status="")
            prev = self._active_progress
            self._active_progress = progress
            try:
                yield _RichPhaseHandle(progress, task_id)
            finally:
                self._active_progress = prev
