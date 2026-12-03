"""Shared fixtures for the tests of ``scripts/``."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolated_git_config(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A developer's global hooks (core.hooksPath) would run on every commit and push (#1738)."""
    # Outside tmp_path: several tests assert their tmp_path holds only what they wrote.
    empty = tmp_path_factory.getbasetemp() / "empty.gitconfig"
    empty.touch()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
