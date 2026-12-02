# SPDX-License-Identifier: MIT
"""MCP resources — static and dynamic documentation endpoints.

Resources provide read-only reference material that AI agents can
consult before making tool calls. This prevents hallucinated CLI
scripting and guides agents toward the proper tool-based interface.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import structlog
from mcp.server.mcpserver.exceptions import ResourceNotFoundError

from gflow_cli import docs_catalog
from gflow_cli.errors import ConfigurationError
from gflow_cli.mcp.server import server

log = structlog.get_logger()

# ---------------------------------------------------------------------------
# Static resources
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parents[3]  # src/gflow_cli/mcp → repo root


@server.resource(
    uri="gflow://docs/mcp-guide",
    name="MCP Agent Guide",
    description=(
        "Instructions for AI agents on how to use gflow-cli tools. "
        "Read this BEFORE making any tool calls."
    ),
)
async def mcp_guide() -> str:
    """Return the MCP agent guide.

    Truth rule (#495, extended by the wave's post-merge review): the guide may
    only name tools that are actually registered — so under no-spend mode the
    generate-tool sections are replaced by an explanation instead of steering
    agents into unknown-tool protocol errors.
    """
    from gflow_cli.mcp.server import no_spend_active

    if no_spend_active():
        return """\
# gflow-cli MCP Agent Guide (no-spend mode)

This server runs in NO-SPEND mode: the credit-spending tools
(`gflow_generate_image`, `gflow_generate_video`, `gflow_upscale_video`,
`gflow_extend_video`, `gflow_edit_video`) are NOT registered and any
call to them fails as an unknown tool. Do not attempt generation or paid upscaling; tell the
user to restart the server without --no-spend / GFLOW_MCP_NO_SPEND to enable
it.

Available tools:

### gflow_auth_status
Credit-free, non-interactive Flow session probe.

### gflow_list_projects
Browse the local project catalog.

### gflow_list_tools
List available gflow prompt tools (name, title, description, category).

### gflow_list_models
List the models `model` accepts, with aliases, reference caps, durations and `retires_on`
(the date Flow retires a video model, or null). Prefer a model whose `retires_on` is null.

## Important Rules
1. **Use tools, not shell commands.** Do NOT run `gflow ...` via the terminal.
2. **Generation is disabled here by operator choice.** Do not work around it.
"""
    return """\
# gflow-cli MCP Agent Guide

You have access to the following tools for generating media via Google Flow:

## Available Tools

### gflow_generate_image
Generate images using Google Flow's image models.
- **Models:** nano2 (Nano Banana 2.1, fastest; `nano2.1` also accepted), nano2-lite
  (Nano Banana 2 Lite), nano-pro (Nano Banana Pro), image4 (Imagen 4, no longer in
  Flow's menu)
- **Aspects:** 1:1, 9:16, 16:9, 4:3, 3:4
- **Count:** 1-4 images per call

### gflow_generate_video
Generate videos using Google's Veo model.
- **Modes:** t2v (text-to-video), i2v (image-to-video), r2v (reference-to-video)
- **Aspects:** 9:16 (portrait), 16:9 (landscape)
- **Note:** i2v requires `initial_frame`; r2v requires `reference_images` or `reference_entities`

### gflow_extend_video
Continue an existing video (local video file or Flow clip UUID) by one segment on `flow.google.com`.
- **Duration:** optional `3-10` seconds (omitted: Flow's current setting is kept;
  the result reports the length sent)
- **References:** optional `0-3` `reference_images`
- **Credit cap:** `max_credits` checks Flow's pre-submit quote before submitting

### gflow_edit_video
Edit a local video file or existing Flow clip media UUID using a text prompt on
`flow.google.com` (Omni models only, single-clip output). Up to 5 `reference_images` with a
local file; with a media UUID they are refused (exit 11, not ported yet).

### gflow_auth_status
Credit-free, non-interactive Flow session probe — call it before a generate
tool to fail fast on expired auth. Its `wire` field says whether credit reads
work without a browser (`accepted`) or why not. Login itself is CLI-only.

### gflow_list_projects
Browse the local project catalog.

### gflow_list_tools
List available gflow prompt tools (name, title, description, category).

### gflow_list_models
List the models `model` accepts, with aliases, reference caps, durations and `retires_on`
(the date Flow retires a video model, or null). Prefer a model whose `retires_on` is null.

## Important Rules
1. **Use tools, not shell commands.** Do NOT run `gflow image t2i ...` via the terminal.
2. **One generation at a time.** The rate limiter allows bursts of 8 but throttles sustained use.
3. **Check auth first.** If a tool returns an auth error, advise the user to
   run `gflow auth login --browser chrome`.
4. **Credits cost money.** Always confirm with the user before generating,
   especially video (20 credits each).
"""


# #501: KNOWN_ISSUES.md is ~70 KB and grows every release — an unbounded
# read_text() injected all of it into the agent's context on every fetch.
# The default read is a small index; one templated fetch serves a section.

_SECTION_CAP_BYTES = 16 * 1024


def _slugify(title: str) -> str:
    return re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9]+", "-", title.lower())).strip("-")


def _iter_issue_sections(text: str) -> list[tuple[str, str, str]]:
    """Return (slug, title, body) for every ``### `` heading in the doc."""
    sections: list[tuple[str, str, str]] = []
    parts = re.split(r"^### (.+)$", text, flags=re.MULTILINE)
    # parts = [preamble, title1, body1, title2, body2, ...]
    for i in range(1, len(parts) - 1, 2):
        title = parts[i].strip()
        sections.append((_slugify(title), title, parts[i + 1]))
    return sections


def _build_known_issues_index(text: str) -> str:
    lines = [
        "# Known issues — index",
        "",
        "Full text of one issue: read `gflow://docs/known-issues/<slug>`.",
        "",
    ]
    for slug, title, body in _iter_issue_sections(text):
        status = ""
        # Match both '**Status:** Open' and the Conventions legend's
        # '**Status: Open**' colon-inside style (post-merge review).
        match = re.search(r"\*\*Status:\s*(.+)", body)
        if match:
            status = " — " + re.sub(r"[*\[\]]", "", match.group(1)).split("(")[0].strip()[:80]
        lines.append(f"- `{slug}` — {title}{status}")
    return "\n".join(lines)


def _extract_known_issue_section(text: str, slug: str) -> str | None:
    for section_slug, title, body in _iter_issue_sections(text):
        if section_slug == slug:
            return f"### {title}\n{body.rstrip()}\n"
    return None


def _cap_section(text: str) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= _SECTION_CAP_BYTES:
        return text
    return (
        encoded[:_SECTION_CAP_BYTES].decode("utf-8", errors="ignore")
        + "\n\n[truncated at 16 KB — read KNOWN_ISSUES.md in the repo for the rest]"
    )


def _known_issues_text() -> str | None:
    path = _REPO_ROOT / "KNOWN_ISSUES.md"
    return path.read_text(encoding="utf-8") if path.exists() else None


@server.resource(
    uri="gflow://docs/known-issues",
    name="Known Issues",
    description=(
        "Index of current known issues (titles + status). Read "
        "gflow://docs/known-issues/{slug} for one issue's full text."
    ),
)
async def known_issues() -> str:
    """Return a bounded index of KNOWN_ISSUES.md (#501)."""
    text = _known_issues_text()
    if text is None:
        return "KNOWN_ISSUES.md not found."
    return _build_known_issues_index(text)


@server.resource(
    uri="gflow://docs/known-issues/{slug}",
    name="Known Issue Section",
    description="Full text of a single known issue, by slug from the index.",
)
async def known_issues_section(slug: str) -> str:
    """Return one issue's full text, capped at 16 KB (#501)."""
    text = _known_issues_text()
    if text is None:
        return "KNOWN_ISSUES.md not found."
    section = _extract_known_issue_section(text, slug)
    if section is None:
        # Cap the echoed slug: reflecting arbitrary client input back as
        # trusted resource content would reopen the unbounded-injection path
        # this resource exists to close (post-merge review of #501).
        return (
            f"Unknown section slug {slug[:100]!r}. Read gflow://docs/known-issues "
            "for the index of valid slugs."
        )
    return _cap_section(section)


@server.resource(
    uri="capabilities://self",
    name="Capabilities",
    description=(
        "What gflow can drive, as yes/no/partial/unknown per capability, with notes for "
        "partial. Same document as `gflow capabilities --json`, except on a no-spend "
        "server, where generation is no. Makes no call to Flow."
    ),
    mime_type="application/json",
)
async def capabilities_self() -> str:
    """The MCP twin of ``gflow capabilities --json`` (#1197)."""
    from gflow_cli import json_output
    from gflow_cli.cli_capabilities import current_capabilities
    from gflow_cli.mcp.server import no_spend_active

    return json_output.dumps(current_capabilities(no_spend=no_spend_active()))


@server.resource(
    uri="gflow://db/schema",
    name="Database Schema",
    description="SQLite database schema for gflow.db — operations catalog.",
)
async def db_schema() -> str:
    """Return the initial migration SQL as a schema reference."""
    migration_path = _REPO_ROOT / "src" / "gflow_cli" / "data" / "migrations" / "0001_initial.sql"
    if migration_path.exists():
        return migration_path.read_text(encoding="utf-8")
    return "Migration file not found."


_DOC_CAP_BYTES = 64 * 1024
_MAX_HEADINGS_IN_FOOTER = 25
_HEADINGS_CAP_BYTES = 1024

#: Bundled documentation slugs exposed over MCP (#1604): published user/operator/agent
#: guides only (matches ``website/docs/`` mirrors, excluding dated
#: ``live-verification-*`` logs and unpublished maintainer notes).
MCP_DOC_SLUGS: frozenset[str] = frozenset(
    {
        "account-safety",
        "architecture",
        "authentication",
        "browser-modes",
        "capabilities",
        "character",
        "configuration",
        "data-layer",
        "debugging",
        "development",
        "e2e-testing",
        "errors",
        "external-storage",
        "film-image-recipe",
        "instructions",
        "mcp",
        "media-library",
        "movie",
        "overview",
        "prompt-expansion",
        "security",
        "sponsors",
        "telemetry",
        "tools",
        "usage",
        "user-guide",
    }
)


def _utf8_line_prefix(encoded: bytes, budget: int) -> str:
    """Return a UTF-8 prefix of at most *budget* bytes trimmed to a clean newline boundary."""
    prefix = encoded[: max(0, budget)].decode("utf-8", errors="ignore")
    last_nl = prefix.rfind("\n")
    return prefix[:last_nl] if last_nl > 0 else prefix


def _unclosed_fence(text: str) -> str:
    """Return the unclosed Markdown code fence if text ends mid-block, else an empty string."""
    fence = ""
    for line in text.splitlines():
        stripped = line.lstrip()
        if not fence:
            if stripped.startswith((chr(96) * 3, "~~~")):
                marker = stripped[0]
                length = len(stripped) - len(stripped.lstrip(marker))
                fence = marker * length
        else:
            marker = fence[0]
            length = len(stripped) - len(stripped.lstrip(marker))
            if length >= len(fence) and not stripped[length:].strip():
                fence = ""
    return fence


def _slugify_heading(heading: str) -> str:
    """Return a URL-safe lowercase slug for a Markdown section heading."""
    return re.sub(r"[^a-z0-9]+", "-", heading.strip().lower()).strip("-") or "section"


def _iter_doc_sections(text: str) -> list[tuple[str, str, str, int, int]]:
    """Return each section with its slug, heading, body, and source offsets."""
    sections: list[tuple[str, str, str, int, int]] = []
    seen_slugs: dict[str, int] = {}
    current_heading: str | None = None
    current_lines: list[str] = []
    current_start: int | None = None
    fence = ""

    def _flush(end: int) -> None:
        if current_heading is None or current_start is None:
            return
        base = _slugify_heading(current_heading)
        count = seen_slugs.get(base, 0) + 1
        seen_slugs[base] = count
        slug = base if count == 1 else f"{base}-{count}"
        sections.append(
            (slug, current_heading, "\n".join(current_lines).rstrip() + "\n", current_start, end)
        )

    offset = 0
    for raw_line in text.splitlines(keepends=True):
        line_start = offset
        offset += len(raw_line)
        line = raw_line.rstrip("\r\n")
        stripped = line.lstrip()
        if not fence:
            if stripped.startswith((chr(96) * 3, "~~~")):
                marker = stripped[0]
                length = len(stripped) - len(stripped.lstrip(marker))
                fence = marker * length
            elif line.startswith("## "):
                _flush(line_start)
                current_heading = line[3:].strip()
                current_lines = [line]
                current_start = line_start
                continue
        else:
            marker = fence[0]
            length = len(stripped) - len(stripped.lstrip(marker))
            if length >= len(fence) and not stripped[length:].strip():
                fence = ""
        if current_heading is not None:
            current_lines.append(line)
    _flush(len(text))
    return sections

def _truncation_footer(slug: str, omitted_sections: list[tuple[str, str]]) -> str:
    shown = omitted_sections[:_MAX_HEADINGS_IN_FOOTER]
    joined = ", ".join(title.strip() for _s_slug, title in shown)
    if len(joined.encode("utf-8")) > _HEADINGS_CAP_BYTES:
        joined = (
            joined.encode("utf-8")[: _HEADINGS_CAP_BYTES - 4].decode("utf-8", errors="ignore")
            + " ..."
        )
    if (more := len(omitted_sections) - len(shown)) > 0:
        joined += f", and {more} more"
    first_uri = (
        f" (e.g. `gflow://docs/{slug}/{omitted_sections[0][0]}`)" if omitted_sections else ""
    )
    section_hint = (
        f" Sections not included: {joined}. Read via `gflow://docs/{slug}/<section>`{first_uri}."
        if joined
        else ""
    )
    return (
        f"[truncated at 64 KB.{section_hint} "
        f"Ask the operator to run `gflow docs --search <term>` or `gflow docs {slug}` "
        "in a terminal if an omitted section is needed.]"
    )


def _cap_doc(text: str, slug: str) -> str:
    """Bound oversized documentation pages (body + footer) to 64 KB (#1604)."""
    encoded = text.encode("utf-8")
    if len(encoded) <= _DOC_CAP_BYTES:
        return text
    # The footer names the sections after the cut, so reserve its largest possible size first.
    largest_footer = _truncation_footer(
        slug, [("x" * _HEADINGS_CAP_BYTES, "x" * _HEADINGS_CAP_BYTES)] * 10**6
    )
    budget = _DOC_CAP_BYTES - len(largest_footer.encode("utf-8")) - 2
    prefix = _utf8_line_prefix(encoded, budget)
    closing = ""
    if fence := _unclosed_fence(prefix):
        prefix = _utf8_line_prefix(encoded, budget - len(fence) - 1)
        # Close the fence this shorter cut leaves open (the same one, or none).
        if fence := _unclosed_fence(prefix):
            closing = f"\n{fence}"
    cut_pos = len(prefix)
    omitted = [
        (s_slug, title)
        for s_slug, title, _body, section_start, section_end in _iter_doc_sections(text)
        if text[max(cut_pos, section_start) : section_end].strip()
    ]
    return f"{prefix}{closing}\n\n{_truncation_footer(slug, omitted)}"


def _resolve_mcp_doc(topic: str) -> Any:
    """Resolve *topic* to a published docs_catalog entry or raise ResourceNotFoundError."""
    bounded = topic[:100]
    try:
        entry = docs_catalog.resolve(topic)
    except ConfigurationError as exc:
        available = [t.slug for t in docs_catalog.topics() if t.slug in MCP_DOC_SLUGS]
        key = bounded.strip().lower().removesuffix(".md").replace("_", "-")
        near = docs_catalog.closest_matches(key, available)
        hint = f" Did you mean {', '.join(near)}?" if near else ""
        raise ResourceNotFoundError(
            f"Unknown documentation topic {bounded!r}.{hint} Read gflow://docs for the topic index."
        ) from exc
    if entry.slug not in MCP_DOC_SLUGS:
        raise ResourceNotFoundError(
            f"Unknown documentation topic {bounded!r}. Read gflow://docs for the topic index."
        )
    return entry


@server.resource(
    uri="gflow://docs",
    name="Documentation Index",
    description=(
        "Bounded index of bundled gflow documentation topics. Read "
        "gflow://docs/{topic} for one topic's content, or gflow://docs/{topic}/{section} "
        "for a single section."
    ),
)
async def docs_index() -> str:
    """Return a compact index of published documentation topics (#1604)."""
    regular = [t for t in docs_catalog.topics() if t.slug in MCP_DOC_SLUGS]
    if not regular:
        return "No bundled documentation topics are available in this installation."
    lines = [
        "# gflow documentation — topic index",
        "",
        "Read one topic: `gflow://docs/{topic}` (e.g. `gflow://docs/overview`, `gflow://docs/errors`).",
        "Read one section of a large topic: `gflow://docs/{topic}/{section}`.",
        "",
    ]
    for topic in regular:
        desc = topic.summary or topic.title
        lines.append(f"- `{topic.slug}` — {desc}")
    return "\n".join(lines)


@server.resource(
    uri="gflow://docs/{topic}",
    name="Documentation Topic",
    description="Markdown content of one bundled gflow documentation topic, capped at 64 KB.",
)
async def docs_topic(topic: str) -> str:
    """Return one published documentation topic by slug or filename, capped at 64 KB (#1604)."""
    entry = _resolve_mcp_doc(topic)
    return _cap_doc(docs_catalog.read(entry), entry.slug)


@server.resource(
    uri="gflow://docs/{topic}/{section}",
    name="Documentation Section",
    description=(
        "Markdown content of one ## section within a bundled gflow documentation topic, "
        "by heading slug, capped at 64 KB."
    ),
)
async def docs_section(topic: str, section: str) -> str:
    """Return one ``##`` section of a published documentation topic by heading slug (#1685)."""
    entry = _resolve_mcp_doc(topic)
    text = docs_catalog.read(entry)
    sections = _iter_doc_sections(text)
    target = _slugify_heading(section[:100])
    for s_slug, _title, body, _start, _end in sections:
        if s_slug == target:
            return _cap_doc(body, entry.slug)
    available = [s_slug for s_slug, _title, _body, _start, _end in sections]
    near = docs_catalog.closest_matches(target, available)
    hint = f" Did you mean {', '.join(near)}?" if near else ""
    raise ResourceNotFoundError(
        f"Unknown section {section[:100]!r} in topic {entry.slug!r}.{hint} "
        f"Read gflow://docs/{entry.slug} for available sections."
    )
