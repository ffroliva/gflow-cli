"""Native Windows glue: create a file with an owner-only DACL in one call (#1559).

Kept apart from :mod:`gflow_cli.winsec` because it is only reachable on Windows;
:func:`gflow_cli.winsec.create_owner_only_file` is the public entry point.
"""

from __future__ import annotations

import os
import sys


def create(path: str, sid: str) -> os.stat_result | None:
    """Create an empty *path* whose protected DACL grants only *sid* full control.

    Return the created file's metadata from its original handle, if available.
    Raises :class:`FileExistsError` when the name exists, a symlink included (never
    followed), and :class:`OSError` on any other creation failure.
    """
    if sys.platform != "win32":  # also narrows the Windows-only ctypes API for type checkers
        raise OSError("owner-only create is Windows only")
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class _SecurityAttributes(ctypes.Structure):
        _fields_ = (  # noqa: RUF012
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", wintypes.BOOL),
        )

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    kernel32.LocalFree.argtypes = (ctypes.c_void_p,)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)  # a handle past 2**31 needs the type
    kernel32.CloseHandle.restype = wintypes.BOOL
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
    )
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
    descriptor = ctypes.c_void_p()
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        f"D:P(A;;FA;;;{sid})", 1, ctypes.byref(descriptor), None
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
        handle = kernel32.CreateFileW(
            path,
            0x40000000 | 0x80,  # GENERIC_WRITE | FILE_READ_ATTRIBUTES
            0,  # no sharing while the handle is open
            ctypes.byref(attributes),
            1,  # CREATE_NEW: fail on any existing name
            0x80 | 0x00200000,  # FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT
            None,
        )
        if handle is None or handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        fd = -1
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
            return os.fstat(fd)
        except OSError:
            return None
        finally:
            if fd != -1:
                os.close(fd)  # The descriptor owns the native handle.
            else:
                kernel32.CloseHandle(handle)
    finally:
        kernel32.LocalFree(descriptor)
