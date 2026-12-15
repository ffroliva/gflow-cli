"""Transforms, viewports and placement: SVG user units to slide EMU."""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET

from gflow_cli.services.svg_pptx.context import Context
from gflow_cli.services.svg_pptx.model import Box
from gflow_cli.services.svg_pptx.units import NUMBER, length, to_float

Matrix = tuple[float, float, float, float, float, float]
IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

SLIDE_WIDTH_EMU = 12_192_000  # 13.333 in, PowerPoint's 16:9 default width
_MIN_SLIDE_EMU, _MAX_SLIDE_EMU = 914_400, 51_206_400  # PowerPoint: 1 to 56 inches


def mul(m1: Matrix, m2: Matrix) -> Matrix:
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


def apply(m: Matrix, x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return a * x + c * y + e, b * x + d * y + f


def _transform_step(name: str, v: list[float]) -> Matrix | None:
    """The matrix of one ``name(v...)`` transform function; ``None`` when it is not usable."""
    if name == "matrix" and len(v) == 6:
        return (v[0], v[1], v[2], v[3], v[4], v[5])
    if not v:
        return None
    if name == "translate":
        return (1.0, 0.0, 0.0, 1.0, v[0], v[1] if len(v) > 1 else 0.0)
    if name == "scale":
        return (v[0], 0.0, 0.0, v[1] if len(v) > 1 else v[0], 0.0, 0.0)
    if name == "rotate":
        rad = math.radians(v[0])
        cos, sin = math.cos(rad), math.sin(rad)
        rot: Matrix = (cos, sin, -sin, cos, 0.0, 0.0)
        if len(v) < 3:
            return rot
        return mul(mul((1.0, 0.0, 0.0, 1.0, v[1], v[2]), rot), (1.0, 0.0, 0.0, 1.0, -v[1], -v[2]))
    if name == "skewX":
        return (1.0, 0.0, math.tan(math.radians(v[0])), 1.0, 0.0, 0.0)
    if name == "skewY":
        return (1.0, math.tan(math.radians(v[0])), 0.0, 1.0, 0.0, 0.0)
    return None


def parse_transform(raw: str | None) -> Matrix:
    m = IDENTITY
    if not raw:
        return m
    for chunk in raw.split(")")[:-1]:  # "name(args" pieces; no regex backtracking
        head, _, args = chunk.rpartition("(")
        words = head.replace(",", " ").split()
        step = _transform_step(
            words[-1] if words else "", [to_float(x) for x in NUMBER.findall(args)]
        )
        if step is not None:
            m = mul(m, step)
    return m


def decompose(m: Matrix) -> tuple[float, float, float]:
    """(scale_x, scale_y, rotation_degrees) of a matrix without skew."""
    a, b, c, d, _e, _f = m
    sx = math.hypot(a, b)
    sy = (a * d - b * c) / sx if sx else math.hypot(c, d)
    return sx, abs(sy), math.degrees(math.atan2(b, a))


def emu(ctx: Context, x: float, y: float) -> tuple[int, int]:
    return round(x * ctx.scale + ctx.offset[0]), round(y * ctx.scale + ctx.offset[1])


def box_from_local(m: Matrix, ctx: Context, x: float, y: float, w: float, h: float) -> Box:
    """EMU box (and rotation) of a local axis-aligned box under ``m``."""
    sx, sy, rot = decompose(m)
    cx, cy = apply(m, x + w / 2, y + h / 2)
    cxe, cye = emu(ctx, cx, cy)
    we, he = max(1, round(w * sx * ctx.scale)), max(1, round(h * sy * ctx.scale))
    return Box(cxe - we // 2, cye - he // 2, we, he, rot)


def viewport_matrix(
    el: ET.Element, outer: tuple[float, float]
) -> tuple[Matrix, tuple[float, float]]:
    """A nested ``<svg>``'s x/y offset and viewBox scaling (``meet`` alignment honoured),
    and the size its children resolve percentages against. Width and height default to
    100% of the ``outer`` viewport, as in SVG."""
    ow, oh = outer
    x, y = length(el.get("x"), ow), length(el.get("y"), oh)
    box = [to_float(v) for v in re.split(r"[\s,]+", (el.get("viewBox") or "").strip()) if v]
    w, h = length(el.get("width"), ow, ow), length(el.get("height"), oh, oh)
    if len(box) != 4 or box[2] <= 0 or box[3] <= 0 or w <= 0 or h <= 0:
        return (1.0, 0.0, 0.0, 1.0, x, y), (w, h)
    vx, vy, vw, vh = box
    sx, sy = w / vw, h / vh
    par = _aspect_tokens(el)
    if par[0] != "none":
        s = max(sx, sy) if len(par) > 1 and par[1] == "slice" else min(sx, sy)
        ax = 0.0 if "xMin" in par[0] else 1.0 if "xMax" in par[0] else 0.5
        ay = 0.0 if "YMin" in par[0] else 1.0 if "YMax" in par[0] else 0.5
        x += (w - vw * s) * ax
        y += (h - vh * s) * ay
        sx = sy = s
    return (sx, 0.0, 0.0, sy, x - vx * sx, y - vy * sy), (vw, vh)


def _aspect_tokens(el: ET.Element) -> list[str]:
    """``preserveAspectRatio`` words; a missing or blank value is the SVG default."""
    return (el.get("preserveAspectRatio") or "").split() or ["xMidYMid", "meet"]


def place_image(
    el: ET.Element, size: tuple[int, int], viewport: tuple[float, float]
) -> tuple[tuple[float, float, float, float], tuple[float, float, float, float]]:
    """(x, y, w, h) box and (left, top, right, bottom) crop for ``preserveAspectRatio``."""
    iw, ih = size
    vw, vh = viewport
    x, y = length(el.get("x"), vw), length(el.get("y"), vh)
    w, h = length(el.get("width"), vw), length(el.get("height"), vh)
    if w <= 0 or h <= 0:
        w, h = float(iw), float(ih)
    par = _aspect_tokens(el)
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


def slide_size(vw: float, vh: float) -> tuple[int, int]:
    """16:9-default width, height from the viewBox, both kept inside PowerPoint's limits."""
    width, height = float(SLIDE_WIDTH_EMU), SLIDE_WIDTH_EMU * vh / vw
    if height > _MAX_SLIDE_EMU:
        width, height = width * _MAX_SLIDE_EMU / height, float(_MAX_SLIDE_EMU)
    if height < _MIN_SLIDE_EMU:
        width, height = width * _MIN_SLIDE_EMU / height, float(_MIN_SLIDE_EMU)
    width = min(max(width, _MIN_SLIDE_EMU), _MAX_SLIDE_EMU)
    height = min(max(height, _MIN_SLIDE_EMU), _MAX_SLIDE_EMU)
    return round(width), round(height)
