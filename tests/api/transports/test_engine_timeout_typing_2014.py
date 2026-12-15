"""The two paths #1928 left: pre-Create tab read and the remote-frame picker (#2014)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from gflow_cli import chain
from gflow_cli.api import _engine
from gflow_cli.api.transports import _video_common, _video_frames, _video_references
from gflow_cli.api.transports import migrated_composer as mc
from gflow_cli.api.transports.ui_automation_video import VideoGenerationMixin
from gflow_cli.config import reset_settings
from gflow_cli.errors import (
    ChainPartialError,
    FlowAppError,
    NetworkError,
    ReferenceNotFoundError,
    TransportTimeoutError,
    is_retryable,
)
from gflow_cli.json_output import exit_code_for

# Patchright's Error/TimeoutError are distinct classes from Playwright's.
_PatchrightError = type("Error", (Exception,), {"__module__": "patchright._impl._errors"})
_PatchrightTimeout = type(
    "TimeoutError", (_PatchrightError,), {"__module__": "patchright._impl._errors"}
)
_TIMEOUTS = [PlaywrightTimeoutError, _PatchrightTimeout]


@pytest.fixture
def _both_engines(monkeypatch: pytest.MonkeyPatch) -> None:
    base = _engine.retryable_engine_errors
    monkeypatch.setattr(
        _engine,
        "retryable_engine_errors",
        lambda: (*base(), _PatchrightError, _PatchrightTimeout),
    )
    mc_base = mc.retryable_engine_errors
    monkeypatch.setattr(
        mc,
        "retryable_engine_errors",
        lambda: (*mc_base(), _PatchrightError, _PatchrightTimeout),
    )


class _ProjectsPage:
    """A projects home whose ``select_projects_tab`` ``get_attribute`` fails before Create."""

    def __init__(
        self,
        tab_error: BaseException,
        *,
        url: str = mc.MIGRATED_ROOT_URL,
    ) -> None:
        self.url = "about:blank"
        self._lands_on = url
        self._tab_error = tab_error
        self.create_waited = False

    async def goto(self, _target: str, **_kw: Any) -> None:
        self.url = self._lands_on

    async def content(self) -> str:
        return "<html></html>"

    async def add_locator_handler(self, *_args: Any, **_kw: Any) -> None:
        return None

    def locator(self, selector: str) -> Any:
        if selector == mc.PROJECTS_TAB:
            return SimpleNamespace(
                first=SimpleNamespace(get_attribute=AsyncMock(side_effect=self._tab_error))
            )
        if selector == mc.NEW_PROJECT_BUTTON:

            async def _wait_create(**_kw: Any) -> None:
                self.create_waited = True

            return SimpleNamespace(
                count=AsyncMock(return_value=0),
                first=SimpleNamespace(wait_for=_wait_create),
            )
        return SimpleNamespace(
            count=AsyncMock(return_value=0),
            first=SimpleNamespace(
                wait_for=AsyncMock(),
                is_visible=AsyncMock(return_value=False),
            ),
        )


@pytest.mark.asyncio
@pytest.mark.usefixtures("_both_engines")
@pytest.mark.parametrize("error_cls", _TIMEOUTS)
async def test_projects_tab_timeout_before_create_is_typed_retryable_exit_9(
    error_cls: type[BaseException],
) -> None:
    page = _ProjectsPage(error_cls("Locator.get_attribute: Timeout 30000ms exceeded."))

    with pytest.raises(TransportTimeoutError, match="before Create was clicked") as exc:
        await mc.create_project(page, "wanted", timeout_s=0.1)  # type: ignore[arg-type]

    assert exit_code_for(exc.value) == 9
    assert exc.value.charged == "no"
    assert exc.value.next_action == "retry"
    assert is_retryable(exc.value)
    assert isinstance(exc.value.__cause__, error_cls)
    assert not page.create_waited  # Create was never reached


@pytest.mark.asyncio
@pytest.mark.usefixtures("_both_engines")
@pytest.mark.parametrize("error_cls", _TIMEOUTS)
async def test_projects_tab_timeout_on_a_known_landing_names_the_landing(
    error_cls: type[BaseException],
) -> None:
    page = _ProjectsPage(
        error_cls("Locator.get_attribute: Timeout 30000ms exceeded."),
        url="https://flow.google.com/about",
    )

    with pytest.raises(FlowAppError) as exc:
        await mc.create_project(page, "wanted", timeout_s=0.1)  # type: ignore[arg-type]

    assert not isinstance(exc.value, TransportTimeoutError)
    assert exc.value.next_action == "reauth"
    assert not page.create_waited


@pytest.mark.asyncio
@pytest.mark.usefixtures("_both_engines")
@pytest.mark.parametrize("error_cls", _TIMEOUTS)
async def test_later_chain_link_pre_create_timeout_keeps_billed_partials(
    error_cls: type[BaseException],
) -> None:
    """Link 0 is billed: link 1's pre-Create 'nothing was created or charged' hint must not leak."""
    page = _ProjectsPage(error_cls("Locator.get_attribute: Timeout 30000ms exceeded."))

    async def generate_video(**_: Any) -> Any:
        await mc.create_project(page, "wanted", timeout_s=0.1)  # type: ignore[arg-type]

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
    assert exit_code_for(exc.value) == 21
    assert exc.value.partial_results == [Path("link0.mp4")]
    assert exc.value.completed_media_ids == ["media-0"]
    assert (exc.value.charged, exc.value.next_action) == ("yes", "reconcile")
    assert "--resume-from" in exc.value.remediation_hint
    assert "nothing was created or charged" not in exc.value.remediation_hint


@pytest.mark.asyncio
@pytest.mark.usefixtures("_both_engines")
@pytest.mark.parametrize(
    ("error_cls", "url", "expected_cause"),
    [
        (PlaywrightError, mc.MIGRATED_ROOT_URL, NetworkError),
        (_PatchrightError, mc.MIGRATED_ROOT_URL, NetworkError),
        (PlaywrightTimeoutError, "https://flow.google.com/about", FlowAppError),
        (_PatchrightTimeout, "https://flow.google.com/about", FlowAppError),
    ],
)
async def test_later_chain_link_pre_create_network_or_landing_error_keeps_billed_partials(
    error_cls: type[BaseException],
    url: str,
    expected_cause: type[Exception],
) -> None:
    """Pre-Create NetworkError and landing errors on link 1+ also wrap in ChainPartialError."""
    page = _ProjectsPage(error_cls("Locator.get_attribute failed"), url=url)

    async def generate_video(**_: Any) -> Any:
        await mc.create_project(page, "wanted", timeout_s=0.1)  # type: ignore[arg-type]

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

    assert isinstance(exc.value.cause, expected_cause)
    assert exit_code_for(exc.value) == 21
    assert exc.value.partial_results == [Path("link0.mp4")]
    assert exc.value.completed_media_ids == ["media-0"]
    assert (exc.value.charged, exc.value.next_action) == ("yes", "reconcile")
    assert "--resume-from" in exc.value.remediation_hint


# --- the I2V remote-frame picker ---------------------------------------------------


def _frame_page(
    monkeypatch: pytest.MonkeyPatch,
    *,
    slot_click: AsyncMock | None = None,
    tile_wait: AsyncMock | None = None,
    tile_click: AsyncMock | None = None,
) -> Any:
    slot = SimpleNamespace(click=slot_click or AsyncMock())
    monkeypatch.setattr(
        VideoGenerationMixin, "_resolve_frame_slot", staticmethod(AsyncMock(return_value=slot))
    )
    tile = SimpleNamespace(
        first=SimpleNamespace(wait_for=tile_wait or AsyncMock(), click=tile_click or AsyncMock())
    )
    monkeypatch.setattr(
        VideoGenerationMixin, "_remote_option_tile", staticmethod(lambda _p, _n: tile)
    )
    monkeypatch.setattr(
        VideoGenerationMixin,
        "_picker_option_names",
        staticmethod(AsyncMock(return_value=["a beach at dusk"])),
    )
    monkeypatch.setattr(_video_frames, "_capture_debug_screenshot", AsyncMock(return_value=None))
    search = SimpleNamespace(press_sequentially=AsyncMock())
    # The picker stays open after the tile click, so the include button is pressed next.
    dialog = SimpleNamespace(last=SimpleNamespace(wait_for=AsyncMock(side_effect=RuntimeError)))

    def _locate(sel: str) -> Any:
        if sel == _video_references.PICKER_SEARCH_INPUT:
            return search
        if sel == _video_references.DIALOG_ANY:
            return dialog
        return SimpleNamespace(first=SimpleNamespace(wait_for=AsyncMock(), click=AsyncMock()))

    return SimpleNamespace(locator=_locate, wait_for_timeout=AsyncMock())


async def _attach(page: Any) -> None:
    await VideoGenerationMixin._attach_remote_frame(  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]
        page, 0, "Start", "beach", out_dir=Path(".")
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("_both_engines")
@pytest.mark.parametrize("error_cls", _TIMEOUTS)
async def test_remote_frame_name_the_picker_does_not_list_is_reference_not_found(
    monkeypatch: pytest.MonkeyPatch, error_cls: type[BaseException]
) -> None:
    page = _frame_page(monkeypatch, tile_wait=AsyncMock(side_effect=error_cls("Timeout 8000ms")))

    with pytest.raises(ReferenceNotFoundError, match="'beach'") as exc:
        await _attach(page)

    assert "Start frame" in str(exc.value)
    assert "a beach at dusk" in str(exc.value)
    assert exc.value.charged == "no"
    assert exc.value.next_action == "fix_input"


@pytest.mark.asyncio
@pytest.mark.usefixtures("_both_engines")
@pytest.mark.parametrize("error_cls", _TIMEOUTS)
async def test_missing_remote_frame_keeps_typed_error_when_screenshot_directory_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_cls: type[BaseException]
) -> None:
    page = _frame_page(monkeypatch, tile_wait=AsyncMock(side_effect=error_cls("Timeout 8000ms")))
    page.screenshot = AsyncMock()
    monkeypatch.setattr(
        _video_frames, "_capture_debug_screenshot", _video_common._capture_debug_screenshot
    )
    monkeypatch.setenv("GFLOW_CLI_INCIDENT_CAPTURE", "true")
    reset_settings()
    out_dir = tmp_path / "not-a-directory"
    out_dir.write_text("keep this file")

    with pytest.raises(ReferenceNotFoundError, match="'beach'") as exc:
        await VideoGenerationMixin._attach_remote_frame(  # noqa: SLF001
            page, 0, "Start", "beach", out_dir=out_dir
        )

    assert "a beach at dusk" in str(exc.value)
    assert "Screenshot:" not in str(exc.value)
    assert exc.value.charged == "no"
    assert exc.value.next_action == "fix_input"
    assert isinstance(exc.value.__cause__, error_cls)
    assert out_dir.read_text() == "keep this file"
    page.screenshot.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.usefixtures("_both_engines")
@pytest.mark.parametrize("error_cls", _TIMEOUTS)
@pytest.mark.parametrize("where", ["slot", "tile"])
async def test_remote_frame_picker_timeout_is_typed_retryable_exit_9(
    monkeypatch: pytest.MonkeyPatch, error_cls: type[BaseException], where: str
) -> None:
    timeout = AsyncMock(side_effect=error_cls("Locator.click: Timeout 30000ms"))
    if where == "slot":
        page = _frame_page(monkeypatch, slot_click=timeout)
    else:
        page = _frame_page(monkeypatch, tile_click=timeout)

    with pytest.raises(TransportTimeoutError, match="Start frame 'beach'") as exc:
        await _attach(page)

    assert exit_code_for(exc.value) == 9
    assert exc.value.charged == "no"
    assert exc.value.next_action == "retry"
    assert is_retryable(exc.value)
    assert isinstance(exc.value.__cause__, error_cls)


@pytest.mark.asyncio
async def test_remote_frame_that_attaches_raises_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    page = _frame_page(monkeypatch)
    # The tile click closes the picker, which is the success path.
    page.locator = lambda sel: (  # type: ignore[method-assign]
        SimpleNamespace(last=SimpleNamespace(wait_for=AsyncMock()))
        if sel == _video_references.DIALOG_ANY
        else SimpleNamespace(press_sequentially=AsyncMock())
    )

    await _attach(page)
