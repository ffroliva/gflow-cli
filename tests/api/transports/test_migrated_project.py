"""Project create / rename on flow.google.com (#864).

The fake models what `docs/superpowers/spikes/2026-09-17-project-create-on-flow-google-com.md`
measured: the projects page's `add` FAB fires `jHPbke` and answers `[id, [title]]`; the
project header's `flow-editable-text` input renames through `o8DA4`, answering `[title]`.
"""

from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import Error as PlaywrightError

from gflow_cli.api import _engine
from gflow_cli.api.transports import migrated_composer as mc
from gflow_cli.api.transports._mc_page_guards import CHANGELOG_DISMISS, HOME_WALKTHROUGH_SKIP
from gflow_cli.errors import (
    FlowAppError,
    RpcResponseUnavailableError,
    TransportTimeoutError,
    UiSelectorDriftError,
    WireFormatError,
    is_retryable,
)

PID = "57c099ee-a5d6-4e2d-83c9-0346f9644b09"
#: The home page's projects tab, as measured on flow.google.com (2026-12-15): a
#: `button[role=tab]` pill carrying the `grid_view` ligature, `aria-selected` when active.
HOME_TAB = "flow-home-page button[role='tab']:has(mat-icon:text-is('grid_view'))"


def _frame(rpcid: str, payload: Any) -> str:
    frame = [["wrb.fr", rpcid, json.dumps(payload), None, None, None, "generic"]]
    return ")]}'\n\n10\n" + json.dumps(frame) + "\n"


def _batch(rpcid: str) -> str:
    return f"https://flow.google.com/_/AiSandboxAngularFrontend/data/batchexecute?rpcids={rpcid}"


class _Response:
    def __init__(self, url: str, text: str) -> None:
        self.url, self._text = url, text

    async def text(self) -> str:
        if self._text is None:
            raise RuntimeError("response body unavailable")
        return self._text


class _ConsentControl:
    """The pinned consent control: what `element_handles()` returns.

    Models the measured behaviour - a click presses it, and `consent_stall` leaves the
    dialog on the same stage (the click did not advance it).
    """

    def __init__(self, page: FakePage, step: str) -> None:
        self.page, self.step = page, step

    async def click(self, **kw: Any) -> None:
        assert kw.get("timeout") == mc.CONSENT_STEP_TIMEOUT_MS
        if self.page.consent_click_error is not None:
            raise self.page.consent_click_error
        self.page.consent_clicks.append(self.step)
        if not self.page.consent_stall and self.page.consent_steps[:1] == [self.step]:
            if self.page.consent_transition_polls:
                self.page.consent_advance_in = self.page.consent_transition_polls
            else:
                self.page.consent_steps.pop(0)
                self.page.consent_scrolled = False

    async def evaluate(self, _js: str, other: object) -> bool:
        """`el === other`: the same node reached twice, which must never be clicked twice."""
        return getattr(other, "step", None) == self.step


class _Loc:
    def __init__(self, page: FakePage, sel: str) -> None:
        self.page, self.sel = page, sel

    @property
    def first(self) -> _Loc:
        return self

    async def wait_for(self, **kw: Any) -> None:
        self.page.wait_timeouts.append((self.sel, kw.get("timeout")))
        if self.page.on_wait_for is not None:
            self.page.on_wait_for(self.sel, kw.get("timeout"))
        if not self.page.shows(self.sel):
            raise mc.PlaywrightTimeoutError(f"waiting for {self.sel}")

    async def get_attribute(self, name: str, **_: Any) -> str | None:
        if self.sel == HOME_TAB and name == "aria-selected":
            return "true" if self.page.tab_selected else "false"
        return None

    async def click(self, **kw: Any) -> None:
        base = self.sel.removesuffix(":visible")
        if base == mc.SIDENAV_EXPAND:  # #2145: opening the rail mounts the title input
            self.page.click_timeouts.append((self.sel, kw.get("timeout")))
            if self.page.on_toggle_click is not None:
                self.page.on_toggle_click(self.sel, kw.get("timeout"))
            if not self.sel.endswith(":visible") and mc.SIDENAV_EXPAND in self.page.hidden:
                raise mc.PlaywrightTimeoutError("Locator.click: Timeout exceeded (hidden decoy)")
            if self.page.toggle_click_error is not None:
                raise self.page.toggle_click_error
            if self.page.toggle_click_times_out:
                raise mc.PlaywrightTimeoutError("Locator.click: Timeout exceeded")
            self.page.clicks.append(self.sel)
            self.page.present[mc.SIDENAV_EXPAND] = False
            self.page.present[mc.PROJECT_TITLE_INPUT] = self.page.sidenav_reveals_title
            return
        if self.sel == HOME_TAB:  # the redesigned home renders its grid for this tab only
            if self.page.consent_steps:
                raise mc.PlaywrightTimeoutError("Locator.click: Timeout 30000ms exceeded")
            self.page.clicks.append(self.sel)
            self.page.tab_selected = True
            self.page.present[mc.NEW_PROJECT_BUTTON] = True
            return
        # Playwright runs a registered locator handler before an action when its overlay
        # is visible; a promo still up afterwards intercepts the click (#1557).
        if self.sel == mc.PROMO_DIALOG_CLOSE:  # a handler's own action runs no handlers
            if self.page.promo_close_raises:
                raise mc.PlaywrightTimeoutError("Locator.click: Timeout 3000ms exceeded")
            self.page.clicks.append(self.sel)
            self.page.present[self.sel] = False
            return
        for sel, handler in list(self.page.locator_handlers.items()):
            if self.page.present.get(sel, False):
                await handler(_Loc(self.page, sel))
        if self.page.present.get(mc.PROMO_DIALOG_CLOSE, False):
            raise mc.PlaywrightTimeoutError("Locator.click: Timeout 15000ms exceeded")
        if self.page.click_times_out:
            if self.page.click_sends_first:  # the click dispatched, then Playwright timed out
                self.page.send_create_request()
                if self.page.reply_after_timeout:  # ...and Flow's reply follows
                    reply = self.page.fire(self.page.on_click.get(self.sel))
                    self.page.pending.append(asyncio.ensure_future(reply))
            elif self.page.click_sends_late:  # the page's handler sends after the timeout
                asyncio.get_running_loop().call_later(0.05, self.page.send_create_request)
            raise mc.PlaywrightTimeoutError("Locator.click: Timeout 15000ms exceeded")
        self.page.clicks.append(self.sel)
        await self.page.fire(self.page.on_click.get(self.sel))

    async def input_value(self, **_: Any) -> str:
        if self.page.filled is not None and self.page.read_after_fill_times_out:
            raise mc.PlaywrightTimeoutError("Locator.input_value: Timeout 30000ms exceeded")
        return self.page.current_title

    async def fill(self, value: str, **kw: Any) -> None:
        self.page.action_timeouts.append(kw.get("timeout"))
        if self.page.fill_times_out:
            raise mc.PlaywrightTimeoutError("Locator.fill: Timeout 30000ms exceeded")
        unchanged = value == self.page.current_title
        self.page.filled = value
        self.page.fills += 1
        if self.page.discarded_fills or (unchanged and self.page.unchanged_sends_nothing):
            # #1867: focus left the field before Enter (the promo handler's close click), and
            # flow-editable-text reverted the edit, so Enter commits the old title: no o8DA4.
            # A revert can land after the Enter, so the field may still show the typed title.
            self.page.discarded_fills = max(0, self.page.discarded_fills - 1)
            self.page.reverted = True
            if not self.page.late_revert:
                return
        self.page.current_title = value

    async def press(self, key: str, **kw: Any) -> None:
        self.page.action_timeouts.append(kw.get("timeout"))
        if key == "Enter":
            if self.page.reverted:
                self.page.reverted = False
                return
            for h in list(self.page.request_handlers):
                h(SimpleNamespace(url=_batch(mc.RENAME_PROJECT_RPC), post_data=None))
            if self.page.title_after_enter is not None:  # Flow kept another title (#1804)
                self.page.current_title = self.page.title_after_enter
            await self.page.fire(self.page.on_enter)

    async def is_visible(self) -> bool:
        return False

    async def count(self) -> int:
        if self.sel.startswith(mc.CONSENT_FORWARD):
            # Visible-but-disabled is not ready: the privacy step enables after its scroll.
            if self.page.consent_steps[:1] == ["privacy"] and not self.page.consent_scrolled:
                return 0
            if self.page.consent_ambiguous:
                return 2
            return 1 if self.page.consent_steps else 0
        if self.sel == mc.CONSENT_DIALOG:
            if self.page.consent_dialog_count is not None:
                return self.page.consent_dialog_count
            return 1 if self.page.consent_steps else 0
        if self.sel == mc.CONSENT_SCROLL_END:
            return 1 if self.page.consent_steps[:1] == ["privacy"] else 0
        if self.sel.endswith(":visible"):
            base = self.sel.removesuffix(":visible")
            return 1 if self.page.present.get(base, False) else 0
        return 1 if (self.page.present.get(self.sel, False) or self.sel in self.page.hidden) else 0

    async def scroll_into_view_if_needed(self, **_: Any) -> None:
        assert self.sel == mc.CONSENT_SCROLL_END
        self.page.consent_scrolled = True

    async def element_handles(self) -> list[object]:
        """The pinned nodes currently matching the ready selector (atomic, non-waiting)."""
        assert self.sel.startswith(mc.CONSENT_FORWARD)
        count = await self.count()
        if count == 0:
            return []
        if count > 1:
            return [_ConsentControl(self.page, f"ambiguous-{i}") for i in range(count)]
        return [_ConsentControl(self.page, self.page.consent_steps[0])]

    async def evaluate(self, _js: str, **_: Any) -> dict[str, Any]:
        if self.page.present.get(mc.PROMO_DIALOG_CLOSE, False):
            return {"visible": True, "occluder": "div.cdk-overlay-backdrop"}
        return {"visible": True}


class FakePage:
    def __init__(self, *, url: str = "about:blank") -> None:
        self.url = url
        self.gotos: list[str] = []
        self.clicks: list[str] = []
        self.filled: str | None = None
        self.current_title = ""
        self.fills = 0
        self.discarded_fills = 0
        self.reverted = False
        self.late_revert = False
        self.unchanged_sends_nothing = False
        self.read_after_fill_times_out = False
        self.title_after_enter: str | None = None
        self.present: dict[str, bool] = {mc.NEW_PROJECT_BUTTON: True, mc.PROJECT_TITLE_INPUT: True}
        self.hidden: set[str] = set()
        self.tab_selected = False
        self.sidenav_reveals_title = True
        self.toggle_click_times_out = False
        self.toggle_click_error: BaseException | None = None
        self.wait_timeouts: list[tuple[str, Any]] = []
        self.click_timeouts: list[tuple[str, Any]] = []
        self.on_wait_for: Any = None
        self.on_toggle_click: Any = None
        self.on_click: dict[str, tuple[str, str] | None] = {}
        self.on_enter: tuple[str, str] | None = None
        self.navigate_on_create: str | None = None
        self.fill_times_out = False
        self.click_times_out = False
        self.click_sends_first = False
        self.click_sends_late = False
        self.reply_after_timeout = False
        self.pending: list[Any] = []
        self.request_handlers: list[Any] = []
        self.action_timeouts: list[Any] = []
        self.init_scripts: list[tuple[str, int]] = []
        self.url_waits: list[Any] = []
        self._handlers: list[Any] = []
        self.locator_handlers: dict[str, Any] = {}
        self.promo_close_raises = False
        self.locator_handlers_disabled = False  # a promo the handler cannot close
        # The consent dialog: one entry per remaining step, oldest first. "marketing" has an
        # enabled forward control, "privacy" enables it only after its notice is scrolled.
        self.consent_steps: list[str] = []
        self.consent_scrolled = False
        self.consent_stall = False  # the click succeeds but the dialog does not advance
        self.consent_clicks: list[str] = []
        self.consent_ambiguous = False  # two pressable controls at once
        self.consent_ambiguous_polls = 0  # transient overlap during step transition
        self.consent_transition_polls = 0  # polls old button stays enabled before step advances
        self.consent_advance_in = 0
        self.consent_close_after_polls = 0  # mid-step dialog close while waiting
        self.consent_dialog_count: int | None = None
        self.consent_click_error: BaseException | None = None
        self.consent_wait_delay_s: float = 0.0
        self.consent_waits: list[int] = []
        self.keyboard = self

    def is_closed(self) -> bool:
        return False

    def shows(self, sel: str) -> bool:
        """Whether Playwright would find *sel*; a selector list matches when any part does."""
        if sel in self.present:
            return False if sel in self.hidden else self.present[sel]
        if ", " not in sel:
            if sel.endswith(":visible"):
                return self.present.get(sel.removesuffix(":visible"), False)
            return False
        return any(
            on and key in sel and (f"{key}:visible" in sel or key not in self.hidden)
            for key, on in self.present.items()
        )

    async def add_locator_handler(self, locator: _Loc, handler: Any, **_: Any) -> None:
        if not self.locator_handlers_disabled:
            self.locator_handlers[locator.sel] = handler

    async def remove_locator_handler(self, locator: _Loc) -> None:
        self.locator_handlers.pop(locator.sel, None)

    def send_create_request(self) -> None:
        for h in list(self.request_handlers):
            h(SimpleNamespace(url=_batch(mc.CREATE_PROJECT_RPC), post_data=None))

    async def wait_for_timeout(self, ms: int) -> None:
        self.consent_waits.append(ms)
        if self.consent_advance_in > 0:
            self.consent_advance_in -= 1
            if self.consent_advance_in == 0 and self.consent_steps:
                self.consent_steps.pop(0)
                self.consent_scrolled = False
        if self.consent_ambiguous_polls > 0:
            self.consent_ambiguous_polls -= 1
            if self.consent_ambiguous_polls == 0:
                self.consent_ambiguous = False
        if self.consent_close_after_polls > 0:
            self.consent_close_after_polls -= 1
            if self.consent_close_after_polls == 0:
                self.consent_steps.clear()
        if self.consent_wait_delay_s:
            await asyncio.sleep(self.consent_wait_delay_s)
        return None

    async def wait_for_url(self, predicate: Any, **kw: Any) -> None:
        self.url_waits.append(kw.get("timeout"))
        if not predicate(self.url):
            raise mc.PlaywrightTimeoutError("waiting for navigation")

    async def add_init_script(self, script: str) -> None:
        self.init_scripts.append((script, len(self.gotos)))

    async def goto(self, url: str, **_: Any) -> None:
        self.gotos.append(url)
        self.url = url

    def locator(self, sel: str) -> _Loc:
        return _Loc(self, sel)

    def on(self, event: str, handler: Any) -> None:
        if event == "response":
            self._handlers.append(handler)
        elif event == "request":
            self.request_handlers.append(handler)

    def remove_listener(self, event: str, handler: Any) -> None:
        if event == "response" and handler in self._handlers:
            self._handlers.remove(handler)
        elif event == "request" and handler in self.request_handlers:
            self.request_handlers.remove(handler)

    async def fire(self, reply: tuple[str, str] | None) -> None:
        if reply is None:
            return
        for h in list(self._handlers):
            await h(_Response(*reply))
        if self.navigate_on_create:
            self.url = self.navigate_on_create


def _page_creating(title: str = "Sep 17 - 17:02", pid: str = PID) -> FakePage:
    page = FakePage()
    page.on_click[mc.NEW_PROJECT_BUTTON] = (
        _batch(mc.CREATE_PROJECT_RPC),
        _frame("jHPbke", [pid, [title]]),
    )
    page.navigate_on_create = f"https://flow.google.com/project/{pid}"
    return page


# --- create -----------------------------------------------------------------------------


async def test_create_marks_the_home_walkthrough_seen_before_opening_the_home() -> None:
    """Flow opens a walkthrough on the home until it is ended; the mark that ends it is
    installed once, before the first navigation, so Flow reads it on load."""
    page = _page_creating(title="my film")

    await mc.create_project(page, "my film")  # type: ignore[arg-type]

    assert [at for _, at in page.init_scripts] == [0]
    assert "flow-home-walkthrough-seen" in page.init_scripts[0][0]


async def test_create_dismisses_the_consent_dialog_before_clicking_new_project() -> None:
    """A first-run consent dialog covers the New project button; its backdrop swallows the
    click and the run reports selector drift. It is acknowledged structurally (the actions
    row's primary button) before Create is clicked."""
    page = _page_creating(title="my film")
    page.consent_steps = ["marketing", "privacy"]

    info = await mc.create_project(page, "my film")  # type: ignore[arg-type]

    assert info.project_id == PID
    assert page.consent_clicks == ["marketing", "privacy"]
    assert page.clicks == [mc.NEW_PROJECT_BUTTON]
    assert page.consent_steps == []


async def test_a_consent_step_that_does_not_advance_never_blocks_create() -> None:
    """Onboarding is best-effort: a control that keeps timing out stops the loop after one
    attempt and project creation proceeds to its own diagnostics."""
    page = _page_creating(title="my film")
    page.consent_steps = ["marketing"]
    page.consent_stall = True

    info = await mc.create_project(page, "my film")  # type: ignore[arg-type]

    assert info.project_id == PID
    assert page.clicks == [mc.NEW_PROJECT_BUTTON]
    assert page.consent_clicks == ["marketing"], "pressed once, never retried"
    assert page.consent_steps == ["marketing"]


async def test_two_pressable_controls_are_ambiguous_and_neither_is_clicked() -> None:
    """Guessing between two primary buttons is how an unrelated dialog gets a click."""
    page = _page_creating(title="my film")
    page.consent_steps = ["marketing"]
    page.consent_ambiguous = True

    info = await mc.create_project(page, "my film")  # type: ignore[arg-type]

    assert info.project_id == PID
    assert page.consent_clicks == []


async def test_the_same_control_is_never_pressed_twice() -> None:
    """A click can disable the button transiently and re-enable the same node. Identity,
    not a disabled state or a markup digest, decides: the node is pressed once."""
    page = _page_creating(title="my film")
    page.consent_steps = ["marketing"]
    page.consent_stall = True

    await mc.create_project(page, "my film")  # type: ignore[arg-type]

    assert page.consent_clicks == ["marketing"]


async def test_consent_transition_keeps_polling_until_new_step_appears_and_scrolls() -> None:
    """After a click, the previous step's button can remain visible and enabled while Flow
    animates to the next step (or closes). Polling must wait out the old control, scroll the
    privacy notice once it mounts, press every step once, and stop when the dialog closes."""
    from structlog.testing import capture_logs

    page = _page_creating(title="my film")
    page.consent_steps = ["marketing", "privacy"]
    page.consent_transition_polls = 2

    with capture_logs() as logs:
        info = await mc.create_project(page, "my film")  # type: ignore[arg-type]

    assert info.project_id == PID
    assert page.consent_clicks == ["marketing", "privacy"]
    assert page.consent_steps == []
    assert page.clicks == [mc.NEW_PROJECT_BUTTON]
    assert len(page.consent_waits) == 4  # 2 polls for marketing->privacy, 2 for privacy->closed
    assert [e for e in logs if e.get("event") == "migrated.consent_dismissed"]


async def test_consent_transient_overlap_waits_for_unique_new_control() -> None:
    """While two forward controls overlap during a transition, neither is clicked; once a
    single unpressed control remains, dismissal continues."""
    page = _page_creating(title="my film")
    page.consent_steps = ["marketing"]
    page.consent_ambiguous = True
    page.consent_ambiguous_polls = 2

    info = await mc.create_project(page, "my film")  # type: ignore[arg-type]

    assert info.project_id == PID
    assert page.consent_clicks == ["marketing"]
    assert page.consent_steps == []
    assert len(page.consent_waits) == 2


async def test_consent_dialog_closing_mid_step_stops_without_waiting_full_poll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dialog that disappears mid-step stops polling on the next check instead of burning
    the full 5 s poll window."""
    page = _page_creating(title="my film")
    page.consent_steps = ["privacy"]
    page.consent_scrolled = False
    page.consent_close_after_polls = 1
    original_locator = page.locator

    def _no_scroll(sel: str) -> Any:
        loc = original_locator(sel)
        if sel == mc.CONSENT_SCROLL_END:

            async def _noop(**_: Any) -> None:
                return None

            loc.scroll_into_view_if_needed = _noop  # type: ignore[method-assign]
        return loc

    monkeypatch.setattr(page, "locator", _no_scroll)

    info = await mc.create_project(page, "my film")  # type: ignore[arg-type]

    assert info.project_id == PID
    assert page.consent_clicks == []
    assert len(page.consent_waits) == 1


async def test_a_dialog_closing_during_the_scroll_does_not_fail_the_create(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scroll target can detach when the dialog closes mid-scroll, so the scroll times
    out. That is the dialog going away, not a failure: polling goes on and the create runs."""
    page = _page_creating(title="my film")
    page.consent_steps = ["privacy"]
    page.consent_scrolled = False
    original_locator = page.locator
    engine_timeout = _engine.engine_timeout_errors()[0]

    def _scroll_times_out_as_the_dialog_closes(sel: str) -> Any:
        loc = original_locator(sel)
        if sel == mc.CONSENT_SCROLL_END:

            async def _closes(**_: Any) -> None:
                page.consent_steps.clear()
                raise engine_timeout("scroll_into_view_if_needed: Timeout 5000ms exceeded.")

            loc.scroll_into_view_if_needed = _closes  # type: ignore[method-assign]
        return loc

    monkeypatch.setattr(page, "locator", _scroll_times_out_as_the_dialog_closes)

    info = await mc.create_project(page, "my film")  # type: ignore[arg-type]

    assert info.project_id == PID
    assert page.consent_clicks == []
    assert page.clicks == [mc.NEW_PROJECT_BUTTON]


async def test_no_consent_dialog_costs_nothing() -> None:
    from structlog.testing import capture_logs

    page = _page_creating(title="my film")

    with capture_logs() as logs:
        await mc.create_project(page, "my film")  # type: ignore[arg-type]

    assert page.clicks == [mc.NEW_PROJECT_BUTTON]
    assert page.consent_waits == []
    assert not [e for e in logs if e.get("event") == "migrated.consent_dismissed"]


async def test_consent_dismissed_is_logged_only_when_a_dialog_was_cleared() -> None:
    """Logging ``migrated.consent_dismissed`` requires at least one pressed step and zero
    dialogs remaining; an ambiguous multi-dialog DOM (count > 1) must neither click nor log."""
    from structlog.testing import capture_logs

    cleared = _page_creating(title="my film")
    cleared.consent_steps = ["marketing", "privacy"]
    with capture_logs() as cleared_logs:
        await mc.create_project(cleared, "my film")  # type: ignore[arg-type]
    assert [e for e in cleared_logs if e.get("event") == "migrated.consent_dismissed"]

    ambiguous = _page_creating(title="my film")
    ambiguous.consent_dialog_count = 2
    with capture_logs() as ambiguous_logs:
        await mc.create_project(ambiguous, "my film")  # type: ignore[arg-type]
    assert ambiguous.consent_clicks == []
    assert ambiguous.consent_waits == []
    assert not [e for e in ambiguous_logs if e.get("event") == "migrated.consent_dismissed"]


async def test_consent_engine_timeout_surfaces_typed_with_pre_submit_navigation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An engine TimeoutError inside consent handling must surface as retryable
    TransportTimeoutError with pre_submit_navigation=True (#2099), never swallowed or bare."""
    from gflow_cli.errors import is_retryable
    from gflow_cli.json_output import exit_code_for

    patchright_error = type("Error", (Exception,), {"__module__": "patchright._impl._errors"})
    patchright_timeout = type(
        "TimeoutError", (patchright_error,), {"__module__": "patchright._impl._errors"}
    )
    base = mc.retryable_engine_errors
    monkeypatch.setattr(
        mc, "retryable_engine_errors", lambda: (*base(), patchright_error, patchright_timeout)
    )

    for error_cls in (mc.PlaywrightTimeoutError, patchright_timeout):
        page = _page_creating(title="my film")
        page.consent_steps = ["marketing"]
        page.consent_click_error = error_cls("ElementHandle.click: Timeout 5000ms exceeded.")

        with pytest.raises(TransportTimeoutError, match="before Create was clicked") as exc:
            await mc.create_project(page, "my film")  # type: ignore[arg-type]

        assert exit_code_for(exc.value) == 9
        assert exc.value.charged == "no"
        assert is_retryable(exc.value)
        assert exc.value.pre_submit_navigation is True
        assert isinstance(exc.value.__cause__, error_cls)
        assert page.clicks == []


async def test_consent_budget_timeout_surfaces_typed_and_preserves_chain_partials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An asyncio.timeout(CONSENT_BUDGET_S) expiry raises built-in TimeoutError; it must
    surface as TransportTimeoutError(pre_submit_navigation=True) so link 1+ of a chain wraps
    it in ChainPartialError instead of leaking exit 9."""
    from pathlib import Path
    from unittest.mock import MagicMock

    from gflow_cli import chain
    from gflow_cli.errors import ChainPartialError

    monkeypatch.setattr(mc, "CONSENT_BUDGET_S", 0.01)
    page = _page_creating(title="my film")
    page.consent_steps = ["privacy"]
    page.consent_scrolled = False
    page.consent_wait_delay_s = 0.05
    # Prevent scroll from immediately enabling so the ready poll hits CONSENT_BUDGET_S.
    original_locator = page.locator

    def _no_scroll(sel: str) -> Any:
        loc = original_locator(sel)
        if sel == mc.CONSENT_SCROLL_END:

            async def _noop(**_: Any) -> None:
                return None

            loc.scroll_into_view_if_needed = _noop  # type: ignore[method-assign]
        return loc

    monkeypatch.setattr(page, "locator", _no_scroll)

    async def generate_video(**_: Any) -> Any:
        await mc.create_project(page, "my film")  # type: ignore[arg-type]

    with pytest.raises(ChainPartialError) as exc:
        await chain._generate_link(  # noqa: SLF001
            client=SimpleNamespace(generate_video=generate_video),  # type: ignore[arg-type]
            req=MagicMock(),
            index=1,
            completed_paths=[Path("link0.mp4")],
            completed_media_ids=["media-0"],
            on_link_started=None,
            on_link_failed=None,
        )

    assert isinstance(exc.value.cause, TransportTimeoutError)
    assert exc.value.cause.pre_submit_navigation is True
    assert isinstance(exc.value.cause.__cause__, TimeoutError)
    assert page.clicks == []


async def test_consent_browser_closed_surfaces_browser_session_closed_error() -> None:
    """A closed browser during consent dismissal raises BrowserSessionClosedError with
    pre_submit_navigation=True instead of continuing on a dead page."""
    from playwright.async_api import Error as PlaywrightError

    from gflow_cli.errors import BrowserSessionClosedError

    page = _page_creating(title="my film")
    page.consent_steps = ["marketing"]
    page.consent_click_error = PlaywrightError("Target page, context or browser has been closed")

    with pytest.raises(BrowserSessionClosedError) as exc:
        await mc.create_project(page, "my film")  # type: ignore[arg-type]

    assert exc.value.pre_submit_navigation is True
    assert page.clicks == []


async def test_create_reads_id_and_title_from_the_rpc_reply() -> None:
    page = _page_creating(title="Sep 17 - 17:02")
    page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), _frame("o8DA4", ["my film"]))

    info = await mc.create_project(page, "my film")  # type: ignore[arg-type]

    assert info.project_id == PID
    assert info.title == "my film"
    assert info.title_unconfirmed is False
    assert page.gotos[0] == "https://flow.google.com/"
    assert page.clicks == [mc.NEW_PROJECT_BUTTON]
    assert page.filled == "my film"  # the requested title was applied by rename


async def test_create_skips_rename_when_the_reply_already_carries_the_title() -> None:
    page = _page_creating(title="my film")

    info = await mc.create_project(page, "my film")  # type: ignore[arg-type]

    assert info.title == "my film"
    assert info.title_unconfirmed is False
    assert page.filled is None


# --- the redesigned home: the projects grid renders for the `grid_view` tab only ---------


def _page_on_quick_flows(*, projects_tab_selected: bool = False) -> FakePage:
    """flow.google.com opened on the home page's other tab: no grid, so no New project button."""
    page = _page_creating(title="my film")  # the reply already carries the title: no rename
    page.present[mc.NEW_PROJECT_BUTTON] = projects_tab_selected
    page.present[HOME_TAB] = True
    page.tab_selected = projects_tab_selected
    return page


async def test_create_selects_the_projects_tab_when_flow_opens_on_the_other_tab() -> None:
    page = _page_on_quick_flows()
    info = await mc.create_project(page, "my film")  # type: ignore[arg-type]
    assert info.project_id == PID
    assert page.clicks == [HOME_TAB, mc.NEW_PROJECT_BUTTON]  # the tab first, then Create


async def test_create_dismisses_hydrated_consent_before_selecting_projects_tab(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On flow.google.com's Angular SPA, the home page and consent dialog hydrate after
    domcontentloaded: consent must be cleared after PROJECTS_HOME_READY and before clicking
    the projects tab, whose click would otherwise hit the consent backdrop."""
    page = _page_on_quick_flows()
    original_wait = mc._wait_anchor  # noqa: SLF001

    async def _hydrate_on_home_ready(p: Any, selector: str, **kw: Any) -> Any:
        if selector == mc.PROJECTS_HOME_READY:
            p.consent_steps = ["marketing", "privacy"]
        return await original_wait(p, selector, **kw)

    monkeypatch.setattr(mc, "_wait_anchor", _hydrate_on_home_ready)

    info = await mc.create_project(page, "my film")  # type: ignore[arg-type]

    assert info.project_id == PID
    assert page.consent_clicks == ["marketing", "privacy"]
    assert page.consent_steps == []
    assert page.clicks == [HOME_TAB, mc.NEW_PROJECT_BUTTON]


async def test_create_leaves_the_tab_alone_when_the_grid_is_already_showing() -> None:
    page = _page_on_quick_flows(projects_tab_selected=True)
    await mc.create_project(page, "my film")  # type: ignore[arg-type]
    assert page.clicks == [mc.NEW_PROJECT_BUTTON]


async def test_a_selected_projects_tab_without_the_button_is_still_selector_drift() -> None:
    """Selecting the tab is not a licence to click it again: the miss is reported as it is."""
    page = _page_on_quick_flows(projects_tab_selected=True)
    page.present[mc.NEW_PROJECT_BUTTON] = False
    with pytest.raises(UiSelectorDriftError, match="new-project button"):
        await mc.create_project(page, "my film", timeout_s=0.01)  # type: ignore[arg-type]
    assert page.clicks == []


async def test_a_tab_click_that_times_out_is_reported_as_the_buttons_selector_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An overlay over the pill makes the click time out; that is exit 23 from the button
    wait, not a raw engine timeout escaping create."""
    page = _page_on_quick_flows()
    timeout = _engine.engine_timeout_errors()[0]

    async def covered(*_a: Any, **_kw: Any) -> None:
        raise timeout("Locator.click: Timeout 30000ms exceeded.")

    original_locator = page.locator

    def locator(selector: str) -> Any:
        loc = original_locator(selector)
        if selector == mc.PROJECTS_TAB:
            loc.first.click = covered
        return loc

    monkeypatch.setattr(page, "locator", locator)
    with pytest.raises(UiSelectorDriftError, match="new-project button"):
        await mc.create_project(page, "my film", timeout_s=0.01)  # type: ignore[arg-type]


def test_the_projects_tab_anchor_is_structural_and_the_button_covers_both_pages() -> None:
    assert mc.PROJECTS_TAB == HOME_TAB
    assert "has-text" not in mc.PROJECTS_TAB  # a ligature and a role, never a translated label
    assert "flow-projects-grid" in mc.NEW_PROJECT_BUTTON
    assert "flow-projects-page" in mc.NEW_PROJECT_BUTTON  # the older page, kept (#2085)


@pytest.mark.parametrize("redirect_at", ["navigation", "fill"])
async def test_create_does_not_submit_rename_from_another_project(
    monkeypatch: pytest.MonkeyPatch, redirect_at: str
) -> None:
    page = _page_creating()
    page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), _frame("o8DA4", ["wanted"]))
    target = mc.MIGRATED_PROJECT_URL.format(project_id=PID)
    other = mc.MIGRATED_PROJECT_URL.format(project_id="22222222-2222-4222-8222-222222222222")
    if redirect_at == "navigation":
        page.navigate_on_create = other
        original_goto = page.goto

        async def redirected_goto(url: str, **kwargs: Any) -> None:
            await original_goto(other if url == target else url, **kwargs)

        monkeypatch.setattr(page, "goto", redirected_goto)
    else:
        original_fill = _Loc.fill

        async def fill_then_redirect(locator: _Loc, value: str, **kwargs: Any) -> None:
            await original_fill(locator, value, **kwargs)
            page.url = other

        monkeypatch.setattr(_Loc, "fill", fill_then_redirect)

    with pytest.raises(WireFormatError) as exc:
        await mc.create_project(page, "wanted", timeout_s=0.02)  # type: ignore[arg-type]

    assert (exc.value.charged, exc.value.next_action) == ("no", "reconcile")
    assert PID in exc.value.remediation_hint
    assert len(page.action_timeouts) == (1 if redirect_at == "fill" else 0)
    assert page.clicks == [mc.NEW_PROJECT_BUTTON]


@pytest.mark.parametrize("reply_is_unreadable", [False, True])
async def test_create_keeps_verified_project_when_only_the_title_is_unconfirmed(
    monkeypatch: pytest.MonkeyPatch, reply_is_unreadable: bool
) -> None:
    from unittest.mock import AsyncMock

    from structlog.testing import capture_logs

    page = _page_creating(title="Flow default")
    if reply_is_unreadable:
        page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), None)
    readback = AsyncMock(return_value=("Flow default", []))
    monkeypatch.setattr(mc, "_project_snapshot", readback)

    with capture_logs() as logs:
        info = await mc.create_project(page, "wanted", timeout_s=0.02)  # type: ignore[arg-type]

    assert (info.project_id, info.title) == (PID, "Flow default")
    assert info.title_unconfirmed
    assert page.clicks == [mc.NEW_PROJECT_BUTTON]
    assert len(page.action_timeouts) == 2  # one fill, one Enter
    readback.assert_awaited_once_with(page, PID)
    assert any(
        event["event"] == "migrated.project_title_unconfirmed" and event["log_level"] == "warning"
        for event in logs
    )


@pytest.mark.parametrize("readback_title", [None, "Flow default", "wanted"])
async def test_create_stops_without_a_usable_project_after_rename(
    monkeypatch: pytest.MonkeyPatch, readback_title: str | None
) -> None:
    page = _page_creating()

    async def readback(*_args: Any) -> tuple[str, list[dict[str, str]]]:
        if readback_title is not None:
            page.url = mc.MIGRATED_ROOT_URL
            return readback_title, []
        raise RuntimeError("project could not be read")

    monkeypatch.setattr(mc, "_project_snapshot", readback)
    with pytest.raises(RpcResponseUnavailableError) as exc:
        await mc.create_project(page, "wanted", timeout_s=0.02)  # type: ignore[arg-type]

    assert exc.value.charged == "no"
    assert exc.value.next_action == "reconcile"
    assert not is_retryable(exc.value)
    assert PID in exc.value.remediation_hint
    assert page.clicks == [mc.NEW_PROJECT_BUTTON]


@pytest.mark.parametrize("saved", ["", "   "])
async def test_create_does_not_keep_a_project_whose_saved_title_is_blank(
    monkeypatch: pytest.MonkeyPatch, saved: str
) -> None:
    from unittest.mock import AsyncMock

    page = _page_creating(title="Flow default")
    monkeypatch.setattr(mc, "_project_snapshot", AsyncMock(return_value=(saved, [])))

    with pytest.raises(RpcResponseUnavailableError) as exc:
        await mc.create_project(page, "wanted", timeout_s=0.02)  # type: ignore[arg-type]

    assert exc.value.charged == "no"
    assert PID in exc.value.remediation_hint


async def test_create_does_not_keep_a_project_whose_page_closed_during_readback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _page_creating(title="Flow default")

    async def readback(*_args: Any) -> tuple[str, list[dict[str, str]]]:
        page.is_closed = lambda: True  # type: ignore[method-assign]
        return "Flow default", []

    monkeypatch.setattr(mc, "_project_snapshot", readback)

    with pytest.raises(RpcResponseUnavailableError) as exc:
        await mc.create_project(page, "wanted", timeout_s=0.02)  # type: ignore[arg-type]

    assert exc.value.charged == "no"


@pytest.mark.parametrize("closed", [True, False])
async def test_a_browser_error_renaming_a_created_project_names_it_and_is_not_retried(
    monkeypatch: pytest.MonkeyPatch, closed: bool
) -> None:
    # The project already exists: a retry would create a second one, so the caller must
    # reconcile with the id instead, whether the browser closed or only timed out.
    from playwright.async_api import Error as PwError
    from playwright.async_api import TimeoutError as PwTimeout

    async def failing_rename(*_: Any, **__: Any) -> str:
        if closed:
            raise PwError("Target page, context or browser has been closed")
        raise PwTimeout("Timeout 15000ms exceeded")

    monkeypatch.setattr(mc, "rename_project", failing_rename)
    with pytest.raises(RpcResponseUnavailableError) as exc:
        await mc.create_project(_page_creating(title="Flow default"), "wanted", timeout_s=0.02)  # type: ignore[arg-type]

    assert (exc.value.charged, exc.value.next_action) == ("no", "reconcile")
    assert not is_retryable(exc.value)
    assert PID in exc.value.remediation_hint


async def test_create_without_the_fab_is_drift_naming_the_anchor() -> None:
    page = _page_creating()
    page.present[mc.NEW_PROJECT_BUTTON] = False

    with pytest.raises(UiSelectorDriftError, match="new-project"):
        await mc.create_project(page, "x", timeout_s=0.1)  # type: ignore[arg-type]


# Patchright's TimeoutError is a distinct class of the same name; patchright may not be
# installed, so a stand-in joins the engine-error tuple the way the real one does.
_PatchrightTimeout = type("TimeoutError", (Exception,), {"__module__": "patchright._impl._errors"})


@pytest.fixture
def _patchright_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    engine_errors = mc.retryable_engine_errors
    # The composer and the shared navigation helper (``goto_migrated``) each look it up.
    for module in (mc, _engine):
        monkeypatch.setattr(
            module, "retryable_engine_errors", lambda: (*engine_errors(), _PatchrightTimeout)
        )


def _goto_times_out(page: FakePage, error: type[Exception], *, lands_on: str | None = None) -> None:
    async def slow_goto(*_: Any, **__: Any) -> None:
        if lands_on is not None:
            page.url = lands_on
        raise error("Page.goto: Timeout 45000ms exceeded.")

    page.goto = slow_goto  # type: ignore[method-assign]


@pytest.mark.usefixtures("_patchright_engine")
@pytest.mark.parametrize("error", [mc.PlaywrightTimeoutError, _PatchrightTimeout])
async def test_create_page_load_timeout_is_a_typed_retryable_timeout_charging_nothing(
    error: type[Exception],
) -> None:
    # #1892: the projects page not loading in time escaped as a bare TimeoutError (exit 1).
    # Create was never clicked, so nothing exists to reconcile and a re-run is safe.
    from gflow_cli.json_output import exit_code_for

    page = _page_creating()
    _goto_times_out(page, error)

    with pytest.raises(TransportTimeoutError, match="projects page") as exc:
        await mc.create_project(page, "x", timeout_s=0.1)  # type: ignore[arg-type]
    assert exit_code_for(exc.value) == 9
    assert (exc.value.charged, exc.value.next_action) == ("no", "retry")
    assert is_retryable(exc.value)
    assert page.clicks == []


async def test_create_page_load_timeout_on_a_known_landing_names_the_landing() -> None:
    # A session sent to Flow's landing page is not a slow page: retrying would loop.
    page = _page_creating()
    _goto_times_out(page, mc.PlaywrightTimeoutError, lands_on="https://flow.google.com/about")

    with pytest.raises(FlowAppError) as exc:
        await mc.create_project(page, "x", timeout_s=0.1)  # type: ignore[arg-type]
    assert not isinstance(exc.value, TransportTimeoutError)
    assert exc.value.next_action == "reauth"


@pytest.mark.usefixtures("_patchright_engine")
async def test_a_patchright_anchor_wait_timeout_is_not_reported_as_a_slow_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The real anchor wait reports a missing new-project button as drift. A raw engine
    # timeout that still reaches create_project before Create is typed (#2014), but it
    # is not the projects page failing to load.
    async def anchor_times_out(*_: Any, **__: Any) -> None:
        raise _PatchrightTimeout("Locator.wait_for: Timeout 20000ms exceeded.")

    monkeypatch.setattr(mc, "_wait_anchor", anchor_times_out)

    with pytest.raises(TransportTimeoutError, match="before Create was clicked") as exc:
        await mc.create_project(_page_creating(), "x", timeout_s=0.1)  # type: ignore[arg-type]
    assert "did not load in time" not in exc.value.detail
    assert exc.value.charged == "no"


async def test_create_click_timeout_is_typed_drift_charging_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The largest crash group in the first telemetry week: the FAB rendered but the click
    # timed out, and Playwright's TimeoutError escaped create_project as an unhandled exit 1.
    from gflow_cli.json_output import exit_code_for

    monkeypatch.setattr(mc, "CREATE_LATE_REQUEST_GRACE_S", 0.1)
    page = _page_creating()
    page.click_times_out = True

    with pytest.raises(UiSelectorDriftError, match="new-project button") as exc:
        await mc.create_project(page, "x", timeout_s=0.1)  # type: ignore[arg-type]
    assert exit_code_for(exc.value) == 23
    assert exc.value.charged == "no"
    assert "--project" in exc.value.remediation_hint


async def test_create_closes_the_bonus_promo_before_clicking_new_project() -> None:
    # #1557: Flow's bonus-credit promo renders after the page settles and its backdrop
    # takes the new-project click. It is closed through its close control, never answered.
    page = _page_creating(title="x")
    page.present[mc.PROMO_DIALOG_CLOSE] = True

    info = await mc.create_project(page, "x", timeout_s=1.0)  # type: ignore[arg-type]

    assert info.project_id == PID
    assert page.clicks == [mc.PROMO_DIALOG_CLOSE, mc.NEW_PROJECT_BUTTON]
    # #1641: the guard stays for the page's life; the promo returns on every load.
    assert list(page.locator_handlers) == [
        mc.PROMO_DIALOG_CLOSE,
        CHANGELOG_DISMISS,
        HOME_WALKTHROUGH_SKIP,
    ]


async def test_a_promo_close_that_raises_is_logged_and_the_click_reports_it(
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: Any,
) -> None:
    # The handler is best-effort: a close click that fails must not replace the Create
    # click's own typed failure.
    monkeypatch.setattr(mc, "CREATE_LATE_REQUEST_GRACE_S", 0.1)
    page = _page_creating()
    page.present[mc.PROMO_DIALOG_CLOSE] = True
    page.promo_close_raises = True

    with pytest.raises(UiSelectorDriftError, match="cdk-overlay-backdrop"):
        await mc.create_project(page, "x", timeout_s=0.1)  # type: ignore[arg-type]

    assert list(page.locator_handlers) == [
        mc.PROMO_DIALOG_CLOSE,
        CHANGELOG_DISMISS,
        HOME_WALKTHROUGH_SKIP,
    ]
    assert any(e["event"] == "migrated.promo_not_dismissed" for e in install_log_capture.entries)


async def test_create_click_blocked_by_an_overlay_names_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mc, "CREATE_LATE_REQUEST_GRACE_S", 0.1)
    page = _page_creating()
    page.present[mc.PROMO_DIALOG_CLOSE] = True
    page.locator_handlers_disabled = True

    with pytest.raises(UiSelectorDriftError, match="cdk-overlay-backdrop"):
        await mc.create_project(page, "x", timeout_s=0.1)  # type: ignore[arg-type]


async def test_browser_closing_during_create_is_outcome_unknown_charging_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The click may have reached Flow, so the outcome is unknown; a project bills nothing.
    from playwright.async_api import Error as PwError

    from gflow_cli.errors import RpcResponseUnavailableError

    async def closed(*_: Any) -> None:
        raise PwError("Target page, context or browser has been closed")

    monkeypatch.setattr(mc, "_click_create", closed)
    with pytest.raises(RpcResponseUnavailableError, match="browser closed") as exc:
        await mc.create_project(FakePage(), "x", timeout_s=0.1)  # type: ignore[arg-type]
    assert (exc.value.charged, exc.value.next_action) == ("no", "reconcile")


async def test_create_click_timeout_after_the_request_left_is_outcome_unknown() -> None:
    # Flow may have made the project, so this is never drift, and never retryable (#1037).
    from gflow_cli.errors import RpcResponseUnavailableError, is_retryable

    page = FakePage()
    page.click_times_out = True
    page.click_sends_first = True

    with pytest.raises(RpcResponseUnavailableError, match=mc.CREATE_PROJECT_RPC) as exc:
        await mc.create_project(page, "x", timeout_s=0.1)  # type: ignore[arg-type]
    assert not is_retryable(exc.value)
    assert page.request_handlers == []  # the watch is removed


async def test_create_click_timeout_then_flows_reply_is_a_created_project() -> None:
    # The common good case: the click dispatched, Playwright timed out, Flow answered.
    page = _page_creating(title="x")
    page.click_times_out = True
    page.click_sends_first = True
    page.reply_after_timeout = True

    info = await mc.create_project(page, "x", timeout_s=1.0)  # type: ignore[arg-type]

    assert info.project_id == PID
    assert info.title == "x"


async def test_create_click_timeout_with_a_late_request_is_outcome_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The page's click handler can send the create just after Playwright gave up.
    from gflow_cli.errors import RpcResponseUnavailableError

    monkeypatch.setattr(mc, "CREATE_LATE_REQUEST_GRACE_S", 0.1)  # the request lands at 0.05 s
    page = FakePage()
    page.click_times_out = True
    page.click_sends_late = True

    with pytest.raises(RpcResponseUnavailableError, match=mc.CREATE_PROJECT_RPC):
        await mc.create_project(page, "x", timeout_s=0.1)  # type: ignore[arg-type]


async def test_create_with_no_reply_and_no_navigation_is_outcome_unknown() -> None:
    # #1037: the click was sent, so "no reply" is not "not created" -- never retryable.
    from gflow_cli.errors import RpcResponseUnavailableError, is_retryable
    from gflow_cli.json_output import exit_code_for

    page = FakePage()
    page.on_click[mc.NEW_PROJECT_BUTTON] = None

    with pytest.raises(RpcResponseUnavailableError, match=mc.CREATE_PROJECT_RPC) as exc:
        await mc.create_project(page, "x", timeout_s=0.1)  # type: ignore[arg-type]
    assert not isinstance(exc.value, TransportTimeoutError)
    assert not is_retryable(exc.value)
    assert exit_code_for(exc.value) == 7
    assert exc.value.charged == "no"  # a project create bills nothing (#1784)
    assert "--project" in exc.value.remediation_hint
    assert page.clicks == [mc.NEW_PROJECT_BUTTON]  # never clicked twice


async def test_create_reply_without_a_project_id_is_a_wire_format_error() -> None:
    page = _page_creating(pid="not-a-uuid")

    with pytest.raises(WireFormatError, match=mc.CREATE_PROJECT_RPC):
        await mc.create_project(page, "x", timeout_s=0.1)  # type: ignore[arg-type]


async def test_create_ignores_other_rpcs_while_waiting() -> None:
    page = FakePage()
    page.on_click[mc.NEW_PROJECT_BUTTON] = (_batch("UpteDb"), _frame("UpteDb", [[[PID, ["old"]]]]))

    with pytest.raises(WireFormatError, match=mc.CREATE_PROJECT_RPC):
        await mc.create_project(page, "x", timeout_s=0.1)  # type: ignore[arg-type]


# --- rename -----------------------------------------------------------------------------


async def test_rename_navigates_to_the_project_and_confirms_the_echo() -> None:
    page = FakePage()
    page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), _frame("o8DA4", ["new title"]))

    await mc.rename_project(page, PID, "new title")  # type: ignore[arg-type]

    assert page.gotos == [f"https://flow.google.com/project/{PID}"]
    assert page.filled == "new title"


async def test_rename_does_not_reload_a_project_page_already_open() -> None:
    page = FakePage(url=f"https://flow.google.com/project/{PID}")
    page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), _frame("o8DA4", ["t"]))

    await mc.rename_project(page, PID, "t")  # type: ignore[arg-type]

    assert page.gotos == []


async def test_rename_echoing_another_title_returns_it_when_the_readback_agrees(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1804: an echo naming another title is reported once the saved title confirms it."""
    page = FakePage()
    page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), _frame("o8DA4", ["something else"]))
    readback = AsyncMock(return_value=("something else", []))
    monkeypatch.setattr(mc, "_project_snapshot", readback)

    saved = await mc.rename_project(page, PID, "wanted", timeout_s=0.1)  # type: ignore[arg-type]

    assert saved == "something else"
    readback.assert_awaited_once()


@pytest.mark.parametrize(
    "readback",
    [{"return_value": ("wanted", [])}, {"side_effect": RuntimeError("tab died")}],
    ids=["disagrees", "fails"],
)
async def test_rename_echoing_another_title_without_a_confirming_readback_is_a_wire_format_error(
    monkeypatch: pytest.MonkeyPatch, readback: dict[str, Any]
) -> None:
    page = FakePage()
    page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), _frame("o8DA4", ["something else"]))
    monkeypatch.setattr(mc, "_project_snapshot", AsyncMock(**readback))

    with pytest.raises(WireFormatError, match="echoed title"):
        await mc.rename_project(page, PID, "wanted", timeout_s=0.1)  # type: ignore[arg-type]


@pytest.mark.parametrize("echo", [[], [""], ["  "], [None], [7]], ids=repr)
async def test_rename_without_a_usable_echo_is_a_wire_format_error(echo: list[object]) -> None:
    page = FakePage()
    page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), _frame("o8DA4", echo))

    with pytest.raises(WireFormatError, match="echoed title"):
        await mc.rename_project(page, PID, "wanted", timeout_s=0.1)  # type: ignore[arg-type]


async def test_rename_without_the_title_input_is_drift() -> None:
    page = FakePage()
    page.present[mc.PROJECT_TITLE_INPUT] = False

    with pytest.raises(UiSelectorDriftError, match="title"):
        await mc.rename_project(page, PID, "t", timeout_s=0.1)  # type: ignore[arg-type]


def _collapsed_sidenav_page(title: str) -> FakePage:
    page = FakePage()
    page.present[mc.PROJECT_TITLE_INPUT] = False
    page.present[mc.SIDENAV_EXPAND] = True
    page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), _frame("o8DA4", [title]))
    return page


async def test_rename_opens_a_collapsed_sidenav_to_reach_the_title_input() -> None:
    """#2145: with Flow's left rail collapsed the header title input is not mounted; the
    rail's expand toggle mounts it, and the rename proceeds."""
    page = _collapsed_sidenav_page("wanted")

    assert await mc.rename_project(page, PID, "wanted") == "wanted"  # type: ignore[arg-type]

    assert page.clicks == [f"{mc.SIDENAV_EXPAND}:visible"]
    assert page.filled == "wanted"


async def test_rename_waits_for_a_toggle_that_is_not_mounted_yet_instead_of_giving_up() -> None:
    """#2145: a toggle absent when the grace wait ends is waited for by the click itself
    (Playwright auto-waits up to the remaining budget); it is not abandoned at a count of 0."""
    page = _collapsed_sidenav_page("wanted")
    page.on_wait_for = lambda sel, _ms: (
        page.present.__setitem__(mc.SIDENAV_EXPAND, False)  # unmounted through the grace wait
        if sel == f"{mc.PROJECT_TITLE_INPUT}:visible"
        else None
    )

    assert await mc.rename_project(page, PID, "wanted", timeout_s=30.0) == "wanted"  # type: ignore[arg-type]

    assert page.clicks == [f"{mc.SIDENAV_EXPAND}:visible"]
    assert page.filled == "wanted"


async def test_rename_whose_toggle_click_hits_two_visible_toggles_reports_drift() -> None:
    """A second visible toggle makes Playwright's strict mode refuse the click: nothing is
    clicked and the title wait reports typed drift."""
    page = _collapsed_sidenav_page("t")
    page.toggle_click_error = PlaywrightError(
        "Locator.click: Error: strict mode violation: locator resolved to 2 elements"
    )

    with pytest.raises(UiSelectorDriftError, match="title"):
        await mc.rename_project(page, PID, "t", timeout_s=0.1)  # type: ignore[arg-type]

    assert page.clicks == []
    assert page.filled is None


async def test_rename_reraises_a_toggle_click_error_that_is_not_strict_mode() -> None:
    page = _collapsed_sidenav_page("t")
    page.toggle_click_error = PlaywrightError("Target page, context or browser has been closed")

    with pytest.raises(PlaywrightError, match="has been closed"):
        await mc.rename_project(page, PID, "t", timeout_s=0.1)  # type: ignore[arg-type]

    assert page.filled is None


async def test_rename_with_the_sidenav_open_clicks_no_toggle() -> None:
    page = FakePage()
    page.present[mc.SIDENAV_EXPAND] = True  # a stray toggle elsewhere is never clicked
    page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), _frame("o8DA4", ["t"]))

    await mc.rename_project(page, PID, "t")  # type: ignore[arg-type]

    assert page.clicks == []


async def test_rename_waits_grace_before_clicking_toggle_when_title_renders_late() -> None:
    """#2145: when the toggle paints ahead of the title on an expanded rail, the title input
    gets a short grace wait before any toggle click."""
    page = _collapsed_sidenav_page("wanted")

    def reveal_during_grace(sel: str, _ms: Any) -> None:
        if sel == f"{mc.PROJECT_TITLE_INPUT}:visible":
            page.present[mc.PROJECT_TITLE_INPUT] = True

    page.on_wait_for = reveal_during_grace

    assert await mc.rename_project(page, PID, "wanted", timeout_s=30.0) == "wanted"  # type: ignore[arg-type]

    assert page.clicks == []
    assert page.filled == "wanted"
    assert page.wait_timeouts[1] == (f"{mc.PROJECT_TITLE_INPUT}:visible", 1_000)


async def test_rename_bounds_grace_wait_to_remaining_timeout_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The grace wait never exceeds the remaining timeout_s budget."""
    now = [0.0]
    monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: now[0])

    page = _collapsed_sidenav_page("t")

    def advance(sel: str, _ms: Any) -> None:
        if ", " in sel:
            now[0] += 29.5
        else:
            now[0] += 0.5

    page.on_wait_for = advance

    with pytest.raises(UiSelectorDriftError, match="title"):
        await mc.rename_project(page, PID, "t", timeout_s=30.0)  # type: ignore[arg-type]

    assert page.wait_timeouts[0][1] == 30_000
    assert page.wait_timeouts[1] == (f"{mc.PROJECT_TITLE_INPUT}:visible", 500)
    assert page.clicks == []
    assert 0 < page.wait_timeouts[2][1] <= 50


async def test_rename_whose_opened_sidenav_shows_no_title_input_is_drift() -> None:
    page = _collapsed_sidenav_page("t")
    page.sidenav_reveals_title = False

    with pytest.raises(UiSelectorDriftError, match="title"):
        await mc.rename_project(page, PID, "t", timeout_s=0.1)  # type: ignore[arg-type]

    assert page.clicks == [f"{mc.SIDENAV_EXPAND}:visible"]
    assert page.filled is None


async def test_rename_collapsed_sidenav_bounds_all_waits_to_single_timeout_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wait 1 + title grace + toggle click + final title wait share a single timeout_s budget
    (never 3x, and never passing 0 ms to Playwright)."""
    now = [0.0]
    monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: now[0])

    page = _collapsed_sidenav_page("t")
    page.toggle_click_times_out = True
    # Wait 1 takes 12 s, grace takes 1 s, and the stalled toggle click uses the remaining 17 s.
    page.on_wait_for = lambda sel, _ms: now.__setitem__(0, now[0] + (12.0 if ", " in sel else 1.0))
    page.on_toggle_click = lambda _sel, _ms: now.__setitem__(0, now[0] + 17.0)

    with pytest.raises(UiSelectorDriftError, match="title"):
        await mc.rename_project(page, PID, "t", timeout_s=30.0)  # type: ignore[arg-type]

    assert len(page.click_timeouts) == 1
    assert page.click_timeouts[0][1] == 17_000
    assert len(page.wait_timeouts) == 3
    assert page.wait_timeouts[0][1] == 30_000
    assert page.wait_timeouts[1][1] == 1_000
    # Budget exhausted after click: final wait gets a small positive floor, never 0 or 30_000 ms.
    final_ms = page.wait_timeouts[2][1]
    assert 0 < final_ms <= 50


async def test_rename_with_persistent_hidden_title_input_uses_visible_input() -> None:
    """A hidden title input that stays earlier in the DOM after the rail opens must not stall
    the final wait or capture typing."""
    page = _collapsed_sidenav_page("wanted")
    page.hidden.add(mc.PROJECT_TITLE_INPUT)

    assert await mc.rename_project(page, PID, "wanted") == "wanted"  # type: ignore[arg-type]

    assert page.clicks == [f"{mc.SIDENAV_EXPAND}:visible"]
    assert page.wait_timeouts[-1][0] == f"{mc.PROJECT_TITLE_INPUT}:visible"
    assert page.filled == "wanted"


async def test_rename_collapsed_sidenav_drift_message_never_reports_zero_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The 0.01 s floor must not render 'within 0s' in the drift message."""
    now = [0.0]
    monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: now[0])

    page = _collapsed_sidenav_page("t")
    page.toggle_click_times_out = True
    page.on_wait_for = lambda sel, _ms: now.__setitem__(0, now[0] + (12.0 if ", " in sel else 0.0))
    page.on_toggle_click = lambda _sel, _ms: now.__setitem__(0, now[0] + 18.0)

    with pytest.raises(UiSelectorDriftError, match="title") as exc:
        await mc.rename_project(page, PID, "t", timeout_s=30.0)  # type: ignore[arg-type]

    assert "within 0s" not in exc.value.detail
    assert "within 30s" in exc.value.detail

    short = FakePage()
    short.present[mc.PROJECT_TITLE_INPUT] = False
    with pytest.raises(UiSelectorDriftError, match="title") as exc_short:
        await mc.rename_project(short, PID, "t", timeout_s=0.01)  # type: ignore[arg-type]

    assert "within 0s" not in exc_short.value.detail
    assert "within 0.01s" in exc_short.value.detail


async def test_standalone_rename_keeps_the_known_landing_diagnosis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    page = FakePage(url="https://flow.google.com/about")
    page.present[mc.PROJECT_TITLE_INPUT] = False
    monkeypatch.setattr(page, "goto", AsyncMock())

    with pytest.raises(FlowAppError) as exc:
        await mc.rename_project(page, PID, "wanted", timeout_s=0.02)  # type: ignore[arg-type]

    assert (exc.value.charged, exc.value.next_action) == ("no", "reauth")
    assert not page.action_timeouts


def test_anchors_are_structural_not_labels() -> None:
    """AGENTS.md locale-invariance: no display text in these selectors."""
    assert "flow-projects-page" in mc.NEW_PROJECT_BUTTON
    assert "'add'" in mc.NEW_PROJECT_BUTTON or '"add"' in mc.NEW_PROJECT_BUTTON
    assert mc.PROJECT_TITLE_INPUT.startswith("flow-editable-text")
    assert ":has(.google-symbols:text-is('left_panel_open'))" in mc.SIDENAV_EXPAND


@pytest.mark.parametrize("rpcid", [mc.CREATE_PROJECT_RPC, mc.RENAME_PROJECT_RPC])
async def test_unreadable_reply_reply_is_not_misreported_as_a_timeout(rpcid: str) -> None:
    from gflow_cli.errors import is_retryable

    page = FakePage(url=f"https://flow.google.com/project/{PID}")

    async def action() -> None:
        await page.fire((_batch(rpcid), None))

    with pytest.raises(WireFormatError, match="body was unavailable") as exc:
        await mc.rpc_reply(page, rpcid, action, timeout_s=0.02, write=True)  # type: ignore[arg-type]
    assert exc.value.route == f"batchexecute:{rpcid}"
    assert not is_retryable(exc.value)
    assert "outcome" in exc.value.remediation_hint
    assert not page._handlers


async def test_rename_recovers_persisted_title_without_resubmitting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    page = FakePage(url=f"https://flow.google.com/project/{PID}")
    page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), None)
    readback = AsyncMock(return_value=("wanted", []))
    monkeypatch.setattr(mc, "_project_snapshot", readback, raising=False)
    await mc.rename_project(page, PID, "wanted", timeout_s=0.02)  # type: ignore[arg-type]
    readback.assert_awaited_once_with(page, PID)
    assert page.filled == "wanted"


async def test_create_recovers_created_url_without_another_click(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    page = _page_creating()
    page.on_click[mc.NEW_PROJECT_BUTTON] = (_batch(mc.CREATE_PROJECT_RPC), None)
    readback = AsyncMock(return_value=("wanted", []))
    monkeypatch.setattr(mc, "_project_snapshot", readback, raising=False)
    got = await mc.create_project(page, "wanted", timeout_s=0.02)  # type: ignore[arg-type]
    assert got.project_id == PID and got.title == "wanted"
    assert page.clicks == [mc.NEW_PROJECT_BUTTON]
    readback.assert_awaited_once_with(page, PID)


async def test_rename_does_not_guess_success_when_readback_disagrees(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    page = FakePage(url=f"https://flow.google.com/project/{PID}")
    page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), None)
    monkeypatch.setattr(mc, "_project_snapshot", AsyncMock(return_value=("old", [])), raising=False)
    with pytest.raises(WireFormatError, match="body was unavailable"):
        await mc.rename_project(page, PID, "wanted", timeout_s=0.02)  # type: ignore[arg-type]


async def test_rename_to_the_current_title_needs_no_rpc(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    monkeypatch.setattr(mc, "_project_snapshot", AsyncMock(return_value=("already saved", [])))
    page = FakePage(url=f"https://flow.google.com/project/{PID}")
    page.current_title = "already saved"
    saved = await mc.rename_project(page, PID, "already saved", timeout_s=0.01)  # type: ignore[arg-type]
    assert saved == "already saved"
    assert page.filled is None and not page._handlers


async def test_rename_to_the_current_title_refuses_a_page_that_left_the_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Callers keep typing into `page` after a rename; it must still be this project.
    page = FakePage(url=f"https://flow.google.com/project/{PID}")
    page.current_title = "already saved"

    async def readback(*_args: Any) -> tuple[str, list[dict[str, str]]]:
        page.url = mc.MIGRATED_ROOT_URL
        return "already saved", []

    monkeypatch.setattr(mc, "_project_snapshot", readback)

    with pytest.raises(WireFormatError) as exc:
        await mc.rename_project(page, PID, "already saved", timeout_s=0.01)  # type: ignore[arg-type]

    assert exc.value.charged == "no"
    assert page.filled is None


async def test_local_title_alone_does_not_prove_rename_saved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    page = FakePage(url=f"https://flow.google.com/project/{PID}")
    page.current_title = "wanted"
    monkeypatch.setattr(mc, "_project_snapshot", AsyncMock(return_value=("old", [])))
    page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), _frame(mc.RENAME_PROJECT_RPC, ["wanted"]))
    await mc.rename_project(page, PID, "wanted", timeout_s=0.01)  # type: ignore[arg-type]
    assert page.filled == "wanted"


# --- #1009 failure branches -------------------------------------------------------------


def test_lost_body_remediation_says_check_before_rerunning() -> None:
    from gflow_cli.errors import RpcResponseUnavailableError

    hint = RpcResponseUnavailableError(detail="x").remediation_hint
    assert "outcome is unknown" in hint
    assert "before re-running" in hint
    assert "simpler prompt" not in hint  # not WireFormatError's generation default


async def test_a_read_rpc_with_a_lost_body_still_times_out() -> None:
    # Only a write's lost body means "outcome unknown"; a read just has no reply yet.
    page = FakePage(url=f"https://flow.google.com/project/{PID}")

    async def action() -> None:
        await page.fire((_batch(mc.RENAME_PROJECT_RPC), None))

    with pytest.raises(TransportTimeoutError, match="1 batchexecute bodies unreadable"):
        await mc.rpc_reply(page, mc.RENAME_PROJECT_RPC, action, timeout_s=0.02)  # type: ignore[arg-type]


async def test_a_timeout_says_the_rpc_request_never_left_the_page() -> None:
    # #1867: "no readable reply" alone cannot tell an unsent rename from an unanswered one.
    page = FakePage(url=f"https://flow.google.com/project/{PID}")

    async def action() -> None:
        for h in list(page.request_handlers):
            h(SimpleNamespace(url=_batch("other"), post_data=None))

    with pytest.raises(TransportTimeoutError, match="o8DA4 request sent: no, 0 answered"):
        await mc.rpc_reply(page, mc.RENAME_PROJECT_RPC, action, timeout_s=0.02)  # type: ignore[arg-type]


async def test_a_timeout_says_the_rpc_was_sent_and_answered_without_its_frame() -> None:
    page = FakePage(url=f"https://flow.google.com/project/{PID}")
    url = _batch(mc.RENAME_PROJECT_RPC)

    async def action() -> None:
        for h in list(page.request_handlers):
            h(SimpleNamespace(url=url, post_data=None))
        await page.fire((url, _frame("other", ["x"])))

    with pytest.raises(TransportTimeoutError, match="o8DA4 request sent: yes, 1 answered"):
        await mc.rpc_reply(page, mc.RENAME_PROJECT_RPC, action, timeout_s=0.02)  # type: ignore[arg-type]


async def test_a_timeout_sees_the_rpc_batched_second() -> None:
    page = FakePage(url=f"https://flow.google.com/project/{PID}")
    url = _batch(f"Zzl0ze,{mc.RENAME_PROJECT_RPC}")

    async def action() -> None:
        for h in list(page.request_handlers):
            h(SimpleNamespace(url=url, post_data=None))
        await page.fire((url, _frame("Zzl0ze", ["x"])))

    with pytest.raises(TransportTimeoutError, match="o8DA4 request sent: yes, 1 answered"):
        await mc.rpc_reply(page, mc.RENAME_PROJECT_RPC, action, timeout_s=0.02)  # type: ignore[arg-type]


async def test_rpc_reply_surfaces_refusal_frame_at_once() -> None:
    page = FakePage(url=f"https://flow.google.com/project/{PID}")
    err_frame = json.dumps(
        [["wrb.fr", mc.RENAME_PROJECT_RPC, None, None, None, [3, "bad"], "generic"]]
    )
    body = f")]}}'\n\n{len(err_frame)}\n{err_frame}\n"

    async def action() -> None:
        await page.fire(("https://flow.google.com/project", "ignored"))
        await page.fire((_batch(mc.RENAME_PROJECT_RPC), body))

    with pytest.raises(WireFormatError, match=f"refused {mc.RENAME_PROJECT_RPC}") as exc:
        await mc.rpc_reply(page, mc.RENAME_PROJECT_RPC, action, timeout_s=0.02)  # type: ignore[arg-type]
    assert exc.value.route == f"batchexecute:{mc.RENAME_PROJECT_RPC}"


@pytest.mark.parametrize(
    ("url", "before", "expected"),
    [
        (f"https://flow.google.com/project/{PID}", mc.MIGRATED_ROOT_URL, PID),
        (f"https://flow.google.com/project/{PID}/edit?x=1", mc.MIGRATED_ROOT_URL, PID),
        # a redirect's query can carry another project's URL: only the path counts
        (f"https://flow.google.com/?continue=https://flow.google.com/project/{PID}", "", None),
        (f"https://evil.example/project/{PID}", mc.MIGRATED_ROOT_URL, None),
        (f"http://flow.google.com/project/{PID}", mc.MIGRATED_ROOT_URL, None),
        ("https://flow.google.com/project/not-a-uuid", mc.MIGRATED_ROOT_URL, None),
        # the page was already there before the click: nothing proves this create
        (f"https://flow.google.com/project/{PID}", f"https://flow.google.com/project/{PID}", None),
    ],
)
def test_navigated_project_id_reads_the_path_only(url: str, before: str, expected: Any) -> None:
    assert mc._navigated_project_id(url, before) == expected


async def test_create_without_navigation_keeps_the_unknown_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    from gflow_cli.errors import RpcResponseUnavailableError

    page = FakePage()
    page.on_click[mc.NEW_PROJECT_BUTTON] = (_batch(mc.CREATE_PROJECT_RPC), None)
    readback = AsyncMock()
    monkeypatch.setattr(mc, "_project_snapshot", readback)
    with pytest.raises(RpcResponseUnavailableError):
        await mc.create_project(page, "wanted", timeout_s=0.02)  # type: ignore[arg-type]
    assert page.clicks == [mc.NEW_PROJECT_BUTTON]  # never clicked twice
    readback.assert_not_awaited()


async def test_create_ignores_a_project_url_carried_in_the_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    from gflow_cli.errors import RpcResponseUnavailableError

    page = FakePage()
    page.on_click[mc.NEW_PROJECT_BUTTON] = (_batch(mc.CREATE_PROJECT_RPC), None)
    page.navigate_on_create = (
        f"https://accounts.google.com/x?continue=https://flow.google.com/project/{PID}"
    )
    readback = AsyncMock()
    monkeypatch.setattr(mc, "_project_snapshot", readback)
    with pytest.raises(RpcResponseUnavailableError):
        await mc.create_project(page, "wanted", timeout_s=0.02)  # type: ignore[arg-type]
    readback.assert_not_awaited()


@pytest.mark.parametrize("which", ["create", "rename"])
async def test_a_failing_readback_keeps_the_unknown_outcome(
    monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    from unittest.mock import AsyncMock

    from gflow_cli.errors import RpcResponseUnavailableError

    monkeypatch.setattr(mc, "_project_snapshot", AsyncMock(side_effect=RuntimeError("tab died")))
    if which == "create":
        page = _page_creating()
        page.on_click[mc.NEW_PROJECT_BUTTON] = (_batch(mc.CREATE_PROJECT_RPC), None)
        call = mc.create_project(page, "wanted", timeout_s=0.02)  # type: ignore[arg-type]
    else:
        page = FakePage(url=f"https://flow.google.com/project/{PID}")
        page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), None)
        call = mc.rename_project(page, PID, "wanted", timeout_s=0.02)  # type: ignore[arg-type]
    with pytest.raises(RpcResponseUnavailableError, match="body was unavailable"):
        await call


# --- _project_snapshot itself -----------------------------------------------------------


class _Field:
    def __init__(self, probe: _Probe, sel: str = "") -> None:
        self.probe, self.sel = probe, sel
        self.first = self

    async def wait_for(self, **_: Any) -> None:
        if (
            self.probe.collapsed
            and ", " not in self.sel
            and self.sel.removesuffix(":visible") == mc.PROJECT_TITLE_INPUT
        ):
            raise mc.PlaywrightTimeoutError(f"waiting for {self.sel}")
        return None

    async def count(self) -> int:
        base = self.sel.removesuffix(":visible")
        return 0 if self.probe.collapsed and base == mc.PROJECT_TITLE_INPUT else 1

    async def click(self, **_: Any) -> None:
        self.probe.clicks.append(self.sel)
        self.probe.collapsed = False

    async def input_value(self) -> str:
        return self.probe.title


class _Probe:
    def __init__(self, reads: list[list[dict[str, str]]], title: str) -> None:
        self.reads, self.title = reads, title
        self.gotos: list[str] = []
        self.url = "about:blank"
        self.reloads = 0
        self.closed = False
        self.collapsed = False
        self.collapse_on_reload = False
        self.clicks: list[str] = []

    async def goto(self, url: str, **_: Any) -> None:
        self.url = url
        self.gotos.append(url)

    def locator(self, sel: str) -> _Field:
        return _Field(self, sel)

    async def evaluate(self, _js: str) -> list[dict[str, str]]:
        return self.reads[min(self.reloads, len(self.reads) - 1)]

    async def wait_for_timeout(self, _ms: int) -> None:
        return None

    async def reload(self, **_: Any) -> None:
        self.reloads += 1
        if self.collapse_on_reload:
            self.collapsed = True

    async def close(self) -> None:
        self.closed = True


class _Context:
    def __init__(self, probe: _Probe) -> None:
        self.probe = probe

    async def new_page(self) -> _Probe:
        return self.probe


class _Owner:
    def __init__(self, probe: _Probe) -> None:
        self.context = _Context(probe)
        self.fronted = False

    async def bring_to_front(self) -> None:
        self.fronted = True


MEDIA = "11111111-2222-4333-8444-555555555555"


async def test_snapshot_polls_until_the_tile_has_its_media_id() -> None:
    named = [{"name": "u.png", "id": ""}]
    ready = [{"name": "u.png", "id": MEDIA}]
    probe = _Probe([named, named, ready], title="t")
    owner = _Owner(probe)
    title, tiles = await mc._project_snapshot(owner, PID, upload_name="u.png")  # type: ignore[arg-type]
    assert (title, tiles) == ("t", ready)
    assert probe.reloads == 2
    assert probe.gotos == [mc.MIGRATED_PROJECT_URL.format(project_id=PID)]
    assert probe.closed and owner.fronted


async def test_snapshot_opens_a_collapsed_sidenav_to_read_the_title() -> None:
    """#2145: the readback tab shares the profile's collapsed rail, so it opens it too."""
    probe = _Probe([[]], title="t")
    probe.collapsed = True
    title, _ = await mc._project_snapshot(_Owner(probe), PID)  # type: ignore[arg-type]
    assert title == "t"
    assert probe.clicks == [f"{mc.SIDENAV_EXPAND}:visible"]


async def test_snapshot_reopens_a_collapsed_sidenav_after_reload() -> None:
    """#2145: a rail that collapses on reload is reopened via _wait_title_input."""
    named = [{"name": "u.png", "id": ""}]
    ready = [{"name": "u.png", "id": MEDIA}]
    probe = _Probe([named, ready], title="t")
    probe.collapse_on_reload = True
    title, tiles = await mc._project_snapshot(_Owner(probe), PID, upload_name="u.png")  # type: ignore[arg-type]
    assert (title, tiles) == ("t", ready)
    assert probe.reloads == 1
    assert probe.clicks == [f"{mc.SIDENAV_EXPAND}:visible"]


async def test_snapshot_gives_up_at_its_deadline_and_still_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = iter([0.0, 0.0, 100.0])
    # The clock is read from whichever module defines `_project_snapshot` (#1249 moved it);
    # patching `mc` alone left the real 15 s deadline running.
    reader = sys.modules[mc._project_snapshot.__module__]
    monkeypatch.setattr(reader, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    probe = _Probe([[{"name": "other.png", "id": MEDIA}]], title="t")
    owner = _Owner(probe)
    _, tiles = await mc._project_snapshot(owner, PID, upload_name="u.png")  # type: ignore[arg-type]
    assert tiles == [{"name": "other.png", "id": MEDIA}]
    assert probe.closed and owner.fronted


async def test_snapshot_that_leaves_the_project_charges_nothing() -> None:
    # A readback is a read: whatever page Flow lands it on, nothing can have been billed (#1784).
    probe = _Probe([[]], title="t")
    original_goto = probe.goto

    async def redirected(url: str, **kw: Any) -> None:
        await original_goto(mc.MIGRATED_ROOT_URL, **kw)

    probe.goto = redirected  # type: ignore[method-assign]
    owner = _Owner(probe)
    with pytest.raises(WireFormatError) as exc:
        await mc._project_snapshot(owner, PID)  # type: ignore[arg-type]
    assert exc.value.charged == "no"
    assert probe.closed and owner.fronted


async def test_snapshot_closes_the_probe_when_reading_fails() -> None:
    probe = _Probe([], title="t")

    async def boom(_js: str) -> Any:
        raise RuntimeError("target closed")

    probe.evaluate = boom  # type: ignore[method-assign]
    owner = _Owner(probe)
    with pytest.raises(RuntimeError):
        await mc._project_snapshot(owner, PID, upload_name="u.png")  # type: ignore[arg-type]
    assert probe.closed and owner.fronted


# --- #1037: a create/rename reply that times out after the click ------------------------


def _unrelated_reply() -> tuple[str, str]:
    # Some other rpc answers; ours never does. The fake navigates after any reply.
    return (_batch("UpteDb"), _frame("UpteDb", []))


async def test_create_timeout_then_navigation_recovers_the_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    page = _page_creating()
    page.on_click[mc.NEW_PROJECT_BUTTON] = _unrelated_reply()
    readback = AsyncMock(return_value=("wanted", []))
    monkeypatch.setattr(mc, "_project_snapshot", readback)

    got = await mc.create_project(page, "wanted", timeout_s=0.02)  # type: ignore[arg-type]

    assert got.project_id == PID and got.title == "wanted"
    assert page.clicks == [mc.NEW_PROJECT_BUTTON]
    readback.assert_awaited_once_with(page, PID)
    # The navigation may land after the reply ceiling: the look is never a 0 s glance.
    assert page.url_waits and page.url_waits[0] >= 5_000


async def test_create_timeout_ignores_a_project_url_carried_in_the_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    from gflow_cli.errors import RpcResponseUnavailableError

    page = FakePage()
    page.on_click[mc.NEW_PROJECT_BUTTON] = _unrelated_reply()
    page.navigate_on_create = (
        f"https://accounts.google.com/x?continue=https://flow.google.com/project/{PID}"
    )
    monkeypatch.setattr(mc, "_project_snapshot", AsyncMock())
    with pytest.raises(RpcResponseUnavailableError):
        await mc.create_project(page, "wanted", timeout_s=0.02)  # type: ignore[arg-type]


async def test_create_lost_body_remediation_names_the_project_flag() -> None:
    page = FakePage()
    page.on_click[mc.NEW_PROJECT_BUTTON] = (_batch(mc.CREATE_PROJECT_RPC), None)
    with pytest.raises(WireFormatError, match="body was unavailable") as exc:
        await mc.create_project(page, "wanted", timeout_s=0.02)  # type: ignore[arg-type]
    assert "--project" in exc.value.remediation_hint


async def test_rename_timeout_recovers_by_readback(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    page = FakePage(url=f"https://flow.google.com/project/{PID}")
    page.on_enter = None
    readback = AsyncMock(return_value=("wanted", []))
    monkeypatch.setattr(mc, "_project_snapshot", readback)

    await mc.rename_project(page, PID, "wanted", timeout_s=0.02)  # type: ignore[arg-type]

    readback.assert_awaited_once_with(page, PID)


@pytest.mark.parametrize("readback_says", ["old", RuntimeError("tab died")])
async def test_rename_timeout_without_proof_is_outcome_unknown(
    monkeypatch: pytest.MonkeyPatch, readback_says: Any
) -> None:
    from unittest.mock import AsyncMock

    from gflow_cli.errors import RpcResponseUnavailableError, is_retryable

    page = FakePage(url=f"https://flow.google.com/project/{PID}")
    page.on_enter = None
    side: dict[str, Any] = (
        {"side_effect": readback_says}
        if isinstance(readback_says, Exception)
        else {"return_value": (readback_says, [])}
    )
    monkeypatch.setattr(mc, "_project_snapshot", AsyncMock(**side))
    with pytest.raises(RpcResponseUnavailableError, match=mc.RENAME_PROJECT_RPC) as exc:
        await mc.rename_project(page, PID, "wanted", timeout_s=0.02)  # type: ignore[arg-type]
    assert not is_retryable(exc.value)
    assert exc.value.charged == "no"
    assert PID in exc.value.remediation_hint


async def test_rename_fill_and_press_carry_explicit_timeouts() -> None:
    page = FakePage(url=f"https://flow.google.com/project/{PID}")
    page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), _frame("o8DA4", ["t"]))
    await mc.rename_project(page, PID, "t")  # type: ignore[arg-type]
    assert len(page.action_timeouts) == 2 and all(page.action_timeouts)


@pytest.fixture
def short_send_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mc, "RENAME_SEND_WINDOW_S", 0.05)


def _discarding_page(current: str = "dez. 08 - 01:24") -> FakePage:
    page = FakePage(url=f"https://flow.google.com/project/{PID}")
    page.current_title = current
    page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), _frame("o8DA4", ["wanted"]))
    return page


async def _settled(coro: Any, within_s: float = 3.0) -> object:
    """The value, the error, or ``"hung"`` when the coroutine is still waiting."""
    try:
        return await asyncio.wait_for(coro, within_s)
    except TimeoutError:
        return "hung"
    except Exception as exc:  # noqa: BLE001 - the outcome is what the test compares
        return exc


async def test_rename_retypes_a_title_flow_discarded_before_the_enter(
    short_send_window: None,
) -> None:
    """#1867: an edit reverted on blur sends no o8DA4; it is typed again, not waited on."""
    page = _discarding_page()
    page.discarded_fills = 1

    saved = await mc.rename_project(page, PID, "wanted", timeout_s=0.5)  # type: ignore[arg-type]

    assert (saved, page.fills) == ("wanted", 2)


async def test_rename_retypes_when_the_revert_lands_after_the_enter(
    short_send_window: None,
) -> None:
    """Review 1: the field can still show the title while the Enter sent nothing."""
    page = _discarding_page()
    page.discarded_fills, page.late_revert = 1, True

    saved = await _settled(mc.rename_project(page, PID, "wanted", timeout_s=0.5))  # type: ignore[arg-type]

    assert (saved, page.fills) == ("wanted", 2)


async def test_create_renames_although_the_first_edit_was_discarded(
    monkeypatch: pytest.MonkeyPatch, short_send_window: None
) -> None:
    """#1867 as the canary met it: create's own rename, the promo blurring the first edit."""
    monkeypatch.setattr(mc, "_project_snapshot", AsyncMock(return_value=("dez. 08 - 01:24", [])))
    page = _page_creating(title="dez. 08 - 01:24")
    page.current_title = "dez. 08 - 01:24"
    page.discarded_fills = 1
    page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), _frame("o8DA4", ["my film"]))

    info = await mc.create_project(page, "my film", timeout_s=0.5)  # type: ignore[arg-type]

    assert (info.title, info.title_unconfirmed) == ("my film", False)


async def test_rename_never_retypes_after_the_request_left(
    monkeypatch: pytest.MonkeyPatch, short_send_window: None
) -> None:
    """Review 2: Flow kept another title (#1804); one write, never three."""
    monkeypatch.setattr(mc, "_project_snapshot", AsyncMock(return_value=("kept", [])))
    page = _discarding_page()
    page.title_after_enter = "kept"
    page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), _frame("o8DA4", ["kept"]))

    saved = await mc.rename_project(page, PID, "wanted", timeout_s=0.5)  # type: ignore[arg-type]

    assert (saved, page.fills) == ("kept", 1)


async def test_rename_does_not_read_the_field_after_a_sent_enter(
    short_send_window: None,
) -> None:
    """Review 3: a re-render after a sent rename must not turn into selector drift."""
    page = _discarding_page()
    page.read_after_fill_times_out = True

    saved = await _settled(mc.rename_project(page, PID, "wanted", timeout_s=0.5))  # type: ignore[arg-type]

    assert saved == "wanted"


async def test_rename_with_nothing_sent_settles_without_the_reply_wait(
    monkeypatch: pytest.MonkeyPatch, short_send_window: None
) -> None:
    """Review 4: every edit discarded: bounded attempts, then the readback, not 120 s."""
    readback = AsyncMock(return_value=("old", []))
    monkeypatch.setattr(mc, "_project_snapshot", readback)
    page = _discarding_page(current="old")
    page.discarded_fills = 99

    outcome = await _settled(mc.rename_project(page, PID, "wanted", timeout_s=60))  # type: ignore[arg-type]

    assert isinstance(outcome, RpcResponseUnavailableError), outcome
    assert "request sent: no" in outcome.detail and outcome.charged == "no"
    assert page.fills == mc.RENAME_ATTEMPTS
    readback.assert_awaited()


async def test_rename_closes_the_promo_before_typing_again(short_send_window: None) -> None:
    """Review 5: the promo that took focus is closed before the next attempt."""
    page = _discarding_page()
    page.discarded_fills = 1
    page.present[mc.PROMO_DIALOG_CLOSE] = True

    await mc.rename_project(page, PID, "wanted", timeout_s=0.5)  # type: ignore[arg-type]

    assert mc.PROMO_DIALOG_CLOSE in page.clicks


async def test_rename_of_a_field_already_showing_the_title_does_not_wait_the_reply(
    monkeypatch: pytest.MonkeyPatch, short_send_window: None
) -> None:
    """Review 7: the field shows the title, Flow saved another; Enter sends nothing."""
    monkeypatch.setattr(mc, "_project_snapshot", AsyncMock(return_value=("old", [])))
    page = _discarding_page(current="wanted")
    page.unchanged_sends_nothing = True

    outcome = await _settled(mc.rename_project(page, PID, "wanted", timeout_s=60))  # type: ignore[arg-type]

    assert isinstance(outcome, RpcResponseUnavailableError), outcome


async def test_rename_fill_timeout_is_typed_drift_not_a_raw_playwright_error() -> None:
    page = FakePage(url=f"https://flow.google.com/project/{PID}")
    page.fill_times_out = True
    with pytest.raises(UiSelectorDriftError, match="title"):
        await mc.rename_project(page, PID, "t", timeout_s=0.02)  # type: ignore[arg-type]


def test_page_rpc_ceiling_is_one_constant_and_selector_waits_stay_short() -> None:
    import inspect

    assert mc.PAGE_RPC_TIMEOUT_S >= 120
    for fn in (mc.create_project, mc.rename_project):
        assert inspect.signature(fn).parameters["timeout_s"].default == mc.PAGE_RPC_TIMEOUT_S
    # read_credits keeps its quick /about diagnosis.
    assert inspect.signature(mc.read_credits).parameters["timeout_s"].default == 30.0


async def test_create_anchor_wait_stays_at_the_selector_ceiling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[float] = []
    real = mc._wait_anchor

    async def spy(*a: Any, timeout_s: float, **kw: Any) -> Any:
        seen.append(timeout_s)
        return await real(*a, timeout_s=timeout_s, **kw)

    monkeypatch.setattr(mc, "_wait_anchor", spy)
    await mc.create_project(_page_creating(title="t"), "t")  # type: ignore[arg-type]
    # Either control first (the home opens on one of two tabs), then the button itself.
    assert seen == [mc.ANCHOR_TIMEOUT_S, mc.ANCHOR_TIMEOUT_S] and mc.ANCHOR_TIMEOUT_S == 30.0


class TestIsAt:
    """Whether a page is ON a route — not under it (#639 option C, live 2026-10-16).

    A prefix test accepted `/project/<id>/character/<eid>` as `/project/<id>`: after an
    import left the page on a character editor, image generation drove the editor's
    prompt box and misreported the account as agent-only (exit 25), and a project
    rename would have typed into the CHARACTER's title field (same `flow-editable-text`).
    """

    _P = "https://flow.google.com/project/p1"

    def test_the_route_itself_with_a_query_is_at_it(self) -> None:
        from gflow_cli.api.transports.migrated_composer import is_at

        assert is_at(self._P + "?pli=1", self._P)
        assert is_at(self._P + "/", self._P)

    def test_a_sub_route_is_not_at_it(self) -> None:
        from gflow_cli.api.transports.migrated_composer import is_at

        assert not is_at(self._P + "/character/e1", self._P)
        assert not is_at(self._P + "/character", self._P)

    def test_another_project_or_host_is_not_at_it(self) -> None:
        from gflow_cli.api.transports.migrated_composer import is_at

        assert not is_at("https://flow.google.com/project/p10", self._P)
        assert not is_at("https://labs.google/project/p1", self._P)
        assert not is_at("", self._P)

    async def test_rename_navigates_away_from_a_character_sub_route(self) -> None:
        page = FakePage(url=f"https://flow.google.com/project/{PID}/character/e1")
        page.on_enter = (_batch(mc.RENAME_PROJECT_RPC), _frame("o8DA4", ["t"]))

        await mc.rename_project(page, PID, "t")  # type: ignore[arg-type]

        assert page.gotos == [f"https://flow.google.com/project/{PID}"]
