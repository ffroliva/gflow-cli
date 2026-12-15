"""The use case: convert layered SVG files into one deck, through the two ports."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from gflow_cli.errors import SvgConversionError
from gflow_cli.services.svg_pptx import limits
from gflow_cli.services.svg_pptx.budget import ImageBudget
from gflow_cli.services.svg_pptx.builder import SlideBuilder
from gflow_cli.services.svg_pptx.context import Context
from gflow_cli.services.svg_pptx.defs import collect_defs
from gflow_cli.services.svg_pptx.geometry import IDENTITY, slide_size
from gflow_cli.services.svg_pptx.model import Deck, Slide
from gflow_cli.services.svg_pptx.parse import check_nesting, parse_svg
from gflow_cli.services.svg_pptx.ports import DeckWriter, ImageSource
from gflow_cli.services.svg_pptx.publish import publish
from gflow_cli.services.svg_pptx.result import SvgPptxResult
from gflow_cli.services.svg_pptx.style import compute_style
from gflow_cli.services.svg_pptx.units import view_box


def _read_svg(path: Path) -> bytes:
    try:
        with path.open("rb") as handle:  # never read past the limit
            data = handle.read(limits.MAX_SVG_BYTES + 1)
    except OSError as exc:
        raise SvgConversionError(
            detail=f"Cannot read SVG {path}: {exc}", route=limits.ROUTE
        ) from exc
    if len(data) > limits.MAX_SVG_BYTES:
        raise SvgConversionError(
            detail=f"SVG {path} is larger than {limits.MAX_SVG_BYTES // (1024 * 1024)} MiB.",
            route=limits.ROUTE,
        )
    return data


def convert_svgs(
    svgs: list[Path], output: Path, *, images: ImageSource, writer: DeckWriter
) -> SvgPptxResult:
    """Convert each layered SVG into one native, editable slide of a new deck at ``output``."""
    if not svgs:
        raise SvgConversionError(detail="No SVG input given.", route=limits.ROUTE)
    if len(svgs) > limits.MAX_SVGS:
        raise SvgConversionError(
            detail=f"A deck holds at most {limits.MAX_SVGS} slides (more than {limits.MAX_SVGS} "
            f"SVG files given: {len(svgs)}).",
            route=limits.ROUTE,
        )
    if output.exists():
        raise SvgConversionError(detail=f"Output already exists: {output}", route=limits.ROUTE)
    if output.suffix.lower() != ".pptx":
        raise SvgConversionError(detail=f"Output must end in .pptx: {output}", route=limits.ROUTE)
    writer.require()

    report = SvgPptxResult(output_file=output)
    deck = Deck()
    kept_images = ImageBudget()
    failing = "the deck"  # the SVG being drawn, until they are all drawn
    try:
        for path in svgs:
            failing = str(path)
            root = parse_svg(path, _read_svg(path))
            _add_slide(deck, path, root, report, images, kept_images)
        failing = "the deck"
        data = writer.write(deck)
    except (OverflowError, RecursionError, ValueError, ZeroDivisionError) as exc:
        # Hostile or broken input (1e999, runaway nesting, a value PowerPoint cannot hold)
        # is a conversion error with its exit code, never a raw traceback.
        raise SvgConversionError(
            detail=f"Cannot convert {failing}: {type(exc).__name__}: {exc}"[:500],
            route=limits.ROUTE,
        ) from exc
    report.warnings.extend(publish(data, output))
    report.bytes = len(data)
    return report


def _add_slide(
    deck: Deck,
    path: Path,
    root: ET.Element,
    report: SvgPptxResult,
    images: ImageSource,
    kept_images: ImageBudget,
) -> None:
    """Draw one SVG as a new slide; the first SVG sets the deck's slide size."""
    check_nesting(path, root)
    vx, vy, vw, vh = view_box(root)
    if not deck.slides:
        deck.width, deck.height = slide_size(vw, vh)
    scale = min(deck.width / vw, deck.height / vh)
    off_x = (deck.width - vw * scale) / 2 - vx * scale
    off_y = (deck.height - vh * scale) / 2 - vy * scale
    if abs(vw / vh - deck.width / deck.height) > 0.01:
        report.warnings.append(f"{path.name}: aspect differs from the first slide; letterboxed.")
    ctx = Context(
        defs=collect_defs(root, report),
        scale=scale,
        offset=(off_x, off_y),
        report=report,
        ids={el.get("id", ""): el for el in root.iter() if el.get("id")},
    )
    slide = Slide()
    root_style = compute_style(root, {"_opacity": "1"}, ctx.defs.classes)
    builder = SlideBuilder(ctx, (vw, vh), images, path.parent.resolve(), kept_images)
    builder.count_lost_effects(root, "svg", root_style, IDENTITY)
    if root_style.get("display") != "none":  # a hidden root leaves a blank slide
        builder.walk(root, slide.children, IDENTITY, root_style)
    deck.slides.append(slide)
    report.slides += 1
