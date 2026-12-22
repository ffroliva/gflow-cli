"""Drive Flow's migrated ``flow.google.com`` editor (Angular Material).

Supported generation paths are t2v, i2v from a local start frame, r2v from local
reference files, t2i, and i2i from local reference files.

Google is moving accounts from ``labs.google/fx/tools/flow`` onto
``flow.google.com`` (issue #639). The migrated app is the same product on a
different widget toolkit: ligatures live in ``<mat-icon>`` instead of ``<i>``,
the settings popover is a ``cdk-overlay`` pane of ``[role=radiogroup]`` /
``[role=radio]`` buttons instead of ``role=menu`` tabs, the model picker is a
``[role=menu]`` of ``[role=menuitem]``s, and the composer is a ``contenteditable``
(the ``textarea`` next to it is not clickable). On the wire it is ``batchexecute``,
not aisandbox REST: video submit is ``YhhmEf``/``eb1hJf``/``MZZa6b`` and image submit
is ``ogiZ0b``. The app
then polls ``jwpduf`` every 5 s by itself and fetches the result with ``as29s`` — so
this driver **observes** the page's own traffic and adds none. A start frame goes in
through the editor's own upload (``maseQ``) and its library picker. Recon with
measurements: ``docs/superpowers/spikes/2026-09-05-migrated-host-wire-protocol.md``,
``docs/superpowers/spikes/2026-09-05-migrated-frames-attach.md``, and
``docs/superpowers/spikes/2026-09-08-migrated-image-submit-wire.md``.

Every anchor here is structural or a Material Symbols ligature; the only text
matched is a numeric token (``8s``, ``x2``) or a product name (``Veo 3.1 - Lite``).
``aria-label`` values are translated on this host and are never used.

Selector trap recorded by the spike: Playwright's CSS ``:text-matches('\\s…')``
goes through CSS string escaping, which turns ``\\s`` into ``s`` — labels are
matched with a Python-side ``filter(has_text=re.compile(...))`` instead.
"""

# pyright: reportPrivateUsage=false
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import structlog
from playwright.async_api import (
    Locator,
    Page,
)
from playwright.async_api import (
    TimeoutError as PlaywrightTimeoutError,  # noqa: F401 # pyright: ignore[reportUnusedImport]
)

from gflow_cli.api._engine import engine_timeout_errors, retryable_engine_errors
from gflow_cli.api._flow_session import _is_target_closed  # pyright: ignore[reportPrivateUsage]
from gflow_cli.api.dto import (
    CreditsInfo,
    GeneratedImage,
    ProjectInfo,
)
from gflow_cli.api.image import (
    Model as ImageModel,  # noqa: F401 # pyright: ignore[reportUnusedImport]
)
from gflow_cli.api.submit_policy import mark_possibly_billed, overruled_by_stray_submit
from gflow_cli.api.transports import _mc_media, migrated_existing_frames
from gflow_cli.api.transports._common import (
    extract_project_id,
    flow_landing_kind,
    raise_if_known_landing,
    safe_page_url,
)
from gflow_cli.api.transports._mc_common import (
    _CLICK_POSTMORTEM_JS,
    NAVIGATION_GRACE_S,
    SubmitWatch,
    _as_list_any,
    _close_promo,
    _write_outcome_unknown,
)
from gflow_cli.api.transports._mc_common import (
    _GRID_TOKEN_JS as _GRID_TOKEN_JS,
)
from gflow_cli.api.transports._mc_common import (
    _I2V_FIRST_LAST_TOKEN as _I2V_FIRST_LAST_TOKEN,
)
from gflow_cli.api.transports._mc_common import (
    _OPTION_TITLES_JS as _OPTION_TITLES_JS,
)
from gflow_cli.api.transports._mc_common import (
    _OPTION_TOKENS_JS as _OPTION_TOKENS_JS,
)
from gflow_cli.api.transports._mc_common import (
    ABORTED_BEFORE_SEND as ABORTED_BEFORE_SEND,
)
from gflow_cli.api.transports._mc_common import (
    AGENT_MODE_CHIP as AGENT_MODE_CHIP,
)
from gflow_cli.api.transports._mc_common import (
    AGENT_MODE_CHIP_ANY as AGENT_MODE_CHIP_ANY,
)
from gflow_cli.api.transports._mc_common import (
    AGENT_ONLY_ANCHOR as AGENT_ONLY_ANCHOR,
)
from gflow_cli.api.transports._mc_common import (
    AGENT_ONLY_EARLY_S as AGENT_ONLY_EARLY_S,
)
from gflow_cli.api.transports._mc_common import (
    AGENT_ONLY_RELOADS as AGENT_ONLY_RELOADS,
)
from gflow_cli.api.transports._mc_common import (
    AGENT_PANEL as AGENT_PANEL,
)
from gflow_cli.api.transports._mc_common import (
    AGENT_PANEL_CLOSE as AGENT_PANEL_CLOSE,
)
from gflow_cli.api.transports._mc_common import (
    AGENT_SETTINGS_TUNE as AGENT_SETTINGS_TUNE,
)
from gflow_cli.api.transports._mc_common import (
    ANCHOR_TIMEOUT_S as ANCHOR_TIMEOUT_S,
)
from gflow_cli.api.transports._mc_common import (
    ASPECT_LIGATURE as ASPECT_LIGATURE,
)
from gflow_cli.api.transports._mc_common import (
    BATCHEXECUTE_GLOB as BATCHEXECUTE_GLOB,
)
from gflow_cli.api.transports._mc_common import (
    BOUND_CHIP as BOUND_CHIP,
)
from gflow_cli.api.transports._mc_common import (
    COMPOSER as COMPOSER,
)
from gflow_cli.api.transports._mc_common import (
    COOKIE_BAR as COOKIE_BAR,
)
from gflow_cli.api.transports._mc_common import (
    COOKIE_BAR_ACCEPT as COOKIE_BAR_ACCEPT,
)
from gflow_cli.api.transports._mc_common import (
    COOKIE_BAR_REJECT as COOKIE_BAR_REJECT,
)
from gflow_cli.api.transports._mc_common import (
    CREATE_PROJECT_RPC as CREATE_PROJECT_RPC,
)
from gflow_cli.api.transports._mc_common import (
    CREDITS_WARNING as CREDITS_WARNING,
)
from gflow_cli.api.transports._mc_common import (
    DIALOG as DIALOG,
)
from gflow_cli.api.transports._mc_common import (
    EMPTY_CHIP as EMPTY_CHIP,
)
from gflow_cli.api.transports._mc_common import (
    EXISTING_REF_WAIT_S as EXISTING_REF_WAIT_S,
)
from gflow_cli.api.transports._mc_common import (
    FRAME_SEARCH_ATTEMPTS as FRAME_SEARCH_ATTEMPTS,
)
from gflow_cli.api.transports._mc_common import (
    FRAMES_LIGATURE as FRAMES_LIGATURE,
)
from gflow_cli.api.transports._mc_common import (
    IMAGE_ASPECT_LIGATURE as IMAGE_ASPECT_LIGATURE,
)
from gflow_cli.api.transports._mc_common import (
    IMAGE_ASPECT_LIGATURE_MEASURED as IMAGE_ASPECT_LIGATURE_MEASURED,
)
from gflow_cli.api.transports._mc_common import (
    IMAGE_MODEL_MENU_MATCHERS as IMAGE_MODEL_MENU_MATCHERS,
)
from gflow_cli.api.transports._mc_common import (
    IMAGE_SUBMIT_RPC as IMAGE_SUBMIT_RPC,
)
from gflow_cli.api.transports._mc_common import (
    INTERPOLATION_SUBMIT_RPC as INTERPOLATION_SUBMIT_RPC,
)
from gflow_cli.api.transports._mc_common import (
    LISTING_RPC as LISTING_RPC,
)
from gflow_cli.api.transports._mc_common import (
    MENTION_CHIP as MENTION_CHIP,
)
from gflow_cli.api.transports._mc_common import (
    MENU_ITEM as MENU_ITEM,
)
from gflow_cli.api.transports._mc_common import (
    MIGRATED_PROJECT_URL as MIGRATED_PROJECT_URL,
)
from gflow_cli.api.transports._mc_common import (
    MIGRATED_ROOT_URL as MIGRATED_ROOT_URL,
)
from gflow_cli.api.transports._mc_common import (
    MODEL_KEY as MODEL_KEY,
)
from gflow_cli.api.transports._mc_common import (
    NEW_PROJECT_BUTTON as NEW_PROJECT_BUTTON,
)
from gflow_cli.api.transports._mc_common import (
    OVERLAY as OVERLAY,
)
from gflow_cli.api.transports._mc_common import (
    PAGE_RPC_TIMEOUT_S as PAGE_RPC_TIMEOUT_S,
)
from gflow_cli.api.transports._mc_common import (
    PANE_CLOSE_ESCAPES as PANE_CLOSE_ESCAPES,
)
from gflow_cli.api.transports._mc_common import (
    PICKER as PICKER,
)
from gflow_cli.api.transports._mc_common import (
    PICKER_CONFIRM as PICKER_CONFIRM,
)
from gflow_cli.api.transports._mc_common import (
    PICKER_OPTION as PICKER_OPTION,
)
from gflow_cli.api.transports._mc_common import (
    PICKER_SEARCH as PICKER_SEARCH,
)
from gflow_cli.api.transports._mc_common import (
    PROJECT_TITLE_INPUT as PROJECT_TITLE_INPUT,
)
from gflow_cli.api.transports._mc_common import (
    PROJECTS_HOME_READY as PROJECTS_HOME_READY,
)
from gflow_cli.api.transports._mc_common import (
    PROJECTS_TAB as PROJECTS_TAB,
)
from gflow_cli.api.transports._mc_common import (
    PROMO_DIALOG_CLOSE as PROMO_DIALOG_CLOSE,
)
from gflow_cli.api.transports._mc_common import (
    RADIO as RADIO,
)
from gflow_cli.api.transports._mc_common import (
    RADIOGROUP as RADIOGROUP,
)
from gflow_cli.api.transports._mc_common import (
    READY_ANCHOR as READY_ANCHOR,
)
from gflow_cli.api.transports._mc_common import (
    RENAME_PROJECT_RPC as RENAME_PROJECT_RPC,
)
from gflow_cli.api.transports._mc_common import (
    SIDENAV_EXPAND as SIDENAV_EXPAND,
)
from gflow_cli.api.transports._mc_common import (
    STATUS_RPCS as STATUS_RPCS,
)
from gflow_cli.api.transports._mc_common import (
    SUBMIT_RPCS as SUBMIT_RPCS,
)
from gflow_cli.api.transports._mc_common import (
    UNUSUAL_ACTIVITY_REASON as UNUSUAL_ACTIVITY_REASON,
)
from gflow_cli.api.transports._mc_common import (
    UPLOAD_RPC as UPLOAD_RPC,
)
from gflow_cli.api.transports._mc_common import (
    UUID_RE as UUID_RE,
)
from gflow_cli.api.transports._mc_common import (
    VIDEO_MODEL_MENU_LABELS as VIDEO_MODEL_MENU_LABELS,
)
from gflow_cli.api.transports._mc_common import (
    VIDEO_MODEL_MENU_MATCHERS as VIDEO_MODEL_MENU_MATCHERS,
)
from gflow_cli.api.transports._mc_common import (
    ModelMenuMatcher as ModelMenuMatcher,
)
from gflow_cli.api.transports._mc_common import (
    _count as _count,
)
from gflow_cli.api.transports._mc_common import (
    _duration as _duration,
)
from gflow_cli.api.transports._mc_common import (
    _first_uuid as _first_uuid,
)
from gflow_cli.api.transports._mc_common import (
    _guard_image_submit as _guard_image_submit,
)
from gflow_cli.api.transports._mc_common import (
    _i2v_body_problem as _i2v_body_problem,
)
from gflow_cli.api.transports._mc_common import (
    _image_body_problem as _image_body_problem,
)
from gflow_cli.api.transports._mc_common import (
    _image_body_references as _image_body_references,
)
from gflow_cli.api.transports._mc_common import (
    _interpolation_body_problem as _interpolation_body_problem,
)
from gflow_cli.api.transports._mc_common import (
    _ligature as _ligature,
)
from gflow_cli.api.transports._mc_common import (
    _navigated_project_id as _navigated_project_id,
)
from gflow_cli.api.transports._mc_common import (
    _project_snapshot as _project_snapshot,
)
from gflow_cli.api.transports._mc_common import (
    _r2v_body_problem as _r2v_body_problem,
)
from gflow_cli.api.transports._mc_common import (
    _raise_if_out_of_credits as _raise_if_out_of_credits,
)
from gflow_cli.api.transports._mc_common import (
    _recovery_detail as _recovery_detail,
)
from gflow_cli.api.transports._mc_common import (
    _unique_display_name as _unique_display_name,
)
from gflow_cli.api.transports._mc_common import (
    _unported_form as _unported_form,
)
from gflow_cli.api.transports._mc_common import (
    _unported_image_form as _unported_image_form,
)
from gflow_cli.api.transports._mc_common import (
    _wait_anchor as _wait_anchor,
)
from gflow_cli.api.transports._mc_common import (
    _wait_title_input as _wait_title_input,
)
from gflow_cli.api.transports._mc_common import (
    body_rpcid as body_rpcid,
)
from gflow_cli.api.transports._mc_common import (
    is_at as is_at,
)
from gflow_cli.api.transports._mc_common import (
    migrated_can_serve as migrated_can_serve,
)
from gflow_cli.api.transports._mc_common import (
    migrated_images_prefer as migrated_images_prefer,
)
from gflow_cli.api.transports._mc_common import promo_dismissed as _promo_dismissed
from gflow_cli.api.transports._mc_common import (
    request_body as request_body,
)
from gflow_cli.api.transports._mc_common import (
    rpc_reply as rpc_reply,
)
from gflow_cli.api.transports._mc_common import (
    select_projects_tab as select_projects_tab,
)
from gflow_cli.api.transports._mc_common import (
    url_rpcid as url_rpcid,
)
from gflow_cli.api.transports._mc_direct_command import (
    active_direct_command,
    is_direct_command_surface,
    video_direct_command,
)
from gflow_cli.api.transports._mc_page_guards import goto_migrated, mark_home_walkthrough_seen
from gflow_cli.api.transports._mc_settings_pane import invalid_direct_quote, read_direct_video_quote
from gflow_cli.api.transports._mc_submit_observe import SubmitObserveMixin
from gflow_cli.api.transports.batchexecute import GenerationRecord
from gflow_cli.api.video import (
    GenerateVideoRequest,
    Mode,
    VideoResult,
    VideoStarted,
    VideoStartedCallback,
    VideoStatus,
)
from gflow_cli.errors import (
    AuthExpiredError,
    BrowserSessionClosedError,
    ConfigurationError,
    FlowAccessUnavailableError,
    FlowAccountChooserError,
    FlowAppError,
    FlowHostMigratedError,
    GFlowError,
    NetworkError,
    ReferenceNotFoundError,
    RpcResponseUnavailableError,
    TransportTimeoutError,
    UiSelectorDriftError,
    WireFormatError,
    nothing_submitted,
)
from gflow_cli.redaction import redact_sensitive_text

if TYPE_CHECKING:
    from collections.abc import (
        Awaitable,
        Callable,
    )

    from gflow_cli.api.image import (
        GenerateImageRequest,
    )

    # Stores a finished clip's bytes under its media id and returns where they went —
    # the transport's one writer for both hosts, so a cloud storage_uri holds here too (#1003).
    ClipSaver = Callable[[str, bytes], Awaitable[Path]]

log = structlog.get_logger(__name__)


class MigratedComposer(SubmitObserveMixin):
    """Settings → prompt → submit → observe, against the migrated editor."""

    def __init__(self, profile_dir: Path | None = None) -> None:
        # #1767: the running profile, whose catalog snapshot dates a model refusal.
        self._profile_dir = profile_dir


# Moved bodies call MigratedComposer.fetch_mp4(...) and tests patch the class.
_mc_media.MigratedComposer = MigratedComposer


def _refuse_unported_video(unported: str) -> FlowHostMigratedError:
    return FlowHostMigratedError(
        detail=(
            "Flow served flow.google.com, where gflow drives text-to-video, "
            "image-to-video from local start/end frames or catalogued image UUIDs in "
            "this --project, and reference-to-video from local files; "
            f"{unported} is not ported yet (#639) — pass --initial-frame / --ref as "
            "local files, or use an image UUID catalogued in this --project"
        ),
    )


async def _prepare_video_composer(
    page: Page,
    request: GenerateVideoRequest,
    project_id: str | None,
    unported: str | None,
    composer: MigratedComposer,
) -> tuple[str, MigratedComposer, str]:
    from gflow_cli.api.transports import agent_only_composer as agent

    needs_classic = agent.unported_video(request) is not None
    if unported is not None and needs_classic:
        raise _refuse_unported_video(unported)
    pid = project_id or extract_project_id(page.url)
    if not pid:
        raise ConfigurationError(
            detail=(
                "generating on the migrated flow.google.com host needs a project: pass "
                "--project <id> (see `gflow project list` / `gflow project create`)"
            ),
        )
    composer._capped_video = (
        request.count == 1 and type(request.max_credits) is int and request.max_credits >= 0
    )
    with nothing_submitted():
        surface = await composer.ensure_editor_for(page, pid, needs_classic=needs_classic)
    if surface != "agent_only" and unported is not None:
        raise _refuse_unported_video(unported)
    return pid, composer, surface


async def _refresh_credit_quote(
    page: Page, cap: int | None, initial: int | None, *, direct: bool = False
) -> int | None:
    if cap is None:
        return initial
    import inspect

    from gflow_cli.api.transports._mc_settings_pane import SETTINGS_PANE, _read_credit_quote

    composer = MigratedComposer()
    opened = False
    locator = getattr(page, "locator", None)
    if callable(locator):
        pane = page.locator(SETTINGS_PANE)
        if direct:
            pane = pane.filter(visible=True)
        count = getattr(pane, "count", None)
        if inspect.iscoroutinefunction(count) and await count() == 0:
            await composer._open_pane(page)
            opened = True
    try:
        fresh = (
            await read_direct_video_quote(page, cap)
            if direct
            else await _read_credit_quote(page, cap)
        )
        if fresh != initial:
            if direct:
                raise invalid_direct_quote(cap, "price changed before submit")
            from gflow_cli.errors import CreditCapExceededError

            raise CreditCapExceededError(
                quoted=None,
                max_credits=cap,
                route="flow.google.com settings quote changed before submit",
            )
    except BaseException:
        if opened:
            await composer._close_pane(page, strict=False)
        raise
    if opened:
        await composer._close_pane(page, strict=True)
    return fresh


async def _submit_video_with_evidence(
    composer: MigratedComposer,
    page: Page,
    request: GenerateVideoRequest,
    *,
    poll_timeout_s: float,
    project_id: str,
    on_started: VideoStartedCallback | None,
    quoted_credits: int | None,
    expect_media_id: str | None,
    expect_end_media_id: str | None,
    reference_ids: tuple[str, ...],
    entity_ids: tuple[str, ...],
    before_click: Callable[[], None] | None = None,
) -> GenerationRecord:
    started_ids: list[str] = []

    def note_started(started: VideoStarted) -> Awaitable[None] | None:
        started_ids.append(started.media_id)
        return on_started(started) if on_started is not None else None

    # Only run-unique maseQ uploads are safe for lost-reply adoption (#1112): an existing
    # in-project image UUID may already appear on older clips in this project (#1542).
    uploaded_frame_ids = tuple(
        mid
        for is_uploaded, mid in (
            (request.start_image is not None, expect_media_id),
            (request.end_image is not None, expect_end_media_id),
        )
        if is_uploaded and mid
    )
    try:
        return await composer.submit_and_observe(
            page,
            poll_timeout_s=poll_timeout_s,
            on_started=note_started,
            project_id=project_id,
            expect_media_id=expect_media_id,
            expect_end_media_id=expect_end_media_id,
            expect_reference_ids=reference_ids + entity_ids,
            adopt_ids=uploaded_frame_ids + reference_ids,
            expect_prompt=request.prompt,
            adopt_prompt=(
                request.prompt if request.mode is Mode.T2V and request.count == 1 else None
            ),
            before_click=before_click,
        )
    except Exception as exc:
        attach_submit_evidence(exc, quoted_credits=quoted_credits, started_ids=started_ids)
        raise


def attach_submit_evidence(
    exc: Exception, *, quoted_credits: int | None, started_ids: list[str]
) -> None:
    """Mark a failed submit with its quote and the media ids Flow accepted (it may bill).

    Once Flow accepted the submit, a retry submits again and may bill again, so the
    error stops being retryable whatever its class says, as ``submit_policy.note_finished`` does; an
    action only the user can take (``reauth``, ``fix_input``) is kept (#1416).
    """
    if quoted_credits is not None:
        setattr(exc, "quoted_credits", quoted_credits)  # noqa: B010
    if started_ids:
        setattr(exc, "completed_media_ids", list(started_ids))  # noqa: B010
        if isinstance(exc, GFlowError):
            mark_possibly_billed(exc)


async def run_video(
    page: Page,
    request: GenerateVideoRequest,
    *,
    project_id: str | None,
    save: ClipSaver,
    poll_timeout_s: float,
    download: bool,
    on_started: VideoStartedCallback | None,
    profile_dir: Path | None = None,
) -> VideoResult:
    """The migrated-host twin of the labs ``_generate_video_locked`` tail: same
    inputs, same ``VideoResult``, so recorder, CLI, MCP and worker are untouched.

    t2v, i2v from local start/end frames (uploaded through the editor and bound
    on the Start/End chips by run-unique file name) or captioned image UUIDs
    catalogued in the same ``--project`` (#1542, bound in place by grid
    ``/asb/<token>`` with zero upload), and r2v from local ``--ref`` files and/or
    named characters. Cross-project or un-captioned frame UUIDs and unported
    reference forms exit 36 before submit. The project is created by
    ``FlowApiClient`` before this runs (#864), so reaching here without one means
    a caller bypassed the client.
    """
    unported = _unported_form(request)
    pid, composer, surface = await _prepare_video_composer(
        page, request, project_id, unported, MigratedComposer(profile_dir=profile_dir)
    )
    log.info("migrated.dispatch", project_id=pid, mode=request.mode.value)
    if surface == "agent_only":
        from gflow_cli.api.transports import agent_only_composer as agent

        return await agent.run_agent_video(
            page,
            request,
            project_id=pid,
            save=save,
            poll_timeout_s=poll_timeout_s,
            download=download,
            on_started=on_started,
        )
    # Everything up to the submit click spends nothing (#1320); a stray Enter while a
    # mention picker closes could submit, so the watch withholds the claim if one left.
    with SubmitWatch(page) as watch, nothing_submitted(sent=watch.seen):
        existing_ids = migrated_existing_frames.existing_frame_ref_ids(request)
        # Resolve in-project UUID grid tokens BEFORE apply_video_settings() so any reload
        # waiting for a newly generated tile cannot wipe chosen video settings (#1542).
        frame_tokens = (
            await migrated_existing_frames.await_existing_frame_tokens(
                composer, page, pid, existing_ids
            )
            if existing_ids
            else {}
        )
        quoted_credits = await composer.apply_video_settings(page, request)
        media_id, end_media_id = await migrated_existing_frames.attach_video_frames(
            composer, page, pid, request, frame_tokens
        )
        reference_ids: tuple[str, ...] = ()
        entity_ids: tuple[str, ...] = ()
        if request.mode is Mode.R2V and request.reference_images:
            reference_ids = await composer.attach_references(page, pid, request.reference_images)
        if request.reference_entities:
            # #723: characters attach through the SAME `@` picker as media, so they go on
            # after any uploads (whose file chooser steals keyboard focus) and must not clear
            # mentions those uploads already placed.
            entity_ids = await composer.attach_character_entities(
                page,
                entity_ids=tuple(request.reference_entities),
                names=tuple(request.reference_entity_names),
                clear=not reference_ids,
            )
        # The prompt is appended whenever mentions are already in the document: clicking the
        # composer would move the caret away from where the last one left it.
        has_mentions = bool(request.reference_entities) or request.mode is Mode.R2V
        await composer.send_prompt(page, request.prompt, append=has_mentions)
        if request.mode is Mode.R2V:
            attached = await composer.read_chips(page)
            n_images, n_chars = len(request.reference_images), len(request.reference_entities)
            if len(attached) != n_images + n_chars:
                raise ReferenceNotFoundError(
                    detail=(
                        f"migrated host: {n_images} image reference(s) + {n_chars} character(s) "
                        f"= {n_images + n_chars} chip(s) requested but {len(attached)} on the "
                        f"prompt at submit time — refusing to spend credits on a run that would "
                        f"ignore them"
                    ),
                )
        was_direct = composer._direct_video is True
        quoted_credits = await _refresh_credit_quote(
            page, request.max_credits, quoted_credits, direct=was_direct
        )
        direct_command = await is_direct_command_surface(page)
        if request.max_credits is not None and (was_direct or direct_command):
            if not (was_direct and direct_command) or (
                await active_direct_command(page) != video_direct_command(request.mode)
            ):
                raise invalid_direct_quote(request.max_credits, "video command changed")
    # Listening again up to the click: a late stray can leave while the gates are proven.
    with watch, overruled_by_stray_submit(watch.seen):
        record = await _submit_video_with_evidence(
            composer,
            page,
            request,
            poll_timeout_s=poll_timeout_s,
            project_id=pid,
            on_started=on_started,
            quoted_credits=quoted_credits,
            expect_media_id=media_id,
            expect_end_media_id=end_media_id,
            reference_ids=reference_ids,
            entity_ids=entity_ids,
            before_click=lambda: watch.close_before_click(direct_command=direct_command),
        )
    return await finish_video_result(
        composer,
        page,
        record,
        project_id=pid,
        quoted_credits=quoted_credits,
        save=save,
        download=download,
    )


async def finish_video_result(
    composer: MigratedComposer,
    page: Page,
    record: GenerationRecord,
    *,
    project_id: str,
    quoted_credits: int | None,
    save: ClipSaver,
    download: bool,
) -> VideoResult:
    """Build a :class:`VideoResult` from a terminal ``GenerationRecord``, downloading if done."""
    status = VideoStatus(
        media_id=record.media_id,
        status=(
            "MEDIA_GENERATION_STATUS_SUCCESSFUL"
            if record.is_done
            else "MEDIA_GENERATION_STATUS_FAILED"
        ),
        error_message=None if record.is_done else record.failure_message,
    )
    local_path: Path | None = None
    if download and record.is_done:
        try:
            local_path = await composer.download(page, record, save)
        except Exception as exc:
            if quoted_credits is not None:
                setattr(exc, "quoted_credits", quoted_credits)  # noqa: B010
            setattr(exc, "completed_media_ids", [record.media_id])  # noqa: B010
            raise
    return VideoResult(
        status=status,
        # Not re-wrapped in Path(): a cloud UPath must reach the caller intact (#1003).
        local_path=local_path,
        project_id=project_id,
        flow_operation_id=record.workflow_id,
        workflow_id=record.workflow_id,
        quoted_credits=quoted_credits,
    )


async def run_images(
    page: Page,
    request: GenerateImageRequest,
    *,
    project_id: str | None,
    out_dir: Path | None = None,
    name_resolver: Callable[[str], str | None] | None = None,
) -> list[GeneratedImage]:
    """Drive supported image requests through the migrated project composer.

    ``name_resolver`` (#546) heals a reference whose catalog caption went stale; see
    :meth:`MigratedComposer.reference_existing`.
    """
    from gflow_cli.api.transports import agent_only_composer as agent  # noqa: PLC0415 - cycle

    unported = _unported_image_form(request)

    def refuse() -> FlowHostMigratedError:
        return FlowHostMigratedError(
            detail=(
                "Flow served flow.google.com, where gflow drives t2i "
                f"and i2i from local files; {unported} is not ported yet (#639)"
            )
        )

    # $0 and before the page only when NEITHER composer takes it: the agent-only one has
    # its own limits (#799) and only exposes the 5 legacy image aspect radios (#1967).
    needs_classic = (
        agent.unported_image(request) is not None or request.aspect not in IMAGE_ASPECT_LIGATURE
    )
    if unported is not None and needs_classic:
        raise refuse()
    pid = project_id or extract_project_id(page.url)
    if not pid:
        raise ConfigurationError(
            detail=(
                "image generation on flow.google.com needs an existing project; pass --project <id>"
            )
        )
    composer = MigratedComposer()
    with nothing_submitted():
        surface = await composer.ensure_editor_for(page, pid, needs_classic=needs_classic)
    if surface == "agent_only":
        return await agent.run_agent_images(page, request, project_id=pid)
    if unported is not None:
        raise refuse()
    # Everything up to the submit click spends nothing (#1320); see run_video on the watch.
    with SubmitWatch(page) as watch, nothing_submitted(sent=watch.seen):
        reference_ids: tuple[str, ...] = ()
        if request.refs:
            # Images already in this project (a manifest's `batch:N`, #913): referenced in
            # place, never re-uploaded. Finding them may reload, so settings are applied there.
            reference_ids = await composer.reference_existing(
                page, pid, request, name_resolver=name_resolver
            )
        else:
            await composer.apply_image_settings(page, request)
        if request.ref_paths:
            reference_ids = await composer.attach_references(page, pid, request.ref_paths)
            chips = await composer.read_chips(page)
            if len(chips) != len(reference_ids):
                raise ReferenceNotFoundError(
                    detail=(
                        f"migrated host: {len(reference_ids)} image reference(s) uploaded but "
                        f"{len(chips)} mention chip(s) were bound before submit"
                    )
                )
        entity_ids: tuple[str, ...] = ()
        if request.reference_entity_names:
            # #723: characters go through the same `@` picker, after any uploads (whose file
            # chooser steals focus) and without clearing the mentions those placed. Each
            # chip is verified to be an ENTITY before anything is submitted.
            entity_ids = await composer.attach_character_entities(
                page,
                entity_ids=tuple(request.reference_entities),
                names=tuple(request.reference_entity_names),
                clear=not reference_ids,
            )
        await composer.send_prompt(
            page, request.prompt, append=bool(reference_ids) or bool(entity_ids)
        )
        direct_command = await is_direct_command_surface(page)
    # The submit guard holds the body to EXACTLY these references: a lost character, or
    # any reference that is not on this list, aborts the run before Flow generates it.
    with watch, overruled_by_stray_submit(watch.seen):
        return await composer.submit_images_and_observe(
            page,
            request,
            reference_ids=reference_ids,
            entity_ids=tuple(e for e in entity_ids if e),
            before_click=lambda: watch.close_before_click(direct_command=direct_command),
        )


#: Flow's first-run consent dialog, anchored structurally (AGENTS.md forbids text labels in
#: transport selectors). The root is the dialog component itself; the forward control is the
#: one PRIMARY button in the actions row - never the first button, which is "Sign out" on the
#: marketing step - and a step that has to be read to the end exposes Flow's scroll sentinel.
CONSENT_DIALOG = "app-onboarding-dialog"
CONSENT_FORWARD = "app-onboarding-dialog mat-dialog-actions button.flow-button-primary"
CONSENT_SCROLL_END = "app-onboarding-dialog mat-dialog-content .scroll-end-target:visible"
#: A control that can actually be pressed now: enabled (Angular marks disabled state with
#: ``.mat-mdc-button-disabled``, no native ``disabled``) and on screen (a previous step's
#: button can remain in the DOM hidden).
CONSENT_FORWARD_READY = f"{CONSENT_FORWARD}:not(.mat-mdc-button-disabled):visible"
#: The measured dialog has two steps; a third that does not advance ends the loop.
CONSENT_MAX_STEPS = 3
CONSENT_STEP_TIMEOUT_MS = 5_000
CONSENT_BUDGET_S = 20.0
#: How long to wait for a step's control to become pressable after scrolling (5 s at 200 ms).
CONSENT_READY_POLLS = 25
CONSENT_READY_POLL_MS = 200

#: How long a timed-out Create click waits for a late ``jHPbke`` before calling it unsent.
CREATE_LATE_REQUEST_GRACE_S = 1.0
_CREATE_PROJECT_AT = "migrated.create_project"
_CREATE_RECOVERY_HINT = (
    "Create was attempted, so Flow may have made this project. Open https://flow.google.com/ "
    "and look for the newest project (it may still carry Flow's default name) before "
    "re-running, since a re-run can create a duplicate. If it is there, pass its id with "
    "--project <id>."
)


async def _is_pressed_consent_control(control: Any, pressed: list[Any]) -> bool:
    for earlier in pressed:
        if await earlier.evaluate("(el, other) => el === other", control):
            return True
    return False


async def _next_consent_control(page: Page, pressed: list[Any]) -> Any | None:
    """Scroll the current consent stage if needed and return its unique, unpressed control."""
    dialog = page.locator(CONSENT_DIALOG)
    end_target = page.locator(CONSENT_SCROLL_END)
    ready = page.locator(CONSENT_FORWARD_READY)
    repeated = False
    for attempt in range(CONSENT_READY_POLLS):
        if attempt:
            await page.wait_for_timeout(CONSENT_READY_POLL_MS)
        if await dialog.count() != 1:
            return None
        # Snapshot matching handles atomically so a dialog closing mid-step never waits 5 s
        # in element_handle(), and a transient overlap or outgoing button keeps polling.
        handles = await ready.element_handles()
        if not handles and await end_target.count():
            # Reading the notice to its end is what enables the control; there is
            # no scrollbar, only a cue overlay, so nothing else reveals the gate.
            try:
                await end_target.first.scroll_into_view_if_needed(timeout=CONSENT_STEP_TIMEOUT_MS)
            except engine_timeout_errors():
                # The target detaches when the dialog closes mid-scroll: poll again, and
                # the dialog count decides. A dialog that stays stuck ends with the budget.
                continue
            handles = await ready.element_handles()
        if len(handles) != 1:
            repeated = False
            continue
        if await _is_pressed_consent_control(handles[0], pressed):
            repeated = True
            continue
        return handles[0]
    if repeated:
        log.info("migrated.consent_stage_repeated")
    return None


async def _dismiss_consent_dialog(page: Page) -> None:
    """Acknowledge Flow's first-run consent dialog if it covers the projects page.

    Measured 2026-12-12 (Helium 158): the dialog (`app-onboarding-dialog`) first shows a
    marketing step whose forward control is enabled, then a privacy step (`flow-privacy-
    policy-v1`) whose Continue carries `.mat-mdc-button-disabled` until the notice is
    scrolled to its `.scroll-end-target`. Left up, its backdrop intercepts the New project
    click and ``create_project`` reports UiSelectorDriftError with no create request sent.

    Structural only: the root is the dialog component and the control is the sole primary
    button of its actions row, so no label is matched and the marketing step's "Sign out"
    (a transparent button) can never be the target. The scroll sentinel is scrolled, never
    clicked; nothing else on the page is touched, and gflow never changes the two optional
    opt-in checkboxes.

    Bounded: the whole probe is capped at ``CONSENT_BUDGET_S``. It stops cleanly on
    ambiguity (more than one pressable control), on a button that stays disabled, or on a
    stage whose control repeats — leaving the create path to report selector drift. Engine
    errors and timeouts propagate to ``create_project`` so they surface typed (#2099).
    Cancellation propagates (``asyncio.timeout`` re-raises only its own expiry; a cancelled
    caller keeps its CancelledError).
    """
    dialog = page.locator(CONSENT_DIALOG)
    #: Controls already pressed, as element handles. The same node being pressable again
    #: means the dialog did not advance (a transient disable, a re-render), and pressing it
    #: once more would be a retry of an action whose outcome is unknown.
    pressed: list[Any] = []
    async with asyncio.timeout(CONSENT_BUDGET_S):
        for _step in range(CONSENT_MAX_STEPS):
            if await dialog.count() != 1:
                break
            control = await _next_consent_control(page, pressed)
            if control is None:
                break
            pressed.append(control)
            await control.click(timeout=CONSENT_STEP_TIMEOUT_MS)
        dismissed = bool(pressed) and await dialog.count() == 0
    if dismissed:
        log.info("migrated.consent_dismissed")


async def _click_create(page: Page, button: Locator) -> None:
    """Click Create. A click can time out after it dispatched, so the request decides."""
    async with _promo_dismissed(page):  # #1557: the promo can cover Create
        await _click_create_once(page, button)


async def _click_create_once(page: Page, button: Locator) -> None:
    with SubmitWatch(page, frozenset({CREATE_PROJECT_RPC})) as sent:
        try:
            await button.click(timeout=15_000)
        except engine_timeout_errors() as e:
            if not sent.seen():
                # The page's handler can send the create just after Playwright gave up.
                await asyncio.sleep(CREATE_LATE_REQUEST_GRACE_S)
            if sent.seen():
                return  # Create reached Flow: wait for its reply, or recover it
            try:
                state: dict[str, Any] = await button.evaluate(_CLICK_POSTMORTEM_JS, timeout=2_000)
                covered = f"; it is covered by {state['occluder']}" if state.get("occluder") else ""
            except Exception:  # noqa: BLE001 - a diagnostic never replaces the failure
                covered = ""
            if sent.seen():
                return  # Create dispatched during the postmortem diagnostic.
            raise UiSelectorDriftError(
                detail=redact_sensitive_text(
                    f"migrated host: the new-project button ({NEW_PROJECT_BUTTON}) was "
                    f"visible but did not take the click on {safe_page_url(page.url)}, "
                    f"and no create request was sent{covered} (host=migrated)"
                ),
                charged="no",
                remediation_hint=(
                    "No create request was sent and nothing was charged. Something on Flow's "
                    "projects page may be covering the button; re-run. To skip creating a "
                    "project, generate in an existing one (CLI --project <id>, MCP project)."
                ),
            ) from e


async def _recover_created_project(
    page: Page,
    before: str,
    deadline: float,
    original_error: RpcResponseUnavailableError | TransportTimeoutError,
) -> list[object]:
    """Read back a possible create from navigation, without another click."""
    unknown = _write_outcome_unknown(original_error, CREATE_PROJECT_RPC, _CREATE_RECOVERY_HINT)
    try:
        await page.wait_for_url(
            lambda url: _navigated_project_id(str(url), before) is not None,
            timeout=int(max(deadline - time.monotonic(), NAVIGATION_GRACE_S) * 1000),
        )
    except Exception:  # noqa: BLE001 - no verified project means uncertain outcome
        raise unknown from original_error
    project_id = _navigated_project_id(str(page.url), before)
    if project_id is None:
        raise unknown from original_error
    try:
        persisted_title, _ = await _project_snapshot(page, project_id)
    except Exception:  # noqa: BLE001 - no verified project means no recovery
        raise unknown from original_error
    log.info(
        "migrated.project_create_recovered",
        project_id=project_id,
        after=type(original_error).__name__,
    )
    return [project_id, [persisted_title]]


async def _open_projects_page(page: Page) -> None:
    """Load the projects page; navigation failures are typed and retryable (#1892, #1928).

    Only the navigation: the new-project anchor wait reports its own miss. A known landing
    (sign-in, no Flow access) is named first, so it never reads as a slow page to retry."""
    await goto_migrated(
        page,
        MIGRATED_ROOT_URL,
        at=_CREATE_PROJECT_AT,
        page_label="flow.google.com's projects page",
        no_write_note="Create was not clicked, so no project was created.",
    )


async def _raise_pre_create_engine_error(page: Page, exc: BaseException) -> NoReturn:
    """Translate a pre-Create browser-engine failure into a typed, uncharged error (#2014).

    Create has not been clicked, so every error raised here (session close, known landing,
    timeout, or network error) marks ``pre_submit_navigation = True`` to keep a later
    video-chain link's billed partials intact (#1928). Anchor-wait ``UiSelectorDriftError``
    exits before this handler and is not marked."""
    try:
        if _is_target_closed(exc):
            raise BrowserSessionClosedError(
                "The browser closed before Flow's Create was clicked; no project was created.",
                remediation_hint="Re-run the command.",
                charged="no",
                retryable=True,
            ) from exc
        await raise_if_known_landing(page, requested=MIGRATED_ROOT_URL, at=_CREATE_PROJECT_AT)
        if type(exc).__name__ == "TimeoutError":
            # The navigation and anchor waits type their own timeouts; select_projects_tab's
            # tab.get_attribute and _dismiss_consent_dialog must not escape bare (#2014).
            raise TransportTimeoutError(
                detail=(
                    f"A browser wait on flow.google.com's projects page timed out before "
                    f"Create was clicked ({safe_page_url(page.url)}); no project was created."
                ),
                route=_CREATE_PROJECT_AT,
                remediation_hint="Re-run the command; nothing was created or charged.",
                charged="no",
                retryable=True,
            ) from exc
        raise NetworkError(
            detail=(
                f"Browser error before Flow's Create was clicked "
                f"({type(exc).__name__}); no project was created."
            ),
            route=_CREATE_PROJECT_AT,
            remediation_hint="Re-run the command; nothing was created or charged.",
            charged="no",
            retryable=True,
        ) from exc
    except GFlowError as typed:
        typed.pre_submit_navigation = True
        raise


async def create_project(
    page: Page, title: str, *, timeout_s: float = PAGE_RPC_TIMEOUT_S
) -> ProjectInfo:
    """Create a project through flow.google.com's projects page, titled ``title``.

    ``timeout_s`` bounds the create reply; each selector wait stays at ``ANCHOR_TIMEOUT_S``.
    Once Create is clicked, a failure never reads as retryable: a lost or late reply is
    recovered from Flow's navigation to the new project, or is "outcome unknown" (#1037).
    If only the rename was unconfirmed, a verified new project can keep its saved title.
    Leaves ``page`` on the new project, which is where every caller goes next."""
    try:
        await mark_home_walkthrough_seen(page)
        await _open_projects_page(page)
        await MigratedComposer._dismiss_dialog(page)  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]
        anchor_s = min(timeout_s, ANCHOR_TIMEOUT_S)
        # The home opens on the tab Flow last showed; the grid renders for one of them only.
        await _wait_anchor(
            page,
            PROJECTS_HOME_READY,
            named="new-project button",
            requested=MIGRATED_ROOT_URL,
            at=_CREATE_PROJECT_AT,
            timeout_s=anchor_s,
        )
        # After Angular mounts the home page and before any tab or create click: the consent
        # backdrop swallows both and the run would report selector drift for a known dialog.
        await _dismiss_consent_dialog(page)
        await select_projects_tab(page, timeout_s=anchor_s)
        button = await _wait_anchor(
            page,
            NEW_PROJECT_BUTTON,
            named="new-project button",
            requested=MIGRATED_ROOT_URL,
            at=_CREATE_PROJECT_AT,
            timeout_s=anchor_s,
        )
    except (TimeoutError, *retryable_engine_errors()) as exc:
        await _raise_pre_create_engine_error(page, exc)
    before = str(page.url)
    deadline = time.monotonic() + timeout_s
    try:
        payload = await rpc_reply(
            page,
            CREATE_PROJECT_RPC,
            lambda: _click_create(page, button),
            timeout_s=timeout_s,
            write=True,
        )
    except (RpcResponseUnavailableError, TransportTimeoutError) as original_error:
        payload = await _recover_created_project(page, before, deadline, original_error)
    except retryable_engine_errors() as exc:
        if not _is_target_closed(exc):
            raise
        # The click may have reached Flow before Playwright lost the target.
        raise RpcResponseUnavailableError(
            detail="The browser closed during the project create attempt.",
            route=f"batchexecute:{CREATE_PROJECT_RPC}",
            remediation_hint=_CREATE_RECOVERY_HINT,
            charged="no",
        ) from exc
    reply = _as_list_any(payload)
    project_id: object = reply[0] if reply else None
    if not isinstance(project_id, str) or not UUID_RE.fullmatch(project_id):
        raise WireFormatError(
            detail=f"{CREATE_PROJECT_RPC} reply carried no project id: {str(payload)[:200]}",
            route=f"batchexecute:{CREATE_PROJECT_RPC}",
        )
    log.info("migrated.project_created", project_id=project_id)
    names = _as_list_any(reply[1]) if len(reply) > 1 else []
    created: object = names[0] if names else None
    if title and created != title:
        landing_errors = (
            FlowAccessUnavailableError,
            FlowAccountChooserError,
            ConfigurationError,
            AuthExpiredError,
            FlowAppError,
        )
        try:
            created = await rename_project(
                page, project_id, title, timeout_s=timeout_s, allow_saved_title=True
            )
        except (
            TransportTimeoutError,
            BrowserSessionClosedError,
            NetworkError,
            UiSelectorDriftError,
            *landing_errors,
            *retryable_engine_errors(),
        ) as exc:
            # The project exists: a retry would create a second one, so always reconcile.
            raise _post_create_rename_reconcile(project_id, exc) from exc
    return ProjectInfo(
        project_id=project_id,
        title=str(created or ""),
        title_unconfirmed=bool(title and created != title),
    )


def _post_create_rename_reconcile(
    project_id: str, exc: BaseException
) -> RpcResponseUnavailableError:
    """Wrap a post-Create rename interruption so the confirmed *project_id* is preserved (#1928)."""
    reuse_hint = f"Reuse the existing project with --project {project_id}."
    closed = isinstance(exc, BrowserSessionClosedError) or _is_target_closed(exc)
    if closed:
        detail = "Flow created the project before the browser closed during rename."
        hint = reuse_hint
    elif isinstance(
        exc,
        (
            UiSelectorDriftError,
            FlowAccessUnavailableError,
            FlowAccountChooserError,
            ConfigurationError,
            AuthExpiredError,
            FlowAppError,
        ),
    ):
        what = "selector drift" if isinstance(exc, UiSelectorDriftError) else "a landing page"
        detail = (
            f"Flow created project {project_id}, then hit {what} during rename "
            f"({type(exc).__name__}: {exc.detail})."
        )
        extra_hint = getattr(exc, "remediation_hint", "")
        hint = f"{reuse_hint} {extra_hint}".strip() if extra_hint else reuse_hint
    else:
        detail = (
            "Flow created the project, then the browser failed during rename "
            f"({type(exc).__name__})."
        )
        hint = reuse_hint
    return RpcResponseUnavailableError(
        detail=detail,
        route=f"batchexecute:{RENAME_PROJECT_RPC}",
        remediation_hint=hint,
        charged="no",
    )


def _require_rename_page(page: Page, target: str, project_id: str) -> None:
    if not is_at(page.url, target):
        raise WireFormatError(
            detail="Flow left the requested project before its title could be saved.",
            route=f"batchexecute:{RENAME_PROJECT_RPC}",
            charged="no",
            remediation_hint=f"Check the title at {target} and reuse --project {project_id}.",
        )


async def _recover_rename(
    page: Page,
    project_id: str,
    title: str,
    original_error: RpcResponseUnavailableError | TransportTimeoutError,
    *,
    allow_saved_title: bool,
) -> str:
    """Settle a lost rename reply by reading the saved title back (#992, #1037, #1784).

    Returns the saved title: the requested one, or, when ``allow_saved_title``, the one Flow
    kept. Anything unproven raises the outcome-unknown error."""
    target = MIGRATED_PROJECT_URL.format(project_id=project_id)
    unknown = _write_outcome_unknown(
        original_error,
        RENAME_PROJECT_RPC,
        f"The rename was not confirmed. Check the title at {target} "
        f"and reuse the project with --project {project_id}.",
    )
    try:
        persisted_title, _ = await _project_snapshot(page, project_id)
    except Exception:  # noqa: BLE001 - no readback means the outcome stays unknown
        raise unknown from original_error
    project_page_unavailable = allow_saved_title and (
        page.is_closed() or not is_at(page.url, target)
    )
    title_unconfirmed = persisted_title != title
    if project_page_unavailable or (
        title_unconfirmed and (not allow_saved_title or not persisted_title.strip())
    ):
        raise unknown from original_error
    if title_unconfirmed:
        log.warning(
            "migrated.project_title_unconfirmed",
            project_id=project_id,
            message="The new project is available under its saved title.",
        )
    else:
        log.info(
            "migrated.project_rename_recovered",
            project_id=project_id,
            after=type(original_error).__name__,
        )
    return persisted_title


async def _confirmed_echo(page: Page, project_id: str, echoed: object, title: str) -> str:
    """The title a rename reply names; another than ``title`` only once a readback agrees (#1804).

    An empty or non-string echo, or another title the saved one does not confirm, is a
    wire-format error."""
    mismatch = WireFormatError(
        detail=f"{RENAME_PROJECT_RPC} echoed title {echoed!r}, expected {title!r}",
        route=f"batchexecute:{RENAME_PROJECT_RPC}",
    )
    if not isinstance(echoed, str) or not echoed.strip():
        raise mismatch
    if echoed == title:
        return title
    try:
        saved_title, _ = await _project_snapshot(page, project_id)
    except Exception as exc:  # noqa: BLE001 - an unconfirmed echo stays a wire-format error
        raise mismatch from exc
    if saved_title != echoed:
        raise mismatch
    return echoed


#: Fill + Enter attempts when Flow discards the typed title before the Enter (#1867).
RENAME_ATTEMPTS = 3
#: How long an Enter may take to send o8DA4 before the edit counts as discarded (#1867).
RENAME_SEND_WINDOW_S = 2.0


async def _request_left(sent: SubmitWatch) -> bool:
    """Did the watched request leave the page within :data:`RENAME_SEND_WINDOW_S`?"""
    deadline = time.monotonic() + RENAME_SEND_WINDOW_S
    while not sent.seen() and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    return sent.seen()


async def _type_title(page: Page, field: Any, title: str, project_id: str) -> None:
    """Fill and Enter the title until an o8DA4 request leaves the page (#1867).

    A reverted edit sends nothing, so it is typed again; once a request has left it never
    is. No request after every attempt raises, so the caller reads the outcome back."""
    target = MIGRATED_PROJECT_URL.format(project_id=project_id)
    try:
        with SubmitWatch(page, frozenset((RENAME_PROJECT_RPC,))) as sent:
            for attempt in range(1, RENAME_ATTEMPTS + 1):
                if attempt > 1:  # the promo that took focus may still be up
                    if sent.seen():  # a late send: never write twice
                        return
                    promo = page.locator(PROMO_DIALOG_CLOSE).first
                    if await promo.count():
                        await _close_promo(promo)
                _require_rename_page(page, target, project_id)
                await field.fill(title, timeout=15_000)
                _require_rename_page(page, target, project_id)
                await field.press("Enter", timeout=15_000)
                if await _request_left(sent):
                    return  # the reply, or its loss, settles the rename from here
                # #1867: focus left the field between fill and Enter (the promo or its
                # close), Flow reverted the edit and Enter sent no o8DA4.
                log.info(
                    "migrated.project_title_edit_discarded",
                    project_id=project_id,
                    attempt=attempt,
                )
        # Nothing was sent, so no reply can come: settle by readback now, not in 120 s.
        raise RpcResponseUnavailableError(
            detail=(
                f"{RENAME_PROJECT_RPC} request sent: no after {RENAME_ATTEMPTS} attempts; "
                f"Flow reverted the typed title each time on {safe_page_url(page.url)}"
            ),
            route=f"batchexecute:{RENAME_PROJECT_RPC}",
            charged="no",
        )
    except engine_timeout_errors() as e:
        raise UiSelectorDriftError(
            detail=(
                f"migrated host: the project title input ({PROJECT_TITLE_INPUT}) was "
                f"visible but did not accept the new title on {safe_page_url(page.url)} "
                "(host=migrated)"
            ),
        ) from e


async def rename_project(
    page: Page,
    project_id: str,
    title: str,
    *,
    timeout_s: float = PAGE_RPC_TIMEOUT_S,
    allow_saved_title: bool = False,
) -> str:
    """Rename a project through its header title on flow.google.com.

    ``timeout_s`` bounds the rename reply; the selector wait stays at ``ANCHOR_TIMEOUT_S``.
    A lost or late reply is settled by reading the saved title back (#992, #1037).
    Only creation may keep the saved title instead of confirming the requested name after a
    lost reply. Returns the title Flow's reply names, which is ``title`` unless Flow kept
    another and the saved title reads back the same (#1804); an empty or missing echo, or one
    the readback does not confirm, is a wire-format error."""
    target = MIGRATED_PROJECT_URL.format(project_id=project_id)
    if not is_at(getattr(page, "url", ""), target):
        await goto_migrated(
            page,
            target,
            at="migrated.rename_project",
            page_label=f"flow.google.com's project page ({project_id})",
            no_write_note="No rename request was sent.",
        )
    await MigratedComposer._dismiss_dialog(page)  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]
    field = await _wait_title_input(
        page,
        requested=target,
        at="migrated.rename_project",
        timeout_s=min(timeout_s, ANCHOR_TIMEOUT_S),
    )
    _require_rename_page(page, target, project_id)

    if (
        await field.input_value() == title
        and (await _project_snapshot(page, project_id))[0] == title
    ):
        _require_rename_page(page, target, project_id)
        log.info("migrated.project_title_unchanged", project_id=project_id)
        return title

    try:
        payload = await rpc_reply(
            page,
            RENAME_PROJECT_RPC,
            lambda: _type_title(page, field, title, project_id),
            timeout_s=timeout_s,
            write=True,
        )
    except (RpcResponseUnavailableError, TransportTimeoutError) as original_error:
        saved = await _recover_rename(
            page, project_id, title, original_error, allow_saved_title=allow_saved_title
        )
        if saved != title:
            return saved
        payload = [saved]
    echo = _as_list_any(payload)
    echoed = await _confirmed_echo(page, project_id, echo[0] if echo else None, title)
    if echoed != title:  # #1804: the caller reports the title Flow kept
        log.warning(
            "migrated.project_title_unconfirmed",
            project_id=project_id,
            message="Flow echoed another title for the rename.",
        )
        return echoed
    log.info("migrated.project_renamed", project_id=project_id)
    return title


#: The app's own balance read: no arguments, fired on every load of the app (#795).
#: `[]` -> `[balance, a, b, c, null, balance', [refresh_epoch_s, nanos]]`
#: (docs/superpowers/spikes/2026-10-22-credits-balance-on-nzlxg.md).
CREDITS_RPC = "nzlxg"


async def read_credits(page: Page, *, timeout_s: float = 30.0) -> CreditsInfo:
    """Load flow.google.com and return the balance from the app's own ``nzlxg`` reply.

    Read-only and free: nothing is clicked. The reply is read from the wire, not from the
    account menu, so no translated text is involved.
    """

    async def load() -> None:
        await page.goto(MIGRATED_ROOT_URL, wait_until="domcontentloaded", timeout=45_000)

    try:
        payload = await rpc_reply(page, CREDITS_RPC, load, timeout_s=timeout_s)
    except WireFormatError as e:
        # rpc_reply's refusal error is shared with billed RPCs; a balance read spends nothing,
        # and its hint says "Retry once", so the structured action agrees.
        e.charged, e.next_action, e.retryable = "no", "retry", True
        raise
    except TransportTimeoutError as e:
        if flow_landing_kind(page.url) == "public":
            # The generic /about hint says "open the project"; credits has no project.
            # Two causes are measured: a profile with no Google session at all (live
            # `credits list`, 2026-10-22), and healthy cookies held at /about by Google's
            # pending "Confirm it's you" (2026-09-23, denon82; spike 2026-09-23-about-cta-
            # leads-to-google-reauth.md), which `gflow auth login` cannot clear (#902).
            # They are not told apart here; `gflow auth status` does that.
            raise FlowAppError(
                detail=(
                    f"Flow redirected to its public landing page ({safe_page_url(page.url)}) "
                    "instead of the app, so there is no balance to read."
                ),
                route=f"batchexecute:{CREDITS_RPC}",
                remediation_hint=(
                    "Two causes land here. First run `gflow auth status --profile <name>`. "
                    "If it reports no Google session, sign in: `gflow auth login "
                    "--browser chrome --profile <name>`. If it reports you are signed in, "
                    "Google may want the account to confirm its identity, which `gflow auth "
                    "login` cannot clear. Ask the account owner to open Chrome by hand on the "
                    "profile: "
                    '`chrome --user-data-dir="<profile dir>" '
                    "--password-store=basic https://flow.google.com/` on Linux, adding "
                    "`--use-mock-keychain` on macOS so Chrome reads gflow's saved sign-in, "
                    "#222, #1787; Chrome ignores both on Windows. Click "
                    "through, finish Google's \"Confirm it's you\", wait for the app, close "
                    "Chrome and re-run. `gflow auth open --profile <name>` is the "
                    "alternative; it has not been measured for this screen. See KNOWN_ISSUES."
                ),
                retryable=False,
                charged="no",  # a balance read spends nothing
                next_action="reauth",
            ) from e
        # Signed out, no Flow access: each has its own typed error.
        await raise_if_known_landing(page, requested=MIGRATED_ROOT_URL, at="migrated.credits")
        raise FlowAppError(
            detail=(
                f"flow.google.com loaded ({safe_page_url(page.url)}) but no readable "
                f"{CREDITS_RPC} reply (the credit balance) arrived within {timeout_s:.0f}s: "
                f"{e.detail}"
            ),
            route=f"batchexecute:{CREDITS_RPC}",
            remediation_hint=(
                "Your session is not the problem: the app loaded. Retry once; if it "
                "persists, open flow.google.com and check the balance in the account "
                "menu, then report it on issue #795 — Flow may have moved the balance."
            ),
            charged="no",  # a balance read spends nothing
        ) from e
    try:
        info = CreditsInfo.from_nzlxg(payload)
    except ValueError as e:
        raise WireFormatError(
            detail=str(e),
            route=f"batchexecute:{CREDITS_RPC}",
            remediation_hint=(
                "Flow changed the shape of its balance reply. Report it on issue #795; "
                "generation is unaffected."
            ),
            charged="no",  # a balance read spends nothing
            next_action="none",
        ) from e
    log.info("migrated.credits_read")
    return info
