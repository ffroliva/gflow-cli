"""CSS and the SVG style cascade."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator

from gflow_cli.services.svg_pptx.color import opacity
from gflow_cli.services.svg_pptx.parse import SVG, local
from gflow_cli.services.svg_pptx.result import SvgPptxResult

INHERITED = (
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


def style_map(element: ET.Element) -> dict[str, str]:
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


def parse_css_classes(root: ET.Element, report: SvgPptxResult) -> dict[str, dict[str, str]]:
    """Rules keyed ``.name`` (single class) or ``tag`` (element type, e.g. Flow's ``text {…}``).

    Compound, descendant and attribute selectors are reported under ``degraded``, not applied.
    """
    classes: dict[str, dict[str, str]] = {}
    for style in root.iter(f"{SVG}style"):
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


def compute_style(
    element: ET.Element, parent: dict[str, str], classes: dict[str, dict[str, str]]
) -> dict[str, str]:
    """Cascade order: inherited < presentation attributes < type rule < class rules < style=""."""
    style = {k: v for k, v in parent.items() if k in INHERITED}
    for key, value in element.attrib.items():
        if "}" not in key:
            style[key] = value
    style.update(classes.get(local(element.tag), {}))
    for cls in (element.get("class") or "").split():
        style.update(classes.get(f".{cls}", {}))
    style.update(style_map(element))
    for key in ("fill", "stroke"):
        if style.get(key, "").strip().lower() == "currentcolor":
            style[key] = style.get("color", "black")
    # opacity does not inherit in SVG, but a group's opacity applies to its children.
    style["_opacity"] = str(opacity(parent.get("_opacity")) * opacity(style.get("opacity")))
    return style
