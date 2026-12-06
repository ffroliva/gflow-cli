"""Local speech synthesis commands."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import click

from gflow_cli import json_output
from gflow_cli._cli_helpers import (
    OutputFormat,
    deprecated,
    output_format_option,
    run_with_handlers,
    spends_credits,
)
from gflow_cli.services.audio_narration import Provider, narrate


@click.group()
def audio() -> None:
    """Local audio commands (narration moved to `gflow voice tts`)."""


TTS_HELP = """Synthesize TEXT (or --text-file) into a local audio file.

    Narration text is sent to the selected third-party provider. This does not use Flow credits.
    """

_NOTICE = "Warning: 'gflow audio narrate' is deprecated; use 'gflow voice tts'."


def tts_options(fn: Callable[..., Any]) -> Callable[..., Any]:
    """The arguments and options shared by ``voice tts`` and ``audio narrate``."""
    options = (
        click.argument("text", required=False),
        click.option(
            "--text-file",
            type=click.Path(dir_okay=False, path_type=Path),
            help="Read narration text from a UTF-8 file instead of TEXT.",
        ),
        click.option(
            "--out-file",
            required=True,
            type=click.Path(dir_okay=False, path_type=Path),
            help=(
                "Write the synthesized audio here. Existing outputs are refused, except an "
                "empty leftover older than 60 s from an interrupted run, which is cleared."
            ),
        ),
        click.option(
            "--provider",
            type=click.Choice(("edge", "gemini"), case_sensitive=False),
            default="edge",
            show_default=True,
            help=(
                "Speech provider. Narration text is sent to the selected third-party "
                "provider; no Flow credits are used."
            ),
        ),
        click.option("--voice", help="Provider voice ID."),
        click.option(
            "--rate", default="+0%", show_default=True, help="Speech rate adjustment (edge only)."
        ),
        click.option(
            "--pitch",
            default="+0Hz",
            show_default=True,
            help="Speech pitch adjustment (edge only).",
        ),
        output_format_option(has_out_file=True),
    )
    for option in reversed(options):
        fn = option(fn)
    return fn


def run_tts(
    *,
    text: str | None,
    text_file: Path | None,
    out_file: Path,
    provider: Provider,
    voice: str | None,
    rate: str,
    pitch: str,
    as_json: bool,
    output_format: str,
    cli_command: str,
) -> None:
    """Validate the arguments, synthesize, and print the result for either command name."""
    if text is not None and text_file is not None:
        raise click.UsageError("TEXT and --text-file are mutually exclusive.")
    if text is None and text_file is None:
        raise click.UsageError("Provide TEXT or --text-file.")
    is_json = as_json or output_format == OutputFormat.JSON.value

    async def execute() -> None:
        result = await asyncio.to_thread(
            narrate,
            text=text,
            text_file=text_file.expanduser() if text_file else None,
            out_file=out_file.expanduser(),
            provider=provider,
            voice=voice,
            rate=rate,
            pitch=pitch,
        )
        if output_format == OutputFormat.ID.value:
            click.echo(result.out_file)
        elif is_json:
            json_output.emit(result.payload())
        else:
            click.echo(f"Narration saved to {result.out_file} ({result.provider}).")

    run_with_handlers(
        execute, cli_command=cli_command, as_json=is_json, output_format=output_format
    )


@spends_credits(False)
@deprecated(("voice", "tts"))
@audio.command("narrate", help="Deprecated: use 'gflow voice tts'. " + TTS_HELP)
@tts_options
def narrate_command(
    text: str | None,
    text_file: Path | None,
    out_file: Path,
    provider: Provider,
    voice: str | None,
    rate: str,
    pitch: str,
    as_json: bool,
    output_format: str = "table",
) -> None:
    click.echo(_NOTICE, err=True)
    run_tts(
        text=text,
        text_file=text_file,
        out_file=out_file,
        provider=provider,
        voice=voice,
        rate=rate,
        pitch=pitch,
        as_json=as_json,
        output_format=output_format,
        cli_command="audio narrate",
    )
