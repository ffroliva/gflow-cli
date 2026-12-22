"""Drive Flow's video-to-video edit surface on ``flow.google.com`` (RPC ``jIps6``).

Two empirically measured paths share one ``jIps6`` request check:

1. **Local video file** (Main Composer ``Ingredients``): uploads the clip and any local
   ``--ref`` images (0-5) through the shared toolbar uploader, attaches the clip and the
   references as ``@`` mentions, configures ``Omni`` / aspect / resolution / ``x1``, reads
   the pre-submit credit quote once the clip is attached, and observes ``jIps6``.
2. **Existing Flow ``MEDIA_ID``** (Clip Editor ``/project/<pid>/edit/<MEDIA_ID>``):
   uploads any local ``--ref`` images on the project page first, opens the clip editor,
   resolves the clip's current workflow id from ``Zzl0ze`` (the extend port's reader),
   selects the Omni model, attaches the references and the prompt, reads the quote from
   the model menu, and observes ``jIps6``.

While either path prepares the request, every billed submit RPC the page might send is
aborted (the extend port's pre-submit hold); the credit cap is enforced before the click.
"""

# pyright: reportPrivateUsage=false
from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any, cast

import structlog

from gflow_cli.api._engine import retryable_engine_errors
from gflow_cli.api.credit_cap import enforce_credit_cap, parse_credit_quote
from gflow_cli.api.dto import GenerationCheckpoint
from gflow_cli.api.submit_policy import mark_possibly_billed, overruled_by_stray_submit
from gflow_cli.api.transports._mc_common import (
    _CARET_TO_END_JS,
    ASPECT_LIGATURE,
    COMPOSER,
    COMPOSER_CHIP_SELECTORS,
    DIRECT_COMMAND_SUBMIT_RPC,
    IMAGE_STATUS_SUBMIT_RPC,
    IMAGE_SUBMIT_RPC,
    INGREDIENTS_LIGATURE,
    MENTION_CHIP,
    MENU_ITEM,
    OVERLAY,
    PICKER_CONFIRM,
    PICKER_OPTION,
    SUBMIT_RPCS,
    VIDEO_MODEL_MENU_MATCHERS,
    SubmitWatch,
    _model_picker_absent,
    _outcome_unknown,
    _select_resolution,
)
from gflow_cli.api.transports._mc_direct_command import (
    ensure_direct_command,
    is_direct_command_surface,
)
from gflow_cli.api.transports._mc_multi_submit import finish_video_results
from gflow_cli.api.transports._mc_page_guards import (
    insert_prompt_text,
    normalize_prompt,
    read_prompt_text,
)
from gflow_cli.api.transports._mc_settings_pane import CREDIT_QUOTE_LABEL, SETTINGS_PANE
from gflow_cli.api.transports._mc_upload_video import upload_video_for_mention
from gflow_cli.api.transports.migrated_composer import (
    MigratedComposer,
    attach_submit_evidence,
    finish_video_result,
)
from gflow_cli.api.transports.migrated_extend import (
    _VIDEO_INGEST_POLL_S,
    EXTEND_SUBMIT_RPC,
    QUOTE_SETTLE_S,
    VIDEO_INGEST_READY_BUDGET_S,
    _anchor,
    _at,
    _check_extend_reference_ids,
    _confirm_editor,
    _decode_rpc_frames,
    _single_extend_entry,
    _source_clip,
    batch_rpcids,
    holding_early_submits,
    require_video_source,
    validate_upload_files,
)
from gflow_cli.api.transports.migrated_extend import (
    EXTEND_PROMPT as CLIP_EDITOR_PROMPT,
)
from gflow_cli.api.transports.migrated_extend import (
    EXTEND_SUBMIT as CLIP_EDITOR_SUBMIT,
)
from gflow_cli.api.video import (
    Aspect,
    EditVideoRequest,
    VideoModel,
    VideoResult,
    VideoStarted,
    VideoStartedCallback,
)
from gflow_cli.errors import (
    ConfigurationError,
    FlowHostMigratedError,
    GFlowError,
    ReferenceNotFoundError,
    UiSelectorDriftError,
    WireFormatError,
    nothing_submitted,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence
    from pathlib import Path

    from playwright.async_api import Page

    from gflow_cli.api.dto import GenerationCheckpointObserver
    from gflow_cli.api.transports.migrated_composer import ClipSaver

log = structlog.get_logger(__name__)

EDIT_SUBMIT_RPC = "jIps6"
#: A billed submit that is not the edit: the source was not bound, or the wrong surface.
_WRONG_SUBMIT_RPCS = (frozenset(SUBMIT_RPCS) - {DIRECT_COMMAND_SUBMIT_RPC}) | {
    EXTEND_SUBMIT_RPC,
    IMAGE_SUBMIT_RPC,
    IMAGE_STATUS_SUBMIT_RPC,
}
_EDIT_SUBMIT_WATCH_RPCS = SubmitWatch._RPCS | {EDIT_SUBMIT_RPC}
#: Every RPC that bills: none may leave the page while the edit is being prepared.
_EDIT_HELD_RPCS = (_EDIT_SUBMIT_WATCH_RPCS | _WRONG_SUBMIT_RPCS) - {DIRECT_COMMAND_SUBMIT_RPC}
_ASPECT_INDEX_TO_ENUM: dict[int, Aspect] = {1: Aspect.PORTRAIT, 2: Aspect.LANDSCAPE}
_EDIT_MODEL_PREFIX: dict[VideoModel, str] = {
    VideoModel.OMNI_1_2_FLASH: "macaron_cookie_edit",
    VideoModel.OMNI_FLASH: "abra_edit",
}

MAIN_COMPOSER_SELECTOR = f"flow-prompt-box {COMPOSER}"
CHIP_CONTAINER_SELECTOR = "flow-prompt-box button.chip-container"
VIDEO_CHIP_SELECTOR = "flow-prompt-box button.chip-container:has(mat-icon:text-is('videocam'))"
MAIN_MENTION_CHIP_SELECTOR = f"flow-prompt-box {MENTION_CHIP}"
MAIN_CREDIT_LABEL = f"{SETTINGS_PANE} {CREDIT_QUOTE_LABEL}"

CLIP_EDITOR_BOX = "flow-edit-video-prompt-box"
CLIP_EDITOR_MODEL_TRIGGER = f"{CLIP_EDITOR_BOX} button:has(mat-icon:text-is('arrow_drop_down'))"
#: Shown instead of the menu trigger when the editor offers no model choice (#1996).
CLIP_EDITOR_MODEL_CHIP = f"{CLIP_EDITOR_BOX} mat-icon.model-chip-icon + span"
CLIP_EDITOR_OWN_CREDIT_LABEL = f"{CLIP_EDITOR_BOX} flow-credit-cost-label"
CLIP_EDITOR_TOOLTIP_CREDIT_LABEL = "[role='tooltip'] flow-credit-cost-label"
#: The clip editor's own quote: in the prompt box, or in the submit button's tooltip (#1996).
#: A miss is ``None``, so an active cap refuses.
CLIP_EDITOR_CREDIT_LABEL = f"{CLIP_EDITOR_OWN_CREDIT_LABEL}, {CLIP_EDITOR_TOOLTIP_CREDIT_LABEL}"

_CAP_ROUTE = "flow.google.com video edit"


# --- input validation ----------------------------------------------------------


def refuse_references_on_existing_clip(
    source_media_id: str | None, reference_images: tuple[Path, ...] | list[str]
) -> None:
    """Exit 11 (charged ``no``) for reference images with a clip already in the project.

    The clip editor's ``@`` opens an asset browser whose listing of a fresh upload is not
    measured yet (docs/superpowers/spikes/2026-11-25-clip-editor-references-asset-browser.md),
    so this combination is refused before any upload, project or browser.
    """
    if source_media_id is None or not reference_images:
        return
    raise ConfigurationError(
        detail=(
            "reference images are not ported to editing an existing clip yet: "
            f"media {source_media_id} would be edited in Flow's clip editor, where gflow "
            "cannot attach a reference yet"
        ),
        remediation_hint=(
            f"Download the clip first (`gflow data download {source_media_id} --out DIR`), "
            "then pass the downloaded file as SOURCE with your --ref images. Nothing was "
            "uploaded or charged."
        ),
    )


def refuse_count_on_existing_clip(source_media_id: str | None, count: int) -> None:
    """Exit 36 (charged ``no``) for ``--count > 1`` when editing an existing Flow clip."""
    if source_media_id is None or count <= 1:
        return
    raise FlowHostMigratedError(
        detail=(
            "flow.google.com's clip editor has no output count toggle; "
            f"--count {count} is only supported when editing a local video file"
        ),
        remediation_hint=(
            f"Drop --count (use 1), or download the clip first (`gflow data download "
            f"{source_media_id} --out DIR`) and pass the local file with --count {count}."
        ),
        retryable=False,
        next_action="fix_input",
    )


async def validate_edit_inputs(request: EditVideoRequest) -> None:
    """Refuse (nothing charged) an edit Flow must not be sent, before any project exists.

    Exit 36 for an option the clip editor does not offer, exit 11 for a local file that
    cannot be uploaded or for references with an existing clip. Called at each edge (CLI,
    worker) and again at the client entry.
    """
    refuse_references_on_existing_clip(request.source_media_id, request.reference_images)
    refuse_count_on_existing_clip(request.source_media_id, request.count)
    if request.source_media_id is not None and request.resolution == "360p":
        raise FlowHostMigratedError(
            detail=(
                "editing an existing Flow media UUID in the clip editor has no 360p toggle; "
                "--resolution 360p is only supported when editing a local video file"
            ),
            remediation_hint=(
                "Drop --resolution (or use --resolution 720p) when editing an existing media UUID, "
                "or pass a local video file path for 360p."
            ),
        )
    await validate_upload_files(request.source_video, request.reference_images)


# --- jIps6 request check ---------------------------------------------------------


def _check_model_key(
    model_key: Any,
    *,
    expected_model: VideoModel | None,
    expected_resolution: str | None,
    route: str,
) -> GFlowError | None:
    if not isinstance(model_key, str) or "_edit" not in model_key:
        return WireFormatError(
            detail=(
                f"migrated host: {EDIT_SUBMIT_RPC} carried model key {model_key!r} instead of "
                "an edit model key — refused"
            ),
            route=route,
        )
    if expected_model is not None:
        prefix = _EDIT_MODEL_PREFIX.get(expected_model)
        if prefix and not model_key.startswith(prefix):
            return WireFormatError(
                detail=(
                    f"migrated host: requested {expected_model.value} ({prefix}*) but "
                    f"{EDIT_SUBMIT_RPC} carried {model_key!r} — refused"
                ),
                route=route,
            )
    is_360p = model_key.endswith("_360p")
    if (expected_resolution == "360p") != is_360p and expected_resolution is not None:
        return WireFormatError(
            detail=(
                f"migrated host: requested {expected_resolution} video edit but "
                f"{EDIT_SUBMIT_RPC} carried {model_key!r} — refused"
            ),
            route=route,
        )
    return None


def _check_aspect(
    idx: Any, *, expected_aspect: Aspect | None, clip_editor: bool, route: str
) -> GFlowError | None:
    if expected_aspect is None:
        return None
    actual = _ASPECT_INDEX_TO_ENUM.get(idx) if isinstance(idx, int) else None
    if actual is None:
        return WireFormatError(
            detail=(
                f"migrated host: requested {expected_aspect.value} video edit but could not "
                f"read the aspect in {EDIT_SUBMIT_RPC} ({idx!r}) — refused"
            ),
            route=route,
        )
    if actual is expected_aspect:
        return None
    if clip_editor:
        return FlowHostMigratedError(
            detail=(
                f"the source clip is {actual.value} and flow.google.com edits existing clips "
                f"in the source's aspect; --aspect {expected_aspect.value} does not match — "
                "refused"
            ),
            remediation_hint=(
                "Drop --aspect when editing an existing Flow media UUID, or pass a local video "
                "file to change output aspect in the main composer."
            ),
            retryable=False,
            next_action="fix_input",
        )
    return WireFormatError(
        detail=(
            f"migrated host: requested {expected_aspect.value} video edit but {EDIT_SUBMIT_RPC} "
            f"carried {actual.value} — refused"
        ),
        route=route,
    )


def edit_request_entry_count(rpcids: Sequence[str] | str, body: str) -> int:
    """Count submission entries carried by one ``batchexecute`` POST for submit RPC(s)."""
    candidates = (rpcids,) if isinstance(rpcids, str) else tuple(dict.fromkeys(rpcids))
    total = 0
    for rpcid in candidates:
        for frame in _decode_rpc_frames(rpcid, body):
            entries = _at(frame, 0)
            if isinstance(entries, list):
                total += len(cast("list[Any]", entries))
    return total


def _edit_entries(
    body: str, *, route: str, rpc: str, expected_count: int
) -> tuple[list[Any], GFlowError | None]:
    if expected_count <= 1:
        entry, err = _single_extend_entry(body, route=route, rpc=rpc)
        return ([entry] if err is None else []), err
    frames = _decode_rpc_frames(rpc, body)
    collected: list[Any] = []
    for frame in frames:
        entries = _at(frame, 0)
        if not isinstance(entries, list) or not entries:
            collected.clear()
            break
        collected.extend(cast("list[Any]", entries))
    if 1 <= len(collected) <= expected_count:
        return collected, None
    return [], WireFormatError(
        detail=(
            f"migrated host: expected 1..{expected_count} {rpc} edit entries for "
            f"--count {expected_count}, saw {len(collected)} — refused"
        ),
        route=route,
    )


def _validate_edit_entry(  # noqa: PLR0913
    entry: Any,
    *,
    workflow_id: str,
    expected_model: VideoModel | None,
    expected_resolution: str | None,
    expected_aspect: Aspect | None,
    expected_reference_ids: tuple[str, ...],
    clip_editor: bool,
    route: str,
) -> GFlowError | None:
    found_wf = _at(entry, 0, 1)
    if found_wf != workflow_id:
        return WireFormatError(
            detail=(
                f"migrated host: {EDIT_SUBMIT_RPC} targeted workflow {found_wf!r}, not "
                f"{workflow_id} — refused"
            ),
            route=route,
        )
    return (
        _check_model_key(
            _at(entry, 2),
            expected_model=expected_model,
            expected_resolution=expected_resolution,
            route=route,
        )
        or _check_aspect(
            _at(entry, 3),
            expected_aspect=expected_aspect,
            clip_editor=clip_editor,
            route=route,
        )
        or _check_extend_reference_ids(
            entry,
            expected_reference_ids=expected_reference_ids,
            route=route,
            rpc=EDIT_SUBMIT_RPC,
        )
    )


def edit_request_problem(  # noqa: PLR0913
    rpcid: str,
    body: str,
    *,
    workflow_id: str,
    expected_model: VideoModel | None = None,
    expected_resolution: str | None = None,
    expected_aspect: Aspect | None = None,
    expected_reference_ids: tuple[str, ...] = (),
    expected_count: int = 1,
    clip_editor: bool = False,
) -> GFlowError | None:
    """Return a pre-submit refusal error if *body* does not match this V2V edit request."""
    route = f"batchexecute:{rpcid}"
    if rpcid in _WRONG_SUBMIT_RPCS:
        return WireFormatError(
            detail=(
                f"migrated host: video edit submitted on {rpcid} instead of {EDIT_SUBMIT_RPC} — "
                "the source video was not bound; refused"
            ),
            route=route,
        )
    if rpcid != EDIT_SUBMIT_RPC:
        return None
    entries, entry_err = _edit_entries(
        body, route=route, rpc=EDIT_SUBMIT_RPC, expected_count=expected_count
    )
    if entry_err is not None:
        return entry_err
    for entry in entries:
        verdict = _validate_edit_entry(
            entry,
            workflow_id=workflow_id,
            expected_model=expected_model,
            expected_resolution=expected_resolution,
            expected_aspect=expected_aspect,
            expected_reference_ids=expected_reference_ids,
            clip_editor=clip_editor,
            route=route,
        )
        if verdict is not None:
            return verdict
    return None


def batch_edit_request_problem(  # noqa: PLR0913
    rpcids: list[str],
    body: str,
    *,
    workflow_id: str,
    expected_model: VideoModel | None = None,
    expected_resolution: str | None = None,
    expected_aspect: Aspect | None = None,
    expected_reference_ids: tuple[str, ...] = (),
    expected_count: int = 1,
    clip_editor: bool = False,
) -> GFlowError | None:
    """Check every RPC frame in a (possibly batched) ``batchexecute`` request."""
    for rpcid in batch_rpcids(rpcids, body):
        verdict = edit_request_problem(
            rpcid,
            body,
            workflow_id=workflow_id,
            expected_model=expected_model,
            expected_resolution=expected_resolution,
            expected_aspect=expected_aspect,
            expected_reference_ids=expected_reference_ids,
            expected_count=expected_count,
            clip_editor=clip_editor,
        )
        if verdict is not None:
            return verdict
    return None


# --- UI helpers -------------------------------------------------------------


async def _caret_to_end(page: Page, selector: str) -> None:
    await page.locator(selector).first.click(timeout=5000)
    await page.evaluate(_CARET_TO_END_JS, selector)


async def _clear_main_composer_chips(page: Page) -> None:
    """Remove leftover ingredient chips persisted in Flow's project composer draft."""
    chips = page.locator(CHIP_CONTAINER_SELECTOR)
    for _ in range(16):
        if await chips.count() == 0:
            return
        first = chips.first
        try:
            await first.hover(timeout=2000)
        except retryable_engine_errors():
            log.debug("migrated_video_edit.chip_hover_failed")
        cancel = first.locator("mat-icon:text-is('cancel')").first
        if await cancel.count():
            await cancel.click(force=True, timeout=3000)
        else:
            await first.click(timeout=3000)
        await page.wait_for_timeout(300)
    if await chips.count() > 0:
        raise UiSelectorDriftError(
            detail=(
                "migrated host: could not clear leftover ingredient chips from the "
                "composer before video edit — refusing before submit"
            ),
        )


async def _clear_editor_prompt(page: Page, selector: str) -> None:
    await page.locator(selector).first.click(timeout=5000)
    await page.keyboard.press("ControlOrMeta+a")
    await page.keyboard.press("Backspace")
    await page.wait_for_timeout(400)


_EXTENSION = re.compile(r"\.[a-z0-9]{2,4}$", re.IGNORECASE)


def _bare_name(name: str) -> str:
    """*name* compared case-insensitively, without a file extension."""
    return _EXTENSION.sub("", " ".join(name.split())).casefold()


#: After the run-unique tag (``-<8 hex>``) comes a translated media-type label or an
#: extension, neither read: only a ninth hex digit would make it another upload's tag.
_HEX = frozenset("0123456789abcdef")


def _names_option(query: str, text: str) -> bool:
    """Whether a picker option's visible *text* names the upload *query*.

    The text must start with the name through its run-unique tag (casefolded, any file
    extension stripped from *query*, whitespace normalised so a space in a file name
    survives), and the next character must not be a hex digit. Whatever follows, a
    media-type label in any language (``Video``, ``Vídeo``, ``Imagem``) or an extension,
    is ignored (AGENTS.md § Locale-Invariance). Live 2026-11-25: ``source-5e66c86fVideo``.
    """
    wanted = _bare_name(query)
    seen = " ".join(text.split()).casefold()
    if not wanted or not seen.startswith(wanted):
        return False
    return seen[len(wanted) : len(wanted) + 1] not in _HEX


#: How long a listed asset's add button may stay disabled before the attempt is retried.
_ADD_ENABLED_BUDGET_S = 5.0


async def _wait_enabled(button: Any) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _ADD_ENABLED_BUDGET_S
    while await button.is_disabled():
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(0.5)
    return True


async def _try_commit_picker_option(  # noqa: PLR0913
    page: Page,
    *,
    query: str,
    chip_selector: str,
    expect_count: int,
    offered: list[str],
) -> tuple[bool, bool]:
    """Click the one picker option naming *query*: ``(committed, still_processing)``.

    ``offered`` receives the options' visible texts, for the timeout message.
    ``still_processing`` is True when the asset is listed but the picker's confirm button
    is still disabled (Flow is still processing an upload). No Enter is pressed: in the
    edit prompt boxes Enter can submit the edit. Two options naming it are refused.
    """
    # Visible only: a pane left by an earlier attempt can still be in the DOM.
    options = page.locator(f"{OVERLAY} {PICKER_OPTION}:visible")
    texts = [" ".join(t.split()) for t in await options.all_text_contents()]
    offered[:] = texts
    hits = [i for i, text in enumerate(texts) if _names_option(query, text)]
    if len(hits) > 1:
        raise ReferenceNotFoundError(
            detail=(
                f"migrated host: the @ picker lists {len(hits)} assets named {query!r} — "
                "refusing to guess before submit"
            ),
        )
    if not hits:
        return False, False
    option = options.nth(hits[0])
    if not await option.is_visible():
        return False, False
    await option.click(timeout=4000)
    await page.wait_for_timeout(500)
    if await page.locator(chip_selector).count() >= expect_count:
        return True, False
    confirm = page.locator(PICKER_CONFIRM).first
    if await confirm.count() and await confirm.is_visible():
        if not await _wait_enabled(confirm):
            return False, True
        await confirm.click(timeout=4000)
        await page.wait_for_timeout(700)
    return await page.locator(chip_selector).count() >= expect_count, False


async def _attach_by_click(  # noqa: PLR0913
    page: Page,
    *,
    composer_selector: str,
    chip_selector: str,
    query: str,
    media_id: str,
    expect_count: int,
    what: str,
) -> None:
    """Attach an asset uploaded in this run via ``@<query>``, by clicking its option.

    A fresh upload is listed in the picker, and becomes attachable, only once Flow has
    processed it, so the picker is polled for the extend port's whole ingest budget
    rather than a few quick retries.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + VIDEO_INGEST_READY_BUDGET_S
    attempt = 0
    offered: list[str] = []
    while True:
        attempt += 1
        await _caret_to_end(page, composer_selector)
        await page.keyboard.type("@", delay=100)
        await page.wait_for_timeout(1500)
        await page.keyboard.type(query, delay=60)
        await page.wait_for_timeout(2000)
        committed, still_processing = await _try_commit_picker_option(
            page,
            query=query,
            chip_selector=chip_selector,
            expect_count=expect_count,
            offered=offered,
        )
        if committed:
            await page.keyboard.type(" ", delay=60)
            return
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(400)
        await _remove_typed_query(page, composer_selector, "@" + query)
        log.info(
            "migrated_video_edit.mention_retry",
            what=what,
            attempt=attempt,
            still_processing=still_processing,
        )
        if loop.time() >= deadline:
            raise ReferenceNotFoundError(
                detail=(
                    f"migrated host: the {what} uploaded as media {media_id} ({query!r}) did "
                    f"not attach as a chip within {VIDEO_INGEST_READY_BUDGET_S:.0f}s "
                    f"(still_processing={still_processing}); the picker offered: "
                    f"{_offered_text(offered)} — refusing before submit"
                ),
            )
        await asyncio.sleep(_VIDEO_INGEST_POLL_S)


def _offered_text(offered: list[str]) -> str:
    shown = [text if len(text) <= 60 else f"{text[:57]}..." for text in offered[:5]]
    more = f" (+{len(offered) - 5} more)" if len(offered) > 5 else ""
    return (", ".join(repr(t) for t in shown) or "<nothing>") + more


async def _stable_quote(read: Callable[[], Awaitable[int | None]]) -> int | None:
    """A quote that has held one value for :data:`QUOTE_SETTLE_S`, else ``None``.

    Called once the settings are confirmed applied. A re-price is asynchronous and may
    start late, so two quick equal reads are not proof; ``None`` makes the cap refuse.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 3 * QUOTE_SETTLE_S
    value: int | None = None
    since = loop.time()
    while True:
        quoted = await read()
        now = loop.time()
        if quoted != value:
            value, since = quoted, now
        if value is not None and now - since >= QUOTE_SETTLE_S:
            return value
        if now >= deadline:
            return None
        await asyncio.sleep(0.25)


async def _read_label(page: Page, selector: str) -> int | None:
    locator = page.locator(selector)
    try:
        first_text = await locator.first.inner_text(timeout=2000)
        count = await locator.count()
        if count <= 1:
            return parse_credit_quote(first_text)
        quotes: set[int] = set()
        for i in range(count):
            item = locator.nth(i)
            if not await item.is_visible():
                continue
            parsed = parse_credit_quote(await item.inner_text(timeout=2000))
            if parsed is None:
                return None
            quotes.add(parsed)
    except retryable_engine_errors():
        return None
    return next(iter(quotes)) if len(quotes) == 1 else None


async def _visible_items(page: Page, selector: str) -> list[Any]:
    locator = page.locator(selector)
    count = await locator.count()
    visible: list[Any] = []
    for i in range(count):
        item = locator.nth(i)
        if await item.is_visible():
            visible.append(item)
    return visible


async def _read_clip_editor_quote(page: Page) -> int | None:
    """Flow's price for the typed prompt, shown in the box or while submit is hovered."""
    try:
        if await _visible_items(page, CLIP_EDITOR_OWN_CREDIT_LABEL):
            return await _read_label(page, CLIP_EDITOR_OWN_CREDIT_LABEL)
        await page.mouse.move(0, 0)  # a pointer left on the button reopens no tooltip
        tooltips_before = await _visible_items(page, CLIP_EDITOR_TOOLTIP_CREDIT_LABEL)
        await page.locator(CLIP_EDITOR_SUBMIT).first.hover(timeout=2000)
        if await _visible_items(page, CLIP_EDITOR_OWN_CREDIT_LABEL):
            return await _read_label(page, CLIP_EDITOR_OWN_CREDIT_LABEL)
        if tooltips_before:
            return None
        tooltips_after = await _visible_items(page, CLIP_EDITOR_TOOLTIP_CREDIT_LABEL)
        if len(tooltips_after) != 1:
            return None
        return parse_credit_quote(await tooltips_after[0].inner_text(timeout=2000))
    except retryable_engine_errors():
        return None


async def _apply_main_edit_settings(
    composer: MigratedComposer,
    page: Page,
    request: EditVideoRequest,
    *,
    quote: bool,
    after_attach: bool = False,
) -> int | None:
    """Apply Main Composer video Ingredients settings; with *quote*, read the settled quote.

    *after_attach* is the second pass, run once the source clip and references are attached.
    On some accounts Flow renders no model picker at that point (nothing matches
    ``arrow_drop_down`` in the pane), so the model cannot be re-checked there. The first pass
    has already chosen the model (it reads the picker back only when Flow already had it bound), and
    the ``jIps6`` request is still checked on the wire for its model family, references, and for
    resolution and aspect when asked for (:func:`batch_edit_request_problem`): that check is the
    guard that holds on this path. So a pane with NO picker after attaching is logged and the pass
    goes on. Every other failure still stops the run: the same drift before attaching, a picker that
    is present but hidden or misbehaving, and any other refusal.
    """
    direct_chip = await ensure_direct_command(page, "videocam")
    pane = await composer._open_pane(page)
    try:
        if not direct_chip:
            await composer._select(page, pane, axis="mode", lig="videocam")
            await composer._select(page, pane, axis="submode", lig=INGREDIENTS_LIGATURE)
        try:
            await composer._select_model(page, pane, request.model)
        except UiSelectorDriftError:
            if not after_attach or not await _model_picker_absent(page, pane):
                raise
            log.warning(
                "migrated_video_edit.model_picker_absent_after_attach",
                model=request.model.value,
                note="relying on the pre-attach bind and the jIps6 wire check",
            )
        if request.aspect is not None:
            await composer._select(page, pane, axis="aspect", lig=ASPECT_LIGATURE[request.aspect])
        if request.resolution is not None:
            await _select_resolution(page, pane, request.resolution)
        await composer._select(page, pane, axis="count", text=f"x{request.count}")
        # Flow's settings-pane DOM quote (``flow-credit-cost-label``) scales linearly
        # with ``x1..x4`` as the batch total on the main generation composer (measured in
        # ``docs/superpowers/spikes/2026-11-20-credit-quote-before-submit.md``); the $0
        # edit E2E checks ``x2`` binding and non-zero live quote enforcement.
        quoted = (
            await _stable_quote(lambda: _read_label(page, MAIN_CREDIT_LABEL)) if quote else None
        )
    except BaseException:
        await composer._close_pane(page, strict=False)
        raise
    await composer._close_pane(page, strict=True)
    return quoted


async def _open_clip_editor_model_menu(page: Page) -> tuple[Any, Any]:
    """Open the clip editor's model menu: ``(trigger, menu items)``."""
    trigger = await _anchor(page, CLIP_EDITOR_MODEL_TRIGGER, named="clip editor model selector")
    await trigger.click(timeout=4000)
    items = page.locator(f"{OVERLAY} {MENU_ITEM}")
    try:
        await items.first.wait_for(state="visible", timeout=5000)
    except retryable_engine_errors() as exc:
        raise UiSelectorDriftError(
            detail="migrated host: clip editor model menu did not open (host=migrated)",
        ) from exc
    return trigger, items


def _model_matcher(model: VideoModel) -> Any:
    matcher = VIDEO_MODEL_MENU_MATCHERS.get(model)
    if matcher is None:
        raise ConfigurationError(
            detail=f"no flow.google.com menu matcher for model {model.value!r}"
        )
    return matcher


async def _select_clip_editor_model(page: Page, model: VideoModel) -> None:
    """Select *model* in the clip editor (no-op when it is already shown).

    The editor shows a menu when it offers a choice of models, and a fixed chip when it
    does not (#1996); a chip naming another model is refused.
    """
    matcher = _model_matcher(model)
    shown = await _anchor(
        page,
        f"{CLIP_EDITOR_MODEL_TRIGGER}, {CLIP_EDITOR_MODEL_CHIP}",
        named="clip editor model selector",
    )
    text = (await shown.text_content() or "").strip()
    if matcher.matches(text):
        return
    if not await page.locator(CLIP_EDITOR_MODEL_TRIGGER).count():
        raise ConfigurationError(
            detail=f"migrated host: the clip editor offers no model choice and shows {text!r}, "
            f"not {model.value!r}; nothing was submitted (host=migrated)"
        )
    trigger, items = await _open_clip_editor_model_menu(page)
    offered = [t.strip() for t in await items.all_text_contents()]
    hits = [i for i, text in enumerate(offered) if matcher.matches(text)]
    if len(hits) != 1:
        await page.keyboard.press("Escape")
        raise ConfigurationError(
            detail=(
                f"model {model.value!r} matched {len(hits)} entry/entries in the clip editor "
                f"model menu (offered: {', '.join(offered)})"
            ),
        )
    await items.nth(hits[0]).click(timeout=4000)
    await page.wait_for_timeout(400)
    shown = (await trigger.text_content() or "").strip()
    if not matcher.matches(shown):
        raise UiSelectorDriftError(
            detail=(
                f"migrated host: the clip editor shows model {shown!r} after selecting "
                f"{model.value!r} — refusing before submit (host=migrated)"
            ),
        )


async def _prompt_text(page: Page, selector: str) -> str:
    return normalize_prompt(
        await read_prompt_text(page, selector, chip_selectors=COMPOSER_CHIP_SELECTORS)
    )


async def _remove_typed_query(page: Page, selector: str, typed: str) -> None:
    """Delete a missed ``@query`` the picker left as plain text at the end of the box."""
    if (await _prompt_text(page, selector)).endswith(" ".join(typed.split())):
        for _ in typed:
            await page.keyboard.press("Backspace")


async def _require_prompt(page: Page, selector: str, prompt: str) -> None:
    """Refuse before the click unless the prompt box holds exactly *prompt* (chips aside)."""
    held = await _prompt_text(page, selector)
    if held != normalize_prompt(prompt):
        raise UiSelectorDriftError(
            detail=(
                f"migrated host: the prompt box holds {held[:80]!r}, not the edit prompt "
                "— refusing before submit (host=migrated)"
            ),
        )


async def _require_chips(page: Page, *, selector: str, count: int, what: str) -> None:
    if await page.locator(selector).count() != count:
        raise ReferenceNotFoundError(
            detail=f"migrated host: the {what} chip count changed before submit"
        )


async def _require_classic_composer(
    composer: MigratedComposer, page: Page, project_id: str
) -> None:
    if await composer.ensure_editor_for(page, project_id, needs_classic=True) == "agent_only":
        raise FlowHostMigratedError(
            detail=(
                "Flow served the agent-only composer (#799), which has no upload entry; "
                "video edit from local files is not ported to it yet"
            ),
            remediation_hint=(
                "Re-run later: Flow serves the classic composer on most loads. Editing a clip "
                "already in the project by its media id needs no upload when no --ref is given."
            ),
        )


# --- the two preparation paths ------------------------------------------------------

#: (source workflow id, reference media ids, quoted credits) — everything the submit needs.
_Prepared = tuple[str, tuple[str, ...], int | None]


async def _prepare_local_edit(
    composer: MigratedComposer, page: Page, request: EditVideoRequest, *, project_id: str
) -> _Prepared:
    assert request.source_video is not None
    await _require_classic_composer(composer, page, project_id)
    uploaded = await upload_video_for_mention(page, project_id, request.source_video)
    refs = [await composer.upload(page, project_id, ref) for ref in request.reference_images]
    await _apply_main_edit_settings(composer, page, request, quote=False)
    await composer.clear_composer(page)
    await _clear_main_composer_chips(page)
    await _attach_by_click(
        page,
        composer_selector=MAIN_COMPOSER_SELECTOR,
        chip_selector=VIDEO_CHIP_SELECTOR,
        query=uploaded.query_name,
        media_id=uploaded.media_id,
        expect_count=1,
        what="source video",
    )
    for idx, (ref_id, name) in enumerate(refs, start=1):
        await _attach_by_click(
            page,
            composer_selector=MAIN_COMPOSER_SELECTOR,
            chip_selector=MAIN_MENTION_CHIP_SELECTOR,
            query=name,
            media_id=ref_id,
            expect_count=idx,
            what="reference image",
        )
    await _caret_to_end(page, MAIN_COMPOSER_SELECTOR)
    await composer.send_prompt(page, request.prompt, append=True, selector=MAIN_COMPOSER_SELECTOR)
    await _require_prompt(page, MAIN_COMPOSER_SELECTOR, request.prompt)
    # Flow locks the duration to the attached clip: price the request as it will be sent.
    quoted = await _apply_main_edit_settings(
        composer, page, request, quote=request.max_credits is not None, after_attach=True
    )
    quoted = enforce_credit_cap(quoted=quoted, max_credits=request.max_credits, route=_CAP_ROUTE)
    await _require_chips(page, selector=VIDEO_CHIP_SELECTOR, count=1, what="source video")
    await _require_chips(
        page, selector=MAIN_MENTION_CHIP_SELECTOR, count=len(refs), what="reference image"
    )
    return uploaded.workflow_id, tuple(ref_id for ref_id, _ in refs), quoted


async def _prepare_clip_editor_edit(
    composer: MigratedComposer, page: Page, request: EditVideoRequest, *, project_id: str
) -> _Prepared:
    media_id = request.source_media_id
    assert media_id is not None
    # References are refused upstream (refuse_references_on_existing_clip).
    clip = await _source_clip(page, project_id=project_id, media_id=media_id)
    workflow_id = require_video_source(
        clip, media_id=media_id, project_id=project_id, action="video edit needs a video source"
    )
    _confirm_editor(page, project_id=project_id, media_id=media_id)
    await _anchor(page, CLIP_EDITOR_PROMPT, named="clip editor prompt box")
    model = request.model
    await _select_clip_editor_model(page, model)
    await _clear_editor_prompt(page, CLIP_EDITOR_PROMPT)
    await _caret_to_end(page, CLIP_EDITOR_PROMPT)
    await insert_prompt_text(
        page,
        request.prompt,
        selector=CLIP_EDITOR_PROMPT,
        chip_selectors=COMPOSER_CHIP_SELECTORS,
        replace=True,
    )
    await _require_prompt(page, CLIP_EDITOR_PROMPT, request.prompt)
    # After the model is confirmed and the prompt typed, with every menu closed: the quote
    # prices the request as it will be sent.
    quoted = (
        await _stable_quote(lambda: _read_clip_editor_quote(page))
        if request.max_credits is not None
        else None
    )
    quoted = enforce_credit_cap(quoted=quoted, max_credits=request.max_credits, route=_CAP_ROUTE)
    return workflow_id, (), quoted


# --- submit -----------------------------------------------------------------


def _noting_started(
    started_ids: list[str],
    *,
    on_started: VideoStartedCallback | None,
    on_checkpoint: GenerationCheckpointObserver | None,
) -> VideoStartedCallback:
    """``on_started`` that also collects the started media ids and checkpoints them."""
    workflow_ids: list[str] = []

    def note_started(started: VideoStarted) -> Awaitable[None] | None:
        if started.media_id and started.media_id not in started_ids:
            started_ids.append(started.media_id)
        if started.workflow_id and started.workflow_id not in workflow_ids:
            workflow_ids.append(started.workflow_id)
        if on_checkpoint is not None:
            on_checkpoint(
                GenerationCheckpoint(
                    phase="remote_started",
                    operation_id=workflow_ids[0] if workflow_ids else started.flow_operation_id,
                    media_ids=tuple(started_ids),
                    workflow_ids=tuple(workflow_ids),
                )
            )
        return on_started(started) if on_started is not None else None

    return note_started


def _edit_request_check(
    request: EditVideoRequest,
    workflow_id: str,
    reference_ids: Any,
    clip_editor: bool,
) -> Callable[[str, str], GFlowError | None]:
    """The wire check every ``jIps6`` submit of this edit must pass before Flow sees it."""

    def check(rpcid: str, body: str) -> GFlowError | None:
        return batch_edit_request_problem(
            [rpcid],
            body,
            workflow_id=workflow_id,
            expected_model=request.model,
            expected_resolution=request.resolution,
            expected_aspect=request.aspect,
            expected_reference_ids=reference_ids,
            expected_count=request.count,
            clip_editor=clip_editor,
        )

    return check


def _lost_reply_keys(
    request: EditVideoRequest,
    workflow_id: str,
    reference_ids: tuple[str, ...],
    clip_editor: bool,
) -> dict[str, Any]:
    """How to find the clips if the submit reply is lost (#2041). A local run's uploads are
    its own, so any clip naming one is its clip. An existing clip is shared with other
    edits of it, so its edit is matched by that version, the prompt and the click time."""
    if clip_editor:
        return {"adopt_ids": (), "adopt_edit_of": workflow_id, "adopt_prompt": request.prompt}
    return {"adopt_ids": reference_ids or (workflow_id,)}


async def _click_and_observe(  # noqa: PLR0913
    composer: MigratedComposer,
    page: Page,
    request: EditVideoRequest,
    *,
    check: Callable[[str, str], GFlowError | None],
    adopt: dict[str, Any],
    project_id: str,
    clip_editor: bool,
    direct_command: bool = False,
    poll_timeout_s: float,
    on_started: VideoStartedCallback,
    before_click: Callable[[], None] | None,
) -> list[Any]:
    """Click submit once and return one record per clip."""
    submit_rpcs: tuple[str, ...] = (
        (EDIT_SUBMIT_RPC, DIRECT_COMMAND_SUBMIT_RPC) if direct_command else (EDIT_SUBMIT_RPC,)
    )
    shared: dict[str, Any] = {
        "poll_timeout_s": poll_timeout_s,
        "on_started": on_started,
        "project_id": project_id,
        "submit_rpcs": submit_rpcs,
        "submit_selector": CLIP_EDITOR_SUBMIT if clip_editor else None,
        "request_check": check,
        **adopt,
        "before_click": before_click,
    }
    if request.count > 1:
        return await composer.submit_and_observe_many(
            page,
            expected_count=request.count,
            entry_counter=edit_request_entry_count,
            **shared,
        )
    return [await composer.submit_and_observe(page, **shared)]


async def _submit_edit_and_finish(  # noqa: PLR0913
    composer: MigratedComposer,
    page: Page,
    request: EditVideoRequest,
    prepared: _Prepared,
    *,
    project_id: str,
    clip_editor: bool,
    save: ClipSaver,
    poll_timeout_s: float,
    download: bool,
    on_started: VideoStartedCallback | None,
    on_checkpoint: GenerationCheckpointObserver | None,
    watch: SubmitWatch | None = None,
) -> VideoResult:
    workflow_id, reference_ids, quoted_credits = prepared
    direct_command = (not clip_editor) and await is_direct_command_surface(page)
    started_ids: list[str] = []
    note_started = _noting_started(started_ids, on_started=on_started, on_checkpoint=on_checkpoint)
    if on_checkpoint is not None:
        # Everything before this point is pre-submit (charged "no"); only the click is next.
        on_checkpoint(GenerationCheckpoint(phase="submit_attempted"))
    stray_seen = watch.seen if watch is not None else (lambda: False)
    # A batchexecute submit is aborted while preparing; the agent channel send is not held, so
    # one that already left would be sent a second time by this click.
    if direct_command and watch is not None and watch.agent_sent():
        error = _outcome_unknown(
            "migrated host: Flow sent a video edit before gflow clicked submit, so the click "
            "was not made (host=migrated)"
        )
        mark_possibly_billed(error)
        raise error
    try:
        # The early-submit hold ended with preparation; a stray since then overrules a `no`.
        with overruled_by_stray_submit(stray_seen):
            records = await _click_and_observe(
                composer,
                page,
                request,
                check=_edit_request_check(
                    request,
                    workflow_id,
                    reference_ids,
                    clip_editor,
                ),
                adopt=_lost_reply_keys(request, workflow_id, reference_ids, clip_editor),
                project_id=project_id,
                clip_editor=clip_editor,
                direct_command=direct_command,
                poll_timeout_s=poll_timeout_s,
                on_started=note_started,
                before_click=watch.close if watch is not None else None,
            )
    except Exception as exc:
        attach_submit_evidence(exc, quoted_credits=quoted_credits, started_ids=started_ids)
        raise

    if request.count > 1:
        return await finish_video_results(
            composer,
            page,
            records,
            project_id=project_id,
            quoted_credits=quoted_credits,
            save=save,
            download=download,
        )
    return await finish_video_result(
        composer,
        page,
        records[0],
        project_id=project_id,
        quoted_credits=quoted_credits,
        save=save,
        download=download,
    )


async def run_video_edit(  # noqa: PLR0913
    page: Page,
    request: EditVideoRequest,
    *,
    project_id: str,
    save: ClipSaver,
    poll_timeout_s: float,
    download: bool,
    on_started: VideoStartedCallback | None,
    on_checkpoint: GenerationCheckpointObserver | None = None,
    profile_dir: Path | None = None,
) -> VideoResult:
    """Drive a single video-to-video edit (local file or existing ``MEDIA_ID``)."""
    await validate_edit_inputs(request)
    composer = MigratedComposer(profile_dir=profile_dir)
    clip_editor = request.source_video is None
    log.info(
        "migrated_video_edit.dispatch",
        project_id=project_id,
        source_kind="media_id" if clip_editor else "local_file",
        ref_count=len(request.reference_images),
    )
    prepare = _prepare_clip_editor_edit if clip_editor else _prepare_local_edit
    # One watch from before the early-submit hold until the click (before_click closes it).
    with (
        SubmitWatch(page, rpcs=_EDIT_SUBMIT_WATCH_RPCS) as watch,
        overruled_by_stray_submit(watch.seen),
    ):
        async with holding_early_submits(page, rpcs=_EDIT_HELD_RPCS, noun="video edit"):
            with nothing_submitted(sent=watch.seen):
                try:
                    prepared = await prepare(composer, page, request, project_id=project_id)
                except retryable_engine_errors() as exc:  # incl. a click or wait that timed out
                    status_note = (
                        "a submit request was observed" if watch.seen() else "nothing was submitted"
                    )
                    drift = UiSelectorDriftError(
                        detail=(
                            "migrated host: a video edit control did not respond "
                            f"({type(exc).__name__}) — {status_note} (host=migrated)"
                        ),
                    )
                    if watch.seen():
                        mark_possibly_billed(drift)
                    raise drift from exc
                except GFlowError as exc:
                    # A submit that already left may bill, whatever stopped preparation.
                    if watch.seen():
                        mark_possibly_billed(exc)
                    raise
        return await _submit_edit_and_finish(
            composer,
            page,
            request,
            prepared,
            project_id=project_id,
            clip_editor=clip_editor,
            save=save,
            poll_timeout_s=poll_timeout_s,
            download=download,
            on_started=on_started,
            on_checkpoint=on_checkpoint,
            watch=watch,
        )


__all__ = [
    "CLIP_EDITOR_MODEL_TRIGGER",
    "CLIP_EDITOR_PROMPT",
    "CLIP_EDITOR_SUBMIT",
    "EDIT_SUBMIT_RPC",
    "VIDEO_CHIP_SELECTOR",
    "batch_edit_request_problem",
    "edit_request_problem",
    "refuse_count_on_existing_clip",
    "refuse_references_on_existing_clip",
    "run_video_edit",
    "validate_edit_inputs",
]
