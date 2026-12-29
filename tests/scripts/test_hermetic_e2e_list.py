"""Every e2e file that needs no account runs in CI, or says here why it does not.

``-m e2e`` is excluded from the default run, and the workflows name each file they run, so a
file none of them names is a regression test nobody runs.
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_NEEDS_A_PROFILE = re.compile(r"e2e_profile|E2E_PROFILE|e2e_env\b")

# The file name -> why CI cannot run it.
_NOT_IN_CI = {
    "test_audio_generate_e2e.py": "spends ElevenLabs credits",
    "test_audio_narrate_bdd.py": "calls a public text-to-speech service",
    "test_elevenlabs_tts_e2e.py": "spends ElevenLabs credits",
    "test_flow_music_audio_e2e.py": "needs a Flow Music account",
    "test_gemini_image_e2e.py": "bills a Gemini key",
    "test_login_window_position_e2e.py": "needs a window manager; xvfb has none",
    "test_macos_hidden_window_e2e.py": "macOS only",
    "test_openverse_audio_e2e.py": "calls the public Openverse API",
    "test_telemetry_upload_e2e.py": "uploads to the live telemetry endpoint",
    "test_translate_bubble_e2e.py": "Windows only",
    "test_update_installer_e2e.py": "installs through four installers; run it before a release",
    "test_video_captions_e2e.py": "needs a CJK font and a local Whisper server for full coverage",
}


def _account_free_files() -> set[str]:
    return {
        path.name
        for path in (_ROOT / "tests" / "e2e").glob("test_*.py")
        if not _NEEDS_A_PROFILE.search(path.read_text(encoding="utf-8"))
    }


def _files_ci_runs() -> set[str]:
    # A `paths:` filter names a file without running it, as a quoted list item.
    commands = [
        line
        for path in (_ROOT / ".github" / "workflows").glob("*.yml")
        for line in path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith(("#", '- "', "- '"))
    ]
    return set(re.findall(r"tests/e2e/(test_\w+\.py)", "\n".join(commands)))


def test_every_account_free_e2e_file_runs_in_ci_or_has_a_reason() -> None:
    missing = _account_free_files() - _files_ci_runs() - set(_NOT_IN_CI)
    assert not missing, f"add to the hermetic list in ci.yml, or to _NOT_IN_CI: {sorted(missing)}"


def test_the_exemptions_are_current() -> None:
    names = {path.name for path in (_ROOT / "tests" / "e2e").glob("test_*.py")}
    assert set(_NOT_IN_CI) <= names, "an exempt file no longer exists"
    assert not set(_NOT_IN_CI) & _files_ci_runs(), "an exempt file runs in CI"
