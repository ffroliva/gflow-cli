"""XDG-aware default paths for gflow-cli, via `platformdirs`.

Single source of truth for where things live on disk:

  * **profiles + config** under `<user_data_dir>/gflow-cli/`
    - Windows: `%LOCALAPPDATA%\\ffroliva\\gflow-cli\\` (platformdirs adds the author)
    - macOS:   `~/Library/Application Support/gflow-cli/`
    - Linux:   `$XDG_DATA_HOME/gflow-cli/` (typically `~/.local/share/gflow-cli/`)

  * **downloads** under `<user_downloads_dir>/gflow-cli/`
    - Windows: `%USERPROFILE%\\Downloads\\gflow-cli\\`
    - macOS:   `~/Downloads/gflow-cli/`
    - Linux:   `$XDG_DOWNLOAD_DIR/gflow-cli/` (typically `~/Downloads/gflow-cli/`)

These are the defaults — overridable per-process via env vars
`GFLOW_CLI_HOME` and `GFLOW_CLI_OUTPUT_DIR`. Resolution lives in
`gflow_cli.config.Settings`.
"""

from __future__ import annotations

import errno
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import uuid4

from platformdirs import user_data_dir, user_downloads_dir

if TYPE_CHECKING:
    from gflow_cli.api.video import VideoResult
    from gflow_cli.errors import ConfigurationError

# Allow only alphanumerics, hyphens, and underscores up to 128 chars.
# Prevents path traversal via API-returned job IDs.
_SAFE_ID_RE = re.compile(r"^[\w\-]{1,128}$")

APP_NAME = "gflow-cli"
APP_AUTHOR = "ffroliva"  # Windows-only; Linux/macOS ignore this.


def default_home() -> Path:
    """Default `GFLOW_CLI_HOME` — profiles + config.toml live here."""
    return Path(user_data_dir(APP_NAME, APP_AUTHOR, ensure_exists=False))


def default_output_dir() -> Path:
    """Default `GFLOW_CLI_OUTPUT_DIR` — generated assets land here."""
    return Path(user_downloads_dir()) / APP_NAME


def env_db_path() -> Path | None:
    """``GFLOW_CLI_DB_PATH`` from the process environment; empty or blank means unset (#1746)."""
    raw = os.environ.get("GFLOW_CLI_DB_PATH", "")
    return Path(raw) if raw.strip() else None


def profile_subdir(home: Path, name: str) -> Path:
    """Where profile <name> lives under <home>."""
    return home / f"profile_{name}"


def get_cookies_path(pdir: Path) -> Path:
    for candidate in (
        pdir / "Default" / "Network" / "Cookies",  # Chrome 130+ (new location)
        pdir / "Default" / "Cookies",  # Chrome < 130 / legacy
        pdir / "Cookies",  # Playwright bundled Chromium
    ):
        if candidate.exists():
            return candidate
    raise FileNotFoundError(f"No Chrome Cookies file found under {pdir}")


def config_file(home: Path) -> Path:
    """Where the per-user config TOML lives."""
    return home / "config.toml"


def database_path(home: Path) -> Path:
    """SQLite DB path under GFLOW_CLI_HOME."""
    return home / "gflow.db"


def user_tools_dir(home: Path) -> Path:
    """Where user-authored ("My Tools") tool TOMLs live, under GFLOW_CLI_HOME."""
    return home / "tools"


def locks_dir(home: Path) -> Path:
    """Where cross-process profile-lease lock files live, under GFLOW_CLI_HOME.

    See `gflow_cli.profile_lease.ProfileLease` — one file per canonical
    resolved profile directory, holding a kernel advisory lock plus
    diagnostic-only metadata. Never deleted while (or after) held.
    """
    return home / "locks"


def validate_job_id(job_id: str) -> str:
    if not _SAFE_ID_RE.match(job_id):
        msg = f"Unsafe job_id returned by API: {job_id!r}"
        raise ValueError(msg)
    return job_id


def resolve_batch_output_dir(
    *,
    cli_override: Path | None,
    config_value: str | None = None,
    output_root: Path,
    kind: str = "images",
) -> Path:
    """CLI flag > config value > default (``<output_root>/<kind>/<YYYY-MM-DD>/``).

    All path inputs are passed through ``.expanduser()`` so users can use
    ``~/`` in their config files or CLI flags without it being interpreted
    as a literal directory name.
    """
    if cli_override is not None:
        return cli_override.expanduser()
    if config_value is not None:
        return Path(config_value).expanduser()
    return output_root.expanduser() / kind / date.today().isoformat()


def video_output_path(
    output_dir: Path,
    *,
    job_id: str,
    on: date | None = None,
) -> Path:
    """`<output_dir>/videos/<YYYY-MM-DD>/<job_id>.mp4`."""
    on = on or date.today()
    return output_dir / "videos" / on.isoformat() / f"{validate_job_id(job_id)}.mp4"


def extend_output_path(output_dir: Path, *, media_id: str) -> Path:
    """`<output_dir>/videos/<YYYY-MM-DD>/<media_id>_extend.mp4`, tagged if it already exists.

    An in-place extend keeps the source id (#1184), so the name repeats for every extend of
    that clip; the tag is the one ``_unique_display_name`` gives a re-uploaded file (#792).
    shortcut: checks the local file only, so a cloud ``storage_uri`` key is still reused.
    """
    path = output_dir / "videos" / date.today().isoformat() / f"{media_id}_extend.mp4"
    return path.with_name(f"{path.stem}-{uuid4().hex[:8]}.mp4") if path.exists() else path


def character_output_path(
    output_dir: Path,
    *,
    entity_id: str,
    slot: int,
    on: date | None = None,
) -> Path:
    """`<output_dir>/characters/<YYYY-MM-DD>/character_<entity_id>_slot<slot>.png`.

    The ``.png`` suffix is an initial guess — Flow's fife CDN may return JPEG or
    WebP bytes.  Callers download bytes to this path (the extension is corrected
    in-flight by :func:`adjust_key_extension`).  ``entity_id`` is validated as a
    safe id so a tampered/unexpected value cannot escape the output directory.
    """
    on = on or date.today()
    safe_entity = validate_job_id(entity_id)
    return (
        output_dir / "characters" / on.isoformat() / f"character_{safe_entity}_slot{int(slot)}.png"
    )


def image_output_path(
    output_dir: Path,
    *,
    job_id: str,
    index: int = 1,
    on: date | None = None,
) -> Path:
    """`<output_dir>/images/<YYYY-MM-DD>/<job_id>_<index>.png`.

    The ``.png`` suffix is an initial guess — Flow's fife CDN may return
    JPEG or WebP bytes for the same content type. Callers should write
    bytes to this path, then pass the result through
    :func:`correct_image_extension` to rename when the actual format
    differs. See issue #96.
    """
    on = on or date.today()
    return output_dir / "images" / on.isoformat() / f"{validate_job_id(job_id)}_{index}.png"


# Magic-byte signatures for the image formats Flow's fife CDN is known to
# return. Order matters only insofar as it lets the simpler signatures
# short-circuit; checks are independent. ``RIFF/WEBP`` is special-cased
# below because RIFF is also used by .wav/.avi.
_MAGIC_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"\xff\xd8\xff", ".jpg"),  # JPEG: FF D8 FF (E0/E1/DB/E2/...)
    (b"\x89PNG\r\n\x1a\n", ".png"),  # PNG: 89 50 4E 47 0D 0A 1A 0A
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
)

# Suffixes treated as equivalent to ``.jpg`` for the no-op decision —
# ``.jpeg`` is a documented alias and ``.jpe`` shows up on some Windows
# media tooling. Lowercase comparison.
_JPEG_ALIASES: frozenset[str] = frozenset({".jpg", ".jpeg", ".jpe"})

# JPEG Start of Frame (SOF) markers identifying frames containing dimensions:
# SOF0..SOF3, SOF5..SOF7, SOF9..SOF11, SOF13..SOF15.
_JPEG_SOF_MARKERS: frozenset[int] = frozenset(
    {
        0xC0,
        0xC1,
        0xC2,
        0xC3,
        0xC5,
        0xC6,
        0xC7,
        0xC9,
        0xCA,
        0xCB,
        0xCD,
        0xCE,
        0xCF,
    }
)


def extension_from_magic(head: bytes) -> str | None:
    """Return the canonical extension for ``head``'s magic bytes.

    Returns ``".jpg"`` / ``".png"`` / ``".webp"`` / ``".gif"`` for recognised
    formats, or ``None`` when the buffer is empty, too short, or doesn't
    match any known signature.

    Only inspects the first ~12 bytes — pass a longer buffer if you have
    it (no harm), or just the first 12 if you've already sliced.
    """
    if len(head) < 3:
        return None
    for sig, ext in _MAGIC_SIGNATURES:
        if head.startswith(sig):
            return ext
    # WebP needs both halves: RIFF<4-byte size>WEBP.
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    return None


def _png_dimensions(data: bytes) -> tuple[int, int] | None:
    """Read (width, height) from PNG IHDR chunk."""
    if len(data) < 24 or data[12:16] != b"IHDR":
        return None
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    return (width, height) if width > 0 and height > 0 else None


def _gif_dimensions(data: bytes) -> tuple[int, int] | None:
    """Read (width, height) from GIF87a or GIF89a header."""
    width = int.from_bytes(data[6:8], "little")
    height = int.from_bytes(data[8:10], "little")
    return (width, height) if width > 0 and height > 0 else None


def _parse_jpeg_sof(data: bytes, idx: int, seg_len: int) -> tuple[int, int] | None:
    """Parse SOF segment payload into (width, height)."""
    if seg_len < 7:
        return None
    height = int.from_bytes(data[idx + 3 : idx + 5], "big")
    width = int.from_bytes(data[idx + 5 : idx + 7], "big")
    return (width, height) if width > 0 and height > 0 else None


def _next_jpeg_marker(data: bytes, idx: int, length: int) -> tuple[int, int] | None:
    """Find next non-fill JPEG marker. Returns (marker, next_idx) or None."""
    if idx >= length or data[idx] != 0xFF:
        return None
    while idx < length and data[idx] == 0xFF:
        idx += 1
    if idx >= length:
        return None
    return data[idx], idx + 1


def _is_standalone_jpeg_marker(marker: int) -> bool:
    """True if marker does not take a length payload (SOI, EOI, byte stuffing, RST0..RST7)."""
    return marker in (0xD8, 0xD9, 0x00) or 0xD0 <= marker <= 0xD7


def _read_segment_length(data: bytes, idx: int, length: int) -> int | None:
    """Read a 2-byte JPEG segment length. Returns length or None if invalid/truncated."""
    if idx + 2 > length:
        return None
    seg_len = int.from_bytes(data[idx : idx + 2], "big")
    if seg_len < 2 or idx + seg_len > length:
        return None
    return seg_len


def _jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    """Read (width, height) by walking JPEG markers."""
    idx = 2
    length = len(data)
    while idx < length:
        res = _next_jpeg_marker(data, idx, length)
        if res is None:
            return None
        marker, idx = res
        if _is_standalone_jpeg_marker(marker):
            continue
        seg_len = _read_segment_length(data, idx, length)
        if seg_len is None:
            return None
        if marker in _JPEG_SOF_MARKERS:
            return _parse_jpeg_sof(data, idx, seg_len)
        idx += seg_len
    return None


def _webp_vp8_dimensions(data: bytes) -> tuple[int, int] | None:
    """Read (width, height) from WebP VP8 simple lossy chunk."""
    if len(data) < 30 or data[23:26] != b"\x9d\x01\x2a":
        return None
    width = int.from_bytes(data[26:28], "little") & 0x3FFF
    height = int.from_bytes(data[28:30], "little") & 0x3FFF
    return (width, height) if width > 0 and height > 0 else None


def _webp_vp8l_dimensions(data: bytes) -> tuple[int, int] | None:
    """Read (width, height) from WebP VP8L lossless chunk."""
    if len(data) < 25 or data[20] != 0x2F:
        return None
    packed = int.from_bytes(data[21:25], "little")
    width = (packed & 0x3FFF) + 1
    height = ((packed >> 14) & 0x3FFF) + 1
    return (width, height)


def _webp_vp8x_dimensions(data: bytes) -> tuple[int, int] | None:
    """Read (width, height) from WebP VP8X extended chunk."""
    if len(data) < 30:
        return None
    width = int.from_bytes(data[24:27], "little") + 1
    height = int.from_bytes(data[27:30], "little") + 1
    return (width, height)


def _webp_dimensions(data: bytes) -> tuple[int, int] | None:
    """Read (width, height) from WebP header (VP8, VP8L, or VP8X)."""
    if len(data) < 16 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        return None
    subformat = data[12:16]
    if subformat == b"VP8 ":
        return _webp_vp8_dimensions(data)
    if subformat == b"VP8L":
        return _webp_vp8l_dimensions(data)
    if subformat == b"VP8X":
        return _webp_vp8x_dimensions(data)
    return None


def image_dimensions(data: bytes) -> tuple[int, int] | None:
    """Read ``(width, height)`` from PNG, JPEG, GIF or WebP headers without Pillow.

    Returns ``(width, height)`` as a pair of positive integers, or ``None`` if
    the format is unrecognised, unsupported, truncated or invalid.
    """
    if len(data) < 10:
        return None
    magic = data[:4]
    if magic == b"\x89PNG":
        return _png_dimensions(data)
    if magic[:3] == b"GIF":
        return _gif_dimensions(data)
    if magic[:2] == b"\xff\xd8":
        return _jpeg_dimensions(data)
    if magic == b"RIFF":
        return _webp_dimensions(data)
    return None


def jpeg_exif_orientation(data: bytes) -> int:
    """The EXIF orientation (1-8) in a JPEG's APP1/Exif segment; ``1`` when absent or unreadable.

    Orientations 5-8 rotate the image a quarter turn on display, so the displayed width and
    height are the stored ones swapped. Stdlib only, as :func:`image_dimensions`.
    """
    if data[:2] != b"\xff\xd8":
        return 1
    idx, length = 2, len(data)
    while (found := _next_jpeg_marker(data, idx, length)) is not None:
        marker, idx = found
        if _is_standalone_jpeg_marker(marker):
            continue
        seg_len = _read_segment_length(data, idx, length)
        if seg_len is None or marker in _JPEG_SOF_MARKERS:  # Exif comes before the frame
            return 1
        if marker == 0xE1 and data[idx + 2 : idx + 8] == b"Exif\x00\x00":
            return _tiff_orientation(data[idx + 8 : idx + seg_len])
        idx += seg_len
    return 1


def _tiff_orientation(tiff: bytes) -> int:
    """Tag ``0x0112`` in a TIFF header's first IFD; ``1`` when absent or malformed."""
    if len(tiff) < 8 or tiff[:2] not in (b"MM", b"II"):
        return 1
    order: Literal["big", "little"] = "big" if tiff[:2] == b"MM" else "little"
    ifd = int.from_bytes(tiff[4:8], order)
    for i in range(int.from_bytes(tiff[ifd : ifd + 2], order)):
        entry = tiff[ifd + 2 + 12 * i : ifd + 14 + 12 * i]
        if len(entry) == 12 and int.from_bytes(entry[:2], order) == 0x0112:
            value = int.from_bytes(entry[8:10], order)
            return value if 1 <= value <= 8 else 1
    return 1


def looks_like_video(head: bytes) -> bool:
    """True when ``head``'s magic bytes are a known video container.

    Positive detection only — an unrecognised or short buffer returns ``False``
    so callers can fail loud on *definitely* a video without misclassifying
    arbitrary or novel image bytes. Recognises ISO-BMFF (MP4/MOV: a size box
    followed by the ``ftyp`` box at offset 4) and Matroska/WebM (EBML header
    ``1A 45 DF A3``).

    Used to guard the image-download path: an agentic ``gflow_generate_image``
    can have Flow's conversational agent produce a *video*, whose bytes would
    otherwise be saved with an image extension (a silent corruption that then
    fails far downstream when used as an i2v frame).
    """
    if len(head) >= 8 and head[4:8] == b"ftyp":
        return True
    return len(head) >= 4 and head[:4] == b"\x1a\x45\xdf\xa3"


def adjust_key_extension(path: Path, data: bytes) -> Path:
    """Return *path* with its suffix corrected to match *data*'s magic bytes.

    In-memory variant of :func:`correct_image_extension` — operates on raw
    bytes before writing so it works for both local ``Path`` and cloud
    ``UPath`` targets (cloud storage has no atomic rename).

    No-ops when the format is unrecognised or the suffix already matches.
    ``UPath`` subclasses ``Path`` so this function accepts both.
    """
    head = data[:12]
    actual = extension_from_magic(head)
    if actual is None:
        return path
    current = path.suffix.lower()
    if current == actual:
        return path
    if actual == ".jpg" and current in _JPEG_ALIASES:
        return path
    return path.with_suffix(actual)


def correct_image_extension(path: Path) -> Path:
    """Rename ``path`` to match the format detected in its first bytes.

    The fix for issue #96 — Flow's fife CDN sometimes serves JPEG bytes
    for a t2i / i2i request whose downstream filename is ``.png``. After
    writing the bytes to disk, call this to rename the file in-place to
    the correct extension.

    No-ops in any of these cases:

    * The first 12 bytes don't match any known image signature.
    * The current extension already matches the detected format
      (case-insensitive).
    * The current extension is a ``.jpg`` alias (``.jpeg`` / ``.jpe``)
      and the detected format is ``.jpg``.
    * The target name already exists — avoids clobbering data on a
      retry race; caller keeps the misnamed original.

    Returns the (possibly renamed) :class:`Path`.
    """
    head = path.read_bytes()[:12]
    actual = extension_from_magic(head)
    if actual is None:
        return path
    current = path.suffix.lower()
    if current == actual:
        return path
    if actual == ".jpg" and current in _JPEG_ALIASES:
        return path
    target = path.with_suffix(actual)
    if target.exists():
        # Collision: keep the original name rather than silently overwrite.
        return path
    path.rename(target)
    return target


def numbered_path(path: Path, number: int) -> Path:
    """File ``number`` (1-based) of several written from one ``--out-file PATH``.

    The one naming rule for every command that fans one ``--out-file`` out to several
    files (``hero.png`` -> ``hero_1.png``, ``hero_2.png``; #1158, #1293).
    """
    return path.parent / f"{path.stem}_{number}{path.suffix}"


def _check_output_ancestors(parent: Path) -> None:
    for ancestor in (parent, *parent.parents):
        if ancestor.is_symlink() and not ancestor.exists():
            from gflow_cli.errors import ConfigurationError  # noqa: PLC0415

            raise ConfigurationError(
                detail=f"Output parent '{ancestor}' is a broken symlink.",
                next_action="fix_input",
            )
        if ancestor.exists():
            if not ancestor.is_dir():
                from gflow_cli.errors import ConfigurationError  # noqa: PLC0415

                raise ConfigurationError(
                    detail=f"Output parent '{ancestor}' is not a directory.",
                    next_action="fix_input",
                )
            break


def _check_output_target(target: Path, *, output_root: Path | None = None) -> None:
    if output_root is not None:
        try:
            base = output_root.resolve()
            resolved = target.resolve()
        except (OSError, RuntimeError) as exc:  # a symlink loop is a RuntimeError before 3.13
            from gflow_cli.errors import ConfigurationError  # noqa: PLC0415

            raise ConfigurationError(
                detail=f"Output '{target}' cannot be resolved: {exc}",
                next_action="fix_input",
            ) from exc
        if not resolved.is_relative_to(base) or resolved == base:
            from gflow_cli.errors import ConfigurationError  # noqa: PLC0415

            raise ConfigurationError(
                detail=f"Output '{target}' resolves outside the configured output directory.",
                next_action="fix_input",
            )
    if target.is_dir():
        from gflow_cli.errors import ConfigurationError  # noqa: PLC0415

        raise ConfigurationError(
            detail=f"Output '{target}' is a directory, not a file.",
            next_action="fix_input",
        )
    _check_output_ancestors(target.parent)


def ensure_output_parent(target: Path, *, output_root: Path | None = None) -> None:
    """Check an output target before creating its parent directories."""
    _check_output_target(target, output_root=output_root)
    target.parent.mkdir(parents=True, exist_ok=True)


def validate_numbered_output_files(
    output_file: Path, count: int, *, output_root: Path | None = None
) -> None:
    """Reject directory targets, unusable parents, and root escapes for numbered ``--out-file``."""
    for i in range(1, count + 1):
        _check_output_target(numbered_path(output_file, i), output_root=output_root)


def validate_output_target(
    output_file: Path, count: int, *, output_root: Path | None = None
) -> None:
    """Validate single or numbered ``--out-file`` destination(s) before submit."""
    if count > 1:
        validate_numbered_output_files(output_file, count, output_root=output_root)
    else:
        _check_output_target(output_file, output_root=output_root)


def is_on_disk(path: Path | None) -> bool:
    """Whether the file is known to be there; a folder that cannot be read proves nothing."""
    try:
        return path is not None and path.is_file()
    except OSError:
        return False


def _post_submit_delivery_error(item: Any, exc: Exception) -> ConfigurationError:
    from gflow_cli.errors import ConfigurationError  # noqa: PLC0415

    local_p = getattr(item, "local_path", None)
    media_id = getattr(getattr(item, "status", None), "media_id", None)
    on_disk = is_on_disk(local_p)
    kept = f" (file kept at {local_p})" if on_disk else ""
    detail = getattr(exc, "detail", str(exc))
    err = ConfigurationError(
        detail=f"{detail}{kept}",
        charged="yes",
        next_action="reconcile",
        retryable=False,
    )
    if media_id:
        err.completed_media_ids = [str(media_id)]
        err.clip_on_disk = on_disk
    return err


_WINDOWS = os.name == "nt"  # a name of its own: tests cannot patch os.name, pathlib reads it


def _replace(source: Path, target: Path) -> None:
    """``os.replace``, overwriting in place when Windows refuses to replace a held-open file."""
    try:
        os.replace(source, target)
    except PermissionError:
        if not _WINDOWS or not target.is_file():
            raise
        # shortcut: not atomic; reached only when the atomic publish is refused.
        shutil.copy2(source, target)
        source.unlink()


def _publish(source: Path, target: Path) -> None:
    """Move ``source`` onto ``target`` so a partial file never takes its name."""
    # Use an atomic rename when possible. Across mounts, publish only after the
    # complete copy is staged beside the destination (#1114, #2036).
    try:
        _replace(source, target)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".gflow-", suffix=".tmp", dir=target.parent
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            shutil.copy2(source, temporary)
            _replace(temporary, target)
            source.unlink()
        finally:
            temporary.unlink(missing_ok=True)


def relocate_video(item: Any, target: Path, *, output_root: Path | None = None) -> Any:
    """Move ``item.local_path`` to ``target``; ``item`` unchanged when there is no file."""
    from gflow_cli.errors import ConfigurationError  # noqa: PLC0415

    local_p: Path | None = getattr(item, "local_path", None)
    if local_p is None or not local_p.exists():
        return item
    try:
        _check_output_target(target, output_root=output_root)
    except ConfigurationError as exc:
        if getattr(getattr(item, "status", None), "media_id", None):
            raise _post_submit_delivery_error(item, exc) from exc
        raise
    if local_p != target:
        _publish(local_p, target)
        return replace(item, local_path=target)
    return item


def relocate_video_output(
    result: Any, output_file: Path | None, *, output_root: Path | None = None
) -> Any:
    """Apply ``--out-file`` to one result or a list: one file keeps PATH, several are numbered."""
    if output_file is None:
        return result
    if not isinstance(result, (list, tuple)) and getattr(result, "local_path", None) is None:
        return result  # nothing to move: keep the result's own failure, make no directory
    from gflow_cli.errors import ConfigurationError  # noqa: PLC0415

    first = output_file
    if isinstance(result, (list, tuple)) and len(cast("list[Any]", result)) > 1:
        first = numbered_path(output_file, 1)  # PATH itself is not written
    try:
        ensure_output_parent(first, output_root=output_root)
    except (OSError, ConfigurationError) as exc:
        if not isinstance(result, (list, tuple)) and getattr(
            getattr(result, "status", None), "media_id", None
        ):
            raise _post_submit_delivery_error(result, exc) from exc
        raise
    if isinstance(result, (list, tuple)):
        items = cast("tuple[Any, ...] | list[Any]", result)
        relocated: list[Any] = []
        is_single = len(items) == 1
        for i, item in enumerate(items, start=1):
            target = output_file if is_single else numbered_path(output_file, i)
            relocated.append(relocate_video(item, target, output_root=output_root))
        return relocated

    try:
        return relocate_video(result, output_file, output_root=output_root)
    except OSError as exc:
        if getattr(getattr(result, "status", None), "media_id", None):
            raise _post_submit_delivery_error(result, exc) from exc
        raise


def _verify_staged_variant(item: Any) -> Any:
    if not item.status.succeeded or getattr(item, "download_error", None) is not None:
        return item
    local_p: Path | None = getattr(item, "local_path", None)
    if local_p is not None and not local_p.is_file():
        return replace(
            item,
            local_path=None,
            download_error=f"downloaded clip missing before relocation (expected {local_p})",
        )
    return item


def _undelivered(item: Any, what: str, cause: Exception | None = None) -> Any:
    """Mark ``item`` not saved, claiming its staged file only if that file is still there."""
    local_p: Path | None = item.local_path
    on_disk = is_on_disk(local_p)
    kept = f" (file kept at {local_p})" if on_disk else ""
    tail = f": {cause}" if cause else ""
    return replace(
        item, local_path=local_p if on_disk else None, download_error=f"{what}{kept}{tail}"
    )


def _relocate_one_variant(
    item: Any, index: int, output_file: Path, *, output_root: Path | None
) -> Any:
    from gflow_cli.errors import ConfigurationError  # noqa: PLC0415

    checked = _verify_staged_variant(item)
    if not checked.status.succeeded or getattr(checked, "download_error", None) is not None:
        return checked
    local_p: Path | None = getattr(checked, "local_path", None)
    if local_p is None:
        return replace(
            checked,
            download_error="downloaded clip missing before relocation",
        )
    target = numbered_path(output_file, index)
    try:
        moved = relocate_video(checked, target, output_root=output_root)
    except (OSError, ConfigurationError) as exc:
        return _undelivered(checked, f"failed to move clip to {target}", exc)
    if not moved.local_path.is_file():
        return _undelivered(moved, "downloaded clip missing after relocation")
    return moved


def relocate_video_variants(
    result: Any, output_file: Path | None, *, output_root: Path | None = None
) -> Any:
    """Apply ``--out-file`` across single- or multi-variant ``VideoResult``s (numbered)."""
    from gflow_cli.errors import ConfigurationError  # noqa: PLC0415

    variants = cast("tuple[Any, ...]", getattr(result, "variants", ()))
    if not variants:
        return relocate_video_output(result, output_file, output_root=output_root)
    verified = tuple(_verify_staged_variant(item) for item in variants)
    if output_file is not None:
        mkdir_error: OSError | None = None
        try:
            ensure_output_parent(output_file, output_root=output_root)
        except ConfigurationError:
            pass  # each variant's own relocation refuses it, with its delivery error
        except OSError as exc:
            mkdir_error = exc
        relocated = tuple(
            _relocate_one_variant(item, i, output_file, output_root=output_root)
            if mkdir_error is None
            else _undelivered(
                item, f"failed to create output directory {output_file.parent}", mkdir_error
            )
            if item.status.succeeded and getattr(item, "download_error", None) is None
            else item
            for i, item in enumerate(verified, start=1)
        )
    else:
        relocated = verified
    primary = next(
        (
            item
            for item in relocated
            if item.status.succeeded and getattr(item, "download_error", None) is None
        ),
        relocated[0],
    )
    return replace(primary, variants=relocated)


def chain_clip_relocator(
    output_file: Path | None,
) -> Callable[[int, VideoResult], VideoResult] | None:
    """``--out-file`` for a chain (#1293): link ``index`` goes to ``<stem>_<index + 1><suffix>``.

    ``index`` counts the whole manifest (#1300), so a resumed run names its links as a full
    run would. Always numbered, even for one link, so a resume never renames a clip. Raises
    instead of replacing an existing target; ``run_chain`` then keeps the clip where it is.
    """
    if output_file is None:
        return None
    output_file.parent.mkdir(parents=True, exist_ok=True)

    def relocate(index: int, result: VideoResult) -> VideoResult:
        target = numbered_path(output_file, index + 1)
        if target.exists():  # an earlier run's clip, or a folder: never replace it
            raise FileExistsError(f"{target} already exists")
        try:
            return relocate_video(result, target)
        except OSError:
            target.unlink(missing_ok=True)  # a partial copy: the check above saw no file here
            raise

    return relocate
