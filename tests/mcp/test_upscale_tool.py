"""Unit tests for the gflow_upscale_image MCP tool."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, Mock, create_autospec

import pytest

from gflow_cli.api.image_upscale import TargetResolution
from gflow_cli.config import reset_settings
from gflow_cli.mcp.tools import gflow_upscale_image

_VALID_MEDIA_ID = "3a56bb5e-92a2-44f4-9992-3c6a9bf0cd14"
_VALID_PROJECT_ID = "ffb768fb-cf2d-48b7-a135-92978667c37d"


@pytest.fixture(autouse=True)
def _mock_profile(monkeypatch) -> None:
    monkeypatch.setattr("gflow_cli.mcp.tools._resolve_and_validate_profile", lambda p: "default")


@pytest.fixture(autouse=True)
def _output_dir_is_tmp_path(tmp_path: Path, monkeypatch) -> Iterator[None]:
    # out_dir must sit inside the configured output dir (GHSA-hqfj-4jww-76f2).
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    reset_settings()
    yield
    reset_settings()


@pytest.mark.asyncio
async def test_upscale_invalid_scale() -> None:
    res = await gflow_upscale_image(
        media_id=_VALID_MEDIA_ID, scale="16k", project=_VALID_PROJECT_ID
    )
    assert res["status"] == "error"
    assert "Invalid Scale" in res["error"]["title"]


@pytest.mark.asyncio
async def test_upscale_invalid_media_id() -> None:
    res = await gflow_upscale_image(media_id="not-a-uuid", scale="2k", project=_VALID_PROJECT_ID)
    assert res["status"] == "error"
    assert "Invalid Media ID" in res["error"]["title"]


@pytest.mark.asyncio
async def test_upscale_invalid_project_id() -> None:
    res = await gflow_upscale_image(
        media_id=_VALID_MEDIA_ID, scale="2k", project="bad_id with spaces"
    )
    assert res["status"] == "error"
    assert "Invalid Project" in res["error"]["title"]


@pytest.mark.asyncio
async def test_upscale_missing_project_not_in_catalog(monkeypatch) -> None:
    monkeypatch.setattr("gflow_cli.mcp.tools.lookup_project_in_catalog", lambda m, p: None)

    res = await gflow_upscale_image(media_id=_VALID_MEDIA_ID, scale="2k", project=None)
    assert res["status"] == "error"
    assert "Project Required" in res["error"]["title"]


@pytest.mark.asyncio
@pytest.mark.parametrize("scale", ["4k", "8k"])
async def test_no_spend_mode_refuses_the_ultra_scales(
    monkeypatch: pytest.MonkeyPatch, scale: str
) -> None:
    monkeypatch.setenv("GFLOW_MCP_NO_SPEND", "1")
    reset_settings()
    profile_lookup = Mock()
    monkeypatch.setattr("gflow_cli.mcp.tools._resolve_and_validate_profile", profile_lookup)

    res = await gflow_upscale_image(
        media_id=_VALID_MEDIA_ID, scale=scale, project=_VALID_PROJECT_ID
    )

    assert res["status"] == "error"
    assert "only 2k" in res["error"]["detail"]
    profile_lookup.assert_not_called()  # refused before any profile or network access


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("no_spend", "scale", "expected"),
    [
        ("1", "2k", TargetResolution.RES_2K),
        (None, "4k", TargetResolution.RES_4K),
        ("Off", "4k", TargetResolution.RES_4K),
        (None, "8k", TargetResolution.RES_8K),
    ],
)
async def test_upscale_happy_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    no_spend: str | None,
    scale: str,
    expected: TargetResolution,
) -> None:
    if no_spend is None:
        monkeypatch.delenv("GFLOW_MCP_NO_SPEND", raising=False)
    else:
        monkeypatch.setenv("GFLOW_MCP_NO_SPEND", no_spend)
    out_file = tmp_path / "upscaled.png"
    out_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)

    monkeypatch.setattr(
        "gflow_cli.mcp.tools.lookup_project_in_catalog",
        lambda m, p: _VALID_PROJECT_ID,
    )

    mock_client = AsyncMock()
    mock_client.upsample_image = AsyncMock(return_value=out_file)

    class FakeClientContext:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return mock_client

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            return None

    monkeypatch.setattr("gflow_cli.mcp.tools.FlowApiClient", FakeClientContext)

    res = await gflow_upscale_image(
        media_id=_VALID_MEDIA_ID,
        scale=scale,
        project=_VALID_PROJECT_ID,
        out_dir=str(tmp_path),
    )

    assert res["status"] == "ok"
    assert res["media_id"] == _VALID_MEDIA_ID
    assert res["project_id"] == _VALID_PROJECT_ID
    assert res["scale"] == scale
    assert res["path"] == str(out_file)
    assert res["bytes"] == out_file.stat().st_size
    mock_client.upsample_image.assert_awaited_once()
    assert mock_client.upsample_image.call_args.kwargs["target_resolution"] == expected


@pytest.mark.asyncio
async def test_image_upscale_reports_the_route_the_client_took(tmp_path: Path, monkeypatch) -> None:
    """The reply names the route ``upsample_image`` took (#1592), not the planned one: a
    planned direct upscale that fell back to the download menu reports ``ui``."""
    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.api.generation_route import Route
    from gflow_cli.api.submit_policy import BrowserVisibility

    out_file = tmp_path / "upscaled.png"
    out_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    monkeypatch.setattr(
        "gflow_cli.mcp.tools.lookup_project_in_catalog", lambda m, p: _VALID_PROJECT_ID
    )
    client = create_autospec(FlowApiClient, instance=True)
    client.upsample_image.return_value = out_file
    client.visibility = BrowserVisibility.HEADED
    client.upscale_route = Route.UI
    monkeypatch.setattr("gflow_cli.api.flow_wire.proxy_configured", lambda: False)

    class FakeClientContext:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return client

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            return None

    monkeypatch.setattr("gflow_cli.mcp.tools.FlowApiClient", FakeClientContext)

    res = await gflow_upscale_image(
        media_id=_VALID_MEDIA_ID, scale="2k", project=_VALID_PROJECT_ID, out_dir=str(tmp_path)
    )

    assert res["status"] == "ok"
    assert res["route"] == Route.UI.value


@pytest.mark.asyncio
async def test_video_upscale_invalid_scale() -> None:
    from gflow_cli.mcp.tools import gflow_upscale_video

    res = await gflow_upscale_video(
        media_id=_VALID_MEDIA_ID,
        scale="8k",  # 8k is not valid for video
        project=_VALID_PROJECT_ID,
    )
    assert res["status"] == "error"
    assert "Invalid Scale" in res["error"]["title"]


@pytest.mark.asyncio
async def test_video_upscale_happy_path(tmp_path: Path, monkeypatch) -> None:
    from gflow_cli.mcp.tools import gflow_upscale_video

    out_file = tmp_path / "upscaled_video.mp4"
    out_file.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32)

    monkeypatch.setattr(
        "gflow_cli.mcp.tools.lookup_project_in_catalog",
        lambda m, p: _VALID_PROJECT_ID,
    )

    mock_client = AsyncMock()
    mock_client.upsample_video = AsyncMock(return_value=out_file)

    class FakeClientContext:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return mock_client

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            return None

    monkeypatch.setattr("gflow_cli.mcp.tools.FlowApiClient", FakeClientContext)

    res = await gflow_upscale_video(
        media_id=_VALID_MEDIA_ID,
        scale="1080p",
        project=_VALID_PROJECT_ID,
        out_dir=str(tmp_path),
    )

    assert res["status"] == "ok"
    assert res["media_id"] == _VALID_MEDIA_ID
    assert res["project_id"] == _VALID_PROJECT_ID
    assert res["scale"] == "1080p"
    assert res["path"] == str(out_file)
    assert res["bytes"] == out_file.stat().st_size
    mock_client.upsample_video.assert_awaited_once()
    assert mock_client.upsample_video.call_args.kwargs["scale"] == "1080p"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scale", "env", "launch"),
    [
        ("2k", {}, "headless"),  # direct: only the token is minted headless (#1592)
        ("4k", {}, "headless"),  # direct by decision, unmeasured (Ultra)
        ("2k", {"GFLOW_CLI_TRANSPORT": "ui_automation"}, "headed"),  # the download menu
        ("4k", {"GFLOW_CLI_BROWSER_VISIBILITY": "headless"}, "headless"),  # explicit wins
    ],
)
async def test_image_upscale_launches_at_the_planned_visibility(
    tmp_path: Path, monkeypatch, scale: str, env: dict[str, str], launch: str
) -> None:
    """The MCP door plans the launch with the same rule as the CLI."""
    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.api.generation_route import Route
    from gflow_cli.api.submit_policy import BrowserVisibility

    monkeypatch.delenv("GFLOW_MCP_NO_SPEND", raising=False)
    for key in ("GFLOW_CLI_TRANSPORT", "GFLOW_CLI_BROWSER_VISIBILITY", "GFLOW_CLI_FLOW_HOST"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    reset_settings()
    monkeypatch.setattr("gflow_cli.api.flow_wire.proxy_configured", lambda: False)
    out_file = tmp_path / "upscaled.png"
    out_file.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    monkeypatch.setattr(
        "gflow_cli.mcp.tools.lookup_project_in_catalog", lambda m, p: _VALID_PROJECT_ID
    )
    client = create_autospec(FlowApiClient, instance=True)
    client.upsample_image.return_value = out_file
    client.upscale_route = Route.DIRECT
    seen: dict[str, object] = {}

    class FakeClientContext:
        def __init__(self, **kwargs: object) -> None:
            seen.update(kwargs)
            client.visibility = kwargs["visibility"]

        async def __aenter__(self):
            return client

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            return None

    monkeypatch.setattr("gflow_cli.mcp.tools.FlowApiClient", FakeClientContext)

    res = await gflow_upscale_image(
        media_id=_VALID_MEDIA_ID, scale=scale, project=_VALID_PROJECT_ID, out_dir=str(tmp_path)
    )

    assert res["status"] == "ok", res
    assert seen["visibility"] is BrowserVisibility(launch)
    assert res["visibility"] == launch


@pytest.mark.asyncio
async def test_video_upscale_read_without_a_browser_launches_nothing(
    tmp_path: Path, monkeypatch
) -> None:
    """The MCP twin runs the same pre-browser reads as the CLI (#1554)."""
    from gflow_cli.mcp.tools import gflow_upscale_video
    from gflow_cli.services.video_upscale import BrowserlessUpscale

    saved = tmp_path / f"{_VALID_MEDIA_ID}_1080p.mp4"
    saved.write_bytes(b"\x00\x00\x00\x18ftypmp42")
    browserless = AsyncMock(return_value=BrowserlessUpscale(saved, "1080p"))
    monkeypatch.setattr("gflow_cli.services.video_upscale.upscale_without_browser", browserless)

    def no_client(**_: object) -> None:
        raise AssertionError("no browser client may start")

    monkeypatch.setattr("gflow_cli.mcp.tools.FlowApiClient", no_client)

    res = await gflow_upscale_video(media_id=_VALID_MEDIA_ID, project=_VALID_PROJECT_ID)

    assert (res["route"], res["visibility"], res["scale"]) == ("direct", None, "1080p")
    assert res["path"] == str(saved)
    assert browserless.await_args.args[4] is None  # scale: the default rule
