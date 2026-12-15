"""A laid-out ``<text>`` as a model text box with styled runs."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Literal

from gflow_cli.services.svg_pptx.color import color as parse_paint
from gflow_cli.services.svg_pptx.color import is_no_paint, opacity, rgba_alpha
from gflow_cli.services.svg_pptx.context import Context
from gflow_cli.services.svg_pptx.defs import url_id
from gflow_cli.services.svg_pptx.geometry import Matrix, box_from_local, decompose
from gflow_cli.services.svg_pptx.model import Paragraph, Run, TextBox
from gflow_cli.services.svg_pptx.text_layout import (
    TextLine,
    families,
    font_px,
    line_width,
)
from gflow_cli.services.svg_pptx.units import to_float

_EMU_PER_PT = 12_700
_SHIFTED_RUN_SCALE = 2 / 3
# SVG writing-mode -> DrawingML bodyPr@vert (columns right-to-left / left-to-right).
_VERTICAL_MODES = {
    "vertical-rl": "eaVert",
    "tb-rl": "eaVert",
    "tb": "eaVert",
    "vertical-lr": "mongolianVert",
}
_ALIGN: dict[str, Literal["left", "center", "right"]] = {"middle": "center", "end": "right"}


def _vertical_box(
    x: float,
    y: float,
    anchor: str,
    lines: list[TextLine],
    first_size: float,
    pitch: float,
    vert: str,
) -> tuple[float, float, float, float]:
    """Box for a vertical ``<text>``: ``x`` is the first column's centre, ``y`` where it starts."""

    def column(line: TextLine) -> float:
        return sum(
            (font_px(r.style) + to_float(r.style.get("letter-spacing"), 0.0)) * len(r.text)
            for r in line.runs
        )

    length = max(column(ln) for ln in lines)
    length += first_size * 0.3
    width = first_size * 1.1 + pitch * (len(lines) - 1)
    left = x - first_size * 0.55 - (pitch * (len(lines) - 1) if vert == "eaVert" else 0.0)
    top = {"middle": y - length / 2, "end": y - length}.get(anchor, y)
    return left, top, width, length


def build_text_box(
    el: ET.Element,
    m: Matrix,
    style: dict[str, str],
    lines: list[TextLine],
    start: tuple[float, float],
    ctx: Context,
) -> TextBox:
    first_size = max(font_px(r.style) for r in lines[0].runs)
    advances = [ln.dy for ln in lines[1:] if ln.dy > 0]
    line_pitch = sorted(advances)[len(advances) // 2] if advances else first_size * 1.2
    anchor = style.get("text-anchor", "start")
    x, y = start
    vert = _VERTICAL_MODES.get((style.get("writing-mode") or "").strip())
    if vert:
        local_box = _vertical_box(x, y, anchor, lines, first_size, line_pitch, vert)
    else:
        width = max(line_width(ln) for ln in lines) * 1.08 + first_size * 0.6
        ascent = first_size * 0.9
        height = ascent + first_size * 0.32 + line_pitch * (len(lines) - 1)
        left_local = {"middle": x - width / 2, "end": x - width}.get(anchor, x)
        local_box = (left_local, y - ascent, width, height)
    sx, _sy, _ = decompose(m)
    align = _ALIGN.get(anchor, "left")
    paragraphs = tuple(
        Paragraph(
            align=align,
            line_spacing_pt=line_pitch * sx * ctx.scale / _EMU_PER_PT,
            runs=tuple(_run(src.text, src.style, sx, ctx) for src in line.runs),
        )
        for line in lines
    )
    return TextBox(
        box=box_from_local(m, ctx, *local_box),
        name=(el.get("id") or "")[:120] or None,
        vertical=vert,
        paragraphs=paragraphs,
    )


def _run_fill(style: dict[str, str], ctx: Context) -> tuple[str | None, bool, int | None]:
    """(RRGGBB or None for the theme colour, explicit no-fill, alpha amount)."""
    paint = style.get("fill")
    color = parse_paint(paint) if paint is not None else "000000"
    gid = url_id(paint)
    if gid is not None:
        grad = ctx.defs.gradients.get(gid)
        color = grad.stops[0][1] if grad else "000000"
        ctx.report.degraded["text-gradient"] += 1
    if (paint or "").strip() in ("none", "transparent"):  # explicit no-fill, not theme color
        return None, True, None
    if not color:  # a paint this converter cannot read: leave the run visible (theme color)
        if gid is None and not is_no_paint(paint):
            ctx.report.degraded["unreadable-color"] += 1
        return None, False, None
    alpha = opacity(style.get("fill-opacity")) * opacity(style.get("_opacity"))
    if gid is None and paint is not None:
        alpha *= rgba_alpha(paint)
    return color, False, round(alpha * 100000) if alpha < 0.999 else None


def _baseline_percent(style: dict[str, str]) -> int:
    """DrawingML ``baseline`` (1/1000 % of the run's size): ``baseline-shift`` or a ``dy`` move."""
    keyword = (style.get("baseline-shift") or "").strip()
    if keyword == "super":
        return 30000
    if keyword == "sub":
        return -25000
    if keyword.endswith("%"):
        return max(-100000, min(100000, round(to_float(keyword[:-1]) * 1000)))
    raised = to_float(keyword) if keyword else -to_float(style.get("_shift"))
    if not raised:
        return 0
    return max(-100000, min(100000, round(raised / font_px(style) * 100000)))


def _run(text: str, style: dict[str, str], scale: float, ctx: Context) -> Run:
    size_pt = font_px(style) * scale * ctx.scale / _EMU_PER_PT
    baseline = _baseline_percent(style)
    if baseline:  # PowerPoint draws a shifted run at 2/3 size; SVG already sized it
        size_pt /= _SHIFTED_RUN_SCALE
        baseline = round(baseline * _SHIFTED_RUN_SCALE)
    weight = (style.get("font-weight") or "400").strip()
    fill, no_fill, alpha_amt = _run_fill(style, ctx)
    spacing = to_float(style.get("letter-spacing"), 0.0)
    latin, east = families(style)
    return Run(
        text=text,
        size_pt=max(1.0, size_pt),
        bold=weight in ("bold", "bolder") or (weight.isdigit() and int(weight) >= 600),
        italic=style.get("font-style") in ("italic", "oblique"),
        fill=fill,
        no_fill=no_fill,
        alpha_amt=alpha_amt,
        spacing=round(spacing * scale * ctx.scale / _EMU_PER_PT * 100) if spacing else None,
        baseline=baseline,
        latin=latin,
        east=east,
    )
