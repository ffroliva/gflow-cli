"""Spike ($0, read-only): can the token-free video upscale reads run with no browser? (#1554)

Question
--------
``gflow video upscale`` on a catalogued clip reads the 720p original (``as29s`` + GET), the
270p GIF (``QZasKb``) and an existing export (``jwpduf`` / ``as29s`` on ``<wf>_upsampled``)
with no reCAPTCHA token, but from a session with a headless browser open, only for its
cookies (spike 2026-12-07). Two questions:

1. Do those reads answer with cookies read from the profile's own store and the shell's
   ``at``, no browser at all (as ``nzlxg`` credits and ``pGCYOe`` media trash already do)?
2. For a clip the local catalog does not hold, can the workflow id and the aspect the
   ``p0UkFb`` item needs be read from the media id and project id, with no page?

Method
------
No browser is launched. Cookies come from ``flow_wire``'s store read, ``at`` / ``f.sid`` /
``bl`` from its shell GET; each call is one ``batchexecute`` POST built with
``direct_http._gateway._post_request`` (the same request the direct transport sends), with
``source-path`` ``/`` (``flow_wire``'s) and ``/project/<id>`` (the transport's).

* ``as29s [<wf>]`` then a GET of the signed URL with no cookies: the original MP4's track size.
* ``QZasKb [null, <wf>]``: the reply's base64 string decoded, ``GIF8`` header and size.
* ``jwpduf [null, null, [[<wf>_upsampled]]]`` on a clip whose 1080p export exists, then
  ``as29s`` on the derived id and the GET: 1920x1080 or 1080x1920.
* ``Zzl0ze ["projects/<pid>", null, null, null, [1]]``: for each clip the catalog holds in that
  project, the listing's current workflow (``batchexecute.current_workflow``) against the
  catalog's, and every place in the clip's records holding a value that differs between a
  landscape and a portrait clip (the aspect candidate), and any ``*ASPECT*`` string.
* Control: ``QZasKb`` with a junk ``at`` (expected HTTP 400, as ``as29s`` / ``nzlxg``).

Credits are read with ``nzlxg`` before and after; any drop stops the spike. Nothing is
submitted; ``p0UkFb`` is never sent. Signed URLs, cookies and ``at`` are never printed.

Pre-registered readings (written before the first run)
------------------------------------------------------
R1 ``as29s`` + GET, no browser:

| Observation | Reading |
|---|---|
| 200, record with a URL; GET 200, MP4 dims | the 720p original read needs no browser |
| 401 | the stored cookies are not accepted (signed out or rotated); no browser cannot work |
| 400 | ``at`` rejected; compare with ``nzlxg`` in the same run |

R2 ``QZasKb``, no browser:

| Observation | Reading |
|---|---|
| 200, string decoding to ``GIF8`` | the 270p GIF needs no browser |
| 200 with an error frame / no string | the GIF read needs the page's session (unexplained) |
| 401 / 400 | as R1 |

R3 existing export, no browser: ``jwpduf`` status 3 (done) and ``as29s`` + GET 1920x1080 means
an existing 1080p export downloads with no browser; a stub (status 4, no media id) means no
export, which the spike does not create.

R4 ``source-path``: both values answering alike means ``flow_wire``'s ``/`` serves these
reads; only ``/project/<id>`` answering means the reads must carry the project path.

R5 ``Zzl0ze`` resolution:

| Observation | Reading |
|---|---|
| every catalogued clip's current workflow equals the catalog's | it resolves the workflow id |
| one slot value for every landscape clip, another for every portrait | aspect readable; map it |
| no such slot | the aspect is not in the listing; an uncatalogued clip keeps the menu |
| the clip absent from the first page | the listing pages; record the page token |

Added after the first run, before the second: each project held one aspect, so no slot could
split them. The second run pools clips across projects. The first run's listing showed a
model item ``[<key>, 3, [5], null, A, n]`` at ``record[5][6][1][0]`` with ``A = 2`` in a
landscape project and ``A = 1`` in a portrait one, the ``p0UkFb`` aspect slot values. Reading:
``A`` equal to the catalog's slot for every pooled clip means the listing carries the slot;
any mismatch means it does not.

Usage::

    uv run python scripts/dev/spike_upscale_browserless_reads.py --profile ffroliva \
        --catalog C:/t/catalog_copy.db
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sqlite3
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from gflow_cli.api import flow_wire  # noqa: E402
from gflow_cli.api.transports.batchexecute import (  # noqa: E402
    _is_record,  # pyright: ignore[reportPrivateUsage]
    _walk_lists,  # pyright: ignore[reportPrivateUsage]
    current_workflow,
    parse_frames,
    rpc_errors,
)
from gflow_cli.api.transports.direct_http._gateway import (  # noqa: E402
    _client,  # pyright: ignore[reportPrivateUsage]
    _post_request,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.api.transports.direct_http._parse import (  # noqa: E402
    existing_record,
    original_video_url,
)
from gflow_cli.api.transports.frame_builder import build_rpc_body  # noqa: E402
from gflow_cli.api.transports.migrated_video_upscale import mp4_track_dimensions  # noqa: E402

from _spike_common import default_out_path, resolve_profile_dir, step  # noqa: E402, isort: skip

_records: list[dict[str, Any]] = []


class CreditDropError(Exception):
    """The balance fell: the spike stops."""


def _log(tag: str, **data: Any) -> None:
    _records.append({"ts": time.strftime("%H:%M:%S"), "tag": tag, **data})
    step(tag, json.dumps(data, default=str)[:400])


def _elide(node: Any) -> Any:
    if isinstance(node, str):
        if node.startswith("https://"):
            return "<url " + node.split("/")[2] + ">"
        return node if len(node) <= 80 else f"<str {len(node)}>"
    if isinstance(node, list):
        return [_elide(x) for x in node]
    return node


def _describe(data: bytes) -> dict[str, Any]:
    if data[:4] == b"GIF8":
        w, h = int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
        return {"kind": "gif", "bytes": len(data), "dims": (w, h)}
    return {"kind": "mp4?", "bytes": len(data), "dims": mp4_track_dimensions(data)}


class Wire:
    """Browserless batchexecute: stored cookies, the shell's ``at``."""

    def __init__(self, profile_dir: Path) -> None:
        self.profile_dir = profile_dir
        self.client = _client(None)
        self.headers: dict[str, str] = {}
        self.tokens: flow_wire.Tokens | None = None

    async def open(self) -> None:
        cookies = await flow_wire._read_cookies(self.profile_dir)  # pyright: ignore[reportPrivateUsage]
        self.headers = {
            "accept-language": "en-US,en;q=0.9",
            "cookie": "; ".join(f"{n}={v}" for n, v in cookies),
        }
        if ua := flow_wire.user_agent(self.profile_dir):
            self.headers["user-agent"] = ua
        self.tokens = await flow_wire.shell_tokens(self.client, self.profile_dir, self.headers)
        _log("shell", cookies=len(cookies), at=bool(self.tokens.at))

    async def call(
        self, rpcid: str, payload: object, source: str = "/", at: str | None = None
    ) -> tuple[int, str, float]:
        assert self.tokens is not None
        body = build_rpc_body(rpcid, payload, at if at is not None else self.tokens.at)
        started = time.perf_counter()
        reply = await self.client.send(
            _post_request(rpcid, source, self.tokens, self.headers, body)
        )
        return reply.status_code, reply.text, round(time.perf_counter() - started, 2)

    async def credits(self) -> int | None:
        info = await flow_wire.read_credits(self.profile_dir)
        return getattr(info, "credits", None)


def _frame(text: str, rpcid: str) -> Any:
    return next((p for r, p in parse_frames(text) if r == rpcid), None)


def _errors(text: str, rpcid: str) -> list[Any]:
    return [(e.code, e.reasons) for e in rpc_errors(text) if e.rpcid == rpcid]


async def arm_original(wire: Wire, project: str, wf: str, label: str) -> None:
    for source in ("/", f"/project/{project}"):
        status, text, secs = await wire.call("as29s", [wf], source)
        url = original_video_url(text, wf) if status == 200 else None
        got: dict[str, Any] = {}
        if url:
            reply = await wire.client.get(url)
            got = {"get": reply.status_code, **_describe(reply.content)}
        _log(
            "R1 as29s",
            clip=label,
            source=source.split("/")[1] or "/",
            status=status,
            secs=secs,
            url=bool(url),
            errors=_errors(text, "as29s"),
            **got,
        )


async def arm_gif(wire: Wire, project: str, wf: str, label: str) -> None:
    for source in ("/", f"/project/{project}"):
        status, text, secs = await wire.call("QZasKb", [None, wf], source)
        frame = _frame(text, "QZasKb") if status == 200 else None
        got: dict[str, Any] = {}
        if isinstance(frame, list) and frame and isinstance(frame[0], str):
            got = _describe(base64.b64decode(frame[0] + "=" * (-len(frame[0]) % 4)))
        _log(
            "R2 QZasKb",
            clip=label,
            source=source.split("/")[1] or "/",
            status=status,
            secs=secs,
            reply_chars=len(text),
            errors=_errors(text, "QZasKb"),
            **got,
        )


async def arm_export(wire: Wire, project: str, wf: str, label: str) -> None:
    derived = f"{wf}_upsampled"
    status, text, secs = await wire.call("jwpduf", [None, None, [[derived]]])
    rec = existing_record(text, "jwpduf", derived)
    _log(
        "R3 jwpduf",
        clip=label,
        status=status,
        secs=secs,
        found=rec is not None,
        done=rec is not None and rec.is_done,
        frame=_elide(_frame(text, "jwpduf")),
    )
    status, text, secs = await wire.call("as29s", [derived])
    url = original_video_url(text, derived) if status == 200 else None
    got: dict[str, Any] = {}
    if url:
        reply = await wire.client.get(url)
        got = {"get": reply.status_code, **_describe(reply.content)}
    _log("R3 as29s derived", clip=label, status=status, url=bool(url), **got)


def _leaves(node: Any, path: tuple[int, ...] = ()) -> dict[tuple[int, ...], Any]:
    out: dict[tuple[int, ...], Any] = {}
    if isinstance(node, list):
        for i, child in enumerate(node):
            out |= _leaves(child, (*path, i))
    elif not (isinstance(node, str) and len(node) > 80):
        out[path] = node
    return out


_POOLED: dict[str, list[dict[tuple[int, ...], Any]]] = defaultdict(list)


async def arm_listing(wire: Wire, project: str, clips: list[dict[str, Any]]) -> None:
    status, text, secs = await wire.call("Zzl0ze", [f"projects/{project}", None, None, None, [1]])
    payload = _frame(text, "Zzl0ze")
    _log(
        "R5 Zzl0ze",
        project=project[:8],
        status=status,
        secs=secs,
        chars=len(text),
        errors=_errors(text, "Zzl0ze"),
    )
    if payload is None:
        return
    by_aspect = _POOLED  # pooled across projects: one project usually holds one aspect
    aspect_strings: set[str] = set()
    for clip in clips:
        listed = current_workflow(payload, clip["media"])
        recs = [n for n in _walk_lists(payload) if _is_record(n) and n[2] == clip["media"]]
        rec = next((r for r in recs if r[0] == listed), recs[0] if recs else None)
        _log(
            "R5 clip",
            media=clip["media"][:8],
            catalog_aspect=clip["aspect"],
            listed_wf_matches=listed == clip["wf"],
            records=len(recs),
            item=_elide(_dig(rec, 5, 6, 1, 0)) if rec is not None else None,
        )
        if rec is not None:
            by_aspect[clip["aspect"]].append(_leaves(rec))
            aspect_strings |= {
                v for v in _leaves(rec).values() if isinstance(v, str) and "ASPECT" in v.upper()
            }
    _log("R5 aspect strings", values=sorted(aspect_strings))
    land, port = by_aspect.get("landscape", []), by_aspect.get("portrait", [])
    if land and port:
        paths = set.intersection(*(set(d) for d in land + port))
        split = {
            str(p): (land[0][p], port[0][p])
            for p in sorted(paths)
            if len({d[p] for d in land}) == 1
            and len({d[p] for d in port}) == 1
            and land[0][p] != port[0][p]
        }
        _log("R5 aspect candidates", candidates=split)
    tail = payload[2:] if isinstance(payload, list) else None
    _log("R5 listing tail", tail=_elide(tail))


def _dig(node: Any, *path: int) -> Any:
    for i in path:
        if not isinstance(node, list) or i >= len(node):
            return None
        node = node[i]
    return node


def _catalog_clips(db: Path, profile: str) -> list[dict[str, Any]]:
    conn = sqlite3.connect(db)
    rows = conn.execute(
        "select flow_media_id, flow_workflow_id, flow_project_id, aspect_ratio, model "
        "from assets where profile_name=? and kind like '%video%' and flow_workflow_id is not null "
        "and status like '%SUCCESSFUL' order by created_at desc limit 120",
        (profile,),
    ).fetchall()
    return [dict(zip(("media", "wf", "project", "aspect", "model"), r, strict=True)) for r in rows]


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", required=True)
    ap.add_argument("--catalog", required=True, type=Path, help="a COPY of gflow.db")
    args = ap.parse_args()
    profile_dir = resolve_profile_dir(args.profile)
    clips = _catalog_clips(args.catalog, args.profile)
    wire = Wire(profile_dir)
    async with wire.client:
        await wire.open()
        before = await wire.credits()
        _log("credits", before=before)
        veo = [c for c in clips if (c["model"] or "").startswith("veo") or c["model"] is None]
        omni = [c for c in clips if (c["model"] or "").startswith("omni")]
        for c in veo[:1] + omni[:1]:
            await arm_original(wire, c["project"], c["wf"], f"{c['model']}/{c['aspect']}")
        for c in omni[:1] + veo[:1]:
            await arm_gif(wire, c["project"], c["wf"], f"{c['model']}/{c['aspect']}")
        status, text, _ = await wire.call("QZasKb", [None, omni[0]["wf"]], at="junk")
        _log("control junk at", status=status, errors=_errors(text, "QZasKb"))
        for c in omni[:3]:
            await arm_export(wire, c["project"], c["wf"], f"{c['model']}/{c['aspect']}")
        projects: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for c in clips:
            projects[c["project"]].append(c)
        for project, members in sorted(projects.items(), key=lambda kv: -len(kv[1]))[:8]:
            await arm_listing(wire, project, members)
        after = await wire.credits()
        _log("credits", before=before, after=after)
        if before is not None and after is not None and after < before:
            raise CreditDropError(f"{before} -> {after}")
    out = default_out_path("upscale_browserless_reads")
    out.write_text(json.dumps(_records, indent=1, default=str), encoding="utf-8")
    step("done", str(out))


if __name__ == "__main__":
    asyncio.run(main())
