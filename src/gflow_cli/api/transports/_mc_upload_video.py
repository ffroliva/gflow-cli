"""Toolbar local video upload for ``flow.google.com`` (video extend and video edit).

The same toolbar ``+ -> upload`` chooser as an image upload (:func:`toolbar_upload`), fed
the file's own path (so a clip of up to 1 GB is never loaded into memory), and observed for
Flow's
``POST /upload/v1/flow/upload/video/<uuid>`` JSON reply. Flow's one-time "rights to use
this video" dialog is never accepted for the user.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import structlog

from gflow_cli.api.transports._common import upload_marker
from gflow_cli.api.transports._mc_common import (
    UUID_RE,
    _unique_display_name,  # pyright: ignore[reportPrivateUsage]
    toolbar_upload,
)
from gflow_cli.errors import MediaUploadRejectedError

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from playwright.async_api import Page

log = structlog.get_logger(__name__)

VIDEO_UPLOAD_PATH_MARKER = "/upload/v1/flow/upload/video/"
#: Upload budget = base + size / rate. The rate is deliberately conservative (1 MiB/s),
#: so a 1 GB clip (the cap) is given ~19 minutes rather than a fixed 3 that only fits a
#: fast link.
VIDEO_UPLOAD_BASE_S = 120.0
VIDEO_UPLOAD_BYTES_PER_S = 1024 * 1024
#: The name is the sent file's stem: the user's own, or a run-unique copy's for an ``@``
#: mention, so an older clip may share it. A found clip is in no local catalog (#1917).
_IF_FOUND_CLIP = (
    "Only a clip added by this run counts; an earlier clip with the same name does not. If it "
    "is there, it is not in the local catalog, so re-running is the simple path: it uploads "
    "the clip again, and the earlier copy can be removed in Flow. If it is absent, re-run. "
    "Nothing was spent."
)
_RECONCILE_CLIP = (
    "The clip may already be in the project: check the project for a clip named in this "
    f"error. {_IF_FOUND_CLIP}"
)


def video_upload_timeout_s(size_bytes: int) -> float:
    """How long the upload of a ``size_bytes`` clip may take before it is a timeout."""
    return VIDEO_UPLOAD_BASE_S + size_bytes / VIDEO_UPLOAD_BYTES_PER_S


def _parse_upload_reply(raw: str, *, project_id: str) -> tuple[str, str] | None:
    """``(media id, workflow id)`` (``batchexecute`` coordinates) from Flow's upload JSON.

    Measured live 2026-11-24: Flow's REST upload reply names the two UUIDs opposite to
    ``batchexecute`` (``Zzl0ze`` / ``fZytfe``): REST ``media.workflowId`` is ``Zzl0ze``
    ``rec[2]``, the id in ``/project/<pid>/edit/<media_id>``. The REST ``mediaId`` must
    also be a UUID, or the reply shape has moved.
    """
    try:
        data: Any = json.loads(raw.strip())
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    data_dict = cast("dict[str, Any]", data)
    media_obj = data_dict.get("media")
    media_dict = cast("dict[str, Any]", media_obj) if isinstance(media_obj, dict) else {}
    rec0_workflow_id = data_dict.get("mediaId") or media_dict.get("name")
    rec2_media_id = media_dict.get("workflowId") or data_dict.get("workflowId")
    if (
        not isinstance(rec2_media_id, str)
        or not UUID_RE.fullmatch(rec2_media_id)
        or rec2_media_id.lower() == project_id.lower()
    ):
        return None
    if not isinstance(rec0_workflow_id, str) or not UUID_RE.fullmatch(rec0_workflow_id):
        return None
    return rec2_media_id, rec0_workflow_id


async def _read_video_reply(response: Any) -> tuple[int, str | None] | None:
    """A final reply, or ``None`` to keep waiting.

    Flow's resumable upload answers an initial 200 with an empty body, then a final 200
    carrying the JSON. An error status is final with no body.
    """
    status = int(getattr(response, "status", 0) or 0)
    if status >= 400:
        return status, ""
    if status != 200:
        return None
    try:
        raw = await response.text()
    except Exception:  # noqa: BLE001 - an unreadable chunk is not the final reply
        return None
    return (status, raw) if raw.strip().startswith("{") else None


@dataclass(frozen=True, slots=True)
class UploadedVideo:
    """A clip uploaded in this run: its ids and the name Flow lists it under."""

    media_id: str
    workflow_id: str
    #: The ``@`` picker query for the clip: Flow lists an uploaded video by file stem.
    query_name: str


async def upload_video(page: Page, project_id: str, video_path: Path) -> str:
    """Upload a validated *video_path* into *project_id*; return the clip's media id."""
    # The real path: the clip is found again by the id its upload reply names, never by
    # a display name, so it needs no run-unique copy (a copy across drives costs 1 GB).
    media_id, _ = await _upload(page, project_id, video_path)
    return media_id


@contextlib.asynccontextmanager
async def _run_unique_name(video_path: Path) -> AsyncGenerator[Path]:
    """*video_path* under a run-unique name, for a clip found again by name in the picker.

    A hard link in a private folder next to the source costs nothing and stays on the same
    volume; where the volume has no hard links, a copy there. If neither is possible (a
    read-only folder, a full disk) the file is sent under its own name, with a warning: an
    earlier upload of the same name then makes the picker ambiguous, which is refused.
    """
    tmp_dir: Path | None = None
    send = video_path
    try:  # one finally for the folder: an interrupted copy (Ctrl-C) leaves nothing behind
        try:
            tmp_dir = Path(tempfile.mkdtemp(prefix=".gflow-upload-", dir=video_path.parent))
            target = tmp_dir / _unique_display_name(video_path)
            try:
                os.link(video_path, target)
            except OSError:
                await asyncio.to_thread(shutil.copyfile, video_path, target)
            send = target
        except OSError as exc:
            log.warning("migrated.video_upload_plain_name", error=type(exc).__name__)
        yield send
    finally:
        if tmp_dir is not None:
            await asyncio.to_thread(shutil.rmtree, tmp_dir, True)


async def upload_video_for_mention(page: Page, project_id: str, video_path: Path) -> UploadedVideo:
    """Upload a validated *video_path* that the composer will ``@``-mention by name."""
    async with _run_unique_name(video_path) as send:
        media_id, workflow_id = await _upload(page, project_id, send)
    return UploadedVideo(media_id=media_id, workflow_id=workflow_id, query_name=send.stem)


async def _upload(page: Page, project_id: str, video_path: Path) -> tuple[str, str]:
    route = "flow:upload/video"
    raw = await toolbar_upload(
        page,
        str(video_path),
        is_upload_url=lambda url: VIDEO_UPLOAD_PATH_MARKER in url,
        read_reply=_read_video_reply,
        timeout_s=video_upload_timeout_s(video_path.stat().st_size),
        upload_name=video_path.stem,  # Flow lists an uploaded video by its stem
        found_hint=_IF_FOUND_CLIP,
        noun="video",
        request_name="video upload",
        reply_from="Flow video upload",
        route=route,
        timeout_hint=(
            "The request left the page and Flow did not answer in time; the link may be "
            f"slower than the budget allows. {_RECONCILE_CLIP}"
        ),
    )
    ids = _parse_upload_reply(raw or "", project_id=project_id)
    if ids is None:
        raise MediaUploadRejectedError(
            detail=(
                "migrated host: Flow video upload answered 200 without mediaId/workflowId "
                f"{upload_marker(video_path.stem)}"
            ),
            status=200,
            route=route,
            next_action="reconcile",  # Flow may have stored the clip (#1914)
            remediation_hint=(
                f"Flow answered the upload without ids gflow can bind. {_RECONCILE_CLIP}"
            ),
        )
    log.info("migrated.video_uploaded", media_id=ids[0], status=200)
    return ids
