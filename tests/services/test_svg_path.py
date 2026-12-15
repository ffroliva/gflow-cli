"""SVG path data to absolute move/line/cubic segments."""

from __future__ import annotations

import math

import pytest

from gflow_cli.services.svg_path import arc_to_cubics, parse_path, points_path


def test_relative_and_shorthand_commands_resolve_to_absolute() -> None:
    segs = parse_path("m10 10 h20 v20 l-5 5 z M0 0 L1 1 2 2")

    assert segs == [
        ("M", (10.0, 10.0)),
        ("L", (30.0, 10.0)),
        ("L", (30.0, 30.0)),
        ("L", (25.0, 35.0)),
        ("Z", ()),
        ("M", (0.0, 0.0)),
        ("L", (1.0, 1.0)),
        ("L", (2.0, 2.0)),  # implicit lineto after a moveto
    ]


def test_smooth_cubic_reflects_previous_control_point() -> None:
    segs = parse_path("M0 0 C0 10 10 10 10 0 S20 -10 20 0")

    assert segs[2] == ("C", (10.0, -10.0, 20.0, -10.0, 20.0, 0.0))


def test_quadratic_becomes_equivalent_cubic() -> None:
    segs = parse_path("M0 0 Q30 30 60 0 T120 0")

    assert segs[1] == ("C", (20.0, 20.0, 40.0, 20.0, 60.0, 0.0))
    # T reflects (30, 30) through (60, 0) to (90, -30).
    assert segs[2][1][4:] == (120.0, 0.0)
    assert segs[2][1][0] == pytest.approx(60 + 2 / 3 * 30)
    assert segs[2][1][1] == pytest.approx(-20.0)


def test_quarter_arc_endpoints_and_midpoint_lie_on_the_circle() -> None:
    (cubic,) = arc_to_cubics((100.0, 0.0), (100.0, 100.0), 0.0, (False, True), (0.0, 100.0))

    assert cubic[4:] == pytest.approx((0.0, 100.0))
    x0, y0 = 100.0, 0.0
    x1, y1, x2, y2, x3, y3 = cubic
    mx = (x0 + 3 * x1 + 3 * x2 + x3) / 8
    my = (y0 + 3 * y1 + 3 * y2 + y3) / 8
    assert math.hypot(mx, my) == pytest.approx(100.0, rel=1e-3)


def test_half_arc_splits_into_two_segments_and_degenerate_arc_is_a_line() -> None:
    assert len(arc_to_cubics((0, 0), (50, 50), 0, (False, True), (100, 0))) == 2
    assert arc_to_cubics((0, 0), (0, 50), 0, (False, True), (100, 0)) == [(0, 0, 100, 0, 100, 0)]


def test_malformed_path_raises_value_error() -> None:
    with pytest.raises(ValueError, match="truncated"):
        parse_path("M0 0 L10")
    with pytest.raises(ValueError, match="start with a moveto"):
        parse_path("10 10")
    with pytest.raises(ValueError, match="start with a moveto"):
        parse_path("L10 10")
    with pytest.raises(ValueError, match="unexpected path data"):
        parse_path("M0 0 L10x 10")
    with pytest.raises(ValueError, match="without a command"):
        parse_path("M0 0 L1 1 Z 5 5")
    with pytest.raises(ValueError, match="not representable"):
        parse_path("M0 0 A1e-200 1 0 0 1 10 0")
    assert parse_path("") == []
    assert parse_path("M0 0 L1 1 Z M5 5 L6 6")[-1] == ("L", (6.0, 6.0))


def test_points_list() -> None:
    assert points_path("0,0 10,0 10,10", closed=True)[-1] == ("Z", ())
    assert points_path("5,5", closed=False) == []


def test_arc_flags_glued_to_the_next_number_parse_like_spaced_ones() -> None:
    assert parse_path("M0 0 a5 5 0 0110 0") == parse_path("M0 0 a5 5 0 0 1 10 0")
    assert parse_path("M0 0A5 5 0 1 1.5 9") == parse_path("M0 0 A5 5 0 1 1 .5 9")
