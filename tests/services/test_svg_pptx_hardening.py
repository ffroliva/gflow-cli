"""Untrusted-input behaviour: colours that cannot be read, <use> limits and XML encodings."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

pytest.importorskip("pptx")
from pptx import Presentation  # noqa: E402

from gflow_cli.errors import SvgConversionError  # noqa: E402
from gflow_cli.services.svg_pptx import convert_svgs_to_pptx, limits  # noqa: E402

_NS = 'xmlns="http://www.w3.org/2000/svg"'


def _svg(path: Path, body: str) -> Path:
    path.write_text(f'<svg {_NS} viewBox="0 0 100 100">{body}</svg>', encoding="utf-8")
    return path


def _gradient_deck(tmp_path: Path, stop_color: str) -> tuple[dict[str, int], str]:
    svg = _svg(
        tmp_path / "s.svg",
        '<defs><linearGradient id="g"><stop offset="0" stop-color="'
        + stop_color
        + '"/><stop offset="1" stop-color="#FFFFFF"/></linearGradient></defs>'
        '<rect width="50" height="50" fill="url(#g)"/>',
    )
    out = tmp_path / "deck.pptx"
    result = convert_svgs_to_pptx([svg], out)
    slide_xml = Presentation(str(out)).slides[0].shapes[0]._element.xml  # noqa: SLF001
    return dict(result.degraded), slide_xml


@pytest.mark.parametrize("stop_color", ["zzz", "rgb(1,2)", "none"])
def test_an_unreadable_gradient_stop_colour_is_counted(tmp_path: Path, stop_color: str) -> None:
    degraded, _ = _gradient_deck(tmp_path, stop_color)

    assert degraded == {"unreadable-color": 1}


def test_one_unreadable_stop_is_counted_once_however_many_gradients_resolve_to_it(
    tmp_path: Path,
) -> None:
    # Counted per stop element, not per gradient: a, c (via a) and unused all end at one stop.
    svg = _svg(
        tmp_path / "s.svg",
        '<defs><linearGradient id="base"><stop offset="0" stop-color="zzz"/></linearGradient>'
        '<linearGradient id="a" href="#base"/><linearGradient id="c" href="#a"/>'
        '<linearGradient id="unused" href="#base"/></defs>'
        '<rect width="50" height="50" fill="url(#c)"/>',
    )

    result = convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")

    assert dict(result.degraded) == {"unreadable-color": 1}


def test_a_transparent_gradient_stop_is_fully_transparent_and_not_a_loss(tmp_path: Path) -> None:
    degraded, xml = _gradient_deck(tmp_path, "transparent")

    assert degraded == {}
    assert '<a:alpha val="0"/>' in xml


def test_a_readable_gradient_stop_colour_is_not_counted(tmp_path: Path) -> None:
    degraded, xml = _gradient_deck(tmp_path, "#102030")

    assert degraded == {}
    assert 'val="102030"' in xml


def test_a_use_over_the_budget_is_reported_as_a_limit_not_a_missing_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "MAX_USE_ELEMENTS", 5)
    svg = _svg(
        tmp_path / "s.svg",
        '<defs><g id="big">' + '<rect width="1" height="1"/>' * 9 + '</g></defs><use href="#big"/>',
    )

    result = convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")

    assert result.degraded == {"use-limit": 1}
    assert result.shapes == 0


def test_a_use_that_exactly_fits_the_budget_is_drawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "MAX_USE_ELEMENTS", 3)
    svg = _svg(
        tmp_path / "s.svg",
        '<defs><g id="g"><rect width="1" height="1"/><rect width="1" height="1"/></g></defs>'
        '<use href="#g"/>',
    )

    result = convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")

    assert result.degraded == {}
    assert result.shapes == 2


def test_a_use_that_is_nested_too_deep_is_reported_as_a_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "MAX_USE_DEPTH", 2)
    chain = '<g id="a0"><rect width="1" height="1"/></g>' + "".join(
        f'<g id="a{i}"><rect width="1" height="1"/><use href="#a{i - 1}"/></g>' for i in range(1, 4)
    )
    svg = _svg(tmp_path / "s.svg", f'<defs>{chain}</defs><use href="#a3"/>')

    result = convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")

    assert result.degraded == {"use-limit": 1}
    assert result.shapes == 2  # a3 and a2 were expanded, a1 was one level too deep


def test_a_missing_use_target_stays_under_the_use_key(tmp_path: Path) -> None:
    svg = _svg(tmp_path / "s.svg", '<use href="#nowhere"/>')

    result = convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")

    assert result.degraded == {"use": 1}


def _declared(encoding: str, padding: int, *, bom: bool = True) -> bytes:
    """A UTF-8 body whose XML declaration starts after ``padding`` spaces."""
    head = (b"\xef\xbb\xbf" if bom else b"") + b'<?xml version="1.0"' + b" " * padding
    body = f'encoding="{encoding}"?><svg {_NS} viewBox="0 0 100 100"><text>café</text></svg>'
    return head + body.encode("utf-8")


def _convert(tmp_path: Path, data: bytes) -> str:
    svg = tmp_path / "s.svg"
    svg.write_bytes(data)
    out = tmp_path / "deck.pptx"
    convert_svgs_to_pptx([svg], out)
    return "".join(shape.text_frame.text for shape in Presentation(str(out)).slides[0].shapes)


@pytest.mark.parametrize("padding", [1, 1_100])
def test_a_utf8_declaration_converts_at_any_offset(tmp_path: Path, padding: int) -> None:
    assert _convert(tmp_path, _declared("utf-8", padding)) == "café"


@pytest.mark.parametrize("padding", [1, 1_100, 5_000])
def test_a_non_utf8_declaration_is_refused_at_any_offset(tmp_path: Path, padding: int) -> None:
    svg = tmp_path / "s.svg"
    svg.write_bytes(_declared("ISO-8859-1", padding))

    with pytest.raises(SvgConversionError, match="not UTF-8"):
        convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")


def test_a_root_size_in_percent_without_a_viewbox_says_it_needs_a_viewbox(tmp_path: Path) -> None:
    svg = tmp_path / "s.svg"
    svg.write_text(f'<svg {_NS} width="100%" height="100%"><rect width="5" height="5"/></svg>')

    with pytest.raises(SvgConversionError, match=r"percentage.*viewBox"):
        convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")


def test_a_root_with_no_size_at_all_is_refused(tmp_path: Path) -> None:
    svg = tmp_path / "s.svg"
    svg.write_text(f"<svg {_NS}><rect width='5' height='5'/></svg>")

    with pytest.raises(SvgConversionError, match="neither a usable viewBox nor width/height"):
        convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")


def test_a_very_long_unreadable_channel_is_refused_without_backtracking(tmp_path: Path) -> None:
    # 10,000 digits then a letter: the old number pattern took seconds (quadratic); 100x margin.
    svg = _svg(
        tmp_path / "s.svg",
        f'<rect width="5" height="5" fill="rgb({"1" * 10_000}x,0,0)"/>',
    )

    started = time.perf_counter()
    result = convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")
    elapsed = time.perf_counter() - started

    assert dict(result.degraded) == {"unreadable-color": 1}
    assert elapsed < 1.0


@pytest.mark.parametrize("par", [" ", "\t\n", "none", "xMinYMin slice"])
def test_a_blank_or_explicit_preserve_aspect_ratio_converts(tmp_path: Path, par: str) -> None:
    from io import BytesIO

    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", (40, 20), "red").save(buffer, "PNG")
    (tmp_path / "p.png").write_bytes(buffer.getvalue())
    svg = _svg(
        tmp_path / "s.svg",
        f'<svg x="5" y="5" width="50" height="50" viewBox="0 0 10 10" preserveAspectRatio="{par}">'
        f'<rect width="5" height="5"/></svg>'
        f'<image href="p.png" width="30" height="30" preserveAspectRatio="{par}"/>',
    )

    result = convert_svgs_to_pptx([svg], tmp_path / "deck.pptx")

    assert (result.shapes, result.pictures) == (1, 1)
