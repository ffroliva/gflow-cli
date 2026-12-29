"""MigratedComposer — the flow.google.com (Angular Material) editor driver.

The fake page models exactly what the 2026-09-05 spike measured: a
`.settings-trigger-button`, a `.cdk-overlay-pane` with six `[role='radiogroup']`s
of `[role='radio']` buttons (ligature + label text, `aria-checked`), a model
`button` with an `arrow_drop_down` ligature that opens a `[role='menu']` of
`[role='menuitem']`s, a `textarea` that is NOT clickable, a `[contenteditable]`
composer, and an `arrow_forward` submit button. Locators resolve a fixed set of
CSS shapes — the composer must not grow new ones without a test here.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from playwright.async_api import TimeoutError as RealPlaywrightTimeoutError
from structlog.testing import capture_logs

from gflow_cli.api.image import Aspect as ImageAspect
from gflow_cli.api.image import GenerateImageRequest
from gflow_cli.api.image import Model as ImageModel

# --- a tiny DOM -------------------------------------------------------------
from gflow_cli.api.transports import (
    _mc_agent_mode,
    _mc_common,
    _mc_direct_command,
    _mc_settings_pane,
    _mc_submit_observe,
    _mc_upload_frame,
    migrated_composer,
)
from gflow_cli.api.transports._mc_common import DIRECT_COMMAND_CHANNEL_FRAGMENT
from gflow_cli.api.transports._mc_common import TOOLBAR_ADD as TOOLBAR_ADD_XPATH
from gflow_cli.api.video import Aspect, GenerateVideoRequest, Mode, VideoModel
from gflow_cli.errors import (
    EXIT_CODE_MAP,
    ConfigurationError,
    CreditCapExceededError,
    FlowHostMigratedError,
    GFlowError,
    InsufficientCreditsError,
    MediaDownloadError,
    MediaUploadRejectedError,
    ReferenceNotFoundError,
    TransportTimeoutError,
    UiSelectorDriftError,
    WireFormatError,
)


@pytest.fixture(autouse=True)
def _fast_fake_pane_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Collapse fixed settle sleeps against the synchronous in-memory FakePage DOM."""
    monkeypatch.setattr(_mc_settings_pane, "_RADIO_SETTLE_S", 0.0)
    monkeypatch.setattr(_mc_settings_pane, "_SLIDER_SETTLE_S", 0.0)
    monkeypatch.setattr(_mc_settings_pane, "_DROPDOWN_POLL_S", 0.0)
    monkeypatch.setattr(_mc_settings_pane, "_PANE_CLOSE_SETTLE_S", 0.0)
    monkeypatch.setattr(_mc_settings_pane, "_READBACK_POLL_S", 0.005)
    monkeypatch.setattr(_mc_common, "_RESOLUTION_SETTLE_S", 0.0)
    monkeypatch.setattr(_mc_upload_frame, "FRAME_SEARCH_RETRY_PAUSE_S", 0.01)
    monkeypatch.setattr(_mc_agent_mode, "AGENT_ONLY_SETTLE_S", 0.05)


@dataclass
class Radio:
    lig: str
    label: str
    checked: bool = False
    stale: bool = False  # click does not flip aria-checked (scenario 3)

    @property
    def text(self) -> str:
        return f"{self.lig}{self.label}"


@dataclass
class Dom:
    groups: dict[str, list[Radio]]
    models: list[str] = field(default_factory=lambda: ["Omni 1.1 Flash", "Veo 3.1 - Lite"])
    model_label: str = "Omni 1.1 Flash"
    trigger_present: bool = True
    pane_open: bool = False
    credit_label: str = "Generating will use 4 credits"
    menu_open: bool = False
    prompt: str = ""
    submit_clicked: int = 0
    submit_enable_after_reads: int = 0  # Angular flips `disabled` a tick after insert_text (#670)
    menu_lingers: bool = False  # Angular keeps a detached menu pane as the LAST overlay
    # Picking from the model menu closes it logically but leaves its overlay VISIBLE and
    # eating the next Escape — measured 2026-09-05: after a switch one visible overlay
    # remains until a second Escape. This is what made a switched run fail and a repeated
    # one pass.
    menu_overlay_lingering: bool = False
    escapes_ignored: bool = False  # a pane that refuses to close at all
    toast_visible: bool = False  # an unrelated CDK overlay (snackbar/tooltip)
    # Two INDEPENDENT axes, deliberately. Short of credits for the model asked, Flow
    # does not DISABLE the
    # submit control, it REPLACES it: `arrow_forward` disappears and a
    # `.prompt-warning-button` carrying aria-label='Insufficient credits warning' takes
    # its place. Measured by A/B on 2026-09-07
    # (scripts/dev/spike_migrated_submit_anchor.py): same probe, same host, same code,
    # ~60 s apart -- the short account had arrow_forward ABSENT and the warning PRESENT;
    # funded account the mirror image.
    #
    # Kept as two fields so a missing anchor with NO warning is still expressible. That
    # combination is real selector drift, and a guard that cannot tell the two apart
    # would trade a false "file a frontend bug" for a false "top up your account".
    submit_anchor_present: bool = True
    credits_warning_present: bool = False
    credits_warning_visible: bool = True  # #745: mounted but hidden is not a warning
    # The project grid's image tiles, one list per read; the last one repeats (#1075).
    grid_reads: list[list[dict[str, str]]] = field(default_factory=lambda: [[]])
    # Google's `glue` consent bar. Default False because that is the ordinary page —
    # it appears only when Google re-prompts, which is exactly why it went unnoticed
    # until it covered the settings trigger and the submit button on 2026-09-11.
    cookie_bar_visible: bool = False
    #: The notice-only variant (measured under `hl=vi`, 2026-10-10): `OK, got it` and
    #: no reject button at all.
    cookie_bar_notice_only: bool = False
    events: list[str] = field(default_factory=list)
    # --- i2v: the toolbar upload path and the Frames picker (2026-09-05 frames spike) ---
    add_button_present: bool = True  # the toolbar `+` outside flow-prompt-box
    add_menu_open: bool = False
    upload_item_present: bool = True  # `[role=menuitem]` with the `upload` ligature
    chooser_opens: bool = True  # clicking the upload item fires `filechooser`
    chooser_pending: bool = False
    chosen_files: list[str] = field(default_factory=list)
    # "ok" → 200 frame `[media_id, project_id, …]`; "none" → the app never answers;
    # "no_id" → 200 carrying no UUID; "project_first" → 200 whose first UUID is the
    # project id (a reply-shape change); an int → that HTTP status with an empty body
    maseq_reply: Any = "ok"
    picker_open: bool = False
    picker_options: list[str] = field(
        default_factory=lambda: ["01-pre-submit.png", "Blue sphere on table"]
    )
    picker_query: str = ""
    picker_searches: int = 0
    # A fresh upload is indexed server-side: the picker listed it only on a later search
    # on a project with 30+ assets (denon82, 2026-09-05). 0 = listed at once.
    picker_lists_after_searches: int = 0
    picked: list[str] = field(default_factory=list)
    chip_binds: bool = True  # the option click flips the next empty chip to a bound one
    #: How many of the two Frames chips (Start, End) are bound. The End path needs a
    #: fake that can hold TWO, because `attach_end_frame` asserts `expect_bound_chips=2`
    #: — a one-bool fake made that assertion unmodellable and left the End path at zero
    #: coverage.
    bound_chip_count: int = 0
    #: #792: a cohort whose picker does NOT commit on the option click — it stays open
    #: until its own "Add to prompt" confirm is clicked. The fake used to close the
    #: picker unconditionally on an option click, so the commit assertion tested the
    #: fake and this whole cohort was unmodellable.
    picker_needs_confirm: bool = False

    @property
    def chip_bound(self) -> bool:
        """At least one chip bound — the Start-path predicate every existing
        assertion was written against."""
        return self.bound_chip_count > 0

    #: ...and one where the picker neither commits nor offers a confirm to click.
    picker_has_confirm: bool = True
    #: ...and one where the confirm is there, takes the click, and STILL does not commit.
    #: That third branch produces the detail string docs/MCP.md 6.2 tells operators to
    #: triage on, so it has to be reachable here or nothing has ever produced it.
    picker_confirm_commits: bool = True
    confirm_clicks: int = 0
    chosen_payloads: list[dict[str, Any]] = field(default_factory=list)
    #: False = Flow accepted the upload but the library never lists it.
    picker_lists_upload: bool = True
    dialog_present: bool = False  # a `[role=dialog]` (the changelog modal) on load
    dialog_hidden: bool = False  # ...a working surface carrying the role, not shown
    consent_present: bool = False  # Flow's own consent element already open on load
    #: #719: the one-time upload-terms modal. It appears only once the file has been
    #: handed over, and Flow sends NOTHING until a human accepts it — so this both
    #: raises a dialog and withholds the reply, which is the whole shape of the bug.
    consent_dialog_on_upload: bool = False
    #: The page dies once the file is handed over (navigation, crash, context
    #: teardown) — the likeliest reason a reply never comes, and the state in which
    #: the post-timeout dialog probe would itself raise.
    page_dies_on_upload: bool = False
    dialog_probe_raises: bool = False
    dialog_closed: int = 0
    # --- #749: Flow's agent mode ------------------------------------------------------
    # Pressed, the chip leaves `.settings-trigger-button` in the DOM under a bare `hidden`
    # — present to `count()`, never visible. The knobs below are the states the driver has
    # to tell apart; `migrated_composer.AGENT_MODE_CHIP` carries the selector rationale
    # and points at the spike that measured all of this.
    agent_mode: bool = False
    #: The chip is not in the DOM at all. With the trigger still present-but-hidden this
    #: is #799's agent-only cohort — no classic arm to return to, so nothing to click and
    #: nothing to promise; the driver names the cohort (exit 25) instead of calling it
    #: drift. With the trigger GONE too it stays ordinary drift, a renamed selector.
    agent_chip_present: bool = True
    # A chip that will not toggle off. NOT observed on either of our accounts — kept
    # because the reporter's might pin the mode, and a fix that cannot say "I tried and
    # the trigger stayed hidden" would report that as ordinary selector drift again.
    agent_chip_sticks: bool = False
    agent_chip_clicks: int = 0
    #: The unmeasured cohort: agent mode on, and the trigger left VISIBLE anyway. Every
    #: account seen so far hides it, but nothing downstream would notice if one did not —
    #: `send_prompt` would type into the agent composer and the run would be wasted.
    agent_mode_hides_trigger: bool = True
    # A page that cannot answer the probe (closed / detached). The index is which probe
    # stops answering, because the driver reads the chip more than once and the reads are
    # not interchangeable: 0 = never answers, so no claim of agent mode may be made at
    # all; 1 = answers, is clicked, and then goes dark before the read-back — where the
    # unsafe claim is the OPPOSITE one, "the mode is off, so file a drift bug".
    agent_chip_probe_raises_from: int | None = None
    agent_chip_probes: int = 0
    agent_chip_click_raises: bool = False
    agent_panel_expanded: bool = False
    # --- #1374 / #1384: the agent panel (2026-11-19 and 2026-11-20 spikes) --------------
    #: Measured on both builds: while the panel is open the toggle is NOT in the DOM, and
    #: it comes back (still pressed) once the panel's close button is clicked.
    agent_panel_close_raises: bool = False  # the close button is covered or detached
    #: The panel mounts after the gate's first look: invisible on the first read only.
    agent_panel_mounts_late: bool = False
    agent_panel_reads: int = 0
    agent_panel_sticks: bool = False  # the close click lands and the panel stays open
    agent_panel_close_clicks: int = 0
    #: Another page on the same profile turned agent mode off between this page's read
    #: and its click: the click finds no pressed toggle, and the trigger is now visible.
    agent_mode_left_elsewhere: bool = False


def _default_dom() -> Dom:
    return Dom(
        groups={
            "mode": [Radio("image", "Image"), Radio("videocam", "Video", checked=True)],
            "submode": [
                Radio("crop_free", "Frames", checked=True),
                Radio("chrome_extension", "Ingredients"),
            ],
            "aspect": [Radio("crop_16_9", "16:9", checked=True), Radio("crop_9_16", "9:16")],
            "resolution": [Radio("info", "360p"), Radio("", "720p", checked=True)],
            "duration": [
                Radio("", "4s"),
                Radio("", "6s"),
                Radio("", "8s", checked=True),
                Radio("", "10s"),
            ],
            "count": [
                Radio("", "x1", checked=True),
                Radio("", "x2"),
                Radio("", "x3"),
                Radio("", "x4"),
            ],
        }
    )


class FakeLocator:
    def __init__(
        self,
        page: FakePage,
        kind: str,
        items: list[Any],
        *,
        visible: bool | Callable[[], bool] = True,
    ) -> None:
        self.page, self.kind, self.items = page, kind, items
        #: Present in the DOM but not visible — what a bare `hidden` attribute does
        #: (#749: the settings trigger in agent mode). `count()` still sees it; a
        #: `wait_for(state="visible")` must not. Modelling this as absence instead
        #: would hide the exact distinction the bug turns on.
        #:
        #: A CALLABLE here is re-evaluated on every read, because a real Playwright
        #: locator is lazy: it re-queries the DOM each time, so one held across a click
        #: that unhides its target then passes. A bool snapshotted at construction made
        #: the agent-mode recovery look broken when only the fake was.
        self.visible = visible

    @property
    def _visible_now(self) -> bool:
        return bool(self.visible()) if callable(self.visible) else bool(self.visible)

    # --- narrowing --------------------------------------------------------
    @property
    def first(self) -> FakeLocator:
        return FakeLocator(self.page, self.kind, self.items[:1], visible=self.visible)

    @property
    def last(self) -> FakeLocator:
        return FakeLocator(self.page, self.kind, self.items[-1:], visible=self.visible)

    def nth(self, index: int) -> FakeLocator:
        return FakeLocator(
            self.page, self.kind, self.items[index : index + 1], visible=self.visible
        )

    def filter(
        self,
        *,
        has: FakeLocator | None = None,
        has_not: FakeLocator | None = None,
        has_text: Any = None,
    ) -> FakeLocator:
        items = self.items
        child = has or has_not
        if self.kind == "group" and child is not None and child.kind == "radio":
            items = [
                name
                for name in items
                if any(r in child.items for r in self.page.dom.groups[name]) == (has is not None)
            ]
        elif has is not None and has.kind == "ours":  # overlays we are allowed to dismiss
            items = [i for i in items if i in ("pane", "menu", "lingering-menu")]
        elif has is not None and has.kind == "group":  # pane.filter(has=<radiogroup>)
            items = [i for i in items if i == "pane" and self.page.dom.pane_open]
        elif has is not None and has.kind == "picker_marker":  # OVERLAY.filter(has=<picker>)
            items = [i for i in items if i == "picker"]
        elif has is not None:  # `has=page.locator("mat-icon").filter(has_text=re)` → ligature match
            pat = has.page._pending_lig
            items = [
                r for r in items if isinstance(r, Radio) and pat is not None and pat.search(r.lig)
            ]
        if has_text is not None:
            pat = has_text if hasattr(has_text, "search") else re.compile(re.escape(str(has_text)))
            items = [i for i in items if pat.search(i.text if isinstance(i, Radio) else str(i))]
        return FakeLocator(self.page, self.kind, items, visible=self.visible)

    def locator(self, css: str) -> FakeLocator:
        return self.page.locator(css, scope=self)

    # --- reads --------------------------------------------------------------
    async def count(self) -> int:
        if self.kind == "dialog" and self.page.dom.dialog_probe_raises:
            raise PlaywrightTimeoutError("count: Target page, context or browser has been closed")
        if self.kind in {"agent_chip", "agent_chip_any"}:
            dom = self.page.dom
            index, dom.agent_chip_probes = dom.agent_chip_probes, dom.agent_chip_probes + 1
            if dom.agent_chip_probe_raises_from is not None and (
                index >= dom.agent_chip_probe_raises_from
            ):
                raise PlaywrightTimeoutError(
                    "count: Target page, context or browser has been closed"
                )
        return len(self.items)

    async def is_visible(self) -> bool:
        return bool(self.items) and self._visible_now

    async def scroll_into_view_if_needed(self, **_: Any) -> None:
        await asyncio.sleep(0)

    async def bounding_box(self) -> dict[str, float] | None:
        if not self.items:
            return None
        return {"x": 0.0, "y": 0.0, "width": 10.0, "height": 10.0}

    async def is_enabled(self) -> bool:
        if self.kind == "submit":
            dom = self.page.dom
            if dom.submit_enable_after_reads > 0:
                dom.submit_enable_after_reads -= 1
                return False
            return bool(dom.prompt)
        return bool(self.items)

    async def get_attribute(self, name: str) -> str | None:
        if name == "aria-checked" and self.items and isinstance(self.items[0], Radio):
            return "true" if self.items[0].checked else "false"
        if name == "aria-pressed" and self.kind == "agent_toggle":
            return "true" if self.page.dom.agent_mode else "false"
        return None

    async def text_content(self) -> str | None:
        return str(self.items[0]) if self.items else None

    async def inner_text(self, **_: Any) -> str:
        if self.kind == "credit_cost":
            if not self.items:
                raise RealPlaywrightTimeoutError("waiting for credit_cost")
            return self.page.dom.credit_label
        return await self.text_content() or ""

    async def all_text_contents(self) -> list[str]:
        return [str(i) for i in self.items]

    async def wait_for(self, *, state: str = "visible", timeout: float = 0) -> None:
        await asyncio.sleep(0)
        present = bool(self.items) and self._visible_now
        if (state == "hidden") == present:
            msg = f"waiting for {self.kind} to be {state}"
            # The REAL Playwright class, deliberately — see `PlaywrightTimeoutError`
            # below. Production narrows `except` to it where a timeout means something
            # different from a dead page (#792's grace wait does exactly that), and the
            # stand-in would sail straight past those handlers, testing nothing.
            raise RealPlaywrightTimeoutError(msg)

    # --- actions ------------------------------------------------------------
    async def click(self, **_: Any) -> None:
        if not self.items:
            raise PlaywrightTimeoutError(f"click: no {self.kind}")
        dom = self.page.dom
        target = self.items[0]
        if self.kind == "trigger":
            if dom.cookie_bar_visible:
                # The real bar wins elementFromPoint over this control, so a driver that
                # clicks without clearing it first gets Playwright's actionability
                # timeout — the 2026-09-11 failure, reproduced here rather than assumed.
                raise PlaywrightTimeoutError(
                    "Locator.click: Timeout 5000ms exceeded. waiting for element to "
                    "receive pointer events (the consent bar is covering it)"
                )
            dom.pane_open = not dom.pane_open
        elif self.kind == "cookie_reject":
            dom.cookie_bar_visible = False
            dom.events.append("cookie_bar_rejected")
        elif self.kind == "cookie_accept":
            dom.cookie_bar_visible = False
            dom.events.append("cookie_bar_accepted")
        elif self.kind == "agent_panel_close":
            dom.agent_panel_close_clicks += 1
            if dom.agent_panel_close_raises:
                raise PlaywrightTimeoutError("click: element is covered by another element")
            if not dom.agent_panel_sticks:
                dom.agent_panel_expanded = False
        elif self.kind == "agent_toggle":
            dom.agent_mode = not dom.agent_mode
        elif self.kind == "radio":
            if not target.stale:
                group = next(g for g in dom.groups.values() if target in g)
                for r in group:
                    r.checked = r is target
        elif self.kind == "model_button":
            dom.menu_open = True
        elif self.kind == "menuitem":
            dom.model_label = str(target)
            dom.menu_open = False
            dom.menu_overlay_lingering = True
        elif self.kind == "textarea":
            raise PlaywrightTimeoutError("Locator.click: Timeout 4000ms exceeded (textarea)")
        elif self.kind == "composer":
            if dom.pane_open or dom.menu_open or dom.menu_overlay_lingering:
                raise PlaywrightTimeoutError(
                    "Locator.click: Timeout 5000ms exceeded. waiting for element to be "
                    "visible, enabled and stable (an overlay is covering it)"
                )
            dom.events.append("composer_focused")
        elif self.kind == "submit":
            dom.submit_clicked += 1
            self.page._fire_submit()
        elif self.kind == "toolbar_add":
            dom.add_menu_open = True
            dom.events.append("add_menu_opened")
        elif self.kind == "upload_item":
            dom.add_menu_open = False
            dom.chooser_pending = dom.chooser_opens
        elif self.kind == "empty_chip":
            dom.picker_open = True
            dom.picker_query = ""
        elif self.kind == "picker_search":
            dom.events.append("picker_search_focused")
        elif self.kind == "picker_option":
            dom.picked.append(str(target))
            if dom.picker_needs_confirm:
                return  # the pick landed; the picker stays up awaiting its confirm
            dom.picker_open = False
            if dom.chip_binds:
                dom.bound_chip_count += 1
        elif self.kind == "picker_confirm":
            dom.confirm_clicks += 1
            if not dom.picker_confirm_commits:
                return  # clicked, and the picker still will not go away
            dom.picker_open = False
            if dom.chip_binds:
                dom.bound_chip_count += 1
        elif self.kind == "dialog_close":
            dom.dialog_present = False
            dom.dialog_closed += 1
        elif self.kind == "agent_chip":
            dom.agent_chip_clicks += 1
            if dom.agent_mode_left_elsewhere:
                dom.agent_mode = False  # the other page's click won; ours finds nothing
                raise PlaywrightTimeoutError("click: waiting for locator to be visible")
            if dom.agent_chip_click_raises:
                raise PlaywrightTimeoutError("click: element is not stable")
            if not dom.agent_chip_sticks:
                dom.agent_mode = False


class PlaywrightTimeoutError(Exception):
    """A stand-in, NOT ``playwright.async_api.TimeoutError`` — and that matters now.

    Since #776, ``MigratedComposer._click`` catches the *real* Playwright class to
    convert a click timeout into ``UiSelectorDriftError``. Raising this one from a fake
    locator therefore does **not** match that ``except``, so the post-mortem never runs
    and the test silently exercises nothing. If you are writing a click-timeout
    regression test, import the real class — see
    ``tests/api/transports/test_click_attribution.py``.
    """


class FakeFileChooser:
    def __init__(self, page: FakePage) -> None:
        self.page = page

    async def set_files(self, files: Any) -> None:
        dom = self.page.dom
        # Since #792 the driver hands over a FilePayload — {name, mimeType, buffer} —
        # because the DISPLAY NAME is what both attach paths look the upload up by, and
        # choosing it needs no copy on disk. Record the name Flow would list it under.
        if isinstance(files, dict):
            dom.chosen_files.append(str(files["name"]))
            dom.chosen_payloads.append(dict(files))
        else:
            dom.chosen_files.append(str(files))
        if dom.consent_dialog_on_upload:
            dom.dialog_present = True
            return  # ...and no upload request is ever made
        if dom.page_dies_on_upload:
            dom.dialog_probe_raises = True
            return
        reply = dom.maseq_reply
        if reply == "none":
            return
        # Everything past here means the upload actually left the page.
        self.page._fire_request(_batch_url("maseQ"))
        # Flow lists the upload in the library under the DISPLAY NAME it was given,
        # newest first — and only once it really was uploaded. Listing it above, before
        # the consent / dead-page / no-reply branches, would be the same fake-vs-Flow
        # divergence this whole PR exists to remove.
        if dom.picker_lists_upload:
            dom.picker_options.insert(0, dom.chosen_files[-1])
        if reply == "sent_no_reply":
            return
        payloads: dict[str, list[Any]] = {
            "ok": [MEDIA_UP, PROJ_UUID, "44444444-4444-4444-8444-444444444444", "CAE"],
            "no_id": ["CAE", 1],
            "project_first": [PROJ_UUID, MEDIA_UP, "CAE"],
        }
        if str(reply).startswith("declined"):  # Flow's refusal, measured 2026-10-20 (#755)
            refusal = [["wrb.fr", "maseQ", None, None, None, _refusal_status(reply), "generic"]]
            text = ")]}'\n\n10\n" + json.dumps(refusal) + "\n"
            self.page._fire_response(FakeResponse(_batch_url("maseQ"), text, 200))
            return
        status = 200 if reply in payloads else int(reply)
        text = _frame("maseQ", payloads[str(reply)]) if status == 200 else ""
        self.page._fire_response(FakeResponse(_batch_url("maseQ"), text, status))


def _refusal_status(reply: object) -> list[Any]:
    """``declined``: gRPC 3; ``declined:8``: another code; ``declined:none``: no code;
    ``declined:unusual``: Flow's bot-check refusal, in the shape a refused submit carries;
    ``declined:safety``: a content-safety reason on INVALID_ARGUMENT."""
    arg = str(reply).partition(":")[2] or "3"
    if arg == "safety":
        info = [["type.googleapis.com/google.rpc.ErrorInfo", ["PUBLIC_ERROR_UNSAFE_CONTENT"]]]
        return [3, None, info]
    if arg.startswith("unusual"):  # "unusual3": the same reason on an INVALID_ARGUMENT code
        info = [["type.googleapis.com/google.rpc.ErrorInfo", ["PUBLIC_ERROR_UNUSUAL_ACTIVITY"]]]
        return [int(arg[len("unusual") :] or 7), None, info]
    return [None if arg == "none" else int(arg)]


class FakeChooserContext:
    """`async with page.expect_file_chooser() as fc: … ; await fc.value`."""

    def __init__(self, page: FakePage) -> None:
        self.page = page
        self._value: asyncio.Future[FakeFileChooser] = asyncio.get_event_loop().create_future()

    async def __aenter__(self) -> FakeChooserContext:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        dom = self.page.dom
        if exc[0] is not None:
            return
        if dom.chooser_pending:
            dom.chooser_pending = False
            self._value.set_result(FakeFileChooser(self.page))
            return
        raise PlaywrightTimeoutError('Timeout while waiting for event "filechooser"')

    @property
    def value(self) -> asyncio.Future[FakeFileChooser]:
        return self._value


class FakeRequest:
    def __init__(self, url: str, post_data: str | None) -> None:
        self.url, self.post_data = url, post_data


class FakeKeyboard:
    def __init__(self, page: FakePage) -> None:
        self.page = page

    async def press(self, key: str) -> None:
        if key == "Escape":
            dom = self.page.dom
            if dom.escapes_ignored:
                return
            # One overlay per press, top of the stack first.
            if dom.menu_overlay_lingering:
                dom.menu_overlay_lingering = False
            elif dom.menu_open:
                dom.menu_open = False
            else:
                dom.pane_open = False

    async def type(self, text: str, **_: Any) -> None:
        self.page.dom.prompt += text

    async def insert_text(self, text: str) -> None:
        dom = self.page.dom
        if dom.picker_open:
            dom.picker_query += text
            dom.picker_searches += 1
        else:
            dom.prompt += text


#: A scripted reply text that makes ``FakeResponse.text()`` fail the way Chrome does when
#: it has dropped the body (#1009, #1010).
LOST_BODY = "<lost body>"


class FakeResponse:
    def __init__(self, url: str, text: str, status: int = 200) -> None:
        self.url, self._text, self.status = url, text, status
        self.request: Any = None

    async def text(self) -> str:
        if self._text == LOST_BODY:
            from playwright.async_api import Error as PlaywrightError

            raise PlaywrightError(
                "Response.text: Protocol error (Network.getResponseBody): "
                "No data found for resource with given identifier"
            )
        return self._text


class _NoSecondTab:
    async def new_page(self) -> Any:
        from playwright.async_api import Error as PlaywrightError

        raise PlaywrightError("this fake page opens no second tab")


class FakePage:
    """Resolves the fixed set of CSS the composer is allowed to use."""

    def __init__(
        self, dom: Dom | None = None, *, url: str = "https://flow.google.com/project/p1"
    ) -> None:
        self.dom = dom or _default_dom()
        self.url = url
        self.keyboard = FakeKeyboard(self)
        self.gotos: list[str] = []
        self.selector_calls: list[str] = []
        self._handlers: dict[str, list[Any]] = {"response": [], "request": [], "close": []}
        self._pending_lig: re.Pattern[str] | None = None
        # (url, text) or (url, text, http_status) — the status defaults to 200, so an
        # existing 2-tuple keeps working and a non-200 reply is expressible.
        self.scripted_responses: list[tuple[str, ...]] = []  # fired on submit click
        self.scripted_request: tuple[str | None, str] | None = (
            None  # (rpcid, body); None = bare URL
        )
        # No second tab unless a test supplies one: the listing read fails closed on a
        # Playwright error, as it does when the browser refuses a new page.
        self.context: Any = _NoSecondTab()

    async def goto(self, url: str, **_: Any) -> None:
        self.gotos.append(url)
        self.url = url

    def on(self, event: str, handler: Any) -> None:
        self._handlers[event].append(handler)

    def remove_listener(self, event: str, handler: Any) -> None:
        # By equality, as Playwright does: a bound method is a new object on every access.
        self._handlers[event] = [h for h in self._handlers[event] if h != handler]

    async def route(self, _url: Any, _handler: Any) -> None:
        # Route guards (#913 image, #1178 video) are installed here; this double fires
        # requests through the listeners only, so the observer path these tests pin still
        # runs. `RoutingPage` below drives the video guard; the image guard is covered in
        # test_migrated_existing_refs.py.
        return None

    async def unroute(self, _url: Any, _handler: Any) -> None:
        return None

    def listeners(self, event: str) -> list[Any]:
        return list(self._handlers[event])

    def _fire_request(self, url: str) -> None:
        for h in list(self._handlers["request"]):
            asyncio.get_event_loop().create_task(_maybe_await(h(FakeRequest(url, ""))))

    def _fire_response(self, response: FakeResponse) -> None:
        for h in list(self._handlers["response"]):
            asyncio.get_event_loop().create_task(_maybe_await(h(response)))

    def _fire_submit(self) -> None:
        request = None
        if self.scripted_request is not None:
            rpcid, body = self.scripted_request
            # None rpcid: the real nprQif shape — no rpcids query param at all.
            url = _batch_url(rpcid) if rpcid is not None else _batch_bare_url()
            request = FakeRequest(url, body)
            for h in list(self._handlers["request"]):
                asyncio.get_event_loop().create_task(_maybe_await(h(request)))
        for scripted in self.scripted_responses:
            url, text, *rest = scripted
            response = FakeResponse(url, text, *rest)
            # Playwright hands back the same Request object a response answers.
            response.request = request if request is not None and request.url == url else None
            self._fire_response(response)

    def expect_file_chooser(self, **_: Any) -> FakeChooserContext:
        return FakeChooserContext(self)

    async def evaluate(self, expression: str, argument: Any = None) -> Any:
        if "elementFromPoint" in expression:
            return {"target": True, "top": None}
        if "flow-image-tile" in expression:
            reads = self.dom.grid_reads
            return reads.pop(0) if len(reads) > 1 else reads[0]
        if "naturalWidth" in expression:
            return [1376, 768]
        return {}

    def locator(self, css: str, *, scope: FakeLocator | None = None) -> FakeLocator:
        dom = self.dom
        self.selector_calls.append(css)
        if css == "flow-credit-cost-label.settings-credit-cost":
            return FakeLocator(self, "credit_cost", ["quote"] if dom.pane_open else [])
        if css == ".cdk-overlay-pane flow-prompt-box-settings":
            return FakeLocator(self, "settings_pane", ["pane"] if dom.pane_open else [])
        if css == ".settings-trigger-button":
            # In agent mode it is still THERE (count 1) — just `hidden`. The reporter
            # counted 57 locator matches on an element that never became visible.
            return FakeLocator(
                self,
                "trigger",
                ["trigger"] if dom.trigger_present else [],
                visible=lambda: not (dom.agent_mode and dom.agent_mode_hides_trigger),
            )
        under_panel = dom.agent_panel_expanded
        if css == migrated_composer.AGENT_MODE_CHIP:
            pressed = dom.agent_mode and dom.agent_chip_present and not under_panel
            return FakeLocator(self, "agent_chip", ["chip"] if pressed else [])
        if css == migrated_composer.AGENT_MODE_CHIP_ANY:
            # Presence alone, independent of `agent_mode` — that is the whole point of
            # the second selector: #799's cohort renders no chip in any state.
            present = dom.agent_chip_present and not under_panel
            return FakeLocator(self, "agent_chip_any", ["chip"] if present else [])
        if css == migrated_composer.AGENT_ONLY_ANCHOR:
            # The agent composer's own settings button: rendered on the agent panel.
            return FakeLocator(self, "agent_settings", ["tune"] if dom.agent_mode else [])
        if css == TOOLBAR_ADD_XPATH:
            return FakeLocator(self, "toolbar_add", ["add"] if dom.add_button_present else [])
        if css == ".cdk-overlay-pane [role='menuitem']:has(mat-icon:text-is('upload'))":
            present = dom.add_menu_open and dom.upload_item_present
            return FakeLocator(self, "upload_item", ["upload"] if present else [])
        if css == "flow-prompt-box button.empty-chip":
            chips = ["Start", "End"][dom.bound_chip_count :]
            return FakeLocator(self, "empty_chip", chips)
        if css == "flow-prompt-box button.chip-container:has(img)":
            return FakeLocator(self, "bound_chip", ["Start", "End"][: dom.bound_chip_count])
        if css == "flow-add-menu-popover-content":
            return FakeLocator(self, "picker_marker", ["picker"])
        if css == "input[type='text']":
            inside = scope is not None and scope.items == ["picker"]
            return FakeLocator(self, "picker_search", ["search"] if inside else [])
        if css == "button.asset-item[role='option']":
            inside = scope is not None and scope.items == ["picker"]
            q = dom.picker_query.casefold()
            indexed = dom.picker_searches > dom.picker_lists_after_searches
            opts = [o for o in dom.picker_options if q in o.casefold()] if inside else []
            return FakeLocator(self, "picker_option", opts if indexed else [])
        if css == "button.detail-add-to-prompt-btn":
            live = dom.picker_open and dom.picker_has_confirm
            return FakeLocator(self, "picker_confirm", ["confirm"] if live else [])
        if css == "[role='dialog']":
            return FakeLocator(self, "dialog", ["dialog"] if dom.dialog_present else [])
        if css == "[role='dialog']:visible":  # a hidden working surface is not counted
            shown = dom.dialog_present and not dom.dialog_hidden
            return FakeLocator(self, "dialog", ["dialog"] if shown else [])
        if css == "[role='dialog'] button:has(mat-icon:text-is('close'))":
            return FakeLocator(self, "dialog_close", ["close"] if dom.dialog_present else [])
        if css in (".cdk-overlay-pane", ".cdk-overlay-pane:visible"):
            panes = (["pane"] if dom.pane_open else []) + (["menu"] if dom.menu_open else [])
            if dom.menu_overlay_lingering:
                panes.append("lingering-menu")
            if dom.toast_visible:
                panes.append("toast")
            if dom.picker_open:
                panes.append("picker")
            if css.endswith(":visible"):
                # The detached menu pane is in the DOM but NOT visible — which is exactly
                # why the old `OVERLAY.first` read-back stayed silent.
                return FakeLocator(self, "pane", panes)
            if dom.menu_lingers and dom.pane_open and not dom.menu_open:
                panes.append("stale-menu")  # what `.last` sees after a model switch
            return FakeLocator(self, "pane", panes)
        if css == "[role='radiogroup']":
            if scope is not None and scope.items and scope.items[0] != "pane":
                return FakeLocator(self, "group", [])  # a menu pane has no option groups
            return FakeLocator(self, "group", list(dom.groups) if dom.pane_open else [])
        if css == _mc_common.IMAGE_ASPECT_MENU_TRIGGER:
            return FakeLocator(self, "aspect-trigger", [])  # the radio variant (#1772)
        if css == "[role='radio']":
            if scope is not None and scope.kind == "group":
                return FakeLocator(self, "radio", [r for g in scope.items for r in dom.groups[g]])
            if scope is not None and scope.items and scope.items[0] != "pane":
                return FakeLocator(self, "radio", [])
            radios = [r for g in dom.groups.values() for r in g] if dom.pane_open else []
            return FakeLocator(self, "radio", radios)
        if css == "mat-icon":
            # the composer builds `page.locator("mat-icon").filter(has_text=re)` and passes
            # it as `has=`; remember the regex so the parent filter can apply it
            loc = FakeLocator(self, "icon", [])
            orig = loc.filter

            def _filter(*, has: Any = None, has_text: Any = None) -> FakeLocator:
                self._pending_lig = has_text
                return orig(has=has, has_text=None)

            loc.filter = _filter  # type: ignore[method-assign]
            return loc
        if css in ("button", f"button:not({_mc_common.IMAGE_ASPECT_MENU_TRIGGER})"):
            # only ever narrowed by a ligature: arrow_drop_down (model) or arrow_forward (submit);
            # this pane has no aspect dropdown, so the picker's exclusion changes nothing (#1772)
            return _ButtonLocator(self)
        if css == "[role='radiogroup'], [role='menuitem'], [role='menuitemradio']":
            # `_close_pane` narrows to overlays that are OURS — the settings pane and the
            # model menu — so a snackbar or tooltip in the same CDK container is left
            # alone. Marker locator; the pane filter below decides per overlay.
            return FakeLocator(self, "ours", ["ours"])
        if css == "[role='menuitem']":
            return FakeLocator(self, "menuitem", list(dom.models) if dom.menu_open else [])
        if css == "textarea":
            return FakeLocator(self, "textarea", ["textarea"])
        if css == "[contenteditable='true']":
            return FakeLocator(self, "composer", ["composer"])
        if css == migrated_composer.CREDITS_WARNING:
            hits = ["warning"] if dom.credits_warning_present else []
            return FakeLocator(
                self, "credits_warning", hits, visible=lambda: dom.credits_warning_visible
            )
        if css == migrated_composer.COOKIE_BAR:
            # Always in the DOM, visibility read LAZILY: the driver holds this locator
            # across the dismiss click and then waits for it to go hidden, so a bool
            # snapshotted here would make a working dismissal look stuck.
            return FakeLocator(self, "cookie_bar", ["bar"], visible=lambda: dom.cookie_bar_visible)
        if css == migrated_composer.COOKIE_BAR_REJECT:
            up = dom.cookie_bar_visible and not dom.cookie_bar_notice_only
            return FakeLocator(self, "cookie_reject", ["reject"] if up else [])
        if css == migrated_composer.COOKIE_BAR_ACCEPT:
            return FakeLocator(self, "cookie_accept", ["accept"] if dom.cookie_bar_visible else [])
        if css == migrated_composer.AGENT_PANEL:

            def _panel_visible() -> bool:
                dom.agent_panel_reads += 1
                if dom.agent_panel_mounts_late and dom.agent_panel_reads == 1:
                    return False
                return dom.agent_panel_expanded

            return FakeLocator(self, "agent_panel", ["panel"], visible=_panel_visible)
        if (
            css
            == f"{migrated_composer.AGENT_MODE_CHIP_ANY}, {migrated_composer.AGENT_SETTINGS_TUNE}"
        ):
            # The post-close wait: the toggle, or the 2026-09-15 agent-only composer's `tune`
            # (never the 2026-11-20 gear, which renders beside the toggle, #1387).
            seen = (dom.agent_chip_present and not under_panel) or dom.agent_mode
            return FakeLocator(self, "toggle_or_tune", ["it"] if seen else [])
        if css == migrated_composer.AGENT_PANEL_CLOSE:
            close = [Radio("right_panel_close", "")] if dom.agent_panel_expanded else []
            return FakeLocator(self, "agent_panel_close", close)
        if css == "flow-upload-consent-dialog":
            # The upload-terms element opens here only when a test puts it there on load.
            return FakeLocator(self, "consent", ["consent"] if dom.consent_present else [])
        if css in (
            _mc_direct_command.DIRECT_COMMAND_CHIP,
            _mc_direct_command.DIRECT_COMMAND_ANCHOR,
        ):
            return FakeLocator(self, "direct_command", [])
        raise AssertionError(f"composer used an unmodelled selector: {css!r}")


class _ButtonLocator(FakeLocator):
    def __init__(self, page: FakePage) -> None:
        super().__init__(page, "button", [])

    def filter(self, *, has: FakeLocator | None = None, has_text: Any = None) -> FakeLocator:
        pat = self.page._pending_lig
        lig = pat.pattern if pat is not None else ""
        if "arrow_drop_down" in lig:
            return FakeLocator(
                self.page,
                "model_button",
                [self.page.dom.model_label] if self.page.dom.pane_open else [],
            )
        if "arrow_forward" in lig:
            present = ["submit"] if self.page.dom.submit_anchor_present else []
            return FakeLocator(self.page, "submit", present)
        return FakeLocator(self.page, "button", [])


async def _maybe_await(value: Any) -> None:
    if asyncio.iscoroutine(value):
        await value


# --- fixtures ---------------------------------------------------------------

WF = "11111111-1111-4111-8111-111111111111"
PROJ = "p1"
MEDIA = "33333333-3333-4333-8333-333333333333"
MEDIA_UP = "55555555-5555-4555-8555-555555555555"  # what `maseQ` answers for an upload
END_UP = "99999999-7777-4777-8777-777777777777"  # what `maseQ` answers for the end frame
PROJ_UUID = "66666666-6666-4666-8666-666666666666"  # the project id in the same reply
VIDEO_URL = "https://flow-content.google/v/abc.mp4?Expires=1&KeyName=k&Signature=s"


def _record(status: int, url: str | None = None) -> list[Any]:
    """The captured record layout: DETAILS[10] = poster JPEG URL, MEDIA_INFO[0][8] =
    the mp4 URL (both only once done), DETAILS[13] = mp4 bytes."""
    details: list[Any] = [
        [1, 2],
        "prompt",
        None,
        None,
        None,
        None,
        [None, [["abra_t2v_8s", 1]]],
        None,
        [status],
        1,
    ]
    if url:
        details += ["https://flow-content.google/p/poster.jpg?Signature=p", [], None, 42]
    media_info: list[Any] = [
        [None, 1, None, None, None, None, None, "prompt", url, None, None, None, "abra_t2v_8s"],
        [None, None, [8]],
    ]
    return [
        "11111111-1111-4111-8111-111111111111",
        "22222222-2222-4222-8222-222222222222",
        MEDIA,
        "CAE",
        None,
        details,
        None,
        media_info,
    ]


def _frame(rpcid: str, payload: Any) -> str:
    frame = [["wrb.fr", rpcid, json.dumps(payload), None, None, None, "generic"]]
    return ")]}'\n\n10\n" + json.dumps(frame) + "\n"


def _batch_url(rpcid: str) -> str:
    return (
        f"https://flow.google.com/_/AiSandboxAngularFrontend/data/batchexecute?rpcids={rpcid}&rt=c"
    )


def _batch_bare_url() -> str:
    """A batchexecute URL with no ``rpcids`` query param — the nprQif request shape."""
    return "https://flow.google.com/_/AiSandboxAngularFrontend/data/batchexecute"


def _t2v(**kw: Any) -> GenerateVideoRequest:
    base: dict[str, Any] = {
        "prompt": "a crane",
        "mode": Mode.T2V,
        "aspect": Aspect.LANDSCAPE,
        "duration": 8,
    }
    base.update(kw)
    return GenerateVideoRequest(**base)


# --- settings ---------------------------------------------------------------


async def test_apply_video_settings_selects_each_axis_and_reads_back() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.groups["aspect"][0].checked, page.dom.groups["aspect"][1].checked = False, True
    quoted = await MigratedComposer().apply_video_settings(
        page, _t2v(aspect=Aspect.LANDSCAPE, duration=6, count=2)
    )
    assert page.dom.groups["aspect"][0].checked  # 16:9
    assert page.dom.groups["duration"][1].checked  # 6s
    assert page.dom.groups["count"][1].checked  # x2
    assert quoted is None
    assert not any("flow-credit-cost-label" in selector for selector in page.selector_calls)
    assert not page.dom.pane_open  # closed afterwards


async def test_apply_video_settings_refuses_quote_over_cap_before_closing_pane() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    with pytest.raises(CreditCapExceededError) as caught:
        await MigratedComposer().apply_video_settings(page, _t2v(max_credits=3))
    assert caught.value.quoted == 4
    assert caught.value.max_credits == 3
    assert caught.value.charged == "no"
    assert ".cdk-overlay-pane flow-prompt-box-settings" in page.selector_calls


async def test_apply_video_settings_fails_closed_when_quote_is_unreadable() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage(Dom(groups=_default_dom().groups, credit_label=""))
    with pytest.raises(CreditCapExceededError) as caught:
        await MigratedComposer().apply_video_settings(page, _t2v(max_credits=10))
    assert caught.value.quoted is None
    assert caught.value.max_credits == 10
    assert caught.value.charged == "no"


async def test_refresh_credit_quote_reopens_settings_pane_and_checks_fresh_quote() -> None:
    from gflow_cli.api.transports.migrated_composer import (
        MigratedComposer,
        _refresh_credit_quote,
    )

    page = FakePage()
    composer = MigratedComposer()
    quoted = await composer.apply_video_settings(page, _t2v(max_credits=10))
    assert quoted == 4
    assert not page.dom.pane_open
    assert await _refresh_credit_quote(page, 10, quoted) == 4
    assert not page.dom.pane_open

    for bad_label in ("Generating will use 6 credits", ""):
        page.dom.credit_label = bad_label
        with pytest.raises(CreditCapExceededError):
            await _refresh_credit_quote(page, 10, quoted)
        assert not page.dom.pane_open


@pytest.mark.parametrize("unit", ["s", " giây", " Sek."])
async def test_duration_is_matched_on_its_number_not_the_english_unit(unit: str) -> None:
    """#963: a Vietnamese pane reads `8 giây`, so `_exact("8s")` never matched and every
    `--duration` run stopped at exit 11. The number is the locale-invariant token; a
    sibling `4K`/`480p` radio sharing the leading digit must still not be taken for it."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.groups["resolution"] = [Radio("", "4K"), Radio("", "480p", checked=True)]
    page.dom.groups["duration"] = [
        Radio("", f"4{unit}"),
        Radio("", f"6{unit}"),
        Radio("", f"8{unit}", checked=True),
    ]
    await MigratedComposer().apply_video_settings(page, _t2v(duration=4))
    assert page.dom.groups["duration"][0].checked
    assert not page.dom.groups["resolution"][0].checked  # the 4K decoy was not clicked


@pytest.mark.parametrize(
    ("raw_label", "target_count"),
    [
        ("1-mal", 1),
        ("2-mal", 2),
        ("3-mal", 3),
        ("4-mal", 4),
        ("1x", 1),
        ("2x", 2),
        ("1 vez", 1),
        ("2 veces", 2),
        ("1 fois", 1),
        ("1", 1),
        ("2", 2),
    ],
)
async def test_count_is_matched_on_its_number_not_the_english_prefix(
    raw_label: str, target_count: int
) -> None:
    """#1312: non-English panes render `1-mal` (German) or `1 vez`, so `_exact('x1')` never
    matched and every generation run stopped with UiSelectorDriftError (exit 23).
    The count number (1, 2, 3, 4) is the locale-invariant token; sibling resolution radios
    (4K, 480p) or duration radios (4s, 10s) must not be mistaken for it.
    """
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.groups["resolution"] = [Radio("", "4K"), Radio("", "480p", checked=True)]
    page.dom.groups["duration"] = [Radio("", "4s"), Radio("", "8s", checked=True), Radio("", "10s")]
    page.dom.groups["count"] = [
        Radio("", raw_label, checked=(target_count != 1)),
        Radio("", "x2" if target_count == 1 else "x1", checked=(target_count == 1)),
    ]
    # In video settings:
    await MigratedComposer().apply_video_settings(page, _t2v(count=target_count))
    assert page.dom.groups["count"][0].checked
    assert not page.dom.groups["resolution"][0].checked  # 4K decoy not clicked
    assert not page.dom.groups["duration"][0].checked  # 4s decoy not clicked

    # In image settings:
    page2 = FakePage()
    page2.dom.models = ["🍌 Nano Banana 2", "🍌 Nano Banana 2 Lite", "🍌 Nano Banana Pro"]
    page2.dom.model_label = "🍌 Nano Banana 2 Lite"
    page2.dom.groups["resolution"] = [Radio("", "4K"), Radio("", "480p", checked=True)]
    page2.dom.groups["count"] = [
        Radio("", raw_label, checked=(target_count != 1)),
        Radio("", "x2" if target_count == 1 else "x1", checked=(target_count == 1)),
    ]
    await MigratedComposer().apply_image_settings(
        page2,
        GenerateImageRequest(prompt="test", count=target_count),
    )
    assert page2.dom.groups["count"][0].checked


async def test_apply_video_settings_selects_resolution() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    assert page.dom.groups["resolution"][1].checked  # default 720p

    await MigratedComposer().apply_video_settings(page, _t2v(resolution="360p"))
    assert page.dom.groups["resolution"][0].checked  # 360p
    assert not page.dom.groups["resolution"][1].checked

    await MigratedComposer().apply_video_settings(page, _t2v(resolution="720p"))
    assert page.dom.groups["resolution"][1].checked
    assert not page.dom.groups["resolution"][0].checked


async def test_apply_video_settings_resolution_row_absent_raises() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import ConfigurationError

    page = FakePage()
    del page.dom.groups["resolution"]

    with pytest.raises(ConfigurationError, match="renders no resolution control offering '360p'"):
        await MigratedComposer().apply_video_settings(page, _t2v(resolution="360p"))


async def test_the_consent_bar_is_cleared_on_the_video_path_too() -> None:
    """The bar covers the trigger for BOTH surfaces, so the fix belongs where they meet.

    `_open_pane` is the one place the image and video paths take their first click, which
    is why the dismissal lives there rather than in each caller. The fake refuses the
    trigger click while the bar is up — the 2026-09-11 geometry — so this fails if the
    dismissal is removed or moved above only the image path.
    """
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.cookie_bar_visible = True

    await MigratedComposer().apply_video_settings(page, _t2v())

    assert "cookie_bar_rejected" in page.dom.events, page.dom.events
    assert not page.dom.cookie_bar_visible
    assert not page.dom.pane_open  # opened, bound, and closed again


async def test_a_notice_only_consent_bar_is_acknowledged_when_it_has_no_reject() -> None:
    """Measured 2026-10-10 under `hl=vi` (found by the #963 spike): the bar offers only
    `OK, got it` (`__accept`), so a reject-only dismissal left it over the settings
    trigger and the run died at exit 23 before any setting was read. Reject is still
    preferred wherever the bar offers it — see the test above."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.cookie_bar_visible = page.dom.cookie_bar_notice_only = True

    await MigratedComposer().apply_video_settings(page, _t2v())

    assert "cookie_bar_accepted" in page.dom.events, page.dom.events
    assert not page.dom.cookie_bar_visible


async def test_apply_image_settings_selects_mode_model_aspect_and_count() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.models = ["🍌 Nano Banana 2", "🍌 Nano Banana 2 Lite", "🍌 Nano Banana Pro"]
    page.dom.model_label = "🍌 Nano Banana 2 Lite"
    page.dom.groups["aspect"] = [
        Radio("crop_16_9", "16:9"),
        Radio("crop_landscape", "4:3"),
        Radio("crop_square", "1:1", checked=True),
        Radio("crop_portrait", "3:4"),
        Radio("crop_9_16", "9:16"),
    ]

    await MigratedComposer().apply_image_settings(
        page,
        GenerateImageRequest(
            prompt="a crane",
            model=ImageModel.NARWHAL,
            aspect=ImageAspect.PORTRAIT_THREE_FOUR,
            count=3,
        ),
    )

    assert page.dom.groups["mode"][0].checked
    assert page.dom.model_label == "🍌 Nano Banana 2"
    assert page.dom.groups["aspect"][3].checked
    assert page.dom.groups["count"][2].checked
    assert not page.dom.pane_open


async def test_the_submode_follows_the_reference_not_the_mode_name() -> None:
    """A character reference forces Ingredients even on a t2v request (#723).

    Flow treats an attached character as reference-to-video whatever the caller called
    the mode: the 2026-09-07 route-aborted capture, taken in Ingredients, submitted
    `abra_r2v_8s`. A t2v request that attached a character chip while the composer sat
    under Frames clicked submit and got no reply at all — so this is measured, not a
    tidy-looking guess, and it must not be "simplified" back to `mode is R2V`.
    """
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    assert page.dom.groups["submode"][0].checked  # Frames, the fake's default
    await MigratedComposer().apply_video_settings(
        page, _t2v(reference_entities=("ent-kael",), reference_entity_names=("Kael",))
    )
    assert page.dom.groups["submode"][1].checked  # Ingredients
    assert not page.dom.groups["submode"][0].checked


async def test_a_plain_t2v_still_leaves_the_submode_alone() -> None:
    """The control for the rule above: without a reference nothing touches submode, so
    the forcing cannot silently change every t2v run."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    await MigratedComposer().apply_video_settings(page, _t2v())
    assert page.dom.groups["submode"][0].checked  # untouched


async def test_missing_axis_is_a_configuration_error_naming_it() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    del page.dom.groups["duration"]
    with pytest.raises(ConfigurationError, match="duration"):
        await MigratedComposer().apply_video_settings(page, _t2v(duration=10))


async def test_axis_left_at_default_when_not_requested() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    del page.dom.groups["duration"]  # no control, but nothing requested either
    await MigratedComposer().apply_video_settings(page, _t2v(duration=None))
    assert page.dom.groups["count"][0].checked


def _r2v_request(**kw: Any) -> GenerateVideoRequest:
    base: dict[str, Any] = {
        "prompt": "the presenter holds the product",
        "mode": Mode.R2V,
        "aspect": Aspect.PORTRAIT,
        "reference_images": (Path("a.png"),),
        "duration": None,
    }
    base.update(kw)
    return GenerateVideoRequest(**base)


async def test_r2v_pins_the_base_duration_instead_of_inheriting_the_editors() -> None:
    """Measured 2026-09-06 at $0: at 4s and 6s this host does not refuse a references run,
    it flattens the mention chips to plain prompt text and submits
    `veo_3_1_t2v_lite_4s_low_priority` — a full-price text-to-video clip carrying the file
    NAMES and none of the images. Only 8s submits `veo_3_1_r2v_lite_low_priority`.

    The editor remembers the last duration, so passing none is not "no opinion": it is
    whatever the previous run left. #125's shape, one axis over."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.groups["duration"][2].checked = False  # 8s
    page.dom.groups["duration"][0].checked = True  # the editor remembers 4s
    with capture_logs() as logs:
        await MigratedComposer().apply_video_settings(page, _r2v_request())
    assert page.dom.groups["duration"][2].checked and not page.dom.groups["duration"][0].checked
    assert "migrated.r2v_duration_pinned" in [e["event"] for e in logs]


async def test_r2v_on_a_pane_with_no_duration_row_is_left_alone() -> None:
    """A cohort that renders no duration row already submits the base tier — that is the
    maintainer's account, where r2v has always worked. A missing row is the correct state,
    so the pin must not go through `_select`, whose duration branch raises exit 11."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    del page.dom.groups["duration"]
    with capture_logs() as logs:
        await MigratedComposer().apply_video_settings(page, _r2v_request())
    events = [e["event"] for e in logs]
    assert "migrated.r2v_duration_row_absent" in events
    assert "migrated.r2v_duration_pinned" not in events


async def test_r2v_with_an_explicit_degrading_duration_is_refused_before_submit() -> None:
    """Exit 11 at zero credits beats the post-submit body assertion, which can only name
    the fault after Flow has already been asked to bill it."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    with pytest.raises(ConfigurationError) as exc_info:
        await MigratedComposer().apply_video_settings(page, _r2v_request(duration=4))
    message = str(exc_info.value)
    assert "8s" in message and "silently drops the references" in message
    assert page.dom.groups["duration"][0].checked is False  # nothing was selected


async def test_r2v_at_the_supported_duration_is_allowed_through() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    await MigratedComposer().apply_video_settings(page, _r2v_request(duration=8))
    assert page.dom.groups["duration"][2].checked


async def test_stale_radio_that_never_flips_is_selector_drift_with_host() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.groups["duration"][3].stale = True
    with pytest.raises(UiSelectorDriftError) as exc_info:
        await MigratedComposer().apply_video_settings(page, _t2v(duration=10))
    assert "migrated" in str(exc_info.value) and "10s" in str(exc_info.value)


async def test_model_selected_from_menu_by_product_name() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    await MigratedComposer().apply_video_settings(page, _t2v(model=VideoModel.VEO_3_1_LITE))
    assert page.dom.model_label == "Veo 3.1 - Lite"
    assert not page.dom.menu_open and not page.dom.pane_open


async def test_axes_still_resolve_after_a_model_switch() -> None:
    """$0 run 2026-09-05: with --model, every axis after the menu switch read
    "0 option groups" because a detached menu pane was the last overlay."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.menu_lingers = True
    await MigratedComposer().apply_video_settings(
        page, _t2v(model=VideoModel.VEO_3_1_LITE, aspect=Aspect.PORTRAIT, duration=6)
    )
    assert page.dom.model_label == "Veo 3.1 - Lite"
    assert page.dom.groups["aspect"][1].checked  # 9:16 selected AFTER the switch
    assert page.dom.groups["duration"][1].checked


async def test_model_not_offered_lists_the_menu() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    with pytest.raises(ConfigurationError) as exc_info:
        await MigratedComposer().apply_video_settings(page, _t2v(model=VideoModel.VEO_3_1_QUALITY))
    assert "Veo 3.1 - Lite" in str(exc_info.value)
    assert page.dom.submit_clicked == 0


# --- the lower-priority tier ------------------------------------------------
#
# `veo_3_1_lite_lower_priority` has no captured label — Flow has never rendered the
# entry on any account gflow has driven — so it is matched by the `[Lower Priority]`
# tag alone, exactly as the labs driver has since #539. These fixtures therefore
# describe the menu that tag implies, not one that was measured.

LP_LITE = "Veo 3.1 - Lite [Lower Priority]"


async def test_lower_priority_tier_selects_by_its_tag() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.models = ["Omni 1.1 Flash", "Veo 3.1 - Lite", LP_LITE]
    await MigratedComposer().apply_video_settings(
        page, _t2v(model=VideoModel.VEO_3_1_LITE_LOWER_PRIORITY)
    )
    assert page.dom.model_label == LP_LITE


async def test_plain_lite_never_binds_its_lower_priority_sibling() -> None:
    """`Veo 3.1 - Lite` is a substring of `Veo 3.1 - Lite [Lower Priority]`, so the
    pre-fix `.first` bound whichever Flow listed first — here, the wrong one."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.models = [LP_LITE, "Veo 3.1 - Lite"]  # LP deliberately first
    await MigratedComposer().apply_video_settings(page, _t2v(model=VideoModel.VEO_3_1_LITE))
    assert page.dom.model_label == "Veo 3.1 - Lite"


async def test_lower_priority_button_readback_does_not_pass_for_plain_lite() -> None:
    """The pane already shows the LP tier: `startswith('Veo 3.1 - Lite')` said "already
    selected" and returned without touching the menu, silently keeping it."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.models = ["Veo 3.1 - Lite", LP_LITE]
    page.dom.model_label = LP_LITE
    await MigratedComposer().apply_video_settings(page, _t2v(model=VideoModel.VEO_3_1_LITE))
    assert page.dom.model_label == "Veo 3.1 - Lite"


async def test_a_matching_button_readback_never_opens_the_menu() -> None:
    """Live 2026-09-05: the account's picker was already on the lower-priority tier, so
    the run bound it without touching the menu — and emitted no model event at all,
    which is why `migrated.model_already_selected` now marks the path."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.models = ["Omni 1.1 Flash", "Veo 3.1 - Lite", LP_LITE]
    page.dom.model_label = LP_LITE
    await MigratedComposer().apply_video_settings(
        page, _t2v(model=VideoModel.VEO_3_1_LITE_LOWER_PRIORITY)
    )
    assert page.dom.model_label == LP_LITE
    assert not page.dom.menu_open


async def test_an_ambiguous_menu_refuses_instead_of_guessing() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.models = ["Veo 3.1 - Lite", LP_LITE, "Omni 1.1 Flash [Lower Priority]"]
    with pytest.raises(ConfigurationError) as exc_info:
        await MigratedComposer().apply_video_settings(
            page, _t2v(model=VideoModel.VEO_3_1_LITE_LOWER_PRIORITY)
        )
    message = str(exc_info.value)
    assert "matched 2 entries" in message
    assert LP_LITE in message and "Omni 1.1 Flash [Lower Priority]" in message
    assert page.dom.model_label == "Omni 1.1 Flash"  # untouched
    assert page.dom.submit_clicked == 0


async def test_a_model_switch_leaves_no_overlay_covering_the_composer() -> None:
    """Field report: "switch the model and the run dies; re-run with the same model and
    it works." A switch stacks TWO overlays and each Escape dismisses one, so the single
    Escape `_close_pane` used to press left the settings pane over the composer —
    `send_prompt`'s click then died as a bare Playwright TimeoutError naming
    `[contenteditable='true']`, pointing nowhere near the pane."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    composer = MigratedComposer()
    await composer.apply_video_settings(page, _t2v(model=VideoModel.VEO_3_1_LITE))
    assert page.dom.model_label == "Veo 3.1 - Lite"  # the switch really happened
    assert not page.dom.pane_open and not page.dom.menu_overlay_lingering

    await composer.send_prompt(page, "a man crying")
    assert page.dom.prompt == "a man crying"


async def test_repeating_the_same_model_never_stacks_the_second_overlay() -> None:
    """The other half of the report: a re-run binds at the button read-back, never opens
    the menu, and so passed even while a switch failed."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.model_label = "Veo 3.1 - Lite"
    composer = MigratedComposer()
    await composer.apply_video_settings(page, _t2v(model=VideoModel.VEO_3_1_LITE))
    assert not page.dom.menu_overlay_lingering  # the menu was never opened
    await composer.send_prompt(page, "a man crying")
    assert page.dom.prompt == "a man crying"


async def test_a_pane_that_refuses_to_close_is_named_not_left_to_the_composer() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.escapes_ignored = True
    with pytest.raises(UiSelectorDriftError) as exc_info:
        await MigratedComposer().apply_video_settings(page, _t2v(model=VideoModel.VEO_3_1_LITE))
    message = str(exc_info.value)
    assert "still visible" in message and "migrated" in message
    assert page.dom.submit_clicked == 0


async def test_a_stuck_pane_never_masks_the_error_already_travelling() -> None:
    """Review D1: `_close_pane` in a bare `finally` replaced the caller's error. A model
    Flow does not offer raises ConfigurationError (exit 11) naming what IS offered; a
    pane that then refuses to close turned that into UiSelectorDriftError (exit 23) and
    the list was gone."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.escapes_ignored = True  # the pane will not close
    with pytest.raises(ConfigurationError) as exc_info:
        await MigratedComposer().apply_video_settings(page, _t2v(model=VideoModel.VEO_3_1_QUALITY))
    message = str(exc_info.value)
    assert "Veo 3.1 - Lite" in message  # the offered-models list survived
    assert "still visible" not in message


async def test_an_unrelated_overlay_is_not_ours_to_dismiss() -> None:
    """Review D2: `.cdk-overlay-pane` is generic CDK — Flow mounts snackbars and tooltips
    in the same container. One visible at the wrong moment must not burn the escapes and
    abort a run that was fine."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.toast_visible = True
    composer = MigratedComposer()
    await composer.apply_video_settings(page, _t2v(model=VideoModel.VEO_3_1_LITE))
    assert page.dom.toast_visible  # left alone, not escaped at
    assert not page.dom.pane_open and not page.dom.menu_overlay_lingering
    await composer.send_prompt(page, "a man crying")
    assert page.dom.prompt == "a man crying"


def test_pane_close_escapes_matches_the_measured_stack_depth() -> None:
    """Review D14: the constant is evidence, not headroom — a switch stacks exactly two
    overlays (the menu, then the pane) and each Escape dismisses one."""
    from gflow_cli.api.transports.migrated_composer import PANE_CLOSE_ESCAPES

    assert PANE_CLOSE_ESCAPES == 2


def test_matcher_excludes_the_lower_priority_suffix_by_default() -> None:
    from gflow_cli.api.transports.migrated_composer import (
        VIDEO_MODEL_MENU_MATCHERS,
        ModelMenuMatcher,
    )

    lite = VIDEO_MODEL_MENU_MATCHERS[VideoModel.VEO_3_1_LITE]
    assert lite.matches("Veo 3.1 - Lite")
    assert not lite.matches(LP_LITE)

    lp = VIDEO_MODEL_MENU_MATCHERS[VideoModel.VEO_3_1_LITE_LOWER_PRIORITY]
    assert lp.matches(LP_LITE)
    assert not lp.matches("Veo 3.1 - Lite")

    # Flow's ligature prefix and casing must not decide the match.
    assert ModelMenuMatcher("Veo 3.1 - Lite").matches("volume_up veo 3.1 - lite")
    assert lp.matches("volume_up Veo 3.1 - Lite [LOWER PRIORITY]")


# --- prompt + submit --------------------------------------------------------


async def test_prompt_goes_into_the_contenteditable_not_the_textarea() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    await MigratedComposer().send_prompt(page, "a crane")
    assert page.dom.prompt == "a crane"
    assert "composer_focused" in page.dom.events


async def test_submit_observes_submit_then_poll_then_result() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_responses = [
        (_batch_url("YhhmEf"), _frame("YhhmEf", [None, 881, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("jwpduf"), _frame("jwpduf", [None, 881, [[_record(2)]]])),
        (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
    ]
    started: list[Any] = []
    rec = await MigratedComposer().submit_and_observe(
        page,
        poll_timeout_s=2.0,
        on_started=started.append,
        project_id=PROJ,
    )
    assert rec.is_done and rec.video_url == VIDEO_URL and rec.media_id == MEDIA
    assert (
        started and started[0].media_id == MEDIA and started[0].flow_operation_id == rec.workflow_id
    )
    assert started[0].project_id == PROJ
    # #898: record slot 0 is Flow's workflow id (wire spike 2026-09-05); carry it by name.
    assert started[0].workflow_id == rec.workflow_id
    assert page.dom.submit_clicked == 1


async def test_submit_rpcs_lets_another_surface_reuse_the_observer() -> None:
    """Extend (#882 takeover) submits on fZytfe; the same observer must read it."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "keep going"
    page.scripted_responses = [
        (_batch_url("fZytfe"), _frame("fZytfe", [None, 881, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
    ]
    rec = await MigratedComposer().submit_and_observe(
        page, poll_timeout_s=2.0, on_started=None, project_id=PROJ, submit_rpcs=("fZytfe",)
    )
    assert rec.is_done and rec.media_id == MEDIA


async def test_a_request_check_verdict_fails_the_run_before_any_reply() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "keep going"
    page.scripted_request = ("fZytfe", "f.req=wrong-clip")
    seen: list[tuple[str, str]] = []

    def check(rpcid: str, body: str) -> WireFormatError | None:
        seen.append((rpcid, body))
        return WireFormatError(detail="wrong clip") if "wrong" in body else None

    with pytest.raises(WireFormatError, match="wrong clip"):
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=None,
            project_id=PROJ,
            submit_rpcs=("fZytfe",),
            request_check=check,
        )
    assert seen == [("fZytfe", "f.req=wrong-clip")]


async def test_submit_waits_for_the_button_to_enable_after_insert_text() -> None:
    """#670: the button reads disabled for a tick after the prompt lands; wait, don't raise."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.dom.submit_enable_after_reads = 2
    page.scripted_responses = [
        (_batch_url("YhhmEf"), _frame("YhhmEf", [None, 881, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
    ]
    rec = await MigratedComposer().submit_and_observe(
        page, poll_timeout_s=2.0, on_started=None, project_id=PROJ
    )
    assert rec.is_done and page.dom.submit_clicked == 1
    assert page.dom.submit_enable_after_reads == 0


async def test_submit_still_disabled_after_the_budget_is_selector_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "SUBMIT_ENABLE_BUDGET_S", 0.05)
    monkeypatch.setattr(_mc_submit_observe, "SUBMIT_ENABLE_POLL_S", 0.01)
    page = FakePage()
    page.dom.prompt = ""  # nothing in the composer: the button never enables
    with pytest.raises(UiSelectorDriftError, match="stayed disabled") as info:
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=2.0, on_started=None, project_id=PROJ
        )
    assert page.dom.submit_clicked == 0
    assert info.value.charged == "no"  # #1320: never clicked, so nothing was sent


async def test_a_missing_submit_with_a_credits_warning_is_not_reported_as_drift() -> None:
    """A credit shortfall must not be diagnosed as a moved frontend.

    Measured 2026-09-07 by A/B (`scripts/dev/spike_migrated_submit_anchor.py`): same
    probe, same host, same code, ~60 s apart. The short account rendered NO
    `arrow_forward` and a `prompt-warning-button` with
    ``aria-label='Insufficient credits warning'``; the funded account the mirror image.
    So the anchor's absence tracks the WALLET, not the frontend.

    Reported as `UiSelectorDriftError` this told the user "Google may have updated their
    frontend. Check for a newer gflow-cli release, then file a bug" — a wrong diagnosis
    pointed at a wrong culprit, and one that manufactures frontend-drift reports no code
    change can ever fix.
    """
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.dom.submit_anchor_present = False
    page.dom.credits_warning_present = True

    with pytest.raises(InsufficientCreditsError) as caught:
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=2.0, on_started=None, project_id=PROJ
        )

    assert page.dom.submit_clicked == 0
    assert not isinstance(caught.value, UiSelectorDriftError), (
        "an out-of-credits account must not be reported as selector drift"
    )


async def test_a_missing_submit_with_no_credits_warning_is_still_drift() -> None:
    """The guard must not swallow real drift: no warning button means the anchor really
    is gone, and that IS a frontend change worth reporting."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.dom.submit_anchor_present = False
    page.dom.credits_warning_present = False  # anchor gone, wallet fine

    with pytest.raises(UiSelectorDriftError, match="is missing"):
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=2.0, on_started=None, project_id=PROJ
        )


async def test_a_hidden_credits_warning_is_not_read_as_a_shortfall() -> None:
    """#745 item 3: a warning node Flow keeps mounted but hidden on a funded account must
    not turn every real submit-anchor drift into "top up your credits" (exit 37)."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.dom.submit_anchor_present = False
    page.dom.credits_warning_present = True
    page.dom.credits_warning_visible = False

    with pytest.raises(UiSelectorDriftError, match="is missing"):
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=2.0, on_started=None, project_id=PROJ
        )


def test_the_credits_warning_anchor_carries_no_translated_text() -> None:
    """#745 item 2: AGENTS.md forbids text-label selectors in transports. The measured
    warning (2026-09-07) is one element carrying both the class and the English
    aria-label, so the class alone still finds it, and in every UI language."""
    from gflow_cli.api.transports.migrated_composer import CREDITS_WARNING

    assert CREDITS_WARNING == "button.prompt-warning-button"


async def test_a_missing_custom_submit_names_its_own_selector() -> None:
    """Extend passes its own submit button; drift must name THAT, not arrow_forward."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    selector = "flow-edit-video-prompt-box button"
    page = FakePage()
    page.dom.credits_warning_present = False
    modelled = page.locator
    page.locator = lambda css, **kw: (  # type: ignore[method-assign]
        FakeLocator(page, "submit", []) if css == selector else modelled(css, **kw)
    )
    with pytest.raises(UiSelectorDriftError, match="flow-edit-video-prompt-box") as caught:
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=2.0, on_started=None, project_id=PROJ, submit_selector=selector
        )
    assert "arrow_forward" not in caught.value.detail


async def test_a_submit_that_never_enables_also_checks_the_wallet_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The policy is "never blame the frontend without checking the wallet", and it has
    to hold on every path that gives up on the submit control -- not only the one the
    report came in through.

    This asserts OUR behaviour, not a claim about Flow's DOM: the measured drained state
    removes the anchor entirely (see the test above), and whether Flow ever renders it
    present-but-disabled alongside the warning is unmeasured. The guard costs one DOM
    read on a path that is already failing, and when the warning is absent nothing
    changes -- so a sibling branch left unguarded would be the only way this defect
    comes back.
    """
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "SUBMIT_ENABLE_BUDGET_S", 0.05)
    monkeypatch.setattr(_mc_submit_observe, "SUBMIT_ENABLE_POLL_S", 0.01)
    page = FakePage()
    page.dom.prompt = ""  # the button never enables
    page.dom.credits_warning_present = True

    with pytest.raises(InsufficientCreditsError):
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=2.0, on_started=None, project_id=PROJ
        )
    assert page.dom.submit_clicked == 0


async def test_status_three_in_a_poll_is_terminal_even_without_as29s() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_responses = [
        (_batch_url("YhhmEf"), _frame("YhhmEf", [None, 881, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("jwpduf"), _frame("jwpduf", [None, 881, [[_record(3, VIDEO_URL)]]])),
    ]
    rec = await MigratedComposer().submit_and_observe(
        page, poll_timeout_s=2.0, on_started=None, project_id=PROJ
    )
    assert rec.is_done and rec.video_url == VIDEO_URL


async def test_status_three_without_url_waits_for_the_record_that_carries_it() -> None:
    """Live 2026-09-05: the jwpduf poll reported 3 with no URL; as29s brought the
    URL 5 s later. The first status-3 record must NOT end the observation."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_responses = [
        (_batch_url("YhhmEf"), _frame("YhhmEf", [None, 881, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("jwpduf"), _frame("jwpduf", [None, 881, [[_record(3)]]])),
        (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
    ]
    rec = await MigratedComposer().submit_and_observe(
        page, poll_timeout_s=5.0, on_started=None, project_id=PROJ
    )
    assert rec.is_done and rec.video_url == VIDEO_URL


async def test_status_three_without_url_stands_after_the_grace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.api.transports import migrated_composer

    monkeypatch.setattr(_mc_submit_observe, "RESULT_URL_GRACE_S", 0.2)
    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_responses = [
        (_batch_url("YhhmEf"), _frame("YhhmEf", [None, 881, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("jwpduf"), _frame("jwpduf", [None, 881, [[_record(3)]]])),
    ]
    rec = await migrated_composer.MigratedComposer().submit_and_observe(
        page, poll_timeout_s=5.0, on_started=None, project_id=PROJ
    )
    assert rec.is_done and rec.video_url is None


def _saver(out_dir: Path) -> Any:
    """A local stand-in for the transport's `_save_clip` (#1003)."""

    async def save(media_id: str, body: bytes) -> Path:
        path = out_dir / f"{media_id}.mp4"
        path.write_bytes(body)
        return path

    return save


async def test_download_uses_the_signed_url_before_the_redirect_route(tmp_path: Any) -> None:
    from gflow_cli.api.transports.batchexecute import GenerationRecord
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    class _Resp:
        status = 200

        async def body(self) -> bytes:
            return b"\x00\x00\x00\x18ftypmp42"

    class _Req:
        def __init__(self) -> None:
            self.urls: list[str] = []

        async def get(self, url: str, **_: Any) -> _Resp:
            self.urls.append(url)
            return _Resp()

    page = FakePage()
    page.request = _Req()
    transport = type("T", (), {})()

    async def _never(*_: Any, **__: Any) -> Any:
        raise AssertionError("redirect route must not be tried when a URL exists")

    transport._download_video = _never
    rec = GenerationRecord(
        workflow_id=WF, project_id=PROJ, media_id=MEDIA, status=3, video_url=VIDEO_URL
    )
    path = await MigratedComposer().download(page, rec, _saver(tmp_path))
    assert path is not None and path.read_bytes()[4:8] == b"ftyp"
    assert page.request.urls == [VIDEO_URL]


async def test_download_falls_back_to_the_other_url_when_the_first_is_a_jpeg(
    tmp_path: Any,
) -> None:
    """Live 2026-09-05: the first URL served the poster JPEG; the mp4 was the other."""
    from gflow_cli.api.transports.batchexecute import GenerationRecord
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    bodies = {
        "https://flow-content.google/p/x.jpg?Signature=a": b"\xff\xd8\xff\xfe\x00\tGoogle",
        "https://flow-content.google/v/x.mp4?Signature=b": b"\x00\x00\x00\x18ftypmp42",
    }

    class _Resp:
        def __init__(self, body: bytes) -> None:
            self._body, self.status = body, 200

        async def body(self) -> bytes:
            return self._body

    class _Req:
        def __init__(self) -> None:
            self.urls: list[str] = []

        async def get(self, url: str, **_: Any) -> _Resp:
            self.urls.append(url)
            return _Resp(bodies[url])

    page = FakePage()
    page.request = _Req()
    rec = GenerationRecord(
        workflow_id=WF,
        project_id=PROJ,
        media_id=MEDIA,
        status=3,
        video_url="https://flow-content.google/p/x.jpg?Signature=a",  # mislabelled on purpose
        poster_url="https://flow-content.google/v/x.mp4?Signature=b",
    )
    path = await MigratedComposer().download(page, rec, _saver(tmp_path))
    assert path is not None and path.read_bytes()[4:8] == b"ftyp"
    assert len(page.request.urls) == 2


async def test_download_refuses_a_foreign_host_before_any_request(tmp_path: Any) -> None:
    from gflow_cli.api.transports.batchexecute import GenerationRecord
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    calls: list[str] = []

    class _Req:
        async def get(self, url: str, **_: Any) -> Any:
            calls.append(url)
            raise AssertionError("must not be reached")

    page = FakePage()
    page.request = _Req()
    rec = GenerationRecord(
        workflow_id=WF,
        project_id=PROJ,
        media_id=MEDIA,
        status=3,
        video_url="https://evil.example/v.mp4?Signature=s",
    )
    with pytest.raises(WireFormatError, match="evil.example"):
        await MigratedComposer().download(page, rec, _saver(tmp_path))
    assert calls == []


async def test_download_never_follows_redirects(tmp_path: Any) -> None:
    from gflow_cli.api.transports.batchexecute import GenerationRecord
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    seen: dict[str, Any] = {}

    class _Resp:
        status = 200

        async def body(self) -> bytes:
            return b"\x00\x00\x00\x18ftypmp42"

    class _Req:
        async def get(self, url: str, **kw: Any) -> _Resp:
            seen.update(kw)
            return _Resp()

    page = FakePage()
    page.request = _Req()
    rec = GenerationRecord(
        workflow_id=WF, project_id=PROJ, media_id=MEDIA, status=3, video_url=VIDEO_URL
    )
    await MigratedComposer().download(page, rec, _saver(tmp_path))
    assert seen.get("max_redirects") == 0


async def test_download_refuses_when_no_url_is_an_mp4(tmp_path: Any) -> None:
    from gflow_cli.api.transports.batchexecute import GenerationRecord
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    class _Resp:
        status = 200

        async def body(self) -> bytes:
            return b"\xff\xd8\xff\xfe"

    class _Req:
        async def get(self, url: str, **_: Any) -> _Resp:
            return _Resp()

    page = FakePage()
    page.request = _Req()
    rec = GenerationRecord(
        workflow_id=WF, project_id=PROJ, media_id=MEDIA, status=3, video_url=VIDEO_URL
    )
    with pytest.raises(WireFormatError, match="ftyp"):
        await MigratedComposer().download(page, rec, _saver(tmp_path))


def test_migrated_can_serve_decides_what_the_new_host_takes() -> None:
    from gflow_cli.api.transports.migrated_composer import migrated_can_serve

    assert migrated_can_serve(_t2v(), "p1")
    assert migrated_can_serve(_t2v(model=VideoModel.VEO_3_1_FAST), "p1")
    assert not migrated_can_serve(_t2v(), None)  # the client creates it first (#864)
    assert not migrated_can_serve(_t2v(model=VideoModel.VEO_3_1_LITE_LOWER_PRIORITY), "p1")
    assert not migrated_can_serve(
        GenerateVideoRequest(prompt="x", mode=Mode.I2V, start_image_ref_name="a"), "p1"
    )


async def test_unknown_status_ends_the_wait_as_failed() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_responses = [
        (_batch_url("YhhmEf"), _frame("YhhmEf", [None, 881, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("jwpduf"), _frame("jwpduf", [None, 881, [[_record(7)]]])),
    ]
    rec = await MigratedComposer().submit_and_observe(
        page, poll_timeout_s=2.0, on_started=None, project_id=PROJ
    )
    assert rec.is_failed and rec.status == 7


async def test_a_failed_video_result_names_flows_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1111: the VideoResult every surface renders carries Flow's code and text."""
    from contextlib import nullcontext
    from unittest.mock import MagicMock

    from gflow_cli.api.transports.batchexecute import GenerationRecord

    composer = MagicMock()
    composer.apply_video_settings = AsyncMock(return_value=None)
    composer.send_prompt = AsyncMock()
    composer.submit_and_observe = AsyncMock(
        return_value=GenerationRecord(
            WF_OURS,
            PROJ,
            MEDIA,
            4,
            error_code=13,
            error_message="Generation job finished with state: FAILED",
        )
    )
    monkeypatch.setattr(
        migrated_composer,
        "_prepare_video_composer",
        AsyncMock(return_value=(PROJ, composer, "classic")),
    )
    watch = MagicMock(seen=lambda: False)
    monkeypatch.setattr(migrated_composer, "SubmitWatch", lambda _page: nullcontext(watch))
    result = await migrated_composer.run_video(
        MagicMock(),
        GenerateVideoRequest(prompt="a crane"),
        project_id=PROJ,
        save=AsyncMock(),
        poll_timeout_s=2.0,
        download=True,
        on_started=None,
    )
    assert result.status.status == "MEDIA_GENERATION_STATUS_FAILED"
    assert result.status.error_message == (
        "Flow failed the generation (code 13): Generation job finished with state: FAILED"
    )
    composer.download.assert_not_called()


async def test_no_submit_frame_within_budget_is_a_timeout() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_responses = []
    with pytest.raises(TransportTimeoutError):
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=0.3, on_started=None, project_id=PROJ
        )


async def test_submit_timeout_names_the_rpcs_it_did_see() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    # Traffic, but on an rpcid the observer does not watch: the timeout must
    # name it instead of reporting an empty wait (issue #639 slice 2).
    page.scripted_responses = [(_batch_url("QqWwEe"), _frame("QqWwEe", [None, 881, []]))]
    with pytest.raises(TransportTimeoutError, match="rpcs seen: QqWwEe") as ei:
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=0.3, on_started=None, project_id=PROJ
        )
    assert "rpcs seen: none" not in str(ei.value)


async def test_a_video_submit_timeout_after_the_click_is_not_retryable() -> None:
    """#1010: the click is the billed act. A timeout after it does not mean nothing was
    made (the spike found the clip finished in the project), so ``retryable: true``
    invites a second billed clip."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable

    page = FakePage()
    page.dom.prompt = "a crane"
    with pytest.raises(TransportTimeoutError) as ei:
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=0.3, on_started=None, project_id=PROJ
        )
    assert not is_retryable(ei.value)
    assert "30 s deadline" not in ei.value.remediation_hint
    assert "project" in ei.value.remediation_hint


async def test_an_unreadable_video_submit_body_is_named_and_not_retryable() -> None:
    """#1010: the reply arrived and Chrome lost its body. The detail used to say "no
    YhhmEf reply" while listing YhhmEf under rpcs seen."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_responses = [(_batch_url("YhhmEf"), LOST_BODY)]
    with pytest.raises(TransportTimeoutError) as ei:
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=30.0, on_started=None, project_id=PROJ
        )
    assert "YhhmEf" in ei.value.detail and "unreadable" in ei.value.detail
    assert not is_retryable(ei.value)
    assert "project" in ei.value.remediation_hint


#: #1112: a clip whose run uploaded MEDIA_UP, as a poll lists it after a lost submit.
WF_OURS = "77777777-7777-4777-8777-777777777777"
MEDIA_OURS = "88888888-8888-4888-8888-888888888888"


def _ours(status: int, url: str | None = None, *, wf: str = WF_OURS) -> list[Any]:
    rec = _record(status, url)
    rec[0], rec[2] = wf, MEDIA_OURS if wf == WF_OURS else wf
    rec[5][6] = [None, [["abra_r2v_8s", 3], [[None, 4, MEDIA_UP]]]]
    return rec


class ListingTab(FakePage):
    """The second tab the fallback opens: loading the project answers ``listing``."""

    def __init__(self, listing: str | None, *, goto_error: Exception | None = None) -> None:
        super().__init__()
        self.listing, self.closed, self.goto_error = listing, False, goto_error

    async def goto(self, url: str, **kw: Any) -> None:
        await super().goto(url, **kw)
        if self.goto_error is not None:
            raise self.goto_error
        if self.listing is not None:
            self._fire_response(FakeResponse(_batch_url("Zzl0ze"), self.listing))

    async def close(self) -> None:
        self.closed = True


async def _observe_lost(
    responses: list[tuple[str, ...]],
    *,
    poll_timeout_s: float = 2.0,
    tab: ListingTab | None = None,
    lose_at_click: bool = True,
) -> tuple[Any, list[Any]]:
    from types import SimpleNamespace

    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    lost = [(_batch_url("YhhmEf"), LOST_BODY)] if lose_at_click else []
    page.scripted_responses = [*lost, *responses]
    tab = tab or ListingTab(None)
    clicked: list[bool] = []
    fire = page._fire_submit  # pyright: ignore[reportPrivateUsage]

    def fire_and_note() -> None:
        clicked.append(True)
        fire()

    page._fire_submit = fire_and_note  # type: ignore[method-assign]

    async def new_page() -> ListingTab:
        # Row 9: a second tab open during the upload steals the file chooser's focus,
        # so it may only open once the submit has been clicked.
        assert clicked, "the second tab opened before the submit"
        return tab

    page.context = SimpleNamespace(new_page=new_page)  # type: ignore[attr-defined]
    started: list[Any] = []
    rec = await MigratedComposer().submit_and_observe(
        page,
        poll_timeout_s=poll_timeout_s,
        on_started=started.append,
        project_id=PROJ,
        adopt_ids=(MEDIA_UP,),
    )
    # Row 4: recovery never clicks submit a second time.
    assert len(clicked) == 1
    return rec, started


async def test_a_lost_submit_reply_adopts_the_clip_carrying_our_upload_1112(
    install_log_capture: Any,
) -> None:
    """Spike 2026-10-27: after a lost MZZa6b body the next poll listed an older clip of the
    project beside ours. Only ours carries the id this run uploaded."""
    rec, started = await _observe_lost(
        [
            (
                _batch_url("jwpduf"),
                _frame("jwpduf", [None, 881, [[_record(3, VIDEO_URL)], [_ours(2)]]]),
            ),
            (_batch_url("as29s"), _frame("as29s", _ours(3, VIDEO_URL))),
        ]
    )
    assert rec.workflow_id == WF_OURS and rec.is_done and rec.video_url == VIDEO_URL
    assert [(s.media_id, s.workflow_id) for s in started] == [(MEDIA_OURS, WF_OURS)]
    # Row 18: one WARNING line, which the default log level prints to the console.
    lost = [
        e for e in install_log_capture.entries if e["event"] == "migrated.video_submit_reply_lost"
    ]
    assert (
        len(lost) == 1 and lost[0]["log_level"] == "warning" and "no re-submit" in lost[0]["note"]
    )
    adopted = [e["event"] for e in install_log_capture.entries if "adopted" in e["event"]]
    assert adopted == ["migrated.video_adopted_from_status"]


async def test_an_adopted_clip_that_fails_is_a_failed_generation_not_exit_9_1112() -> None:
    rec, started = await _observe_lost(
        [(_batch_url("jwpduf"), _frame("jwpduf", [None, 881, [[_ours(4)]]]))]
    )
    assert rec.is_failed and rec.workflow_id == WF_OURS and len(started) == 1


async def test_two_clips_carrying_our_upload_are_refused_not_guessed_1112() -> None:
    from gflow_cli.errors import is_retryable

    other = "99999999-9999-4999-8999-999999999999"
    with pytest.raises(TransportTimeoutError) as ei:
        await _observe_lost(
            [
                (
                    _batch_url("jwpduf"),
                    _frame("jwpduf", [None, 881, [[_ours(2)], [_ours(2, wf=other)]]]),
                )
            ]
        )
    assert MEDIA_OURS in ei.value.detail and other in ei.value.detail
    assert not is_retryable(ei.value)


async def test_a_lost_reply_with_no_matching_poll_names_the_project_1112() -> None:
    from gflow_cli.errors import is_retryable

    with pytest.raises(TransportTimeoutError) as ei:
        await _observe_lost(
            [(_batch_url("jwpduf"), _frame("jwpduf", [None, 881, [[_record(3, VIDEO_URL)]]]))],
            poll_timeout_s=0.5,
        )
    assert "unreadable" in ei.value.detail and f"/project/{PROJ}" in ei.value.detail
    assert not is_retryable(ei.value)


async def test_a_lost_reply_is_not_ended_by_the_composer_error_row_2168(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Flow answered the submit, so the run may be billed: the row must not cut the
    status wait that delivers the clip."""
    from gflow_cli.api.transports import _mc_submit_observe as observe

    monkeypatch.setattr(observe, "AGENT_COMPOSER_ERROR_POLL_S", 0.01)
    monkeypatch.setattr(observe, "LISTING_READ_BUDGET_S", 0.05)
    evaluate = FakePage.evaluate
    status = FakeResponse(_batch_url("as29s"), _frame("as29s", _ours(3, VIDEO_URL)))

    async def with_error_row(self: FakePage, expression: str, argument: Any = None) -> Any:
        if expression == observe._NEW_COMPOSER_ERROR_JS:  # pyright: ignore[reportPrivateUsage]
            asyncio.get_running_loop().call_later(
                0.3,
                self._fire_response,  # pyright: ignore[reportPrivateUsage]
                status,
            )
            return True
        return await evaluate(self, expression, argument)

    monkeypatch.setattr(FakePage, "evaluate", with_error_row)

    rec, _ = await _observe_lost([])

    assert rec.workflow_id == WF_OURS and rec.video_url == VIDEO_URL


@pytest.mark.parametrize("clip_arrives", [True, False])
async def test_a_reply_lost_after_the_composer_error_row_keeps_waiting_2168(
    monkeypatch: pytest.MonkeyPatch, clip_arrives: bool
) -> None:
    """The body can be lost after the row was stored; that run may be billed all the same."""
    from gflow_cli.api.transports import _mc_submit_observe as observe
    from gflow_cli.errors import TransportTimeoutError

    monkeypatch.setattr(observe, "AGENT_COMPOSER_ERROR_POLL_S", 0.01)
    monkeypatch.setattr(observe, "LISTING_READ_BUDGET_S", 0.05)
    evaluate = FakePage.evaluate
    status = FakeResponse(_batch_url("as29s"), _frame("as29s", _ours(3, VIDEO_URL)))

    async def with_error_row(self: FakePage, expression: str, argument: Any = None) -> Any:
        if expression == observe._NEW_COMPOSER_ERROR_JS:  # pyright: ignore[reportPrivateUsage]
            # Nothing is awaited before the row is stored, so the body is lost after it.
            self._fire_response(  # pyright: ignore[reportPrivateUsage]
                FakeResponse(_batch_url("YhhmEf"), LOST_BODY)
            )
            if clip_arrives:
                asyncio.get_running_loop().call_later(
                    0.3,
                    self._fire_response,  # pyright: ignore[reportPrivateUsage]
                    status,
                )
            return True
        return await evaluate(self, expression, argument)

    monkeypatch.setattr(FakePage, "evaluate", with_error_row)

    with capture_logs() as logs:
        if clip_arrives:
            rec, _ = await _observe_lost([], lose_at_click=False)
            assert rec.workflow_id == WF_OURS and rec.video_url == VIDEO_URL
        else:
            with pytest.raises(TransportTimeoutError) as ei:
                await _observe_lost([], lose_at_click=False, poll_timeout_s=0.5)
            assert "unreadable" in ei.value.detail and f"/project/{PROJ}" in ei.value.detail

    events = [e["event"] for e in logs]
    assert events.index("migrated.composer_error_row") < events.index(
        "migrated.video_submit_reply_lost"
    )


@pytest.mark.parametrize(
    ("adopt_ids", "clip_arrives", "lost_first"),
    [
        ((MEDIA_UP,), False, True),
        ((MEDIA_UP,), False, False),
        ((MEDIA_UP,), True, True),
        ((MEDIA_UP,), True, False),
        ((), False, False),  # with nothing to adopt, a reply lost first ends the run at once
    ],
)
async def test_a_stated_channel_refusal_survives_a_lost_reply_2226(
    monkeypatch: pytest.MonkeyPatch,
    adopt_ids: tuple[str, ...],
    clip_arrives: bool,
    lost_first: bool,
) -> None:
    """A lost body does not hide the refusal Flow stated, and a clip that still arrives wins."""
    from types import SimpleNamespace

    from gflow_cli.api.transports import _mc_submit_observe as observe
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import WafRejectionError
    from tests.api.transports.test_agent_channel_refusal import (
        WIRE,
        _CdpSession,
        _channel_request,
        _data,
    )

    monkeypatch.setattr(observe, "AGENT_COMPOSER_ERROR_POLL_S", 0.01)
    monkeypatch.setattr(observe, "LISTING_READ_BUDGET_S", 0.05)
    session = _CdpSession()
    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_responses = []

    async def new_session(_page: Any) -> _CdpSession:
        return session

    async def new_page() -> ListingTab:
        return ListingTab(None)

    page.context = SimpleNamespace(new_cdp_session=new_session, new_page=new_page)  # type: ignore[attr-defined]
    evaluate = FakePage.evaluate
    clip = FakeResponse(_batch_url("as29s"), _frame("as29s", _ours(3, VIDEO_URL)))
    events: list[str] = []

    def lose() -> None:
        page._fire_response(FakeResponse(_batch_url("YhhmEf"), LOST_BODY))  # pyright: ignore[reportPrivateUsage]

    def refuse() -> None:
        session.emit("Network.requestWillBeSent", _channel_request("r1"))
        session.emit("Network.dataReceived", _data("r1", WIRE))

    async def scripted(self: FakePage, expression: str, argument: Any = None) -> Any:
        if expression == observe._AGENT_LAYOUT_JS:  # pyright: ignore[reportPrivateUsage]
            return True
        if expression == observe._NEW_COMPOSER_ERROR_JS:  # pyright: ignore[reportPrivateUsage]
            if not events:
                events.append("fired")
                if lost_first:
                    lose()
                    asyncio.get_running_loop().call_later(0.05, refuse)
                else:  # nothing is awaited in between, so the refusal is stored first
                    refuse()
                    lose()
                if clip_arrives:
                    asyncio.get_running_loop().call_later(
                        0.3,
                        page._fire_response,  # pyright: ignore[reportPrivateUsage]
                        clip,
                    )
            return False
        return await evaluate(self, expression, argument)

    monkeypatch.setattr(FakePage, "evaluate", scripted)

    async def run() -> Any:
        return await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=0.8, on_started=None, project_id=PROJ, adopt_ids=adopt_ids
        )

    if clip_arrives:
        assert (await run()).workflow_id == WF_OURS
        return
    with pytest.raises(WafRejectionError) as ei:
        await run()
    assert ei.value.charged == "maybe"


async def test_with_no_status_match_the_listing_in_a_second_tab_adopts_1112(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Row 8: the polls after the loss never named our clip (their bodies lost too). The
    project listing, read in a tab opened after the submit, still holds it."""
    from gflow_cli.api.transports import migrated_composer as mc

    monkeypatch.setattr(_mc_submit_observe, "SUBMIT_REPLY_BUDGET_S", 0.2)
    tab = ListingTab(_frame("Zzl0ze", [[[_record(3, VIDEO_URL)], [_ours(3, VIDEO_URL)]]]))
    rec, started = await _observe_lost(
        [(_batch_url("jwpduf"), LOST_BODY)], poll_timeout_s=2.0, tab=tab
    )
    # The listing's URL is not kept (#948): the download takes the clip route.
    assert rec.workflow_id == WF_OURS and rec.is_done and rec.video_url is None
    assert len(started) == 1
    assert tab.gotos == [mc.MIGRATED_PROJECT_URL.format(project_id=PROJ)] and tab.closed


async def test_a_failed_listing_tab_still_ends_in_the_named_exit_9_1112(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Playwright's TimeoutError is not the builtin one, and a navigation can fail with
    net::ERR_*: either must leave the fallback empty, not replace the exit 9 that names
    the project with a raw browser error on an already-billed run."""
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    from gflow_cli.errors import TransportTimeoutError

    monkeypatch.setattr(_mc_submit_observe, "SUBMIT_REPLY_BUDGET_S", 0.2)
    tab = ListingTab(None, goto_error=PlaywrightTimeoutError("Page.goto: Timeout exceeded"))
    with pytest.raises(TransportTimeoutError) as ei:
        await _observe_lost([], poll_timeout_s=0.5, tab=tab)
    assert "unreadable" in ei.value.detail and tab.closed


async def test_a_lost_interpolation_submit_reply_is_followed_too_1112() -> None:
    """A start+end submit (nprQif) answers on a bare batchexecute URL with no rpcids
    param, so its lost body is tied to the submit through the request it answers."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_request = (None, _interp_body())
    page.scripted_responses = [
        (_batch_bare_url(), LOST_BODY),
        (_batch_url("as29s"), _frame("as29s", _ours(3, VIDEO_URL))),
    ]
    started: list[Any] = []
    with capture_logs() as logs:
        rec = await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=started.append,
            project_id=PROJ,
            expect_media_id=MEDIA_UP,
            expect_end_media_id=END_UP,
            adopt_ids=(MEDIA_UP, END_UP),
        )
    assert rec.workflow_id == WF_OURS and rec.is_done and len(started) == 1
    lost = [e for e in logs if e["event"] == "migrated.video_submit_reply_lost"]
    assert [e["rpc"] for e in lost] == ["nprQif"]
    # Row 12: the submit body (it carries the reCAPTCHA token on the wire) is never logged.
    assert not any("f.req" in str(e) or "a prompt" in str(e) for e in logs)


async def test_a_lost_status_body_is_skipped_and_the_next_poll_adopts_1112() -> None:
    rec, _ = await _observe_lost(
        [
            (_batch_url("jwpduf"), LOST_BODY),
            (_batch_url("as29s"), _frame("as29s", _ours(3, VIDEO_URL))),
        ]
    )
    assert rec.workflow_id == WF_OURS and rec.is_done


async def test_a_generation_not_terminal_in_time_is_not_retryable() -> None:
    """#1010: the poll ran out after the clip was submitted. That is where the spike
    found the clip finished and billed, so a re-run must not be invited."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable

    loop = asyncio.get_running_loop()
    with pytest.raises(TransportTimeoutError) as ei:
        await MigratedComposer._await_terminal(  # pyright: ignore[reportPrivateUsage]
            loop.create_future(),
            loop.create_future(),
            deadline=time.monotonic(),
            workflow_id="wf-1",
        )
    assert "not terminal" in ei.value.detail
    assert not is_retryable(ei.value)
    assert "project" in ei.value.remediation_hint


async def test_submit_frame_without_record_is_wire_format_error() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_responses = [(_batch_url("YhhmEf"), _frame("YhhmEf", [None, 881, [["nope"]]]))]
    with pytest.raises(WireFormatError):
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=1.0, on_started=None, project_id=PROJ
        )


# --- download ---------------------------------------------------------------


def test_cdn_host_is_allowed_and_others_are_not() -> None:
    from gflow_cli.api.transports.ui_automation import _is_allowed_download_host

    assert _is_allowed_download_host(VIDEO_URL)
    assert not _is_allowed_download_host("https://evil.example/v.mp4?Signature=s")


# --- readiness --------------------------------------------------------------


async def test_ensure_editor_navigates_direct_when_not_on_the_project() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage(url="https://labs.google/fx/en/tools/flow/project/p1")
    await MigratedComposer().ensure_editor(page, "p1", timeout_s=1.0)
    assert page.gotos == ["https://flow.google.com/project/p1"]


async def test_ensure_editor_skips_navigation_when_already_there() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage(url="https://flow.google.com/project/p1")
    await MigratedComposer().ensure_editor(page, "p1", timeout_s=1.0)
    assert page.gotos == []


async def test_ensure_editor_navigates_away_from_a_character_sub_route() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage(url="https://flow.google.com/project/p1/character/e1")
    await MigratedComposer().ensure_editor(page, "p1", timeout_s=1.0)
    assert page.gotos == ["https://flow.google.com/project/p1"]


async def test_ensure_editor_exits_persisted_agent_mode_before_waiting_for_settings() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage(url="https://flow.google.com/project/p1")
    page.dom.agent_mode = True
    page.dom.agent_panel_expanded = True

    await MigratedComposer().ensure_editor(page, "p1", timeout_s=1.0)

    assert not page.dom.agent_mode
    assert not page.dom.agent_panel_expanded


async def test_ensure_editor_without_trigger_is_selector_drift() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.trigger_present = False
    with pytest.raises(UiSelectorDriftError, match="migrated"):
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=0.2)


# --- i2v: Frames submode, start-frame attach, submit body -------------------
# Measured 2026-09-05 ($0 frames spike): the toolbar `+` opens a menu whose `upload`
# item fires the file chooser; the app uploads through rpc `maseQ` and answers
# `[media_id, project_id, …]`; the Start chip opens a library-only picker searched
# by display name (uploads list under their file name, no UUID in the DOM); the i2v
# submit is rpc `eb1hJf` with the bound media id in the body.


def _png(tmp_path: Path, name: str = "01-pre-submit.png") -> Path:
    path = tmp_path / name
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 24)
    return path


def _i2v(path: Path, **kw: Any) -> GenerateVideoRequest:
    base: dict[str, Any] = {
        "prompt": "a crane",
        "mode": Mode.I2V,
        "start_image": path,
        "aspect": Aspect.LANDSCAPE,
    }
    base.update(kw)
    return GenerateVideoRequest(**base)


def _ingredients_default(page: FakePage) -> list[Radio]:
    sub = page.dom.groups["submode"]
    sub[0].checked, sub[1].checked = False, True  # Flow remembers Ingredients
    return sub


async def test_i2v_settings_select_the_frames_submode(tmp_path: Path) -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    sub = _ingredients_default(page)
    await MigratedComposer().apply_video_settings(page, _i2v(_png(tmp_path)))
    assert sub[0].checked and not sub[1].checked  # crop_free = Frames
    assert not page.dom.pane_open


async def test_t2v_settings_leave_the_submode_alone() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    sub = _ingredients_default(page)
    await MigratedComposer().apply_video_settings(page, _t2v())
    assert sub[1].checked  # untouched: t2v never needs the chips


async def test_i2v_without_a_model_binds_the_i2v_default(tmp_path: Path) -> None:
    """#125: a queued MCP request carries no model, and the editor would otherwise
    submit on whatever tier it last remembered — possibly a 100-credit one."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.model_label = "Veo 3.1 - Quality"  # what the account last used
    with capture_logs() as logs:
        await MigratedComposer().apply_video_settings(page, _i2v(_png(tmp_path), model=None))
    assert page.dom.model_label == "Veo 3.1 - Lite"
    defaulted = [e for e in logs if e["event"] == "migrated.i2v_model_defaulted"]
    assert defaulted and defaulted[0]["model"] == "veo_3_1_lite"
    # the timeline must name the EFFECTIVE model, not the (absent) requested one
    applied = [e for e in logs if e["event"] == "migrated.settings_applied"]
    assert applied and applied[0]["model"] == "veo_3_1_lite"


async def test_t2v_without_a_model_leaves_the_picker_alone() -> None:
    """Flow's sticky t2v default is unknowable here; only i2v gets a bound default."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.model_label = "Veo 3.1 - Quality"
    await MigratedComposer().apply_video_settings(page, _t2v())
    assert page.dom.model_label == "Veo 3.1 - Quality"


async def test_attach_end_frame_binds_the_second_chip(tmp_path: Path) -> None:
    """`attach_end_frame` had ZERO coverage: it is the PR's largest new DOM surface
    and nothing offline exercised it. Start must be bound first; End then takes the
    one remaining empty chip and the driver reads back TWO bound chips."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    composer = MigratedComposer()
    start_png = _png(tmp_path)
    end_png = tmp_path / "02-end.png"
    end_png.write_bytes(start_png.read_bytes())

    await composer.attach_start_frame(page, PROJ, start_png)
    assert page.dom.bound_chip_count == 1
    with capture_logs() as logs:
        media_id = await composer.attach_end_frame(page, PROJ, end_png)

    assert media_id == MEDIA_UP
    assert page.dom.bound_chip_count == 2
    assert not page.dom.picker_open
    # Both frames were uploaded and picked — a fake that bound only Start would
    # leave one entry here, which is the ablation D12 used to catch a vacuous test.
    assert len(page.dom.picked) == 2
    staged = page.dom.chosen_files[-1]
    assert re.fullmatch(r"02-end-[0-9a-f]{8}\.png", staged), staged
    events = [e["event"] for e in logs]
    assert "migrated.frame_uploaded" in events and "migrated.frame_bound" in events


async def test_attach_end_frame_without_a_bound_start_is_selector_drift(
    tmp_path: Path,
) -> None:
    """The Start chip must already hold a frame. If it silently did not bind, End
    would otherwise be written INTO the Start chip; the two-bound-chip readback is
    what turns that into a named failure instead of a wrong billed generation."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    with pytest.raises(UiSelectorDriftError) as excinfo:
        await MigratedComposer().attach_end_frame(page, PROJ, _png(tmp_path))
    assert "End" in str(excinfo.value)
    assert page.dom.bound_chip_count == 1  # Start took it — exactly the mis-bind


async def test_attach_uploads_then_binds_the_frame_by_file_name(tmp_path: Path) -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    path = _png(tmp_path)
    with capture_logs() as logs:
        media_id = await MigratedComposer().attach_start_frame(page, PROJ, path)
    assert media_id == MEDIA_UP
    # #792: what is uploaded is a run-unique COPY — same stem, same suffix, plus a
    # random tag — so the picker search has exactly one match by construction and the
    # driver never has to trust the library's sort order.
    staged = page.dom.chosen_files[0]
    assert re.fullmatch(r"01-pre-submit-[0-9a-f]{8}\.png", staged), staged
    assert str(path) not in page.dom.chosen_files  # the source path is never sent
    # A FilePayload carrying the bytes, so no copy is made on disk at all.
    assert page.dom.chosen_payloads[0]["buffer"] == path.read_bytes()
    assert page.dom.chosen_payloads[0]["mimeType"] == "image/png"
    assert page.dom.picker_query == staged
    assert page.dom.picked == [staged]
    assert page.dom.chip_bound and not page.dom.picker_open
    assert page.dom.confirm_clicks == 0  # this cohort commits on the option click
    events = [e["event"] for e in logs]
    assert "migrated.frame_uploaded" in events and "migrated.frame_bound" in events
    uploaded = next(e for e in logs if e["event"] == "migrated.frame_uploaded")
    assert uploaded["media_id"] == MEDIA_UP
    assert path.name not in json.dumps(uploaded)  # never the file name in a log line
    assert page.listeners("response") == []  # listener removed


async def test_attach_refuses_a_non_image_before_any_click(tmp_path: Path) -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    path = tmp_path / "notes.txt"
    path.write_text("hello")
    with pytest.raises(ValueError, match="supported image"):
        await MigratedComposer().attach_start_frame(page, PROJ, path)
    assert "add_menu_opened" not in page.dom.events and page.dom.chosen_files == []


async def test_attach_refuses_when_the_add_menu_has_no_upload_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_upload_frame, "FRAME_PICKER_OPEN_S", 0.05)
    page = FakePage()
    page.dom.upload_item_present = False
    with pytest.raises(UiSelectorDriftError, match="upload"):
        await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    assert page.dom.chosen_files == []


async def test_attach_refuses_when_no_file_chooser_opens(tmp_path: Path) -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.chooser_opens = False
    with pytest.raises(UiSelectorDriftError, match="file chooser"):
        await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    assert page.dom.chosen_files == [] and page.listeners("response") == []


async def test_attach_is_upload_rejected_when_maseq_does_not_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_upload_frame, "FRAME_UPLOAD_S", 0.2)
    page = FakePage()
    page.dom.maseq_reply = "none"
    with pytest.raises(MediaUploadRejectedError) as ei:
        await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    assert ei.value.route == "batchexecute:maseQ"
    assert EXIT_CODE_MAP[MediaUploadRejectedError] == 27
    assert page.dom.picked == [] and not page.dom.picker_open
    # No dialog opened, so this stays the plain timeout — the terms wording must not
    # leak onto a run where nothing was asked of the user.
    assert "one-time upload-terms" not in str(ei.value)


async def test_attach_names_a_dialog_that_opens_on_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#719 shape A. Flow holds the first upload of an account behind a one-time
    terms dialog, rendered only AFTER the file is handed over — so `_dismiss_dialog`,
    which runs back in `ensure_editor`, never sees it, and the driver waited out the
    full budget for a request the page had already declined to make. The old message
    said the upload "never reached Flow" and told the user to re-encode their image;
    it is neither the file nor the network."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_upload_frame, "FRAME_UPLOAD_S", 0.2)
    page = FakePage()
    page.dom.consent_dialog_on_upload = True
    with pytest.raises(MediaUploadRejectedError) as ei:
        await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    assert "a dialog opened after the file was chosen" in str(ei.value)
    # A count is evidence for a guess, not a fact: the hint names both readings.
    assert "read the dialog" in ei.value.remediation_hint
    assert "rights to use this image" in ei.value.remediation_hint
    # The wrong advice this replaces must not survive on this branch.
    assert "re-encoding" not in ei.value.remediation_hint
    assert ei.value.route == "batchexecute:maseQ"
    # Not Flow's own consent element, so exit 27 and not "consent": accept-upload-terms
    # cannot clear an error, quota or re-login dialog (#1917).
    assert type(ei.value) is MediaUploadRejectedError
    assert ei.value.resolved_next_action() == "none"


async def test_attach_does_not_blame_a_dialog_that_was_already_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control for the guard. It fires on a dialog that appeared DURING the upload,
    never on one that was already on screen — otherwise a lingering changelog modal
    (#26) would rewrite every unrelated upload timeout into a terms message and send
    the user to accept something that was never asked of them."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_upload_frame, "FRAME_UPLOAD_S", 0.2)
    page = FakePage()
    page.dom.dialog_present = True  # already there before the file is chosen
    page.dom.maseq_reply = "none"
    with pytest.raises(MediaUploadRejectedError) as ei:
        await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    assert "one-time upload-terms" not in str(ei.value)
    assert "no upload request ever left the page" in str(ei.value)
    # Not a bare retry either: the open dialog may hold the next attempt too (#1917).
    from gflow_cli.errors import is_retryable

    # The hint asks the user to close it by hand, so the action says the same (#1917).
    assert ei.value.resolved_next_action() == "fix_input"
    assert not is_retryable(ei.value)
    assert "already open" in str(ei.value)
    assert "close" in ei.value.remediation_hint


async def test_a_hidden_dialog_role_does_not_hold_the_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1917: Flow's working surfaces carry ``[role='dialog']`` while hidden, so only a shown
    dialog counts; with none, an unsent upload is a plain re-run."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_upload_frame, "FRAME_UPLOAD_S", 0.2)
    page = FakePage()
    page.dom.dialog_present = page.dom.dialog_hidden = True
    page.dom.maseq_reply = "none"
    with pytest.raises(MediaUploadRejectedError) as ei:
        await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    assert ei.value.resolved_next_action() == "retry"
    assert "already open" not in str(ei.value)


async def test_a_consent_element_already_open_is_the_upload_terms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1917: Flow's own consent element open before the file was chosen, with nothing
    sent, is the terms (exit 46, ``consent``), not a wait for a dialog to close."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import UploadConsentRequiredError

    monkeypatch.setattr(_mc_upload_frame, "FRAME_UPLOAD_S", 0.2)
    page = FakePage()
    page.dom.consent_present = True
    page.dom.maseq_reply = "none"
    with pytest.raises(UploadConsentRequiredError) as ei:
        await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    assert EXIT_CODE_MAP[type(ei.value)] == 46
    assert ei.value.resolved_next_action() == "consent"
    assert "already open" in str(ei.value)


@pytest.mark.parametrize("reply", ["declined:unusual", "declined:unusual3"])
async def test_a_bot_check_refusal_of_the_upload_is_the_waf_error(
    tmp_path: Path, reply: str
) -> None:
    """#1917: Flow's unusual-activity refusal of ``maseQ`` is the same WAF refusal a submit
    gets, not a fault in the file: nothing was stored, so it waits and is not billed. The
    reason decides, whatever the code: on INVALID_ARGUMENT it is still not the file."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import WafRejectionError

    page = FakePage()
    page.dom.maseq_reply = reply
    with pytest.raises(WafRejectionError) as ei:
        await MigratedComposer().attach_start_frame(page, PROJ_UUID, _png(tmp_path))
    assert (ei.value.charged, ei.value.resolved_next_action()) == ("no", "wait")
    assert "PUBLIC_ERROR_UNUSUAL_ACTIVITY" in str(ei.value)
    assert "re-encod" not in (ei.value.remediation_hint or "").lower()
    assert page.dom.picked == []


async def test_a_content_safety_refusal_of_the_upload_is_a_content_policy_error(
    tmp_path: Path,
) -> None:
    """#1917: a content-safety reason decides before the code, as on a refused submit."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import ContentPolicyError

    page = FakePage()
    page.dom.maseq_reply = "declined:safety"
    with pytest.raises(ContentPolicyError) as ei:
        await MigratedComposer().attach_start_frame(page, PROJ_UUID, _png(tmp_path))
    assert ei.value.charged == "no"
    assert "PUBLIC_ERROR_UNSAFE_CONTENT" in str(ei.value)
    # The image is at fault, not a prompt (#1917).
    assert ei.value.remediation_hint == (
        "Flow refused this image under its content policy; use a different image. "
        "Nothing was spent."
    )
    assert page.dom.picked == []


@pytest.mark.parametrize(
    ("reason", "error"),
    [
        ("PUBLIC_ERROR_UNSAFE_CONTENT", "ContentPolicyError"),
        ("PUBLIC_ERROR_UNUSUAL_ACTIVITY", "WafRejectionError"),
    ],
)
def test_a_refusal_reason_in_a_later_frame_still_decides(reason: str, error: str) -> None:
    """#1917: reasons are read across every ``maseQ`` frame, not only the first."""
    from gflow_cli import errors
    from gflow_cli.api.transports._mc_upload_frame import _upload_error_frame
    from gflow_cli.api.transports.batchexecute import RpcError

    frames = [RpcError("maseQ", 13, ()), RpcError("maseQ", 3, (reason,))]
    got = _upload_error_frame(frames, "a.png", "batchexecute:maseQ")
    assert type(got) is getattr(errors, error)
    assert got.charged == "no"


async def test_an_unauthenticated_upload_frame_is_the_signed_out_error(tmp_path: Path) -> None:
    """#1917: gRPC 16 refused the upload before any write because the session is signed
    out, so it reads ``reauth`` (exit of AuthExpiredError), never ``reconcile``."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import AuthExpiredError

    page = FakePage()
    page.dom.maseq_reply = "declined:16"
    with pytest.raises(AuthExpiredError) as ei:
        await MigratedComposer().attach_start_frame(page, PROJ_UUID, _png(tmp_path))
    assert (ei.value.charged, ei.value.resolved_next_action()) == ("no", "reauth")
    assert "gRPC code 16" in str(ei.value)


async def test_an_http_401_upload_reply_is_the_signed_out_error(tmp_path: Path) -> None:
    """#1917: HTTP 401 on the upload request is a signed-out session, refused before any
    write, so it reads ``reauth`` (exit of AuthExpiredError), never exit 27."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import AuthExpiredError

    page = FakePage()
    page.dom.maseq_reply = 401
    with pytest.raises(AuthExpiredError) as ei:
        await MigratedComposer().attach_start_frame(page, PROJ_UUID, _png(tmp_path))
    assert (ei.value.charged, ei.value.resolved_next_action()) == ("no", "reauth")
    assert "answered HTTP 401" in str(ei.value)


async def test_attach_says_the_request_left_the_page_when_flow_just_never_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#719 shape B, and the half the old message could not express. Watching only
    responses cannot tell "the page never asked" from "Flow was slow" — and they are
    different bugs with opposite fixes: one argues for a retry, the other against.
    `FRAME_UPLOAD_S` itself concedes a large file on a slow link can exceed the budget,
    so claiming nothing was sent would have been false on a perfectly healthy upload."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_upload_frame, "FRAME_UPLOAD_S", 0.2)
    page = FakePage()
    page.dom.maseq_reply = "sent_no_reply"
    with pytest.raises(MediaUploadRejectedError) as ei:
        await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    assert "the request left the page and Flow did not answer" in str(ei.value)
    assert "one-time upload-terms" not in str(ei.value)
    # This message ships a user-visible string, so it must ship somewhere to go with it —
    # and must not repeat the re-encode advice #719 ruled out across three files.
    assert "re-run" in ei.value.remediation_hint
    assert "Re-encoding" in ei.value.remediation_hint
    assert "#719" in ei.value.remediation_hint


async def test_attach_keeps_exit_27_when_the_dialog_probe_itself_dies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The probe must never become the failure it was added to describe. The likeliest
    reason no reply arrived is that the page died or navigated — in which case the dialog
    count raises too, and letting that escape would swap a mapped exit 27 and its
    remediation for an unmapped traceback. Same lesson as #752, one surface over."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_upload_frame, "FRAME_UPLOAD_S", 0.2)
    page = FakePage()
    page.dom.page_dies_on_upload = True
    with pytest.raises(MediaUploadRejectedError) as ei:
        await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    assert EXIT_CODE_MAP[MediaUploadRejectedError] == 27
    assert "no upload request ever left the page" in str(ei.value)


async def test_attach_is_upload_rejected_on_a_non_200_maseq(tmp_path: Path) -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.maseq_reply = 400
    with pytest.raises(MediaUploadRejectedError, match="400") as ei:
        await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    assert ei.value.route == "batchexecute:maseQ" and ei.value.status == 400
    assert page.dom.picked == []


async def test_a_declined_upload_says_flow_declined_the_image(tmp_path: Path) -> None:
    """#755: a readable gRPC 3 (INVALID_ARGUMENT) maseQ reply is Flow refusing the image,
    not a protocol break; the message must say so and point at the image."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.maseq_reply = "declined"
    with pytest.raises(MediaUploadRejectedError, match="declined the image") as ei:
        await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    assert "without a media id" not in str(ei.value)
    assert "normal-sized" in (ei.value.remediation_hint or "")
    assert EXIT_CODE_MAP[MediaUploadRejectedError] == 27
    assert page.dom.picked == []


async def test_attach_is_upload_rejected_when_maseq_names_no_media_id(tmp_path: Path) -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.maseq_reply = "no_id"
    with pytest.raises(MediaUploadRejectedError, match="without a media id"):
        await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    assert page.dom.picked == []


async def test_attach_refuses_when_the_first_id_in_the_reply_is_the_project(
    tmp_path: Path,
) -> None:
    """The measured reply is ``[media_id, project_id, …]``. If that order ever flips,
    binding the project id would sail through the submit-body check — every body
    carries the project id — so the shape change is refused here instead."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.maseq_reply = "project_first"
    with pytest.raises(MediaUploadRejectedError, match="project id"):
        await MigratedComposer().attach_start_frame(page, PROJ_UUID, _png(tmp_path))
    assert page.dom.picked == []


@pytest.mark.parametrize(
    ("reply", "next_action"),
    [
        ("sent_no_reply", "reconcile"),  # #719 shape B: Flow may already hold the file
        ("none", "retry"),  # nothing left the page and no dialog opened
        ("no_id", "reconcile"),  # HTTP 200, but no id to bind
        ("project_first", "reconcile"),
        ("declined", "fix_input"),  # Flow refused this file
        # Any other error frame is not the file's fault, nor an unbound 200 (#1917):
        ("declined:8", "retry_after"),  # quota: ERRORS.md reserves retry_after for it
        ("declined:7", "none"),  # PERMISSION_DENIED refuses before the write (flow_wire)
        # Internal and unavailable can follow a committed write (#723), and this 200
        # answered a request that carried the file: Flow may hold it.
        ("declined:13", "reconcile"),
        ("declined:14", "reconcile"),
        ("declined:none", "reconcile"),  # unclassified: not shown to be the file
        (400, "fix_input"),
        (429, "retry_after"),  # Flow's rate limit
        # A 5xx answered a request that carried the file and can follow a committed write.
        (500, "reconcile"),
        (503, "reconcile"),
    ],
)
async def test_each_upload_failure_names_the_next_action_its_cause_needs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: object, next_action: str
) -> None:
    """#1914: only a refused file is the input's fault; a lost reply is reconciled, a
    request that never left is re-run. An upload is never billed."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable

    monkeypatch.setattr(_mc_upload_frame, "FRAME_UPLOAD_S", 0.2)
    page = FakePage()
    page.dom.maseq_reply = reply
    with pytest.raises(MediaUploadRejectedError) as ei:
        await MigratedComposer().attach_start_frame(page, PROJ_UUID, _png(tmp_path))
    assert (ei.value.charged, ei.value.resolved_next_action(), is_retryable(ei.value)) == (
        "no",
        next_action,
        next_action in ("retry", "retry_after"),
    )
    hint = ei.value.remediation_hint
    if str(reply).startswith("declined:"):
        # #719 disproved re-encoding; only Flow's INVALID_ARGUMENT blames the file (#1917).
        assert "re-encod" not in hint.lower()
        assert "ffmpeg" not in hint
    if next_action == "reconcile":
        # Reconciling needs the run-unique name Flow lists the upload under, quoted so a
        # name with brackets or spaces survives (#1917).
        assert re.search(r'\(upload="01-pre-submit-[0-9a-f]{8}\.png"\)', str(ei.value))
        # The refusal hint (re-encode the file) would contradict reconcile (#1917).
        assert "check the project" in hint
        assert "ffmpeg" not in hint
        # An unbound upload is in no local catalog, so no flag can take its id (#1917).
        assert "<media id>" not in hint
        assert "re-run" in hint
    if next_action == "retry":
        # A retryable error must not send the caller to look for a blocker by hand (#1917).
        assert "re-run" in hint
        # A multi-upload run re-uploads what it already stored (#1917).
        assert "earlier in this run are already in the project" in hint
        assert "modal" not in hint
        assert "dialog" not in hint
    if str(reply).startswith("declined:") and reply != "declined:none":
        assert f"gRPC code {str(reply).partition(':')[2]}" in str(ei.value)
    if reply == "declined:none":
        assert "no gRPC code" in str(ei.value)


async def test_attach_is_reference_not_found_when_the_picker_lists_no_such_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_upload_frame, "FRAME_PICKER_OPEN_S", 0.1)
    page = FakePage()
    page.dom.picker_options = ["Blue sphere on table"]
    page.dom.picker_lists_upload = False  # Flow took the upload and never listed it
    path = _png(tmp_path)
    with pytest.raises(ReferenceNotFoundError, match=re.escape(path.stem)):
        await MigratedComposer().attach_start_frame(page, PROJ, path)
    assert EXIT_CODE_MAP[ReferenceNotFoundError] == 32
    assert page.dom.picked == [] and not page.dom.chip_bound


async def test_attach_is_selector_drift_when_the_chip_stays_empty_after_the_pick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_upload_frame, "FRAME_THUMB_VISIBLE_S", 0.1)
    page = FakePage()
    page.dom.chip_binds = False
    with pytest.raises(UiSelectorDriftError, match="chip"):
        await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    # The exact name is free here, and a stale look-alike must still be a failure.
    assert page.dom.picked == [page.dom.chosen_files[0]]  # the pick happened; not the bind


async def test_attach_searches_again_when_the_upload_is_not_indexed_yet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """denon82, 2026-09-05: two runs missed the fresh upload within 8 s on a project
    with 30+ assets and a third listed it — the picker search is server-side. A
    miss is re-searched from a fresh popover before it is a refusal."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_upload_frame, "FRAME_PICKER_OPEN_S", 0.05)
    monkeypatch.setattr(_mc_upload_frame, "FRAME_SEARCH_RETRY_PAUSE_S", 0.01)
    page = FakePage()
    page.dom.picker_lists_after_searches = 1  # listed on the second search only
    media_id = await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    assert media_id == MEDIA_UP and page.dom.picker_searches == 2 and page.dom.chip_bound


async def test_attach_gives_up_after_the_search_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.api.transports import migrated_composer
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_upload_frame, "FRAME_PICKER_OPEN_S", 0.05)
    monkeypatch.setattr(_mc_upload_frame, "FRAME_SEARCH_RETRY_PAUSE_S", 0.01)
    page = FakePage()
    page.dom.picker_lists_after_searches = 99
    with pytest.raises(ReferenceNotFoundError, match="nothing"):
        await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    assert page.dom.picker_searches == migrated_composer.FRAME_SEARCH_ATTEMPTS


async def test_attach_is_unambiguous_even_when_the_library_holds_the_same_file(
    tmp_path: Path,
) -> None:
    """#792: a re-run of the same keyframe used to leave N identical library entries and
    the name search bound a stale one — the submit-body check then fired with `eb1hJf
    does not carry the uploaded start frame`. The upload is now run-unique, so prior
    copies of the very same file name cannot be matched at all."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    name = "01-pre-submit.png"
    page.dom.picker_options = [name, name, "Blue sphere on table"]  # two earlier runs
    media_id = await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path, name))
    staged = page.dom.chosen_files[0]
    assert media_id == MEDIA_UP
    assert page.dom.picked == [staged] and staged != name
    assert name not in page.dom.picked  # never one of the two stale look-alikes


def test_unique_display_name_keeps_the_stem_and_never_repeats(tmp_path: Path) -> None:
    """The one function both attach paths route their naming through (#792)."""
    from gflow_cli.api.transports.migrated_composer import _unique_display_name

    src = _png(tmp_path, "hero shot.png")
    seen = {_unique_display_name(src) for _ in range(3)}
    assert len(seen) == 3, seen
    for name in seen:
        assert re.fullmatch(r"hero shot-[0-9a-f]{8}\.png", name), name


async def test_r2v_references_upload_run_unique_names_and_mention_those(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#792's sibling: r2v finds its references by the SAME display-name lookup, and
    reference images are re-used across runs by design — so the duplicate-name hazard is
    if anything worse there. Fixed once in `_staged_upload`, not twice."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    mentioned: list[str] = []

    async def _fake_mention(self: Any, page: Any, name: str, *, expect_chips: int) -> None:
        mentioned.append(name)

    monkeypatch.setattr(MigratedComposer, "_mention_by_name", _fake_mention)
    monkeypatch.setattr(MigratedComposer, "clear_composer", AsyncMock())
    page = FakePage()
    refs = (_png(tmp_path, "a.png"), _png(tmp_path, "b.png"))
    await MigratedComposer().attach_references(page, PROJ, refs)

    uploaded = list(page.dom.chosen_files)
    assert [Path(u).stem.rsplit("-", 1)[0] for u in uploaded] == ["a", "b"]
    assert uploaded == mentioned  # mentioned by what was UPLOADED, not by the source name
    assert "a.png" not in uploaded and "b.png" not in uploaded


async def test_attach_clicks_the_pickers_confirm_when_the_pick_does_not_commit(
    tmp_path: Path,
) -> None:
    """#792, the reporter's cohort: the option click no longer closes the picker — it
    waits for its own "Add to prompt". gflow used to sit out FRAME_COMMIT_HIDDEN_S and
    raise selector drift with the asset already picked."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.picker_needs_confirm = True
    with capture_logs() as logs:
        media_id = await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    assert media_id == MEDIA_UP
    assert page.dom.confirm_clicks == 1
    assert page.dom.chip_bound and not page.dom.picker_open
    assert "migrated.frame_confirm_clicked" in [e["event"] for e in logs]


async def test_attach_says_so_when_the_confirm_was_clicked_and_the_picker_stayed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The third outcome, and the one docs/MCP.md 6.2 tells operators to triage on: the
    confirm existed, took the click, and the picker still would not commit. Nothing had
    ever produced that string before this test — the fake closed the picker
    unconditionally on a confirm click, which is the same shortcut, one button over."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_upload_frame, "FRAME_COMMIT_GRACE_S", 0.05)
    monkeypatch.setattr(_mc_upload_frame, "FRAME_COMMIT_HIDDEN_S", 0.05)
    page = FakePage()
    page.dom.picker_needs_confirm = True
    page.dom.picker_confirm_commits = False
    with pytest.raises(UiSelectorDriftError, match="even after its confirm was clicked"):
        await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    assert page.dom.confirm_clicks == 1  # it WAS clicked; the picker simply ignored it


async def test_attach_says_so_when_the_picker_neither_commits_nor_offers_a_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The confirm is a cohort observation, not a contract. When it is absent AND the
    pick does not commit, the error must say which of the two it was — otherwise the
    next cohort drift reads as the one we already fixed."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_upload_frame, "FRAME_COMMIT_GRACE_S", 0.05)
    monkeypatch.setattr(_mc_upload_frame, "FRAME_COMMIT_HIDDEN_S", 0.05)
    page = FakePage()
    page.dom.picker_needs_confirm = True
    page.dom.picker_has_confirm = False
    with pytest.raises(UiSelectorDriftError, match="carries no confirm"):
        await MigratedComposer().attach_start_frame(page, PROJ, _png(tmp_path))
    assert page.dom.confirm_clicks == 0


def _i2v_body(media_id: str = MEDIA_UP, key: str = "veo_3_1_i2v_lite") -> str:
    return f'f.req=[[["eb1hJf","[\\"{key}\\",\\"{media_id}\\",\\"{PROJ}\\"]",null,"generic"]]]'


def _interp_body(
    start_id: str = MEDIA_UP,
    end_id: str = END_UP,
    key: str = "veo_3_1_interpolation_lite",
) -> str:
    """The captured nprQif shape: rpc in f.req, interpolation key, both frame ids."""
    return (
        f'f.req=[[["nprQif","[\\"a prompt\\",\\"{key}\\",1,null,'
        f'[null,\\"{start_id}\\"],[null,\\"{end_id}\\"],\\"{PROJ}\\"]",null,"generic"]]]'
    )


async def test_submit_accepts_eb1hjf_as_the_i2v_submit_rpc() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_request = ("eb1hJf", _i2v_body())
    page.scripted_responses = [
        (_batch_url("eb1hJf"), _frame("eb1hJf", [None, 881, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
    ]
    started: list[Any] = []
    with capture_logs() as logs:
        rec = await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=started.append,
            project_id=PROJ,
            expect_media_id=MEDIA_UP,
        )
    assert rec.is_done and rec.media_id == MEDIA and started[0].media_id == MEDIA
    observed = next(e for e in logs if e["event"] == "migrated.submit_observed")
    assert observed["rpc"] == "eb1hJf"
    assert page.listeners("request") == [] and page.listeners("response") == []


async def test_submit_observes_the_interpolation_rpc_from_the_request_body() -> None:
    """Start+end submits travel on nprQif with the rpc name in f.req, not the URL
    (captured 2026-09-16, #639): the observer routes by body, asserts the
    interpolation key and both frame ids, then reads the standard CAE reply."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_request = (None, _interp_body())
    page.scripted_responses = [
        (_batch_url("nprQif"), _frame("nprQif", [None, 9312, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("jwpduf"), _frame("jwpduf", [None, 9312, [[_record(2)]]])),
        (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
    ]
    started: list[Any] = []
    with capture_logs() as logs:
        rec = await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=started.append,
            project_id=PROJ,
            expect_media_id=MEDIA_UP,
            expect_end_media_id=END_UP,
        )
    assert rec.is_done and rec.video_url == VIDEO_URL and started[0].media_id == MEDIA
    observed = next(e for e in logs if e["event"] == "migrated.submit_observed")
    assert observed["rpc"] == "nprQif"
    assert page.listeners("request") == [] and page.listeners("response") == []


async def test_interpolation_submit_missing_the_end_frame_is_a_wire_format_error() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_request = (None, _interp_body(end_id=MEDIA))  # some other asset
    page.scripted_responses = [
        (_batch_url("nprQif"), _frame("nprQif", [None, 9312, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
    ]
    with pytest.raises(WireFormatError, match="end frame") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=None,
            project_id=PROJ,
            expect_media_id=MEDIA_UP,
            expect_end_media_id=END_UP,
        )
    assert "nprQif" in ei.value.route


async def test_interpolation_submit_on_a_start_only_run_is_refused() -> None:
    """nprQif without a bound end frame is a billing mismatch, not a run to adopt."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_request = (None, _interp_body())
    page.scripted_responses = [
        (_batch_url("nprQif"), _frame("nprQif", [None, 9312, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
    ]
    with pytest.raises(WireFormatError, match="no bound end frame") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=None,
            project_id=PROJ,
            expect_media_id=MEDIA_UP,
        )
    assert "nprQif" in ei.value.route


def test_interpolation_body_problem_names_what_is_wrong() -> None:
    from gflow_cli.api.transports.migrated_composer import _interpolation_body_problem

    ok = _interp_body()
    assert _interpolation_body_problem(ok, "nprQif", MEDIA_UP, END_UP) is None
    missing_end = _interpolation_body_problem(
        _interp_body(end_id=MEDIA), "nprQif", MEDIA_UP, END_UP
    )
    assert missing_end is not None and "end frame" in missing_end and END_UP in missing_end
    wrong_key = _interpolation_body_problem(
        _interp_body(key="veo_3_1_t2v_lite"), "nprQif", MEDIA_UP, END_UP
    )
    assert wrong_key is not None and "expected an interpolation" in wrong_key
    omni = _interpolation_body_problem(
        _interp_body(key="omni_flash_i2v_4s_first_last"), "nprQif", MEDIA_UP, END_UP
    )
    assert omni is None
    no_end_bound = _interpolation_body_problem(ok, "nprQif", MEDIA_UP, None)
    assert no_end_bound is not None and "no bound end frame" in no_end_bound
    unreadable = _interpolation_body_problem("", "nprQif", MEDIA_UP, END_UP)
    assert unreadable is not None and "could not be read" in unreadable


_REAL_KEY = "veo_3_1_interpolation_lite"
#: (prompt, ensure_ascii of the body). Short prompts and a prompt equal to the real key are
#: the ones a blind ``replace`` would cut text out of the key with.
_PROMPTS_IN_A_BODY = [
    ("dolly in, veo_3 style", True),
    ("veo_3_1_i2v_s_fast_6s", True),
    ('dolly "in"\nveo_3 style, C:\\clips', True),
    ("caf\u00e9 \u65e5\u672c veo_3 style", True),
    ("caf\u00e9 \u65e5\u672c veo_3 style", False),  # raw UTF-8, as the browser sends it
    *[(short, True) for short in ("veo", "a", "i2v", "_", "fl", "fast", "3_1", "lite")],
    (_REAL_KEY, True),
]


def _body_carrying(prompt: str, key: str, *, ensure_ascii: bool = True) -> str:
    """The nprQif body with ``prompt`` in it as Flow sends it: JSON inside JSON."""
    once = json.dumps(prompt, ensure_ascii=ensure_ascii)[1:-1]
    carried = json.dumps(once, ensure_ascii=ensure_ascii)[1:-1]
    return _interp_body(key=key).replace("a prompt", carried)


@pytest.mark.parametrize(("prompt", "ensure_ascii"), _PROMPTS_IN_A_BODY)
async def test_a_prompt_that_reads_like_a_model_key_does_not_decide_the_start_end_guard(
    prompt: str, ensure_ascii: bool
) -> None:
    """#1596: the prompt precedes the key in the body; its tokens are not the key, and a
    short prompt must not cut text out of the real key either."""
    page = FakePage()
    page.dom.prompt = prompt
    page.scripted_responses = [
        (_batch_url("nprQif"), _frame("nprQif", [None, 9312, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
    ]

    async def submit(key: str) -> Any:
        page.scripted_request = (None, _body_carrying(prompt, key, ensure_ascii=ensure_ascii))
        return await migrated_composer._submit_video_with_evidence(
            migrated_composer.MigratedComposer(),
            page,
            _t2v(prompt=prompt),
            poll_timeout_s=2.0,
            project_id=PROJ,
            on_started=None,
            quoted_credits=None,
            expect_media_id=MEDIA_UP,
            expect_end_media_id=END_UP,
            reference_ids=(),
            entity_ids=(),
        )

    rec = await submit(_REAL_KEY)
    assert rec.is_done
    with pytest.raises(WireFormatError, match="expected an interpolation") as ei:
        await submit("veo_3_1_t2v_lite")
    assert "veo_3_1_t2v_lite" in ei.value.detail


@pytest.mark.parametrize(("prompt", "ensure_ascii"), _PROMPTS_IN_A_BODY)
def test_i2v_and_r2v_guards_read_the_key_without_the_prompt(
    prompt: str, ensure_ascii: bool
) -> None:
    from gflow_cli.api.transports._mc_common import _i2v_body_problem, _r2v_body_problem

    def body(typed: str, key: str) -> str:
        carried = _body_carrying(typed, key, ensure_ascii=ensure_ascii)
        return carried.replace(END_UP, MEDIA_UP)

    # Valid runs: the prompt alone, however short, leaves the real key intact.
    assert (
        _i2v_body_problem(body(prompt, "veo_3_1_i2v_s_fast"), "eb1hJf", MEDIA_UP, prompt=prompt)
        is None
    )
    assert (
        _r2v_body_problem(body(prompt, "veo_3_1_r2v_lite"), "eb1hJf", (MEDIA_UP,), prompt=prompt)
        is None
    )
    # Wrong runs: a prompt carrying the right marker cannot pass a wrong key.
    for guard, marker, key, ids in (
        (_i2v_body_problem, "_i2v_", "veo_3_1_t2v_lite", MEDIA_UP),
        (_r2v_body_problem, "_r2v_", "veo_3_1_t2v_lite", (MEDIA_UP,)),
    ):
        typed = f"{prompt} {marker}"
        assert guard(body(typed, key), "eb1hJf", ids, prompt=typed) is not None


def test_the_guard_accepts_exactly_the_recorded_keys_that_require_an_end_image() -> None:
    """Flow's own catalogue says which keys take an end frame; the guard must agree (#1583)."""
    from gflow_cli.api.transports.migrated_composer import _interpolation_body_problem

    catalogue = Path(__file__).parents[1] / "fixtures" / "project_initial_data_extend_models.json"
    needs_end: dict[str, bool] = {}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("key"), str) and "requirements" in node:
                groups: list[list[str]] = node["requirements"]
                needs_end[node["key"]] = any("VIDEO_REQUIREMENT_END_IMAGE" in g for g in groups)
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(json.loads(catalogue.read_text(encoding="utf-8")))
    assert sum(needs_end.values()) >= 16, "the catalogue lost its start+end keys"
    accepted = {
        key: _interpolation_body_problem(_interp_body(key=key), "nprQif", MEDIA_UP, END_UP) is None
        for key in needs_end
    }
    assert accepted == needs_end


@pytest.mark.parametrize(
    "key",
    [
        # Measured 2026-11-08 on denon82 (docs/superpowers/spikes/2026-11-08-omni12-...):
        "macaron_cookie_i2v_fl_8s_360p",  # Omni 1.2 at 360p
        "macaron_cookie_i2v_fl_8s",  # Omni 1.2 at 720p (no resolution suffix)
        "omni_flash_i2v_8s_first_last_360p",  # Omni 1.1, the same run's control
    ],
)
def test_interpolation_body_problem_accepts_every_measured_start_end_key(key: str) -> None:
    """#1178: Omni 1.2 sends `*_i2v_fl_*`; refusing it exits 7 on a run Flow bills."""
    from gflow_cli.api.transports.migrated_composer import _interpolation_body_problem

    assert _interpolation_body_problem(_interp_body(key=key), "nprQif", MEDIA_UP, END_UP) is None


def test_an_omni_12_start_end_key_still_needs_both_frames() -> None:
    from gflow_cli.api.transports.migrated_composer import _interpolation_body_problem

    body = _interp_body(key="macaron_cookie_i2v_fl_8s_360p", end_id=MEDIA)
    problem = _interpolation_body_problem(body, "nprQif", MEDIA_UP, END_UP)
    assert problem is not None and "end frame" in problem


async def test_interpolation_reply_on_a_bare_batchexecute_url_resolves() -> None:
    """The captured interpolation reply shape: a `batchexecute` POST with NO
    `rpcids` query param, whose frame names `nprQif`. `parse_frames` recovers the
    id from the frame, so the response handler must let a param-less URL through
    instead of filtering it out. Measured 2026-09-17 (spike: end-frame submit
    contract) — the omni key is what this cohort sends."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    end = "77777777-7777-4777-8777-777777777777"
    body = (
        f'f.req=[[["nprQif","[\\"omni_flash_i2v_8s_first_last\\",\\"{MEDIA_UP}\\",'
        f'\\"{end}\\"]",null,"generic"]]]'
    )
    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_request = ("nprQif", body)
    page.scripted_responses = [
        (_batch_bare_url(), _frame("nprQif", [None, 881, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
    ]
    started: list[Any] = []
    with capture_logs() as logs:
        rec = await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=started.append,
            project_id=PROJ,
            expect_media_id=MEDIA_UP,
            expect_end_media_id=end,
        )
    assert rec.is_done and rec.media_id == MEDIA and started[0].media_id == MEDIA
    observed = next(e for e in logs if e["event"] == "migrated.submit_observed")
    assert observed["rpc"] == "nprQif"
    assert page.listeners("request") == [] and page.listeners("response") == []


async def test_submit_on_an_unwatched_rpc_is_never_adopted() -> None:
    """Adoption-by-content was removed: an unwatched rpcid whose body merely LOOKS
    like ours must not become our submit. It is recorded in the timeout diagnostic
    and nothing else — a named timeout beats a hard failure on a billed run."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    end = "77777777-7777-4777-8777-777777777777"
    body = (
        f'f.req=[[["QxJxZz","[\\"veo_3_1_i2v_lite\\",\\"{MEDIA_UP}\\",'
        f'\\"{end}\\"]",null,"generic"]]]'
    )
    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_request = ("QxJxZz", body)
    page.scripted_responses = [
        (_batch_url("QxJxZz"), _frame("QxJxZz", [None, 881, [[MEDIA]], [[_record(6)]]])),
    ]
    with pytest.raises(TransportTimeoutError) as excinfo:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=None,
            project_id=PROJ,
            expect_media_id=MEDIA_UP,
            expect_end_media_id=end,
        )
    assert "QxJxZz" in str(excinfo.value)
    assert page.listeners("request") == [] and page.listeners("response") == []


async def test_submit_timeout_names_request_rpcids_too() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    # A request went out on an rpcid nobody watches and nothing answered: the
    # timeout must name the request side, not just heard replies (issue #639).
    page.scripted_request = ("QwErTy", "unrelated-poll-body")
    page.scripted_responses = []
    with pytest.raises(TransportTimeoutError, match="rpcs seen: QwErTy") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=0.3,
            on_started=None,
            project_id=PROJ,
            expect_media_id=MEDIA_UP,
        )
    assert "QwErTy" in str(ei.value)


async def test_submit_body_without_the_bound_media_id_is_wire_format_error() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_request = ("eb1hJf", _i2v_body(media_id=MEDIA))  # some other asset
    page.scripted_responses = [  # the app still answers: the error must win anyway
        (_batch_url("eb1hJf"), _frame("eb1hJf", [None, 881, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
    ]
    with pytest.raises(WireFormatError, match=MEDIA_UP) as ei:
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=2.0, on_started=None, project_id=PROJ, expect_media_id=MEDIA_UP
        )
    assert EXIT_CODE_MAP[WireFormatError] == 7 and "eb1hJf" in ei.value.route


def test_i2v_body_problem_requires_the_bound_end_frame_when_expected() -> None:
    from gflow_cli.api.transports.migrated_composer import _i2v_body_problem

    start, end = MEDIA_UP, "77777777-7777-4777-8777-777777777777"

    def body(*ids: str) -> str:
        inner = ",".join(f'"{i}"' for i in ids)
        return f'f.req=[[["eb1hJf","[\\"veo_3_1_i2v_lite\\",{inner}]",null,"generic"]]]'

    assert _i2v_body_problem(body(start, end), "eb1hJf", start, end_media_id=end) is None
    assert _i2v_body_problem(body(start), "eb1hJf", start) is None
    problem = _i2v_body_problem(body(start), "eb1hJf", start, end_media_id=end)
    assert problem is not None and "end frame" in problem and end in problem


async def test_submit_body_that_cannot_be_read_is_named_as_such() -> None:
    """An unreadable body must not be reported as "a text-to-video key" — that is a
    different fault with a different fix."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_request = ("eb1hJf", None)  # Playwright's post_data raised
    page.scripted_responses = [
        (_batch_url("eb1hJf"), _frame("eb1hJf", [None, 881, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
    ]
    with pytest.raises(WireFormatError, match="could not be read"):
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=2.0, on_started=None, project_id=PROJ, expect_media_id=MEDIA_UP
        )


async def test_submit_body_with_a_t2v_key_is_wire_format_error() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    # the labs #125 twin: chips empty at submit time, the app goes out as t2v
    page.scripted_request = ("YhhmEf", _i2v_body(key="veo_3_1_t2v_lite"))
    page.scripted_responses = [
        (_batch_url("YhhmEf"), _frame("YhhmEf", [None, 881, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
    ]
    with pytest.raises(WireFormatError, match="t2v"):
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=2.0, on_started=None, project_id=PROJ, expect_media_id=MEDIA_UP
        )


async def test_submit_body_assertion_is_off_for_t2v() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_request = ("YhhmEf", _i2v_body(media_id="", key="veo_3_1_t2v_lite"))
    page.scripted_responses = [
        (_batch_url("YhhmEf"), _frame("YhhmEf", [None, 881, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
    ]
    rec = await MigratedComposer().submit_and_observe(
        page, poll_timeout_s=2.0, on_started=None, project_id=PROJ
    )
    assert rec.is_done and page.listeners("request") == []


REF_A = "77777777-7777-4777-8777-777777777777"
REF_B = "88888888-8888-4888-8888-888888888888"


def _r2v_body(*ids: str, key: str = "veo_3_1_r2v_lite_low_priority") -> str:
    packed = ",".join(f'\\"{i}\\"' for i in ids)
    return f'f.req=[[["MZZa6b","[\\"{key}\\",{packed},\\"{PROJ}\\"]",null,"generic"]]]'


def _r2v_replies() -> list[tuple[str, str]]:
    return [
        (_batch_url("MZZa6b"), _frame("MZZa6b", [None, 881, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
    ]


async def test_submit_arms_the_body_assertion_on_the_r2v_path() -> None:
    """The round trip, not the unit: drive the real `submit_and_observe` with a body that
    dropped a reference and assert `_r2v_body_problem` actually fired. Calling that helper
    directly proves it is correct; only this proves it RUNS. It did not — the listener was
    registered under `expect_media_id is not None`, which is never true for r2v, so the
    check was unreachable in a live run while every unit test stayed green."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a woman holding the product"
    page.scripted_request = ("MZZa6b", _r2v_body(REF_A))  # REF_B never made it
    page.scripted_responses = _r2v_replies()  # the app answers anyway; the error must win
    with pytest.raises(WireFormatError, match=REF_B) as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=None,
            project_id=PROJ,
            expect_reference_ids=(REF_A, REF_B),
        )
    assert "missing 1 of 2" in str(ei.value)
    assert "MZZa6b" in ei.value.route and EXIT_CODE_MAP[WireFormatError] == 7


async def test_submit_on_the_r2v_path_names_a_t2v_key_as_the_lost_references() -> None:
    """The expensive shape: the picker closed having inserted nothing, so the app submits
    as plain text-to-video and Flow bills a clip with none of the references on it."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a woman holding the product"
    page.scripted_request = ("MZZa6b", _r2v_body(REF_A, REF_B, key="veo_3_1_lite_low_priority"))
    page.scripted_responses = _r2v_replies()
    with pytest.raises(WireFormatError, match="no reference was bound") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=None,
            project_id=PROJ,
            expect_reference_ids=(REF_A, REF_B),
        )
    # MODEL_KEY has to match an r2v-shaped key too, or the diagnostic reports "no model
    # key" for the one mode it was added to serve.
    assert "veo_3_1_lite_low_priority" in str(ei.value)


async def test_submit_r2v_with_every_reference_in_the_body_proceeds() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a woman holding the product"
    page.scripted_request = ("MZZa6b", _r2v_body(REF_A, REF_B))
    page.scripted_responses = _r2v_replies()
    rec = await MigratedComposer().submit_and_observe(
        page,
        poll_timeout_s=2.0,
        on_started=None,
        project_id=PROJ,
        expect_reference_ids=(REF_A, REF_B),
    )
    assert rec.is_done and rec.media_id == MEDIA
    assert page.listeners("request") == [] and page.listeners("response") == []


async def test_ensure_editor_dismisses_a_dialog_before_waiting_for_the_trigger() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.dialog_present = True  # the "Get started" changelog modal on first visit
    with capture_logs() as logs:
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=1.0)
    assert page.dom.dialog_closed == 1 and not page.dom.dialog_present
    assert "migrated.dialog_dismissed" in [e["event"] for e in logs]


async def test_ensure_editor_without_a_dialog_is_unchanged() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    with capture_logs() as logs:
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=1.0)
    assert page.dom.dialog_closed == 0
    assert "migrated.dialog_dismissed" not in [e["event"] for e in logs]


# --- #749: agent mode hides the settings trigger ----------------------------
# Measured 2026-09-08 on two accounts: the chip is `button.agent-mode-chip[aria-pressed]`,
# and pressed it puts a bare `hidden` on `.settings-trigger-button`. Flow remembers it per
# account, so without this the account is broken for every run until someone clicks the
# chip back in a browser.


async def test_ensure_editor_leaves_agent_mode_before_waiting_for_the_trigger() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.agent_mode = True
    with capture_logs() as logs:
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=1.0)
    assert page.dom.agent_chip_clicks == 1
    assert not page.dom.agent_mode
    assert "migrated.agent_mode_exited" in [e["event"] for e in logs]


async def test_ensure_editor_does_not_touch_the_chip_in_classic_mode() -> None:
    """The control. A recovery that fires unconditionally would click the chip INTO
    agent mode on every healthy run — the same bug, mirrored."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    with capture_logs() as logs:
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=1.0)
    assert page.dom.agent_chip_clicks == 0
    assert not page.dom.agent_mode
    assert "migrated.agent_mode_exited" not in [e["event"] for e in logs]


async def test_ensure_editor_names_agent_mode_when_the_chip_will_not_toggle_off() -> None:
    """Not observed on our accounts — but if Flow pins the mode, the user must be told
    THAT, not "file a frontend-drift bug"."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.agent_mode = True
    page.dom.agent_chip_sticks = True
    with pytest.raises(UiSelectorDriftError) as exc:
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=0.2)
    assert page.dom.agent_chip_clicks == 1
    assert "agent mode" in str(exc.value).casefold()


async def test_ensure_editor_does_not_claim_agent_mode_when_the_probe_itself_fails() -> None:
    """An unreadable page is ordinary drift. Claiming "you were in agent mode" on the
    strength of a query that never answered sends the user to fix a mode they may never
    have been in."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.agent_mode = True
    page.dom.agent_chip_probe_raises_from = 0
    with capture_logs() as logs, pytest.raises(UiSelectorDriftError) as exc:
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=0.2)
    assert page.dom.agent_chip_clicks == 0
    assert "agent mode" not in str(exc.value).casefold()
    assert "migrated.agent_mode_probe_failed" in [e["event"] for e in logs]


async def test_ensure_editor_still_names_agent_mode_when_the_chip_click_fails() -> None:
    """The mirror of the above: the chip WAS found, so agent mode is confirmed whether or
    not the click landed. But a click that never landed changed nothing, so the message
    must say THAT — "the chip was clicked to leave it" sends a user to toggle a chip when
    a modal was covering it — and the run must not wait AGENT_RECOVERY_S for a trigger it
    knows was never asked to change. The click's own exception is chained, not truncated
    into a warning nobody reads."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.agent_mode = True
    page.dom.agent_chip_click_raises = True
    with capture_logs() as logs, pytest.raises(UiSelectorDriftError) as exc:
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=0.2)
    assert page.dom.agent_chip_clicks == 1
    assert "agent mode" in str(exc.value).casefold()
    assert "could not be clicked" in str(exc.value)
    assert "pinned" not in str(exc.value)
    assert isinstance(exc.value.__cause__, PlaywrightTimeoutError)
    assert "migrated.agent_mode_exit_failed" in [e["event"] for e in logs]


async def test_ensure_editor_names_the_agent_only_cohort_instead_of_drift(
    install_log_capture,
) -> None:
    """#799: the trigger is in the DOM under a bare `hidden` and there is NO chip.

    The DOM is identical to a pressed chip's (#749), which is why it once read as drift,
    and why the chip's ABSENCE is what separates them. Readiness now REPORTS the
    composer kind instead of raising, so the caller can route to the agent-only driver.
    """
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.agent_mode = True
    page.dom.agent_chip_present = False

    kind = await MigratedComposer().ensure_editor(page, "p1", timeout_s=0.2)

    assert kind == "agent_only"
    assert page.dom.agent_chip_clicks == 0
    events = [e["event"] for e in install_log_capture.entries]
    assert "migrated.agent_only_composer" in events


# --- #1374 / #1384: the agent panel, when the recovery cannot finish -------------------
# The happy paths run against a real CSS engine in test_agent_panel_recovery.py. These are
# the failures a static page cannot stage: a close that does not land, a panel that will
# not go away, a probe that stops answering, a second page that wins the race. Each of them
# must end as drift, never as a guessed agent-only verdict. An agent-only verdict writes
# account defaults and routes billed runs through the agent chat (#1369).


def _panel_open() -> FakePage:
    page = FakePage()
    page.dom.agent_mode = True
    page.dom.agent_panel_expanded = True
    return page


async def test_a_panel_that_mounts_after_the_first_look_is_not_called_agent_only() -> None:
    """Review finding: the panel close looks once. A panel that mounts after that look
    left no toggle and `tune` in reach, which read as #799's composer, the #1374 symptom.
    A visible panel must never be called agent-only; the gate re-enters and closes it."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = _panel_open()
    page.dom.agent_panel_mounts_late = True
    kind = await MigratedComposer().ensure_editor(page, "p1", timeout_s=6.0)
    assert kind == "classic"
    assert page.dom.agent_panel_close_clicks == 1
    assert not page.dom.agent_mode


async def test_a_panel_close_that_does_not_land_is_drift_not_agent_only() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = _panel_open()
    page.dom.agent_panel_close_raises = True
    with pytest.raises(UiSelectorDriftError) as exc:
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=0.2)
    assert page.dom.agent_panel_close_clicks == 1
    assert page.dom.agent_chip_clicks == 0
    assert "agent-only" not in str(exc.value).casefold()


async def test_a_panel_that_will_not_close_is_drift_after_one_close() -> None:
    """A close that lands but leaves the panel up must not be retried on every re-entry."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = _panel_open()
    page.dom.agent_panel_sticks = True
    with pytest.raises(UiSelectorDriftError) as exc:
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=0.2)
    assert page.dom.agent_panel_close_clicks == 1
    assert "agent-only" not in str(exc.value).casefold()


async def test_an_unreadable_toggle_after_the_panel_close_is_drift(
    install_log_capture,
) -> None:
    """Guard (also drift before the fix): unknown is not absent. The panel closes, and then
    no toggle probe answers at all."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = _panel_open()
    page.dom.agent_chip_probe_raises_from = 0
    with pytest.raises(UiSelectorDriftError) as exc:
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=0.2)
    assert "agent-only" not in str(exc.value).casefold()
    events = [e["event"] for e in install_log_capture.entries]
    assert "migrated.agent_only_composer" not in events


async def test_a_toggle_another_page_already_turned_off_is_classic_not_blocked() -> None:
    """Two pages on one profile: ours read the toggle pressed, the other page's click won,
    and ours finds nothing to click. The trigger is visible now, so this run is healthy."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.agent_mode = True
    page.dom.agent_mode_left_elsewhere = True
    assert await MigratedComposer().ensure_editor(page, "p1", timeout_s=1.0) == "classic"
    assert page.dom.agent_chip_clicks == 1


async def test_leaving_agent_mode_is_a_warning_that_flow_remembers_it(install_log_capture) -> None:
    """gflow changes a setting Flow keeps for the account; the user has to be able to see
    that without turning on debug logs (#1374)."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = _panel_open()
    await MigratedComposer().ensure_editor(page, "p1", timeout_s=1.0)
    exited = [e for e in install_log_capture.entries if e["event"] == "migrated.agent_mode_exited"]
    assert exited, "no agent_mode_exited event"
    assert exited[0]["log_level"] == "warning"
    # Measured: the state persists across reloads of the project. Whether it is per
    # account or per project is not measured, so the note claims neither.
    assert "across reloads" in exited[0]["note"]


async def test_a_blocked_recovery_tells_the_user_what_to_do_on_either_build() -> None:
    """The old message named a chip, which the 2026-11-20 build no longer has, and could not
    be followed while the panel was open."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = _panel_open()
    page.dom.agent_panel_close_raises = True
    with pytest.raises(UiSelectorDriftError) as exc:
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=0.2)
    message = str(exc.value)
    assert "close the agent panel" in message
    assert "switch Agent off" in message
    assert "Agent chip" not in message


async def test_ensure_editor_reports_classic_on_a_healthy_composer() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    assert await MigratedComposer().ensure_editor(FakePage(), "p1", timeout_s=1.0) == "classic"


async def test_ensure_editor_reports_classic_after_leaving_agent_mode() -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.agent_mode = True
    assert await MigratedComposer().ensure_editor(page, "p1", timeout_s=1.0) == "classic"


async def test_ensure_editor_does_not_claim_the_cohort_from_an_unreadable_page(
    install_log_capture,
) -> None:
    """The fail-closed half of the discriminator (council D4 — it was uncovered).

    `_agent_chip_pressed` already returns None on an unreadable page, which reaches
    the same `"absent"` branch as a genuinely chip-less one. So the cohort probe has
    to fail closed too, or a closed/detached page would be reported as somebody
    else's composer. Here the pressed-probe answers and the any-state probe goes
    dark: the run must come out as ordinary drift, not exit 25.
    """
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.agent_mode = True
    page.dom.agent_chip_present = False
    page.dom.agent_chip_probe_raises_from = 1  # answers the pressed read, dark for ANY

    with pytest.raises(UiSelectorDriftError) as exc:
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=0.2)

    assert "agent-only" not in str(exc.value).casefold()
    assert page.dom.agent_chip_clicks == 0
    events = [e["event"] for e in install_log_capture.entries]
    assert "migrated.agent_only_probe_failed" in events
    assert "migrated.agent_only_composer" not in events


async def test_ensure_editor_still_reports_drift_when_the_trigger_is_gone_entirely() -> None:
    """The discriminator is present-but-hidden, not merely "not visible".

    A trigger that has left the DOM is a renamed or restructured selector — our bug,
    filed against us — and must not be dressed up as somebody else's cohort.
    """
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.agent_mode = True
    page.dom.agent_chip_present = False
    page.dom.trigger_present = False

    with pytest.raises(UiSelectorDriftError) as exc:
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=0.2)
    assert "agent-only" not in str(exc.value).casefold()
    assert page.dom.agent_chip_clicks == 0


async def test_ensure_editor_reports_drift_once_agent_mode_is_actually_off() -> None:
    """The chip clicked, the mode left, and the trigger STILL missing — a real
    selector-drift bug someone should file. A pinned-mode message written without reading
    `aria-pressed` back would bury it behind an account setting the driver just changed."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.agent_mode = True
    page.dom.trigger_present = False  # gone for real, not merely hidden
    with pytest.raises(UiSelectorDriftError) as exc:
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=0.2)
    assert page.dom.agent_chip_clicks == 1
    assert not page.dom.agent_mode
    assert "ordinary selector drift" in str(exc.value)
    assert "pinned" not in str(exc.value)


async def test_open_pane_names_agent_mode_when_the_mode_flips_after_readiness() -> None:
    """#749 at the second gate. `ensure_editor` passed, then the mode flipped: a `count()`
    guard sees the still-present trigger, clicks the hidden element, and the run dies as a
    bare Playwright timeout with no exit code and no mention of the mode."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    composer = MigratedComposer()
    await composer.ensure_editor(page, "p1", timeout_s=1.0)
    page.dom.agent_mode = True
    with pytest.raises(UiSelectorDriftError) as exc:
        await composer.apply_video_settings(page, _t2v())
    assert "agent mode" in str(exc.value).casefold()


async def test_ensure_editor_will_not_call_it_drift_when_the_chip_cannot_be_read_back() -> None:
    """The mirror of the probe-failure case, and the one that bites harder. `False` and
    "could not answer" are the same value to a bool, but here the claim rides on the
    NEGATIVE: an account genuinely pinned in agent mode, on a page that went dark during
    the recovery wait, would be told the mode is off and to file a frontend-drift bug —
    the exact mis-routing this whole issue exists to stop, one inversion further on."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.agent_mode = True
    page.dom.agent_chip_sticks = True
    page.dom.agent_chip_probe_raises_from = 1  # answers once, dark by the read-back
    with pytest.raises(UiSelectorDriftError) as exc:
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=0.2)
    assert page.dom.agent_chip_clicks == 1
    assert "could not be read back" in str(exc.value)
    assert "ordinary selector drift" not in str(exc.value)
    assert "pinned" not in str(exc.value)


async def test_ensure_editor_reports_but_never_clicks_a_chip_pressed_beside_a_ready_trigger() -> (
    None
):
    """The unmeasured cohort: agent mode on, trigger visible anyway. The readiness gate
    passes, so nothing downstream would ever notice that `send_prompt` is about to type
    into the agent composer. It is recorded — and NOT clicked: a click here mutates a
    server-remembered account setting on a run that is otherwise healthy, and the same
    line fires right after a successful recovery, where a chip still reading pressed for
    one frame would toggle the account straight back into agent mode."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.agent_mode = True
    page.dom.agent_mode_hides_trigger = False
    with capture_logs() as logs:
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=1.0)
    events = [e["event"] for e in logs]
    assert "migrated.agent_mode_chip_pressed_while_ready" in events
    assert "migrated.editor_ready" in events
    assert page.dom.agent_chip_clicks == 0
    assert page.dom.agent_mode is True


async def test_ensure_editor_drift_message_does_not_blame_agent_mode_in_classic() -> None:
    """A trigger missing outright is ordinary drift — the agent-mode wording must not
    leak onto it, or the next reporter gets sent to the wrong place."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.trigger_present = False
    with pytest.raises(UiSelectorDriftError) as exc:
        await MigratedComposer().ensure_editor(page, "p1", timeout_s=0.2)
    assert "agent mode" not in str(exc.value).casefold()


# ----------------------------------------------------------------------------------
# submit_images_and_observe — the migrated image drive path.
#
# These mirror the video `submit_and_observe` cases above against the same FakePage.
# The path had no offline coverage at all: every image test mocked `run_images` away,
# so the branches that decide whether a run is TRUSTWORTHY — the route-error listener
# that refuses to report a text-only generation as i2i, and a non-200 submit — were
# reachable only from a live account.
# ----------------------------------------------------------------------------------


def _image_frame(reference: str | None = None) -> str:
    from tests.api.transports.test_migrated_images import image_payload

    return _frame("ogiZ0b", image_payload(reference=reference))


async def test_image_submit_decodes_the_ogiz0b_reply() -> None:
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a blue cup"
    page.scripted_responses = [(_batch_url("ogiZ0b"), _image_frame())]

    images = await MigratedComposer().submit_images_and_observe(
        page, GenerateImageRequest(prompt="a blue cup")
    )

    assert len(images) == 1
    assert images[0].fife_url.startswith("https://flow-content.google/image/")
    assert images[0].dimensions == (1376, 768)
    assert page.dom.submit_clicked == 1


async def test_the_migrated_reply_reports_no_model_because_it_carries_none() -> None:
    """#789: the `ogiZ0b` reply has no model field, so gflow must report none.

    Echoing `request.model` back made the catalogue assert an attribution nobody
    observed — and `recorder.py` persists it as `AssetRecord.model`, so `gflow
    data` reads the echo back as though Flow had confirmed it. That is the same
    class of claim #788 is about: a hidden picker can leave a *different* model
    selected, in which case the echo is not merely unverified but wrong, and it
    is the field a user would check to find out.
    """
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a blue cup"
    page.scripted_responses = [(_batch_url("ogiZ0b"), _image_frame())]

    images = await MigratedComposer().submit_images_and_observe(
        page, GenerateImageRequest(prompt="a blue cup")
    )

    assert images[0].model_name_type is None


@pytest.mark.parametrize("rpcids", ["ogiZ0b", "WuwhI,ogiZ0b"])  # batched: #1990
async def test_an_image_submit_missing_its_reference_is_refused_not_reported_as_i2i(
    rpcids: str,
) -> None:
    """The route-error listener is the only thing between a dropped upload and a
    plausible T2I result handed back as image-to-image. Flow answers 200 either way.
    """
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    missing = "44444444-4444-4444-8444-444444444444"
    page = FakePage()
    page.dom.prompt = "a blue cup"
    page.scripted_request = (rpcids, '[["ogiZ0b", "NARWHAL no-reference-here"]]')
    page.scripted_responses = [(_batch_url(rpcids), _image_frame())]

    with pytest.raises(WireFormatError) as info:
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup"), reference_ids=(missing,)
        )
    assert missing in str(info.value)


@pytest.mark.parametrize(
    ("reference_ids", "entity_ids", "guarded"),
    [((), (), False), ((), ("ent-1",), True), (("m-1",), (), True)],
)
async def test_the_submit_guard_is_installed_whenever_a_reference_is_expected(
    reference_ids: tuple[str, ...], entity_ids: tuple[str, ...], guarded: bool
) -> None:
    """A character-only run (#723) must be guarded too: without the route, a lost
    character or a stray media id would reach Flow instead of aborting the submit."""
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a blue cup"
    page.scripted_responses = [(_batch_url("ogiZ0b"), _image_frame())]
    routed: list[Any] = []

    async def spy(url: Any, _handler: Any) -> None:
        routed.append(url)

    page.route = spy  # type: ignore[method-assign]
    await MigratedComposer().submit_images_and_observe(
        page,
        GenerateImageRequest(prompt="a blue cup"),
        reference_ids=reference_ids,
        entity_ids=entity_ids,
    )
    assert bool(routed) is guarded


async def test_a_non_200_image_submit_is_a_wire_format_error_carrying_the_status() -> None:
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a blue cup"
    page.scripted_responses = [(_batch_url("ogiZ0b"), "", 500)]

    with pytest.raises(WireFormatError) as info:
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup")
        )
    assert "HTTP 500" in str(info.value)
    assert info.value.charged == "maybe"  # #1320: answered after the click


async def test_a_guarded_image_submit_the_route_aborts_reports_nothing_charged() -> None:
    """#1320: the request event fires before the route guard; the guard's abort, not the
    listener, decides, so an unsent image submit reads `no` / `retry`."""
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = RoutingPage()
    page.dom.prompt = "a blue cup"
    page.scripted_request = ("ogiZ0b", "")  # a body the guard cannot read
    with pytest.raises(WireFormatError) as ei:
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup"), reference_ids=("m-1",)
        )
    assert page.route_outcomes == ["abort"]
    assert (ei.value.charged, ei.value.resolved_next_action()) == ("no", "retry")


async def test_an_image_reply_that_never_arrives_is_a_timeout_not_a_hang(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "IMAGE_REPLY_BUDGET_S", 0.05)
    page = FakePage()
    page.dom.prompt = "a blue cup"
    page.scripted_responses = []  # Flow answers nothing

    with pytest.raises(TransportTimeoutError, match="ogiZ0b"):
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup")
        )


async def test_an_image_reply_timeout_after_the_click_is_not_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1010 count arm, run 3: no reply was read, yet the image was in the project."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable

    monkeypatch.setattr(_mc_submit_observe, "IMAGE_REPLY_BUDGET_S", 0.05)
    page = FakePage()
    page.dom.prompt = "a blue cup"
    with pytest.raises(TransportTimeoutError) as ei:
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup")
        )
    assert not is_retryable(ei.value)
    assert "project" in ei.value.remediation_hint


async def test_an_unreadable_image_submit_body_is_a_typed_not_retryable_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1010: the raw Playwright error reached the client's retry loop, which re-ran the
    billed submit. It must arrive typed, named, and marked not retryable — when no new
    tile on the grid recovers the image (#1075)."""
    from gflow_cli.api.transports import _mc_common
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable

    monkeypatch.setattr(_mc_common, "IMAGE_RECOVERY_S", 0.05)

    page = FakePage()
    page.dom.prompt = "a blue cup"
    page.scripted_responses = [(_batch_url("ogiZ0b"), LOST_BODY)]
    with pytest.raises(TransportTimeoutError) as ei:
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup")
        )
    assert "ogiZ0b" in ei.value.detail and "unreadable" in ei.value.detail
    assert not is_retryable(ei.value)
    assert "project" in ei.value.remediation_hint
    # #1075: the reporter could not find the run without the project id.
    assert "p1" in ei.value.detail


def _tile(media_id: str) -> dict[str, str]:
    return {
        "tile": "flow-image-tile",
        "poster": f"https://flow.google.com/asb/{media_id}=s512-rw",
        "video": "",
        "id": media_id,
    }


OLD_TILE = "11111111-1111-1111-1111-111111111111"
NEW_TILE = "22222222-2222-2222-2222-222222222222"


@pytest.fixture
def _fast_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    from gflow_cli.api.transports import _mc_common

    monkeypatch.setattr(_mc_common, "IMAGE_RECOVERY_S", 0.05)
    monkeypatch.setattr(_mc_common, "IMAGE_RECOVERY_SETTLE_S", 0.01)


@pytest.mark.usefixtures("_fast_recovery")
async def test_a_lost_image_reply_body_is_recovered_from_the_new_grid_tile() -> None:
    """#1075: Flow made the image every time; only the reply body was lost. The new tile
    on the project grid names it, so the run returns it instead of failing."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a blue cup"
    page.dom.grid_reads = [[_tile(OLD_TILE)], [_tile(OLD_TILE), _tile(NEW_TILE)]]
    page.scripted_responses = [(_batch_url("ogiZ0b"), LOST_BODY)]

    images = await MigratedComposer().submit_images_and_observe(
        page, GenerateImageRequest(prompt="a blue cup")
    )

    assert [i.media_name for i in images] == [NEW_TILE]
    assert images[0].fife_url == f"https://flow.google.com/asb/{NEW_TILE}=s0"
    assert images[0].dimensions == (1376, 768)
    assert page.dom.submit_clicked == 1


@pytest.mark.usefixtures("_fast_recovery")
async def test_a_lost_image_reply_with_more_new_tiles_than_asked_is_not_guessed() -> None:
    """Two new tiles for a one-image run cannot be told apart from a second run's: the
    outcome stays unknown rather than returning someone else's image."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    third = "33333333-3333-3333-3333-333333333333"
    page = FakePage()
    page.dom.prompt = "a blue cup"
    page.dom.grid_reads = [[], [_tile(NEW_TILE), _tile(third)]]
    page.scripted_responses = [(_batch_url("ogiZ0b"), LOST_BODY)]

    with pytest.raises(TransportTimeoutError, match="2 new"):
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup")
        )


@pytest.mark.usefixtures("_fast_recovery")
async def test_a_second_new_tile_arriving_a_poll_later_is_not_guessed_either() -> None:
    """Another run in the same project can land its tile first: the count must hold
    still across a settle read before any tile is taken as ours."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    third = "33333333-3333-3333-3333-333333333333"
    page = FakePage()
    page.dom.prompt = "a blue cup"
    page.dom.grid_reads = [[], [_tile(third)], [_tile(third), _tile(NEW_TILE)]]
    page.scripted_responses = [(_batch_url("ogiZ0b"), LOST_BODY)]

    with pytest.raises(TransportTimeoutError, match="2 new"):
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup")
        )


@pytest.mark.usefixtures("_fast_recovery")
async def test_an_unreadable_baseline_grid_recovers_nothing() -> None:
    """Without the before-picture every old tile would read as new."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a blue cup"
    page.dom.grid_reads = [None, [_tile(OLD_TILE)]]  # type: ignore[list-item]
    page.scripted_responses = [(_batch_url("ogiZ0b"), LOST_BODY)]

    with pytest.raises(TransportTimeoutError, match="grid"):
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup")
        )


@pytest.mark.usefixtures("_fast_recovery")
async def test_a_reference_upload_listed_late_is_never_returned_as_the_result() -> None:
    """Flow lists a fresh upload late: the i2i reference must not read as the output."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a blue cup"
    page.dom.grid_reads = [[], [_tile(OLD_TILE)], [_tile(OLD_TILE), _tile(NEW_TILE)]]
    page.scripted_responses = [(_batch_url("ogiZ0b"), LOST_BODY)]
    page.route = AsyncMock()  # type: ignore[method-assign]
    page.unroute = AsyncMock()  # type: ignore[method-assign]

    images = await MigratedComposer().submit_images_and_observe(
        page, GenerateImageRequest(prompt="a blue cup"), reference_ids=(OLD_TILE,)
    )

    assert [i.media_name for i in images] == [NEW_TILE]


# ----------------------------------------------------------------------------------
# run_images — the migrated image entry point.
#
# Every image test mocked this away, so the whole orchestration (guard → project →
# editor → settings → references → prompt → submit) was reachable only from a live
# account. That left SonarCloud's new-code coverage under its gate on the merge, and
# more importantly left the reference chip-count check — the one thing standing
# between a dropped upload and a T2I result returned as i2i — never executed offline.
# ----------------------------------------------------------------------------------


def _image_page() -> FakePage:
    """A FakePage on a migrated project, wired for the image axes."""
    page = FakePage(url="https://flow.google.com/project/p1")
    page.dom.prompt = "a blue cup"
    page.dom.models = ["🍌 Nano Banana 2", "🍌 Nano Banana 2 Lite", "🍌 Nano Banana Pro"]
    page.dom.model_label = "🍌 Nano Banana 2"
    page.dom.groups["aspect"] = [
        Radio("crop_16_9", "16:9", checked=True),
        Radio("crop_landscape", "4:3"),
        Radio("crop_square", "1:1"),
        Radio("crop_9_16", "9:16"),
    ]
    page.scripted_responses = [(_batch_url("ogiZ0b"), _image_frame())]
    return page


async def test_run_images_drives_the_whole_t2i_path() -> None:
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import run_images

    page = _image_page()
    images = await run_images(page, GenerateImageRequest(prompt="a blue cup"), project_id="p1")

    assert len(images) == 1
    assert images[0].fife_url.startswith("https://flow-content.google/image/")
    assert page.dom.submit_clicked == 1


async def test_run_images_refuses_an_unported_form_before_touching_the_page() -> None:
    from gflow_cli.api.image import GenerateImageRequest, ImageRef
    from gflow_cli.api.transports.migrated_composer import run_images

    page = _image_page()
    with pytest.raises(FlowHostMigratedError, match="media UUID"):
        await run_images(
            page,
            GenerateImageRequest(prompt="a blue cup", refs=(ImageRef(MEDIA),)),
            project_id="p1",
        )
    assert page.dom.submit_clicked == 0
    assert page.gotos == []


async def test_run_images_without_a_project_is_a_configuration_error() -> None:
    """The client creates the project before this runs (#864); reaching it without one
    is a caller bug. Exit 11, not a mid-run failure after the editor is already mounted.
    """
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import run_images

    page = _image_page()
    page.url = "https://flow.google.com/"  # no project id to extract
    with pytest.raises(ConfigurationError, match="--project"):
        await run_images(page, GenerateImageRequest(prompt="a blue cup"), project_id=None)
    assert page.dom.submit_clicked == 0


async def test_a_settings_drift_before_submit_reports_nothing_charged() -> None:
    """#1320: the pane has no radio for the requested aspect, so nothing was submitted."""
    from gflow_cli.api.image import Aspect, GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import run_images

    page = _image_page()
    page.dom.groups["aspect"] = [r for r in page.dom.groups["aspect"] if r.label != "9:16"]
    with pytest.raises(UiSelectorDriftError) as info:
        await run_images(
            page, GenerateImageRequest(prompt="a blue cup", aspect=Aspect.PORTRAIT), project_id="p1"
        )
    assert page.dom.submit_clicked == 0
    assert info.value.to_problem_details()["charged"] == "no"


async def test_missing_image_model_reports_nothing_charged() -> None:
    """A model absent from the settings menu is rejected before the submit click."""
    from gflow_cli.api.transports.migrated_composer import run_images

    page = _image_page()
    page.dom.models = ["🍌 Nano Banana 2", "🍌 Nano Banana Pro"]
    with pytest.raises(ConfigurationError, match="offered") as info:
        await run_images(
            page,
            GenerateImageRequest(prompt="a blue cup", model=ImageModel.HARBOR_SEAL),
            project_id="p1",
        )

    assert page.dom.submit_clicked == 0
    assert info.value.to_problem_details()["charged"] == "no"


async def test_a_drift_after_the_submit_click_still_reports_maybe_charged() -> None:
    """#1320's boundary: once the submit is clicked, Flow may have billed the run."""
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import MigratedComposer, run_images

    async def _drift_after_click(*_: Any, **__: Any) -> list[Any]:
        raise UiSelectorDriftError(detail="result grid moved")

    with (
        patch.object(MigratedComposer, "submit_images_and_observe", _drift_after_click),
        pytest.raises(UiSelectorDriftError) as info,
    ):
        await run_images(_image_page(), GenerateImageRequest(prompt="a blue cup"), project_id="p1")
    assert info.value.charged == "maybe"


@pytest.mark.parametrize("stray_submit", [False, True], ids=["no_submit", "stray_submit"])
async def test_untyped_timeout_inside_run_images_presubmit_marks_charged_1968(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stray_submit: bool,
) -> None:
    """#1968 repro: Playwright TimeoutError inside SubmitWatch + nothing_submitted(sent=watch)."""
    import json as json_mod

    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    from gflow_cli._cli_helpers import run_with_handlers
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports._mc_settings_pane import SettingsPaneMixin
    from gflow_cli.api.transports.migrated_composer import run_images
    from gflow_cli.errors import is_marked_uncharged
    from gflow_cli.mcp import openai_errors, tools
    from gflow_cli.worker.daemon import error_payload_for

    page = _image_page()

    async def _timeout_select_model(self: Any, target_page: Any, _pane: Any, _model: Any) -> None:
        if stray_submit:
            target_page._fire_request(_batch_url("ogiZ0b"))
            await asyncio.sleep(0)
        raise PlaywrightTimeoutError("Locator.click: Timeout 4000ms exceeded")

    monkeypatch.setattr(SettingsPaneMixin, "_select_image_model", _timeout_select_model)

    with pytest.raises(PlaywrightTimeoutError) as info:
        await run_images(page, GenerateImageRequest(prompt="a blue cup"), project_id="p1")

    exc = info.value
    expected_charged = "maybe" if stray_submit else "no"
    assert is_marked_uncharged(exc) is (not stray_submit)

    # CLI --json boundary (run in a worker thread so asyncio.run inside run_with_handlers
    # does not collide with pytest-asyncio's active loop).
    import structlog.testing

    def _run_cli_boundary() -> int | str | None:
        async def _reraise() -> None:
            raise exc

        try:
            run_with_handlers(_reraise, cli_command="image t2i", as_json=True)
        except SystemExit as exit_exc:
            return exit_exc.code
        return None

    capsys.readouterr()
    with structlog.testing.capture_logs():
        exit_code = await asyncio.to_thread(_run_cli_boundary)
    assert exit_code == 1
    cli_err = json_mod.loads(capsys.readouterr().out)["error"]
    assert cli_err["class"] == "UnexpectedError"
    assert cli_err["charged"] == expected_charged
    assert cli_err["next_action"] == "none"
    assert cli_err["retryable"] is False

    # MCP boundary
    mcp_err = tools._masked_unexpected_dict(exc)  # pyright: ignore[reportPrivateUsage]
    assert mcp_err["charged"] == expected_charged
    assert mcp_err["next_action"] == "none"
    assert mcp_err["retryable"] is False

    # Worker boundary
    worker_err = error_payload_for(exc)
    assert worker_err["charged"] == expected_charged
    assert worker_err["next_action"] == "none"
    assert worker_err["retryable"] is False

    # OpenAI HTTP boundary
    resp = openai_errors.tool_failure({"status": "error", "task_id": "t-1968", "error": mcp_err})
    http_err = json_mod.loads(bytes(resp.body))["error"]
    assert http_err["charged"] == expected_charged
    assert http_err["next_action"] == "none"
    assert http_err["retryable"] is False


async def test_run_images_does_not_click_after_a_stray_submit_left_2018(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2018: a submit that left while composing, followed by a composition that succeeds,
    must stop before gflow's own click: a second submit could be billed again."""
    from gflow_cli.api.transports._mc_settings_pane import SettingsPaneMixin
    from gflow_cli.api.transports.migrated_composer import run_images

    page = _image_page()
    select_model = SettingsPaneMixin._select_image_model  # pyright: ignore[reportPrivateUsage]

    async def _stray_then_select(self: Any, target_page: Any, pane: Any, model: Any) -> None:
        target_page._fire_request(_batch_url("ogiZ0b"))
        await asyncio.sleep(0)
        await select_model(self, target_page, pane, model)

    monkeypatch.setattr(SettingsPaneMixin, "_select_image_model", _stray_then_select)

    with pytest.raises(GFlowError) as info:
        await run_images(page, GenerateImageRequest(prompt="a blue cup"), project_id="p1")

    assert page.dom.submit_clicked == 0
    assert info.value.charged == "maybe"
    assert info.value.retryable is False
    assert info.value.next_action == "reconcile"


async def test_run_video_does_not_click_after_a_stray_submit_left_2018(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2018, video arm: the click step's ``before_click`` refuses once a submit was seen."""
    from unittest.mock import MagicMock

    page = FakePage(url=f"https://flow.google.com/project/{PROJ}")
    clicked: list[bool] = []

    async def _stray_prompt(*_: Any, **__: Any) -> None:
        page._fire_request(_batch_url("ogiZ0b"))
        await asyncio.sleep(0)

    async def _submit(*_: Any, before_click: Callable[[], None], **__: Any) -> Any:
        before_click()
        clicked.append(True)
        raise AssertionError("clicked Create after a stray submit")

    composer = MagicMock()
    composer.apply_video_settings = AsyncMock(return_value=None)
    composer.send_prompt = AsyncMock(side_effect=_stray_prompt)
    composer.submit_and_observe = _submit
    monkeypatch.setattr(
        migrated_composer,
        "_prepare_video_composer",
        AsyncMock(return_value=(PROJ, composer, "classic")),
    )
    with pytest.raises(GFlowError) as info:
        await migrated_composer.run_video(
            page,
            GenerateVideoRequest(prompt="a crane"),
            project_id=PROJ,
            save=AsyncMock(),
            poll_timeout_s=2.0,
            download=True,
            on_started=None,
        )
    assert clicked == []
    assert info.value.charged == "maybe"
    assert info.value.retryable is False
    assert info.value.next_action == "reconcile"


def test_an_agent_channel_get_alone_does_not_refuse_the_click_2018() -> None:
    """A GET on the agent channel withholds a ``no`` claim, but sends nothing to refuse."""
    from types import SimpleNamespace

    from gflow_cli.api.transports._mc_common import DIRECT_COMMAND_CHANNEL_FRAGMENT, SubmitWatch

    page = FakePage()
    with SubmitWatch(page) as watch:
        url = f"https://flow.google.com{DIRECT_COMMAND_CHANNEL_FRAGMENT}x"
        watch._on_request(SimpleNamespace(url=url, method="GET"))  # pyright: ignore[reportPrivateUsage]
        watch.close_before_click(direct_command=True)
    assert watch.seen()


async def _run_images_firing(url: str) -> tuple[FakePage, BaseException | None]:
    """Run images on a classic page whose composition sends ``url``; the click count shows."""
    from gflow_cli.api.transports._mc_settings_pane import SettingsPaneMixin
    from gflow_cli.api.transports.migrated_composer import run_images

    page = _image_page()
    select_model = SettingsPaneMixin._select_image_model  # pyright: ignore[reportPrivateUsage]

    async def _fire_then_select(self: Any, target_page: Any, pane: Any, model: Any) -> None:
        target_page._fire_request(url)
        await asyncio.sleep(0)
        await select_model(self, target_page, pane, model)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(SettingsPaneMixin, "_select_image_model", _fire_then_select)
        try:
            await run_images(page, GenerateImageRequest(prompt="a blue cup"), project_id="p1")
        except Exception as exc:  # noqa: BLE001 - the caller asserts on it
            return page, exc
    return page, None


async def test_a_record_fetch_while_composing_does_not_block_the_image_click_2152() -> None:
    """``bOKtO`` is also a record fetch a classic page makes: it must not refuse the click."""
    page, _ = await _run_images_firing(_batch_url("bOKtO"))
    assert page.dom.submit_clicked == 1


async def test_a_record_fetch_while_composing_does_not_block_the_video_click_2152(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import MagicMock

    page = FakePage(url=f"https://flow.google.com/project/{PROJ}")
    clicked: list[bool] = []

    async def _fetch_prompt(*_: Any, **__: Any) -> None:
        page._fire_request(_batch_url("bOKtO"))
        await asyncio.sleep(0)

    async def _submit(*_: Any, before_click: Callable[[], None], **__: Any) -> Any:
        before_click()
        clicked.append(True)
        raise RuntimeError("stop after the click")

    composer = MagicMock()
    composer.apply_video_settings = AsyncMock(return_value=None)
    composer.send_prompt = AsyncMock(side_effect=_fetch_prompt)
    composer.submit_and_observe = _submit
    monkeypatch.setattr(
        migrated_composer,
        "_prepare_video_composer",
        AsyncMock(return_value=(PROJ, composer, "classic")),
    )
    with pytest.raises(RuntimeError, match="stop after the click"):
        await migrated_composer.run_video(
            page,
            GenerateVideoRequest(prompt="a crane"),
            project_id=PROJ,
            save=AsyncMock(),
            poll_timeout_s=2.0,
            download=True,
            on_started=None,
        )
    assert clicked == [True]


async def test_the_stray_submit_refusal_says_to_check_the_project_first_2152() -> None:
    """The refusal is not selector drift: a re-run could bill again, so check first."""
    page, exc = await _run_images_firing(_batch_url("ogiZ0b"))
    assert page.dom.submit_clicked == 0
    assert isinstance(exc, GFlowError)
    hint = exc.remediation_hint
    assert "check" in hint.lower() and "project" in hint.lower()
    assert "re-run" in hint.lower()
    assert "upgrade" not in hint.lower()


async def test_an_agent_channel_post_on_a_classic_page_does_not_refuse_the_click_2152() -> None:
    """A WebChannel reconnect POST is not a send on a page without the direct-command surface."""
    page, _ = await _run_images_firing(f"https://flow.google.com{DIRECT_COMMAND_CHANNEL_FRAGMENT}x")
    assert page.dom.submit_clicked == 1


async def test_an_agent_channel_post_on_the_direct_command_surface_refuses_2152(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        migrated_composer, "is_direct_command_surface", AsyncMock(return_value=True)
    )
    page, exc = await _run_images_firing(
        f"https://flow.google.com{DIRECT_COMMAND_CHANNEL_FRAGMENT}x"
    )
    assert page.dom.submit_clicked == 0
    assert isinstance(exc, GFlowError)
    assert exc.charged == "maybe"
    assert exc.next_action == "reconcile"


async def test_run_images_refuses_when_a_reference_uploaded_but_never_bound(
    tmp_path: Path,
) -> None:
    """Uploads that do not become mention chips are the silent-degrade-to-T2I case:
    Flow would accept the submit and bill it, and the caller would get a plausible
    image that ignored their reference.
    """
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import MigratedComposer, run_images

    ref = tmp_path / "reference.png"
    ref.write_bytes(b"png")
    page = _image_page()

    async def _attach(*_: Any, **__: Any) -> tuple[str, ...]:
        return (MEDIA_UP,)

    async def _no_chips(*_: Any, **__: Any) -> list[str]:
        return []

    with (
        patch.object(MigratedComposer, "attach_references", _attach),
        patch.object(MigratedComposer, "read_chips", _no_chips),
        pytest.raises(ReferenceNotFoundError, match="mention chip"),
    ):
        await run_images(
            page, GenerateImageRequest(prompt="a blue cup", ref_paths=(ref,)), project_id="p1"
        )
    assert page.dom.submit_clicked == 0


async def test_a_missing_image_submit_with_a_credits_warning_is_not_drift() -> None:
    """The image path carries its own copy of the video path's credits check, so it
    needs its own proof. A drained wallet REPLACES Flow's submit button (#721); calling
    that selector drift tells the user to file a frontend bug no code change can fix.
    """
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = _image_page()
    page.dom.submit_anchor_present = False
    page.dom.credits_warning_present = True

    with pytest.raises(InsufficientCreditsError) as caught:
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup")
        )
    assert page.dom.submit_clicked == 0
    assert not isinstance(caught.value, UiSelectorDriftError)


async def test_a_missing_image_submit_with_no_credits_warning_is_still_drift() -> None:
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = _image_page()
    page.dom.submit_anchor_present = False
    page.dom.credits_warning_present = False

    with pytest.raises(UiSelectorDriftError, match="is missing"):
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup")
        )


async def test_an_image_submit_that_stays_disabled_is_drift_not_a_hang(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "SUBMIT_ENABLE_BUDGET_S", 0.05)
    monkeypatch.setattr(_mc_submit_observe, "SUBMIT_ENABLE_POLL_S", 0.01)
    page = _image_page()
    page.dom.prompt = ""  # nothing in the composer: the button never enables

    with pytest.raises(UiSelectorDriftError, match="stayed disabled") as info:
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup")
        )
    assert page.dom.submit_clicked == 0
    assert info.value.charged == "no"  # #1320


async def test_pre_submit_gate_refuses_blocking_overlay_before_network_observers() -> None:
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = _image_page()
    page.dom.pane_open = True

    with pytest.raises(UiSelectorDriftError, match="blocking overlay"):
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup")
        )

    assert page.dom.submit_clicked == 0
    assert page.listeners("request") == []
    assert page.listeners("response") == []


async def test_upload_unreadable_reply_is_a_service_reply_not_a_bad_image(tmp_path: Path) -> None:
    from gflow_cli.errors import is_retryable

    page = FakePage()

    async def fail_upload(self: Any, files: Any) -> None:
        response = FakeResponse(_batch_url("maseQ"), "", 200)
        response.text = AsyncMock(side_effect=RuntimeError("response body unavailable"))
        page._fire_response(response)

    with patch.object(FakeFileChooser, "set_files", fail_upload):
        with pytest.raises(WireFormatError, match="body was unavailable") as exc:
            await migrated_composer.MigratedComposer().upload(page, PROJ, _png(tmp_path))
    assert not is_retryable(exc.value)
    assert exc.value.route == "batchexecute:maseQ"
    assert "outcome" in exc.value.remediation_hint


@pytest.mark.parametrize("count", [0, 1, 2])
async def test_upload_recovers_only_one_exact_unique_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    page = FakePage()

    async def fail_upload(self: Any, files: Any) -> None:
        response = FakeResponse(_batch_url("maseQ"), "", 200)
        response.text = AsyncMock(side_effect=RuntimeError("response body unavailable"))
        page._fire_response(response)

    monkeypatch.setattr(_mc_upload_frame, "_unique_display_name", lambda p: "unique.png")
    readback = AsyncMock(return_value=("title", [{"name": "unique.png", "id": MEDIA_UP}] * count))
    monkeypatch.setattr(_mc_upload_frame, "_project_snapshot", readback, raising=False)
    with patch.object(FakeFileChooser, "set_files", fail_upload):
        if count == 1:
            assert await migrated_composer.MigratedComposer().upload(
                page, PROJ, _png(tmp_path)
            ) == (MEDIA_UP, "unique.png")
        else:
            with pytest.raises(WireFormatError, match="body was unavailable"):
                await migrated_composer.MigratedComposer().upload(page, PROJ, _png(tmp_path))
    readback.assert_awaited_once()


@pytest.mark.parametrize(
    "readback",
    [
        AsyncMock(side_effect=RuntimeError("probe tab died")),
        AsyncMock(return_value=("t", [{"name": "unique.png", "id": "not-a-uuid"}])),
        AsyncMock(return_value=("t", [{"name": "unique.png", "id": PROJ_UUID}])),
        AsyncMock(return_value=("t", [{"name": "unique.png", "id": PROJ_UUID.upper()}])),
    ],
    ids=["readback-throws", "id-not-a-uuid", "id-is-the-project", "id-is-the-project-upper"],
)
async def test_upload_readback_that_proves_nothing_keeps_the_unknown_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, readback: AsyncMock
) -> None:
    from gflow_cli.errors import RpcResponseUnavailableError

    page = FakePage()

    async def fail_upload(self: Any, files: Any) -> None:
        response = FakeResponse(_batch_url("maseQ"), "", 200)
        response.text = AsyncMock(side_effect=RuntimeError("response body unavailable"))
        page._fire_response(response)

    monkeypatch.setattr(_mc_upload_frame, "_unique_display_name", lambda p: "unique.png")
    monkeypatch.setattr(_mc_upload_frame, "_project_snapshot", readback)
    with patch.object(FakeFileChooser, "set_files", fail_upload):
        with pytest.raises(RpcResponseUnavailableError, match="body was unavailable"):
            await migrated_composer.MigratedComposer().upload(page, PROJ_UUID, _png(tmp_path))


# --- #1141: no upload to match, so the clip is found by prompt, model and time ------------

T2V_PROMPT = "a paper boat on a still pond"
T2V_KEY = "veo_3_1_t2v_lite"
OTHER_WF = "abababab-abab-4bab-8bab-abababababab"
OTHER_MEDIA = "88888888-8888-4888-8888-888888888888"


def _t2v_record(
    status: int,
    *,
    created: float | None = None,
    prompt: str = T2V_PROMPT,
    key: str = T2V_KEY,
    workflow: str = WF_OURS,
    media: str = MEDIA_OURS,
    project: str = PROJ_UUID,
    url: str | None = None,
) -> list[Any]:
    """The measured record: prompt at DETAILS[1], request at DETAILS[6][1], key first."""
    rec = _ours(status, url)
    rec[0], rec[1], rec[2] = workflow, project, media
    rec[5][0] = [int(time.time() if created is None else created), 0]
    rec[5][1] = prompt
    rec[5][6] = [None, [[key, 1]]]
    return rec


async def _observe_t2v(
    responses: list[tuple[str, ...]],
    *,
    tab: ListingTab | None = None,
    key: str | None = T2V_KEY,
    poll_timeout_s: float = 2.0,
    rpcids: str = "YhhmEf",
) -> tuple[Any, int]:
    from types import SimpleNamespace

    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = T2V_PROMPT
    page.scripted_request = (rpcids, f"f.req=%5B%22{key}%22%5D" if key else "f.req=%5B%5D")
    page.scripted_responses = [(_batch_url(rpcids), LOST_BODY), *responses]
    tabs = {"n": 0}
    resolved = tab or ListingTab(None)

    async def new_page() -> ListingTab:
        tabs["n"] += 1
        return resolved

    page.context = SimpleNamespace(new_page=new_page)  # type: ignore[attr-defined]
    rec = await MigratedComposer().submit_and_observe(
        page,
        poll_timeout_s=poll_timeout_s,
        on_started=None,
        project_id=PROJ_UUID,
        adopt_prompt=T2V_PROMPT,
    )
    return rec, tabs["n"]


def _poll(*records: list[Any]) -> tuple[str, str]:
    return (_batch_url("jwpduf"), _frame("jwpduf", [None, 881, [list(records)]]))


def _listing(*records: list[Any]) -> str:
    return _frame("Zzl0ze", [None, None, None, None, None, None, list(records)])


@pytest.mark.parametrize("rpcids", ["YhhmEf", "WuwhI,YhhmEf"])  # batched: #1990
async def test_a_t2v_clip_is_adopted_when_polls_and_listing_agree_1141(rpcids: str) -> None:
    rec, tabs = await _observe_t2v(
        [
            _poll(_t2v_record(2)),
            (_batch_url("as29s"), _frame("as29s", _t2v_record(3, url=VIDEO_URL))),
        ],
        tab=ListingTab(_listing(_t2v_record(2))),
        rpcids=rpcids,
    )
    assert rec.workflow_id == WF_OURS and rec.is_done and tabs == 1


async def test_a_clip_that_finished_before_the_listing_read_is_adopted_1141(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("gflow_cli.api.transports._mc_submit_observe.SUBMIT_REPLY_BUDGET_S", 0.05)
    rec, _ = await _observe_t2v([], tab=ListingTab(_listing(_t2v_record(3, url=VIDEO_URL))))
    assert rec.workflow_id == WF_OURS and rec.is_done


@pytest.mark.parametrize(
    "polls,listing",
    [
        pytest.param(
            [_t2v_record(2), _t2v_record(2, workflow=OTHER_WF, media=OTHER_MEDIA)],
            None,
            id="two-in-the-polls",
        ),
        pytest.param(
            [_t2v_record(2)],
            [_t2v_record(2), _t2v_record(2, workflow=OTHER_WF, media=OTHER_MEDIA)],
            id="one-in-the-polls-two-in-the-listing",
        ),
        pytest.param([_t2v_record(2)], None, id="the-listing-did-not-answer"),
        pytest.param([], [], id="the-listing-names-nothing"),
        pytest.param(
            [],
            [_t2v_record(3, created=time.time() + 86_400, url=VIDEO_URL)],
            id="a-done-clip-newer-than-the-clock-allows",
        ),
        pytest.param(
            [_t2v_record(2, created=time.time() - 120)],
            None,
            id="running-but-older-than-the-window",
        ),
    ],
)
async def test_every_doubt_stays_exit_9_and_never_adopts_1141(
    polls: list[Any],
    listing: list[Any] | None,
    monkeypatch: pytest.MonkeyPatch,
    install_log_capture: Any,
) -> None:
    tab = ListingTab(None if listing is None else _listing(*listing))
    responses = [_poll(*polls)] if polls else []
    monkeypatch.setattr("gflow_cli.api.transports._mc_submit_observe.SUBMIT_REPLY_BUDGET_S", 0.05)
    with pytest.raises(TransportTimeoutError) as ei:
        await _observe_t2v(responses, tab=tab)
    assert ei.value.retryable is False
    assert "lost" in ei.value.detail
    # A prompt is user content: ids and counts only, in the error and in the log.
    assert T2V_PROMPT not in ei.value.detail
    assert T2V_PROMPT not in repr(install_log_capture.entries)


async def test_a_finished_older_run_of_the_same_prompt_is_not_a_candidate_1141() -> None:
    """Terminal A next to our running B: the spike's window after A finished."""
    older = _t2v_record(3, created=time.time() - 300, workflow=OTHER_WF, url=VIDEO_URL)
    rec, _ = await _observe_t2v(
        [
            _poll(older, _t2v_record(2)),
            (_batch_url("as29s"), _frame("as29s", _t2v_record(3, url=VIDEO_URL))),
        ],
        tab=ListingTab(_listing(older, _t2v_record(2))),
    )
    assert rec.workflow_id == WF_OURS and rec.is_done


async def test_an_unreadable_model_key_keeps_todays_immediate_exit_9_1141() -> None:
    with pytest.raises(TransportTimeoutError, match="unreadable") as ei:
        await _observe_t2v([], key=None)
    assert ei.value.retryable is False


async def test_without_adopt_prompt_a_lost_reply_is_still_immediate_1141() -> None:
    """`run_extend` and every caller that does not opt in keep today's behaviour."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = T2V_PROMPT
    page.scripted_responses = [(_batch_url("YhhmEf"), LOST_BODY)]
    with pytest.raises(TransportTimeoutError, match="unreadable"):
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=2.0, on_started=None, project_id=PROJ
        )


def test_records_match_only_on_exact_prompt_model_and_project_1141() -> None:
    from gflow_cli.api.transports.batchexecute import generation_records_matching

    def found(rec: list[Any]) -> int:
        return len(
            generation_records_matching(
                "jwpduf", [rec], project_id=PROJ_UUID, prompt=T2V_PROMPT, model_key=T2V_KEY
            )
        )

    assert found(_t2v_record(2)) == 1
    assert found(_t2v_record(2, prompt=T2V_PROMPT + " at dawn")) == 0
    assert found(_t2v_record(2, key="veo_3_1_t2v")) == 0
    assert found(_t2v_record(2, project="99999999-9999-4999-8999-999999999999")) == 0


THUMBNAIL_URL = "https://lh3.googleusercontent.com/asb/token"


def test_a_thumbnail_in_the_video_slot_is_not_a_video_url() -> None:
    """Measured 2026-11-05: the link redirects twice and ends in a JPEG of about 20 KB."""
    from gflow_cli.api.transports.batchexecute import generation_record

    rec = generation_record("jwpduf", _ours(3, THUMBNAIL_URL), workflow_id=WF_OURS)
    assert rec.is_done and rec.video_url is None


async def test_a_polls_thumbnail_does_not_end_the_wait_for_the_real_url() -> None:
    """A thumbnail must not settle the run while a later reply can still name the clip."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_responses = [
        (_batch_url("YhhmEf"), _frame("YhhmEf", _ours(2))),
        (_batch_url("jwpduf"), _frame("jwpduf", [None, 881, [[_ours(3, THUMBNAIL_URL)]]])),
        (_batch_url("as29s"), _frame("as29s", _ours(3, VIDEO_URL))),
    ]
    rec = await MigratedComposer().submit_and_observe(
        page, poll_timeout_s=2.0, on_started=None, project_id=PROJ
    )
    assert rec.video_url == VIDEO_URL


async def test_a_finished_clip_with_no_url_is_read_from_its_own_route(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """#1153: no poll names the clip's URL, so a billed run reads it the way recovery does."""
    from gflow_cli.api.transports import migrated_recover
    from gflow_cli.api.transports.batchexecute import GenerationRecord
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    asked: dict[str, str] = {}

    async def read_clip(
        _page: Any,
        *,
        project_id: str,
        media_id: str,
        workflow_id: str | None = None,
        wait_s: float = 0.0,
    ) -> tuple[str, bytes]:
        asked.update(project_id=project_id, media_id=media_id)
        return WF_OURS, b"\0\0\0\0ftypmp42"

    monkeypatch.setattr(migrated_recover, "read_clip", read_clip)
    saved: dict[str, bytes] = {}

    async def save(media_id: str, body: bytes) -> Path:
        saved[media_id] = body
        return tmp_path / f"{media_id}.mp4"

    record = GenerationRecord(WF_OURS, PROJ_UUID, MEDIA_OURS, 3, poster_url="https://x/p.jpg")
    path = await MigratedComposer().download(FakePage(), record, save)

    assert path == tmp_path / f"{MEDIA_OURS}.mp4"
    assert asked == {"project_id": PROJ_UUID, "media_id": MEDIA_OURS}
    assert saved[MEDIA_OURS][4:8] == b"ftyp"


@pytest.mark.parametrize(
    "failure",
    [
        WireFormatError(detail="no signed URL", route="batchexecute:as29s"),
        RealPlaywrightTimeoutError("goto timed out"),
    ],
    ids=["no-url", "navigation-timeout"],
)
async def test_a_billed_clip_that_cannot_be_read_says_recover_it_never_re_run(
    monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    """Advice to re-run bills a second time (#941), so every failure names the free route."""
    from gflow_cli.api.transports import migrated_recover
    from gflow_cli.api.transports.batchexecute import GenerationRecord
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    async def read_clip(
        _page: Any,
        *,
        project_id: str,
        media_id: str,
        workflow_id: str | None = None,
        wait_s: float = 0.0,
    ) -> tuple[str, bytes]:
        raise failure

    monkeypatch.setattr(migrated_recover, "read_clip", read_clip)
    record = GenerationRecord(WF_OURS, PROJ_UUID, MEDIA_OURS, 3)
    with pytest.raises(MediaDownloadError) as ei:
        await MigratedComposer.clip_bytes(FakePage(), record)
    assert ei.value.retryable is False and ei.value.media_id == MEDIA_OURS
    assert f"gflow data download {MEDIA_OURS}" in ei.value.remediation_hint
    assert "Do not re-generate" in ei.value.remediation_hint


async def test_a_billed_clip_is_read_at_the_version_the_run_made_1352(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An extended clip's route also lists its older versions; the run's own workflow is
    the clip it paid for."""
    from gflow_cli.api.transports import migrated_recover
    from gflow_cli.api.transports.batchexecute import GenerationRecord
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    asked: dict[str, Any] = {}

    async def read_clip(_page: Any, **kw: Any) -> tuple[str, bytes]:
        asked.update(kw)
        return kw["workflow_id"], b"clip"

    monkeypatch.setattr(migrated_recover, "read_clip", read_clip)
    body = await MigratedComposer.clip_bytes(
        FakePage(), GenerationRecord(WF_OURS, PROJ_UUID, MEDIA_OURS, 3)
    )
    assert body == b"clip"
    assert asked == {
        "project_id": PROJ_UUID,
        "media_id": MEDIA_OURS,
        "workflow_id": WF_OURS,
        "wait_s": migrated_recover.SIGNED_URL_WAIT_S,
    }

    # Only extend asks for the longer wait; a plain download keeps the default (#1769).
    await MigratedComposer.clip_bytes(
        FakePage(), GenerationRecord(WF_OURS, PROJ_UUID, MEDIA_OURS, 3), wait_s=120.0
    )
    assert asked["wait_s"] == 120.0


def test_an_asb_preview_is_not_a_clip_on_any_host() -> None:
    from gflow_cli.api.transports.batchexecute import generation_record

    url = "https://flow.google.com/asb/token"
    assert generation_record("jwpduf", _ours(3, url), workflow_id=WF_OURS).video_url is None


def test_extend_reads_its_clip_through_the_same_seam_as_download() -> None:
    """`run_extend` once called `fetch_mp4` directly and so missed the route read (#1153)."""
    from gflow_cli.api.transports import migrated_extend

    source = inspect.getsource(migrated_extend.run_extend)
    assert "clip_bytes(page, record, wait_s=NAMED_VERSION_WAIT_S)" in source
    assert "fetch_mp4" not in source


async def test_a_model_like_word_in_the_prompt_is_not_taken_for_the_key_1141(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The prompt precedes the key in the submit body."""
    monkeypatch.setattr("gflow_cli.api.transports._mc_submit_observe.SUBMIT_REPLY_BUDGET_S", 0.05)
    from types import SimpleNamespace

    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    prompt = "a poster that reads veo_3"
    page = FakePage()
    page.dom.prompt = prompt
    page.scripted_request = ("YhhmEf", f"f.req=%5B%22{prompt}%22,%22{T2V_KEY}%22%5D")
    page.scripted_responses = [(_batch_url("YhhmEf"), LOST_BODY)]
    tab = ListingTab(_listing(_t2v_record(3, prompt=prompt, url=VIDEO_URL)))

    async def new_page() -> ListingTab:
        return tab

    page.context = SimpleNamespace(new_page=new_page)  # type: ignore[attr-defined]
    rec = await MigratedComposer().submit_and_observe(
        page, poll_timeout_s=2.0, on_started=None, project_id=PROJ_UUID, adopt_prompt=prompt
    )
    assert rec.workflow_id == WF_OURS


async def test_a_clip_the_listing_does_not_name_is_never_adopted_1141() -> None:
    """A poll alone is not enough, even once the clip has finished."""
    with pytest.raises(TransportTimeoutError, match="does not name") as ei:
        await _observe_t2v(
            [_poll(_t2v_record(2)), _poll(_t2v_record(3, url=VIDEO_URL))],
            tab=ListingTab(_listing()),
        )
    assert ei.value.retryable is False


async def test_the_listing_is_read_only_after_a_candidate_finishes_1141() -> None:
    """It answers without a clip still generating, which would refuse every run."""
    rec, tabs = await _observe_t2v(
        [_poll(_t2v_record(2)), _poll(_t2v_record(3, url=VIDEO_URL))],
        tab=ListingTab(_listing(_t2v_record(3, url=VIDEO_URL))),
    )
    assert rec.is_done and rec.workflow_id == WF_OURS and tabs == 1


@pytest.mark.parametrize("seconds", [4, 6, 8, 10])
async def test_omni_r2v_accepts_explicit_supported_duration(seconds: int) -> None:
    """Omni's live abra_r2v_<n>s_360p requests keep the character entity ids."""
    page = FakePage()
    await migrated_composer.MigratedComposer().apply_video_settings(
        page, _r2v_request(model=VideoModel.OMNI_FLASH, duration=seconds)
    )
    radios = page.dom.groups["duration"]
    assert radios[[4, 6, 8, 10].index(seconds)].checked


# --- #1178: the video submit route guard stops a wrong submit BEFORE it is sent ----------


class FakeRoute:
    def __init__(self) -> None:
        self.outcome: str | None = None

    async def abort(self) -> None:
        self.outcome = "abort"

    async def fallback(self) -> None:
        self.outcome = "fallback"


class RoutingPage(FakePage):
    """Playwright's order: the request event, then the route handler; a reply only if the
    route let the request out. ``routes`` records what was installed and removed."""

    def __init__(self) -> None:
        super().__init__()
        self.routes: list[tuple[Any, Any]] = []
        self.unrouted: list[tuple[Any, Any]] = []
        self.route_outcomes: list[str | None] = []

    async def route(self, url: Any, handler: Any) -> None:
        self.routes.append((url, handler))

    async def unroute(self, url: Any, handler: Any) -> None:
        self.unrouted.append((url, handler))

    def _fire_submit(self) -> None:
        assert self.scripted_request is not None
        rpcid, body = self.scripted_request
        url = _batch_url(rpcid) if rpcid is not None else _batch_bare_url()
        request = FakeRequest(url, body)
        for h in list(self._handlers["request"]):
            asyncio.get_event_loop().create_task(_maybe_await(h(request)))

        async def through_route() -> None:
            route = FakeRoute()
            await self.routes[-1][1](route, request)
            self.route_outcomes.append(route.outcome)
            if route.outcome == "abort":
                return  # never sent: Flow answers nothing
            for scripted in self.scripted_responses:
                u, text, *rest = scripted
                response = FakeResponse(u, text, *rest)
                response.request = request if request.url == u else None
                self._fire_response(response)

        asyncio.get_event_loop().create_task(through_route())


def _omni12_interp_replies() -> list[tuple[str, ...]]:
    return [
        (_batch_url("nprQif"), _frame("nprQif", [None, 9312, [[MEDIA]], [[_record(6)]]])),
        (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
    ]


async def test_a_wrong_start_end_submit_is_aborted_before_it_is_sent() -> None:
    """The end frame missing from Omni 1.2's body-only nprQif: aborted, nothing answered,
    and the error says nothing was billed."""
    from gflow_cli.api.transports.migrated_composer import (
        ABORTED_BEFORE_SEND,
        BATCHEXECUTE_GLOB,
        MigratedComposer,
    )

    page = RoutingPage()
    page.dom.prompt = "a crane"
    page.scripted_request = (None, _interp_body(key="macaron_cookie_i2v_fl_8s", end_id=MEDIA))
    page.scripted_responses = _omni12_interp_replies()
    with pytest.raises(WireFormatError, match="end frame") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=None,
            project_id=PROJ,
            expect_media_id=MEDIA_UP,
            expect_end_media_id=END_UP,
        )
    assert page.route_outcomes == ["abort"]
    assert ei.value.remediation_hint == ABORTED_BEFORE_SEND
    # #1320: aborted in the browser, so nothing was sent or billed, and a re-run is safe.
    assert (ei.value.charged, ei.value.resolved_next_action()) == ("no", "retry")
    assert page.routes[0][0] == BATCHEXECUTE_GLOB  # a glob, not a per-request predicate
    assert page.unrouted == page.routes


async def test_a_right_start_end_submit_falls_through_and_completes() -> None:
    """fallback(), not continue_(): extend's outer guard must still see the request."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = RoutingPage()
    page.dom.prompt = "a crane"
    page.scripted_request = (None, _interp_body(key="macaron_cookie_i2v_fl_8s_360p"))
    page.scripted_responses = _omni12_interp_replies()
    record = await MigratedComposer().submit_and_observe(
        page,
        poll_timeout_s=2.0,
        on_started=None,
        project_id=PROJ,
        expect_media_id=MEDIA_UP,
        expect_end_media_id=END_UP,
    )
    assert record.is_done
    assert page.route_outcomes == ["fallback"]


async def test_an_unreadable_submit_body_is_aborted_unsent() -> None:
    """Fail closed on a submit rpc: an unreadable body is refused unsent, not waved through."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = RoutingPage()
    page.dom.prompt = "a crane"
    page.scripted_request = ("eb1hJf", "")
    page.scripted_responses = _omni12_interp_replies()
    with pytest.raises(WireFormatError, match="could not be read"):
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=None,
            project_id=PROJ,
            expect_media_id=MEDIA_UP,
        )
    assert page.route_outcomes == ["abort"]


async def test_a_problem_the_route_never_saw_is_still_raised_after_send() -> None:
    """Backstop: if the route misses a request, the observer's verdict still fails the run
    (as before #1178), so a wrong clip is never adopted as the right one."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()  # its route() installs nothing: every request goes out unrouted
    page.dom.prompt = "a crane"
    page.scripted_request = (None, _interp_body(key="macaron_cookie_i2v_fl_8s", end_id=MEDIA))
    page.scripted_responses = _omni12_interp_replies()
    with pytest.raises(WireFormatError, match="end frame") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=None,
            project_id=PROJ,
            expect_media_id=MEDIA_UP,
            expect_end_media_id=END_UP,
        )
    assert "billed nothing" not in (ei.value.remediation_hint or "")
    assert ei.value.charged == "maybe"  # #1320: it left the browser, so Flow may have billed


async def test_a_check_that_raises_on_a_submit_aborts_it_unsent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The guard's own failure must fail CLOSED on a submit rpc: an unsettled or waved-through
    route is exactly how a wrong run gets billed."""
    from gflow_cli.api.transports import migrated_composer as mc

    def boom(*_a: Any, **_k: Any) -> str | None:
        raise RuntimeError("checker broke")

    monkeypatch.setattr(_mc_submit_observe, "_submit_body_problem", boom)
    page = RoutingPage()
    page.dom.prompt = "a crane"
    page.scripted_request = ("eb1hJf", _i2v_body())
    page.scripted_responses = _omni12_interp_replies()
    with pytest.raises(WireFormatError, match="could not be checked"):
        await mc.MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=None,
            project_id=PROJ,
            expect_media_id=MEDIA_UP,
        )
    assert page.route_outcomes == ["abort"]


async def test_a_failed_route_registration_leaves_no_listener_on_the_page() -> None:
    """A pooled page is reused: a leaked listener would settle the next run's futures."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    class BrokenRoutePage(RoutingPage):
        async def route(self, url: Any, handler: Any) -> None:
            raise RuntimeError("route registration failed")

    page = BrokenRoutePage()
    page.dom.prompt = "a crane"
    with pytest.raises(RuntimeError, match="route registration failed"):
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=2.0, on_started=None, project_id=PROJ
        )
    assert page.listeners("request") == [] and page.listeners("response") == []


class _UnrouteSkippingPage(RoutingPage):
    """Playwright skips a route handler removed before it runs: the request goes out."""

    def _fire_submit(self) -> None:
        assert self.scripted_request is not None
        rpcid, body = self.scripted_request
        url = _batch_url(rpcid) if rpcid is not None else _batch_bare_url()
        request = FakeRequest(url, body)
        for h in list(self._handlers["request"]):
            asyncio.get_event_loop().create_task(_maybe_await(h(request)))

        async def through_route() -> None:
            for _ in range(5):  # let the request listeners and the waiting task run first
                await asyncio.sleep(0)
            route = FakeRoute()
            if self.routes[-1] not in self.unrouted:
                await self.routes[-1][1](route, request)
            self.route_outcomes.append(route.outcome or "sent")
            if route.outcome == "abort":
                return
            for scripted in self.scripted_responses:
                u, text, *rest = scripted
                response = FakeResponse(u, text, *rest)
                response.request = request if request.url == u else None
                self._fire_response(response)

        asyncio.get_event_loop().create_task(through_route())


async def test_the_request_listener_does_not_unroute_the_guard_before_it_aborts() -> None:
    """#1320 review: the request event precedes the route guard; ending the wait on it
    removed the guard before it ran, so the bad submit left the browser."""
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = _UnrouteSkippingPage()
    page.dom.prompt = "a blue cup"
    page.scripted_request = ("ogiZ0b", "")  # a body the guard cannot read
    page.scripted_responses = [(_batch_url("ogiZ0b"), _image_frame())]
    with pytest.raises(WireFormatError) as ei:
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup"), reference_ids=("m-1",)
        )
    assert page.route_outcomes == ["abort"]
    assert ei.value.charged == "no"


async def test_a_request_check_verdict_is_aborted_by_the_guard_and_reads_unsent() -> None:
    """#1320 review: video extend's request_check ended the wait from the request event,
    unrouting the guard before it aborted, so a wrong submit left the browser."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    def check(rpcid: str, _body: str) -> WireFormatError | None:
        return (
            WireFormatError(detail=f"{rpcid} names the wrong source") if rpcid == "fZytfe" else None
        )

    page = _UnrouteSkippingPage()
    page.dom.prompt = "keep going"
    page.scripted_request = ("fZytfe", '[["fZytfe", "wrong source"]]')
    page.scripted_responses = []
    with pytest.raises(WireFormatError, match="wrong source") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=None,
            project_id=PROJ,
            submit_rpcs=("fZytfe",),
            request_check=check,
        )
    assert page.route_outcomes == ["abort"]
    assert (ei.value.charged, ei.value.resolved_next_action()) == ("no", "retry")


@pytest.mark.parametrize("poll", ["jwpduf", "WuwhI,jwpduf"])  # batched: #1990
async def test_a_lost_terminal_status_poll_recovers_the_finished_clip_from_the_listing_1484(
    monkeypatch: pytest.MonkeyPatch, poll: str
) -> None:
    """#1484: once the clip finishes, Flow's frontend stops polling `jwpduf`. When Chrome
    evicts the terminal `jwpduf` body after a successful submit, waiting out the full
    600 s poll timeout drops a finished clip; re-reading `Zzl0ze` settles it."""
    from types import SimpleNamespace

    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "RESULT_URL_GRACE_S", 0.05)
    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_responses = [
        (_batch_url("MZZa6b"), _frame("MZZa6b", _ours(2))),
        (_batch_url(poll), LOST_BODY),
    ]
    tab = ListingTab(_listing(_ours(3)))

    async def new_page() -> ListingTab:
        return tab

    page.context = SimpleNamespace(new_page=new_page)  # type: ignore[attr-defined]
    started: list[Any] = []
    # Bounded: an unnoticed lost poll is rescued only by the end-of-budget listing read.
    rec = await asyncio.wait_for(
        MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=5.0,
            on_started=started.append,
            project_id=PROJ,
        ),
        timeout=3.0,
    )
    assert rec.workflow_id == WF_OURS and rec.is_done
    assert [(s.media_id, s.workflow_id) for s in started] == [(MEDIA_OURS, WF_OURS)]
    assert tab.closed


async def test_an_intermediate_lost_status_poll_with_a_readable_poll_opens_no_listing_tab_1484(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1484: if the clip is still running when one `jwpduf` body is evicted, the next 5 s
    poll arrives and settles the run without opening a second tab."""
    from types import SimpleNamespace

    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "RESULT_URL_GRACE_S", 0.2)
    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_responses = [
        (_batch_url("MZZa6b"), _frame("MZZa6b", _ours(2))),
        (_batch_url("jwpduf"), LOST_BODY),
        (_batch_url("as29s"), _frame("as29s", _ours(3, VIDEO_URL))),
    ]
    tabs = {"n": 0}

    async def new_page() -> ListingTab:
        tabs["n"] += 1
        return ListingTab(_listing(_ours(3)))

    page.context = SimpleNamespace(new_page=new_page)  # type: ignore[attr-defined]
    rec = await MigratedComposer().submit_and_observe(
        page,
        poll_timeout_s=2.0,
        on_started=None,
        project_id=PROJ,
    )
    assert rec.workflow_id == WF_OURS and rec.is_done and rec.video_url == VIDEO_URL
    assert tabs["n"] == 0


async def test_a_poll_timeout_re_reads_the_listing_before_raising_exit_9_1484() -> None:
    """#1484: if the poll deadline expires because the page stopped delivering status polls
    without an observed body-read error, check `Zzl0ze` once before raising exit 9."""
    from types import SimpleNamespace

    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_responses = [
        (_batch_url("MZZa6b"), _frame("MZZa6b", _ours(2))),
    ]
    tab = ListingTab(_listing(_ours(3)))

    async def new_page() -> ListingTab:
        return tab

    page.context = SimpleNamespace(new_page=new_page)  # type: ignore[attr-defined]
    rec = await MigratedComposer().submit_and_observe(
        page,
        poll_timeout_s=0.1,
        on_started=None,
        project_id=PROJ,
    )
    assert rec.workflow_id == WF_OURS and rec.is_done
    assert tab.closed


class _LatePollsPage(FakePage):
    """Fires ``late`` responses ``spacing_s`` apart once submit's own replies are out."""

    def __init__(self, late: list[tuple[str, str]], *, spacing_s: float = 0.1) -> None:
        super().__init__()
        self.late, self.spacing_s = late, spacing_s

    def _fire_submit(self) -> None:
        super()._fire_submit()
        loop = asyncio.get_event_loop()
        for i, (url, text) in enumerate(self.late, start=1):
            loop.call_later(i * self.spacing_s, self._fire_response, FakeResponse(url, text))


def _spy_listing_reads(composer: Any) -> list[tuple[float, float]]:
    """Record ``(monotonic_ts, budget_s)`` for every ``_read_listing`` call.

    When ``poll_timeout_s < LISTING_READ_BUDGET_S``, in-loop reads arrive with
    ``budget_s < LISTING_READ_BUDGET_S``, whereas the deadline read passes
    ``LISTING_READ_BUDGET_S`` directly (#1530).
    """
    reads: list[tuple[float, float]] = []
    orig = composer._read_listing

    async def spy(page: Any, project_id: str, *, budget_s: float) -> Any | None:
        reads.append((time.monotonic(), budget_s))
        return await orig(page, project_id, budget_s=budget_s)

    composer._read_listing = spy
    return reads


def _listing_tabs(page: FakePage, *listings: str) -> list[ListingTab]:
    """Each read of the listing opens the next tab; the last one repeats."""
    from types import SimpleNamespace

    opened: list[ListingTab] = []

    async def new_page() -> ListingTab:
        opened.append(ListingTab(listings[min(len(opened), len(listings) - 1)]))
        return opened[-1]

    page.context = SimpleNamespace(new_page=new_page)  # type: ignore[attr-defined]
    return opened


async def test_a_loss_cleared_by_a_readable_poll_keeps_the_recovery_watching_1484(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lost `jwpduf` and a readable running `as29s` on one tick cleared the loss before
    the loop looked; it read that as a timeout and stopped watching, so the later lost
    terminal poll went unnoticed and a finished clip waited blind for the deadline."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "RESULT_URL_GRACE_S", 0.02)
    monkeypatch.setattr(_mc_submit_observe, "LISTING_REREAD_INTERVAL_S", 0.0)
    page = _LatePollsPage([(_batch_url("jwpduf"), LOST_BODY)] * 2, spacing_s=0.2)
    page.dom.prompt = "a crane"
    page.scripted_responses = [
        (_batch_url("MZZa6b"), _frame("MZZa6b", _ours(2))),
        (_batch_url("jwpduf"), LOST_BODY),
        (_batch_url("as29s"), _frame("as29s", _ours(2))),
    ]
    tabs = _listing_tabs(page, _listing(_ours(2)), _listing(_ours(3)))
    composer = MigratedComposer()
    reads = _spy_listing_reads(composer)
    rec = await composer.submit_and_observe(
        page, poll_timeout_s=10.0, on_started=None, project_id=PROJ
    )
    assert rec.workflow_id == WF_OURS and rec.is_done
    assert len(tabs) == 2 and len(reads) == 2
    assert reads[1][1] < _mc_submit_observe.LISTING_READ_BUDGET_S, "settled only at the deadline"


async def test_a_clip_settled_from_the_listing_carries_no_listing_url_1484(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The listing's URL is an unsigned lh3 rendition that answers 302 (#948); the
    download must go through the clip route, which fetches a signed one."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "RESULT_URL_GRACE_S", 0.02)
    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_responses = [
        (_batch_url("MZZa6b"), _frame("MZZa6b", _ours(2))),
        (_batch_url("jwpduf"), LOST_BODY),
    ]
    _listing_tabs(page, _listing(_ours(3, "https://lh3.googleusercontent.com/unsigned")))
    rec = await MigratedComposer().submit_and_observe(
        page, poll_timeout_s=2.0, on_started=None, project_id=PROJ
    )
    assert rec.is_done and rec.video_url is None


async def test_repeated_lost_polls_re_read_the_listing_a_bounded_number_of_times_1484(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "RESULT_URL_GRACE_S", 0.01)
    page = _LatePollsPage([(_batch_url("jwpduf"), LOST_BODY)] * 6, spacing_s=0.05)
    page.dom.prompt = "a crane"
    page.scripted_responses = [
        (_batch_url("MZZa6b"), _frame("MZZa6b", _ours(2))),
        (_batch_url("jwpduf"), LOST_BODY),
    ]
    tabs = _listing_tabs(page, _listing(_ours(2)))
    with pytest.raises(TransportTimeoutError):
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=0.6, on_started=None, project_id=PROJ
        )
    assert len(tabs) == 2  # one within the interval, one final read at the deadline


async def test_the_default_fake_page_cannot_open_a_listing_tab() -> None:
    """The listing read must fail closed on a Playwright error, not on AttributeError."""
    from playwright.async_api import Error as PlaywrightError

    with pytest.raises(PlaywrightError):
        await FakePage().context.new_page()


def _clip_done_after(page: FakePage, done_at_s: float) -> list[float]:
    """Each listing read reports the clip running until ``done_at_s`` after the call."""
    from types import SimpleNamespace

    start = time.monotonic()
    reads: list[float] = []

    async def new_page() -> ListingTab:
        reads.append(time.monotonic() - start)
        status = 3 if reads[-1] >= done_at_s else 2
        return ListingTab(_listing(_ours(status)))

    page.context = SimpleNamespace(new_page=new_page)  # type: ignore[attr-defined]
    return reads


async def test_early_losses_leave_the_deadline_read_for_the_finished_clip_1484(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Losses while the clip still runs must not spend every listing read: the read at
    the poll deadline is the last chance for a billed clip whose terminal poll was lost."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "RESULT_URL_GRACE_S", 0.01)
    monkeypatch.setattr(_mc_submit_observe, "LISTING_REREAD_INTERVAL_S", 0.0)
    page = _LatePollsPage([(_batch_url("jwpduf"), LOST_BODY)] * 5, spacing_s=0.05)
    page.dom.prompt = "a crane"
    page.scripted_responses = [(_batch_url("MZZa6b"), _frame("MZZa6b", _ours(2)))]
    reads = _clip_done_after(page, done_at_s=0.45)
    rec = await MigratedComposer().submit_and_observe(
        page, poll_timeout_s=0.6, on_started=None, project_id=PROJ
    )
    assert rec.is_done and rec.workflow_id == WF_OURS
    assert len(reads) == _mc_submit_observe.LISTING_REREADS_MAX


async def test_a_loss_inside_the_read_interval_reads_once_the_interval_is_up_1484(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Flow sends no poll after the terminal one: a loss inside the interval must still be
    followed by a read when the interval ends, not only at the poll deadline (#1530)."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "RESULT_URL_GRACE_S", 0.01)
    monkeypatch.setattr(_mc_submit_observe, "LISTING_REREAD_INTERVAL_S", 0.3)
    page = _LatePollsPage([(_batch_url("jwpduf"), LOST_BODY)] * 2, spacing_s=0.1)
    page.dom.prompt = "a crane"
    page.scripted_responses = [(_batch_url("MZZa6b"), _frame("MZZa6b", _ours(2)))]
    tabs = _listing_tabs(page, _listing(_ours(2)), _listing(_ours(3)))
    composer = MigratedComposer()
    reads = _spy_listing_reads(composer)
    rec = await composer.submit_and_observe(
        page, poll_timeout_s=10.0, on_started=None, project_id=PROJ
    )
    assert rec.is_done
    assert len(tabs) == 2 and len(reads) == 2
    assert reads[1][0] - reads[0][0] >= 0.25, "second read fired before the interval elapsed"
    assert reads[1][1] < _mc_submit_observe.LISTING_READ_BUDGET_S, "read only at the poll deadline"


async def test_a_clip_adopted_from_the_listing_carries_no_listing_url_1484(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The adoption path after a lost submit reply has the same unsigned lh3 URL (#948)."""
    monkeypatch.setattr(_mc_submit_observe, "SUBMIT_REPLY_BUDGET_S", 0.05)
    monkeypatch.setattr(_mc_submit_observe, "RESULT_URL_GRACE_S", 0.01)
    lh3 = "https://lh3.googleusercontent.com/unsigned"
    rec, _ = await _observe_lost([], tab=ListingTab(_listing(_ours(3, lh3))))
    assert rec.is_done and rec.video_url is None


async def test_a_stale_running_frame_after_a_lost_terminal_poll_still_reads_the_listing_1484(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A readable running frame landing after the evicted terminal poll used to clear the
    loss; Flow then sends nothing more and the finished clip waited for the deadline."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "RESULT_URL_GRACE_S", 0.05)
    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_responses = [
        (_batch_url("MZZa6b"), _frame("MZZa6b", _ours(2))),
        (_batch_url("jwpduf"), LOST_BODY),
        (_batch_url("as29s"), _frame("as29s", _ours(2))),
    ]
    tabs = _listing_tabs(page, _listing(_ours(3)))
    composer = MigratedComposer()
    reads = _spy_listing_reads(composer)
    rec = await composer.submit_and_observe(
        page, poll_timeout_s=10.0, on_started=None, project_id=PROJ
    )
    assert rec.is_done and rec.workflow_id == WF_OURS
    assert len(tabs) == 1 and len(reads) == 1
    assert reads[0][1] < _mc_submit_observe.LISTING_READ_BUDGET_S, "settled only at the deadline"


async def test_a_clip_settled_from_the_listing_skips_the_result_url_grace_1484(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No as29s with a signed URL follows a listing read, so waiting for one is dead time."""
    import structlog.testing

    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "RESULT_URL_GRACE_S", 0.05)
    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_responses = [
        (_batch_url("MZZa6b"), _frame("MZZa6b", _ours(2))),
        (_batch_url("jwpduf"), LOST_BODY),
    ]
    _listing_tabs(page, _listing(_ours(3)))
    with structlog.testing.capture_logs() as logs:
        rec = await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=5.0, on_started=None, project_id=PROJ
        )
    assert rec.is_done and rec.video_url is None
    assert not any(e.get("event") == "migrated.result_url_not_observed" for e in logs)


class _OtherEngineError(Exception):
    """Stands in for patchright's Error, which is not a playwright Error subclass."""


def _with_other_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    from playwright.async_api import Error as PwError

    from gflow_cli.api import _engine

    monkeypatch.setattr(_engine, "retryable_engine_errors", lambda: (PwError, _OtherEngineError))


async def test_a_billed_clip_unreadable_under_another_engine_says_recover_it_1484(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """patchright raises its own Error class; the free-recovery hint must still apply."""
    from gflow_cli.api.transports import migrated_recover
    from gflow_cli.api.transports.batchexecute import GenerationRecord
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    _with_other_engine(monkeypatch)

    async def read_clip(
        _page: Any,
        *,
        project_id: str,
        media_id: str,
        workflow_id: str | None = None,
        wait_s: float = 0.0,
    ) -> tuple[str, bytes]:
        raise _OtherEngineError("goto: Timeout 30000ms exceeded")

    monkeypatch.setattr(migrated_recover, "read_clip", read_clip)
    with pytest.raises(MediaDownloadError) as ei:
        await MigratedComposer.clip_bytes(
            FakePage(), GenerationRecord(WF_OURS, PROJ_UUID, MEDIA_OURS, 3)
        )
    assert f"gflow data download {MEDIA_OURS}" in ei.value.remediation_hint


async def test_a_finished_clip_adopted_from_the_listing_skips_the_url_grace_1484(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No signed URL follows a listing read, so the adoption path must not wait for one."""
    import structlog.testing

    monkeypatch.setattr(_mc_submit_observe, "SUBMIT_REPLY_BUDGET_S", 0.05)
    monkeypatch.setattr(_mc_submit_observe, "RESULT_URL_GRACE_S", 0.5)
    with structlog.testing.capture_logs() as logs:
        rec, _ = await _observe_lost([], tab=ListingTab(_listing(_ours(3, VIDEO_URL))))
    assert rec.is_done and rec.video_url is None
    assert not any(e.get("event") == "migrated.result_url_not_observed" for e in logs)


class _FailingTab:
    """A listing tab whose load and close both raise another engine's error."""

    def on(self, *_: Any) -> None:
        pass

    async def goto(self, *_: Any, **__: Any) -> None:
        raise _OtherEngineError("goto: Timeout 30000ms exceeded")

    async def close(self) -> None:
        raise _OtherEngineError("Target closed")


class _CountingContext:
    def __init__(self, tab: Any) -> None:
        self.tab = tab
        self.opened = 0

    async def new_page(self) -> Any:
        self.opened += 1
        return self.tab


async def test_a_listing_tab_failing_under_another_engine_reads_as_no_listing_1484(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """patchright's errors are separate classes; the caller's exit 9 must still apply."""
    _with_other_engine(monkeypatch)
    page = FakePage()
    page.context = _CountingContext(_FailingTab())
    assert await _mc_submit_observe.read_project_listing(page, PROJ, budget_s=5.0) is None


async def test_a_spent_budget_opens_no_listing_tab_1484() -> None:
    """goto(timeout=0) means no timeout at all, so a spent budget must not navigate."""
    page = FakePage()
    page.context = ctx = _CountingContext(_FailingTab())
    assert await _mc_submit_observe.read_project_listing(page, PROJ, budget_s=0.0) is None
    assert ctx.opened == 0


async def test_polls_whose_bodies_are_all_lost_still_count_as_flow_working_1484(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Flow polls while the clip runs; an evicted body is still a poll. Counting only
    readable frames read every eviction as silence and spent the listing reads early."""
    from types import SimpleNamespace

    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "RESULT_URL_GRACE_S", 0.15)
    monkeypatch.setattr(_mc_submit_observe, "LISTING_REREAD_INTERVAL_S", 0.0)
    page = _LatePollsPage([(_batch_url("jwpduf"), LOST_BODY)] * 8, spacing_s=0.05)
    page.dom.prompt = "a crane"
    page.scripted_responses = [
        (_batch_url("MZZa6b"), _frame("MZZa6b", _ours(2))),
        (_batch_url("jwpduf"), LOST_BODY),
    ]
    jwpduf_fired = 0
    orig_fire = page._fire_response

    def track_fire(response: FakeResponse) -> None:
        nonlocal jwpduf_fired
        if "jwpduf" in response.url:
            jwpduf_fired += 1
        orig_fire(response)

    page._fire_response = track_fire  # type: ignore[method-assign]
    polls_at_read: list[int] = []

    async def new_page() -> ListingTab:
        polls_at_read.append(jwpduf_fired)
        status = 3 if jwpduf_fired >= 9 else 2
        return ListingTab(_listing(_ours(status)))

    page.context = SimpleNamespace(new_page=new_page)  # type: ignore[attr-defined]
    composer = MigratedComposer()
    reads = _spy_listing_reads(composer)
    rec = await composer.submit_and_observe(
        page, poll_timeout_s=10.0, on_started=None, project_id=PROJ
    )
    assert rec.is_done
    assert polls_at_read == [9], "read the listing while Flow was still polling"
    assert len(reads) == 1
    assert reads[0][1] < _mc_submit_observe.LISTING_READ_BUDGET_S, "settled only at the deadline"


#: Strong references to background tasks the #1518 tests start: asyncio keeps only weak ones.
_BACKGROUND: set[asyncio.Task[Any]] = set()


def _keep(task: asyncio.Task[Any]) -> None:
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)


async def test_unguarded_request_check_verdict_during_terminal_wait_is_raised_1518() -> None:
    """#1518: on_request stays registered while _finish_submitted waits for terminal status;
    an unguarded request_check verdict recorded during that wait must be raised on settle."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "keep going"
    page.scripted_responses = [
        (_batch_url("fZytfe"), _frame("fZytfe", [None, 881, [[MEDIA]], [[_record(6)]]])),
    ]

    def check(rpcid: str, body: str) -> WireFormatError | None:
        return WireFormatError(detail="late wrong clip") if "late-wrong" in body else None

    async def on_started(_started: Any) -> None:
        listeners = page.listeners("request")
        assert len(listeners) == 1
        late_req = FakeRequest(_batch_url("fZytfe"), "f.req=late-wrong-clip")
        for listener in listeners:
            await _maybe_await(listener(late_req))
        page._fire_response(
            FakeResponse(_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL)))
        )

    from gflow_cli.errors import is_retryable

    with pytest.raises(WireFormatError, match="late wrong clip") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=on_started,
            project_id=PROJ,
            submit_rpcs=("fZytfe",),
            request_check=check,
        )
    assert (ei.value.charged, ei.value.resolved_next_action(), is_retryable(ei.value)) == (
        "maybe",
        "reconcile",
        False,
    )
    # The clip that finished stays recoverable from the error, in the field and the text.
    assert getattr(ei.value, "completed_media_ids", None) == [MEDIA]
    assert MEDIA in ei.value.detail and "data download" in ei.value.detail
    # `video chain` wraps str(exc), so the message must carry the clip id too.
    assert MEDIA in str(ei.value)


async def test_unguarded_observed_body_problem_during_terminal_wait_is_raised_1518() -> None:
    """#1518: an unguarded submit body problem seen during _finish_submitted is also raised."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "a crane"
    page.scripted_responses = [
        (_batch_url("eb1hJf"), _frame("eb1hJf", [None, 881, [[MEDIA]], [[_record(6)]]])),
    ]

    async def on_started(_started: Any) -> None:
        late_req = FakeRequest(_batch_url("eb1hJf"), _i2v_body(media_id="wrong-media-id"))
        for listener in page.listeners("request"):
            await _maybe_await(listener(late_req))
        page._fire_response(
            FakeResponse(_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL)))
        )

    with pytest.raises(WireFormatError) as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=on_started,
            project_id=PROJ,
            expect_media_id=MEDIA_UP,
        )
    assert ei.value.charged == "maybe"


async def test_guarded_abort_during_terminal_wait_keeps_completed_clip_1518() -> None:
    """#1518 + #1320: when the route guard aborts a stray request during _finish_submitted,
    the settled billed clip returns without falsely raising the pre-guard shadow."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    def check(_rpcid: str, body: str) -> WireFormatError | None:
        return WireFormatError(detail="stray duplicate") if "stray-dup" in body else None

    page = RoutingPage()
    page.dom.prompt = "keep going"
    page.scripted_request = ("fZytfe", "f.req=clean-submit")
    page.scripted_responses = [
        (_batch_url("fZytfe"), _frame("fZytfe", [None, 881, [[MEDIA]], [[_record(6)]]])),
    ]

    async def on_started(_started: Any) -> None:
        stray_req = FakeRequest(_batch_url("fZytfe"), "f.req=stray-dup")
        for listener in page.listeners("request"):
            await _maybe_await(listener(stray_req))
        route = FakeRoute()
        await page.routes[-1][1](route, stray_req)
        page.route_outcomes.append(route.outcome)
        page._fire_response(
            FakeResponse(_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL)))
        )

    rec = await MigratedComposer().submit_and_observe(
        page,
        poll_timeout_s=2.0,
        on_started=on_started,
        project_id=PROJ,
        submit_rpcs=("fZytfe",),
        request_check=check,
    )
    assert rec.is_done and rec.media_id == MEDIA
    assert page.route_outcomes == ["fallback", "abort"]


@pytest.mark.usefixtures("_fast_recovery")
async def test_unguarded_image_problem_during_grid_recovery_is_raised_1518() -> None:
    """#1518 sibling: an unguarded image request observed while _recover_images polls the
    grid must be raised instead of silently returning recovered tiles."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    class _LateImageSubmitPage(FakePage):
        async def evaluate(self, expression: str, argument: Any = None) -> Any:
            if "flow-image-tile" in expression and len(self.dom.grid_reads) == 1:
                late_req = FakeRequest(_batch_url("ogiZ0b"), "")
                for listener in self.listeners("request"):
                    await _maybe_await(listener(late_req))
            return await super().evaluate(expression, argument)

    page = _LateImageSubmitPage()
    page.dom.prompt = "a blue cup"
    page.dom.grid_reads = [[_tile(OLD_TILE)], [_tile(OLD_TILE), _tile(NEW_TILE)]]
    page.scripted_responses = [(_batch_url("ogiZ0b"), LOST_BODY)]

    with pytest.raises(WireFormatError) as ei:
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup"), reference_ids=("m-1",)
        )
    assert ei.value.charged == "maybe"
    # The recovered image is named; `gflow data download` refuses images, so no hint.
    assert getattr(ei.value, "completed_media_ids", None) == [NEW_TILE]
    assert NEW_TILE in ei.value.detail and "data download" not in ei.value.detail


@pytest.mark.usefixtures("_fast_recovery")
@pytest.mark.parametrize("recovered", [False, True])
async def test_a_stated_refusal_survives_a_lost_image_reply_2226(
    monkeypatch: pytest.MonkeyPatch, recovered: bool
) -> None:
    """No image came back after a lost body: the refusal Flow stated is the outcome."""
    import contextlib
    from collections.abc import AsyncIterator

    from gflow_cli.api.transports import _mc_submit_observe as observe
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import WafRejectionError

    @contextlib.asynccontextmanager
    async def refused(
        _page: Any, _before: Any, lost: Any, **_kwargs: Any
    ) -> AsyncIterator[asyncio.Future[Any]]:
        closed: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        closed.set_result(WafRejectionError(detail="Flow refused the token"))
        try:
            yield closed
        finally:
            assert lost()  # so a composer error row cannot replace the refusal during recovery

    monkeypatch.setattr(observe, "_closed_or_composer_error", refused)
    page = FakePage()
    page.dom.prompt = "a blue cup"
    old, new = _tile(OLD_TILE), _tile(NEW_TILE)
    page.dom.grid_reads = [[old], [old, new] if recovered else [old]]
    page.scripted_responses = [(_batch_url("ogiZ0b"), LOST_BODY)]

    request = GenerateImageRequest(prompt="a blue cup")
    submit = MigratedComposer().submit_images_and_observe(page, request)
    if recovered:
        assert [image.media_name for image in await submit] == [NEW_TILE]
    else:
        with pytest.raises(WafRejectionError, match="Flow refused the token"):
            await submit


async def test_guarded_abort_does_not_suppress_earlier_unguarded_verdict_1518() -> None:
    """#1518 review: aborting request B must only remove B's shadow, never A's unguarded verdict."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable

    def check(_rpcid: str, body: str) -> WireFormatError | None:
        if "unguarded-a" in body:
            return WireFormatError(detail="unguarded request A")
        if "guarded-b" in body:
            return WireFormatError(detail="guarded request B")
        return None

    page = RoutingPage()
    page.dom.prompt = "keep going"
    page.scripted_request = ("fZytfe", "f.req=clean-submit")
    page.scripted_responses = [
        (_batch_url("fZytfe"), _frame("fZytfe", [None, 881, [[MEDIA]], [[_record(6)]]])),
    ]

    async def on_started(_started: Any) -> None:
        req_a = FakeRequest(_batch_url("fZytfe"), "f.req=unguarded-a")
        req_b = FakeRequest(_batch_url("fZytfe"), "f.req=guarded-b")
        for listener in page.listeners("request"):
            await _maybe_await(listener(req_a))
            await _maybe_await(listener(req_b))
        route_b = FakeRoute()
        await page.routes[-1][1](route_b, req_b)
        page.route_outcomes.append(route_b.outcome)
        page._fire_response(
            FakeResponse(_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL)))
        )

    with pytest.raises(WireFormatError, match="unguarded request A") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=on_started,
            project_id=PROJ,
            submit_rpcs=("fZytfe",),
            request_check=check,
        )
    assert page.route_outcomes == ["fallback", "abort"]
    assert (ei.value.charged, ei.value.resolved_next_action(), is_retryable(ei.value)) == (
        "maybe",
        "reconcile",
        False,
    )


async def test_unguarded_verdict_after_earlier_guarded_abort_is_still_raised_1518() -> None:
    """#1518 review: an earlier route_error must not mute a later unguarded request C."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    def check(_rpcid: str, body: str) -> WireFormatError | None:
        if "guarded-b" in body:
            return WireFormatError(detail="guarded request B")
        if "unguarded-c" in body:
            return WireFormatError(detail="unguarded request C")
        return None

    page = RoutingPage()
    page.dom.prompt = "keep going"
    page.scripted_request = ("fZytfe", "f.req=clean-submit")
    page.scripted_responses = [
        (_batch_url("fZytfe"), _frame("fZytfe", [None, 881, [[MEDIA]], [[_record(6)]]])),
    ]

    async def on_started(_started: Any) -> None:
        req_b = FakeRequest(_batch_url("fZytfe"), "f.req=guarded-b")
        req_c = FakeRequest(_batch_url("fZytfe"), "f.req=unguarded-c")
        for listener in page.listeners("request"):
            await _maybe_await(listener(req_b))
        route_b = FakeRoute()
        await page.routes[-1][1](route_b, req_b)
        page.route_outcomes.append(route_b.outcome)
        for listener in page.listeners("request"):
            await _maybe_await(listener(req_c))
        page._fire_response(
            FakeResponse(_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL)))
        )

    with pytest.raises(WireFormatError, match="unguarded request C") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=on_started,
            project_id=PROJ,
            submit_rpcs=("fZytfe",),
            request_check=check,
        )
    assert page.route_outcomes == ["fallback", "abort"]
    assert ei.value.charged == "maybe"


async def test_in_flight_guard_abort_completing_after_terminal_status_keeps_clip_1518() -> None:
    """#1518 review: if _finish_submitted returns while guard's route.abort() is still pending,
    the check waits for the in-flight abort rather than raising the listener's pre-guard shadow."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    def check(_rpcid: str, body: str) -> WireFormatError | None:
        return WireFormatError(detail="stray duplicate") if "stray-dup" in body else None

    class _SlowAbortRoute(FakeRoute):
        def __init__(self, release: asyncio.Event) -> None:
            super().__init__()
            self.release = release
            self.abort_entered = asyncio.Event()

        async def abort(self) -> None:
            self.abort_entered.set()
            await self.release.wait()
            self.outcome = "abort"

    page = RoutingPage()
    page.dom.prompt = "keep going"
    page.scripted_request = ("fZytfe", "f.req=clean-submit")
    page.scripted_responses = [
        (_batch_url("fZytfe"), _frame("fZytfe", [None, 881, [[MEDIA]], [[_record(6)]]])),
    ]
    release_abort = asyncio.Event()
    slow_route = _SlowAbortRoute(release_abort)
    guard_task: asyncio.Task[Any] | None = None

    async def on_started(_started: Any) -> None:
        nonlocal guard_task
        stray_req = FakeRequest(_batch_url("fZytfe"), "f.req=stray-dup")
        for listener in page.listeners("request"):
            await _maybe_await(listener(stray_req))
        guard_task = asyncio.create_task(page.routes[-1][1](slow_route, stray_req))
        await slow_route.abort_entered.wait()
        # Terminal status lands BEFORE slow_route.abort() resumes and sets route_error.
        page._fire_response(
            FakeResponse(_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL)))
        )

        async def finish_abort() -> None:
            await asyncio.sleep(0.02)
            release_abort.set()

        _keep(asyncio.create_task(finish_abort()))

    rec = await MigratedComposer().submit_and_observe(
        page,
        poll_timeout_s=2.0,
        on_started=on_started,
        project_id=PROJ,
        submit_rpcs=("fZytfe",),
        request_check=check,
    )
    assert rec.is_done and rec.media_id == MEDIA
    assert guard_task is not None
    await guard_task
    assert slow_route.outcome == "abort"


@pytest.mark.usefixtures("_fast_recovery")
async def test_image_guarded_abort_does_not_suppress_earlier_unguarded_problem_1518() -> None:
    """#1518 review (image sibling): a guarded abort of B must not hide unguarded problem A."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    class _MixedImagePage(RoutingPage):
        injected = False

        def _fire_submit(self) -> None:
            FakePage._fire_submit(self)

        async def evaluate(self, expression: str, argument: Any = None) -> Any:
            if (
                not self.injected
                and "flow-image-tile" in expression
                and len(self.dom.grid_reads) == 1
            ):
                self.injected = True
                req_a = FakeRequest(_batch_url("ogiZ0b"), "")
                req_b = FakeRequest(_batch_url("ogiZ0b"), "")
                for listener in self.listeners("request"):
                    await _maybe_await(listener(req_a))
                    await _maybe_await(listener(req_b))
                route_b = FakeRoute()
                await self.routes[-1][1](route_b, req_b)
                self.route_outcomes.append(route_b.outcome)
            return await super().evaluate(expression, argument)

    page = _MixedImagePage()
    page.dom.prompt = "a blue cup"
    page.dom.grid_reads = [[_tile(OLD_TILE)], [_tile(OLD_TILE), _tile(NEW_TILE)]]
    page.scripted_responses = [(_batch_url("ogiZ0b"), LOST_BODY)]

    with pytest.raises(WireFormatError) as ei:
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup"), reference_ids=("m-1",)
        )
    assert page.route_outcomes == ["abort"]
    assert ei.value.charged == "maybe"


@pytest.mark.usefixtures("_fast_recovery")
async def test_image_in_flight_guard_abort_during_recovery_keeps_images_1518() -> None:
    """#1518 review (image sibling): pending guard abort clears its verdict before return."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    class _SlowImageAbortRoute(FakeRoute):
        def __init__(self, release: asyncio.Event) -> None:
            super().__init__()
            self.release = release
            self.abort_entered = asyncio.Event()

        async def abort(self) -> None:
            self.abort_entered.set()
            await self.release.wait()
            self.outcome = "abort"

    release_abort = asyncio.Event()
    slow_route = _SlowImageAbortRoute(release_abort)
    guard_task: asyncio.Task[Any] | None = None

    class _SlowGuardImagePage(RoutingPage):
        injected = False

        def _fire_submit(self) -> None:
            FakePage._fire_submit(self)

        async def evaluate(self, expression: str, argument: Any = None) -> Any:
            nonlocal guard_task
            if (
                not self.injected
                and "flow-image-tile" in expression
                and len(self.dom.grid_reads) == 1
            ):
                self.injected = True
                req = FakeRequest(_batch_url("ogiZ0b"), "")
                for listener in self.listeners("request"):
                    await _maybe_await(listener(req))
                guard_task = asyncio.create_task(self.routes[-1][1](slow_route, req))
                await slow_route.abort_entered.wait()

                async def finish_abort() -> None:
                    await asyncio.sleep(0.02)
                    release_abort.set()

                _keep(asyncio.create_task(finish_abort()))
            return await super().evaluate(expression, argument)

    page = _SlowGuardImagePage()
    page.dom.prompt = "a blue cup"
    page.dom.grid_reads = [[_tile(OLD_TILE)], [_tile(OLD_TILE), _tile(NEW_TILE)]]
    page.scripted_responses = [(_batch_url("ogiZ0b"), LOST_BODY)]

    images = await MigratedComposer().submit_images_and_observe(
        page, GenerateImageRequest(prompt="a blue cup"), reference_ids=("m-1",)
    )
    assert [i.media_name for i in images] == [NEW_TILE]
    assert guard_task is not None
    await guard_task
    assert slow_route.outcome == "abort"


async def test_guard_that_starts_after_the_terminal_status_still_keeps_the_clip_1518() -> None:
    """#1518 review: Playwright starts the route guard a few loop turns after the request
    event, so the terminal status can land first. The settle waits for the guard's
    judgment instead of raising the listener's pre-guard verdict."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    def check(_rpcid: str, body: str) -> WireFormatError | None:
        return WireFormatError(detail="stray duplicate") if "stray-dup" in body else None

    page = RoutingPage()
    page.dom.prompt = "keep going"
    page.scripted_request = ("fZytfe", "f.req=clean-submit")
    page.scripted_responses = [
        (_batch_url("fZytfe"), _frame("fZytfe", [None, 881, [[MEDIA]], [[_record(6)]]])),
    ]
    route = FakeRoute()

    async def on_started(_started: Any) -> None:
        stray_req = FakeRequest(_batch_url("fZytfe"), "f.req=stray-dup")
        for listener in page.listeners("request"):
            await _maybe_await(listener(stray_req))
        page._fire_response(
            FakeResponse(_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL)))
        )

        async def late_guard() -> None:
            await asyncio.sleep(0.05)  # the guard has not started when the run settles
            await page.routes[-1][1](route, stray_req)

        _keep(asyncio.create_task(late_guard()))

    rec = await MigratedComposer().submit_and_observe(
        page,
        poll_timeout_s=2.0,
        on_started=on_started,
        project_id=PROJ,
        submit_rpcs=("fZytfe",),
        request_check=check,
    )
    assert rec.is_done and rec.media_id == MEDIA
    assert route.outcome == "abort"


async def test_flagged_request_no_guard_judges_is_raised_after_the_wait_1518(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A flagged request the guard never judges (one the route did not intercept) is
    raised once GUARD_JUDGE_WAIT_S runs out, as possibly billed, naming the finished clip."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "GUARD_JUDGE_WAIT_S", 0.1)

    def check(_rpcid: str, body: str) -> WireFormatError | None:
        return WireFormatError(detail="unrouted stray") if "unrouted" in body else None

    page = RoutingPage()
    page.dom.prompt = "keep going"
    page.scripted_request = ("fZytfe", "f.req=clean-submit")
    page.scripted_responses = [
        (_batch_url("fZytfe"), _frame("fZytfe", [None, 881, [[MEDIA]], [[_record(6)]]])),
    ]

    async def on_started(_started: Any) -> None:
        for listener in page.listeners("request"):
            await _maybe_await(listener(FakeRequest(_batch_url("fZytfe"), "f.req=unrouted")))
        page._fire_response(
            FakeResponse(_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL)))
        )

    started_at = time.monotonic()
    with pytest.raises(WireFormatError, match="unrouted stray") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=on_started,
            project_id=PROJ,
            submit_rpcs=("fZytfe",),
            request_check=check,
        )
    assert time.monotonic() - started_at < 1.5
    assert ei.value.charged == "maybe"
    assert getattr(ei.value, "completed_media_ids", None) == [MEDIA]


async def test_unguarded_verdict_outranks_a_non_timeout_failure_of_the_wait_1518() -> None:
    """Not only a timeout: whatever ends the terminal wait, a stray submit that left during
    it is what the user must see, because it may be billed."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    def check(_rpcid: str, body: str) -> WireFormatError | None:
        return WireFormatError(detail="late bad clip") if "late-bad" in body else None

    page = FakePage()
    page.dom.prompt = "keep going"
    page.scripted_responses = [
        (_batch_url("fZytfe"), _frame("fZytfe", [None, 881, [[MEDIA]], [[_record(6)]]])),
    ]

    async def on_started(_started: Any) -> None:
        for listener in page.listeners("request"):
            await _maybe_await(listener(FakeRequest(_batch_url("fZytfe"), "f.req=late-bad")))
        raise RuntimeError("the wait failed for another reason")

    with pytest.raises(WireFormatError, match="late bad clip"):
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=on_started,
            project_id=PROJ,
            submit_rpcs=("fZytfe",),
            request_check=check,
        )


def _stray_after_clean_page(clean: FakeRequest, stray: FakeRequest, *, reply_delay: float = 0.0):
    """A page that sends the run's clean submit, then a stray the guard aborts, then the
    scripted replies (``reply_delay`` after the stray, to land them after the refusal)."""

    class _StrayPage(RoutingPage):
        def _fire_submit(self) -> None:
            async def go() -> None:
                for request in (clean, stray):
                    for handler in list(self._handlers["request"]):
                        await _maybe_await(handler(request))
                    route = FakeRoute()
                    await self.routes[-1][1](route, request)
                    self.route_outcomes.append(route.outcome)
                await asyncio.sleep(reply_delay)
                for u, text in self.scripted_responses:
                    self._fire_response(FakeResponse(u, text))

            _keep(asyncio.get_event_loop().create_task(go()))

    return _StrayPage()


def _stray_check(_rpcid: str, body: str) -> WireFormatError | None:
    return WireFormatError(detail="stray second submit") if "stray" in body else None


_ACCEPTED_THEN_DONE = [
    (_batch_url("fZytfe"), _frame("fZytfe", [None, 881, [[MEDIA]], [[_record(6)]]])),
    (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
]


@pytest.mark.parametrize("reply_delay", [0.0, 0.2], ids=["reply-first", "refusal-first"])
async def test_a_stray_abort_after_the_submit_left_keeps_the_runs_clip_1529(
    reply_delay: float,
) -> None:
    """#1529 item 6: the guard aborts a stray after the run's own submit passed it. The
    aborted stray never reached Flow, so it does not fail the run, whether the submit's
    reply was read before the refusal or lands after it: the wait goes on to the clip."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = _stray_after_clean_page(
        FakeRequest(_batch_url("fZytfe"), "f.req=clean-submit"),
        FakeRequest(_batch_url("fZytfe"), "f.req=stray"),
        reply_delay=reply_delay,
    )
    page.dom.prompt = "keep going"
    page.scripted_request = ("fZytfe", "f.req=clean-submit")
    page.scripted_responses = list(_ACCEPTED_THEN_DONE)

    rec = await MigratedComposer().submit_and_observe(
        page,
        poll_timeout_s=2.0,
        on_started=None,
        project_id=PROJ,
        submit_rpcs=("fZytfe",),
        request_check=_stray_check,
    )
    assert rec.is_done and rec.media_id == MEDIA
    assert page.route_outcomes == ["fallback", "abort"]


async def test_a_body_guard_stray_after_the_submit_left_never_says_safe_to_rerun_1518() -> None:
    """The body guard builds its refusal with the "billed nothing, safe to re-run" hint;
    once the run's own submit has left, a reply that never comes is outcome-unknown
    (possibly billed), never that refusal (#1529 item 6)."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable

    page = _stray_after_clean_page(
        FakeRequest(_batch_url("eb1hJf"), _i2v_body()),
        FakeRequest(_batch_url("eb1hJf"), _i2v_body(media_id="wrong-media-id")),
    )
    page.dom.prompt = "a crane"
    page.scripted_request = ("eb1hJf", _i2v_body())

    with pytest.raises(TransportTimeoutError) as ei:
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=0.3, on_started=None, project_id=PROJ, expect_media_id=MEDIA_UP
        )
    assert page.route_outcomes == ["fallback", "abort"]
    assert (ei.value.charged, is_retryable(ei.value)) == ("maybe", False)
    assert "Safe to re-run" not in (ei.value.remediation_hint or "")


async def test_a_poll_passing_the_guard_does_not_count_as_the_submit_leaving_1518() -> None:
    """Status polls go through the same guard. Only a submit rpc marks the run's submit as
    gone, so a refusal of the run's first submit stays unbilled and retryable."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable

    def check(_rpcid: str, body: str) -> WireFormatError | None:
        return WireFormatError(detail="wrong submit") if "wrong" in body else None

    class _PollThenRefusedPage(RoutingPage):
        def _fire_submit(self) -> None:
            poll = FakeRequest(_batch_url("jwpduf"), "f.req=poll")
            own = FakeRequest(_batch_url("fZytfe"), "f.req=wrong")

            async def go() -> None:
                for request in (poll, own):
                    for handler in list(self._handlers["request"]):
                        await _maybe_await(handler(request))
                    route = FakeRoute()
                    await self.routes[-1][1](route, request)
                    self.route_outcomes.append(route.outcome)

            _keep(asyncio.get_event_loop().create_task(go()))

    page = _PollThenRefusedPage()
    page.dom.prompt = "keep going"
    page.scripted_request = ("fZytfe", "f.req=wrong")

    with pytest.raises(WireFormatError, match="wrong submit") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=None,
            project_id=PROJ,
            submit_rpcs=("fZytfe",),
            request_check=check,
        )
    assert page.route_outcomes == ["fallback", "abort"]
    assert (ei.value.charged, is_retryable(ei.value)) == ("no", True)


@pytest.mark.usefixtures("_fast_recovery")
async def test_an_image_stray_after_the_image_submit_left_is_not_unbilled_1518(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The image guard marks the run's submit as gone when it lets it through: a stray
    aborted after that does not end the run (#1529 item 6), and a reply that never comes
    is possibly billed, never "safe to re-run"."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable
    from tests.api.transports.test_migrated_images import REFERENCE, submit_body

    class _ContinuingRoute(FakeRoute):
        async def continue_(self) -> None:
            self.outcome = "continue"

    class _ImageStrayPage(RoutingPage):
        def _fire_submit(self) -> None:
            clean = FakeRequest(
                _batch_url("ogiZ0b"), submit_body(media=(REFERENCE,), model="NARWHAL")
            )
            stray = FakeRequest(_batch_url("ogiZ0b"), "")

            async def go() -> None:
                for request in (clean, stray):
                    for handler in list(self._handlers["request"]):
                        await _maybe_await(handler(request))
                    route = _ContinuingRoute()
                    await self.routes[-1][1](route, request)
                    self.route_outcomes.append(route.outcome)

            _keep(asyncio.get_event_loop().create_task(go()))

    monkeypatch.setattr(_mc_submit_observe, "IMAGE_REPLY_BUDGET_S", 0.3)
    page = _ImageStrayPage()
    page.dom.prompt = "a blue cup"

    with pytest.raises(TransportTimeoutError) as ei:
        await MigratedComposer().submit_images_and_observe(
            page, GenerateImageRequest(prompt="a blue cup"), reference_ids=(REFERENCE,)
        )
    assert page.route_outcomes == ["continue", "abort"]
    assert (ei.value.charged, is_retryable(ei.value)) == ("maybe", False)


async def test_a_clean_run_settles_without_waiting_for_the_guard_1518(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With nothing flagged, the settle never waits: a healthy run pays nothing."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "GUARD_JUDGE_WAIT_S", 5.0)
    page = RoutingPage()
    page.dom.prompt = "keep going"
    page.scripted_request = ("fZytfe", "f.req=clean-submit")
    page.scripted_responses = [
        (_batch_url("fZytfe"), _frame("fZytfe", [None, 881, [[MEDIA]], [[_record(6)]]])),
    ]

    async def on_started(_started: Any) -> None:
        page._fire_response(
            FakeResponse(_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL)))
        )

    started_at = time.monotonic()
    rec = await MigratedComposer().submit_and_observe(
        page, poll_timeout_s=2.0, on_started=on_started, project_id=PROJ, submit_rpcs=("fZytfe",)
    )
    assert rec.is_done and rec.media_id == MEDIA
    assert time.monotonic() - started_at < 1.0


async def test_unguarded_verdict_during_terminal_timeout_is_raised_1518() -> None:
    """#1518 review: an unguarded verdict seen before terminal timeout wins over timeout."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = FakePage()
    page.dom.prompt = "keep going"
    page.scripted_responses = [
        (_batch_url("fZytfe"), _frame("fZytfe", [None, 881, [[MEDIA]], [[_record(6)]]])),
    ]

    def check(_rpcid: str, body: str) -> WireFormatError | None:
        return WireFormatError(detail="late bad clip") if "late-bad" in body else None

    async def on_started(_started: Any) -> None:
        late_req = FakeRequest(_batch_url("fZytfe"), "f.req=late-bad")
        for listener in page.listeners("request"):
            await _maybe_await(listener(late_req))

    with pytest.raises(WireFormatError, match="late bad clip") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=0.05,
            on_started=on_started,
            project_id=PROJ,
            submit_rpcs=("fZytfe",),
            request_check=check,
        )
    assert ei.value.charged == "maybe"
    # The run's own clip, which Flow may still finish and bill, stays named.
    assert getattr(ei.value, "completed_media_ids", None) == [MEDIA]


async def test_image_result_arriving_during_refusal_wait_is_returned_1518(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1518 review: if the image reply lands while _raise_if_refused awaits, return it."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "IMAGE_REPLY_BUDGET_S", 0.01)
    orig_check = _mc_submit_observe._raise_if_refused
    page = FakePage()
    page.dom.prompt = "a blue cup"

    async def late_reply_during_check(
        route_error: Any, verdicts: Any, submit_left: Any, **kwargs: Any
    ) -> None:
        page._fire_response(FakeResponse(_batch_url("ogiZ0b"), _image_frame()))
        await asyncio.sleep(0)
        await orig_check(route_error, verdicts, submit_left, **kwargs)

    monkeypatch.setattr(_mc_submit_observe, "_raise_if_refused", late_reply_during_check)
    images = await MigratedComposer().submit_images_and_observe(
        page, GenerateImageRequest(prompt="a blue cup")
    )
    assert len(images) == 1


async def test_a_guard_refusal_of_b_does_not_hide_an_unguarded_stray_a_1529(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1529 item 2: request A left unguarded (it may have reached Flow) before the guard
    aborted request B. A's verdict is raised, possibly billed, not B's "retry"."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable

    monkeypatch.setattr(_mc_submit_observe, "GUARD_JUDGE_WAIT_S", 0.05)

    def check(_rpcid: str, body: str) -> WireFormatError | None:
        if "unguarded-a" in body:
            return WireFormatError(detail="unguarded request A")
        if "guarded-b" in body:
            return WireFormatError(detail="guarded request B")
        return None

    class _UnguardedThenGuardedPage(RoutingPage):
        def _fire_submit(self) -> None:
            req_a = FakeRequest(_batch_url("fZytfe"), "f.req=unguarded-a")
            req_b = FakeRequest(_batch_url("fZytfe"), "f.req=guarded-b")

            async def go() -> None:
                for handler in list(self._handlers["request"]):
                    await _maybe_await(handler(req_a))
                    await _maybe_await(handler(req_b))
                route_b = FakeRoute()
                await self.routes[-1][1](route_b, req_b)
                self.route_outcomes.append(route_b.outcome)

            _keep(asyncio.get_event_loop().create_task(go()))

    page = _UnguardedThenGuardedPage()
    page.dom.prompt = "keep going"
    page.scripted_request = ("fZytfe", "f.req=unguarded-a")

    with pytest.raises(WireFormatError, match="unguarded request A") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=0.3,
            on_started=None,
            project_id=PROJ,
            submit_rpcs=("fZytfe",),
            request_check=check,
        )
    assert page.route_outcomes == ["abort"]
    assert (ei.value.charged, ei.value.resolved_next_action(), is_retryable(ei.value)) == (
        "maybe",
        "reconcile",
        False,
    )


async def test_an_unguarded_verdict_marked_retryable_is_raised_not_retryable_1529(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A request_check verdict may carry ``retryable=True``; once its request left
    unguarded, the raised verdict must not invite a re-run that bills again."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable

    monkeypatch.setattr(_mc_submit_observe, "GUARD_JUDGE_WAIT_S", 0.05)

    def check(_rpcid: str, body: str) -> TransportTimeoutError | None:
        return TransportTimeoutError(detail="unrouted", retryable=True) if "a" in body else None

    class _UnroutedPage(RoutingPage):
        def _fire_submit(self) -> None:
            req = FakeRequest(_batch_url("fZytfe"), "f.req=a")
            for handler in list(self._handlers["request"]):
                _keep(asyncio.get_event_loop().create_task(_maybe_await(handler(req))))

    page = _UnroutedPage()
    page.dom.prompt = "keep going"
    with pytest.raises(TransportTimeoutError, match="unrouted") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=0.1,
            on_started=None,
            project_id=PROJ,
            submit_rpcs=("fZytfe",),
            request_check=check,
        )
    assert (ei.value.charged, ei.value.resolved_next_action(), is_retryable(ei.value)) == (
        "maybe",
        "reconcile",
        False,
    )


async def test_a_terminal_timeout_after_the_submit_was_accepted_names_the_clip_1529() -> None:
    """#1529 item 3: the wait's own error after Flow accepted the submit carries the
    accepted media id, so the clip Flow may still finish and bill stays recoverable."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable

    page = FakePage()
    page.dom.prompt = "keep going"
    page.scripted_responses = [
        (_batch_url("fZytfe"), _frame("fZytfe", [None, 881, [[MEDIA]], [[_record(6)]]])),
    ]

    with pytest.raises(TransportTimeoutError, match="not terminal") as ei:
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=0.05, on_started=None, project_id=PROJ, submit_rpcs=("fZytfe",)
        )
    assert getattr(ei.value, "completed_media_ids", None) == [MEDIA]
    assert MEDIA in str(ei.value)
    assert (ei.value.charged, is_retryable(ei.value)) == ("maybe", False)
    # The envelope names the clip too, not only the prose detail (docs/ERRORS.md).
    assert ei.value.to_problem_details()["completed_media_ids"] == [MEDIA]


def _hung_abort_page(request: FakeRequest, entered: asyncio.Event, release: asyncio.Event) -> Any:
    """A page whose guard abort of ``request`` blocks until ``release`` is set."""

    class _HungAbortRoute(FakeRoute):
        async def abort(self) -> None:
            entered.set()
            await release.wait()
            self.outcome = "abort"

    class _HungAbortPage(RoutingPage):
        guard_task: asyncio.Task[None] | None = None

        def _fire_submit(self) -> None:
            async def go() -> None:
                for handler in list(self._handlers["request"]):
                    await _maybe_await(handler(request))
                route = _HungAbortRoute()
                await self.routes[-1][1](route, request)
                self.route_outcomes.append(route.outcome)

            self.guard_task = asyncio.get_event_loop().create_task(go())

    return _HungAbortPage()


def _bad_check(_rpcid: str, body: str) -> WireFormatError | None:
    return WireFormatError(detail="bad fZytfe") if "bad" in body else None


@pytest.mark.parametrize(
    ("rpc", "body", "expect_media_id", "match"),
    [
        ("eb1hJf", _i2v_body(media_id="wrong-media-id"), MEDIA_UP, "uploaded start frame"),
        ("fZytfe", "f.req=bad", None, "bad fZytfe"),
    ],
    ids=["body-guard", "request-check"],
)
async def test_route_error_is_recorded_before_the_abort_round_trip_finishes_1529(
    monkeypatch: pytest.MonkeyPatch, rpc: str, body: str, expect_media_id: str | None, match: str
) -> None:
    """A refusal with an abort still in flight is not safe to retry."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable

    monkeypatch.setattr(_mc_submit_observe, "SUBMIT_REPLY_BUDGET_S", 0.01)
    entered, release = asyncio.Event(), asyncio.Event()
    page = _hung_abort_page(FakeRequest(_batch_url(rpc), body), entered, release)
    page.dom.prompt = "a crane"
    try:
        with pytest.raises(WireFormatError, match=match) as ei:
            await MigratedComposer().submit_and_observe(
                page,
                poll_timeout_s=0.05,
                on_started=None,
                project_id=PROJ,
                expect_media_id=expect_media_id,
                submit_rpcs=(rpc,),
                request_check=None if expect_media_id else _bad_check,
            )
        assert entered.is_set()
        assert page.guard_task is not None and not page.guard_task.done()
        assert (ei.value.charged, is_retryable(ei.value)) == ("maybe", False)
    finally:
        release.set()
        if page.guard_task is not None:
            await page.guard_task


async def test_image_route_error_is_recorded_before_the_abort_round_trip_finishes_1529(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1529 item 4 (image sibling): budget expiry during ``route.abort()`` still raises
    the refusal of the unsent submit."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable
    from tests.api.transports.test_migrated_images import REFERENCE

    monkeypatch.setattr(_mc_submit_observe, "IMAGE_REPLY_BUDGET_S", 0.01)
    entered, release = asyncio.Event(), asyncio.Event()
    page = _hung_abort_page(FakeRequest(_batch_url("ogiZ0b"), ""), entered, release)
    page.dom.prompt = "a blue cup"
    try:
        with pytest.raises(WireFormatError) as ei:
            await MigratedComposer().submit_images_and_observe(
                page, GenerateImageRequest(prompt="a blue cup"), reference_ids=(REFERENCE,)
            )
        assert entered.is_set()
        assert page.guard_task is not None and not page.guard_task.done()
        assert (ei.value.charged, is_retryable(ei.value)) == ("no", True)
    finally:
        release.set()
        if page.guard_task is not None:
            await page.guard_task


async def test_a_refusal_whose_abort_fails_is_not_reported_unbilled_1529() -> None:
    """The refusal is recorded before the abort; if the abort then raises, the request may
    have left the browser, so the refusal no longer says "billed nothing, retry"."""
    import contextlib

    from gflow_cli.api.transports import _mc_common
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable

    class _FailingAbortRoute(FakeRoute):
        async def abort(self) -> None:
            raise RuntimeError("abort failed")

    class _FailingAbortPage(RoutingPage):
        def _fire_submit(self) -> None:
            req = FakeRequest(_batch_url("fZytfe"), "f.req=bad")

            async def go() -> None:
                for handler in list(self._handlers["request"]):
                    await _maybe_await(handler(req))
                with contextlib.suppress(RuntimeError):
                    await self.routes[-1][1](_FailingAbortRoute(), req)

            _keep(asyncio.get_event_loop().create_task(go()))

    page = _FailingAbortPage()
    page.dom.prompt = "keep going"
    with pytest.raises(WireFormatError, match="bad fZytfe") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=0.3,
            on_started=None,
            project_id=PROJ,
            submit_rpcs=("fZytfe",),
            request_check=_bad_check,
        )
    assert (ei.value.charged, ei.value.resolved_next_action(), is_retryable(ei.value)) == (
        "maybe",
        "reconcile",
        False,
    )
    assert ei.value.remediation_hint != _mc_common.ABORTED_BEFORE_SEND


async def test_a_batched_submit_counts_as_the_submit_leaving_1529() -> None:
    """#1529 item 7: a batched request (``rpcids=uwAyfb,fZytfe``) carrying the run's submit
    marks it as gone when let through, so a later aborted stray is never "billed
    nothing, retry"; with no reply the run is outcome-unknown, possibly billed."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable

    page = _stray_after_clean_page(
        FakeRequest(
            _batch_url("uwAyfb").replace("rpcids=uwAyfb", "rpcids=uwAyfb,fZytfe"),
            'f.req=[[["uwAyfb","[]",null,"generic"],["fZytfe","[]",null,"1"]]]',
        ),
        FakeRequest(_batch_url("fZytfe"), "f.req=stray"),
    )
    page.dom.prompt = "keep going"
    page.scripted_request = ("uwAyfb", "f.req=unused")

    with pytest.raises(TransportTimeoutError) as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=0.3,
            on_started=None,
            project_id=PROJ,
            submit_rpcs=("fZytfe",),
            request_check=_stray_check,
        )
    assert page.route_outcomes == ["fallback", "abort"]
    assert (ei.value.charged, is_retryable(ei.value)) == ("maybe", False)


async def test_a_confirmed_abort_says_the_request_never_reached_flow_1529() -> None:
    """#1529 item 5: request checks return neutral verdicts; the route guard adds the
    pre-send claim only once its abort of the request is confirmed."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = RoutingPage()
    page.dom.prompt = "keep going"
    page.scripted_request = ("fZytfe", "f.req=bad")

    with pytest.raises(WireFormatError, match="bad fZytfe") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=0.3,
            on_started=None,
            project_id=PROJ,
            submit_rpcs=("fZytfe",),
            request_check=_bad_check,
        )
    assert ei.value.charged == "no"
    assert (
        ei.value.detail == "bad fZytfe; aborted before it left the browser, so Flow billed nothing"
    )
    assert ei.value.detail in str(ei.value)


async def test_a_stray_whose_abort_fails_after_the_submit_left_ends_the_run_maybe_1529() -> None:
    """A stray refused after the run's submit left is dropped only because it never
    reached Flow. If its abort fails it may have, so it ends the run as possibly billed,
    naming the run's own clip."""
    import contextlib

    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable

    class _FailingAbortRoute(FakeRoute):
        async def abort(self) -> None:
            raise RuntimeError("abort failed")

    class _Page(RoutingPage):
        def _fire_submit(self) -> None:
            clean = FakeRequest(_batch_url("fZytfe"), "f.req=clean-submit")
            stray = FakeRequest(_batch_url("fZytfe"), "f.req=stray")

            async def go() -> None:
                for request, route in ((clean, FakeRoute()), (stray, _FailingAbortRoute())):
                    for handler in list(self._handlers["request"]):
                        await _maybe_await(handler(request))
                    with contextlib.suppress(RuntimeError):
                        await self.routes[-1][1](route, request)
                for u, text in self.scripted_responses:
                    self._fire_response(FakeResponse(u, text))

            _keep(asyncio.get_event_loop().create_task(go()))

    page = _Page()
    page.dom.prompt = "keep going"
    page.scripted_request = ("fZytfe", "f.req=clean-submit")
    page.scripted_responses = list(_ACCEPTED_THEN_DONE)

    with pytest.raises(WireFormatError, match="stray second submit") as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=2.0,
            on_started=None,
            project_id=PROJ,
            submit_rpcs=("fZytfe",),
            request_check=_stray_check,
        )
    assert (ei.value.charged, ei.value.resolved_next_action(), is_retryable(ei.value)) == (
        "maybe",
        "reconcile",
        False,
    )
    assert getattr(ei.value, "completed_media_ids", None) == [MEDIA]


async def test_a_batch_with_a_wrong_submit_behind_another_rpc_is_refused_1529() -> None:
    """A batch carries its submit second (``rpcids=uwAyfb,eb1hJf``): that submit frame is
    validated like a lone one, and a wrong one is aborted before it leaves."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.errors import is_retryable

    wrong = f'[\\"veo_3_1_i2v_lite\\",\\"wrong-media-id\\",\\"{PROJ}\\"]'
    batch = FakeRequest(
        _batch_url("uwAyfb").replace("rpcids=uwAyfb", "rpcids=uwAyfb,eb1hJf"),
        f'f.req=[[["uwAyfb","[]",null,"generic"],["eb1hJf","{wrong}",null,"generic"]]]',
    )

    class _Page(RoutingPage):
        def _fire_submit(self) -> None:
            async def go() -> None:
                for handler in list(self._handlers["request"]):
                    await _maybe_await(handler(batch))
                route = FakeRoute()
                await self.routes[-1][1](route, batch)
                self.route_outcomes.append(route.outcome)

            _keep(asyncio.get_event_loop().create_task(go()))

    page = _Page()
    page.dom.prompt = "a crane"
    with pytest.raises(WireFormatError) as ei:
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=0.3, on_started=None, project_id=PROJ, expect_media_id=MEDIA_UP
        )
    assert page.route_outcomes == ["abort"]
    assert (ei.value.charged, is_retryable(ei.value)) == ("no", True)


async def test_a_non_submit_refused_before_the_submit_leaves_does_not_end_the_run_1529() -> None:
    """A request that is not a submit is refused before the run's submit has passed the
    guard. The submit may still be on its way, so the run waits a short grace for it
    rather than reporting "billed nothing, retry" while Flow bills the submit."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    def check(rpcid: str, body: str) -> WireFormatError | None:
        return WireFormatError(detail="scene for another clip") if rpcid == "rqZuUc" else None

    class _Page(RoutingPage):
        def _fire_submit(self) -> None:
            scene = FakeRequest(_batch_url("rqZuUc"), "f.req=scene")
            clean = FakeRequest(_batch_url("fZytfe"), "f.req=clean-submit")

            async def go() -> None:
                for request in (scene, clean):
                    for handler in list(self._handlers["request"]):
                        await _maybe_await(handler(request))
                    route = FakeRoute()
                    await self.routes[-1][1](route, request)
                    self.route_outcomes.append(route.outcome)
                    await asyncio.sleep(0.1)  # the submit leaves after the refusal
                for u, text in self.scripted_responses:
                    self._fire_response(FakeResponse(u, text))

            _keep(asyncio.get_event_loop().create_task(go()))

    page = _Page()
    page.dom.prompt = "keep going"
    page.scripted_request = ("fZytfe", "f.req=clean-submit")
    page.scripted_responses = list(_ACCEPTED_THEN_DONE)

    rec = await MigratedComposer().submit_and_observe(
        page,
        poll_timeout_s=2.0,
        on_started=None,
        project_id=PROJ,
        submit_rpcs=("fZytfe",),
        request_check=check,
    )
    assert rec.is_done and rec.media_id == MEDIA
    assert page.route_outcomes == ["abort", "fallback"]


@pytest.mark.parametrize("action", ["reauth", "fix_input"])
def test_a_raised_verdict_keeps_an_action_the_user_must_take_1529(action: str) -> None:
    """``maybe`` is added, but an action only the user can take (sign in again, fix the
    input) is not replaced by ``reconcile`` (#1416)."""
    from gflow_cli.errors import is_retryable

    verdict = WireFormatError(detail="x")
    verdict.next_action = action  # type: ignore[assignment]
    _mc_submit_observe._note_finished(verdict, [MEDIA], "")
    assert (verdict.charged, verdict.next_action, is_retryable(verdict)) == ("maybe", action, False)


# --- the image upload: final status, detail and log ------------------------------------


@pytest.mark.parametrize("status", [202, 302, 400])
async def test_image_upload_keeps_the_final_http_status_and_its_diagnostic(
    tmp_path: Path, status: int
) -> None:
    page = FakePage()
    page.dom.maseq_reply = status
    with pytest.raises(MediaUploadRejectedError) as caught:
        await migrated_composer.MigratedComposer().upload(page, PROJ_UUID, _png(tmp_path))
    assert caught.value.detail.startswith(
        f"migrated host: the upload rpc maseQ answered HTTP {status} (upload="
    )
    assert caught.value.status == status
    assert caught.value.route == "batchexecute:maseQ"
    assert page.listeners("request") == []
    assert page.listeners("response") == []


async def test_an_empty_readable_image_reply_is_refused_without_a_readback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def send_empty_reply(chooser: FakeFileChooser, _files: Any) -> None:
        chooser.page._fire_response(FakeResponse(_batch_url("maseQ"), "", 200))

    monkeypatch.setattr(FakeFileChooser, "set_files", send_empty_reply)
    snapshot = AsyncMock(return_value=("title", []))
    monkeypatch.setattr(_mc_upload_frame, "_project_snapshot", snapshot)
    with pytest.raises(MediaUploadRejectedError, match="answered 200 without a media id") as caught:
        await migrated_composer.MigratedComposer().upload(FakePage(), PROJ_UUID, _png(tmp_path))
    assert caught.value.status == 200
    snapshot.assert_not_awaited()


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        ("declined", "INVALID_ARGUMENT"),
        ("no_id", "without a media id"),
        ("project_first", "project id"),
    ],
)
async def test_an_image_reply_refused_after_http_200_reports_status_200(
    tmp_path: Path, reply: str, message: str
) -> None:
    page = FakePage()
    page.dom.maseq_reply = reply
    with pytest.raises(MediaUploadRejectedError, match=message) as caught:
        await migrated_composer.MigratedComposer().upload(page, PROJ_UUID, _png(tmp_path))
    assert caught.value.status == 200
    assert caught.value.route == "batchexecute:maseQ"


async def test_a_successful_image_upload_logs_http_200(tmp_path: Path) -> None:
    with capture_logs() as logs:
        media_id, _name = await migrated_composer.MigratedComposer().upload(
            FakePage(), PROJ_UUID, _png(tmp_path)
        )
    event = next(e for e in logs if e["event"] == "migrated.frame_uploaded")
    assert event["media_id"] == media_id
    assert event["status"] == 200


@pytest.mark.parametrize("stray", [None, "composing", "at_gate"])
async def test_a_stray_submit_from_composition_is_remembered_at_the_image_gate_1968(
    monkeypatch: pytest.MonkeyPatch, stray: str | None
) -> None:
    """The submit gate claims ``no`` again; a submit that already left must overrule it."""
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import MigratedComposer, run_images
    from gflow_cli.errors import is_marked_uncharged

    page = _image_page()
    send_prompt = MigratedComposer.send_prompt

    async def _prompt_then_stray(self: Any, target: Any, *args: Any, **kwargs: Any) -> None:
        await send_prompt(self, target, *args, **kwargs)
        if stray == "composing":
            target._fire_request(_batch_url("ogiZ0b"))
            await asyncio.sleep(0)

    async def _gate_times_out(*_args: Any) -> None:
        if stray == "at_gate":  # typed late: it leaves while the gate is being proven
            page._fire_request(_batch_url("ogiZ0b"))
            await asyncio.sleep(0)
        raise RealPlaywrightTimeoutError("Locator.is_enabled: Timeout 4000ms exceeded")

    monkeypatch.setattr(MigratedComposer, "send_prompt", _prompt_then_stray)
    monkeypatch.setattr(MigratedComposer, "_verify_submit_target", _gate_times_out)

    with pytest.raises(RealPlaywrightTimeoutError) as info:
        await run_images(page, GenerateImageRequest(prompt="a blue cup"), project_id="p1")

    assert is_marked_uncharged(info.value) is (stray is None)


@pytest.mark.parametrize("stray", [None, "composing", "at_gate", "after_click"])
async def test_a_stray_submit_from_composition_overrules_a_video_no_1968(
    monkeypatch: pytest.MonkeyPatch, stray: str | None
) -> None:
    """The video twin, on a typed error whose class would say ``retry``."""
    from unittest.mock import MagicMock

    from gflow_cli.errors import FlowAppError

    page = FakePage()

    async def _leave(at: str) -> None:
        if stray == at:
            page._fire_request(_batch_url("ogiZ0b"))
            await asyncio.sleep(0)

    async def _observe(*_args: Any, before_click: Any, **_kwargs: Any) -> Any:
        await _leave("at_gate")
        before_click()
        await _leave("after_click")  # gflow's own submit
        raise FlowAppError("the submit button went away", charged="no")

    async def _send_prompt(*_args: Any, **_kwargs: Any) -> None:
        await _leave("composing")

    composer = MagicMock()
    composer.apply_video_settings = AsyncMock(return_value=None)
    composer.send_prompt = _send_prompt
    composer.submit_and_observe = _observe
    monkeypatch.setattr(
        migrated_composer,
        "_prepare_video_composer",
        AsyncMock(return_value=(PROJ, composer, "classic")),
    )

    # A stray before the click stops it there (#2018); after it, Flow's own error stands.
    with pytest.raises((FlowAppError, UiSelectorDriftError)) as info:
        await migrated_composer.run_video(
            page,
            GenerateVideoRequest(prompt="a crane"),
            project_id=PROJ,
            save=AsyncMock(),
            poll_timeout_s=2.0,
            download=True,
            on_started=None,
        )

    stray_left = stray in ("composing", "at_gate")
    expected = ("maybe", "reconcile") if stray_left else ("no", "retry")
    assert (info.value.charged, info.value.resolved_next_action()) == expected


async def test_gflows_own_image_submit_is_not_counted_as_a_stray_1968(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import MigratedComposer, run_images
    from gflow_cli.errors import FlowAppError

    page = _image_page()

    async def _nothing(*_args: Any, **_kwargs: Any) -> None:
        return None

    async def _click(*_args: Any, **_kwargs: Any) -> None:
        page._fire_request(_batch_url("ogiZ0b"))
        await asyncio.sleep(0)
        raise FlowAppError("the submit button went away", charged="no")

    monkeypatch.setattr(MigratedComposer, "_pre_submit_gate", _nothing)
    monkeypatch.setattr(MigratedComposer, "_await_submit_enabled", _nothing)
    monkeypatch.setattr(MigratedComposer, "_click", _click)

    with pytest.raises(FlowAppError) as info:
        await run_images(page, GenerateImageRequest(prompt="a blue cup"), project_id="p1")

    assert info.value.charged == "no"


@pytest.mark.parametrize("observer", ["images", "video"])
async def test_the_stray_watch_stops_right_before_the_click_1968(
    monkeypatch: pytest.MonkeyPatch, observer: str
) -> None:
    """Gflow's own submit must not count as a stray, so the watch closes before the click."""
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    order: list[str] = []

    async def _enabled(*_args: Any, **_kwargs: Any) -> None:
        order.append("enabled")

    async def _click(*_args: Any, **_kwargs: Any) -> None:
        order.append("click")
        raise RuntimeError("stop here")

    async def _gate(*_args: Any) -> Any:
        return None

    monkeypatch.setattr(MigratedComposer, "_await_submit_enabled", _enabled)
    monkeypatch.setattr(MigratedComposer, "_click", _click)
    monkeypatch.setattr(MigratedComposer, "_pre_submit_gate", _gate)
    composer, page = MigratedComposer(), _image_page()

    with pytest.raises(RuntimeError, match="stop here"):
        if observer == "images":
            await composer.submit_images_and_observe(
                page,
                GenerateImageRequest(prompt="a blue cup"),
                before_click=lambda: order.append("before_click"),
            )
        else:
            await composer.submit_and_observe(
                page,
                poll_timeout_s=1.0,
                on_started=None,
                project_id=PROJ,
                before_click=lambda: order.append("before_click"),
            )

    assert order == ["enabled", "before_click", "click"]


def _batched_i2v_submit(second: str) -> str:
    """A ``WuwhI`` frame first, then ``second`` carrying this run's i2v key and upload."""
    inner = f'[\\"veo_3_1_i2v_lite\\",\\"{MEDIA_UP}\\",\\"{PROJ}\\"]'
    return f'f.req=[[["WuwhI","[]",null,"generic"],["{second}","{inner}",null,"generic"]]]'


async def test_a_submit_batched_behind_another_rpc_is_observed_1990() -> None:
    """``rpcids=WuwhI,eb1hJf``: the reply is this run's submit reply, not a WuwhI one."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = RoutingPage()
    page.dom.prompt = "a crane"
    page.scripted_request = ("WuwhI,eb1hJf", _batched_i2v_submit("eb1hJf"))
    page.scripted_responses = [
        (
            _batch_url("WuwhI,eb1hJf"),
            _frame("WuwhI", []) + "\n" + _frame("eb1hJf", [None, 9312, [[MEDIA]], [[_record(6)]]]),
        ),
        (_batch_url("as29s"), _frame("as29s", _record(3, VIDEO_URL))),
    ]
    record = await MigratedComposer().submit_and_observe(
        page, poll_timeout_s=2.0, on_started=None, project_id=PROJ, expect_media_id=MEDIA_UP
    )
    assert record.is_done
    assert page.route_outcomes == ["fallback"]


async def test_a_timeout_names_the_unwatched_rpc_that_carried_this_run_1990() -> None:
    """An unknown submit rpc is never adopted, but the timeout says which one it was."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = RoutingPage()
    page.dom.prompt = "a crane"
    page.scripted_request = ("WuwhI,Xnew1", _batched_i2v_submit("Xnew1"))
    page.scripted_responses = []
    with pytest.raises(TransportTimeoutError) as ei:
        await MigratedComposer().submit_and_observe(
            page, poll_timeout_s=0.3, on_started=None, project_id=PROJ, expect_media_id=MEDIA_UP
        )
    assert "rpcs seen: WuwhI, Xnew1" in str(ei.value)
    assert "unwatched rpcs carrying this run: Xnew1 (model key + upload)" in str(ei.value)


async def test_a_timeout_names_a_carrier_batched_beside_a_known_submit_1990() -> None:
    """The submit got no reply: the frame beside it holding only the end frame is named."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    ids = f'[\\"veo_3_1_i2v_lite\\",\\"{MEDIA_UP}\\",\\"{END_UP}\\",\\"{PROJ}\\"]'
    frames = f'["eb1hJf","{ids}",null,"generic"],["Xnew1","[\\"{END_UP}\\"]",null,"generic"]'
    page = RoutingPage()
    page.dom.prompt = "a crane"
    page.scripted_request = ("eb1hJf,Xnew1", f"f.req=[[{frames}]]")
    page.scripted_responses = []
    with pytest.raises(TransportTimeoutError) as ei:
        await MigratedComposer().submit_and_observe(
            page,
            poll_timeout_s=0.3,
            on_started=None,
            project_id=PROJ,
            expect_media_id=MEDIA_UP,
            expect_end_media_id=END_UP,
        )
    assert "unwatched rpcs carrying this run: Xnew1 (upload)" in str(ei.value)
    assert "eb1hJf (" not in str(ei.value)  # the known submit is not an unwatched carrier


async def test_an_image_submit_batched_behind_another_rpc_is_observed_1990(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ``ogiZ0b`` sibling: its reply is read behind ``WuwhI``."""
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports import _mc_submit_observe
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.setattr(_mc_submit_observe, "IMAGE_REPLY_BUDGET_S", 0.3)
    batched = _batch_url("WuwhI,ogiZ0b")
    page = FakePage()
    page.dom.prompt = "a blue cup"
    page.scripted_responses = [(batched, _frame("WuwhI", []) + "\n" + _image_frame())]

    images = await MigratedComposer().submit_images_and_observe(
        page, GenerateImageRequest(prompt="a blue cup")
    )

    assert len(images) == 1


async def test_a_wrong_image_submit_behind_another_rpc_is_aborted_before_it_is_sent_1990() -> None:
    """The reference guard's route and verdict both see ``rpcids=WuwhI,ogiZ0b``."""
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.transports import _mc_submit_observe
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    page = RoutingPage()
    page.dom.prompt = "a blue cup"
    page.scripted_request = ("WuwhI,ogiZ0b", '[["ogiZ0b", "NARWHAL no-reference-here"]]')
    page.scripted_responses = [(_batch_url("WuwhI,ogiZ0b"), _image_frame())]

    with pytest.raises(WireFormatError) as ei:
        await MigratedComposer().submit_images_and_observe(
            page,
            GenerateImageRequest(prompt="a blue cup"),
            reference_ids=("44444444-4444-4444-8444-444444444444",),
        )

    assert page.route_outcomes == ["abort"]
    assert ei.value.charged == "no"
    predicate = page.routes[0][0]
    assert predicate is _mc_submit_observe._is_image_submit  # pyright: ignore[reportPrivateUsage]
    assert predicate(_batch_url("WuwhI,ogiZ0b"))


async def test_settings_pane_settle_waits_honour_module_constants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.api.transports import _mc_settings_pane
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    assert hasattr(_mc_settings_pane, "_RADIO_SETTLE_S")
    assert hasattr(_mc_settings_pane, "_SLIDER_SETTLE_S")
    assert hasattr(_mc_settings_pane, "_DROPDOWN_POLL_S")
    assert hasattr(_mc_settings_pane, "_PANE_CLOSE_SETTLE_S")
    assert hasattr(_mc_settings_pane, "_READBACK_POLL_S")
    assert hasattr(_mc_common, "_RESOLUTION_SETTLE_S")
    monkeypatch.setattr(_mc_settings_pane, "_RADIO_SETTLE_S", 0.0)
    monkeypatch.setattr(_mc_settings_pane, "_SLIDER_SETTLE_S", 0.0)
    monkeypatch.setattr(_mc_settings_pane, "_DROPDOWN_POLL_S", 0.0)
    monkeypatch.setattr(_mc_settings_pane, "_PANE_CLOSE_SETTLE_S", 0.0)
    monkeypatch.setattr(_mc_common, "_RESOLUTION_SETTLE_S", 0.0)
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)

    page = FakePage()
    await MigratedComposer().apply_video_settings(page, _t2v(resolution="360p", count=1))

    assert len(sleep.await_args_list) >= 3
    assert all(call.args == (0.0,) for call in sleep.await_args_list)
