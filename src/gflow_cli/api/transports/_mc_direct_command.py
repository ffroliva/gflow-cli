"""Flow's 2026-12-15 agent-centric direct-command composer (#2109).

On accounts served Flow's agent-centric layout (``flow-prompt-box.is-agent-centric``),
``.settings-trigger-button`` mounts ``hidden=""`` and neither ``button.agent-mode-chip``
nor ``flow-agent-mode-switch`` exists. Direct generation is still present: typing ``/``
in the ProseMirror composer opens ``flow-direct-command-menu`` with three structural
options distinguished by Material Symbols ligature:

- ``image`` (``/image`` — direct image generation)
- ``videocam`` (``/video`` — direct video generation, t2v/r2v and ``@`` mentions)
- ``motion_blur`` (``/animate`` — direct frame animation with Start/End frame chips)

Selecting an option mounts ``flow-direct-command-chip`` (outside ``[contenteditable]``)
and un-hides ``.settings-trigger-button``, opening the existing ``flow-prompt-box-settings``
pane without the legacy top-level ``mode`` / ``submode`` radio rows.

On the same layout, ``TOOLBAR_ADD`` no longer exists outside ``flow-agent-centric-nav-rail``:
local uploads open the file chooser from ``button.sidebar-upload-btn`` inside
``flow-add-menu-popover-content`` (opened from the prompt box's ``add`` button or an empty
frame chip).

Every selector is structural or a Material Symbols ligature — never translated text or
``aria-label``.
"""

# pyright: reportPrivateUsage=false
from __future__ import annotations

import contextlib
import inspect
from typing import TYPE_CHECKING, Any, Literal

import structlog

from gflow_cli.api._engine import engine_timeout_errors, retryable_engine_errors
from gflow_cli.api.transports._common import safe_page_url
from gflow_cli.api.transports._mc_common import (
    AGENT_MODE_CHIP_ANY,
    COMPOSER,
    EMPTY_CHIP,
    FRAME_PICKER_OPEN_S,
    MENU_ITEM,
    OVERLAY,
    PICKER,
    READY_ANCHOR,
    TOOLBAR_ADD,
    UPLOAD_MENU_ITEM,
    _ligature,
)
from gflow_cli.api.video import Mode
from gflow_cli.config import get_settings
from gflow_cli.errors import ConfigurationError, UiSelectorDriftError

if TYPE_CHECKING:
    from playwright.async_api import Page

log = structlog.get_logger(__name__)

#: The three direct-generation slash commands, identified by their ``mat-icon`` ligature.
DirectCommandLigature = Literal["image", "videocam", "motion_blur"]
DIRECT_COMMAND_LIGATURES: tuple[DirectCommandLigature, ...] = (
    "image",
    "videocam",
    "motion_blur",
)

#: Agent-centric prompt box root (measured 2026-12-15 on AI Ultra English and zh-CN accounts).
AGENT_CENTRIC_BOX = "flow-prompt-box.is-agent-centric"
#: The agent settings gear inside the agent-centric prompt box.
AGENT_CENTRIC_GEAR = (
    "flow-creative-agent-prompt-box button.agent-settings-button"
    ":has(mat-icon:text-is('settings_2'))"
)
#: Overlay menu opened by typing ``/`` into the agent-centric ProseMirror composer.
DIRECT_COMMAND_MENU = f"{OVERLAY} flow-direct-command-menu"
# Never send a slash to an unrelated editable field during Angular remounts.
DIRECT_COMMAND_EDITOR = f"flow-prompt-box {COMPOSER}:visible"
#: Structural option button inside :data:`DIRECT_COMMAND_MENU`.
DIRECT_COMMAND_OPTION = "button.direct-command-option[role='option']"
#: Mounted chip indicating an active direct-generation command (sibling of ProseMirror).
DIRECT_COMMAND_CHIP = "flow-direct-command-chip"
#: Close control on :data:`DIRECT_COMMAND_CHIP` that clears the active slash command.
DIRECT_COMMAND_CHIP_REMOVE = (
    f"{DIRECT_COMMAND_CHIP} button.direct-command-chip-remove, "
    f"{DIRECT_COMMAND_CHIP} button:has(mat-icon:text-is('close'))"
)
#: Read-only presence anchor proving the 2026-12-15 agent-centric direct-capable composer.
DIRECT_COMMAND_ANCHOR = f"{AGENT_CENTRIC_BOX} {AGENT_CENTRIC_GEAR}, {DIRECT_COMMAND_CHIP}"

#: Prompt-box ``+`` button that opens ``flow-add-menu-popover-content`` when not in ``/animate``.
PROMPT_BOX_ADD = "flow-prompt-box button:has(mat-icon:text-is('add'))"
#: Either upload trigger of the popover path: the prompt-box ``+`` or an empty frame chip.
ADD_TRIGGER_ANY = f"{PROMPT_BOX_ADD}, {EMPTY_CHIP}"
#: Upload button inside ``flow-add-menu-popover-content`` on the 2026-12-15 layout.
POPOVER_UPLOAD_BUTTON = (
    f"{OVERLAY} {PICKER} button.sidebar-upload-btn:has(mat-icon:text-is('upload'))"
)

DIRECT_COMMAND_WAIT_MS = 5_000


def video_direct_command(mode: Mode) -> DirectCommandLigature:
    """The slash-command ligature corresponding to video generation *mode*."""
    return "motion_blur" if mode is Mode.I2V else "videocam"


async def _safe_count(locator: Any) -> int:
    count_fn = getattr(locator, "count", None)
    if not inspect.iscoroutinefunction(count_fn):
        return 0
    try:
        return int(await count_fn())
    except Exception:  # noqa: BLE001 - fail-closed on an unreadable page
        return 0


async def _safe_visible(locator: Any) -> bool:
    vis_fn = getattr(locator, "is_visible", None)
    if not inspect.iscoroutinefunction(vis_fn):
        return False
    try:
        return bool(await vis_fn())
    except Exception:  # noqa: BLE001 - fail-closed on an unreadable page
        return False


async def active_direct_command(page: Page) -> DirectCommandLigature | None:
    """Return the mounted direct-command chip's ligature, or ``None`` when absent."""
    chip = page.locator(DIRECT_COMMAND_CHIP).first
    if not await _safe_count(chip) or not await _safe_visible(chip):
        return None
    for lig in DIRECT_COMMAND_LIGATURES:
        if await _safe_count(chip.locator(f"mat-icon:text-is('{lig}')").first):
            return lig
    return None


async def is_direct_command_surface(page: Page) -> bool:
    """True when *page* serves the 2026-12-15 agent-centric composer supporting ``/`` commands."""
    locator = getattr(page, "locator", None)
    if not callable(locator):
        return False
    try:
        if await _async_count(page.locator(DIRECT_COMMAND_CHIP).first):
            return True
        if not await _async_count(page.locator(DIRECT_COMMAND_ANCHOR).first):
            return False
        if not await _async_count(page.locator(READY_ANCHOR).first):
            return False
        return not await _async_count(page.locator(AGENT_MODE_CHIP_ANY).first)
    # An unreadable page is not a direct-command surface. For the stray-submit guard that
    # fails open (a channel POST does not refuse the click), as on the edit path.
    except Exception:  # noqa: BLE001
        return False


async def _async_count(locator: Any) -> int:
    count_fn = getattr(locator, "count", None)
    if not inspect.iscoroutinefunction(count_fn):
        return 0
    return int(await count_fn())


async def _clear_direct_command_chip(page: Page) -> None:
    """Remove an existing direct-command chip before selecting another."""
    chip = page.locator(DIRECT_COMMAND_CHIP).first
    if not await _safe_count(chip):
        return
    remove = page.locator(DIRECT_COMMAND_CHIP_REMOVE).first
    try:
        await remove.click(timeout=DIRECT_COMMAND_WAIT_MS)
        await chip.wait_for(state="hidden", timeout=DIRECT_COMMAND_WAIT_MS)
    except (TimeoutError, *engine_timeout_errors()) as exc:
        raise UiSelectorDriftError(
            detail=(
                f"migrated host: could not clear active {DIRECT_COMMAND_CHIP} on "
                f"{safe_page_url(page.url)} (host=migrated)"
            ),
        ) from exc


def require_agent_centric_opt_in(*, capped_video: bool = False) -> None:
    """Only a capped single video can reach the settings quote without broad opt-in.

    A chat send has no price field. The settings pane can still quote a single
    video (#2136). An explicit off setting always wins, including over a cap.
    """
    settings = get_settings()
    if settings.agent_centric_composer:
        return
    if capped_video and "agent_centric_composer" not in settings.model_fields_set:
        return
    raise ConfigurationError(
        detail=(
            "migrated host: this account is served Flow's agent-centric composer, whose "
            "submit is an agent chat send with an unmeasured credit cost. "
            "GFLOW_CLI_AGENT_CENTRIC_COMPOSER does not allow this request."
        ),
        remediation_hint=(
            "For a single video, leave GFLOW_CLI_AGENT_CENTRIC_COMPOSER unset and pass "
            "--max-credits N to require a stable quote. Otherwise use the Flow web app. "
            "Nothing was charged."
        ),
    )


async def ensure_direct_command(
    page: Page, command: DirectCommandLigature, *, capped_video: bool = False
) -> bool:
    """Ensure *command* is mounted on the agent-centric composer so settings unlock.

    Returns ``False`` on the classic composer (zero DOM writes), and ``True`` once
    *command* is active and ``.settings-trigger-button`` is visible.
    """
    if not await is_direct_command_surface(page):
        return False
    require_agent_centric_opt_in(capped_video=capped_video and command != "image")
    trigger = page.locator(READY_ANCHOR).filter(visible=True)
    composer = page.locator(DIRECT_COMMAND_EDITOR)
    menu = page.locator(DIRECT_COMMAND_MENU).filter(visible=True)
    option = (
        menu.locator(DIRECT_COMMAND_OPTION)
        .filter(has=_ligature(page, command))
        .filter(visible=True)
    )
    chip = page.locator(DIRECT_COMMAND_CHIP)
    stage = "focus editor"
    try:
        if await active_direct_command(page) != command:
            stage = "check editor"
            await composer.wait_for(state="visible", timeout=DIRECT_COMMAND_WAIT_MS)
            if (await composer.inner_text(timeout=DIRECT_COMMAND_WAIT_MS)).strip():
                raise UiSelectorDriftError(
                    detail="The Flow editor already contains a draft. No slash was entered."
                )
            await _clear_direct_command_chip(page)
            for attempt in range(2):
                stage = "focus editor"
                await composer.click(timeout=DIRECT_COMMAND_WAIT_MS)
                if (await composer.inner_text(timeout=DIRECT_COMMAND_WAIT_MS)).strip():
                    raise UiSelectorDriftError(detail="Flow editor changed before slash input.")
                stage = "type slash"
                await composer.press("/", timeout=DIRECT_COMMAND_WAIT_MS)
                stage = "wait for command option"
                try:
                    await option.wait_for(state="visible", timeout=DIRECT_COMMAND_WAIT_MS)
                    break
                except (TimeoutError, *engine_timeout_errors()):
                    # A remount can discard the key. Only retry an empty editor, and
                    # never repeat a command selection, a prompt, or a submission.
                    if (
                        attempt
                        or await menu.count()
                        or await chip.count()
                        or (await composer.inner_text(timeout=DIRECT_COMMAND_WAIT_MS)).strip()
                    ):
                        raise
            stage = "click command option"
            await option.click(timeout=DIRECT_COMMAND_WAIT_MS)
            stage = "wait for command chip"
            await chip.filter(visible=True).wait_for(
                state="visible", timeout=DIRECT_COMMAND_WAIT_MS
            )
        stage = "wait for settings trigger"
        await trigger.wait_for(state="visible", timeout=2 * DIRECT_COMMAND_WAIT_MS)
    except (TimeoutError, *retryable_engine_errors()) as exc:
        with contextlib.suppress(TimeoutError, *retryable_engine_errors()):
            await page.keyboard.press("Escape")
        raise UiSelectorDriftError(
            detail=(
                f"migrated host: direct command '{command}' ({DIRECT_COMMAND_MENU}) did not "
                f"unlock {READY_ANCHOR} at step '{stage}' on {safe_page_url(page.url)} "
                "(host=migrated)"
            ),
        ) from exc
    bound = await active_direct_command(page)
    if bound != command:
        raise UiSelectorDriftError(
            detail=(
                f"migrated host: expected direct command '{command}' chip, found {bound!r} on "
                f"{safe_page_url(page.url)} (host=migrated)"
            ),
        )
    log.info("migrated.direct_command_selected", command=command, issue_ref="#2109")
    return True


async def _popover_add_trigger(page: Page) -> Any:
    """The visible prompt-box ``+``, else an empty frame chip, else ``None``."""
    prompt_add = page.locator(PROMPT_BOX_ADD).first
    if await _safe_count(prompt_add) and await _safe_visible(prompt_add):
        return prompt_add
    empty_chip = page.locator(EMPTY_CHIP).first
    return empty_chip if await _safe_count(empty_chip) else None


async def _open_popover_upload_chooser(page: Page) -> Any:
    """Open the file chooser via the prompt-box/frame-chip add-menu popover (#2109)."""
    opener = await _popover_add_trigger(page)
    if opener is None:
        # Angular remounts the prompt box's add button after each attachment, so a single
        # read can land in that gap; wait briefly for either trigger before calling it drift.
        with contextlib.suppress(TimeoutError, *engine_timeout_errors()):
            await (
                page.locator(ADD_TRIGGER_ANY)
                .filter(visible=True)
                .first.wait_for(state="visible", timeout=DIRECT_COMMAND_WAIT_MS)
            )
        opener = await _popover_add_trigger(page)
    if opener is None:
        raise UiSelectorDriftError(
            detail=(
                "migrated host: neither the toolbar add button (outside flow-prompt-box and "
                "flow-agent-centric-nav-rail) nor a prompt-box add/frame trigger is present "
                "(host=migrated)"
            ),
        )
    await opener.click(timeout=DIRECT_COMMAND_WAIT_MS)
    upload_btn = page.locator(POPOVER_UPLOAD_BUTTON).first
    try:
        await upload_btn.wait_for(state="visible", timeout=int(FRAME_PICKER_OPEN_S * 1000))
    except Exception as exc:
        raise UiSelectorDriftError(
            detail=(
                "migrated host: the add-menu popover rendered no upload button "
                f"({POPOVER_UPLOAD_BUTTON}) within {FRAME_PICKER_OPEN_S:.0f}s (host=migrated)"
            ),
        ) from exc
    try:
        async with page.expect_file_chooser(timeout=int(FRAME_PICKER_OPEN_S * 1000)) as fc_info:
            await upload_btn.click(timeout=4000)
        return await fc_info.value
    except Exception as exc:
        raise UiSelectorDriftError(
            detail=(
                "migrated host: the popover upload button opened no file chooser within "
                f"{FRAME_PICKER_OPEN_S:.0f}s (host=migrated)"
            ),
        ) from exc


async def open_upload_chooser(page: Page) -> tuple[Any, bool]:
    """Open Flow's upload file chooser; returns ``(chooser, opened_add_popover)``.

    Classic layout: toolbar ``+`` (outside ``flow-prompt-box`` and
    ``flow-agent-centric-nav-rail``) -> ``upload`` menuitem -> file chooser.
    2026-12-15 agent-centric layout: prompt-box ``+`` (or empty frame chip under
    ``/animate``) -> ``flow-add-menu-popover-content`` sidebar upload button -> file chooser.
    """
    # On the agent-centric layout TOOLBAR_ADD also matches the add button of a historical
    # image card, so that layout never reads it.
    if await is_direct_command_surface(page):
        return await _open_popover_upload_chooser(page), True
    add = page.locator(TOOLBAR_ADD).first
    if not await _safe_count(add):
        raise UiSelectorDriftError(
            detail=(
                "migrated host: the toolbar add button (mat-icon 'add' outside "
                "flow-prompt-box) is missing (host=migrated)"
            ),
        )
    await add.click(timeout=5000)
    item = page.locator(UPLOAD_MENU_ITEM).first
    try:
        await item.wait_for(state="visible", timeout=int(FRAME_PICKER_OPEN_S * 1000))
    except Exception as exc:
        raise UiSelectorDriftError(
            detail=(
                "migrated host: the toolbar menu rendered no upload entry "
                f"({MENU_ITEM} with the 'upload' ligature) within "
                f"{FRAME_PICKER_OPEN_S:.0f}s (host=migrated)"
            ),
        ) from exc
    try:
        async with page.expect_file_chooser(timeout=int(FRAME_PICKER_OPEN_S * 1000)) as fc_info:
            await item.click(timeout=4000)
        return await fc_info.value, False
    except Exception as exc:
        raise UiSelectorDriftError(
            detail=(
                "migrated host: the upload entry opened no file chooser within "
                f"{FRAME_PICKER_OPEN_S:.0f}s (host=migrated)"
            ),
        ) from exc


async def dismiss_upload_popover(page: Page, *, active: bool = True) -> None:
    """Close ``flow-add-menu-popover-content`` if it stayed open after a popover upload."""
    if not active:
        return
    picker = page.locator(f"{OVERLAY} {PICKER}").first
    if await _safe_count(picker) and await _safe_visible(picker):
        with contextlib.suppress(*engine_timeout_errors()):
            await page.keyboard.press("Escape")
            await picker.wait_for(state="hidden", timeout=3000)
