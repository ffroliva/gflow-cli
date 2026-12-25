"""Paint servers, filters and clip paths an SVG defines once and references by id."""

from __future__ import annotations

import math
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


_COMPOSITE_SHADOW_TAGS = frozenset(
    {"feFlood", "feComposite", "feGaussianBlur", "feOffset", "feMerge"}
)


def _flood_paint(flood: ET.Element) -> tuple[str, float] | None:
    style = style_map(flood)
    raw_color = style.get("flood-color", flood.get("flood-color", "#000000"))
    raw_opacity = style.get("flood-opacity", flood.get("flood-opacity"))
    alpha = opacity(raw_opacity) * rgba_alpha(raw_color)
    rgb = color(raw_color)
    if rgb is None and raw_color.strip().lower() == "transparent":
        return "000000", 0.0
    if rgb is None:
        return None
    return rgb, alpha


def _blur_std(blur: ET.Element) -> float | None:
    raw = (blur.get("stdDeviation") or "").strip()
    if not raw:
        return None
    parts = re.split(r"[\s,]+", raw)
    if len(parts) not in (1, 2):
        return None
    try:
        vals = [float(p) for p in parts]
    except ValueError:
        return None
    if any(not math.isfinite(v) or v < 0 for v in vals):
        return None
    return sum(vals) / len(vals)


def _composite_shadow(filter_el: ET.Element) -> Shadow | None:
    """Recognise composite SVG shadows: ``feFlood`` + ``feComposite(in)`` + ``feGaussianBlur``
    with optional ``feOffset``, ``feComposite(over)`` and ``feMerge``."""
    children = list(filter_el)
    if not children:
        return None
    by_tag: dict[str, list[ET.Element]] = {}
    for child in children:
        tag = local(child.tag)
        if tag not in _COMPOSITE_SHADOW_TAGS:
            return None
        by_tag.setdefault(tag, []).append(child)
    floods = by_tag.get("feFlood", [])
    blurs = by_tag.get("feGaussianBlur", [])
    composites = by_tag.get("feComposite", [])
    offsets = by_tag.get("feOffset", [])
    merges = by_tag.get("feMerge", [])
    if len(floods) != 1 or len(blurs) != 1 or not composites:
        return None
    if len(offsets) > 1 or len(merges) > 1:
        return None
    ops = [(c.get("operator") or "over").strip().lower() for c in composites]
    if "in" not in ops or any(op not in ("in", "over") for op in ops):
        return None
    if merges and any(local(node.tag) != "feMergeNode" for node in merges[0]):
        return None
    paint = _flood_paint(floods[0])
    std = _blur_std(blurs[0])
    if paint is None or std is None:
        return None
    dx = to_float(offsets[0].get("dx")) if offsets else 0.0
    dy = to_float(offsets[0].get("dy")) if offsets else 0.0
    return Shadow(dx=dx, dy=dy, std=std, color=paint[0], alpha=paint[1])


def _shadow_of(filter_el: ET.Element) -> Shadow | None:
    """A single ``feDropShadow`` or composite ``feFlood``/``feComposite``/``feGaussianBlur``."""
    drop = filter_el.find(f"{SVG}feDropShadow")
    if drop is not None and len(list(filter_el)) == 1:
        raw_color = drop.get("flood-color") or "#000000"
        return Shadow(
            dx=to_float(drop.get("dx")),
            dy=to_float(drop.get("dy")),
            std=to_float(drop.get("stdDeviation")),
            color=color(raw_color) or "000000",
            alpha=opacity(drop.get("flood-opacity")) * rgba_alpha(raw_color),
        )
    return _composite_shadow(filter_el)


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
