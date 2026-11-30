"""MCP twin of ``gflow doctor --composer`` (#1386): ``gflow_doctor_composer``."""

from __future__ import annotations

import pytest

from gflow_cli.mcp import doctor_tools
from gflow_cli.mcp import tools as mcp_tools
from gflow_cli.mcp.server import _SPEND_TOOLS  # pyright: ignore[reportPrivateUsage]
from gflow_cli.services import doctor

_PROJECT = "11111111-2222-3333-4444-555555555555"


async def test_the_tool_returns_the_shared_verdict(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []

    async def fake(settings: object, profile: str, project_id: str) -> str:
        calls.append((profile, project_id))
        return "agent_mode"

    monkeypatch.setattr(doctor, "read_composer", fake)
    monkeypatch.setattr(mcp_tools, "_resolve_and_validate_profile", lambda p: "alt")

    result = await doctor_tools.gflow_doctor_composer(project=_PROJECT, profile="alt")

    assert result == {"status": "ok", "project": _PROJECT, "composer": "agent_mode"}
    assert calls == [("alt", _PROJECT)]


async def test_an_unresolvable_profile_returns_the_error_and_opens_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = {"status": "error", "error": {"title": "No profile"}}
    monkeypatch.setattr(mcp_tools, "_resolve_and_validate_profile", lambda p: error)

    async def boom(*_: object) -> str:
        raise AssertionError("no browser without a profile")

    monkeypatch.setattr(doctor, "read_composer", boom)
    assert await doctor_tools.gflow_doctor_composer(project=_PROJECT) == error


def test_the_tool_is_free() -> None:
    assert "gflow_doctor_composer" not in _SPEND_TOOLS
