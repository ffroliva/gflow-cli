"""``gflow voice tts`` and the deprecated ``gflow audio narrate`` name."""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import patch

import click
import pytest
from click.testing import CliRunner

from gflow_cli._cli_helpers import cli_leaves
from gflow_cli.cli import main
from gflow_cli.services.audio_narration import NarrationResult

NOTICE = "Warning: 'gflow audio narrate' is deprecated; use 'gflow voice tts'."
NAMES = [["voice", "tts"], ["audio", "narrate"]]
_ERROR_LINE = re.compile(r"^Error: .*$", re.MULTILINE)


@pytest.fixture(autouse=True)
def _no_update_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GFLOW_CLI_UPDATE_CHECK", "0")


def _result(tmp_path: Path) -> NarrationResult:
    return NarrationResult(tmp_path / "voice.mp3", "edge", "audio/mpeg")


def test_tts_writes_the_file(tmp_path: Path) -> None:
    with patch("gflow_cli.cli_audio.narrate", return_value=_result(tmp_path)) as handler:
        response = CliRunner().invoke(
            main, ["voice", "tts", "hi", "--out-file", str(tmp_path / "voice.mp3")]
        )
    assert response.exit_code == 0, response.output
    assert handler.call_args.kwargs["text"] == "hi"
    assert handler.call_args.kwargs["provider"] == "edge"


def test_tts_and_narrate_print_the_same_success_line(tmp_path: Path) -> None:
    outputs = []
    for name in NAMES:
        with patch("gflow_cli.cli_audio.narrate", return_value=_result(tmp_path)):
            response = CliRunner().invoke(
                main, [*name, "hi", "--out-file", str(tmp_path / "voice.mp3")]
            )
        assert response.exit_code == 0, response.output
        outputs.append(response.stdout)
    assert outputs[0] == outputs[1]
    assert "Narration saved to" in outputs[0]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("case", ["both", "neither"])
def test_usage_errors_match_between_names(name: list[str], case: str, tmp_path: Path) -> None:
    args = [*name, "--out-file", str(tmp_path / "v.mp3")]
    if case == "both":
        args = [*name, "hello", "--text-file", "script.txt", "--out-file", str(tmp_path / "v.mp3")]
    response = CliRunner().invoke(main, args)
    assert response.exit_code == 2
    errors = _ERROR_LINE.findall(response.stderr)
    expected = (
        "Error: TEXT and --text-file are mutually exclusive."
        if case == "both"
        else "Error: Provide TEXT or --text-file."
    )
    assert errors == [expected]


def test_bare_voice_matches_bare_audio() -> None:
    voice = CliRunner().invoke(main, ["voice"])
    audio = CliRunner().invoke(main, ["audio"])
    assert voice.exit_code == audio.exit_code
    assert "tts" in voice.output


def test_narrate_prints_the_notice_on_stderr_only(tmp_path: Path) -> None:
    with patch("gflow_cli.cli_audio.narrate", return_value=_result(tmp_path)):
        response = CliRunner().invoke(
            main, ["audio", "narrate", "hi", "--out-file", str(tmp_path / "voice.mp3")]
        )
    assert response.exit_code == 0, response.output
    assert response.stderr.count(NOTICE) == 1
    assert NOTICE not in response.stdout


def test_narrate_json_stdout_stays_parseable(tmp_path: Path) -> None:
    with patch("gflow_cli.cli_audio.narrate", return_value=_result(tmp_path)):
        response = CliRunner().invoke(
            main, ["audio", "narrate", "hi", "--out-file", str(tmp_path / "v.mp3"), "--json"]
        )
    assert response.exit_code == 0, response.output
    assert json.loads(response.stdout)["status"] == "ok"
    assert response.stderr.count(NOTICE) == 1


def test_tts_prints_no_notice(tmp_path: Path) -> None:
    with patch("gflow_cli.cli_audio.narrate", return_value=_result(tmp_path)):
        response = CliRunner().invoke(
            main, ["voice", "tts", "hi", "--out-file", str(tmp_path / "voice.mp3")]
        )
    assert response.exit_code == 0, response.output
    assert "deprecated" not in response.stderr.lower()
    assert NOTICE not in response.stdout


@pytest.mark.parametrize(
    "args",
    [
        ["audio", "narrate", "--help"],
        ["audio", "narrate", "--help", "--json"],
        ["--help", "--json"],
    ],
)
def test_help_paths_print_no_notice(args: list[str]) -> None:
    response = CliRunner().invoke(main, args)
    assert response.exit_code == 0, response.output
    assert NOTICE not in response.stdout
    assert NOTICE not in response.stderr


def _tree() -> list[dict[str, object]]:
    response = CliRunner().invoke(main, ["--help", "--json"])
    assert response.exit_code == 0, response.output
    return json.loads(response.stdout)["commands"]


def test_help_json_marks_narrate_deprecated() -> None:
    by_path = {" ".join(c["path"]): c for c in _tree()}  # type: ignore[arg-type]
    assert by_path["audio narrate"]["deprecated"] is True
    assert by_path["audio narrate"]["replaced_by"] == ["voice", "tts"]
    assert by_path["voice tts"]["deprecated"] is False
    assert by_path["voice tts"]["replaced_by"] is None
    assert by_path["voice tts"]["spends_credits"] is False


def test_new_keys_are_additive() -> None:
    base = {"path", "summary", "aliases", "params", "spends_credits"}
    for record in _tree():
        assert set(record) == base | {"deprecated", "replaced_by"}
        if record["path"] == ["audio", "narrate"]:
            continue
        assert record["deprecated"] is False
        assert record["replaced_by"] is None


def test_click_deprecated_flag_unused() -> None:
    assert not [p for p, cmd, _ in cli_leaves(main) if getattr(cmd, "deprecated", False)]
    response = CliRunner().invoke(main, ["audio", "narrate", "--help"])
    assert "DeprecationWarning" not in response.output
    assert "(Deprecated)" not in response.output


def test_tts_params_equal_narrate_params() -> None:
    commands = {tuple(p): c for p, c, _ in cli_leaves(main)}
    tts, narrate = commands[("voice", "tts")], commands[("audio", "narrate")]
    assert isinstance(tts, click.Command)
    describe = [
        [(p.name, p.opts, p.required, p.default, p.type.name) for p in c.params]
        for c in (tts, narrate)
    ]
    assert describe[0] == describe[1]


def test_help_text_carries_the_deprecation_and_the_provider_disclosure() -> None:
    narrate = CliRunner().invoke(main, ["audio", "narrate", "--help"]).output
    tts = CliRunner().invoke(main, ["voice", "tts", "--help"]).output
    assert "Deprecated: use 'gflow voice tts'." in narrate
    assert "Deprecated" not in tts
    for text in (narrate, tts):
        assert "sent to the selected third-party provider" in " ".join(text.lower().split())


def test_voice_group_summary_is_a_single_line() -> None:
    result = CliRunner().invoke(main, ["--help"])
    assert re.search(r"^\s+voice\s+Synthesize speech from text\.$", result.output, re.MULTILINE)
    group_help = CliRunner().invoke(main, ["voice", "--help"]).output
    assert "gflow character voices" in group_help
