"""Google Flow Music (www.flowmusic.app) sound-generation adapter (#1539).

Measured in docs/superpowers/spikes/2026-12-06-flow-music-generation-wire.md and
docs/superpowers/spikes/2026-12-06-flow-music-open-questions.md:

- One song debits 60 tokens (5 Flow Music credits), measured by before/after reads of
  ``GET /__api/billing/credits``.

Measured for Lyria 4 (#2376, 2026-12-31, scripts/dev/spike_flow_music_lyria4.py):

- The site makes a Lyria 4 song with two ``POST /__api/producer/tool-call`` requests in one
  conversation: ``lyria__write_song_plan`` (free; Flow Music rewrites the prompt into a plan),
  then ``lyria__generate_song``. ``audio__create_song`` accepts any ``selected_model``, even one
  that does not exist, so that field alone does not choose the model.
- The same 60 tokens are debited, but 6 to 17 seconds after the song's result arrives (six songs
  timed). Two of 37 songs were delivered and not debited minutes later: the cost stays unknown.
- A failed tool call ends its stream with ``event: error`` and one generic message.
- Flow Music treats the length as a hint: 0:01 gave 15 s, 1:00 gave 59 s, 3:00 gave 174 s. The
  plan therefore asks for 5 % more, though one 5:15 request gave 208 s. Songs end at about 307 s,
  also for 10:30. Delivered clips are trimmed or looped to ``sound.seconds`` and encoded as MP3,
  recording both ``requested_seconds`` and ``delivered_seconds``.
- Clips are served from an unlisted public bucket URL by default, so ``allow_public_clips``
  (CLI ``--allow-public-clips`` / MCP ``allow_public_clips=true``) is required pre-submit.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import uuid
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

import httpx

from gflow_cli import profile_store
from gflow_cli.api._retry import parse_retry_after
from gflow_cli.api.submit_policy import mark_possibly_billed
from gflow_cli.auth import profile_dir as resolve_profile_dir
from gflow_cli.auth.flow_music import (
    FLOW_MUSIC_SITE,
    FlowMusicSession,
    ensure_valid_music_session,
)
from gflow_cli.errors import (
    Charged,
    ConfigurationError,
    GFlowError,
    NetworkError,
    ProviderCreditsError,
    RateLimitError,
    TransportTimeoutError,
)
from gflow_cli.redaction import redact_sensitive_text
from gflow_cli.services.sound_generators._audio_fit import (
    fit_audio_with_duration,
    require_audio_transcoder,
)
from gflow_cli.services.sound_plan import SUPPORTED_FORMATS, Cost, Provenance, Sound
from gflow_cli.services.speech_ports import GeneratedSound, GenerationStoppedError

_EXPECTED_CREDITS_PER_SONG = 5
_TOKENS_PER_CREDIT = 12
_SSE_EVENT = "event:"
_SSE_NEWLINE = re.compile(r"\r\n|\r|\n")  # not splitlines(): JSON data may hold U+2028
_ACCEPTED_HINT = (
    "Flow Music may have accepted this song. Check www.flowmusic.app before running it again: "
    "a re-run can bill twice."
)
_MIN_SECONDS, _MAX_SECONDS = 0.5, 600.0
_SELECTED_MODEL = "Lyria 4"  # the site's default in GET /__api/models, 2026-12-31
_PLAN_TOOL = "lyria__write_song_plan"
_SONG_TOOL = "lyria__generate_song"
_LENGTH_MARGIN = 1.05  # songs came back up to 3.2 % short; a longer one is trimmed
_DEBIT_WAIT_S = 30.0  # the debit was measured up to 17 s late
_DEBIT_READ_TIMEOUT_S = 10.0
_LICENCE = (
    "Google Terms of Service and Generative AI Prohibited Use Policy "
    "(no Google ownership claim; user responsible for lawful use and third-party rights)"
)
_HTTP_TIMEOUT = httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0)
_PUBLIC_CLIPS_HINT = (
    "Pass --allow-public-clips on the CLI or allow_public_clips=true over MCP to acknowledge "
    "that Flow Music clips are reachable by public URL."
)
_LOGIN_HINT = "Run `gflow auth login --music` to sign in or refresh your Flow Music session."
_ALLOWED_AUDIO_EXTS = frozenset({".wav", ".mp3", ".m4a", ".ogg", ".flac", ".webm"})
_CONTENT_TYPE_EXTS: dict[str, str] = {
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/wave": "wav",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
    "audio/ogg": "ogg",
    "audio/flac": "flac",
    "audio/webm": "webm",
}
_MISSING_RESTORE_HINT = (
    "Restore the file from backup, or run with --force to generate a new song (5 credits)."
)


@dataclass(frozen=True)
class _ClipMetadata:
    clip_id: str
    audio_url: str
    wav_url: str | None = None
    duration_seconds: float | None = None
    title: str | None = None
    model: str | None = None
    lyrics: str | None = None


@dataclass(frozen=True)
class FlowMusicSoundGenerator:
    """Generate instrumental cues via www.flowmusic.app's direct Lyria 4 tools."""

    profile: str | None = None
    profile_dir: Path | None = None
    allow_public_clips: bool = False
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    poll_interval_s: float = 5.0
    poll_timeout_s: float = 420.0
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False)
    should_stop: Callable[[], bool] = field(default=lambda: False, repr=False)

    def check(self, sound: Sound) -> None:
        if not _MIN_SECONDS <= sound.seconds <= _MAX_SECONDS:
            raise ConfigurationError(
                f"{sound.id}: Flow Music makes sounds of 0.5 to 600 seconds, "
                f"not {sound.seconds:g}.",
                charged="no",
                remediation_hint="Set the sound's seconds between 0.5 and 600.",
            )
        if sound.influence is not None:
            raise ConfigurationError(
                f"{sound.id}: Flow Music does not support 'influence'; omit it.",
                charged="no",
                remediation_hint="Remove the influence field from Flow Music sounds.",
            )
        if isinstance(sound.start, bool) or not math.isfinite(sound.start) or sound.start < 0:
            raise ConfigurationError(
                f"{sound.id}: start must be a finite number of 0 or more.",
                charged="no",
                remediation_hint="Set start to 0 or a positive offset in seconds.",
            )
        if sound.format is not None and sound.format not in SUPPORTED_FORMATS:
            raise ConfigurationError(
                f"{sound.id}: unsupported format {sound.format!r}.",
                charged="no",
                remediation_hint="Use 'mp3' or 'wav'.",
            )
        if not self.allow_public_clips:
            raise ConfigurationError(
                f"{sound.id}: Flow Music keeps generated clips reachable by public URL; "
                "refusing without --allow-public-clips.",
                charged="no",
                remediation_hint=_PUBLIC_CLIPS_HINT,
            )
        require_audio_transcoder()

    def expected_cost(self, sound: Sound) -> int:
        del sound
        return _EXPECTED_CREDITS_PER_SONG

    def generate(self, sound: Sound) -> GeneratedSound:
        self.check(sound)
        pdir = self._resolved_profile_dir()
        # One token has to outlast the plan and the three polls after the submit: a 401 there
        # loses a paid clip.
        session = ensure_valid_music_session(
            pdir, transport=self.transport, skew_s=int(4 * self.poll_timeout_s)
        )
        session, tokens_before = self._preflight_balance(pdir, session)
        with _api_client(session, self.transport) as client:
            plan_id, conversation_id = self._write_song_plan(client, sound)
            if self.should_stop():  # the plan was free; the next request is not
                raise GenerationStoppedError
            body = _tool_call_body(_SONG_TOOL, {"song_plan_id": plan_id, "prompt_strength": 1})
            body["conversation_id"] = conversation_id
            job_id = self._submit_tool_call(client, body, charged="maybe")
            clip_urls: list[str] = []
            with _after_submit(job_id, clip_urls):
                ret, _ = self._follow_stream(client, job_id, _SONG_TOOL, charged="maybe")
                op_id, clip_id = _extract_job_ids(ret)
                self._wait_for_operation(client, op_id)
                meta = self._wait_for_clip(client, clip_id)
                clip_urls.append(meta.audio_url)
                want_wav = sound.effective_format == "wav" and meta.wav_url is not None
                download_url = meta.wav_url if want_wav and meta.wav_url else meta.audio_url
                raw_audio, content_type = self._download_public_audio(download_url)
                complete_ext = _audio_ext(
                    download_url, content_type, fallback="wav" if want_wav else "m4a"
                )
                full_sha256 = hashlib.sha256(raw_audio).hexdigest()
                generated_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
                base_prov = Provenance(
                    source="flow-music",
                    prompt=sound.prompt,
                    licence=_LICENCE,
                    attribution="",
                    cost=None,  # debited seconds later: see settle_cost
                    requested_seconds=sound.seconds,
                    delivered_seconds=0.0,
                    public_url=meta.audio_url,
                    clip_id=meta.clip_id,
                    audio_url=meta.audio_url,
                    wav_url=meta.wav_url,
                    full_file=sound.full_file_name(complete_ext),
                    full_duration_seconds=meta.duration_seconds,
                    full_sha256=full_sha256,
                    title=meta.title,
                    model=meta.model or _SELECTED_MODEL,
                    lyrics=meta.lyrics,
                    generated_at=generated_at,
                    start=sound.start,
                )
                try:
                    trimmed_bytes, delivered_seconds, measured_full = fit_audio_with_duration(
                        raw_audio,
                        sound.seconds,
                        start_seconds=sound.start,
                        output_format=sound.effective_format,
                    )
                except GFlowError as exc:
                    # Preserve the downloaded song and restoration metadata so a retry recuts.
                    vars(exc)["accepted_provenance"] = base_prov
                    vars(exc)["complete_audio"] = raw_audio
                    vars(exc)["complete_ext"] = complete_ext
                    raise
        full_duration = (
            meta.duration_seconds if meta.duration_seconds is not None else measured_full
        )
        return GeneratedSound(
            trimmed_bytes,
            replace(
                base_prov,
                delivered_seconds=delivered_seconds,
                full_duration_seconds=full_duration,
            ),
            settle_cost=lambda: self._settled_cost(session, tokens_before),
            complete_audio=raw_audio,
            complete_ext=complete_ext,
        )

    def restore_complete_audio(
        self, sound: Sound, earlier: Mapping[str, Any]
    ) -> tuple[bytes, str, dict[str, Any]]:
        """Restore a missing complete song for 0 credits; never regenerates."""
        prefer_wav = _is_wav_filename(earlier.get("full_file"))
        url = _candidate_restore_url(earlier, prefer_wav=prefer_wav)
        raw_audio: bytes | None = None
        content_type: str | None = None
        used_url = url
        updates: dict[str, Any] = {}
        if url is not None:
            raw_audio, content_type = self._try_download_free(url)
        if raw_audio is None:
            refreshed = self._refresh_clip_for_restore(earlier.get("clip_id"))
            if refreshed is not None:
                refresh_url = (
                    refreshed.wav_url if (prefer_wav and refreshed.wav_url) else refreshed.audio_url
                )
                raw_audio, content_type = self._try_download_free(refresh_url)
                if raw_audio is not None:
                    used_url = refresh_url
                    updates = _restore_metadata_updates(refreshed)
        if raw_audio is None or used_url is None:
            raise ConfigurationError(
                f"{sound.id}: Flow Music song is missing locally and could not be restored "
                "from Flow Music.",
                charged="no",
                next_action="fix_input",
                remediation_hint=_MISSING_RESTORE_HINT,
            )
        _verify_restore_sha256(sound, raw_audio, earlier.get("full_sha256"))
        ext = _preserved_or_detected_ext(earlier.get("full_file"), used_url, content_type)
        return raw_audio, ext, updates

    def _resolved_profile_dir(self) -> Path:
        if self.profile_dir is not None:
            return self.profile_dir
        try:
            name = profile_store.resolve_profile(self.profile)
        except (profile_store.NoProfilesError, profile_store.NoDefaultProfileError) as exc:
            raise ConfigurationError(
                str(exc),
                charged="no",
                remediation_hint=_LOGIN_HINT,
            ) from exc
        return resolve_profile_dir(name)

    def _preflight_balance(
        self, pdir: Path, session: FlowMusicSession
    ) -> tuple[FlowMusicSession, int | None]:
        with _api_client(session, self.transport) as client:
            reply = _send(
                lambda: client.get(f"{FLOW_MUSIC_SITE}/__api/billing/credits"),
                action="reading Flow Music balance",
                charged_on_error="no",
            )
        if reply.status_code == 401:
            session = ensure_valid_music_session(pdir, transport=self.transport, force_refresh=True)
            with _api_client(session, self.transport) as client:
                reply = _send(
                    lambda: client.get(f"{FLOW_MUSIC_SITE}/__api/billing/credits"),
                    action="reading Flow Music balance",
                    charged_on_error="no",
                )
        _check_status(reply, charged="no")
        tokens = _parse_tokens(reply)
        min_tokens = _EXPECTED_CREDITS_PER_SONG * _TOKENS_PER_CREDIT
        if tokens is not None and tokens < min_tokens:
            raise ProviderCreditsError(
                f"Flow Music has {tokens // _TOKENS_PER_CREDIT} credits ({tokens} tokens) "
                f"remaining; one song needs {_EXPECTED_CREDITS_PER_SONG} credits."
            )
        return session, tokens

    def _write_song_plan(self, client: httpx.Client, sound: Sound) -> tuple[str, str]:
        """The plan's id and its conversation. Writing a plan is free."""
        body = _tool_call_body(_PLAN_TOOL, _song_plan_args(sound))
        job_id = self._submit_tool_call(client, body, charged="no")
        ret, conversation_id = self._follow_stream(client, job_id, _PLAN_TOOL, charged="no")
        plan_id = ret.get("song_plan_id")
        if not isinstance(plan_id, str) or not plan_id:
            raise ConfigurationError(
                "Flow Music wrote no song plan for this prompt.",
                charged="no",
                remediation_hint="Adjust the prompt and run the plan again.",
            )
        if conversation_id is None:
            raise ConfigurationError(
                "Flow Music's song plan named no conversation to make the song in.",
                charged="no",
                remediation_hint="Run the plan again.",
            )
        return plan_id, conversation_id

    def _settled_cost(self, session: FlowMusicSession, tokens_before: int | None) -> Cost | None:
        """The song's cost, once Flow Music has debited it; ``None`` if it never shows."""
        if tokens_before is None:
            return None
        deadline = time.monotonic() + _DEBIT_WAIT_S
        with _api_client(session, self.transport) as client:
            client.timeout = httpx.Timeout(_DEBIT_READ_TIMEOUT_S)
            while True:
                cost = _compute_cost(tokens_before, _read_tokens_best_effort(client))
                if cost is not None or time.monotonic() >= deadline:
                    return cost
                self.sleep(self.poll_interval_s)

    def _submit_tool_call(
        self, client: httpx.Client, body: dict[str, Any], *, charged: Charged
    ) -> str:
        """The job id. A failure that cannot claim "no" may follow an accepted job."""
        try:
            return self._post_tool_call(client, body, charged)
        except GFlowError as exc:
            if exc.charged != "no":
                mark_possibly_billed(exc)
                exc.remediation = _ACCEPTED_HINT
            raise

    def _post_tool_call(self, client: httpx.Client, body: dict[str, Any], charged: Charged) -> str:
        reply = _send(
            lambda: client.post(f"{FLOW_MUSIC_SITE}/__api/producer/tool-call", json=body),
            action="submitting Flow Music generation",
            charged_on_error=charged,
        )
        # A 4xx refused the job; a redirect or 5xx may have accepted it.
        refused = 400 <= reply.status_code < 500
        _check_status(reply, charged="no" if refused else charged)
        data = _json_dict(reply, charged=charged)
        job_id = data.get("job_id")
        if not isinstance(job_id, str) or not job_id:
            raise ConfigurationError(
                "Flow Music tool-call reply did not contain a job_id.",
                charged=charged,
                remediation_hint="Check www.flowmusic.app before retrying.",
            )
        return job_id

    def _follow_stream(
        self, client: httpx.Client, job_id: str, tool_name: str, *, charged: Charged
    ) -> tuple[dict[str, Any], str | None]:
        """The tool's result and the id of the conversation it ran in."""
        lines: list[str] = []
        deadline = time.monotonic() + self.poll_timeout_s
        try:
            with client.stream(
                "GET",
                f"{FLOW_MUSIC_SITE}/__api/messages/{job_id}/stream",
                params={"last_id": "0", "tool_progress": "true"},
            ) as reply:
                _check_status(reply, charged=charged)
                current_event = ""
                for line in _lines_until(reply, deadline):
                    lines.append(line)
                    if line.startswith(_SSE_EVENT):
                        current_event = line.removeprefix(_SSE_EVENT).strip()
                    if current_event == "final" and line == "":
                        break
        except (ConfigurationError, NetworkError, ProviderCreditsError, RateLimitError):
            raise
        except httpx.TimeoutException as exc:
            raise TransportTimeoutError(
                "Flow Music event stream timed out.",
                charged=charged,
                remediation_hint="Check www.flowmusic.app before retrying.",
            ) from exc
        except httpx.HTTPError as exc:
            raise NetworkError(
                "Flow Music event stream was interrupted.",
                charged=charged,
                remediation_hint="Check connectivity and www.flowmusic.app before retrying.",
            ) from exc
        ret = extract_tool_return(parse_sse_parts(lines), tool_name)
        if ret is None:
            said = redact_sensitive_text(_event_field(lines, "error", "message") or "")
            said = "".join(c if c.isprintable() else " " for c in said[:200])
            raise ConfigurationError(
                f"Flow Music event stream ended without a {tool_name} result."
                + (f" Flow Music reported: {said}" if said else ""),
                charged=charged,
                remediation_hint="Check www.flowmusic.app before retrying.",
            )
        return ret, _event_field(lines, "conversation_id", "id")

    def _wait_for_operation(self, client: httpx.Client, operation_id: str) -> None:
        deadline = time.monotonic() + self.poll_timeout_s
        while True:
            reply = _send(
                lambda: client.get(
                    f"{FLOW_MUSIC_SITE}/__api/audio-create-song-status/{operation_id}"
                ),
                action="polling Flow Music job status",
                charged_on_error="maybe",
            )
            _check_status(reply, charged="maybe")
            body = _json_dict(reply, charged="maybe")
            status = str(body.get("status") or "").lower()
            if status == "complete":
                return
            if status in ("failed", "error"):
                raise ConfigurationError(
                    f"Flow Music generation failed (status={status}).",
                    charged="maybe",
                    remediation_hint="Adjust the prompt and retry.",
                )
            if time.monotonic() >= deadline:
                raise TransportTimeoutError(
                    f"Flow Music operation {operation_id} did not complete in time.",
                    charged="maybe",
                    remediation_hint="Check www.flowmusic.app before retrying.",
                )
            self.sleep(self.poll_interval_s)

    def _wait_for_clip(self, client: httpx.Client, clip_id: str) -> _ClipMetadata:
        """The clip's metadata. The operation is complete, so every failure here was billed."""
        try:
            return self._poll_clip(client, clip_id)
        except GFlowError as exc:
            exc.charged = "yes"
            raise

    def _poll_clip(self, client: httpx.Client, clip_id: str) -> _ClipMetadata:
        deadline = time.monotonic() + self.poll_timeout_s
        while True:
            reply = _send(
                lambda: client.post(f"{FLOW_MUSIC_SITE}/__api/clips", json={"clip_ids": [clip_id]}),
                action="reading Flow Music clip metadata",
                charged_on_error="yes",
            )
            _check_status(reply, charged="yes")
            meta = _extract_clip_from_response(_json_dict(reply, charged="yes"), clip_id)
            if meta is not None:
                return meta
            if time.monotonic() >= deadline:
                raise TransportTimeoutError(
                    f"Flow Music clip {clip_id} did not publish an audio URL in time.",
                    charged="yes",
                    remediation_hint="Check www.flowmusic.app to download the completed clip.",
                )
            self.sleep(self.poll_interval_s)

    def _refresh_clip_for_restore(self, clip_id: Any) -> _ClipMetadata | None:
        if not isinstance(clip_id, str) or not clip_id:
            return None
        try:
            pdir = self._resolved_profile_dir()
            session = ensure_valid_music_session(pdir, transport=self.transport)
            reply = self._post_clips_free(session, clip_id)
            if reply.status_code == 401:
                session = ensure_valid_music_session(
                    pdir, transport=self.transport, force_refresh=True
                )
                reply = self._post_clips_free(session, clip_id)
        except (GFlowError, httpx.HTTPError):
            return None
        if reply.status_code != 200:
            return None
        try:
            body: Any = reply.json()
        except ValueError:
            return None
        return (
            _extract_clip_from_response(cast(dict[str, Any], body), clip_id)
            if isinstance(body, dict)
            else None
        )

    def _post_clips_free(self, session: FlowMusicSession, clip_id: str) -> httpx.Response:
        with _api_client(session, self.transport) as client:
            return client.post(f"{FLOW_MUSIC_SITE}/__api/clips", json={"clip_ids": [clip_id]})

    def _try_download_free(self, url: str) -> tuple[bytes | None, str | None]:
        if not url.startswith("https://"):
            return None, None
        try:
            with httpx.Client(
                follow_redirects=False, timeout=_HTTP_TIMEOUT, transport=self.transport
            ) as plain:
                reply = plain.get(url)
        except httpx.HTTPError:
            return None, None
        if reply.status_code != 200 or not reply.content:
            return None, None
        return reply.content, reply.headers.get("content-type")

    def _download_public_audio(
        self, audio_url: str, *, charged: Charged = "yes"
    ) -> tuple[bytes, str | None]:
        if not audio_url.startswith("https://"):
            raise ConfigurationError(
                "Flow Music clip URL must use https://.",
                charged=charged,
                remediation_hint="Download the clip from www.flowmusic.app or retry.",
            )
        # Plain client with NO Authorization header so bearer tokens never leave flowmusic.app.
        with httpx.Client(
            follow_redirects=False, timeout=_HTTP_TIMEOUT, transport=self.transport
        ) as plain:
            reply = _send(
                lambda: plain.get(audio_url),
                action="downloading Flow Music audio",
                charged_on_error=charged,
            )
        _check_status(reply, charged=charged)
        if not reply.content:
            raise ConfigurationError(
                "Flow Music audio download returned empty bytes.",
                charged=charged,
                remediation_hint="Download the clip from www.flowmusic.app or retry.",
            )
        return reply.content, reply.headers.get("content-type")


@contextmanager
def _after_submit(job_id: str, clip_urls: list[str]) -> Generator[None]:
    """Flow Music accepted the job: no later failure may read as free, and each names it.

    ``clip_urls`` holds the clip's URL once it exists, which also makes the charge certain.
    """
    try:
        yield
    except Exception as exc:
        error = exc if isinstance(exc, GFlowError) else None
        if error is None:
            error = ConfigurationError(
                f"Flow Music clip processing failed ({type(exc).__name__}).",
                remediation_hint="Check www.flowmusic.app before retrying.",
            )
        if clip_urls:
            error.charged = "yes"
        mark_possibly_billed(error)
        error.remediation = _ACCEPTED_HINT
        vars(error)["accepted_job"] = job_id  # the run records it as a paid attempt
        where = f" at {clip_urls[0]}" if clip_urls else ""
        error.detail = (
            f"{error.detail} Flow Music accepted job {job_id}{where}; "
            "check www.flowmusic.app before running this sound again."
        )
        if error is exc:
            raise
        raise error from exc


def _lines_until(reply: httpx.Response, deadline: float) -> Generator[str]:
    """The stream's lines. The deadline is checked per chunk: a line may never end."""
    buffer = ""
    after_cr = False
    for chunk in reply.iter_text():
        if not chunk:
            continue
        if after_cr:
            chunk = chunk.removeprefix("\n")  # the second half of a "\r\n" cut in two
        after_cr = chunk.endswith("\r")
        *lines, buffer = _SSE_NEWLINE.split(buffer + chunk)
        yield from lines
        if time.monotonic() >= deadline:
            return
    if buffer:
        yield buffer


def _api_client(session: FlowMusicSession, transport: httpx.BaseTransport | None) -> httpx.Client:
    return httpx.Client(
        follow_redirects=False,
        timeout=_HTTP_TIMEOUT,
        transport=transport,
        headers={
            "Authorization": f"Bearer {session.access_token}",
            "Referer": f"{FLOW_MUSIC_SITE}/",
            "Origin": FLOW_MUSIC_SITE,
        },
    )


def _song_plan_args(sound: Sound) -> dict[str, Any]:
    """The plan request as the site's own compose form words it for Lyria 4 (2026-12-31)."""
    minutes, secs = divmod(math.ceil(sound.seconds * _LENGTH_MARGIN), 60)
    return {
        "user_intent": f"{sound.prompt}, length {minutes}:{secs:02d}, instrumental, no vocals",
        "reference_clip_ids": [],
        "region_edits": [],
        "title": sound.id,
    }


def _tool_call_body(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "part": {
            "tool_name": tool_name,
            "args": args,
            "part_kind": "tool-call",
            "tool_call_id": str(uuid.uuid4()),
        },
        "client_context": {
            "song_queue": [],
            "selected_model": _SELECTED_MODEL,
            "lyrics_id_map": {},
            "ghostwriter_version": "standard",
            "onboarding_variant": None,
            "client_platform": "web",
        },
    }


def parse_sse_parts(lines: list[str]) -> list[dict[str, Any]]:
    """Extract final event-stream parts from Flow Music's ``/messages/{job_id}/stream``."""
    parts: list[dict[str, Any]] = []
    event_name = "message"
    data_lines: list[str] = []
    for raw_line in [*lines, ""]:
        line = raw_line.rstrip("\r")
        if line.startswith((":", "id:")):
            continue
        if line.startswith(_SSE_EVENT):
            event_name = line.removeprefix(_SSE_EVENT).strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())
        elif line == "" and data_lines:
            _collect_sse_data(event_name, "\n".join(data_lines), parts)
            data_lines = []
            event_name = "message"
    return parts


def _collect_sse_data(event_name: str, raw_json: str, parts: list[dict[str, Any]]) -> None:
    try:
        data: Any = json.loads(raw_json)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    payload = cast(dict[str, Any], data)
    part = payload.get("part")
    if isinstance(part, dict) and payload.get("status") == "final":
        parts.append(cast(dict[str, Any], part))
    raw_parts: Any = payload.get("parts")
    if event_name != "suggestion" and isinstance(raw_parts, list):
        for item in cast(list[Any], raw_parts):
            if isinstance(item, dict):
                parts.append(cast(dict[str, Any], item))


def _event_field(lines: list[str], name: str, key: str) -> str | None:
    """*key* of the first *name* event in the stream."""
    event = ""
    for line in lines:
        if line.startswith(_SSE_EVENT):
            event = line.removeprefix(_SSE_EVENT).strip()
        elif event == name and line.startswith("data:"):
            try:
                found: Any = json.loads(line[5:]).get(key)
            except (ValueError, AttributeError):
                return None
            return found if isinstance(found, str) and found else None
    return None


def extract_tool_return(parts: list[dict[str, Any]], tool_name: str) -> dict[str, Any] | None:
    """Return the decoded ``tool-return`` payload of *tool_name*, or ``None``."""
    for part in parts:
        if part.get("part_kind") != "tool-return" or part.get("tool_name") != tool_name:
            continue
        content = part.get("content")
        if isinstance(content, str):
            try:
                content = json.loads(content)
            except ValueError:
                return None
        if isinstance(content, dict):
            return cast(dict[str, Any], content)
    return None


def _extract_job_ids(ret: dict[str, Any]) -> tuple[str, str]:
    op_id = ret.get("operation_id")
    clip_id = ret.get("clip_id")
    if not (isinstance(op_id, str) and op_id and isinstance(clip_id, str) and clip_id):
        raise ConfigurationError(
            "Flow Music tool-return did not include operation_id and clip_id.",
            charged="maybe",
            remediation_hint="Check www.flowmusic.app before retrying.",
        )
    return op_id, clip_id


def _send(
    call: Callable[[], httpx.Response], *, action: str, charged_on_error: Charged
) -> httpx.Response:
    try:
        return call()
    except httpx.TimeoutException as exc:
        charged: Charged = "no" if isinstance(exc, httpx.ConnectTimeout) else charged_on_error
        raise TransportTimeoutError(
            f"Flow Music timed out while {action}.",
            charged=charged,
            remediation_hint="Check your connection and retry.",
        ) from exc
    except httpx.HTTPError as exc:
        charged = "no" if isinstance(exc, httpx.ConnectError) else charged_on_error
        raise NetworkError(
            f"Flow Music network error while {action}.",
            charged=charged,
            remediation_hint="Check connectivity to www.flowmusic.app and retry.",
        ) from exc


def _check_status(response: httpx.Response, *, charged: Charged) -> None:
    status = response.status_code
    if status < 300:
        return
    if status == 402:
        raise ProviderCreditsError(
            "Flow Music refused the request (HTTP 402, insufficient credits)."
        )
    if status == 429:
        raise RateLimitError(
            "Flow Music rate limit reached.",
            retry_after=parse_retry_after(response),
            remediation_hint="Wait, then run the plan again; sounds already made are kept.",
        )
    if status >= 500:
        raise NetworkError(
            f"Flow Music failed (HTTP {status}).",
            charged=charged,
            remediation_hint="Run the plan again after a moment.",
        )
    if status < 400:
        raise ConfigurationError(
            "Flow Music redirected the request; it was not followed.",
            charged=charged,
            remediation_hint="Check network proxies between this machine and www.flowmusic.app.",
        )
    raise ConfigurationError(
        f"Flow Music refused the request (HTTP {status}).",
        charged=charged,
        remediation_hint=_LOGIN_HINT if status in (401, 403) else "Check the sound prompt.",
    )


def _json_dict(response: httpx.Response, *, charged: Charged) -> dict[str, Any]:
    try:
        data: Any = response.json()
    except ValueError as exc:
        raise ConfigurationError(
            "Flow Music returned non-JSON data.",
            charged=charged,
            remediation_hint="Retry in a moment.",
        ) from exc
    if not isinstance(data, dict):
        raise ConfigurationError(
            "Flow Music returned an unexpected JSON shape.",
            charged=charged,
            remediation_hint="Retry in a moment.",
        )
    return cast(dict[str, Any], data)


def _parse_tokens(response: httpx.Response) -> int | None:
    try:
        body: Any = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    data = cast(dict[str, Any], body).get("data")
    if not isinstance(data, dict):
        return None
    tokens = cast(dict[str, Any], data).get("tokens_remaining")
    if isinstance(tokens, (int, float)) and not isinstance(tokens, bool) and math.isfinite(tokens):
        return int(tokens)
    credits_rem = cast(dict[str, Any], data).get("credits_remaining")
    if (
        isinstance(credits_rem, (int, float))
        and not isinstance(credits_rem, bool)
        and math.isfinite(credits_rem * _TOKENS_PER_CREDIT)
    ):
        return int(round(credits_rem * _TOKENS_PER_CREDIT))
    return None


def _read_tokens_best_effort(client: httpx.Client) -> int | None:
    try:
        reply = client.get(f"{FLOW_MUSIC_SITE}/__api/billing/credits")
    except httpx.HTTPError:
        return None
    return _parse_tokens(reply) if reply.status_code == 200 else None


def _compute_cost(tokens_before: int | None, tokens_after: int | None) -> Cost | None:
    if tokens_before is None or tokens_after is None:
        return None
    delta = tokens_before - tokens_after
    # Not one song's price: something else moved the balance too (an earlier song's late debit,
    # another client), so this song's own charge is unknown.
    if delta != _EXPECTED_CREDITS_PER_SONG * _TOKENS_PER_CREDIT:
        return None
    return Cost(_EXPECTED_CREDITS_PER_SONG, "credits")


def _extract_clip_from_response(body: Mapping[str, Any], clip_id: str) -> _ClipMetadata | None:
    clips_raw: Any = body.get("clips")
    if not isinstance(clips_raw, dict):
        return None
    clip_raw: Any = cast(dict[str, Any], clips_raw).get(clip_id)
    if not isinstance(clip_raw, dict):
        return None
    return _extract_clip_metadata(clip_id, cast(dict[str, Any], clip_raw))


def _extract_clip_metadata(clip_id: str, clip: dict[str, Any]) -> _ClipMetadata | None:
    dur: Any = clip.get("duration")
    if not isinstance(dur, dict):
        return None
    dur_dict = cast(dict[str, Any], dur)
    if dur_dict.get("status") != "completed":
        return None
    audio_url: Any = clip.get("audio_url")
    if not isinstance(audio_url, str) or not audio_url.startswith("https://"):
        return None
    raw_val: Any = dur_dict.get("value")
    duration_seconds = (
        round(float(raw_val), 3)
        if isinstance(raw_val, (int, float))
        and not isinstance(raw_val, bool)
        and math.isfinite(raw_val)
        and raw_val > 0
        else None
    )
    raw_wav: Any = clip.get("wav_url")
    wav_url = raw_wav if isinstance(raw_wav, str) and raw_wav.startswith("https://") else None
    return _ClipMetadata(
        clip_id=clip_id,
        audio_url=audio_url,
        wav_url=wav_url,
        duration_seconds=duration_seconds,
        title=_non_empty_str(clip.get("title")),
        model=_non_empty_str(clip.get("model")),
        lyrics=_non_empty_str(clip.get("lyrics")),
    )


def _non_empty_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _audio_ext(url: str, content_type: str | None, *, fallback: str) -> str:
    suffix = Path(urlsplit(url).path).suffix.lower()
    if suffix in _ALLOWED_AUDIO_EXTS:
        return suffix.lstrip(".")
    if content_type:
        mime = content_type.split(";", 1)[0].strip().lower()
        if mime in _CONTENT_TYPE_EXTS:
            return _CONTENT_TYPE_EXTS[mime]
    return fallback


def _is_wav_filename(name: Any) -> bool:
    return isinstance(name, str) and name.lower().endswith(".wav")


def _candidate_restore_url(earlier: Mapping[str, Any], *, prefer_wav: bool) -> str | None:
    keys = (
        ("wav_url", "audio_url", "public_url")
        if prefer_wav
        else ("audio_url", "public_url", "wav_url")
    )
    for key in keys:
        value: Any = earlier.get(key)
        if isinstance(value, str) and value.startswith("https://"):
            return value
    return None


def _restore_metadata_updates(meta: _ClipMetadata) -> dict[str, Any]:
    updates: dict[str, Any] = {"audio_url": meta.audio_url, "public_url": meta.audio_url}
    if meta.wav_url is not None:
        updates["wav_url"] = meta.wav_url
    if meta.duration_seconds is not None:
        updates["full_duration_seconds"] = meta.duration_seconds
    return updates


def _verify_restore_sha256(sound: Sound, raw_audio: bytes, expected: Any) -> None:
    if not isinstance(expected, str) or not expected:
        return
    actual = hashlib.sha256(raw_audio).hexdigest()
    if actual != expected:
        raise ConfigurationError(
            f"{sound.id}: restored complete audio SHA-256 does not match the manifest.",
            charged="no",
            next_action="fix_input",
            remediation_hint=_MISSING_RESTORE_HINT,
        )


def _preserved_or_detected_ext(full_file: Any, url: str, content_type: str | None) -> str:
    if isinstance(full_file, str) and "/" not in full_file and "\\" not in full_file:
        suffix = Path(full_file).suffix.lower()
        if suffix in _ALLOWED_AUDIO_EXTS:
            return suffix.lstrip(".")
    return _audio_ext(url, content_type, fallback="m4a")
