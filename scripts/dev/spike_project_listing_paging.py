"""Spike ($0, read-only): how does ``UpteDb`` page past 21 projects, and what does ``ngNC2``
return for a title? Needed for project-title sync (#1229 Phase 2).

No browser, no write: the same cookie + shell-token path as ``flow_wire`` (via the #1227
spike's ``Wire`` helper). Only shapes, counts and 8-char id prefixes are printed, never a
title, cookie or token value.

Arms:
1. ``UpteDb`` with the app's own argument ``["projects/*", 21, null, null, null, null, [1]]``:
   print the frame's top-level shape (length and type of each slot) and the row count.
2. The same with a page size of 100: does the server honour a larger page?
3. If arm 1's frame carries a string slot other than the rows (a page token), resend with that
   token in slot 2 (the null after the page size) and report the row count and overlap.
4. ``ngNC2`` on the first listed project: frame shape and whether slot [1][0] is a string.

Pre-registered readings:
- arm 2 returns more than 21 rows -> a single larger page covers a sync (no paging needed up to N).
- arm 2 returns 21 and arm 1 has a string token that arm 3 accepts with new, non-overlapping
  rows -> page with the token in slot 2.
- arm 1 returns fewer than 21 rows and no token -> the account has fewer projects than a page:
  paging is unmeasured on this profile (no conclusion about paging).
- any error frame or non-200 -> refused; record it.

Usage:
    uv run python scripts/dev/spike_project_listing_paging.py --profile denon82
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from typing import Any

import httpx

from gflow_cli.api import flow_wire as fw
from gflow_cli.config import get_settings

_SPEC = importlib.util.spec_from_file_location(
    "spike1227", Path(__file__).with_name("spike_direct_writes_1227.py")
)
assert _SPEC and _SPEC.loader
spike1227 = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(spike1227)


def shape(value: Any) -> Any:
    if isinstance(value, list):
        return f"list[{len(value)}]"
    if isinstance(value, str):
        return f"str[{len(value)}]"
    return type(value).__name__


def rows_of(frame: Any) -> list[Any]:
    if not isinstance(frame, list) or not frame or not isinstance(frame[0], list):
        return []
    return [r for r in frame[0] if isinstance(r, list)]


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    a = ap.parse_args()
    profile_dir = get_settings().profile_subdir(a.profile)
    ua = fw._user_agent(profile_dir)  # noqa: SLF001
    cookies = fw.read_cookies_for(profile_dir)
    assert ua and cookies, "no UA or cookies for this profile"
    headers = {
        "user-agent": ua,
        "accept-language": "en-US,en;q=0.9",
        "cookie": "; ".join(f"{n}={v}" for n, v in cookies),
    }
    async with httpx.AsyncClient(
        follow_redirects=False,
        trust_env=False,
        timeout=httpx.Timeout(60, connect=5),
        cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
    ) as client:
        tokens = await fw._shell_tokens(client, profile_dir, headers)  # noqa: SLF001
        w = spike1227.Wire(client, tokens, headers)

        r1 = await w.call("UpteDb", ["projects/*", 21, None, None, None, None, [1]])
        f1 = r1["frame"]
        rows1 = rows_of(f1)
        print(
            json.dumps(
                {
                    "arm": 1,
                    "status": r1["status"],
                    "errors": r1["errors"],
                    "frame_slots": [shape(s) for s in (f1 or [])],
                    "rows": len(rows1),
                    "row0_slots": [shape(s) for s in (rows1[0] if rows1 else [])],
                }
            )
        )

        r2 = await w.call("UpteDb", ["projects/*", 100, None, None, None, None, [1]])
        rows2 = rows_of(r2["frame"])
        print(
            json.dumps(
                {"arm": 2, "status": r2["status"], "errors": r2["errors"], "rows": len(rows2)}
            )
        )

        token = next((s for s in (f1 or [])[1:] if isinstance(s, str) and s), None)
        if token:
            r3 = await w.call("UpteDb", ["projects/*", 21, token, None, None, None, [1]])
            rows3 = rows_of(r3["frame"])
            ids1 = {r[0] for r in rows1}
            overlap = sum(1 for r in rows3 if r[0] in ids1)
            print(
                json.dumps(
                    {
                        "arm": 3,
                        "status": r3["status"],
                        "errors": r3["errors"],
                        "rows": len(rows3),
                        "overlap_with_page1": overlap,
                        "token_len": len(token),
                    }
                )
            )
        else:
            print(json.dumps({"arm": 3, "skipped": "no string token slot in arm 1 frame"}))

        if rows1:
            pid = rows1[0][0]
            r4, title = await spike1227.title_of(w, pid)
            print(
                json.dumps(
                    {
                        "arm": 4,
                        "project": str(pid)[:8],
                        "status": r4["status"],
                        "frame_slots": [shape(s) for s in (r4["frame"] or [])],
                        "title_is_str": isinstance(title, str),
                    }
                )
            )


if __name__ == "__main__":
    asyncio.run(main())
