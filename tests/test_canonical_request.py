# SPDX-License-Identifier: MIT
"""``canonicalize_argv`` / ``gflow request-key``: one key per request, however it is spelled."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from gflow_cli import cli_video
from gflow_cli._cli_helpers import BridgeCommand, cli_leaves, spends_credits_decision
from gflow_cli.api.video import GenerateVideoRequest
from gflow_cli.canonical import (
    OMITTED_PARAMS,
    REFUSED_PARAMS,
    SUPPORTED,
    canonical_request_and_args,
    canonicalize_argv,
)
from gflow_cli.cli import main
from gflow_cli.config import reset_settings


@pytest.fixture(autouse=True)
def _no_ui_mode_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GFLOW_CLI_UI_MODE", "GFLOW_CLI_PREFER_CLASSIC", "GFLOW_CLI_FORCE_AGENT_UI"):
        monkeypatch.delenv(name, raising=False)
    reset_settings()


UUID = "0f8fad5b-d9cb-469f-a165-70867728950e"

#: Paid commands with no key: one run makes several generations, or reads them from a
#: manifest, or the command is not a prompt-to-media generation.
UNSUPPORTED = frozenset(
    {
        "audio generate",
        "audio narrate",
        "character create",
        "image batch",
        "image layers",
        "image svg",
        "image upscale",
        "movie run",
        "run",
        "video chain",
        "video upscale",
        "voice tts",
    }
)

#: What each verb's key is made of. A new option on one of these verbs fails
#: ``test_every_option_is_classified`` until it is added here, to ``OMITTED_PARAMS`` or to
#: ``REFUSED_PARAMS``.
CONTENT: dict[str, set[str]] = {
    "image t2i": {
        "prompts",
        "prompts_file",
        "read_stdin",
        "provider",
        "model",
        "aspect",
        "count",
        "reference_entities",
        "reference_entity_names",
        "instructions",
        "thinking_level",
        "resolution",
    },
    "image i2i": {
        "prompt",
        "refs",
        "provider",
        "model",
        "aspect",
        "count",
        "reference_entities",
        "reference_entity_names",
        "instructions",
        "thinking_level",
        "resolution",
    },
    "video t2v": {
        "prompt",
        "aspect",
        "model",
        "duration",
        "resolution",
        "count",
        "reference_entities",
        "reference_entity_names",
    },
    "video i2v": {
        "image",
        "prompt",
        "initial_frame",
        "end_frame",
        "end_image_deprecated",
        "aspect",
        "model",
        "duration",
        "resolution",
        "count",
    },
    "video r2v": {
        "prompt",
        "refs",
        "aspect",
        "model",
        "duration",
        "resolution",
        "count",
        "reference_entities",
        "reference_entity_names",
    },
    "video edit": {
        "source",
        "prompt",
        "refs",
        "model",
        "aspect",
        "resolution",
        "count",
    },
    "video extend": {
        "source",
        "prompts",
        "aspect",
        "duration",
        "refs",
        "segments",
        "scene_id",
        "resume_from",
        "seed",
    },
}


@pytest.fixture
def files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    Path("a.png").write_bytes(b"frame a")
    Path("b.png").write_bytes(b"frame b")
    Path("clip.mp4").write_bytes(b"clip")
    return tmp_path


def key(*argv: str) -> str:
    return canonicalize_argv(argv).sha256


FRAMES = ("--initial-frame", "a.png", "--end-frame", "b.png")


#: One start+end frame request, spelled every way the CLI accepts.
SPELLINGS: list[tuple[str, ...]] = [
    ("video", "i2v", "a.png", "pan", "--end-image", "b.png"),
    ("video", "i2v", *FRAMES, "--model", "veo-lite", "pan"),
    ("video", "i2v", "pan", "-i", "./a.png", "-e", "b.png"),
    ("video", "generate", *FRAMES, "pan"),
    ("video", "gen", "pan", *FRAMES),
    ("--verbose", "video", "i2v", *FRAMES, "--", "pan"),
    ("video", "i2v", *FRAMES, "--aspect", "9:16", "--count", "1", "pan"),
    ("video", "i2v", *FRAMES, "--profile", "two", "--out-dir", "x", "--json", "pan"),
    ("video", "i2v", *FRAMES, "--project", UUID, "--max-credits", "20", "pan"),
]


@pytest.mark.parametrize("argv", SPELLINGS)
def test_spellings_of_one_request_share_a_key(files: Path, argv: tuple[str, ...]) -> None:
    expected = canonicalize_argv(["video", "i2v", *FRAMES, "pan"])
    assert canonicalize_argv(argv) == expected
    assert expected.path == "video i2v"
    assert expected.params["model"] == "veo_3_1_lite"


def _sent(argv: tuple[str, ...], monkeypatch: pytest.MonkeyPatch) -> GenerateVideoRequest:
    """The request the real command hands over for submission, stopped right there."""
    sent: list[GenerateVideoRequest] = []

    async def capture(request: GenerateVideoRequest, **_: object) -> None:
        sent.append(request)

    monkeypatch.setattr(cli_video, "_generate_and_report", capture)
    monkeypatch.setattr(cli_video, "_resolve_profile", lambda _name: "one")
    monkeypatch.setattr(cli_video, "_make_provider_dir", Path)
    result = CliRunner().invoke(main, list(argv))
    assert result.exit_code == 0, result.output
    return replace(sent[0], project_name=None, max_credits=None)


@pytest.mark.parametrize("argv", SPELLINGS)
def test_the_command_itself_builds_one_request_from_every_spelling(
    files: Path, monkeypatch: pytest.MonkeyPatch, argv: tuple[str, ...]
) -> None:
    """The key would be wrong if the verbs did not agree with it."""
    assert _sent(argv, monkeypatch) == _sent(("video", "i2v", *FRAMES, "pan"), monkeypatch)


@pytest.mark.parametrize(
    "argv",
    [
        ("video", "i2v", *FRAMES, "--model", "veo-fast", "pan"),
        ("video", "i2v", "--initial-frame", "a.png", "pan"),
        ("video", "i2v", "--initial-frame", "b.png", "--end-frame", "a.png", "pan"),
        ("video", "i2v", *FRAMES, "pan left"),
        ("video", "i2v", *FRAMES, "--count", "2", "pan"),
        ("video", "i2v", *FRAMES, "--duration", "6", "pan"),
        ("video", "t2v", "pan"),
    ],
)
def test_different_requests_get_different_keys(files: Path, argv: tuple[str, ...]) -> None:
    assert key(*argv) != key("video", "i2v", *FRAMES, "pan")


@pytest.mark.parametrize(
    ("one", "other"),
    [
        (
            ("video", "t2v", "x", "--model", "omni-1.2"),
            ("video", "t2v", "x", "--model", "omni-1.2-flash"),
        ),
        (("image", "t2i", "x"), ("image", "generate", "x", "--model", "nano2")),
        (
            ("image", "i2i", "x", "--ref", UUID),
            ("image", "generate", "x", "--ref", UUID.upper()),
        ),
        (("video", "r2v", "x", "--ref", "a.png"), ("video", "generate", "x", "--ref", "a.png")),
        (
            ("video", "edit", "clip.mp4", "x"),
            ("video", "edit", "clip.mp4", "x", "--model", "omni-1.2-flash"),
        ),
        (("video", "extend", UUID, "x"), ("video", "extend", UUID, "x", "--segments", "1")),
        (
            ("video", "extend", UUID, "x", "--scene", UUID),
            ("video", "extend", UUID, "x", "--resume-from", UUID, "--yes"),
        ),
    ],
)
def test_defaults_and_aliases(files: Path, one: tuple[str, ...], other: tuple[str, ...]) -> None:
    assert canonicalize_argv(one) == canonicalize_argv(other)


def test_a_file_counts_by_content_not_by_name(files: Path) -> None:
    before = key("video", "i2v", "a.png", "pan")
    Path("copy.png").write_bytes(b"frame a")
    assert key("video", "i2v", "copy.png", "pan") == before
    Path("a.png").write_bytes(b"frame a, retouched")
    assert key("video", "i2v", "a.png", "pan") != before


@pytest.mark.parametrize(
    "argv",
    [("video", "r2v", "x"), ("video", "edit", UUID, "x"), ("video", "extend", UUID, "x")],
)
def test_a_reference_these_verbs_only_take_as_a_file_is_read(
    files: Path, argv: tuple[str, ...]
) -> None:
    # A file may be named like a media id; only `image i2i --ref` accepts an id there.
    Path(UUID).write_bytes(b"one")
    before = key(*argv, "--ref", UUID)
    Path(UUID).write_bytes(b"two")
    assert key(*argv, "--ref", UUID) != before


@pytest.mark.parametrize("verb", ["edit", "extend"])
def test_a_source_is_found_in_the_home_folder(
    files: Path, monkeypatch: pytest.MonkeyPatch, verb: str
) -> None:
    monkeypatch.setenv("HOME", str(files))
    monkeypatch.setenv("USERPROFILE", str(files))
    assert key("video", verb, "~/clip.mp4", "x") == key("video", verb, "clip.mp4", "x")


def test_a_prompt_is_never_read_as_a_file(files: Path) -> None:
    Path("notes").write_text("one")
    before = canonicalize_argv(["video", "t2v", "notes"])
    Path("notes").write_text("two")
    assert canonicalize_argv(["video", "t2v", "notes"]) == before
    assert before.params["prompt"] == "notes"


def test_an_omitted_default_flow_picks_is_not_guessed(files: Path) -> None:
    # A bare t2v leaves the model to Flow, so it is not the same key as naming one.
    assert "model" not in canonicalize_argv(["video", "t2v", "x"]).params


def test_seed_zero_is_a_seed(files: Path) -> None:
    assert canonicalize_argv(["video", "extend", UUID, "x", "--seed", "0"]).params["seed"] == 0


def test_the_hash_can_be_recomputed_from_the_document(files: Path) -> None:
    import hashlib

    doc = canonicalize_argv(["video", "i2v", *FRAMES, "镜头推近"]).as_dict()
    body = json.dumps(
        {"path": doc["path"], "params": doc["params"]}, sort_keys=True, separators=(",", ":")
    )
    assert doc["sha256"] == hashlib.sha256(body.encode()).hexdigest()
    assert doc["schema"] == 1


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (("video", "i2v", "missing.png", "pan"), "missing.png"),
        (("video", "i2v", ".", "pan"), "neither a media id nor a readable file"),
        (("video", "t2v", "x", "--no-such-option"), "No such option"),
        (("video", "generate", "x", "--ref", "a.png", *FRAMES), "both given"),
        (("video", "t2v", "x", "--help"), "--help"),
        (("--no-such-option", "video", "t2v", "x"), "No such option"),
        (("video", "--no-such-option", "t2v", "x"), "No such option"),
        (("--help", "video", "t2v", "x"), "--help"),
        (("video", "--help", "t2v", "x"), "--help"),
        (("--version", "video", "t2v", "x"), "--version"),
        (("image", "t2i", "one", "two"), "one prompt"),
        (("image", "t2i", "--stdin"), "one prompt"),
        (("credits", "user"), "gflow credits user"),
        (("video", "chain", "m.toml"), "gflow video chain"),
        (("video",), "gflow video"),
        (("nope",), "nope"),
        ((), "generation command"),
    ],
)
def test_refusals_are_usage_errors(files: Path, argv: tuple[str, ...], message: str) -> None:
    with pytest.raises(click.UsageError) as caught:
        canonicalize_argv(argv)
    assert message in caught.value.format_message()


@pytest.mark.parametrize(
    "argv",
    [
        ("image", "t2i", "x"),
        ("image", "i2i", "x", "--ref", UUID),
        ("image", "generate", "x"),
        ("video", "t2v", "x"),
        ("video", "i2v", *FRAMES, "x"),
        ("video", "r2v", "x", "--ref", "a.png"),
        ("video", "edit", "clip.mp4", "x"),
        ("video", "generate", "x"),
    ],
)
def test_a_prompt_tool_has_no_key(files: Path, argv: tuple[str, ...]) -> None:
    # The prompt Flow gets depends on the tool's file and on an LLM, not only on argv.
    key(*argv)
    with pytest.raises(click.UsageError, match="--tool has no key"):
        canonicalize_argv([*argv, "--tool", "creative-director"])


IMAGES = [
    ("image", "t2i", "x", "--model", "nano-pro"),
    ("image", "i2i", "x", "--ref", UUID),
    ("image", "generate", "x"),
]


@pytest.mark.parametrize("argv", IMAGES)
def test_the_agentic_ui_is_another_image_request(argv: tuple[str, ...]) -> None:
    plain = canonicalize_argv(argv)
    agentic = canonicalize_argv([*argv, "--ui-mode", "agentic"])
    assert agentic.sha256 != plain.sha256
    assert agentic.params == {**plain.params, "ui_mode": "agentic"}
    for mode in ("classic", "auto"):  # both resolve to the classic UI
        assert canonicalize_argv([*argv, "--ui-mode", mode]) == plain


@pytest.mark.parametrize(
    ("name", "value"), [("GFLOW_CLI_UI_MODE", "agentic"), ("GFLOW_CLI_FORCE_AGENT_UI", "1")]
)
@pytest.mark.filterwarnings("ignore:GFLOW_CLI_FORCE_AGENT_UI:DeprecationWarning")
def test_the_agentic_ui_counts_when_a_setting_asks_for_it(
    files: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    video = ("video", "t2v", "x")
    gemini = ("image", "t2i", "x", "--provider", "gemini")
    before = {argv: canonicalize_argv(argv) for argv in (*IMAGES, video, gemini)}
    monkeypatch.setenv(name, value)
    reset_settings()
    for argv in IMAGES:
        assert canonicalize_argv(argv) == canonicalize_argv([*argv, "--ui-mode", "agentic"])
        assert canonicalize_argv([*argv, "--ui-mode", "classic"]) == before[argv]
    # Video has no agentic driver, and the Gemini API has no UI.
    assert canonicalize_argv(video) == before[video]
    assert canonicalize_argv(gemini) == before[gemini]


def test_instructions_ask_for_the_agentic_ui_by_themselves() -> None:
    argv = ["image", "t2i", "x", "-i", "crayon"]
    assert canonicalize_argv(argv) == canonicalize_argv([*argv, "--ui-mode", "agentic"])


@pytest.mark.parametrize("by_setting", [False, True])
def test_instructions_with_the_classic_ui_have_no_key(
    monkeypatch: pytest.MonkeyPatch, by_setting: bool
) -> None:
    """The command itself refuses this pair, so it is no request."""
    argv = ["image", "t2i", "x", "-i", "crayon"]
    if by_setting:
        monkeypatch.setenv("GFLOW_CLI_UI_MODE", "classic")
        reset_settings()
    else:
        argv += ["--ui-mode", "classic"]
    with pytest.raises(click.UsageError, match="agentic UI"):
        canonicalize_argv(argv)


def test_reading_a_command_line_has_no_side_effects(
    files: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Really running these two options sets process-wide settings.
    monkeypatch.delenv("GFLOW_CLI_BROWSER_VISIBILITY", raising=False)
    before = dict(os.environ)
    canonicalize_argv(
        ["video", "t2v", "x", "--browser-visibility", "headed", "--no-max-credits", "--json"]
    )
    with pytest.raises(click.UsageError):  # not a JSON document on stdout and SystemExit
        canonicalize_argv(["video", "t2v", "a.png", "--json"])
    assert dict(os.environ) == before
    assert capsys.readouterr().out == ""


def _paid() -> dict[str, click.Command]:
    leaves = cli_leaves(main)
    return {" ".join(path): cmd for path, cmd, _ in leaves if spends_credits_decision(cmd)}


def test_every_paid_command_is_supported_or_refused_by_name() -> None:
    paid = _paid()
    modes = {path for path, cmd in paid.items() if not isinstance(cmd, BridgeCommand)}
    assert modes == SUPPORTED | UNSUPPORTED
    assert not SUPPORTED & UNSUPPORTED
    assert set(CONTENT) == SUPPORTED


@pytest.mark.parametrize("path", sorted(CONTENT))
def test_every_option_is_classified(path: str) -> None:
    names = {p.name for p in _paid()[path].params}
    assert names - OMITTED_PARAMS - REFUSED_PARAMS == CONTENT[path], (
        "Decide whether the option changes what Flow is asked to make: add it to CONTENT "
        "here, or to OMITTED_PARAMS or REFUSED_PARAMS in gflow_cli.canonical."
    )


def _run(*args: str) -> tuple[int, str]:
    result = CliRunner().invoke(main, ["request-key", *args])
    return result.exit_code, result.stdout


def test_command_prints_the_same_document(files: Path) -> None:
    argv = ["video", "generate", "-i", "a.png", "pan", "--json"]
    code, out = _run("--json", "--", *argv)
    assert code == 0
    assert json.loads(out) == canonicalize_argv(argv).as_dict()


def test_command_prints_the_bare_key_and_the_table(files: Path) -> None:
    argv = ["video", "i2v", "a.png", "pan"]
    assert _run("-o", "id", "--", *argv) == (0, f"{key(*argv)}\n")
    code, out = _run("--", *argv)
    assert code == 0
    assert key(*argv) in out


def test_command_keeps_a_prompt_that_starts_with_a_dash(files: Path) -> None:
    code, out = _run("--json", "--", "video", "t2v", "--", "--slow pan")
    assert code == 0
    assert json.loads(out)["params"]["prompt"] == "--slow pan"


def test_command_reports_a_refusal_as_json(files: Path) -> None:
    code, out = _run("--json", "--", "video", "i2v", "missing.png", "pan")
    assert code == 2
    error = json.loads(out)["error"]
    assert "missing.png" in error["detail"]
    assert error["charged"] == "no"


def test_command_needs_no_profile_browser_or_network(files: Path) -> None:
    """An empty home, and any socket or browser start is an error."""
    home = files / "home"
    code = (
        # First: on Windows asyncio subclasses the real subprocess.Popen when it is imported.
        "from gflow_cli.cli import main\n"
        "import socket, subprocess\n"
        "def refuse(*a, **k): raise AssertionError('no network or process expected')\n"
        "socket.socket.connect = socket.create_connection = subprocess.Popen = refuse\n"
        "main(['request-key', '--json', '--', 'video', 'i2v', 'a.png', 'pan'])\n"
    )
    env = {**os.environ, "GFLOW_CLI_HOME": str(home), "GFLOW_CLI_UPDATE_CHECK": "0"}
    env.pop("GFLOW_CLI_PROFILE", None)
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=env, check=False
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["path"] == "video i2v"
    assert not list(home.glob("profile_*"))


def test_a_global_option_after_the_command_does_not_change_the_key() -> None:
    plain = canonicalize_argv(["video", "t2v", "a lake"])
    assert canonicalize_argv(["video", "t2v", "a lake", "-v"]) == plain


@pytest.mark.parametrize(
    "argv",
    [
        ["--env-file", "a.env", "image", "t2i", "p"],
        ["image", "t2i", "p", "--env-file", "a.env"],
        ["image", "t2i", "p", "--env-file=a.env"],
    ],
)
def test_an_env_file_inside_the_command_line_is_refused(argv: list[str]) -> None:
    """Its settings would not reach the key: the agentic UI is a different request."""
    with pytest.raises(click.UsageError, match="before request-key"):
        canonicalize_argv(argv)


def test_idempotency_key_does_not_change_the_request_key() -> None:
    plain = canonicalize_argv(["image", "t2i", "a cat"])
    assert canonicalize_argv(["--idempotency-key", "k", "image", "t2i", "a cat"]) == plain
    assert canonicalize_argv(["image", "t2i", "a cat", "--idempotency-key", "k"]) == plain


def test_canonical_request_and_args_returns_parsed_options() -> None:
    request, args = canonical_request_and_args(["image", "t2i", "a cat", "--count", "2"])
    assert request.params["prompt"] == "a cat"
    assert args["count"] == 2
    assert args["prompts"] == ("a cat",)
