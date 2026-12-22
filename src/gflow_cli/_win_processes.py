"""Native Windows glue: list the running processes and their image paths (#2208).

Kept apart from :mod:`gflow_cli.update_check` because it is only reachable on Windows
and the standard library has no process listing; the project adds no dependency for it.
"""

from __future__ import annotations

import functools
import sys
from pathlib import Path
from typing import Any, cast

_TH32CS_SNAPPROCESS = 0x2
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


@functools.cache
def _entry_type() -> Any:
    """The ``PROCESSENTRY32W`` structure."""
    import ctypes
    from ctypes import wintypes

    class _ProcessEntry(ctypes.Structure):
        _fields_ = (  # noqa: RUF012
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        )

    return _ProcessEntry


@functools.cache
def _kernel32() -> Any:
    """``kernel32`` with the argument types of the calls below set once."""
    if sys.platform != "win32":  # narrows the Windows-only ctypes API; callers checked already
        raise OSError("kernel32 is only on Windows")
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    entry = cast("Any", ctypes.POINTER(_entry_type()))
    kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, entry)
    kernel32.Process32NextW.argtypes = (wintypes.HANDLE, entry)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    )
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    return kernel32


def snapshot() -> list[tuple[int, int, str]]:
    """``(pid, parent pid, executable file name)`` of every process; empty off Windows.

    Raises :class:`OSError` when Windows does not give the list."""
    if sys.platform != "win32":  # also narrows the Windows-only ctypes API for type checkers
        return []
    import ctypes
    from ctypes import wintypes

    kernel32 = _kernel32()
    handle = kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if handle is None or handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    found: list[tuple[int, int, str]] = []
    try:
        entry: Any = _entry_type()()
        entry.dwSize = ctypes.sizeof(entry)
        if not kernel32.Process32FirstW(handle, ctypes.byref(entry)):
            raise ctypes.WinError(ctypes.get_last_error())
        while True:
            found.append((entry.th32ProcessID, entry.th32ParentProcessID, entry.szExeFile))
            if not kernel32.Process32NextW(handle, ctypes.byref(entry)):
                return found
    finally:
        kernel32.CloseHandle(handle)


def image_path(pid: int) -> Path | None:
    """The executable a process runs, or None when it cannot be opened (elevated, not ours)."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        return Path(buffer.value)
    finally:
        kernel32.CloseHandle(handle)
