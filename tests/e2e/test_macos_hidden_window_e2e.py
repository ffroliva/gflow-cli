"""On macOS the off-screen generation window is hidden, and stays hidden.

macOS pulls ``--window-position=-30000,-30000`` back onto the display, and Chrome makes
itself the active app at launch and on every new page or ``bring_to_front``. Only a
real Chrome on a real macOS session can show that, or show that hiding the process
keeps the page rendering. $0: a throwaway profile, no account, nothing signed in.
"""

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from gflow_cli.auth.strategies import async_playwright
from gflow_cli.browser_manager import (
    _chrome_pid_for_profile,
    hide_offscreen_window_on_macos,
    window_position_args,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.e2e_auth,
    pytest.mark.skipif(sys.platform != "darwin", reason="macOS window behaviour"),
]

_FRAMES_1S = """() => new Promise(r => { let f = 0; const l = () => { f++;
requestAnimationFrame(l) }; requestAnimationFrame(l); setTimeout(() => r(f), 1000) })"""


def _hidden(pid: int) -> bool:
    script = (
        "ObjC.import('AppKit');String($.NSRunningApplication"
        f".runningApplicationWithProcessIdentifier({pid}).hidden)"
    )
    out = subprocess.run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip() == "true"


async def _states(profile: Path, position: str) -> tuple[bool, bool, int]:
    """Hidden after launch, hidden after a new page and bring_to_front, frames in 1 s."""
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            str(profile),
            headless=False,
            channel="chrome",
            args=["--password-store=basic", *window_position_args(position)],
        )
        try:
            hide_offscreen_window_on_macos(profile, position)
            pid = _chrome_pid_for_profile(profile)
            assert pid is not None
            await asyncio.sleep(1.0)
            after_launch = _hidden(pid)
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            extra = await ctx.new_page()
            await extra.close()
            await page.bring_to_front()
            await asyncio.sleep(1.0)
            return after_launch, _hidden(pid), await page.evaluate(_FRAMES_1S)
        finally:
            await ctx.close()


async def test_off_screen_window_stays_hidden_and_keeps_rendering(tmp_path: Path) -> None:
    after_launch, after_new_page, frames = await _states(tmp_path / "p", "-30000,-30000")
    assert after_launch
    assert after_new_page
    assert frames > 30, frames  # hidden is not throttled: about 60 frames a second


async def test_control_a_position_on_the_display_stays_visible(tmp_path: Path) -> None:
    """Without this arm the test above would pass on a machine that hides every window."""
    after_launch, after_new_page, _ = await _states(tmp_path / "p", "0,0")
    assert not after_launch
    assert not after_new_page
