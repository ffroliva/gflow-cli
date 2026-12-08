"""CLI tests for `gflow video upscale`."""

from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner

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
    client.upsample_video = AsyncMock(return_value=saved)
    return client


def _invoke(
    runner: CliRunner,
    args: list[str],
    *,
    client: MagicMock | None = None,
    tmp_path: Path | None = None,
    catalog_project: str | None = None,
):
    from gflow_cli.cli import main

    with ExitStack() as stack:
        stack.enter_context(patch("gflow_cli.cli_image._resolve_profile", return_value="default"))
        stack.enter_context(
            patch("gflow_cli.cli_video_upscale._resolve_profile", return_value="default")
        )
        stack.enter_context(
            patch("gflow_cli.cli_video_upscale._make_provider_dir", return_value=Path("/tmp/p"))
        )
        if catalog_project is not None or "lookup_project_in_catalog" in str(stack):
            stack.enter_context(
                patch(
                    "gflow_cli.cli_image._lookup_project_in_catalog",
                    return_value=catalog_project,
                )
            )
            stack.enter_context(
                patch(
                    "gflow_cli.cli_image.lookup_project_in_catalog",
                    return_value=catalog_project,
                )
            )
        if client is not None:
            stack.enter_context(
                patch("gflow_cli.cli_video_upscale.FlowApiClient", return_value=client)
            )
        return runner.invoke(main, args, catch_exceptions=False)


def test_video_upscale_explicit_project(runner: CliRunner, tmp_path: Path) -> None:
    client = _mock_client(tmp_path / f"{_MEDIA_ID}_1080p.mp4")
    result = _invoke(
        runner,
        ["video", "upscale", _MEDIA_ID, "--scale", "1080p", "--project", _PROJECT_ID],
        client=client,
        tmp_path=tmp_path,
    )
    assert result.exit_code == 0, result.output
    assert "Saved:" in result.output
    client.upsample_video.assert_awaited_once()


def test_video_upscale_resolves_project_from_catalog(runner: CliRunner, tmp_path: Path) -> None:
    client = _mock_client(tmp_path / f"{_MEDIA_ID}_1080p.mp4")
    result = _invoke(
        runner,
        ["video", "upscale", _MEDIA_ID, "--scale", "1080p"],
        client=client,
        tmp_path=tmp_path,
        catalog_project=_PROJECT_ID,
    )
    assert result.exit_code == 0, result.output
    assert "Saved:" in result.output
    client.upsample_video.assert_awaited_once()


def test_video_upscale_missing_project_fails_fast(runner: CliRunner) -> None:
    result = _invoke(
        runner,
        ["video", "upscale", _MEDIA_ID, "--scale", "1080p"],
        catalog_project=None,
    )
    assert result.exit_code == 2
    assert "Could not resolve the owning project" in result.output


def test_video_upscale_4k_explicit_project(runner: CliRunner, tmp_path: Path) -> None:
    client = _mock_client(tmp_path / f"{_MEDIA_ID}_4k.mp4")
    result = _invoke(
        runner,
        ["video", "upscale", _MEDIA_ID, "--scale", "4k", "--project", _PROJECT_ID],
        client=client,
        tmp_path=tmp_path,
    )
    assert result.exit_code == 0, result.output
    assert "Saved:" in result.output
    client.upsample_video.assert_awaited_once()


def test_video_upscale_invalid_scale(runner: CliRunner) -> None:
    result = _invoke(
        runner,
        ["video", "upscale", _MEDIA_ID, "--scale", "8k"],
    )
    assert result.exit_code == 2
    assert "Invalid value for '--scale'" in result.output


def test_video_upscale_invalid_media_id(runner: CliRunner) -> None:
    result = _invoke(
        runner,
        ["video", "upscale", "not-a-uuid", "--scale", "1080p"],
    )
    assert result.exit_code == 2
    assert "MEDIA_ID must be a bare UUID" in result.output


def test_video_upscale_unavailable_exit_22(runner: CliRunner, tmp_path: Path) -> None:
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.upsample_video = AsyncMock(
        side_effect=UpscaleUnavailableError(
            detail="1080p disabled",
            status=403,
            route="video_upscale",
        )
    )

    result = _invoke(
        runner,
        ["video", "upscale", _MEDIA_ID, "--scale", "1080p", "--project", _PROJECT_ID],
        client=client,
        tmp_path=tmp_path,
    )
    assert result.exit_code == 22, result.output


# --- --json (#1572) ------------------------------------------------------------------


def test_video_upscale_json_prints_the_mcp_result_shape(runner: CliRunner, tmp_path: Path) -> None:
    import json

    from gflow_cli.api.generation_route import Route
    from gflow_cli.api.submit_policy import BrowserVisibility

    saved = tmp_path / f"{_MEDIA_ID}_1080p.mp4"
    saved.write_bytes(b"x" * 7)
    client = _mock_client(saved)
    client.upscale_route = Route.DIRECT
    client.visibility = BrowserVisibility.HEADLESS
    result = _invoke(
        runner,
        ["video", "upscale", _MEDIA_ID, "--scale", "1080p", "--project", _PROJECT_ID, "--json"],
        client=client,
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {
        "status": "ok",
        "media_id": _MEDIA_ID,
        "project_id": _PROJECT_ID,
        "scale": "1080p",
        "path": str(saved),
        "bytes": 7,
        "route": "direct",
        "visibility": "headless",
    }


def test_video_upscale_without_scale_reports_the_scale_flow_offered(
    runner: CliRunner, tmp_path: Path
) -> None:
    """#1344: no --scale leaves the choice to the menu; --json names the scale exported."""
    import json

    from gflow_cli.api.generation_route import Route
    from gflow_cli.api.submit_policy import BrowserVisibility

    saved = tmp_path / f"{_MEDIA_ID}_720p.mp4"
    saved.write_bytes(b"x" * 3)
    client = _mock_client(saved)
    client.upscale_route = Route.UI
    client.upscale_scale = "720p"
    client.visibility = BrowserVisibility.HEADED
    result = _invoke(
        runner, ["video", "upscale", _MEDIA_ID, "--project", _PROJECT_ID, "--json"], client=client
    )
    assert result.exit_code == 0, result.output
    assert client.upsample_video.await_args.kwargs["scale"] is None
    assert json.loads(result.stdout)["scale"] == "720p"


def test_video_upscale_json_refusal_reads_charged_and_next_action(runner: CliRunner) -> None:
    import json

    from gflow_cli.api.refusal import upscale_refusal

    client = _mock_client(Path("unused.mp4"))
    client.upsample_video = AsyncMock(
        side_effect=upscale_refusal(rpcid="p0UkFb", code=7, scale="1080p")
    )
    result = _invoke(
        runner,
        ["video", "upscale", _MEDIA_ID, "--scale", "1080p", "--project", _PROJECT_ID, "-o", "json"],
        client=client,
    )
    assert result.exit_code == 10
    error = json.loads(result.stdout)["error"]
    assert (error["charged"], error["next_action"]) == ("no", "wait")


def test_video_upscale_short_o_with_a_directory_points_to_out(runner: CliRunner) -> None:
    result = _invoke(runner, ["video", "upscale", _MEDIA_ID, "-o", "./clips"])
    assert result.exit_code == 2
    assert "use --out ./clips" in result.output


def test_video_upscale_read_without_a_browser_reports_no_visibility(
    runner: CliRunner, tmp_path: Path
) -> None:
    """A token-free read with stored cookies saves the file before any launch (#1554)."""
    import json

    from gflow_cli.services.video_upscale import BrowserlessUpscale

    saved = tmp_path / f"{_MEDIA_ID}_270p.gif"
    saved.write_bytes(b"GIF89a")
    browserless = AsyncMock(return_value=BrowserlessUpscale(saved, "270p"))
    client = _mock_client(saved)
    with patch("gflow_cli.services.video_upscale.upscale_without_browser", browserless):
        result = _invoke(
            runner,
            ["video", "upscale", _MEDIA_ID, "--scale", "270p", "--project", _PROJECT_ID, "--json"],
            client=client,
        )

    assert result.exit_code == 0, result.output
    out = json.loads(result.output)
    assert (out["route"], out["visibility"], out["scale"]) == ("direct", None, "270p")
    assert out["path"] == str(saved)
    client.__aenter__.assert_not_awaited()
    assert browserless.await_args.args[4] == "270p"  # scale
