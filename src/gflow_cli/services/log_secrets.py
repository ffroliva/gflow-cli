"""Find and remove session values that gflow wrote to logs before v0.123.0.

The browser engine used to quote a failed request's headers and link in its error, and
gflow logged it (GHSA-55jr-fh48-3x3f). gflow writes to stderr only, so the copies are in files
other programs saved. Values are counted and replaced, never returned or shown.
"""

from __future__ import annotations

import codecs
import contextlib
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

from gflow_cli.data.redaction import ASB_ID, ASB_PATH, SENSITIVE_QUERY_KEYS

_GONE = "<redacted:secret>"
_JUNCTION = 0xA0000003  # IO_REPARSE_TAG_MOUNT_POINT
_LOG_SUFFIXES = {".log", ".txt", ".json", ".jsonl", ".ndjson", ".err", ".out"}
# A value ends at a line end, also one a JSON log wrote as the two characters "\n", or at the quote
# that closes the text. A cookie can hold quotes itself (`q="v"; x=1`): those are followed by more.
# The least lengths keep prose ("Bearer token required") and harmless cookies ("lang=en") out.
_SECRETS = re.compile(
    r"""(?P<cookies>\b(?:set-)?cookie["']?\s*:\s*["']?)(?!<redacted)[^\r\n"'\\=]{0,200}="""
    r"""(?:[^\r\n"'\\]|(?:\\*["']){1,2}(?=[^\s,:}\])\\"'])){12,}"""
    r"""|(?P<header>\bauthorization["']?\s*:\s*["']?(?:Bearer|Basic|SAPISIDHASH)\s+)"""
    r"""(?=[^\s"'\\]{15})(?!<redacted)[^\r\n"'\\]+"""
    r"""|(?P<auth>\b(?:Bearer|SAPISIDHASH)\s+)[A-Za-z0-9._~+/=-]{20,}"""
    r"""|(?P<pair>(?<![\w.])(?:__Secure-next-auth\.session-token(?:\.\d+)?|__Secure-[13]P[A-Z]{3,10}"""
    r"""|SAPISID|APISID|SSID|HSID|OSID|LSID|SIDCC|SID|NID)=)(?!<redacted)[^\s;,"'\\]{10,}"""
    r"""|(?P<link>https?://)[^\s"'<>\\]+"""
    rf"""|(?P<asb>{ASB_PATH}){ASB_ID}""",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class LogScan:
    """One file: how many values it holds, or why it could not be read or replaced."""

    path: Path
    values: int = 0
    cleaned: bool = False
    error: str | None = None


def redact_line(line: str) -> tuple[str, int]:
    """The line without its session values, and how many were replaced."""
    found = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal found
        if match["link"]:
            lowered = match[0].lower()
            if not re.search(ASB_PATH, lowered) and not any(
                k in lowered for k in SENSITIVE_QUERY_KEYS
            ):
                return match[0]
            found += 1
            return "<redacted:url>"
        found += 1
        kept = match["cookies"] or match["header"] or match["auth"] or match["pair"] or match["asb"]
        return f"{kept}{_GONE}"

    return _SECRETS.sub(replace, line), found


def client_logs() -> list[Path]:
    """The logs Claude Desktop keeps of gflow's stderr. Other servers' logs are not ours."""
    from gflow_cli.errors import ConfigurationError
    from gflow_cli.mcp.setup import config_path_for

    if sys.platform == "darwin":
        folder = Path.home() / "Library" / "Logs" / "Claude"
    else:
        try:
            folder = config_path_for("claude-desktop").parent / "logs"
        except ConfigurationError:
            return []
    return sorted(p for p in folder.glob("mcp-server-*gflow*.log") if p.is_file())


def log_files(paths: Iterable[Path]) -> Iterator[Path]:
    """The given files, and the log-like files below the given folders. Links are not followed."""
    for path in paths:
        if not path.is_dir():
            yield path
            continue
        for folder, folders, names in os.walk(path):
            folders[:] = [name for name in folders if not _is_junction(Path(folder, name))]
            for name in sorted(names):
                file = Path(folder, name)
                if file.suffix.lower() in _LOG_SUFFIXES and not file.is_symlink():
                    yield file


def _is_junction(path: Path) -> bool:
    # os.walk follows a Windows junction, and one can point back at its parent.
    with contextlib.suppress(OSError):
        return getattr(path.lstat(), "st_reparse_tag", 0) == _JUNCTION
    return False


def scan(path: Path, *, clean: bool = False) -> LogScan:
    """Count the values in one file; with ``clean``, replace the file by a copy without them."""
    temporary: Path | None = None
    try:
        path = path.resolve(strict=True)
        encoding, errors = _encoding(path)
        before = path.stat()
        found = 0
        with path.open(encoding=encoding, errors=errors, newline="") as source:
            for line in source:
                if "\0" in line:  # UTF-16 without a mark, for one: its values would be missed
                    return LogScan(path, error="not plain text, delete it if you do not need it")
                found += redact_line(line)[1]
        if not found or not clean:
            return LogScan(path, found)
        descriptor, name = tempfile.mkstemp(dir=path.parent, prefix=".gflow-clean-")
        temporary = Path(name)
        with (
            path.open(encoding=encoding, errors=errors, newline="") as source,
            open(descriptor, "w", encoding=encoding, errors=errors, newline="") as target,
        ):
            target.writelines(redact_line(line)[0] for line in source)
        after = path.stat()
        if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            temporary.unlink()
            return LogScan(path, found, error="still being written, close the program first")
        shutil.copystat(path, temporary)
        temporary.replace(path)
        return LogScan(path, found, cleaned=True)
    except (OSError, UnicodeError) as exc:
        if temporary is not None:
            with contextlib.suppress(OSError):
                temporary.chmod(0o600)  # Windows does not delete a read-only file
                temporary.unlink(missing_ok=True)
        # The class only: a decoding error quotes the bytes it stopped at.
        return LogScan(path, error=type(exc).__name__)


def _encoding(path: Path) -> tuple[str, str]:
    # Windows PowerShell 5 redirects stderr as UTF-16 with a byte-order mark.
    with path.open("rb") as file:
        head = file.read(2)
    if head in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
        return "utf-16", "strict"
    return "utf-8", "surrogateescape"
