"""What one slide may still spend: drawn objects, and elements expanded through ``<use>``."""

from __future__ import annotations

from dataclasses import dataclass, field

from gflow_cli.errors import SvgConversionError
from gflow_cli.services.svg_pptx import limits


@dataclass
class SlideBudget:
    """Counts down from the limits in force when a slide starts; one instance per slide."""

    objects: int = field(default_factory=lambda: limits.MAX_OBJECTS_PER_SLIDE)
    use_elements: int = field(default_factory=lambda: limits.MAX_USE_ELEMENTS)
    path_segments: int = field(default_factory=lambda: limits.MAX_PATH_SEGMENTS_PER_SLIDE)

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
            raise SvgConversionError(
                detail=(
                    f"An SVG draws more than {limits.MAX_PATH_SEGMENTS_PER_SLIDE:,} path segments "
                    "on one slide (a path reused through <use> counts at each placement); "
                    "simplify the paths or split it into several SVGs."
                ),
                route=limits.ROUTE,
            )
        self.path_segments -= count

    def spend_use(self, elements: int) -> bool:
        """Take ``elements`` from the ``<use>`` allowance; ``False`` when it cannot cover them."""
        if elements > self.use_elements:
            return False
        self.use_elements -= elements
        return True
