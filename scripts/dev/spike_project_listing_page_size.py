"""Spike ($0, read-only): which ``UpteDb`` page size does a direct call get, and what does the
last page look like? Needed for project-title sync (#1799).

Same cookie + shell-token path as ``spike_project_listing_paging.py``. Only counts, slot shapes
and token lengths are printed, never a title, id, cookie or token value.

Arms:
1. Page sizes 100, 200, 500 and 1000 from the first page: rows returned and frame slot shapes.
2. Paging at size 100 from the first page to the end: per page, the rows, the next-token shape,
   and whether any id repeats an earlier page. Stops at a missing token or 50 pages.

Pre-registered readings:
- a size above 100 returns more than 100 rows on an account with more projects -> that size is
  honoured; otherwise 100 is the largest measured.
- the last page carries no string token (null, empty or absent) -> paging stops on it.

Usage:
    uv run python scripts/dev/spike_project_listing_page_size.py --profile <name>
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
    "spike_paging", Path(__file__).with_name("spike_project_listing_paging.py")
)
assert _SPEC and _SPEC.loader
_paging = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_paging)
rows_of, shape, spike1227 = _paging.rows_of, _paging.shape, _paging.spike1227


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

        for size in (100, 200, 500, 1000):
            r = await w.call("UpteDb", ["projects/*", size, None, None, None, None, [1]])
            f: Any = r["frame"]
            print(
                json.dumps(
                    {
                        "arm": 1,
                        "size": size,
                        "status": r["status"],
                        "errors": r["errors"],
                        "rows": len(rows_of(f)),
                        "frame_slots": [shape(s) for s in (f or [])],
                    }
                )
            )

        seen: set[str] = set()
        token: str | None = None
        for page in range(1, 51):
            r = await w.call("UpteDb", ["projects/*", 100, token, None, None, None, [1]])
            f = r["frame"]
            rows = rows_of(f)
            ids = [str(row[0]) for row in rows]
            repeats = sum(1 for i in ids if i in seen)
            seen.update(ids)
            nxt: Any = f[1] if isinstance(f, list) and len(f) > 1 else None
            print(
                json.dumps(
                    {
                        "arm": 2,
                        "page": page,
                        "status": r["status"],
                        "rows": len(rows),
                        "repeats": repeats,
                        "next_token": shape(nxt) if nxt is not None else "absent",
                        "frame_slots": [shape(s) for s in (f or [])],
                    }
                )
            )
            if not (isinstance(nxt, str) and nxt):
                break
            token = nxt
        print(json.dumps({"arm": 2, "total_unique": len(seen)}))


if __name__ == "__main__":
    asyncio.run(main())
