"""Unit tests for bounded post-save image decode verification (#2074)."""

from __future__ import annotations

import builtins
import io
import struct
import zlib
from collections.abc import Callable
from typing import Any

import pytest
from PIL import Image

from gflow_cli.paths import image_dimensions
from gflow_cli.services import image_decode


def _encoded(fmt: str, size: tuple[int, int] = (8, 8)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buf, format=fmt)
    return buf.getvalue()


def _png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + payload)
    return struct.pack(">I", len(payload)) + chunk_type + payload + struct.pack(">I", crc)


def _block_pillow(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def no_pil(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError("Pillow not installed")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_pil)


def _png_with(chunk: bytes, before: bytes) -> bytes:
    png = _encoded("PNG")
    at = png.rfind(before) - 4
    return png[:at] + chunk + png[at:]


def _stray_byte_jpeg() -> bytes:
    jpg = _encoded("JPEG")
    split = 4 + int.from_bytes(jpg[4:6], "big")
    stray = jpg[:split] + b"\x42" + jpg[split:]
    assert image_dimensions(stray) is None  # the header parser alone would reject it
    return stray


_BIG_TEXT = b"comment\x00\x00" + zlib.compress(bytes(range(256)) * 8192, level=0)
_BAD_CRC_TEXT = _png_chunk(b"tEXt", b"k\x00v")[:-4] + b"\x00\x00\x00\x00"


def _jpeg_with_thumbnail() -> bytes:
    jpg, thumbnail = _encoded("JPEG", (64, 64)), b"Exif\x00\x00" + _encoded("JPEG")
    return jpg[:2] + b"\xff\xe1" + struct.pack(">H", len(thumbnail) + 2) + thumbnail + jpg[2:]


_GOOD: dict[str, Callable[[], bytes]] = {
    "png": lambda: _encoded("PNG"),
    "webp": lambda: _encoded("WEBP"),
    "jpeg-newline": lambda: _encoded("JPEG") + b"\n",
    "jpeg-appended-mp4": lambda: _encoded("JPEG") + b"\x00\x00\x00\x18ftypmp42",
    "jpeg-stray-byte": _stray_byte_jpeg,
    "jpeg-short-app14": lambda: (
        _encoded("JPEG")[:2] + b"\xff\xee\x00\x07Adobe" + _encoded("JPEG")[2:]
    ),
    "jpeg-with-thumbnail": _jpeg_with_thumbnail,
    "gif-trailer": lambda: _encoded("GIF") + b"trailer",
    "png-2mb-ztxt": lambda: _png_with(_png_chunk(b"zTXt", _BIG_TEXT), b"IEND"),
    "png-empty-iccp-before-idat": lambda: _png_with(_png_chunk(b"iCCP", b""), b"IDAT"),
    "png-empty-iccp-after-idat": lambda: _png_with(_png_chunk(b"iCCP", b""), b"IEND"),
    "png-unknown-ztxt-method": lambda: _png_with(_png_chunk(b"zTXt", b"k\x00\x09x"), b"IDAT"),
    "png-bad-text-checksum": lambda: _png_with(_BAD_CRC_TEXT, b"IEND"),
}


@pytest.mark.parametrize("pillow", [True, False], ids=["pillow", "no-pillow"])
@pytest.mark.parametrize("name", _GOOD)
def test_a_good_image_is_never_rejected(
    monkeypatch: pytest.MonkeyPatch, name: str, pillow: bool
) -> None:
    """The user already paid for it, and a rejection invites paying again."""
    data = _GOOD[name]()
    if not pillow:
        _block_pillow(monkeypatch)

    assert image_decode.image_decode_error(data) is None


@pytest.mark.parametrize("pillow", [True, False], ids=["pillow", "no-pillow"])
@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP", "jpeg-with-thumbnail"])
def test_half_an_image_is_rejected(monkeypatch: pytest.MonkeyPatch, fmt: str, pillow: bool) -> None:
    data = _GOOD[fmt]() if fmt in _GOOD else _encoded(fmt)
    if not pillow:
        _block_pillow(monkeypatch)

    assert image_decode.image_decode_error(data[: len(data) // 2]) is not None


@pytest.mark.parametrize("size", [(12, 12), (32, 32)], ids=["above-limit", "above-twice-the-limit"])
def test_an_image_above_the_pixel_limit_is_checked_without_decoding_it(
    monkeypatch: pytest.MonkeyPatch, size: tuple[int, int]
) -> None:
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    data = _encoded("PNG", size)

    assert image_decode.image_decode_error(data) is None
    assert image_decode.image_decode_error(data[: len(data) - 8]) is not None
