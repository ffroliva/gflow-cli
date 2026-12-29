"""Neutral slide model: what the converter decided to draw, with no PowerPoint types.

Positions are EMU integers. Fill, line, effect and custom geometry travel as DrawingML
fragments (the deck format's own vocabulary, plain strings); a ``DeckWriter`` turns the model
into a file.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

EMPTY_EFFECTS = "<a:effectLst/>"


@dataclass(frozen=True)
class Box:
    left: int
    top: int
    width: int
    height: int
    rotation: float = 0.0


ShapeKind = Literal["rect", "rounded-rect", "oval", "custom"]


@dataclass(frozen=True)
class Shape:
    kind: ShapeKind
    box: Box
    name: str | None
    fill_xml: str
    line_xml: str
    effect_xml: str
    geometry_xml: str | None = None  # only for kind "custom"
    corner_ratio: float | None = None  # only for kind "rounded-rect"


@dataclass(frozen=True)
class Picture:
    data: bytes
    box: Box
    crop: tuple[float, float, float, float]  # left, top, right, bottom
    name: str | None
    corner_adj: int | None  # rounded-rectangle ``adj`` value, when a clip path rounds it
    alpha_amt: int | None  # ``alphaModFix`` amount, when the picture is translucent
    effect_xml: str = EMPTY_EFFECTS


@dataclass(frozen=True)
class Run:
    text: str
    size_pt: float
    bold: bool
    italic: bool
    fill: str | None  # RRGGBB; None leaves the theme colour
    no_fill: bool  # an explicit "none": the run is invisible
    alpha_amt: int | None
    spacing: int | None  # ``spc`` in 1/100 pt
    baseline: int
    latin: str | None
    east: str | None


@dataclass(frozen=True)
class Paragraph:
    align: Literal["left", "center", "right"]
    line_spacing_pt: float
    runs: tuple[Run, ...]


@dataclass(frozen=True)
class TextBox:
    box: Box
    name: str | None
    vertical: str | None  # DrawingML ``bodyPr@vert``
    paragraphs: tuple[Paragraph, ...]


@dataclass
class Group:
    name: str | None
    children: list[Node] = field(default_factory=list["Node"])


Node = Shape | Picture | TextBox | Group


@dataclass
class Slide:
    children: list[Node] = field(default_factory=list[Node])


@dataclass
class Deck:
    width: int = 0  # set from the first SVG
    height: int = 0
    slides: list[Slide] = field(default_factory=list[Slide])
