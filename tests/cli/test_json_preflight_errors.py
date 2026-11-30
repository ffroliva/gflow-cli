"""#1589: under --json, failures before the command handler print one JSON error object."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from gflow_cli import profile_store

_MEDIA_ID = "3a56bb5e-92a2-44f4-9992-3c6a9bf0cd14"
_PROJECT_ID = "ffb768fb-cf2d-48b7-a135-92978667c37d"


def _run(args: list[str]):
    from gflow_cli.cli import main

    return CliRunner().invoke(main, args, catch_exceptions=False)


def _error(stdout: str) -> dict[str, object]:
    payload = json.loads(stdout)
    assert payload["status"] == "fail"
    return payload["error"]


def test_no_profile_under_json_is_a_json_error() -> None:
    with patch.object(
        profile_store, "resolve_profile", side_effect=profile_store.NoProfilesError("no profiles")
    ):
        result = _run(["video", "upscale", _MEDIA_ID, "--project", _PROJECT_ID, "--json"])
    assert result.exit_code == 2
    error = _error(result.stdout)
    assert error["exit_code"] == 2
    assert error["class"] == "NoProfilesError"
    assert error["type"] == "https://gflow-cli.dev/errors/no-profile"
    assert (error["charged"], error["next_action"]) == ("no", "reauth")
    assert "no profiles" in str(error["detail"])


def test_missing_session_under_json_is_a_json_error(tmp_path: Path) -> None:
    with patch("gflow_cli._cli_helpers.auth_mod.profile_dir", return_value=tmp_path / "absent"):
        result = _run(
            [
                "video",
                "upscale",
                _MEDIA_ID,
                "--project",
                _PROJECT_ID,
                "--profile",
                "ghost",
                "-o",
                "json",
            ]
        )
    assert result.exit_code == 2
    error = _error(result.stdout)
    assert error["type"] == "https://gflow-cli.dev/errors/no-profile"
    assert (error["class"], error["title"]) == (
        "ProfileDirectoryNotFound",
        "Profile Directory Not Found",
    )
    assert (error["charged"], error["next_action"]) == ("no", "reauth")
    assert "ghost" in str(error["detail"])


def test_usage_error_in_the_command_body_under_json_is_a_json_error() -> None:
    result = _run(["video", "upscale", "not-a-uuid", "--json"])
    assert result.exit_code == 2
    error = _error(result.stdout)
    assert error["class"] == "BadParameter"
    assert error["type"] == "https://gflow-cli.dev/errors/bad-parameter"
    assert (error["charged"], error["next_action"]) == ("no", "fix_input")
    assert "MEDIA_ID" in str(error["detail"])


def test_missing_session_in_text_mode_is_unchanged(tmp_path: Path) -> None:
    with patch("gflow_cli._cli_helpers.auth_mod.profile_dir", return_value=tmp_path / "absent"):
        result = _run(
            ["video", "upscale", _MEDIA_ID, "--project", _PROJECT_ID, "--profile", "ghost"]
        )
    assert result.exit_code == 2
    assert "No session for profile 'ghost'" in result.output
    assert not result.stdout.lstrip().startswith("{")


def test_no_default_profile_under_json_names_the_available_profiles() -> None:
    with patch.object(
        profile_store,
        "resolve_profile",
        side_effect=profile_store.NoDefaultProfileError(["alpha", "beta"]),
    ):
        result = _run(["video", "upscale", _MEDIA_ID, "--project", _PROJECT_ID, "--json"])
    assert result.exit_code == 2
    error = _error(result.stdout)
    assert error["type"] == "https://gflow-cli.dev/errors/no-default-profile"
    assert (error["charged"], error["next_action"]) == ("no", "fix_input")
    assert error["available_profiles"] == ["alpha", "beta"]


@pytest.mark.parametrize("fmt", [["--json"], ["-o", "json"], ["-o", "JSON"]])
def test_gen_routing_error_under_json_is_a_json_error(fmt: list[str]) -> None:
    """The bridge verbs copy the mode verbs' raw --json / -o options (the bridge passes the
    -o value through unnormalized); their own routing errors must still print JSON."""
    result = _run(["video", "gen", "a prompt", "--initial-frame", "a.png", "--ref", "b.png", *fmt])
    assert result.exit_code == 2
    error = _error(result.stdout)
    assert error["type"] == "https://gflow-cli.dev/errors/bad-parameter"
    assert error["class"] == "UsageError"
