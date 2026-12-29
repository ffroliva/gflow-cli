"""DrawingML fragments (fill, line, effects, custom geometry) as plain strings.

Pure string building: the namespace is declared by the deck writer when it parses them.
"""

from __future__ import annotations

import math

from gflow_cli.services.svg_path import Seg
from gflow_cli.services.svg_pptx.color import alpha_amount, is_no_paint, opacity, rgba_alpha
from gflow_cli.services.svg_pptx.color import color as parse_paint
from gflow_cli.services.svg_pptx.context import Context
from gflow_cli.services.svg_pptx.defs import Gradient, Shadow, url_id
from gflow_cli.services.svg_pptx.geometry import Matrix, apply, decompose, emu
from gflow_cli.services.svg_pptx.model import EMPTY_EFFECTS
from gflow_cli.services.svg_pptx.parse import local
from gflow_cli.services.svg_pptx.style import compute_style
from gflow_cli.services.svg_pptx.units import length, to_float

_MAX_POSITIVE_COORD_EMU = 27_273_042_316_900


def alpha_xml(alpha: float) -> str:
    amount = alpha_amount(alpha)
    return "" if amount is None else f'<a:alpha val="{amount}"/>'


def fill_xml(
    ctx: Context,
    paint: str | None,
    alpha: float,
    *,
    shape_bbox: tuple[float, float],
    unreadable: str | None = None,
) -> str:
    """DrawingML paint; a colour this converter cannot read is counted and drawn as
    ``unreadable`` (SVG's initial value: black for a fill, nothing for a stroke)."""
    gid = url_id(paint)
    if gid is not None:
        grad = ctx.defs.gradients.get(gid)
        if grad is None:
            ctx.report.degraded["paint-server"] += 1
            return "<a:noFill/>"
        if not grad.stops:  # SVG: a gradient without stops paints nothing
            return "<a:noFill/>"
        if len(grad.stops) == 1:  # SVG: a single stop paints solid in that stop's color
            _off, color, stop_alpha = grad.stops[0]
            return (
                f'<a:solidFill><a:srgbClr val="{color}">{alpha_xml(alpha * stop_alpha)}'
                "</a:srgbClr></a:solidFill>"
            )
        return _gradient_xml(grad, alpha, shape_bbox)
    color = parse_paint(paint) if paint is not None else "000000"
    if color is None and not is_no_paint(paint):
        ctx.report.degraded["unreadable-color"] += 1
        color = unreadable
        paint = None
    if color is None:
        return "<a:noFill/>"
    return (
        f'<a:solidFill><a:srgbClr val="{color}">{alpha_xml(alpha * rgba_alpha(paint))}'
        "</a:srgbClr></a:solidFill>"
    )


def _gradient_xml(grad: Gradient, alpha: float, bbox: tuple[float, float]) -> str:
    stops = "".join(
        f'<a:gs pos="{round(off * 100000)}"><a:srgbClr val="{color}">{alpha_xml(a * alpha)}'
        "</a:srgbClr></a:gs>"
        for off, color, a in sorted(grad.stops, key=lambda s: s[0])
    )
    attrs = grad.attrs
    if grad.kind == "linear":
        x1 = length(attrs.get("x1"), 1.0, 0.0)
        y1 = length(attrs.get("y1"), 1.0, 0.0)
        x2 = length(attrs.get("x2"), 1.0, 1.0)
        y2 = length(attrs.get("y2"), 1.0, 0.0)
        w, h = bbox if attrs.get("gradientUnits") != "userSpaceOnUse" else (1.0, 1.0)
        ang = math.degrees(math.atan2((y2 - y1) * h, (x2 - x1) * w)) % 360
        return (
            f'<a:gradFill rotWithShape="1"><a:gsLst>{stops}</a:gsLst>'
            f'<a:lin ang="{round(ang * 60000)}" scaled="0"/></a:gradFill>'
        )
    cx = length(attrs.get("cx"), 1.0, 0.5)
    cy = length(attrs.get("cy"), 1.0, 0.5)
    left, top = round(cx * 100000), round(cy * 100000)
    return (
        f'<a:gradFill rotWithShape="1"><a:gsLst>{stops}</a:gsLst><a:path path="circle">'
        f'<a:fillToRect l="{left}" t="{top}" r="{100000 - left}" b="{100000 - top}"/>'
        "</a:path></a:gradFill>"
    )


def _marker_end_xml(ctx: Context, style: dict[str, str], prop: str, tag: str) -> str:
    """``marker-start`` / ``marker-end`` as a DrawingML line end (triangle, or open arrow)."""
    ref = url_id(style.get(f"marker-{prop}"))
    marker = ctx.ids.get(ref) if ref else None
    if ref is None or marker is None or local(marker.tag) != "marker":
        return ""
    if (
        to_float(marker.get("markerWidth"), 3.0) <= 0
        or to_float(marker.get("markerHeight"), 3.0) <= 0
    ):
        return ""  # SVG: a zero-sized marker viewport renders nothing
    if ref not in ctx.marker_filled:  # walked once per marker, however many lines reference it
        # Marker content inherits from the marker, not from the line that references it.
        marker_style = compute_style(marker, {"_opacity": "1"}, ctx.defs.classes)
        ctx.marker_filled[ref] = any(
            (compute_style(el, marker_style, ctx.defs.classes).get("fill") or "").strip() != "none"
            for el in marker.iter()
            if local(el.tag) in ("path", "polygon", "polyline", "circle", "ellipse", "rect")
        )
    filled = ctx.marker_filled[ref]
    size = to_float(marker.get("markerWidth"), 3.0)
    width = "sm" if size <= 3 else "med" if size <= 6 else "lg"
    kind = "triangle" if filled else "arrow"
    return f'<a:{tag} type="{kind}" w="{width}" len="{width}"/>'


def line_xml(ctx: Context, style: dict[str, str], scale: float) -> str:
    stroke = style.get("stroke")
    if stroke is None or stroke.strip() == "none":
        if any(url_id(style.get(f"marker-{prop}")) for prop in ("start", "mid", "end")):
            ctx.report.degraded["marker"] += 1  # a line end needs a visible line
        return "<a:ln><a:noFill/></a:ln>"
    width_emu = max(1, round(to_float(style.get("stroke-width"), 1.0) * scale * ctx.scale))
    alpha = opacity(style.get("stroke-opacity")) * opacity(style.get("_opacity"))
    paint = fill_xml(ctx, stroke, alpha, shape_bbox=(1.0, 1.0))
    dash = ""
    if (style.get("stroke-dasharray") or "none").strip() not in ("none", ""):
        dash = '<a:prstDash val="dash"/>'
    cap = {"round": "rnd", "square": "sq"}.get(style.get("stroke-linecap", ""), "flat")
    join = "<a:round/>" if style.get("stroke-linejoin") == "round" else ""
    if url_id(style.get("marker-mid")):  # "none" is no marker, not a lost one
        ctx.report.degraded["marker-mid"] += 1
    ends = _marker_end_xml(ctx, style, "start", "headEnd") + _marker_end_xml(
        ctx, style, "end", "tailEnd"
    )
    return f'<a:ln w="{width_emu}" cap="{cap}">{paint}{dash}{join}{ends}</a:ln>'


def _shadow_box_shift(
    ctx: Context, fid: str, shadow: Shadow, bounds: tuple[float, float] | None
) -> float:
    """Largest displacement as a fraction of the untransformed object box, excluding blur."""
    if not shadow.alpha or bounds is None or min(bounds) <= 0:
        return 0.0
    if ctx.ids[fid].get("filterUnits", "objectBoundingBox").strip() != "objectBoundingBox":
        return 0.0
    return max(abs(shadow.dx) / bounds[0], abs(shadow.dy) / bounds[1])


def effect_xml(
    ctx: Context, style: dict[str, str], m: Matrix, bounds: tuple[float, float] | None
) -> str:
    raw_filter = (style.get("filter") or "").strip()
    if raw_filter.lower() in ("", "none"):
        return EMPTY_EFFECTS
    fid = url_id(raw_filter)
    if fid is None:
        ctx.report.degraded["filter"] += 1
        return EMPTY_EFFECTS
    shadow = ctx.defs.shadows.get(fid)
    if shadow is None:
        ctx.report.degraded["filter"] += 1
        return EMPTY_EFFECTS
    a, b, c, d, _e, _f = m
    dx, dy = a * shadow.dx + c * shadow.dy, b * shadow.dx + d * shadow.dy
    sx, sy, _rot = decompose(m)
    blur_scale = (sx + sy) / 2
    raw_blur = shadow.std * 2 * blur_scale * ctx.scale
    raw_dist = math.hypot(dx, dy) * ctx.scale
    if (
        not (math.isfinite(raw_blur) and math.isfinite(raw_dist))
        or raw_blur < 0
        or raw_blur > _MAX_POSITIVE_COORD_EMU
        or raw_dist > _MAX_POSITIVE_COORD_EMU
    ):
        ctx.report.degraded["filter"] += 1
        return EMPTY_EFFECTS
    # The default SVG filter extends 10% beyond each side. Keep partially visible shadows.
    shift = _shadow_box_shift(ctx, fid, shadow, bounds)
    if shift > 0.1:
        ctx.report.degraded["filter"] += 1
        # A blur can reach back into the region even when the shifted box misses it.
        if shift >= 1.1 and shadow.std == 0:
            return EMPTY_EFFECTS
    blur = round(raw_blur)
    dist = round(raw_dist)
    direction = round((math.degrees(math.atan2(dy, dx)) % 360) * 60000) % 21_600_000
    return (
        f'<a:effectLst><a:outerShdw blurRad="{blur}" dist="{dist}" dir="{direction}" '
        f'algn="ctr" rotWithShape="0"><a:srgbClr val="{shadow.color}">{alpha_xml(shadow.alpha)}'
        "</a:srgbClr></a:outerShdw></a:effectLst>"
    )


def custom_geometry(
    segs: list[Seg], m: Matrix, ctx: Context
) -> tuple[str, tuple[int, int, int, int]] | None:
    pts_emu: list[tuple[str, list[tuple[int, int]]]] = []
    xs: list[int] = []
    ys: list[int] = []
    for op, coords in segs:
        pairs = [emu(ctx, *apply(m, coords[j], coords[j + 1])) for j in range(0, len(coords), 2)]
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
