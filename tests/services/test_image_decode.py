"""Unit tests for bounded post-save image decode verification (#2074)."""

from __future__ import annotations

import builtins
import importlib
import io
import struct
import zlib
from typing import Any

import pytest
from PIL import Image

from gflow_cli.paths import image_dimensions
from gflow_cli.services import image_decode, image_ports


def _encoded(fmt: str, size: tuple[int, int] = (8, 8)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buf, format=fmt)
    return buf.getvalue()


def _png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + chunk_type + payload + struct.pack(">I", crc)


def _block_pillow(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def no_pil(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError("Pillow not installed")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_pil)


def test_decode_check_lives_in_image_decode_not_image_ports() -> None:
    """#2074: decode logic lives in services.image_decode, keeping image_ports a pure port."""
    mod = importlib.import_module("gflow_cli.services.image_decode")
    assert callable(mod.image_decode_error)
    assert callable(mod.check_image_decodes)
    assert not hasattr(image_ports, "image_decode_error")
    assert not hasattr(image_ports, "check_image_decodes")
    assert not hasattr(image_ports, "_DEFAULT_MAX_IMAGE_PIXELS")


@pytest.mark.parametrize(
    "trailer",
    [b"\n", b"trailer", b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"],
    ids=["newline", "text-trailer", "appended-mp4"],
)
def test_jpeg_with_trailing_bytes_accepted_without_pillow(
    monkeypatch: pytest.MonkeyPatch, trailer: bytes
) -> None:
    """#2074 F3: without Pillow, a valid JPEG followed by extra bytes is accepted."""
    _block_pillow(monkeypatch)
    jpg = _encoded("JPEG")
    assert image_decode.image_decode_error(jpg + trailer) is None


def test_half_jpeg_still_rejected_without_pillow(monkeypatch: pytest.MonkeyPatch) -> None:
    """#2074 F3: without Pillow, a truncated half JPEG is still rejected."""
    _block_pillow(monkeypatch)
    jpg = _encoded("JPEG")
    assert image_decode.image_decode_error(jpg[: len(jpg) // 2]) is not None


@pytest.mark.parametrize("trailer", [b"\n", b"trailer"], ids=["newline", "text-trailer"])
def test_gif_with_trailing_bytes_accepted_without_pillow(
    monkeypatch: pytest.MonkeyPatch, trailer: bytes
) -> None:
    """#2074 F4: without Pillow, a valid GIF followed by extra bytes is accepted."""
    _block_pillow(monkeypatch)
    gif = _encoded("GIF")
    assert image_decode.image_decode_error(gif + trailer) is None


def test_pillow_decides_when_installed_even_with_stray_byte_jpeg() -> None:
    """#2074 F5: with Pillow, Pillow decides without running image_dimensions first."""
    jpg = _encoded("JPEG")
    seg_len = int.from_bytes(jpg[4:6], "big")
    split = 4 + seg_len
    stray_jpg = jpg[:split] + b"\x42" + jpg[split:]
    assert image_dimensions(stray_jpg) is None  # precondition: stdlib header parser rejects it
    assert image_decode.image_decode_error(stray_jpg) is None


def test_pillow_pixel_limit_uses_opened_image_size(monkeypatch: pytest.MonkeyPatch) -> None:
    """#2074 F5: pixel limit is checked from Pillow's opened image size, not image_dimensions."""
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    monkeypatch.setattr(
        image_decode,
        "image_dimensions",
        lambda _data: (_ for _ in ()).throw(AssertionError("must not call image_dimensions")),
    )
    img_bytes = _encoded("PNG", (12, 12))  # 144 > 100 (below 2*100 DecompressionBombError)
    reason = image_decode.image_decode_error(img_bytes)
    assert reason is not None and "pixel limit" in reason


def test_png_with_2mb_compressed_ztxt_chunk_accepted_with_pillow() -> None:
    """#2074 F6: ValueError from oversized PNG zTXt chunk falls back to stdlib container check."""
    png = _encoded("PNG")
    iend = png.rfind(b"IEND") - 4
    ztxt_payload = b"comment\x00\x00" + zlib.compress(bytes(range(256)) * 8192, level=0)
    assert len(ztxt_payload) >= 2 * 1024 * 1024
    png_with_ztxt = png[:iend] + _png_chunk(b"zTXt", ztxt_payload) + png[iend:]
    assert image_decode.image_decode_error(png_with_ztxt) is None


def test_png_with_empty_iccp_chunk_after_idat_accepted_with_pillow() -> None:
    """#2074 F6: IndexError from empty iCCP chunk after IDAT falls back to container check."""
    png = _encoded("PNG")
    iend = png.rfind(b"IEND") - 4
    png_with_iccp = png[:iend] + _png_chunk(b"iCCP", b"") + png[iend:]
    assert image_decode.image_decode_error(png_with_iccp) is None


def test_no_pixel_limit_without_pillow(monkeypatch: pytest.MonkeyPatch) -> None:
    """#2074 F7: without Pillow nothing is decoded, so no pixel limit is enforced."""
    _block_pillow(monkeypatch)
    assert not hasattr(image_decode, "_DEFAULT_MAX_IMAGE_PIXELS")
    ihdr_payload = struct.pack(">IIBBBBB", 20_000, 20_000, 8, 2, 0, 0, 0)
    huge_header_png = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr_payload)
        + _png_chunk(b"IDAT", b"\x78\x9c\x03\x00\x00\x00\x00\x01")
        + _png_chunk(b"IEND", b"")
    )
    assert image_decode.image_decode_error(huge_header_png) is None
