"""Local SVG to editable PowerPoint conversion (`gflow image pptx`)."""

from __future__ import annotations

import base64
import io
import math
import tracemalloc
from pathlib import Path

import pytest

pptx = pytest.importorskip("pptx")
from PIL import Image  # noqa: E402
from pptx import Presentation  # noqa: E402
from pptx.util import Emu  # noqa: E402

from gflow_cli.errors import SvgConversionError  # noqa: E402
from gflow_cli.services.svg_pptx import (  # noqa: E402
    convert_svgs_to_pptx,
    svg_pptx_result_payload,
)

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def _png(path: Path, size: tuple[int, int] = (40, 20), color: str = "red") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    path.write_bytes(buffer.getvalue())
    return buffer.getvalue()


def _svg(path: Path, body: str, *, view_box: str = "0 0 1600 900") -> Path:
    path.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" '
        f'xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="{view_box}">{body}</svg>',
        encoding="utf-8",
    )
    return path


def _all_shapes(shapes: object) -> list[object]:
    out: list[object] = []
    for shape in shapes:  # type: ignore[attr-defined]
        out.append(shape)
        if shape.shape_type == 6:  # MSO_SHAPE_TYPE.GROUP
            out.extend(_all_shapes(shape.shapes))
    return out


def _texts(deck_path: Path) -> list[str]:
    deck = Presentation(str(deck_path))
    return [
        shape.text_frame.text  # type: ignore[attr-defined]
        for slide in deck.slides
        for shape in _all_shapes(slide.shapes)
        if getattr(shape, "has_text_frame", False) and shape.text_frame.text  # type: ignore[attr-defined]
    ]


def test_text_becomes_editable_text_box_with_east_asian_font(tmp_path: Path) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        '<g id="title-block">'
        '<text x="800" y="100" text-anchor="middle" font-size="48" font-weight="700" '
        'fill="#1A2B3C" font-family="\'Noto Sans SC\', Inter, sans-serif">'
        "2026 智能座舱</text>"
        '<text x="100" y="300" font-size="24" fill="#333">'
        '<tspan x="100" y="300">First line</tspan>'
        '<tspan x="100" dy="36">Second <tspan baseline-shift="super">2</tspan></tspan>'
        "</text></g>",
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    assert result.slides == 1
    assert result.text_boxes == 2
    assert result.text_elements_in == 2
    assert result.groups == 1
    assert _texts(out) == ["2026 智能座舱", "First line\nSecond 2"]
    deck = Presentation(str(out))
    group = deck.slides[0].shapes[0]
    assert group.name == "title-block"
    title = group.shapes[0]
    run = title.text_frame.paragraphs[0].runs[0]
    assert run.font.bold is True
    assert str(run.font.color.rgb) == "1A2B3C"
    assert title.text_frame.paragraphs[0].alignment == 2  # PP_ALIGN.CENTER
    r_pr = run._r.rPr
    assert r_pr.find(f"{_A}ea").get("typeface") == "Noto Sans SC"
    assert r_pr.find(f"{_A}latin").get("typeface") == "Inter"
    body = group.shapes[1]
    assert len(body.text_frame.paragraphs) == 2
    sup = body.text_frame.paragraphs[1].runs[-1]
    assert sup._r.rPr.get("baseline") == "20000"
    # Slide geometry follows the viewBox at PowerPoint's 16:9 width.
    assert deck.slide_width == Emu(12_192_000)
    assert deck.slide_height == Emu(6_858_000)


def test_vector_shapes_map_to_native_geometry_fills_and_shadow(tmp_path: Path) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        "<defs>"
        '<linearGradient id="g" x1="0" y1="0" x2="1" y2="0">'
        '<stop offset="0" stop-color="#ff0000"/><stop offset="1" stop-color="#0000ff" '
        'stop-opacity="0.5"/></linearGradient>'
        '<filter id="sh"><feDropShadow dx="0" dy="4" stdDeviation="6" flood-color="#000" '
        'flood-opacity="0.2"/></filter>'
        '<filter id="blur"><feGaussianBlur stdDeviation="3"/></filter>'
        "</defs>"
        '<rect id="card" x="100" y="100" width="400" height="200" rx="20" fill="url(#g)" '
        'filter="url(#sh)"/>'
        '<circle cx="800" cy="450" r="50" fill="#00ff00" stroke="#000" stroke-width="2" '
        'transform="rotate(30 800 450)"/>'
        '<path d="M 10 10 L 100 10 A 45 45 0 0 1 100 100 Q 50 150 10 100 Z" fill="#123456" '
        'filter="url(#blur)"/>'
        '<line x1="0" y1="800" x2="1600" y2="800" stroke="#ccc" stroke-dasharray="4 4"/>'
        '<rect x="0" y="0" width="10" height="10" mask="url(#m)" fill="#fff"/>',
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    assert result.shapes == 5
    assert result.degraded == {"filter": 1, "mask": 1}
    shapes = list(Presentation(str(out)).slides[0].shapes)
    card = shapes[0]
    assert card.name == "card"
    sp_pr = card._element.spPr
    assert sp_pr.find(f"{_A}prstGeom").get("prst") == "roundRect"
    stops = sp_pr.findall(f"{_A}gradFill/{_A}gsLst/{_A}gs")
    assert [s.find(f"{_A}srgbClr").get("val") for s in stops] == ["FF0000", "0000FF"]
    assert stops[1].find(f"{_A}srgbClr/{_A}alpha").get("val") == "50000"
    assert sp_pr.find(f"{_A}effectLst/{_A}outerShdw") is not None
    circle = shapes[1]
    assert circle._element.spPr.find(f"{_A}prstGeom").get("prst") == "ellipse"
    assert round(circle.rotation) == 30
    path_geom = shapes[2]._element.spPr.find(f"{_A}custGeom")
    assert path_geom is not None
    assert path_geom.findall(f".//{_A}cubicBezTo")  # arc and quadratic became cubics
    line = shapes[3]._element.spPr.find(f"{_A}ln")
    assert line.find(f"{_A}prstDash").get("val") == "dash"


def test_images_load_only_from_svg_folder_or_data_uri(tmp_path: Path) -> None:
    folder = tmp_path / "svgdir"
    folder.mkdir()
    _png(folder / "layer.png", (80, 40))
    secret = _png(tmp_path / "outside.png")
    inline = base64.b64encode(secret).decode()
    svg = _svg(
        folder / "s.svg",
        '<defs><clipPath id="c"><rect x="0" y="0" width="400" height="400" rx="24"/></clipPath>'
        "</defs>"
        '<image href="layer.png" x="0" y="0" width="400" height="400" '
        'preserveAspectRatio="xMidYMid slice" clip-path="url(#c)"/>'
        f'<image xlink:href="data:image/png;base64,{inline}" x="500" y="0" width="40" '
        'height="20"/>'
        '<image href="../outside.png" x="0" y="500" width="40" height="20"/>'
        '<image href="https://example.com/x.png" x="0" y="600" width="40" height="20"/>'
        '<image href="file:///etc/hosts" x="0" y="700" width="40" height="20"/>',
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    assert result.pictures == 2
    assert result.skipped_images == [
        "../outside.png",
        "https://example.com/x.png",
        "file:///etc/hosts",
    ]
    pictures = list(Presentation(str(out)).slides[0].shapes)
    sliced = pictures[0]
    assert sliced.crop_left == pytest.approx(0.25)
    assert sliced.crop_right == pytest.approx(0.25)
    assert sliced._element.spPr.find(f"{_A}prstGeom").get("prst") == "roundRect"


def test_dtd_and_entities_are_refused(tmp_path: Path) -> None:
    bomb = tmp_path / "bomb.svg"
    bomb.write_text(
        '<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY a "aaaaaaaaaa">'
        '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>'
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><text>&b;</text></svg>',
        encoding="utf-8",
    )
    out = tmp_path / "deck.pptx"

    with pytest.raises(SvgConversionError, match="DTD or entities"):
        convert_svgs_to_pptx([bomb], out)
    assert not out.exists()


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("not xml at all", "not well-formed"),
        ('<html xmlns="http://www.w3.org/1999/xhtml"/>', "not an SVG"),
        ('<svg xmlns="http://www.w3.org/2000/svg"/>', "viewBox"),
    ],
)
def test_bad_inputs_raise_typed_error(tmp_path: Path, content: str, message: str) -> None:
    src = tmp_path / "bad.svg"
    src.write_text(content, encoding="utf-8")

    with pytest.raises(SvgConversionError, match=message) as exc_info:
        convert_svgs_to_pptx([src], tmp_path / "deck.pptx")
    assert exc_info.value.charged == "no"


def test_existing_output_and_wrong_suffix_are_refused(tmp_path: Path) -> None:
    svg = _svg(tmp_path / "s.svg", '<rect width="10" height="10"/>')
    existing = tmp_path / "deck.pptx"
    existing.write_bytes(b"keep me")

    with pytest.raises(SvgConversionError, match="already exists"):
        convert_svgs_to_pptx([svg], existing)
    assert existing.read_bytes() == b"keep me"
    with pytest.raises(SvgConversionError, match=r"\.pptx"):
        convert_svgs_to_pptx([svg], tmp_path / "deck.key")


def test_multiple_svgs_make_one_slide_each_and_warn_on_aspect(tmp_path: Path) -> None:
    first = _svg(tmp_path / "a.svg", '<text x="10" y="40" font-size="30">A</text>')
    second = _svg(tmp_path / "b.svg", '<text x="10" y="40" font-size="30">B</text>')
    square = _svg(
        tmp_path / "c.svg", '<text x="10" y="40" font-size="30">C</text>', view_box="0 0 800 800"
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([first, second, square], out)

    assert result.slides == 3
    assert _texts(out) == ["A", "B", "C"]
    assert result.warnings == ["c.svg: aspect differs from the first slide; letterboxed."]
    payload = svg_pptx_result_payload(result)
    assert payload["charged"] == "no"
    assert payload["slides"] == 3
    assert payload["bytes"] == out.stat().st_size


def test_missing_extra_names_the_install_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import builtins

    real_import = builtins.__import__

    def fake_import(name: str, *args: object, **kwargs: object) -> object:
        if name == "pptx" or name.startswith("pptx."):
            raise ImportError("No module named 'pptx'")
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", fake_import)
    svg = _svg(tmp_path / "s.svg", '<rect width="10" height="10"/>')

    with pytest.raises(SvgConversionError) as exc_info:
        convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")
    assert "gflow-cli[pptx]" in (exc_info.value.remediation_hint or "")


def test_bounding_box_gradient_on_a_flat_line_paints_nothing_like_a_browser(
    tmp_path: Path,
) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        '<defs><linearGradient id="d"><stop offset="0" stop-color="#3B82F6"/>'
        '<stop offset="1" stop-color="#152C4E"/></linearGradient></defs>'
        '<line x1="0" y1="186" x2="1500" y2="186" stroke="url(#d)" stroke-width="2"/>'
        '<line x1="0" y1="300" x2="1500" y2="300" stroke="#3B82F6" stroke-width="2"/>',
    )
    out = tmp_path / "deck.pptx"

    convert_svgs_to_pptx([svg], out)

    flat, solid = list(Presentation(str(out)).slides[0].shapes)
    assert flat._element.spPr.find(f"{_A}ln/{_A}noFill") is not None
    assert solid._element.spPr.find(f"{_A}ln/{_A}solidFill") is not None


def test_type_and_class_css_rules_apply_with_class_winning(tmp_path: Path) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        "<style>@import url('https://fonts.googleapis.com/css2?family=Noto+Sans+SC:wght@400;700');"
        "text { font-family: 'Noto Sans SC', 'Noto Sans', sans-serif; fill: #111111; }"
        ".hot { fill: #FF5500; } g > text { fill: #00FF00; }</style>"
        '<text x="10" y="40" font-size="30">普通</text>'
        '<text class="hot" x="10" y="90" font-size="30">强调</text>',
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    assert result.degraded == {"css-selector": 1}  # only the descendant selector
    plain, hot = list(Presentation(str(out)).slides[0].shapes)
    plain_run = plain.text_frame.paragraphs[0].runs[0]
    assert str(plain_run.font.color.rgb) == "111111"
    assert plain_run._r.rPr.find(f"{_A}ea").get("typeface") == "Noto Sans SC"
    assert plain_run._r.rPr.find(f"{_A}latin").get("typeface") == "Noto Sans"
    assert str(hot.text_frame.paragraphs[0].runs[0].font.color.rgb) == "FF5500"


def test_use_expands_referenced_defs_and_stops_cycles(tmp_path: Path) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        '<defs><text id="title" x="10" y="40" font-size="30">全新标题</text>'
        '<g id="loop"><use href="#loop"/></g>'
        '<symbol id="dot"><circle cx="5" cy="5" r="5"/></symbol></defs>'
        '<use href="#title" fill="#0d0e10" y="100"/>'
        '<use href="#dot" x="200" y="200" fill="#FF0000"/>'
        '<use href="#loop"/>'
        '<use href="#missing"/>',
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    assert result.text_boxes == 1
    assert result.shapes == 1
    assert result.degraded == {"use": 2}  # the self-reference and the missing id
    shapes = list(Presentation(str(out)).slides[0].shapes)
    title = shapes[0]
    assert title.name == "title"
    assert title.text_frame.text == "全新标题"
    assert str(title.text_frame.paragraphs[0].runs[0].font.color.rgb) == "0D0E10"
    assert title.top > Emu(0)
    dot = shapes[1]
    fill = dot._element.spPr.find(f"{_A}solidFill/{_A}srgbClr")
    assert fill.get("val") == "FF0000"


def test_dy_moves_inside_a_line_become_superscript_and_subscript(tmp_path: Path) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        '<text x="10" y="100" font-size="32">'
        '<tspan dy="-11" font-size="22">60</tspan><tspan dy="11">Co + ν</tspan>'
        '<tspan dy="6" font-size="22">e</tspan><tspan dy="-6"> ok</tspan>'
        '<tspan x="10" y="160">next line</tspan></text>',
    )
    out = tmp_path / "deck.pptx"

    convert_svgs_to_pptx([svg], out)

    (box,) = list(Presentation(str(out)).slides[0].shapes)
    first, second = box.text_frame.paragraphs
    baselines = [(r.text, r._r.rPr.get("baseline")) for r in first.runs]
    # PowerPoint draws a shifted run at 2/3 size, so size and offset are compensated.
    assert baselines == [("60", "33333"), ("Co + ν", None), ("e", "-18182"), (" ok", None)]
    assert first.runs[0].font.size.pt == pytest.approx(first.runs[1].font.size.pt * 22 / 32 * 1.5)
    assert second.runs[0].text == "next line"
    assert second.runs[0]._r.rPr.get("baseline") is None


def test_stylesheet_rules_beat_presentation_attributes_and_inline_style_beats_both(
    tmp_path: Path,
) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        "<style>text { font-family: 'Noto Sans SC'; fill: #222222; }</style>"
        '<text font-family="Arial" fill="#999999" x="10" y="40" font-size="30">表</text>'
        '<text style="fill:#FF0000" x="10" y="90" font-size="30">内联</text>',
    )
    out = tmp_path / "deck.pptx"

    convert_svgs_to_pptx([svg], out)

    sheet, inline = list(Presentation(str(out)).slides[0].shapes)
    run = sheet.text_frame.paragraphs[0].runs[0]
    assert run._r.rPr.find(f"{_A}ea").get("typeface") == "Noto Sans SC"
    assert str(run.font.color.rgb) == "222222"
    assert str(inline.text_frame.paragraphs[0].runs[0].font.color.rgb) == "FF0000"


def test_effects_the_deck_cannot_keep_are_counted_and_empty_groups_pruned(
    tmp_path: Path,
) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        '<defs><filter id="sh"><feDropShadow dx="0" dy="2" stdDeviation="2"/></filter></defs>'
        '<g id="card" filter="url(#sh)"><rect width="10" height="10"/></g>'
        '<rect x="50" width="10" height="10" transform="skewX(20)"/>'
        '<text x="10" y="200" transform="scale(-1 1)">mirror</text>'
        '<g id="ghost"><image href="missing.png" width="10" height="10"/></g>',
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    assert result.degraded == {"filter": 1, "skew": 1, "mirror": 1}
    assert result.skipped_images == ["missing.png"]
    names = [shape.name for shape in Presentation(str(out)).slides[0].shapes]
    assert "card" in names
    assert "ghost" not in names
    assert result.groups == 1


@pytest.mark.parametrize(
    "payload",
    [
        (
            '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE svg [<!ENTITY a "aaaa">]>'
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9"><text>&a;</text></svg>'
        ).encode("utf-16"),
        b"<!-- " + b"x" * 5000 + b' --><!DOCTYPE svg SYSTEM "http://example.com/x.dtd">'
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9"/>',
        b'<?xml version="1.0" encoding="UTF-7"?><svg xmlns="http://www.w3.org/2000/svg"/>',
        b'\xef\xbb\xbf<?xml version="1.0" encoding="ISO-8859-1"?>'
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9"><text>caf\xe9</text></svg>',
    ],
    ids=["utf16-entity-bomb", "late-doctype", "utf7", "bom-then-latin1"],
)
def test_non_utf8_and_late_doctype_are_refused(tmp_path: Path, payload: bytes) -> None:
    src = tmp_path / "bad.svg"
    src.write_bytes(payload)

    with pytest.raises(SvgConversionError, match="UTF-8|DTD"):
        convert_svgs_to_pptx([src], tmp_path / "deck.pptx")
    assert not (tmp_path / "deck.pptx").exists()


def test_vertical_writing_mode_becomes_a_vertical_text_box(tmp_path: Path) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        "<style>.col { writing-mode: vertical-rl; font-size: 34px; letter-spacing: 6px; }</style>"
        '<text class="col" x="300" y="100">春江潮水连海平</text>',
    )
    out = tmp_path / "deck.pptx"

    convert_svgs_to_pptx([svg], out)

    (box,) = list(Presentation(str(out)).slides[0].shapes)
    assert box.text_frame._txBody.bodyPr.get("vert") == "eaVert"
    assert box.height > box.width * 4  # a tall column, not a wide line
    assert box.text_frame.text == "春江潮水连海平"


def test_marker_end_becomes_a_line_end_arrowhead(tmp_path: Path) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        '<defs><marker id="head" markerWidth="12" markerHeight="12" orient="auto">'
        '<path d="M0 0 L10 5 L0 10 z" fill="#333"/></marker>'
        '<marker id="open" markerWidth="4" orient="auto">'
        '<path d="M0 0 L5 5 L0 10" style="fill:none;stroke:#333"/></marker>'
        '<marker id="empty" markerWidth="0"><path d="M0 0 L10 5 L0 10 z"/></marker></defs>'
        '<line x1="10" y1="50" x2="200" y2="50" stroke="#333" stroke-width="3"'
        ' marker-end="url(#head)"/>'
        '<path d="M10 90 L200 90" stroke="#333" marker-start="url(#open)"/>'
        '<line x1="10" y1="120" x2="200" y2="120" stroke="#333" marker-end="url(#empty)"/>'
        '<line x1="10" y1="150" x2="200" y2="150" stroke="none" marker-end="url(#head)"/>'
        '<g marker-end="url(#head)"><rect x="300" width="10" height="10"/></g>',
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    first, second, empty, _unstroked, box = list(Presentation(str(out)).slides[0].shapes)
    assert box._element.spPr.find(f"{_A}ln/{_A}tailEnd") is None
    tail = first._element.spPr.find(f"{_A}ln/{_A}tailEnd")
    assert (tail.get("type"), tail.get("w")) == ("triangle", "lg")
    head = second._element.spPr.find(f"{_A}ln/{_A}headEnd")
    assert (head.get("type"), head.get("w")) == ("arrow", "med")
    assert empty._element.spPr.find(f"{_A}ln/{_A}tailEnd") is None
    assert result.degraded == {"marker": 1}


def _fill_alpha(shape: object) -> str | None:
    alpha = shape._element.spPr.find(f"{_A}solidFill/{_A}srgbClr/{_A}alpha")  # type: ignore[attr-defined]
    return None if alpha is None else alpha.get("val")


def test_cascaded_opacity_root_style_and_single_stop_gradients(tmp_path: Path) -> None:
    src = tmp_path / "s.svg"
    src.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 900" fill="#ff0000"'
        ' opacity=".5"><style>.faint { opacity: .5 }</style>'
        '<defs><linearGradient id="one"><stop offset="0" stop-color="#00ff00"'
        ' stop-opacity=".5"/></linearGradient><linearGradient id="none"/></defs>'
        '<rect width="10" height="10"/>'
        '<rect class="faint" x="20" width="10" height="10"/>'
        '<rect x="40" width="10" height="10" fill="url(#one)"/>'
        '<rect x="60" width="10" height="10" fill="url(#none)"/></svg>',
        encoding="utf-8",
    )
    out = tmp_path / "deck.pptx"

    convert_svgs_to_pptx([src], out)

    root_paint, faint, one_stop, no_stop = list(Presentation(str(out)).slides[0].shapes)
    color = root_paint._element.spPr.find(f"{_A}solidFill/{_A}srgbClr")
    assert (color.get("val"), _fill_alpha(root_paint)) == ("FF0000", "50000")
    assert _fill_alpha(faint) == "25000"
    solid = one_stop._element.spPr.find(f"{_A}solidFill/{_A}srgbClr")
    assert (solid.get("val"), _fill_alpha(one_stop)) == ("00FF00", "25000")
    assert no_stop._element.spPr.find(f"{_A}noFill") is not None


def test_slice_alignment_hidden_groups_nested_viewports_and_styled_clips(
    tmp_path: Path,
) -> None:
    _png(tmp_path / "wide.png", (80, 40))
    svg = _svg(
        tmp_path / "s.svg",
        '<defs><clipPath id="c"><circle r="5"/></clipPath></defs>'
        '<image href="wide.png" width="100" height="100" preserveAspectRatio="xMinYMid slice"/>'
        '<g visibility="hidden"><rect id="shown" visibility="visible" x="200" width="10"'
        ' height="10"/><rect id="hidden" x="220" width="10" height="10"/></g>'
        '<svg x="300" width="10" height="10" viewBox="0 0 100 100">'
        '<rect id="scaled" width="100" height="100"/></svg>'
        '<rect id="clipped" x="400" width="10" height="10" style="clip-path:url(#c)"/>',
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    shapes = list(Presentation(str(out)).slides[0].shapes)
    assert (shapes[0].crop_left, shapes[0].crop_right) == (0, pytest.approx(0.5))
    assert [s.name for s in shapes[1:]] == ["shown", "scaled", "clipped"]
    assert shapes[2].width == shapes[1].width
    assert result.degraded == {"clip-path": 1}


def test_path_stroke_scales_with_its_transform(tmp_path: Path) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        '<path d="M0 0 L10 0" stroke="#000" stroke-width="4" transform="scale(2)"/>'
        '<path d="M0 50 L10 50" stroke="#000" stroke-width="4"/>',
    )
    out = tmp_path / "deck.pptx"

    convert_svgs_to_pptx([svg], out)

    scaled, plain = list(Presentation(str(out)).slides[0].shapes)
    width = int(plain._element.spPr.find(f"{_A}ln").get("w"))
    assert int(scaled._element.spPr.find(f"{_A}ln").get("w")) == 2 * width


def test_text_links_first_span_position_paint_alpha_and_text_paths(tmp_path: Path) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        '<text x="10" y="20" font-size="20"><tspan x="100" y="200">Title</tspan></text>'
        '<text x="10" y="400" font-size="20">See <a href="https://example.org">Hello</a></text>'
        '<text x="10" y="500" font-size="20" fill="#ff000000">Ghost</text>'
        '<g writing-mode="vertical-rl"><text x="900" y="100" font-size="20">竖排</text></g>'
        '<text x="10" y="600"><textPath href="#p">On a curve</textPath></text>',
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    title, link, ghost, vertical = list(Presentation(str(out)).slides[0].shapes)
    scale = 12_192_000 / 1600
    assert title.left == pytest.approx(100 * scale, abs=2)
    assert title.top < 200 * scale < title.top + title.height
    assert link.text_frame.text == "See Hello"
    rpr = ghost.text_frame.paragraphs[0].runs[0]._r.find(f"{_A}rPr")
    assert rpr.find(f"{_A}solidFill/{_A}srgbClr/{_A}alpha").get("val") == "0"
    assert vertical.text_frame._txBody.bodyPr.get("vert") == "eaVert"
    assert result.degraded == {"text:textPath": 1}


def test_tall_viewbox_fits_powerpoint_slide_limits(tmp_path: Path) -> None:
    svg = _svg(tmp_path / "s.svg", '<rect width="10" height="10"/>', view_box="0 0 100 500")
    out = tmp_path / "deck.pptx"

    convert_svgs_to_pptx([svg], out)

    deck = Presentation(str(out))
    assert deck.slide_height == 51_206_400
    assert deck.slide_width == pytest.approx(51_206_400 / 5, abs=1)


def test_publish_without_hard_links_never_replaces_and_cleanup_only_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.services.svg_pptx import publish as pub

    real_link = pub.os.link

    def no_links(src: object, dst: object) -> None:
        raise PermissionError("hard links not supported")

    monkeypatch.setattr(pub.os, "link", no_links)
    out = tmp_path / "deck.pptx"
    assert pub.publish(b"deck", out) == []
    assert out.read_bytes() == b"deck"
    with pytest.raises(SvgConversionError, match="already exists"):
        pub.publish(b"other", out)
    assert out.read_bytes() == b"deck"
    assert [p.name for p in tmp_path.iterdir()] == ["deck.pptx"]

    monkeypatch.setattr(pub.os, "link", real_link)
    real_unlink = Path.unlink

    def stuck_temp(self: Path, missing_ok: bool = False) -> None:
        if self.name.endswith(".tmp"):
            raise PermissionError("busy")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", stuck_temp)
    warnings = pub.publish(b"deck", tmp_path / "second.pptx")
    assert (tmp_path / "second.pptx").read_bytes() == b"deck"
    assert len(warnings) == 1 and "could not be removed" in warnings[0]


def test_a_parent_that_is_a_file_is_a_conversion_error(tmp_path: Path) -> None:
    (tmp_path / "blocked").write_bytes(b"x")
    svg = _svg(tmp_path / "s.svg", "<rect width='10' height='10'/>")

    with pytest.raises(SvgConversionError, match="Cannot create"):
        convert_svgs_to_pptx([svg], tmp_path / "blocked" / "deck.pptx")


def test_the_fallback_publish_exposes_the_final_name_only_when_complete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.services.svg_pptx import publish as pub

    def no_links(src: object, dst: object) -> None:
        raise PermissionError("hard links not supported")

    out = tmp_path / "deck.pptx"
    real_open = Path.open

    def guarded_open(self: Path, *args: object, **kwargs: object) -> object:
        if self == out:
            pytest.fail("the final name was created before the deck was complete")
        return real_open(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(pub.os, "link", no_links)
    monkeypatch.setattr(Path, "open", guarded_open)

    assert pub.publish(b"deck", out) == []
    monkeypatch.undo()
    assert out.read_bytes() == b"deck"


def test_without_hard_links_or_an_atomic_rename_nothing_is_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    from gflow_cli.services.svg_pptx import publish as pub

    def no_links(src: object, dst: object) -> None:
        raise PermissionError("hard links not supported")

    def no_rename(src: object, dst: object) -> None:
        raise OSError(errno.ENOSYS, "no atomic no-replace rename")

    monkeypatch.setattr(pub.os, "link", no_links)
    monkeypatch.setattr(pub, "no_replace_rename", no_rename, raising=False)
    out = tmp_path / "deck.pptx"

    with pytest.raises(SvgConversionError, match="Cannot publish"):
        pub.publish(b"deck", out)

    assert list(tmp_path.iterdir()) == []


def test_size_limit_is_enforced_while_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.services.svg_pptx import limits

    monkeypatch.setattr(limits, "MAX_SVG_BYTES", 200)
    at_limit = _svg(tmp_path / "ok.svg", "")
    at_limit.write_bytes(at_limit.read_bytes().ljust(200))
    over = tmp_path / "big.svg"
    over.write_bytes(at_limit.read_bytes() + b" ")

    huge = tmp_path / "huge.svg"
    with huge.open("wb") as handle:  # sparse: 64 MiB on paper, nothing on disk
        handle.truncate(64 * 1024 * 1024)

    convert_svgs_to_pptx([at_limit], tmp_path / "ok.pptx")
    with pytest.raises(SvgConversionError, match="larger than"):
        convert_svgs_to_pptx([over], tmp_path / "big.pptx")
    tracemalloc.start()
    try:
        with pytest.raises(SvgConversionError, match="larger than"):
            convert_svgs_to_pptx([huge], tmp_path / "huge.pptx")
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 1024 * 1024  # read stopped at the limit, not at the end of the file


def test_failed_temp_write_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.services.svg_pptx import publish as pub

    def partial_write(self: Path, data: bytes) -> int:
        with self.open("wb") as handle:
            handle.write(data[:2])
        raise OSError(27, "File too large")

    monkeypatch.setattr(Path, "write_bytes", partial_write)
    with pytest.raises(SvgConversionError, match="Cannot write"):
        pub.publish(b"deck", tmp_path / "deck.pptx")
    assert list(tmp_path.iterdir()) == []


def test_image_clip_path_in_style_rounds_the_picture(tmp_path: Path) -> None:
    _png(tmp_path / "p.png", (40, 40))
    svg = _svg(
        tmp_path / "s.svg",
        '<defs><clipPath id="c"><rect width="100" height="100" rx="12"/></clipPath></defs>'
        '<image href="p.png" width="100" height="100" style="clip-path:url(#c)"/>',
    )
    out = tmp_path / "deck.pptx"

    convert_svgs_to_pptx([svg], out)

    picture = next(iter(Presentation(str(out)).slides[0].shapes))
    assert picture._element.spPr.find(f"{_A}prstGeom").get("prst") == "roundRect"


def test_utf8_with_a_bom_still_converts(tmp_path: Path) -> None:
    src = tmp_path / "bom.svg"
    src.write_bytes(
        b'\xef\xbb\xbf<?xml version="1.0" encoding="UTF-8"?>'
        b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 160 90">'
        + '<text x="10" y="40" font-size="20">café 中文</text></svg>'.encode()
    )
    out = tmp_path / "deck.pptx"

    convert_svgs_to_pptx([src], out)

    box = next(iter(Presentation(str(out)).slides[0].shapes))
    assert box.text_frame.text == "café 中文"


def test_root_effects_are_counted_and_a_hidden_root_leaves_a_blank_slide(tmp_path: Path) -> None:
    blurred = tmp_path / "blur.svg"
    blurred.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 160 90" filter="url(#b)">'
        '<defs><filter id="b"><feGaussianBlur stdDeviation="4"/></filter></defs>'
        '<rect width="10" height="10"/></svg>',
        encoding="utf-8",
    )
    hidden = tmp_path / "hidden.svg"
    hidden.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 160 90" display="none">'
        '<rect width="10" height="10"/></svg>',
        encoding="utf-8",
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([blurred, hidden], out)

    first, second = Presentation(str(out)).slides
    assert result.degraded == {"filter": 1}
    assert len(first.shapes) == 1
    assert len(second.shapes) == 0


def test_marker_none_zero_size_viewports_hidden_links_and_unpainted_text(tmp_path: Path) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        '<line x1="0" y1="10" x2="100" y2="10" stroke="none" marker-end="none"'
        ' marker-mid="none"/>'
        '<svg width="0" height="50" viewBox="0 0 10 10"><rect id="gone" width="10" height="10"/>'
        "</svg>"
        '<text x="10" y="200" font-size="20">Shown<a display="none">Hidden</a> tail</text>'
        '<text x="10" y="300" font-size="20" fill="none">Ghost</text>'
        '<text x="10" y="400" font-size="20" fill="currentColor">Seen</text>',
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    shapes = list(Presentation(str(out)).slides[0].shapes)
    assert "gone" not in [s.name for s in shapes]
    shown, ghost, seen = [s for s in shapes if s.has_text_frame and s.text_frame.text]
    assert shown.text_frame.text == "Shown tail"
    rpr = ghost.text_frame.paragraphs[0].runs[0]._r.find(f"{_A}rPr")
    assert rpr.find(f"{_A}noFill") is not None
    unread = seen.text_frame.paragraphs[0].runs[0]._r.find(f"{_A}rPr")
    assert unread is None or unread.find(f"{_A}noFill") is None  # unreadable paint stays visible
    assert result.degraded == {}


def test_transparent_text_fill_is_an_explicit_no_fill(tmp_path: Path) -> None:
    svg = _svg(tmp_path / "s.svg", '<text x="10" y="40" fill="transparent">Ghost</text>')
    out = tmp_path / "deck.pptx"

    convert_svgs_to_pptx([svg], out)

    box = next(iter(Presentation(str(out)).slides[0].shapes))
    rpr = box.text_frame.paragraphs[0].runs[0]._r.find(f"{_A}rPr")
    assert rpr.find(f"{_A}noFill") is not None


@pytest.mark.parametrize(
    "href",
    [
        "//host/share/a.png",
        "\\\\host\\share\\a.png",
        "/abs/a.png",
        "\\rooted\\a.png",
        "C:a.png",
        "\\??\\UNC\\host\\share\\a.png",
        "/??/UNC/host/share/a.png",
    ],
)
def test_unc_and_rooted_image_paths_are_refused_before_any_filesystem_access(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, href: str
) -> None:
    # On Windows, resolving //host/share can open an SMB connection to that host.
    svg = _svg(tmp_path / "s.svg", f'<image href="{href}" width="40" height="20"/>')
    out = tmp_path / "deck.pptx"
    touched: list[str] = []
    real_resolve = Path.resolve

    def spy(self: Path, strict: bool = False) -> Path:
        touched.append(str(self))
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", spy)

    result = convert_svgs_to_pptx([svg], out)

    assert result.pictures == 0
    assert result.skipped_images == [href]
    assert set(touched) <= {str(tmp_path)}  # only the SVG's own folder was resolved


def test_css_and_transform_parsing_stay_linear_on_unbraced_text(tmp_path: Path) -> None:
    import time

    noise = "a" * 40_000
    svg = _svg(
        tmp_path / "s.svg",
        f"<style>{noise} /* {noise}</style>"
        f"<style>{'a(' * 20_000}</style>"
        f'<rect width="10" height="10" transform="{"a(" * 20_000}"/>'
        f'<rect width="10" height="10" transform="{noise}"/>',
    )
    out = tmp_path / "deck.pptx"

    started = time.perf_counter()
    result = convert_svgs_to_pptx([svg], out)

    assert time.perf_counter() - started < 5
    assert result.shapes == 2


def test_css_rules_inside_media_blocks_and_after_import_still_apply(tmp_path: Path) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        "<style>@import url(x.css); .a { fill: #00ff00 } "
        "@media print { .b { fill: #0000ff } } /* .c { fill: red } */</style>"
        '<rect class="a" width="10" height="10"/><rect class="b" x="20" width="10" height="10"/>',
    )
    out = tmp_path / "deck.pptx"

    convert_svgs_to_pptx([svg], out)

    fills = [
        s._element.spPr.find(f"{_A}solidFill/{_A}srgbClr").get("val")
        for s in Presentation(str(out)).slides[0].shapes
    ]
    assert fills == ["00FF00", "0000FF"]


def test_percentage_sizes_resolve_against_the_viewport(tmp_path: Path) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        '<rect width="100%" height="100%" fill="#eeeeee"/>'
        '<circle cx="50%" cy="50%" r="10%" fill="#ff0000"/>',
        view_box="0 0 1600 900",
    )
    out = tmp_path / "deck.pptx"

    convert_svgs_to_pptx([svg], out)

    deck = Presentation(str(out))
    background, circle = list(deck.slides[0].shapes)
    assert (background.left, background.top) == (0, 0)
    assert (background.width, background.height) == (deck.slide_width, deck.slide_height)
    assert abs(circle.left + circle.width / 2 - deck.slide_width / 2) <= 1


@pytest.mark.parametrize(
    ("paint", "expected"),
    [
        ("navy", "000080"),
        ("RebeccaPurple", "663399"),
        ("hsl(120, 100%, 25%)", "008000"),
        ("hsla(240deg 100% 50% / 50%)", "0000FF"),
        ("rgb(255 0 0)", "FF0000"),
        ("#0f08", "00FF00"),
    ],
)
def test_named_hsl_and_modern_colours_are_painted(
    tmp_path: Path, paint: str, expected: str
) -> None:
    svg = _svg(tmp_path / "s.svg", f'<rect width="10" height="10" fill="{paint}"/>')
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    shape = next(iter(Presentation(str(out)).slides[0].shapes))
    assert shape._element.spPr.find(f"{_A}solidFill/{_A}srgbClr").get("val") == expected
    assert result.degraded == {}


def test_an_unreadable_colour_is_counted_and_drawn_with_the_svg_default(tmp_path: Path) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        '<rect width="10" height="10" fill="notacolour" stroke="nope"/>'
        '<text x="10" y="40" fill="hsl(oops)">Kept</text>',
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    rect = next(iter(Presentation(str(out)).slides[0].shapes))
    assert rect._element.spPr.find(f"{_A}solidFill/{_A}srgbClr").get("val") == "000000"
    assert rect._element.spPr.find(f"{_A}ln/{_A}noFill") is not None
    assert result.degraded == {"unreadable-color": 3}
    assert _texts(out) == ["Kept"]


@pytest.mark.parametrize(
    "body",
    [
        '<rect x="1e999" width="1e999" height="10"/>',
        '<rect width="10" height="10" transform="scale(1e999) rotate(1e999)"/>',
        '<defs><linearGradient id="g"><stop offset="0" stop-color="#12345zz"/>'
        '<stop offset="1" stop-color="rgb(1e999, 0, 0)"/></linearGradient></defs>'
        '<rect width="10" height="10" fill="url(#g)"/>',
    ],
)
def test_overflowing_numbers_and_bad_stop_colours_still_convert(tmp_path: Path, body: str) -> None:
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([_svg(tmp_path / "s.svg", body)], out)

    assert result.slides == 1
    assert out.is_file()


def test_an_untyped_failure_inside_the_converter_raises_the_typed_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.services.svg_pptx import builder

    def explode(*_args: object) -> None:
        raise ValueError("bad value")

    monkeypatch.setattr(builder.SlideBuilder, "walk", explode)
    out = tmp_path / "deck.pptx"

    with pytest.raises(SvgConversionError, match="Cannot convert .*ValueError: bad value"):
        convert_svgs_to_pptx([_svg(tmp_path / "s.svg", "<g/>")], out)

    assert not out.exists()


def test_deep_nesting_raises_the_typed_error(tmp_path: Path) -> None:
    svg = _svg(tmp_path / "s.svg", "<g>" * 5_000 + "<rect width='1' height='1'/>" + "</g>" * 5_000)
    out = tmp_path / "deck.pptx"

    with pytest.raises(SvgConversionError, match="nests elements more than"):
        convert_svgs_to_pptx([svg], out)


def test_nesting_built_through_use_raises_the_typed_error(tmp_path: Path) -> None:
    # Each file is shallow on its own; <use> stacks the 60-deep chains on top of each other.
    chain = "<g>" * 60 + "<rect width='1' height='1'/>" + "</g>" * 60
    body = (
        f'<defs><g id="a">{chain}</g>'
        f'<g id="b">{"<g>" * 60}<use href="#a"/>{"</g>" * 60}</g></defs><use href="#b"/>'
    )
    out = tmp_path / "deck.pptx"

    with pytest.raises(SvgConversionError, match="nests elements more than"):
        convert_svgs_to_pptx([_svg(tmp_path / "s.svg", body)], out)


def test_composite_shadow_filters_map_to_outer_shadow_on_shapes_and_images(tmp_path: Path) -> None:
    _png(tmp_path / "layer.png", (10, 10), "#224466")
    svg = _svg(
        tmp_path / "s.svg",
        "<defs>"
        '<filter id="soft">'
        '<feFlood flood-color="#112233" flood-opacity="0.4" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="4 8" result="b"/>'
        '<feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>'
        "</filter>"
        '<filter id="drop">'
        '<feOffset dx="3" dy="4" in="SourceAlpha" result="off"/>'
        '<feGaussianBlur in="off" stdDeviation="5" result="b"/>'
        '<feFlood style="flood-color: rgba(16, 32, 48, 0.5)" result="f"/>'
        '<feComposite in="f" in2="b" operator="in" result="s"/>'
        '<feMerge><feMergeNode in="s"/><feMergeNode in="SourceGraphic"/></feMerge>'
        "</filter>"
        '<filter id="over">'
        '<feFlood flood-color="#000" flood-opacity="0.25" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="3" result="b"/>'
        '<feComposite operator="over" in="SourceGraphic" in2="b"/>'
        "</filter>"
        "</defs>"
        '<rect x="10" y="10" width="100" height="80" fill="#fff" filter="url(#drop)"/>'
        '<image href="layer.png" x="200" y="20" width="100" height="100" filter="url(#soft)"/>'
        '<rect x="350" y="10" width="40" height="40" fill="#fff" filter="url(#over)"/>',
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    assert dict(result.degraded) == {}
    deck = Presentation(str(out))
    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
    shadows = deck.slides[0]._element.findall(".//a:outerShdw", ns)
    assert len(shadows) == 3
    rect_sh, img_sh, over_sh = shadows
    assert int(rect_sh.get("dist")) > 0
    assert rect_sh.find("a:srgbClr", ns).get("val") == "102030"
    assert rect_sh.find("a:srgbClr/a:alpha", ns).get("val") == "50000"
    assert img_sh.get("dist") == "0"
    # stdDeviation="4 8" averages to 6 -> blurRad = 12 * scale
    scale = deck.slide_width / 1600
    assert int(img_sh.get("blurRad")) == round(12 * scale)
    assert img_sh.find("a:srgbClr", ns).get("val") == "112233"
    assert img_sh.find("a:srgbClr/a:alpha", ns).get("val") == "40000"
    assert int(over_sh.get("blurRad")) == round(6 * scale)


@pytest.mark.parametrize("axis", ["dx", "dy"])
@pytest.mark.parametrize("element", ["rect", "ellipse", 'image href="layer.png"'])
def test_hard_shadow_default_region(tmp_path: Path, axis: str, element: str) -> None:
    _png(tmp_path / "layer.png", (10, 10), "#224466")
    cases = [
        (-56, False),
        (-55, False),
        (-54, True),
        (-6, True),
        (-5, True),
        (-4, True),
        (4, True),
        (5, True),
        (6, True),
        (54, True),
        (55, False),
        (56, False),
    ]
    size = 'rx="25" ry="25"' if element == "ellipse" else 'width="50" height="50"'
    body = ""
    for index, (shift, _) in enumerate(cases):
        dx, dy = (shift, 0) if axis == "dx" else (0, shift)
        body += (
            f'<defs><filter id="f{index}"><feDropShadow dx="{dx}" dy="{dy}" stdDeviation="0"/>'
            f'</filter></defs><{element} {size} transform="scale(2)" filter="url(#f{index})"/>'
        )
    out = tmp_path / "deck.pptx"
    result = convert_svgs_to_pptx([_svg(tmp_path / "s.svg", body)], out)
    # At 50 units the filter allows 5 units of overhang. Four partial and four full losses.
    assert dict(result.degraded) == {"filter": 8}
    shapes = Presentation(str(out)).slides[0].shapes
    assert ["outerShdw" in s._element.xml for s in shapes] == [visible for _, visible in cases]


@pytest.mark.parametrize("shift", [2, 3, 22, 30, -30])
def test_blurred_shadow_counts_box_overhang_and_stays_editable(tmp_path: Path, shift: int) -> None:
    _png(tmp_path / "layer.png", (20, 20), "#224466")
    svg = _svg(
        tmp_path / "s.svg",
        f'<defs><filter id="d"><feDropShadow dy="{shift}"/></filter></defs>'
        '<rect width="20" height="20" filter="url(#d)"/>'
        '<image href="layer.png" width="20" height="20" filter="url(#d)"/>',
    )
    out = tmp_path / "deck.pptx"
    result = convert_svgs_to_pptx([svg], out)
    assert dict(result.degraded) == ({} if shift == 2 else {"filter": 2})
    deck = Presentation(str(out))
    shadows = deck.slides[0]._element.findall(f".//{_A}outerShdw")
    assert len(shadows) == 2
    assert all(int(s.get("blurRad")) == round(4 * deck.slide_width / 1600) for s in shadows)


def test_hard_shadow_region_requires_a_known_local_box(tmp_path: Path) -> None:
    _png(tmp_path / "layer.png", (10, 10), "#224466")
    svg = _svg(
        tmp_path / "s.svg",
        '<defs><filter id="d"><feDropShadow dx="30" dy="0" stdDeviation="0"/></filter>'
        '<filter id="u" filterUnits="userSpaceOnUse">'
        '<feDropShadow dx="30" dy="0" stdDeviation="0"/></filter></defs>'
        '<rect width="20" height="20" filter="url(#d)"/>'
        '<rect width="20" height="20" filter="url(#u)"/>'
        '<rect width="20" height="20" stroke="red" filter="url(#d)"/>'
        '<path d="M0 0 L20 0 L20 20 Z" filter="url(#d)"/>'
        '<image href="layer.png" width="100" height="20" filter="url(#d)"/>'
        '<rect width="0" height="20" filter="url(#d)"/>'
        '<rect width="20" height="0" filter="url(#d)"/>',
    )
    out = tmp_path / "deck.pptx"
    result = convert_svgs_to_pptx([svg], out)
    assert dict(result.degraded) == {"filter": 1}
    shapes = Presentation(str(out)).slides[0].shapes
    assert ["outerShdw" in s._element.xml for s in shapes] == [False, True, True, True, True]


def test_clipped_pictures_retain_geometry_without_unclipped_shadows(tmp_path: Path) -> None:
    _png(tmp_path / "layer.png", (10, 10), "#224466")
    svg = _svg(
        tmp_path / "s.svg",
        '<defs><clipPath id="c"><rect width="50" height="50" rx="8"/></clipPath>'
        '<filter id="d"><feDropShadow dx="20" dy="0" stdDeviation="0"/></filter></defs>'
        '<image href="layer.png" width="50" height="50" filter="url(#d)"/>'
        '<image href="layer.png" width="50" height="50" clip-path="none" filter="url(#d)"/>'
        '<image href="layer.png" width="50" height="50" clip-path="url(#c)" filter="url(#d)"/>'
        '<image href="layer.png" width="50" height="50" style="clip-path:url(#c);filter:url(#x)"/>'
        '<image href="layer.png" width="50" height="50" clip-path="url(#c)"/>'
        '<image href="missing.png" width="50" height="50" clip-path="url(#c)" filter="url(#d)"/>',
    )
    out = tmp_path / "deck.pptx"
    result = convert_svgs_to_pptx([svg], out)
    # Two visible shadows exceed the default region. Two clipped and one missing lose it.
    assert dict(result.degraded) == {"filter": 5}
    assert result.skipped_images == ["missing.png"]
    pics = [s._element.spPr for s in Presentation(str(out)).slides[0].shapes]
    assert [p.find(f"{_A}effectLst/{_A}outerShdw") is not None for p in pics] == [
        True,
        True,
        False,
        False,
        False,
    ]
    assert all(p.find(f"{_A}prstGeom").get("prst") == "roundRect" for p in pics[2:])


def test_image_shadow_applies_transform_and_missing_image_counts_filter(tmp_path: Path) -> None:
    _png(tmp_path / "layer.png", (10, 10), "#224466")
    svg = _svg(
        tmp_path / "s.svg",
        "<defs>"
        '<filter id="drop">'
        '<feOffset dx="3" dy="4" in="SourceAlpha" result="off"/>'
        '<feGaussianBlur in="off" stdDeviation="5" result="b"/>'
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" in2="b" operator="in" result="s"/>'
        '<feMerge><feMergeNode in="s"/><feMergeNode in="SourceGraphic"/></feMerge>'
        "</filter>"
        "</defs>"
        '<image href="layer.png" x="0" y="0" width="20" height="20" '
        'transform="scale(2)" filter="url(#drop)"/>'
        '<image href="layer.png" x="0" y="0" width="20" height="20" '
        'transform="rotate(90)" filter="url(#drop)"/>'
        '<image href="missing.png" x="0" y="0" width="20" height="20" filter="url(#drop)"/>',
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    assert result.skipped_images == ["missing.png"]
    assert result.degraded["filter"] == 3  # two shifted boxes and the missing image
    deck = Presentation(str(out))
    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
    scaled, rotated = deck.slides[0]._element.findall(".//a:outerShdw", ns)
    scale = deck.slide_width / 1600
    assert int(scaled.get("dist")) == round(10 * scale)
    assert int(scaled.get("blurRad")) == round(20 * scale)
    assert int(rotated.get("dist")) == round(5 * scale)
    expected_dir = round((math.degrees(math.atan2(3, -4)) % 360) * 60000) % 21_600_000
    assert int(rotated.get("dir")) == expected_dir


def test_shadow_css_rules_non_url_filter_negative_drop_and_full_turn(tmp_path: Path) -> None:
    _png(tmp_path / "layer.png", (10, 10), "#224466")
    svg = _svg(
        tmp_path / "s.svg",
        "<style>.red { flood-color: #ff0000; flood-opacity: 0.25; }</style>"
        "<defs>"
        '<filter id="styled">'
        '<feOffset dx="3" dy="0" in="SourceAlpha" result="off"/>'
        '<feGaussianBlur in="off" stdDeviation="2" result="b"/>'
        '<feFlood class="red" result="f"/>'
        '<feComposite in="f" in2="b" operator="in" result="s"/>'
        '<feMerge><feMergeNode in="s"/><feMergeNode in="SourceGraphic"/></feMerge>'
        "</filter>"
        '<filter id="negdrop"><feDropShadow stdDeviation="-1"/></filter>'
        '<filter id="obb" primitiveUnits="objectBoundingBox">'
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="0.05" result="b"/>'
        '<feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>'
        "</filter>"
        '<filter id="clipped" x="-10%" y="-10%" width="120%" height="120%">'
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="2" result="b"/>'
        '<feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>'
        "</filter>"
        "</defs>"
        '<image href="layer.png" x="0" y="0" width="20" height="20" '
        'transform="rotate(360)" filter="url(#styled)"/>'
        '<image href="layer.png" x="30" y="0" width="20" height="20" filter="blur(4px)"/>'
        '<image href="layer.png" x="60" y="0" width="20" height="20" filter="url(#negdrop)"/>'
        '<rect x="90" y="0" width="20" height="20" fill="#fff" filter="url(#obb)"/>'
        '<rect x="120" y="0" width="20" height="20" fill="#fff" filter="url(#clipped)"/>',
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    assert result.degraded["filter"] == 5  # one shifted box and four unsupported filters
    deck = Presentation(str(out))
    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
    shadows = deck.slides[0]._element.findall(".//a:outerShdw", ns)
    assert len(shadows) == 1
    assert 0 <= int(shadows[0].get("dir")) < 21_600_000
    assert shadows[0].find("a:srgbClr", ns).get("val") == "FF0000"
    assert shadows[0].find("a:srgbClr/a:alpha", ns).get("val") == "25000"


@pytest.mark.parametrize("source", ["", 'in="SourceGraphic"'])
def test_single_drop_shadow_applies_css_flood_paint_and_svg_defaults(
    tmp_path: Path, source: str
) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        "<style>.tint { flood-color: #ff0000; flood-opacity: 0.25; }</style>"
        f'<defs><filter id="ds"><feDropShadow class="tint" {source}/></filter></defs>'
        '<rect x="10" y="10" width="40" height="40" fill="#fff" filter="url(#ds)"/>',
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    assert dict(result.degraded) == {}
    deck = Presentation(str(out))
    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
    shadow = deck.slides[0]._element.find(".//a:outerShdw", ns)
    assert shadow is not None
    scale = deck.slide_width / 1600
    assert int(shadow.get("blurRad")) == round(4 * scale)
    assert int(shadow.get("dist")) == round(math.hypot(2, 2) * scale)
    assert int(shadow.get("dir")) == 45 * 60000
    assert shadow.find("a:srgbClr", ns).get("val") == "FF0000"
    assert shadow.find("a:srgbClr/a:alpha", ns).get("val") == "25000"


@pytest.mark.parametrize(
    ("region", "attrs"),
    [
        ("", 'stdDeviation="1e999"'),
        ("", 'stdDeviation="2pt"'),
        ("", 'stdDeviation=""'),
        ("", 'stdDeviation="1 2 3"'),
        ("", 'stdDeviation="2,,4"'),
        ("", 'stdDeviation="2, ,4"'),
        ("", 'dx="abc"'),
        ("", 'in="SourceAlpha"'),
        ("", 'in="other"'),
        ("", 'width="1"'),
        ('primitiveUnits="objectBoundingBox"', 'stdDeviation="0.05"'),
    ],
)
def test_unsupported_picture_shadow_is_counted(tmp_path: Path, region: str, attrs: str) -> None:
    _png(tmp_path / "layer.png", (10, 10), "#224466")
    svg = _svg(
        tmp_path / "s.svg",
        f'<defs><filter id="d" {region}><feDropShadow {attrs}/></filter></defs>'
        '<image href="layer.png" width="50" height="50" filter="url(#d)"/>',
    )
    out = tmp_path / "deck.pptx"
    result = convert_svgs_to_pptx([svg], out)
    assert result.pictures == 1
    assert dict(result.degraded) == {"filter": 1}
    assert "outerShdw" not in Presentation(str(out)).slides[0]._element.xml


def test_vector_shape_shadow_applies_transform(tmp_path: Path) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        "<defs>"
        '<filter id="drop">'
        '<feOffset dx="3" dy="4" in="SourceAlpha" result="off"/>'
        '<feGaussianBlur in="off" stdDeviation="5" result="b"/>'
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" in2="b" operator="in" result="s"/>'
        '<feMerge><feMergeNode in="s"/><feMergeNode in="SourceGraphic"/></feMerge>'
        "</filter>"
        "</defs>"
        '<rect x="0" y="0" width="20" height="20" fill="#fff" '
        'transform="scale(2)" filter="url(#drop)"/>',
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    assert dict(result.degraded) == {"filter": 1}
    deck = Presentation(str(out))
    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
    shadow = deck.slides[0]._element.find(".//a:outerShdw", ns)
    assert shadow is not None
    scale = deck.slide_width / 1600
    assert int(shadow.get("dist")) == round(10 * scale)
    assert int(shadow.get("blurRad")) == round(20 * scale)


@pytest.mark.parametrize(
    ("mode", "deviation", "supported"),
    [
        ("", None, True),
        ("", "0", True),
        ("", "", False),
        ("", "2,4", True),
        ('edgeMode="none"', "2, 4", True),
        ('edgeMode="duplicate"', "2 4", False),
        ('edgeMode="wrap"', "2 4", False),
    ],
)
def test_shadow_blur_boundary_modes(
    tmp_path: Path, mode: str, deviation: str | None, supported: bool
) -> None:
    std = "" if deviation is None else f'stdDeviation="{deviation}"'
    svg = _svg(
        tmp_path / "s.svg",
        '<defs><filter id="f"><feFlood/><feComposite in2="SourceAlpha" operator="in"/>'
        f"<feGaussianBlur {mode} {std}/>"
        '<feMerge><feMergeNode/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs>'
        '<rect width="50" height="50" filter="url(#f)"/>',
    )
    out = tmp_path / "deck.pptx"
    result = convert_svgs_to_pptx([svg], out)
    assert dict(result.degraded) == ({} if supported else {"filter": 1})
    shadow = Presentation(str(out)).slides[0]._element.find(f".//{_A}outerShdw")
    assert (shadow is not None) is supported
    if deviation in (None, "0"):
        assert shadow.get("blurRad") == "0"


def test_shadow_can_follow_implicit_previous_inputs(tmp_path: Path) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        '<defs><filter id="f"><feFlood flood-color="transparent"/>'
        '<feComposite in2="SourceAlpha" operator="in"/><feGaussianBlur stdDeviation="2"/>'
        '<feMerge><feMergeNode/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs>'
        '<rect width="50" height="50" filter="url(#f)"/>',
    )
    out = tmp_path / "deck.pptx"
    result = convert_svgs_to_pptx([svg], out)
    assert dict(result.degraded) == {}
    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
    alpha = Presentation(str(out)).slides[0]._element.find(".//a:outerShdw/a:srgbClr/a:alpha", ns)
    assert alpha is not None and alpha.get("val") == "0"


@pytest.mark.parametrize(
    "filter_body",
    [
        '<feComposite in="SourceGraphic" operator="over"/>',
        '<feComposite in="SourceGraphic" in2="missing" operator="over"/>',
        '<feFlood/><feComposite in2="SourceAlpha" operator="in"/>'
        '<feGaussianBlur stdDeviation="1"/><feGaussianBlur stdDeviation="2"/>'
        '<feMerge><feMergeNode/><feMergeNode in="SourceGraphic"/></feMerge>',
        '<feMorphology operator="dilate" radius="2"/>',
        '<feGaussianBlur stdDeviation="3"/>',
        '<feColorMatrix type="saturate" values="0"/>',
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="xor" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="2" result="b"/>'
        '<feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>',
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="-1" result="b"/>'
        '<feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>',
        '<feFlood flood-color="url(#bad)" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="2" result="b"/>'
        '<feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>',
        '<feComposite in="SourceGraphic" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="2" result="b"/>'
        '<feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>',
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="4" result="b"/>'
        '<feOffset in="b" dx="2" dy="2"/>',
        '<feFlood flood-color="#000" result="f"/>'
        '<feGaussianBlur in="SourceGraphic" stdDeviation="4" result="b"/>'
        '<feComposite in="f" in2="b" operator="in" result="s"/>'
        '<feMerge><feMergeNode in="s"/><feMergeNode in="SourceGraphic"/></feMerge>',
        '<feFlood flood-color="#000" result="f"/>'
        '<feGaussianBlur in="SourceAlpha" stdDeviation="4" result="b"/>'
        '<feComposite in="f" in2="b" operator="in" result="s"/>'
        '<feComposite in="s" in2="SourceGraphic" operator="in"/>',
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="4" result="b"/>'
        '<feMerge><feMergeNode in="SourceGraphic"/><feMergeNode in="b"/></feMerge>',
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="4" result="b"/>'
        '<feMerge><feMergeNode in="SourceGraphic"/></feMerge>',
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" in2="SourceGraphic" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="4" result="b"/>'
        '<feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>',
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="4" result="b"/>'
        '<feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>',
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="4" result="b"/>'
        '<feComposite operator="over" in="b" in2="SourceGraphic"/>',
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="1e30" result="b"/>'
        '<feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>',
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="1e308 1e308" result="b"/>'
        '<feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>',
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="2" result="b"/>'
        '<feOffset in="b" dx="1e30" dy="0" result="o"/>'
        '<feMerge><feMergeNode in="o"/><feMergeNode in="SourceGraphic"/></feMerge>',
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="2" result="b"/>'
        '<feOffset in="b" dx="abc" dy="0" result="o"/>'
        '<feMerge><feMergeNode in="o"/><feMergeNode in="SourceGraphic"/></feMerge>',
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="2" result="b"/>'
        '<feOffset in="b" dx="1_0" dy="0" result="o"/>'
        '<feMerge><feMergeNode in="o"/><feMergeNode in="SourceGraphic"/></feMerge>',
        '<feFlood flood-color="#000" flood-opacity="0.25garbage" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="2" result="b"/>'
        '<feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>',
        '<feFlood flood-color="#000" result="f"/>'
        '<feComposite in="f" in2="SourceAlpha" operator="in" result="s"/>'
        '<feGaussianBlur in="s" stdDeviation="1_0" result="b"/>'
        '<feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge>',
    ],
    ids=[
        "over-missing-input",
        "over-unknown-input",
        "repeated-blur",
        "morphology",
        "bare-blur",
        "color-matrix",
        "composite-xor",
        "negative-blur",
        "unreadable-color",
        "missing-flood",
        "no-merge-silhouette",
        "blur-source-graphic",
        "clipped-tint-no-merge",
        "merge-source-first",
        "merge-source-only",
        "composite-in-source-graphic",
        "composite-in-missing-in2",
        "composite-over-shadow-on-top",
        "blur-above-drawingml-max",
        "blur-mean-overflow",
        "offset-above-drawingml-max",
        "offset-malformed",
        "offset-underscore",
        "flood-opacity-garbage",
        "blur-underscore",
    ],
)
def test_non_shadow_or_invalid_filters_stay_degraded(tmp_path: Path, filter_body: str) -> None:
    svg = _svg(
        tmp_path / "s.svg",
        f'<defs><filter id="f">{filter_body}</filter></defs>'
        '<rect x="10" y="10" width="50" height="50" fill="#fff" filter="url(#f)"/>',
    )
    out = tmp_path / "deck.pptx"

    result = convert_svgs_to_pptx([svg], out)

    assert result.degraded["filter"] == 1
    deck = Presentation(str(out))
    ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
    assert deck.slides[0]._element.findall(".//a:outerShdw", ns) == []
