"""#1695: an off-screen generation launch opens no Translate bubble on the desktop.

When Chrome's language differs from the page (a Chinese Windows reading Flow in
English), Chrome offers to translate in a detached bubble window; with the generation
window off-screen, Windows draws that bubble at (0, 0) over the user's desktop. Only a
real Chrome shows it. The test forces a zh-CN Chrome UI in a throwaway profile, lets the
standalone ``UiAutomationTransport`` launch load Flow's English page, and lists the
on-screen windows of this process's Chrome. The control arm removes the fix, so a
Chrome or page that would never offer translation cannot make the test pass.
$0: no account, nothing signed in, one Flow page load per arm.
"""

from __future__ import annotations

import asyncio
import ctypes
import json
import os
import sys
from pathlib import Path

import pytest

from gflow_cli.browser_manager import is_playwright_chrome_channel_available
from gflow_cli.config import reset_settings

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.e2e_auth,
    pytest.mark.skipif(
        sys.platform != "win32", reason="the bubble placement is a Windows behaviour"
    ),
]


def _chrome_pids() -> set[int]:
    """This process's descendants (the Playwright driver and its Chrome)."""
    from ctypes import wintypes as wt

    class Entry(ctypes.Structure):
        _fields_ = [  # noqa: RUF012 - ctypes layout
            ("dwSize", wt.DWORD),
            ("cntUsage", wt.DWORD),
            ("th32ProcessID", wt.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wt.DWORD),
            ("cntThreads", wt.DWORD),
            ("th32ParentProcessID", wt.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wt.DWORD),
            ("szExeFile", wt.WCHAR * 260),
        ]

    k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)
    entry = Entry()
    entry.dwSize = ctypes.sizeof(entry)
    parent: dict[int, int] = {}
    ok = k32.Process32FirstW(snap, ctypes.byref(entry))
    while ok:
        parent[entry.th32ProcessID] = entry.th32ParentProcessID
        ok = k32.Process32NextW(snap, ctypes.byref(entry))
    k32.CloseHandle(snap)
    found = {os.getpid()}
    grew = True
    while grew:
        before = len(found)
        found |= {pid for pid, ppid in parent.items() if ppid in found}
        grew = len(found) > before
    return found - {os.getpid()}


def _on_screen_windows(pids: set[int]) -> list[str]:
    """Titles of visible top-level windows of ``pids`` that sit on a monitor."""
    from ctypes import wintypes as wt

    u32 = ctypes.windll.user32  # type: ignore[attr-defined]
    titles: list[str] = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)  # type: ignore[attr-defined]
    def _visit(hwnd: int, _: int) -> bool:
        pid = wt.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        rect = wt.RECT()
        if (
            pid.value in pids
            and u32.IsWindowVisible(hwnd)
            and u32.GetWindowRect(hwnd, ctypes.byref(rect))
        ):
            if rect.left > -10000 and rect.top > -10000:
                buf = ctypes.create_unicode_buffer(256)
                u32.GetWindowTextW(hwnd, buf, 256)
                titles.append(buf.value)
        return True

    u32.EnumWindows(_visit, 0)
    return titles


async def _bubbles_after_launch(home: Path) -> list[str]:
    from gflow_cli.api.transports.ui_automation import UiAutomationTransport

    profile = home / "profiles" / "translate"
    profile.mkdir(parents=True)
    (profile / ".gflow_browser_strategy").write_text("chrome", encoding="utf-8")
    (profile / "Local State").write_text(json.dumps({"intl": {"app_locale": "zh-CN"}}), "utf-8")
    transport = UiAutomationTransport()
    await transport.setup(profile)  # standalone: the transport owns the launch
    try:
        page = transport._page  # noqa: SLF001 - the e2e checks what loaded
        # setup() swallows a failed goto; no Flow page would make "no bubble" vacuous.
        assert page is not None and ".google" in page.url, page.url if page else None
        seen: list[str] = []
        for _ in range(10):  # the offer follows page-language detection
            await asyncio.sleep(1)
            seen = _on_screen_windows(_chrome_pids())
            if seen:
                break
        return seen
    finally:
        await transport.teardown()


@pytest.fixture
def _off_screen_chrome(monkeypatch: pytest.MonkeyPatch) -> Path:
    if not is_playwright_chrome_channel_available():
        pytest.skip("needs Google Chrome at Playwright's channel path")
    # Explicit, not the default: a .env placing the window on screen would read as a bubble.
    monkeypatch.setenv("GFLOW_CLI_BROWSER_WINDOW_POSITION", "-30000,-30000")
    reset_settings()
    return Path(os.environ["GFLOW_CLI_HOME"])


@pytest.mark.asyncio
async def test_generation_launch_opens_no_translate_bubble(_off_screen_chrome: Path) -> None:
    assert await _bubbles_after_launch(_off_screen_chrome) == []


@pytest.mark.asyncio
async def test_control_without_the_pref_the_bubble_opens(
    _off_screen_chrome: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without this arm the test above would pass on a page Chrome never offers to translate."""
    monkeypatch.setattr("gflow_cli.browser_manager.disable_translate_offer", lambda _p: None)

    assert await _bubbles_after_launch(_off_screen_chrome) != []
