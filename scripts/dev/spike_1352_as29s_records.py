"""#1352 spike ($0, read-only): how many ``as29s`` records does an extended clip carry?

Opens the project page (``Zzl0ze`` listing: the media entry's current-workflow pointer
that ``source_record`` uses since #1346, and the workflow records under the media id),
then reads the clip through ``migrated_recover._watch_clip_route``, the same read
``gflow data download`` and ``MigratedComposer.clip_bytes`` use. Every ``as29s`` reply
seen during that load is kept, and for every record in it whose slot 2 is the media id
the script prints the workflow id, whether it carries a clip URL, Flow's reported size,
and the length the URL serves (a one-byte ranged GET, ``Content-Range`` total). It also
prints which workflow the production read picked.

Nothing is generated, extended or upscaled. Signed URLs are never printed; the raw
payloads go to the gitignored ``_spike_out/as29s_1352.json`` with URLs cut to their host.

Positive control: the listing must hold the media id with at least one record, and at
least one ``as29s`` reply must name it.

Usage:
    python scripts/dev/spike_1352_as29s_records.py --profile <name> \
        --project <uuid> [--media <uuid>]

Without ``--media`` the clip with the most workflow records in the listing is used.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from gflow_cli.api.transports import migrated_extend as mx
from gflow_cli.api.transports import migrated_recover as mr
from gflow_cli.api.transports._mc_common import LISTING_RPC, MIGRATED_PROJECT_URL
from gflow_cli.api.transports._ui_common import _is_allowed_download_host
from gflow_cli.api.transports.batchexecute import (
    _is_record,  # pyright: ignore[reportPrivateUsage]
    _walk_lists,  # pyright: ignore[reportPrivateUsage]
    current_workflow,
    generation_record,
    parse_frames,
)
from gflow_cli.api.transports.ui_automation import UiAutomationTransport
from gflow_cli.config import get_settings

OUT = Path("scripts/dev/_spike_out/as29s_1352.json")
URL = re.compile(r"https://([^/\"\\]+)[^\"\\]*")


def records_for(payload: Any, media_id: str) -> list[list[Any]]:
    """Every record-shaped list whose slot 2 is ``media_id``, depth-first."""
    return [n for n in _walk_lists(payload) if _is_record(n) and n[2] == media_id]


def busiest_media(payload: Any) -> str | None:
    counts = Counter(n[2] for n in _walk_lists(payload) if _is_record(n))
    return counts.most_common(1)[0][0] if counts else None


async def served_length(page: Any, url: str) -> str:
    if not _is_allowed_download_host(url):
        return f"not fetched (host {urlsplit(url).hostname})"
    resp = await page.request.get(url, headers={"Range": "bytes=0-0"}, max_redirects=0)
    total = (resp.headers.get("content-range") or "").rpartition("/")[2]
    return f"HTTP {resp.status}, total {total or resp.headers.get('content-length')}"


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--media")
    a = ap.parse_args()
    listings: list[Any] = []
    replies: list[Any] = []

    async def on_response(response: Any) -> None:
        url = str(response.url)
        if "batchexecute" not in url:
            return
        try:
            text = await response.text()
        except Exception:  # noqa: BLE001 - a lost body is a missed sample
            return
        for rid, payload in parse_frames(text):
            if rid == LISTING_RPC:
                listings.append(payload)
            elif rid == "as29s":
                replies.append(payload)

    transport = UiAutomationTransport()
    await transport.setup(get_settings().profile_subdir(a.profile))
    page = transport._page
    assert page is not None
    page.on("response", on_response)
    try:
        await page.goto(
            MIGRATED_PROJECT_URL.format(project_id=a.project),
            wait_until="domcontentloaded",
            timeout=60_000,
        )
        await page.wait_for_timeout(15_000)
        media = a.media or next((m for p in listings if (m := busiest_media(p))), None)
        assert media, "no record in the project listing"
        listing = next((p for p in listings if records_for(p, media)), None)
        print("media:", media, "Zzl0ze listings:", len(listings))
        if listing is not None:
            print("  listing records:", [r[0] for r in records_for(listing, media)])
            print("  media entry current workflow:", current_workflow(listing, media))
            print("  source_record:", mx.source_record(listing, media))
        replies.clear()  # only the clip route's own replies from here
        listings.clear()
        watch = await mr._watch_clip_route(
            page,
            media_id=media,
            project_id=a.project,
            wait_s=mr.SIGNED_URL_WAIT_S,
            require_url=True,
        )
        await page.wait_for_timeout(15_000)  # any later as29s on the same load
        print(
            "read_clip would pick workflow:",
            watch.found.get("workflow_id"),
            "size:",
            watch.found.get("size"),
        )
        print(
            "Zzl0ze listings on the clip route:",
            len(listings),
            "current workflow:",
            [current_workflow(p, media) for p in listings],
        )
        print("as29s replies:", len(replies))
        for i, payload in enumerate(replies):
            recs = records_for(payload, media)
            print(f"  reply {i}: {len(recs)} record(s) with the media id")
            for rec in recs:
                decoded = generation_record("as29s", rec, workflow_id=rec[0])
                length = await served_length(page, decoded.video_url) if decoded.video_url else "-"
                print(
                    f"    workflow {rec[0]} url={'yes' if decoded.video_url else 'no'} "
                    f"size={decoded.size_bytes} served={length} status={decoded.status}"
                )
    finally:
        await transport.teardown()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(URL.sub(r"https://\1/<redacted>", json.dumps(replies)), encoding="utf-8")
    print(
        "positive control (listing names media, as29s names media):",
        listing is not None,
        any(records_for(p, media) for p in replies),
    )


if __name__ == "__main__":
    asyncio.run(main())
