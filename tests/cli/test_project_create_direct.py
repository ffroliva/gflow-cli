"""`gflow project create` through the direct tier (``jHPbke``, #1798).

Off by default behind ``GFLOW_CLI_WIRE_WRITES``. With it on, a standalone create sends
flow.google.com's own RPC before any browser opens; a stop before the send or a definite
refusal creates through the browser, and a reply lost after the send is reported, never
retried through the browser.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from click.testing import CliRunner

from gflow_cli.api.dto import ProjectInfo
from gflow_cli.api.flow_wire import WireFallbackReason, WireReadUnavailable
from gflow_cli.cli import main
from gflow_cli.config import reset_settings
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.errors import RpcResponseUnavailableError

PID = "0f3c2a1e-7d4b-4c55-9a8e-1b2c3d4e5f60"


class _Wire:
    """Stands in for ``flow_wire.direct_create_project``; records each call."""

    def __init__(self, outcome: ProjectInfo | Exception) -> None:
        self.outcome = outcome
        self.calls: list[str] = []

    async def __call__(self, _profile_dir: Path, title: str, **_kw: Any) -> ProjectInfo:
        self.calls.append(title)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


@pytest.fixture
def browser() -> Any:
    client = AsyncMock()
    client.create_project.return_value = ProjectInfo(project_id="browser-1", title="My film")
    client.__aenter__.return_value = client
    return client


def _run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    browser: Any,
    wire: _Wire,
    *args: str,
    env: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any], Any]:
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(tmp_path / "gflow.db"))
    monkeypatch.chdir(tmp_path)  # no ./.env reaches the settings
    for key in ("GFLOW_CLI_WIRE_WRITES", "GFLOW_CLI_FLOW_HOST", "GFLOW_CLI_TRANSPORT"):
        monkeypatch.delenv(key, raising=False)  # the routing settings come from `env` only
    for key, value in (env or {}).items():
        monkeypatch.setenv(key, value)
    reset_settings()
    with (
        patch("gflow_cli.cli_project.FlowApiClient", return_value=browser) as client_cls,
        patch("gflow_cli.cli_project.flow_wire.direct_create_project", wire),
        patch("gflow_cli.cli_project._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_project._make_provider_dir", return_value=tmp_path / "profile"),
    ):
        result = CliRunner().invoke(main, ["project", "create", *args, "--json"])
    reset_settings()
    document = result.output[result.output.index("{\n") :]  # past any log line on stderr
    return result.exit_code, json.loads(document), client_cls


_ON = {"GFLOW_CLI_WIRE_WRITES": "1"}


def test_the_switch_is_off_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, browser: Any
) -> None:
    wire = _Wire(ProjectInfo(project_id=PID, title="My film"))
    code, payload, client_cls = _run(monkeypatch, tmp_path, browser, wire, "--name", "My film")
    assert code == 0
    assert wire.calls == []
    assert (payload["project_id"], payload["route"]) == ("browser-1", "browser")
    client_cls.assert_called_once()


def test_a_direct_create_opens_no_browser_and_is_catalogued(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, browser: Any
) -> None:
    wire = _Wire(ProjectInfo(project_id=PID, title="My film"))
    code, payload, client_cls = _run(
        monkeypatch, tmp_path, browser, wire, "--name", "My film", env=_ON
    )
    assert code == 0
    assert wire.calls == ["My film"]
    assert (payload["project_id"], payload["title"], payload["route"]) == (
        PID,
        "My film",
        "direct",
    )
    assert "warnings" not in payload
    client_cls.assert_not_called()
    record = DataRepository(DataStore.open(tmp_path / "gflow.db")).get_project("default", PID)
    assert record is not None
    assert (record.title, record.source) == ("My film", "gflow-cli")


def test_a_title_flow_did_not_keep_warns_on_the_direct_route(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, browser: Any
) -> None:
    wire = _Wire(ProjectInfo(project_id=PID, title="My fil", title_unconfirmed=True))
    code, payload, _ = _run(monkeypatch, tmp_path, browser, wire, "--name", "My film", env=_ON)
    assert code == 0
    assert payload["title"] == "My fil"
    assert payload["warnings"][0]["type"] == "project_title_unconfirmed"


def test_no_title_sends_the_browser_paths_default_title(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, browser: Any
) -> None:
    wire = _Wire(ProjectInfo(project_id=PID, title="t"))
    code, _, _ = _run(monkeypatch, tmp_path, browser, wire, env=_ON)
    assert code == 0
    assert len(wire.calls) == 1
    assert wire.calls[0].startswith("gflow-cli ")


@pytest.mark.parametrize(
    "reason",
    [
        WireFallbackReason.SIGNED_OUT_SHELL,
        WireFallbackReason.HTTP_401,
        WireFallbackReason.RPC_ERROR,
        WireFallbackReason.NETWORK,
        WireFallbackReason.STORE_UNREADABLE,
        WireFallbackReason.PROXY_CONFIGURED,
    ],
)
def test_nothing_created_falls_back_to_the_browser(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, browser: Any, reason: WireFallbackReason
) -> None:
    wire = _Wire(WireReadUnavailable(reason))
    code, payload, client_cls = _run(
        monkeypatch, tmp_path, browser, wire, "--name", "My film", env=_ON
    )
    assert code == 0
    assert (payload["project_id"], payload["route"]) == ("browser-1", "browser")
    browser.create_project.assert_awaited_once_with(title="My film")
    client_cls.assert_called_once()


def test_a_lost_reply_is_reported_and_never_created_through_the_browser(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, browser: Any
) -> None:
    lost = RpcResponseUnavailableError("lost", charged="no", next_action="reconcile")
    code, payload, client_cls = _run(
        monkeypatch, tmp_path, browser, _Wire(lost), "--name", "My film", env=_ON
    )
    assert code == 7  # RpcResponseUnavailableError, as USAGE and CHANGELOG promise
    assert payload["status"] == "fail"
    assert (payload["error"]["charged"], payload["error"]["next_action"]) == ("no", "reconcile")
    client_cls.assert_not_called()


def test_a_host_pinned_to_labs_skips_the_direct_tier(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, browser: Any
) -> None:
    wire = _Wire(ProjectInfo(project_id=PID, title="My film"))
    env = {**_ON, "GFLOW_CLI_FLOW_HOST": "labs.google"}
    code, payload, _ = _run(monkeypatch, tmp_path, browser, wire, "--name", "My film", env=env)
    assert code == 0
    assert wire.calls == []
    assert payload["route"] == "browser"


def test_the_ui_transport_kill_switch_skips_the_direct_tier(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, browser: Any
) -> None:
    wire = _Wire(ProjectInfo(project_id=PID, title="My film"))
    env = {**_ON, "GFLOW_CLI_TRANSPORT": "ui_automation"}
    code, payload, _ = _run(monkeypatch, tmp_path, browser, wire, "--name", "My film", env=env)
    assert code == 0
    assert wire.calls == []
    assert payload["route"] == "browser"
