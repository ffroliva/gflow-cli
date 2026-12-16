"""Flow's agent mode on the migrated composer: the toggle, the agent panel, the agent-only check.

A part of `MigratedComposer`, split out of `_mc_editor_gate.py` (#1374, #1384) so the editor
gate keeps readiness while reading the Agent toggle, closing the agent panel, leaving agent
mode and naming #799's agent-only composer live in one place. Moved byte-identical.
"""

# pyright: reportPrivateUsage=false
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import structlog

from gflow_cli.api.transports._common import raise_if_known_landing
from gflow_cli.api.transports._mc_common import (
    AGENT_MODE_CHIP,
    AGENT_MODE_CHIP_ANY,
    AGENT_ONLY_ANCHOR,
    AGENT_ONLY_SETTLE_S,
    AGENT_PANEL,
    AGENT_PANEL_CLOSE,
    AGENT_PANEL_SETTLE_S,
    AGENT_SETTINGS_TUNE,
    MIGRATED_PROJECT_URL,
    READY_ANCHOR,
    AgentModeExit,
    is_at,
)
from gflow_cli.api.transports._mc_direct_command import DIRECT_COMMAND_ANCHOR
from gflow_cli.api.transports._mc_media import MediaMixin
from gflow_cli.errors import UiSelectorDriftError

if TYPE_CHECKING:
    from playwright.async_api import Page


log = structlog.get_logger(__name__)

#: Which composer Flow served a project page, as ``gflow doctor --composer`` reports it (#1386).
ComposerVerdict = Literal[
    "classic", "direct_command", "agent_mode", "agent_panel", "agent_only", "unknown"
]
#: How long the read-only probe waits for any composer anchor to render.
COMPOSER_PROBE_TIMEOUT_S = 30.0


@dataclass(frozen=True)
class ComposerSignals:
    """What the page shows, read with the editor gate's own selectors and no click."""

    trigger_attached: bool
    trigger_visible: bool
    toggle_present: bool
    toggle_pressed: bool
    panel_visible: bool
    agent_only_anchor: bool
    direct_command_anchor: bool = False


def classify_composer(s: ComposerSignals) -> ComposerVerdict:
    """The composer the editor gate would find, by the rules of `ensure_editor` (#749, #799, #1374).

    ``direct_command`` (#2109) is Flow's 2026-12-15 agent-centric composer: the trigger is
    attached, no agent-mode toggle exists, and the agent-centric settings gear or a mounted
    ``flow-direct-command-chip`` is present. ``agent_only`` is the trigger in the DOM but
    hidden, no toggle in any state, and the agent composer's settings anchor;
    :meth:`AgentModeMixin._is_agent_only_composer` asks this function. Anything else that is
    not a known state is ``unknown``, which the gate would report as drift.
    """
    if s.panel_visible:
        return "agent_panel"
    if s.toggle_pressed:
        return "agent_mode"
    if s.trigger_attached and not s.toggle_present and s.direct_command_anchor:
        return "direct_command"
    if s.trigger_visible:
        return "classic"
    if s.trigger_attached and not s.toggle_present and s.agent_only_anchor:
        return "agent_only"
    return "unknown"


async def read_composer_signals(page: Page) -> ComposerSignals:
    """Counts and visibility reads only."""
    trigger = page.locator(READY_ANCHOR).first
    return ComposerSignals(
        trigger_attached=bool(await trigger.count()),
        trigger_visible=await trigger.is_visible(),
        toggle_present=bool(await page.locator(AGENT_MODE_CHIP_ANY).first.count()),
        toggle_pressed=bool(await page.locator(AGENT_MODE_CHIP).first.count()),
        panel_visible=await page.locator(AGENT_PANEL).first.is_visible(),
        agent_only_anchor=bool(await page.locator(AGENT_ONLY_ANCHOR).first.count()),
        direct_command_anchor=bool(await page.locator(DIRECT_COMMAND_ANCHOR).first.count()),
    )


async def composer_signals_note(page: Page) -> str:
    """What the page showed, for a drift report that cannot say which layout it hit (#2124).

    Reads only, and never raises: a note must not replace the error it annotates.
    """
    try:
        s = await read_composer_signals(page)
    except Exception as exc:  # noqa: BLE001 - an unreadable page is not an answer
        return f"composer signals: unreadable ({type(exc).__name__})."
    return (
        f"composer signals: verdict={classify_composer(s)} "
        f"trigger_attached={s.trigger_attached} trigger_visible={s.trigger_visible} "
        f"toggle_present={s.toggle_present} toggle_pressed={s.toggle_pressed} "
        f"panel_visible={s.panel_visible} agent_only_anchor={s.agent_only_anchor}; "
        "run `gflow doctor --composer PROJECT_ID` and attach its output to the report."
    )


async def probe_composer(
    page: Page, project_id: str, *, timeout_s: float = COMPOSER_PROBE_TIMEOUT_S
) -> ComposerVerdict:
    """Open the project page and name its composer without changing it (#1386).

    Unlike `ensure_editor` it clicks nothing on the project page: no panel close, no switch
    press, no dialog or cookie-bar dismissal. Reads work under an overlay, and the agent mode
    and panel are settings Flow keeps per account. A page that renders no anchor within
    ``timeout_s`` is ``unknown``; a known landing (``/about``, the account chooser) raises its
    own typed error first.
    """
    target = MIGRATED_PROJECT_URL.format(project_id=project_id)
    if not is_at(getattr(page, "url", ""), target):
        await page.goto(target, wait_until="domcontentloaded", timeout=45_000)
    anchors = ", ".join(
        (READY_ANCHOR, AGENT_MODE_CHIP_ANY, AGENT_PANEL, AGENT_ONLY_ANCHOR, DIRECT_COMMAND_ANCHOR)
    )
    try:
        await (
            page.locator(anchors)
            .filter(visible=True)
            .first.wait_for(state="attached", timeout=int(timeout_s * 1000))
        )
    except Exception as exc:  # noqa: BLE001 - the read below decides; a timeout is "unknown"
        await raise_if_known_landing(page, requested=target, at="migrated.probe_composer")
        log.info("migrated.composer_probe_no_anchor", error=str(exc)[:200])
    verdict = classify_composer(await read_composer_signals(page))
    if verdict != "classic":
        # The trigger can mount seconds before the toggle; the gate re-asks for the same reason.
        await asyncio.sleep(AGENT_ONLY_SETTLE_S)
        verdict = classify_composer(await read_composer_signals(page))
    log.info("migrated.composer_probe", verdict=verdict, issue_ref="#1386")
    return verdict


class AgentModeMixin(MediaMixin):
    """Read Flow's Agent toggle, close its agent panel, leave agent mode, name #799's composer."""

    @staticmethod
    async def _agent_chip_pressed(page: Page) -> bool | None:
        """Is Flow's agent-mode chip pressed right now? One count, and never the failure.

        ``None`` — the query did not answer at all — is a third answer, not a quiet
        ``False``. Both of the claims this feeds are unsafe to make on an unanswered
        probe: "you were in agent mode" sends a user to fix a mode they may never have
        been in, and its negation, "the mode is off, so file a drift bug", sends a user
        whose account really is pinned to file a bug about a healthy frontend. A caller
        that only needs the safe direction can use the falsiness; one that reports on the
        absence has to look at ``None``.
        """
        try:
            return bool(await page.locator(AGENT_MODE_CHIP).first.count())
        except Exception as e:  # noqa: BLE001 - an unreadable page is not an answer
            log.warning("migrated.agent_mode_probe_failed", error=str(e)[:200])
            return None

    @staticmethod
    async def _is_agent_only_composer(page: Page) -> bool:
        """True when the page is #799's agent-only cohort rather than selector drift.

        Two facts, and it takes both. The readiness anchor is **in the DOM but not
        visible** — a trigger that is simply gone is a renamed selector, our bug, and
        must keep saying so. And **no agent-mode chip exists at all**, pressed or not:
        the chip is what makes a hidden trigger recoverable (#749), so its absence is
        what says this account has no classic arm to go back to.

        An un-pressed chip is deliberately excluded from the claim, and measuring it is
        what makes the rest of this worth doing: on a live healthy migrated composer
        (ffroliva, 2026-09-13, $0) the chip IS present and un-pressed while the trigger
        is visible — so a normal account on this host has a chip, and having none is the
        anomaly. An un-pressed chip beside a HIDDEN trigger is the state never observed;
        it contradicts the measured mechanism (pressed ⇒ hidden) and falls through to
        drift rather than being asserted as a cohort.

        Both are absences, so the verdict also needs one presence — the agent composer's own
        settings button — and is asked a second time after ``AGENT_ONLY_SETTLE_S``: a slow
        mount can put the trigger in the DOM seconds before the chip, and a classic account
        called agent-only would get account defaults written to it.

        The facts are read by :func:`read_composer_signals` and judged by
        :func:`classify_composer`, the same rule ``gflow doctor --composer`` reports.

        Fail-closed: an unreadable page is not evidence of a cohort.
        """
        try:
            for attempt in range(2):
                if attempt:
                    await asyncio.sleep(AGENT_ONLY_SETTLE_S)
                # One rule with `gflow doctor --composer` (#1386): an open agent panel (#1374),
                # a pressed toggle or a visible trigger is never this cohort.
                if classify_composer(await read_composer_signals(page)) != "agent_only":
                    return False
            return True
        except Exception as exc:  # noqa: BLE001 - an unreadable page is not an answer
            log.warning("migrated.agent_only_probe_failed", error=str(exc)[:200])
            return False

    @classmethod
    async def _exit_agent_mode(cls, page: Page) -> tuple[AgentModeExit, Exception | None]:
        """Turn Flow's agent mode off if it is on.

        Agent mode `hidden`s the settings trigger this driver waits on (#749), and Flow
        remembers the chip per account — so without this, a single click in a browser
        leaves every later run failing as selector drift. :data:`AGENT_MODE_CHIP` matches
        only ``aria-pressed='true'``, so on a healthy composer this is one cheap count.

        The three outcomes are not interchangeable, which is why this is not a bool:
        ``"clicked"`` means the page was asked to change and may still be re-rendering,
        ``"blocked"`` means it was never asked — there is nothing to wait for — and
        ``"absent"`` means the mode was not the problem. ``"blocked"`` carries the click's
        own exception, so the caller can chain it instead of truncating it into a warning
        nobody reads.

        The agent panel comes first (#1374, #1384): while it is open the toggle is not in
        the page at all, on both of Flow's builds, so looking for the toggle first read a
        recoverable page as #799's agent-only composer, or as drift. The panel is only
        open in agent mode, so closing it cannot push a healthy composer INTO agent mode;
        and this runs only after the readiness gate has failed. A close that does not
        land is ``"blocked"``. A close that lands but brings no toggle back leaves the
        verdict to the checks that follow, unchanged.
        """
        closed, close_error = await cls._close_agent_panel(page)
        if close_error is not None:
            return "blocked", close_error
        if closed:
            # The toggle, or the 2026-09-15 agent-only composer's own `tune`, whichever renders
            # first: an account with no classic arm never shows a toggle, and waiting the whole
            # settle for one would tax every such run. Not the 2026-11-20 gear (#1387): it
            # renders in the same compact prompt box as the toggle, on recoverable accounts
            # too, so a gear mounting first would end this wait before the toggle could be
            # read, and the page would fall through to the agent-only verdict. On that build
            # an account with no classic arm waits the settle out instead.
            try:
                await page.locator(f"{AGENT_MODE_CHIP_ANY}, {AGENT_SETTINGS_TUNE}").first.wait_for(
                    state="visible", timeout=int(AGENT_PANEL_SETTLE_S * 1000)
                )
            except Exception as e:  # noqa: BLE001 - the read below decides, not the wait
                log.info("migrated.agent_toggle_not_back", error=str(e)[:200])

        if not await cls._agent_chip_pressed(page):
            return "absent", None

        try:
            await page.locator(AGENT_MODE_CHIP).first.click(timeout=5000)
        except Exception as e:  # noqa: BLE001 - the caller decides what it means
            log.warning("migrated.agent_mode_exit_failed", error=str(e)[:200])
            return "blocked", e
        # A warning, not info: gflow just changed a setting Flow keeps across reloads.
        log.warning(
            "migrated.agent_mode_exited",
            issue_ref="#749",
            note="Flow keeps this across reloads: agent mode stays off until switched on again",
        )
        return "clicked", None

    @staticmethod
    async def _close_agent_panel(page: Page) -> tuple[bool, Exception | None]:
        """Close Flow's agent panel if it is open: ``(closed, error)``.

        One click per call, and only when the panel is visible: once closed it stays
        closed, so a re-entry of the gate does not click again.
        """
        panel = page.locator(AGENT_PANEL).first
        try:
            if not await panel.is_visible():
                return False, None
            # #1273's rule: several matches is a miss, never a `.first` guess. A wrong click
            # here could remove an attachment or press an unrelated control.
            close = page.locator(AGENT_PANEL_CLOSE)
            matches = await close.count()
            if matches != 1:
                raise UiSelectorDriftError(
                    detail=(
                        f"migrated host: the agent panel's close button ({AGENT_PANEL_CLOSE}) "
                        f"matched {matches} elements, so none was clicked (host=migrated)"
                    )
                )
            await close.click(timeout=5000)
            await panel.wait_for(state="hidden", timeout=int(AGENT_PANEL_SETTLE_S * 1000))
        except Exception as e:  # noqa: BLE001 - the caller reports it as drift
            log.warning("migrated.agent_panel_close_failed", error=str(e)[:200])
            return False, e
        log.info("migrated.agent_panel_closed", issue_ref="#1374")
        return True, None
