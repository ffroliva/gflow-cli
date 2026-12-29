# SPDX-License-Identifier: MIT
"""MCP resources — static and dynamic documentation endpoints.

Resources provide read-only reference material that AI agents can
consult before making tool calls. This prevents hallucinated CLI
scripting and guides agents toward the proper tool-based interface.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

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
(`gflow_generate_image`, `gflow_decompose_image_layers`, `gflow_generate_svg_layers`,
`gflow_generate_video`, `gflow_upscale_video`,
`gflow_extend_video`, `gflow_edit_video`, `gflow_movie_run`, `gflow_generate_audio`) are NOT
registered and any call to them fails as an unknown tool. Do not attempt generation (including
provider-billed sound generation) or paid upscaling; tell the
user to restart the server without --no-spend / GFLOW_MCP_NO_SPEND to enable
it.

Available tools:

### gflow_auth_status
Credit-free, non-interactive Flow session probe.

### gflow_list_projects
Browse the local project catalog.

### gflow_list_tools
List available gflow prompt tools (name, title, description, category, option keys,
styles and `requires_env`).

### gflow_list_models
List the models `model` accepts, with aliases, reference caps, durations, `retires_on`
(the date Flow retires a model, or null) and `provenance` (`live` from Flow's
`HTrJv` catalog / 24 h snapshot, or `static`). Pass `profile` / `refresh=true` to read
live dates (no browser, no spend). Prefer a model whose `retires_on` is null.

### gflow_upscale_image
Use `2k` within the image quota. No-spend mode refuses `4k` and `8k` before opening a browser.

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
  (Nano Banana 2 Lite), nano3 (Nano Banana 3); nano-pro only with `provider="gemini"`
- **Aspects:** 1:1, 9:16, 16:9, 4:3, 3:4, plus Flow's 9 aspect-dropdown ratios
  (8:1, 4:1, 21:9, 3:2, 5:4, 1:8, 1:4, 2:3, 4:5; UI-routed on `flow.google.com`)
- **Count:** 1-4 images per call

### gflow_decompose_image_layers
Split one image into full-canvas layers (Layer 0 background + transparent RGBA PNGs)
in a single `flow.google.com` call (`b7qELb`, paid Google AI plan, 0 Veo credits).

### gflow_generate_svg_layers
Generate a structured layered SVG (`<g>` groups, editable `<text>`, and RGBA PNG layers)
on `flow.google.com` (`NY6MHc`, up to 14 inputs, paid Google AI plan, 0 Veo credits).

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
`flow.google.com` (Omni models only). For a local file, accepts 0-5 `reference_images`
and `count` (1-4 variants in one submit); with an existing media UUID, `reference_images`
(exit 11) and `count > 1` (exit 36) are refused pre-submit.

### gflow_movie_run
Run a multi-scene movie manifest (`gflow://docs/movie`): one billed generation per scene.
- **Input:** exactly one of `manifest_path` (under the output directory) or `manifest_toml`
  with a `run_id`; the same manifest or `run_id` resumes without re-billing finished scenes
- **Credit cap:** `max_credits` (or `GFLOW_CLI_MAX_CREDITS`) is required; it caps one call,
  and a resumed call starts a new cap
- **Result:** `completed` with `partial` and each scene's status; a `billed_not_downloaded`
  scene is fetched by calling again, or with `gflow_download_media`

### gflow_auth_status
Credit-free, non-interactive Flow session probe — call it before a generate
tool to fail fast on expired auth. Its `wire` field says whether credit reads
work without a browser (`accepted`) or why not. Login itself is CLI-only.

### gflow_list_projects
Browse the local project catalog.

### gflow_list_tools
List available gflow prompt tools (name, title, description, category, option keys,
styles and `requires_env`).

### gflow_list_models
List the models `model` accepts, with aliases, reference caps, durations, `retires_on`
(the date Flow retires a model, or null) and `provenance` (`live` from Flow's
`HTrJv` catalog / 24 h snapshot, or `static`). Pass `profile` / `refresh=true` to read
live dates (no browser, no spend). Prefer a model whose `retires_on` is null.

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
        "partial and any recorded host_observed for the active/default profile. Same "
        "document as `gflow capabilities --json`, except on a no-spend server, where "
        "generation is no. Makes no call to Flow."
    ),
    mime_type="application/json",
)
async def capabilities_self() -> str:
    """The MCP twin of ``gflow capabilities --json`` (#1197, #1212)."""
    from gflow_cli import json_output
    from gflow_cli.cli_capabilities import current_capabilities
    from gflow_cli.mcp.server import no_spend_active

    return json_output.dumps(current_capabilities(no_spend=no_spend_active()))


@server.resource(
    uri="capabilities://self/{profile}",
    name="Profile Capabilities",
    description=(
        "Same document as `gflow capabilities --profile <name> --json`: includes any "
        "recorded host_observed for that profile (or null if unobserved); a profile with "
        "no directory is refused. Makes no call to Flow."
    ),
    mime_type="application/json",
)
async def capabilities_profile(profile: str) -> str:
    """The MCP twin of ``gflow capabilities --profile NAME --json`` (#1212)."""
    from gflow_cli import json_output, profile_store
    from gflow_cli.cli_capabilities import current_capabilities
    from gflow_cli.mcp.server import no_spend_active

    if not profile_store.is_valid_profile_name(profile):
        raise ResourceNotFoundError(
            f"Invalid profile name {profile[:100]!r}. Use only letters, digits, hyphens, "
            "and underscores."
        )
    if not profile_store.profile_dir(profile).is_dir():
        raise ResourceNotFoundError(
            f"No session for profile {profile!r}. Run `gflow auth login` first."
        )
    return json_output.dumps(current_capabilities(no_spend=no_spend_active(), profile=profile))


@server.resource(
    uri="gflow://config",
    name="Configuration",
    description=(
        "Resolved gflow configuration with the origin of each value: the files on disk, read "
        "on each call; a running server keeps the values it started with until restarted. "
        "Read-only; secrets are masked. `./.env` is the server process's working directory. "
        "Writing is CLI-only by design."
    ),
    mime_type="application/json",
)
async def config_current() -> str:
    """The MCP twin of ``gflow config list --json --show-origin`` (#1726), read on every call."""
    from gflow_cli import json_output
    from gflow_cli.services import config_store

    return json_output.dumps(config_store.as_json(show_origin=True, include_unset=False))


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
_MAX_HEADINGS_IN_FOOTER = 50
_HEADINGS_CAP_BYTES = 2 * 1024
_PARTIAL_URI_CAP_BYTES = 256
_SLUG_HINT_CAP_BYTES = 100

#: Bundled documentation slugs exposed over MCP (#1604): published user/operator/agent
#: guides only (matches ``website/docs/`` mirrors, excluding dated
#: ``live-verification-*`` logs and unpublished maintainer notes).
MCP_DOC_SLUGS: frozenset[str] = frozenset(
    {
        "account-safety",
        "architecture",
        "authentication",
        "avatar-video-recipe",
        "browser-modes",
        "capabilities",
        "character",
        "comparison",
        "configuration",
        "data-layer",
        "debugging",
        "development",
        "e2e-testing",
        "errors",
        "external-storage",
        "film-image-recipe",
        "first-video-recipe",
        "google-flow-antigravity",
        "google-flow-api",
        "google-flow-bulk-image-generator",
        "google-flow-claude-code",
        "google-flow-codex",
        "google-flow-mcp",
        "image-to-video",
        "instructions",
        "mcp",
        "media-library",
        "movie",
        "overview",
        "prompt-expansion",
        "quickstart-ja",
        "quickstart-zh",
        "security",
        "sponsors",
        "telemetry",
        "tools",
        "usage",
        "user-guide",
    }
)


@dataclass(frozen=True, slots=True)
class _DocSection:
    """One ``## `` section inside a documentation page (#1685)."""

    slug: str
    title: str
    start: int
    end: int


def _utf8_line_prefix(encoded: bytes, budget: int) -> str:
    """Return a UTF-8 prefix of at most *budget* bytes trimmed to a clean newline boundary."""
    prefix = encoded[: max(0, budget)].decode("utf-8", errors="ignore")
    last_nl = prefix.rfind("\n")
    return prefix[:last_nl] if last_nl > 0 else prefix


def _fence_step(fence: str, line: str) -> str:
    """Advance CommonMark backtick/tilde code-fence state across one line."""
    # CommonMark fences allow 0-3 leading spaces; 4+ spaces or tabs are indented code/content.
    stripped = line.lstrip(" ")
    if len(line) - len(stripped) > 3:
        return fence
    if not fence:
        if stripped.startswith(("```", "~~~")):
            marker = stripped[0]
            count = len(stripped) - len(stripped.lstrip(marker))
            if marker == "`" and "`" in stripped[count:]:
                return ""
            return marker * count
        return ""
    marker = fence[0]
    if stripped.startswith(fence) and not stripped.lstrip(marker).strip():
        return ""
    return fence


def _unclosed_fence(text: str) -> str:
    """Return the unclosed code fence if *text* ends mid-block, else ``""``."""
    fence = ""
    for line in text.splitlines():
        fence = _fence_step(fence, line)
    return fence


def _unique_section_slug(base: str, seen: set[str]) -> str:
    """Return *base* or a ``-2``/``-3`` disambiguated slug not yet in *seen*."""
    slug = base
    suffix = 2
    while slug in seen:
        slug = f"{base}-{suffix}"
        suffix += 1
    seen.add(slug)
    return slug


def _parse_doc_sections(text: str) -> list[_DocSection]:
    """Parse fence-aware ``## `` sections with character offsets and unique slugs (#1685)."""
    raw_headings: list[tuple[int, str]] = []
    fence = ""
    pos = 0
    for line in text.splitlines(keepends=True):
        # A plain prefix test instead of a regex: no backtracking on long lines.
        if not fence and line.startswith("##") and line[2:3] in (" ", "\t"):
            if title := line[2:].strip():
                raw_headings.append((pos, title))
        fence = _fence_step(fence, line)
        pos += len(line)
    sections: list[_DocSection] = []
    seen: set[str] = set()
    slugged = [(start, title, base) for start, title in raw_headings if (base := _slugify(title))]
    for idx, (start, title, base) in enumerate(slugged):
        end = slugged[idx + 1][0] if idx + 1 < len(slugged) else len(text)
        sections.append(
            _DocSection(
                slug=_unique_section_slug(base, seen),
                title=title,
                start=start,
                end=end,
            )
        )
    return sections


def _pack_section_uris(
    uris: list[str],
    *,
    max_items: int = _MAX_HEADINGS_IN_FOOTER,
    cap_bytes: int = _HEADINGS_CAP_BYTES,
) -> str:
    """Join whole section URIs within count and byte caps, appending any overflow count."""
    packed: list[str] = []
    used = 0
    for uri in uris[:max_items]:
        sep = 2 if packed else 0
        uri_bytes = len(uri.encode("utf-8"))
        if used + sep + uri_bytes > cap_bytes:
            break
        packed.append(uri)
        used += sep + uri_bytes
    joined = ", ".join(packed)
    if (more := len(uris) - len(packed)) > 0:
        joined = f"{joined}, and {more} more" if joined else f"{more} more"
    return joined


def _terminal_docs_hint(slug: str) -> str:
    """Return the terminal CLI fallback hint, omitting oversized slugs to keep footers bounded."""
    if slug and len(slug.encode("utf-8")) <= _SLUG_HINT_CAP_BYTES:
        return f"`gflow docs --search <term>` or `gflow docs {slug}`"
    return "`gflow docs --search <term>`"


def _truncation_footer(
    slug: str,
    omitted_slugs: list[str],
    *,
    partial_slug: str | None = None,
) -> str:
    partial_hint = ""
    if partial_slug:
        partial_uri = f"gflow://docs/{slug}/{partial_slug}"
        if len(partial_uri.encode("utf-8")) <= _PARTIAL_URI_CAP_BYTES:
            partial_hint = f" Current section continues at {partial_uri}."
    uris = [f"gflow://docs/{slug}/{sec}" for sec in omitted_slugs]
    packed = _pack_section_uris(uris)
    section_hint = f" Read omitted sections: {packed}." if packed else ""
    cli_hint = _terminal_docs_hint(slug)
    return (
        f"[truncated at 64 KB.{partial_hint}{section_hint} "
        f"Or ask the operator to run {cli_hint} in a terminal.]"
    )


def _max_footer_bytes(slug: str, max_sections: int) -> int:
    """Exact UTF-8 byte upper bound for :func:`_truncation_footer`."""
    cli_hint = _terminal_docs_hint(slug)
    shell = (
        "[truncated at 64 KB. Current section continues at . "
        f"Read omitted sections: , and {max_sections} more. "
        f"Or ask the operator to run {cli_hint} in a terminal.]"
    )
    return len(shell.encode("utf-8")) + _PARTIAL_URI_CAP_BYTES + _HEADINGS_CAP_BYTES


def _truncate_body(encoded: bytes, budget: int) -> tuple[str, str]:
    """Slice *encoded* within *budget* on a newline boundary and close any open code fence."""
    prefix = _utf8_line_prefix(encoded, budget)
    closing = ""
    if fence := _unclosed_fence(prefix):
        prefix = _utf8_line_prefix(encoded, budget - len(fence) - 1)
        # Close the fence this shorter cut leaves open (the same one, or none).
        if fence := _unclosed_fence(prefix):
            closing = f"\n{fence}"
    return prefix, closing


def _cap_doc(text: str, slug: str) -> str:
    """Bound oversized documentation pages (body + footer) to 64 KB (#1604, #1685)."""
    encoded = text.encode("utf-8")
    if len(encoded) <= _DOC_CAP_BYTES:
        return text
    sections = _parse_doc_sections(text)
    # Reserve the footer's worst-case size so body + closing fence + footer stays <= 64 KB.
    reserve = (
        _max_footer_bytes(slug, len(sections))
        if sections
        else len(_truncation_footer(slug, []).encode("utf-8"))
    )
    prefix, closing = _truncate_body(encoded, _DOC_CAP_BYTES - reserve - 2)
    cut_pos = len(prefix)
    partial_slug = next(
        (
            sec.slug
            for sec in sections
            if sec.start < cut_pos < sec.end and text[cut_pos : sec.end].strip()
        ),
        None,
    )
    omitted_slugs = [sec.slug for sec in sections if sec.start >= cut_pos]
    footer = _truncation_footer(slug, omitted_slugs, partial_slug=partial_slug)
    return f"{prefix}{closing}\n\n{footer}"


def _cap_doc_section(text: str, slug: str) -> str:
    """Bound an oversized documentation section (body + footer) to 64 KB (#1685)."""
    encoded = text.encode("utf-8")
    if len(encoded) <= _DOC_CAP_BYTES:
        return text
    cli_hint = _terminal_docs_hint(slug)
    footer = (
        f"[truncated at 64 KB. Ask the operator to run {cli_hint} "
        "in a terminal if the rest of this section is needed.]"
    )
    prefix, closing = _truncate_body(encoded, _DOC_CAP_BYTES - len(footer.encode("utf-8")) - 2)
    return f"{prefix}{closing}\n\n{footer}"


def _resolve_mcp_doc(topic: str) -> docs_catalog.Topic:
    """Resolve *topic* against ``MCP_DOC_SLUGS`` or raise :class:`ResourceNotFoundError`."""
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
        "gflow://docs/{topic} for one topic's content or "
        "gflow://docs/{topic}/{section} for a single `##` section."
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
        "Read one section of a topic: `gflow://docs/{topic}/{section}` "
        "(e.g. `gflow://docs/usage/exit-codes`, `gflow://docs/mcp/6-troubleshooting-a-failed-tool-call`).",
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
    name="Documentation Topic Section",
    description=(
        "Markdown content of one `##` section of a bundled gflow documentation topic, "
        "keyed by heading slug and capped at 64 KB."
    ),
)
async def docs_topic_section(topic: str, section: str) -> str:
    """Return one ``##`` section of a published documentation topic, capped at 64 KB (#1685)."""
    entry = _resolve_mcp_doc(topic)
    text = docs_catalog.read(entry)
    sections = _parse_doc_sections(text)
    by_slug = {sec.slug: sec for sec in sections}
    match = by_slug.get(_slugify(section))  # full length: published slugs are not capped
    if match is None:
        bounded_sec = section[:100]
        slugs = [sec.slug for sec in sections]
        near = docs_catalog.closest_matches(_slugify(bounded_sec), slugs)
        hint = f" Did you mean {', '.join(near)}?" if near else ""
        if slugs:
            uris = [f"gflow://docs/{entry.slug}/{s}" for s in slugs]
            packed = _pack_section_uris(uris)
            avail = f" Available sections: {packed}."
            if not packed.endswith(uris[-1]):  # the list was clipped
                avail += (
                    f" Read gflow://docs/{entry.slug} and its footer for more, or ask the operator"
                    f" to run `gflow docs {entry.slug}` for the whole page."
                )
        else:
            avail = f" This topic has no `##` sections; read gflow://docs/{entry.slug}."
        raise ResourceNotFoundError(
            f"Unknown section {bounded_sec!r} in documentation topic {entry.slug!r}.{hint}{avail}"
        )
    body = text[match.start : match.end].rstrip() + "\n"
    return _cap_doc_section(body, entry.slug)
