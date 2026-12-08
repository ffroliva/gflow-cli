"""``video upscale`` before any browser launch (#1554), shared by the CLI and MCP.

The token-free reads (the 270p GIF, the 720p original, an export Flow already holds) answer
with the profile's stored cookies, as the credits read does (spike 2026-12-08). The project's
listing is read first and wins where it names another workflow than the local catalog (a clip
the catalog lacks, holds incompletely, or holds from before an extension, #1900); such a clip
keeps the download menu at 4K. An unreadable listing leaves the catalog row. Anything else,
and any failure of these reads (a throttle included), leaves the browser path to run as before.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from gflow_cli.api import flow_wire
from gflow_cli.api._flow_media_edit import (
    remember_listed_row,
    upscale_catalog_row,
    upscale_out_path,
)
from gflow_cli.api._flow_session import write_target
from gflow_cli.api.generation_route import catalog_workflow_id, direct_upscale_allowed
from gflow_cli.api.transports import resolve_transport_name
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


class BrowserlessUpscale(NamedTuple):
    """A file saved with no browser: where, and the scale exported."""

    target: AnyPath
    scale: str


async def upscale_without_browser(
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
    direct = resolve_transport_name() == "direct_http"  # ui_automation: the kill switch
    if (
        not direct
        or not settings.wire_reads
        or not direct_upscale_allowed(
            exported,
            flow_host=settings.flow_host,
            proxy_configured=flow_wire.proxy_configured(),
            credit_capped=settings.max_credits is not None,
        )
    ):
        return None
    row = upscale_catalog_row(settings, profile_dir, media_id)
    if upscale_source(media_id, exported, row) is None and exported == "4k":
        return None  # a listing-resolved clip keeps the menu at 4K: no read needed
    # Read even for a catalogued clip: an extension in Flow since leaves the catalog's
    # workflow stale, and the listing names the current one (#1900). A row it confirms is
    # kept (4K stays direct), unless the row lacks a value the route needs.
    listed = await read_listed_row(profile_dir, project_id, media_id)
    stale = listed is not None and listed["workflow_id"] != catalog_workflow_id(row)
    if listed is not None and (stale or upscale_source(media_id, exported, row) is None):
        remember_listed_row(profile_dir, media_id, listed)
        row = upscale_catalog_row(settings, profile_dir, media_id)
    source = upscale_source(media_id, exported, row)
    data = None if source is None else await browserless_upscale(profile_dir, source, project_id)
    if data is None:
        return None
    target = write_target(settings, upscale_out_path(out_path, media_id, scale, exported))
    await write_asset_async(target, data, charged="no", next_action="fix_input")  # 0 credits
    return BrowserlessUpscale(target, exported)
