"""Provider selection and safe output handling for local narration audio."""

from __future__ import annotations

import importlib
import os
import re
import secrets
from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Literal

import structlog

from gflow_cli.config import Settings, get_settings
from gflow_cli.errors import (
    Charged,
    ConfigurationError,
    CreditCapExceededError,
    NextAction,
    VideoAssemblyError,
    WireFormatError,
)
from gflow_cli.services.run_lock import run_lock
from gflow_cli.services.speech_ports import SpeechSynthesizer, SynthesisRequest, SynthesisResult
from gflow_cli.services.speech_synthesizers import (
    EdgeTtsSynthesizer,
    ElevenLabsTtsSynthesizer,
    GeminiTtsSynthesizer,
)
from gflow_cli.services.speech_synthesizers.elevenlabs import expected_tts_cost, validate_request
from gflow_cli.services.video_assembly import clear_stale_reservation, publish_output
from gflow_cli.services.word_timings import (
    audio_duration_ms,
    build_sidecar_document,
    infer_language,
    sidecar_path_for,
    write_sidecar_atomic,
)

Provider = Literal["edge", "gemini", "elevenlabs"]
_PROVIDERS = ("edge", "gemini", "elevenlabs")
_PAID_PROVIDERS = ("gemini", "elevenlabs")

_log = structlog.get_logger(__name__)

_WRITABLE_OUT_FILE_HINT = "Choose an output file path inside a writable directory."
_PAID_WRITE_HINT = (
    "The audio was not saved and may already be billed: check the provider's usage history, then "
    "free some disk space or choose a writable directory before you run it again."
)
_EXISTING_OUT_FILE_HINT = (
    "Choose an output file path that does not already exist, or remove the existing file."
)


@dataclass(frozen=True)
class NarrationResult:
    out_file: Path
    provider: Provider
    media_type: str
    expected_cost: int | None = None
    cost: int | None = None
    cost_unit: str | None = None
    timings_path: Path | None = None

    def payload(self) -> dict[str, str | int | None]:
        """The success payload shared by the CLI and the MCP tool."""
        data: dict[str, str | int | None] = {
            "status": "ok",
            "out_file": str(self.out_file),
            "provider": self.provider,
            "media_type": self.media_type,
        }
        if self.expected_cost is not None:
            data["expected_cost"] = self.expected_cost
            data["cost"] = self.cost
            data["cost_unit"] = self.cost_unit
        if self.timings_path is not None:
            data["timings_path"] = str(self.timings_path)
        return data


def _check_elevenlabs_cap(script: str, max_credits: int | None) -> int:
    expected = expected_tts_cost(script)
    if max_credits is None:
        raise ConfigurationError(
            f"ElevenLabs TTS is expected to cost {expected} ElevenLabs credits "
            "(1 credit per character) and requires a spend limit.",
            charged="no",
            remediation_hint=f"Pass a spend limit (max_credits) of at least {expected}.",
        )
    if expected > max_credits:
        raise CreditCapExceededError(
            f"Narration is expected to cost {expected} ElevenLabs credits, "
            f"over the cap of {max_credits}.",
            quoted=expected,
            max_credits=max_credits,
        )
    return expected


def preflight_elevenlabs(
    script: str,
    *,
    voice: str | None,
    rate: str,
    pitch: str,
    max_credits: int | None,
    settings: Settings,
) -> int:
    """Every refusal that needs no request, and the expected cost when there is none."""
    expected = _check_elevenlabs_cap(script, max_credits)
    validate_request(_elevenlabs_key(settings), SynthesisRequest(script, voice, rate, pitch))
    return expected


def narrate(
    *,
    out_file: Path,
    text: str | None = None,
    text_file: Path | None = None,
    provider: Provider = "edge",
    voice: str | None = None,
    rate: str = "+0%",
    pitch: str = "+0Hz",
    max_credits: int | None = None,
    timings: bool = False,
    on_expected_cost: Callable[[int], None] | None = None,
    synthesizer: SpeechSynthesizer | None = None,
    settings: Settings | None = None,
) -> NarrationResult:
    script = _read_script(text, text_file)
    validate_narration(script, provider, rate, pitch, max_credits=max_credits, timings=timings)
    expected: int | None = None
    if provider == "elevenlabs" and synthesizer is not None:
        expected = _check_elevenlabs_cap(script, max_credits)  # an injected adapter has its own key
    elif provider == "elevenlabs":
        expected = preflight_elevenlabs(
            script,
            voice=voice,
            rate=rate,
            pitch=pitch,
            max_credits=max_credits,
            settings=settings or get_settings(),
        )
    if not out_file.parent.is_dir():
        raise ConfigurationError(
            f"Narration output parent does not exist: {out_file.parent}",
            charged="no",
            remediation_hint=(
                "Create the parent directory or choose a path in an existing directory."
            ),
        )

    adapter = synthesizer or _make_synthesizer(provider, settings or get_settings())
    request = SynthesisRequest(script, voice, rate, pitch, timings=timings)
    with _single_run(out_file) if provider in _PAID_PROVIDERS else nullcontext():
        return _produce(adapter, request, out_file, provider, expected, on_expected_cost)


@contextmanager
def _single_run(out_file: Path) -> Generator[None, None, None]:
    """Refuse a second paid run for *out_file*: both would be billed and only one can be saved.

    The lock is named after the whole file name, and is never deleted: a run that already
    opened a deleted lock file would hold a lock that no later run can see.
    """
    key = out_file.with_name(f"{out_file.name}.narration")  # run_lock drops the last suffix
    with ExitStack() as held:
        with _output_errors(out_file, "no"):
            held.enter_context(run_lock(key, f"pid {os.getpid()}", label="Narration"))
        yield


def _produce(
    adapter: SpeechSynthesizer,
    request: SynthesisRequest,
    out_file: Path,
    provider: Provider,
    expected: int | None,
    on_expected_cost: Callable[[int], None] | None,
) -> NarrationResult:
    validate_output(out_file)
    sidecar = sidecar_path_for(out_file) if request.timings else None
    if sidecar is not None:
        validate_output(sidecar)
    temporary, staging = _open_staging(out_file)
    keep_staging = False
    try:
        if expected is not None:
            _log.info(
                "voice.tts.expected_cost",
                provider=provider,
                expected_credits=expected,
                unit="credits",
            )
            if on_expected_cost is not None:
                on_expected_cost(expected)
        with staging:
            result = adapter.synthesize(request)
            if not result.audio_bytes:
                raise ConfigurationError(
                    "Speech provider returned empty audio.",
                    charged="no",
                    remediation_hint="Check that the input text contains speakable words.",
                )
            # Paid providers bill a completed synthesis even when the local write then fails.
            charged: Charged = "maybe" if provider in _PAID_PROVIDERS else "no"
            with _output_errors(out_file, charged), staging:  # closing can fail like writing
                staging.write(result.audio_bytes)
        try:
            _publish(temporary, out_file, charged)
        except ConfigurationError:
            keep_staging = charged != "no"  # still there only if it could not be renamed
            raise
        timings_path: Path | None = None
        if sidecar is not None:
            timings_path = _write_timings_sidecar(sidecar, out_file, request, result, provider)
        if expected is not None:
            return NarrationResult(
                out_file,
                provider,
                result.media_type,
                expected_cost=expected,
                cost=result.cost,
                cost_unit="credits",
                timings_path=timings_path,
            )
        return NarrationResult(out_file, provider, result.media_type, timings_path=timings_path)
    finally:
        if not keep_staging:
            _remove_staging(temporary)


def _write_timings_sidecar(
    sidecar: Path,
    out_file: Path,
    request: SynthesisRequest,
    result: SynthesisResult,
    provider: Provider,
) -> Path:
    paid: Charged = "yes" if provider in _PAID_PROVIDERS else "no"
    try:
        if result.timing_error:
            raise WireFormatError(detail=result.timing_error, route="voice.tts.timings")
        if result.words is None or result.timing_source is None:
            raise ConfigurationError(
                f"Provider {provider!r} did not return word-level timings "
                f"(audio was saved to {out_file}).",
                charged=paid,
                next_action="reconcile" if paid == "yes" else "none",
                remediation_hint=(
                    "Use provider 'edge' or 'elevenlabs' for native word timings. Forced alignment "
                    "for audio-only providers is not available in this build."
                ),
            )
        doc = build_sidecar_document(
            out_file=out_file,
            audio_bytes=result.audio_bytes,
            duration_ms=audio_duration_ms(result.audio_bytes, result.media_type),
            language=result.language or infer_language(request.voice, provider),
            provider=provider,
            source=result.timing_source,
            words=result.words,
        )
    except WireFormatError as exc:
        raise WireFormatError(
            detail=f"{exc.detail} (audio was saved to {out_file})",
            route="voice.tts.timings",
            charged=paid,
            next_action="reconcile" if paid == "yes" else "none",
            remediation_hint=(
                f"The audio was kept at {out_file}. Check the audio and timings before retrying."
            ),
        ) from None
    write_sidecar_atomic(sidecar, doc, charged=paid, saved_audio=out_file)
    return sidecar


def _remove_staging(temporary: Path) -> None:
    try:
        temporary.unlink(missing_ok=True)
    except OSError as exc:
        _log.warning("could_not_remove_staging_file", path=str(temporary), error=str(exc))


def _publish(temporary: Path, out_file: Path, charged: Charged) -> None:
    """Publish the staged audio. Paid audio that cannot be published is kept, not deleted."""
    try:
        with _output_errors(out_file, charged):
            publish_output(temporary, out_file)
    except ConfigurationError as exc:
        if charged == "no":
            raise
        kept = temporary.with_suffix(".bak")  # no longer than ".tmp"; the cleanup skips it
        try:
            os.replace(temporary, kept)
        except OSError:
            kept = temporary
        raise ConfigurationError(
            exc.detail,
            charged=charged,
            next_action="reconcile",
            remediation_hint=f"The audio is kept at {kept}; move it instead of "
            "synthesizing (and paying) again.",
        ) from exc


def validate_narration(
    text: str,
    provider: str,
    rate: str,
    pitch: str,
    *,
    max_credits: int | None = None,
    timings: bool = False,
) -> None:
    """Refuse bad input before any file, folder or provider call is made."""
    if not text.strip():
        raise ConfigurationError(
            "Narration text cannot be empty.",
            charged="no",
            remediation_hint="Provide non-empty text to narrate.",
        )
    if provider not in _PROVIDERS:
        raise ConfigurationError(
            "Provider must be edge, gemini, or elevenlabs.",
            charged="no",
            remediation_hint="Select a supported provider: edge, gemini, or elevenlabs.",
        )
    if timings and provider != "gemini":
        try:
            importlib.import_module("av")
        except ImportError:
            from gflow_cli.update_check import extra_install_hint

            raise ConfigurationError(
                "MP3 word timings require PyAV to measure the audio duration.",
                charged="no",
                remediation_hint=f"Install it with {extra_install_hint('chain')} or omit timings.",
            ) from None
    if not _valid_rate(rate) or not _valid_pitch(pitch):
        raise ConfigurationError(
            "Rate or pitch has an invalid format.",
            charged="no",
            remediation_hint=(
                "Use formats like +10% or -5% for rate, and +20Hz or -10Hz for pitch."
            ),
        )
    if max_credits is not None:
        if isinstance(max_credits, bool) or max_credits < 0:
            raise ConfigurationError(
                "max_credits must be a non-negative integer.",
                charged="no",
                remediation_hint="Pass a non-negative integer spend limit.",
            )
        if provider != "elevenlabs":
            raise ConfigurationError(
                "max_credits applies only to the elevenlabs provider.",
                charged="no",
                remediation_hint="Omit max_credits or select provider elevenlabs.",
            )


@contextmanager
def _output_errors(out_file: Path, charged: Charged) -> Generator[None, None, None]:
    """Map a failed write or publication of the output file to an actionable error."""
    next_action: NextAction | None = None if charged == "no" else "reconcile"
    try:
        yield
    except VideoAssemblyError as exc:  # publish_output raises it only for an existing output
        raise ConfigurationError(
            f"Narration output already exists: {out_file}",
            charged=charged,
            next_action=next_action,
            remediation_hint=_EXISTING_OUT_FILE_HINT,
        ) from exc
    except OSError as exc:
        raise ConfigurationError(
            f"Could not write narration output: {out_file}",
            charged=charged,
            next_action=next_action,
            remediation_hint=_WRITABLE_OUT_FILE_HINT if charged == "no" else _PAID_WRITE_HINT,
        ) from exc


def _read_script(text: str | None, text_file: Path | None) -> str:
    if (text is None) == (text_file is None):
        raise ConfigurationError(
            "Provide exactly one of text or text_file.",
            charged="no",
            remediation_hint=(
                "Pass either the narration text or a UTF-8 text file holding the script."
            ),
        )
    if text_file is not None:
        try:
            text = text_file.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise ConfigurationError(
                f"Could not read UTF-8 narration text file: {text_file}",
                charged="no",
                remediation_hint=(
                    "Ensure the text file exists, is readable, and contains valid UTF-8 text."
                ),
            ) from exc
    assert text is not None
    return text


def validate_output(path: Path) -> None:
    if not path.parent.is_dir():
        raise ConfigurationError(
            f"Narration output parent does not exist: {path.parent}",
            charged="no",
            remediation_hint=(
                "Create the parent directory or choose a path in an existing directory."
            ),
        )
    try:
        clear_stale_reservation(path)
    except VideoAssemblyError as exc:
        detail = exc.detail
        if detail.startswith("Output "):
            detail = "output " + detail[7:]
        elif detail.startswith("Could not "):
            detail = "could not " + detail[10:]
        if exc.remediation and ".gflow-stale-" in exc.remediation:
            hint = exc.remediation
        elif "could not" in detail.lower():
            hint = _WRITABLE_OUT_FILE_HINT
        else:
            hint = _EXISTING_OUT_FILE_HINT
        raise ConfigurationError(
            f"Narration {detail}",
            charged="no",
            remediation_hint=hint,
        ) from exc
    if path.is_symlink() or path.exists():
        raise ConfigurationError(
            f"Narration output already exists: {path}",
            charged="no",
            remediation_hint=_EXISTING_OUT_FILE_HINT,
        )


def _open_staging(path: Path) -> tuple[Path, BinaryIO]:
    """Create the staging file exclusively and keep its descriptor for the write."""
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    # O_EXCL refuses an existing name or symlink; mode 0o666 lets the OS apply the
    # umask, so the published file gets the default mode without touching the umask.
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    try:
        return temporary, os.fdopen(os.open(temporary, flags, 0o666), "wb")
    except OSError as exc:
        raise ConfigurationError(
            f"Narration output parent is not writable: {path.parent}",
            charged="no",
            remediation_hint=_WRITABLE_OUT_FILE_HINT,
        ) from exc


def _make_synthesizer(provider: Provider, settings: Settings) -> SpeechSynthesizer:
    if provider == "edge":
        return EdgeTtsSynthesizer()
    if provider == "elevenlabs":
        return ElevenLabsTtsSynthesizer(api_key=_elevenlabs_key(settings))
    key = settings.gemini_tts_api_key.get_secret_value() if settings.gemini_tts_api_key else None
    return GeminiTtsSynthesizer(api_key=key)


def _elevenlabs_key(settings: Settings) -> str | None:
    key = settings.elevenlabs_api_key
    return key.get_secret_value() if key else None


def _valid_rate(rate: str) -> bool:
    return _valid_adjustment(rate, "%")


def _valid_pitch(pitch: str) -> bool:
    return _valid_adjustment(pitch, "Hz")


def _valid_adjustment(value: str, unit: str) -> bool:
    match = re.fullmatch(rf"([+-])(\d{{1,3}}){re.escape(unit)}", value)
    return match is not None and int(match[2]) <= 100
