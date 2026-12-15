"""Untrusted-input behaviour: colours that cannot be read, <use> limits and XML encodings."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("pptx")
from pptx import Presentation  # noqa: E402

from gflow_cli.services.svg_pptx import convert_svgs_to_pptx  # noqa: E402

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


def test_a_transparent_gradient_stop_is_fully_transparent_and_not_a_loss(tmp_path: Path) -> None:
    degraded, xml = _gradient_deck(tmp_path, "transparent")

    assert degraded == {}
    assert '<a:alpha val="0"/>' in xml


def test_a_readable_gradient_stop_colour_is_not_counted(tmp_path: Path) -> None:
    degraded, xml = _gradient_deck(tmp_path, "#102030")

    assert degraded == {}
    assert 'val="102030"' in xml
