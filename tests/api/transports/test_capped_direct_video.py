"""Exercise the real direct-command gate and quote reads on an in-memory page."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from gflow_cli.api.transports import _mc_editor_gate as gate
from gflow_cli.api.transports import _mc_settings_pane as settings
from gflow_cli.api.transports import migrated_composer as mc
from gflow_cli.api.transports.batchexecute import STATUS_DONE, GenerationRecord
from gflow_cli.api.video import Aspect, GenerateVideoRequest, Mode, VideoModel
from gflow_cli.config import reset_settings
from gflow_cli.errors import (
    ConfigurationError,
    CreditCapExceededError,
    UiSelectorDriftError,
    exit_code_for,
)
from tests.api.transports.test_direct_command_composer import _FakePage, _FakeState

pytestmark = pytest.mark.asyncio


def _request(mode: Mode, cap: int | None, count: int = 1) -> GenerateVideoRequest:
    return GenerateVideoRequest(
        prompt="test",
        mode=mode,
        model=VideoModel.OMNI_1_2_FLASH,
        duration=6,
        resolution="720p",
        aspect=Aspect.LANDSCAPE,
        max_credits=cap,
        count=count,
        start_image=Path("mock.png") if mode is Mode.I2V else None,
        reference_images=(Path("mock.png"),) if mode is Mode.R2V else (),
    )


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.delenv("GFLOW_CLI_AGENT_CENTRIC_COMPOSER", raising=False)
    reset_settings()
    page: Any = _FakePage(_FakeState())
    page.on = MagicMock()
    page.remove_listener = MagicMock()
    page.pane = MagicMock()
    page.pane.count = AsyncMock(return_value=1)
    page.labels = MagicMock()
    page.labels.count = AsyncMock(return_value=1)
    page.labels.first = page.labels
    page.labels.first.inner_text = AsyncMock(side_effect=["18 积分", "18 credits"])
    page.pane.filter.return_value = page.pane
    page.pane.locator.return_value = page.labels
    page.labels.filter.return_value = page.labels
    base = page.locator
    page.locator = lambda key: page.pane if key == settings.SETTINGS_PANE else base(key)
    page.submit = AsyncMock(return_value=GenerationRecord("op", "p", "id", STATUS_DONE))
    monkeypatch.setattr(mc.MigratedComposer, "submit_and_observe", page.submit)
    for method in (
        "_dismiss_dialog",
        "_dismiss_cookie_bar",
        "_select_model",
        "_select",
        "_select_omni12_duration",
        "_close_pane",
        "send_prompt",
    ):
        monkeypatch.setattr(mc.MigratedComposer, method, AsyncMock())
    for method, value in {
        "_open_pane": page.pane,
        "_agent_chip_pressed": False,
        "_exit_agent_mode": ("absent", None),
        "attach_start_frame": "mock-start",
        "attach_references": ("mock-ref",),
        "read_chips": ["mock-ref"],
    }.items():
        monkeypatch.setattr(mc.MigratedComposer, method, AsyncMock(return_value=value))
    monkeypatch.setattr(gate, "raise_if_known_landing", AsyncMock())
    monkeypatch.setattr(settings, "_select_resolution", AsyncMock())
    yield page
    reset_settings()


async def _run(page: Any, request: GenerateVideoRequest) -> Any:
    return await mc.run_video(
        page,
        request,
        project_id=page.url.split("/")[-1],
        save=AsyncMock(),
        poll_timeout_s=1,
        download=False,
        on_started=None,
    )


@pytest.mark.parametrize("mode", list(Mode))
@pytest.mark.parametrize("mounted", [True, False])
async def test_price_checked_twice_before_the_only_mock_submit(
    rig: Any, mode: Mode, mounted: bool
) -> None:
    if mounted:
        rig.state.active_chip = "image"
    result = await _run(rig, _request(mode, 18))
    assert result.quoted_credits == 18
    assert rig.labels.inner_text.await_count == 2
    assert rig.state.active_chip == ("motion_blur" if mode is Mode.I2V else "videocam")
    rig.submit.assert_awaited_once()


@pytest.mark.parametrize(
    ("cap", "initial", "final", "expected"),
    [
        (1, "12 credits", "", 12),
        (0, "18 credits", "", 18),
        (18, "", "", None),
        (18, "0", "", None),
        (18, "4s 12 credits", "", None),
        (18, "-12", "", None),
        (18, "18", "−18 积分", None),
        (18, "18", "", None),
        (18, "18", "17", None),
        (18, "17", "18", None),
        (18, "18", "24", 24),
        (18, "18", "12 / 18", None),
    ],
)
async def test_bad_quote_never_submits(
    rig: Any, cap: int, initial: str, final: str, expected: int | None
) -> None:
    rig.labels.inner_text.side_effect = [initial, final]
    with pytest.raises(CreditCapExceededError) as caught:
        await _run(rig, _request(Mode.I2V, cap))
    assert exit_code_for(caught.value) == 45
    assert caught.value.quoted == expected
    assert caught.value.charged == "no"
    rig.submit.assert_not_awaited()


@pytest.mark.parametrize("mode", list(Mode))
async def test_first_refusal_precedes_attachments_and_prompt(rig: Any, mode: Mode) -> None:
    rig.labels.inner_text.side_effect = ["24 credits"]
    with pytest.raises(CreditCapExceededError) as caught:
        await _run(rig, _request(mode, 1))
    assert caught.value.quoted == 24
    mc.MigratedComposer.attach_start_frame.assert_not_awaited()
    mc.MigratedComposer.attach_references.assert_not_awaited()
    mc.MigratedComposer.send_prompt.assert_not_awaited()
    rig.submit.assert_not_awaited()


@pytest.mark.parametrize("counts", [(0,), (2,), (1, 0), (1, 2)])
async def test_price_must_be_unique_and_visible(rig: Any, counts: tuple[int, ...]) -> None:
    rig.labels.count.side_effect = counts
    with pytest.raises(CreditCapExceededError):
        await _run(rig, _request(Mode.R2V, 18))
    assert rig.labels.filter.call_args.kwargs["visible"] is True
    rig.submit.assert_not_awaited()


@pytest.mark.parametrize(("cap", "count", "off"), [(None, 1, False), (18, 2, False), (18, 1, True)])
async def test_no_implicit_unlimited_opt_in(
    rig: Any, monkeypatch: pytest.MonkeyPatch, cap: int | None, count: int, off: bool
) -> None:
    if off:
        monkeypatch.setenv("GFLOW_CLI_AGENT_CENTRIC_COMPOSER", "0")
        reset_settings()
    with pytest.raises(ConfigurationError) as caught:
        await _run(rig, _request(Mode.T2V, cap, count))
    assert exit_code_for(caught.value) == 11
    assert not rig.state.clicks and not rig.state.typed
    rig.submit.assert_not_awaited()


async def test_capped_call_does_not_unlock_next_call(rig: Any) -> None:
    await _run(rig, _request(Mode.T2V, 18))
    with pytest.raises(ConfigurationError):
        await _run(rig, _request(Mode.T2V, None))
    rig.submit.assert_awaited_once()


async def test_chip_change_before_submit_stops_the_run(rig: Any) -> None:
    async def change_chip(*args: Any, **kwargs: Any) -> None:
        rig.state.active_chip = "image"

    mc.MigratedComposer.send_prompt.side_effect = change_chip
    with pytest.raises(CreditCapExceededError):
        await _run(rig, _request(Mode.R2V, 18))
    rig.submit.assert_not_awaited()


async def test_switch_before_settings_fails_closed(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ensure_direct_command", AsyncMock(return_value=False))
    with pytest.raises(CreditCapExceededError):
        await _run(rig, _request(Mode.T2V, 18))
    rig.labels.inner_text.assert_not_awaited()
    rig.submit.assert_not_awaited()


async def test_duplicate_visible_panes_fail_closed(rig: Any) -> None:
    rig.pane.count.return_value = 2
    with pytest.raises(CreditCapExceededError):
        await _run(rig, _request(Mode.T2V, 18))
    rig.pane.filter.assert_called_with(visible=True)
    rig.submit.assert_not_awaited()


async def test_hidden_settings_reopened_for_final_price(rig: Any) -> None:
    rig.pane.count.side_effect = [1, 0, 1]
    await _run(rig, _request(Mode.I2V, 18))
    assert mc.MigratedComposer._open_pane.await_count == 2
    assert rig.labels.inner_text.await_count == 2
    rig.submit.assert_awaited_once()


async def test_editor_remount_loses_first_slash_but_cap_still_blocks(rig: Any) -> None:
    rig.state.dropped_slashes = 1
    rig.labels.inner_text.side_effect = ["生成将消耗 24 个点数"]
    with pytest.raises(CreditCapExceededError) as caught:
        await _run(rig, _request(Mode.T2V, 1))
    assert exit_code_for(caught.value) == 45 and caught.value.quoted == 24
    assert rig.state.typed == ["/", "/"]
    assert rig.state.clicks.count("menu_option_for:videocam") == 1
    rig.submit.assert_not_awaited()


async def test_draft_is_left_alone(rig: Any) -> None:
    rig.state.draft = "a pending edit"
    with pytest.raises(UiSelectorDriftError):
        await _run(rig, _request(Mode.T2V, 1))
    assert rig.state.draft == "a pending edit" and not rig.state.typed
    rig.submit.assert_not_awaited()


@pytest.mark.parametrize(("drops", "typed"), [(0, 1), (2, 2)])
async def test_missing_menu_never_duplicates_present_slash_or_loops(
    rig: Any, drops: int, typed: int
) -> None:
    rig.state.missing_menu = True
    rig.state.dropped_slashes = drops
    with pytest.raises(UiSelectorDriftError, match="wait for command option") as caught:
        await _run(rig, _request(Mode.T2V, 1))
    assert exit_code_for(caught.value) == 23
    assert rig.state.typed == ["/"] * typed
    assert not rig.state.active_chip
    rig.labels.inner_text.assert_not_awaited()
    rig.submit.assert_not_awaited()


async def test_slow_matching_chip_is_not_removed(rig: Any) -> None:
    rig.state.active_chip = "videocam"
    rig.state.slow_trigger = True
    assert await settings.ensure_direct_command(rig, "videocam", capped_video=True)
    assert not rig.state.slow_trigger
    assert "chip_remove:" not in rig.state.clicks and not rig.state.typed
    rig.submit.assert_not_awaited()


async def test_visible_menu_with_wrong_options_is_not_reopened(rig: Any) -> None:
    rig.state.menu_options = {"image"}
    with pytest.raises(UiSelectorDriftError, match="wait for command option"):
        await _run(rig, _request(Mode.T2V, 1))
    assert rig.state.typed == ["/"]
    assert not rig.state.active_chip
    rig.labels.inner_text.assert_not_awaited()
    rig.submit.assert_not_awaited()
