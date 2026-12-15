"""What a conversion produced, shared by the CLI and MCP adapters."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class SvgPptxResult:
    """The counts, degradations and warnings of one conversion."""

    output_file: Path
    slides: int = 0
    text_boxes: int = 0
    text_elements_in: int = 0
    shapes: int = 0
    pictures: int = 0
    groups: int = 0
    degraded: Counter[str] = field(default_factory=Counter[str])
    skipped_images: list[str] = field(default_factory=list[str])
    warnings: list[str] = field(default_factory=list[str])
    bytes: int = 0


def svg_pptx_result_payload(result: SvgPptxResult) -> dict[str, Any]:
    """The stable JSON result shape shared by the CLI and MCP adapters."""
    return {
        "status": "ok",
        "output_file": str(result.output_file),
        "slides": result.slides,
        "text_boxes": result.text_boxes,
        "text_elements_in": result.text_elements_in,
        "shapes": result.shapes,
        "pictures": result.pictures,
        "groups": result.groups,
        "degraded": dict(sorted(result.degraded.items())),
        "skipped_images": list(result.skipped_images),
        "warnings": list(result.warnings),
        "bytes": result.bytes,
        "charged": "no",
    }
