# SPDX-License-Identifier: MIT
"""Tests for MCP initialization ``instructions`` and ``gflow://docs`` resources (#1604)."""

from __future__ import annotations

from typing import Any

import pytest


@pytest.mark.asyncio
async def test_docs_index_is_bounded_and_lists_core_topics() -> None:
    from gflow_cli.mcp.resources import docs_index

    index = await docs_index()
    assert len(index.encode("utf-8")) < 16 * 1024
    for slug in ("overview", "errors", "authentication", "account-safety"):
        assert f"`{slug}`" in index
    assert "gflow://docs/{topic}" in index or "gflow://docs/<topic>" in index
    # Live verification logs are summarized rather than listed one per release.
    assert "live-verification-v0.100.0" not in index
    assert "live-verification" in index.lower()


@pytest.mark.asyncio
async def test_docs_topic_reads_real_pages() -> None:
    from gflow_cli.mcp.resources import docs_topic

    overview = await docs_topic("overview")
    assert "Agent Overview" in overview
    assert "next_action" in overview

    errors_by_slug = await docs_topic("errors")
    errors_by_file = await docs_topic("ERRORS.md")
    assert errors_by_slug == errors_by_file
    assert "Error envelope reference" in errors_by_slug


@pytest.mark.asyncio
async def test_docs_topic_does_not_collide_with_known_issues_or_mcp_guide(
    mcp_server: Any,
) -> None:
    from gflow_cli.mcp.resources import _iter_issue_sections, _known_issues_text

    guide_items = list(await mcp_server.read_resource("gflow://docs/mcp-guide"))
    assert "gflow-cli MCP Agent Guide" in guide_items[0].content

    ki_index_items = list(await mcp_server.read_resource("gflow://docs/known-issues"))
    assert "Known issues — index" in ki_index_items[0].content

    ki_text = _known_issues_text()
    assert ki_text is not None
    slug = _iter_issue_sections(ki_text)[0][0]
    ki_section_items = list(await mcp_server.read_resource(f"gflow://docs/known-issues/{slug}"))
    assert ki_section_items[0].content.startswith("### ")

    docs_index_items = list(await mcp_server.read_resource("gflow://docs"))
    assert "`overview`" in docs_index_items[0].content

    errors_items = list(await mcp_server.read_resource("gflow://docs/errors"))
    assert "Error envelope reference" in errors_items[0].content


@pytest.mark.asyncio
async def test_docs_topic_rejects_traversal_and_bounds_reflected_input() -> None:
    from gflow_cli.mcp.resources import docs_topic

    traversal = await docs_topic("../../../../etc/passwd")
    assert "gflow://docs" in traversal
    assert "root:" not in traversal

    dotdot = await docs_topic("..")
    assert "gflow://docs" in dotdot

    long_bad = "x" * 500
    refusal = await docs_topic(long_bad)
    assert "gflow://docs" in refusal
    assert "x" * 101 not in refusal


@pytest.mark.asyncio
async def test_docs_topic_caps_oversized_pages_with_headings() -> None:
    from gflow_cli.mcp.resources import _DOC_CAP_BYTES, _cap_doc, docs_topic

    content = await docs_topic("usage")
    assert len(content.encode("utf-8")) <= _DOC_CAP_BYTES
    assert "truncated" in content.lower()
    assert "## " in content
    assert "operator" in content.lower()
    assert "gflow docs --search" in content

    long_headings = "\n".join(f"## {'LongSection_' * 20}{i}\nbody" for i in range(30))
    synthetic = long_headings + "\n" + ("x" * (_DOC_CAP_BYTES + 10_000))
    capped = _cap_doc(synthetic, "synthetic")
    assert len(capped.encode("utf-8")) <= _DOC_CAP_BYTES


def test_mcp_instructions_populated_and_within_token_budget(mcp_server: Any) -> None:
    instructions = mcp_server.instructions
    assert instructions is not None
    assert len(instructions) <= 22_000
    init_opts = mcp_server._lowlevel_server.create_initialization_options()
    assert init_opts.instructions == instructions
    for marker in ("gflow://docs/", "next_action", "charged", "max_credits"):
        assert marker in instructions


def test_mcp_instructions_respect_no_spend_truth_rule(
    mcp_server: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.mcp import server as server_mod

    monkeypatch.delenv("GFLOW_MCP_NO_SPEND", raising=False)
    server_mod._register_surfaces()
    mgr = server_mod.server._tool_manager
    saved_tools = {n: mgr.get_tool(n) for n in server_mod._SPEND_TOOLS}
    saved_instructions = server_mod.server._lowlevel_server.instructions
    try:
        monkeypatch.setenv("GFLOW_MCP_NO_SPEND", "1")
        server_mod._apply_no_spend_policy()
        no_spend_text = server_mod.server.instructions or ""
        assert "NO-SPEND" in no_spend_text
        assert "NOT registered" in no_spend_text

        monkeypatch.delenv("GFLOW_MCP_NO_SPEND", raising=False)
        server_mod._apply_no_spend_policy()
        normal_text = server_mod.server.instructions or ""
        assert "NO-SPEND mode" not in normal_text
        assert "gflow://docs/" in normal_text
    finally:
        for name, tool in saved_tools.items():
            if tool is not None and mgr.get_tool(name) is None:
                mgr._tools[name] = tool
        server_mod.server._lowlevel_server.instructions = saved_instructions


def test_mcp_instructions_fallback_when_docs_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    from gflow_cli import docs_catalog
    from gflow_cli.mcp.instructions import build_mcp_instructions

    monkeypatch.setattr(docs_catalog, "_docs_dir", lambda: None)
    fallback = build_mcp_instructions(no_spend=False)
    assert "gflow://docs/" in fallback
    assert "next_action" in fallback
