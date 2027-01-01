"""Openverse library-sound adapter: free, reusable recordings found by a text search (#1797).

Measured in docs/superpowers/spikes/2026-12-05-audio-sources-terms-hosts-libraries-licences.md:
anonymous ``/v1/audio/`` searches (100 per minute, 1,000 per day) return Freesound and Jamendo
files at their full reported length, each with its licence and a ready-made credit line. Nothing
is generated: a sound is the best recording the search finds, so a prompt is a search query and
``influence`` is not used. Only CC0 and CC BY are chosen; a film cannot easily carry the
share-alike licence a derivative of CC BY-SA needs.
"""

from __future__ import annotations

import contextlib
import ipaddress
import math
from dataclasses import dataclass, field
from typing import Any, TypeGuard, cast
from urllib.parse import urlsplit

import httpx
import structlog

from gflow_cli.api._retry import parse_retry_after
from gflow_cli.errors import (
    ConfigurationError,
    NetworkError,
    RateLimitError,
    TransportTimeoutError,
)
from gflow_cli.services.sound_generators._audio_fit import (
    fit_audio_to_mp3,
    require_audio_transcoder,
)
from gflow_cli.services.sound_plan import Cost, Provenance, Sound
from gflow_cli.services.speech_ports import GeneratedSound

_SEARCH_URL = "https://api.openverse.org/v1/audio/"
_SOURCES = ("freesound", "jamendo")  # measured libraries; excludes hosts that answer 403
_LICENCES = {"cc0": "CC0", "by": "CC BY"}  # the reusable ones; the API's `license` slug -> name
_PAGE_SIZE = 20
_TRIM_TOLERANCE = 0.25  # seconds a clip may run past the request before it is trimmed
_MAX_BYTES = 25 * 1024 * 1024  # a sound effect is far smaller; a bigger reply is not one
_MAX_TRIES = 3  # ranked clips tried before a refused file fails the sound
_ANOTHER_MATCH = "Rephrase the prompt to match other recordings, or use another source."
_HEADERS = {"user-agent": "gflow-cli"}
_HTTP_TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=10.0)

log = structlog.get_logger(__name__)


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
        """Refuse what a search cannot honour; any length is fine, a shorter clip is kept as is."""
        if sound.influence is not None:
            raise ConfigurationError(
                f"{sound.id}: Openverse searches a library and does not support 'influence'; "
                "omit it.",
                charged="no",
                remediation_hint="Remove the influence field from Openverse sounds.",
            )
        if sound.start > 0:
            raise ConfigurationError(
                f"{sound.id}: Openverse does not support 'start'; omit it or set it to 0.",
                charged="no",
                remediation_hint="Remove start from Openverse sounds; only flow-music supports it.",
            )
        if sound.format == "wav":
            raise ConfigurationError(
                f"{sound.id}: Openverse does not support 'format = \"wav\"'; use 'mp3'.",
                charged="no",
                remediation_hint=(
                    "Remove format or set it to 'mp3'; only flow-music supports 'wav'."
                ),
            )
        if not math.isfinite(sound.seconds):
            raise ConfigurationError(
                f"{sound.id}: seconds must be a finite number.",
                charged="no",
                remediation_hint="Give the sound a length in seconds, such as 3.",
            )
        require_audio_transcoder()  # a clip longer than `seconds` is trimmed after download

    def expected_cost(self, sound: Sound) -> int:
        return 0

    def generate(self, sound: Sound) -> GeneratedSound:
        with httpx.Client(
            follow_redirects=False,
            timeout=_HTTP_TIMEOUT,
            headers=_HEADERS,
            transport=self.transport,
        ) as client:
            *fallbacks, last = _ranked(_search(client, sound), sound)[:_MAX_TRIES]
            for clip in fallbacks:
                with contextlib.suppress(ConfigurationError):  # a refused file: try the next
                    return _fetched(client, clip, sound)
            return _fetched(client, last, sound)


def _fetched(client: httpx.Client, clip: _Clip, sound: Sound) -> GeneratedSound:
    audio = _download(client, clip)
    delivered = clip.seconds
    if delivered > sound.seconds + _TRIM_TOLERANCE or not _is_mp3(audio):
        audio, delivered = _converted(audio, min(sound.seconds, clip.seconds))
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


def _converted(audio: bytes, seconds: float) -> tuple[bytes, float]:
    """``fit_audio_to_mp3`` for a free download: its decode failure charged nothing here."""
    try:
        return fit_audio_to_mp3(audio, seconds, loop=False)  # reported length can overstate
    except ConfigurationError as exc:
        raise ConfigurationError(
            exc.detail,
            charged="no",
            remediation_hint=_ANOTHER_MATCH,
        ) from exc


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


def _check_status(response: httpx.Response, *, file: bool = False) -> None:
    status = response.status_code
    if status < 300:
        return
    if status == 429:
        raise RateLimitError(
            "Openverse rate limit reached (anonymous: 100 a minute, 1,000 a day).",
            charged="no",
            retry_after=parse_retry_after(response),
            remediation_hint="Wait, then run the plan again; sounds already made are kept.",
        )
    if status >= 500:
        raise NetworkError(
            f"Openverse failed (HTTP {status}).",
            charged="no",
            remediation_hint="Run the plan again after a moment; sounds already made are kept.",
        )
    if file:  # a redirect is never followed, so a moved file is a refusal
        raise ConfigurationError(
            f"Openverse's file could not be fetched (HTTP {status}).",
            charged="no",
            remediation_hint=_ANOTHER_MATCH,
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
            "source": ",".join(_SOURCES),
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
    clips = (_readable_clip(entry) for entry in entries if isinstance(entry, dict))
    return [clip for clip in clips if clip is not None]


def _readable_clip(entry: Any) -> _Clip | None:
    """``_clip``, with a result of an unexpected shape skipped rather than failing the search."""
    try:
        return _clip(entry)
    except (TypeError, ValueError) as exc:
        log.warning("openverse_result_skipped", reason=str(exc))
        return None


def _clip(entry: Any) -> _Clip | None:
    """The usable clip of one search result: a reusable licence, a length and a file URL."""
    fields = cast(dict[str, Any], entry)
    slug, version = fields.get("license"), fields.get("license_version")
    millis, url = fields.get("duration"), fields.get("url")
    if slug not in _LICENCES or not _is_https_hostname(url):
        return None
    if not isinstance(millis, (int, float)) or isinstance(millis, bool):
        return None
    if not math.isfinite(millis) or millis <= 0:
        return None
    attribution = str(fields.get("attribution") or "").strip()
    if slug != "cc0" and not attribution:  # CC BY needs the credit the manifest will carry
        return None
    licence = f"{_LICENCES[slug]} {version or ''}".strip()
    return _Clip(
        url=url,
        seconds=millis / 1000,
        licence=licence,
        attribution=attribution,
        landing_url=str(fields.get("foreign_landing_url") or url),
    )


def _is_https_hostname(url: Any) -> TypeGuard[str]:
    """An https address on a multi-label host name; not localhost or any IP form (no DNS check)."""
    if not isinstance(url, str):
        return False
    parts = urlsplit(url)
    raw_host = parts.hostname
    if parts.scheme != "https" or not raw_host:
        return False
    host = raw_host.rstrip(".")
    if not host or host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return False
    labels = host.split(".")
    if len(labels) < 2 or any(not label for label in labels):
        return False
    return not all(_is_int_label(label) for label in labels)


def _is_int_label(label: str) -> bool:
    """A decimal, ``0x``-hex or leading-zero octal label (all numeric IP address forms)."""
    if label.startswith("0x"):
        return len(label) > 2 and all(ch in "0123456789abcdef" for ch in label[2:])
    return label.isascii() and label.isdigit()


def _is_mp3(audio: bytes) -> bool:
    """An ID3 tag or an MPEG audio frame sync (layer bits set, which an AAC stream lacks)."""
    if audio[:3] == b"ID3":
        return True
    return len(audio) > 1 and audio[0] == 0xFF and audio[1] & 0xE0 == 0xE0 and audio[1] & 0x06 != 0


def _ranked(clips: list[_Clip], sound: Sound) -> list[_Clip]:
    """Clips that cover the request, shortest first, then the rest, longest first."""
    if not clips:
        raise ConfigurationError(
            f"{sound.id}: Openverse has no reusable sound for {sound.prompt!r}.",
            charged="no",
            remediation_hint="Rephrase the prompt as plain search words, or use another source.",
        )
    covering = sorted((c for c in clips if c.seconds >= sound.seconds), key=lambda c: c.seconds)
    short = sorted((c for c in clips if c.seconds < sound.seconds), key=lambda c: -c.seconds)
    return covering + short


def _download(client: httpx.Client, clip: _Clip) -> bytes:
    try:
        with client.stream("GET", clip.url) as response:
            _check_status(response, file=True)
            if not response.headers.get("content-type", "").startswith("audio/"):
                raise _not_audio()
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > _MAX_BYTES:
                    raise ConfigurationError(
                        "Openverse's file is larger than a sound effect can be.",
                        charged="no",
                        remediation_hint=_ANOTHER_MATCH,
                    )
    except (httpx.InvalidURL, UnicodeError) as exc:  # passed our host check, not httpx's IDNA
        raise ConfigurationError(
            "Openverse's file address cannot be fetched.",
            charged="no",
            remediation_hint=_ANOTHER_MATCH,
        ) from exc
    except httpx.TimeoutException as exc:
        raise TransportTimeoutError(
            "Openverse timed out.",
            charged="no",
            remediation_hint="Check the network connection and run the plan again.",
        ) from exc
    except httpx.HTTPError as exc:
        raise NetworkError(
            "Openverse's file could not be fetched.",
            charged="no",
            remediation_hint="Check the network connection and run the plan again.",
        ) from exc
    if not body:
        raise _not_audio()
    return bytes(body)


def _not_audio() -> ConfigurationError:
    return ConfigurationError(
        "Openverse's file is not audio.",
        charged="no",
        remediation_hint=_ANOTHER_MATCH,
    )
