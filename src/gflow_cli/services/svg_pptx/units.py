"""Numbers, lengths and the SVG viewBox."""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET

from gflow_cli.errors import SvgConversionError
from gflow_cli.services.svg_pptx.limits import ROUTE

# The digit runs must not overlap (``\d+\.?\d*`` splits one run two ways): a long near-miss such as
# "1111...x" would backtrack quadratically.
NUMBER = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?")


def to_float(value: str | None, default: float = 0.0) -> float:
    if value is None:
        return default
    match = NUMBER.match(value.strip())
    if not match:
        return default
    number = float(match.group(0))
    return number if math.isfinite(number) else default  # 1e999 is a bad value, not infinity


def length(value: str | None, ref: float, default: float = 0.0) -> float:
    """A length or percentage of ``ref`` (user units; px/pt suffixes are treated as user units)."""
    if value is None:
        return default
    text = value.strip()
    if text.endswith("%"):
        return to_float(text[:-1]) * ref / 100.0
    return to_float(text, default)


def view_box(root: ET.Element) -> tuple[float, float, float, float]:
    raw = root.get("viewBox")
    if raw:
        parts = [to_float(v) for v in NUMBER.findall(raw)]
        if len(parts) == 4 and parts[2] > 0 and parts[3] > 0:
            return parts[0], parts[1], parts[2], parts[3]
    sizes = [root.get("width") or "", root.get("height") or ""]
    # A percentage of an unknown page is no size at all.
    width, height = (0.0 if "%" in size else to_float(size, 0.0) for size in sizes)
    if width > 0 and height > 0:
        return 0.0, 0.0, width, height
    reason = (
        "SVG sizes itself in percentages, which need a viewBox to resolve against; add a "
        "viewBox or an absolute width and height."
        if any("%" in size for size in sizes)
        else "SVG has neither a usable viewBox nor width/height."
    )
    raise SvgConversionError(detail=reason, route=ROUTE)
