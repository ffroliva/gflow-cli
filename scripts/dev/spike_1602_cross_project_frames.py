r"""Can a video frame come from another Flow project without a new upload? (#1602, $0)

Three questions, flow.google.com, one profile, two projects (``--project`` is the target,
``--source-project`` holds the image ``--source-media-id``):

  Q1 picker scope  Does the Frames (Start) picker in the target project offer the source
                   image? Measured three ways: the unfiltered option list, a search for
                   ``--source-caption``, and the picker's own project selector switched to the
                   source project. Options are compared by ``/asb/<token>`` against the
                   source project's grid tile for the source media id, never by caption.
                   Control: the same search in the source project.
  Q2 submit body   If an option from another project can be bound, ``--submit-probe`` types a
                   prompt and clicks Send. Every submit is aborted before it leaves the
                   browser and its body recorded: does it name the source media id?
  Q3 copy/import   The ligatures of a grid tile's overflow menu and of the asset page, and
                   every RPC a picker click on a foreign option sends.

Guards (zero credits), stricter than ``spike_719_attach_uploads.py`` whose checks it reuses:
  * a context route sees every ``batchexecute`` and ``aisandbox-pa`` request. A generation
    submit, an unreadable body or a guard error is ABORTED (``should_abort``, from #719);
  * from the first click on a picker option onward the route is STRICT: any ``batchexecute``
    whose rpc ids are not all in :data:`READ_RPCS` (or ``--allow-rpc``) is aborted and its
    rpc ids and redacted ``f.req`` are recorded. A copy/import RPC is therefore observed
    without being executed unless it is named with ``--allow-rpc`` on a later run;
  * ``SubmitWatch`` (production) observes the submit probe as a backstop;
  * ``gflow credits user`` is read before the run and, in a ``finally``, after it; a drop or
    an unreadable balance exits 4.

Pre-registered readings (written before the first run):
  * source token among the target picker's options (any of the three ways): the picker
    lists other projects' assets; else, with the control offering it in the source
    project, the picker is project-scoped for that way of looking.
  * selector not found: says nothing about the selector's existence (the structural
    inventory is recorded instead).
  * submit probe body carries the source media id: the app itself sends a foreign id in
    ``eb1hJf``; it says nothing about whether Flow would accept and bill it (unmeasured
    without a billed submit, which this spike never sends).
  * no foreign option bound: Q2 has no UI route; the direct body is not sent.

    uv run python scripts/dev/spike_1602_cross_project_frames.py --profile <p> \
        --project <target> --source-project <source> --source-media-id <uuid> \
        --source-caption "lighthouse" [--source-title "<source project title>"] [--submit-probe]

Writes one JSON to ``scripts/dev/_spike_out/`` (gitignored).
"""

# ruff: noqa: E501

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus

import structlog

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gflow_cli.api.transports._mc_common import (  # noqa: E402
    _OPTION_TOKENS_JS,  # pyright: ignore[reportPrivateUsage]
    BOUND_CHIP,
    COMPOSER,
    PICKER,
    PICKER_OPTION,
    PICKER_SEARCH,
    SubmitWatch,
    _ligature,  # pyright: ignore[reportPrivateUsage]
    batch_rpcids,
    url_rpcids,
)
from gflow_cli.api.transports.migrated_composer import MigratedComposer  # noqa: E402
from gflow_cli.api.video import GenerateVideoRequest, Mode  # noqa: E402

from _spike_common import build_client, default_out_path, resolve_profile_dir, step  # noqa: E402, isort: skip
from spike_719_attach_uploads import is_submit_request, read_credits, refuse_agent_only  # noqa: E402, isort: skip

#: Reads observed on the editor and in the picker (FLOW_WIRE_RPCS.md, the 2026-09-05 spikes).
READ_RPCS = frozenset(
    {"UpteDb", "as29s", "Zzl0ze", "DTaVef", "jwpduf", "HTrJv", "o30O0e", "ngNC2", "nzlxg"}
)

log = structlog.get_logger("spike_1602")

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def request_rpcids(url: str, body: str) -> list[str]:
    """Every rpc id a request names, from the URL or (``nprQif``) only from ``f.req``."""
    return list(batch_rpcids(url_rpcids(url), unquote_plus(body)))


def should_abort(url: str, body: str, *, strict: bool, allow: frozenset[str]) -> bool:
    """Fail closed. Non-strict: abort a submit. Strict: abort any batchexecute not all reads."""
    try:
        if is_submit_request(url, body):
            return True
        if strict and "batchexecute" in url:
            ids = request_rpcids(url, body)
            return not ids or not set(ids) <= (READ_RPCS | allow)
        return False
    except Exception as exc:  # noqa: BLE001 - the guard must never let a request through on error
        log.warning("spike_1602.guard_error_aborting", error=type(exc).__name__)
        return True


def redact(text: str, names: dict[str, str]) -> str:
    """Replace known ids with their role and every other UUID with ``<uuid>``."""
    for value, role in names.items():
        text = text.replace(value, f"<{role}>")
    return _UUID.sub("<uuid>", text)


#: A structural inventory of an overlay: tags, roles, classes and mat-icon ligatures. Text
#: length only, never the text (it is translated, or user data).
_INVENTORY_JS = (
    "(sel) => { const out = []; for (const root of document.querySelectorAll(sel)) {"
    " for (const e of root.querySelectorAll('button,[role],mat-select,input,select,a')) {"
    "  out.push({tag: e.tagName.toLowerCase(), role: e.getAttribute('role') || '',"
    "   cls: (e.getAttribute('class') || '').slice(0, 80), popup: e.getAttribute('aria-haspopup') || '',"
    "   icons: [...e.querySelectorAll('mat-icon,i')].map(i => (i.textContent || '').trim()),"
    "   text_len: (e.textContent || '').trim().length}); } } return out; }"
)
#: Every open overlay's menu-like options: count and ligatures (project names stay local).
_OVERLAY_OPTIONS_JS = (
    "() => [...document.querySelectorAll(\".cdk-overlay-container [role='option'],"
    " .cdk-overlay-container [role='menuitem'], .cdk-overlay-container [role='menuitemradio']\")]"
    ".map(e => ({role: e.getAttribute('role'), text: (e.textContent || '').trim().slice(0, 80),"
    " icons: [...e.querySelectorAll('mat-icon,i')].map(i => (i.textContent || '').trim())}))"
)
_GRID_ASB_OF_JS = (
    "(id) => { for (const e of document.querySelectorAll('img[data-media-id]')) {"
    " if (e.getAttribute('data-media-id') === id) {"
    " const m = (e.getAttribute('src') || '').match(/\\/asb\\/([A-Za-z0-9_-]+)/);"
    " return m ? m[1] : ''; } } return null; }"
)
_GRID_ASBS_JS = (
    "() => [...document.querySelectorAll('img[data-media-id]')].map(e => {"
    " const m = (e.getAttribute('src') || '').match(/\\/asb\\/([A-Za-z0-9_-]+)/);"
    " return m ? m[1] : ''; })"
)
_BOUND_ASBS_JS = (
    "(sel) => [...document.querySelectorAll(sel)].map(c => { const i = c.querySelector('img');"
    " const m = ((i && i.getAttribute('src')) || '').match(/\\/asb\\/([A-Za-z0-9_-]+)/);"
    " return m ? m[1] : ''; })"
)


async def _options(page: Any) -> list[str]:
    return [str(t) for t in await page.evaluate(_OPTION_TOKENS_JS, f"{PICKER} {PICKER_OPTION}")]


async def _search(page: Any, picker: Any, query: str) -> list[str]:
    box = picker.locator(PICKER_SEARCH).first
    await box.fill(query)
    await page.wait_for_timeout(3500)  # server-side UpteDb search
    return await _options(page)


async def _open_editor(composer: MigratedComposer, page: Any, project: str) -> None:
    await page.goto(f"https://flow.google.com/project/{project}", wait_until="domcontentloaded")
    kind = await composer.ensure_editor_for(page, project, needs_classic=True)
    refuse_agent_only(kind)
    request = GenerateVideoRequest(
        prompt="spike 1602 (never submitted)", mode=Mode.I2V, start_image=Path("unused.png")
    )
    await composer.apply_video_settings(page, request)


async def _grid(page: Any, project: str, media_id: str) -> tuple[str | None, list[str]]:
    await page.goto(f"https://flow.google.com/project/{project}", wait_until="domcontentloaded")
    for _ in range(20):
        token = await page.evaluate(_GRID_ASB_OF_JS, media_id)
        if token is not None:
            break
        await page.wait_for_timeout(1000)
    return token, [str(t) for t in await page.evaluate(_GRID_ASBS_JS)]


async def _project_selector(page: Any, picker: Any, source_title: str, f: dict[str, Any]) -> bool:
    """Try every plausible trigger in the picker; True once a source-project option is chosen."""
    candidates = [
        ("aria-haspopup", picker.locator("[aria-haspopup]")),
        ("combobox", picker.locator("[role='combobox'], mat-select")),
        (
            "arrow_drop_down",
            picker.locator("button").filter(has=_ligature(page, "arrow_drop_down")),
        ),
        ("expand_more", picker.locator("button").filter(has=_ligature(page, "expand_more"))),
    ]
    tried: list[dict[str, Any]] = []
    for name, loc in candidates:
        n = await loc.count()
        entry: dict[str, Any] = {"way": name, "matches": n}
        tried.append(entry)
        if not n:
            continue
        await loc.first.click(timeout=4000)
        await page.wait_for_timeout(1500)
        opts = await page.evaluate(_OVERLAY_OPTIONS_JS)
        entry["overlay_options"] = len(opts)
        entry["option_icons"] = sorted({i for o in opts for i in o["icons"]})
        hit = [k for k, o in enumerate(opts) if source_title and source_title in o["text"]]
        entry["source_option_index"] = hit[0] if hit else None
        if hit:
            sel = (
                ".cdk-overlay-container [role='option'], .cdk-overlay-container [role='menuitem'],"
                " .cdk-overlay-container [role='menuitemradio']"
            )
            await page.locator(sel).nth(hit[0]).click(timeout=4000)
            await page.wait_for_timeout(3500)
            f["selector"] = tried
            return True
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(600)
    f["selector"] = tried
    return False


async def _session(a: argparse.Namespace) -> dict[str, Any]:  # noqa: PLR0915 - one linear probe
    allow = frozenset(a.allow_rpc)
    state: dict[str, Any] = {"strict": False}
    names = {a.project: "target", a.source_project: "source", a.source_media_id: "source_media"}
    f: dict[str, Any] = {"rpcs": [], "aborted": [], "uptedb": []}

    async with build_client(resolve_profile_dir(a.profile)) as client:
        context = client._context  # noqa: SLF001 - spike drives the live context
        assert context is not None

        async def guard(route: Any) -> None:
            req = route.request
            url, body = str(req.url), req.post_data or ""
            ids = request_rpcids(url, body) if "batchexecute" in url else []
            f["rpcs"].append({"phase": state.get("phase"), "ids": ids})
            if "UpteDb" in ids:
                f["uptedb"].append(
                    {"phase": state.get("phase"), "freq": redact(unquote_plus(body), names)[:400]}
                )
            if should_abort(url, body, strict=state["strict"], allow=allow):
                f["aborted"].append(
                    {
                        "phase": state.get("phase"),
                        "ids": ids,
                        "url": url.split("?")[0][-60:],
                        "names_source_media": a.source_media_id in unquote_plus(body),
                        "names_target": a.project in unquote_plus(body),
                        "names_source_project": a.source_project in unquote_plus(body),
                        "freq": redact(unquote_plus(body), names)[:1500],
                    }
                )
                step("ABORT", f"{ids or url[:80]}")
                await route.abort()
                return
            await route.continue_()

        def routed(url: str) -> bool:
            return "batchexecute" in url or "aisandbox-pa.googleapis.com" in url

        await context.route(routed, guard)
        page = await context.new_page()
        composer = MigratedComposer()

        # Source grid: the token Flow serves for the source image, the reference for Q1.
        state["phase"] = "source_grid"
        src_token, src_tokens = await _grid(page, a.source_project, a.source_media_id)
        f["source_token_found"] = bool(src_token)
        f["source_grid_tiles"] = len(src_tokens)
        state["phase"] = "target_grid"
        tgt_token, tgt_tokens = await _grid(page, a.project, a.source_media_id)
        f["target_grid_tiles"] = len(tgt_tokens)
        f["source_media_in_target_grid"] = tgt_token is not None
        f["source_token_in_target_grid"] = bool(src_token) and src_token in tgt_tokens

        # Q3 (part): the overflow menu of the first image tile in the source grid.
        state["phase"] = "tile_menu"
        await page.goto(
            f"https://flow.google.com/project/{a.source_project}", wait_until="domcontentloaded"
        )
        await page.wait_for_timeout(4000)
        tile = page.locator(f"img[data-media-id='{a.source_media_id}']").first
        f["tile_menu"] = None
        if await tile.count():
            await tile.hover()
            await page.wait_for_timeout(800)
            more = page.locator("button").filter(has=_ligature(page, "more_vert"))
            f["more_vert_buttons"] = await more.count()
            if await more.count():
                await more.first.click(timeout=4000)
                await page.wait_for_timeout(1500)
                opts = await page.evaluate(_OVERLAY_OPTIONS_JS)
                f["tile_menu"] = [{"role": o["role"], "icons": o["icons"]} for o in opts]
                await page.keyboard.press("Escape")
        # Q3 (part): the asset page's controls.
        state["phase"] = "asset_page"
        await page.goto(
            f"https://flow.google.com/project/{a.source_project}/edit/{a.source_media_id}",
            wait_until="domcontentloaded",
        )
        await page.wait_for_timeout(5000)
        inv = await page.evaluate(_INVENTORY_JS, "body")
        f["asset_page_icons"] = sorted({i for e in inv for i in e["icons"] if i})

        # Q1 control: the source project's own picker offers its image.
        state["phase"] = "control_picker"
        await _open_editor(composer, page, a.source_project)
        picker = await composer._open_frame_picker(page, "Start")  # noqa: SLF001
        ctrl_all = await _options(page)
        ctrl_search = await _search(page, picker, a.source_caption)
        f["control"] = {
            "unfiltered": len(ctrl_all),
            "unfiltered_has_source": src_token in ctrl_all,
            "search": len(ctrl_search),
            "search_has_source": src_token in ctrl_search,
        }
        await page.keyboard.press("Escape")

        # Q1: the target project's picker, three ways.
        state["phase"] = "target_picker"
        await _open_editor(composer, page, a.project)
        picker = await composer._open_frame_picker(page, "Start")  # noqa: SLF001
        f["picker_inventory"] = await page.evaluate(_INVENTORY_JS, PICKER)
        unfiltered = await _options(page)
        searched = await _search(page, picker, a.source_caption)
        f["target"] = {
            "unfiltered": len(unfiltered),
            "unfiltered_has_source": src_token in unfiltered,
            "unfiltered_in_target_grid": sum(t in tgt_tokens for t in unfiltered),
            "search": len(searched),
            "search_has_source": src_token in searched,
        }
        await picker.locator(PICKER_SEARCH).first.fill("")
        await page.wait_for_timeout(2500)
        state["phase"] = "project_selector"
        switched = await _project_selector(page, picker, a.source_title, f)
        f["switched"] = switched
        bound_source = False
        if switched:
            after = await _options(page)
            f["after_switch"] = {
                "options": len(after),
                "has_source": src_token in after,
                "in_source_grid": sum(t in src_tokens for t in after),
                "in_target_grid": sum(t in tgt_tokens for t in after),
            }
            if src_token in after:
                # Q3/Q2: click the foreign option under the STRICT guard.
                state["phase"], state["strict"] = "pick_foreign", True
                opt = page.locator(f"{PICKER} {PICKER_OPTION}").nth(after.index(src_token))
                await opt.click(timeout=4000)
                await page.wait_for_timeout(6000)
                confirm = page.locator("button.detail-add-to-prompt-btn")
                if await confirm.count() and await confirm.first.is_visible():
                    await confirm.first.click(timeout=4000)
                    await page.wait_for_timeout(4000)
                bound = [str(t) for t in await page.evaluate(_BOUND_ASBS_JS, BOUND_CHIP)]
                f["bound_chips"] = len(bound)
                bound_source = src_token in bound
                f["bound_is_source_token"] = bound_source
        if not bound_source:
            await page.keyboard.press("Escape")

        # Q2: the app's own submit body for a bound foreign frame, aborted unsent.
        if a.submit_probe and bound_source:
            state["phase"], state["strict"] = "submit_probe", True
            with SubmitWatch(page) as watch:
                await page.locator(COMPOSER).first.click(timeout=4000)
                await page.keyboard.insert_text("spike 1602 probe, never sent")
                await page.wait_for_timeout(800)
                send = page.locator("button").filter(has=_ligature(page, "arrow_forward")).first
                await send.click(timeout=6000)
                await page.wait_for_timeout(8000)
                f["submit_watch_seen"] = watch.seen()
        return f


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--profile", required=True)
    ap.add_argument("--project", required=True, help="target project")
    ap.add_argument("--source-project", required=True)
    ap.add_argument("--source-media-id", required=True)
    ap.add_argument(
        "--source-caption", required=True, help="a search term matching the source image"
    )
    ap.add_argument(
        "--source-title", default="", help="the source project's title, for the selector"
    )
    ap.add_argument(
        "--allow-rpc", action="append", default=[], help="let this non-read rpc through"
    )
    ap.add_argument("--submit-probe", action="store_true")
    a = ap.parse_args()

    out = default_out_path("spike_1602_cross_project_frames", ".json")
    before = read_credits(a.profile)
    step("credits", f"before={before}")
    if before is None:
        step("STOP", "credit balance unreadable before the run")
        return 4
    findings: dict[str, Any] = {}
    t0 = time.monotonic()
    try:
        findings = asyncio.run(_session(a))
    except Exception as exc:  # noqa: BLE001 - record the failure shape, then read credits
        findings["error"] = f"{type(exc).__name__}: {str(exc)[:400]}"
    finally:
        after = read_credits(a.profile)
        findings.update(
            credits_before=before, credits_after=after, seconds=round(time.monotonic() - t0)
        )
        out.write_text(json.dumps(findings, indent=2), encoding="utf-8")
        step("out", str(out))
    if after is None or after < before:
        step("STOP", "credit balance dropped or unreadable after the run")
        return 4
    return 1 if "error" in findings else 0


if __name__ == "__main__":
    sys.exit(main())
