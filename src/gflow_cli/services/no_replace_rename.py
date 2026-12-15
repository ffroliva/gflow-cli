"""Atomic rename that never replaces an existing destination, per platform.

Windows ``os.rename`` already refuses an existing target; Linux uses ``renameat2`` with
``RENAME_NOREPLACE`` and macOS ``renamex_np`` with ``RENAME_EXCL``. A platform or libc without
the primitive raises ``OSError(ENOSYS)``; an existing destination raises ``FileExistsError``.
"""

from __future__ import annotations

import errno
import os
import sys
from pathlib import Path


def linux_no_replace_rename(temp_output: Path, output: Path) -> None:
    import ctypes

    try:
        libc = ctypes.CDLL(None, use_errno=True)
    except OSError as exc:
        raise OSError(errno.ENOSYS, f"Could not load libc: {exc}") from exc
    renameat2 = getattr(libc, "renameat2", None)
    if renameat2 is None:
        raise OSError(errno.ENOSYS, "renameat2 not found in libc")
    renameat2.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    renameat2.restype = ctypes.c_int
    ret = renameat2(
        ctypes.c_int(-100),  # AT_FDCWD
        os.fsencode(temp_output),
        ctypes.c_int(-100),  # AT_FDCWD
        os.fsencode(output),
        ctypes.c_uint(1),  # RENAME_NOREPLACE
    )
    if ret != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def darwin_no_replace_rename(temp_output: Path, output: Path) -> None:
    import ctypes

    try:
        libc = ctypes.CDLL(None, use_errno=True)
    except OSError as exc:
        raise OSError(errno.ENOSYS, f"Could not load libc: {exc}") from exc
    renamex_np = getattr(libc, "renamex_np", None)
    if renamex_np is None:
        raise OSError(errno.ENOSYS, "renamex_np not found in libc")
    renamex_np.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    renamex_np.restype = ctypes.c_int
    ret = renamex_np(
        os.fsencode(temp_output),
        os.fsencode(output),
        ctypes.c_uint(4),  # RENAME_EXCL
    )
    if ret != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))


def no_replace_rename(temp_output: Path, output: Path) -> None:
    """Atomically rename temp_output to output without replacing an existing destination."""
    if sys.platform == "win32":
        os.rename(temp_output, output)
    elif sys.platform.startswith("linux"):
        linux_no_replace_rename(temp_output, output)
    elif sys.platform == "darwin":
        darwin_no_replace_rename(temp_output, output)
    else:
        raise OSError(errno.ENOSYS, f"No platform atomic no-replace rename for {sys.platform}")
