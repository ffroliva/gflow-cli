"""Credit-free read-only CLI command for finding the cut point between overlapping clips."""

from __future__ import annotations

import asyncio
from pathlib import Path

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from gflow_cli import json_output
from gflow_cli._cli_helpers import (
    OutputFormat,
    output_format_option,
    run_with_handlers,
    spends_credits,
)
from gflow_cli.services.video_seam import (
    DEFAULT_MAX_SCORE,
    DEFAULT_SAMPLE_FPS,
    MAX_OVERLAP_S,
    MAX_SAMPLE_FPS,
    MAX_SAMPLE_INTERVALS,
    MIN_SAMPLE_FPS,
    find_video_seam,
    seam_result_payload,
)

console = Console()


@spends_credits(False)
@click.command("seam")
@click.argument("clip_a", type=click.Path(dir_okay=False, path_type=Path))
@click.argument("clip_b", type=click.Path(dir_okay=False, path_type=Path))
@click.option(
    "--overlap",
    type=click.FloatRange(min=0.0, max=MAX_OVERLAP_S, min_open=True),
    required=True,
    help=(
        f"Overlap window in seconds at the end of CLIP_A / start of CLIP_B (<= {MAX_OVERLAP_S:g})."
    ),
)
@click.option(
    "--max-score",
    type=click.FloatRange(min=0.0, max=1.0, min_open=True),
    default=DEFAULT_MAX_SCORE,
    show_default=True,
    help="Maximum acceptable difference score in (0, 1].",
)
@click.option(
    "--sample-fps",
    type=click.FloatRange(min=MIN_SAMPLE_FPS, max=MAX_SAMPLE_FPS),
    default=DEFAULT_SAMPLE_FPS,
    show_default=True,
    help=(
        f"Frame sampling rate in fps ({MIN_SAMPLE_FPS:g}-{MAX_SAMPLE_FPS:g}). "
        f"Overlap in seconds times fps must be at most {MAX_SAMPLE_INTERVALS}."
    ),
)
@output_format_option(allow_id=False)
def seam(
    clip_a: Path,
    clip_b: Path,
    overlap: float,
    max_score: float,
    sample_fps: float,
    as_json: bool,
    output_format: str = "table",
) -> None:
    """Find the best cut between two self-contained local clips (no Flow credits)."""
    is_json = as_json or output_format == OutputFormat.JSON.value

    async def execute() -> None:
        result = await asyncio.to_thread(
            find_video_seam,
            clip_a,
            clip_b,
            overlap=overlap,
            max_score=max_score,
            sample_fps=sample_fps,
        )
        payload = seam_result_payload(result)
        if is_json:
            json_output.emit(payload)
        else:
            table = Table(title="Video seam")
            for key, value in payload.items():
                table.add_row(key.replace("_", " ").title(), escape(str(value)))
            console.print(table)

    run_with_handlers(
        execute, cli_command="video seam", as_json=is_json, output_format=output_format
    )
