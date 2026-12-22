"""Compare a tool's input schema by what it says, not by its generated titles.

``mcp`` 2.3 writes a ``title`` on every property of a tool's input schema and 2.4 does
not, so a schema pinned in a test or in ``lhm.plugin.json`` must be compared without them.
A property that is itself named ``title`` is kept: only a string-valued ``title`` is dropped.
"""

from __future__ import annotations

from typing import Any


def without_titles(node: Any) -> Any:
    if isinstance(node, dict):
        return {
            key: without_titles(value)
            for key, value in node.items()
            if not (key == "title" and isinstance(value, str))
        }
    if isinstance(node, list):
        return [without_titles(value) for value in node]
    return node
