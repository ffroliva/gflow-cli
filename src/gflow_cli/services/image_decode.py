"""Bounded decode verification for recognised image payloads (#2074)."""

from __future__ import annotations

import asyncio
import io
import zlib

from gflow_cli.paths import extension_from_magic, image_dimensions


def _png_container_error(data: bytes) -> str | None:
    """Verify PNG chunk framing, CRC32 checksums, IDAT presence and IEND terminator."""
    view = memoryview(data)
    idx, total = 8, len(data)
    saw_idat = False
    while idx + 12 <= total:
        chunk_len = int.from_bytes(view[idx : idx + 4], "big")
        chunk_type = data[idx + 4 : idx + 8]
        end = idx + 12 + chunk_len
        if end > total:
            return "truncated PNG chunk"
        expected_crc = int.from_bytes(view[end - 4 : end], "big")
        if (zlib.crc32(view[idx + 4 : end - 4]) & 0xFFFFFFFF) != expected_crc:
            return "corrupt PNG chunk checksum"
        if chunk_type == b"IDAT":
            saw_idat = True
        elif chunk_type == b"IEND":
            return None if saw_idat and chunk_len == 0 else "incomplete PNG image"
        idx = end
    return "truncated PNG image"


def _container_error(data: bytes, ext: str) -> str | None:
    """Stdlib container check used when Pillow is missing or raises a non-decode error."""
    if ext == ".png":
        return _png_container_error(data)
    if ext == ".jpg":
        sos = data.find(b"\xff\xda")
        ok = sos >= 0 and data.find(b"\xff\xd9", sos) >= 0
        return None if ok else "truncated JPEG image"
    if ext == ".webp":
        riff_size = int.from_bytes(data[4:8], "little")
        return None if riff_size >= 4 and len(data) >= 8 + riff_size else "truncated WebP image"
    return None


def image_decode_error(data: bytes) -> str | None:
    """Return a short reason if recognised-signature *data* fails to decode, else ``None``.

    Unrecognised formats (where ``extension_from_magic`` is ``None``) return ``None`` so
    paid payloads in future formats stay on the declared-suffix path. With optional Pillow
    installed, Pillow decides: pixels are decoded in full within ``Image.MAX_IMAGE_PIXELS``,
    and non-decode Pillow errors fall back to the stdlib container check. Without Pillow,
    ``paths.image_dimensions`` and stdlib container checks run with no pixel limit.
    """
    ext = extension_from_magic(data[:12])
    if ext is None:
        return None
    try:
        from PIL import Image, UnidentifiedImageError  # noqa: PLC0415 - optional dependency
    except ImportError:
        if image_dimensions(data) is None:
            return "truncated or invalid image header"
        return _container_error(data, ext)
    try:
        with Image.open(io.BytesIO(data)) as img:
            width, height = img.size
            max_pixels = Image.MAX_IMAGE_PIXELS
            if isinstance(max_pixels, int) and width * height > max_pixels:
                return f"image exceeds pixel limit ({width}x{height})"
            img.load()
    except Image.DecompressionBombError:
        return "image exceeds pixel limit"
    except (UnidentifiedImageError, OSError, SyntaxError, EOFError) as exc:
        return f"image decode failed ({type(exc).__name__})"
    except Exception:  # noqa: BLE001 - non-decode Pillow errors are not proof of bad pixels
        return _container_error(data, ext)
    return None


async def check_image_decodes(data: bytes) -> str | None:
    """Run :func:`image_decode_error` in a worker thread so the event loop is not blocked."""
    return await asyncio.to_thread(image_decode_error, data)
