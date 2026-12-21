"""Frame upload and picker interactions for i2v/r2v.

A part of `MigratedComposer`, split out of `migrated_composer.py` (#1249 wave 2).
"""

# pyright: reportPrivateUsage=false
from __future__ import annotations

import asyncio
import mimetypes
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from gflow_cli._errors.flow_api import (
    CONTENT_SAFETY_REASONS,
    IMAGE_OUTPUT_IP_FILTER_REASON,
)
from gflow_cli.api._engine import engine_timeout_errors
from gflow_cli.api.refusal import unusual_activity_refusal
from gflow_cli.api.transports._common import safe_page_url, upload_marker
from gflow_cli.api.transports._mc_common import (
    BOUND_CHIP,
    EMPTY_CHIP,
    FRAME_COMMIT_GRACE_S,
    FRAME_COMMIT_HIDDEN_S,
    FRAME_PICKER_OPEN_S,
    FRAME_SEARCH_ATTEMPTS,
    FRAME_SEARCH_RETRY_PAUSE_S,
    FRAME_THUMB_VISIBLE_S,
    FRAME_UPLOAD_S,
    PICKER,
    PICKER_CONFIRM,
    PICKER_OPTION,
    PICKER_SEARCH,
    UPLOAD_RPC,
    UUID_RE,
    _first_uuid,
    _picker_pane,
    _project_snapshot,
    _unique_display_name,
    _unreadable_rpc_error,
    toolbar_upload,
    url_rpcid,
)
from gflow_cli.api.transports._mc_settings_pane import SettingsPaneMixin
from gflow_cli.api.transports.batchexecute import UNUSUAL_ACTIVITY_REASON, RpcError, rpc_errors
from gflow_cli.errors import (
    AuthExpiredError,
    ContentPolicyError,
    GFlowError,
    MediaUploadRejectedError,
    ReferenceNotFoundError,
    UiSelectorDriftError,
)

if TYPE_CHECKING:
    from playwright.async_api import Page

    from gflow_cli._errors.base import NextAction

log = structlog.get_logger(__name__)

#: What a found-but-unbound upload means for the next run (#1917): ``gflow data sync`` only
#: names rows the catalog already holds, so the found copy stays out of the local catalog.
_IF_FOUND = (
    "If it is there, it is not in the local catalog, so re-running is the simple path: it "
    "uploads the file again, and the earlier copy can be removed in Flow. If it is absent, "
    "re-run. Nothing was spent."
)
#: For a 200 reply gflow cannot bind: Flow may hold the image, so it is not the file (#1914).
UNBOUND_UPLOAD_REMEDIATION = (
    "Flow answered the upload but gflow could not bind a media id, so the image may already "
    f"be in the project: check the project for the upload named in this error. {_IF_FOUND}"
)
#: gRPC codes that refuse before the write (``api/flow_wire.py``): nothing is stored.
_INVALID, _DENIED, _QUOTA, _UNAUTHENTICATED = 3, 7, 8, 16


def _upload_error_frame(errors: list[RpcError], display_name: str, route: str) -> GFlowError:
    """The error for a ``maseQ`` reply carrying error frames (#1914, #1917).

    Reasons decide first, across every frame: a bot check is the WAF error a refused submit
    gets (exit 10), a content-safety reason is a content-policy refusal. Then the first
    frame's code: 3 and 7 refused the file before any write, 16 is a signed-out session, 8
    is Flow's quota. Any other code is reconciled: it answered a request that carried the
    file, and a code such as INTERNAL can follow a committed write (#723).
    """
    err = errors[0]
    code = "no gRPC code" if err.code is None else f"gRPC code {err.code}"
    named = f"{UPLOAD_RPC} answered {code} {upload_marker(display_name)}"
    reasons = [r for e in errors for r in e.reasons]
    if UNUSUAL_ACTIVITY_REASON in reasons:
        return unusual_activity_refusal(
            f"migrated host: Flow refused the upload: {named}, {UNUSUAL_ACTIVITY_REASON}",
            route=route,
            charged="no",
            next_action="wait",
        )
    safety = next((r for r in reasons if r in CONTENT_SAFETY_REASONS), None)
    if safety is not None:
        hint = (
            "Flow filtered this image for intellectual property "
            f"({IMAGE_OUTPUT_IP_FILTER_REASON}); "
            "use a different subject or image. Nothing was spent."
            if safety == IMAGE_OUTPUT_IP_FILTER_REASON
            # the class default is about a prompt; here it is the image
            else (
                "Flow refused this image under its content policy; use a different image. "
                "Nothing was spent."
            )
        )
        return ContentPolicyError(
            detail=f"migrated host: Flow refused the upload: {named}, {safety}",
            route=route,
            charged="no",
            remediation_hint=hint,
        )
    if err.code == _UNAUTHENTICATED:
        return AuthExpiredError(
            detail=f"migrated host: Flow refused the upload as signed out: {named}",
            route=route,
            charged="no",
        )
    action: NextAction = "reconcile"
    hint = (
        "Flow answered the upload with an error, so the file is not shown to be at fault "
        f"and Flow may still hold it: check the project for the upload named in this error. "
        f"{_IF_FOUND}"
    )
    if err.code == _INVALID:  # Flow refused this file: a 1x1 PNG, measured 3/3 (#755)
        action = "fix_input"
        hint = (
            "Flow refuses very small or degenerate images. Re-try with a normal-sized image; "
            "nothing was spent."
        )
    elif err.code == _DENIED:
        action = "none"
        hint = (
            "Flow refused the upload before storing it (PERMISSION_DENIED): check that this "
            "account can add media to the project. Nothing was spent."
        )
    elif err.code == _QUOTA:
        action = "retry_after"
        hint = "Flow's upload quota is exhausted: wait before running it again. Nothing was spent."
    taken = "did not take the upload"
    if err.code == _INVALID:
        taken = f"declined the image ({UPLOAD_RPC} answered INVALID_ARGUMENT)"
        named = upload_marker(display_name)
    return MediaUploadRejectedError(
        detail=f"migrated host: Flow {taken}: {named}",
        status=200,
        route=route,
        next_action=action,
        remediation_hint=hint,
    )


class UploadFrameMixin(SettingsPaneMixin):
    """Frame upload and picker interactions for i2v/r2v."""

    # --- start frame (i2v) ------------------------------------------------------

    async def attach_start_frame(self, page: Page, project_id: str, image_path: Path) -> str:
        """Upload ``image_path`` through the editor's own Upload entry, bind it on the
        Start chip by file name, and return the media id the app's ``maseQ`` reply
        named for it — the id the submit body is then asserted to carry.

        The upload is permanent in the Flow project (it lands in the library like any
        other asset). The picker is library-only and searched by display name, so what
        is uploaded is a run-unique COPY of ``image_path`` — see below.
        """
        from gflow_cli.api.client import validate_image_file  # noqa: PLC0415 - cycle

        await validate_image_file(image_path)
        # No outer budget: each leg is bounded, and an outer one firing first would
        # replace the stage-named failure with a generic "attach timed out".
        media_id, display_name = await self._upload_via_toolbar(page, project_id, image_path)
        await self._pick_frame_by_name(page, display_name, media_id)
        return media_id

    async def attach_end_frame(self, page: Page, project_id: str, image_path: Path) -> str:
        """Upload ``image_path`` through the editor's own Upload entry, bind it on the
        End chip by file name, and return the media id — mirroring
        :meth:`attach_start_frame`. The Start chip must already be bound: the pick
        clicks the first REMAINING empty chip and then requires two bound chips, so
        a silently unbound Start surfaces here instead of mis-binding End.
        """
        from gflow_cli.api.client import validate_image_file  # noqa: PLC0415 - cycle

        await validate_image_file(image_path)
        media_id, display_name = await self._upload_via_toolbar(page, project_id, image_path)
        await self._pick_frame_by_name(
            page, display_name, media_id, chip_label="End", expect_bound_chips=2
        )
        return media_id

    async def upload(self, page: Page, project_id: str, image_path: Path) -> tuple[str, str]:
        """Upload ``image_path`` into the project; ``(media_id, run-unique caption)``.

        The public face of :meth:`_upload_via_toolbar`, for a reference that will be
        mentioned in place on later rows instead of uploaded again (#913).
        """
        return await self._upload_via_toolbar(page, project_id, image_path)

    async def _upload_via_toolbar(
        self, page: Page, project_id: str, image_path: Path
    ) -> tuple[str, str]:
        """Toolbar ``+`` → the ``upload`` menu item → the file chooser → the app's own
        ``maseQ`` upload, observed for the media id it returns. Nothing is replayed.

        Returns ``(media_id, display_name)``. The bytes are handed to the chooser with a
        **run-unique display name** (:func:`_unique_display_name`) rather than the file's
        own, because both callers find the upload again by that name — so the caller must
        search for the name returned here, never for ``image_path.name``.
        """
        display_name = _unique_display_name(image_path)
        route = f"batchexecute:{UPLOAD_RPC}"

        def is_upload(url: str) -> bool:
            return "batchexecute" in url and url_rpcid(url) == UPLOAD_RPC

        async def read_reply(response: Any) -> tuple[int, str | None]:
            status = int(getattr(response, "status", 0) or 0)
            text: str | None = ""
            if status == 200:
                try:
                    text = await response.text()
                except Exception:  # noqa: BLE001 - the write may have persisted
                    text = None
            return status, text

        # A FilePayload, not a path: the display name Flow lists the asset under is ours
        # to choose, so uniqueness needs no copy on disk. `read_bytes` is off-thread: the
        # file is up to MAX_IMAGE_BYTES.
        text = await toolbar_upload(
            page,
            {
                "name": display_name,
                "mimeType": mimetypes.guess_type(image_path.name)[0] or "application/octet-stream",
                "buffer": await asyncio.to_thread(image_path.read_bytes),
            },
            is_upload_url=is_upload,
            read_reply=read_reply,
            timeout_s=FRAME_UPLOAD_S,
            noun="image",
            request_name=UPLOAD_RPC,
            reply_from=f"the upload rpc {UPLOAD_RPC}",
            route=route,
            upload_name=display_name,
            found_hint=_IF_FOUND,
            timeout_hint=(
                "The request left the page and Flow did not answer in time — an "
                "intermittent fault on this host (#719), not your file: check the "
                f"project for the upload named in this error. {_IF_FOUND} The same file "
                "usually succeeds. Re-encoding the image does NOT help; three different "
                "files were ruled out in #719."
            ),
        )
        if text is None:
            service_error = _unreadable_rpc_error(
                UPLOAD_RPC, location=f"{safe_page_url(page.url)} {upload_marker(display_name)}"
            )
            try:
                _, tiles = await _project_snapshot(page, project_id, upload_name=display_name)
                matches = [t["id"] for t in tiles if t["name"] == display_name]
                if (
                    len(matches) == 1
                    and UUID_RE.fullmatch(matches[0])
                    and matches[0].lower() != project_id.lower()
                ):
                    log.info("migrated.upload_recovered", media_id=matches[0])
                    return matches[0], display_name
            except Exception as exc:  # noqa: BLE001 - retain the original uncertain reply
                log.info("migrated.upload_readback_unverified", error_type=type(exc).__name__)
            raise service_error
        # An error frame decides before any id is read: a refusal that happens to carry a
        # UUID must not be bound as an upload.
        errors = [e for e in rpc_errors(text) if e.rpcid == UPLOAD_RPC]
        if errors:
            raise _upload_error_frame(errors, display_name, route)
        media_id = _first_uuid(text)
        if media_id is None:
            raise MediaUploadRejectedError(
                detail=(
                    f"migrated host: {UPLOAD_RPC} answered 200 without a media id "
                    f"{upload_marker(display_name)}"
                ),
                status=200,
                route=route,
                next_action="reconcile",  # Flow may have stored it (#1914)
                remediation_hint=UNBOUND_UPLOAD_REMEDIATION,
            )
        if media_id.lower() == project_id.lower():
            # The measured reply is ``[media_id, project_id, …]``. If the first
            # UUID is the project's, the shape moved under us — and the submit-body
            # assertion could not catch it, since the project id is in every body.
            raise MediaUploadRejectedError(
                detail=(
                    f"migrated host: the first id in the {UPLOAD_RPC} reply is the "
                    f"project id ({project_id}), not a new media id — the reply "
                    "shape changed and the upload cannot be bound safely "
                    f"{upload_marker(display_name)}"
                ),
                status=200,
                route=route,
                next_action="reconcile",
                remediation_hint=UNBOUND_UPLOAD_REMEDIATION,
            )
        log.info("migrated.frame_uploaded", media_id=media_id, status=200)
        return media_id, display_name

    @staticmethod
    async def _open_frame_picker(page: Page, chip_label: str = "Start") -> Any:
        """Click the first remaining empty chip (Start, then End once Start is bound)
        and wait for the library picker's search box."""
        chip = page.locator(EMPTY_CHIP).first
        if not await chip.count():
            raise UiSelectorDriftError(
                detail=(
                    f"migrated host: no empty {chip_label} chip ({EMPTY_CHIP}) to bind the frame "
                    "on — is the Frames submode selected? (host=migrated)"
                ),
            )
        await chip.click(timeout=4000)
        picker = _picker_pane(page)
        try:
            await picker.locator(PICKER_SEARCH).first.wait_for(
                state="visible", timeout=int(FRAME_PICKER_OPEN_S * 1000)
            )
        except Exception as e:
            raise UiSelectorDriftError(
                detail=(
                    f"migrated host: the frame picker ({PICKER}) did not open within "
                    f"{FRAME_PICKER_OPEN_S:.0f}s of clicking the {chip_label} chip (host=migrated)"
                ),
            ) from e
        return picker

    async def _pick_frame_by_name(
        self,
        page: Page,
        name: str,
        media_id: str,
        *,
        chip_label: str = "Start",
        expect_bound_chips: int = 1,
    ) -> None:
        """Empty chip → the library picker → search by display name → first option →
        then ``expect_bound_chips`` bound thumbnails must be visible (1 after Start,
        2 after End). An unbound chip is refused here: an empty Frames submit goes
        out as text-to-video (the labs #125 shape on this host)."""
        for attempt in range(1, FRAME_SEARCH_ATTEMPTS + 1):
            picker = await self._open_frame_picker(page, chip_label)
            search = picker.locator(PICKER_SEARCH).first
            await search.click(timeout=4000)
            await page.keyboard.insert_text(name)
            # Containment, never `_exact` (#860): a picker tile is an icon node followed
            # by the file name, and a locator's text is the concatenation of both --
            # `imageshero-ab12cd34.png` for an asset named `hero-ab12cd34.png`. An anchored
            # match can therefore never hold on this cohort. The display name is
            # run-unique by construction (#792), so a substring is exact enough to be
            # unable to bind a stale copy of the same file.
            options = picker.locator(PICKER_OPTION).filter(has_text=name)
            try:
                await options.first.wait_for(
                    state="visible", timeout=int(FRAME_PICKER_OPEN_S * 1000)
                )
            except Exception as e:
                # What the picker DID list is the diagnostic: the display name an upload
                # gets is an observation per account, not a contract.
                listed = [
                    t.strip() for t in await picker.locator(PICKER_OPTION).all_text_contents()
                ]
                await page.keyboard.press("Escape")
                if attempt < FRAME_SEARCH_ATTEMPTS:
                    log.info("migrated.frame_search_miss", attempt=attempt, listed=len(listed))
                    await asyncio.sleep(FRAME_SEARCH_RETRY_PAUSE_S)
                    continue
                raise ReferenceNotFoundError(
                    detail=(
                        f"migrated host: the frame picker lists no asset named {name!r} after "
                        f"{FRAME_SEARCH_ATTEMPTS} searches of {FRAME_PICKER_OPEN_S:.0f}s (media "
                        f"{media_id}) — the tag after the stem is expected: gflow uploads "
                        "under a run-unique display name so the search cannot bind an "
                        "older copy of the same file (#792). The picker listed: "
                        f"{', '.join(repr(t) for t in listed[:8]) or 'nothing'}"
                    ),
                ) from e
            else:
                # Outside the except above on purpose: a click that fails here is not
                # "the picker never listed it", and must not be reported as one.
                await options.first.click(timeout=4000)
                break
        await self._confirm_frame_bound(
            page,
            media_id,
            label=repr(name),
            chip_label=chip_label,
            expect_bound_chips=expect_bound_chips,
        )

    async def _confirm_frame_bound(
        self,
        page: Page,
        media_id: str,
        *,
        label: str,
        chip_label: str = "Start",
        expect_bound_chips: int = 1,
        event_name: str = "migrated.frame_bound",
    ) -> None:
        """Wait for the frame picker to close (handling #792's confirm cohort) and
        assert ``expect_bound_chips`` bound thumbnails are visible."""
        try:
            await _picker_pane(page).wait_for(
                state="hidden", timeout=int(FRAME_COMMIT_GRACE_S * 1000)
            )
        except engine_timeout_errors():
            # Cohort split (#792): on some accounts the option click no longer commits and
            # the picker waits for its own confirm. Only a TIMEOUT lands here — a closed
            # page or a detached frame is a different failure and travels unchanged, or the
            # probe below would re-raise it from inside this handler as an unmapped
            # traceback (the #752 lesson, already learned one method over at the upload).
            #
            # Visibility, not count(): a detached pane's button still counts, and clicking
            # one waits out its own timeout on something that cannot be clicked.
            confirm = _picker_pane(page).locator(PICKER_CONFIRM).first
            had_confirm = await confirm.is_visible()
            if had_confirm:
                try:
                    await self._click(page, confirm, named=PICKER_CONFIRM, timeout=4000)
                except UiSelectorDriftError:
                    # A confirm that would not take the click is not yet the failure: the
                    # picker this cohort's click DID commit may simply be on its way out.
                    # Fall through to the long wait and let the picker have the last word.
                    log.info("migrated.frame_confirm_click_missed", issue_ref="#792")
                else:
                    log.info("migrated.frame_confirm_clicked", media_id=media_id, issue_ref="#792")
            try:
                await _picker_pane(page).wait_for(
                    state="hidden", timeout=int(FRAME_COMMIT_HIDDEN_S * 1000)
                )
            except Exception as e:
                # Say WHICH of the two it was: a picker that ignored its own confirm is
                # a different drift from one that never offered it, and reporting both
                # as "stayed open" is how the next cohort change reads as this one.
                why = (
                    "even after its confirm was clicked"
                    if had_confirm
                    else f"and carries no confirm ({PICKER_CONFIRM})"
                )
                raise UiSelectorDriftError(
                    detail=(
                        "migrated host: the frame picker stayed open "
                        f"{FRAME_COMMIT_GRACE_S + FRAME_COMMIT_HIDDEN_S:.1f}s after picking "
                        f"{label} {why} (host=migrated)"
                    ),
                ) from e
        try:
            await (
                page.locator(BOUND_CHIP)
                .nth(expect_bound_chips - 1)
                .wait_for(state="visible", timeout=int(FRAME_THUMB_VISIBLE_S * 1000))
            )
        except Exception as e:
            raise UiSelectorDriftError(
                detail=(
                    f"migrated host: the {chip_label} chip did not bind {label} — "
                    f"fewer than {expect_bound_chips} bound chip(s) within "
                    f"{FRAME_THUMB_VISIBLE_S:.0f}s of the pick; refusing to submit what "
                    "would go out as text-to-video (host=migrated)"
                ),
            ) from e
        log.info(event_name, media_id=media_id, chip_label=chip_label)
