"""ElevenLabs text-to-sound adapter (``POST /v1/sound-generation``).

Measured in docs/superpowers/spikes/2026-12-05-elevenlabs-sound-generation.md: a 2.0 s
request returns 2.0 s of MP3, the reply header ``character-cost`` carries the cost (20 for
2 s), an out-of-range duration is 400 ``invalid_generation_settings`` and a bad key is 401
``invalid_api_key``. Documented controls: 2026-12-06-elevenlabs-sound-controls.md.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import httpx

from gflow_cli.api._retry import parse_retry_after
from gflow_cli.errors import (
    Charged,
    ConfigurationError,
    NetworkError,
    ProviderCreditsError,
    RateLimitError,
    TransportTimeoutError,
)
from gflow_cli.services.elevenlabs_refusal import PLAN_CODE, out_of_credits, refusal_codes
from gflow_cli.services.sound_plan import Cost, Provenance, Sound
from gflow_cli.services.speech_ports import GeneratedSound

_URL = "https://api.elevenlabs.io/v1/sound-generation"
_MIN_SECONDS, _MAX_SECONDS = 0.5, 30.0
_CREDITS_PER_SECOND = 10  # measured at 2 s only; the reply's character-cost is what is recorded
_LICENCE = "ElevenLabs output terms (provider output terms)"
_KEY_HINT = "Set ELEVENLABS_API_KEY to a valid ElevenLabs API key."
_HTTP_TIMEOUT = httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)


@dataclass(frozen=True)
class ElevenLabsSoundGenerator:
    api_key: str | None = field(default=None, repr=False)
    transport: httpx.BaseTransport | None = field(default=None, repr=False)

    def check(self, sound: Sound) -> None:
        if not _MIN_SECONDS <= sound.seconds <= _MAX_SECONDS:
            raise ConfigurationError(
                f"{sound.id}: ElevenLabs makes sounds of 0.5 to 30 seconds, not {sound.seconds:g}.",
                charged="no",
                remediation_hint="Set the sound's seconds between 0.5 and 30.",
            )
        if sound.start > 0:
            raise ConfigurationError(
                f"{sound.id}: ElevenLabs does not support 'start'; omit it or set it to 0.",
                charged="no",
                remediation_hint=(
                    "Remove start from ElevenLabs sounds; only flow-music supports it."
                ),
            )
        if sound.format == "wav":
            raise ConfigurationError(
                f"{sound.id}: ElevenLabs does not support 'format = \"wav\"'; use 'mp3'.",
                charged="no",
                remediation_hint=(
                    "Remove format or set it to 'mp3'; only flow-music supports 'wav'."
                ),
            )

    def expected_cost(self, sound: Sound) -> int:
        return math.ceil(sound.seconds * _CREDITS_PER_SECOND)

    def generate(self, sound: Sound) -> GeneratedSound:
        self.check(sound)
        if not self.api_key:
            raise ConfigurationError(
                "ElevenLabs sound generation requires ELEVENLABS_API_KEY.",
                charged="no",
                remediation_hint=_KEY_HINT,
            )
        body: dict[str, Any] = {"text": sound.prompt, "duration_seconds": sound.seconds}
        if sound.influence is not None:
            body["prompt_influence"] = sound.influence
        try:
            with httpx.Client(
                follow_redirects=False, timeout=_HTTP_TIMEOUT, transport=self.transport
            ) as client:
                response = client.post(
                    _URL,
                    json=body,
                    headers={"xi-api-key": self.api_key, "accept": "audio/mpeg"},
                )
        except httpx.TimeoutException as exc:
            raise TransportTimeoutError(
                "ElevenLabs timed out while generating a sound.",
                charged=_charged_after(exc),
                remediation_hint="Check the network connection and run the plan again.",
            ) from exc
        except httpx.HTTPError as exc:
            raise NetworkError(
                "ElevenLabs could not be reached.",
                charged=_charged_after(exc),
                remediation_hint="Check connectivity to api.elevenlabs.io and run the plan again.",
            ) from None  # httpx quotes a malformed key in its message
        _check_status(response)
        if not response.content or not response.headers.get("content-type", "").startswith(
            "audio/"
        ):
            raise ConfigurationError(
                "ElevenLabs returned a reply that is not audio.",
                charged="maybe",
                remediation_hint="Run the plan again; a sound already made is kept.",
            )
        cost = _cost(response)
        return GeneratedSound(
            response.content,
            Provenance(
                source="elevenlabs",
                prompt=sound.prompt,
                licence=_LICENCE,
                attribution="",
                cost=None if cost is None else Cost(cost, "credits"),
                requested_seconds=sound.seconds,
                # shortcut: records the requested length, measured exact only at 2 s; a source
                # that trims or loops its audio must measure the delivered file instead.
                delivered_seconds=sound.seconds,
                public_url=None,
            ),
        )


def _check_status(response: httpx.Response) -> None:
    status = response.status_code
    if status < 300:
        return
    codes = refusal_codes(response)
    suffix = f", {codes[0]}" if codes else ""
    if out_of_credits(status, codes):
        raise ProviderCreditsError(f"ElevenLabs refused the request (HTTP {status}{suffix}).")
    if status == 429:
        raise RateLimitError(
            "ElevenLabs rate limit reached.",
            retry_after=parse_retry_after(response),
            remediation_hint="Wait, then run the plan again; sounds already made are kept.",
        )
    if status >= 500:
        raise NetworkError(
            f"ElevenLabs failed (HTTP {status}).",
            charged="maybe",
            remediation_hint="Run the plan again after a moment; sounds already made are kept.",
        )
    if status < 400:
        raise ConfigurationError(
            "ElevenLabs redirected the request; it was not followed.",
            charged="no",
            remediation_hint="Check network proxies between this machine and api.elevenlabs.io.",
        )
    hint = "Check the sound's prompt, seconds and influence."
    if PLAN_CODE in codes:
        hint = (
            "The ElevenLabs plan does not allow this request: change the plan, "
            "or use another sound source."
        )
    elif status in (401, 403):
        hint = _KEY_HINT
    raise ConfigurationError(
        f"ElevenLabs refused the request (HTTP {status}{suffix}).",
        charged="no",
        remediation_hint=hint,
    )


def _cost(response: httpx.Response) -> int | None:
    try:
        return int(response.headers["character-cost"])
    except (KeyError, ValueError):
        return None


def _charged_after(exc: httpx.HTTPError) -> Charged:
    """``no`` only when the request never left: a received request may be billed."""
    return "no" if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)) else "maybe"
