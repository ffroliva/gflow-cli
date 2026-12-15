"""Credit-free conversion of layered SVG (``gflow image svg``) into an editable PowerPoint deck.

Nano Banana 3's SVG Editor (``NY6MHc``) returns a structured SVG: semantic ``<g>`` layers,
live ``<text>``, vector cards and aligned raster companions. This package maps that SVG onto
native PowerPoint objects, one slide per SVG, so the deck stays editable in PowerPoint:

* ``<text>`` / ``<tspan>`` -> text boxes (paragraphs, runs, East Asian typeface, superscript);
* ``rect`` / ``circle`` / ``ellipse`` / ``line`` -> preset shapes and connectors;
* ``path`` / ``polygon`` / ``polyline`` -> custom geometry (arcs and quadratics become cubics);
* solid, linear and radial gradient fills, stroke, opacity, ``feDropShadow`` -> DrawingML;
* ``<image>`` (sibling file or ``data:`` URI only) -> pictures, cropped like ``slice``;
* every named ``<g>`` -> a PowerPoint group with the same name; ``<use>`` is expanded in place.

The effects the converter knows a deck cannot express (masks, patterns, other filters) are
converted without the effect and counted in ``degraded``; a few are approximated instead (every
dash pattern becomes one dashed preset, marker shapes become a triangle or an open arrow).
Input is untrusted: DTDs/entities are refused before parsing, nesting and ``<use>`` expansion
are capped, and images are read only from the SVG's own folder (rooted and UNC references are
refused unresolved).

Layout: the domain modules (``parse``, ``units``, ``color``, ``style``, ``defs``, ``geometry``,
``drawingml``, ``text``, ``builder``) turn an SVG into the neutral slide ``model``; ``ports``
names the two boundaries (``ImageSource``, ``DeckWriter``), ``adapters`` implements them,
``convert`` is the use case and ``wiring`` assembles it.
"""

from __future__ import annotations

from pathlib import Path

from gflow_cli.services.svg_pptx.result import SvgPptxResult, svg_pptx_result_payload
from gflow_cli.services.svg_pptx.wiring import build_converter

__all__ = ["SvgPptxResult", "build_converter", "convert_svgs_to_pptx", "svg_pptx_result_payload"]


def convert_svgs_to_pptx(svgs: list[Path], output: Path) -> SvgPptxResult:
    """Convert each layered SVG into one native, editable slide of a new deck at ``output``."""
    return build_converter()(svgs, output)
