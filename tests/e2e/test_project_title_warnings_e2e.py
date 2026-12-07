"""E2E (#1804): the commands that make or rename a project report the title Flow kept.

Flow keeps the requested title on a healthy account, so these runs prove the live path the
warning rides on: the saved title the CLI reports is the one Flow's own header shows, a
kept title adds no ``warnings`` key, and the video commands create their project with the
requested name before the submit that is aborted. The unit tests pin the other half, a
title Flow did not keep (no account can be made to refuse one on demand)::

    GFLOW_CLI_E2E_PROFILE=<profile> uv run pytest -m e2e \
        tests/e2e/test_project_title_warnings_e2e.py -v

``edit`` and ``extend`` also need ``GFLOW_CLI_E2E_PROJECT`` and ``GFLOW_CLI_E2E_EXTEND_MEDIA``
(see ``test_video_extend_migrated_e2e``) for the source clip.

Cost: $0. ``e2e_auth`` tests create empty projects (free) and abort every video submit
before it leaves Chrome. Every project is titled ``gflow-e2e-1804-*``; there is no delete
route, so remove them in Flow when convenient.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.dto import ProjectInfo
from gflow_cli.api.transports import migrated_composer
from gflow_cli.api.transports._mc_common import batch_rpcids, url_rpcids
from gflow_cli.api.transports.migrated_extend import EXTEND_SUBMIT_RPC
from gflow_cli.api.transports.migrated_video_edit import EDIT_SUBMIT_RPC
from gflow_cli.cli import main
from gflow_cli.config import reset_settings

from .test_project_create_e2e import _gflow, _read_title
from .test_video_extend_migrated_e2e import _ids, _need_enabled_extend, _source_clip_file

pytestmark = pytest.mark.e2e

_SUBMIT_WAIT_S = 60.0
_PROMPT = "a teal origami crane"


def _title(kind: str) -> str:
    return f"gflow-e2e-1804-{kind}-{uuid.uuid4().hex[:6]}"


@pytest.fixture
def auto_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GFLOW_CLI_FLOW_HOST", raising=False)
    reset_settings()


@pytest.mark.e2e_auth
def test_cli_project_create_and_rename_report_the_title_flow_saved(
    e2e_env: dict[str, str], e2e_profile_dir: Path, auto_host: None
) -> None:
    """``--json`` carries Flow's saved title, and no ``warnings`` when it is the request."""
    wanted = _title("create")
    created = _gflow(e2e_env, "project", "create", "--name", wanted)
    assert created["title"] == wanted
    assert "warnings" not in created, created

    renamed_to = _title("renamed")
    renamed = _gflow(e2e_env, "project", "rename", created["project_id"], renamed_to)
    saved = asyncio.run(_read_title(e2e_profile_dir, created["project_id"]))

    assert saved == renamed_to  # Flow's own header
    assert renamed["title"] == saved  # what the command reported
    assert "warnings" not in renamed, renamed


def _abort_submits(
    monkeypatch: pytest.MonkeyPatch, rpcs: tuple[str, ...], captured: list[str]
) -> None:
    """Every FlowApiClient in this process aborts a listed submit before it leaves Chrome."""
    original = FlowApiClient.__aenter__

    async def enter(self: FlowApiClient) -> FlowApiClient:
        client = await original(self)

        async def block(route: Any, request: Any) -> None:
            body = migrated_composer.request_body(request)
            # Every id in the batch, URL and f.req frames: a submit may ride second (#1816).
            hits = [r for r in batch_rpcids(url_rpcids(str(request.url)), body) if r in rpcs]
            if hits:
                captured.extend(hits)
                await route.abort()
                return
            await route.continue_()

        assert client._context is not None  # noqa: SLF001
        await client._context.route("**/batchexecute*", block)  # noqa: SLF001
        return client

    monkeypatch.setattr(FlowApiClient, "__aenter__", enter)


def _bound_poll(monkeypatch: pytest.MonkeyPatch, method: str) -> None:
    """The CLI exposes no poll timeout; an aborted submit would otherwise wait the default."""
    original = getattr(FlowApiClient, method)

    async def bounded(self: FlowApiClient, **kwargs: Any) -> Any:
        kwargs.setdefault("poll_timeout_s", _SUBMIT_WAIT_S)
        return await original(self, **kwargs)

    monkeypatch.setattr(FlowApiClient, method, bounded)


def _spy_created_projects(monkeypatch: pytest.MonkeyPatch) -> list[ProjectInfo]:
    created: list[ProjectInfo] = []
    original = FlowApiClient.create_project

    async def spy(self: FlowApiClient, title: str | None = None) -> ProjectInfo:
        info = await original(self, title)
        created.append(info)
        return info

    monkeypatch.setattr(FlowApiClient, "create_project", spy)
    return created


def _use_profile(monkeypatch: pytest.MonkeyPatch) -> str:
    """The video submit stays in Chrome, where the abort route sees it.

    The default direct transport would send ``video t2v`` over httpx, past the route,
    and could bill a clip; ``ui_automation`` on flow.google.com keeps it in the page."""
    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "flow.google.com")
    monkeypatch.setenv("GFLOW_CLI_TRANSPORT", "ui_automation")
    monkeypatch.setenv("GFLOW_CLI_INCIDENT_CAPTURE", "0")
    reset_settings()
    return os.environ["GFLOW_CLI_E2E_PROFILE"].strip()


def _assert_project_titled_as_asked(
    created: list[ProjectInfo], profile_dir: Path, wanted: str, stdout: str
) -> None:
    """Flow kept the title, so the failed run's error object carries no ``warnings``.

    The error object gets ``warnings`` when the created project's title was not kept, so
    this fails if a kept title is reported, or if the title was not kept."""
    assert len(created) == 1, created
    assert created[0].title == wanted
    assert created[0].title_warnings() == []
    assert asyncio.run(_read_title(profile_dir, created[0].project_id)) == wanted
    payload = json.loads(stdout[stdout.index("{\n") :])  # past any one-line log records
    assert payload["status"] == "fail", payload
    # An error envelope, or the failed clip's own result: neither reports a kept title.
    assert "warnings" not in payload.get("error", {}), payload
    assert "warnings" not in payload, payload


@pytest.mark.e2e_auth
def test_cli_video_t2v_project_name_creates_the_project_before_the_aborted_submit(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    profile = _use_profile(monkeypatch)
    captured: list[str] = []
    _abort_submits(monkeypatch, migrated_composer.SUBMIT_RPCS, captured)
    _bound_poll(monkeypatch, "generate_video")
    created = _spy_created_projects(monkeypatch)
    wanted = _title("t2v")

    result = CliRunner().invoke(
        main,
        ["video", "t2v", _PROMPT, "--project-name", wanted, "--profile", profile, "--json"],
    )

    assert captured, f"no video submit was attempted: {result.output}"
    assert result.exit_code != 0  # the aborted submit never gets a reply: nothing was billed
    _assert_project_titled_as_asked(created, e2e_profile_dir, wanted, result.stdout)


@pytest.mark.e2e_auth
@pytest.mark.parametrize("command", ["edit", "extend"])
def test_cli_video_edit_and_extend_create_the_project_before_the_aborted_submit(
    command: str,
    e2e_profile_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A local source clip has no project, so the command creates one with ``--project-name``."""
    _ids()  # skips unless the env clip is configured
    _need_enabled_extend()
    clip = asyncio.run(_source_clip_file(e2e_profile_dir, tmp_path / "source.mp4"))
    profile = _use_profile(monkeypatch)
    captured: list[str] = []
    is_edit = command == "edit"
    _abort_submits(monkeypatch, (EDIT_SUBMIT_RPC if is_edit else EXTEND_SUBMIT_RPC,), captured)
    _bound_poll(monkeypatch, "edit_video" if is_edit else "extend_video_migrated")
    created = _spy_created_projects(monkeypatch)
    wanted = _title(command)

    result = CliRunner().invoke(
        main,
        ["video", command, str(clip), _PROMPT, "--project-name", wanted, "--profile", profile]
        + ([] if is_edit else ["--yes"])
        + ["--json"],
    )

    assert captured, f"no {command} submit was attempted: {result.output}"
    assert result.exit_code != 0
    _assert_project_titled_as_asked(created, e2e_profile_dir, wanted, result.stdout)
