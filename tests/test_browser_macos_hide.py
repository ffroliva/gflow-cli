"""On macOS the off-screen generation window is hidden instead (#923 follow-up).

macOS clamps ``--window-position=-30000,-30000`` back onto the display and Chrome
activates itself at launch, so ``hide_offscreen_window_on_macos`` starts a helper that
keeps that one Chrome process hidden. These tests pin the Python side: when it starts
the helper, with which arguments, and that it never aborts a launch.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from gflow_cli import browser_manager
from gflow_cli.browser_manager import _chrome_pid_for_profile, hide_offscreen_window_on_macos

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


def test_other_platforms_rely_on_the_window_position(
    monkeypatch: pytest.MonkeyPatch, popen_calls: list[list[str]]
) -> None:
    monkeypatch.setattr(browser_manager.sys, "platform", "win32")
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
    listing = _ps_listing(
        f" 100 /Applications/Google Chrome.app/x --type=renderer --user-data-dir={_PROFILE}",
        f" 200 /Applications/Google Chrome.app/x --user-data-dir={_PROFILE}-other about:blank",
        f" 300 /Applications/Google Chrome.app/x --user-data-dir={_PROFILE} about:blank",
        " 400 /Applications/Google Chrome.app/x",
    )
    monkeypatch.setattr(browser_manager.subprocess, "run", lambda *_a, **_k: listing)
    assert _chrome_pid_for_profile(_PROFILE) == 300


def test_pid_flag_at_end_of_command_line(monkeypatch: pytest.MonkeyPatch) -> None:
    listing = _ps_listing(f"300 /Applications/Google Chrome.app/x --user-data-dir={_PROFILE}")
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
