"""Read a dotenv file and edit one key's lines in it, atomically and owner-only (#1726).

python-dotenv's ``set_key`` rewrites every line ending and creates its temporary file with
the directory's default permissions, so edits go through this module instead: every line
that is not the edited key keeps its exact bytes, and the replacement file is owner-only
from the instant it exists.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import secrets
import sys
import time
from collections.abc import Collection
from pathlib import Path

from dotenv import dotenv_values
from dotenv.parser import parse_stream

from gflow_cli import winsec
from gflow_cli.errors import ConfigurationError

_BARE = re.compile(r"[A-Za-z0-9_./:@,+=%-]*")
_READ_HINT = "Make the file a readable UTF-8 text file, or move it aside and run the command again."
_WRITE_HINT = (
    "Check that you own the file and can write its directory; a symbolic link is never "
    "followed. Edit or replace the file by hand if it cannot be fixed."
)


def quote(value: str) -> str:
    """Return *value* as a dotenv value that ``dotenv_values`` reads back unchanged.

    Raises :class:`ValueError` for CR, LF or NUL, which one dotenv line cannot carry, and for
    a ``${NAME}`` reference, which the reader expands.
    """
    if any(char in value for char in "\r\n\0"):
        raise ValueError("a dotenv value cannot contain CR, LF or NUL")
    if _BARE.fullmatch(value):
        return value
    # Inside single quotes the parser unescapes only \\ and \'.
    quoted = "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
    # Settings reads dotenv files with interpolation, which expands ${NAME} even inside
    # single quotes and offers no escape; refuse a value that would not read back unchanged.
    if dotenv_values(stream=io.StringIO(f"K={quoted}")).get("K") != value:
        raise ValueError("a dotenv value cannot contain a ${NAME} reference")
    return quoted


def read(path: Path) -> dict[str, str | None]:
    """Return the file's keys and values as Settings reads them; ``{}`` when it does not exist."""
    text = _read_text(path)
    if text is None:
        return {}
    return dict(dotenv_values(stream=io.StringIO(text)))


def write(path: Path, names: Collection[str], key: str, value: str | None) -> bool:
    """Remove every line whose key is one of *names*; write ``key=value`` unless *value* is None.

    The first removed line is replaced in place (keeping its line ending); otherwise the new
    line is appended with the file's dominant ending. Returns False, writing nothing, when
    *value* is None and no line matches.
    """
    line = None if value is None else f"{key}={quote(value)}"
    if path.is_symlink():
        raise _refusal(path, "is a symbolic link")
    _check_owner(path)
    text = _read_text(path) or ""
    kept, matched = _rewrite(text, {name.upper() for name in names}, line)
    if line is None and not matched:
        return False
    if line is not None and not matched:
        ending = _dominant_ending(text)
        if kept and not kept[-1].endswith(("\n", "\r")):
            kept[-1] += ending
        kept.append(line + ending)
    _replace(path, "".join(kept))
    return True


def _rewrite(text: str, wanted: set[str], line: str | None) -> tuple[list[str], bool]:
    """Return *text*'s lines with the *wanted* keys removed, the first replaced by *line*."""
    kept: list[str] = []
    matched = False
    for binding in parse_stream(io.StringIO(text)):
        original = binding.original.string
        if binding.key is None or binding.key.upper() not in wanted:
            kept.append(original)
            continue
        # The parser attaches the blank lines before a binding to it; keep them.
        leading = original[: len(original) - len(original.lstrip())]
        kept.append(leading[: max(leading.rfind("\n"), leading.rfind("\r")) + 1])
        if line is not None and not matched:
            kept.append(line + original[len(original.rstrip("\r\n")) :])
        matched = True
    return kept, matched


def _read_text(path: Path) -> str | None:
    try:
        with open(path, encoding="utf-8", newline="") as handle:
            return handle.read()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except UnicodeDecodeError as exc:
        # The position only: the offending bytes may belong to a secret.
        reason = f"is not valid UTF-8 (byte offset {exc.start})"
        raise ConfigurationError(f"{path} {reason}", remediation_hint=_READ_HINT) from None
    except OSError as exc:
        reason = f"cannot be read ({exc.strerror or type(exc).__name__})"
        raise ConfigurationError(f"{path} {reason}", remediation_hint=_READ_HINT) from None


def _check_owner(path: Path) -> None:
    if sys.platform == "win32":
        return
    try:
        owner = os.stat(path).st_uid
    except OSError:
        return  # absent, or unreadable: the read that follows reports it
    if owner != os.getuid():
        raise _refusal(path, "is owned by another user")


def _dominant_ending(text: str) -> str:
    crlf = text.count("\r\n")
    return "\r\n" if crlf > text.count("\n") - crlf else "\n"


def _replace(path: Path, text: str) -> None:
    temp = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise _refusal(path, f"has no usable directory ({type(exc).__name__})") from None
    try:
        fd = _create_owner_only(temp)
    except OSError as exc:
        reason = f"owner-only permissions could not be applied ({type(exc).__name__})"
        raise _refusal(path, reason) from None
    try:
        # Windows has no handle back from winsec; its DACL survives a reopen by path.
        target = temp if fd is None else fd
        with open(target, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        try:
            os.replace(temp, path)
        except PermissionError:
            # A Windows indexer or antivirus can hold the fresh file briefly; retry once.
            time.sleep(0.1)
            os.replace(temp, path)
    except OSError as exc:
        raise _refusal(
            path, f"could not be written ({exc.strerror or type(exc).__name__})"
        ) from None
    finally:
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)


def _create_owner_only(path: Path) -> int | None:
    """Create *path* owner-only; return its open descriptor on POSIX, None on Windows."""
    if sys.platform == "win32":
        winsec.create_owner_only_file(str(path))
        return None
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)


def _refusal(path: Path, reason: str) -> ConfigurationError:
    return ConfigurationError(f"{path} {reason}", remediation_hint=_WRITE_HINT)
