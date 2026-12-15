"""`gflow image pptx`: credit-free conversion of layered SVG into an editable PowerPoint deck."""

from __future__ import annotations

from pathlib import Path

import click
from rich.console import Console
from rich.markup import escape

from gflow_cli import json_output
from gflow_cli._cli_helpers import (
    OutputFormat,
    output_format_option,
    run_with_handlers,
    safe_path_text,
    spends_credits,
)
from gflow_cli.services.svg_pptx import svg_pptx_result_payload
from gflow_cli.services.svg_pptx.wiring import build_converter

console = Console()


@spends_credits(False)
@click.command(
    "pptx",
    short_help="Convert layered SVG files into an editable PowerPoint deck (credit-free).",
    help=(
        "Convert one or more SVG files (for example from `gflow image svg`) into a .pptx deck, "
        "one slide per SVG, without contacting Flow. Text becomes editable text boxes, cards "
        "and icons become native shapes, and raster layers become pictures. The first SVG sets "
        "the slide size; later SVGs with another aspect ratio are letterboxed. Effects a deck "
        "cannot express are reported under `degraded`. Images load only from the SVG's own "
        "folder or data: URIs. Existing outputs are refused. Needs the [pptx] extra.\n\n"
        "\b\n"
        "Examples:\n"
        "  gflow image pptx ./svg/slide_layered.svg --out-file deck.pptx\n"
        "  gflow image pptx s1.svg s2.svg s3.svg --out-file deck.pptx --json\n"
    ),
)
@click.argument(
    "svgs",
    nargs=-1,
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option(
    "--out-file",
    required=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help="Output .pptx path. Existing outputs are refused.",
)
@output_format_option(allow_id=False, has_out_file=True)
def pptx(
    svgs: tuple[Path, ...],
    out_file: Path,
    as_json: bool,
    output_format: str = "table",
) -> None:
    """Convert SVGS into one editable PowerPoint deck."""
    json_mode = as_json or output_format == OutputFormat.JSON.value

    async def _run() -> None:
        result = build_converter()([p.expanduser() for p in svgs], out_file.expanduser().absolute())
        if json_mode:
            json_output.emit(svg_pptx_result_payload(result))
            return
        console.print(
            f"[bold green]Deck:[/bold green] {escape(safe_path_text(result.output_file))}  "
            f"[dim]Slides:[/dim] {result.slides}  [dim]Text boxes:[/dim] {result.text_boxes}  "
            f"[dim]Shapes:[/dim] {result.shapes}  [dim]Pictures:[/dim] {result.pictures}"
        )
        if result.degraded:
            summary = ", ".join(f"{k}={v}" for k, v in sorted(result.degraded.items()))
            console.print(f"[yellow]Degraded (converted without the effect):[/yellow] {summary}")
        if result.skipped_images:
            console.print(f"[yellow]Skipped images:[/yellow] {len(result.skipped_images)}")
        for warning in result.warnings:
            console.print(f"[yellow]Warning:[/yellow] {escape(warning)}")

    run_with_handlers(
        _run,
        cli_command="image pptx",
        as_json=json_mode,
        output_format=output_format,
    )
