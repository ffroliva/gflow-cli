r"""Can a video frame come from another Flow project without a new upload? (#1602)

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

Cost: $0 by default; ``--allow-one-submit`` is the one billed path (see BILLED below).

Guards, stricter than ``spike_719_attach_uploads.py`` whose checks it reuses:
  * a context route sees every ``batchexecute`` and ``aisandbox-pa`` request. A generation
    submit, an unreadable body or a guard error is ABORTED (``should_abort``, from #719);
  * from the first click on a picker option onward the route is STRICT: any ``batchexecute``
    whose rpc ids are not all in :data:`READ_RPCS` (or ``--allow-rpc``), and any
    ``aisandbox-pa`` request, is aborted and its rpc ids and redacted ``f.req`` are recorded
    (before that click only submits are aborted). A copy/import RPC is therefore observed
    without being executed unless it is named with ``--allow-rpc`` on a later run;
  * ``SubmitWatch`` (production) observes the submit probe as a backstop;
  * ``gflow credits user`` is read before the run and, in a ``finally``, after it; a drop or
    an unreadable balance exits 4.

BILLED, opt-in only: ``--allow-one-submit`` lets exactly ONE ``eb1hJf`` through, and only one
whose start-frame slot holds ``--source-media-id`` and whose model field is a Lite key
(:class:`OneSubmit`, :func:`i2v_slots`); any second submit and any
other submit rpc is still aborted. Before Send the settings pane's quote is read: unreadable or
above ``--max-quote`` (default 10) and nothing is sent. Then the ``eb1hJf`` reply and the app's
own ``jwpduf`` poll are recorded until the clip is done or failed, and a balance drop larger than
the quote exits 4. ``--check-media <id>`` (credit-free, submits still aborted) then reads the
project listing (``Zzl0ze``), Flow's record for the clip and downloads the file.

Pre-registered readings (written before the first run):
  * source token among the target picker's options (any of the three ways): the picker
    lists other projects' assets; else, with the control offering it in the source
    project, the picker is project-scoped for that way of looking.
  * selector not found: says nothing about the selector's existence (the structural
    inventory is recorded instead).
  * submit probe body carries the source media id: the app itself sends a foreign id in
    ``eb1hJf``; it says nothing about whether Flow would accept and bill it (unmeasured
    without a billed submit, which only ``--allow-one-submit`` sends).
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
from urllib.parse import parse_qs, unquote_plus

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
from gflow_cli.api.transports._mc_settings_pane import (  # noqa: E402
    CREDIT_QUOTE_LABEL,
    SETTINGS_PANE,
    read_credit_label,
)
from gflow_cli.api.transports.batchexecute import generation_record, parse_frames  # noqa: E402
from gflow_cli.api.transports.direct_http._parse import (  # noqa: E402
    existing_record,
    failed_record,
)
from gflow_cli.api.transports.migrated_composer import MigratedComposer  # noqa: E402
from gflow_cli.api.transports.migrated_recover import read_clip_record  # noqa: E402
from gflow_cli.api.video import GenerateVideoRequest, Mode, VideoModel  # noqa: E402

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


_LITE_KEY = re.compile(r"(?:^|_)lite(?:_|$)")


def i2v_slots(body: str) -> tuple[str, str] | None:
    """``(model key, start media id)`` of an ``eb1hJf`` body, read from their own fields.

    The payload is ``[[item], ctx, batch]`` with the key at ``item[1]`` and the start frame's
    media id at ``item[4][1]`` (``frame_builder.build_i2v_body``). ``None`` if unreadable.
    """
    try:
        frames = json.loads(parse_qs(body)["f.req"][0])
        (rpcid, payload, *_rest) = frames[0][0]
        if rpcid != "eb1hJf":
            return None
        item = json.loads(payload)[0][0]
        key, start = item[1], item[4][1]
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    return (key, start) if isinstance(key, str) and isinstance(start, str) else None


class OneSubmit:
    """``--allow-one-submit``: lets exactly ONE image-to-video submit through, and only one
    that is ``eb1hJf`` alone, names the cross-project source media id and a Lite key."""

    def __init__(self, *, enabled: bool, source_media_id: str) -> None:
        self.left = 1 if enabled else 0
        self.source_media_id = source_media_id

    def take(self, url: str, body: str) -> bool:
        if not (self.left and self.source_media_id and request_rpcids(url, body) == ["eb1hJf"]):
            return False
        slots = i2v_slots(body)
        if slots and _LITE_KEY.search(slots[0]) and slots[1] == self.source_media_id:
            self.left = 0
            return True
        return False


def should_abort(
    url: str,
    body: str,
    *,
    strict: bool,
    allow: frozenset[str],
    one: OneSubmit | None = None,
) -> bool:
    """Fail closed. Non-strict: abort a submit. Strict: abort any batchexecute not all reads.

    A submit goes through only when ``one`` grants its single allowance.
    """
    try:
        if is_submit_request(url, body):
            return not (one is not None and one.take(url, body))
        if strict and "aisandbox-pa.googleapis.com" in url:
            return True  # flow.google.com sends no aisandbox call from the editor; any is new
        if strict and "batchexecute" in url:
            ids = request_rpcids(url, body)
            return not ids or not set(ids) <= (READ_RPCS | allow)
        return False
    except Exception as exc:  # noqa: BLE001 - the guard must never let a request through on error
        log.warning("spike_1602.guard_error_aborting", error=type(exc).__name__)
        return True


def option_index(options: list[str], token: str | None) -> int | None:
    """Where ``token`` is among the picker's option tokens, or ``None``."""
    if not token:  # an unloaded thumbnail reads as "": it must never match
        return None
    return options.index(token) if token in options else None


def allowed_drop(findings: dict[str, Any], *, allow_one_submit: bool) -> int:
    """The balance drop a run may show: the quote of the one submit it sent, else 0."""
    quote = findings.get("quote_before_send")
    return quote if allow_one_submit and findings.get("sent_submits") and quote else 0


def verdict(
    findings: dict[str, Any], before: int, after: int | None, *, allow_one_submit: bool
) -> int:
    """Exit code: 4 for an unreadable balance or a drop beyond the allowance, 1 for an error."""
    limit = allowed_drop(findings, allow_one_submit=allow_one_submit)
    if after is None or before - after > limit:
        step("STOP", f"credit balance dropped beyond {limit} or unreadable after the run")
        return 4
    return 1 if "error" in findings else 0


def collect(a: Any, findings: dict[str, Any], session: Any) -> None:
    """Run the session, recording a failure in ``findings`` instead of raising."""
    try:
        asyncio.run(session(a, findings))  # writes into findings as it goes
    except Exception as exc:  # noqa: BLE001 - record the failure shape, then read credits
        log.warning("spike_1602.session_failed", error=type(exc).__name__)
        findings["error"] = f"{type(exc).__name__}: {str(exc)[:400]}"


def redact(text: str, names: dict[str, str]) -> str:
    """Replace known ids with their role and every other UUID with ``<uuid>``."""
    for value, role in names.items():
        text = text.replace(value, f"<{role}>")
    text = re.sub(r"(?<![A-Za-z])at=[^&]+", "at=<at>", text)
    text = re.sub(r"0cAF[A-Za-z0-9_-]{20,}", "<recaptcha>", text)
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


async def _open_editor(
    composer: MigratedComposer, page: Any, project: str, *, max_credits: int | None = None
) -> int | None:
    await page.goto(f"https://flow.google.com/project/{project}", wait_until="domcontentloaded")
    kind = await composer.ensure_editor_for(page, project, needs_classic=True)
    refuse_agent_only(kind)
    request = GenerateVideoRequest(
        prompt="spike 1602",
        mode=Mode.I2V,
        model=VideoModel.VEO_3_1_LITE,  # Flow's cheapest i2v model on this account
        start_image=Path("unused.png"),
        max_credits=max_credits,  # set: the pane's quote is read and capped here
    )
    return await composer.apply_video_settings(page, request)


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


async def _session(a: argparse.Namespace, f: dict[str, Any]) -> None:  # noqa: PLR0915 - one linear probe
    allow = frozenset(a.allow_rpc)
    state: dict[str, Any] = {"strict": False}
    names = {a.project: "target", a.source_project: "source", a.source_media_id: "source_media"}
    f.update(rpcs=[], aborted=[], uptedb=[], sent_submits=[])
    one = OneSubmit(enabled=a.allow_one_submit, source_media_id=a.source_media_id)
    replies: list[tuple[list[str], str]] = []

    async with build_client(resolve_profile_dir(a.profile)) as client:
        context = client._context  # noqa: SLF001 - spike drives the live context
        assert context is not None

        def decide(req: Any) -> str:
            """``send`` (the one allowed submit), ``abort`` or ``continue``; records each."""
            url, body = str(req.url), req.post_data or ""  # read here: an error fails closed
            ids = request_rpcids(url, body) if "batchexecute" in url else []
            f["rpcs"].append({"phase": state.get("phase"), "ids": ids})
            if "UpteDb" in ids:
                f["uptedb"].append(
                    {"phase": state.get("phase"), "freq": redact(unquote_plus(body), names)[:400]}
                )
            if is_submit_request(url, body) and not should_abort(
                url, body, strict=state["strict"], allow=allow, one=one
            ):
                f["sent_submits"].append(
                    {
                        "phase": state.get("phase"),
                        "ids": ids,
                        "freq": redact(unquote_plus(body), names)[:900],
                    }
                )
                step("SENT", f"the one allowed submit: {ids}")
                return "send"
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
                return "abort"
            return "continue"

        async def guard(route: Any) -> None:
            try:
                action = decide(route.request)
            except Exception as exc:  # noqa: BLE001 - never let a request through on error
                log.warning("spike_1602.guard_error_aborting", error=type(exc).__name__)
                f["aborted"].append({"phase": state.get("phase"), "error": type(exc).__name__})
                action = "abort"
            if action == "abort":
                await route.abort()
            else:
                await route.continue_()

        def routed(url: str) -> bool:
            return "batchexecute" in url or "aisandbox-pa.googleapis.com" in url

        await context.route(routed, guard)

        async def on_response(resp: Any) -> None:
            if "batchexecute" not in resp.url or state.get("phase") not in (
                "submit",
                "after",
                "verify",
            ):
                return
            try:
                ids = request_rpcids(resp.url, resp.request.post_data or "")
                if {"eb1hJf", "jwpduf", "Zzl0ze"} & set(ids):
                    replies.append((ids, await resp.text()))
            except Exception as exc:  # noqa: BLE001 - a lost reply is recorded, not fatal
                log.warning("spike_1602.reply_unreadable", error=type(exc).__name__)

        context.on("response", on_response)
        page = await context.new_page()
        composer = MigratedComposer()
        if a.check_media:
            state["phase"] = "verify"
            await _verify_clip(a, f, page, replies)
            return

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
        # Q3: the asset page's own overflow menu and its share dialog, read-only (strict).
        state["strict"] = True
        more = page.locator("button:visible").filter(has=_ligature(page, "more_vert"))
        f["asset_more_vert_buttons"] = await more.count()
        f["asset_menu"] = []
        for k in range(min(await more.count(), 3)):
            try:
                await more.nth(k).click(timeout=4000)
            except Exception as exc:  # noqa: BLE001 - an occluded button is recorded, not fatal
                log.warning("spike_1602.asset_menu_click_failed", index=k, error=type(exc).__name__)
                f["asset_menu"].append({"error": type(exc).__name__})
                await page.keyboard.press("Escape")
                continue
            await page.wait_for_timeout(1500)
            opts = await page.evaluate(_OVERLAY_OPTIONS_JS)
            f["asset_menu"].append([{"role": o["role"], "icons": o["icons"]} for o in opts])
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(600)
        share = page.locator("button:visible").filter(has=_ligature(page, "share"))
        f["share_buttons"] = await share.count()
        if await share.count():
            try:
                await share.first.click(timeout=4000)
            except Exception as exc:  # noqa: BLE001 - recorded, not fatal
                log.warning("spike_1602.share_click_failed", error=type(exc).__name__)
                f["share_error"] = type(exc).__name__
            await page.wait_for_timeout(2500)
            dialog = await page.evaluate(
                _INVENTORY_JS, "[role='dialog'], .cdk-overlay-container .cdk-overlay-pane"
            )
            f["share_dialog"] = [
                {k: e[k] for k in ("tag", "role", "cls", "icons")}
                for e in dialog
                if e["tag"] != "mat-icon"
            ]
            f["share_menu"] = [
                {"role": o["role"], "icons": o["icons"]}
                for o in await page.evaluate(_OVERLAY_OPTIONS_JS)
            ]
            await page.keyboard.press("Escape")
        state["strict"] = False

        # Q1 control: the source project's own picker offers its image.
        state["phase"] = "control_picker"
        await _open_editor(composer, page, a.source_project)
        picker = await composer._open_frame_picker(page, "Start")  # noqa: SLF001
        ctrl_all = await _options(page)
        ctrl_search = await _search(page, picker, a.source_caption)
        f["control"] = {
            "unfiltered": len(ctrl_all),
            "unfiltered_has_source": option_index(ctrl_all, src_token) is not None,
            "search": len(ctrl_search),
            "search_has_source": option_index(ctrl_search, src_token) is not None,
        }
        await page.keyboard.press("Escape")

        # Q1: the target project's picker, three ways.
        state["phase"] = "target_picker"
        f["quote_settings"] = await _open_editor(
            composer, page, a.project, max_credits=a.max_quote if a.allow_one_submit else None
        )
        picker = await composer._open_frame_picker(page, "Start")  # noqa: SLF001
        f["picker_inventory"] = await page.evaluate(_INVENTORY_JS, PICKER)
        unfiltered = await _options(page)
        searched = await _search(page, picker, a.source_caption)
        f["target"] = {
            "unfiltered": len(unfiltered),
            "unfiltered_has_source": option_index(unfiltered, src_token) is not None,
            "unfiltered_in_target_grid": sum(t in tgt_tokens for t in unfiltered),
            "search": len(searched),
            "search_has_source": option_index(searched, src_token) is not None,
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
                "has_source": option_index(after, src_token) is not None,
                "in_source_grid": sum(t in src_tokens for t in after),
                "in_target_grid": sum(t in tgt_tokens for t in after),
            }
            index = option_index(after, src_token)
            if index is not None:
                # Q3/Q2: click the foreign option under the STRICT guard.
                state["phase"], state["strict"] = "pick_foreign", True
                opt = page.locator(f"{PICKER} {PICKER_OPTION}").nth(index)
                await opt.click(timeout=4000)
                await page.wait_for_timeout(6000)
                confirm = page.locator("button.detail-add-to-prompt-btn")
                if await confirm.count() and await confirm.first.is_visible():
                    await confirm.first.click(timeout=4000)
                    await page.wait_for_timeout(4000)
                bound = [str(t) for t in await page.evaluate(_BOUND_ASBS_JS, BOUND_CHIP)]
                f["bound_chips"] = len(bound)
                bound_source = option_index(bound, src_token) is not None
                f["bound_is_source_token"] = bound_source
        if not bound_source:
            await page.keyboard.press("Escape")

        if a.allow_one_submit and bound_source:
            await _billed_submit(a, f, state, composer, page, replies)
            return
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
        return


async def _read_quote(composer: MigratedComposer, page: Any) -> int | None:
    """Flow's pre-submit price label, read in the settings pane, which is then closed."""
    await composer._open_pane(page)  # noqa: SLF001
    try:
        return await read_credit_label(page.locator(SETTINGS_PANE), CREDIT_QUOTE_LABEL)
    finally:
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(600)


def _record(rpcid: str, text: str, workflow_id: str | None = None) -> Any:
    if workflow_id:
        return existing_record(text, rpcid, workflow_id) or failed_record(text, rpcid, workflow_id)
    payloads = [p for frame, p in parse_frames(text) if frame == rpcid]
    return generation_record(rpcid, payloads[0]) if payloads else None


def _summary(rec: Any) -> dict[str, Any] | None:
    if rec is None:
        return None
    return {
        "media_id": rec.media_id,
        "workflow_id": rec.workflow_id,
        "status": rec.status,
        "done": rec.is_done,
        "failed": rec.is_failed,
        "error_code": rec.error_code,
        "error_message": (rec.error_message or "")[:200],
        "has_video_url": bool(rec.video_url),
    }


async def _billed_submit(  # noqa: PLR0913 - one linear probe
    a: argparse.Namespace,
    f: dict[str, Any],
    state: dict[str, Any],
    composer: MigratedComposer,
    page: Any,
    replies: list[tuple[list[str], str]],
) -> None:
    """The ONE billed submit: quote first, then the reply, the poll, the listing, the file."""
    state["phase"], state["strict"] = "quote", True
    quote = await _read_quote(composer, page)
    f["quote_before_send"] = quote
    if quote is None or quote > a.max_quote:
        f["billed"] = f"not sent: quote {quote} unreadable or above {a.max_quote}"
        step("STOP", f["billed"])
        return
    state["phase"] = "submit"
    await page.locator(COMPOSER).first.click(timeout=4000)
    await page.keyboard.insert_text("a slow push-in on the lighthouse, waves below")
    await page.wait_for_timeout(800)
    send = page.locator("button").filter(has=_ligature(page, "arrow_forward")).first
    await send.click(timeout=6000)
    submit_rec = None
    for _ in range(120):
        hits = [t for ids, t in replies if "eb1hJf" in ids]
        if hits:
            f["submit_reply_head"] = redact(hits[0], {a.project: "target"})[:600]
            submit_rec = _record("eb1hJf", hits[0])
            break
        await page.wait_for_timeout(500)
    f["submit_record"] = _summary(submit_rec)
    state["phase"] = "after"
    if submit_rec is None or not submit_rec.workflow_id:
        f["billed"] = "sent; no readable eb1hJf record"
        return
    final = None
    deadline = time.monotonic() + a.poll_s
    while time.monotonic() < deadline and final is None:
        for ids, text in list(replies):
            if "jwpduf" in ids:
                rec = _record("jwpduf", text, submit_rec.workflow_id)
                if rec is not None and (rec.is_done or rec.is_failed):
                    final = rec
        await page.wait_for_timeout(3000)
    f["poll_record"] = _summary(final)
    f["new_media_id"] = (final or submit_rec).media_id
    f["billed"] = "sent"


async def _verify_clip(
    a: argparse.Namespace, f: dict[str, Any], page: Any, replies: list[tuple[list[str], str]]
) -> None:
    """Credit-free: the project listing (Zzl0ze) names the clip, Flow's record, the file."""
    media_id = a.check_media
    replies.clear()
    await page.goto(f"https://flow.google.com/project/{a.project}", wait_until="domcontentloaded")
    await page.wait_for_timeout(8000)
    listing = [t for ids, t in replies if "Zzl0ze" in ids]
    f["listing_replies"] = len(listing)
    f["listing_names_clip"] = any(media_id in t for t in listing)
    f["grid_has_clip"] = bool(await page.locator(f"[data-media-id='{media_id}']").count())
    record = await read_clip_record(page, project_id=a.project, media_id=media_id)
    f["clip_record"] = _summary(record)
    if record is not None and record.video_url:
        resp = await page.context.request.get(record.video_url)
        body = await resp.body()
        f["download"] = {
            "status": resp.status,
            "bytes": len(body),
            "content_type": resp.headers.get("content-type", ""),
            "size_matches_record": record.size_bytes in (None, len(body)),
        }
        out = default_out_path(f"spike_1602_clip_{media_id[:8]}", ".mp4")
        out.write_bytes(body)
        f["download"]["file"] = out.name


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
    ap.add_argument(
        "--allow-one-submit",
        action="store_true",
        help="BILLED: let exactly one eb1hJf naming the source media id through",
    )
    ap.add_argument("--max-quote", type=int, default=10, help="refuse to send above this quote")
    ap.add_argument("--poll-s", type=float, default=600.0)
    ap.add_argument("--check-media", default="", help="credit-free: verify a generated clip")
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
        collect(a, findings, _session)
    finally:
        after = read_credits(a.profile)
        findings.update(
            credits_before=before, credits_after=after, seconds=round(time.monotonic() - t0)
        )
        out.write_text(json.dumps(findings, indent=2), encoding="utf-8")
        step("out", str(out))
    return verdict(findings, before, after, allow_one_submit=a.allow_one_submit)


if __name__ == "__main__":
    sys.exit(main())
