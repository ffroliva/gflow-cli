"""#1808: every CLI value that creates or renames a project or character obeys the name rule.

A refused value exits 2 with the ``bad-parameter`` problem, plain and under ``--json``,
before any Flow client exists, and the value itself appears nowhere in the output or logs.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
import structlog
from click.testing import CliRunner, Result

from gflow_cli.api.client import FlowApiClient

MARKER = "SEEDED-MARKER-1808"
#: Refused for its U+202E override; the marker shows whether the value leaked.
BAD = f"{MARKER}\u202eevil"
_PROJECT_ID = "ffb768fb-cf2d-48b7-a135-92978667c37d"
_MEDIA_ID = "3a56bb5e-92a2-44f4-9992-3c6a9bf0cd14"
_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00"
    b"\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.fixture
def no_flow() -> Iterator[None]:
    """Any Flow client construction fails the test: a refusal must come first."""

    def _refuse(*_a: object, **_k: object) -> None:
        raise AssertionError("a Flow client was created for a refused name")

    with patch.object(FlowApiClient, "__init__", _refuse):
        yield


@pytest.fixture
def image(tmp_path: Path) -> Path:
    path = tmp_path / "ref.png"
    path.write_bytes(_PNG)
    return path


def _manifest(tmp_path: Path) -> Path:
    path = tmp_path / "movie.toml"
    path.write_bytes(
        (
            'title = "Film"\nproject = "' + _PROJECT_ID + '"\n\n'
            '[[characters]]\nname = "' + MARKER + '\\u202e"\n'
            'identity = "entity"\nface_prompt = "a face"\n\n'
            '[[scenes]]\nid = "s1"\naction = "a scene"\n'
        ).encode()
    )
    return path


def _surfaces(tmp: Path, img: Path) -> dict[str, tuple[list[str], str]]:
    """Each entry point: its argv and the ``field`` the refusal names."""
    p = ["--profile", "probe"]
    return {
        "project create": (["project", "create", "--name", BAD, *p], "title"),
        "project rename": (["project", "rename", _PROJECT_ID, BAD, *p], "new_title"),
        "image t2i": (["image", "t2i", "a cat", "--project-name", BAD, *p], "project_name"),
        "image generate": (
            ["image", "generate", "a cat", "--project-name", BAD, *p],
            "project_name",
        ),
        "video generate": (
            ["video", "generate", "a cat", "--project-name", BAD, *p],
            "project_name",
        ),
        "image i2i": (
            ["image", "i2i", "a cat", "--ref", str(img), "--project-name", BAD, *p],
            "project_name",
        ),
        "video t2v": (["video", "t2v", "a cat", "--project-name", BAD, *p], "project_name"),
        "video i2v": (
            ["video", "i2v", "--initial-frame", str(img), "a cat", "--project-name", BAD, *p],
            "project_name",
        ),
        "video r2v": (
            ["video", "r2v", "a cat", "--ref", str(img), "--project-name", BAD, *p],
            "project_name",
        ),
        "video extend": (
            ["video", "extend", _MEDIA_ID, "more", "--yes", "--project-name", BAD, *p],
            "project_name",
        ),
        "video edit": (
            ["video", "edit", _MEDIA_ID, "make it rain", "--project-name", BAD, *p],
            "project_name",
        ),
        "character create": (
            ["character", "create", "--project", _PROJECT_ID, "--name", BAD]
            + ["--image", str(img), *p],
            "name",
        ),
        "movie run": (["movie", "run", str(_manifest(tmp)), *p], "characters[0].name"),
    }


_SURFACES = [
    "project create",
    "project rename",
    "image t2i",
    "image generate",
    "video generate",
    "image i2i",
    "video t2v",
    "video i2v",
    "video r2v",
    "video extend",
    "video edit",
    "character create",
    "movie run",
]
#: ``movie run`` has no ``--json``: it is covered in text mode only.
_JSON_SURFACES = [s for s in _SURFACES if s != "movie run"]


def _invoke(args: list[str], env: dict[str, str | None] | None = None) -> tuple[Result, str]:
    from gflow_cli.cli import main

    # main's configure_logging() would replace capture_logs' processors and capture nothing.
    with patch("gflow_cli.cli.configure_logging"), structlog.testing.capture_logs() as logs:
        result = CliRunner().invoke(main, args, env=env, catch_exceptions=False)
    return result, repr(logs)


def _assert_no_leak(result: Result, logs: str) -> None:
    for text in (result.stdout, result.stderr, logs):
        assert MARKER not in text


@pytest.mark.parametrize("surface", _JSON_SURFACES)
def test_a_refused_value_is_bad_parameter_under_json(
    surface: str, tmp_path: Path, image: Path, no_flow: None
) -> None:
    surfaces = _surfaces(tmp_path, image)
    assert sorted(surfaces) == sorted(_SURFACES)
    args, field = surfaces[surface]
    result, logs = _invoke([*args, "--json"])

    assert result.exit_code == 2, result.output
    error = json.loads(result.stdout)["error"]
    assert error["type"] == "https://gflow-cli.dev/errors/bad-parameter"
    assert (error["charged"], error["next_action"], error["exit_code"]) == ("no", "fix_input", 2)
    assert error["errors"] == [{"field": field, "rule": "forbidden_character", "limit": None}]
    assert "U+202E" in error["detail"]
    _assert_no_leak(result, logs)


@pytest.mark.parametrize("surface", _SURFACES)
def test_a_refused_value_is_a_usage_error_in_text_mode(
    surface: str, tmp_path: Path, image: Path, no_flow: None
) -> None:
    args, field = _surfaces(tmp_path, image)[surface]
    result, logs = _invoke(args)

    assert result.exit_code == 2, result.output
    assert f"{field} contains a control or invisible formatting character" in result.stderr
    _assert_no_leak(result, logs)


def test_an_over_long_title_names_the_limit(no_flow: None) -> None:
    result, _ = _invoke(["project", "create", "--name", "a" * 256, "--json"])
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"]["errors"] == [
        {"field": "title", "rule": "max_length", "limit": 255}
    ]


def test_an_empty_new_title_is_refused(no_flow: None) -> None:
    result, _ = _invoke(["project", "rename", _PROJECT_ID, "  ", "--json"])
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"]["errors"][0]["rule"] == "required"


def test_project_name_from_the_environment_that_creates_a_project_is_refused(
    no_flow: None,
) -> None:
    result, logs = _invoke(
        ["video", "t2v", "a cat", "--profile", "probe", "--json"],
        env={"GFLOW_CLI_PROJECT_NAME": BAD, "GFLOW_CLI_PROJECT": None},
    )
    assert result.exit_code == 2, result.output
    assert json.loads(result.stdout)["error"]["errors"][0]["field"] == "project_name"
    _assert_no_leak(result, logs)


def test_project_name_from_the_environment_naming_the_pinned_project_is_a_lookup(
    tmp_path: Path,
) -> None:
    with (
        patch("gflow_cli.cli_video._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_video.run_with_handlers") as run,
    ):
        result, _ = _invoke(
            ["video", "t2v", "a cat", "--profile", "probe"],
            env={"GFLOW_CLI_PROJECT_NAME": BAD, "GFLOW_CLI_PROJECT": _PROJECT_ID},
        )
    assert result.exit_code == 0, result.output
    run.assert_called_once()


def test_an_explicit_project_with_a_display_name_is_a_lookup() -> None:
    from gflow_cli._cli_helpers import default_project

    assert default_project(_PROJECT_ID, BAD, "probe") == _PROJECT_ID


def test_an_explicit_project_with_a_blank_display_name_is_refused() -> None:
    from gflow_cli._cli_helpers import default_project
    from gflow_cli.display_names import NameRuleError

    with pytest.raises(NameRuleError) as info:
        default_project(_PROJECT_ID, "   ", "probe")
    assert info.value.member() == {"field": "project_name", "rule": "required", "limit": 1}


@pytest.mark.parametrize("verb", ["show", "rm"])
def test_a_character_lookup_accepts_a_name_the_rule_refuses(verb: str, tmp_path: Path) -> None:
    with (
        patch("gflow_cli.cli_character._make_provider_dir", return_value=tmp_path),
        patch("gflow_cli.cli_character.run_with_handlers") as run,
    ):
        result, _ = _invoke(
            ["character", verb, "--project", _PROJECT_ID, "--name", BAD, "--profile", "probe"]
            + (["--yes"] if verb == "rm" else [])
        )
    assert result.exit_code == 0, result.output
    run.assert_called_once()


@pytest.mark.parametrize("verb", ["show", "rm"])
def test_a_character_lookup_refuses_an_empty_name(verb: str, no_flow: None) -> None:
    result, _ = _invoke(
        ["character", verb, "--project", _PROJECT_ID, "--name", " ", "--profile", "probe"]
        + ["--json"]
    )
    assert result.exit_code == 2, result.output
    assert json.loads(result.stdout)["error"]["errors"] == [
        {"field": "name", "rule": "required", "limit": 1}
    ]


def test_video_extend_refuses_the_name_before_asking_to_submit(
    tmp_path: Path, image: Path, no_flow: None
) -> None:
    args, _field = _surfaces(tmp_path, image)["video extend"]
    from gflow_cli.cli import main

    result = CliRunner().invoke(main, [a for a in args if a != "--yes"], input="y\n")

    assert result.exit_code == 2, result.output
    assert "Submit" not in result.output


def test_a_t2i_batch_refuses_the_name_before_any_tool_rewrite(
    tmp_path: Path, image: Path, no_flow: None
) -> None:
    from gflow_cli.cli import main

    with patch("gflow_cli.cli_image._apply_tools_to_batch_prompts") as rewrite:
        result = CliRunner().invoke(
            main,
            ["image", "t2i", "a", "b", "--tool", "creative-director", "--project-name", BAD]
            + ["--profile", "probe"],
        )

    assert result.exit_code == 2, result.output
    rewrite.assert_not_called()
