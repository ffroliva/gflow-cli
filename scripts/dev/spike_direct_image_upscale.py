"""Spike: can ``gflow image upscale --scale 2k`` go over direct HTTP? (#1592)

Question
--------
The 2K image upscale clicks the image's download menu; the page sends ``SPrCad``
(``FlowService.UpsampleImage``, payload ``[media_id, 1, clientContext]``) and the reply carries
the 2K JPEG as base64. Does the same request, sent with ``httpx`` outside the page, return the
image, with no reCAPTCHA token (cookie + ``at`` only, like ``pGCYOe`` and ``nzlxg``) or with a
token minted on a headless project page (like image and video generation, and ``p0UkFb``)?

Arms
----
``control``: the menu, driven through gflow's own transport
(``migrated_upscale.upscale_image_migrated``) on the spike's page, with a recorder on every
``SPrCad`` POST (payload with the token elided, its length kept) and the reCAPTCHA action the
page mints. Run once; it supplies the captured payload the other arms replay.

``cookie``: the captured payload with the client context's token slot (``ctx[10]``) set to
``null``, sent ``--runs`` times. No browser step at all beyond the session cookies.

``mint``: the captured payload with a fresh token minted for the captured action on the
project page (``direct_http._mint``) in ``ctx[10][0]``, sent ``--runs`` times; one token per
send, never reused.

Every reply is decoded: the base64 string at ``payload[1]``, its magic bytes, its dimensions
(``paths.image_dimensions``). Credits are read with ``nzlxg`` before and after every arm; any
drop stops the spike. A send is never retried.

Only 2K is sent (resolution value ``1``). 4K is Ultra-only and billed: it is never sent.

Pre-registered readings (written before the first run)
------------------------------------------------------
H1 control:

| Observation | Reading |
|---|---|
| ``SPrCad``, ``ctx[10] = [<token>, 1]``, a JPEG ~2x the original | the payload to replay |
| ``SPrCad`` with no token slot | the token slot recorded in the skeleton is not used for 2K |
| ``PUBLIC_ERROR_UNUSUAL_ACTIVITY`` | the page's send was refused: payload captured, no pass |
| no ``SPrCad`` POST | the control failed: every other arm is unmeasured |

H2 cookie (N runs):

| Observation | Reading |
|---|---|
| N/N JPEGs of the control's size | browserless route, like ``pGCYOe`` |
| an error frame (e.g. gRPC 3 / 7, ``RECAPTCHA`` reason) or HTTP 4xx | the token is required |
| mixed | not a route: record the rate |

H3 mint (N runs):

| Observation | Reading |
|---|---|
| N/N JPEGs of the control's size | the headless-mint route used by generation |
| ``PUBLIC_ERROR_UNUSUAL_ACTIVITY`` on any run | the headless token scores low; record the rate |
| another error frame | the replay differs from the page's request; compare the frames |

Decision rule: direct 2K is implemented only if one route passes N/N on two accounts. Any
credit drop stops the arm and is reported.

Usage::

    uv run python scripts/dev/spike_direct_image_upscale.py --profile <p> \\
        --project <project id> --media <image media id> [--runs 3] [--headed]

Output (gitignored): ``scripts/dev/_spike_out/spike_direct_image_upscale_<ts>.jsonl``.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import copy
import json
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from gflow_cli.api.image_upscale import TargetResolution  # noqa: E402
from gflow_cli.api.transports.batchexecute import parse_frames, rpc_errors  # noqa: E402
from gflow_cli.api.transports.migrated_upscale import upscale_image_migrated  # noqa: E402
from gflow_cli.paths import image_dimensions  # noqa: E402

from _spike_common import build_client, default_out_path, resolve_profile_dir, step  # noqa: E402, isort: skip
from spike_direct_video import _ACTION_HOOK, Wire  # noqa: E402, isort: skip

_ORIGIN = "https://flow.google.com"
_RPC = "SPrCad"
_OUT: Path | None = None


class CreditDropError(RuntimeError):
    pass


def _log(tag: str, **data: Any) -> None:
    rec = {"ts": time.strftime("%H:%M:%S"), "tag": tag, **data}
    if _OUT is not None:  # appended as it happens: a killed run keeps its evidence
        with _OUT.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")
    step(tag, json.dumps(data, default=str)[:700])


def _elide(node: Any) -> Any:
    if isinstance(node, str):
        return node if len(node) <= 200 else f"<str {len(node)}>"
    if isinstance(node, list):
        return [_elide(x) for x in node]
    return node


def _sprcad_payloads(post_data: str) -> list[Any]:
    raw = parse_qs(post_data).get("f.req", [""])[0]
    try:
        calls = (json.loads(raw) or [[]])[0]
    except (ValueError, TypeError, IndexError):
        return []
    return [json.loads(c[1]) for c in calls if c[0] == _RPC and c[1]]


def describe_reply(status: int | None, text: str) -> dict[str, Any]:
    """The image in an ``SPrCad`` reply, or the refusal Flow sent instead."""
    out: dict[str, Any] = {"status": status}
    errors = [{"code": e.code, "reasons": e.reasons} for e in rpc_errors(text) if e.rpcid == _RPC]
    if errors:
        return out | {"result": "refused", "errors": errors}
    for rpcid, payload in parse_frames(text) if status == 200 else []:
        if rpcid == _RPC and isinstance(payload, list) and len(payload) >= 2:
            if isinstance(payload[1], str) and payload[1]:
                data = base64.b64decode(payload[1])
                return out | {
                    "result": "image",
                    "bytes": len(data),
                    "head": data[:4].hex(),
                    "dims": image_dimensions(data),
                    "meta": _elide(payload[0]),
                }
    return out | {"result": "no_image", "text_head": text[:300]}


async def _balance(wire: Wire, project: str, arm: str, before: int | None) -> int | None:
    await wire.open()  # a fresh `at` per read: the control's page work may rotate it
    now = await wire.credits(project)
    _log("credits", arm=arm, before=before, now=now)
    if before is not None and now is not None and now < before:
        raise CreditDropError(f"{arm}: {before} -> {now}")
    return now


async def control(page: Any, wire: Wire, project: str, media: str) -> tuple[Any, str | None]:
    captured: list[Any] = []

    def on_request(req: Any) -> None:
        if req.method == "POST" and _RPC in urlsplit(req.url).query:
            captured.extend(_sprcad_payloads((req.post_data_buffer or b"").decode()))

    before = await _balance(wire, project, "control:before", None)
    page.on("request", on_request)
    t0 = time.monotonic()
    try:
        data = await asyncio.wait_for(
            upscale_image_migrated(
                page, project_id=project, media_id=media, target_resolution=TargetResolution.RES_2K
            ),
            timeout=180,
        )
        outcome: dict[str, Any] = {"result": "image", "bytes": len(data)}
        outcome |= {"dims": image_dimensions(data), "head": data[:4].hex()}
    except Exception as exc:  # noqa: BLE001 - the failure class is the observation
        outcome = {"result": "error", "class": type(exc).__name__, "detail": str(exc)[:400]}
    finally:
        page.remove_listener("request", on_request)
    actions = await page.evaluate("() => window.__gflowActions || null")
    _log(
        "control",
        s=round(time.monotonic() - t0, 1),
        outcome=outcome,
        recaptcha_actions=actions,
        payloads=[_elide(p) for p in captured],
    )
    await _balance(wire, project, "control:after", before)
    action = next((a for a in reversed(actions or []) if a), None)
    return (captured[-1] if captured else None), action


def _with_token(payload: Any, token: str | None) -> Any:
    out = copy.deepcopy(payload)
    ctx = out[2]
    while len(ctx) < 11:
        ctx.append(None)
    ctx[10] = None if token is None else [token, 1]
    return out


async def replay(
    wire: Wire, project: str, payload: Any, *, arm: str, runs: int, action: str | None
) -> None:
    before = await _balance(wire, project, f"{arm}:before", None)
    for i in range(1, runs + 1):
        token, mint_ms = (None, 0)
        if arm == "mint":
            token, mint_ms = await wire.mint(project, action or "IMAGE_GENERATION")
        status, text, ms = await wire.rpc(_RPC, _with_token(payload, token), project)
        _log(f"{arm}_{i}", mint_ms=mint_ms, post_ms=ms, **describe_reply(status, text))
    await _balance(wire, project, f"{arm}:after", before)


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--profile", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--media", required=True)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--headed", action="store_true", help="default: headless, as production")
    ap.add_argument("--arms", default="control,cookie,mint")
    args = ap.parse_args()
    global _OUT  # noqa: PLW0603 - spike-wide evidence sink
    _OUT = default_out_path("spike_direct_image_upscale", ".jsonl")
    step("OUTPUT", str(_OUT))
    arms = set(args.arms.split(","))
    profile_dir = resolve_profile_dir(args.profile)
    _log(
        "start",
        profile=args.profile,
        project=args.project,
        media=args.media,
        runs=args.runs,
        headed=args.headed,
        arms=sorted(arms),
    )
    async with build_client(profile_dir, headless=not args.headed) as client:
        page = client._page  # noqa: SLF001 - spike-only
        await page.add_init_script(_ACTION_HOOK)
        await page.goto(f"{_ORIGIN}/project/{args.project}", wait_until="domcontentloaded")
        wire = Wire(page, profile_dir)
        try:
            if "control" in arms:
                payload, action = await control(page, wire, args.project, args.media)
            else:  # the 2K payload the control arm captured (spike 2026-12-08)
                ctx = [None, 22, None, None, None, args.project, None, None, None, None]
                payload, action = [args.media, 1, ctx], "IMAGE_GENERATION"
            if payload is None:
                _log("STOP", reason="no SPrCad payload captured; replays unmeasured")
                return
            _log("replay_payload", action=action, payload=_elide(payload))
            for arm in ("cookie", "mint"):
                if arm in arms:
                    await replay(
                        wire, args.project, payload, arm=arm, runs=args.runs, action=action
                    )
        except CreditDropError as drop:
            _log("STOP", reason=f"credit drop {drop}")
        finally:
            with contextlib.suppress(Exception):
                await wire.hx.aclose()


if __name__ == "__main__":
    asyncio.run(main())
