"""The MCP image tool lives in ``gflow_cli.mcp.image_tools`` (pure move, no behaviour change)."""

from __future__ import annotations


def test_generate_image_is_defined_in_its_own_module() -> None:
    from gflow_cli.mcp import image_tools

    assert image_tools.gflow_generate_image.__module__ == "gflow_cli.mcp.image_tools"
