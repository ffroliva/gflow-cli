"""ElevenLabs text-to-speech adapter (``POST /v1/text-to-speech/{voice_id}``)."""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass, field
from typing import Any, cast

import httpx

from gflow_cli.api._retry import parse_retry_after
from gflow_cli.errors import (
    Charged,
    ConfigurationError,
    NetworkError,
    NextAction,
    ProviderCreditsError,
    RateLimitError,
    TransportTimeoutError,
    WireFormatError,
)
from gflow_cli.services.elevenlabs_refusal import PLAN_CODE, out_of_credits, refusal_codes
from gflow_cli.services.speech_ports import SynthesisRequest, SynthesisResult
from gflow_cli.services.word_timings import words_from_character_alignment

_BASE_URL = "https://api.elevenlabs.io/v1/text-to-speech"
_DEFAULT_MODEL = "eleven_multilingual_v2"
_DEFAULT_RATE = "+0%"
_DEFAULT_PITCH = "+0Hz"
_VOICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_KEY_HINT = "Set ELEVENLABS_API_KEY to a valid ElevenLabs API key."
_VOICE_HINT = "Provide a valid ElevenLabs voice ID."
_BILLED_HINT = (
    "The request may already be billed: check the ElevenLabs usage history before running it again."
)
_HTTP_TIMEOUT = httpx.Timeout(connect=10.0, read=300.0, write=30.0, pool=10.0)
_ALLOWED_REFUSAL_CODES = frozenset(
    {
        "detected_unusual_activity",
        "forbidden",
        "insufficient_credits",
        "invalid_api_key",
        "invalid_request",
        "max_character_limit_exceeded",
        "missing_permissions",
        "model_deprecated_free_users",
        "payment_required",
        PLAN_CODE,
        "quota_exceeded",
        "text_too_long",
        "too_many_requests",
        "unauthorized",
        "voice_not_found",
    }
)


def expected_tts_cost(text: str) -> int:
    """Expected ElevenLabs credit cost for ``eleven_multilingual_v2`` (1 credit per char)."""
    return len(text)


@dataclass(frozen=True)
class ElevenLabsTtsSynthesizer:
    api_key: str | None = field(default=None, repr=False)
    model_id: str = _DEFAULT_MODEL
    transport: httpx.BaseTransport | None = field(default=None, repr=False)

    def synthesize(self, request: SynthesisRequest) -> SynthesisResult:
        voice_id = validate_request(self.api_key, request)
        url = (
            f"{_BASE_URL}/{voice_id}/with-timestamps"
            if request.timings
            else f"{_BASE_URL}/{voice_id}"
        )
        accept = "application/json" if request.timings else "audio/mpeg"
        try:
            with httpx.Client(
                follow_redirects=False, timeout=_HTTP_TIMEOUT, transport=self.transport
            ) as client:
                response = client.post(
                    url,
                    headers={"xi-api-key": cast(str, self.api_key), "accept": accept},
                    json={"text": request.text, "model_id": self.model_id},
                )
        except httpx.TimeoutException as exc:
            charged = _charged_after(exc)
            raise TransportTimeoutError(
                "ElevenLabs TTS timed out while generating audio.",
                charged=charged,
                next_action=_next_after(charged),
                remediation_hint=_BILLED_HINT
                if charged == "maybe"
                else "Check your network connection and retry.",
            ) from None
        except httpx.HTTPError as exc:
            charged = _charged_after(exc)
            raise NetworkError(
                "ElevenLabs TTS could not be reached.",
                charged=charged,
                next_action=_next_after(charged),
                remediation_hint=_BILLED_HINT
                if charged == "maybe"
                else "Check connectivity to api.elevenlabs.io and retry.",
            ) from None
        _check_response_status(response)
        if request.timings:
            return _parse_audio_with_timestamps(response)
        return _parse_audio(response)


def validate_request(api_key: str | None, request: SynthesisRequest) -> str:
    if request.rate != _DEFAULT_RATE or request.pitch != _DEFAULT_PITCH:
        raise ConfigurationError(
            "ElevenLabs TTS does not support custom rate or pitch; use the edge provider.",
            charged="no",
            remediation_hint="Leave rate and pitch at their defaults, or use the edge provider.",
        )
    voice_id = request.voice or ""
    if not _VOICE_ID_RE.fullmatch(voice_id):
        raise ConfigurationError(
            "ElevenLabs TTS requires a valid voice ID.",
            charged="no",
            remediation_hint=_VOICE_HINT,
        )
    # A key with other characters cannot be put in a header: httpx fails on it untyped.
    sendable = (
        api_key and api_key.isascii() and api_key.isprintable() and api_key == api_key.strip()
    )
    if not sendable:
        raise ConfigurationError(
            "ElevenLabs TTS requires ELEVENLABS_API_KEY.",
            charged="no",
            remediation_hint=_KEY_HINT,
        )
    return voice_id


def _check_response_status(response: httpx.Response) -> None:
    status = response.status_code
    if status < 300:
        return
    if status < 400:
        raise ConfigurationError(
            "ElevenLabs redirected the request; it was not followed.",
            charged="no",
            remediation_hint="Check network proxies between this machine and api.elevenlabs.io.",
        )
    codes = refusal_codes(response)
    reason = next((code for code in codes if code in _ALLOWED_REFUSAL_CODES), "")
    suffix = f", {reason}" if reason else ""
    if out_of_credits(status, codes):
        raise ProviderCreditsError(
            f"ElevenLabs refused the request (HTTP {status}{suffix}).",
            remediation_hint="Top up the ElevenLabs account or wait for its quota to reset.",
        )
    if PLAN_CODE in codes:
        raise ConfigurationError(
            f"ElevenLabs refused the request (HTTP {status}{suffix}).",
            charged="no",
            remediation_hint="This voice needs a paid ElevenLabs plan: choose a default voice.",
        )
    if status == 429:
        raise RateLimitError(
            "ElevenLabs rate limit reached.",
            retry_after=parse_retry_after(response),
            remediation_hint="Wait a moment before retrying, or use the edge provider.",
        )
    if status >= 500:
        raise NetworkError(
            f"ElevenLabs failed (HTTP {status}).",
            charged="maybe",
            next_action="reconcile",
            remediation_hint=_BILLED_HINT,
        )
    if status in (401, 403):
        raise ConfigurationError(
            f"ElevenLabs refused the request (HTTP {status}{suffix}).",
            charged="no",
            remediation_hint=_KEY_HINT,
        )
    if status == 404 or "voice_not_found" in codes:
        raise ConfigurationError(
            f"ElevenLabs voice was not found (HTTP {status}{suffix}).",
            charged="no",
            remediation_hint="Check the ElevenLabs voice ID and try again.",
        )
    raise ConfigurationError(
        f"ElevenLabs refused the request (HTTP {status}{suffix}).",
        charged="no",
        remediation_hint="Check the narration text and ElevenLabs voice ID.",
    )


def _parse_audio(response: httpx.Response) -> SynthesisResult:
    media_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if not response.content or not media_type.startswith("audio/"):
        raise ConfigurationError(
            "ElevenLabs returned a reply that is not audio.",
            charged="maybe",
            next_action="reconcile",
            remediation_hint=_BILLED_HINT,
        )
    return SynthesisResult(response.content, media_type, cost=_cost(response))


def _parse_audio_with_timestamps(response: httpx.Response) -> SynthesisResult:
    try:
        payload: Any = response.json()
    except ValueError:
        raise WireFormatError(
            detail="ElevenLabs returned a malformed timestamped reply.",
            route="voice.tts.elevenlabs.timings",
            charged="maybe",
            next_action="reconcile",
            remediation_hint=_BILLED_HINT,
        ) from None
    if not isinstance(payload, dict):
        raise WireFormatError(
            detail="ElevenLabs returned a non-object timestamped reply.",
            route="voice.tts.elevenlabs.timings",
            charged="maybe",
            next_action="reconcile",
            remediation_hint=_BILLED_HINT,
        )
    data = cast(dict[str, Any], payload)
    b64 = data.get("audio_base64")
    if not isinstance(b64, str) or not b64:
        raise WireFormatError(
            detail="ElevenLabs timestamped reply did not include audio_base64.",
            route="voice.tts.elevenlabs.timings",
            charged="maybe",
            next_action="reconcile",
            remediation_hint=_BILLED_HINT,
        )
    try:
        audio = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError):
        raise WireFormatError(
            detail="ElevenLabs timestamped reply carried invalid base64 audio.",
            route="voice.tts.elevenlabs.timings",
            charged="maybe",
            next_action="reconcile",
            remediation_hint=_BILLED_HINT,
        ) from None
    if not audio:
        raise WireFormatError(
            detail="ElevenLabs timestamped reply decoded to empty audio.",
            route="voice.tts.elevenlabs.timings",
            charged="maybe",
            next_action="reconcile",
            remediation_hint=_BILLED_HINT,
        )
    alignment = data.get("alignment") or data.get("normalized_alignment")
    if not isinstance(alignment, dict):
        raise WireFormatError(
            detail="ElevenLabs timestamped reply did not include alignment data.",
            route="voice.tts.elevenlabs.timings",
            charged="maybe",
            next_action="reconcile",
            remediation_hint=_BILLED_HINT,
        )
    al = cast(dict[str, Any], alignment)
    chars = al.get("characters")
    starts = al.get("character_start_times_seconds")
    ends = al.get("character_end_times_seconds")
    if not (isinstance(chars, list) and isinstance(starts, list) and isinstance(ends, list)):
        raise WireFormatError(
            detail="ElevenLabs alignment fields are missing or not arrays.",
            route="voice.tts.elevenlabs.timings",
            charged="maybe",
            next_action="reconcile",
            remediation_hint=_BILLED_HINT,
        )
    try:
        words = words_from_character_alignment(
            cast("list[Any]", chars),
            cast("list[Any]", starts),
            cast("list[Any]", ends),
        )
    except WireFormatError as exc:
        raise WireFormatError(
            detail=exc.detail,
            route="voice.tts.elevenlabs.timings",
            charged="maybe",
            next_action="reconcile",
            remediation_hint=_BILLED_HINT,
        ) from None
    return SynthesisResult(
        audio,
        "audio/mpeg",
        cost=_cost(response),
        words=words,
        timing_source="native",
        language="und",
    )


def _cost(response: httpx.Response) -> int | None:
    try:
        value = int(response.headers["character-cost"])
    except (KeyError, ValueError):
        return None
    return value if value >= 0 else None


def _next_after(charged: Charged) -> NextAction | None:
    """A possibly billed request is never "safe to retry"; otherwise the class default."""
    return "reconcile" if charged == "maybe" else None


def _charged_after(exc: httpx.HTTPError) -> Charged:
    """``no`` only when the request never left: a received request may be billed."""
    return "no" if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)) else "maybe"
