"""Recover a clip that finished and billed but whose download failed (#865, #871).

A finished, billed clip can reach no file: its download fails, or the run ends before it.
The asset is then left in the project with ``local_path: null``. Since #1153 a normal run
uses this same route, through :func:`read_clip`, whenever its record names no clip URL.

The retrieval path measured on 2026-09-17 (see
``docs/superpowers/spikes/2026-09-17-stranded-clip-recovery.md``):

* ``flow.google.com/project/<project_id>/edit/<media_id>`` is a real per-clip route —
  both ids are already in the local catalog, so nothing has to be searched for;
* loading it makes the app fetch that clip's status on ``as29s``, whose reply carries a
  freshly signed ``flow-content.google/video/<workflow_id>`` URL. Both the rpc and the
  decoder (:func:`generation_record`) already exist for the in-run download path;
* the bytes are checked against the record's own ``size_bytes``.

**Why the size check is not optional.** The listing's own media token also answers
``=m18`` and ``=m22`` with valid MP4s — 360p and 720p transcodes of the same clip. They
pass an ``ftyp`` magic-byte test and are *not* the asset the user paid for. Saving one
silently is the failure class of #281, so a mismatch is a hard error here, never a
warning.

The same ``as29s`` read answers ``gflow data media --check`` (#897) through
:func:`read_clip_record`: it returns the decoded record whether the clip is done, running
or failed, and stops before any transfer.

This module deliberately touches no DOM: no selector, no menu, no tile. Flow's grid is
virtualized (~13 rendered tiles against 183 records on the measured project), so a
tile-based approach cannot reach an older clip at all, and every text label it would
need is locale-dependent.
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from gflow_cli.api import _engine
from gflow_cli.api.transports._common import get_signed_media, retry_the_recovery_hint
from gflow_cli.api.transports._mc_common import LISTING_RPC
from gflow_cli.api.transports.batchexecute import (
    GenerationRecord,
    current_workflow,
    generation_record,
    parse_frames,
    rpc_errors,
)
from gflow_cli.exceptions import WireFormatError
from gflow_cli.paths import validate_job_id
from gflow_cli.redaction import download_host

if TYPE_CHECKING:  # pragma: no cover - typing only
    from playwright.async_api import Page

log = structlog.get_logger(__name__)

#: The per-clip editor route. Both ids come from the catalog row the orphan already has.
MIGRATED_CLIP_URL = "https://flow.google.com/project/{project_id}/edit/{media_id}"

#: How long to wait for the app's own ``as29s`` status call after the route loads.
#: Measured: the reply lands within a few seconds: this is slack, not a poll budget.
SIGNED_URL_WAIT_S = 45.0
#: The wait for an extend's own version: live on 2026-12-04, Flow listed an extension's version
#: about 50 s after the extend's reply, so a 45 s wait exited 6 where a longer one saved it
#: (#1769). Every other read keeps :data:`SIGNED_URL_WAIT_S`.
NAMED_VERSION_WAIT_S = 120.0

#: Route loads within :data:`SIGNED_URL_WAIT_S` (#1484). ``as29s`` is sent once as the clip
#: route loads; if Chrome evicts that reply body, an already loaded page will not send a
#: second ``as29s`` without re-opening the route. Reloads for a version not listed yet
#: (#1769) are not counted here: the wait's deadline bounds them.
_SIGNED_URL_ATTEMPTS = 3

#: The shortest a load lasts before it is re-opened for a version not listed yet (#1769),
#: so a zero listing grace cannot turn the reloads into a spin.
_RELOAD_FLOOR_S = 0.5

#: Timeout for the first load of the clip route; the wait budget starts after it.
_NAVIGATION_TIMEOUT_S = 90.0

_ROUTE = "batchexecute:as29s"

#: How long a record found with no known version waits for the listing that names the
#: clip's current one (#1352). The route brought the listing on every load measured.
_LISTING_GRACE_S = 5.0


@dataclass(frozen=True)
class RecoveredClip:
    """One clip retrieved from an already-billed generation."""

    media_id: str
    workflow_id: str
    path: Path
    bytes: int


def _clip_url(project_id: str, media_id: str) -> str:
    return MIGRATED_CLIP_URL.format(project_id=project_id, media_id=media_id)


@dataclass
class _As29sWatch:
    """Collects this clip's ``as29s`` record and notes which load lost its body."""

    media_id: str
    #: The download needs a signed URL; the status check (#897) takes any record.
    require_url: bool = True
    #: The clip's version to take: the caller's, else the one the route's ``Zzl0ze``
    #: listing names current. An extended clip's route replies with an older version's
    #: record first (#1352).
    workflow_id: str | None = None
    #: The first record per workflow, in the order read.
    candidates: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])
    #: When the current load read its first record, for the grace of :data:`_LISTING_GRACE_S`.
    first_record_at: float | None = None
    #: When the current load began, for :data:`_RELOAD_FLOOR_S`.
    loaded_at: float = 0.0
    found: dict[str, Any] = field(default_factory=dict[str, Any])
    attempt: int = 0
    unreadable_on: int = 0
    #: The load that listed records but not the named version once its grace passed (#1769).
    unlisted_on: int = 0
    #: Loads re-opened for a version not listed yet; they do not spend the lost-body attempts.
    unlisted_reloads: int = 0
    #: Status codes of the ``as29s`` error replies read: a failed lookup, not absence.
    error_codes: list[int | None] = field(default_factory=list[int | None])
    #: Seconds spent, navigation included, once :func:`_watch_clip_route` returns.
    elapsed_s: float = 0.0
    #: The load each as29s request was sent on; a loss belongs to that load.
    sent_on: dict[Any, int] = field(default_factory=dict[Any, int])

    @property
    def waiting(self) -> bool:
        """Still no record, and the current load has neither lost its ``as29s`` body nor
        listed only other versions of the clip than the named one."""
        return not self.found and self.attempt not in (self.unreadable_on, self.unlisted_on)

    def begin_load(self, now: float) -> None:
        """Start the next load: its grace runs from its own first record (#1769)."""
        self.attempt += 1
        self.loaded_at = now
        self.first_record_at = None

    def on_request(self, request: Any) -> None:
        if "as29s" in str(getattr(request, "url", "")):
            self.sent_on[request] = self.attempt

    async def on_response(self, response: Any) -> None:
        url = str(getattr(response, "url", ""))
        if self.found or "batchexecute" not in url:
            return
        load = self.sent_on.get(getattr(response, "request", None), self.attempt)
        try:
            text = await response.text()
        except Exception:  # noqa: BLE001 - an aborted/streamed body is not our frame
            # Any lost as29s counts: its request does not name the clip (live e2e, #1484).
            if "as29s" in url and load == self.attempt:
                self.unreadable_on = load
            return
        self.error_codes += [e.code for e in rpc_errors(text) if e.rpcid == "as29s"]
        for rpcid, payload in parse_frames(text):
            if self.workflow_id is None and rpcid == LISTING_RPC:
                self.workflow_id = current_workflow(payload, self.media_id)
        read = _collect(
            text, media_id=self.media_id, into=self.candidates, require_url=self.require_url
        )
        if read and load == self.attempt and self.first_record_at is None:
            self.first_record_at = asyncio.get_running_loop().time()
        if self.workflow_id in self.candidates:
            self.found = self.candidates[self.workflow_id]

    def settle(self, now: float, *, grace_s: float) -> None:
        """Take the first record once no version can be known in time (as before #1352).

        A version the caller named stays strict for the download: another version of the
        clip is a different file. The status check takes any record, which shows the clip
        exists.

        Right after an extend the route can list only the older versions (#1769): a load
        that read records but not the named one ends once its grace has passed, and no
        sooner than :data:`_RELOAD_FLOOR_S` after it began, so the caller re-opens the
        route. The caller's ``wait_s`` still bounds the whole wait."""
        if self.found or not self.candidates:
            return
        since = None if self.first_record_at is None else now - self.first_record_at
        if self.workflow_id is not None and self.require_url:
            ready = since is not None and since >= grace_s
            if (
                ready
                and now - self.loaded_at >= _RELOAD_FLOOR_S
                and self.unlisted_on != self.attempt
            ):
                # Counted here, before the loop's attempt check, so this reload stays free.
                self.unlisted_on = self.attempt
                self.unlisted_reloads += 1
            return
        if grace_s and (since is None or since < grace_s):
            return
        self.found = next(iter(self.candidates.values()))
        log.info(
            "migrated.recover_version_unresolved",
            media_id=self.media_id,
            workflow_id=self.found["workflow_id"],
            records=len(self.candidates),
        )

    async def wait_out(self, page: Page, deadline: float) -> None:
        """Wait while this load can still bring the record, or until ``deadline``."""
        loop = asyncio.get_running_loop()
        while self.waiting and loop.time() < deadline:
            self.settle(loop.time(), grace_s=_LISTING_GRACE_S)
            if not self.found:
                await page.wait_for_timeout(500)


async def _open_route(
    page: Page, url: str, *, timeout_s: float, reload: bool, attempt: int
) -> bool:
    """Load the clip route; ``False`` when a reload fails, which only had the rest of the
    wait. A failed first load raises."""
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=timeout_s * 1000)
    except _engine.retryable_engine_errors():  # patchright's Error is a separate class
        if not reload:
            raise
        log.warning("migrated.recover_reload_failed", attempt=attempt)
        return False
    return True


async def _watch_clip_route(
    page: Page,
    *,
    media_id: str,
    project_id: str,
    wait_s: float,
    require_url: bool,
    workflow_id: str | None = None,
) -> _As29sWatch:
    """Open the clip's route and collect Flow's status record for its current version.

    The one read behind both the download and the status check (#897): the app fetches
    the clip's status on ``as29s`` as the route loads. With ``require_url`` only a record
    carrying a signed URL counts (signed URLs expire, so they are never persisted in the
    catalog); without it, a running or failed record is the answer.
    """
    watch = _As29sWatch(media_id, require_url=require_url, workflow_id=workflow_id)
    loop = asyncio.get_running_loop()
    started = loop.time()
    deadline: float | None = None
    page.on("request", watch.on_request)
    page.on("response", watch.on_response)
    try:
        # Total time is capped at the first navigation's timeout plus ``wait_s``: the wait
        # starts once the route has loaded, and a reload spends what is left of it.
        while not watch.found and watch.attempt - watch.unlisted_reloads < _SIGNED_URL_ATTEMPTS:
            nav_timeout_s = _NAVIGATION_TIMEOUT_S if deadline is None else deadline - loop.time()
            if nav_timeout_s <= 0:
                break
            watch.begin_load(loop.time())
            log.info(
                "migrated.recover_navigate",
                project_id=project_id,
                media_id=media_id,
                attempt=watch.attempt,
                unlisted_reloads=watch.unlisted_reloads,
            )
            url = _clip_url(project_id, media_id)
            if not await _open_route(
                page,
                url,
                timeout_s=nav_timeout_s,
                reload=deadline is not None,
                attempt=watch.attempt,
            ):
                break  # running out of wait on a reload is "no URL"
            if deadline is None:
                deadline = loop.time() + wait_s
            # A healthy load keeps the whole remaining budget: re-opening the route would
            # cancel an as29s still in flight. Only an observed unreadable body reloads, or
            # a load that listed other versions than the named one (#1769).
            await watch.wait_out(page, deadline)
    finally:
        page.remove_listener("request", watch.on_request)
        page.remove_listener("response", watch.on_response)
        watch.elapsed_s = loop.time() - started
    watch.settle(loop.time(), grace_s=0.0)  # the wait is over: no listing is coming
    return watch


async def _await_signed_record(
    page: Page, *, media_id: str, project_id: str, wait_s: float, workflow_id: str | None
) -> dict[str, Any]:
    """The status record with a signed URL for this clip's current version; raises if none."""
    watch = await _watch_clip_route(
        page,
        media_id=media_id,
        project_id=project_id,
        wait_s=wait_s,
        require_url=True,
        workflow_id=workflow_id,
    )
    if not watch.found:
        version = f" (version {workflow_id})" if workflow_id else ""
        # #877: the class-default remediation on WireFormatError is written for
        # generation payloads — "check request payload parameters or retry with a
        # simpler prompt text" — and this command has neither a payload nor a prompt.
        # An image id no longer reaches here (the service refuses on the catalog row),
        # so the remaining causes really are about the clip.
        raise WireFormatError(
            detail=(
                f"migrated host: no signed media URL for {media_id}{version} after "
                f"{watch.attempt} load(s) of its clip route ({watch.elapsed_s:.0f}s including "
                f"navigation; {wait_s:.0f}s wait once the route loaded)."
            ),
            remediation_hint=(
                "Flow did not report a media URL for this clip. Open the project in "
                "Flow and check the clip is still there — a clip moved to trash, or a "
                "media id belonging to a different project, both look like this. If it "
                "is visible and playable, re-run once: the record is fetched as the "
                "route loads and a slow load can miss the window."
            ),
            route=_ROUTE,
        )
    return watch.found


async def read_clip_record(
    page: Page, *, project_id: str, media_id: str, wait_s: float = SIGNED_URL_WAIT_S
) -> GenerationRecord | None:
    """Flow's own record for a clip, whatever its state, or ``None`` when none arrives.

    An ``as29s`` error reply with no record raises :class:`WireFormatError`.

    The same route load and ``as29s`` read as the download (#897), stopped before the
    transfer: no bytes are fetched and no other request is made. ``None`` means Flow sent
    no record for this media id in this project within the wait (trashed, another
    project's id, or a reply the browser lost on every load).
    """
    watch = await _watch_clip_route(
        page, media_id=media_id, project_id=project_id, wait_s=wait_s, require_url=False
    )
    if not watch.found and watch.unreadable_on:  # a lost reply is not "no record" (#1484)
        raise WireFormatError(
            detail=(
                f"migrated host: unreadable status reply for {media_id} after "
                f"{watch.attempt} load(s) ({watch.elapsed_s:.0f}s including navigation)."
            ),
            remediation_hint=(
                "Flow's status reply could not be read. If the clip is visible and "
                "playable, re-run once: the record is fetched as the route loads and "
                "a slow load can miss the window."
            ),
            route=_ROUTE,
        )
    if not watch.found and watch.error_codes:
        raise WireFormatError(
            detail=(
                f"migrated host: Flow answered the status lookup for {media_id} with an "
                f"error (code {watch.error_codes[-1]})."
            ),
            remediation_hint=(
                "This does not show whether the clip exists. Open the project in Flow "
                "to check it, or run the check again later. No credits are spent."
            ),
            route=_ROUTE,
        )
    record = watch.found.get("record")
    return record if isinstance(record, GenerationRecord) else None


def _collect(
    text: str, *, media_id: str, into: dict[str, dict[str, Any]], require_url: bool = True
) -> int:
    """Keep, per workflow, the first status record for *media_id* (with a URL, unless
    ``require_url`` is off). An extended clip lists one workflow per version (#1352).

    Returns how many such records *text* carried, repeats included: a reload that lists
    the same older version again still read a record (#1769)."""
    read = 0
    for rpcid, payload in parse_frames(text):
        # Only the clip route's own status reply: the project load's `Zzl0ze` listing
        # carries this clip's record too, with an unsigned lh3 URL that answers 302
        # (measured 2026-10-06, #948).
        if rpcid != "as29s":
            continue
        try:
            record = generation_record(rpcid, payload, media_id=media_id)
        except WireFormatError:
            # Most frames on a project load are not generation records. A frame that
            # does not decode is not evidence about THIS media id.
            continue
        if require_url and not record.video_url:
            continue
        read += 1
        into.setdefault(
            record.workflow_id,
            {
                "url": record.video_url,
                "size": record.size_bytes,
                "workflow_id": record.workflow_id,
                "rpcid": rpcid,
                "record": record,
            },
        )
    return read


async def _fetch_verified(page: Page, *, url: str, expected: int | None, media_id: str) -> bytes:
    """GET the signed URL and prove the bytes are this clip's original."""
    from gflow_cli.api.transports.ui_automation import (  # noqa: PLC0415 - import cycle
        _is_allowed_download_host,  # pyright: ignore[reportPrivateUsage]
        refused_download,
    )

    if not _is_allowed_download_host(url):
        raise refused_download(
            url,
            detail=(
                "migrated host: refusing to download from "
                f"{download_host(url)!r} (not an allowed Google host)"
            ),
            route=_ROUTE,
            item="clip",
            media_id=media_id,
        )
    # No redirects: an open redirect on the CDN must not rebound the request
    # elsewhere — same posture as every other download in this codebase.
    resp = await get_signed_media(
        page,
        url,
        media_id=media_id,
        route="flow-content.google",
        max_redirects=0,
        # Not the recover-it-with-`data download` hint: this IS `data download`.
        remediation=retry_the_recovery_hint(media_id),
    )
    if resp.status >= 300:
        raise WireFormatError(
            detail=f"migrated host: signed media URL returned HTTP {resp.status}",
            status=resp.status,
            route="flow-content.google",
            remediation_hint=(
                "Flow's signed link for this clip may have expired — they are short-lived. "
                "Re-run this command: it opens the clip's own route, so Flow issues a fresh "
                "link. No credits are spent."
            ),
        )
    body = await resp.body()
    _verify(body, expected=expected, media_id=media_id)
    return body


async def read_clip(
    page: Page,
    *,
    project_id: str,
    media_id: str,
    workflow_id: str | None = None,
    wait_s: float = SIGNED_URL_WAIT_S,
) -> tuple[str, bytes]:
    """(workflow id, verified bytes) of a finished clip, read through its own route.

    ``workflow_id`` names the version to read (a run knows the one it made); without it,
    the clip's current version as Flow's listing names it (#1352). The route replaces the
    page, so only call this once the generation is over. Raises :class:`WireFormatError`
    when no signed URL comes or the bytes are not the asset.
    """
    found = await _await_signed_record(
        page, media_id=media_id, project_id=project_id, wait_s=wait_s, workflow_id=workflow_id
    )
    body = await _fetch_verified(
        page, url=str(found["url"]), expected=found.get("size"), media_id=media_id
    )
    return str(found["workflow_id"]), body


def _matches_existing(path: Path, body: bytes) -> bool:
    """Return True when *path* is a regular file holding the exact *body* bytes."""
    try:
        return (
            not path.is_symlink()
            and path.is_file()
            and path.stat().st_size == len(body)
            and path.read_bytes() == body
        )
    except OSError:
        return False


def _pick_recovery_path(
    out_dir: Path, media_id: str, workflow_id: str, body: bytes
) -> tuple[Path, bool]:
    """Choose the output path under ``out_dir`` without overwriting a differing clip (#2060)."""
    base = out_dir / f"{media_id}.mp4"
    if _matches_existing(base, body):
        return base, True
    for existing in sorted(out_dir.glob(f"{media_id}_*.mp4")):
        if _matches_existing(existing, body):
            return existing, True
    if not os.path.lexists(base):
        return base, False
    tag = re.sub(r"[^A-Za-z0-9_-]", "", workflow_id)[:8]
    if tag:
        tagged = out_dir / f"{media_id}_{tag}.mp4"
        if not os.path.lexists(tagged):
            return tagged, False
    while True:
        candidate = out_dir / f"{media_id}_{uuid.uuid4().hex[:8]}.mp4"
        if not os.path.lexists(candidate):
            return candidate, False


def _write_atomic(path: Path, body: bytes) -> None:
    """Write *body* to a temp file beside *path* and publish via ``os.replace``."""
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    tmp_path: Path | None = None
    try:
        candidate = path.parent / f".gflow-recover-{secrets.token_hex(8)}.tmp"
        # O_EXCL avoids symlink/collision clobbering; 0o666 lets POSIX apply umask.
        fd = os.open(candidate, flags, 0o666)
        tmp_path = candidate
        try:
            handle = os.fdopen(fd, "wb")
        except BaseException:
            os.close(fd)
            raise
        with handle:
            handle.write(body)
            handle.flush()
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


async def recover_clip(
    page: Page,
    *,
    project_id: str,
    media_id: str,
    out_dir: Path,
    wait_s: float = SIGNED_URL_WAIT_S,
) -> RecoveredClip:
    """Retrieve an already-generated clip by media id and write it to ``out_dir``.

    Spends no credits: the generation already happened. Raises
    :class:`WireFormatError` when the app never reports a signed URL for this media id,
    or when the bytes it serves are not the recorded asset.
    """
    validate_job_id(media_id)  # it becomes the filename below (#1004)
    workflow_id, body = await read_clip(
        page, project_id=project_id, media_id=media_id, wait_s=wait_s
    )

    out_dir.mkdir(parents=True, exist_ok=True)
    path, already_matches = _pick_recovery_path(out_dir, media_id, workflow_id, body)
    if not already_matches:
        _write_atomic(path, body)
    log.info(
        "migrated.recover_download",
        media_id=media_id,
        workflow_id=workflow_id,
        path=str(path),
        bytes=len(body),
    )
    return RecoveredClip(media_id=media_id, workflow_id=workflow_id, path=path, bytes=len(body))


def _verify(body: bytes, *, expected: int | None, media_id: str) -> None:
    """Both checks, because either alone passes on the wrong file.

    ``ftyp`` alone accepts the 360p/720p transcodes Flow also serves for this clip; a
    size match alone would accept a same-length non-MP4 body.
    """
    if body[4:8] != b"ftyp":
        raise WireFormatError(
            detail=(
                f"migrated host: the media URL for {media_id} did not return an MP4 "
                f"(ftyp magic); got {body[:4].hex()} ({len(body)} B)"
            ),
            route=_ROUTE,
        )
    if expected is not None and len(body) != expected:
        raise WireFormatError(
            detail=(
                f"migrated host: {media_id} downloaded {len(body)} B but Flow reports "
                f"{expected} B for this clip — refusing to save a partial file or a "
                "lower-resolution transcode"
            ),
            route=_ROUTE,
        )
