"""The image provider port, and names shared by the image providers."""

from __future__ import annotations

import asyncio
import io
import zlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from gflow_cli.paths import extension_from_magic, image_dimensions

# Catalog profile of Gemini API generations. The dot keeps rename and auto-naming from
# producing it; `gflow auth login` and `ProfileLease` refuse it.
GEMINI_PROFILE = "gemini.api"
#: What a caller does after a Gemini run whose outcome is unknown.
GEMINI_RECONCILE = "Check the output directory and the usage of this API key in Google AI Studio."
# Matches Pillow's default Image.MAX_IMAGE_PIXELS when Pillow is not installed.
_DEFAULT_MAX_IMAGE_PIXELS = 89_478_485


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
    """Stdlib container check used when optional Pillow is not installed.

    Verifies framing and terminators; cannot detect corrupt compressed pixel data inside an
    otherwise intact JPEG/WebP/GIF container.
    """
    if ext == ".png":
        return _png_container_error(data)
    if ext == ".jpg":
        trimmed = data.rstrip(b"\x00")
        has_eoi = trimmed.endswith(b"\xff\xd9") and b"\xff\xda" in trimmed
        return None if has_eoi else "truncated JPEG image"
    if ext == ".webp":
        riff_size = int.from_bytes(data[4:8], "little")
        return None if riff_size >= 4 and len(data) >= 8 + riff_size else "truncated WebP image"
    if ext == ".gif":
        return None if data.endswith(b"\x3b") else "truncated GIF image"
    return None


def image_decode_error(data: bytes) -> str | None:
    """Return a short reason if recognised-signature *data* fails to decode, else ``None``.

    Unrecognised formats (where ``extension_from_magic`` is ``None``) return ``None`` so
    paid payloads in future formats stay on the declared-suffix path. With optional Pillow
    installed, decodes pixels in full while respecting ``Image.MAX_IMAGE_PIXELS``. Without
    Pillow, falls back to ``paths.image_dimensions``, the same pixel limit, and container
    framing/terminator checks (cannot detect corrupt pixel streams inside an intact container).
    """
    ext = extension_from_magic(data[:12])
    if ext is None:
        return None
    dims = image_dimensions(data)
    if dims is None:
        return "truncated or invalid image header"
    pixels = dims[0] * dims[1]
    try:
        from PIL import Image, UnidentifiedImageError  # noqa: PLC0415 - optional dependency
    except ImportError:
        if pixels > _DEFAULT_MAX_IMAGE_PIXELS:
            return f"image exceeds pixel limit ({dims[0]}x{dims[1]})"
        return _container_error(data, ext)
    max_pixels = Image.MAX_IMAGE_PIXELS
    if isinstance(max_pixels, int) and pixels > max_pixels:
        return f"image exceeds pixel limit ({dims[0]}x{dims[1]})"
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
    except Image.DecompressionBombError:
        return f"image exceeds pixel limit ({dims[0]}x{dims[1]})"
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, EOFError) as exc:
        return f"image decode failed ({type(exc).__name__})"
    return None


async def check_image_decodes(data: bytes) -> str | None:
    """Run :func:`image_decode_error` in a worker thread so the event loop is not blocked."""
    return await asyncio.to_thread(image_decode_error, data)


def is_reserved_profile_dir(profile_dir: Path) -> bool:
    """True when *profile_dir* is, or is under, the Gemini catalog profile's directory."""
    reserved = f"profile_{GEMINI_PROFILE}"
    # Windows drops trailing dots and spaces on create; resolve() keeps them on a missing path.
    parts = profile_dir.expanduser().resolve().parts
    return any(part.rstrip(". ").casefold() == reserved for part in parts)


@dataclass(frozen=True)
class ReferenceImage:
    data: bytes = field(repr=False)
    mime_type: str


@dataclass(frozen=True)
class ImageCall:
    """One request for one image, in gflow's own terms."""

    prompt: str
    #: One of nano2, nano3, nano-pro, nano2-lite; any other value raises exit 11 before a
    #: request.
    model: str
    aspect: str  # ratio, e.g. "16:9"
    references: tuple[ReferenceImage, ...] = ()
    previous_interaction_id: str | None = None


@dataclass(frozen=True)
class ImageResult:
    data: bytes = field(repr=False)
    mime_type: str
    interaction_id: str | None
    usage: Mapping[str, int]


class ImageProvider(Protocol):
    async def generate(self, call: ImageCall) -> ImageResult:
        """Make one image. Every error raised states ``charged`` and ``next_action``.

        A gone ``previous_interaction_id`` raises ConfigurationError with ``status == 404``.
        """
        ...
