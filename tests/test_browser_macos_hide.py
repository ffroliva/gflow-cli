"""On macOS the off-screen generation window is hidden instead (#923 follow-up).

macOS clamps ``--window-position=-30000,-30000`` back onto the display and Chrome
activates itself at launch, so ``hide_offscreen_window_on_macos`` starts a helper that
keeps that one Chrome process hidden. These tests pin the Python side: when it starts
the helper, with which arguments, and that it never aborts a launch.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from gflow_cli import browser_manager
from gflow_cli.browser_manager import (
    _chrome_pid_for_profile,
    hide_offscreen_window_on_macos,
)

_PROFILE = Path("/Users/someone/.gflow/profiles/my profile")


def _ps_listing(*lines: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout="\n".join(lines) + "\n")


@pytest.fixture
def popen_calls(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_popen(argv: list[str], **_: Any) -> None:
        calls.append(argv)

    monkeypatch.setattr(browser_manager.subprocess, "Popen", fake_popen)
    return calls


@pytest.fixture
def on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser_manager.sys, "platform", "darwin")


def _with_pid(monkeypatch: pytest.MonkeyPatch, pid: int | None) -> None:
    monkeypatch.setattr(browser_manager, "_chrome_pid_for_profile", lambda _p: pid)


@pytest.mark.usefixtures("on_macos")
def test_offscreen_position_starts_the_helper_for_that_process(
    monkeypatch: pytest.MonkeyPatch, popen_calls: list[list[str]]
) -> None:
    _with_pid(monkeypatch, 4242)
    hide_offscreen_window_on_macos(_PROFILE, "-30000,-30000")
    assert len(popen_calls) == 1
    argv = popen_calls[0]
    assert argv[:4] == ["/usr/bin/osascript", "-l", "JavaScript", "-e"]
    assert argv[5:] == ["4242", "-30000", "-30000"]


@pytest.mark.usefixtures("on_macos")
def test_empty_position_keeps_chromes_own_placement(
    monkeypatch: pytest.MonkeyPatch, popen_calls: list[list[str]]
) -> None:
    _with_pid(monkeypatch, 4242)
    hide_offscreen_window_on_macos(_PROFILE, "")
    assert popen_calls == []


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_other_platforms_rely_on_the_window_position(
    monkeypatch: pytest.MonkeyPatch, popen_calls: list[list[str]], platform: str
) -> None:
    monkeypatch.setattr(browser_manager.sys, "platform", platform)
    _with_pid(monkeypatch, 4242)
    hide_offscreen_window_on_macos(_PROFILE, "-30000,-30000")
    assert popen_calls == []


@pytest.mark.usefixtures("on_macos")
def test_no_browser_process_found_skips_without_raising(
    monkeypatch: pytest.MonkeyPatch, popen_calls: list[list[str]]
) -> None:
    _with_pid(monkeypatch, None)
    hide_offscreen_window_on_macos(_PROFILE, "-30000,-30000")
    assert popen_calls == []


@pytest.mark.usefixtures("on_macos")
def test_a_failing_helper_never_aborts_the_launch(monkeypatch: pytest.MonkeyPatch) -> None:
    _with_pid(monkeypatch, 4242)

    def boom(*_a: Any, **_k: Any) -> None:
        raise FileNotFoundError("osascript")

    monkeypatch.setattr(browser_manager.subprocess, "Popen", boom)
    hide_offscreen_window_on_macos(_PROFILE, "-30000,-30000")  # no raise


def test_pid_is_the_browser_process_of_exactly_that_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = os.path.abspath(_PROFILE)
    listing = _ps_listing(
        f" 100 /Applications/Google Chrome.app/x --type=renderer --user-data-dir={profile}",
        f" 200 /Applications/Google Chrome.app/x --user-data-dir={profile}-other about:blank",
        f" 300 /Applications/Google Chrome.app/x --user-data-dir={profile} about:blank",
        " 400 /Applications/Google Chrome.app/x",
    )
    monkeypatch.setattr(browser_manager.subprocess, "run", lambda *_a, **_k: listing)
    assert _chrome_pid_for_profile(_PROFILE) == 300


def test_pid_flag_at_end_of_command_line(monkeypatch: pytest.MonkeyPatch) -> None:
    listing = _ps_listing(
        f"300 /Applications/Google Chrome.app/x --user-data-dir={os.path.abspath(_PROFILE)}"
    )
    monkeypatch.setattr(browser_manager.subprocess, "run", lambda *_a, **_k: listing)
    assert _chrome_pid_for_profile(_PROFILE) == 300


def test_no_matching_process_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    listing = _ps_listing(" 400 /Applications/Google Chrome.app/x")
    monkeypatch.setattr(browser_manager.subprocess, "run", lambda *_a, **_k: listing)
    assert _chrome_pid_for_profile(_PROFILE) is None


def test_every_off_screen_launch_site_hides_on_macos() -> None:
    """The launch sites that place the window off-screen are the ones to hide on macOS."""
    import gflow_cli

    src = Path(gflow_cli.__file__).parent
    sites = [
        py.relative_to(src).as_posix()
        for py in src.rglob("*.py")
        if "window_position_args(" in py.read_text(encoding="utf-8")
        and py.name != "browser_manager.py"
    ]
    missing = [
        s for s in sites if "hide_offscreen_window_on_macos(" not in (src / s).read_text("utf-8")
    ]
    assert sites
    assert not missing, f"off-screen launch sites that do not hide on macOS: {missing}"


class _FakeChromium:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def launch_persistent_context(self, *args: Any, **kwargs: Any) -> str:
        self.calls.append(kwargs)
        return "context"


class _FakePlaywright:
    def __init__(self) -> None:
        self.chromium = _FakeChromium()


@pytest.fixture
def hide_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Path, str]]:
    calls: list[tuple[Path, str]] = []

    def record(profile_dir: Path, position: str) -> None:
        calls.append((profile_dir, position))

    import gflow_cli.api.client as client_module

    monkeypatch.setattr(client_module, "hide_offscreen_window_on_macos", record)
    monkeypatch.setattr(browser_manager, "hide_offscreen_window_on_macos", record)
    return calls


@pytest.mark.parametrize(("headless", "hidden"), [(False, True), (True, False)])
async def test_client_hides_only_a_headed_launch(
    tmp_path: Path, hide_calls: list[tuple[Path, str]], headless: bool, hidden: bool
) -> None:
    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.config import Settings

    client = FlowApiClient(profile_dir=tmp_path, settings=Settings(browser_window_position="-5,-5"))
    client._pw = _FakePlaywright()  # type: ignore[assignment]  # noqa: SLF001
    assert await client._launch_persistent_context({"headless": headless}) == "context"  # noqa: SLF001
    assert hide_calls == ([(tmp_path, "-5,-5")] if hidden else [])


async def test_ui_automation_launch_hides_with_the_configured_position(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hide_calls: list[tuple[Path, str]]
) -> None:
    from gflow_cli.api.transports.ui_automation import _launch_own_context
    from gflow_cli.config import get_settings

    monkeypatch.setattr(browser_manager, "channel_for_profile", lambda _p: "chrome")
    monkeypatch.setattr(
        browser_manager, "ensure_profile_engine_compatible", lambda *_a, **_kw: None
    )
    monkeypatch.setattr(browser_manager, "disable_translate_offer", lambda _p: None)
    pw = _FakePlaywright()
    assert await _launch_own_context(pw, tmp_path) == "context"
    assert pw.chromium.calls[0]["headless"] is False
    assert hide_calls == [(tmp_path, get_settings().browser_window_position)]


async def test_ui_automation_keeps_the_event_loop_running_during_version_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.api.transports.ui_automation import _launch_own_context

    entered = threading.Event()
    release = threading.Event()

    def slow_guard(*_args: Any, **_kwargs: Any) -> None:
        entered.set()
        release.wait(timeout=2)

    monkeypatch.setattr(browser_manager, "channel_for_profile", lambda _p: None)
    monkeypatch.setattr(browser_manager, "ensure_profile_engine_compatible", slow_guard)
    monkeypatch.setattr(browser_manager, "disable_translate_offer", lambda _p: None)
    task = asyncio.create_task(_launch_own_context(_FakePlaywright(), tmp_path))
    try:
        await asyncio.sleep(0.01)
        assert entered.is_set()
        assert not task.done()
    finally:
        release.set()
    assert await task == "context"


def test_relative_profile_dir_matches_the_absolute_path_playwright_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    listing = _ps_listing(
        f"300 /Applications/Google Chrome.app/x --user-data-dir={os.path.abspath(Path('p'))}"
    )
    monkeypatch.setattr(browser_manager.subprocess, "run", lambda *_a, **_k: listing)
    assert _chrome_pid_for_profile(Path("p")) == 300
