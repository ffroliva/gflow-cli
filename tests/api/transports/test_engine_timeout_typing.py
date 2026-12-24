"""Tests for typing raw browser-engine timeouts and pre-write navigation errors (#1928)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from gflow_cli import chain
from gflow_cli.api import _engine, _flow_bootstrap, _flow_workspace
from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.transports import (
    _mc_common,
    _mc_editor_gate,
    _mc_settings_pane,
    _video_references,
    migrated_character,
    migrated_extend,
    migrated_upscale,
)
from gflow_cli.api.transports import (
    migrated_composer as mc,
)
from gflow_cli.api.transports._mc_page_guards import goto_migrated
from gflow_cli.errors import (
    AuthExpiredError,
    BrowserSessionClosedError,
    ChainPartialError,
    FlowAccountChooserError,
    FlowAppError,
    NetworkError,
    ReferenceNotFoundError,
    RpcResponseUnavailableError,
    TransportTimeoutError,
    UiSelectorDriftError,
    is_retryable,
)
from gflow_cli.json_output import exit_code_for

PID = "57c099ee-a5d6-4e2d-83c9-0346f9644b09"

# Patchright's Error/TimeoutError are distinct classes from Playwright's.
_PatchrightError = type("Error", (Exception,), {"__module__": "patchright._impl._errors"})
_PatchrightTimeout = type(
    "TimeoutError", (_PatchrightError,), {"__module__": "patchright._impl._errors"}
)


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


class _NavPage:
    def __init__(
        self,
        *,
        url: str = "about:blank",
        goto_error: BaseException | None = None,
        goto_lands_on: str | None = None,
    ) -> None:
        self.url = url
        self._goto_error = goto_error
        self._goto_lands_on = goto_lands_on
        self.gotos: list[str] = []

    async def goto(self, target: str, **_kw: Any) -> None:
        self.gotos.append(target)
        if self._goto_lands_on is not None:
            self.url = self._goto_lands_on
        if self._goto_error is not None:
            raise self._goto_error

    async def reload(self, **_kw: Any) -> None:
        return None

    async def content(self) -> str:
        return "<html></html>"

    def locator(self, _selector: str) -> Any:
        # The projects tab is already selected, so Create never has to click it;
        # count() returns 0 so the consent probe finds no dialog either.
        first = SimpleNamespace(
            wait_for=AsyncMock(),
            count=AsyncMock(return_value=0),
            get_attribute=AsyncMock(return_value="true"),
            click=AsyncMock(),
        )
        return SimpleNamespace(first=first, count=AsyncMock(return_value=0))


def test_engine_timeout_errors_filters_timeout_classes_across_engines(
    _both_engines: None,
) -> None:
    timeouts = _engine.engine_timeout_errors()
    assert PlaywrightTimeoutError in timeouts
    assert _PatchrightTimeout in timeouts
    assert PlaywrightError not in timeouts
    assert _PatchrightError not in timeouts


@pytest.mark.asyncio
@pytest.mark.usefixtures("_both_engines")
@pytest.mark.parametrize("error_cls", [PlaywrightTimeoutError, _PatchrightTimeout])
async def test_rename_project_navigation_timeout_is_typed_retryable_exit_9(
    error_cls: type[BaseException],
) -> None:
    page = _NavPage(goto_error=error_cls("Page.goto: Timeout 45000ms exceeded."))

    with pytest.raises(TransportTimeoutError, match=PID) as exc:
        await mc.rename_project(page, PID, "wanted")  # type: ignore[arg-type]

    assert exit_code_for(exc.value) == 9
    assert exc.value.charged == "no"
    assert exc.value.next_action == "retry"
    assert is_retryable(exc.value)


@pytest.mark.asyncio
@pytest.mark.usefixtures("_both_engines")
@pytest.mark.parametrize(
    ("error", "expected_cls", "expected_exit"),
    [
        (
            PlaywrightError("Target page, context or browser has been closed"),
            BrowserSessionClosedError,
            15,
        ),
        (PlaywrightError("net::ERR_INTERNET_DISCONNECTED"), NetworkError, 6),
        (_PatchrightError("net::ERR_CONNECTION_RESET"), NetworkError, 6),
    ],
)
async def test_rename_project_navigation_closed_and_network_errors_are_typed(
    error: BaseException, expected_cls: type[Exception], expected_exit: int
) -> None:
    page = _NavPage(goto_error=error)

    with pytest.raises(expected_cls) as exc:
        await mc.rename_project(page, PID, "wanted")  # type: ignore[arg-type]

    assert exit_code_for(exc.value) == expected_exit  # type: ignore[arg-type]
    assert exc.value.charged == "no"  # type: ignore[attr-defined]
    assert is_retryable(exc.value)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_rename_project_navigation_timeout_on_known_landing_raises_landing_error() -> None:
    page = _NavPage(
        goto_error=PlaywrightTimeoutError("Page.goto: Timeout 45000ms exceeded."),
        goto_lands_on="https://flow.google.com/about",
    )

    with pytest.raises(FlowAppError) as exc:
        await mc.rename_project(page, PID, "wanted")  # type: ignore[arg-type]

    assert not isinstance(exc.value, TransportTimeoutError)
    assert exc.value.next_action == "reauth"


@pytest.mark.asyncio
@pytest.mark.usefixtures("_both_engines")
@pytest.mark.parametrize("error_cls", [PlaywrightTimeoutError, _PatchrightTimeout])
async def test_ensure_editor_navigation_timeout_is_typed_retryable_exit_9(
    error_cls: type[BaseException],
) -> None:
    composer = mc.MigratedComposer()
    page = _NavPage(goto_error=error_cls("Page.goto: Timeout 45000ms exceeded."))

    with pytest.raises(TransportTimeoutError, match=PID) as exc:
        await composer.ensure_editor(page, PID)  # type: ignore[arg-type]

    assert exit_code_for(exc.value) == 9
    assert exc.value.charged == "no"
    assert exc.value.next_action == "retry"
    assert is_retryable(exc.value)


@pytest.mark.asyncio
@pytest.mark.usefixtures("_both_engines")
async def test_ensure_editor_navigation_known_landing_and_network_error() -> None:
    composer = mc.MigratedComposer()

    landing_page = _NavPage(
        goto_error=PlaywrightError("net::ERR_ABORTED"),
        goto_lands_on="https://flow.google.com/about",
    )
    with pytest.raises(FlowAppError) as landing_exc:
        await composer.ensure_editor(landing_page, PID)  # type: ignore[arg-type]
    assert landing_exc.value.next_action == "reauth"

    net_page = _NavPage(goto_error=_PatchrightError("net::ERR_INTERNET_DISCONNECTED"))
    with pytest.raises(NetworkError) as net_exc:
        await composer.ensure_editor(net_page, PID)  # type: ignore[arg-type]
    assert exit_code_for(net_exc.value) == 6
    assert net_exc.value.charged == "no"
    assert is_retryable(net_exc.value)


@pytest.mark.asyncio
@pytest.mark.usefixtures("_both_engines")
@pytest.mark.parametrize(
    "error",
    [
        PlaywrightError("net::ERR_INTERNET_DISCONNECTED"),
        _PatchrightError("net::ERR_NAME_NOT_RESOLVED"),
    ],
)
async def test_create_project_non_timeout_engine_error_before_create_is_network_error(
    error: BaseException,
) -> None:
    page = _NavPage(goto_error=error)

    with pytest.raises(NetworkError) as exc:
        await mc.create_project(page, "wanted", timeout_s=0.1)  # type: ignore[arg-type]

    assert exit_code_for(exc.value) == 6
    assert exc.value.charged == "no"
    assert is_retryable(exc.value)


@pytest.mark.asyncio
async def test_create_project_pre_create_non_timeout_error_on_locator_is_network_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _NavPage()

    async def failing_wait_anchor(*_: Any, **__: Any) -> Any:
        raise PlaywrightError("Execution context was destroyed")

    monkeypatch.setattr(mc, "_wait_anchor", failing_wait_anchor)

    with pytest.raises(NetworkError) as exc:
        await mc.create_project(page, "wanted", timeout_s=0.1)  # type: ignore[arg-type]

    assert exit_code_for(exc.value) == 6
    assert exc.value.charged == "no"
    assert is_retryable(exc.value)


@pytest.mark.asyncio
async def test_create_project_post_create_rename_timeout_asks_to_reconcile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _NavPage(url="https://flow.google.com/")
    button = SimpleNamespace(first=SimpleNamespace())
    monkeypatch.setattr(mc, "_open_projects_page", AsyncMock())
    monkeypatch.setattr(mc.MigratedComposer, "_dismiss_dialog", AsyncMock())
    monkeypatch.setattr(mc, "_wait_anchor", AsyncMock(return_value=button))
    monkeypatch.setattr(mc, "rpc_reply", AsyncMock(return_value=[PID, ["Flow default"]]))

    async def failing_rename(*_: Any, **__: Any) -> str:
        raise TransportTimeoutError(detail="timed out", charged="no")

    monkeypatch.setattr(mc, "rename_project", failing_rename)

    with pytest.raises(RpcResponseUnavailableError) as exc:
        await mc.create_project(page, "wanted", timeout_s=0.1)  # type: ignore[arg-type]

    assert not is_retryable(exc.value)
    assert (exc.value.charged, exc.value.next_action) == ("no", "reconcile")
    assert PID in exc.value.remediation_hint


@pytest.mark.asyncio
@pytest.mark.usefixtures("_both_engines")
async def test_patchright_timeouts_are_typed_across_remaining_transports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def wait_times_out(**_: Any) -> None:
        raise _PatchrightTimeout("Timeout 5000ms exceeded.")

    page = SimpleNamespace(
        url="https://flow.google.com/",
        locator=lambda _sel: SimpleNamespace(
            count=AsyncMock(return_value=0), first=SimpleNamespace(wait_for=wait_times_out)
        ),
    )
    monkeypatch.setattr(_mc_common, "raise_if_known_landing", AsyncMock())
    with pytest.raises(UiSelectorDriftError, match="test button"):
        await _mc_common._wait_anchor(  # noqa: SLF001
            page,
            "button",
            named="test button",
            requested="https://flow.google.com/",
            at="test",
            timeout_s=1.0,
        )

    monkeypatch.setattr(migrated_extend, "raise_if_known_landing", AsyncMock())
    with pytest.raises(UiSelectorDriftError, match="extend button"):
        await migrated_extend._anchor(page, "button", named="extend button")  # noqa: SLF001

    assert await migrated_upscale.wait_for_or_none(page, "button", 100) is None  # type: ignore[arg-type]

    click_target = SimpleNamespace(click=AsyncMock(side_effect=_PatchrightTimeout("timeout")))
    with pytest.raises(UiSelectorDriftError, match="download button"):
        await migrated_upscale.click_or_drift(
            click_target,
            what="download button",
            page=page,
            route="upscale",  # type: ignore[arg-type]
        )

    composer = mc.MigratedComposer()
    pane = SimpleNamespace(
        locator=lambda _sel: SimpleNamespace(
            # The consent probe asks the page for a dialog first: none is present here.
            count=AsyncMock(return_value=0),
            first=SimpleNamespace(
                count=AsyncMock(return_value=1),
                is_visible=AsyncMock(return_value=True),
                text_content=AsyncMock(return_value="Other"),
                wait_for=wait_times_out,
            ),
        )
    )
    items_loc = SimpleNamespace(first=SimpleNamespace(wait_for=wait_times_out))
    menu_page = SimpleNamespace(url="https://flow.google.com/", locator=lambda _s: items_loc)
    monkeypatch.setattr(
        _mc_settings_pane, "_visible_model_picker", AsyncMock(return_value=pane.locator("b").first)
    )
    monkeypatch.setattr(composer, "_click", AsyncMock())
    with pytest.raises(UiSelectorDriftError, match="image model menu"):
        await composer._select_image_model(menu_page, pane, ImageModel.NARWHAL)  # noqa: SLF001

    char_page = SimpleNamespace(
        url="https://flow.google.com/project/" + PID,
        wait_for_url=AsyncMock(side_effect=_PatchrightTimeout("t")),
    )
    await migrated_character._follow_to_editor(char_page, "ent-1")  # noqa: SLF001

    chooser_page = SimpleNamespace(
        url="https://accounts.google.com/accountchooser",
        wait_for_url=AsyncMock(side_effect=_PatchrightTimeout("t")),
    )
    fake_boot = MagicMock()
    fake_boot.profile_dir = Path(".")
    monkeypatch.setattr("gflow_cli.profile_store.read_account_file", lambda _p: "a@example.com")
    row = SimpleNamespace(
        first=SimpleNamespace(click=AsyncMock()),
        count=AsyncMock(return_value=1),
    )
    chooser_page.locator = lambda _s: row  # type: ignore[attr-defined]
    with pytest.raises(FlowAccountChooserError):
        await _flow_bootstrap.AccountBootstrap._handle_account_chooser(fake_boot, chooser_page)  # type: ignore[arg-type]  # noqa: SLF001

    search_loc = SimpleNamespace(press_sequentially=AsyncMock())
    add_loc = SimpleNamespace(first=SimpleNamespace(wait_for=AsyncMock(), click=AsyncMock()))
    tile_loc = SimpleNamespace(
        first=SimpleNamespace(
            wait_for=AsyncMock(side_effect=_PatchrightTimeout("t")), click=AsyncMock()
        )
    )
    add_page = SimpleNamespace(
        locator=lambda sel: search_loc if sel == _video_references.PICKER_SEARCH_INPUT else add_loc,
        wait_for_timeout=AsyncMock(),
    )
    monkeypatch.setattr(
        _video_references.VideoGenerationMixin,
        "_remote_option_tile",
        staticmethod(lambda _p, _n: tile_loc),
    )
    monkeypatch.setattr(
        _video_references.VideoGenerationMixin, "_picker_option_names", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(
        _video_references, "_capture_debug_screenshot", AsyncMock(return_value=None)
    )
    with pytest.raises(ReferenceNotFoundError):
        await _video_references.VideoGenerationMixin._attach_remote_references(  # type: ignore[arg-type]  # noqa: SLF001
            add_page, ["missing"], out_dir=Path(".")
        )


@pytest.mark.asyncio
async def test_workspace_rename_and_create_capture_incidents_for_timeout_and_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[tuple[type[BaseException], str, Any]] = []
    primary_page = _NavPage()
    checked_out_page = _NavPage()
    ws = MagicMock(spec=_flow_workspace.WorkspaceSurface)
    ws.settings = SimpleNamespace(flow_host="flow.google.com")
    ws.profile_dir = Path(".")
    ws._page = primary_page
    ws._checkout_page = AsyncMock(return_value=checked_out_page)
    ws._checkin_page = MagicMock()

    async def fake_capture(exc: BaseException, *, phase: str, page: Any = None) -> None:
        captured.append((type(exc), phase, page))

    ws._capture_incident = fake_capture

    monkeypatch.setattr(
        mc,
        "rename_project",
        AsyncMock(side_effect=TransportTimeoutError(detail="slow", charged="no")),
    )
    with pytest.raises(TransportTimeoutError):
        await _flow_workspace.WorkspaceSurface.rename_project(ws, PID, "new-name")

    monkeypatch.setattr(
        mc,
        "create_project",
        AsyncMock(side_effect=NetworkError(detail="offline", charged="no")),
    )
    with pytest.raises(NetworkError):
        await _flow_workspace.WorkspaceSurface.create_project(ws, "new-name")

    assert captured == [
        (TransportTimeoutError, "project.rename", checked_out_page),
        (NetworkError, "project.create", checked_out_page),
    ]


@pytest.mark.asyncio
@pytest.mark.usefixtures("_both_engines")
@pytest.mark.parametrize(
    "rename_exc",
    [
        UiSelectorDriftError(detail="title input not accepted"),
        AuthExpiredError(
            detail="redirected to oauth sign-in",
            remediation_hint="Run `gflow auth login`.",
        ),
    ],
)
async def test_post_create_rename_selector_or_landing_error_still_reconciles(
    monkeypatch: pytest.MonkeyPatch,
    rename_exc: Exception,
) -> None:
    """Once Create confirms PID, rename drift or landing hops must preserve PID + reconcile."""
    page = _NavPage()
    button = SimpleNamespace(first=SimpleNamespace())
    monkeypatch.setattr(mc, "_open_projects_page", AsyncMock())
    monkeypatch.setattr(mc.MigratedComposer, "_dismiss_dialog", AsyncMock())
    monkeypatch.setattr(mc, "_wait_anchor", AsyncMock(return_value=button))
    monkeypatch.setattr(mc, "rpc_reply", AsyncMock(return_value=[PID, ["Flow default"]]))
    monkeypatch.setattr(mc, "rename_project", AsyncMock(side_effect=rename_exc))

    with pytest.raises(RpcResponseUnavailableError) as exc:
        await mc.create_project(page, "wanted", timeout_s=0.1)  # type: ignore[arg-type]

    assert not is_retryable(exc.value)
    assert (exc.value.charged, exc.value.next_action) == ("no", "reconcile")
    assert f"--project {PID}" in exc.value.remediation_hint
    if isinstance(rename_exc, UiSelectorDriftError):
        assert "title input not accepted" in exc.value.detail
    if isinstance(rename_exc, AuthExpiredError):
        assert "oauth sign-in" in exc.value.detail
        assert "gflow auth login" in exc.value.remediation_hint


@pytest.mark.asyncio
@pytest.mark.usefixtures("_both_engines")
async def test_remote_reference_click_timeout_types_as_transport_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Lookup miss raises ReferenceNotFoundError; click timeout raises TransportTimeoutError."""
    search_loc = SimpleNamespace(press_sequentially=AsyncMock())
    add_loc = SimpleNamespace(first=SimpleNamespace(wait_for=AsyncMock(), click=AsyncMock()))
    dialog_loc = SimpleNamespace(last=SimpleNamespace(wait_for=AsyncMock(side_effect=RuntimeError)))
    tile_loc = SimpleNamespace(
        first=SimpleNamespace(
            wait_for=AsyncMock(),
            click=AsyncMock(side_effect=_PatchrightTimeout("occluded by overlay")),
        )
    )

    def _locate(sel: str) -> Any:
        if sel == _video_references.PICKER_SEARCH_INPUT:
            return search_loc
        if sel == _video_references.DIALOG_ANY:
            return dialog_loc
        return add_loc

    add_page = SimpleNamespace(locator=_locate, wait_for_timeout=AsyncMock())
    monkeypatch.setattr(
        _video_references.VideoGenerationMixin,
        "_remote_option_tile",
        staticmethod(lambda _p, _n: tile_loc),
    )

    with pytest.raises(TransportTimeoutError) as caught:
        await _video_references.VideoGenerationMixin._attach_remote_references(  # type: ignore[arg-type]  # noqa: SLF001
            add_page, ["present-ref"], out_dir=Path(".")
        )
    assert caught.value.charged == "no"
    assert is_retryable(caught.value)


@pytest.mark.asyncio
@pytest.mark.usefixtures("_both_engines")
async def test_network_error_detail_omits_raw_browser_exception_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Raw engine text with URLs/query strings must not enter public NetworkError.detail."""
    from gflow_cli.api.transports import _common

    raw_secret_exc = _PatchrightError(
        "net::ERR_CONNECTION_RESET at https://accounts.example/auth?token=secret-tok-123"
    )
    page = _NavPage()
    page.goto = AsyncMock(side_effect=raw_secret_exc)  # type: ignore[method-assign]
    monkeypatch.setattr(_common, "raise_if_known_landing", AsyncMock())
    monkeypatch.setattr(mc, "raise_if_known_landing", AsyncMock())

    with pytest.raises(NetworkError) as nav_exc:
        await mc.rename_project(page, PID, "wanted")  # type: ignore[arg-type]
    assert "secret-tok-123" not in nav_exc.value.detail
    assert "accounts.example" not in nav_exc.value.detail

    monkeypatch.setattr(mc, "_open_projects_page", AsyncMock())
    monkeypatch.setattr(
        mc.MigratedComposer, "_dismiss_dialog", AsyncMock(side_effect=raw_secret_exc)
    )
    with pytest.raises(NetworkError) as pre_create_exc:
        await mc.create_project(page, "wanted")  # type: ignore[arg-type]
    assert "secret-tok-123" not in pre_create_exc.value.detail
    assert "accounts.example" not in pre_create_exc.value.detail


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("goto_error", "lands_on", "cause_cls"),
    [
        (PlaywrightTimeoutError("Timeout 45000ms exceeded."), None, TransportTimeoutError),
        (PlaywrightError("net::ERR_INTERNET_DISCONNECTED"), None, NetworkError),
        (
            PlaywrightError("Target page, context or browser has been closed"),
            None,
            BrowserSessionClosedError,
        ),
        (PlaywrightError("net::ERR_ABORTED"), "https://flow.google.com/about", FlowAppError),
    ],
)
async def test_later_chain_link_navigation_failure_keeps_the_billed_partials(
    goto_error: BaseException, lands_on: str | None, cause_cls: type[Exception]
) -> None:
    """Link 0 is billed: link 1's "nothing was charged" hint must not reach the caller."""
    page = _NavPage(goto_error=goto_error, goto_lands_on=lands_on)

    async def generate_video(**_: Any) -> Any:
        await mc.MigratedComposer().ensure_editor(page, PID)  # type: ignore[arg-type]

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

    assert isinstance(exc.value.cause, cause_cls)
    assert exit_code_for(exc.value) == 21
    assert exc.value.partial_results == [Path("link0.mp4")]
    assert exc.value.completed_media_ids == ["media-0"]
    assert (exc.value.charged, exc.value.next_action) == ("yes", "reconcile")
    assert "--resume-from" in exc.value.remediation_hint
    assert "nothing was created or charged" not in exc.value.remediation_hint


@pytest.mark.asyncio
async def test_create_click_that_dispatches_during_the_postmortem_is_not_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dispatched = False

    class _Watch:
        def __init__(self, *_: Any) -> None: ...

        def __enter__(self) -> _Watch:
            return self

        def __exit__(self, *_: object) -> None: ...

        def seen(self) -> bool:
            return dispatched

        seen_submit_or_agent_request = seen

    async def evaluate(*_: Any, **__: Any) -> dict[str, Any]:
        nonlocal dispatched
        dispatched = True
        return {}

    monkeypatch.setattr(mc, "SubmitWatch", _Watch)
    monkeypatch.setattr(mc, "CREATE_LATE_REQUEST_GRACE_S", 0)
    button = SimpleNamespace(
        click=AsyncMock(side_effect=PlaywrightTimeoutError("Timeout")), evaluate=evaluate
    )

    await mc._click_create_once(_NavPage(), button)  # type: ignore[arg-type]  # noqa: SLF001

    assert dispatched


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        TransportTimeoutError(detail="slow", charged="no"),
        NetworkError(detail="offline", charged="no"),
    ],
)
async def test_agent_only_reload_spends_its_attempt_on_a_typed_navigation_failure(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    monkeypatch.setattr(_mc_editor_gate, "AGENT_ONLY_RELOAD_WAIT_S", 0)
    composer = mc.MigratedComposer()
    reloads = _mc_editor_gate.AGENT_ONLY_RELOADS
    ensure = AsyncMock(side_effect=["agent_only", *[error] * reloads])
    monkeypatch.setattr(composer, "ensure_editor", ensure)

    kind = await composer.ensure_editor_for(_NavPage(), PID, needs_classic=True)  # type: ignore[arg-type]

    assert kind == "agent_only"
    assert ensure.await_count == 1 + reloads


@pytest.mark.asyncio
async def test_agent_only_reload_re_raises_a_closed_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_mc_editor_gate, "AGENT_ONLY_RELOAD_WAIT_S", 0)
    composer = mc.MigratedComposer()
    monkeypatch.setattr(composer, "ensure_editor", AsyncMock(return_value="agent_only"))
    page = _NavPage()
    page.reload = AsyncMock(  # type: ignore[method-assign]
        side_effect=PlaywrightError("Target page, context or browser has been closed")
    )

    with pytest.raises(PlaywrightError, match="has been closed"):
        await composer.ensure_editor_for(page, PID, needs_classic=True)  # type: ignore[arg-type]

    page.reload.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_navigation_that_never_left_a_stale_landing_page_is_a_timeout() -> None:
    # A pooled page can already sit on /about; goto timing out before it commits says
    # nothing about where Flow sends this request (#1928).
    page = _NavPage()
    page.url = "https://flow.google.com/about"
    page.goto = AsyncMock(side_effect=PlaywrightTimeoutError("Timeout"))  # type: ignore[method-assign]

    with pytest.raises(TransportTimeoutError):
        await goto_migrated(
            page,  # type: ignore[arg-type]
            f"https://flow.google.com/project/{PID}",
            at="test",
            page_label="the page",
            no_write_note="nothing was submitted.",
        )
