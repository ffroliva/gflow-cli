"""Paint servers, filters and clip paths an SVG defines once and references by id."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from gflow_cli.services.svg_pptx.color import color, opacity, rgba_alpha
from gflow_cli.services.svg_pptx.parse import SVG, XLINK_HREF, local
from gflow_cli.services.svg_pptx.result import SvgPptxResult
from gflow_cli.services.svg_pptx.style import parse_css_classes, style_map
from gflow_cli.services.svg_pptx.units import length, to_float


@dataclass
class Gradient:
    kind: str  # "linear" | "radial"
    stops: list[tuple[float, str, float]]
    attrs: dict[str, str]


@dataclass
class Shadow:
    dx: float
    dy: float
    std: float
    color: str
    alpha: float


@dataclass
class Defs:
    gradients: dict[str, Gradient] = field(default_factory=dict[str, Gradient])
    shadows: dict[str, Shadow | None] = field(default_factory=dict[str, "Shadow | None"])
    clip_radius: dict[str, float | None] = field(default_factory=dict[str, "float | None"])
    classes: dict[str, dict[str, str]] = field(default_factory=dict[str, dict[str, str]])


def _shadow_of(filter_el: ET.Element) -> Shadow | None:
    """A filter made of exactly one ``feDropShadow``; anything else is not expressible."""
    drop = filter_el.find(f"{SVG}feDropShadow")
    if drop is None or len(list(filter_el)) != 1:
        return None
    return Shadow(
        dx=to_float(drop.get("dx")),
        dy=to_float(drop.get("dy")),
        std=to_float(drop.get("stdDeviation")),
        color=color(drop.get("flood-color")) or "000000",
        alpha=opacity(drop.get("flood-opacity")),
    )


def _clip_radius_of(clip_el: ET.Element) -> float | None:
    """The corner radius of a single-rect clip path; ``None`` for any other clip."""
    kids = list(clip_el)
    if len(kids) == 1 and local(kids[0].tag) == "rect":
        return to_float(kids[0].get("rx") or kids[0].get("ry"))
    return None


def _stop_source(
    gid: str, raw: dict[str, ET.Element], resolved: dict[str, ET.Element]
) -> ET.Element:
    """The gradient that holds the stops: ``gid`` itself, or the end of its ``href`` chain.

    Every gradient on the walked chain is recorded in ``resolved``, so a chain of n gradients
    costs n steps in total, not n per gradient.
    """
    walked: dict[str, None] = {}  # insertion-ordered set: also the cycle guard
    node = gid
    while True:
        if node in resolved:
            source = resolved[node]
            break
        walked[node] = None
        source = raw[node]
        href = (source.get("href") or source.get(XLINK_HREF) or "").lstrip("#")
        if source.findall(f"{SVG}stop") or not href or href in walked or href not in raw:
            break
        node = href
    resolved.update(dict.fromkeys(walked, source))
    return source


def _parse_stops(source: ET.Element, report: SvgPptxResult) -> list[tuple[float, str, float]]:
    """(offset, RRGGBB, alpha) stops of one gradient element."""
    stops: list[tuple[float, str, float]] = []
    for stop in source.findall(f"{SVG}stop"):
        style = style_map(stop)
        color_raw = style.get("stop-color", stop.get("stop-color", "#000000"))
        alpha = opacity(style.get("stop-opacity", stop.get("stop-opacity")))
        rgb = color(color_raw)
        if rgb is None and color_raw.strip().lower() == "transparent":
            alpha = 0.0
        elif rgb is None:
            report.degraded["unreadable-color"] += 1
        stops.append(
            (
                max(0.0, min(1.0, length(stop.get("offset"), 1.0, 0.0))),
                rgb or "000000",
                alpha * rgba_alpha(color_raw),
            )
        )
    return stops


def collect_defs(root: ET.Element, report: SvgPptxResult) -> Defs:
    defs = Defs(classes=parse_css_classes(root, report))
    raw_gradients: dict[str, ET.Element] = {}
    for el in root.iter():
        tag, gid = local(el.tag), el.get("id")
        if not gid:
            continue
        if tag in ("linearGradient", "radialGradient"):
            raw_gradients[gid] = el
        elif tag == "filter":
            defs.shadows[gid] = _shadow_of(el)
        elif tag == "clipPath":
            defs.clip_radius[gid] = _clip_radius_of(el)
    resolved: dict[str, ET.Element] = {}
    parsed: dict[int, list[tuple[float, str, float]]] = {}  # per stop-holding element
    for gid, el in raw_gradients.items():
        source = _stop_source(gid, raw_gradients, resolved)
        if id(source) not in parsed:  # an unreadable stop is counted once, not per gradient
            parsed[id(source)] = _parse_stops(source, report)
        stops = parsed[id(source)]
        if stops:
            defs.gradients[gid] = Gradient(
                kind="linear" if local(el.tag) == "linearGradient" else "radial",
                stops=stops,
                attrs=dict(el.attrib),
            )
    return defs


def url_id(value: str | None) -> str | None:
    if not value:
        return None
    match = re.fullmatch(r"\s*url\(\s*['\"]?#([^)'\"]+)['\"]?\s*\)\s*", value)
    return match.group(1) if match else None
