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
from gflow_cli.services.svg_pptx.units import NUMBER, length, to_float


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


def _valid_opacity(raw: str | None) -> bool:
    if raw is None or not raw.strip():
        return True
    s = raw.strip()
    num = s[:-1].strip() if s.endswith("%") else s
    if not NUMBER.fullmatch(num):
        return False
    return math.isfinite(float(num))


def _flood_paint(flood: ET.Element, classes: dict[str, dict[str, str]]) -> tuple[str, float] | None:
    resolved: dict[str, str] = {}
    for prop in ("flood-color", "flood-opacity"):
        attr = flood.get(prop)
        if attr is not None:
            resolved[prop] = attr
    resolved.update(classes.get(local(flood.tag), {}))
    for cls in (flood.get("class") or "").split():
        resolved.update(classes.get(f".{cls}", {}))
    resolved.update(style_map(flood))
    raw_opacity = resolved.get("flood-opacity")
    if not _valid_opacity(raw_opacity):
        return None
    raw_color = resolved.get("flood-color", "#000000")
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
    if any(not NUMBER.fullmatch(p) for p in parts):
        return None
    try:
        vals = [float(p) for p in parts]
    except ValueError:
        return None
    if any(not math.isfinite(v) or v < 0 for v in vals):
        return None
    mean = sum(v / len(vals) for v in vals)
    return mean if math.isfinite(2 * mean) else None


def _resolve_input(ref: str | None, idx: int, children: list[ET.Element]) -> int | str | None:
    """Resolve a filter primitive's ``in`` reference against earlier primitives."""
    if not ref:
        return idx - 1 if idx > 0 else "SourceGraphic"
    if ref in ("SourceGraphic", "SourceAlpha"):
        return ref
    for prev in range(idx - 1, -1, -1):
        if children[prev].get("result") == ref:
            return prev
    return None


def _shadow_root(children: list[ET.Element]) -> int | None:
    """Shadow input index when the final primitive puts ``SourceGraphic`` over it."""
    last_idx = len(children) - 1
    last = children[last_idx]
    tag = local(last.tag)
    if tag == "feMerge":
        nodes = list(last)
        if len(nodes) != 2 or any(local(n.tag) != "feMergeNode" for n in nodes):
            return None
        under = _resolve_input(nodes[0].get("in"), last_idx, children)
        over = _resolve_input(nodes[1].get("in"), last_idx, children)
        return under if isinstance(under, int) and over == "SourceGraphic" else None
    if tag == "feComposite" and (last.get("operator") or "over").strip().lower() == "over":
        in2 = last.get("in2")
        if not in2:
            return None
        over = _resolve_input(last.get("in"), last_idx, children)
        under = _resolve_input(in2, last_idx, children)
        return under if isinstance(under, int) and over == "SourceGraphic" else None
    return None


def _parse_coord(raw: str | None) -> float | None:
    if raw is None or not raw.strip():
        return 0.0
    text = raw.strip()
    if not NUMBER.fullmatch(text):
        return None
    try:
        val = float(text)
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def _parse_offset(el: ET.Element) -> tuple[float, float] | None:
    dx, dy = _parse_coord(el.get("dx")), _parse_coord(el.get("dy"))
    return (dx, dy) if dx is not None and dy is not None else None


def _flood_in_source(
    el: ET.Element,
    idx: int,
    children: list[ET.Element],
    visited: set[int],
    classes: dict[str, dict[str, str]],
) -> tuple[tuple[str, float], int | str | None] | None:
    """Validate ``feComposite(operator="in")`` fed by an ``feFlood`` and explicit ``in2``."""
    if (el.get("operator") or "over").strip().lower() != "in" or not el.get("in2"):
        return None
    fg = _resolve_input(el.get("in"), idx, children)
    if not isinstance(fg, int) or fg in visited or local(children[fg].tag) != "feFlood":
        return None
    paint = _flood_paint(children[fg], classes)
    if paint is None:
        return None
    visited.add(fg)
    return paint, _resolve_input(el.get("in2"), idx, children)


def _walk_shadow_chain(
    start: int,
    children: list[ET.Element],
    visited: set[int],
    classes: dict[str, dict[str, str]],
) -> Shadow | None:
    cur: int | str | None = start
    paint: tuple[str, float] | None = None
    std: float | None = None
    offset: tuple[float, float] | None = None
    while isinstance(cur, int) and cur not in visited:
        visited.add(cur)
        el, tag = children[cur], local(children[cur].tag)
        if tag == "feOffset" and offset is None:
            offset = _parse_offset(el)
            if offset is None:
                return None
            cur = _resolve_input(el.get("in"), cur, children)
        elif tag == "feGaussianBlur" and std is None:
            std = _blur_std(el)
            if std is None:
                return None
            cur = _resolve_input(el.get("in"), cur, children)
        elif tag == "feComposite" and paint is None:
            step = _flood_in_source(el, cur, children, visited, classes)
            if step is None:
                return None
            paint, cur = step
        else:
            return None
    if cur != "SourceAlpha" or paint is None or std is None or len(visited) != len(children):
        return None
    dx, dy = offset or (0.0, 0.0)
    return Shadow(dx=dx, dy=dy, std=std, color=paint[0], alpha=paint[1])


def _composite_shadow(filter_el: ET.Element, classes: dict[str, dict[str, str]]) -> Shadow | None:
    """Recognise composite outer-shadow graphs ending in ``SourceGraphic`` over a
    flood-coloured, blurred, optionally offset ``SourceAlpha``."""
    children = list(filter_el)
    if not children or any(local(c.tag) not in _COMPOSITE_SHADOW_TAGS for c in children):
        return None
    if filter_el.get("primitiveUnits", "userSpaceOnUse").strip() != "userSpaceOnUse" or any(
        c.get(a) is not None for c in [filter_el, *children] for a in ("x", "y", "width", "height")
    ):
        return None
    start = _shadow_root(children)
    if start is None:
        return None
    return _walk_shadow_chain(start, children, {len(children) - 1}, classes)


def _shadow_of(filter_el: ET.Element, classes: dict[str, dict[str, str]]) -> Shadow | None:
    """A single ``feDropShadow`` or composite ``feFlood``/``feComposite``/``feGaussianBlur``."""
    drop = filter_el.find(f"{SVG}feDropShadow")
    if drop is not None and len(list(filter_el)) == 1:
        paint = _flood_paint(drop, classes)
        if paint is None:
            return None
        return Shadow(
            dx=to_float(drop.get("dx")),
            dy=to_float(drop.get("dy")),
            std=to_float(drop.get("stdDeviation")),
            color=paint[0],
            alpha=paint[1],
        )
    return _composite_shadow(filter_el, classes)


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
            defs.shadows[gid] = _shadow_of(el, defs.classes)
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
