"""#1831: an unknown prompt tool, option or style is refused before the task is queued.

The CLI refuses these with a usage error (exit 2, #1754). Over MCP the same input used to be
queued and fail in the worker as an unexpected error with ``charged: maybe``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from gflow_cli.config import reset_settings
from gflow_cli.mcp import image_tools
from gflow_cli.mcp import tools as common
from gflow_cli.mcp import video_edit_tools as edit_tools

_PID = "11111111-1111-1111-1111-111111111111"
_MP4_BYTES = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"

# Each item is well formed (it passes the shape check) but names something that does not exist.
_BAD_ITEMS = {
    "unknown tool": {"name": "no-such-tool"},
    "unknown option": {"name": "creative-director", "options": {"zzmood": "calm"}},
    "unknown style": {"name": "creative-director", "options": {"style": "zzstyle"}},
}


def _assert_refused(result: dict[str, Any]) -> None:
    assert result["status"] == "invalid_tools"
    err = result["error"]
    assert err["type"] == "https://gflow-cli.dev/errors/bad-parameter"
    assert (err["charged"], err["next_action"], err["retryable"]) == ("no", "fix_input", False)
    assert "Item 0" in err["detail"]
    assert len(err["errors"]) == 1 and err["errors"][0]["field"] == "tools"
    # The agent's own text is never echoed back (#1478).
    for echo in ("no-such-tool", "zzmood", "zzstyle"):
        assert echo not in str(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("item", list(_BAD_ITEMS.values()), ids=list(_BAD_ITEMS))
@pytest.mark.parametrize("tool_name", ["gflow_generate_image", "gflow_generate_video"])
async def test_generation_tools_refuse_a_bad_tool_before_queueing(
    tool_name: str, item: dict[str, Any]
) -> None:
    tool = getattr(image_tools if tool_name == "gflow_generate_image" else common, tool_name)
    with (
        patch.object(common, "_resolve_and_validate_profile", return_value="default"),
        patch.object(common, "_run_generation_task") as submit,
        patch.object(common._rate_limiter, "acquire") as acquire,  # pyright: ignore[reportPrivateUsage]
    ):
        result = await tool(prompt="a cat", tools=[item])

    submit.assert_not_called()
    acquire.assert_not_called()  # refused before the rate limiter spends a token
    _assert_refused(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("item", list(_BAD_ITEMS.values()), ids=list(_BAD_ITEMS))
async def test_edit_video_refuses_a_bad_tool_before_queueing(
    item: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    clip = tmp_path / "in.mp4"
    clip.write_bytes(_MP4_BYTES)
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(out_dir))
    reset_settings()
    try:
        with (
            patch.object(common, "_resolve_and_validate_profile", return_value="default"),
            patch.object(edit_tools, "_resolve_extend_project", return_value=(_PID, None)),
            patch.object(common, "_run_generation_task") as submit,
        ):
            result = await edit_tools.gflow_edit_video(
                source=str(clip), prompt="glow", tools=[item]
            )
    finally:
        reset_settings()

    submit.assert_not_called()
    _assert_refused(result)


def test_a_known_tool_still_adapts_to_its_spec() -> None:
    specs = common._adapt_tools(  # pyright: ignore[reportPrivateUsage]
        [{"name": "creative-director", "options": {"style": "cinema"}}],
        category="image",
        prompt="x",
    )
    assert specs == ("creative-director:style=cinema",)


@pytest.mark.asyncio
@pytest.mark.parametrize("item", [{"name": "creative-director"}, {"name": "Bad_Name"}])
async def test_a_broken_user_tool_file_is_not_reported_as_bad_input(item: dict[str, str]) -> None:
    """A malformed ``<home>/tools/*.toml`` is a configuration fault, not the agent's input,
    even when the item is also misshapen (#1850)."""
    from gflow_cli.config import get_settings
    from gflow_cli.tools.registry import reset_registry

    tools_dir = get_settings().user_tools_dir()
    tools_dir.mkdir(parents=True, exist_ok=True)
    (tools_dir / "broken.toml").write_text("this is = = not toml\n", encoding="utf-8")
    reset_registry()
    try:
        with (
            patch.object(common, "_resolve_and_validate_profile", return_value="default"),
            patch.object(common, "_run_generation_task") as submit,
        ):
            result = await image_tools.gflow_generate_image(prompt="a cat", tools=[item])
    finally:
        reset_registry()

    submit.assert_not_called()
    assert result.get("status") != "invalid_tools"
    assert result["error"]["type"] == "https://gflow-cli.dev/errors/configuration"
