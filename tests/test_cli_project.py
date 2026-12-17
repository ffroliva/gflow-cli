# SPDX-License-Identifier: MIT
"""Unit tests for `gflow project` CLI subcommands (list, show, create, rename)."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, create_autospec, patch

import pytest
from click.testing import CliRunner

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.dto import ProjectInfo
from gflow_cli.cli import main
from gflow_cli.data.models import ProjectRecord
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    p = tmp_path / "test.db"
    with DataStore.open(p) as store:
        repo = DataRepository(store)
        repo.upsert_profile("default", tmp_path / "profile")
        repo.upsert_project(
            ProjectRecord(
                id="rec-1",
                profile_name="default",
                flow_project_id="proj-100",
                title="Initial Title",
                source="gflow-cli",
            )
        )
    return p


def test_project_list_text(
    runner: CliRunner, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    result = runner.invoke(main, ["project", "list"])
    assert result.exit_code == 0
    assert "proj-100" in result.output
    assert "Initial Title" in result.output


def test_project_list_json(
    runner: CliRunner, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    result = runner.invoke(main, ["project", "list", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["status"] == "ok"
    assert len(payload["projects"]) == 1
    assert payload["projects"][0]["project_id"] == "proj-100"
    assert payload["projects"][0]["title"] == "Initial Title"


def test_project_show_text(
    runner: CliRunner, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    result = runner.invoke(main, ["project", "show", "proj-100"])
    assert result.exit_code == 0
    assert "Project ID: proj-100" in result.output
    assert "Title: Initial Title" in result.output


def test_project_show_json(
    runner: CliRunner, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    result = runner.invoke(main, ["project", "show", "proj-100", "--json"])
    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["status"] == "ok"
    assert payload["project"]["flow_project_id"] == "proj-100"
    assert payload["project"]["title"] == "Initial Title"


def test_project_show_not_found(
    runner: CliRunner, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    result = runner.invoke(main, ["project", "show", "proj-missing"])
    assert result.exit_code == 1
    assert "Project not found" in result.output


def test_project_show_not_found_json(
    runner: CliRunner, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    result = runner.invoke(main, ["project", "show", "proj-missing", "--json"])
    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["status"] == "error"
    assert payload["error"]["title"] == "Project Not Found"


def test_project_create_dual_side(
    runner: CliRunner, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))

    mock_client = AsyncMock()
    mock_client.create_project.return_value = ProjectInfo(
        project_id="proj-200", title="My New Project"
    )
    mock_client.__aenter__.return_value = mock_client

    with (
        patch("gflow_cli.cli_project.FlowApiClient", return_value=mock_client),
        patch("gflow_cli.cli_project._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_project._make_provider_dir", return_value=db_path.parent / "profile"),
    ):
        result = runner.invoke(main, ["project", "create", "--name", "My New Project"])
        assert result.exit_code == 0, result.output
        assert "proj-200" in result.output
        assert "My New Project" in result.output
        mock_client.create_project.assert_awaited_once_with(title="My New Project")

    # Verify local catalog sync
    repo = DataRepository(DataStore.open(db_path))
    rec = repo.get_project("default", "proj-200")
    assert rec is not None
    assert rec.title == "My New Project"


def test_project_create_json(
    runner: CliRunner, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))

    mock_client = AsyncMock()
    mock_client.create_project.return_value = ProjectInfo(
        project_id="proj-201", title="JSON Project"
    )
    mock_client.__aenter__.return_value = mock_client

    with (
        patch("gflow_cli.cli_project.FlowApiClient", return_value=mock_client),
        patch("gflow_cli.cli_project._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_project._make_provider_dir", return_value=db_path.parent / "profile"),
    ):
        result = runner.invoke(main, ["project", "create", "--name", "JSON Project", "--json"])
        assert result.exit_code == 0, result.output
        payload = json.loads(result.output)
        assert payload["status"] == "ok"
        assert payload["project_id"] == "proj-201"
        assert payload["title"] == "JSON Project"


def test_project_create_json_warns_when_flow_keeps_another_title(
    runner: CliRunner, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    mock_client = AsyncMock()
    mock_client.create_project.return_value = ProjectInfo(
        project_id="proj-202", title="Flow default", title_unconfirmed=True
    )
    mock_client.__aenter__.return_value = mock_client
    with (
        patch("gflow_cli.cli_project.FlowApiClient", return_value=mock_client),
        patch("gflow_cli.cli_project._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_project._make_provider_dir", return_value=db_path.parent / "profile"),
    ):
        result = runner.invoke(main, ["project", "create", "--name", "Requested", "--json"])
    payload = json.loads(result.output)
    assert payload["warnings"][0]["type"] == "project_title_unconfirmed"
    assert payload["warnings"][0]["saved_title"] == "Flow default"


def test_project_rename_dual_side(
    runner: CliRunner, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))

    mock_client = AsyncMock()
    mock_client.rename_project.return_value = ProjectInfo("proj-100", "Renamed Project Title")
    mock_client.__aenter__.return_value = mock_client

    with (
        patch("gflow_cli.cli_project.FlowApiClient", return_value=mock_client),
        patch("gflow_cli.cli_project._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_project._make_provider_dir", return_value=db_path.parent / "profile"),
    ):
        result = runner.invoke(main, ["project", "rename", "proj-100", "Renamed Project Title"])
        assert result.exit_code == 0, result.output
        assert "Renamed project proj-100 to 'Renamed Project Title'" in result.output
        mock_client.rename_project.assert_awaited_once_with("proj-100", "Renamed Project Title")

    # Verify local catalog sync
    repo = DataRepository(DataStore.open(db_path))
    rec = repo.get_project("default", "proj-100")
    assert rec is not None
    assert rec.title == "Renamed Project Title"


def test_project_rename_json(
    runner: CliRunner, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))

    mock_client = AsyncMock()
    mock_client.rename_project.return_value = ProjectInfo("proj-100", "JSON Renamed")
    mock_client.__aenter__.return_value = mock_client

    with (
        patch("gflow_cli.cli_project.FlowApiClient", return_value=mock_client),
        patch("gflow_cli.cli_project._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_project._make_provider_dir", return_value=db_path.parent / "profile"),
    ):
        result = runner.invoke(main, ["project", "rename", "proj-100", "JSON Renamed", "--json"])
        assert result.exit_code == 0, result.output
        payload = json.loads(result.output)
        assert payload["status"] == "ok"
        assert payload["project_id"] == "proj-100"
        assert payload["title"] == "JSON Renamed"
        assert "warnings" not in payload  # Flow kept the requested title


@pytest.mark.parametrize("as_json", [True, False])
def test_project_rename_stores_and_reports_the_title_flow_kept(
    runner: CliRunner, db_path: Path, monkeypatch: pytest.MonkeyPatch, as_json: bool
) -> None:
    """#1804: Flow's title, not the requested one, is catalogued, and the request is flagged."""
    from gflow_cli.api.image import describe_result_warning

    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    kept = ProjectInfo("proj-100", "Flow kept this", title_unconfirmed=True)
    mock_client = AsyncMock()
    mock_client.rename_project.return_value = kept
    mock_client.__aenter__.return_value = mock_client
    args = ["project", "rename", "proj-100", "Requested", *(["--json"] if as_json else [])]

    with (
        patch("gflow_cli.cli_project.FlowApiClient", return_value=mock_client),
        patch("gflow_cli.cli_project._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_project._make_provider_dir", return_value=db_path.parent / "profile"),
    ):
        result = runner.invoke(main, args)

    assert result.exit_code == 0, result.output
    if as_json:
        payload = json.loads(result.output)
        assert payload["title"] == "Flow kept this"
        assert payload["warnings"] == kept.title_warnings()
    else:
        assert describe_result_warning(kept.title_warnings()[0]) in " ".join(result.output.split())
    rec = DataRepository(DataStore.open(db_path)).get_project("default", "proj-100")
    assert rec is not None
    assert rec.title == "Flow kept this"


@pytest.mark.parametrize("as_json", [True, False])
@pytest.mark.parametrize("command", ["create", "rename"])
def test_a_catalog_failure_after_flow_saved_still_reports_the_title(
    db_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, as_json: bool
) -> None:
    """#1804: Flow's write completed, so a failing catalog write keeps the title warning."""
    from gflow_cli.api.image import describe_result_warning
    from gflow_cli.errors import DataStoreError

    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    kept = ProjectInfo("proj-100", "Flow kept this", title_unconfirmed=True)
    mock_client = AsyncMock()
    mock_client.create_project.return_value = kept
    mock_client.rename_project.return_value = kept
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = False
    args = (
        ["project", "create", "--name", "Requested"]
        if command == "create"
        else ["project", "rename", "proj-100", "Requested"]
    )

    with (
        patch("gflow_cli.cli_project.FlowApiClient", return_value=mock_client),
        patch("gflow_cli.cli_project._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_project._make_provider_dir", return_value=db_path.parent / "profile"),
        patch("gflow_cli.cli_project.DataStore.open", side_effect=DataStoreError("catalog locked")),
    ):
        result = _split_runner().invoke(main, [*args, *(["--json"] if as_json else [])])

    assert result.exit_code != 0, result.output
    if as_json:
        payload = json.loads(result.stdout)
        assert payload["status"] == "fail"
        assert payload["error"]["warnings"] == kept.title_warnings()
    else:
        assert describe_result_warning(kept.title_warnings()[0]) in " ".join(result.output.split())


def test_project_rename_invalid_id(runner: CliRunner) -> None:
    result = runner.invoke(main, ["project", "rename", "bad/id", "New Title"])
    assert result.exit_code == 2
    assert "project id must be 1-128 chars" in result.output


def _split_runner() -> CliRunner:
    """A runner with stderr apart from stdout on every Click version pyproject allows."""
    import inspect

    if "mix_stderr" in inspect.signature(CliRunner.__init__).parameters:
        return CliRunner(mix_stderr=False)  # type: ignore[call-arg]  # Click < 8.2
    return CliRunner()


@pytest.mark.parametrize("command", ["create", "rename"])
def test_project_id_output_keeps_stdout_bare_and_warns_on_stderr(
    db_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """#1804: ``-o id`` prints only the id; a title Flow did not keep goes to stderr."""
    from gflow_cli.api.image import describe_result_warning

    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    kept = ProjectInfo("proj-100", "Flow kept this", title_unconfirmed=True)
    mock_client = AsyncMock()
    mock_client.create_project.return_value = kept
    mock_client.rename_project.return_value = kept
    mock_client.__aenter__.return_value = mock_client
    args = (
        ["project", "create", "--name", "Requested"]
        if command == "create"
        else ["project", "rename", "proj-100", "Requested"]
    )

    with (
        patch("gflow_cli.cli_project.FlowApiClient", return_value=mock_client),
        patch("gflow_cli.cli_project._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_project._make_provider_dir", return_value=db_path.parent / "profile"),
    ):
        result = _split_runner().invoke(main, [*args, "-o", "id"])

    assert result.exit_code == 0, result.output
    assert result.stdout == "proj-100\n"
    assert describe_result_warning(kept.title_warnings()[0]) in " ".join(result.stderr.split())


def test_project_create_prints_a_title_with_brackets_literally(
    runner: CliRunner, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A title is text, not Rich markup."""
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    mock_client = AsyncMock()
    mock_client.create_project.return_value = ProjectInfo("proj-200", "[draft] cut")
    mock_client.__aenter__.return_value = mock_client

    with (
        patch("gflow_cli.cli_project.FlowApiClient", return_value=mock_client),
        patch("gflow_cli.cli_project._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_project._make_provider_dir", return_value=db_path.parent / "profile"),
    ):
        result = runner.invoke(main, ["project", "create", "--name", "[draft] cut"])

    assert result.exit_code == 0, result.output
    assert "(title: [draft] cut)" in result.output


def test_project_list_show_and_rename_json_syncs_flow_saved_title(
    runner: CliRunner, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Folded from test_project_naming_e2e: list -> show -> rename (--json) with autospec.

    Mocks ``FlowApiClient.rename_project`` with ``create_autospec`` and returns a title
    different from the requested one so both the CLI JSON output and the catalog row are
    asserted against Flow's saved title.
    """
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))

    # 1. gflow project list --json
    res_list = runner.invoke(main, ["project", "list", "--json"])
    assert res_list.exit_code == 0, res_list.output
    list_data = json.loads(res_list.output)
    assert list_data["status"] == "ok"
    assert any(
        p["project_id"] == "proj-100" and p["title"] == "Initial Title"
        for p in list_data["projects"]
    )

    # 2. gflow project show --json
    res_show = runner.invoke(main, ["project", "show", "proj-100", "--json"])
    assert res_show.exit_code == 0, res_show.output
    show_data = json.loads(res_show.output)
    assert show_data["status"] == "ok"
    assert show_data["project"]["flow_project_id"] == "proj-100"
    assert show_data["project"]["title"] == "Initial Title"

    # 3. gflow project rename --json
    requested_title = "Requested CLI Title"
    saved_title = "Flow Saved CLI Title"
    saved_info = ProjectInfo(project_id="proj-100", title=saved_title, title_unconfirmed=True)
    mock_client = create_autospec(FlowApiClient, instance=True)
    mock_client.rename_project.return_value = saved_info
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = False

    with (
        patch("gflow_cli.cli_project.FlowApiClient", autospec=True, return_value=mock_client),
        patch("gflow_cli.cli_project._resolve_profile", return_value="default"),
        patch("gflow_cli.cli_project._make_provider_dir", return_value=db_path.parent / "profile"),
    ):
        res_rename = runner.invoke(
            main, ["project", "rename", "proj-100", requested_title, "--json"]
        )

    assert res_rename.exit_code == 0, res_rename.output
    mock_client.rename_project.assert_awaited_once_with("proj-100", requested_title)
    rename_data = json.loads(res_rename.output)
    assert rename_data["status"] == "ok"
    assert rename_data["project_id"] == "proj-100"
    assert rename_data["title"] == saved_title
    assert rename_data["warnings"] == saved_info.title_warnings()

    with DataStore.open(db_path) as store:
        rec = DataRepository(store).get_project("default", "proj-100")
    assert rec is not None
    assert rec.title == saved_title
