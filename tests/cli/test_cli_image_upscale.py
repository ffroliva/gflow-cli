"""CLI tests for `gflow image upscale` (issue #171).

FlowApiClient and the catalog lookup are patched so no browser/DB is touched.
Covers: explicit --project happy path, catalog-resolved projectId, fail-fast
when the project can't be resolved, --scale validation (1k hint + unknown),
malformed mediaId rejected before any client is built, and the 4K exit-22 path.
"""

from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner

from gflow_cli.api.generation_route import Route
from gflow_cli.api.image_upscale import TargetResolution
from gflow_cli.errors import UpscaleUnavailableError

_MEDIA_ID = "3a56bb5e-92a2-44f4-9992-3c6a9bf0cd14"
_PROJECT_ID = "ffb768fb-cf2d-48b7-a135-92978667c37d"


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def _mock_client(saved: Path) -> MagicMock:
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.upsample_image = AsyncMock(return_value=saved)
    client.upscale_route = Route.UI
    return client


def _invoke(
    runner: CliRunner,
    args: list[str],
    *,
    client: MagicMock | None = None,
    tmp_path: Path | None = None,
    catalog_project: str | None = None,
):
    """Invoke the CLI with the browser + catalog patched out.

    ``catalog_project`` is what ``_lookup_project_in_catalog`` returns (None =
    not recorded). FlowApiClient is patched only when ``client`` is given.
    """
    from gflow_cli.cli import main

    with ExitStack() as stack:
        # Always stub the environment shims so tests never touch the real
        # profile store / catalog DB.
        stack.enter_context(
            patch("gflow_cli.cli_image._lookup_project_in_catalog", return_value=catalog_project)
        )
        stack.enter_context(patch("gflow_cli.cli_image._resolve_profile", return_value="default"))
        stack.enter_context(
            patch(
                "gflow_cli.cli_image._make_provider_dir",
                return_value=(tmp_path or Path()) / "prof",
            )
        )
        if client is not None:
            stack.enter_context(patch("gflow_cli.cli_image.FlowApiClient", return_value=client))
        return runner.invoke(main, args, catch_exceptions=False)


def test_upscale_happy_explicit_project(runner: CliRunner, tmp_path: Path) -> None:
    client = _mock_client(tmp_path / f"{_MEDIA_ID}_2k.png")
    result = _invoke(
        runner,
        ["image", "upscale", _MEDIA_ID, "--scale", "2k", "--project", _PROJECT_ID],
        client=client,
        tmp_path=tmp_path,
    )
    assert result.exit_code == 0, result.output
    kwargs = client.upsample_image.call_args.kwargs
    assert kwargs["media_id"] == _MEDIA_ID
    assert kwargs["project_id"] == _PROJECT_ID
    assert kwargs["target_resolution"] is TargetResolution.RES_2K
    assert "Saved" in result.output and _MEDIA_ID in result.output


def test_upscale_8k_reaches_the_client_as_res_8k(runner: CliRunner, tmp_path: Path) -> None:
    client = _mock_client(tmp_path / f"{_MEDIA_ID}_8k.png")
    result = _invoke(
        runner,
        ["image", "upscale", _MEDIA_ID, "--scale", "8k", "--project", _PROJECT_ID],
        client=client,
        tmp_path=tmp_path,
    )
    assert result.exit_code == 0, result.output
    assert client.upsample_image.call_args.kwargs["target_resolution"] is TargetResolution.RES_8K


def test_upscale_resolves_project_from_catalog(runner: CliRunner, tmp_path: Path) -> None:
    client = _mock_client(tmp_path / f"{_MEDIA_ID}_2k.png")
    result = _invoke(
        runner,
        ["image", "upscale", _MEDIA_ID, "--scale", "2k"],
        client=client,
        tmp_path=tmp_path,
        catalog_project=_PROJECT_ID,
    )
    assert result.exit_code == 0, result.output
    assert client.upsample_image.call_args.kwargs["project_id"] == _PROJECT_ID


def test_upscale_fails_fast_when_project_unresolvable(runner: CliRunner) -> None:
    # No --project and not in the catalog -> exit 2, browser never launched.
    with patch("gflow_cli.cli_image.FlowApiClient") as fake_client:
        result = _invoke(
            runner, ["image", "upscale", _MEDIA_ID, "--scale", "2k"], catalog_project=None
        )
    assert result.exit_code == 2, result.output
    assert "--project" in result.output
    fake_client.assert_not_called()


def test_upscale_unknown_scale_rejected(runner: CliRunner) -> None:
    result = _invoke(runner, ["image", "upscale", _MEDIA_ID, "--scale", "16k"])
    assert result.exit_code == 2, result.output


def test_upscale_1k_rejected_with_hint(runner: CliRunner) -> None:
    result = _invoke(runner, ["image", "upscale", _MEDIA_ID, "--scale", "1k"])
    assert result.exit_code == 2, result.output
    assert "original" in result.output.lower()


def test_upscale_bad_media_id_rejected_before_client(runner: CliRunner) -> None:
    with patch("gflow_cli.cli_image.FlowApiClient") as fake_client:
        result = _invoke(runner, ["image", "upscale", "not-a-uuid", "--scale", "2k"])
    assert result.exit_code == 2, result.output
    fake_client.assert_not_called()


def test_upscale_4k_unavailable_maps_exit_22(runner: CliRunner, tmp_path: Path) -> None:
    client = _mock_client(tmp_path / "x.png")
    client.upsample_image = AsyncMock(
        side_effect=UpscaleUnavailableError(detail="4K requires Ultra", status=403)
    )
    result = _invoke(
        runner,
        ["image", "upscale", _MEDIA_ID, "--scale", "4k", "--project", _PROJECT_ID],
        client=client,
        tmp_path=tmp_path,
    )
    assert result.exit_code == 22, result.output


# --- --json (#1572) ------------------------------------------------------------------


def test_image_upscale_json_prints_the_mcp_result_shape(runner: CliRunner, tmp_path: Path) -> None:
    import json

    from gflow_cli.api.submit_policy import BrowserVisibility

    saved = tmp_path / f"{_MEDIA_ID}_2k.png"
    saved.write_bytes(b"x" * 5)
    client = _mock_client(saved)
    client.visibility = BrowserVisibility.HEADLESS
    client.upscale_route = Route.DIRECT  # the route upsample_image took (#1592)
    result = _invoke(
        runner,
        ["image", "upscale", _MEDIA_ID, "--scale", "2k", "--project", _PROJECT_ID, "--json"],
        client=client,
        tmp_path=tmp_path,
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {
        "status": "ok",
        "media_id": _MEDIA_ID,
        "project_id": _PROJECT_ID,
        "scale": "2k",
        "path": str(saved),
        "bytes": 5,
        "route": "direct",
        "visibility": "headless",
    }


def test_image_upscale_json_refusal_reads_charged_and_next_action(
    runner: CliRunner, tmp_path: Path
) -> None:
    import json

    from gflow_cli.api.refusal import upscale_refusal

    client = _mock_client(tmp_path / "unused.png")
    client.upsample_image = AsyncMock(
        side_effect=upscale_refusal(rpcid="SPrCad", code=7, scale="4k")
    )
    result = _invoke(
        runner,
        ["image", "upscale", _MEDIA_ID, "--scale", "4k", "--project", _PROJECT_ID, "--json"],
        client=client,
        tmp_path=tmp_path,
    )
    assert result.exit_code == 10
    error = json.loads(result.stdout)["error"]
    assert (error["charged"], error["next_action"]) == ("maybe", "reconcile")


def test_image_upscale_json_keeps_the_project_note_off_stdout(
    runner: CliRunner, tmp_path: Path
) -> None:
    import json

    from gflow_cli.api.submit_policy import BrowserVisibility

    saved = tmp_path / f"{_MEDIA_ID}_2k.png"
    saved.write_bytes(b"x")
    client = _mock_client(saved)
    client.visibility = BrowserVisibility.HEADED
    other = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    result = _invoke(
        runner,
        ["image", "upscale", _MEDIA_ID, "--scale", "2k", "--project", _PROJECT_ID, "--json"],
        client=client,
        tmp_path=tmp_path,
        catalog_project=other,
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["project_id"] == _PROJECT_ID
    assert "differs from the catalog" in result.stderr


def test_image_upscale_short_o_with_a_directory_points_to_out(runner: CliRunner) -> None:
    result = _invoke(runner, ["image", "upscale", _MEDIA_ID, "--scale", "2k", "-o", "./imgs"])
    assert result.exit_code == 2
    assert "use --out ./imgs" in result.output


@pytest.mark.parametrize(
    ("env", "launch"),
    [
        ({}, "headless"),  # direct: only the token is minted headless (#1592)
        ({"GFLOW_CLI_TRANSPORT": "ui_automation"}, "headed"),  # the download menu (#1554)
        ({"GFLOW_CLI_BROWSER_VISIBILITY": "headed"}, "headed"),
    ],
)
def test_upscale_launches_at_the_planned_visibility(
    runner: CliRunner,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    env: dict[str, str],
    launch: str,
) -> None:
    """#1592: a direct image upscale launches headless under auto; the menu stays headed."""
    from gflow_cli.api.submit_policy import BrowserVisibility
    from gflow_cli.config import reset_settings

    monkeypatch.chdir(tmp_path)  # no checkout .env reaches the settings
    for key in ("GFLOW_CLI_TRANSPORT", "GFLOW_CLI_BROWSER_VISIBILITY", "GFLOW_CLI_FLOW_HOST"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    reset_settings()
    monkeypatch.setattr("gflow_cli.api.flow_wire.proxy_configured", lambda: False)
    client = _mock_client(tmp_path / f"{_MEDIA_ID}_2k.png")
    args = ["image", "upscale", _MEDIA_ID, "--scale", "2k", "--project", _PROJECT_ID]
    with patch("gflow_cli.cli_image.FlowApiClient", return_value=client) as client_cls:
        result = _invoke(runner, args, tmp_path=tmp_path)
    assert result.exit_code == 0, result.output
    assert client_cls.call_args.kwargs["visibility"] is BrowserVisibility(launch)
