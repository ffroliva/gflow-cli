"""Credit-free conversion of layered SVG (``gflow image svg``) into an editable PowerPoint deck.

Nano Banana 3's SVG Editor (``NY6MHc``) returns a structured SVG: semantic ``<g>`` layers,
live ``<text>``, vector cards and aligned raster companions. This module maps that SVG onto
native PowerPoint objects, one slide per SVG, so the deck stays editable in PowerPoint:

* ``<text>`` / ``<tspan>`` -> text boxes (paragraphs, runs, East Asian typeface, superscript);
* ``rect`` / ``circle`` / ``ellipse`` / ``line`` -> preset shapes and connectors;
* ``path`` / ``polygon`` / ``polyline`` -> custom geometry (arcs and quadratics become cubics);
* solid, linear and radial gradient fills, stroke, opacity, ``feDropShadow`` -> DrawingML;
* ``<image>`` (sibling file or ``data:`` URI only) -> pictures, cropped like ``slice``;
* every named ``<g>`` -> a PowerPoint group with the same name; ``<use>`` is expanded in place.

The effects the converter knows a deck cannot express (masks, patterns, other filters) are
converted without the effect and counted in ``degraded``; a few are approximated instead (every
dash pattern becomes one dashed preset, marker shapes become a triangle or an open arrow).
Input is untrusted:
DTDs/entities are refused before parsing, nesting and ``<use>`` expansion are capped, and images
are read only from the SVG's own folder (rooted and UNC references are refused unresolved).
"""

from __future__ import annotations

import base64
import binascii
import colorsys
import contextlib
import functools
import math
import os
import re
import secrets
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Any

from gflow_cli.errors import SvgConversionError
from gflow_cli.services.svg_path import Seg, parse_path, points_path

if TYPE_CHECKING:
    from pptx.shapes.shapetree import GroupShapes, SlideShapes

_SVG = "{http://www.w3.org/2000/svg}"
_XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
_SLIDE_WIDTH_EMU = 12_192_000  # 13.333 in, PowerPoint's 16:9 default width
_EMU_PER_PT = 12_700
_MAX_SVG_BYTES = 32 * 1024 * 1024
_ROUTE = "image.pptx"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"

_INHERITED = (
    "fill",
    "fill-opacity",
    "stroke",
    "stroke-width",
    "stroke-opacity",
    "stroke-dasharray",
    "font-family",
    "font-size",
    "font-weight",
    "font-style",
    "text-anchor",
    "letter-spacing",
    "visibility",
    "marker-start",
    "marker-end",
    "marker-mid",
    "writing-mode",
    "color",
)
_GENERIC_FONTS = {"serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui"}
_CJK_FONT_HINTS = re.compile(
    r"(SC|TC|HK|JP|KR|CJK|Hei|Song|Kai|Ming|Yahei|YaHei|Gothic|Mincho|PingFang|"
    r"[\u3400-\u9fff])"
)
_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_UNSUPPORTED_TAGS = {
    "foreignObject",
    "textPath",
    "switch",
}
_MAX_USE_DEPTH = 8
# Elements one slide may draw through <use>: each expansion is paid for out of this budget,
# so nested references cannot grow a small file into an exponential amount of work.
_MAX_USE_ELEMENTS = 1_000
# Element nesting a document may have, <use> expansion included; deeper input is refused.
_MAX_NESTING = 100
_SKIP_TAGS = frozenset(
    {
        "defs",
        "style",
        "title",
        "desc",
        "metadata",
        "clipPath",
        "mask",
        "pattern",
        "linearGradient",
        "radialGradient",
        "filter",
        "stop",
        "symbol",  # rendered only through <use>
        "marker",  # rendered only through marker-start / marker-end
    }
)
# Elements whose filter becomes an outer shadow; elsewhere a filter is lost and counted.
_SHADOWED_TAGS = frozenset({"rect", "circle", "ellipse", "line", "path", "polygon", "polyline"})
# Elements placed as a rotated box: a skew or mirror in their transform cannot be kept.
_BOXED_TAGS = frozenset({"rect", "circle", "ellipse", "text", "image"})
_SHIFTED_RUN_SCALE = 2 / 3

Matrix = tuple[float, float, float, float, float, float]
_IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


@dataclass
class SvgPptxResult:
    """What a conversion produced, shared by the CLI and MCP adapters."""

    output_file: Path
    slides: int = 0
    text_boxes: int = 0
    text_elements_in: int = 0
    shapes: int = 0
    pictures: int = 0
    groups: int = 0
    degraded: Counter[str] = field(default_factory=Counter[str])
    skipped_images: list[str] = field(default_factory=list[str])
    warnings: list[str] = field(default_factory=list[str])
    bytes: int = 0


def svg_pptx_result_payload(result: SvgPptxResult) -> dict[str, Any]:
    """The stable JSON result shape shared by the CLI and MCP adapters."""
    return {
        "status": "ok",
        "output_file": str(result.output_file),
        "slides": result.slides,
        "text_boxes": result.text_boxes,
        "text_elements_in": result.text_elements_in,
        "shapes": result.shapes,
        "pictures": result.pictures,
        "groups": result.groups,
        "degraded": dict(sorted(result.degraded.items())),
        "skipped_images": list(result.skipped_images),
        "warnings": list(result.warnings),
        "bytes": result.bytes,
        "charged": "no",
    }


# --------------------------------------------------------------------------- parsing


def _parse_svg(path: Path) -> ET.Element:
    try:
        with path.open("rb") as handle:  # never read past the limit
            data = handle.read(_MAX_SVG_BYTES + 1)
    except OSError as exc:
        raise SvgConversionError(detail=f"Cannot read SVG {path}: {exc}", route=_ROUTE) from exc
    if len(data) > _MAX_SVG_BYTES:
        raise SvgConversionError(
            detail=f"SVG {path} is larger than {_MAX_SVG_BYTES // (1024 * 1024)} MiB.",
            route=_ROUTE,
        )
    _refuse_unsafe_xml(path, data)
    try:
        # DTDs and entities were refused above, so expat sees no entity to expand.
        root = ET.fromstring(data)  # noqa: S314
    except ET.ParseError as exc:
        raise SvgConversionError(
            detail=f"SVG {path} is not well-formed XML: {exc}", route=_ROUTE
        ) from exc
    if root.tag != f"{_SVG}svg":
        raise SvgConversionError(detail=f"{path} is not an SVG document.", route=_ROUTE)
    return root


_XML_ENCODING = re.compile(rb"^\s*<\?xml[^>]*encoding\s*=\s*[\"']([A-Za-z0-9._-]+)[\"']")


def _refuse_unsafe_xml(path: Path, data: bytes) -> None:
    """Only UTF-8 (or ASCII) without any DTD or entity declaration reaches the parser."""
    declared = _XML_ENCODING.match(data.removeprefix(b"\xef\xbb\xbf")[:1024])
    encoding = declared.group(1).decode().lower() if declared else "utf-8"
    try:
        data.decode("utf-8")
        utf8 = encoding in ("utf-8", "utf8", "us-ascii", "ascii") and b"\x00" not in data
    except UnicodeDecodeError:
        utf8 = False
    if not utf8:
        raise SvgConversionError(
            detail=f"SVG {path} is not UTF-8; only UTF-8 SVG files are converted.", route=_ROUTE
        )
    upper = data.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise SvgConversionError(
            detail=f"SVG {path} declares a DTD or entities, which are refused for safety.",
            route=_ROUTE,
        )


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _float(value: str | None, default: float = 0.0) -> float:
    if value is None:
        return default
    match = _NUMBER.match(value.strip())
    if not match:
        return default
    number = float(match.group(0))
    return number if math.isfinite(number) else default  # 1e999 is a bad value, not infinity


def _length(value: str | None, ref: float, default: float = 0.0) -> float:
    """A length or percentage of ``ref`` (user units; px/pt suffixes are treated as user units)."""
    if value is None:
        return default
    text = value.strip()
    if text.endswith("%"):
        return _float(text[:-1]) * ref / 100.0
    return _float(text, default)


def _view_box(root: ET.Element) -> tuple[float, float, float, float]:
    raw = root.get("viewBox")
    if raw:
        parts = [_float(v) for v in _NUMBER.findall(raw)]
        if len(parts) == 4 and parts[2] > 0 and parts[3] > 0:
            return parts[0], parts[1], parts[2], parts[3]
    # A percentage of an unknown page is no size at all.
    width = _float(root.get("width"), 0.0) if "%" not in (root.get("width") or "") else 0.0
    height = _float(root.get("height"), 0.0) if "%" not in (root.get("height") or "") else 0.0
    if width > 0 and height > 0:
        return 0.0, 0.0, width, height
    raise SvgConversionError(
        detail="SVG has neither a usable viewBox nor width/height.", route=_ROUTE
    )


def _style_map(element: ET.Element) -> dict[str, str]:
    out: dict[str, str] = {}
    for decl in (element.get("style") or "").split(";"):
        if ":" in decl:
            key, value = decl.split(":", 1)
            out[key.strip()] = value.strip()
    return out


def _strip_css_comments(css: str) -> str:
    """CSS without ``/* … */`` comments, in one pass (an unclosed comment runs to the end)."""
    out: list[str] = []
    pos = 0
    while True:
        start = css.find("/*", pos)
        if start < 0:
            out.append(css[pos:])
            return "".join(out)
        out.append(css[pos:start])
        end = css.find("*/", start + 2)
        if end < 0:
            return "".join(out)
        pos = end + 2


def _css_rules(css: str) -> Iterator[tuple[str, str]]:
    """``(selector, body)`` of every innermost ``selector { body }`` block, in linear time.

    A block that holds other blocks (``@media``) yields its inner rules. Every search starts
    after the previous one, so a long run of text without braces costs one scan, not one per
    character as a backtracking regex did.
    """
    prev = 0  # where the current selector text starts
    pos = 0
    close = -1
    while True:
        open_ = css.find("{", pos)
        if open_ < 0:
            return
        if close <= open_:
            close = css.find("}", open_ + 1)
            if close < 0:
                return
        inner = css.find("{", open_ + 1, close)
        if inner >= 0:  # a nested block opens first: its selector starts after this brace
            prev, pos = open_ + 1, inner
            continue
        yield css[prev:open_].rsplit("}", 1)[-1], css[open_ + 1 : close]
        prev = pos = close + 1


def _parse_css_classes(root: ET.Element, report: SvgPptxResult) -> dict[str, dict[str, str]]:
    """Rules keyed ``.name`` (single class) or ``tag`` (element type, e.g. Flow's ``text {…}``).

    Compound, descendant and attribute selectors are reported under ``degraded``, not applied.
    """
    classes: dict[str, dict[str, str]] = {}
    for style in root.iter(f"{_SVG}style"):
        for selector, body in _css_rules(_strip_css_comments(style.text or "")):
            decls = {
                k.strip(): v.strip()
                for k, v in (d.split(":", 1) for d in body.split(";") if ":" in d)
            }
            # Text before the last `;` is an at-statement such as @import or @charset.
            names = [s.strip() for s in selector.rsplit(";", 1)[-1].split(",")]
            for name in names:
                if re.fullmatch(r"\.?[A-Za-z_][\w-]*", name):
                    classes.setdefault(name, {}).update(decls)
                else:
                    report.degraded["css-selector"] += 1
    return classes


# ----------------------------------------------------------------------- transforms


def _mul(m1: Matrix, m2: Matrix) -> Matrix:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _apply(m: Matrix, x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return a * x + c * y + e, b * x + d * y + f


def _parse_transform(raw: str | None) -> Matrix:
    m = _IDENTITY
    if not raw:
        return m
    for chunk in raw.split(")")[:-1]:  # "name(args" pieces; no regex backtracking
        head, _, args = chunk.rpartition("(")
        words = head.replace(",", " ").split()
        name = words[-1] if words else ""
        v = [_float(x) for x in _NUMBER.findall(args)]
        step: Matrix
        if name == "matrix" and len(v) == 6:
            step = (v[0], v[1], v[2], v[3], v[4], v[5])
        elif name == "translate" and v:
            step = (1.0, 0.0, 0.0, 1.0, v[0], v[1] if len(v) > 1 else 0.0)
        elif name == "scale" and v:
            step = (v[0], 0.0, 0.0, v[1] if len(v) > 1 else v[0], 0.0, 0.0)
        elif name == "rotate" and v:
            rad = math.radians(v[0])
            cos, sin = math.cos(rad), math.sin(rad)
            rot: Matrix = (cos, sin, -sin, cos, 0.0, 0.0)
            if len(v) >= 3:
                step = _mul(
                    _mul((1.0, 0.0, 0.0, 1.0, v[1], v[2]), rot), (1.0, 0.0, 0.0, 1.0, -v[1], -v[2])
                )
            else:
                step = rot
        elif name == "skewX" and v:
            step = (1.0, 0.0, math.tan(math.radians(v[0])), 1.0, 0.0, 0.0)
        elif name == "skewY" and v:
            step = (1.0, math.tan(math.radians(v[0])), 0.0, 1.0, 0.0, 0.0)
        else:
            continue
        m = _mul(m, step)
    return m


def _decompose(m: Matrix) -> tuple[float, float, float]:
    """(scale_x, scale_y, rotation_degrees) of a matrix without skew."""
    a, b, c, d, _e, _f = m
    sx = math.hypot(a, b)
    sy = (a * d - b * c) / sx if sx else math.hypot(c, d)
    return sx, abs(sy), math.degrees(math.atan2(b, a))


# --------------------------------------------------------------------------- colors


_COLOR_FUNCTION = re.compile(r"(rgba?|hsla?)\(([^()]*)\)")
_NO_PAINT = frozenset({"", "none", "inherit", "transparent"})
_HUE_UNITS = (("deg", 1.0), ("grad", 0.9), ("turn", 360.0), ("rad", 180.0 / math.pi))


def _channel(token: str, percent_of: float) -> float | None:
    """A finite number, or a percentage of ``percent_of``; ``None`` when unreadable."""
    raw = token[:-1] if token.endswith("%") else token
    if not _NUMBER.fullmatch(raw):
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
def _parse_color(value: str) -> tuple[str, float] | None:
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
    from PIL import ImageColor  # python-pptx depends on Pillow; it carries the CSS names

    named = ImageColor.colormap.get(text)
    if isinstance(named, str):
        return _parse_color(named)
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


def _is_no_paint(value: str | None) -> bool:
    return value is None or value.strip().lower() in _NO_PAINT


def _color(value: str | None) -> str | None:
    """``RRGGBB`` or ``None`` for none/transparent/unreadable; ``url(...)`` is the caller's."""
    if _is_no_paint(value):
        return None
    parsed = _parse_color(value or "")
    return parsed[0] if parsed else None


def _rgba_alpha(value: str | None) -> float:
    parsed = None if _is_no_paint(value) else _parse_color(value or "")
    return parsed[1] if parsed else 1.0


def _opacity(value: str | None) -> float:
    if value is None:
        return 1.0
    text = value.strip()
    if text.endswith("%"):
        return max(0.0, min(1.0, _float(text[:-1], 100.0) / 100.0))
    return max(0.0, min(1.0, _float(text, 1.0)))


# --------------------------------------------------------------------------- defs


@dataclass
class _Gradient:
    kind: str  # "linear" | "radial"
    stops: list[tuple[float, str, float]]
    attrs: dict[str, str]


@dataclass
class _Shadow:
    dx: float
    dy: float
    std: float
    color: str
    alpha: float


@dataclass
class _Defs:
    gradients: dict[str, _Gradient] = field(default_factory=dict[str, _Gradient])
    shadows: dict[str, _Shadow | None] = field(default_factory=dict[str, "_Shadow | None"])
    clip_radius: dict[str, float | None] = field(default_factory=dict[str, "float | None"])
    classes: dict[str, dict[str, str]] = field(default_factory=dict[str, dict[str, str]])


def _shadow_of(filter_el: ET.Element) -> _Shadow | None:
    """A filter made of exactly one ``feDropShadow``; anything else is not expressible."""
    drop = filter_el.find(f"{_SVG}feDropShadow")
    if drop is None or len(list(filter_el)) != 1:
        return None
    return _Shadow(
        dx=_float(drop.get("dx")),
        dy=_float(drop.get("dy")),
        std=_float(drop.get("stdDeviation")),
        color=_color(drop.get("flood-color")) or "000000",
        alpha=_opacity(drop.get("flood-opacity")),
    )


def _clip_radius_of(clip_el: ET.Element) -> float | None:
    """The corner radius of a single-rect clip path; ``None`` for any other clip."""
    kids = list(clip_el)
    if len(kids) == 1 and _local(kids[0].tag) == "rect":
        return _float(kids[0].get("rx") or kids[0].get("ry"))
    return None


def _gradient_stops(gid: str, raw: dict[str, ET.Element]) -> list[tuple[float, str, float]]:
    """(offset, RRGGBB, alpha) stops, following ``href`` chains to the element that has them."""
    source = raw[gid]
    seen: set[str] = {gid}
    while not source.findall(f"{_SVG}stop"):
        href = (source.get("href") or source.get(_XLINK_HREF) or "").lstrip("#")
        if not href or href in seen or href not in raw:
            break
        seen.add(href)
        source = raw[href]
    stops: list[tuple[float, str, float]] = []
    for stop in source.findall(f"{_SVG}stop"):
        style = _style_map(stop)
        color_raw = style.get("stop-color", stop.get("stop-color", "#000000"))
        alpha = _opacity(style.get("stop-opacity", stop.get("stop-opacity")))
        stops.append(
            (
                max(0.0, min(1.0, _length(stop.get("offset"), 1.0, 0.0))),
                _color(color_raw) or "000000",
                alpha * _rgba_alpha(color_raw),
            )
        )
    return stops


def _collect_defs(root: ET.Element, report: SvgPptxResult) -> _Defs:
    defs = _Defs(classes=_parse_css_classes(root, report))
    raw_gradients: dict[str, ET.Element] = {}
    for el in root.iter():
        tag, gid = _local(el.tag), el.get("id")
        if not gid:
            continue
        if tag in ("linearGradient", "radialGradient"):
            raw_gradients[gid] = el
        elif tag == "filter":
            defs.shadows[gid] = _shadow_of(el)
        elif tag == "clipPath":
            defs.clip_radius[gid] = _clip_radius_of(el)
    for gid, el in raw_gradients.items():
        stops = _gradient_stops(gid, raw_gradients)
        if stops:
            defs.gradients[gid] = _Gradient(
                kind="linear" if _local(el.tag) == "linearGradient" else "radial",
                stops=stops,
                attrs=dict(el.attrib),
            )
    return defs


def _url_id(value: str | None) -> str | None:
    if not value:
        return None
    match = re.fullmatch(r"\s*url\(\s*['\"]?#([^)'\"]+)['\"]?\s*\)\s*", value)
    return match.group(1) if match else None


# --------------------------------------------------------------------------- writer


@dataclass
class _Ctx:
    svg_dir: Path
    defs: _Defs
    scale: float  # EMU per user unit
    offset: tuple[float, float]  # EMU offset (letterboxing)
    report: SvgPptxResult
    ids: dict[str, ET.Element] = field(default_factory=dict[str, ET.Element])


def _style(element: ET.Element, parent: dict[str, str], ctx: _Ctx) -> dict[str, str]:
    # Cascade order: inherited < presentation attributes < type rule < class rules < style="".
    style = {k: v for k, v in parent.items() if k in _INHERITED}
    for key, value in element.attrib.items():
        if "}" not in key:
            style[key] = value
    style.update(ctx.defs.classes.get(_local(element.tag), {}))
    for cls in (element.get("class") or "").split():
        style.update(ctx.defs.classes.get(f".{cls}", {}))
    style.update(_style_map(element))
    for key in ("fill", "stroke"):
        if style.get(key, "").strip().lower() == "currentcolor":
            style[key] = style.get("color", "black")
    # opacity does not inherit in SVG, but a group's opacity applies to its children.
    style["_opacity"] = str(_opacity(parent.get("_opacity")) * _opacity(style.get("opacity")))
    return style


def _emu(ctx: _Ctx, x: float, y: float) -> tuple[int, int]:
    return round(x * ctx.scale + ctx.offset[0]), round(y * ctx.scale + ctx.offset[1])


def _fill_xml(
    ctx: _Ctx,
    paint: str | None,
    alpha: float,
    *,
    shape_bbox: tuple[float, float],
    unreadable: str | None = None,
) -> str:
    """DrawingML paint; a colour this converter cannot read is counted and drawn as
    ``unreadable`` (SVG's initial value: black for a fill, nothing for a stroke)."""
    gid = _url_id(paint)
    if gid is not None:
        grad = ctx.defs.gradients.get(gid)
        if grad is None:
            ctx.report.degraded["paint-server"] += 1
            return "<a:noFill/>"
        if not grad.stops:  # SVG: a gradient without stops paints nothing
            return "<a:noFill/>"
        if len(grad.stops) == 1:  # SVG: a single stop paints solid in that stop's color
            _off, color, stop_alpha = grad.stops[0]
            alpha_xml = _alpha_xml(alpha * stop_alpha)
            return f'<a:solidFill><a:srgbClr val="{color}">{alpha_xml}</a:srgbClr></a:solidFill>'
        return _gradient_xml(grad, alpha, shape_bbox)
    color = _color(paint) if paint is not None else "000000"
    if color is None and not _is_no_paint(paint):
        ctx.report.degraded["unreadable-color"] += 1
        color = unreadable
        paint = None
    if color is None:
        return "<a:noFill/>"
    alpha_xml = _alpha_xml(alpha * _rgba_alpha(paint))
    return f'<a:solidFill><a:srgbClr val="{color}">{alpha_xml}</a:srgbClr></a:solidFill>'


def _alpha_xml(alpha: float) -> str:
    return "" if alpha >= 0.999 else f'<a:alpha val="{round(max(0.0, alpha) * 100000)}"/>'


def _gradient_xml(grad: _Gradient, alpha: float, bbox: tuple[float, float]) -> str:
    stops = "".join(
        f'<a:gs pos="{round(off * 100000)}"><a:srgbClr val="{color}">{_alpha_xml(a * alpha)}'
        "</a:srgbClr></a:gs>"
        for off, color, a in sorted(grad.stops, key=lambda s: s[0])
    )
    attrs = grad.attrs
    if grad.kind == "linear":
        x1 = _length(attrs.get("x1"), 1.0, 0.0)
        y1 = _length(attrs.get("y1"), 1.0, 0.0)
        x2 = _length(attrs.get("x2"), 1.0, 1.0)
        y2 = _length(attrs.get("y2"), 1.0, 0.0)
        w, h = bbox if attrs.get("gradientUnits") != "userSpaceOnUse" else (1.0, 1.0)
        ang = math.degrees(math.atan2((y2 - y1) * h, (x2 - x1) * w)) % 360
        return (
            f'<a:gradFill rotWithShape="1"><a:gsLst>{stops}</a:gsLst>'
            f'<a:lin ang="{round(ang * 60000)}" scaled="0"/></a:gradFill>'
        )
    cx = _length(attrs.get("cx"), 1.0, 0.5)
    cy = _length(attrs.get("cy"), 1.0, 0.5)
    left, top = round(cx * 100000), round(cy * 100000)
    return (
        f'<a:gradFill rotWithShape="1"><a:gsLst>{stops}</a:gsLst><a:path path="circle">'
        f'<a:fillToRect l="{left}" t="{top}" r="{100000 - left}" b="{100000 - top}"/>'
        "</a:path></a:gradFill>"
    )


def _marker_end_xml(ctx: _Ctx, style: dict[str, str], prop: str, tag: str) -> str:
    """``marker-start`` / ``marker-end`` as a DrawingML line end (triangle, or open arrow)."""
    ref = _url_id(style.get(f"marker-{prop}"))
    marker = ctx.ids.get(ref) if ref else None
    if marker is None or _local(marker.tag) != "marker":
        return ""
    if _float(marker.get("markerWidth"), 3.0) <= 0 or _float(marker.get("markerHeight"), 3.0) <= 0:
        return ""  # SVG: a zero-sized marker viewport renders nothing
    # Marker content inherits from the marker, not from the line that references it.
    marker_style = _style(marker, {"_opacity": "1"}, ctx)
    filled = any(
        (_style(el, marker_style, ctx).get("fill") or "").strip() != "none"
        for el in marker.iter()
        if _local(el.tag) in ("path", "polygon", "polyline", "circle", "ellipse", "rect")
    )
    size = _float(marker.get("markerWidth"), 3.0)
    width = "sm" if size <= 3 else "med" if size <= 6 else "lg"
    kind = "triangle" if filled else "arrow"
    return f'<a:{tag} type="{kind}" w="{width}" len="{width}"/>'


def _line_xml(ctx: _Ctx, style: dict[str, str], scale: float) -> str:
    stroke = style.get("stroke")
    if stroke is None or stroke.strip() == "none":
        if any(_url_id(style.get(f"marker-{prop}")) for prop in ("start", "mid", "end")):
            ctx.report.degraded["marker"] += 1  # a line end needs a visible line
        return "<a:ln><a:noFill/></a:ln>"
    width_emu = max(1, round(_float(style.get("stroke-width"), 1.0) * scale * ctx.scale))
    alpha = _opacity(style.get("stroke-opacity")) * _opacity(style.get("_opacity"))
    paint = _fill_xml(ctx, stroke, alpha, shape_bbox=(1.0, 1.0))
    dash = ""
    if (style.get("stroke-dasharray") or "none").strip() not in ("none", ""):
        dash = '<a:prstDash val="dash"/>'
    cap = {"round": "rnd", "square": "sq"}.get(style.get("stroke-linecap", ""), "flat")
    join = "<a:round/>" if style.get("stroke-linejoin") == "round" else ""
    if _url_id(style.get("marker-mid")):  # "none" is no marker, not a lost one
        ctx.report.degraded["marker-mid"] += 1
    ends = _marker_end_xml(ctx, style, "start", "headEnd") + _marker_end_xml(
        ctx, style, "end", "tailEnd"
    )
    return f'<a:ln w="{width_emu}" cap="{cap}">{paint}{dash}{join}{ends}</a:ln>'


def _effect_xml(ctx: _Ctx, style: dict[str, str]) -> str:
    fid = _url_id(style.get("filter"))
    if fid is None:
        return "<a:effectLst/>"
    shadow = ctx.defs.shadows.get(fid)
    if shadow is None:
        ctx.report.degraded["filter"] += 1
        return "<a:effectLst/>"
    blur = round(shadow.std * 2 * ctx.scale)
    dist = round(math.hypot(shadow.dx, shadow.dy) * ctx.scale)
    direction = round((math.degrees(math.atan2(shadow.dy, shadow.dx)) % 360) * 60000)
    return (
        f'<a:effectLst><a:outerShdw blurRad="{blur}" dist="{dist}" dir="{direction}" '
        f'algn="ctr" rotWithShape="0"><a:srgbClr val="{shadow.color}">{_alpha_xml(shadow.alpha)}'
        "</a:srgbClr></a:outerShdw></a:effectLst>"
    )


def _set_sppr(
    shape: Any, geometry_xml: str | None, fill_xml: str, line_xml: str, effect_xml: str
) -> None:
    """Rewrite the shape's spPr children after xfrm: geometry, fill, line, effects."""
    from pptx.oxml import parse_xml

    sp_pr = shape._element.spPr  # pyright: ignore[reportPrivateUsage]
    xfrm = sp_pr.find(f"{{{_A}}}xfrm")
    old_geom = sp_pr.find(f"{{{_A}}}prstGeom")
    keep_geom = old_geom if geometry_xml is None else None
    for child in list(sp_pr):
        if child is not xfrm and child is not keep_geom:
            sp_pr.remove(child)
    parts = [fill_xml, line_xml, effect_xml]
    if geometry_xml is not None:
        parts.insert(0, geometry_xml)
    for xml in parts:
        sp_pr.append(parse_xml(_with_ns(xml)))
    style_el = shape._element.find(
        "{http://schemas.openxmlformats.org/presentationml/2006/main}style"
    )  # pyright: ignore[reportPrivateUsage]
    if style_el is not None:
        shape._element.remove(style_el)  # pyright: ignore[reportPrivateUsage]


def _with_ns(xml: str) -> str:
    """Declare the DrawingML namespace on the fragment's root element."""
    match = re.match(r"<(a:\w+)", xml)
    if not match:
        return xml
    return xml.replace(match.group(0), f'{match.group(0)} xmlns:a="{_A}"', 1)


def _custom_geometry(
    segs: list[Seg], m: Matrix, ctx: _Ctx
) -> tuple[str, tuple[int, int, int, int]] | None:
    pts_emu: list[tuple[str, list[tuple[int, int]]]] = []
    xs: list[int] = []
    ys: list[int] = []
    for op, coords in segs:
        pairs = [_emu(ctx, *_apply(m, coords[j], coords[j + 1])) for j in range(0, len(coords), 2)]
        pts_emu.append((op, pairs))
        for px, py in pairs:
            xs.append(px)
            ys.append(py)
    if not xs:
        return None
    left, top = min(xs), min(ys)
    width, height = max(1, max(xs) - left), max(1, max(ys) - top)

    def pt(p: tuple[int, int]) -> str:
        return f'<a:pt x="{p[0] - left}" y="{p[1] - top}"/>'

    body: list[str] = []
    for op, pairs in pts_emu:
        if op == "M":
            body.append(f"<a:moveTo>{pt(pairs[0])}</a:moveTo>")
        elif op == "L":
            body.append(f"<a:lnTo>{pt(pairs[0])}</a:lnTo>")
        elif op == "C":
            body.append(f"<a:cubicBezTo>{''.join(pt(p) for p in pairs)}</a:cubicBezTo>")
        else:
            body.append("<a:close/>")
    geom = (
        "<a:custGeom><a:avLst/><a:gdLst/><a:ahLst/><a:cxnLst/>"
        '<a:rect l="0" t="0" r="r" b="b"/>'
        f'<a:pathLst><a:path w="{width}" h="{height}">{"".join(body)}</a:path></a:pathLst>'
        "</a:custGeom>"
    )
    return geom, (left, top, width, height)


def _box_from_local(
    m: Matrix, ctx: _Ctx, x: float, y: float, w: float, h: float
) -> tuple[int, int, int, int, float]:
    """EMU (left, top, width, height, rotation) of a local axis-aligned box under ``m``."""
    sx, sy, rot = _decompose(m)
    cx, cy = _apply(m, x + w / 2, y + h / 2)
    cxe, cye = _emu(ctx, cx, cy)
    we, he = max(1, round(w * sx * ctx.scale)), max(1, round(h * sy * ctx.scale))
    return cxe - we // 2, cye - he // 2, we, he, rot


def _name(shape: Any, element: ET.Element) -> None:
    ident = element.get("id")
    if ident:
        shape.name = ident[:120]


def _image_size(data: bytes) -> tuple[int, int] | None:
    from PIL import Image

    try:
        with Image.open(BytesIO(data)) as probe:
            return probe.size
    except Exception:  # noqa: BLE001 - any undecodable payload is a skipped image
        return None


def _viewport_matrix(
    el: ET.Element, outer: tuple[float, float]
) -> tuple[Matrix, tuple[float, float]]:
    """A nested ``<svg>``'s x/y offset and viewBox scaling (``meet`` alignment honoured),
    and the size its children resolve percentages against. Width and height default to
    100% of the ``outer`` viewport, as in SVG."""
    ow, oh = outer
    x, y = _length(el.get("x"), ow), _length(el.get("y"), oh)
    box = [_float(v) for v in re.split(r"[\s,]+", (el.get("viewBox") or "").strip()) if v]
    w, h = _length(el.get("width"), ow, ow), _length(el.get("height"), oh, oh)
    if len(box) != 4 or box[2] <= 0 or box[3] <= 0 or w <= 0 or h <= 0:
        return (1.0, 0.0, 0.0, 1.0, x, y), (w, h)
    vx, vy, vw, vh = box
    sx, sy = w / vw, h / vh
    par = (el.get("preserveAspectRatio") or "xMidYMid meet").split()
    if par[0] != "none":
        s = max(sx, sy) if len(par) > 1 and par[1] == "slice" else min(sx, sy)
        ax = 0.0 if "xMin" in par[0] else 1.0 if "xMax" in par[0] else 0.5
        ay = 0.0 if "YMin" in par[0] else 1.0 if "YMax" in par[0] else 0.5
        x += (w - vw * s) * ax
        y += (h - vh * s) * ay
        sx = sy = s
    return (sx, 0.0, 0.0, sy, x - vx * sx, y - vy * sy), (vw, vh)


def _place_image(
    el: ET.Element, size: tuple[int, int], viewport: tuple[float, float]
) -> tuple[tuple[float, float, float, float], tuple[float, float, float, float]]:
    """(x, y, w, h) box and (left, top, right, bottom) crop for ``preserveAspectRatio``."""
    iw, ih = size
    vw, vh = viewport
    x, y = _length(el.get("x"), vw), _length(el.get("y"), vh)
    w, h = _length(el.get("width"), vw), _length(el.get("height"), vh)
    if w <= 0 or h <= 0:
        w, h = float(iw), float(ih)
    par = (el.get("preserveAspectRatio") or "xMidYMid meet").split()
    box_ratio, img_ratio = w / h, iw / ih
    no_crop = (0.0, 0.0, 0.0, 0.0)
    if par[0] == "none" or abs(box_ratio - img_ratio) <= 1e-3:
        return (x, y, w, h), no_crop
    align = par[0]
    # Share of the slack that goes before the image: Min 0, Mid 1/2, Max 1.
    ax = 0.0 if "xMin" in align else 1.0 if "xMax" in align else 0.5
    ay = 0.0 if "YMin" in align else 1.0 if "YMax" in align else 0.5
    if len(par) > 1 and par[1] == "slice":
        if img_ratio > box_ratio:
            f = 1 - box_ratio / img_ratio
            return (x, y, w, h), (f * ax, 0.0, f * (1 - ax), 0.0)
        f = 1 - img_ratio / box_ratio
        return (x, y, w, h), (0.0, f * ay, 0.0, f * (1 - ay))
    if img_ratio > box_ratio:  # meet: shrink the box to the image
        nh = w / img_ratio
        return (x, y + (h - nh) * ay, w, nh), no_crop
    nw = h * img_ratio
    return (x + (w - nw) * ax, y, nw, h), no_crop


class _Writer:
    def __init__(self, ctx: _Ctx, viewport: tuple[float, float]) -> None:
        self.ctx = ctx
        self.active_uses: list[str] = []  # ``<use>`` chain being expanded, to stop cycles
        self.use_budget = _MAX_USE_ELEMENTS
        self.use_cost: dict[str, int] = {}  # elements under each <use> target, counted once
        self.depth = 0
        self.viewport = viewport  # user-unit size that percentages resolve against

    # Lengths ------------------------------------------------------------------
    def _x(self, el: ET.Element, name: str) -> float:
        return _length(el.get(name), self.viewport[0])

    def _y(self, el: ET.Element, name: str) -> float:
        return _length(el.get(name), self.viewport[1])

    def _diagonal(self, el: ET.Element, name: str) -> float:
        """A radius: percentages are of the viewport's normalised diagonal, as in SVG."""
        return _length(el.get(name), math.hypot(*self.viewport) / math.sqrt(2))

    # Containers ---------------------------------------------------------------
    def walk(
        self,
        element: ET.Element,
        shapes: SlideShapes | GroupShapes,
        m: Matrix,
        style: dict[str, str],
    ) -> None:
        for child in element:
            self.visit(child, shapes, m, style)

    def visit(
        self, el: ET.Element, shapes: SlideShapes | GroupShapes, m: Matrix, parent: dict[str, str]
    ) -> None:
        tag = _local(el.tag)
        if tag in _SKIP_TAGS:
            return
        if self.depth >= _MAX_NESTING:  # <use> can nest a valid file past the static check
            raise SvgConversionError(
                detail=f"SVG nests elements more than {_MAX_NESTING} deep.", route=_ROUTE
            )
        self.depth += 1
        try:
            self._visit(el, tag, shapes, m, parent)
        finally:
            self.depth -= 1

    def _visit(
        self,
        el: ET.Element,
        tag: str,
        shapes: SlideShapes | GroupShapes,
        m: Matrix,
        parent: dict[str, str],
    ) -> None:
        style = _style(el, parent, self.ctx)
        if style.get("display") == "none":
            return
        if style.get("visibility") in ("hidden", "collapse") and tag not in ("g", "a", "svg"):
            return  # a hidden group's children may still set visibility="visible"
        local = _mul(m, _parse_transform(el.get("transform")))
        self.count_lost_effects(el, tag, style, local)
        if tag in ("g", "a"):
            self._group(el, shapes, local, style)
            return
        if tag == "svg":  # nested viewport: positioned and scaled, not clipped
            sized = [el.get(k) for k in ("width", "height") if el.get(k) is not None]
            if any(_float(v) <= 0 for v in sized):  # SVG: an explicit zero size renders nothing
                return
            matrix, inner = _viewport_matrix(el, self.viewport)
            outer, self.viewport = self.viewport, inner
            try:
                self.walk(el, shapes, _mul(local, matrix), style)
            finally:
                self.viewport = outer
            return
        if tag in _UNSUPPORTED_TAGS:
            self.ctx.report.degraded[tag] += 1
            return
        handler = {
            "rect": self.rect,
            "circle": self.ellipse,
            "ellipse": self.ellipse,
            "line": self.line,
            "path": self.path,
            "polygon": self.path,
            "polyline": self.path,
            "text": self.text,
            "image": self.image,
            "use": self.use,
        }.get(tag)
        if handler is None:
            self.ctx.report.degraded[f"element:{tag}"] += 1
            return
        handler(el, shapes, local, style)

    def _group(
        self, el: ET.Element, shapes: SlideShapes | GroupShapes, m: Matrix, style: dict[str, str]
    ) -> None:
        if not (el.get("id") and any(True for _ in el)):
            self.walk(el, shapes, m, style)
            return
        group = shapes.add_group_shape()
        _name(group, el)
        self.walk(el, group.shapes, m, style)
        if len(group.shapes) == 0:  # every child was skipped: leave no empty group behind
            element: Any = group._element  # pyright: ignore[reportPrivateUsage]
            element.getparent().remove(element)
            return
        self.ctx.report.groups += 1

    def count_lost_effects(
        self, el: ET.Element, tag: str, style: dict[str, str], m: Matrix
    ) -> None:
        """Effects this element carries that the deck will not show, counted, never silent."""
        lost = self.ctx.report.degraded
        if el.get("mask") or style.get("mask"):
            lost["mask"] += 1
        if style.get("clip-path") and tag != "image":
            lost["clip-path"] += 1
        if style.get("filter") and tag not in _SHADOWED_TAGS:
            lost["filter"] += 1
        a, b, c, d, _e, _f = m
        if tag in _BOXED_TAGS and (abs(a * c + b * d) > 1e-6 * (a * a + b * b + c * c + d * d)):
            lost["skew"] += 1
        elif tag in _BOXED_TAGS and a * d - b * c < 0:
            lost["mirror"] += 1

    def use(self, el: ET.Element, shapes: Any, m: Matrix, style: dict[str, str]) -> None:
        """Expand ``<use href="#id">`` in place: the reference inherits the use's style."""
        href = el.get("href") or el.get(_XLINK_HREF) or ""
        ref = href[1:] if href.startswith("#") else ""
        target = self.ctx.ids.get(ref)
        if target is None or ref in self.active_uses or len(self.active_uses) >= _MAX_USE_DEPTH:
            self.ctx.report.degraded["use"] += 1
            return
        cost = self.use_cost.get(ref)
        if cost is None:
            cost = self.use_cost[ref] = sum(1 for _ in target.iter())
        if cost > self.use_budget:  # the slide already drew its share through <use>
            self.ctx.report.degraded["use"] += 1
            return
        self.use_budget -= cost
        moved = _mul(m, (1.0, 0.0, 0.0, 1.0, self._x(el, "x"), self._y(el, "y")))
        self.active_uses.append(ref)
        try:
            if _local(target.tag) == "symbol":
                if target.get("viewBox"):
                    self.ctx.report.degraded["symbol-viewbox"] += 1
                self.walk(target, shapes, moved, style)
            else:
                self.visit(target, shapes, moved, style)
        finally:
            self.active_uses.pop()

    # Paint helpers ------------------------------------------------------------
    def _paint(
        self,
        shape: Any,
        style: dict[str, str],
        geom: str | None,
        m: Matrix,
        bbox: tuple[float, float],
    ) -> None:
        sx, sy, _ = _decompose(m)
        if geom is None:  # rect / circle / ellipse: SVG draws markers only on lines and paths
            style = {k: v for k, v in style.items() if not k.startswith("marker-")}
        alpha = _opacity(style.get("fill-opacity")) * _opacity(style.get("_opacity"))
        fill = _fill_xml(self.ctx, style.get("fill"), alpha, shape_bbox=bbox, unreadable="000000")
        if _url_id(style.get("fill")) is None and style.get("fill", "").startswith("url"):
            fill = "<a:noFill/>"
        _set_sppr(
            shape,
            geom,
            fill,
            _line_xml(self.ctx, style, (sx + sy) / 2),
            _effect_xml(self.ctx, style),
        )
        if not shape.has_text_frame:
            return
        shape.text_frame.text = ""
        self.ctx.report.shapes += 1

    # Elements -----------------------------------------------------------------
    def rect(self, el: ET.Element, shapes: Any, m: Matrix, style: dict[str, str]) -> None:
        from pptx.enum.shapes import MSO_SHAPE

        x, y = self._x(el, "x"), self._y(el, "y")
        w, h = self._x(el, "width"), self._y(el, "height")
        if w <= 0 or h <= 0:
            return
        rx = self._x(el, "rx") if el.get("rx") else self._y(el, "ry")
        left, top, we, he, rot = _box_from_local(m, self.ctx, x, y, w, h)
        kind = MSO_SHAPE.ROUNDED_RECTANGLE if rx > 0 else MSO_SHAPE.RECTANGLE
        shape = shapes.add_shape(kind, left, top, we, he)
        if rx > 0:
            shape.adjustments[0] = min(0.5, rx / min(w, h))
        shape.rotation = rot
        _name(shape, el)
        self._paint(shape, style, None, m, (w, h))

    def ellipse(self, el: ET.Element, shapes: Any, m: Matrix, style: dict[str, str]) -> None:
        from pptx.enum.shapes import MSO_SHAPE

        cx, cy = self._x(el, "cx"), self._y(el, "cy")
        if _local(el.tag) == "circle":
            rx = ry = self._diagonal(el, "r")
        else:
            rx, ry = self._x(el, "rx"), self._y(el, "ry")
        if rx <= 0 or ry <= 0:
            return
        left, top, we, he, rot = _box_from_local(m, self.ctx, cx - rx, cy - ry, 2 * rx, 2 * ry)
        shape = shapes.add_shape(MSO_SHAPE.OVAL, left, top, we, he)
        shape.rotation = rot
        _name(shape, el)
        self._paint(shape, style, None, m, (2 * rx, 2 * ry))

    def line(self, el: ET.Element, shapes: Any, m: Matrix, style: dict[str, str]) -> None:
        segs: list[Seg] = [
            ("M", (self._x(el, "x1"), self._y(el, "y1"))),
            ("L", (self._x(el, "x2"), self._y(el, "y2"))),
        ]
        style = {**style, "fill": "none"}
        self._custom(el, shapes, m, style, segs)

    def path(self, el: ET.Element, shapes: Any, m: Matrix, style: dict[str, str]) -> None:
        tag = _local(el.tag)
        try:
            if tag == "path":
                segs = parse_path(el.get("d") or "")
            else:
                segs = points_path(el.get("points"), closed=tag == "polygon")
        except ValueError:
            self.ctx.report.degraded["bad-path-data"] += 1
            return
        if tag == "polyline" and "fill" not in el.attrib and "fill" not in _style_map(el):
            pass  # SVG fills open polylines too; inherited fill already resolved
        self._custom(el, shapes, m, style, segs)

    def _custom(
        self, el: ET.Element, shapes: Any, m: Matrix, style: dict[str, str], segs: list[Seg]
    ) -> None:
        from pptx.enum.shapes import MSO_SHAPE

        built = _custom_geometry(segs, m, self.ctx)
        if built is None:
            return
        geom, (left, top, width, height) = built
        shape = shapes.add_shape(MSO_SHAPE.RECTANGLE, left, top, width, height)
        _name(shape, el)
        xs = [c[j] for _, c in segs for j in range(0, len(c), 2)]
        ys = [c[j] for _, c in segs for j in range(1, len(c), 2)]
        if xs and (max(xs) - min(xs) == 0 or max(ys) - min(ys) == 0):
            style = self._drop_bbox_gradients(style)
        bbox = (width / self.ctx.scale, height / self.ctx.scale)
        # The geometry is already transformed; m still scales the stroke width.
        self._paint(shape, style, geom, m, bbox)

    def _drop_bbox_gradients(self, style: dict[str, str]) -> dict[str, str]:
        """A zero-width or zero-height shape cannot use a bounding-box gradient: the SVG
        spec (and every browser, Flow's editor included) paints nothing there."""
        out = dict(style)
        for key in ("fill", "stroke"):
            grad = self.ctx.defs.gradients.get(_url_id(out.get(key)) or "")
            if grad is not None and grad.attrs.get("gradientUnits") != "userSpaceOnUse":
                out[key] = "none"
        return out

    def image(self, el: ET.Element, shapes: Any, m: Matrix, style: dict[str, str]) -> None:
        href = el.get("href") or el.get(_XLINK_HREF) or ""
        data = self._image_bytes(href)
        if data is None:
            self.ctx.report.skipped_images.append(
                href[:80] if not href.startswith("data:") else "data:…"
            )
            return
        size = _image_size(data)
        if size is None:
            self.ctx.report.skipped_images.append("undecodable")
            return
        box, crop = _place_image(el, size, self.viewport)
        left, top, we, he, rot = _box_from_local(m, self.ctx, *box)
        try:
            pic = shapes.add_picture(BytesIO(data), left, top, we, he)
        except Exception:  # noqa: BLE001 - a format PowerPoint cannot hold (e.g. WebP)
            self.ctx.report.skipped_images.append("unsupported-format")
            return
        pic.crop_left, pic.crop_top, pic.crop_right, pic.crop_bottom = crop
        pic.rotation = rot
        _name(pic, el)
        self._clip_picture(pic, style, min(box[2], box[3]))
        alpha = _opacity(style.get("_opacity"))
        if alpha < 0.999:
            from pptx.oxml import parse_xml

            blip = pic._element.blipFill.blip  # pyright: ignore[reportPrivateUsage]
            blip.append(parse_xml(f'<a:alphaModFix xmlns:a="{_A}" amt="{round(alpha * 100000)}"/>'))
        self.ctx.report.pictures += 1

    def _clip_picture(self, pic: Any, style: dict[str, str], short_side: float) -> None:
        """A single-rect clip path becomes the picture's rounded-rectangle geometry."""
        from pptx.enum.shapes import MSO_SHAPE
        from pptx.oxml import parse_xml

        clip = _url_id(style.get("clip-path"))
        if clip is None:
            return
        radius = self.ctx.defs.clip_radius.get(clip)
        if radius is None:
            self.ctx.report.degraded["clip-path"] += 1
            return
        if radius <= 0 or short_side <= 0:
            return
        pic.auto_shape_type = MSO_SHAPE.ROUNDED_RECTANGLE
        av_lst = pic._element.spPr.find(f"{{{_A}}}prstGeom/{{{_A}}}avLst")  # pyright: ignore[reportPrivateUsage]
        if av_lst is not None:
            adj = round(min(0.5, radius / short_side) * 100000)
            av_lst.append(parse_xml(f'<a:gd xmlns:a="{_A}" name="adj" fmla="val {adj}"/>'))

    def _image_bytes(self, href: str) -> bytes | None:
        if href.startswith("data:"):
            header, _, payload = href.partition(",")
            if ";base64" not in header:
                return None
            try:
                return base64.b64decode(payload, validate=False)
            except (binascii.Error, ValueError):
                return None
        if not href or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", href):
            return None  # remote or other scheme: never fetched
        windows = PureWindowsPath(href)
        if href[0] in "/\\" or windows.drive or windows.root or PurePosixPath(href).is_absolute():
            # //host/share or \\host\share is a UNC path on Windows, and resolving it can open
            # an SMB connection; refuse every rooted reference before touching the filesystem.
            return None
        candidate = (self.ctx.svg_dir / href).resolve()
        if not candidate.is_relative_to(self.ctx.svg_dir) or not candidate.is_file():
            return None
        try:
            return candidate.read_bytes()
        except OSError:
            return None

    # Text ---------------------------------------------------------------------
    def text(self, el: ET.Element, shapes: Any, m: Matrix, style: dict[str, str]) -> None:
        self.ctx.report.text_elements_in += 1
        lines, start = _text_lines(el, style, self.ctx)
        if not any(run.text.strip() for line in lines for run in line.runs):
            return
        _emit_text(el, shapes, m, style, lines, start, self.ctx)


@dataclass
class _Run:
    text: str
    style: dict[str, str]


@dataclass
class _Line:
    runs: list[_Run]
    dy: float = 0.0  # advance from the previous line's baseline (user units)


class _LineBuilder:
    """Splits a ``<text>`` into lines and runs, tracking the pen's vertical position.

    A ``tspan`` with ``y``, or with ``x`` plus a non-zero ``dy``, starts a new line. Any other
    ``dy`` moves the baseline for the rest of the line (SVG ``dy`` is cumulative): Flow writes
    superscripts as ``<tspan dy="-11" font-size="22">60</tspan><tspan dy="11">Co``.
    """

    def __init__(self, el: ET.Element, ctx: _Ctx) -> None:
        self.ctx = ctx
        self.lines: list[_Line] = [_Line(runs=[])]
        self.x = _float(el.get("x"))
        self.y = _float(el.get("y"))
        self.shift = 0.0  # offset of the pen from the current line's baseline
        self.start: tuple[float, float] | None = None  # pen where the first visible text sits

    def add(self, text: str | None, style: dict[str, str]) -> None:
        if not text:
            return
        collapsed = re.sub(r"\s+", " ", text)
        if self.start is None and collapsed.strip():
            self.start = (self.x, self.y)
        if collapsed:
            run_style = {**style, "_shift": str(self.shift)} if self.shift else style
            self.lines[-1].runs.append(_Run(collapsed, run_style))

    def move(self, span: ET.Element) -> None:
        if span.get("x") is not None:
            self.x = _float(span.get("x"))
        dy = _float(span.get("dy"))
        new_line = span.get("y") is not None or (span.get("x") is not None and dy != 0)
        if not new_line:
            self.shift += dy
            return
        target = (_float(span.get("y")) if span.get("y") is not None else self.y + self.shift) + dy
        advance = target - self.y
        self.y, self.shift = target, 0.0
        if self.lines[-1].runs:
            self.lines.append(_Line(runs=[], dy=advance))

    def span(self, child: ET.Element, parent: dict[str, str]) -> None:
        self.move(child)
        child_style = _style(child, parent, self.ctx)
        self.add(child.text, child_style)
        self.children(child, child_style)

    def children(self, el: ET.Element, style: dict[str, str]) -> None:
        for child in el:  # nested tspans and links: flatten, keeping their baseline moves
            tag = _local(child.tag)
            if tag in ("tspan", "a") and _style(child, style, self.ctx).get("display") == "none":
                pass  # the hidden span and its children are skipped; its tail still follows
            elif tag in ("tspan", "a"):
                self.span(child, style)
            elif tag not in ("title", "desc"):  # textPath and the like: text not carried
                self.ctx.report.degraded[f"text:{tag}"] += 1
            self.add(child.tail, style)


def _text_lines(
    el: ET.Element, style: dict[str, str], ctx: _Ctx
) -> tuple[list[_Line], tuple[float, float]]:
    """Lines of runs, and the position (x, baseline y) of the first visible text."""
    builder = _LineBuilder(el, ctx)
    builder.add(el.text, style)
    builder.children(el, style)
    lines = builder.lines
    for line in lines:
        if line.runs:
            line.runs[0].text = line.runs[0].text.lstrip()
            line.runs[-1].text = line.runs[-1].text.rstrip()
    start = builder.start or (_float(el.get("x")), _float(el.get("y")))
    return [line for line in lines if any(r.text for r in line.runs)], start


def _font_px(style: dict[str, str], default: float = 16.0) -> float:
    return _length(style.get("font-size"), default, default) or default


def _families(style: dict[str, str]) -> tuple[str | None, str | None]:
    names = [n.strip().strip("'\"") for n in (style.get("font-family") or "").split(",")]
    names = [n for n in names if n and n.lower() not in _GENERIC_FONTS]
    if not names:
        return None, None
    latin = next((n for n in names if not _CJK_FONT_HINTS.search(n)), names[0])
    east = next((n for n in names if _CJK_FONT_HINTS.search(n)), names[0])
    return latin, east


def _char_em(ch: str) -> float:
    o = ord(ch)
    if (
        0x2E80 <= o <= 0x9FFF
        or 0xAC00 <= o <= 0xD7AF
        or 0xFF00 <= o <= 0xFFEF
        or 0x3000 <= o <= 0x303F
    ):
        return 1.0
    if ch in "il.,:;'|!":
        return 0.3
    if ch.isupper() or ch in "mwMW@%":
        return 0.72
    return 0.56


def _line_width(line: _Line) -> float:
    total = 0.0
    for run in line.runs:
        size = _font_px(run.style)
        spacing = _float(run.style.get("letter-spacing"), 0.0)
        total += sum(_char_em(ch) * size + spacing for ch in run.text)
    return total


# SVG writing-mode -> DrawingML bodyPr@vert (columns right-to-left / left-to-right).
_VERTICAL_MODES = {
    "vertical-rl": "eaVert",
    "tb-rl": "eaVert",
    "tb": "eaVert",
    "vertical-lr": "mongolianVert",
}


def _vertical_box(
    x: float,
    y: float,
    anchor: str,
    lines: list[_Line],
    first_size: float,
    pitch: float,
    vert: str,
) -> tuple[float, float, float, float]:
    """Box for a vertical ``<text>``: ``x`` is the first column's centre, ``y`` where it starts."""

    def column(line: _Line) -> float:
        return sum(
            (_font_px(r.style) + _float(r.style.get("letter-spacing"), 0.0)) * len(r.text)
            for r in line.runs
        )

    length = max(column(ln) for ln in lines)
    length += first_size * 0.3
    width = first_size * 1.1 + pitch * (len(lines) - 1)
    left = x - first_size * 0.55 - (pitch * (len(lines) - 1) if vert == "eaVert" else 0.0)
    top = {"middle": y - length / 2, "end": y - length}.get(anchor, y)
    return left, top, width, length


def _emit_text(  # noqa: PLR0913, PLR0915
    el: ET.Element,
    shapes: Any,
    m: Matrix,
    style: dict[str, str],
    lines: list[_Line],
    start: tuple[float, float],
    ctx: _Ctx,
) -> None:
    from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
    from pptx.util import Emu, Pt

    first_size = max(_font_px(r.style) for r in lines[0].runs)
    advances = [ln.dy for ln in lines[1:] if ln.dy > 0]
    line_pitch = sorted(advances)[len(advances) // 2] if advances else first_size * 1.2
    anchor = style.get("text-anchor", "start")
    x, y = start
    vert = _VERTICAL_MODES.get((style.get("writing-mode") or "").strip())
    if vert:
        local_box = _vertical_box(x, y, anchor, lines, first_size, line_pitch, vert)
    else:
        width = max(_line_width(ln) for ln in lines) * 1.08 + first_size * 0.6
        ascent = first_size * 0.9
        height = ascent + first_size * 0.32 + line_pitch * (len(lines) - 1)
        left_local = {"middle": x - width / 2, "end": x - width}.get(anchor, x)
        local_box = (left_local, y - ascent, width, height)
    left, top, we, he, rot = _box_from_local(m, ctx, *local_box)
    box = shapes.add_textbox(left, top, we, he)
    box.rotation = rot
    _name(box, el)
    frame = box.text_frame
    frame.word_wrap = False
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.vertical_anchor = MSO_ANCHOR.TOP
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = Emu(0)
    if vert:
        frame._txBody.bodyPr.set("vert", vert)  # pyright: ignore[reportPrivateUsage]
    sx, _sy, _ = _decompose(m)
    align = {"middle": PP_ALIGN.CENTER, "end": PP_ALIGN.RIGHT}.get(anchor, PP_ALIGN.LEFT)
    for index, line in enumerate(lines):
        para = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        para.alignment = align
        para.line_spacing = Pt(line_pitch * sx * ctx.scale / _EMU_PER_PT)
        for run_src in line.runs:
            run = para.add_run()
            run.text = run_src.text
            _style_run(run, run_src.style, sx, ctx)
    ctx.report.text_boxes += 1


def _run_color(run: Any, style: dict[str, str], ctx: _Ctx) -> None:
    from pptx.dml.color import RGBColor
    from pptx.oxml import parse_xml

    paint = style.get("fill")
    color = _color(paint) if paint is not None else "000000"
    gid = _url_id(paint)
    if gid is not None:
        grad = ctx.defs.gradients.get(gid)
        color = grad.stops[0][1] if grad else "000000"
        ctx.report.degraded["text-gradient"] += 1
    if (paint or "").strip() in ("none", "transparent"):  # explicit no-fill, not theme color
        run.font.fill.background()
        return
    if not color:  # a paint this converter cannot read: leave the run visible (theme color)
        if gid is None and not _is_no_paint(paint):
            ctx.report.degraded["unreadable-color"] += 1
        return
    run.font.color.rgb = RGBColor(int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16))
    alpha = _opacity(style.get("fill-opacity")) * _opacity(style.get("_opacity"))
    if gid is None and paint is not None:
        alpha *= _rgba_alpha(paint)
    clr = run._r.get_or_add_rPr().find(f"{{{_A}}}solidFill/{{{_A}}}srgbClr")  # pyright: ignore[reportPrivateUsage]
    if alpha < 0.999 and clr is not None:
        clr.append(parse_xml(f'<a:alpha xmlns:a="{_A}" val="{round(alpha * 100000)}"/>'))


def _run_typefaces(r_pr: Any, style: dict[str, str]) -> None:
    from pptx.oxml import parse_xml

    latin, east = _families(style)
    for tag, face in (("latin", latin), ("ea", east), ("cs", latin)):
        if not face:
            continue
        existing = r_pr.find(f"{{{_A}}}{tag}")
        if existing is not None:
            r_pr.remove(existing)
        r_pr.append(parse_xml(f'<a:{tag} xmlns:a="{_A}" typeface="{_xml_attr(face)}"/>'))


def _baseline_percent(style: dict[str, str]) -> int:
    """DrawingML ``baseline`` (1/1000 % of the run's size): ``baseline-shift`` or a ``dy`` move."""
    keyword = (style.get("baseline-shift") or "").strip()
    if keyword == "super":
        return 30000
    if keyword == "sub":
        return -25000
    if keyword.endswith("%"):
        return max(-100000, min(100000, round(_float(keyword[:-1]) * 1000)))
    raised = _float(keyword) if keyword else -_float(style.get("_shift"))
    if not raised:
        return 0
    return max(-100000, min(100000, round(raised / _font_px(style) * 100000)))


def _style_run(run: Any, style: dict[str, str], scale: float, ctx: _Ctx) -> None:
    from pptx.util import Pt

    font = run.font
    size_pt = _font_px(style) * scale * ctx.scale / _EMU_PER_PT
    baseline = _baseline_percent(style)
    if baseline:  # PowerPoint draws a shifted run at 2/3 size; SVG already sized it
        size_pt /= _SHIFTED_RUN_SCALE
        baseline = round(baseline * _SHIFTED_RUN_SCALE)
    font.size = Pt(max(1.0, size_pt))
    weight = (style.get("font-weight") or "400").strip()
    font.bold = weight in ("bold", "bolder") or (weight.isdigit() and int(weight) >= 600)
    font.italic = style.get("font-style") in ("italic", "oblique")
    _run_color(run, style, ctx)
    r_pr = run._r.get_or_add_rPr()  # pyright: ignore[reportPrivateUsage]
    spacing = _float(style.get("letter-spacing"), 0.0)
    if spacing:
        r_pr.set("spc", str(round(spacing * scale * ctx.scale / _EMU_PER_PT * 100)))
    if baseline:
        r_pr.set("baseline", str(baseline))
    _run_typefaces(r_pr, style)


def _xml_attr(value: str) -> str:
    return (
        value.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")
    )


# ----------------------------------------------------------------------- entry point


def _iter_svgs(paths: list[Path]) -> Iterator[tuple[Path, ET.Element]]:
    for path in paths:
        yield path, _parse_svg(path)


_MIN_SLIDE_EMU, _MAX_SLIDE_EMU = 914_400, 51_206_400  # PowerPoint: 1 to 56 inches


def _slide_size(vw: float, vh: float) -> tuple[int, int]:
    """16:9-default width, height from the viewBox, both kept inside PowerPoint's limits."""
    width, height = float(_SLIDE_WIDTH_EMU), _SLIDE_WIDTH_EMU * vh / vw
    if height > _MAX_SLIDE_EMU:
        width, height = width * _MAX_SLIDE_EMU / height, float(_MAX_SLIDE_EMU)
    if height < _MIN_SLIDE_EMU:
        width, height = width * _MIN_SLIDE_EMU / height, float(_MIN_SLIDE_EMU)
    width = min(max(width, _MIN_SLIDE_EMU), _MAX_SLIDE_EMU)
    height = min(max(height, _MIN_SLIDE_EMU), _MAX_SLIDE_EMU)
    return round(width), round(height)


def _publish(data: bytes, output: Path) -> list[str]:
    """Write without replacing an existing file, even under a race; returns warnings."""
    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.with_name(f".{output.name}.{secrets.token_hex(4)}.tmp")
    try:
        temp.write_bytes(data)
    except OSError as exc:
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)
        raise SvgConversionError(detail=f"Cannot write {temp}: {exc}", route=_ROUTE) from exc
    try:
        os.link(temp, output)
    except FileExistsError as exc:
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)
        raise SvgConversionError(detail=f"Output already exists: {output}", route=_ROUTE) from exc
    except OSError:  # no hard links here: claim the name exclusively, then write it
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)
        try:
            with output.open("xb") as handle:
                handle.write(data)
        except FileExistsError as exc:
            raise SvgConversionError(
                detail=f"Output already exists: {output}", route=_ROUTE
            ) from exc
        except OSError as exc:
            with contextlib.suppress(OSError):
                output.unlink(missing_ok=True)
            raise SvgConversionError(detail=f"Cannot write {output}: {exc}", route=_ROUTE) from exc
        return []
    try:  # the deck is published; a leftover temporary name is only a warning
        temp.unlink(missing_ok=True)
    except OSError as exc:
        return [f"Deck written, but the temporary file {temp} could not be removed: {exc}"]
    return []


def convert_svgs_to_pptx(svgs: list[Path], output: Path) -> SvgPptxResult:
    """Convert each layered SVG into one native, editable slide of a new deck at ``output``."""
    if not svgs:
        raise SvgConversionError(detail="No SVG input given.", route=_ROUTE)
    if output.exists():
        raise SvgConversionError(detail=f"Output already exists: {output}", route=_ROUTE)
    if output.suffix.lower() != ".pptx":
        raise SvgConversionError(detail=f"Output must end in .pptx: {output}", route=_ROUTE)
    try:
        from pptx import Presentation
    except ImportError as exc:
        raise SvgConversionError(
            detail=f"`gflow image pptx` needs the optional [pptx] dependency: {exc}",
            route=_ROUTE,
            remediation_hint="Install it with: pip install 'gflow-cli[pptx]'",
        ) from exc

    report = SvgPptxResult(output_file=output)
    deck = Presentation()
    path = svgs[0]
    try:
        for path, root in _iter_svgs(svgs):
            _convert_one(deck, path, root, report)
        buffer = BytesIO()
        deck.save(buffer)
    except (OverflowError, RecursionError, ValueError, ZeroDivisionError) as exc:
        # Hostile or broken input (1e999, runaway nesting, a value PowerPoint cannot hold)
        # is a conversion error with its exit code, never a raw traceback.
        raise SvgConversionError(
            detail=f"Cannot convert {path}: {type(exc).__name__}: {exc}"[:500], route=_ROUTE
        ) from exc
    data = buffer.getvalue()
    report.warnings.extend(_publish(data, output))
    report.bytes = len(data)
    return report


def _check_nesting(path: Path, root: ET.Element) -> None:
    """Refuse a document nested deeper than the converter walks, before walking it."""
    stack = [(root, 1)]
    while stack:
        element, depth = stack.pop()
        if depth > _MAX_NESTING:
            raise SvgConversionError(
                detail=f"SVG {path} nests elements more than {_MAX_NESTING} deep.", route=_ROUTE
            )
        stack.extend((child, depth + 1) for child in element)


def _convert_one(deck: Any, path: Path, root: ET.Element, report: SvgPptxResult) -> None:
    """Draw one SVG as a new slide; the first SVG sets the deck's slide size."""
    from pptx.util import Emu

    _check_nesting(path, root)
    vx, vy, vw, vh = _view_box(root)
    if report.slides == 0:
        width, height = _slide_size(vw, vh)
        deck.slide_width, deck.slide_height = Emu(width), Emu(height)
    slide_w, slide_h = int(deck.slide_width), int(deck.slide_height)
    scale = min(slide_w / vw, slide_h / vh)
    off_x = (slide_w - vw * scale) / 2 - vx * scale
    off_y = (slide_h - vh * scale) / 2 - vy * scale
    if abs(vw / vh - slide_w / slide_h) > 0.01:
        report.warnings.append(f"{path.name}: aspect differs from the first slide; letterboxed.")
    ctx = _Ctx(
        svg_dir=path.parent.resolve(),
        defs=_collect_defs(root, report),
        scale=scale,
        offset=(off_x, off_y),
        report=report,
        ids={el.get("id", ""): el for el in root.iter() if el.get("id")},
    )
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    root_style = _style(root, {"_opacity": "1"}, ctx)
    writer = _Writer(ctx, (vw, vh))
    writer.count_lost_effects(root, "svg", root_style, _IDENTITY)
    if root_style.get("display") != "none":  # a hidden root leaves a blank slide
        writer.walk(root, slide.shapes, _IDENTITY, root_style)
    report.slides += 1
