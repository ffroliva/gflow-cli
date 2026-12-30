"""#481: every MCP tool that takes ``wait`` must explain it in the schema agents read.

The tool docstring's ``Args:`` block never reaches ``tools/list`` (the explicit
``description=`` wins and parameter descriptions come only from the schema), so the
check is on the listed ``inputSchema`` — the one surface an agent actually sees. The
phrases live in ``tests/mcp/_wait_contract.py``, which the live e2e
(``tests/e2e/test_mcp_wait_false_bdd.py``) checks over ``tools/list`` too.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.mcp._wait_contract import FORBIDDEN_PHRASES, GENERATION_TOOLS, REQUIRED_PHRASES


def _tools_with_wait(mcp_server: Any) -> dict[str, dict[str, Any]]:
    return {
        name: tool.parameters["properties"]["wait"]
        for name, tool in mcp_server._tool_manager._tools.items()
        if "wait" in tool.parameters.get("properties", {})
    }


def test_both_generation_tools_take_wait(mcp_server: Any) -> None:
    assert set(_tools_with_wait(mcp_server)) >= set(GENERATION_TOOLS)


@pytest.mark.parametrize("name", (*GENERATION_TOOLS, "gflow_extend_video", "gflow_edit_video"))
def test_keyed_call_documents_a_pending_reply_even_when_waiting(mcp_server: Any, name: str) -> None:
    params = mcp_server._tool_manager._tools[name].parameters["properties"]
    description = params["idempotency_key"]["description"]
    for phrase in ("wait=true", "pending", "task_id", "same key", "polling alone"):
        assert phrase in description, f"{name}: idempotency_key lacks {phrase!r}"


@pytest.mark.parametrize("phrase", REQUIRED_PHRASES)
def test_wait_description_names_the_queued_contract(mcp_server: Any, phrase: str) -> None:
    for name, prop in _tools_with_wait(mcp_server).items():
        description = prop.get("description", "")
        assert phrase in description, f"{name}: `wait` schema description lacks {phrase!r}"


def test_wait_default_stays_true(mcp_server: Any) -> None:
    for name, prop in _tools_with_wait(mcp_server).items():
        assert prop.get("default") is True, f"{name}: `wait` default changed"


@pytest.mark.parametrize("phrase", FORBIDDEN_PHRASES)
def test_wait_description_has_no_stale_claim(mcp_server: Any, phrase: str) -> None:
    """``tasks/result`` is gone in SEP-2663 (#1102); ``never generated`` predates #1097."""
    for name, prop in _tools_with_wait(mcp_server).items():
        assert phrase not in prop.get("description", ""), name
