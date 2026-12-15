"""Caps and constants shared by the SVG to PowerPoint converter."""

from __future__ import annotations

ROUTE = "image.pptx"
MAX_SVG_BYTES = 32 * 1024 * 1024
MAX_USE_DEPTH = 8
# Elements one slide may draw through <use>: each expansion is paid for out of this budget,
# so nested references cannot grow a small file into an exponential amount of work.
MAX_USE_ELEMENTS = 1_000
# Element nesting a document may have, <use> expansion included; deeper input is refused.
MAX_NESTING = 100
