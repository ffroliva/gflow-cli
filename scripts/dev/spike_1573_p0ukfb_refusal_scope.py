"""Spike: how far does a ``PUBLIC_ERROR_UNUSUAL_ACTIVITY`` refusal on ``p0UkFb`` reach? (#1573)

Question
--------
When Flow refuses the direct 1080p video upscale (``p0UkFb``) as unusual activity, does the
next token pass when it is minted on the same page, on a new page in the same browser
process, in a new process, or only after a cooldown? The answer decides what the refusal
retry replaces (``PageTokenSource.discard`` opens a new page; ``_flow_retry`` relaunches the
process) and what the refusal hint promises (``refusal._COOLDOWN``).

How
---
One process per invocation (``--headed`` or headless, as production). ``--steps`` is a
comma-separated schedule run in order on that process:

* ``send``: mint a ``VIDEO_GENERATION`` token on the current page and send ``p0UkFb`` once,
  the production payload (``direct_http._upscale._payload``) at 1080p.
* ``send@720p``: the same at another ``p0UkFb`` scale (720p of a clip below 720p).
* ``bad``: the same, with the minted token corrupted (forces a refusal on an account whose
  tokens normally pass; it tests whether a refusal itself taints the page).
* ``newpage``: open a new page in the same browser context and make it current.
* ``wait:N``: wait N minutes, the browser left open and idle.
* ``menu`` / ``menu@720p``: control, the clip's download menu (default 1080p) as gflow drives it
  (``upscale_video_migrated``): Flow's own page mints and sends ``p0UkFb``; its reply is
  recorded.

The "new process" arm is a second invocation. Nothing is polled or downloaded: a reply with
no error frame for ``p0UkFb`` is "accepted" (the token passed); the export it starts is
Flow's own 1080p render of a clip that already exists, measured at 0 credits.

Cost: 0 credits expected (1080p and 720p, spikes 2026-11-27 and 2026-12-07). ``nzlxg`` is
read before and after every step; **a drop below the run's first balance, or an unreadable
balance, stops the spike**. A schedule naming 4K (bills) or an unknown step is refused before
the browser starts. Nothing is ever resent.

Pre-registered readings (written before the first run)
------------------------------------------------------

| Observation after a refusal | Reading |
|---|---|
| same page passes | the refusal was per token; retrying on the page is enough |
| same page refused, new page passes | the page carries it (#1568 / #1548: retire the page) |
| new page refused, new process passes | the process carries it (the relaunch is the cure) |
| new process refused, later passes | the profile carries it; a cooldown is real, record it |
| headless always refused, headed passes | account scoring of headless tokens, not a state |

Usage::

    uv run python scripts/dev/spike_1573_p0ukfb_refusal_scope.py --profile denon82 \\
        --project <id> --media <media id> --steps send,send,send,newpage,send [--headed]
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from gflow_cli.api._flow_media_edit import upscale_catalog_row  # noqa: E402
from gflow_cli.api.transports.batchexecute import parse_frames, rpc_errors  # noqa: E402
from gflow_cli.api.transports.direct_http._upscale import (  # noqa: E402
    UpscaleSource,
    _derived_id,
    _payload,
    upscale_source,  # noqa: E402
)
from gflow_cli.api.transports.migrated_video_upscale import upscale_video_migrated  # noqa: E402
from gflow_cli.config import get_settings  # noqa: E402

from _spike_common import build_client, default_out_path, resolve_profile_dir, step  # noqa: E402, isort: skip
from spike_direct_video import Wire  # noqa: E402, isort: skip

_ORIGIN = "https://flow.google.com"
_RPC = "p0UkFb"
_OUT: Path | None = None


class CreditDropError(RuntimeError):
    pass


def _log(tag: str, **data: Any) -> None:
    rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "tag": tag, **data}
    if _OUT is not None:  # appended as it happens: a killed run keeps its evidence
        with _OUT.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")
    step(tag, json.dumps(data, default=str)[:600])


def classify(status: int | None, text: str, workflow_id: str) -> dict[str, Any]:
    """``refused`` (unusual activity), ``error`` (another frame), or ``accepted``."""
    out: dict[str, Any] = {"status": status}
    errors = [e for e in rpc_errors(text) if e.rpcid == _RPC]
    if errors:
        reasons = [r for e in errors for r in e.reasons]
        kind = "refused" if "PUBLIC_ERROR_UNUSUAL_ACTIVITY" in reasons else "error"
        return out | {"result": kind, "code": errors[0].code, "reasons": reasons}
    if status == 200 and any(r == _RPC for r, _ in parse_frames(text)):
        return out | {"result": "accepted", "derived": _derived_id(text, workflow_id)}
    return out | {"result": "unreadable", "head": text[:200]}


#: Scales a step may send: ``p0UkFb`` measured at 0 credits (4K bills; 270p is no p0UkFb).
_SEND_SCALES = frozenset({"1080p", "720p"})
#: Scales the menu control may click: the 0-credit ones (4K bills).
_MENU_SCALES = frozenset({"1080p", "720p", "270p"})


async def _balance(wire: Wire, project: str, label: str, first: int | None) -> int:
    """The balance now; an unreadable one, or any drop below the run's first, stops the run."""
    await wire.open()
    now = await wire.credits(project)
    _log("credits", at=label, first=first, now=now)
    if now is None:
        raise CreditDropError(f"{label}: balance unreadable")
    if first is not None and now < first:
        raise CreditDropError(f"{label}: {first} -> {now}")
    return now


def check_steps(steps: list[str]) -> None:
    """Refuse a schedule that could bill (4K) or that names no known step, before any send."""
    for s in steps:
        kind, _, arg = s.partition("@")
        if s == "newpage" or (s.startswith("wait:") and s[5:].replace(".", "", 1).isdigit()):
            continue
        if kind in ("send", "bad") and (arg or "1080p") in _SEND_SCALES:
            continue
        if kind == "menu" and (arg or "1080p") in _MENU_SCALES:
            continue
        sys.exit(f"refused step {s!r}: only 0-credit scales and known steps run")


async def _send(wire: Wire, src: UpscaleSource, project: str, *, corrupt: bool) -> dict[str, Any]:
    token, mint_ms = await wire.mint(project, "VIDEO_GENERATION")
    if corrupt:
        token = token[:-12] + "AAAAAAAAAAAA"
    payload = _payload(src, project, token)
    status, text, post_ms = await wire.rpc(
        _RPC, payload, project, source_path=f"/project/{project}/edit/{src.media_id}"
    )
    return {"mint_ms": mint_ms, "post_ms": post_ms} | classify(status, text, src.workflow_id)


async def _menu(page: Any, project: str, media: str, scale: str) -> dict[str, Any]:
    """The download menu at ``scale``, as gflow drives it; the page's own reply is recorded."""
    replies: list[dict[str, Any]] = []
    pending: list[asyncio.Task[None]] = []

    async def read(resp: Any) -> None:
        with contextlib.suppress(Exception):
            text = await resp.text()
            replies.append(classify(resp.status, text, ""))

    def on_response(resp: Any) -> None:
        if f"rpcids={_RPC}" in resp.url:
            pending.append(asyncio.ensure_future(read(resp)))

    page.on("response", on_response)
    try:
        data = await asyncio.wait_for(
            upscale_video_migrated(page, project_id=project, media_id=media, scale=scale),
            timeout=420,
        )
        outcome: dict[str, Any] = {"result": "bytes", "bytes": len(data)}
    except Exception as exc:  # noqa: BLE001 - the failure class is the observation
        outcome = {"result": "error", "class": type(exc).__name__, "detail": str(exc)[:300]}
    finally:
        page.remove_listener("response", on_response)
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    return outcome | {"page_p0ukfb_replies": replies}


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--profile", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--media", required=True)
    ap.add_argument("--steps", default="send,send,send,newpage,send")
    ap.add_argument("--headed", action="store_true", help="default: headless, as production")
    ap.add_argument("--label", default="", help="free text recorded with the run")
    args = ap.parse_args()
    global _OUT  # noqa: PLW0603 - spike-wide evidence sink
    _OUT = default_out_path("spike_1573_p0ukfb_refusal_scope", ".jsonl")
    step("OUTPUT", str(_OUT))
    profile_dir = resolve_profile_dir(args.profile)
    row = upscale_catalog_row(get_settings(), profile_dir, args.media)
    src = upscale_source(args.media, "1080p", row)
    if src is None:
        sys.exit("the clip is not direct-capable at 1080p (catalog row, aspect, model)")
    steps = [s.strip() for s in args.steps.split(",") if s.strip()]
    check_steps(steps)
    _log(
        "start",
        profile=args.profile,
        project=args.project,
        media=args.media,
        workflow=src.workflow_id,
        headed=args.headed,
        steps=steps,
        label=args.label,
    )
    t_start = time.monotonic()
    async with build_client(profile_dir, headless=not args.headed) as client:
        page = client._page  # noqa: SLF001 - spike-only
        await page.goto(f"{_ORIGIN}/project/{args.project}", wait_until="domcontentloaded")
        wire = Wire(page, profile_dir)
        page_no, last_refusal = 1, None
        try:
            first = await _balance(wire, args.project, "first", None)
            for i, s in enumerate(steps, 1):
                if s == "newpage":
                    page = await page.context.new_page()
                    await page.goto(
                        f"{_ORIGIN}/project/{args.project}", wait_until="domcontentloaded"
                    )
                    wire.page = page
                    page_no += 1
                    _log(f"step{i}", step=s, page=page_no)
                    continue
                if s.partition("@")[0] == "menu":  # control: Flow's own page sends p0UkFb
                    await _balance(wire, args.project, f"step{i}:before", first)
                    r = await _menu(
                        page, args.project, src.media_id, s.partition("@")[2] or "1080p"
                    )
                    _log(
                        f"step{i}",
                        step=s,
                        page=page_no,
                        s_since_start=round(time.monotonic() - t_start),
                        **r,
                    )
                    await _balance(wire, args.project, f"step{i}:after", first)
                    continue
                if s.startswith("wait:"):
                    minutes = float(s.split(":", 1)[1])
                    _log(f"step{i}", step=s, page=page_no)
                    await asyncio.sleep(minutes * 60)
                    continue
                kind, _, scale = s.partition("@")
                step_src = src._replace(scale=scale) if scale else src
                if scale and upscale_source(args.media, scale, row) is None:
                    sys.exit(f"the clip is not direct-capable at {scale}")
                await _balance(wire, args.project, f"step{i}:before", first)
                r = await _send(wire, step_src, args.project, corrupt=(kind == "bad"))
                since = None if last_refusal is None else round(time.monotonic() - last_refusal)
                if r["result"] == "refused":
                    last_refusal = time.monotonic()
                _log(
                    f"step{i}",
                    step=s,
                    page=page_no,
                    s_since_start=round(time.monotonic() - t_start),
                    s_since_last_refusal=since,
                    **r,
                )
                await _balance(wire, args.project, f"step{i}:after", first)
        except CreditDropError as drop:
            _log("STOP", reason=f"credit guard: {drop}")
        finally:
            with contextlib.suppress(Exception):
                await wire.hx.aclose()
    _log("end", s=round(time.monotonic() - t_start))


if __name__ == "__main__":
    asyncio.run(main())
