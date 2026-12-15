"""What a slide may still spend (drawn objects, ``<use>`` elements, path segments) and what a
deck may still keep (picture bytes)."""

from __future__ import annotations

from dataclasses import dataclass, field

from gflow_cli.errors import SvgConversionError
from gflow_cli.services.svg_pptx import limits


def segment_cap_error() -> SvgConversionError:
    return SvgConversionError(
        detail=(
            f"An SVG draws more than {limits.MAX_PATH_SEGMENTS_PER_SLIDE:,} path segments "
            "on one slide (a path reused through <use> counts at each placement); "
            "simplify the paths or split it into several SVGs."
        ),
        route=limits.ROUTE,
    )


@dataclass
class ImageBudget:
    """Picture bytes one conversion keeps; equal payloads are stored, and charged, once."""

    remaining: int = field(default_factory=lambda: limits.MAX_DECK_IMAGE_BYTES)
    kept: dict[bytes, bytes] = field(default_factory=dict[bytes, bytes])

    def admit(self, data: bytes) -> bytes | None:
        """The shared copy of ``data``, or ``None`` when keeping it would exceed the budget."""
        known = self.kept.get(data)
        if known is not None:
            return known
        if len(data) > self.remaining:
            return None
        self.remaining -= len(data)
        self.kept[data] = data
        return data


@dataclass
class SlideBudget:
    """Counts down from the limits in force when a slide starts; one instance per slide."""

    objects: int = field(default_factory=lambda: limits.MAX_OBJECTS_PER_SLIDE)
    use_elements: int = field(default_factory=lambda: limits.MAX_USE_ELEMENTS)
    path_segments: int = field(default_factory=lambda: limits.MAX_PATH_SEGMENTS_PER_SLIDE)
    paint_xml_bytes: int = field(default_factory=lambda: limits.MAX_PAINT_XML_BYTES_PER_SLIDE)

    def spend_object(self, count: int = 1) -> None:
        """Account for ``count`` drawn objects (a text run is one); refuse the one past the cap."""
        if self.objects < count:
            raise SvgConversionError(
                detail=(
                    f"An SVG draws more than {limits.MAX_OBJECTS_PER_SLIDE:,} objects (shapes, "
                    "pictures, text boxes, text runs and groups) on one slide; split it into "
                    "several SVGs."
                ),
                route=limits.ROUTE,
            )
        self.objects -= count

    def spend_segments(self, count: int) -> None:
        """Account for the path segments one drawn path turns into geometry."""
        if self.path_segments < count:
            raise segment_cap_error()
        self.path_segments -= count

    def spend_paint(self, size: int) -> None:
        """Account for the fill and line markup one shape emits."""
        if self.paint_xml_bytes < size:
            raise SvgConversionError(
                detail=(
                    f"An SVG emits more than {limits.MAX_PAINT_XML_BYTES_PER_SLIDE:,} bytes of "
                    "fill and line markup on one slide (a gradient with many stops is written "
                    "again for every shape that uses it); reduce its stops or its shapes."
                ),
                route=limits.ROUTE,
            )
        self.paint_xml_bytes -= size

    def spend_use(self, elements: int) -> bool:
        """Take ``elements`` from the ``<use>`` allowance; ``False`` when it cannot cover them."""
        if elements > self.use_elements:
            return False
        self.use_elements -= elements
        return True
