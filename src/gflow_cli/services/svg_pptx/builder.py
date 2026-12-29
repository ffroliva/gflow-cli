"""Walks one SVG and builds its slide model: the traversal, ``<use>`` expansion and shapes."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from io import BytesIO
from pathlib import Path

from gflow_cli.errors import SvgConversionError
from gflow_cli.services.svg_path import PathTooLongError, Seg, parse_path, points_path
from gflow_cli.services.svg_pptx import limits
from gflow_cli.services.svg_pptx.budget import ImageBudget, SlideBudget, segment_cap_error
from gflow_cli.services.svg_pptx.color import alpha_amount, opacity
from gflow_cli.services.svg_pptx.context import Context
from gflow_cli.services.svg_pptx.defs import url_id
from gflow_cli.services.svg_pptx.drawingml import custom_geometry, effect_xml, fill_xml, line_xml
from gflow_cli.services.svg_pptx.geometry import (
    Matrix,
    box_from_local,
    decompose,
    mul,
    parse_transform,
    place_image,
    viewport_matrix,
)
from gflow_cli.services.svg_pptx.model import (
    EMPTY_EFFECTS,
    Box,
    Group,
    Node,
    Picture,
    Shape,
    ShapeKind,
)
from gflow_cli.services.svg_pptx.parse import XLINK_HREF, local
from gflow_cli.services.svg_pptx.ports import ImageSource
from gflow_cli.services.svg_pptx.style import compute_style
from gflow_cli.services.svg_pptx.text import build_text_box
from gflow_cli.services.svg_pptx.text_layout import text_lines
from gflow_cli.services.svg_pptx.units import length, to_float

_UNSUPPORTED_TAGS = {
    "foreignObject",
    "textPath",
    "switch",
}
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
_SHADOWED_TAGS = frozenset(
    {"rect", "circle", "ellipse", "line", "path", "polygon", "polyline", "image"}
)
# Elements placed as a rotated box: a skew or mirror in their transform cannot be kept.
_BOXED_TAGS = frozenset({"rect", "circle", "ellipse", "text", "image"})
# Formats a deck can hold; any other decodable image is skipped as "unsupported-format".
_DECK_IMAGE_FORMATS = frozenset({"BMP", "GIF", "JPEG", "PNG", "TIFF", "WMF"})


def _probe_image(data: bytes) -> tuple[tuple[int, int], str | None] | None:
    """(size, format) of a decodable image, else ``None``."""
    from PIL import Image

    try:
        with Image.open(BytesIO(data)) as probe:
            return probe.size, probe.format
    except Exception:  # noqa: BLE001 - any undecodable payload is a skipped image
        return None


def _name(element: ET.Element) -> str | None:
    ident = element.get("id")
    return ident[:120] if ident else None


class SlideBuilder:
    """Draws one SVG into model nodes; ``walk`` appends them to the container it is given."""

    def __init__(
        self,
        ctx: Context,
        viewport: tuple[float, float],
        images: ImageSource,
        svg_dir: Path,
        kept_images: ImageBudget,
    ) -> None:
        self.ctx = ctx
        self.images = images
        self.kept_images = kept_images
        self.svg_dir = svg_dir
        self.active_uses: list[str] = []  # ``<use>`` chain being expanded, to stop cycles
        self.budget = SlideBudget()
        self.use_cost: dict[str, int] = {}  # elements under each <use> target, counted once
        self.depth = 0
        self.viewport = viewport  # user-unit size that percentages resolve against
        # href -> the image, or why it is skipped, so one image drawn many times is read once
        self._images: dict[str, tuple[bytes, tuple[int, int]] | str] = {}
        # (tag, path data) -> parsed segments, or None when the data cannot be read
        self._paths: dict[tuple[str, str | None], list[Seg] | None] = {}

    # Lengths ------------------------------------------------------------------
    def _x(self, el: ET.Element, name: str) -> float:
        return length(el.get(name), self.viewport[0])

    def _y(self, el: ET.Element, name: str) -> float:
        return length(el.get(name), self.viewport[1])

    def _diagonal(self, el: ET.Element, name: str) -> float:
        """A radius: percentages are of the viewport's normalised diagonal, as in SVG."""
        return length(el.get(name), math.hypot(*self.viewport) / math.sqrt(2))

    def _draw(self, out: list[Node], node: Node) -> None:
        """Add a drawn object to ``out``, refusing a slide that holds too many."""
        self.budget.spend_object()
        out.append(node)

    # Containers ---------------------------------------------------------------
    def walk(self, element: ET.Element, out: list[Node], m: Matrix, style: dict[str, str]) -> None:
        for child in element:
            self.visit(child, out, m, style)

    def visit(self, el: ET.Element, out: list[Node], m: Matrix, parent: dict[str, str]) -> None:
        tag = local(el.tag)
        if tag in _SKIP_TAGS:
            return
        if self.depth >= limits.MAX_NESTING:  # <use> can nest a valid file past the static check
            raise SvgConversionError(
                detail=f"SVG nests elements more than {limits.MAX_NESTING} deep.",
                route=limits.ROUTE,
            )
        self.depth += 1
        try:
            self._visit(el, tag, out, m, parent)
        finally:
            self.depth -= 1

    def _visit(
        self, el: ET.Element, tag: str, out: list[Node], m: Matrix, parent: dict[str, str]
    ) -> None:
        style = compute_style(el, parent, self.ctx.defs.classes)
        if style.get("display") == "none":
            return
        if style.get("visibility") in ("hidden", "collapse") and tag not in ("g", "a", "svg"):
            return  # a hidden group's children may still set visibility="visible"
        here = mul(m, parse_transform(el.get("transform")))
        self.count_lost_effects(el, tag, style, here)
        if tag in ("g", "a"):
            self._group(el, out, here, style)
            return
        if tag == "svg":  # nested viewport: positioned and scaled, not clipped
            sized = [el.get(k) for k in ("width", "height") if el.get(k) is not None]
            if any(to_float(v) <= 0 for v in sized):  # SVG: an explicit zero size renders nothing
                return
            matrix, inner = viewport_matrix(el, self.viewport)
            outer, self.viewport = self.viewport, inner
            try:
                self.walk(el, out, mul(here, matrix), style)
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
        handler(el, out, here, style)

    def _group(self, el: ET.Element, out: list[Node], m: Matrix, style: dict[str, str]) -> None:
        if not (el.get("id") and any(True for _ in el)):
            self.walk(el, out, m, style)
            return
        group = Group(name=_name(el))
        self.walk(el, group.children, m, style)
        if not group.children:  # every child was skipped: leave no empty group behind
            return
        self._draw(out, group)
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

    def use(self, el: ET.Element, out: list[Node], m: Matrix, style: dict[str, str]) -> None:
        """Expand ``<use href="#id">`` in place: the reference inherits the use's style."""
        href = el.get("href") or el.get(XLINK_HREF) or ""
        ref = href[1:] if href.startswith("#") else ""
        target = self.ctx.ids.get(ref)
        if target is None or ref in self.active_uses:  # nothing to draw, or a cycle
            self.ctx.report.degraded["use"] += 1
            return
        if len(self.active_uses) >= limits.MAX_USE_DEPTH:
            self.ctx.report.degraded["use-limit"] += 1
            return
        cost = self.use_cost.get(ref)
        if cost is None:
            cost = self.use_cost[ref] = sum(1 for _ in target.iter())
        if not self.budget.spend_use(cost):  # the slide already drew its share through <use>
            self.ctx.report.degraded["use-limit"] += 1
            return
        moved = mul(m, (1.0, 0.0, 0.0, 1.0, self._x(el, "x"), self._y(el, "y")))
        self.active_uses.append(ref)
        try:
            if local(target.tag) == "symbol":
                if target.get("viewBox"):
                    self.ctx.report.degraded["symbol-viewbox"] += 1
                self.walk(target, out, moved, style)
            else:
                self.visit(target, out, moved, style)
        finally:
            self.active_uses.pop()

    # Shapes -------------------------------------------------------------------
    def _shape(
        self,
        kind: ShapeKind,
        box: Box,
        el: ET.Element,
        style: dict[str, str],
        geom: str | None,
        m: Matrix,
        bbox: tuple[float, float],
        corner_ratio: float | None = None,
    ) -> Shape:
        sx, sy, _ = decompose(m)
        if geom is None:  # rect / circle / ellipse: SVG draws markers only on lines and paths
            style = {k: v for k, v in style.items() if not k.startswith("marker-")}
        alpha = opacity(style.get("fill-opacity")) * opacity(style.get("_opacity"))
        fill = fill_xml(self.ctx, style.get("fill"), alpha, shape_bbox=bbox, unreadable="000000")
        if url_id(style.get("fill")) is None and style.get("fill", "").startswith("url"):
            fill = "<a:noFill/>"
        line = line_xml(self.ctx, style, (sx + sy) / 2)
        self.budget.spend_paint(len(fill) + len(line))
        self.ctx.report.shapes += 1
        # A path's transformed control box and a stroke's overhang do not describe its filter input.
        plain = geom is None and style.get("stroke", "none").strip().lower() == "none"
        return Shape(
            kind=kind,
            box=box,
            name=_name(el),
            fill_xml=fill,
            line_xml=line,
            effect_xml=effect_xml(self.ctx, style, m, bbox if plain else None),
            geometry_xml=geom,
            corner_ratio=corner_ratio,
        )

    def rect(self, el: ET.Element, out: list[Node], m: Matrix, style: dict[str, str]) -> None:
        x, y = self._x(el, "x"), self._y(el, "y")
        w, h = self._x(el, "width"), self._y(el, "height")
        if w <= 0 or h <= 0:
            return
        rx = self._x(el, "rx") if el.get("rx") else self._y(el, "ry")
        box = box_from_local(m, self.ctx, x, y, w, h)
        ratio = min(0.5, rx / min(w, h)) if rx > 0 else None
        kind = "rounded-rect" if rx > 0 else "rect"
        self._draw(out, self._shape(kind, box, el, style, None, m, (w, h), ratio))

    def ellipse(self, el: ET.Element, out: list[Node], m: Matrix, style: dict[str, str]) -> None:
        cx, cy = self._x(el, "cx"), self._y(el, "cy")
        if local(el.tag) == "circle":
            rx = ry = self._diagonal(el, "r")
        else:
            rx, ry = self._x(el, "rx"), self._y(el, "ry")
        if rx <= 0 or ry <= 0:
            return
        box = box_from_local(m, self.ctx, cx - rx, cy - ry, 2 * rx, 2 * ry)
        self._draw(out, self._shape("oval", box, el, style, None, m, (2 * rx, 2 * ry)))

    def line(self, el: ET.Element, out: list[Node], m: Matrix, style: dict[str, str]) -> None:
        segs: list[Seg] = [
            ("M", (self._x(el, "x1"), self._y(el, "y1"))),
            ("L", (self._x(el, "x2"), self._y(el, "y2"))),
        ]
        style = {**style, "fill": "none"}
        self._custom(el, out, m, style, segs)

    def path(self, el: ET.Element, out: list[Node], m: Matrix, style: dict[str, str]) -> None:
        tag = local(el.tag)
        data = (el.get("d") or "") if tag == "path" else el.get("points")
        key = (tag, data)  # a path reused through <use> is parsed once, a failure included
        if key not in self._paths:
            try:
                if tag == "path":
                    self._paths[key] = parse_path(data or "", limits.MAX_PATH_SEGMENTS_PER_SLIDE)
                else:
                    self._paths[key] = points_path(data, closed=tag == "polygon")
            except PathTooLongError:  # one path past the slide cap ends the conversion
                raise segment_cap_error() from None
            except ValueError:
                self._paths[key] = None
        segs = self._paths[key]
        if segs is None:
            self.ctx.report.degraded["bad-path-data"] += 1
            return
        self._custom(el, out, m, style, segs)

    def _custom(
        self, el: ET.Element, out: list[Node], m: Matrix, style: dict[str, str], segs: list[Seg]
    ) -> None:
        self.budget.spend_segments(len(segs))
        built = custom_geometry(segs, m, self.ctx)
        if built is None:
            return
        geom, (left, top, width, height) = built
        xs = [c[j] for _, c in segs for j in range(0, len(c), 2)]
        ys = [c[j] for _, c in segs for j in range(1, len(c), 2)]
        if xs and (max(xs) - min(xs) == 0 or max(ys) - min(ys) == 0):
            style = self._drop_bbox_gradients(style)
        bbox = (width / self.ctx.scale, height / self.ctx.scale)
        # The geometry is already transformed; m still scales the stroke width.
        self._draw(
            out, self._shape("custom", Box(left, top, width, height), el, style, geom, m, bbox)
        )

    def _drop_bbox_gradients(self, style: dict[str, str]) -> dict[str, str]:
        """A zero-width or zero-height shape cannot use a bounding-box gradient: the SVG
        spec (and every browser, Flow's editor included) paints nothing there."""
        out = dict(style)
        for key in ("fill", "stroke"):
            grad = self.ctx.defs.gradients.get(url_id(out.get(key)) or "")
            if grad is not None and grad.attrs.get("gradientUnits") != "userSpaceOnUse":
                out[key] = "none"
        return out

    # Pictures -----------------------------------------------------------------
    def image(self, el: ET.Element, out: list[Node], m: Matrix, style: dict[str, str]) -> None:
        href = el.get("href") or el.get(XLINK_HREF) or ""
        loaded = self._load_image(href)
        # SVG clips the filtered picture, including the shadow. PowerPoint cannot clip its effect.
        clipped = style.get("clip-path", "").strip().lower() not in ("", "none")
        filtered = style.get("filter", "").strip().lower() not in ("", "none")
        if filtered and (isinstance(loaded, str) or clipped):
            self.ctx.report.degraded["filter"] += 1
        if isinstance(loaded, str):
            self.ctx.report.skipped_images.append(loaded)
            return
        data, size = loaded
        placed, crop = place_image(el, size, self.viewport)
        # Letterboxing leaves a gap between the picture and its SVG filter region.
        bounds = placed[2:] if placed[2:] == (self._x(el, "width"), self._y(el, "height")) else None
        alpha = opacity(style.get("_opacity"))
        self._draw(
            out,
            Picture(
                data=data,
                box=box_from_local(m, self.ctx, *placed),
                crop=crop,
                name=_name(el),
                corner_adj=self._corner_adj(style, min(placed[2], placed[3])),
                alpha_amt=alpha_amount(alpha),
                effect_xml=EMPTY_EFFECTS if clipped else effect_xml(self.ctx, style, m, bounds),
            ),
        )
        self.ctx.report.pictures += 1

    def _load_image(self, href: str) -> tuple[bytes, tuple[int, int]] | str:
        """The picture bytes and size, or the reason it is skipped; only a kept picture holds
        its bytes."""
        if href not in self._images:
            self._images[href] = self._read_image(href)
        return self._images[href]

    def _read_image(self, href: str) -> tuple[bytes, tuple[int, int]] | str:
        data = self.images.read(href, self.svg_dir)
        if data is None:
            return href[:80] if not href.startswith("data:") else "data:…"
        probed = _probe_image(data)
        if probed is None:
            return "undecodable"
        size, image_format = probed
        if image_format not in _DECK_IMAGE_FORMATS:  # e.g. WebP: PowerPoint cannot hold it
            return "unsupported-format"
        kept = self.kept_images.admit(data)
        return (kept, size) if kept is not None else href[:80]

    def _corner_adj(self, style: dict[str, str], short_side: float) -> int | None:
        """A single-rect clip path becomes the picture's rounded-rectangle geometry."""
        clip = url_id(style.get("clip-path"))
        if clip is None:
            return None
        radius = self.ctx.defs.clip_radius.get(clip)
        if radius is None:
            self.ctx.report.degraded["clip-path"] += 1
            return None
        if radius <= 0 or short_side <= 0:
            return None
        return round(min(0.5, radius / short_side) * 100000)

    # Text ---------------------------------------------------------------------
    def text(self, el: ET.Element, out: list[Node], m: Matrix, style: dict[str, str]) -> None:
        self.ctx.report.text_elements_in += 1
        lines, start = text_lines(el, style, self.ctx)
        if not any(run.text.strip() for line in lines for run in line.runs):
            return
        # every run is an object, and ``_draw`` charges the box on top
        self.budget.spend_object(sum(len(line.runs) for line in lines))
        self._draw(out, build_text_box(el, m, style, lines, start, self.ctx))
        self.ctx.report.text_boxes += 1
