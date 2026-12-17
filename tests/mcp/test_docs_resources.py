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
    assert "gflow://docs/usage/exit-codes" in content
    assert "gflow://docs/usage/gflow-cancel" in content
    assert "gflow://docs/usage/json-output-json" in content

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


def test_cap_doc_footer_lists_only_the_sections_that_were_cut() -> None:
    from gflow_cli.mcp.resources import _DOC_CAP_BYTES, _MAX_HEADINGS_IN_FOOTER, _cap_doc

    kept = "".join(f"## Kept_{i}\n{'k' * 1000}\n" for i in range(10))
    cut = "".join(f"## Cut_{i}\n{'c' * 1000}\n" for i in range(120))
    capped = _cap_doc(kept + cut, "synthetic")

    assert len(capped.encode("utf-8")) <= _DOC_CAP_BYTES
    footer = capped[capped.rindex("[truncated at 64 KB.") :]
    assert "kept-" not in footer
    first_missing = next(i for i in range(120) if f"## Cut_{i}\n" not in capped)
    assert f"Current section continues at gflow://docs/synthetic/cut-{first_missing - 1}." in footer
    assert f"gflow://docs/synthetic/cut-{first_missing - 2}" not in footer
    assert f"Read omitted sections: gflow://docs/synthetic/cut-{first_missing}," in footer
    # More sections were cut than the footer names: it packs whole URIs and reports overflow.
    omitted = 120 - first_missing
    listed_omitted = re.findall(
        r"gflow://docs/synthetic/cut-\d+", footer.split("Read omitted sections:", 1)[1]
    )
    assert 0 < len(listed_omitted) <= _MAX_HEADINGS_IN_FOOTER
    assert f"and {omitted - len(listed_omitted)} more." in footer
    assert footer.rstrip().endswith("in a terminal.]")


@pytest.mark.asyncio
async def test_docs_topic_section_reads_omitted_sections_from_large_docs(
    mcp_server: Any,
) -> None:
    from gflow_cli.mcp.resources import _DOC_CAP_BYTES, docs_topic_section

    for topic, expected_slugs in (
        (
            "mcp",
            (
                "4-setup-instructions",
                "5-security-anti-bot-mitigations",
                "6-troubleshooting-a-failed-tool-call",
            ),
        ),
        (
            "usage",
            (
                "gflow-cancel",
                "json-output-json",
                "exit-codes",
            ),
        ),
    ):
        page_items = list(await mcp_server.read_resource(f"gflow://docs/{topic}"))
        page = page_items[0].content
        footer = page[page.rindex("[truncated at 64 KB.") :]
        footer_uris = re.findall(rf"gflow://docs/{topic}/[a-z0-9-]+", footer)
        assert footer_uris, f"expected section URIs in truncated {topic} footer"
        for slug in expected_slugs:
            assert f"gflow://docs/{topic}/{slug}" in footer_uris

        for uri in footer_uris:
            sec_items = list(await mcp_server.read_resource(uri))
            sec_text = sec_items[0].content
            assert sec_text.startswith("## "), uri
            assert len(sec_text.encode("utf-8")) <= _DOC_CAP_BYTES, uri

    # Filename topic alias and case-insensitive section lookup match canonical reads.
    canonical = await docs_topic_section("usage", "exit-codes")
    by_filename = await docs_topic_section("USAGE.md", "EXIT-CODES")
    assert by_filename == canonical
    assert "Exit codes" in canonical


@pytest.mark.asyncio
async def test_docs_topic_section_does_not_intercept_known_issues(mcp_server: Any) -> None:
    from gflow_cli.mcp.resources import _iter_issue_sections, _known_issues_text

    ki_text = _known_issues_text()
    assert ki_text is not None
    slug = _iter_issue_sections(ki_text)[0][0]
    known_item = list(await mcp_server.read_resource(f"gflow://docs/known-issues/{slug}"))
    assert known_item[0].content.startswith("### ")

    unknown_known = list(await mcp_server.read_resource("gflow://docs/known-issues/no-such-issue"))
    assert "Unknown section slug" in unknown_known[0].content


@pytest.mark.asyncio
async def test_docs_topic_section_errors_and_security(
    mcp_server: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli import docs_catalog
    from gflow_cli.mcp.resources import docs_topic_section

    for bad_topic in ("nonexistent", "reference-strategies", "../../../../etc/passwd"):
        with pytest.raises(ResourceNotFoundError):
            await docs_topic_section(bad_topic, "exit-codes")

    with pytest.raises(ResourceNotFoundError) as typo_exc:
        await mcp_server.read_resource("gflow://docs/usage/exit-codez")
    assert "exit-codes" in str(typo_exc.value)
    assert "Available sections:" in str(typo_exc.value)
    # usage has more sections than the list holds; the error must say where the rest are.
    assert "more" in str(typo_exc.value)
    assert "run `gflow docs usage` for the whole page" in str(typo_exc.value)

    # A heading title resolves like its slug, rather than only earning a "Did you mean" hint.
    assert (await docs_topic_section("usage", "Exit Codes")).startswith("## Exit codes")

    for bad_section in ("../../../../etc/passwd", "..", ""):
        with pytest.raises(ResourceNotFoundError):
            await docs_topic_section("usage", bad_section)

    with pytest.raises(ResourceNotFoundError) as long_exc:
        await docs_topic_section("usage", "z" * 500)
    assert "z" * 101 not in str(long_exc.value)

    # Topic with no ## sections returns a clean not-found error pointing to the page itself.
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    (docs_dir / "OVERVIEW.md").write_text("# Overview\n\nJust a single intro.\n", encoding="utf-8")
    long_title = "word " * 30  # slug of about 150 characters, longer than the error-display bound
    (docs_dir / "USAGE.md").write_text(f"# Usage\n\n## {long_title}\n\nbody\n", encoding="utf-8")
    monkeypatch.setattr(docs_catalog, "_docs_dir", lambda: docs_dir)
    docs_catalog.clear_cache()
    try:
        long_slug = "-".join(["word"] * 30)
        assert (await docs_topic_section("usage", long_slug)).startswith("## word")
        with pytest.raises(ResourceNotFoundError) as no_sec_exc:
            await docs_topic_section("overview", "anything")
        assert "has no `##` sections" in str(no_sec_exc.value)
        assert "gflow://docs/overview" in str(no_sec_exc.value)
    finally:
        docs_catalog.clear_cache()


def test_parse_doc_sections_ignores_fences_and_disambiguates_duplicates() -> None:
    from gflow_cli.mcp.resources import (
        _DOC_CAP_BYTES,
        _cap_doc,
        _cap_doc_section,
        _parse_doc_sections,
        _unclosed_fence,
    )

    doc = (
        "# Sample\n\n"
        "## ***\n\n"
        "Preamble heading without slug.\n\n"
        "## Intro\n\n"
        "```markdown\n"
        "## Not a real heading\n"
        "```\n\n"
        "~~~\n"
        "## Also inside tilde fence\n"
        "~~~\n\n"
        "## ---\n\n"
        "Skipped empty slug heading.\n\n"
        "## Examples\n\nFirst example body.\n\n"
        "## Examples\n\nSecond example body.\n"
    )
    sections = _parse_doc_sections(doc)
    assert [s.slug for s in sections] == ["intro", "examples", "examples-2"]
    assert "Preamble heading without slug." not in doc[sections[0].start : sections[0].end]
    assert "Skipped empty slug heading." in doc[sections[0].start : sections[0].end]
    assert "First example body." in doc[sections[1].start : sections[1].end]
    assert "Second example body." in doc[sections[2].start : sections[2].end]

    # Unsluggable heading after the 64 KB cut stays reachable via the preceding section.
    unsluggable_after_cut = (
        "## Real First\n\n"
        + ("a\n" * 35_000)
        + "## ---\n\nBody under unsluggable heading.\n\n"
        + "## Real Second\n\nsecond body\n"
    )
    unsluggable_sections = _parse_doc_sections(unsluggable_after_cut)
    assert [s.slug for s in unsluggable_sections] == ["real-first", "real-second"]
    first_slice = unsluggable_after_cut[unsluggable_sections[0].start : unsluggable_sections[0].end]
    assert "Body under unsluggable heading." in first_slice
    capped_unsluggable = _cap_doc(unsluggable_after_cut, "synthetic")
    unsluggable_footer = capped_unsluggable[capped_unsluggable.rindex("[truncated at 64 KB.") :]
    assert "Current section continues at gflow://docs/synthetic/real-first." in unsluggable_footer
    assert "gflow://docs/synthetic/real-second" in unsluggable_footer

    # Single section exceeding 64 KB is fence-safe capped.
    huge_section = "## Big\n\n```json\n" + ('{"a": 1}\n' * 10_000) + "```\n"
    capped_sec = _cap_doc_section(huge_section, "synthetic")
    assert len(capped_sec.encode("utf-8")) <= _DOC_CAP_BYTES
    assert _unclosed_fence(capped_sec) == ""
    assert "[truncated at 64 KB." in capped_sec

    # Fenced ## headings past the 64 KB cut are never leaked into the truncation footer.
    fenced_after_cut = (
        "## Real First\n\n"
        + ("a\n" * 35_000)
        + "```md\n## Fake Inside Fence\n```\n"
        + "## Real Second\n\nbody\n"
    )
    capped_doc = _cap_doc(fenced_after_cut, "synthetic")
    footer = capped_doc[capped_doc.rindex("[truncated at 64 KB.") :]
    assert "fake-inside-fence" not in footer
    assert "gflow://docs/synthetic/real-second" in footer


def test_fence_indentation_and_oversized_slug_cap_bounds() -> None:
    from gflow_cli.mcp.resources import (
        _DOC_CAP_BYTES,
        _cap_doc,
        _cap_doc_section,
        _parse_doc_sections,
        _unclosed_fence,
    )

    # Four-space-indented fence markers are indented code, not CommonMark fences.
    indented_non_opener = "## A\n\n    ```\n\n## B\nbody\n"
    assert [s.slug for s in _parse_doc_sections(indented_non_opener)] == ["a", "b"]

    indented_non_closer = (
        "## Real\n```md\n    ```\n## Fake Inside Real Fence\nstill code\n```\n## After\nbody\n"
    )
    assert [s.slug for s in _parse_doc_sections(indented_non_closer)] == ["real", "after"]

    large_indented_non_closer = (
        "## Real\n\n"
        + ("a\n" * 35_000)
        + "```md\n    ```\n## Fake Inside Real Fence\nstill code\n```\n## After\nbody\n"
    )
    capped_large = _cap_doc(large_indented_non_closer, "synthetic")
    footer = capped_large[capped_large.rindex("[truncated at 64 KB.") :]
    assert "fake-inside-real-fence" not in footer
    assert "gflow://docs/synthetic/after" in footer

    # Adversarial oversized ASCII and multibyte slugs never push capped output past 64 KB.
    big_body = "## A\n" + ("x\n" * 40_000)
    for huge_slug in ("z" * 70_000, "界" * 22_000):
        capped_page = _cap_doc(big_body, huge_slug)
        assert len(capped_page.encode("utf-8")) <= _DOC_CAP_BYTES
        assert _unclosed_fence(capped_page) == ""
        assert "[truncated at 64 KB." in capped_page

        capped_sec = _cap_doc_section(big_body, huge_slug)
        assert len(capped_sec.encode("utf-8")) <= _DOC_CAP_BYTES
        assert _unclosed_fence(capped_sec) == ""
        assert "[truncated at 64 KB." in capped_sec


def test_cap_doc_closes_the_fence_left_open_after_the_recut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shorter re-cut can end inside an earlier, longer fence than the first cut did."""
    from gflow_cli.mcp import resources

    cap = 4096
    monkeypatch.setattr(resources, "_DOC_CAP_BYTES", cap)
    reserve = len(resources._truncation_footer("synthetic", []).encode("utf-8"))  # pyright: ignore[reportPrivateUsage]
    budget = cap - reserve - 2
    boundary = (budget - len("````md\n````\n")) // 2
    transitions: set[tuple[str, str]] = set()
    tail = "b\n" * 100  # enough after the second fence so every sample exceeds `cap`
    for n in range(max(0, boundary - 12), boundary + 12):
        doc = "````md\n" + "a\n" * n + "````\n```\n" + tail + "```\n"
        encoded = doc.encode("utf-8")
        first_fence = resources._unclosed_fence(resources._utf8_line_prefix(encoded, budget))  # pyright: ignore[reportPrivateUsage]
        recut_fence = (
            resources._unclosed_fence(  # pyright: ignore[reportPrivateUsage]
                resources._utf8_line_prefix(encoded, budget - len(first_fence) - 1)  # pyright: ignore[reportPrivateUsage]
            )
            if first_fence
            else ""
        )
        transitions.add((first_fence, recut_fence))
        capped = resources._cap_doc(doc, "synthetic")  # pyright: ignore[reportPrivateUsage]
        assert len(capped.encode("utf-8")) <= cap, n
        body = capped[: capped.rindex("[truncated at 64 KB.")]
        assert resources._unclosed_fence(body) == "", n  # pyright: ignore[reportPrivateUsage]
    assert {("```", "```"), ("```", ""), ("", ""), ("````", "````")} <= transitions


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
        for brief in (surfaces_section, overview_text):
            assert "refuses `4k` before opening a browser" in brief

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


@pytest.mark.asyncio
async def test_real_truncated_pages_name_every_cut_section(mcp_server: Any) -> None:
    # Every cut section of a real truncated page stays reachable only while its footer is not
    # itself clipped ("and N more"); this fails first when USAGE.md or MCP.md outgrows it.
    for slug in ("usage", "mcp"):
        text = (await mcp_server.read_resource(f"gflow://docs/{slug}"))[0].content
        footer = text[text.rfind("[truncated") :]
        assert " more" not in footer, f"{slug}: the truncation footer no longer lists every section"


def test_no_published_section_exceeds_the_resource_cap() -> None:
    # A `##` section over 64 KB would have no MCP path to its tail (#1685).
    from gflow_cli import docs_catalog
    from gflow_cli.mcp.resources import MCP_DOC_SLUGS, _parse_doc_sections

    for topic in docs_catalog.topics():
        if topic.slug not in MCP_DOC_SLUGS:
            continue
        text = docs_catalog.read(topic)
        for sec in _parse_doc_sections(text):
            size = len(text[sec.start : sec.end].encode("utf-8"))
            assert size < 65_536, f"{topic.slug}/{sec.slug} is {size} bytes"


def test_both_instruction_sets_name_the_consent_next_action() -> None:
    """#1496: every next_action an agent can receive is explained at initialization."""
    from gflow_cli.mcp.instructions import build_mcp_instructions

    for text in (build_mcp_instructions(), build_mcp_instructions(no_spend=True)):
        assert "`consent`" in text


def test_crlf_checkout_is_read_as_the_lf_that_ships(tmp_path: Any, monkeypatch: Any) -> None:
    # A CRLF working copy must not spend the 64 KB resource cap on carriage returns (#1983).
    from gflow_cli import docs_catalog

    (tmp_path / "USAGE.md").write_bytes(b"# Usage\r\n\r\n## Section\r\nbody\r\n")
    monkeypatch.setattr(docs_catalog, "_docs_dir", lambda: tmp_path)
    docs_catalog.clear_cache()
    try:
        text = docs_catalog.read(docs_catalog.resolve("usage"))
    finally:
        docs_catalog.clear_cache()
    assert text == "# Usage\n\n## Section\nbody\n"


def test_every_section_of_the_chinese_quickstart_can_be_read_over_mcp() -> None:
    from gflow_cli.mcp.resources import _parse_doc_sections

    text = (_REPO_DOCS / "QUICKSTART_ZH.md").read_text(encoding="utf-8")
    headings = len(re.findall(r"^## ", text, re.MULTILINE))
    assert len(_parse_doc_sections(text)) == headings


@pytest.mark.asyncio
async def test_crlf_doc_and_section_measure_64kb_cap_after_lf_normalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A CRLF file whose raw bytes exceed 64 KB while its LF bytes fit must not truncate
    # on either gflow://docs/{topic} or gflow://docs/{topic}/{section} (#1983).
    from gflow_cli import docs_catalog
    from gflow_cli.mcp.resources import _DOC_CAP_BYTES, docs_topic, docs_topic_section

    lf_config = "# Configuration\n\n## Settings\n" + ("a" * 31 + "\n") * 2000
    crlf_config = lf_config.replace("\n", "\r\n").encode("utf-8")
    assert len(lf_config.encode("utf-8")) <= _DOC_CAP_BYTES < len(crlf_config)

    alpha_lf = "## Alpha\n" + ("b" * 31 + "\n") * 2000
    alpha_crlf = alpha_lf.replace("\n", "\r\n").encode("utf-8")
    assert len(alpha_lf.encode("utf-8")) <= _DOC_CAP_BYTES < len(alpha_crlf)

    beta_lf = "## Beta\n\n```bash\n## Not a heading\n```\n" + ("c" * 39 + "\n") * 50
    lf_usage = f"# Usage\n\n{alpha_lf}\n{beta_lf}"
    assert len(lf_usage.encode("utf-8")) > _DOC_CAP_BYTES

    (tmp_path / "CONFIGURATION.md").write_bytes(crlf_config)
    (tmp_path / "USAGE.md").write_bytes(lf_usage.replace("\n", "\r\n").encode("utf-8"))
    monkeypatch.setattr(docs_catalog, "_docs_dir", lambda: tmp_path)
    docs_catalog.clear_cache()

    page = await docs_topic("configuration")
    assert page == lf_config
    assert "\r" not in page
    assert "[truncated at 64 KB." not in page

    truncated_usage = await docs_topic("usage")
    assert len(truncated_usage.encode("utf-8")) <= _DOC_CAP_BYTES
    assert "\r" not in truncated_usage
    assert "gflow://docs/usage/beta" in truncated_usage

    alpha = await docs_topic_section("usage", "alpha")
    assert alpha == alpha_lf
    assert "\r" not in alpha
    assert "[truncated at 64 KB." not in alpha

    beta = await docs_topic_section("usage", "beta")
    assert beta == beta_lf
    assert "\r" not in beta
