"""The two real boundaries of the converter: reading images and writing the deck."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from gflow_cli.services.svg_pptx.model import Deck


class ImageSource(Protocol):
    """Resolves an ``<image>`` href to the image bytes, or ``None`` when it may not be read."""

    def read(self, href: str, svg_dir: Path) -> bytes | None:
        """Bytes behind ``href`` as seen from the SVG in ``svg_dir``; ``None`` when refused."""
        ...


class DeckWriter(Protocol):
    """Turns the slide model into the bytes of a deck file."""

    def require(self) -> None:
        """Raise ``SvgConversionError`` with an install hint when the backing library is absent."""
        ...

    def write(self, deck: Deck) -> bytes:
        """The serialized deck."""
        ...
