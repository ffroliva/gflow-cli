"""Bounded work: the converter refuses input that would take unbounded time or memory."""

from __future__ import annotations

import xml.etree.ElementTree as ET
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
from gflow_cli.services.svg_pptx.defs import collect_defs  # noqa: E402
from gflow_cli.services.svg_pptx.result import SvgPptxResult  # noqa: E402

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


def test_a_text_box_and_its_runs_that_fit_the_cap_convert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_cap(monkeypatch, 20)

    result = convert_svgs_to_pptx([_svg(tmp_path / "s.svg", _tspans(19))], tmp_path / "d.pptx")

    assert result.text_boxes == 1


class _CountingElement(ET.Element):
    """An element that counts the ``findall`` calls made on it (one per gradient hop)."""

    calls = 0

    def findall(self, path: str, namespaces: dict[str, str] | None = None) -> list[ET.Element]:
        _CountingElement.calls += 1
        return super().findall(path, namespaces)


def test_a_long_href_chain_of_gradients_is_resolved_in_linear_work() -> None:
    chain = 1_000
    svg_ns = "{http://www.w3.org/2000/svg}"
    root = ET.Element(f"{svg_ns}svg")
    for i in range(chain):
        link = _CountingElement(f"{svg_ns}linearGradient", {"id": f"g{i}", "href": f"#g{i + 1}"})
        root.append(link)
    last = _CountingElement(f"{svg_ns}linearGradient", {"id": f"g{chain}"})
    last.append(ET.Element(f"{svg_ns}stop", {"offset": "0", "stop-color": "#102030"}))
    root.append(last)
    _CountingElement.calls = 0

    defs = collect_defs(root, SvgPptxResult(output_file=Path("unused.pptx")))

    assert [s[1] for s in defs.gradients["g0"].stops] == ["102030"]
    assert len(defs.gradients) == chain + 1
    assert _CountingElement.calls < 10 * chain  # unmemoised: about chain**2 / 2 = 500,000


def test_a_marker_is_resolved_once_however_many_lines_reference_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.services.svg_pptx import drawingml

    calls: list[int] = []
    real = drawingml.compute_style

    def counting(*args, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(drawingml, "compute_style", counting)
    children = '<path d="M0 0L1 1" fill="none"/>' * 5  # none of them filled: all are walked
    lines = '<line x2="9" stroke="#000" marker-end="url(#m)"/>' * 20
    svg = _svg(tmp_path / "s.svg", f'<defs><marker id="m">{children}</marker></defs>{lines}')

    result = convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")

    assert result.shapes == 20
    assert len(calls) == 1 + 5  # the marker, then each child once, not once per line


def test_a_sibling_image_over_the_size_cap_is_skipped_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    buffer = BytesIO()
    Image.new("RGB", (40, 20), "red").save(buffer, "PNG")
    (tmp_path / "big.png").write_bytes(buffer.getvalue())
    monkeypatch.setattr(limits, "MAX_IMAGE_BYTES", len(buffer.getvalue()) - 1, raising=False)
    svg = _svg(tmp_path / "s.svg", '<image href="big.png" width="40" height="20"/>')

    result = convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")

    assert result.pictures == 0
    assert result.skipped_images == ["big.png"]


def test_a_sibling_image_at_the_size_cap_is_drawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    buffer = BytesIO()
    Image.new("RGB", (40, 20), "red").save(buffer, "PNG")
    (tmp_path / "ok.png").write_bytes(buffer.getvalue())
    monkeypatch.setattr(limits, "MAX_IMAGE_BYTES", len(buffer.getvalue()), raising=False)
    svg = _svg(tmp_path / "s.svg", '<image href="ok.png" width="40" height="20"/>')

    assert convert_svgs_to_pptx([svg], tmp_path / "deck.pptx").pictures == 1


def test_a_failure_while_writing_the_deck_does_not_name_an_svg(tmp_path: Path) -> None:
    class Exploding:
        def require(self) -> None:
            return None

        def write(self, _deck: object) -> bytes:
            raise ValueError("cannot hold this")

    first = _svg(tmp_path / "first.svg", _RECT)
    last = _svg(tmp_path / "last.svg", _RECT)
    from gflow_cli.services.svg_pptx.adapters.filesystem_images import FilesystemImageSource

    with pytest.raises(SvgConversionError, match="cannot hold this") as raised:
        convert_svgs(
            [first, last],
            tmp_path / "deck.pptx",
            images=FilesystemImageSource(),
            writer=Exploding(),
        )

    assert "last.svg" not in raised.value.detail
    assert "deck" in raised.value.detail


def _png_beside_svg(tmp_path: Path, name: str) -> int:
    buffer = BytesIO()
    Image.new("RGB", (40, 20), "red").save(buffer, "PNG")
    (tmp_path / name).write_bytes(buffer.getvalue())
    return len(buffer.getvalue())


def test_an_image_that_grows_after_the_path_check_is_still_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    size = _png_beside_svg(tmp_path, "big.png")
    monkeypatch.setattr(limits, "MAX_IMAGE_BYTES", size - 1, raising=False)
    real = Path.stat

    def understated(self: Path, *args: object, **kwargs: object) -> os.stat_result:
        found = real(self, *args, **kwargs)  # type: ignore[arg-type]
        if self.name != "big.png":
            return found
        fields = (found.st_mode, found.st_ino, found.st_dev, found.st_nlink, found.st_uid)
        return os.stat_result((*fields, found.st_gid, 1, 0, 0, 0))

    monkeypatch.setattr(Path, "stat", understated)
    svg = _svg(tmp_path / "s.svg", '<image href="big.png" width="40" height="20"/>')

    result = convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")

    assert result.pictures == 0
    assert result.skipped_images == ["big.png"]


def test_the_bytes_read_are_capped_even_when_the_open_file_reports_a_small_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    size = _png_beside_svg(tmp_path, "big.png")
    monkeypatch.setattr(limits, "MAX_IMAGE_BYTES", size - 1, raising=False)
    real = os.fstat

    def understated(fd: int) -> os.stat_result:
        found = real(fd)
        fields = (found.st_mode, found.st_ino, found.st_dev, found.st_nlink, found.st_uid)
        return os.stat_result((*fields, found.st_gid, 1, 0, 0, 0))

    monkeypatch.setattr(os, "fstat", understated)
    svg = _svg(tmp_path / "s.svg", '<image href="big.png" width="40" height="20"/>')

    assert convert_svgs_to_pptx([svg], tmp_path / "deck.pptx").pictures == 0


def test_one_picture_placed_many_times_is_added_to_the_deck_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pptx.package import Package

    added: list[int] = []
    real = Package.get_or_add_image_part

    def counting(self: Package, image_file: object) -> object:
        added.append(1)
        return real(self, image_file)  # type: ignore[arg-type]

    monkeypatch.setattr(Package, "get_or_add_image_part", counting)
    _png_beside_svg(tmp_path, "p.png")
    svg = _svg(tmp_path / "s.svg", '<image href="p.png" width="40" height="20"/>' * 10)
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    assert result.pictures == 10
    assert len(added) == 1  # not one hash of the whole blob per placement
    slide = Presentation(str(out)).slides[0]
    assert [shape.image.sha1 for shape in slide.shapes] == [slide.shapes[0].image.sha1] * 10


def test_a_single_run_text_box_costs_two_objects_the_box_and_its_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _with_cap(monkeypatch, 20)
    text = '<text x="1" y="10">one run</text>'

    with pytest.raises(SvgConversionError, match="more than 20"):
        convert_svgs_to_pptx([_svg(tmp_path / "a.svg", _RECT * 19 + text)], tmp_path / "a.pptx")

    result = convert_svgs_to_pptx(
        [_svg(tmp_path / "b.svg", _RECT * 18 + text)], tmp_path / "b.pptx"
    )
    assert (result.shapes, result.text_boxes) == (18, 1)


def _reused_path(uses: int) -> str:
    path = "M0 0 " + "L1 1 " * 19  # 20 segments
    return (
        f'<defs><path id="p" d="{path}" fill="none" stroke="#000"/></defs>'
        + '<use href="#p"/>' * uses
    )


def test_every_placement_of_a_reused_path_is_charged_its_segments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "MAX_PATH_SEGMENTS_PER_SLIDE", 50, raising=False)

    with pytest.raises(SvgConversionError, match=r"more than 50 path segments"):
        convert_svgs_to_pptx([_svg(tmp_path / "a.svg", _reused_path(3))], tmp_path / "a.pptx")

    result = convert_svgs_to_pptx([_svg(tmp_path / "b.svg", _reused_path(2))], tmp_path / "b.pptx")
    assert result.shapes == 2


def _solid_png(tmp_path: Path, name: str, colour: str) -> int:
    buffer = BytesIO()
    Image.new("RGB", (40, 20), colour).save(buffer, "PNG")
    (tmp_path / name).write_bytes(buffer.getvalue())
    return len(buffer.getvalue())


def _picture_svg(tmp_path: Path, name: str, *files: str) -> Path:
    body = "".join(f'<image href="{f}" width="40" height="20"/>' for f in files)
    return _svg(tmp_path / name, body)


def test_the_deck_keeps_images_up_to_a_byte_budget_and_lists_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sizes = [_solid_png(tmp_path, f"{c}.png", c) for c in ("red", "green", "blue")]
    monkeypatch.setattr(limits, "MAX_DECK_IMAGE_BYTES", sizes[0] + sizes[1], raising=False)
    svg = _picture_svg(tmp_path, "s.svg", "red.png", "green.png", "blue.png")

    result = convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")

    assert result.pictures == 2
    assert result.skipped_images == ["blue.png"]


def test_an_image_shared_by_placements_and_slides_is_charged_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    size = _solid_png(tmp_path, "red.png", "red")
    monkeypatch.setattr(limits, "MAX_DECK_IMAGE_BYTES", size, raising=False)
    first = _picture_svg(tmp_path, "a.svg", "red.png", "red.png")
    second = _picture_svg(tmp_path, "b.svg", "red.png")

    result = convert_svgs_to_pptx([first, second], tmp_path / "deck.pptx")

    assert (result.pictures, result.skipped_images) == (3, [])


def test_an_image_that_is_not_kept_does_not_use_the_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    size = _solid_png(tmp_path, "red.png", "red")
    (tmp_path / "junk.png").write_bytes(b"not an image" * size)
    monkeypatch.setattr(limits, "MAX_DECK_IMAGE_BYTES", size, raising=False)
    svg = _picture_svg(tmp_path, "s.svg", "junk.png", "red.png")

    result = convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")

    assert (result.pictures, result.skipped_images) == (1, ["undecodable"])


def _gradient_rects(stops: int, shapes: int) -> str:
    gs = "".join(f'<stop offset="{i / stops:.4f}" stop-color="#112233"/>' for i in range(stops))
    return (
        f'<defs><linearGradient id="g">{gs}</linearGradient></defs>'
        + '<rect width="10" height="10" fill="url(#g)"/>' * shapes
    )


def test_a_gradient_reused_by_many_shapes_is_charged_for_the_markup_it_emits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "MAX_PAINT_XML_BYTES_PER_SLIDE", 5_000, raising=False)

    with pytest.raises(SvgConversionError, match=r"more than 5,000 bytes"):
        convert_svgs_to_pptx(
            [_svg(tmp_path / "a.svg", _gradient_rects(20, 10))], tmp_path / "a.pptx"
        )

    result = convert_svgs_to_pptx(
        [_svg(tmp_path / "b.svg", _gradient_rects(20, 2))], tmp_path / "b.pptx"
    )
    assert result.shapes == 2


@pytest.mark.parametrize("d", ["M0 0 " + "L1 1 " * 19, "M 0 0 L xx"], ids=["valid", "malformed"])
def test_a_path_reused_through_use_is_parsed_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, d: str
) -> None:
    from gflow_cli.services.svg_pptx import builder

    calls: list[str] = []
    real = builder.parse_path

    def counting(data: str, cap: int) -> object:
        calls.append(data)
        return real(data, cap)

    monkeypatch.setattr(builder, "parse_path", counting)
    body = f'<defs><path id="p" d="{d}" fill="none" stroke="#000"/></defs>' + '<use href="#p"/>' * 5
    result = convert_svgs_to_pptx([_svg(tmp_path / "s.svg", body)], tmp_path / "d.pptx")

    assert calls == [d]
    valid = d.startswith("M0")
    assert result.shapes == (5 if valid else 0)
    assert result.degraded.get("bad-path-data", 0) == (0 if valid else 5)


def _long_path_svg(tmp_path: Path, segments: int) -> Path:
    path = "M0 0 " + "L1 1 " * (segments - 1)
    return _svg(tmp_path / "s.svg", f'<path d="{path}" fill="none" stroke="#000"/>')


def test_a_path_over_the_slide_cap_is_read_only_as_far_as_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.services import svg_path

    cap = 50
    monkeypatch.setattr(limits, "MAX_PATH_SEGMENTS_PER_SLIDE", cap, raising=False)
    tokens: list[int] = []
    segments: list[int] = []
    real_pattern = svg_path._TOKEN

    class _CountingPattern:
        def finditer(self, text: str):  # noqa: ANN202
            for match in real_pattern.finditer(text):
                tokens.append(1)
                yield match

    real_to = svg_path._PathParser._to

    def counting_to(self: object, *args: object) -> None:
        segments.append(1)
        real_to(self, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(svg_path, "_TOKEN", _CountingPattern())
    monkeypatch.setattr(svg_path._PathParser, "_to", counting_to)

    with pytest.raises(SvgConversionError, match=r"more than 50 path segments"):
        convert_svgs_to_pptx([_long_path_svg(tmp_path, 10 * cap)], tmp_path / "a.pptx")

    assert len(segments) == cap + 1  # work stops at the first segment past the cap
    assert len(tokens) <= 3 * (cap + 2)  # and so does reading the text


def test_a_path_exactly_at_the_slide_cap_converts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "MAX_PATH_SEGMENTS_PER_SLIDE", 50, raising=False)

    result = convert_svgs_to_pptx([_long_path_svg(tmp_path, 50)], tmp_path / "a.pptx")

    assert result.shapes == 1
