"""``video upscale`` before any browser launch (#1554), shared by the CLI and MCP.

The token-free reads (the 270p GIF, the 720p original, an export Flow already holds) answer
with the profile's stored cookies, as the credits read does (spike 2026-12-08). The project's
listing is read first. It wins where it names another workflow than the local catalog (a clip
the catalog lacks, or holds from before an extension, #1900), and fills a catalogued clip's
missing aspect; a clip resolved from it keeps the download menu at 4K. Below 4K an unreadable
listing leaves the catalog row; at 4K, which spends credits, a row the listing did not confirm
(the read off, failed, or naming no routable record) keeps the download menu. When a matching
workflow lacks a usable aspect, finish an existing 720p or 1080p export here. Only a new
export should go to the menu.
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
from gflow_cli.api.generation_route import (
    UNCONFIRMED,
    catalog_workflow_id,
    direct_upscale_allowed,
    upscale_aspect_slot,
)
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
    if not direct or not direct_upscale_allowed(
        exported,
        flow_host=settings.flow_host,
        proxy_configured=flow_wire.proxy_configured(),
        credit_capped=settings.max_credits is not None,
    ):
        return None
    row = upscale_catalog_row(settings, profile_dir, media_id)
    if upscale_source(media_id, exported, row) is None and exported == "4k":
        return None  # a listing-resolved clip keeps the menu at 4K: no read needed
    # Read even for a catalogued clip: an extension in Flow since leaves the catalog's
    # workflow stale, and the listing names the current one (#1900). A row whose workflow
    # and aspect it confirms is kept (4K stays direct); otherwise the listed row wins.
    listed = None
    if settings.wire_reads:
        listed = await read_listed_row(profile_dir, project_id, media_id)
    same_workflow = listed is not None and listed["workflow_id"] == catalog_workflow_id(row)
    unconfirmed = None
    if same_workflow and upscale_aspect_slot(listed) is None:
        # The workflow agrees, the aspect is unconfirmed: the row serves the free reads only.
        unconfirmed, listed = listed, None
    if listed is None and exported == "4k":  # billed: never on an unconfirmed row
        remember_listed_row(profile_dir, media_id, {"source": UNCONFIRMED})
        return None
    if not settings.wire_reads:
        return None
    confirmed = same_workflow and upscale_aspect_slot(listed) == upscale_aspect_slot(row)
    if listed is not None and not confirmed:
        remember_listed_row(profile_dir, media_id, listed)
        row = listed
    source = upscale_source(media_id, exported, row)
    data = (
        None
        if source is None
        else await browserless_upscale(
            profile_dir, source, project_id, poll_existing=unconfirmed is not None
        )
    )
    if data is None:
        if unconfirmed is not None and exported != "270p":  # the export request sends the aspect
            remember_listed_row(profile_dir, media_id, unconfirmed)  # unroutable: the menu
        return None
    target = write_target(settings, upscale_out_path(out_path, media_id, scale, exported))
    await write_asset_async(target, data, charged="no", next_action="fix_input")  # 0 credits
    return BrowserlessUpscale(target, exported)
