"""Safe loading of untrusted SVG bytes: no DTDs or entities, UTF-8 only, bounded nesting."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from gflow_cli.errors import SvgConversionError
from gflow_cli.services.svg_pptx.limits import MAX_NESTING, ROUTE

SVG = "{http://www.w3.org/2000/svg}"
XLINK_HREF = "{http://www.w3.org/1999/xlink}href"

_XML_ENCODING = re.compile(rb"^\s*<\?xml[^>]*encoding\s*=\s*[\"']([A-Za-z0-9._-]+)[\"']")


def local(tag: str) -> str:
    """The tag name without its namespace."""
    return tag.rsplit("}", 1)[-1]


def parse_svg(path: Path, data: bytes) -> ET.Element:
    """The root element of ``data``, refusing anything but a safe, well-formed SVG."""
    _refuse_unsafe_xml(path, data)
    try:
        # DTDs and entities were refused above, so expat sees no entity to expand.
        root = ET.fromstring(data)  # noqa: S314
    except ET.ParseError as exc:
        raise SvgConversionError(
            detail=f"SVG {path} is not well-formed XML: {exc}", route=ROUTE
        ) from exc
    if root.tag != f"{SVG}svg":
        raise SvgConversionError(detail=f"{path} is not an SVG document.", route=ROUTE)
    return root


def _refuse_unsafe_xml(path: Path, data: bytes) -> None:
    """Only UTF-8 (or ASCII) without any DTD or entity declaration reaches the parser."""
    declared = _XML_ENCODING.match(data.removeprefix(b"\xef\xbb\xbf")[:1024])
    encoding = declared.group(1).decode().lower() if declared else "utf-8"
    try:
        data.decode("utf-8")
        utf8 = encoding in ("utf-8", "utf8", "us-ascii", "ascii") and b"\x00" not in data
    except UnicodeDecodeError:
        utf8 = False
    if not utf8:
        raise SvgConversionError(
            detail=f"SVG {path} is not UTF-8; only UTF-8 SVG files are converted.", route=ROUTE
        )
    upper = data.upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        raise SvgConversionError(
            detail=f"SVG {path} declares a DTD or entities, which are refused for safety.",
            route=ROUTE,
        )


def check_nesting(path: Path, root: ET.Element) -> None:
    """Refuse a document nested deeper than the converter walks, before walking it."""
    stack = [(root, 1)]
    while stack:
        element, depth = stack.pop()
        if depth > MAX_NESTING:
            raise SvgConversionError(
                detail=f"SVG {path} nests elements more than {MAX_NESTING} deep.", route=ROUTE
            )
        stack.extend((child, depth + 1) for child in element)
