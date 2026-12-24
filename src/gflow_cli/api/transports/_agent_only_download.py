"""The agent-only composer's clip download (split from ``agent_only_composer``, #1249)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import structlog

from gflow_cli.api.transports._common import get_signed_media, recoverable_clip_hint
from gflow_cli.errors import WireFormatError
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
    )

    if not _is_allowed_download_host(src):
        raise WireFormatError(
            detail=(
                f"agent-only composer: refusing to download a clip from "
                f"{download_host(src)!r} (not an allowed Google host)"
            ),
            route=VIDEO_ROUTE,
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
        raise WireFormatError(
            detail=(
                f"agent-only composer: clip download was redirected to "
                f"{download_host(str(resp.url))!r}"
            ),
            route=VIDEO_ROUTE,
        )
    if resp.status >= 300:
        raise WireFormatError(
            detail=f"agent-only composer: clip download answered HTTP {resp.status}",
            status=resp.status,
            route=VIDEO_ROUTE,
        )
    body = await resp.body()
    if body[4:8] != b"ftyp":
        raise WireFormatError(
            detail=(
                f"agent-only composer: the finished clip did not download as an MP4 ({len(body)} B)"
            ),
            route=VIDEO_ROUTE,
        )
    path = await save(uuid, body)
    log.info("migrated.agent_only.video_downloaded", path=str(path), bytes=len(body))
    return path
