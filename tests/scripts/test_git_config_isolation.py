"""The ``_isolated_git_config`` fixture in this directory's conftest (#1738)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest


def test_git_ignores_the_developers_global_and_system_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A home with its own hooks, so this fails without the fixture even where CI has no config.
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[core]\n\thooksPath = /sentinel-hooks\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    out = subprocess.run(
        ["git", "config", "--list", "--show-scope"],
        capture_output=True,
        text=True,
        check=True,
        cwd=tmp_path,
    )
    scopes = {line.split("\t", 1)[0] for line in out.stdout.splitlines()}
    assert not scopes & {"global", "system"}, out.stdout
    assert "sentinel-hooks" not in out.stdout
