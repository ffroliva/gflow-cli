"""Pins what the converter makes of an SVG shaped like real ``gflow image svg`` output.

The counts were measured on the converter before it was split into a package and must hold
across any restructuring: they are the observable contract of the conversion.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pptx = pytest.importorskip("pptx")
from pptx import Presentation  # noqa: E402

from gflow_cli.services.svg_pptx import (  # noqa: E402
    convert_svgs_to_pptx,
    svg_pptx_result_payload,
)
from tests.services.svg_pptx_sample import write_sample  # noqa: E402


def test_gflow_shaped_svg_converts_to_the_pinned_counts(tmp_path: Path) -> None:
    svg = write_sample(tmp_path / "in")
    out = tmp_path / "deck.pptx"

    payload = svg_pptx_result_payload(convert_svgs_to_pptx([svg], out))

    assert {
        key: payload[key]
        for key in (
            "slides",
            "text_boxes",
            "text_elements_in",
            "shapes",
            "pictures",
            "groups",
            "degraded",
            "skipped_images",
            "warnings",
        )
    } == {
        "slides": 1,
        "text_boxes": 2,
        "text_elements_in": 2,
        "shapes": 1,
        "pictures": 5,
        "groups": 14,
        "degraded": {"filter": 4, "skew": 1},
        "skipped_images": [],
        "warnings": [],
    }
    assert payload["bytes"] == out.stat().st_size


def test_gflow_shaped_svg_maps_soften_shadow_to_outer_shadow(tmp_path: Path) -> None:
    svg = write_sample(tmp_path / "in")
    out = tmp_path / "deck.pptx"
    convert_svgs_to_pptx([svg], out)

    deck = Presentation(str(out))
    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
    shadows = deck.slides[0]._element.findall(".//a:outerShdw", ns)
    assert len(shadows) == 1
    assert shadows[0].get("dist") == "0"
    clr = shadows[0].find("a:srgbClr", ns)
    assert clr is not None and clr.get("val") == "000000"
    alpha = clr.find("a:alpha", ns)
    assert alpha is not None and alpha.get("val") == "25000"


def test_gflow_shaped_svg_deck_holds_the_text_and_the_layers(tmp_path: Path) -> None:
    svg = write_sample(tmp_path / "in")
    out = tmp_path / "deck.pptx"
    convert_svgs_to_pptx([svg], out)

    deck = Presentation(str(out))

    assert len(deck.slides) == 1
    texts: list[str] = []

    def collect(shapes: object) -> None:
        for shape in shapes:  # type: ignore[attr-defined]
            if shape.shape_type == 6:  # group
                collect(shape.shapes)
            elif shape.has_text_frame and shape.text_frame.text:
                texts.append(shape.text_frame.text)

    collect(deck.slides[0].shapes)
    assert sorted(texts) == ["Generated locally, edited anywhere", "Quarterly review"]
