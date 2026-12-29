"""Audio commands: local narration and generated sound effects."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import click
import structlog

from gflow_cli import json_output
from gflow_cli._cli_helpers import (
    OutputFormat,
    deprecated,
    output_format_option,
    run_with_handlers,
    spends_credits,
)
from gflow_cli.errors import exit_code_for
from gflow_cli.observability import emit_error_event
from gflow_cli.services.audio_narration import Provider, narrate
from gflow_cli.services.sound_generation import (
    SoundReport,
    generate_sounds,
    generate_sounds_until_cancelled,
    is_free_source,
)

_log = structlog.get_logger(__name__)


@click.group()
def audio() -> None:
    """Sound effects (narration moved to `gflow voice tts`)."""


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
            type=click.Choice(("edge", "gemini", "elevenlabs"), case_sensitive=False),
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
        click.option(
            "--max-credits",
            type=click.IntRange(min=0),
            default=None,
            help=(
                "Spend limit in ElevenLabs credits (required for --provider elevenlabs; "
                "1 credit per character expected)."
            ),
        ),
        click.option(
            "--timings",
            is_flag=True,
            default=False,
            help=(
                "Write a word-level timings sidecar (<out-file>.words.json, schema words/1) "
                "beside the audio file. Edge and ElevenLabs require PyAV [chain]. "
                "Gemini bills for synthesis and saves audio, then returns an error "
                "because timings are unavailable."
            ),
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
    max_credits: int | None = None,
    timings: bool = False,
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
            max_credits=max_credits,
            timings=timings,
            on_expected_cost=lambda n: click.echo(
                f"Expected cost: {n} ElevenLabs credits.", err=True
            ),
        )
        if output_format == OutputFormat.ID.value:
            click.echo(result.out_file)
        elif is_json:
            json_output.emit(result.payload())
        else:
            extra = f" Timings: {result.timings_path}." if result.timings_path else ""
            click.echo(f"Narration saved to {result.out_file} ({result.provider}).{extra}")

    run_with_handlers(
        execute, cli_command=cli_command, as_json=is_json, output_format=output_format
    )


@spends_credits(True)  # elevenlabs spends ElevenLabs credits; edge is free (#2103)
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
    max_credits: int | None = None,
    timings: bool = False,
    as_json: bool = False,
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
        max_credits=max_credits,
        timings=timings,
        as_json=as_json,
        output_format=output_format,
        cli_command="audio narrate",
    )


@spends_credits(True)
@audio.command("generate")
@click.argument("plan", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--force", is_flag=True, help="Regenerate sounds whose file already exists.")
@click.option(
    "--dry-run",
    is_flag=True,
    help="List what would be generated, its seconds and expected cost; no key, no request.",
)
@click.option(
    "--max-credits",
    type=click.IntRange(min=0),
    default=None,
    help=(
        "Cap the run's provider cost, in the provider's own unit (ElevenLabs or Flow Music "
        "credits). A request is refused when its estimated cost would bring the run over the "
        "cap; a reply that charges more than its estimate can pass the cap by the difference, "
        "and the run then stops."
    ),
)
@click.option(
    "--profile",
    default=None,
    help="Profile name for Flow Music sounds (signed in via `gflow auth login --music`).",
)
@click.option(
    "--allow-public-clips",
    is_flag=True,
    default=False,
    help="Acknowledge that Flow Music clips are reachable by public URL.",
)
@output_format_option()
def generate_command(
    plan: Path,
    force: bool,
    dry_run: bool,
    max_credits: int | None,
    profile: str | None,
    allow_public_clips: bool,
    as_json: bool,
    output_format: str = "table",
) -> None:
    """Generate the sound effects or music cues listed in the TOML file PLAN.

    Each sound is sent to its declared source: ElevenLabs (key in ELEVENLABS_API_KEY) or
    Flow Music (`source = "flow-music"`, signed in via `gflow auth login --music` and
    requiring --allow-public-clips) or Openverse (`source = "openverse"`, free, no account:
    the prompt is a search for a CC0 or CC BY recording, credited in manifest.json). Existing
    files are kept unless --force, and manifest.json in the output folder records every
    sound's provenance.
    """
    is_json = as_json or output_format == OutputFormat.JSON.value

    async def execute() -> None:
        report = await generate_sounds_until_cancelled(  # Ctrl-C stops before the next request
            generate_sounds,
            plan.expanduser(),
            force=force,
            dry_run=dry_run,
            max_credits=max_credits,
            profile=profile,
            allow_public_clips=allow_public_clips,
            progress=_progress_to_stderr,
        )
        if is_json:
            json_output.emit(report.payload())
        elif output_format == OutputFormat.ID.value:
            for outcome in report.outcomes:
                if outcome.status in ("made", "kept"):
                    click.echo(outcome.path)
        else:
            _print_summary(report)
        if report.halted is not None:
            if is_json:  # the report above is the error envelope; log it as other commands do
                emit_error_event(_log, report.halted, cli_command="audio generate")
                sys.exit(exit_code_for(report.halted))
            raise report.halted

    run_with_handlers(
        execute, cli_command="audio generate", as_json=is_json, output_format=output_format
    )


def _print_summary(report: SoundReport) -> None:
    if report.dry_run:
        click.echo(
            f"Dry run: {report.seconds:g} s to generate, expected cost "
            f"{report.expected_cost} credits."
        )
    elif report.unknown:
        click.echo(
            f"Spent at least {report.spent} credits (the charge for {', '.join(report.unknown)} "
            f"is unknown); manifest: {report.manifest}"
        )
    else:
        click.echo(f"Spent {report.spent} credits; manifest: {report.manifest}")
    for outcome in report.outcomes:
        for attempt in outcome.failed_attempts:
            click.echo(_failed_attempt_line(outcome.sound.file, attempt))


def _failed_attempt_line(file: str, attempt: dict[str, Any]) -> str:
    """A charged sound that was not saved, and how to recover it without paying again."""
    cost: Any = attempt.get("cost") or {}
    charge = f"{cost.get('amount', '?')} {cost.get('unit', 'credits')}"
    part = attempt.get("part")
    if "job" in attempt:
        return f"{file}: an attempt may have been charged. {attempt.get('error', '')}"
    if is_free_source(attempt.get("source")):
        kept = f"is in {part}; rename it to {file} and run again to keep it."
        return f"{file}: a free attempt " + ("was not saved." if part is None else kept)
    if part is None:
        return f"{file}: a paid attempt ({charge}) was not saved."
    return (
        f"{file}: a paid attempt ({charge}) is in {part}; rename it to {file} "
        "and run again to keep it without a new charge."
    )


def _progress_to_stderr(line: str) -> None:
    click.echo(line, err=True)  # stdout stays valid JSON under --json
