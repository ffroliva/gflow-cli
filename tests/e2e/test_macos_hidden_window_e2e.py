"""On macOS the off-screen generation window is hidden, and stays hidden.

macOS pulls ``--window-position=-30000,-30000`` back onto the display, and Chrome makes
itself the active app at launch and on every new page or ``bring_to_front``. Only a
real Chrome on a real macOS session can show that, or show that hiding the process
keeps the page rendering and typing. The launch goes through gflow's own
``_launch_own_context`` (its Chrome arguments, then the hide). $0: a throwaway profile,
no account, nothing signed in.
"""

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from gflow_cli.api.transports.ui_automation import _launch_own_context
from gflow_cli.auth.strategies import async_playwright
from gflow_cli.browser_manager import _chrome_pid_for_profile
from gflow_cli.config import reset_settings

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


async def _states(
    profile: Path, position: str, monkeypatch: pytest.MonkeyPatch
) -> tuple[bool, bool, int, str]:
    """Hidden after launch; hidden after a new page and bring_to_front; frames in 1 s;
    what typing into a focused input produced while in that state."""
    profile.mkdir()
    (profile / ".gflow_browser_strategy").write_text("chrome", encoding="utf-8")
    monkeypatch.setenv("GFLOW_CLI_BROWSER_WINDOW_POSITION", position)
    reset_settings()
    async with async_playwright() as pw:
        ctx = await _launch_own_context(pw, profile)
        try:
            pid = _chrome_pid_for_profile(profile)
            assert pid is not None
            await asyncio.sleep(1.0)
            after_launch = _hidden(pid)
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            extra = await ctx.new_page()
            await extra.close()
            await page.bring_to_front()
            await asyncio.sleep(1.0)
            after_new_page = _hidden(pid)
            await page.set_content("<input autofocus>")
            await page.focus("input")
            await page.keyboard.type("gflow")
            typed = await page.evaluate(
                "() => document.hasFocus() + ':' + document.querySelector('input').value"
            )
            return after_launch, after_new_page, await page.evaluate(_FRAMES_1S), typed
        finally:
            await ctx.close()
            reset_settings()


async def test_off_screen_window_stays_hidden_and_keeps_working(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    after_launch, after_new_page, frames, typed = await _states(
        tmp_path / "p", "-30000,-30000", monkeypatch
    )
    assert after_launch
    assert after_new_page
    assert frames > 30, frames  # hidden is not throttled: about 60 frames a second
    assert typed == "true:gflow"  # the composer's typing still lands while hidden


async def test_control_a_position_on_the_display_stays_visible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without this arm the test above would pass on a machine that hides every window."""
    after_launch, after_new_page, _, _ = await _states(tmp_path / "p", "0,0", monkeypatch)
    assert not after_launch
    assert not after_new_page
