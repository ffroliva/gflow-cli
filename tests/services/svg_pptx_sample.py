"""A small SVG shaped like real ``gflow image svg`` output, for the converter's tests.

It carries the elements that output uses (``@import``-only style, filters built from
``feFlood``/``feComposite``/``feGaussianBlur``/``feMorphology``, id'd layer groups with opacity,
``pointer-events`` and ``mix-blend-mode``, ``translate``/``skewX``/``scale`` transforms, images
with a ``filter`` attribute, live text with letter spacing, ``<use>`` of a defs group nested in
transformed groups, and one ``line``) and none it does not (gradients, markers, CSS rules,
``path``, ``rect``, ``clip-path``). The raster layers are tiny generated images, never a real
generation.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image

SAMPLE_SVG = """<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" \
viewBox="0 0 1600 900" width="1600" height="900">
<style>@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;700');</style>
<defs>
<filter id="soften" x="-10%" y="-10%" width="120%" height="120%">
<feFlood flood-color="#000000" flood-opacity="0.25" result="tint"/>
<feComposite in="tint" in2="SourceGraphic" operator="in" result="shade"/>
<feGaussianBlur in="shade" stdDeviation="6"/>
</filter>
<filter id="thicken"><feMorphology operator="dilate" radius="2"/></filter>
<filter id="glow"><feGaussianBlur stdDeviation="3"/></filter>
<g id="badge">
<image href="badge.png" x="0" y="0" width="120" height="120" filter="url(#glow)"/>
</g>
<g id="mark">
<line x1="0" y1="0" x2="80" y2="0" stroke="#336699" stroke-width="4" opacity="0.8"/>
</g>
</defs>
<g id="background" opacity="0.9" pointer-events="none" style="mix-blend-mode: multiply">
<image href="background.png" x="0" y="0" width="1600" height="900" filter="url(#soften)"/>
</g>
<g id="cards" transform="translate(80 120) scale(1.5)">
<g id="card-left" pointer-events="none" style="mix-blend-mode: screen">
<image href="card.jpg" x="0" y="0" width="300" height="200" filter="url(#thicken)"/>
</g>
<g id="card-right" transform="translate(340 0) skewX(-8)">
<use href="#badge" x="10" y="10"/>
</g>
</g>
<g id="ornaments" opacity="0.7" transform="translate(1000 700)">
<g id="row-one"><use href="#badge"/></g>
<g id="row-two" transform="translate(150 0)"><use href="#mark"/></g>
<g id="row-three" transform="translate(0 90) scale(0.8)"><use href="#badge" x="40"/></g>
</g>
<g id="title" pointer-events="none">
<text x="800" y="90" text-anchor="middle" font-family="Inter, sans-serif" font-size="56" \
font-weight="700" letter-spacing="2" text-rendering="geometricPrecision" \
fill="#112233">Quarterly review</text>
</g>
<g id="caption">
<text x="80" y="860" font-family="Inter, sans-serif" font-size="28" \
text-rendering="optimizeLegibility" fill="#445566">Generated locally, edited anywhere</text>
</g>
</svg>
"""


def _image(path: Path, size: tuple[int, int], color: str, fmt: str) -> None:
    buffer = BytesIO()
    Image.new("RGB", size, color).save(buffer, format=fmt)
    path.write_bytes(buffer.getvalue())


def write_sample(folder: Path, name: str = "slide.svg") -> Path:
    """Write the sample SVG and its three tiny raster layers into ``folder``."""
    folder.mkdir(parents=True, exist_ok=True)
    _image(folder / "background.png", (16, 9), "#ddeeff", "PNG")
    _image(folder / "badge.png", (8, 8), "#ff8800", "PNG")
    _image(folder / "card.jpg", (6, 4), "#88aa44", "JPEG")
    svg = folder / name
    svg.write_text(SAMPLE_SVG, encoding="utf-8")
    return svg
