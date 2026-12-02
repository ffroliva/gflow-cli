# SPDX-License-Identifier: MIT
"""Tests for MCP initialization ``instructions`` and ``gflow://docs`` resources (#1604)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ResourceNotFoundError

_REPO = Path(__file__).resolve().parents[2]
_REPO_DOCS = _REPO / "docs"
_WEBSITE_DOCS = _REPO / "website" / "docs"


@pytest.mark.asyncio
async def test_docs_index_is_bounded_and_matches_published_website_docs() -> None:
    from gflow_cli.mcp.resources import MCP_DOC_SLUGS, docs_index

    canonical_names = {f.name for f in _REPO_DOCS.iterdir() if f.is_file()}
    expected_published = {
        p.stem.lower().replace("_", "-")
        for p in _WEBSITE_DOCS.glob("*.md")
        if p.name in canonical_names
    }
    assert MCP_DOC_SLUGS == expected_published

    index = await docs_index()
    assert len(index.encode("utf-8")) < 16 * 1024
    for slug in ("overview", "errors", "authentication", "account-safety"):
        assert f"`{slug}`" in index
    assert "gflow://docs/{topic}" in index or "gflow://docs/<topic>" in index
    assert "live-verification" not in index.lower()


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
async def test_docs_topic_raises_not_found_on_unknown_excluded_or_traversal(
    mcp_server: Any,
) -> None:
    from gflow_cli import docs_catalog
    from gflow_cli.mcp.resources import MCP_DOC_SLUGS, docs_topic

    for bad in ("../../../../etc/passwd", ".."):
        with pytest.raises(ResourceNotFoundError) as exc_info:
            await docs_topic(bad)
        assert "gflow://docs" in str(exc_info.value)

    with pytest.raises(ResourceNotFoundError) as long_exc:
        await docs_topic("x" * 500)
    assert "x" * 101 not in str(long_exc.value)

    excluded = next(
        t.slug for t in docs_catalog.topics() if t.slug.startswith("live-verification-")
    )
    assert excluded not in MCP_DOC_SLUGS
    with pytest.raises(ResourceNotFoundError):
        await docs_topic(excluded)
    with pytest.raises(ResourceNotFoundError):
        await docs_topic("reference-strategies")

    with pytest.raises(ResourceNotFoundError):
        await mcp_server.read_resource("gflow://docs/nonexistent")


@pytest.mark.asyncio
async def test_docs_topic_caps_oversized_pages_and_closes_code_fences() -> None:
    from gflow_cli.mcp.resources import _DOC_CAP_BYTES, _cap_doc, _unclosed_fence, docs_topic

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

    fenced_lines = ["## Section\n", "```json\n"] + [f'"line_{i}": {i},\n' for i in range(5000)]
    fenced_doc = "".join(fenced_lines) + "```\n"
    fenced_capped = _cap_doc(fenced_doc, "synthetic")
    assert len(fenced_capped.encode("utf-8")) <= _DOC_CAP_BYTES
    assert _unclosed_fence(fenced_capped) == ""
    assert "\n```\n\n[truncated at 64 KB." in fenced_capped


@pytest.mark.asyncio
async def test_docs_section_reads_omitted_sections_and_footer_lists_uris(
    mcp_server: Any,
) -> None:
    from gflow_cli.mcp.resources import docs_topic

    usage = await docs_topic("usage")
    match = re.search(r"gflow://docs/usage/([a-z0-9-]+)", usage)
    assert match is not None, "truncated usage page should name section URIs"
    section_slug = match.group(1)

    items = list(await mcp_server.read_resource(f"gflow://docs/usage/{section_slug}"))
    assert items[0].content.startswith("## ")

    with pytest.raises(ResourceNotFoundError):
        await mcp_server.read_resource("gflow://docs/usage/nonexistent-section-xyz")


def test_doc_section_parser_tracks_tilde_fences_and_longer_closers() -> None:
    from gflow_cli.mcp.resources import _iter_doc_sections

    sections = _iter_doc_sections(
        "## First\n~~~md\n## not-a-section\n~~~~\n## Second\nvisible\n"
    )

    assert [section[1] for section in sections] == ["First", "Second"]
    assert "## not-a-section" in sections[0][2]


def test_cap_doc_footer_lists_only_the_sections_that_were_cut() -> None:
    from gflow_cli.mcp.resources import _DOC_CAP_BYTES, _cap_doc

    kept = "".join(f"## Kept_{i}\n{'k' * 1000}\n" for i in range(10))
    cut = "".join(f"## Cut_{i}\n{'c' * 1000}\n" for i in range(100))
    capped = _cap_doc(kept + cut, "synthetic")

    assert len(capped.encode("utf-8")) <= _DOC_CAP_BYTES
    footer = capped[capped.rindex("[truncated at 64 KB.") :]
    assert "Kept_" not in footer
    first_missing = next(i for i in range(100) if f"## Cut_{i}\n" not in capped)
    assert f"Cut_{first_missing}," in footer
    assert f"Cut_{first_missing - 1}," not in footer
    # More sections were cut than the footer names: it says how many it left out.
    omitted = 100 - first_missing
    assert footer.rstrip().endswith("in a terminal if an omitted section is needed.]")
    assert f"and {omitted - 25} more." in footer


def test_cap_doc_footer_includes_a_section_split_by_the_cut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.mcp import resources

    monkeypatch.setattr(resources, "_DOC_CAP_BYTES", 4096)
    text = "## Split section\n" + "body content\n" * 5000 + "## Later section\nbody\n"
    capped = resources._cap_doc(text, "synthetic")
    footer = capped[capped.rindex("[truncated at 64 KB.") :]

    assert "## Split section" in capped[: capped.rindex("[truncated at 64 KB.")]
    assert "Split section" in footer
    assert "gflow://docs/synthetic/split-section" in footer


def test_cap_doc_closes_the_fence_left_open_after_the_recut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shorter re-cut can end inside an earlier, longer fence than the first cut did."""
    from gflow_cli.mcp import resources

    cap = 4096
    monkeypatch.setattr(resources, "_DOC_CAP_BYTES", cap)
    for n in range(2100):
        doc = "````md\n" + "a\n" * n + "````\n```\n" + "b\n" * 3000 + "```\n"
        capped = resources._cap_doc(doc, "synthetic")  # pyright: ignore[reportPrivateUsage]
        assert len(capped.encode("utf-8")) <= cap, n
        body = capped[: capped.rindex("[truncated at 64 KB.")]
        assert resources._unclosed_fence(body) == "", n  # pyright: ignore[reportPrivateUsage]


def test_docs_catalog_topics_caches_per_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli import docs_catalog

    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "ALPHA.md").write_text("# Alpha\n\nSummary line.\n", encoding="utf-8")

    scans = 0
    real_iterdir = Path.iterdir

    def counting_iterdir(self: Path):  # type: ignore[no-untyped-def]
        nonlocal scans
        if self == docs_dir:
            scans += 1
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", counting_iterdir)
    monkeypatch.setattr(docs_catalog, "_docs_dir", lambda: docs_dir)
    docs_catalog.clear_cache()

    first = docs_catalog.topics()
    first.clear()
    second = docs_catalog.topics()
    third = docs_catalog.topics()
    assert scans == 1
    assert [t.slug for t in second] == ["alpha"]
    assert [t.slug for t in third] == ["alpha"]

    docs_catalog.clear_cache()
    docs_catalog.topics()
    assert scans == 2


def test_mcp_instructions_populated_at_boot_with_confirmation_rule(mcp_server: Any) -> None:
    from gflow_cli.mcp import server as server_mod

    fresh = server_mod.GflowMCPServer(name="probe", version="0.0.0")
    assert fresh.instructions is None

    saved = server_mod.server._lowlevel_server.instructions
    try:
        server_mod._sync_instructions()
        instructions = mcp_server.instructions
        assert instructions is not None
        assert len(instructions) <= 22_000
        init_opts = mcp_server._lowlevel_server.create_initialization_options()
        assert init_opts.instructions == instructions
        assert "confirm" in instructions.lower()
        for marker in ("gflow://docs/", "next_action", "charged", "max_credits"):
            assert marker in instructions
    finally:
        server_mod.server._lowlevel_server.instructions = saved


def test_mcp_instructions_and_overview_match_registered_tool_names(
    mcp_server: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.mcp import server as server_mod

    monkeypatch.delenv("GFLOW_MCP_NO_SPEND", raising=False)
    server_mod._register_surfaces()
    mgr = server_mod.server._tool_manager
    registered_all = {t.name for t in mgr.list_tools()}

    overview_text = (_REPO_DOCS / "OVERVIEW.md").read_text(encoding="utf-8")
    overview_tools = set(re.findall(r"`(gflow_[a-z0-9_]+)`", overview_text))
    assert overview_tools <= registered_all, (
        f"docs/OVERVIEW.md mentions unknown MCP tools: {sorted(overview_tools - registered_all)}"
    )

    saved_tools = {n: mgr.get_tool(n) for n in server_mod._SPEND_TOOLS}
    saved_instructions = server_mod.server._lowlevel_server.instructions
    try:
        monkeypatch.setenv("GFLOW_MCP_NO_SPEND", "1")
        server_mod._apply_no_spend_policy()
        no_spend_text = server_mod.server.instructions or ""
        assert "NO-SPEND" in no_spend_text
        assert "NOT registered" in no_spend_text

        surfaces_section = no_spend_text.split("## Available Surfaces", 1)[1].split("## ", 1)[0]
        listed_no_spend = set(re.findall(r"`(gflow_[a-z0-9_]+)`", surfaces_section))
        registered_no_spend = {t.name for t in mgr.list_tools()}
        assert listed_no_spend == registered_no_spend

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
    assert "confirm" in fallback.lower()
