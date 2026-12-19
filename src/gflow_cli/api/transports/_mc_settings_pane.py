"""Settings pane interaction, models, aspects, and durations.

A part of `MigratedComposer`, and the shared home of the duration-slider and
credit-quote helpers that the Extend popover reuses (#1249, #1577).
"""

# pyright: reportPrivateUsage=false
from __future__ import annotations

import asyncio
import re
import time
from typing import TYPE_CHECKING, Any

import structlog
from playwright.async_api import Error as PlaywrightError

from gflow_cli.api._engine import engine_timeout_errors
from gflow_cli.api.credit_cap import enforce_credit_cap, parse_credit_quote
from gflow_cli.api.image import ASPECT_TO_CLI, ImageResolution, ThinkingLevel
from gflow_cli.api.image import Aspect as ImageAspect
from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.transports._common import unsupported_image_aspect_error
from gflow_cli.api.transports._mc_common import (
    AGENT_MODE_REMEDIATION,
    ASPECT_LIGATURE,
    FRAMES_LIGATURE,
    IMAGE_ASPECT_LIGATURE,
    IMAGE_ASPECT_MENU_TRIGGER,
    IMAGE_MODEL_MENU_MATCHERS,
    INGREDIENTS_LIGATURE,
    MENU_ITEM,
    OVERLAY,
    PANE_CLOSE_ESCAPES,
    R2V_DURATION_S,
    RADIO,
    RADIOGROUP,
    READY_ANCHOR,
    VIDEO_MODEL_MENU_LABELS,
    VIDEO_MODEL_MENU_MATCHERS,
    VISIBLE_OVERLAY,
    _count,
    _duration,
    _exact,
    _ligature,
    _select_resolution,
    _visible_model_picker,
)
from gflow_cli.api.transports._mc_direct_command import (
    ensure_direct_command,
    video_direct_command,
)
from gflow_cli.api.transports._mc_editor_gate import EditorGateMixin
from gflow_cli.api.video import I2V_DEFAULT_MODEL, Mode, VideoModel
from gflow_cli.errors import ConfigurationError, CreditCapExceededError, UiSelectorDriftError
from gflow_cli.services.model_catalog import retires_on_local

if TYPE_CHECKING:
    from pathlib import Path

    from playwright.async_api import Locator, Page

    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.video import GenerateVideoRequest

log = structlog.get_logger(__name__)
#: The generation settings pane, which holds the duration slider and the quote label.
SETTINGS_PANE = ".cdk-overlay-pane flow-prompt-box-settings"

#: The dropdown's items carry no ligature, only the ratio token (`9:16`) beside a
#: translated word (#1772, `id` locale): the same bar as the upscale resolution token
#: (AGENTS.md). Matched as a whole token; a miss raises exit 23 without clicking an option.
MENU_ITEM_RADIO = "[role='menuitemradio']"


#: The image pane's resolution radios: a group of exactly two, no icon, whose text is a bare
#: ``<n>k`` token (``1k``/``2k``, #1985). The group's aria-label is translated, so it is never
#: read. The token is not a word, which is the same bar as the aspect ratio (AGENTS.md);
#: measured in one locale so far, so a miss raises before any click.
RESOLUTION_TOKEN = re.compile(r"\d+k", re.IGNORECASE)
#: Seconds the clicked resolution radio gets to report ``aria-checked``.
RESOLUTION_READBACK_S = 3.0
RESOLUTION_CLICK_MS = 4000
_RADIO_SETTLE_S: float = 0.2
_SLIDER_SETTLE_S: float = 0.2
_DROPDOWN_POLL_S: float = 0.2
_PANE_CLOSE_SETTLE_S: float = 0.3
_READBACK_POLL_S: float = 0.1


def aspect_token_pattern(token: str) -> re.Pattern[str]:
    """``token`` as a whole ratio: ``1:1`` must not match inside ``21:1`` or ``1:16``."""
    return re.compile(rf"(?<![\d:]){re.escape(token)}(?![\d:])")


#: The duration control, in the generation settings and in the Extend popover alike.
DURATION_SLIDER = "flow-duration-slider"
SLIDER_INPUT = 'input[type="range"]'
#: The pre-submit price label, in the same two places.
CREDIT_QUOTE_LABEL = "flow-credit-cost-label.settings-credit-cost"


async def read_credit_label(pane: Any, *selectors: str, last: bool = False) -> int | None:
    """The quote shown by the first of *selectors* in *pane* that reads as one, or ``None``.

    A label Flow does not render (a Playwright error) or one that is not a single number
    passes on to the next selector. ``last`` reads the last match instead of the first.
    """
    for selector in selectors:
        try:
            labels = pane.locator(selector)
            label = await (labels.last if last else labels.first).inner_text(timeout=2000)
        except PlaywrightError:
            continue
        quoted = parse_credit_quote(label)
        if quoted is not None:
            return quoted
    return None


async def slider_scale(slider: Any, *, ambiguous: str) -> tuple[str | None, str | None, str | None]:
    """``(min, max, step)`` of *slider*, which must match exactly one range input."""
    if await slider.count() != 1:
        raise UiSelectorDriftError(detail=ambiguous)
    return (
        await slider.get_attribute("min"),
        await slider.get_attribute("max"),
        await slider.get_attribute("step"),
    )


async def press_slider(slider: Any, steps: int) -> None:
    """Move *slider* ``steps`` past its start: Home, then ArrowRight, then let it settle.

    The caller reads the value and its label back and checks them; the scale, the range
    check and the messages stay with the caller.
    """
    await slider.press("Home")
    for _ in range(steps):
        await slider.press("ArrowRight")
    await asyncio.sleep(_SLIDER_SETTLE_S)


async def _read_credit_quote(page: Page, max_credits: int | None) -> int | None:
    if max_credits is None:
        return None
    quoted = await read_credit_label(page.locator(SETTINGS_PANE), CREDIT_QUOTE_LABEL)
    log.info("migrated.credit_quote_checked", quoted=quoted, max_credits=max_credits)
    return enforce_credit_cap(
        quoted=quoted,
        max_credits=max_credits,
        route="flow.google.com settings pane",
    )


def invalid_direct_quote(cap: int, reason: str) -> CreditCapExceededError:
    error = CreditCapExceededError(
        detail=f"Cannot confirm Flow's video price ({reason}). Maximum: {cap} credits.",
        quoted=None,
        max_credits=cap,
        route="flow.google.com direct command settings",
    )
    error.remediation_hint = "Check the video settings and price in Flow. Keep the credit cap."
    return error


async def read_direct_video_quote(page: Page, cap: int) -> int:
    """Read only an unambiguous, visible price for the current slash command."""
    try:
        pane = page.locator(SETTINGS_PANE).filter(visible=True)
        labels = pane.locator(CREDIT_QUOTE_LABEL).filter(visible=True)
        if await pane.count() != 1 or await labels.count() != 1:
            raise invalid_direct_quote(cap, "missing or ambiguous price")
        label = await labels.inner_text(timeout=2000)
    except PlaywrightError as exc:
        raise invalid_direct_quote(cap, "unreadable price") from exc
    price = parse_credit_quote(label)
    if not price or re.search(r"[-−]\s*\d", label):
        raise invalid_direct_quote(cap, "no single positive price")
    enforce_credit_cap(quoted=price, max_credits=cap, route="flow.google.com settings pane")
    return price


class SettingsPaneMixin(EditorGateMixin):
    """Settings pane interaction, models, aspects, and durations."""

    _profile_dir: Path | None = None

    # --- settings ---------------------------------------------------------------

    async def _apply_duration_setting(
        self,
        page: Page,
        pane: Locator,
        request: GenerateVideoRequest,
        model: VideoModel | None,
    ) -> None:
        if request.duration is not None:
            if (
                request.mode is Mode.R2V
                and model not in (VideoModel.OMNI_FLASH, VideoModel.OMNI_1_2_FLASH)
                and request.duration != R2V_DURATION_S
            ):
                raise ConfigurationError(
                    detail=(
                        "the SDK restricts Veo/unspecified-model "
                        "reference-to-video to "
                        f"{R2V_DURATION_S}s; at {request.duration}s it does not refuse but "
                        "silently drops the references and submits a text-to-video run "
                        "with their file names typed into the prompt — a full-price clip "
                        "with none of the images on it"
                    ),
                    remediation_hint=(
                        f"Drop --duration (r2v pins {R2V_DURATION_S}s on its own), pass "
                        f"--duration {R2V_DURATION_S}, or run this length on labs with "
                        "GFLOW_CLI_FLOW_HOST=labs.google."
                    ),
                )
            if model is VideoModel.OMNI_1_2_FLASH:
                await self._select_omni12_duration(page, pane, request.duration)
            else:
                await self._select(page, pane, axis="duration", text=f"{request.duration}s")
        elif request.mode is Mode.R2V:
            if model is VideoModel.OMNI_1_2_FLASH:
                await self._select_omni12_duration(page, pane, R2V_DURATION_S)
            else:
                await self._pin_r2v_duration(page, pane)

    async def _apply_video_mode(
        self,
        page: Page,
        pane: Locator,
        request: GenerateVideoRequest,
        *,
        direct_chip: bool,
    ) -> None:
        if direct_chip:
            return
        await self._select(page, pane, axis="mode", lig="videocam")
        if request.mode is Mode.I2V:
            # Frames renders the Start/End chips the attach stage binds to. Flow
            # remembers the last submode per account, so it is set, not assumed.
            await self._select(page, pane, axis="submode", lig=FRAMES_LIGATURE)
        if request.mode is Mode.R2V or request.reference_entities:
            # Ingredients is where references live, and the app derives the r2v model
            # key from this plus the picker choice — the same run sends
            # veo_3_1_r2v_lite_low_priority here and veo_3_1_lite_low_priority under
            # Frames — so nothing maps that by hand.
            #
            # A CHARACTER reference needs it too, whatever mode the caller asked for
            # (#723). Flow treats an attached character as reference-to-video: the
            # 2026-09-07 payload capture, taken in Ingredients, submitted
            # `abra_r2v_8s`. A t2v request that attached a character chip while the
            # composer sat under Frames clicked submit and got no reply at all —
            # measured, not inferred. So the submode follows the REFERENCE, not the
            # mode name.
            await self._select(page, pane, axis="submode", lig=INGREDIENTS_LIGATURE)

    async def apply_video_settings(self, page: Page, request: GenerateVideoRequest) -> int | None:
        """Mode, model, aspect, duration, count — through the radios, with read-back.

        Model goes first: like on labs.google the duration row is model-state.
        """
        direct_chip = await ensure_direct_command(
            page, video_direct_command(request.mode), capped_video=self._capped_video
        )
        if self._direct_video and not direct_chip and request.max_credits is not None:
            raise invalid_direct_quote(request.max_credits, "composer changed before settings")
        self._direct_video = direct_chip
        pane = await self._open_pane(page)
        try:
            await self._apply_video_mode(page, pane, request, direct_chip=direct_chip)
            model = request.model
            if model is None and request.mode is Mode.I2V:
                # #125: a queued MCP payload carries model=None, and without this bind
                # the editor submits on whatever tier it last remembered — possibly a
                # 100-credit one for a run the caller expected to cost 10.
                model = I2V_DEFAULT_MODEL
                log.info("migrated.i2v_model_defaulted", model=model.value, issue_ref="#125")
            if model is not None:
                await self._select_model(page, pane, model)
            await self._select(page, pane, axis="aspect", lig=ASPECT_LIGATURE[request.aspect])
            await self._apply_duration_setting(page, pane, request, model)
            if request.resolution is not None:
                await _select_resolution(page, pane, request.resolution)
            await self._select(page, pane, axis="count", text=f"x{request.count}")
            if direct_chip and request.max_credits is not None:
                quoted = await read_direct_video_quote(page, request.max_credits)
            else:
                quoted = await _read_credit_quote(page, request.max_credits)
            log.info(
                "migrated.settings_applied",
                aspect=request.aspect.value,
                duration=request.duration,
                resolution=request.resolution,
                count=request.count,
                # The EFFECTIVE model — `request.model` is None on an i2v run that
                # took the #125 default, and logging that read as "no model bound".
                model=model.value if model else None,
            )
        except BaseException:
            # A close failure must never replace the error that is already travelling.
            # `_close_pane` in a bare `finally` did exactly that: a `--model` Flow does
            # not offer raises ConfigurationError (exit 11) naming the offered models,
            # and a stuck pane then overwrote it with UiSelectorDriftError (exit 23),
            # losing the list the user needed. On this path the pane is best-effort.
            await self._close_pane(page, strict=False)
            raise
        await self._close_pane(page, strict=True)
        return quoted

    async def apply_image_settings(self, page: Page, request: GenerateImageRequest) -> None:
        """Bind Image mode, model, thinking level, aspect, and count with read-back."""
        direct_chip = await ensure_direct_command(page, "image")
        pane = await self._open_pane(page)
        try:
            if not direct_chip:
                await self._select(page, pane, axis="mode", lig="image")
            await self._select_image_model(page, pane, request.model)
            if request.resolution is not None:
                await self._select_image_resolution(page, pane, request.resolution)
            if request.thinking_level is not None:
                await self._select_image_thinking_level(page, pane, request.thinking_level)
            await self._select_image_aspect(page, pane, request.aspect)
            await self._select(page, pane, axis="count", text=f"x{request.count}")
            log.info(
                "migrated.image_settings_applied",
                model=request.model.value,
                aspect=request.aspect.value,
                count=request.count,
                thinking_level=request.thinking_level.value if request.thinking_level else None,
                resolution=request.resolution.value if request.resolution else None,
            )
        except BaseException:
            await self._close_pane(page, strict=False)
            raise
        await self._close_pane(page, strict=True)

    async def _find_resolution_group(self, pane: Any) -> tuple[Any, list[str]]:
        """The unique icon-free 2-radio group of ``<n>k`` tokens, and its tokens (#1985)."""
        groups = pane.locator(RADIOGROUP)
        found: list[tuple[Any, list[str]]] = []
        for idx in range(await groups.count()):
            group = groups.nth(idx)
            radios = group.locator(RADIO)
            if (
                await group.locator("mat-icon, .google-symbols").count()
                or await radios.count() != 2
            ):
                continue
            labels = [" ".join(t.split()) for t in await radios.all_text_contents()]
            if all(RESOLUTION_TOKEN.fullmatch(lbl) for lbl in labels):
                found.append((group, labels))
        if not found:
            raise ConfigurationError(
                detail=(
                    "the migrated Flow host showed no image resolution control for this "
                    f"account and model ({await groups.count()} option groups shown)"
                ),
                remediation_hint=(
                    "Drop --resolution, or use Nano Banana 3 (--model nano3) on an account "
                    "whose settings pane shows a 1k/2k row."
                ),
                charged="no",
                retryable=False,
            )
        if len(found) > 1:
            raise UiSelectorDriftError(
                detail=(
                    f"migrated host: {len(found)} ambiguous 1k/2k radiogroups matched while "
                    "locating the image resolution toggle (host=migrated)"
                ),
            )
        return found[0]

    async def _select_image_resolution(
        self, page: Page, pane: Any, resolution: ImageResolution
    ) -> None:
        """Click the ``1k``/``2k`` radio by its token, then read ``aria-checked`` back."""
        group, labels = await self._find_resolution_group(pane)
        wanted = [i for i, lbl in enumerate(labels) if lbl.lower() == resolution.value]
        if len(wanted) > 1:
            raise UiSelectorDriftError(
                detail=(
                    f"migrated host: {len(wanted)} ambiguous radios match image resolution "
                    f"{resolution.value!r} (offered: {', '.join(labels)}) (host=migrated)"
                ),
            )
        if not wanted:
            # The pane may offer a token gflow does not take (`4k`): name only those it does.
            offered = {lbl.lower() for lbl in labels}
            usable = [r.value for r in ImageResolution if r.value in offered]
            hint = " or ".join(f"--resolution {v}" for v in usable)
            raise ConfigurationError(
                detail=(
                    f"image resolution {resolution.value!r} is not offered by this account's "
                    f"settings pane; offered: {', '.join(labels)}"
                ),
                remediation_hint=(
                    f"Use {hint}, or drop --resolution." if usable else "Drop --resolution."
                ),
                charged="no",
                retryable=False,
            )
        token = resolution.value
        if await self._resolution_checked(group, token):
            log.info("migrated.image_resolution_already_selected", resolution=token)
            return
        radio = await self._resolution_radio(group, token)
        await self._click(page, radio, named="image resolution option", timeout=RESOLUTION_CLICK_MS)
        deadline = time.monotonic() + RESOLUTION_READBACK_S
        while not await self._resolution_checked(group, token):
            if time.monotonic() >= deadline:
                raise UiSelectorDriftError(
                    detail=(
                        f"migrated host: image resolution radio {token!r} did not "
                        "become aria-checked after the click (host=migrated)"
                    ),
                )
            await asyncio.sleep(_READBACK_POLL_S)
        log.info("migrated.image_resolution_selected", resolution=token)

    @staticmethod
    async def _resolution_radio(group: Any, token: str) -> Any:
        """The one radio in ``group`` labelled ``token``, as a locator filtered by the token.

        Playwright re-resolves a locator on every action, so an index (``nth``) read from the
        labels would follow a reorder to the other token's radio for the click or the
        read-back. A filter on the token keeps its identity from the label match through
        both. ``None`` is never returned: no match or several raise, and a read-back treats
        that as "not checked".
        """
        radio = group.locator(RADIO).filter(
            has_text=re.compile(rf"^\s*{re.escape(token)}\s*$", re.IGNORECASE)
        )
        hits = await radio.count()
        if hits != 1:
            raise UiSelectorDriftError(
                detail=(
                    f"migrated host: {hits} image resolution radios match {token!r} "
                    "after re-reading the group (host=migrated)"
                ),
            )
        return radio

    async def _resolution_checked(self, group: Any, token: str) -> bool:
        """``aria-checked`` of the radio labelled ``token``; a radio that went away reads False.

        Bounded by 500 ms, not the engine's 30 s default, so a detached radio still ends
        at the caller's read-back deadline. Both engines' timeout classes count; a closed
        page is a different failure and travels unchanged.
        """
        from gflow_cli.api._engine import engine_timeout_errors  # noqa: PLC0415 - cycle

        try:
            radio = await self._resolution_radio(group, token)
            return await radio.get_attribute("aria-checked", timeout=500) == "true"
        except engine_timeout_errors():
            return False
        except UiSelectorDriftError:
            return False

    async def _find_thinking_level_group(self, pane: Any) -> Any:
        """Locate the unique locale-invariant thinking-level radiogroup in the image pane."""
        groups = pane.locator(RADIOGROUP)
        group_count = await groups.count()
        candidates: list[Any] = []
        for idx in range(group_count):
            group = groups.nth(idx)
            if await group.locator("mat-icon, .google-symbols").count():
                continue
            radios = group.locator(RADIO)
            if await radios.count() not in (2, 3):
                continue
            labels = [" ".join(t.split()) for t in await radios.all_text_contents()]
            if any(any(ch.isdigit() for ch in lbl) for lbl in labels):
                continue
            candidates.append(group)
        if not candidates:
            raise ConfigurationError(
                detail=(
                    "the migrated Flow host renders no thinking-level control for image model "
                    f"({group_count} option groups shown)"
                ),
                remediation_hint=(
                    "Omit --thinking-level or select a model that exposes thinking-level controls."
                ),
            )
        if len(candidates) > 1:
            raise UiSelectorDriftError(
                detail=(
                    f"migrated host: {len(candidates)} ambiguous text-only radiogroups matched "
                    "while locating image thinking-level toggle (host=migrated)"
                ),
            )
        return candidates[0]

    async def _select_image_thinking_level(
        self, page: Page, pane: Any, thinking_level: ThinkingLevel
    ) -> None:
        """Select image thinking level by structural toggle-group position (locale-invariant)."""
        radios = (await self._find_thinking_level_group(pane)).locator(RADIO)
        n_radios = await radios.count()
        try:
            target_idx = thinking_level.radio_index(n_radios)
        except ValueError as exc:
            raise ConfigurationError(
                detail=str(exc),
                remediation_hint="Choose a thinking level offered by the Flow settings pane.",
            ) from exc
        target = radios.nth(target_idx)
        if await target.get_attribute("aria-checked") == "true":
            log.info(
                "migrated.image_thinking_level_already_selected",
                thinking_level=thinking_level.value,
                option_count=n_radios,
            )
            return
        await target.click(timeout=4000)
        deadline = time.monotonic() + 3.0
        while await radios.nth(target_idx).get_attribute("aria-checked") != "true":
            if time.monotonic() >= deadline:
                raise UiSelectorDriftError(
                    detail=(
                        f"migrated host: image thinking-level radio {thinking_level.value!r} "
                        f"(index {target_idx}/{n_radios}) did not become aria-checked "
                        "(host=migrated)"
                    ),
                )
            await asyncio.sleep(_READBACK_POLL_S)
        log.info(
            "migrated.image_thinking_level_selected",
            thinking_level=thinking_level.value,
            option_count=n_radios,
        )

    async def _open_pane(self, page: Page) -> Any:

        await self._dismiss_cookie_bar(page)
        # And again here, not only in `ensure_editor` (#859). That probe runs one frame
        # after `domcontentloaded`, before Angular has rendered anything, so the promo
        # modal it is looking for does not exist yet and `is_visible()` returns False --
        # which is why a run blocked by one logs NEITHER `migrated.dialog_dismissed` nor
        # `migrated.dialog_not_dismissed`. By the time the first real click is made the
        # dialog IS up, and its CDK backdrop is what the post-mortem named.
        await self._dismiss_dialog(page)
        trigger = page.locator(READY_ANCHOR).first
        try:
            # Visibility, not `count()`. Agent mode leaves the trigger in the DOM under a
            # bare `hidden` (#749), and the mode can flip between `ensure_editor` and
            # here — a count-guard then walks into a click that expires as a bare
            # Playwright TimeoutError, with no exit code and no mention of the mode.
            await trigger.wait_for(state="visible", timeout=5000)
        except Exception as e:
            why = (
                f" — the account is in Flow's agent mode, which hides it; {AGENT_MODE_REMEDIATION}"
                if await self._agent_chip_pressed(page)
                else ""
            )
            detail = await self._ui_failure_detail(
                page,
                phase="wait_settings_trigger",
                selector=READY_ANCHOR,
                detail=(
                    f"migrated host: the settings trigger ({READY_ANCHOR}) is not visible"
                    f"{why} (host=migrated)"
                ),
                error=e,
            )
            raise UiSelectorDriftError(detail=detail) from e
        # The other half of #752 finding #7: the guard above became a visibility wait,
        # this click stayed bare, and the comment above describes what it went on doing.
        await self._click(page, trigger, named=READY_ANCHOR, timeout=5000)
        # THE overlay that holds the option groups — not `.last`: once the model
        # menu (a second overlay) has opened and closed, a detached menu pane can
        # still be the last one in the DOM, and every axis after `--model` then
        # reads "0 option groups" (measured 2026-09-05, $0 run).
        pane = page.locator(OVERLAY).filter(has=page.locator(RADIOGROUP)).last
        try:
            await pane.locator(RADIOGROUP).first.wait_for(state="visible", timeout=8000)
        except Exception as e:
            detail = await self._ui_failure_detail(
                page,
                phase="discover_settings_pane",
                selector=f"{OVERLAY} -> {RADIOGROUP}",
                detail=(
                    "migrated host: the settings pane opened but rendered no option "
                    "groups ([role='radiogroup']) (host=migrated)"
                ),
                error=e,
            )
            raise UiSelectorDriftError(detail=detail) from e
        return pane

    def _blocking_overlays(self, page: Page) -> Any:
        """Visible overlays that are ours to dismiss — the settings pane and the model
        menu, identified by what they contain.

        Scoped rather than every ``.cdk-overlay-pane``: those classes are generic CDK
        and Flow mounts snackbars, tooltips and dialogs in the same container, none of
        which cover the composer or answer to Escape. An unrelated toast visible at the
        wrong moment would otherwise burn both escapes and abort a run that was fine.
        """
        return page.locator(VISIBLE_OVERLAY).filter(
            has=page.locator(f"{RADIOGROUP}, {MENU_ITEM}, {MENU_ITEM_RADIO}")
        )

    async def _close_pane(self, page: Page, *, strict: bool = True) -> None:
        """Dismiss every visible settings/menu overlay, and verify that none is left.

        ``strict=False`` downgrades a stuck pane to a warning. It is passed on the path
        where an exception is already in flight, so a close failure cannot mask the
        error the caller actually needs — see :meth:`apply_video_settings`.

        One Escape is not enough after ``--model``. Selecting from the menu leaves
        Angular with **two** stacked overlays — the settings pane and the menu opened
        over it — and each Escape dismisses exactly one, so a single press closed only
        the menu and left the settings pane covering the composer. ``send_prompt``'s
        click then failed Playwright's actionability check and surfaced ~5 s later as a
        bare ``TimeoutError`` naming ``[contenteditable='true']``, with nothing pointing
        at the pane. Field-reported as "switch the model and the run dies; re-run with
        the same model and it works" — a re-run binds the model at the button read-back,
        never opens the menu, and so never stacks the second overlay.

        Measured 2026-09-05 at $0 (spike
        ``2026-09-05-migrated-model-menu-lower-priority.md``): after a switch the
        composer's bounding box is **identical** for 12 s — it was never unstable — while
        ``.cdk-overlay-pane:visible`` stays at 1; one more Escape takes it to 0 and the
        prompt types.

        The old read-back *did* notice — ``migrated.pane_still_open`` fires on the
        pre-fix source, confirmed by replaying it against the live host. It was a
        warning: the run continued, the composer click timed out 5 s later, and the
        error it raised named ``[contenteditable='true']`` with no reference to the
        warning that had predicted it. The observation was there and only the
        consequence was missing, so it is now the failure itself.

        A pane that will not close is raised here, pre-submit and at $0, rather than left
        for the composer click to report as an unattributable timeout.
        """
        for _ in range(PANE_CLOSE_ESCAPES):
            # Re-queried every pass rather than held: the count has to be re-read after
            # each Escape, and a locator built once is only re-evaluated because
            # Playwright's are lazy — not a property worth depending on here.
            if not await self._blocking_overlays(page).count():
                return
            await page.keyboard.press("Escape")
            await asyncio.sleep(_PANE_CLOSE_SETTLE_S)
        remaining = await self._blocking_overlays(page).count()
        if not remaining:
            return
        log.warning("migrated.pane_still_open", visible_overlays=remaining, strict=strict)
        if not strict:
            return
        detail = await self._ui_failure_detail(
            page,
            phase="close_settings_pane",
            selector=VISIBLE_OVERLAY,
            detail=(
                f"migrated host: {remaining} overlay(s) still visible after "
                f"{PANE_CLOSE_ESCAPES} Escape presses — the settings pane would cover the "
                f"composer and the prompt could not be typed (host=migrated)"
            ),
            error=f"{remaining} visible overlay(s)",
        )
        raise UiSelectorDriftError(detail=detail)

    async def _select_omni12_duration(self, page: Page, pane: Any, seconds: int) -> None:
        """Measured Omni 1.2 slider: index 0..12 maps to 3..15 seconds.

        Free accounts expose 0..7 (3..10 seconds). Never clamp a subscriber-only
        duration or reinterpret a changed slider: validate the structure and read
        both its index and displayed seconds back before leaving settings.
        """
        component = pane.locator(DURATION_SLIDER)
        slider = component.locator(SLIDER_INPUT)
        try:
            await page.locator(MENU_ITEM).first.wait_for(state="hidden", timeout=4000)
            await slider.first.wait_for(state="visible", timeout=4000)
        except PlaywrightError as exc:
            raise UiSelectorDriftError(
                detail="Omni 1.2 duration slider missing (model menu open or slider unmounted)"
            ) from exc
        minimum, maximum, step = await slider_scale(
            slider, ambiguous="Omni 1.2 duration slider ambiguous"
        )
        if minimum != "0" or maximum not in ("7", "12") or step != "1":
            raise UiSelectorDriftError(detail="Omni 1.2 duration slider range changed")
        index = seconds - 3
        if not 0 <= index <= int(maximum) or not await slider.is_enabled():
            raise ConfigurationError(
                detail=f"Omni 1.2 duration {seconds}s is not offered by this account",
                remediation_hint="Choose an offered duration; 11–15s requires a Google AI plan.",
            )
        await press_slider(slider, index)
        label = await component.locator(".duration-slider-value").inner_text()
        actual_index = await slider.input_value()
        if actual_index != str(index) or not _duration(f"{seconds}s").search(label):
            raise UiSelectorDriftError(
                detail=(
                    f"Omni 1.2 duration slider did not bind {seconds}s: "
                    f"index={actual_index}, label={label!r}"
                )
            )

    async def _pin_r2v_duration(self, page: Page, pane: Any) -> None:
        """Bind the base duration for a references run, when this pane offers durations.

        The editor REMEMBERS the last duration, so an r2v run that passes none inherits
        whatever the previous run left behind — and below :data:`R2V_DURATION_S` the app
        degrades an ingredients run to text-to-video instead of refusing it. That is the
        same shape as #125 one axis over: "no opinion" is not what the caller gets, the
        editor's memory is.

        Best-effort by construction. A cohort that renders no duration row already submits
        the base tier, so a missing row is the correct state, not an error — which is why
        this cannot go through :meth:`_select`, whose duration branch raises exit 11.
        """
        wanted = f"{R2V_DURATION_S}s"
        if not await pane.locator(RADIO).filter(has_text=_duration(wanted)).count():
            log.info("migrated.r2v_duration_row_absent", wanted=wanted)
            return
        await self._select(page, pane, axis="duration", text=wanted)
        log.info("migrated.r2v_duration_pinned", seconds=R2V_DURATION_S, issue_ref="#639")

    async def _select(
        self,
        page: Page,
        pane: Any,
        *,
        axis: str,
        lig: str | None = None,
        text: str | None = None,
    ) -> None:
        """Click one radio and read ``aria-checked`` back; re-query once on a stale node."""
        radios = pane.locator(RADIO)
        wanted = text if text is not None else str(lig)
        matches = (
            radios.filter(has=_ligature(page, lig))
            if lig
            else radios.filter(
                has_text=_duration(wanted)
                if axis == "duration"
                else (_count(wanted) if axis == "count" else _exact(wanted))
            )
        )
        target = matches.first
        if not await target.count():
            groups = await pane.locator(RADIOGROUP).count()
            # Only the duration row is a per-account/model capability (#650) — a missing
            # mode/aspect/count radio, or an empty pane, is the DOM having changed.
            if axis != "duration" or groups == 0:
                raise UiSelectorDriftError(
                    detail=(
                        f"migrated host: no '{axis}' radio offering {wanted!r} in the settings "
                        f"pane ({groups} option groups rendered) (host=migrated)"
                    ),
                )
            raise ConfigurationError(
                detail=(
                    f"the migrated Flow host renders no duration control offering {wanted!r} "
                    f"for this account and model ({groups} option groups shown)"
                ),
                remediation_hint=(
                    "Drop --duration to accept Flow's default length, or pick a model whose "
                    "settings pane shows a duration row (on the maintainer cohort only "
                    "Omni 1.1 Flash does)."
                ),
            )
        if await target.get_attribute("aria-checked") == "true":
            return
        await target.click(timeout=4000)
        await asyncio.sleep(_RADIO_SETTLE_S)
        if await matches.first.get_attribute("aria-checked") == "true":
            return
        raise UiSelectorDriftError(
            detail=(
                f"migrated host: the '{axis}' radio {wanted!r} did not become aria-checked "
                f"after the click (host=migrated)"
            ),
        )

    async def _select_model(self, page: Page, pane: Any, model: VideoModel) -> None:
        matcher = VIDEO_MODEL_MENU_MATCHERS.get(model)
        if matcher is None:
            raise ConfigurationError(
                detail=(
                    f"gflow has no flow.google.com selector for model '{model.value}' — "
                    f"this is a gap in gflow's table, not a reading of Flow's menu. "
                    f"Selectors exist for: {', '.join(VIDEO_MODEL_MENU_LABELS.values())}"
                ),
                remediation_hint="Pass --model with one of the offered names, or omit it.",
            )
        button = await _visible_model_picker(page, pane, what="model picker")
        current = (await button.text_content() or "").strip()
        if matcher.matches(current):
            # Logged, because otherwise this path is invisible: a run that short-circuits
            # here emits no model event at all, and a field timeline cannot tell "bound
            # the tier you asked for" from "never touched the picker". The 2026-09-05
            # live run needed a separate $0 probe to answer exactly that.
            log.info("migrated.model_already_selected", model=current, requested=model.value)
            return
        await self._click(page, button, named="model picker", timeout=4000)
        items = page.locator(MENU_ITEM)
        try:
            await items.first.wait_for(state="visible", timeout=5000)
        except Exception as e:
            raise UiSelectorDriftError(
                detail="migrated host: model menu ([role='menuitem']) did not open (host=migrated)",
            ) from e
        # Matched in Python rather than through a `has_text` filter: the menu is read
        # back for the refusal diagnostic anyway, an *exclusion* is not expressible as
        # `has_text`, and more than one hit has to REFUSE instead of resolving `.first`
        # (#539 — the labs A/B that proved a `.first` on an ambiguous selector picks a
        # tier the user never asked for, and Flow bills for it).
        offered = [t.strip() for t in await items.all_text_contents()]
        hits = matcher.hits(offered)
        if not hits:
            await page.keyboard.press("Escape")
            # #1375: stated whatever today's date is, since Flow may move the day.
            when = retires_on_local(model, profile_dir=self._profile_dir)
            leaving = f"; Flow listed it as leaving on {when.isoformat()}" if when else ""
            raise ConfigurationError(
                detail=(
                    f"model '{model.value}' is not offered on this account's migrated Flow "
                    f"host{leaving}; offered: {', '.join(offered)}"
                ),
                remediation_hint="Pass --model with one of the offered names, or omit it.",
            )
        if len(hits) > 1:
            await page.keyboard.press("Escape")
            raise ConfigurationError(
                detail=(
                    f"model '{model.value}' matched {len(hits)} entries in the migrated model "
                    f"menu ({', '.join(offered[i] for i in hits)}) — refusing rather than "
                    f"guessing which tier Flow would bill"
                ),
                remediation_hint=(
                    "Pass a --model that names one entry, or omit it to accept Flow's default."
                ),
            )
        await items.nth(hits[0]).click(timeout=4000)
        log.info("migrated.model_selected", model=offered[hits[0]], requested=model.value)

    async def _select_image_aspect(self, page: Page, pane: Any, aspect: ImageAspect) -> None:
        """Bind the aspect: a ligature radio, or the ratio-token dropdown (#1772, #1967)."""
        trigger = pane.locator(IMAGE_ASPECT_MENU_TRIGGER).first
        if not await trigger.count():
            lig = IMAGE_ASPECT_LIGATURE.get(aspect)
            if lig is None:
                raise unsupported_image_aspect_error(
                    aspect, surface="this account's legacy 5-radio settings pane"
                )
            await self._select(page, pane, axis="aspect", lig=lig)
            return
        token = ASPECT_TO_CLI[aspect]
        pattern = aspect_token_pattern(token)
        if pattern.search(await trigger.text_content() or ""):
            log.info("migrated.image_aspect_already_selected", aspect=token, issue_ref="#1772")
            return
        await self._click(page, trigger, named="image aspect menu", timeout=4000)
        items = page.locator(MENU_ITEM_RADIO)
        try:
            await items.first.wait_for(state="visible", timeout=5000)
        except engine_timeout_errors() as e:
            raise UiSelectorDriftError(
                detail=f"migrated host: image aspect menu ({MENU_ITEM_RADIO}) did not open "
                "(host=migrated)",
            ) from e
        offered = [text.strip() for text in await items.all_text_contents()]
        hits = [i for i, text in enumerate(offered) if pattern.search(text)]
        if len(hits) != 1:
            await page.keyboard.press("Escape")
            raise UiSelectorDriftError(
                detail=(
                    f"migrated host: image aspect {token} matched {len(hits)} entries in the "
                    f"aspect menu; offered: {', '.join(offered)} (host=migrated)"
                ),
            )
        await self._click(page, items.nth(hits[0]), named="image aspect option", timeout=4000)
        # The clicked item detaches when the menu closes, so the trigger is read back (#1772).
        shown = ""
        for _ in range(10):
            shown = await trigger.text_content() or ""
            if pattern.search(shown):
                break
            await asyncio.sleep(_DROPDOWN_POLL_S)
        else:
            raise UiSelectorDriftError(
                detail=(
                    f"migrated host: the aspect menu shows {shown.strip()!r} after choosing "
                    f"{token} (host=migrated)"
                ),
            )
        log.info("migrated.image_aspect_selected", aspect=token, issue_ref="#1772")

    async def _select_image_model(self, page: Page, pane: Any, model: ImageModel) -> None:
        matcher = IMAGE_MODEL_MENU_MATCHERS.get(model)
        if matcher is None:
            raise ConfigurationError(
                detail=(
                    f"gflow has no flow.google.com selector for image model "
                    f"'{model.value}' — a gap in gflow's table, not a reading of Flow's menu"
                ),
                remediation_hint=(
                    "Use nano2 or nano3. GFLOW_CLI_FLOW_HOST=labs.google only "
                    "helps if Flow still serves you labs."
                ),
            )
        button = await _visible_model_picker(page, pane, what="image model picker")
        current = (await button.text_content() or "").strip()
        if matcher.matches(current):
            log.info("migrated.image_model_already_selected", model=current, requested=model.value)
            return
        await self._click(page, button, named="image model picker", timeout=4000)
        items = page.locator(MENU_ITEM)
        try:
            await items.first.wait_for(state="visible", timeout=5000)
        except engine_timeout_errors() as e:
            # #1773: a raw TimeoutError here exited 1 with `charged: maybe`; nothing
            # has been submitted yet, so it is drift (exit 23), as in `_select_model`.
            raise UiSelectorDriftError(
                detail=(
                    f"migrated host: image model menu ({MENU_ITEM}) did not open after "
                    f"clicking the picker showing {current!r} (host=migrated)"
                ),
            ) from e
        offered = [text.strip() for text in await items.all_text_contents()]
        hits = matcher.hits(offered)
        if len(hits) != 1:
            await page.keyboard.press("Escape")
            # #2048: as the video refusal does; only a menu without the model can mean that.
            when = None if hits else retires_on_local(model, profile_dir=self._profile_dir)
            leaving = f"; Flow listed it as leaving on {when.isoformat()}" if when else ""
            raise ConfigurationError(
                detail=(
                    f"image model '{model.value}' matched {len(hits)} entries on the migrated "
                    f"host{leaving}; offered: {', '.join(offered)}"
                ),
                remediation_hint="Choose one offered image model or omit --model.",
            )
        await items.nth(hits[0]).click(timeout=4000)
        log.info("migrated.image_model_selected", model=offered[hits[0]], requested=model.value)
