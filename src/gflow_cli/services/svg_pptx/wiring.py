"""Composition root: builds the converter from its adapters.

The CLI and the MCP tool call ``build_converter``; this module and the tests are the only
importers of ``adapters``. Construction runs no logic and has no side effects.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path

from gflow_cli.services.svg_pptx.adapters.filesystem_images import FilesystemImageSource
from gflow_cli.services.svg_pptx.adapters.pptx_writer import PptxDeckWriter
from gflow_cli.services.svg_pptx.convert import convert_svgs
from gflow_cli.services.svg_pptx.result import SvgPptxResult

Converter = Callable[[list[Path], Path], SvgPptxResult]


def build_converter() -> Converter:
    """``(svgs, output) -> SvgPptxResult`` over the filesystem and python-pptx."""
    return partial(convert_svgs, images=FilesystemImageSource(), writer=PptxDeckWriter())
