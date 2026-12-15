"""FlowApiClient project create/rename: which host does the work (#864).

labs.google's project route answers 404 "Flow RPCs have been deprecated and disabled"
(401 for a session without a labs token) on every profile measured on 2026-09-17. The
client falls back to flow.google.com on THAT observed refusal — never on host membership,
never when the operator pinned labs.google, and never for an unrelated failure.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from playwright.async_api import Error as PlaywrightError

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.dto import ProjectInfo
from gflow_cli.config import Settings
from gflow_cli.errors import (
    AuthExpiredError,
    BrowserSessionClosedError,
    RpcResponseUnavailableError,
    WafRejectionError,
    WireFormatError,
    is_retryable,
)

PID = "57c099ee-a5d6-4e2d-83c9-0346f9644b09"
LABS_OK = {
    "result": {
        "data": {"json": {"result": {"projectId": "labs-1", "projectInfo": {"projectTitle": "t"}}}}
    }
}
RETIRED = WireFormatError(detail="Flow RPCs have been deprecated and disabled.", status=404)
NO_TOKEN = AuthExpiredError(detail="UNAUTHORIZED", status=401)


def _client(tmp_path: Path, flow_host: str, labs: Any) -> FlowApiClient:
    c = FlowApiClient(profile_dir=tmp_path / "prof", settings=Settings(flow_host=flow_host))
    c._page = MagicMock()  # noqa: SLF001 - checkout affordance for unentered clients
    c._post_json = (
        AsyncMock(side_effect=labs) if isinstance(labs, Exception) else AsyncMock(return_value=labs)
    )  # type: ignore[method-assign]
    return c


@pytest.fixture
def migrated() -> Any:
    with (
        patch(
            "gflow_cli.api.transports.migrated_composer.create_project",
            new=AsyncMock(return_value=ProjectInfo(project_id=PID, title="t")),
        ) as create,
        patch(
            "gflow_cli.api.transports.migrated_composer.rename_project",
            new=AsyncMock(return_value="t2"),
        ) as rename,
    ):
        yield create, rename


@pytest.fixture(params=["playwright", "patchright"])
def browser_close_error(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Exception:
    message = "Target page, context or browser has been closed"
    if request.param == "playwright":
        return PlaywrightError(message)

    # Patchright is optional and its errors do not subclass Playwright's.
    class PatchrightError(Exception):
        pass

    class PatchrightTimeoutError(PatchrightError):
        pass

    api = ModuleType("patchright.async_api")
    api.Error = PatchrightError
    api.TimeoutError = PatchrightTimeoutError
    monkeypatch.setitem(sys.modules, "patchright.async_api", api)
    return PatchrightError(message)


async def test_pinned_flow_google_com_never_calls_labs(tmp_path: Path, migrated: Any) -> None:
    c = _client(tmp_path, "flow.google.com", LABS_OK)

    info = await c.create_project(title="t")
    await c.rename_project(PID, "t2")

    assert info.project_id == PID
    c._post_json.assert_not_awaited()  # type: ignore[attr-defined]
    migrated[1].assert_awaited_once()


async def test_rename_returns_the_title_flow_saved(tmp_path: Path, migrated: Any) -> None:
    """#1804: the saved title is the result; it is flagged when it is not the requested one."""
    migrated[1].return_value = "Flow kept this"
    c = _client(tmp_path, "flow.google.com", LABS_OK)

    info = await c.rename_project(PID, "wanted")

    assert (info.project_id, info.title, info.title_unconfirmed) == (PID, "Flow kept this", True)


async def test_rename_of_a_confirmed_title_is_not_flagged(tmp_path: Path, migrated: Any) -> None:
    migrated[1].return_value = "wanted"
    c = _client(tmp_path, "flow.google.com", LABS_OK)

    info = await c.rename_project(PID, "wanted")

    assert (info.title, info.title_unconfirmed) == ("wanted", False)


async def test_labs_rename_returns_the_requested_title(tmp_path: Path, migrated: Any) -> None:
    """The labs route echoes no title, so the request is all there is to report."""
    c = _client(tmp_path, "labs.google", {"result": {"data": {"json": {}}}})

    info = await c.rename_project(PID, "wanted")

    assert (info.project_id, info.title, info.title_unconfirmed) == (PID, "wanted", False)
    migrated[1].assert_not_awaited()


async def test_standalone_rename_browser_close_is_safe_to_retry(
    tmp_path: Path, migrated: Any, browser_close_error: Exception
) -> None:
    client = _client(tmp_path, "flow.google.com", LABS_OK)
    rename = migrated[1]
    rename.side_effect = browser_close_error

    with pytest.raises(BrowserSessionClosedError) as caught:
        await client.rename_project(PID, "new title")

    assert caught.value.__cause__ is browser_close_error
    assert caught.value.charged == "no"
    assert caught.value.resolved_next_action() == "retry"
    assert is_retryable(caught.value)
    rename.assert_awaited_once_with(client.page, PID, "new title")


def _unconfirmed_rename(readback_error: Exception) -> RpcResponseUnavailableError:
    """The error ``migrated_composer.rename_project`` raises when the rename was sent, the
    reply was lost and the title readback failed with ``readback_error``."""
    try:
        try:
            raise readback_error
        except Exception:
            raise RpcResponseUnavailableError(detail="rename not confirmed") from None
    except RpcResponseUnavailableError as unknown:
        unknown.__context__ = readback_error
        return unknown


async def test_standalone_rename_close_during_readback_is_safe_to_retry(
    tmp_path: Path, migrated: Any, browser_close_error: Exception
) -> None:
    client = _client(tmp_path, "flow.google.com", LABS_OK)
    migrated[1].side_effect = _unconfirmed_rename(browser_close_error)

    with pytest.raises(BrowserSessionClosedError) as caught:
        await client.rename_project(PID, "new title")

    assert caught.value.charged == "no"
    assert caught.value.resolved_next_action() == "retry"
    assert is_retryable(caught.value)


async def test_standalone_rename_keeps_unknown_when_the_readback_failed_otherwise(
    tmp_path: Path, migrated: Any
) -> None:
    client = _client(tmp_path, "flow.google.com", LABS_OK)
    unknown = _unconfirmed_rename(PlaywrightError("Navigation interrupted"))
    migrated[1].side_effect = unknown

    with pytest.raises(RpcResponseUnavailableError) as caught:
        await client.rename_project(PID, "new title")

    assert caught.value is unknown


async def test_standalone_rename_preserves_other_playwright_errors(
    tmp_path: Path, migrated: Any
) -> None:
    client = _client(tmp_path, "flow.google.com", LABS_OK)
    error = PlaywrightError("Navigation interrupted")
    migrated[1].side_effect = error

    with pytest.raises(PlaywrightError) as caught:
        await client.rename_project(PID, "new title")

    assert caught.value is error


async def test_auto_keeps_a_working_labs_route(tmp_path: Path, migrated: Any) -> None:
    c = _client(tmp_path, "auto", LABS_OK)

    info = await c.create_project(title="t")

    assert info.project_id == "labs-1"
    migrated[0].assert_not_awaited()


@pytest.mark.parametrize("refusal", [RETIRED, NO_TOKEN], ids=["404-retired", "401-no-token"])
async def test_auto_falls_back_on_the_observed_refusal(
    tmp_path: Path, migrated: Any, refusal: Exception
) -> None:
    c = _client(tmp_path, "auto", refusal)

    info = await c.create_project(title="t")
    await c.rename_project(PID, "t2")

    assert info.project_id == PID
    migrated[0].assert_awaited_once()
    migrated[1].assert_awaited_once()


async def test_pinned_labs_never_falls_back(tmp_path: Path, migrated: Any) -> None:
    c = _client(tmp_path, "labs.google", RETIRED)

    with pytest.raises(WireFormatError):
        await c.create_project(title="t")
    migrated[0].assert_not_awaited()


@pytest.mark.parametrize(
    "other",
    [
        WafRejectionError(detail="waf", status=403),
        WireFormatError(detail="bad request", status=400),
    ],
    ids=["403", "400"],
)
async def test_other_failures_are_not_a_reason_to_switch_host(
    tmp_path: Path, migrated: Any, other: Exception
) -> None:
    c = _client(tmp_path, "auto", other)

    with pytest.raises(type(other)):
        await c.create_project(title="t")
    migrated[0].assert_not_awaited()


async def test_migrated_create_gets_the_default_title_when_none_given(
    tmp_path: Path, migrated: Any
) -> None:
    c = _client(tmp_path, "flow.google.com", LABS_OK)

    await c.create_project()

    title = migrated[0].await_args.args[1]
    assert isinstance(title, str) and title


async def test_migrated_create_closed_while_waiting_for_button_is_safe_to_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, browser_close_error: Exception
) -> None:
    from gflow_cli.api.transports import migrated_composer

    client = _client(tmp_path, "flow.google.com", LABS_OK)
    client._page = AsyncMock()
    capture = AsyncMock()
    monkeypatch.setattr(client, "_capture_incident", capture)
    rpc = AsyncMock()
    monkeypatch.setattr(migrated_composer, "rpc_reply", rpc)
    monkeypatch.setattr(migrated_composer.MigratedComposer, "_dismiss_dialog", AsyncMock())
    monkeypatch.setattr(
        migrated_composer, "_wait_anchor", AsyncMock(side_effect=browser_close_error)
    )

    with pytest.raises(BrowserSessionClosedError) as caught:
        await client.create_project(title="t")

    assert caught.value.__cause__ is browser_close_error
    assert caught.value.charged == "no"
    assert caught.value.resolved_next_action() == "retry"
    assert is_retryable(caught.value)
    capture.assert_awaited_once_with(caught.value, phase="project.create", page=client._page)
    rpc.assert_not_awaited()


async def test_migrated_create_page_load_timeout_captures_an_incident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # #1892: the failure arrived with no evidence; the timeout now writes a bundle.
    from gflow_cli.api.transports import migrated_composer
    from gflow_cli.errors import TransportTimeoutError

    client = _client(tmp_path, "flow.google.com", LABS_OK)
    client._page = AsyncMock()
    capture = AsyncMock()
    monkeypatch.setattr(client, "_capture_incident", capture)
    timeout = TransportTimeoutError("projects page did not load", charged="no", retryable=True)
    monkeypatch.setattr(migrated_composer, "_open_projects_page", AsyncMock(side_effect=timeout))

    with pytest.raises(TransportTimeoutError) as caught:
        await client.create_project(title="t")

    capture.assert_awaited_once_with(caught.value, phase="project.create", page=client._page)


@pytest.mark.parametrize("phase", ["create", "rename"])
async def test_migrated_create_closed_after_write_is_not_a_safe_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str, browser_close_error: Exception
) -> None:
    from gflow_cli.api.transports import migrated_composer
    from gflow_cli.api.video import GenerateVideoRequest, Mode

    client, transport = _video_client(tmp_path, "flow.google.com")
    client._page = AsyncMock()
    click = AsyncMock()

    async def close_after_click(_page: Any, _rpc: str, action: Any, **_kwargs: Any) -> Any:
        await action()
        if phase == "create":
            raise browser_close_error
        return [PID, ["default title"]]

    monkeypatch.setattr(migrated_composer, "rpc_reply", close_after_click)
    monkeypatch.setattr(migrated_composer, "_click_create", click)
    monkeypatch.setattr(migrated_composer.MigratedComposer, "_dismiss_dialog", AsyncMock())
    monkeypatch.setattr(migrated_composer, "_wait_anchor", AsyncMock())
    monkeypatch.setattr(migrated_composer, "_dismiss_consent_dialog", AsyncMock())
    monkeypatch.setattr(migrated_composer, "select_projects_tab", AsyncMock())
    monkeypatch.setattr(
        migrated_composer, "rename_project", AsyncMock(side_effect=browser_close_error)
    )

    with pytest.raises(RpcResponseUnavailableError) as caught:
        await client.generate_video(req=GenerateVideoRequest(prompt="paper", mode=Mode.T2V))

    assert caught.value.__cause__ is browser_close_error
    assert caught.value.resolved_next_action() == "reconcile"
    assert not is_retryable(caught.value)
    if phase == "rename":
        assert f"--project {PID}" in caught.value.remediation_hint
    click.assert_awaited_once()
    assert transport.project_ids == []


# --- video without a project -----------------------------------------------------------


class _VideoTransport:
    def __init__(self) -> None:
        self.project_ids: list[str | None] = []

    async def generate_video(self, *, request: Any, project_id: str | None, **_: Any) -> Any:
        self.project_ids.append(project_id)
        return MagicMock(project_id=project_id)


def _video_client(tmp_path: Path, flow_host: str) -> tuple[FlowApiClient, _VideoTransport]:
    from gflow_cli.api.transports.base import VideoCapableTransport

    c = _client(tmp_path, flow_host, RETIRED)
    t = _VideoTransport()
    c.transport = t  # type: ignore[assignment]
    assert isinstance(t, VideoCapableTransport)
    return c, t


async def test_video_without_a_project_gets_one_created_first(
    tmp_path: Path, migrated: Any
) -> None:
    """The labs gallery used to create it inside the transport — a path that cannot reach
    flow.google.com's projects page. Creating at the client boundary, exactly as
    generate_image already does, hands every video route an existing project."""
    from gflow_cli.api.video import GenerateVideoRequest, Mode

    c, t = _video_client(tmp_path, "auto")

    await c.generate_video(req=GenerateVideoRequest(prompt="a crane", mode=Mode.T2V))

    assert t.project_ids == [PID]
    migrated[0].assert_awaited_once()


async def test_video_with_a_project_creates_nothing(tmp_path: Path, migrated: Any) -> None:
    from gflow_cli.api.video import GenerateVideoRequest, Mode

    c, t = _video_client(tmp_path, "auto")

    await c.generate_video(
        req=GenerateVideoRequest(prompt="a crane", mode=Mode.T2V), project_id="p1"
    )

    assert t.project_ids == ["p1"]
    c._post_json.assert_not_awaited()  # type: ignore[attr-defined]
    migrated[0].assert_not_awaited()


@pytest.mark.parametrize("flow_host", ["labs.google", "flow.google.com"])
async def test_create_and_rename_refuse_a_title_the_name_rule_refuses(
    tmp_path: Path, migrated: Any, flow_host: str
) -> None:
    # The choke points check again (#1808): manifests and queued work reach them directly.
    from gflow_cli.display_names import NameRuleError

    create, rename = migrated
    c = _client(tmp_path, flow_host, LABS_OK)

    with pytest.raises(NameRuleError):
        await c.create_project(title="a\u202eb")
    with pytest.raises(NameRuleError):
        await c.rename_project(PID, "a\u202eb")

    c._post_json.assert_not_awaited()  # type: ignore[attr-defined]
    create.assert_not_awaited()
    rename.assert_not_awaited()
