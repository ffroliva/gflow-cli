"""MCP audio tools: local narration and generated sound effects."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any, Literal

import structlog
from pydantic import Field

from gflow_cli.config import get_settings
from gflow_cli.errors import ConfigurationError, exit_code_for
from gflow_cli.mcp import tools as common
from gflow_cli.mcp.out_file import network_input_is_refused
from gflow_cli.mcp.server import no_spend_active, server
from gflow_cli.services.audio_narration import (
    narrate,
    preflight_elevenlabs,
    validate_narration,
    validate_output,
)
from gflow_cli.services.sound_generation import (
    SoundReport,
    check_sound_plan,
    generate_sounds,
    generate_sounds_until_cancelled,
    load_sound_plan,
)
from gflow_cli.services.word_timings import sidecar_path_for

log = structlog.get_logger(__name__)

_DESCRIPTION = (
    "Synthesize a local narration audio file. Narration text is sent to the selected "
    "provider (Microsoft Edge Read Aloud, Google Gemini, or ElevenLabs); this uses no Flow "
    "credits. Gemini requires GFLOW_CLI_GEMINI_TTS_API_KEY. ElevenLabs requires "
    "ELEVENLABS_API_KEY, a voice ID, and max_credits (1 credit per character expected), and is "
    "disabled under --no-spend. Output paths stay inside the configured output directory. "
    "With timings=true, Edge and ElevenLabs require PyAV [chain] and write "
    "<out_file>.words.json. Gemini bills for synthesis and saves audio, then returns an "
    "error because timings are unavailable."
)


async def _synthesize(
    text: str,
    out_file: str,
    provider: Literal["edge", "gemini", "elevenlabs"],
    voice: str | None,
    rate: str,
    pitch: str,
    max_credits: int | None,
    timings: bool,
    tool_name: str,
) -> dict[str, Any]:
    if provider == "elevenlabs" and no_spend_active():
        raise ConfigurationError(
            "MCP no-spend mode disables paid ElevenLabs narration.",
            status=403,
            charged="no",
            remediation_hint=(
                "ElevenLabs TTS needs an MCP server started without --no-spend "
                "(and without GFLOW_MCP_NO_SPEND); provider='edge' stays available here."
            ),
        )
    validate_narration(text, provider, rate, pitch, max_credits=max_credits, timings=timings)
    output = common._confined_output_file(out_file)  # pyright: ignore[reportPrivateUsage]
    if isinstance(output, dict):
        return output
    if provider == "elevenlabs":
        # Before the rate token and the folder: a refused call must cost neither.
        preflight_elevenlabs(
            text,
            voice=voice,
            rate=rate,
            pitch=pitch,
            max_credits=max_credits,
            settings=get_settings(),
        )
        if Path(output).parent.is_dir():  # no folder yet means no file to collide with
            validate_output(Path(output))
            if timings:
                validate_output(sidecar_path_for(Path(output)))
    if provider == "elevenlabs" and not await common._rate_limiter.acquire():  # pyright: ignore[reportPrivateUsage]
        log.warning("mcp.tool.rate_limited", tool=tool_name)
        return common._rate_limited_envelope()  # pyright: ignore[reportPrivateUsage]
    out_path = Path(output)
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Output",
            f"Cannot create the output directory {out_path.parent}; "
            "choose an out_file whose parent is a writable directory.",
        )
    result = await asyncio.to_thread(
        narrate,
        text=text,
        out_file=out_path,
        provider=provider,
        voice=voice,
        rate=rate,
        pitch=pitch,
        max_credits=max_credits,
        timings=timings,
    )
    return result.payload()


def _narration_tool(name: str, description: str) -> Callable[..., Awaitable[dict[str, Any]]]:
    """Register one narration tool; the current and the deprecated name share this signature."""

    async def tool(
        text: str,
        *,
        out_file: str,
        provider: Literal["edge", "gemini", "elevenlabs"] = "edge",
        voice: str | None = None,
        rate: str = "+0%",
        pitch: str = "+0Hz",
        max_credits: Annotated[int | None, Field(ge=0, strict=True)] = None,
        timings: Annotated[bool, Field(strict=True)] = False,
    ) -> dict[str, Any]:
        """Create a narration file from text."""
        return await _synthesize(
            text=text,
            out_file=out_file,
            provider=provider,
            voice=voice,
            rate=rate,
            pitch=pitch,
            max_credits=max_credits,
            timings=timings,
            tool_name=name,
        )

    tool.__name__ = name  # the guard's log and telemetry, and the schema title, read it
    guarded = common._guarded(tool)  # pyright: ignore[reportPrivateUsage]
    server.tool(name=name, description=description)(guarded)
    return guarded


gflow_voice_tts = _narration_tool("gflow_voice_tts", _DESCRIPTION)
gflow_narrate = _narration_tool("gflow_narrate", "Deprecated: use gflow_voice_tts. " + _DESCRIPTION)


@server.tool(
    name="gflow_generate_audio",
    description=(
        "Generate the sound effects and music cues listed in a TOML plan file (twin of `gflow "
        "audio generate`). The plan holds `out` (output folder, relative to the plan) and "
        "[[sounds]] tables with `id`, `prompt`, `seconds` (0.5 to 30 for ElevenLabs; 0.5 to 600 "
        "for Flow Music), optional `influence` (0 to 1, ElevenLabs only), optional `source` "
        "(`elevenlabs`, `flow-music` or `openverse`), and for Flow Music optional `start` "
        "(offset in seconds >= 0) and `format` (`mp3` or `wav`). ElevenLabs uses "
        "ELEVENLABS_API_KEY and bills "
        "ElevenLabs credits (about 10 per second; no Flow credits are used). Flow Music (`source = "
        '"flow-music"`) uses the Flow Music session saved in `profile` via `gflow auth login '
        "--music`, bills Flow Music credits (5 per song, 60 tokens), saves the untouched complete "
        "song as `<id>.full.<ext>` beside the trimmed/looped `<id>.<mp3|wav>`, re-cuts locally for "
        "0 credits when `start`/`seconds`/`format` change, restores missing complete songs (or "
        "legacy `public_url` entries) for 0 credits via direct URL or `POST /__api/clips` without "
        "regenerating, records optional metadata when available (`clip_id`, `audio_url`, "
        "`wav_url`, `full_file`, `full_duration_seconds`, `full_sha256`, `title`, `model`, "
        "`lyrics`, `generated_at`, `start`; omitted when unavailable), archives earlier manifest "
        "records (not audio files) in `previous_songs` on `force=true` (copy the old complete "
        "file first to keep it, since a same-extension replacement can overwrite it and "
        "invalidate its old URL), and requires "
        "`allow_public_clips=true` because Flow Music clips are reachable "
        'by public URL. Openverse (`source = "openverse"`) is free and needs no key or session: '
        "the prompt is a search for a CC0 or CC BY recording, delivered at its own length (trimmed "
        "when longer than `seconds`), with its licence and credit line in manifest.json; it "
        "costs 0 and can be mixed with `max_credits`. Existing files are kept unless force=true. "
        "dry_run=true needs no key or session, sends nothing and returns the seconds and expected "
        "cost. max_credits refuses a request whose estimated cost would bring the summed provider "
        "cost over the cap (a dry run applies it to the expected cost, and a plan mixing multiple "
        "providers cannot use max_credits); a reply that charges "
        "more than its estimate can pass the cap by the difference, and the run then stops. "
        "A reply that states no charge leaves that sound's cost null (estimated_cost kept), "
        "makes spent a lower bound (spent_is_lower_bound); with max_credits, exit 45 occurs "
        "only if a later sound needs a request. If the last request has unknown cost, or all "
        "later sounds are kept, the run succeeds with the lower-bound flag. An authentication, "
        "quota or "
        "validation refusal, or the cap, halts the run: the result has status 'error' with the "
        "problem details, message, docs and exit_code under 'error', alongside the run report "
        "(sounds, spent); the remaining sounds are 'skipped'. Cancelling the call stops the run "
        "before its next request. One run per output folder at a time. manifest.json in the "
        "output folder records each sound's status and provenance (source, licence, cost, "
        "seconds, public_url), rewritten after every sound; a charged sound that could not be "
        "saved stays in "
        "its 'failed_attempts' (provenance, cost and the .part file holding it) until the "
        "sound is made. While the attempt is still listed there, renaming its .part file to "
        "the sound's file keeps its provenance on the next run only when exactly one matching "
        "attempt has a missing part file. A sound left 'pending' (stopped between payment and "
        "rename) resumes without a request and replaces the target even without force=true; copy "
        "any existing file to keep first. A dry run reports it as kept and moves nothing. If its "
        "digest mismatches and the target is absent, the next run may make another paid request. "
        "A failed pending-record write returns the typed error and leaves the paid .part in "
        "place; a later manifest write records its charge when possible. "
        "The plan path stays inside the configured "
        "output directory."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_generate_audio(
    plan: str,
    *,
    force: bool = False,
    dry_run: bool = False,
    max_credits: int | None = None,
    profile: str | None = None,
    allow_public_clips: bool = False,
) -> dict[str, Any]:
    """Generate every sound of a plan file."""
    try:
        plan_path = common._confine_to_output_dir(plan)  # pyright: ignore[reportPrivateUsage]
    except ValueError as exc:
        return common._bad_param("Invalid Plan", str(exc))  # pyright: ignore[reportPrivateUsage]
    if not plan_path.is_file():
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Plan", f"Plan file '{plan}' does not exist."
        )
    sound_plan = load_sound_plan(plan_path)
    if network_input_is_refused(sound_plan.out, get_settings().output_dir):
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Plan", f"Sound plan output folder {sound_plan.out!r} is a network path."
        )
    if max_credits is not None and max_credits < 0:
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Parameter", "max_credits must be 0 or more."
        )
    check_sound_plan(
        plan_path,
        profile=profile,
        allow_public_clips=allow_public_clips,
        max_credits=max_credits,
    )  # pure checks: a refused plan takes no token
    if not dry_run and not await common._rate_limiter.acquire():  # pyright: ignore[reportPrivateUsage]
        log.warning("mcp.tool.rate_limited", tool="gflow_generate_audio")
        return common._rate_limited_envelope()  # pyright: ignore[reportPrivateUsage]
    report = await generate_sounds_until_cancelled(  # a cancel stops before the next request
        generate_sounds,
        plan_path,
        force=force,
        dry_run=dry_run,
        max_credits=max_credits,
        profile=profile,
        allow_public_clips=allow_public_clips,
    )
    return _mcp_result(report)


def _mcp_result(report: SoundReport) -> dict[str, Any]:
    """The run report; a halted run carries the MCP failure envelope, not the CLI's "fail"."""
    out = report.payload()
    if report.halted is not None:
        error = common._gflow_error_dict(report.halted)  # pyright: ignore[reportPrivateUsage]
        out.update(status="error", error={**error, "exit_code": exit_code_for(report.halted)})
    return out
