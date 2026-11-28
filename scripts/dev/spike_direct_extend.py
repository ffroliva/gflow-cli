r"""Spike: can ``video extend`` go over direct HTTP (``fZytfe``) with the browser kept only to mint?

v0.108.0 sends t2v / i2v / 1080p upscale over direct HTTP with a headless reCAPTCHA mint
(``docs/superpowers/spikes/2026-11-27-direct-video-and-headless-mint.md``). Extend was left
on the UI path, "not measured". The 2026-10-17 UI-path spike moved extend off a replay
because the mint action and several payload slots were unmeasured. This spike measures them.

Phases (run the cheapest first):

  --capture   $0. Drives the production ``run_extend`` click path. Its route guard still
              judges every request; the guard's release hook is replaced by an ABORT that
              records the ``fZytfe`` request (URL query, decoded frame with the token
              redacted) and every ``grecaptcha.enterprise.execute`` action the page minted.
              Nothing billed reaches Flow. One run per ``--durations`` entry (``0`` = no
              duration flag, the page's default).
  --spend     CREDITS. Sends ONE captured frame directly: fresh client uuids, a token
              minted by gflow on the project page with the captured action, the captured
              ``source-path``. Then ``jwpduf`` polling, ``as29s`` and the mp4 download.
              Credits are read (``nzlxg``) before and after. Never resent.

Pre-registered readings (written before any run, 2026-11-28):
  | Observation                                     | Reading                                |
  |-------------------------------------------------|----------------------------------------|
  | capture: one fZytfe, slot 1 = current workflow  | page shape matches the guard's model   |
  | capture: action VIDEO_GENERATION                | the mint action the direct path needs  |
  | capture: another action, or none recorded       | record verbatim; NO spend until known  |
  | capture: frames differ by duration only in      | duration maps to key + window; direct  |
  |   key / frame window                            | can build it                           |
  | capture: no fZytfe observed                     | UNMEASURED (drive failed), not "none"  |
  | spend: 200, renders, mp4 longer than source     | GO: extend can go direct (this shape)  |
  | spend: refused (code 3/5/7, UNUSUAL_ACTIVITY)   | rejected, not billed: NO-GO for shape  |
  | spend: accepted, never schedules (echo record)  | a slot is wrong (cf. media id, slot 1) |
  | spend: timeout / dropped connection after send  | may be billed: NEVER resent; reconcile |

Usage:
    uv run python scripts/dev/spike_direct_extend.py --profile ffroliva \
        --project <pid> --media <clip media id> --capture --durations 0,6
    uv run python scripts/dev/spike_direct_extend.py ... --spend --replay <capture .jsonl> --pick 0
Evidence -> scripts/dev/_spike_out/ (gitignored).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import spike_direct_video as sdv  # noqa: E402

from gflow_cli.api.transports import migrated_extend as mx  # noqa: E402

from _spike_common import (  # noqa: E402, isort: skip
    build_client,
    default_out_path,
    resolve_profile_dir,
    step,
)

_PROMPT = "the lantern keeps drifting slowly to the right, same dusk light, static camera"
_SEEN: list[dict[str, Any]] = []


async def _abort_and_record(route: Any, rpcid: str | None) -> None:
    """Replaces ``mx._release``: the guard approved this request; abort it instead."""
    if rpcid != mx.EXTEND_SUBMIT_RPC:
        await route.fallback()
        return
    await route.abort()  # first: nothing may stand between a submit and its abort
    r = route.request
    _SEEN.append({"url": r.url, "data": (r.post_data_buffer or b"").decode("utf-8", "replace")})


def _frames(data: str) -> list[dict[str, Any]]:
    freq = json.loads(parse_qs(data).get("f.req", ["null"])[0] or "null")
    return [
        {"rpcid": c[0], "frame": json.loads(c[1])}
        for c in (freq or [[]])[0]
        if c and c[0] == mx.EXTEND_SUBMIT_RPC
    ]


async def phase_capture(
    page: Any,
    project_id: str,
    media_id: str,
    durations: list[int],
    source_video: Path | None = None,
    refs: tuple[Path, ...] = (),
) -> None:
    for d in durations:
        _SEEN.clear()
        await page.evaluate("() => { window.__gflowActions = []; }")
        t0 = time.perf_counter()
        ended = "ok"
        try:
            await asyncio.wait_for(
                mx.run_extend(
                    page,
                    project_id=project_id,
                    media_id=None if source_video else media_id,
                    source_video=source_video,
                    reference_images=refs,
                    prompt=_PROMPT,
                    aspect=None,
                    poll_timeout_s=20.0,
                    duration=d or None,
                ),
                timeout=150,
            )
        except Exception as exc:  # noqa: BLE001 - the abort makes run_extend end in error
            ended = f"{type(exc).__name__}: {str(exc)[:400]}"
        q = parse_qs(urlsplit(_SEEN[0]["url"]).query) if _SEEN else {}
        frames = [f for s in _SEEN for f in _frames(s["data"])]
        sdv._log(  # noqa: SLF001
            f"capture_d{d}",
            submits=len(_SEEN),
            rpcids=q.get("rpcids"),
            source_path=(q.get("source-path") or [None])[0],
            query_keys=sorted(q),
            actions=await page.evaluate("() => window.__gflowActions || null"),
            frames=[{"rpcid": f["rpcid"], "frame": sdv._redact(f["frame"])} for f in frames],  # noqa: SLF001
            run_extend_ended=ended,
            s=round(time.perf_counter() - t0, 1),
        )


async def phase_spend(wire: Any, project_id: str, rec: dict[str, Any]) -> None:
    template = rec["frames"][0]["frame"]
    actions = [a for a in rec.get("actions") or [] if a]
    if not actions:
        sdv._log("spend", outcome="skipped: the capture recorded no mint action")  # noqa: SLF001
        return
    action = actions[-1]
    payload = sdv._fresh_uuids(template)  # noqa: SLF001
    ctx = payload[1]
    if not (isinstance(ctx, list) and len(ctx) > 10 and ctx[1] == 22 and ctx[5] == project_id):
        sdv._log("spend", outcome="skipped: slot 1 is not the expected ctx", ctx=ctx)  # noqa: SLF001
        return
    before = await wire.credits(project_id)
    token, mint_ms = await wire.mint(project_id, action)
    payload[1] = sdv._ctx(project_id, token)  # noqa: SLF001
    status, text, ms = await wire.rpc(
        mx.EXTEND_SUBMIT_RPC, payload, project_id, source_path=rec.get("source_path")
    )
    s = sdv._summarise(mx.EXTEND_SUBMIT_RPC, status, text)  # noqa: SLF001
    if "workflow_id" not in s and status == 200:
        s["skeleton"] = [sdv._skeleton(d) for _, d in sdv.parse_frames(text)]  # noqa: SLF001
    sdv._log(  # noqa: SLF001
        "spend_submit",
        action=action,
        source_path=rec.get("source_path"),
        mint_ms=mint_ms,
        post_ms=ms,
        credits_before=before,
        **s,
    )
    wf = s.get("workflow_id")
    if status != 200 or not wf:  # refused or unknown: never resent
        sdv._log("spend_credits", before=before, after=await wire.credits(project_id))  # noqa: SLF001
        return
    sdv._log("spend_poll", **await sdv._poll(wire, project_id, wf))  # noqa: SLF001
    await sdv._read_and_download(wire, project_id, wf, "spend")  # noqa: SLF001
    sdv._log("spend_credits", before=before, after=await wire.credits(project_id))  # noqa: SLF001


async def phase_fetch(wire: Any, project_id: str, wf: str) -> None:
    """$0: ``as29s`` for one workflow, save its mp4 to the gitignored spike output."""
    status, text, _ = await wire.rpc("as29s", [wf], project_id)
    rec = (
        next(
            (
                r
                for rid, d in sdv.parse_frames(text)
                if rid == "as29s" and (r := sdv._find_wf(d, wf))
            ),  # noqa: SLF001
            None,
        )
        if status == 200
        else None
    )
    url = sdv._video_url(rec) if rec else None  # noqa: SLF001
    if not url:
        sdv._log("fetch", workflow=wf, outcome="no_url", status=status)  # noqa: SLF001
        return
    async with sdv.httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=60) as hx:
        r = await hx.get(url)
    out = Path(str(sdv._OUT)).with_name(f"extend_{wf}.mp4")  # noqa: SLF001
    out.write_bytes(r.content)
    sdv._log("fetch", workflow=wf, http=r.status_code, bytes=len(r.content), path=str(out))  # noqa: SLF001


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--profile", default="ffroliva")
    ap.add_argument("--project", required=True)
    ap.add_argument("--media", required=True, help="media id of a finished clip in --project")
    ap.add_argument("--capture", action="store_true")
    ap.add_argument("--durations", default="0", help="comma list; 0 = no duration flag")
    ap.add_argument("--spend", action="store_true", help="CREDITS: one direct fZytfe")
    ap.add_argument("--replay", help="a --capture .jsonl holding the frame to send")
    ap.add_argument("--pick", type=int, default=0, help="which capture_d<N> to send")
    ap.add_argument("--fetch", help="$0: save the mp4 of this workflow id")
    ap.add_argument("--source-video", type=Path, help="--capture: extend this local mp4 instead")
    ap.add_argument("--ref", type=Path, action="append", default=[], help="--capture: ref image")
    ap.add_argument("--headless", action="store_true")
    args = ap.parse_args()
    if args.spend and not args.replay:
        ap.error("--spend needs --replay <capture .jsonl>")

    profile_dir = resolve_profile_dir(args.profile)
    sdv._OUT = default_out_path(f"spike_direct_extend_{args.profile}", ".jsonl")  # noqa: SLF001
    step("OUTPUT", str(sdv._OUT))  # noqa: SLF001
    os.environ["GFLOW_CLI_TRANSPORT"] = "ui_automation"
    mx._release = _abort_and_record  # type: ignore[assignment]  # noqa: SLF001
    async with build_client(profile_dir, headless=args.headless) as client:
        page = client._page  # noqa: SLF001
        assert page is not None, "the client opened no page"  # noqa: S101 - spike guard
        await page.add_init_script(sdv._ACTION_HOOK)  # noqa: SLF001
        sdv._log("browser", headless=args.headless, project=args.project, media=args.media)  # noqa: SLF001
        if args.capture:
            await phase_capture(
                page,
                args.project,
                args.media,
                [int(x) for x in args.durations.split(",")],
                args.source_video,
                tuple(args.ref),
            )
        if args.fetch:
            await page.goto(
                f"{sdv._ORIGIN}/project/{args.project}",  # noqa: SLF001
                wait_until="domcontentloaded",
                timeout=60_000,
            )
            wire = sdv.Wire(page, profile_dir)
            await wire.open()
            await phase_fetch(wire, args.project, args.fetch)
            await wire.hx.aclose()
        if args.spend:
            recs = [
                json.loads(line)
                for line in Path(args.replay).read_text(encoding="utf-8").splitlines()
            ]
            rec = next(
                (r for r in recs if r["tag"] == f"capture_d{args.pick}" and r.get("frames")), None
            )
            if rec is None:
                ap.error(f"--replay holds no capture_d{args.pick} with a frame")
            await page.goto(
                f"{sdv._ORIGIN}/project/{args.project}",  # noqa: SLF001
                wait_until="domcontentloaded",
                timeout=60_000,
            )
            wire = sdv.Wire(page, profile_dir)
            await wire.open()
            await phase_spend(wire, args.project, rec)
            await wire.hx.aclose()


if __name__ == "__main__":
    asyncio.run(main())
