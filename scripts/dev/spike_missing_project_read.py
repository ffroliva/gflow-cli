"""Spike ($0, read-only): which browser-free read tells an owned project from one Flow will
not open (#1864)?

Direct generation (v0.108.0) never loads ``/project/<id>``, so the page-side
``/404?reason=project`` check (#974) does not run. This measures two project reads the
project page itself sends (``docs/superpowers/spikes/2026-11-10-rpc-map-ui-actions.md``):

- ``ngNC2`` ``["tools/PINHOLE/projects/<id>"]`` -> ``[<id>, [<title>, ...]]`` (project read)
- ``Zzl0ze`` ``["projects/<id>", null, null, null, [1]]`` (project contents)

for three ids: a project the account owns (the first ``UpteDb`` row), the all-zero id, and a
fresh random UUID. Only status, RPC error codes, frame shape, whether the frame names the
requested id, and latency are printed, never a title, id, cookie or token value.

Pre-registered readings:
- owned id -> HTTP 200 and a frame naming the id, on both RPCs (positive control; if it
  fails, the run is unmeasured).
- missing id -> a distinct answer (an in-band RPC code, e.g. 5 NOT_FOUND or 7
  PERMISSION_DENIED, or a null frame) that the owned id never gives -> usable as a check.
- missing id answered like the owned id -> the RPC cannot tell them apart.
- ``--fresh``: a project created (``jHPbke``) right before the read answers like the owned
  id -> a project gflow creates in the same run is never refused.

Usage:
    uv run python scripts/dev/spike_missing_project_read.py --profile <name>
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import time
import uuid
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

_ZERO = "00000000-0000-0000-0000-000000000000"


def _names(frame: Any, pid: str) -> bool:
    return pid in json.dumps(frame)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("--fresh", action="store_true", help="also read a project created just now")
    a = ap.parse_args()
    profile_dir = get_settings().profile_subdir(a.profile)
    ua = fw.user_agent(profile_dir)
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
        tokens = await fw.shell_tokens(client, profile_dir, headers)
        w = spike1227.Wire(client, tokens, headers)
        listing = await w.call("UpteDb", ["projects/*", 5, None, None, None, None, [1]])
        rows = rows_of(listing["frame"])
        assert rows, "no owned project to use as the positive control"
        ids = {"owned": str(rows[0][0]), "all_zero": _ZERO, "random": str(uuid.uuid4())}
        if a.fresh:  # leaves one empty project behind
            created = await fw.direct_create_project(profile_dir, "spike 1864 fresh")
            ids = {"fresh_immediately": created.project_id, **ids}
        for label, pid in ids.items():
            for rpc, payload in (
                ("ngNC2", [f"tools/PINHOLE/projects/{pid}"]),
                ("Zzl0ze", [f"projects/{pid}", None, None, None, [1]]),
            ):
                started = time.perf_counter()
                r = await w.call(rpc, payload)
                print(
                    json.dumps(
                        {
                            "id": label,
                            "rpc": rpc,
                            "status": r["status"],
                            "errors": r["errors"],
                            "frame": shape(r["frame"]),
                            "names_id": _names(r["frame"], pid),
                            "ms": round((time.perf_counter() - started) * 1000),
                        }
                    )
                )


if __name__ == "__main__":
    asyncio.run(main())
