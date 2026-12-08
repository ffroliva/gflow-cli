"""``video upscale`` before any browser launch (#1554), shared by the CLI and MCP.

The token-free reads (the 270p GIF, the 720p original, an export Flow already holds) answer
with the profile's stored cookies, as the credits read does (spike 2026-12-08). A clip the
local catalog lacks, or holds without a workflow id or aspect, is resolved from the project's
listing first. Anything else, and any failure, leaves the browser path to run as before.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NamedTuple

from gflow_cli.api import flow_wire
from gflow_cli.api._flow_media_edit import (
    remember_listed_row,
    upscale_catalog_row,
    upscale_out_path,
)
from gflow_cli.api._flow_session import write_target
from gflow_cli.api.generation_route import Route, choose_upscale_route
from gflow_cli.api.transports.direct_http._upscale import (
    browserless_upscale,
    read_listed_row,
    upscale_source,
)
from gflow_cli.api.transports.migrated_video_upscale import DEFAULT_VIDEO_SCALE
from gflow_cli.storage import AnyPath, write_asset_async

if TYPE_CHECKING:
    from pathlib import Path

    from gflow_cli.config import Settings

#: A row the direct route accepts: asks whether the host, proxy and cap allow it at all.
_COMPLETE_ROW = {"workflow_id": "-", "aspect": "16:9"}


class BrowserlessUpscale(NamedTuple):
    """A file saved with no browser: where, and the scale exported."""

    target: AnyPath
    scale: str


async def upscale_without_browser(
    *,
    settings: Settings,
    profile_dir: Path,
    media_id: str,
    project_id: str,
    scale: str | None,
    out_path: Path,
) -> BrowserlessUpscale | None:
    """The upscale saved from token-free reads with no browser, or ``None`` for the browser
    path. ``scale=None`` (the default rule) is tried as 1080p: an export Flow already holds."""
    exported = scale or DEFAULT_VIDEO_SCALE
    direct_allowed = choose_upscale_route(
        exported,
        _COMPLETE_ROW,
        flow_host=settings.flow_host,
        proxy_configured=flow_wire.proxy_configured(),
        credit_capped=settings.max_credits is not None,
    )
    if not settings.wire_reads or direct_allowed is not Route.DIRECT:
        return None
    row = upscale_catalog_row(settings, profile_dir, media_id)
    if upscale_source(media_id, exported, row) is None:
        listed = await read_listed_row(profile_dir, project_id, media_id)
        if listed is None:
            return None
        remember_listed_row(profile_dir, media_id, listed)
        row = upscale_catalog_row(settings, profile_dir, media_id)
    source = upscale_source(media_id, exported, row)
    data = None if source is None else await browserless_upscale(profile_dir, source, project_id)
    if data is None:
        return None
    target = write_target(settings, upscale_out_path(out_path, media_id, scale, exported))
    await write_asset_async(target, data)
    return BrowserlessUpscale(target, exported)


async def browserless_upscale_result(
    settings: Settings,
    profile_dir: Path,
    media_id: str,
    project_id: str,
    scale: str | None,
    out_path: Path,
) -> dict[str, Any] | None:
    """:func:`upscale_without_browser` as the MCP tool's result (``visibility`` is None)."""
    from gflow_cli.json_output import upscale_result

    saved = await upscale_without_browser(
        settings=settings,
        profile_dir=profile_dir,
        media_id=media_id,
        project_id=project_id,
        scale=scale,
        out_path=out_path,
    )
    if saved is None:
        return None
    return upscale_result(
        media_id=media_id,
        project_id=project_id,
        scale=saved.scale,
        target=saved.target,
        route=Route.DIRECT.value,
        visibility=None,
    )
