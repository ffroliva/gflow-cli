"""The per-SVG state every drawing step reads."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from gflow_cli.services.svg_pptx.defs import Defs
from gflow_cli.services.svg_pptx.result import SvgPptxResult


@dataclass
class Context:
    defs: Defs
    scale: float  # EMU per user unit
    offset: tuple[float, float]  # EMU offset (letterboxing)
    report: SvgPptxResult
    ids: dict[str, ET.Element] = field(default_factory=dict[str, ET.Element])
    marker_filled: dict[str, bool] = field(default_factory=dict[str, bool])  # per marker id
