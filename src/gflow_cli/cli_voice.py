"""Speech synthesis commands: ``gflow voice tts``."""

from __future__ import annotations

from pathlib import Path

import click

from gflow_cli._cli_helpers import spends_credits
from gflow_cli.cli_audio import TTS_HELP, run_tts, tts_options
from gflow_cli.services.audio_narration import Provider


@click.group()
def voice() -> None:
    """Synthesize speech from text.

    Flow Character voice presets are listed by `gflow character voices`.
    """


@spends_credits(True)  # elevenlabs spends ElevenLabs credits; edge is free (#2103)
@voice.command("tts", help=TTS_HELP)
@tts_options
def tts_command(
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
        cli_command="voice tts",
    )
