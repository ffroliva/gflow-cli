# SPDX-License-Identifier: MIT
"""The faked image tool shared by the OpenAI-compatible route tests (#1365)."""

from __future__ import annotations

from typing import Any

# Minimal valid 1x1 RGB PNG so decode checks accept happy-path fixtures.
PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
    b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
)


class FakeTool:
    """Stands in for ``image_tools.gflow_generate_image``: records each call, answers ``result``."""

    def __init__(self, result: dict[str, Any]) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return self.result
