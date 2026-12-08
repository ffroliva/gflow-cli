r"""Measure start/end frame aspect handling on the live flow.google.com composer (#1603).

Pre-registered readings, before the first run (2026-12-08):
* portrait + landscape attachments accepted: Flow accepts both; refusal is only the
  composer surface observed in this run and is recorded with its DOM evidence.
* equal ratio, differing resolutions: if distinct-sized inputs are available, record
  whether both bind; if generated inputs have equal dimensions, mark this comparison
  unmeasured rather than infer behavior from the equal-size control.
* frames differ from requested aspect: Flow accepts both and retains the requested
  aspect in its submit body; a refusal is reported as observed, not generalized.
* A miss or unreadable body is unmeasured. A warning is counted and described by DOM
  structure only; no warning text is collected.

Cost: $0 Veo credits. Images were generated in the project (daily image quota, no
Flow credits). Every generation submit is aborted before leaving the browser (the
observed interpolation RPC was nprQif, not eb1hJf). The body
guard fails closed on missing/unreadable data or any guard exception, and credits
are read before and after. No local image is uploaded.
"""

# ruff: noqa: E501

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _spike_common import build_client, default_out_path, resolve_profile_dir  # noqa: E402
from spike_719_attach_uploads import is_submit_request, read_credits, refuse_agent_only  # noqa: E402
from spike_1602_cross_project_frames import redact, should_abort  # noqa: E402

from gflow_cli.api.transports._mc_common import (  # noqa: E402
    BOUND_CHIP,
    COMPOSER,
    PICKER,
    PICKER_OPTION,
    SubmitWatch,
    _ligature,
    batch_rpcids,
    url_rpcids,
)
from gflow_cli.api.transports.migrated_composer import MigratedComposer  # noqa: E402
from gflow_cli.api.video import Aspect, GenerateVideoRequest, Mode, VideoModel  # noqa: E402

_GRID_ASSET_JS = """(id) => { for (const e of document.querySelectorAll('img[data-media-id]')) {
 if (e.getAttribute('data-media-id') === id) { const m=(e.getAttribute('src')||'').match(/\\/asb\\/([A-Za-z0-9_-]+)/); return m ? m[1] : ''; } } return null; }"""
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_OPTIONS = """(sel) => [...document.querySelectorAll(sel)].map(e => { const i=e.querySelector('img');
 const m=((i&&i.getAttribute('src'))||'').match(/\\/asb\\/([A-Za-z0-9_-]+)/); return m?m[1]:''; })"""
_WARNINGS = """() => [...document.querySelectorAll('[role=alert],[role=status],mat-error,.warning,.error')]
 .filter(e=>e.getClientRects().length).map(e=>({tag:e.tagName,role:e.getAttribute('role'),
 cls:String(e.className||'').slice(0,160),attrs:[...e.attributes].map(a=>a.name).sort(),
 children:[...e.children].map(c=>c.tagName)}))"""


async def select_frame(
    composer: MigratedComposer, page: Any, media_id: str, label: str
) -> dict[str, Any]:
    token = await page.evaluate(_GRID_ASSET_JS, media_id)
    result: dict[str, Any] = {"media_id": media_id, "grid_token_found": bool(token)}
    if not token:
        result["accepted"] = False
        result["reason"] = "media id absent from project grid"
        return result
    await composer._open_frame_picker(page, label)  # noqa: SLF001
    tokens = await page.evaluate(_OPTIONS, f"{PICKER} {PICKER_OPTION}")
    result["picker_options"] = len(tokens)
    if token not in tokens:
        result.update(accepted=False, reason="media token absent from frame picker")
        result["picker_structure"] = await page.evaluate(
            "sel => [...document.querySelectorAll(sel)].map(e=>({tag:e.tagName,role:e.getAttribute('role'),cls:String(e.className||'').slice(0,120)}))",
            f"{PICKER} {PICKER_OPTION}",
        )
        await page.keyboard.press("Escape")
        return result
    await page.locator(f"{PICKER} {PICKER_OPTION}").nth(tokens.index(token)).click(timeout=5000)
    await page.wait_for_timeout(800)
    confirm = page.locator("button.detail-add-to-prompt-btn")
    if await confirm.count() and await confirm.first.is_visible():
        await confirm.first.click(timeout=5000)
        await page.wait_for_timeout(800)
    bound = await page.evaluate(_OPTIONS, BOUND_CHIP)
    result.update(accepted=token in bound, bound_frame_count=len(bound))
    if token not in bound:
        result["bound_chip_structure"] = await page.evaluate(
            "sel => [...document.querySelectorAll(sel)].map(e=>({tag:e.tagName,role:e.getAttribute('role'),cls:String(e.className||'').slice(0,120),children:[...e.children].map(c=>c.tagName)}))",
            BOUND_CHIP,
        )
    return result


async def run_case(
    client: Any, project: str, name: str, start: str, end: str, aspect: str
) -> dict[str, Any]:
    result: dict[str, Any] = {"name": name, "requested_aspect": aspect}
    context = client._context  # noqa: SLF001
    assert context is not None
    observed: list[dict[str, Any]] = []
    names = {project: "project"}
    # Strict from Send on: any batchexecute that is not all reads is aborted, so a submit
    # moved to an rpc the abort list does not know still never leaves the browser.
    state = {"strict": False}

    async def guard(route: Any) -> None:
        try:
            req = route.request
            body = req.post_data
            if body is None:
                raise ValueError("unreadable request body")
            ids = (
                list(batch_rpcids(url_rpcids(req.url), unquote_plus(body)))
                if "batchexecute" in req.url
                else []
            )
            submit = should_abort(req.url, body, strict=state["strict"], allow=frozenset())
            if submit:
                if "batchexecute" in req.url and is_submit_request(req.url, body):
                    decoded = unquote_plus(body)
                    markers = {start: "<start-media-id>", end: "<end-media-id>"}
                    for media_id, marker in markers.items():
                        decoded = decoded.replace(media_id, marker)
                    safe_body = redact(decoded, names)
                    safe_body = _UUID.sub("<uuid>", safe_body)
                    for media_id, marker in markers.items():
                        safe_body = safe_body.replace(marker, media_id)
                    observed.append(
                        {
                            "rpcids": ids,
                            "body": safe_body[:3000],
                            "start_media_id": start,
                            "end_media_id": end,
                        }
                    )
                await route.abort()
                return
            await route.continue_()
        except Exception as exc:  # fail closed
            observed.append({"guard_error": type(exc).__name__})
            await route.abort()

    def route_match(url: str) -> bool:
        return "batchexecute" in url or "aisandbox-pa.googleapis.com" in url

    await context.route(route_match, guard)
    page = await context.new_page()
    composer = MigratedComposer()
    await page.goto(f"https://flow.google.com/project/{project}", wait_until="domcontentloaded")
    kind = await composer.ensure_editor_for(page, project, needs_classic=True)
    refuse_agent_only(kind)
    aspect_value = {
        "9:16": Aspect.PORTRAIT,
        "16:9": Aspect.LANDSCAPE,
        "1:1": Aspect.SQUARE,
    }[aspect]
    req = GenerateVideoRequest(
        prompt="Aspect spike, never submitted",
        mode=Mode.I2V,
        model=VideoModel.VEO_3_1_LITE,
        aspect=aspect_value,
        start_image=Path("unused.png"),
    )
    await composer.apply_video_settings(page, req)
    result["start"] = await select_frame(composer, page, start, "Start")
    if result["start"].get("accepted"):
        result["end"] = await select_frame(composer, page, end, "End")
    else:
        result["end"] = {"accepted": False, "reason": "start frame was not bound"}
    result["warning_structure"] = await page.evaluate(_WARNINGS)
    result["submit_bodies"] = []
    if result["start"].get("accepted") and result["end"].get("accepted"):
        with SubmitWatch(page) as watch:
            await page.locator(COMPOSER).first.click(timeout=4000)
            await page.keyboard.insert_text("never submitted")
            send = page.locator("button").filter(has=_ligature(page, "arrow_forward")).first
            state["strict"] = True
            await send.click(timeout=5000)
            await page.wait_for_timeout(3500)
            result["submit_watch_seen"] = watch.seen()
    result["submit_bodies"] = observed
    await page.close()
    await context.unroute(route_match, guard)
    return result


async def main_async(args: argparse.Namespace, output: dict[str, Any]) -> None:
    from _spike_common import step

    async with build_client(resolve_profile_dir(args.profile)) as client:
        for name, start, end, aspect in args.case:
            step("case", name)
            output["cases"].append(await run_case(client, args.project, name, start, end, aspect))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument(
        "--case",
        nargs=4,
        action="append",
        required=True,
        metavar=("NAME", "START_UUID", "END_UUID", "ASPECT"),
    )
    args = parser.parse_args()
    before = read_credits(args.profile)
    output: dict[str, Any] = {"credits_before": before, "cases": []}
    if before is None:
        return 4
    try:
        asyncio.run(main_async(args, output))
    except Exception as exc:  # noqa: BLE001
        output["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
    after = read_credits(args.profile)
    output["credits_after"] = after
    path = default_out_path("spike_1603_frame_aspects", ".json")
    path.write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(path)
    print(json.dumps(output, indent=2))
    return 4 if after is None or after < before else 0


if __name__ == "__main__":
    raise SystemExit(main())
