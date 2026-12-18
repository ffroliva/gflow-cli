"""CSS colour and opacity values."""

from __future__ import annotations

import colorsys
import functools
import math
import re

from gflow_cli.services.svg_pptx.units import NUMBER, to_float

_COLOR_FUNCTION = re.compile(r"(rgba?|hsla?)\(([^()]*)\)")
_NO_PAINT = frozenset({"", "none", "inherit", "transparent"})
_HUE_UNITS = (("deg", 1.0), ("grad", 0.9), ("turn", 360.0), ("rad", 180.0 / math.pi))


def alpha_amount(alpha: float) -> int | None:
    """The DrawingML alpha amount (1/1000 %), or ``None`` when the paint is effectively opaque."""
    return None if alpha >= 0.999 else round(max(0.0, alpha) * 100000)


def _channel(token: str, percent_of: float) -> float | None:
    """A finite number, or a percentage of ``percent_of``; ``None`` when unreadable."""
    raw = token[:-1] if token.endswith("%") else token
    if not NUMBER.fullmatch(raw):
        return None
    number = float(raw)
    if not math.isfinite(number):
        return None
    return number * percent_of / 100.0 if token.endswith("%") else number


def _hue(token: str) -> float | None:
    for unit, degrees in _HUE_UNITS:
        if token.endswith(unit):
            value = _channel(token[: -len(unit)], 1.0)
            return None if value is None else value * degrees
    return _channel(token, 1.0)


@functools.lru_cache(maxsize=1024)
def parse_color(value: str) -> tuple[str, float] | None:
    """``(RRGGBB, alpha)`` for hex, rgb()/rgba(), hsl()/hsla() and the CSS colour names."""
    text = value.strip().lower()
    if text.startswith("#"):
        hexv = text[1:]
        if len(hexv) in (3, 4):
            hexv = "".join(ch * 2 for ch in hexv)
        if len(hexv) not in (6, 8) or not re.fullmatch(r"[0-9a-f]+", hexv):
            return None
        alpha = int(hexv[6:8], 16) / 255.0 if len(hexv) == 8 else 1.0
        return hexv[:6].upper(), alpha
    function = _COLOR_FUNCTION.fullmatch(text)
    if function:
        return _parse_color_function(function.group(1), function.group(2))
    from PIL import ImageColor  # Pillow carries the CSS names; the deck writer needs it anyway

    named = ImageColor.colormap.get(text)
    if isinstance(named, str):
        return parse_color(named)
    if isinstance(named, tuple):  # Pillow caches names it has already resolved
        rgb: tuple[int, ...] = named
        return "".join(f"{c:02X}" for c in rgb[:3]), 1.0
    return None


def _parse_color_function(kind: str, args: str) -> tuple[str, float] | None:
    body, _, alpha_text = args.partition("/")
    parts = [p for p in re.split(r"[\s,]+", body.strip()) if p]
    if not alpha_text and len(parts) == 4:
        alpha_text = parts.pop()
    if len(parts) != 3:
        return None
    alpha = _channel(alpha_text.strip(), 1.0) if alpha_text.strip() else 1.0
    if alpha is None:
        return None
    if kind.startswith("rgb"):
        channels = [_channel(p, 255.0) for p in parts]
        if any(c is None for c in channels):
            return None
        rgb = [round(max(0.0, min(255.0, c or 0.0))) for c in channels]
    else:
        hue, sat, light = _hue(parts[0]), _channel(parts[1], 1.0), _channel(parts[2], 1.0)
        if hue is None or sat is None or light is None:
            return None
        # Saturation and lightness are percentages; CSS also allows bare numbers for them.
        sat = sat if parts[1].endswith("%") else sat / 100.0
        light = light if parts[2].endswith("%") else light / 100.0
        r, g, b = colorsys.hls_to_rgb(
            (hue % 360.0) / 360.0, max(0.0, min(1.0, light)), max(0.0, min(1.0, sat))
        )
        rgb = [round(c * 255) for c in (r, g, b)]
    return "".join(f"{c:02X}" for c in rgb), max(0.0, min(1.0, alpha))


def is_no_paint(value: str | None) -> bool:
    return value is None or value.strip().lower() in _NO_PAINT


def color(value: str | None) -> str | None:
    """``RRGGBB`` or ``None`` for none/transparent/unreadable; ``url(...)`` is the caller's."""
    if is_no_paint(value):
        return None
    parsed = parse_color(value or "")
    return parsed[0] if parsed else None


def rgba_alpha(value: str | None) -> float:
    parsed = None if is_no_paint(value) else parse_color(value or "")
    return parsed[1] if parsed else 1.0


def opacity(value: str | None) -> float:
    if value is None:
        return 1.0
    text = value.strip()
    if text.endswith("%"):
        return max(0.0, min(1.0, to_float(text[:-1], 100.0) / 100.0))
    return max(0.0, min(1.0, to_float(text, 1.0)))
