"""An image or media ID where the PROMPT belongs must stop before anything is sent."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from gflow_cli.cli import main

MEDIA_ID = "550e8400-e29b-41d4-a716-446655440000"
# A profile that does not exist: a command that accepts its arguments stops there.
NO_PROFILE = "no-such-profile-prompt-guard"


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]) -> str:
    monkeypatch.chdir(tmp_path)
    for name in ("hero.png", "ref.png"):
        (tmp_path / name).write_bytes(b"\x89PNG\r\n\x1a\n")
    result = CliRunner().invoke(main, [*args, "--profile", NO_PROFILE])
    assert result.exit_code == 2, result.output
    return result.output


@pytest.mark.parametrize(
    "args",
    [
        ["video", "t2v", "hero.png"],
        ["video", "t2v", MEDIA_ID],
        ["video", "r2v", "--ref", "ref.png", "hero.png"],
        ["image", "t2i", "hero.png"],
        ["image", "t2i", "a red kite", "hero.png"],
        ["image", "i2i", "--ref", "ref.png", "hero.png"],
        ["video", "generate", MEDIA_ID],
        ["image", "generate", MEDIA_ID],
    ],
    ids=lambda args: " ".join(args),
)
def test_an_image_in_the_prompt_position_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    assert "PROMPT is missing" in _run(tmp_path, monkeypatch, args)


@pytest.mark.parametrize(
    "args",
    [
        ["video", "t2v", "a slow pan over hero.png"],
        ["video", "r2v", "--ref", "ref.png", "missing.png"],
        ["image", "t2i", "a red kite", "a blue one"],
        ["image", "i2i", "--ref", "ref.png", "make it blue"],
    ],
    ids=lambda args: " ".join(args),
)
def test_an_ordinary_prompt_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    output = _run(tmp_path, monkeypatch, args)
    assert "PROMPT is missing" not in output
    assert NO_PROFILE in output


@pytest.mark.parametrize(
    "args",
    [
        ["video", "t2v", "hero.png", "--json"],
        ["image", "t2i", "hero.png", "-o", "json"],
        ["video", "generate", MEDIA_ID, "--json"],
    ],
    ids=lambda args: " ".join(args),
)
def test_the_refusal_is_a_json_error_under_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    error = json.loads(_run(tmp_path, monkeypatch, args))["error"]
    assert "PROMPT is missing" in error["detail"]
