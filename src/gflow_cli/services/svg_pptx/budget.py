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

    def spend_object(self) -> None:
        """Account for one drawn shape, picture, text box or group; refuse the one past the cap."""
        if self.objects <= 0:
            raise SvgConversionError(
                detail=(
                    f"An SVG draws more than {limits.MAX_OBJECTS_PER_SLIDE:,} objects (shapes, "
                    "pictures, text boxes and groups) on one slide; split it into several SVGs."
                ),
                route=limits.ROUTE,
            )
        self.objects -= 1

    def spend_use(self, elements: int) -> bool:
        """Take ``elements`` from the ``<use>`` allowance; ``False`` when it cannot cover them."""
        if elements > self.use_elements:
            return False
        self.use_elements -= elements
        return True
