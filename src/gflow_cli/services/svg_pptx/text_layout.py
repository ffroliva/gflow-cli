"""Splitting an SVG ``<text>`` into lines and runs, and estimating their size."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from gflow_cli.services.svg_pptx.context import Context
from gflow_cli.services.svg_pptx.parse import local
from gflow_cli.services.svg_pptx.style import compute_style
from gflow_cli.services.svg_pptx.units import length, to_float

_GENERIC_FONTS = {"serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui"}
_CJK_FONT_HINTS = re.compile(
    r"(SC|TC|HK|JP|KR|CJK|Hei|Song|Kai|Ming|Yahei|YaHei|Gothic|Mincho|PingFang|"
    r"[㐀-鿿])"
)


@dataclass
class TextRun:
    text: str
    style: dict[str, str]


@dataclass
class TextLine:
    runs: list[TextRun]
    dy: float = 0.0  # advance from the previous line's baseline (user units)


class _LineBuilder:
    """Splits a ``<text>`` into lines and runs, tracking the pen's vertical position.

    A ``tspan`` with ``y``, or with ``x`` plus a non-zero ``dy``, starts a new line. Any other
    ``dy`` moves the baseline for the rest of the line (SVG ``dy`` is cumulative): Flow writes
    superscripts as ``<tspan dy="-11" font-size="22">60</tspan><tspan dy="11">Co``.
    """

    def __init__(self, el: ET.Element, ctx: Context) -> None:
        self.ctx = ctx
        self.lines: list[TextLine] = [TextLine(runs=[])]
        self.x = to_float(el.get("x"))
        self.y = to_float(el.get("y"))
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
            self.lines[-1].runs.append(TextRun(collapsed, run_style))

    def move(self, span: ET.Element) -> None:
        if span.get("x") is not None:
            self.x = to_float(span.get("x"))
        dy = to_float(span.get("dy"))
        new_line = span.get("y") is not None or (span.get("x") is not None and dy != 0)
        if not new_line:
            self.shift += dy
            return
        target = (
            to_float(span.get("y")) if span.get("y") is not None else self.y + self.shift
        ) + dy
        advance = target - self.y
        self.y, self.shift = target, 0.0
        if self.lines[-1].runs:
            self.lines.append(TextLine(runs=[], dy=advance))

    def span(self, child: ET.Element, parent: dict[str, str]) -> None:
        self.move(child)
        child_style = compute_style(child, parent, self.ctx.defs.classes)
        self.add(child.text, child_style)
        self.children(child, child_style)

    def children(self, el: ET.Element, style: dict[str, str]) -> None:
        for child in el:  # nested tspans and links: flatten, keeping their baseline moves
            tag = local(child.tag)
            if (
                tag in ("tspan", "a")
                and compute_style(child, style, self.ctx.defs.classes).get("display") == "none"
            ):
                pass  # the hidden span and its children are skipped; its tail still follows
            elif tag in ("tspan", "a"):
                self.span(child, style)
            elif tag not in ("title", "desc"):  # textPath and the like: text not carried
                self.ctx.report.degraded[f"text:{tag}"] += 1
            self.add(child.tail, style)


def text_lines(
    el: ET.Element, style: dict[str, str], ctx: Context
) -> tuple[list[TextLine], tuple[float, float]]:
    """Lines of runs, and the position (x, baseline y) of the first visible text."""
    builder = _LineBuilder(el, ctx)
    builder.add(el.text, style)
    builder.children(el, style)
    lines = builder.lines
    for line in lines:
        if line.runs:
            line.runs[0].text = line.runs[0].text.lstrip()
            line.runs[-1].text = line.runs[-1].text.rstrip()
    start = builder.start or (to_float(el.get("x")), to_float(el.get("y")))
    return [line for line in lines if any(r.text for r in line.runs)], start


def font_px(style: dict[str, str], default: float = 16.0) -> float:
    return length(style.get("font-size"), default, default) or default


def families(style: dict[str, str]) -> tuple[str | None, str | None]:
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


def line_width(line: TextLine) -> float:
    total = 0.0
    for run in line.runs:
        size = font_px(run.style)
        spacing = to_float(run.style.get("letter-spacing"), 0.0)
        total += sum(_char_em(ch) * size + spacing for ch in run.text)
    return total
