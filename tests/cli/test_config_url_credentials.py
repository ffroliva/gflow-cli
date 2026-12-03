# SPDX-License-Identifier: MIT
"""#1735: a password in a URL-valued key never reaches any output of gflow.

The invariant is checked with a marker on each side of a separator inside the password, so a
rule that stops at the separator still fails the test.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from gflow_cli.cli import main
from gflow_cli.config import reset_settings
from gflow_cli.services import config_store
from gflow_cli.services.config_keys import is_gflow_key, lookup

LEFT, RIGHT = "LEFTSEC", "RIGHTSEC"
SEPARATORS = ["@", "/", "#", "?", "\\", " ", "'", '"', ":"]
SHAPES = {
    "scheme": "https://bob:{pw}@api.example.com/v1",
    "scheme-relative": "//bob:{pw}@api.example.com/v1",
    "no-scheme": "bob:{pw}@api.example.com/v1",
    "token-only": "{pw}@api.example.com/v1",
    "leading-space": "  https://bob:{pw}@api.example.com/v1",
    "storage": "s3://bob:{pw}@bucket/prefix",
}
CHANNELS = [
    ("config", "get", "{key}"),
    ("config", "get", "{key}", "--json"),
    ("config", "get", "{key}", "--show-origin"),
    ("config", "list"),
    ("config", "list", "--json", "--show-origin"),  # the gflow://config document
    ("docs",),  # the start-up error when the value is refused
    ("capabilities", "--json"),  # the start-up error as Problem Details
]


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in list(os.environ):
        if is_gflow_key(name):
            monkeypatch.delenv(name)
    home, work = tmp_path / "home", tmp_path / "work"
    home.mkdir()
    work.mkdir()
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_UPDATE_CHECK", "0")
    monkeypatch.chdir(work)
    reset_settings()
    yield
    reset_settings()


def _run(*args: str) -> Result:
    return CliRunner().invoke(main, list(args))


def _leaks(result: Result) -> list[str]:
    out = result.stdout + result.stderr
    return [m for m in (LEFT, RIGHT) if m in out]


@pytest.mark.parametrize("channel", CHANNELS, ids=" ".join)
@pytest.mark.parametrize("sep", SEPARATORS)
@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_no_part_of_a_url_password_reaches_any_output(
    monkeypatch: pytest.MonkeyPatch, shape: str, sep: str, channel: tuple[str, ...]
) -> None:
    """One CLI invocation per case, so every channel is its own test."""
    key = "GFLOW_CLI_STORAGE_URI" if shape == "storage" else "GFLOW_CLI_LLM_BASE_URL"
    monkeypatch.setenv(key, SHAPES[shape].format(pw=f"{LEFT}{sep}{RIGHT}"))

    result = _run(*(a.format(key=key) for a in channel))

    assert _leaks(result) == [], " ".join(channel)


def test_set_of_a_credentialed_storage_uri_echoes_no_password() -> None:
    """The validator accepts ``s3://user:password@bucket``; nothing it prints may repeat it."""
    result = _run("config", "set", "GFLOW_CLI_STORAGE_URI", f"s3://bob:{LEFT}@{RIGHT}@bucket")

    assert _leaks(result) == []
    assert _leaks(_run("config", "get", "GFLOW_CLI_STORAGE_URI")) == []


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("GFLOW_CLI_LLM_MODEL", "vendor:model@v2"),
        ("GFLOW_CLI_OUTPUT_DIR", "C:\\out\\me:x@corp\\clips"),
    ],
)
def test_a_key_that_holds_no_url_prints_as_stored(
    monkeypatch: pytest.MonkeyPatch, key: str, value: str
) -> None:
    monkeypatch.setenv(key, value)

    result = _run("config", "get", key)

    assert (result.exit_code, result.stdout) == (0, f"{value}\n")


def test_a_validator_message_for_a_secret_never_shows_a_part_of_it() -> None:
    """A message quoting the secret, even rewritten, falls back to a generic reason."""
    spec = lookup("GFLOW_CLI_LLM_API_KEY")
    assert spec is not None
    raw = f"ab:{LEFT}@xyz{RIGHT}"

    reason = config_store._reason(spec, raw, f"bad {raw}")  # pyright: ignore[reportPrivateUsage]

    assert reason == "invalid value"
