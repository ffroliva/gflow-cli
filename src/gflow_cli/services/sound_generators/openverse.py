"""Openverse library-sound adapter: free, reusable recordings found by a text search (#1797).

Measured in docs/superpowers/spikes/2026-12-05-audio-sources-terms-hosts-libraries-licences.md:
anonymous ``/v1/audio/`` searches (100 per minute, 1,000 per day) return Freesound and Jamendo
files at their full reported length, each with its licence and a ready-made credit line. Nothing
is generated: a sound is the best recording the search finds, so a prompt is a search query and
``influence`` is not used. Only CC0 and CC BY are chosen; a film cannot easily carry the
share-alike licence a derivative of CC BY-SA needs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

import httpx

from gflow_cli.api._retry import parse_retry_after
from gflow_cli.errors import (
    ConfigurationError,
    NetworkError,
    RateLimitError,
    TransportTimeoutError,
)
from gflow_cli.services.sound_generators._audio_fit import fit_audio_to_mp3
from gflow_cli.services.sound_plan import Cost, Provenance, Sound
from gflow_cli.services.speech_ports import GeneratedSound

_SEARCH_URL = "https://api.openverse.org/v1/audio/"
_LICENCES = {"cc0": "CC0", "by": "CC BY"}  # the reusable ones; the API's `license` slug -> name
_PAGE_SIZE = 20
_TRIM_TOLERANCE = 0.25  # seconds a clip may run past the request before it is trimmed
_HEADERS = {"user-agent": "gflow-cli"}
_HTTP_TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=10.0)


@dataclass(frozen=True)
class _Clip:
    url: str
    seconds: float
    licence: str
    attribution: str
    landing_url: str


@dataclass(frozen=True)
class OpenverseSoundGenerator:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)

    def check(self, sound: Sound) -> None:
        """Nothing to refuse: any length is searched for, and a shorter clip is delivered as is."""

    def expected_cost(self, sound: Sound) -> int:
        return 0

    def generate(self, sound: Sound) -> GeneratedSound:
        with httpx.Client(
            follow_redirects=False,
            timeout=_HTTP_TIMEOUT,
            headers=_HEADERS,
            transport=self.transport,
        ) as client:
            clip = _best_clip(_search(client, sound), sound)
            audio = _download(client, clip)
        delivered = clip.seconds
        if delivered > sound.seconds + _TRIM_TOLERANCE:
            audio, delivered = fit_audio_to_mp3(audio, sound.seconds)
        return GeneratedSound(
            audio,
            Provenance(
                source="openverse",
                prompt=sound.prompt,
                licence=clip.licence,
                attribution=clip.attribution,
                cost=Cost(0, "credits"),
                requested_seconds=sound.seconds,
                delivered_seconds=delivered,
                public_url=clip.landing_url,
            ),
        )


def _get(client: httpx.Client, url: str, params: dict[str, str] | None = None) -> httpx.Response:
    try:
        response = client.get(url, params=params)
    except httpx.TimeoutException as exc:
        raise TransportTimeoutError(
            "Openverse timed out.",
            charged="no",
            remediation_hint="Check the network connection and run the plan again.",
        ) from exc
    except httpx.HTTPError as exc:
        raise NetworkError(
            "Openverse could not be reached.",
            charged="no",
            remediation_hint="Check connectivity to api.openverse.org and run the plan again.",
        ) from exc
    _check_status(response)
    return response


def _check_status(response: httpx.Response) -> None:
    status = response.status_code
    if status < 300:
        return
    if status == 429:
        raise RateLimitError(
            "Openverse rate limit reached (anonymous: 100 a minute, 1,000 a day).",
            retry_after=parse_retry_after(response),
            remediation_hint="Wait, then run the plan again; sounds already made are kept.",
        )
    if status >= 500:
        raise NetworkError(
            f"Openverse failed (HTTP {status}).",
            charged="no",
            remediation_hint="Run the plan again after a moment; sounds already made are kept.",
        )
    raise ConfigurationError(
        f"Openverse refused the request (HTTP {status}).",
        charged="no",
        remediation_hint="Check the sound's prompt; a redirect is never followed.",
    )


def _search(client: httpx.Client, sound: Sound) -> list[_Clip]:
    reply = _get(
        client,
        _SEARCH_URL,
        {
            "q": sound.prompt,
            "license": ",".join(_LICENCES),
            "license_type": "commercial,modification",
            "page_size": str(_PAGE_SIZE),
        },
    )
    try:
        results: Any = reply.json()["results"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ConfigurationError(
            "Openverse returned a search reply gflow cannot read.",
            charged="no",
            remediation_hint="Run the plan again; if it persists, report it.",
        ) from exc
    entries = cast(list[Any], results) if isinstance(results, list) else []
    clips = (_clip(entry) for entry in entries if isinstance(entry, dict))
    return [clip for clip in clips if clip is not None]


def _clip(entry: Any) -> _Clip | None:
    """The usable clip of one search result: a reusable licence, a length and a file URL."""
    fields = cast(dict[str, Any], entry)
    slug, version = fields.get("license"), fields.get("license_version")
    millis, url = fields.get("duration"), fields.get("url")
    if slug not in _LICENCES or not isinstance(url, str) or not url:
        return None
    if not isinstance(millis, (int, float)) or isinstance(millis, bool) or millis <= 0:
        return None
    licence = f"{_LICENCES[slug]} {version}".strip()
    return _Clip(
        url=url,
        seconds=millis / 1000,
        licence=licence,
        attribution=str(fields.get("attribution") or ""),
        landing_url=str(fields.get("foreign_landing_url") or url),
    )


def _best_clip(clips: list[_Clip], sound: Sound) -> _Clip:
    """The shortest clip that covers the request, else the longest there is."""
    if not clips:
        raise ConfigurationError(
            f"{sound.id}: Openverse has no reusable sound for {sound.prompt!r}.",
            charged="no",
            remediation_hint="Rephrase the prompt as plain search words, or use another source.",
        )
    covering = [clip for clip in clips if clip.seconds >= sound.seconds]
    if covering:
        return min(covering, key=lambda clip: clip.seconds)
    return max(clips, key=lambda clip: clip.seconds)


def _download(client: httpx.Client, clip: _Clip) -> bytes:
    response = _get(client, clip.url)
    if not response.content or not response.headers.get("content-type", "").startswith("audio/"):
        raise ConfigurationError(
            "Openverse's file is not audio.",
            charged="no",
            remediation_hint="Run the plan again; another clip may be chosen.",
        )
    return response.content
