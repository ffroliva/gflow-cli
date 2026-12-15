"""Bounded work: the converter refuses input that would take unbounded time or memory."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest

pytest.importorskip("pptx")
from PIL import Image  # noqa: E402
from pptx import Presentation  # noqa: E402

from gflow_cli.errors import SvgConversionError  # noqa: E402
from gflow_cli.services.svg_pptx import convert_svgs_to_pptx, limits  # noqa: E402
from gflow_cli.services.svg_pptx.adapters.pptx_writer import PptxDeckWriter  # noqa: E402
from gflow_cli.services.svg_pptx.convert import convert_svgs  # noqa: E402

_RECT = '<rect width="5" height="5"/>'


def _svg(path: Path, body: str) -> Path:
    path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 900">' + body + "</svg>",
        encoding="utf-8",
    )
    return path


def _with_cap(monkeypatch: pytest.MonkeyPatch, cap: int) -> None:
    # raising=False: the assertion below, not the patch, is what fails on code without a cap
    monkeypatch.setattr(limits, "MAX_OBJECTS_PER_SLIDE", cap, raising=False)


def test_a_slide_over_the_object_cap_is_refused_naming_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_cap(monkeypatch, 20)
    svg = _svg(tmp_path / "s.svg", _RECT * 21)
    out = tmp_path / "deck.pptx"

    with pytest.raises(SvgConversionError, match=r"more than 20 .*one slide") as raised:
        convert_svgs_to_pptx([svg], out)

    assert raised.value.charged == "no"
    assert not out.exists()


def test_a_slide_at_the_object_cap_converts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_cap(monkeypatch, 20)
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([_svg(tmp_path / "s.svg", _RECT * 20)], out)

    assert result.shapes == 20


def test_the_cap_counts_every_kind_of_object_on_a_slide(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_cap(monkeypatch, 20)
    # Ten named groups of one rectangle each draw twenty objects; one text box makes it 21.
    groups = "".join(f'<g id="g{i}">{_RECT}</g>' for i in range(10))
    svg = _svg(tmp_path / "s.svg", groups + '<text x="10" y="10">over</text>')

    with pytest.raises(SvgConversionError, match="more than 20"):
        convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")


def test_objects_drawn_through_use_count_toward_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_cap(monkeypatch, 20)
    svg = _svg(
        tmp_path / "s.svg",
        f'<defs><g id="cluster">{_RECT * 12}</g></defs>'
        '<use href="#cluster"/><use href="#cluster"/>',
    )

    with pytest.raises(SvgConversionError, match="more than 20"):
        convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")


def test_the_cap_is_per_slide_not_per_deck(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _with_cap(monkeypatch, 20)
    first = _svg(tmp_path / "a.svg", _RECT * 20)
    second = _svg(tmp_path / "b.svg", _RECT * 20)

    result = convert_svgs_to_pptx([first, second], tmp_path / "deck.pptx")

    assert (result.slides, result.shapes) == (2, 40)


def test_a_deck_over_the_slide_cap_is_refused_before_any_file_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "MAX_SVGS", 2, raising=False)
    paths = [tmp_path / f"{i}.svg" for i in range(3)]  # none exists: the count is checked first

    with pytest.raises(SvgConversionError, match="more than 2 SVG"):
        convert_svgs_to_pptx(paths, tmp_path / "deck.pptx")


def test_a_deck_at_the_slide_cap_converts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limits, "MAX_SVGS", 2, raising=False)
    paths = [_svg(tmp_path / f"{i}.svg", _RECT) for i in range(2)]

    assert convert_svgs_to_pptx(paths, tmp_path / "deck.pptx").slides == 2


def test_nested_use_fan_out_stays_inside_the_use_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Four references per level over four levels would draw 256 rectangles from one <use>.
    monkeypatch.setattr(limits, "MAX_USE_ELEMENTS", 60)
    levels = ['<g id="l0">' + _RECT * 4 + "</g>"]
    for level in range(1, 4):
        levels.append(f'<g id="l{level}">' + f'<use href="#l{level - 1}"/>' * 4 + "</g>")
    svg = _svg(tmp_path / "s.svg", "<defs>" + "".join(levels) + '</defs><use href="#l3"/>')

    result = convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")

    assert 0 < result.shapes <= 60
    assert result.degraded["use-limit"] > 0


class _CountingImages:
    """An ImageSource that counts how often each href is resolved."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.reads: list[str] = []

    def read(self, href: str, svg_dir: Path) -> bytes | None:
        self.reads.append(href)
        return self.data


def test_an_image_used_many_times_is_resolved_and_decoded_once(tmp_path: Path) -> None:
    buffer = BytesIO()
    Image.new("RGB", (8, 8), "orange").save(buffer, format="PNG")
    images = _CountingImages(buffer.getvalue())
    svg = _svg(
        tmp_path / "s.svg",
        '<defs><g id="p"><image href="p.png" width="10" height="10"/></g></defs>'
        + '<use href="#p"/>' * 40,
    )

    result = convert_svgs([svg], tmp_path / "deck.pptx", images=images, writer=PptxDeckWriter())

    assert result.pictures == 40
    assert images.reads == ["p.png"]


def test_shape_ids_in_a_deck_are_unique(tmp_path: Path) -> None:
    groups = "".join(f'<g id="g{i}"><rect width="5" height="5"/></g>' for i in range(30))
    svg = _svg(tmp_path / "s.svg", groups + '<rect width="5" height="5"/>')
    out = tmp_path / "deck.pptx"
    convert_svgs_to_pptx([svg], out)

    xml = Presentation(str(out)).slides[0].shapes._spTree.xml  # noqa: SLF001
    ids = [part.split('"')[1] for part in xml.split("<p:cNvPr id=")[1:]]

    assert len(ids) == len(set(ids)) == 62  # the tree itself, 30 groups, 31 rectangles


def test_writing_many_groups_does_not_scan_the_slide_once_per_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pptx.oxml.xmlchemy import BaseOxmlElement

    scans = 0
    real = BaseOxmlElement.xpath

    def counting(self: BaseOxmlElement, xpath_str: str) -> object:
        nonlocal scans
        scans += xpath_str == "//@id"  # python-pptx's whole-slide scan for a free shape id
        return real(self, xpath_str)

    monkeypatch.setattr(BaseOxmlElement, "xpath", counting)
    groups = "".join(f'<g id="g{i}"><rect width="5" height="5"/></g>' for i in range(200))
    svg = _svg(tmp_path / "s.svg", groups)

    convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")

    assert scans < 5  # one scan to start turbo mode, not one per group


def test_a_python_pptx_without_the_private_api_is_a_typed_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from importlib.metadata import version

    from pptx.oxml.shapes.groupshape import CT_GroupShape

    monkeypatch.delattr(CT_GroupShape, "new_grpSp")
    svg = _svg(tmp_path / "s.svg", '<g id="g"><rect width="5" height="5"/></g>')

    with pytest.raises(SvgConversionError) as caught:
        convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")

    assert f"python-pptx {version('python-pptx')}" in caught.value.detail
    assert "not supported" in caught.value.detail
    assert not (tmp_path / "deck.pptx").exists()


def _tspans(count: int) -> str:
    return (
        '<text x="1" y="10">' + "".join(f"<tspan>w{i} </tspan>" for i in range(count)) + "</text>"
    )


def test_every_text_run_counts_toward_the_slide_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_cap(monkeypatch, 20)
    svg = _svg(tmp_path / "s.svg", _tspans(21))

    with pytest.raises(SvgConversionError, match=r"more than 20 .*text runs"):
        convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")


def test_a_text_with_as_many_runs_as_the_cap_converts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_cap(monkeypatch, 20)

    result = convert_svgs_to_pptx([_svg(tmp_path / "s.svg", _tspans(20))], tmp_path / "d.pptx")

    assert result.text_boxes == 1
