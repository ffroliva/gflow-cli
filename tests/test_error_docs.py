# SPDX-License-Identifier: MIT
"""RFC 9457 ``docs`` pointer mapping and resolution contracts (#1604).

Every error `type` URI (both GFlowError subclasses and hand-built MCP/CLI/worker
envelopes documented in docs/ERRORS.md) must map to a real topic in ``docs_catalog``
that fits cleanly inside the MCP per-topic byte cap without truncation.
"""

from __future__ import annotations

import re
from pathlib import Path

from gflow_cli import docs_catalog
from gflow_cli.error_docs import (
    DEFAULT_ERROR_TOPIC,
    ERROR_TYPE_TO_TOPIC,
    cli_docs_pointer,
    mcp_docs_pointer,
    topic_for_type,
    with_cli_docs,
    with_mcp_docs,
)
from gflow_cli.errors import GFlowError

_ERRORS_MD = Path(__file__).resolve().parents[1] / "docs" / "ERRORS.md"
_MCP_DOC_CAP_BYTES = 64 * 1024


def _all_error_classes() -> list[type[GFlowError]]:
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
        topic = docs_catalog.resolve(slug)
        assert topic.slug == slug, f"{uri}: {slug!r} resolved ambiguously to {topic.slug!r}"
        body = docs_catalog.read(topic)
        size = len(body.encode("utf-8"))
        assert size <= _MCP_DOC_CAP_BYTES, (
            f"{uri} points to {slug!r} ({size} bytes > {_MCP_DOC_CAP_BYTES}); "
            "an error-linked topic must not truncate over MCP"
        )


def test_unknown_type_falls_back_to_errors_topic() -> None:
    assert topic_for_type(None) == DEFAULT_ERROR_TOPIC
    assert topic_for_type("about:blank") == DEFAULT_ERROR_TOPIC
    assert topic_for_type("https://gflow-cli.dev/errors/nonexistent") == DEFAULT_ERROR_TOPIC
    assert cli_docs_pointer("about:blank") == f"gflow docs {DEFAULT_ERROR_TOPIC}"
    assert (
        mcp_docs_pointer("https://gflow-cli.dev/errors/nonexistent")
        == f"gflow://docs/{DEFAULT_ERROR_TOPIC}"
    )


def test_with_mcp_and_cli_docs_normalize_surface_pointers() -> None:
    cli_env = {"type": "https://gflow-cli.dev/errors/auth-expired", "docs": "gflow docs wrong"}
    mcp_env = with_mcp_docs(cli_env)
    assert mcp_env["docs"] == "gflow://docs/authentication"
    assert cli_env["docs"] == "gflow docs wrong"

    back_to_cli = with_cli_docs(mcp_env)
    assert back_to_cli["docs"] == "gflow docs authentication"
