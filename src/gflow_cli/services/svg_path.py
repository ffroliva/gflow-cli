"""SVG path data as absolute move/line/cubic segments (for DrawingML custom geometry).

Arcs and quadratic curves are converted to cubic Béziers, the only curve PowerPoint's
``custGeom`` paths need; relative and shorthand commands are resolved to absolute points.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterator

#: One path step: ("M"|"L", (x, y)), ("C", (x1, y1, x2, y2, x, y)) or ("Z", ()).
Seg = tuple[str, tuple[float, ...]]
Cubic = tuple[float, float, float, float, float, float]

_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_TOKEN = re.compile(r"[MmLlHhVvCcSsQqTtAaZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


_SEPARATORS = re.compile(r"[\s,]*")


class PathTooLongError(Exception):
    """Path data that turns into more segments than the caller allows; not malformed data."""


def _tokens(d: str) -> Iterator[str]:
    """Tokens of path data, read lazily; a character that is not a command, number or separator
    is an error."""
    pos = 0
    for match in _TOKEN.finditer(d):
        if not _SEPARATORS.fullmatch(d, pos, match.start()):
            raise ValueError(f"unexpected path data {d[pos : match.start()]!r}")
        yield match.group()
        pos = match.end()
    if not _SEPARATORS.fullmatch(d, pos):
        raise ValueError(f"unexpected path data {d[pos:]!r}")


def _vector_angle(ux: float, uy: float, vx: float, vy: float) -> float:
    dot = ux * vx + uy * vy
    mag = math.hypot(ux, uy) * math.hypot(vx, vy)
    ang = math.acos(max(-1.0, min(1.0, dot / mag))) if mag else 0.0
    return -ang if ux * vy - uy * vx < 0 else ang


def arc_to_cubics(
    start: tuple[float, float],
    radii: tuple[float, float],
    phi_deg: float,
    flags: tuple[bool, bool],
    end: tuple[float, float],
) -> list[Cubic]:
    """An SVG elliptical arc (SVG 1.1 F.6.5 endpoint form) as cubic Bézier segments."""
    (x1, y1), (x2, y2) = start, end
    rx, ry = abs(radii[0]), abs(radii[1])
    if rx == 0 or ry == 0 or (x1 == x2 and y1 == y2):
        return [(x1, y1, x2, y2, x2, y2)]
    large, sweep = flags
    phi = math.radians(phi_deg)
    cos_p, sin_p = math.cos(phi), math.sin(phi)
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    x1p, y1p = cos_p * dx + sin_p * dy, -sin_p * dx + cos_p * dy
    lam = (x1p**2) / (rx**2) + (y1p**2) / (ry**2)
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    num = rx**2 * ry**2 - rx**2 * y1p**2 - ry**2 * x1p**2
    den = rx**2 * y1p**2 + ry**2 * x1p**2
    coef = math.sqrt(max(0.0, num / den)) if den else 0.0
    if large == sweep:
        coef = -coef
    cxp, cyp = coef * rx * y1p / ry, -coef * ry * x1p / rx
    cx = cos_p * cxp - sin_p * cyp + (x1 + x2) / 2
    cy = sin_p * cxp + cos_p * cyp + (y1 + y2) / 2
    t1 = _vector_angle(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dt = _vector_angle((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not sweep and dt > 0:
        dt -= 2 * math.pi
    elif sweep and dt < 0:
        dt += 2 * math.pi
    count = max(1, math.ceil(abs(dt) / (math.pi / 2)))
    delta = dt / count
    k = 4 / 3 * math.tan(delta / 4)

    def point(t: float) -> tuple[float, float]:
        ex, ey = rx * math.cos(t), ry * math.sin(t)
        return cos_p * ex - sin_p * ey + cx, sin_p * ex + cos_p * ey + cy

    def tangent(t: float) -> tuple[float, float]:
        ex, ey = -rx * math.sin(t), ry * math.cos(t)
        return cos_p * ex - sin_p * ey, sin_p * ex + cos_p * ey

    out: list[Cubic] = []
    for index in range(count):
        t = t1 + index * delta
        p0, p3 = point(t), point(t + delta)
        d0, d3 = tangent(t), tangent(t + delta)
        out.append(
            (
                p0[0] + k * d0[0],
                p0[1] + k * d0[1],
                p3[0] - k * d3[0],
                p3[1] - k * d3[1],
                p3[0],
                p3[1],
            )
        )
    return out


class _PathParser:
    """Walks the token stream once; each command letter has one small handler."""

    def __init__(self, d: str, max_segments: int | None) -> None:
        self.max_segments = max_segments
        self.tokens = _tokens(d)
        self.token: str | None = None  # the token under the cursor; ``None`` past the end
        self.out: list[Seg] = []
        self.x = self.y = self.sx = self.sy = 0.0
        self.ctrl: tuple[float, float] | None = None  # last cubic/quadratic control point
        self.last = ""
        self.handlers: dict[str, Callable[[bool], None]] = {
            "M": self._move,
            "L": self._line,
            "H": self._horizontal,
            "V": self._vertical,
            "C": self._cubic,
            "S": self._smooth_cubic,
            "Q": self._quad,
            "T": self._smooth_quad,
            "A": self._arc,
        }

    def nums(self, n: int) -> list[float]:
        vals: list[float] = []
        while len(vals) < n:
            if self.token is None or self.token.isalpha():
                raise ValueError("truncated path data")
            vals.append(float(self.token))
            self.advance()
        return vals

    def advance(self) -> None:
        self.token = next(self.tokens, None)

    def emit(self, seg: Seg) -> None:
        if self.max_segments is not None and len(self.out) >= self.max_segments:
            raise PathTooLongError
        self.out.append(seg)

    def flag(self) -> bool:
        """An arc flag is one character, so minified data glues it to what follows (``0110``)."""
        if self.token is None or self.token[:1] not in ("0", "1"):
            raise ValueError("bad arc flag")
        token = self.token
        if len(token) > 1:
            self.token = token[1:]
        else:
            self.advance()
        return token[0] == "1"

    def point(self, rel: bool) -> tuple[float, float]:
        px, py = self.nums(2)
        return (px + self.x, py + self.y) if rel else (px, py)

    def parse(self) -> list[Seg]:
        cmd = ""
        self.advance()
        if self.token is not None and self.token not in ("M", "m"):
            raise ValueError("path data must start with a moveto")
        while self.token is not None:
            token = self.token
            if token.isalpha():
                cmd = token
                self.advance()
                if cmd in "Zz":
                    self.emit(("Z", ()))
                    self.x, self.y = self.sx, self.sy
                    self.ctrl, self.last = None, "Z"
                    cmd = ""  # closepath takes no coordinates: a number after it is an error
                    continue
            elif not cmd:
                raise ValueError("coordinates without a command")
            upper = cmd.upper()
            self.handlers[upper](cmd.islower())
            if upper == "M":  # further coordinate pairs after a moveto are implicit linetos
                cmd = "l" if cmd.islower() else "L"
            self.last = upper
        return self.out

    def _to(self, op: str, coords: tuple[float, ...], ctrl: tuple[float, float] | None) -> None:
        self.emit((op, coords))
        self.x, self.y = coords[-2], coords[-1]
        self.ctrl = ctrl

    def _move(self, rel: bool) -> None:
        nx, ny = self.point(rel)
        self._to("M", (nx, ny), None)
        self.sx, self.sy = nx, ny

    def _line(self, rel: bool) -> None:
        self._to("L", self.point(rel), None)

    def _horizontal(self, rel: bool) -> None:
        (nx,) = self.nums(1)
        self._to("L", (nx + self.x if rel else nx, self.y), None)

    def _vertical(self, rel: bool) -> None:
        (ny,) = self.nums(1)
        self._to("L", (self.x, ny + self.y if rel else ny), None)

    def _cubic(self, rel: bool) -> None:
        c1, c2, end = self.point(rel), self.point(rel), self.point(rel)
        self._to("C", (*c1, *c2, *end), c2)

    def _reflected(self, kinds: str) -> tuple[float, float]:
        if self.ctrl is not None and self.last in kinds:
            return 2 * self.x - self.ctrl[0], 2 * self.y - self.ctrl[1]
        return self.x, self.y

    def _smooth_cubic(self, rel: bool) -> None:
        c1 = self._reflected("CS")
        c2, end = self.point(rel), self.point(rel)
        self._to("C", (*c1, *c2, *end), c2)

    def _emit_quad(self, q: tuple[float, float], end: tuple[float, float]) -> None:
        (qx, qy), (nx, ny), x, y = q, end, self.x, self.y
        cubic = (
            x + 2 / 3 * (qx - x),
            y + 2 / 3 * (qy - y),
            nx + 2 / 3 * (qx - nx),
            ny + 2 / 3 * (qy - ny),
            nx,
            ny,
        )
        self._to("C", cubic, q)

    def _quad(self, rel: bool) -> None:
        q, end = self.point(rel), self.point(rel)
        self._emit_quad(q, end)

    def _smooth_quad(self, rel: bool) -> None:
        q = self._reflected("QT")
        self._emit_quad(q, self.point(rel))

    def _arc(self, rel: bool) -> None:
        rx, ry, rotation = self.nums(3)
        flags = (self.flag(), self.flag())
        end = self.point(rel)
        try:
            cubics = arc_to_cubics((self.x, self.y), (rx, ry), rotation, flags, end)
        except (ZeroDivisionError, OverflowError) as exc:  # radii too small/large for floats
            raise ValueError("arc radii are not representable") from exc
        for cubic in cubics:
            self.emit(("C", cubic))
        self.x, self.y = end
        self.ctrl = None


def parse_path(d: str, max_segments: int | None = None) -> list[Seg]:
    """Absolute M/L/C/Z segments of SVG path data; raises ``ValueError`` on malformed data and
    ``PathTooLongError`` as soon as the data would turn into more than ``max_segments`` segments."""
    return _PathParser(d, max_segments).parse()


def points_path(points: str | None, *, closed: bool) -> list[Seg]:
    """Segments of a ``polygon``/``polyline`` ``points`` list (empty when under two points)."""
    vals = [float(v) for v in _NUMBER.findall(points or "")]
    pairs = list(zip(vals[0::2], vals[1::2], strict=False))
    if len(pairs) < 2:
        return []
    segs: list[Seg] = [("M", pairs[0])]
    segs.extend(("L", p) for p in pairs[1:])
    if closed:
        segs.append(("Z", ()))
    return segs
