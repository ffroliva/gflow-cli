"""Spike: can every ``gflow video upscale`` scale go over direct HTTP? (#1554)

Question
--------
The direct 1080p export (``p0UkFb`` + ``veo_3_1_upsampler_1080p``, spike 2026-11-27) is the
only scale that skips the download menu, and only for an Omni 1.2 Flash 4 s 16:9 clip
(``generation_route._measured_upscale_source``). Which RPC and payload does each scale send
through the menu, and does a direct replay of that request work?

Phases
------
``--phase a`` drives the download menu through gflow's own transport
(``migrated_video_upscale.upscale_video_migrated``) with a recorder on the page: every POST
(rpcid, ``f.req`` with long strings elided), every batchexecute reply (skeleton), every other
response that carries media (host + path, never the query), the reCAPTCHA actions minted,
and the exported bytes (MP4 track size or GIF header). The 0-credit arms (720p, 1080p, the
270p GIF) are let through. The 4K arm (``--with-4k``) installs a route handler that aborts,
**as its first statement**, every POST that is not a read seen in an earlier arm or whose
body names an upsampler key or ``4k``: a 4K submit never reaches Flow. If the 4K item is
disabled the arm records that and clicks nothing.

``--phase b`` replays each captured shape ONCE with ``httpx`` through the ``direct_http``
session helpers, on a different clip of the same shape (the menu arm already created its
own export record), after a control: the derived export record must read as absent (the
``jwpduf`` stub, status 4 and no media id) or the arm submits nothing. The output is read
with ``as29s`` and downloaded; its size is checked. The 720p original arm sends only
``as29s`` and a GET.

Credits are read with ``nzlxg`` before and after every arm; **any drop stops the spike**.
Nothing is ever resent.

Cost: 0 credits expected (720p, 1080p and the 270p GIF measured 0 credits, spikes
2026-11-27 and 2026-11-29). 4K bills about 50 credits and is never sent.

Pre-registered readings (written before the first run)
------------------------------------------------------
H1 720p "Upscaled" of an Omni 1.2 Flash clip (360p original):

| Observation | Reading |
|---|---|
| ``p0UkFb``, ``item[31] = "omni_upsampler_360p"`` | the 1080p RPC with another key |
| ``p0UkFb`` with another key | record the key; same RPC |
| no ``p0UkFb``, another rpcid | record it; a second RPC family |
| only ``as29s`` + GET | the render already existed; nothing about the submit |

H2 270p GIF:

| Observation | Reading |
|---|---|
| ``QZasKb``, then a GIF response from Flow | server-side render: direct is possible |
| source MP4 GET, no GIF response, GIF blob | client-side encode: direct needs a local encoder |
| ``QZasKb``, GIF only as a page blob | ``QZasKb`` is a side call; the GIF is client-side |

Added after phase A, before phase B ran: phase A showed ``QZasKb [null, workflow_id]``
answering one long string. Phase B sends it once, direct, with no reCAPTCHA token:

| Observation | Reading |
|---|---|
| reply decodes (base64) to ``GIF89a`` bytes | the GIF is a page-free server read |
| an error frame or no string | the GIF needs the page (unmeasured why) |

H3 4K: ``p0UkFb`` with ``veo_3_1_upsampler_4k`` (aborted) confirms one RPC family; a
disabled item or a dialog before any POST leaves the key **unmeasured** on this account.

H4 1080p on other shapes, direct ``p0UkFb`` with ``veo_3_1_upsampler_1080p``:

| Observation | Reading |
|---|---|
| record ``_upsampled`` done, track 1920x1080 / 1080x1920 | the shape is direct-capable |
| HTTP 200 with Flow's error frame, nothing created | Flow refuses that shape (exit 22 path) |
| accepted, render fails (``jwpduf`` status 7) | Flow accepts and cannot render; exit 22 path |
| any credit drop | stop; the shape bills |

H5 720p "Original": ``as29s [workflow_id]`` then a GET of ``flow-content.google/video/<id>``
gives an MP4 whose track matches the menu's original size: the original needs no browser.

One run per arm: N = 1. A pass is "observed once", a refusal is "refused once"; neither is
a rate.

Usage::

    uv run python scripts/dev/spike_direct_video_upscale_scales.py --phase a [--with-4k]
    uv run python scripts/dev/spike_direct_video_upscale_scales.py --phase b \\
        --from-capture scripts/dev/_spike_out/spike_upscale_scales_a_<ts>.jsonl
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import copy
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx  # noqa: E402

from gflow_cli.api.transports.batchexecute import parse_frames  # noqa: E402
from gflow_cli.api.transports.migrated_video_upscale import (  # noqa: E402
    mp4_track_dimensions,
    upscale_video_migrated,
)

from _spike_common import build_client, default_out_path, resolve_profile_dir, step  # noqa: E402, isort: skip
from spike_direct_video import (  # noqa: E402, isort: skip
    _ACTION_HOOK,
    Wire,
    _ctx,
    _find_wf,
    _poll,
    _skeleton,
    _summarise,
    _video_url,
)

_ORIGIN = "https://flow.google.com"
_OUT_DIR = Path(__file__).resolve().parent / "_spike_out"
_records: list[dict[str, Any]] = []
_OUT: Path | None = None
_EXPORTS = ("p0UkFb", "QZasKb")
_MEDIA_HOSTS = ("flow-content.google", "lh3.googleusercontent.com", "storage.googleapis.com")


class CreditDropError(Exception):
    """The balance fell during an arm: the spike stops."""


def _log(tag: str, **data: Any) -> None:
    rec = {"ts": time.strftime("%H:%M:%S"), "tag": tag, **data}
    _records.append(rec)
    if _OUT is not None:
        with _OUT.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")
    step(tag, json.dumps(data, default=str)[:500])


def _elide(node: Any) -> Any:
    """Long strings (the reCAPTCHA token, signed URLs) cut to their length."""
    if isinstance(node, str):
        return node if len(node) <= 200 else f"<str {len(node)}>"
    if isinstance(node, list):
        return [_elide(x) for x in node]
    return node


def _rpcid(url: str) -> str:
    return (parse_qs(urlsplit(url).query).get("rpcids") or [""])[0]


def _frames(post_data: str) -> list[dict[str, Any]]:
    """Every call in a batchexecute ``f.req``, payload decoded, long strings elided."""
    raw = parse_qs(post_data).get("f.req", [""])[0]
    try:
        calls = (json.loads(raw) or [[]])[0]
    except (ValueError, TypeError, IndexError):
        return [{"undecoded": post_data[:200]}]
    out = []
    for call in calls:
        try:
            payload = json.loads(call[1]) if call[1] else None
        except ValueError:
            payload = call[1]
        out.append({"rpcid": call[0], "payload": _elide(payload)})
    return out


def _describe(data: bytes) -> dict[str, Any]:
    if data[:4] == b"GIF8":
        w, h = int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
        return {"kind": "gif", "bytes": len(data), "dims": (w, h)}
    if data[4:8] == b"ftyp":
        return {"kind": "mp4", "bytes": len(data), "dims": mp4_track_dimensions(data)}
    return {"kind": "other", "bytes": len(data), "head": data[:8].hex()}


async def _balance(wire: Wire, project_id: str, arm: str, before: int | None) -> int | None:
    now = await wire.credits(project_id)
    _log("credits", arm=arm, before=before, now=now)
    if before is not None and now is not None and now < before:
        raise CreditDropError(f"{arm}: {before} -> {now}")
    return now


# -- phase A: the menu, recorded -----------------------------------------------------------


class Recorder:
    """Every POST and every media response on the page while an arm runs."""

    def __init__(self, page: Any) -> None:
        self.page = page
        self.posts: list[dict[str, Any]] = []
        self.replies: list[dict[str, Any]] = []
        self.media: list[dict[str, Any]] = []
        self._tasks: list[asyncio.Task[None]] = []

    def on_request(self, req: Any) -> None:
        if req.method != "POST":
            return
        data = (req.post_data_buffer or b"").decode("utf-8", errors="replace")
        u = urlsplit(req.url)
        entry: dict[str, Any] = {"t": round(time.monotonic(), 2), "host": u.hostname}
        if "batchexecute" in u.path:
            entry |= {"rpcids": _rpcid(req.url), "frames": _frames(data)}
            sp = parse_qs(u.query).get("source-path")
            entry["source_path"] = sp[0] if sp else None
        else:
            entry |= {"path": u.path, "bytes": len(data)}
        self.posts.append(entry)

    def on_response(self, resp: Any) -> None:
        u = urlsplit(resp.url)
        if "batchexecute" in u.path:
            self._tasks.append(asyncio.ensure_future(self._reply(resp)))
            return
        ctype = (resp.headers.get("content-type") or "").lower()
        if u.hostname in _MEDIA_HOSTS or ctype.startswith(("video/", "image/gif")):
            self.media.append(
                {
                    "t": round(time.monotonic(), 2),
                    "method": resp.request.method,
                    "host": u.hostname,
                    "path": u.path[:120],
                    "status": resp.status,
                    "ctype": ctype,
                    "len": resp.headers.get("content-length"),
                    "rtype": resp.request.resource_type,
                }
            )

    async def _reply(self, resp: Any) -> None:
        rid = _rpcid(resp.url)
        try:
            text = await resp.text()
        except Exception as exc:  # noqa: BLE001 - an evicted body is itself a finding
            self.replies.append({"rpcids": rid, "status": resp.status, "error": repr(exc)})
            return
        frames = [(r, _skeleton(d)) for r, d in parse_frames(text) if r in rid.split(",")]
        self.replies.append(
            {
                "t": round(time.monotonic(), 2),
                "rpcids": rid,
                "status": resp.status,
                "frames": frames,
            }
        )

    async def drain(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)


def _guard_4k(allowed_reads: set[str], aborted: list[dict[str, Any]]) -> Any:
    """Route handler: abort, FIRST, every POST that is not a known read or names an upscale."""

    async def on_route(route: Any) -> None:
        r = route.request
        if r.method == "POST":
            data = (r.post_data_buffer or b"").decode("utf-8", errors="replace")
            rid = _rpcid(r.url)
            low = data.lower()
            if (
                not rid
                or rid in _EXPORTS
                or any(x not in allowed_reads for x in rid.split(","))
                or "upsampler" in low
                or "4k" in low
            ):
                await route.abort()  # first: nothing may stand between a submit and its abort
                aborted.append(
                    {
                        "rpcids": rid,
                        "host": urlsplit(r.url).hostname,
                        "frames": _frames(data) if rid else None,
                    }
                )
                return
        await route.fallback()

    return on_route


async def _menu_items(page: Any) -> list[dict[str, Any]]:
    return await page.evaluate(
        """() => [...document.querySelectorAll('[role="menuitem"]')].map(b => ({
            text: (b.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 80),
            disabled: b.disabled || b.getAttribute('aria-disabled') === 'true'}))"""
    )


async def phase_a(
    client: Any, profile_dir: Path, arms: list[dict[str, Any]], with_4k: bool
) -> None:
    page = client._page  # noqa: SLF001 - spike-only
    await page.add_init_script(_ACTION_HOOK)
    allowed_reads: set[str] = set()
    for arm in arms:
        if arm["scale"] == "4k" and not with_4k:
            continue
        name, project, media = arm["name"], arm["project"], arm["media"]
        await page.goto(f"{_ORIGIN}/project/{project}", wait_until="domcontentloaded")
        wire = Wire(page, profile_dir)
        await wire.open()
        before = await _balance(wire, project, f"{name}:before", None)
        rec = Recorder(page)
        aborted: list[dict[str, Any]] = []
        guard = _guard_4k(allowed_reads, aborted) if arm["scale"] == "4k" else None
        if guard is not None:
            await page.route("**/*", guard)  # installed before the menu is even opened
        page.on("request", rec.on_request)
        page.on("response", rec.on_response)
        t0 = time.monotonic()
        outcome: dict[str, Any]
        try:
            data = await asyncio.wait_for(
                upscale_video_migrated(
                    page,
                    project_id=project,
                    media_id=media,
                    scale=arm["scale"],
                    max_credits=10**6 if arm["scale"] == "4k" else None,
                    timeout_s=90 if arm["scale"] == "4k" else None,
                ),
                timeout=420,
            )
            outcome = {"result": "bytes", **_describe(data)}
            (_OUT_DIR / f"upscale_scales_{name}.bin").write_bytes(data)
        except Exception as exc:  # noqa: BLE001 - the failure class is the observation
            outcome = {"result": "error", "class": type(exc).__name__, "detail": str(exc)[:400]}
        finally:
            page.remove_listener("request", rec.on_request)
            page.remove_listener("response", rec.on_response)
            if guard is not None:
                await page.unroute("**/*", guard)
            await rec.drain()
        with contextlib.suppress(Exception):
            outcome["menu_items"] = await _menu_items(page)
        actions = await page.evaluate("() => window.__gflowActions || null")
        _log(
            f"a_{name}",
            clip=arm,
            s=round(time.monotonic() - t0, 1),
            outcome=outcome,
            recaptcha_actions=actions,
            posts=rec.posts,
            replies=rec.replies,
            media=rec.media,
            aborted=aborted,
        )
        if arm["scale"] != "4k":
            for p in rec.posts:
                body = json.dumps(p.get("frames"))
                for rid in (p.get("rpcids") or "").split(","):
                    if rid and rid not in _EXPORTS and "upsampler" not in body.lower():
                        allowed_reads.add(rid)
        await wire.open()
        await _balance(wire, project, f"{name}:after", before)
        await wire.hx.aclose()


# -- phase B: direct replays --------------------------------------------------------------


def _captured_item(capture: Path, arm: str) -> tuple[list[Any], str | None] | None:
    """The ``p0UkFb`` item phase A recorded for ``arm``, and the export record's suffix."""
    for line in capture.read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        if rec["tag"] != f"a_{arm}":
            continue
        for p in rec["posts"]:
            for f in p.get("frames") or []:
                if f["rpcid"] == "p0UkFb":
                    suffix = None
                    for r in rec["replies"]:
                        m = re.search(r"(?<=[0-9a-f]{12})_[0-9a-z_]+", json.dumps(r.get("frames")))
                        if "p0UkFb" in r["rpcids"] and m:
                            suffix = m.group(0)
                    return f["payload"][0][0], suffix
    return None


def _item(
    template: list[Any] | None, wf: str, media: str, aspect: int, key: str | None
) -> list[Any]:
    item: list[Any] = copy.deepcopy(template) if template else [None] * 32
    if template is None:
        item[6] = 2
    item[0] = [None, wf]
    item[2] = aspect
    item[4] = [None, media, None, None, str(uuid.uuid4()).upper()]
    if key:
        item[31] = key
    return item


async def _download(wire: Wire, project: str, wf: str, name: str) -> dict[str, Any]:
    status, text, ms = await wire.rpc("as29s", [wf], project)
    rec = None
    for rid, data in parse_frames(text) if status == 200 else []:
        if rid == "as29s":
            rec = rec or _find_wf(data, wf)
    url = _video_url(rec) if rec else None
    if not url:
        return {"as29s_status": status, "outcome": "no_url"}
    async with httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=120) as hx:
        r = await hx.get(url)
    (_OUT_DIR / f"upscale_scales_{name}.mp4").write_bytes(r.content)
    return {
        "as29s_ms": ms,
        "get": r.status_code,
        "url_host": urlsplit(url).hostname,
        "url_path": urlsplit(url).path[:60],
        **_describe(r.content),
    }


async def _upscale_arm(
    wire: Wire, arm: dict[str, Any], template: list[Any] | None, suffix: str, action: str
) -> bool:
    """One direct upscale after its control; False when the control skipped the submit."""
    project, wf, media, name = arm["project"], arm["wf"], arm["media"], arm["name"]
    derived = f"{wf}{suffix}"
    before = await _balance(wire, project, f"{name}:before", None)
    status, text, _ = await wire.rpc("jwpduf", [None, None, [[derived]]], project)
    pre = _summarise("jwpduf", status, text, derived)
    absent = (
        status == 200
        and not pre.get("errors")
        and pre.get("flow_status") == 4
        and pre.get("media_id") is None
    )
    _log(f"b_{name}_precheck", derived=derived, absent=absent, **pre)
    if not absent:
        _log(f"b_{name}_submit", outcome="skipped: control did not prove the record absent")
        return False
    token, mint_ms = await wire.mint(project, action)
    item = _item(template, wf, media, arm["aspect"], arm.get("key"))
    payload = [[item], _ctx(project, token), [str(uuid.uuid4()).upper()]]
    status, text, ms = await wire.rpc(
        "p0UkFb", payload, project, source_path=f"/project/{project}/edit/{media}"
    )
    s = _summarise("p0UkFb", status, text)
    _log(
        f"b_{name}_submit",
        clip=arm,
        mint_ms=mint_ms,
        post_ms=ms,
        item={i: v for i, v in enumerate(_elide(item)) if v is not None},
        **s,
    )
    # _summarise's record pattern misses a ``_720p_upsampled`` id: fall back to the known one.
    up = s.get("workflow_id") or (
        derived if status == 200 and not s.get("errors") and derived in text else None
    )
    if status == 200 and up:
        poll = await _poll(wire, project, up)
        _log(f"b_{name}_poll", **poll)
        if poll.get("media_id"):
            _log(f"b_{name}_download", **await _download(wire, project, up, f"b_{name}"))
    await _balance(wire, project, f"{name}:after", before)
    return True


async def phase_b(
    client: Any, profile_dir: Path, capture: Path | None, arms: list[dict[str, Any]]
) -> None:
    page = client._page  # noqa: SLF001 - spike-only
    for arm in arms:
        await page.goto(f"{_ORIGIN}/project/{arm['project']}", wait_until="domcontentloaded")
        wire = Wire(page, profile_dir)
        await wire.open()
        if arm["kind"] == "poll":  # an export an earlier request created: read it, send nothing
            poll = await _poll(wire, arm["project"], arm["derived"], 120)
            _log(f"b_{arm['name']}_poll", clip=arm, **poll)
            if poll.get("media_id"):
                _log(
                    f"b_{arm['name']}_download",
                    **await _download(wire, arm["project"], arm["derived"], f"b_{arm['name']}"),
                )
        elif arm["kind"] == "original":
            before = await _balance(wire, arm["project"], f"{arm['name']}:before", None)
            _log(
                f"b_{arm['name']}",
                clip=arm,
                **await _download(wire, arm["project"], arm["wf"], f"b_{arm['name']}"),
            )
            await _balance(wire, arm["project"], f"{arm['name']}:after", before)
        elif arm["kind"] == "gif":
            before = await _balance(wire, arm["project"], f"{arm['name']}:before", None)
            status, text, ms = await wire.rpc("QZasKb", [None, arm["wf"]], arm["project"])
            gif = b""
            for rid, data in parse_frames(text) if status == 200 else []:
                if rid == "QZasKb" and isinstance(data, list) and data and isinstance(data[0], str):
                    gif = base64.b64decode(data[0])
            if gif:
                (_OUT_DIR / f"upscale_scales_b_{arm['name']}.gif").write_bytes(gif)
            _log(
                f"b_{arm['name']}",
                clip=arm,
                status=status,
                ms=ms,
                reply_chars=len(text),
                head=None if gif else text[:300],
                **(_describe(gif) if gif else {}),
            )
            await _balance(wire, arm["project"], f"{arm['name']}:after", before)
        else:
            got = (
                _captured_item(capture, arm["template"])
                if capture and arm.get("template")
                else None
            )
            template, suffix = got if got else (None, None)
            if arm.get("template") and template is None:
                _log(
                    f"b_{arm['name']}", outcome=f"skipped: no p0UkFb captured for {arm['template']}"
                )
                continue
            for cand in arm.get("candidates") or [{}]:  # the first clip whose control passes
                one = arm | cand
                if one["project"] != arm["project"]:
                    await page.goto(f"{_ORIGIN}/project/{one['project']}", wait_until="load")
                    await wire.open()
                if await _upscale_arm(
                    wire, one, template, suffix or "_upsampled", "VIDEO_GENERATION"
                ):
                    break
        await wire.hx.aclose()


# Clips on the spike profile's catalog (project, media, workflow; aspect 1 = 9:16, 2 = 16:9).
_A_ARMS = [
    {
        "name": "omni4s_720p",
        "scale": "720p",
        "model": "omni_1_2_flash 4s 16:9",
        "project": "62b8ffa8-47f2-44d3-923b-e09bdea9b69a",
        "media": "8665680f-4d32-44c1-ae46-f35f41b319b8",
    },
    {
        "name": "lite_gif",
        "scale": "270p",
        "model": "veo_3_1_lite 9:16",
        "project": "6b4987a2-4229-44af-a355-5ae9ac5398fc",
        "media": "565a8764-6da0-4d80-88ba-070ca2630561",
    },
    {
        "name": "lite_720p_original",
        "scale": "720p",
        "model": "veo_3_1_lite 9:16",
        "project": "6b4987a2-4229-44af-a355-5ae9ac5398fc",
        "media": "565a8764-6da0-4d80-88ba-070ca2630561",
    },
    {
        "name": "fast_1080p",
        "scale": "1080p",
        "model": "veo_3_1_fast 16:9",
        "project": "d233cf24-65be-4903-a18e-feeb978a39d6",
        "media": "43d22f2f-a2ee-4322-94f2-23fb1dc70b33",
    },
    {
        "name": "fast_4k",
        "scale": "4k",
        "model": "veo_3_1_fast 16:9",
        "project": "d233cf24-65be-4903-a18e-feeb978a39d6",
        "media": "43d22f2f-a2ee-4322-94f2-23fb1dc70b33",
    },
]
_B_ARMS = [
    {
        "name": "omni4s_portrait_720p_read",
        "kind": "poll",
        "project": "a6811927-e5e3-4d7a-ba67-d426da1ff3e7",
        "derived": "a43beb38-c19d-4a32-8e23-09c097ed8fbc_720p_upsampled",
    },
    {
        "name": "lite_portrait_1080p_prior_read",
        "kind": "poll",
        "project": "a6811927-e5e3-4d7a-ba67-d426da1ff3e7",
        "derived": "bd7db36e-9bab-4429-b989-222c560f82f6_upsampled",
    },
    {
        "name": "omni4s_720p_replay2",
        "kind": "upscale",
        "template": "omni4s_720p",
        "aspect": 2,
        "model": "omni_1_2_flash 4s 16:9",
        "project": "d3c32cba-1044-4d2e-ae69-e34c14e65e73",
        "media": "62bda194-68ee-4e1b-b305-be4c5e84a999",
        "wf": "caf07038-fbf3-457d-9ad5-924610efb4c4",
        "candidates": [
            {},
            {
                "project": "3d575094-0384-4f51-b26f-cca419812de7",
                "media": "1fb40352-2257-4166-ab30-a535c5531902",
                "wf": "dcc73794-033e-4737-ab94-09f8213e9056",
            },
            {
                "project": "54a008d8-6865-4877-ad5f-91caead4e54b",
                "media": "96dae5c4-6513-4651-96d9-480922da3038",
                "wf": "02b1ad61-63a8-4363-92d2-3e285c4f9f09",
            },
        ],
    },
    {
        "name": "lite_landscape_1080p",
        "kind": "upscale",
        "key": "veo_3_1_upsampler_1080p",
        "aspect": 2,
        "model": "veo_3_1_lite 16:9",
        "project": "82caf3a7-db61-4a6b-81e4-0294a0d3954e",
        "media": "0a83c686-fcc5-43e5-bf3a-e5924e339ffc",
        "wf": "f38817cf-dd40-4b89-b204-e9d4c402e7dc",
        "candidates": [
            {},
            {
                "media": "e07e4269-fb2a-4287-9253-f190cca8b693",
                "wf": "00d00374-f603-467d-aa09-20c5dd25c631",
            },
            {
                "media": "c224b220-66ae-4903-942d-757a5cf518d1",
                "wf": "fed47ecc-2dad-4843-92a9-cd11e321c4d4",
            },
        ],
    },
    {
        "name": "omni4s_720p_replay",
        "kind": "upscale",
        "template": "omni4s_720p",
        "aspect": 2,
        "model": "omni_1_2_flash 4s 16:9",
        "project": "b327c685-aa38-478b-b394-3e0ebe32b244",
        "media": "6460b2b6-ed7a-4258-8784-c689b54c3bbd",
        "wf": "99fc1e12-0046-4fd0-8e46-5f0f861f5549",
    },
    {
        "name": "omni4s_portrait_720p_replay",
        "kind": "upscale",
        "template": "omni4s_720p",
        "aspect": 1,
        "model": "omni_1_2_flash 4s 9:16",
        "project": "a6811927-e5e3-4d7a-ba67-d426da1ff3e7",
        "media": "6c0b5b8c-7cb9-4598-a225-cb71ba1dc886",
        "wf": "a43beb38-c19d-4a32-8e23-09c097ed8fbc",
    },
    {
        "name": "omni4s_portrait_1080p",
        "kind": "upscale",
        "key": "veo_3_1_upsampler_1080p",
        "aspect": 1,
        "model": "omni_1_2_flash 4s 9:16",
        "project": "a6811927-e5e3-4d7a-ba67-d426da1ff3e7",
        "media": "a453d544-63c3-42b7-bfcf-930d2f0916d9",
        "wf": "ced2a6de-538e-4bff-84b4-61358b47efbd",
    },
    {
        "name": "omni5s_1080p",
        "kind": "upscale",
        "key": "veo_3_1_upsampler_1080p",
        "aspect": 2,
        "model": "omni_1_2_flash 5s 16:9",
        "project": "e0695454-742f-4212-9e15-5f52424f7020",
        "media": "17ede83a-fdc0-4e2e-a4fa-630c18190b21",
        "wf": "8e57336d-ac07-4e9b-82ce-833f5160de34",
    },
    {
        "name": "lite_portrait_1080p",
        "kind": "upscale",
        "key": "veo_3_1_upsampler_1080p",
        "aspect": 1,
        "model": "veo_3_1_lite 9:16",
        "project": "a6811927-e5e3-4d7a-ba67-d426da1ff3e7",
        "media": "68ee962c-d4ff-44e4-9be4-28b34ee59353",
        "wf": "bd7db36e-9bab-4429-b989-222c560f82f6",
    },
    {
        "name": "omni4s_portrait_gif",
        "kind": "gif",
        "model": "omni_1_2_flash 4s 9:16",
        "project": "a6811927-e5e3-4d7a-ba67-d426da1ff3e7",
        "media": "3649345d-d4cf-4159-8dec-9e717133e9de",
        "wf": "298b7e9b-3191-4ce7-858b-4b44b09a683c",
    },
    {
        "name": "lite_landscape_original",
        "kind": "original",
        "model": "veo_3_1_lite 16:9",
        "project": "82caf3a7-db61-4a6b-81e4-0294a0d3954e",
        "media": "8010f49f-2a1b-40f3-9368-1d32a286f9a6",
        "wf": "58581801-d738-4117-a5f6-2b91bca804df",
    },
]


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--profile", default="ffroliva")
    ap.add_argument("--phase", choices=("a", "b"), required=True)
    ap.add_argument("--with-4k", action="store_true", help="phase a: the aborted 4K arm")
    ap.add_argument("--only", default="", help="comma-separated arm names")
    ap.add_argument("--from-capture", type=Path, help="phase b: the phase a .jsonl")
    args = ap.parse_args()
    profile_dir = resolve_profile_dir(args.profile)
    global _OUT  # noqa: PLW0603 - spike-wide evidence sink
    _OUT = default_out_path(f"spike_upscale_scales_{args.phase}", ".jsonl")
    step("OUTPUT", str(_OUT))
    os.environ["GFLOW_CLI_TRANSPORT"] = "ui_automation"
    only = set(filter(None, args.only.split(",")))
    arms = [a for a in (_A_ARMS if args.phase == "a" else _B_ARMS) if not only or a["name"] in only]
    async with build_client(profile_dir) as client:
        try:
            if args.phase == "a":
                await phase_a(client, profile_dir, arms, args.with_4k)
            else:
                await phase_b(client, profile_dir, args.from_capture, arms)
        except CreditDropError as drop:
            _log("STOP", reason=f"credit drop {drop}")


if __name__ == "__main__":
    asyncio.run(main())
