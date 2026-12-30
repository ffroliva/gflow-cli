"""#1929. Compare successful catalogue clips with one project listing.

    uv run python scripts/dev/spike_project_listing_size.py --profile NAME --project UUID

One browser-free read, zero credits. No export, continuation or catalogue write.
Record the control set before the read. A later frame naming a missing clip would
indicate a frame-selection problem. An omission or token alone cannot establish
pagination. The catalogue cannot establish the current number of items on Flow.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from gflow_cli.api import flow_wire
from gflow_cli.api.transports._mc_common import LISTING_RPC
from gflow_cli.api.transports.batchexecute import parse_frames, rpc_errors
from gflow_cli.api.transports.direct_http._upscale import UNROUTABLE, listed_source_row
from gflow_cli.api.video import is_media_uuid
from gflow_cli.config import get_settings
from gflow_cli.data.store import DataStore
from gflow_cli.profile_store import is_valid_profile_name
from gflow_cli.services.catalog_sync import _has_pagination_marker, parse_project_contents


def summarize(frames: list[Any], clips: dict[str, str]) -> dict[str, Any]:
    """Compare the upscale route's first frame with later frames from the same reply."""
    if not frames or not clips:
        raise ValueError("a listing and at least one control clip are required")
    listings = [parse_project_contents(frame) for frame in frames]
    first = listings[0]
    rows = {key: listed_source_row(frames[0], key) for key in clips}
    active = {key for key, row in rows.items() if row and key not in first.archived}
    matches = {key for key, row in rows.items() if row and row["workflow_id"] == clips[key]}
    return {
        "frames": [
            {
                "items": len(frame[1] or []),
                "media": len(frame[2] or []),
                "marker": any(isinstance(slot, str) for slot in frame)
                or _has_pagination_marker(frame),
                "complete": listing.complete,
                "dropped": listing.dropped,
            }
            for frame, listing in zip(frames, listings, strict=True)
        ],
        "controls": len(clips),
        "first_active": len(active),
        "oldest_active": next(iter(clips)) in active,
        "newest_active": next(reversed(clips)) in active,
        "matching_workflows": len(matches),
        "routable": sum(row["source"] == "listing" for row in rows.values() if row),
        "confirmed_unroutable": sum(
            row["source"] == UNROUTABLE
            for key, row in rows.items()
            if row and key in active and key in matches
        ),
        "only_in_later_frames": sum(
            any(listed_source_row(frame, key) for frame in frames[1:])
            for key, row in rows.items()
            if row is None
        ),
    }


async def inspect_listing(profile_dir: Path, project: str, clips: dict[str, str]) -> dict[str, Any]:
    if not is_media_uuid(project) or not clips:
        raise ValueError("expected a project UUID with known clips")
    reply = await flow_wire.read_text(
        profile_dir, LISTING_RPC, [f"projects/{project}", None, None, None, [1]]
    )
    if rpc_errors(reply):
        raise ValueError("Flow returned an error frame")
    return summarize([f for rpc, f in parse_frames(reply) if rpc == LISTING_RPC], clips)


def main() -> int:
    from gflow_cli.config import LogFormat, LogLevel
    from gflow_cli.observability import configure_logging

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--project", required=True)
    args = parser.parse_args()
    if not is_valid_profile_name(args.profile) or not is_media_uuid(args.project):
        parser.error("expected a profile name and project UUID")
    try:
        configure_logging(LogFormat.JSON, LogLevel.ERROR)
        cfg = get_settings()
        if cfg.flow_host == "labs.google":
            parser.error("this probe reads only flow.google.com")
        folder = cfg.profile_subdir(args.profile)
        if not folder.is_dir() or not cfg.wire_reads or flow_wire.proxy_configured():
            parser.error("a saved profile with direct reads and no proxy is required")
        with DataStore.open_readonly(cfg.resolved_db_path()) as db:
            clips = dict(
                db.conn.execute(
                    """SELECT flow_media_id, flow_workflow_id FROM assets
                   WHERE profile_name=? AND flow_project_id=? AND kind='video'
                   AND status='MEDIA_GENERATION_STATUS_SUCCESSFUL'
                   AND flow_workflow_id IS NOT NULL AND out_of_sync_at IS NULL
                   ORDER BY created_at, flow_media_id""",
                    (args.profile, args.project),
                )
            )
        if not clips:
            parser.error("no successful video controls in the local catalogue")
        report = asyncio.run(inspect_listing(folder, args.project, clips))
    except Exception as exc:  # noqa: BLE001 - print no identifiers, paths or response text
        print(f"Listing unavailable ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
