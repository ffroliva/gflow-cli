"""Published pages quote the MCP tool count; keep it equal to the server's."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("page", "pattern"),
    [
        ("README.md", r"\*\*(\d+) MCP tools\*\*"),
        ("README.zh-CN.md", r"\*\*(\d+) 个 MCP 工具\*\*"),
        ("README.pt-BR.md", r"\*\*(\d+) ferramentas MCP\*\*"),
        ("README.tr.md", r"\*\*(\d+) MCP aracı\*\*"),
        ("README.ja.md", r"\*\*(\d+) 個の MCP ツール\*\*"),
        # Comparison-table cells; the anchor skips the competitors' own tool counts.
        ("README.md", r"CLI and MCP server \((\d+) tools\)"),
        ("README.zh-CN.md", r"命令行和 MCP 服务器（(\d+) 个工具）"),
        ("README.pt-BR.md", r"CLI e servidor MCP \((\d+) ferramentas\)"),
        ("README.tr.md", r"CLI ve MCP sunucusu \((\d+) araç\)"),
        ("README.ja.md", r"CLI と MCP サーバー（(\d+) ツール）"),
        ("index.html", r"serving (\d+) tools"),
        ("llms.txt", r"MCP server with (\d+) tools"),
    ],
)
def test_published_mcp_tool_count_matches_the_server(
    mcp_server: Any, page: str, pattern: str
) -> None:
    counts = re.findall(pattern, (_ROOT / page).read_text(encoding="utf-8"))
    assert counts, f"{page} must state the MCP tool count ({pattern})"
    registered = len(mcp_server._tool_manager._tools)  # pyright: ignore[reportPrivateUsage]
    assert {int(c) for c in counts} == {registered}, (
        f"{page} says {counts} MCP tools; the server registers {registered}"
    )


@pytest.mark.parametrize("page", [f"README.{lang}.md" for lang in ("zh-CN", "pt-BR", "tr", "ja")])
def test_translated_readme_lists_the_same_model_aliases(page: str) -> None:
    alias = re.compile(r"`(omni-[\w.]+|veo-[\w]+|nano[\w-]*|imagen4)`")
    english = set(alias.findall((_ROOT / "README.md").read_text(encoding="utf-8")))
    translated = set(alias.findall((_ROOT / page).read_text(encoding="utf-8")))
    assert english, "README.md must list model aliases"
    assert translated == english, f"{page} model aliases differ: {translated ^ english}"
