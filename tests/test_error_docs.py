# SPDX-License-Identifier: MIT
"""RFC 9457 ``docs`` pointer mapping and resolution contracts (#1604).

Every error `type` URI (both GFlowError subclasses and hand-built MCP/CLI/worker
envelopes documented in docs/ERRORS.md) must map to a real topic in ``docs_catalog``
that fits cleanly inside the MCP per-topic byte cap without truncation.
"""

from __future__ import annotations

import importlib
import re
from collections import defaultdict
from pathlib import Path

from gflow_cli import docs_catalog
from gflow_cli.error_docs import (
    DEFAULT_ERROR_TOPIC,
    ERROR_TYPE_TO_TOPIC,
    cli_docs_pointer,
    mcp_docs_pointer,
    topic_for_type,
    with_mcp_docs,
)
from gflow_cli.errors import _CORE_V2_EXIT_CODES, EXIT_CODE_MAP, GFlowError, legacy_exit_code_for
from gflow_cli.mcp.resources import MCP_DOC_SLUGS

_REPO = Path(__file__).resolve().parents[1]
_SRC = _REPO / "src" / "gflow_cli"
_ERRORS_MD = _REPO / "docs" / "ERRORS.md"
_OVERVIEW_MD = _REPO / "docs" / "OVERVIEW.md"
_MCP_DOC_CAP_BYTES = 64 * 1024


def _import_error_modules() -> None:
    """Import modules defining ``GFlowError`` subclasses so running this file alone sees all."""
    names = set(re.findall(r"^class (\w+)\(", (_SRC / "errors.py").read_text("utf-8"), re.M))
    base = re.compile(r"^class \w+\((?:\w+\.)?(\w+)\)", re.M)
    for path in _SRC.rglob("*.py"):
        if path.name != "errors.py" and names & set(base.findall(path.read_text("utf-8"))):
            parts = path.relative_to(_SRC).with_suffix("").parts
            importlib.import_module(".".join(("gflow_cli", *parts)).removesuffix(".__init__"))


def _all_error_classes() -> list[type[GFlowError]]:
    _import_error_modules()
    seen: list[type[GFlowError]] = []
    stack: list[type[GFlowError]] = [GFlowError]
    while stack:
        cls = stack.pop()
        if cls not in seen:
            seen.append(cls)
            stack.extend(cls.__subclasses__())
    return [c for c in seen if c.__module__.startswith("gflow_cli")]


def _documented_type_uris() -> set[str]:
    text = _ERRORS_MD.read_text(encoding="utf-8")
    return set(re.findall(r"`(https://gflow-cli\.dev/errors/[a-z0-9-]+)`", text))


def test_every_gflow_error_subclass_has_explicit_doc_topic() -> None:
    missing = [
        cls.__name__
        for cls in _all_error_classes()
        if cls.problem_type != "about:blank" and cls.problem_type not in ERROR_TYPE_TO_TOPIC
    ]
    assert not missing, f"GFlowError subclasses missing ERROR_TYPE_TO_TOPIC entry: {missing}"


def test_every_errors_md_type_uri_has_explicit_doc_topic() -> None:
    missing = sorted(_documented_type_uris() - set(ERROR_TYPE_TO_TOPIC))
    assert not missing, f"docs/ERRORS.md type URIs missing ERROR_TYPE_TO_TOPIC entry: {missing}"


def test_every_mapped_topic_exists_and_fits_mcp_cap() -> None:
    for uri, slug in sorted(ERROR_TYPE_TO_TOPIC.items()):
        assert slug in MCP_DOC_SLUGS, f"{uri} targets {slug!r}, which is not in MCP_DOC_SLUGS"
        topic = docs_catalog.resolve(slug)
        assert topic.slug == slug, f"{uri}: {slug!r} resolved ambiguously to {topic.slug!r}"
        body = docs_catalog.read(topic)
        size = len(body.encode("utf-8"))
        assert size <= _MCP_DOC_CAP_BYTES, (
            f"{uri} points to {slug!r} ({size} bytes > {_MCP_DOC_CAP_BYTES}); "
            "an error-linked topic must not truncate over MCP"
        )


def test_every_mapped_topic_mentions_its_error() -> None:
    names: dict[str, set[str]] = defaultdict(set)
    types_by_code: dict[int, set[str]] = defaultdict(set)
    for cls in _all_error_classes():
        names[cls.problem_type].add(cls.__name__)
        legacy = legacy_exit_code_for(cls.__new__(cls))
        for code in (legacy, _CORE_V2_EXIT_CODES.get(legacy, legacy)):
            types_by_code[code].add(cls.problem_type)

    missing: list[str] = []
    for uri, topic in ERROR_TYPE_TO_TOPIC.items():
        body = docs_catalog.read(docs_catalog.resolve(topic))
        slug = uri.rsplit("/", 1)[1]
        # Single-word types such as "unknown" can also be ordinary prose or status values.
        identifiers = set(re.findall(r"[\w-]+", body))
        if f"`{uri}`" in body or names[uri] & identifiers or ("-" in slug and slug in identifiers):
            continue
        # Plain numbers (e.g. "24 hours") and codes shared by siblings cannot identify a type.
        exits = re.findall(r"\bexits?(?: codes?)?\s+`?(\d+)\b", body, re.I)
        if not any(types_by_code[int(code)] == {uri} for code in exits):
            missing.append(f"{slug} -> {topic}")
    assert not missing, "Docs targets missing an error identifier: " + ", ".join(missing)


def test_unknown_type_falls_back_to_errors_topic() -> None:
    assert topic_for_type(None) == DEFAULT_ERROR_TOPIC
    assert topic_for_type("about:blank") == DEFAULT_ERROR_TOPIC
    assert topic_for_type("https://gflow-cli.dev/errors/nonexistent") == DEFAULT_ERROR_TOPIC
    assert cli_docs_pointer("about:blank") == f"gflow docs {DEFAULT_ERROR_TOPIC}"
    assert (
        mcp_docs_pointer("https://gflow-cli.dev/errors/nonexistent")
        == f"gflow://docs/{DEFAULT_ERROR_TOPIC}"
    )


def test_with_mcp_docs_normalizes_surface_pointer() -> None:
    cli_env = {"type": "https://gflow-cli.dev/errors/auth-expired", "docs": "gflow docs wrong"}
    mcp_env = with_mcp_docs(cli_env)
    assert mcp_env["docs"] == "gflow://docs/authentication"
    assert cli_env["docs"] == "gflow docs wrong"


def _expand_code_tokens(cell: str) -> set[int]:
    codes: set[int] = set()
    for lo, hi in re.findall(r"(\d+)(?:`?\u2013`?(\d+))?", cell):
        end = int(hi) if hi else int(lo)
        codes.update(range(int(lo), end + 1))
    return codes


def test_overview_exit_code_table_matches_exit_code_map() -> None:
    text = _OVERVIEW_MD.read_text(encoding="utf-8")
    section = text.split("### Exit Code Families (CLI)", 1)[1]
    legacy_codes: set[int] = set()
    mode2_codes: set[int] = set()
    named_classes: set[str] = set()
    for line in section.splitlines():
        if not line.startswith("|") or line.startswith(("| Legacy", "|---")):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) != 4:
            continue
        legacy_codes.update(_expand_code_tokens(cells[0]))
        mode2_codes.update(_expand_code_tokens(cells[1]))
        named_classes.update(re.findall(r"`([A-Z]\w*(?:Error|RelaunchFailed))`", cells[2]))

    expected_codes = set(EXIT_CODE_MAP.values()) | {0, 1, 2, 33, 80}
    assert not (expected_codes - legacy_codes), (
        f"Exit codes missing from docs/OVERVIEW.md: {sorted(expected_codes - legacy_codes)}"
    )
    assert {40, 41, 42, 43, 44} <= mode2_codes
    assert not (legacy_codes - expected_codes), (
        f"docs/OVERVIEW.md lists unknown exit codes: {sorted(legacy_codes - expected_codes)}"
    )
    unknown_mode2 = mode2_codes - expected_codes - {40, 41, 42, 43, 44}
    assert not unknown_mode2, f"docs/OVERVIEW.md lists unknown codes: {sorted(unknown_mode2)}"

    real_classes = {cls.__name__ for cls in _all_error_classes()}
    unknown_names = named_classes - real_classes
    assert not unknown_names, f"Unknown error classes in docs/OVERVIEW.md: {sorted(unknown_names)}"
