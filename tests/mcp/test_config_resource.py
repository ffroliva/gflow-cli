# SPDX-License-Identifier: MIT
"""The MCP resource ``gflow://config`` (#1726): a read-only view of the resolved configuration."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from gflow_cli.services import config_store

SECRET = "sk-test-0123456789abcdefghij"


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path / "home"
    home.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.chdir(work)
    for name in list(os.environ):
        if name.upper().startswith(("GFLOW_", "FLOW_CLI_")) and name != "GFLOW_CLI_HOME":
            monkeypatch.delenv(name)
    from gflow_cli.config import reset_settings

    reset_settings()
    yield home
    reset_settings()


async def _read(mcp_server: Any) -> str:
    from mcp import Client

    async with Client(mcp_server, mode="2026-07-28") as client:
        read = await client.read_resource("gflow://config")
    return read.contents[0].text  # pyright: ignore[reportAttributeAccessIssue]


@pytest.mark.asyncio
async def test_resource_equals_the_store_document(mcp_server: Any, isolated_home: Path) -> None:
    from gflow_cli import json_output

    (isolated_home / ".env").write_text("GFLOW_CLI_MAX_CREDITS=40\n", encoding="utf-8")
    text = await _read(mcp_server)
    expected = json_output.dumps(config_store.as_json(show_origin=True, include_unset=False))
    assert text == expected
    assert {"home", "local"} <= set(json.loads(text)["paths"])


@pytest.mark.asyncio
async def test_resource_masks_sensitive_values(mcp_server: Any, isolated_home: Path) -> None:
    (isolated_home / ".env").write_text(f"GFLOW_CLI_LLM_API_KEY={SECRET}\n", encoding="utf-8")
    text = await _read(mcp_server)
    assert SECRET not in text
    assert any(s["sensitive"] for s in json.loads(text)["settings"])


@pytest.mark.asyncio
async def test_resource_lists_unknown_keys_by_name_only(
    mcp_server: Any, isolated_home: Path
) -> None:
    (isolated_home / ".env").write_text("GFLOW_CLI_NOPE_XYZ=hunter2-value\n", encoding="utf-8")
    text = await _read(mcp_server)
    assert "hunter2-value" not in text
    assert [u["key"] for u in json.loads(text)["unknown"]] == ["GFLOW_CLI_NOPE_XYZ"]


@pytest.mark.asyncio
async def test_resource_is_read_fresh_every_call(mcp_server: Any, isolated_home: Path) -> None:
    first = await _read(mcp_server)
    (isolated_home / ".env").write_text("GFLOW_CLI_MAX_CREDITS=41\n", encoding="utf-8")
    assert await _read(mcp_server) != first


@pytest.mark.asyncio
async def test_resource_carries_state_effective_and_the_alias_driven_key(
    mcp_server: Any, isolated_home: Path
) -> None:
    """#1735: a canonical key that a deprecated key sets is listed, with what applies."""
    (isolated_home / ".env").write_text(
        f"GFLOW_CLI_HEADLESS=true\nGFLOW_CLI_LLM_API_KEY={SECRET}\n", encoding="utf-8"
    )
    rows = {s["key"]: s for s in json.loads(await _read(mcp_server))["settings"]}

    visibility = rows["GFLOW_CLI_BROWSER_VISIBILITY"]
    assert (visibility["state"], visibility["value"], visibility["effective"]) == (
        "set",
        None,
        "headless",
    )
    assert visibility["note"] == "set by the deprecated GFLOW_CLI_HEADLESS=true"
    assert rows["GFLOW_CLI_LLM_API_KEY"]["effective"] == "••••ghij"


@pytest.mark.asyncio
async def test_resource_hides_url_credentials_and_applies_no_refused_value(
    mcp_server: Any, isolated_home: Path
) -> None:
    """#1735: the resource shares ``list --json``'s scrub, so agents never read a password."""
    (isolated_home / ".env").write_text(
        "GFLOW_CLI_LLM_BASE_URL=https://bob:tok@TOK99@api.example.com/v1\n"
        "GFLOW_CLI_BROWSER_VISIBILITY=bogus\n",
        encoding="utf-8",
    )
    text = await _read(mcp_server)
    rows = {s["key"]: s for s in json.loads(text)["settings"]}

    assert "TOK99" not in text
    assert rows["GFLOW_CLI_LLM_BASE_URL"]["value"] == "https://••••@api.example.com/v1"
    assert (
        rows["GFLOW_CLI_BROWSER_VISIBILITY"]["value"],
        rows["GFLOW_CLI_BROWSER_VISIBILITY"]["effective"],
    ) == ("bogus", None)


@pytest.mark.asyncio
async def test_resource_shows_the_ineffective_home_line(
    mcp_server: Any, isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1746: a key left at its default still appears when a file line for it has no effect."""
    from gflow_cli import paths

    (isolated_home / ".env").write_text(f"GFLOW_CLI_HOME={tmp_path / 'moved'}\n", encoding="utf-8")
    monkeypatch.delenv("GFLOW_CLI_HOME")
    monkeypatch.setattr(paths, "default_home", lambda: isolated_home)

    rows = json.loads(await _read(mcp_server))["settings"]

    [row] = [r for r in rows if r["key"] == "GFLOW_CLI_HOME"]
    assert "no effect from <home>/.env" in row["note"]
