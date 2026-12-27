"""The agent-only composer's clip download (split from ``agent_only_composer``, #1249)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import structlog

from gflow_cli.api._engine import retryable_engine_errors
from gflow_cli.api.transports._common import get_signed_media, recoverable_clip_hint
from gflow_cli.errors import MediaDownloadError, WireFormatError
from gflow_cli.redaction import download_host

if TYPE_CHECKING:
    from playwright.async_api import Page

    from gflow_cli.api.transports.migrated_composer import ClipSaver

log = structlog.get_logger(__name__)

VIDEO_ROUTE = "agent-only:video"
#: `/asb/` clips redirect to Google's video CDN (measured: `*.googlevideo.com`).
_VIDEO_REDIRECT_HOST = "googlevideo.com"


def is_video_cdn_url(url: str) -> bool:
    """HTTPS on Google's video CDN, where a clip's redirect may end."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    return parts.scheme == "https" and (
        host == _VIDEO_REDIRECT_HOST or host.endswith(f".{_VIDEO_REDIRECT_HOST}")
    )


async def download_video(page: Page, src: str, uuid: str, save: ClipSaver) -> Path:
    """Fetch a finished clip from its tile src, prove it is an MP4, and store it by ``save``.

    The src is refused unless it is on an allowed Google host, and the response unless it
    ENDED on one: `/asb/` answers with a redirect to Google's video CDN, so redirects are
    followed here (unlike the signed-URL path), and the final host is what is checked.
    """
    from gflow_cli.api.transports.ui_automation import (  # noqa: PLC0415 - cycle
        _is_allowed_download_host,  # pyright: ignore[reportPrivateUsage]
        refused_download,
    )

    def refused(detail: str, status: int | None = None) -> WireFormatError:
        """The clip is finished and billed by now: say so, and how to get it for free."""
        return WireFormatError(
            detail=f"agent-only composer: {detail}",
            status=status,
            route=VIDEO_ROUTE,
            remediation_hint=recoverable_clip_hint(uuid),
            charged="yes",
        )

    def refused_link(url: str, detail: str) -> WireFormatError:
        return refused_download(
            url,
            detail=f"agent-only composer: {detail}",
            route=VIDEO_ROUTE,
            item="clip",
            media_id=uuid,
            charged="yes",
        )

    if not _is_allowed_download_host(src):
        raise refused_link(
            src,
            f"refusing to download a clip from {download_host(src)!r} (not an allowed Google host)",
        )
    # Typed and unchained on a lost connection: the engine's message quotes the link.
    resp = await get_signed_media(
        page,
        src,
        media_id=uuid,
        route=VIDEO_ROUTE,
        max_redirects=5,
        remediation=recoverable_clip_hint(uuid),
        retryable=False,  # the clip is billed; a re-run bills it again
    )
    if not (is_video_cdn_url(str(resp.url)) or _is_allowed_download_host(str(resp.url))):
        raise refused_link(
            str(resp.url), f"clip download was redirected to {download_host(str(resp.url))!r}"
        )
    if resp.status >= 300:
        raise refused(f"clip download answered HTTP {resp.status}", resp.status)
    try:
        body = await resp.body()
    except retryable_engine_errors() as exc:
        raise MediaDownloadError(
            media_id=uuid,
            detail=f"the connection was lost while reading clip {uuid} ({type(exc).__name__})",
            remediation_hint=recoverable_clip_hint(uuid),
            route=VIDEO_ROUTE,
            retryable=False,
        ) from None  # the engine's message quotes the signed link
    if body[4:8] != b"ftyp":
        raise refused(f"the finished clip did not download as an MP4 ({len(body)} B)")
    path = await save(uuid, body)
    log.info("migrated.agent_only.video_downloaded", path=str(path), bytes=len(body))
    return path
