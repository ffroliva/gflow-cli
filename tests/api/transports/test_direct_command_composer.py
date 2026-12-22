"""Unit tests for Flow's 2026-12-15 agent-centric direct-command composer (#2109)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from gflow_cli.api.image import Aspect as ImageAspect
from gflow_cli.api.image import GenerateImageRequest
from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.transports import _mc_direct_command as dc
from gflow_cli.api.transports._mc_common import (
    AGENT_MODE_CHIP_ANY,
    COMPOSER,
    DIRECT_COMMAND_CHANNEL_FRAGMENT,
    DIRECT_COMMAND_SUBMIT_RPC,
    EMPTY_CHIP,
    IMAGE_STATUS_RPC,
    OVERLAY,
    PICKER,
    READY_ANCHOR,
    STATUS_RPCS,
    SUBMIT_RPCS,
    TOOLBAR_ADD,
    UPLOAD_MENU_ITEM,
    SubmitWatch,
    _submit_body_problem,
)
from gflow_cli.api.transports._mc_submit_observe import _StatusWire, _VerdictTracker
from gflow_cli.api.transports.batchexecute import STATUS_DONE, STATUS_RUNNING, generation_record
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.api.video import Aspect as VideoAspect
from gflow_cli.api.video import GenerateVideoRequest, Mode, VideoModel
from gflow_cli.config import reset_settings
from gflow_cli.errors import ConfigurationError, UiSelectorDriftError


@dataclass
class _FakeState:
    agent_centric: bool = True
    trigger_attached: bool = True
    trigger_visible: bool = False
    toggle_present: bool = False
    active_chip: dc.DirectCommandLigature | None = None
    menu_open: bool = False
    menu_options: set[str] = field(default_factory=lambda: {"image", "videocam", "motion_blur"})
    toolbar_add: bool = False
    prompt_box_add: bool = True
    empty_chip: bool = False
    popover_open: bool = False
    popover_upload: bool = True
    remount_add_during_wait: bool = False
    clicks: list[str] = field(default_factory=list)
    typed: list[str] = field(default_factory=list)
    pressed: list[str] = field(default_factory=list)
    draft: str = ""
    dropped_slashes: int = 0
    missing_menu: bool = False
    slow_trigger: bool = False


class _FakeKeyboard:
    def __init__(self, state: _FakeState) -> None:
        self._state = state

    async def type(self, text: str, **_: Any) -> None:
        self._state.typed.append(text)
        if text == "/":
            if self._state.dropped_slashes:
                self._state.dropped_slashes -= 1
                return
            self._state.draft += text
            self._state.menu_open = not self._state.missing_menu

    async def press(self, key: str) -> None:
        self._state.pressed.append(key)
        if key == "Escape":
            self._state.menu_open = False
            self._state.popover_open = False


class _FakeFileChooserCtx:
    def __init__(self, chooser: object) -> None:
        self.value = _resolved(chooser)

    async def __aenter__(self) -> _FakeFileChooserCtx:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None


async def _resolved(val: Any) -> Any:
    return val


class _FakeLocator:
    def __init__(
        self,
        page: _FakePage,
        kind: str,
        *,
        command: str | None = None,
    ) -> None:
        self._page = page
        self._kind = kind
        self._command = command

    @property
    def first(self) -> _FakeLocator:
        return self

    def locator(self, css: str) -> _FakeLocator:
        if self._kind == "menu" and css == dc.DIRECT_COMMAND_OPTION:
            return _FakeLocator(self._page, "menu_option")
        if self._kind == "chip" and css.startswith("mat-icon:text-is('"):
            lig = css.split("'")[1]
            return _FakeLocator(self._page, "chip_icon", command=lig)
        raise AssertionError(f"unexpected nested locator {self._kind!r} -> {css!r}")

    def filter(
        self, *, has: Any = None, has_text: Any = None, visible: bool | None = None
    ) -> _FakeLocator:
        if visible and self._kind in ("menu", "menu_option_for", "trigger", "chip"):
            return self
        if self._kind == "add_trigger_any" and visible:
            return self
        if self._kind == "icon" and has_text is not None:
            return _FakeLocator(self._page, "icon_filter", command=has_text.pattern)
        if self._kind == "menu_option" and isinstance(has, _FakeLocator):
            for lig in dc.DIRECT_COMMAND_LIGATURES:
                if has._command and lig in has._command:  # noqa: SLF001
                    return _FakeLocator(self._page, "menu_option_for", command=lig)
        raise AssertionError(f"unexpected filter on {self._kind!r}")

    async def count(self) -> int:
        s = self._page.state
        mapping = {
            "menu": int(s.menu_open),
            "chip": int(s.active_chip is not None),
            "chip_icon": int(s.active_chip == self._command),
            "anchor": int(s.agent_centric or s.active_chip is not None),
            "trigger": int(s.trigger_attached),
            "toggle": int(s.toggle_present),
            "toolbar_add": int(s.toolbar_add),
            "prompt_box_add": int(s.prompt_box_add),
            "empty_chip": int(s.empty_chip),
            "popover": int(s.popover_open),
            "popover_upload": int(s.popover_open and s.popover_upload),
        }
        return mapping.get(self._kind, 0)

    async def is_visible(self) -> bool:
        s = self._page.state
        if self._kind == "trigger":
            if s.slow_trigger:
                return False
            return s.trigger_attached and (s.trigger_visible or s.active_chip is not None)
        if self._kind == "chip":
            return s.active_chip is not None
        if self._kind == "prompt_box_add":
            return s.prompt_box_add
        if self._kind == "popover":
            return s.popover_open
        return await self.count() > 0

    async def wait_for(self, *, state: str, timeout: int) -> None:
        del timeout
        s = self._page.state
        if self._kind == "menu_option_for":
            if not (s.menu_open and self._command in s.menu_options):
                raise TimeoutError("menu option missing")
            return
        if self._kind == "chip":
            if state == "hidden" and s.active_chip is not None:
                raise TimeoutError("chip still visible")
            if state == "visible" and s.active_chip is None:
                raise TimeoutError("chip never mounted")
            return
        if self._kind == "trigger":
            if state == "visible" and s.slow_trigger and s.active_chip:
                s.slow_trigger = False
                s.trigger_visible = True
            if state == "visible" and not await self.is_visible():
                raise TimeoutError("trigger still hidden")
            return
        if self._kind == "add_trigger_any":
            if s.remount_add_during_wait:
                s.prompt_box_add = True
            if not (s.prompt_box_add or s.empty_chip):
                raise TimeoutError("no add trigger mounted")
            return
        if self._kind == "popover_upload":
            if not (s.popover_open and s.popover_upload):
                raise TimeoutError("popover upload button missing")
            return
        if self._kind == "popover" and state == "hidden" and s.popover_open:
            raise TimeoutError("popover did not close")

    async def inner_text(self, **_: Any) -> str:
        assert self._kind == "composer"
        return self._page.state.draft

    async def press(self, key: str, **_: Any) -> None:
        assert self._kind == "composer" and key == "/"
        await self._page.keyboard.type(key)

    async def click(self, **_: Any) -> None:
        s = self._page.state
        s.clicks.append(f"{self._kind}:{self._command or ''}")
        if self._kind == "chip_remove":
            s.active_chip = None
            s.trigger_visible = False
        elif self._kind == "menu_option_for" and self._command in dc.DIRECT_COMMAND_LIGATURES:
            s.active_chip = self._command  # type: ignore[assignment]
            s.draft = ""
            s.menu_open = False
            s.trigger_visible = True
        elif self._kind in ("prompt_box_add", "empty_chip"):
            s.popover_open = True


class _FakePage:
    def __init__(self, state: _FakeState) -> None:
        self.state = state
        self.url = "https://flow.google.com/project/00000000-0000-0000-0000-000000000001"
        self.keyboard = _FakeKeyboard(state)
        self.chooser = object()

    def locator(self, css: str) -> _FakeLocator:
        exact = {
            dc.DIRECT_COMMAND_CHIP: "chip",
            dc.DIRECT_COMMAND_CHIP_REMOVE: "chip_remove",
            dc.DIRECT_COMMAND_ANCHOR: "anchor",
            dc.DIRECT_COMMAND_MENU: "menu",
            READY_ANCHOR: "trigger",
            AGENT_MODE_CHIP_ANY: "toggle",
            COMPOSER: "composer",
            f"flow-prompt-box {COMPOSER}:visible": "composer",
            TOOLBAR_ADD: "toolbar_add",
            UPLOAD_MENU_ITEM: "upload_item",
            dc.PROMPT_BOX_ADD: "prompt_box_add",
            dc.ADD_TRIGGER_ANY: "add_trigger_any",
            EMPTY_CHIP: "empty_chip",
            dc.POPOVER_UPLOAD_BUTTON: "popover_upload",
            f"{OVERLAY} {PICKER}": "popover",
            "mat-icon": "icon",
        }
        if css in exact:
            return _FakeLocator(self, exact[css])
        raise AssertionError(f"unmodelled selector: {css!r}")

    def expect_file_chooser(self, **_: Any) -> _FakeFileChooserCtx:
        return _FakeFileChooserCtx(self.chooser)


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (Mode.T2V, "videocam"),
        (Mode.R2V, "videocam"),
        (Mode.I2V, "motion_blur"),
    ],
)
def test_video_direct_command_maps_modes(mode: Mode, expected: str) -> None:
    assert dc.video_direct_command(mode) == expected


def test_toolbar_add_excludes_agent_centric_nav_rail() -> None:
    assert "not(ancestor::flow-prompt-box)" in TOOLBAR_ADD
    assert "not(ancestor::flow-agent-centric-nav-rail)" in TOOLBAR_ADD


@pytest.fixture(autouse=True)
def _agent_centric_composer_opted_in(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("GFLOW_CLI_AGENT_CENTRIC_COMPOSER", "1")
    reset_settings()
    yield
    reset_settings()


async def test_the_agent_centric_composer_is_refused_before_any_click_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its submit is an agent chat send with no quote to read; without the opt-in the run
    stops with exit 11 and charged no, before a single DOM write."""
    monkeypatch.delenv("GFLOW_CLI_AGENT_CENTRIC_COMPOSER")
    reset_settings()
    page = _FakePage(_FakeState())
    with pytest.raises(ConfigurationError, match="GFLOW_CLI_AGENT_CENTRIC_COMPOSER") as exc:
        await dc.ensure_direct_command(page, "image")  # type: ignore[arg-type]
    assert exc.value.charged == "no"
    assert page.state.clicks == [] and page.state.typed == []


async def test_a_mounted_chip_with_a_visible_trigger_is_refused_by_ensure_editor_without_the_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A chip left mounted keeps the trigger visible, so ensure_direct_command never runs;
    ensure_editor checks the opt-in on its happy path too."""
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.delenv("GFLOW_CLI_AGENT_CENTRIC_COMPOSER")
    reset_settings()
    page = _FakePage(_FakeState(active_chip="image", trigger_visible=True))
    page.url = "https://flow.google.com/project/00000000-0000-0000-0000-000000000001"
    composer = MigratedComposer.__new__(MigratedComposer)
    monkeypatch.setattr(MigratedComposer, "_dismiss_dialog", AsyncMock())
    monkeypatch.setattr(MigratedComposer, "_dismiss_cookie_bar", AsyncMock())
    monkeypatch.setattr(MigratedComposer, "_agent_chip_pressed", AsyncMock(return_value=False))
    with pytest.raises(ConfigurationError, match="GFLOW_CLI_AGENT_CENTRIC_COMPOSER"):
        await composer.ensure_editor(page, "00000000-0000-0000-0000-000000000001")  # type: ignore[arg-type]


async def test_the_left_elsewhere_exit_of_ensure_editor_checks_the_opt_in_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.api.transports import _mc_editor_gate as gate
    from gflow_cli.api.transports.migrated_composer import MigratedComposer

    monkeypatch.delenv("GFLOW_CLI_AGENT_CENTRIC_COMPOSER")
    reset_settings()
    page = _FakePage(_FakeState())
    page.url = "https://flow.google.com/project/00000000-0000-0000-0000-000000000001"
    composer = MigratedComposer.__new__(MigratedComposer)
    monkeypatch.setattr(MigratedComposer, "_dismiss_dialog", AsyncMock())
    monkeypatch.setattr(MigratedComposer, "_dismiss_cookie_bar", AsyncMock())
    monkeypatch.setattr(gate, "raise_if_known_landing", AsyncMock())
    monkeypatch.setattr(
        MigratedComposer, "_exit_agent_mode", AsyncMock(return_value=("blocked", None))
    )
    monkeypatch.setattr(gate, "_visible_now", AsyncMock(return_value=True))
    monkeypatch.setattr(gate, "is_direct_command_surface", AsyncMock(return_value=True))
    with pytest.raises(ConfigurationError, match="GFLOW_CLI_AGENT_CENTRIC_COMPOSER"):
        await composer.ensure_editor(page, "00000000-0000-0000-0000-000000000001")  # type: ignore[arg-type]


async def test_the_opt_in_lets_the_agent_centric_composer_through() -> None:
    page = _FakePage(_FakeState())
    assert await dc.ensure_direct_command(page, "image") is True  # type: ignore[arg-type]


async def test_ensure_direct_command_is_noop_on_classic_composer() -> None:
    page = _FakePage(_FakeState(agent_centric=False, trigger_visible=True, toggle_present=True))
    assert await dc.ensure_direct_command(page, "image") is False  # type: ignore[arg-type]
    assert page.state.clicks == []
    assert page.state.typed == []


async def test_ensure_direct_command_selects_and_switches_chips() -> None:
    page = _FakePage(_FakeState())
    assert await dc.ensure_direct_command(page, "videocam") is True  # type: ignore[arg-type]
    assert page.state.active_chip == "videocam"
    assert page.state.typed == ["/"]

    # Idempotent when already bound to the requested command.
    assert await dc.ensure_direct_command(page, "videocam") is True  # type: ignore[arg-type]
    assert page.state.typed == ["/"]

    # Switching removes the current chip before typing '/' for the next command.
    assert await dc.ensure_direct_command(page, "motion_blur") is True  # type: ignore[arg-type]
    assert page.state.active_chip == "motion_blur"
    assert "chip_remove:" in page.state.clicks


async def test_ensure_direct_command_raises_drift_when_option_missing() -> None:
    page = _FakePage(_FakeState(menu_options={"image"}))
    with pytest.raises(UiSelectorDriftError, match="motion_blur"):
        await dc.ensure_direct_command(page, "motion_blur")  # type: ignore[arg-type]
    assert "Escape" in page.state.pressed


async def test_open_upload_chooser_uses_popover_on_agent_centric_layout() -> None:
    page = _FakePage(_FakeState(toolbar_add=False, prompt_box_add=True))
    chooser, opened_popover = await dc.open_upload_chooser(page)  # type: ignore[arg-type]
    assert chooser is page.chooser
    assert opened_popover is True
    assert "prompt_box_add:" in page.state.clicks
    assert "popover_upload:" in page.state.clicks

    await dc.dismiss_upload_popover(page)  # type: ignore[arg-type]
    assert page.state.popover_open is False


async def test_a_historical_image_add_button_is_never_clicked_on_the_agent_centric_layout() -> None:
    """With generated images in the project, TOOLBAR_ADD also matches the add button of a
    historical image card; on this layout the upload goes through the composer's popover."""
    page = _FakePage(_FakeState(toolbar_add=True, prompt_box_add=True))
    chooser, opened_popover = await dc.open_upload_chooser(page)  # type: ignore[arg-type]
    assert chooser is page.chooser
    assert opened_popover is True
    assert "toolbar_add:" not in page.state.clicks
    assert "prompt_box_add:" in page.state.clicks


async def test_open_upload_chooser_uses_empty_chip_under_animate_mode() -> None:
    page = _FakePage(_FakeState(toolbar_add=False, prompt_box_add=False, empty_chip=True))
    chooser, opened_popover = await dc.open_upload_chooser(page)  # type: ignore[arg-type]
    assert chooser is page.chooser
    assert opened_popover is True
    assert "empty_chip:" in page.state.clicks


async def test_apply_settings_skips_legacy_mode_radios_when_direct_chip_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.api.transports import _mc_settings_pane as pane_mod

    monkeypatch.setattr(pane_mod, "ensure_direct_command", AsyncMock(return_value=True))
    composer = MigratedComposer()
    composer._open_pane = AsyncMock(return_value=MagicMock())  # type: ignore[method-assign]  # noqa: SLF001
    composer._close_pane = AsyncMock()  # type: ignore[method-assign]  # noqa: SLF001
    composer._select = AsyncMock()  # type: ignore[method-assign]  # noqa: SLF001
    composer._select_image_model = AsyncMock()  # type: ignore[method-assign]  # noqa: SLF001
    composer._select_image_aspect = AsyncMock()  # type: ignore[method-assign]  # noqa: SLF001
    composer._select_model = AsyncMock()  # type: ignore[method-assign]  # noqa: SLF001
    composer._apply_duration_setting = AsyncMock()  # type: ignore[method-assign]  # noqa: SLF001

    img_req = GenerateImageRequest(
        prompt="p", model=ImageModel.NARWHAL, aspect=ImageAspect.PORTRAIT
    )
    await composer.apply_image_settings(MagicMock(), img_req)
    assert all(c.kwargs.get("axis") != "mode" for c in composer._select.await_args_list)  # noqa: SLF001

    composer._select.reset_mock()  # noqa: SLF001
    vid_req = GenerateVideoRequest(
        prompt="p",
        mode=Mode.R2V,
        model=VideoModel.OMNI_1_2_FLASH,
        aspect=VideoAspect.PORTRAIT,
        duration=8,
        reference_entities=("entity-1",),
        reference_entity_names=("Character",),
    )
    await composer.apply_video_settings(MagicMock(), vid_req)
    axes = [c.kwargs.get("axis") for c in composer._select.await_args_list]  # noqa: SLF001
    assert "mode" not in axes
    assert "submode" not in axes
    assert "aspect" in axes
    assert "count" in axes


def _wrb_reply(rpcid: str, payload: object) -> str:
    return ")]}'\n\n" + json.dumps([["wrb.fr", rpcid, json.dumps(payload), None, None, None, "1"]])


def _fake_batch_request(rpcid: str, body: str = "f.req=%5B%5D") -> SimpleNamespace:
    return SimpleNamespace(
        url=f"https://flow.google.com/fx/api/trpc/_/Labs/data/batchexecute?rpcids={rpcid}",
        post_data=body,
    )


def _fake_batch_response(rpcid: str, payload: object, status: int = 200) -> SimpleNamespace:
    text = _wrb_reply(rpcid, payload)

    async def _text() -> str:
        return text

    return SimpleNamespace(
        url=f"https://flow.google.com/fx/api/trpc/_/Labs/data/batchexecute?rpcids={rpcid}",
        status=status,
        text=_text,
    )


async def test_status_wire_settles_direct_command_image_from_bokto_and_ifxmud() -> None:
    loop = asyncio.get_running_loop()
    result: asyncio.Future[list[Any]] = loop.create_future()
    body_lost: asyncio.Future[None] = loop.create_future()
    verdicts = _VerdictTracker(guarded=True)
    submit_left = asyncio.Event()
    req = GenerateImageRequest(prompt="p", model=ImageModel.NARWHAL, aspect=ImageAspect.PORTRAIT)
    wire = _StatusWire(
        request=req,
        result=result,
        body_lost=body_lost,
        verdicts=verdicts,
        submit_left=submit_left,
        known=set(),
        attached=("11111111-1111-4111-8111-111111111111",),
        baseline_read=True,
    )
    wf_id = "22222222-2222-4222-8222-222222222222"
    proj_id = "33333333-3333-4333-8333-333333333333"
    media_id = "44444444-4444-4444-8444-444444444444"

    # bOKtO carries only the short record fetch body; attached refs are not checked in it.
    wire.on_request(
        _fake_batch_request(DIRECT_COMMAND_SUBMIT_RPC, body="f.req=%5B%5B%5B%22bOKtO%22%5D%5D%5D")
    )
    assert wire.submit_seen.is_set()
    assert submit_left.is_set()
    await verdicts.raise_unguarded()

    bokto_payload = [[[wf_id, proj_id, media_id, None, None, [None] * 8 + [[STATUS_RUNNING], 1]]]]
    await wire.on_response(_fake_batch_response(DIRECT_COMMAND_SUBMIT_RPC, bokto_payload))
    assert not result.done()
    assert media_id in wire.submit_ids

    ifxmud_payload = [
        [
            [
                wf_id,
                proj_id,
                media_id,
                None,
                None,
                [None] * 8 + [[STATUS_DONE], 1],
                [
                    [None, 1],
                    None,
                    [1530, 2720],
                    None,
                    None,
                    ["https://lh3.googleusercontent.com/asb/fake-direct-command-token"],
                ],
            ]
        ],
        100,
    ]
    await wire.on_response(_fake_batch_response(IMAGE_STATUS_RPC, ifxmud_payload))
    assert result.done()
    images = result.result()
    assert len(images) == 1
    assert (
        images[0].fife_url == "https://lh3.googleusercontent.com/asb/fake-direct-command-token=s0"
    )


def test_direct_command_video_wire_rpcs_and_record_decode() -> None:
    assert DIRECT_COMMAND_SUBMIT_RPC in SUBMIT_RPCS
    assert IMAGE_STATUS_RPC in STATUS_RPCS
    assert (
        _submit_body_problem(
            DIRECT_COMMAND_SUBMIT_RPC,
            "f.req=%5B%5D",
            expect_media_id="11111111-1111-4111-8111-111111111111",
            expect_end_media_id=None,
            expect_reference_ids=("22222222-2222-4222-8222-222222222222",),
            prompt="hello",
        )
        is None
    )

    wf_id = "22222222-2222-4222-8222-222222222222"
    proj_id = "33333333-3333-4333-8333-333333333333"
    media_id = "44444444-4444-4444-8444-444444444444"
    running = generation_record(
        DIRECT_COMMAND_SUBMIT_RPC,
        [[[wf_id, proj_id, media_id, None, None, [None] * 8 + [[STATUS_RUNNING], 1]]]],
    )
    assert running.workflow_id == wf_id
    assert running.media_id == media_id
    assert running.status == STATUS_RUNNING

    done = generation_record(
        IMAGE_STATUS_RPC,
        [[[wf_id, proj_id, media_id, None, None, [None] * 8 + [[STATUS_DONE], 1]]]],
        workflow_id=wf_id,
    )
    assert done.is_done


def test_submit_watch_detects_direct_command_webchannel_request() -> None:
    listeners: list[Any] = []
    fake_page = SimpleNamespace(
        on=lambda event, fn: listeners.append(fn) if event == "request" else None,
        remove_listener=lambda event, fn: listeners.remove(fn) if event == "request" else None,
    )
    watch = SubmitWatch(fake_page)
    with watch:
        assert not watch.seen()
        listeners[0](
            SimpleNamespace(
                url=f"https://aisandbox-pa-webchannel.clients6.google.com/v1{DIRECT_COMMAND_CHANNEL_FRAGMENT}channel",
                post_data="count=1",
            )
        )
        assert watch.seen()


class _Unreadable:
    """A locator whose count and visibility reads fail, as on a page that is closing."""

    async def count(self) -> int:
        raise RuntimeError("page closed")

    async def is_visible(self) -> bool:
        raise RuntimeError("page closed")


class _NotCoroutine:
    """A locator stand-in whose reads are not coroutines (nothing to read)."""

    count = None
    is_visible = None


async def test_unreadable_locators_fail_closed() -> None:
    assert await dc._safe_count(_Unreadable()) == 0  # pyright: ignore[reportPrivateUsage]
    assert await dc._safe_visible(_Unreadable()) is False  # pyright: ignore[reportPrivateUsage]
    assert await dc._safe_count(_NotCoroutine()) == 0  # pyright: ignore[reportPrivateUsage]
    assert await dc._safe_visible(_NotCoroutine()) is False  # pyright: ignore[reportPrivateUsage]
    assert await dc._async_count(_NotCoroutine()) == 0  # pyright: ignore[reportPrivateUsage]


async def test_active_direct_command_is_none_without_a_visible_chip() -> None:
    page = _FakePage(_FakeState(active_chip=None))
    assert await dc.active_direct_command(page) is None  # type: ignore[arg-type]


async def test_page_without_locator_is_not_a_direct_command_surface() -> None:
    assert await dc.is_direct_command_surface(SimpleNamespace()) is False  # type: ignore[arg-type]


async def test_page_that_raises_while_probed_is_not_a_direct_command_surface() -> None:
    class _Broken:
        def locator(self, _css: str) -> Any:
            raise RuntimeError("page closed")

    assert await dc.is_direct_command_surface(_Broken()) is False  # type: ignore[arg-type]


async def test_classic_composer_is_not_a_direct_command_surface() -> None:
    page = _FakePage(_FakeState(agent_centric=False))
    assert await dc.is_direct_command_surface(page) is False  # type: ignore[arg-type]


async def test_upload_popover_without_any_add_trigger_is_selector_drift() -> None:
    page = _FakePage(_FakeState(toolbar_add=False, prompt_box_add=False, empty_chip=False))
    with pytest.raises(UiSelectorDriftError, match="add/frame trigger"):
        await dc.open_upload_chooser(page)  # type: ignore[arg-type]


async def test_upload_popover_waits_for_the_add_button_angular_remounts() -> None:
    page = _FakePage(
        _FakeState(toolbar_add=False, prompt_box_add=False, remount_add_during_wait=True)
    )
    chooser, opened_popover = await dc.open_upload_chooser(page)  # type: ignore[arg-type]
    assert chooser is page.chooser
    assert opened_popover is True
    assert "prompt_box_add:" in page.state.clicks


async def test_upload_popover_without_an_upload_button_is_selector_drift() -> None:
    page = _FakePage(_FakeState(toolbar_add=False, prompt_box_add=True, popover_upload=False))
    with pytest.raises(UiSelectorDriftError, match="no upload button"):
        await dc.open_upload_chooser(page)  # type: ignore[arg-type]


async def test_missing_toolbar_add_on_a_classic_page_is_selector_drift() -> None:
    page = _FakePage(_FakeState(agent_centric=False, toolbar_add=False))
    with pytest.raises(UiSelectorDriftError, match="toolbar add button"):
        await dc.open_upload_chooser(page)  # type: ignore[arg-type]
