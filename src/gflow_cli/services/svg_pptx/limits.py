"""Caps and constants shared by the SVG to PowerPoint converter."""

from __future__ import annotations

ROUTE = "image.pptx"
MAX_SVG_BYTES = 32 * 1024 * 1024
# One picture file loaded from beside an SVG; larger files are skipped, not read.
MAX_IMAGE_BYTES = 32 * 1024 * 1024
# Picture bytes one deck may keep, each distinct image counted once however often it is placed;
# a picture past the budget is skipped and listed, as an over-cap file is.
MAX_DECK_IMAGE_BYTES = 128 * 1024 * 1024
MAX_USE_DEPTH = 8
# Elements one slide may draw through <use>: each expansion is paid for out of this budget,
# so nested references cannot grow a small file into an exponential amount of work.
MAX_USE_ELEMENTS = 1_000
# Element nesting a document may have, <use> expansion included; deeper input is refused.
MAX_NESTING = 100
# Shapes, pictures, text boxes, text runs and groups one slide may hold. Each costs the deck
# writer time that grows with the slide, so a hostile or runaway SVG is refused, not run.
MAX_OBJECTS_PER_SLIDE = 5_000
# Path segments one slide may draw, each placement of a path reused through <use> counted again:
# turning a segment into geometry costs time and output size, whatever the object count.
MAX_PATH_SEGMENTS_PER_SLIDE = 500_000
# Fill and line markup one slide may emit. A gradient's stops are written again for every shape
# that paints with it, so many shapes sharing one many-stop gradient cost time and memory
# that neither the object count nor the file size reflects.
MAX_PAINT_XML_BYTES_PER_SLIDE = 32 * 1024 * 1024
# SVG files (slides) one deck may hold; each can draw up to the per-slide object cap.
MAX_SVGS = 100
