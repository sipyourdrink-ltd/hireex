"""Rich-table renderer + optional JSON emitter for eval results."""

from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path

from rich.console import Console
from rich.table import Table

from core.eval.runner import EvalResult


def _truncate(value: str, width: int) -> str:
    return (value[: width - 1] + "…") if len(value) > width else value


def render(result: EvalResult, *, json_out: Path | None = None) -> None:
    """Print the eval summary, confusion matrix, and disagreements.

    Args:
        result: Aggregated eval output from
            :func:`core.eval.runner.run_eval`.
        json_out: If given, also write the structured result to this path.
    """
    console = Console()

    console.print(
        f"\n[bold]HireEx eval[/bold]  "
        f"N={result.n}  MAE={result.mae:.2f}  "
        f"agreement={result.agreement * 100:.1f}%\n",
    )

    if result.n == 0:
        console.print(
            "[yellow]No user-labeled rows found. Label jobs in the dashboard "
            "(applied/skipped/next) before running eval.[/yellow]",
        )
    else:
        confusion = Table(
            title="Confusion (rows = user_action, cols = predicted bucket)",
        )
        confusion.add_column("action \\ pred", style="bold")
        for col in ("applied", "next", "skipped"):
            confusion.add_column(col, justify="right")
        for action in ("applied", "next", "skipped"):
            row = result.confusion.get(action, {})
            confusion.add_row(
                action,
                str(row.get("applied", 0)),
                str(row.get("next", 0)),
                str(row.get("skipped", 0)),
            )
        console.print(confusion)

        disagreements = Table(title="Top-10 disagreements (|delta| desc)")
        disagreements.add_column("id", justify="right")
        disagreements.add_column("title")
        disagreements.add_column("company")
        disagreements.add_column("action")
        disagreements.add_column("old", justify="right")
        disagreements.add_column("new", justify="right")
        disagreements.add_column("Δ", justify="right")
        for r in result.top_disagreements:
            disagreements.add_row(
                str(r.id),
                _truncate(r.role_title, 40),
                _truncate(r.company_title, 20),
                r.user_action,
                f"{r.old_score:.1f}" if r.old_score is not None else "—",
                f"{r.new_score:.1f}",
                f"{r.delta:+.1f}",
            )
        console.print(disagreements)

    if json_out is not None:
        payload = {
            "n": result.n,
            "mae": result.mae,
            "agreement": result.agreement,
            "confusion": result.confusion,
            "top_disagreements": [asdict(r) for r in result.top_disagreements],
        }
        json_out.parent.mkdir(parents=True, exist_ok=True)
        json_out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        console.print(f"[green]Wrote eval JSON to {json_out}[/green]")
