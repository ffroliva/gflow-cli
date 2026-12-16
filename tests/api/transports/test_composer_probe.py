"""The read-only composer verdict behind ``gflow doctor --composer`` (#1386).

The DOM states are the ones measured in the 2026-11-19 and 2026-11-20 spikes
(`docs/superpowers/spikes/2026-11-20-agent-mode-switch-and-panel-rendering.md`).
"""

from __future__ import annotations

from typing import Any

import pytest

from gflow_cli.api.transports import _mc_agent_mode as agent_mode
from gflow_cli.api.transports._mc_agent_mode import ComposerSignals, classify_composer
from gflow_cli.api.transports._mc_common import (
    AGENT_MODE_CHIP,
    AGENT_MODE_CHIP_ANY,
    AGENT_ONLY_ANCHOR,
    AGENT_PANEL,
    READY_ANCHOR,
)
from gflow_cli.api.transports._mc_direct_command import DIRECT_COMMAND_ANCHOR
from gflow_cli.services import doctor

_NONE = ComposerSignals(
    trigger_attached=False,
    trigger_visible=False,
    toggle_present=False,
    toggle_pressed=False,
    panel_visible=False,
    agent_only_anchor=False,
)


def _signals(**kw: bool) -> ComposerSignals:
    return ComposerSignals(**{**_NONE.__dict__, **kw})


@pytest.mark.parametrize(
    ("signals", "verdict"),
    [
        # Healthy classic page: trigger visible, toggle present and off.
        (_signals(trigger_attached=True, trigger_visible=True, toggle_present=True), "classic"),
        # Agent mode (#749): the switch is pressed and the trigger is hidden.
        (
            _signals(trigger_attached=True, toggle_present=True, toggle_pressed=True),
            "agent_mode",
        ),
        # The open agent panel removes the toggle (#1374, #1384).
        (_signals(trigger_attached=True, panel_visible=True), "agent_panel"),
        # #799: hidden trigger, no toggle at all, and the agent composer's own settings button.
        (_signals(trigger_attached=True, agent_only_anchor=True), "agent_only"),
        # #2109: agent-centric composer supporting direct generation via '/' command menu.
        (_signals(trigger_attached=True, direct_command_anchor=True), "direct_command"),
        (
            _signals(trigger_attached=True, trigger_visible=True, direct_command_anchor=True),
            "direct_command",
        ),
        # A missing trigger stays drift even when an agent-centric anchor is present.
        (_signals(direct_command_anchor=True), "unknown"),
        # A hidden trigger with no toggle and no agent anchor is what the gate calls drift.
        (_signals(trigger_attached=True), "unknown"),
        # Nothing rendered (a slow mount that never finished, a renamed selector).
        (_NONE, "unknown"),
        # Agent-only needs the trigger in the DOM: a missing trigger is a renamed selector.
        (_signals(agent_only_anchor=True), "unknown"),
    ],
)
def test_classify_composer(signals: ComposerSignals, verdict: str) -> None:
    assert classify_composer(signals) == verdict


class _Locator:
    def __init__(self, page: _Page, css: str) -> None:
        self._page, self._css = page, css

    @property
    def first(self) -> _Locator:
        return self

    def filter(self, *, visible: bool) -> _Locator:
        assert visible
        return self

    async def count(self) -> int:
        return int(self._css in self._page.attached)

    async def is_visible(self) -> bool:
        return self._css in self._page.visible

    async def wait_for(self, *, state: str, timeout: int) -> None:
        self._page.waits.append((self._css, state, timeout))
        if self._page.never_ready:
            raise TimeoutError("nothing rendered")

    # Deliberately no click(), fill() or press(): the probe must not change the page.


class _Page:
    def __init__(self, *, attached: set[str], visible: set[str], url: str = "about:blank") -> None:
        self.attached, self.visible, self.url = attached | visible, visible, url
        self.gotos: list[str] = []
        self.waits: list[tuple[str, str, int]] = []
        self.never_ready = False

    def locator(self, css: str) -> _Locator:
        return _Locator(self, css)

    async def goto(self, url: str, **_: Any) -> None:
        self.gotos.append(url)
        self.url = url


@pytest.fixture(autouse=True)
def _no_settle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_mode, "AGENT_ONLY_SETTLE_S", 0)


async def test_probe_reads_the_open_agent_panel_without_closing_it() -> None:
    page = _Page(attached={READY_ANCHOR}, visible={AGENT_PANEL})
    assert await agent_mode.probe_composer(page, "p1") == "agent_panel"  # type: ignore[arg-type]
    assert page.gotos == ["https://flow.google.com/project/p1"]


async def test_probe_reads_agent_mode_without_clicking_the_switch() -> None:
    page = _Page(
        attached={READY_ANCHOR, AGENT_MODE_CHIP},
        visible={AGENT_MODE_CHIP_ANY},
        url="https://flow.google.com/project/p1",
    )
    assert await agent_mode.probe_composer(page, "p1") == "agent_mode"  # type: ignore[arg-type]
    assert page.gotos == []  # already there


async def test_probe_reads_classic_and_agent_only() -> None:
    classic = _Page(attached={AGENT_MODE_CHIP_ANY}, visible={READY_ANCHOR})
    assert await agent_mode.probe_composer(classic, "p1") == "classic"  # type: ignore[arg-type]
    only = _Page(attached={READY_ANCHOR}, visible={AGENT_ONLY_ANCHOR})
    assert await agent_mode.probe_composer(only, "p1") == "agent_only"  # type: ignore[arg-type]
    direct = _Page(attached={READY_ANCHOR}, visible={DIRECT_COMMAND_ANCHOR})
    assert await agent_mode.probe_composer(direct, "p1") == "direct_command"  # type: ignore[arg-type]
    severity, note = doctor._COMPOSER_NOTES["direct_command"]  # pyright: ignore[reportPrivateUsage]  # noqa: SLF001
    assert severity == "info"
    assert "#2109" in note
    assert "GFLOW_CLI_AGENT_CENTRIC_COMPOSER" in note


async def test_probe_is_bounded_and_reports_unknown_when_nothing_renders() -> None:
    page = _Page(attached=set(), visible=set())
    page.never_ready = True
    verdict = await agent_mode.probe_composer(page, "p1", timeout_s=3)  # type: ignore[arg-type]
    assert verdict == "unknown"
    assert [timeout for _, _, timeout in page.waits] == [3000]


async def test_the_gate_and_the_doctor_share_one_agent_only_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`_is_agent_only_composer` asks `classify_composer`, so the two cannot disagree."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = _Page(attached=set(), visible=set())  # nothing rendered at all
    monkeypatch.setattr(agent_mode, "classify_composer", lambda _s: "agent_only")
    assert await MigratedComposer._is_agent_only_composer(page)  # type: ignore[arg-type]  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(agent_mode, "classify_composer", lambda _s: "unknown")
    assert not await MigratedComposer._is_agent_only_composer(page)  # type: ignore[arg-type]  # pyright: ignore[reportPrivateUsage]


async def test_a_visible_classic_trigger_skips_the_settle(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []

    async def fake_sleep(s: float) -> None:
        sleeps.append(s)

    monkeypatch.setattr(agent_mode.asyncio, "sleep", fake_sleep)
    classic = _Page(attached={AGENT_MODE_CHIP_ANY}, visible={READY_ANCHOR})
    assert await agent_mode.probe_composer(classic, "p1") == "classic"  # type: ignore[arg-type]
    assert sleeps == []
    panel = _Page(attached={READY_ANCHOR}, visible={AGENT_PANEL})
    assert await agent_mode.probe_composer(panel, "p1") == "agent_panel"  # type: ignore[arg-type]
    assert sleeps == [0]
