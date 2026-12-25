"""Bounded decode verification for recognised image payloads (#2074)."""

from __future__ import annotations

import asyncio
import io
import zlib

from gflow_cli.paths import extension_from_magic, image_dimensions

_JPEG_APP_MARKERS = frozenset(bytes([marker]) for marker in range(0xE0, 0xF0))


def _png_container_error(data: bytes) -> str | None:
    """Verify PNG chunk framing, critical-chunk checksums, IDAT and IEND."""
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
        critical = chunk_type[:1].isupper()  # a bad checksum in metadata leaves the pixels good
        if critical and zlib.crc32(view[idx + 4 : end - 4]) != expected_crc:
            return "corrupt PNG chunk checksum"
        if chunk_type == b"IDAT":
            saw_idat = True
        elif chunk_type == b"IEND":
            return None if saw_idat and chunk_len == 0 else "incomplete PNG image"
        idx = end
    return "truncated PNG image"


def _container_error(data: bytes, ext: str) -> str | None:
    """Stdlib check for when Pillow is missing or its error does not prove bad pixels."""
    if ext == ".png":
        return _png_container_error(data)
    if ext == ".jpg":
        pos = 2  # past the APPn segments: a thumbnail in EXIF is a whole JPEG itself
        while data[pos : pos + 1] == b"\xff" and data[pos + 1 : pos + 2] in _JPEG_APP_MARKERS:
            pos += 2 + int.from_bytes(data[pos + 2 : pos + 4], "big")
        sos = data.find(b"\xff\xda", pos)
        ok = sos >= 0 and data.find(b"\xff\xd9", sos) >= 0
        return None if ok else "truncated JPEG image"
    if ext == ".webp":
        riff_size = int.from_bytes(data[4:8], "little")
        return None if riff_size >= 4 and len(data) >= 8 + riff_size else "truncated WebP image"
    return None if image_dimensions(data) else "invalid GIF header"


def image_decode_error(data: bytes) -> str | None:
    """Return a short reason if recognised-signature *data* fails to decode, else ``None``.

    Unrecognised formats (where ``extension_from_magic`` is ``None``) return ``None`` so
    paid payloads in future formats stay on the declared-suffix path. With optional Pillow
    installed the pixels are decoded in full. Without it, above ``Image.MAX_IMAGE_PIXELS``, or
    when Pillow's error does not prove bad pixels, only the container is checked: rejecting a
    good paid image is the worst outcome.
    """
    ext = extension_from_magic(data[:12])
    if ext is None:
        return None
    try:
        from PIL import Image, UnidentifiedImageError  # noqa: PLC0415 - optional dependency
    except ImportError:
        return _container_error(data, ext)
    try:
        with Image.open(io.BytesIO(data)) as img:
            width, height = img.size
            max_pixels = Image.MAX_IMAGE_PIXELS
            if isinstance(max_pixels, int) and width * height > max_pixels:
                return _container_error(data, ext)
            img.load()
    except UnidentifiedImageError:  # `Image.open` also raises it for odd metadata
        return _container_error(data, ext)
    except (OSError, SyntaxError, EOFError) as exc:
        return f"image decode failed ({type(exc).__name__})"
    except Exception:  # noqa: BLE001 - any other Pillow error is no proof of bad pixels
        return _container_error(data, ext)
    return None


async def check_image_decodes(data: bytes) -> str | None:
    """Run :func:`image_decode_error` in a worker thread so the event loop is not blocked."""
    return await asyncio.to_thread(image_decode_error, data)
