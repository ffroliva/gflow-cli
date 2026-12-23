"""Credit and download hooks shared by Chrome image and video renderers."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Iterable

    from gflow_cli.cli_chrome_i2v import FlowPage


class CreditLimitError(ValueError):
    """The pending submission would exceed a known credit limit."""


class RenderGuard(Protocol):
    download_lock: asyncio.Lock

    async def refresh(self, page: FlowPage) -> None: ...

    def check(self, quote: int) -> None: ...

    def submit(self, quote: int) -> None: ...


def read_credit_quote(elements: Iterable[dict[str, Any]]) -> int:
    """Parse a single quote, preferring the link over its duplicate AX text."""
    matches = [
        (node.get("role"), int(match.group(1)))
        for node in elements
        if (
            match := re.fullmatch(
                r"\s*(\d+)\s+(?:AI\s+)?credits?\s*", str(node.get("name", "")), re.I
            )
        )
    ]
    linked = [amount for role, amount in matches if role == "link"]
    candidates = linked or [amount for _, amount in matches]
    if len(candidates) != 1:
        raise ValueError("Flow credit quote is unavailable or ambiguous.")
    return candidates[0]
