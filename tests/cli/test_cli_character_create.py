"""Tests for `gflow character create` CLI command.

Scenario coverage:
  #18  accented --personality / --face-prompt round-trip on Windows
       (NOTE: on Windows, set PYTHONUTF8=1 in the environment so Click's
        stdin/stdout codec handles non-ASCII without mojibake)
  #21  headless/non-Chrome profile → non-zero exit with clear error

All tests use Click's CliRunner + mock the saga service so no real API calls
are made.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner, Result

from gflow_cli.api.character import CharacterCreateResult, CharacterImageRequest
from gflow_cli.cli_character import character
from gflow_cli.errors import ConfigurationError, WireFormatError

# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------


def _make_result(
    entity_id: str = "entity-abc",
    project_id: str = "proj-1",
    name: str = "Knight",
    workflow_ids: tuple[str, ...] = ("wf-face-1",),
    primary_media_ids: tuple[str, ...] = ("media-face-1",),
    voice: str | None = None,
    image_paths: tuple[str | None, ...] = (),
) -> CharacterCreateResult:
    return CharacterCreateResult(
        entity_id=entity_id,
        project_id=project_id,
        name=name,
        workflow_ids=workflow_ids,
        primary_media_ids=primary_media_ids,
        voice=voice,
        image_paths=image_paths,
    )


# ---------------------------------------------------------------------------
# Helpers to patch the relevant surface in cli_character
# ---------------------------------------------------------------------------

_SAGA = "gflow_cli.cli_character.character_create"
_RECORDER_OPEN = "gflow_cli.cli_character.OperationRecorder.open"
_CLIENT = "gflow_cli.cli_character.FlowApiClient"
_RESOLVE_PROFILE = "gflow_cli.cli_character._resolve_profile"
_MAKE_PROVIDER_DIR = "gflow_cli.cli_character._make_provider_dir"
_GET_SETTINGS = "gflow_cli.cli_character.get_settings"


# ---------------------------------------------------------------------------
# Happy path — face only, human output
# ---------------------------------------------------------------------------


def test_create_happy_face_only(tmp_path: Path) -> None:
    """Basic create with face prompt only exits 0 and prints entity_id + workflow."""
    result = _make_result()
    mock_settings = MagicMock()
    mock_settings.flow_host = "labs.google"  # the labs saga (#1587 routes the rest)
    mock_settings.headless = True
    mock_settings.resolved_db_path.return_value = tmp_path / "gflow.db"
    mock_settings.history_prompts = "hash"

    mock_recorder = MagicMock()
    mock_client_instance = AsyncMock()
    mock_client_cm = MagicMock()
    mock_client_cm.__aenter__ = AsyncMock(return_value=mock_client_instance)
    mock_client_cm.__aexit__ = AsyncMock(return_value=False)

    with (
        patch(_GET_SETTINGS, return_value=mock_settings),
        patch(_RESOLVE_PROFILE, return_value="default"),
        patch(_MAKE_PROVIDER_DIR, return_value=tmp_path / "profiles" / "default"),
        patch(_CLIENT, return_value=mock_client_cm),
        patch(_RECORDER_OPEN, return_value=mock_recorder),
        patch(_SAGA, new=AsyncMock(return_value=result)) as mock_saga,
    ):
        runner = CliRunner()
        cli_result = runner.invoke(
            character,
            ["create", "--project", "proj-1", "--name", "Knight", "--face-prompt", "knight"],
            catch_exceptions=False,
        )

    assert cli_result.exit_code == 0, cli_result.output
    assert "entity-abc" in cli_result.output
    assert "wf-face-1" in cli_result.output

    # Verify saga received the correct face CharacterImageRequest
    call_kwargs = mock_saga.call_args.kwargs
    assert isinstance(call_kwargs["face"], CharacterImageRequest)
    assert call_kwargs["face"].prompt == "knight"
    assert call_kwargs["face"].image_reference_index == 0
    # Default model alias is nano2 (Nano Banana 2).
    assert call_kwargs["face"].model == "nano2"
    assert call_kwargs["body"] is None
    assert call_kwargs["project_id"] == "proj-1"
    assert call_kwargs["name"] == "Knight"


# ---------------------------------------------------------------------------
# Happy path — JSON output
# ---------------------------------------------------------------------------


def test_create_json_output(tmp_path: Path) -> None:
    """--json flag emits parseable {'status':'ok','character':{...}}."""
    result = _make_result()
    mock_settings = MagicMock()
    mock_settings.flow_host = "labs.google"  # the labs saga (#1587 routes the rest)
    mock_settings.headless = True
    mock_settings.resolved_db_path.return_value = tmp_path / "gflow.db"
    mock_settings.history_prompts = "hash"

    mock_recorder = MagicMock()
    mock_client_cm = MagicMock()
    mock_client_cm.__aenter__ = AsyncMock(return_value=AsyncMock())
    mock_client_cm.__aexit__ = AsyncMock(return_value=False)

    with (
        patch(_GET_SETTINGS, return_value=mock_settings),
        patch(_RESOLVE_PROFILE, return_value="default"),
        patch(_MAKE_PROVIDER_DIR, return_value=tmp_path / "profiles" / "default"),
        patch(_CLIENT, return_value=mock_client_cm),
        patch(_RECORDER_OPEN, return_value=mock_recorder),
        patch(_SAGA, new=AsyncMock(return_value=result)),
    ):
        runner = CliRunner()
        cli_result = runner.invoke(
            character,
            [
                "create",
                "--project",
                "proj-1",
                "--name",
                "Knight",
                "--face-prompt",
                "knight",
                "--json",
            ],
            catch_exceptions=False,
        )

    assert cli_result.exit_code == 0, cli_result.output
    parsed = json.loads(cli_result.output)
    assert parsed["status"] == "ok"
    char = parsed["character"]
    assert char["entity_id"] == "entity-abc"
    assert char["workflow_ids"] == ["wf-face-1"]
    assert char["primary_media_ids"] == ["media-face-1"]


# ---------------------------------------------------------------------------
# Saved image paths — printed in human output AND emitted in --json
# ---------------------------------------------------------------------------


def _invoke_create(
    tmp_path: Path,
    image_paths: tuple[str | None, ...],
    *,
    extra_args: list[str] | None = None,
    warnings: tuple[dict[str, str], ...] = (),
) -> Result:
    """Run `character create` with a stubbed saga result carrying image_paths.

    Returns the CLI output.
    """
    result = _make_result(
        workflow_ids=("wf-face-1", "wf-body-1"),
        primary_media_ids=("media-face-1", "media-body-1"),
        image_paths=image_paths,
    )
    result = dataclasses.replace(result, warnings=warnings)
    mock_settings = MagicMock()
    mock_settings.flow_host = "labs.google"  # the labs saga (#1587 routes the rest)
    mock_settings.headless = True
    mock_settings.resolved_db_path.return_value = tmp_path / "gflow.db"
    mock_settings.history_prompts = "hash"

    mock_recorder = MagicMock()
    mock_client_cm = MagicMock()
    mock_client_cm.__aenter__ = AsyncMock(return_value=AsyncMock())
    mock_client_cm.__aexit__ = AsyncMock(return_value=False)

    with (
        patch(_GET_SETTINGS, return_value=mock_settings),
        patch(_RESOLVE_PROFILE, return_value="default"),
        patch(_MAKE_PROVIDER_DIR, return_value=tmp_path / "profiles" / "default"),
        patch(_CLIENT, return_value=mock_client_cm),
        patch(_RECORDER_OPEN, return_value=mock_recorder),
        patch(_SAGA, new=AsyncMock(return_value=result)),
    ):
        runner = CliRunner()
        cli_result = runner.invoke(
            character,
            [
                "create",
                "--project",
                "proj-1",
                "--name",
                "Knight",
                "--face-prompt",
                "knight face",
                *(extra_args or []),
            ],
            catch_exceptions=False,
        )
    assert cli_result.exit_code == 0, cli_result.output
    return cli_result


def _invoke_create_with_paths(
    tmp_path: Path,
    image_paths: tuple[str | None, ...],
    *,
    extra_args: list[str] | None = None,
    warnings: tuple[dict[str, str], ...] = (),
) -> str:
    return _invoke_create(tmp_path, image_paths, extra_args=extra_args, warnings=warnings).output


def test_create_prints_saved_image_paths_human(tmp_path: Path) -> None:
    """Human output shows `face: <path>` and `body: <path>` for saved images."""
    face_p = str(tmp_path / "characters" / "character_e_slot0.png")
    body_p = str(tmp_path / "characters" / "character_e_slot1.png")
    output = _invoke_create_with_paths(tmp_path, (face_p, body_p))
    assert "face:" in output
    assert "body:" in output
    # Rich may soft-wrap long paths across lines; collapse whitespace before
    # matching so the assertion is independent of terminal width.
    collapsed = "".join(output.split())
    assert "".join(face_p.split()) in collapsed
    assert "".join(body_p.split()) in collapsed


def test_create_json_includes_image_paths(tmp_path: Path) -> None:
    """--json emits an `image_paths` array (local paths only)."""
    face_p = str(tmp_path / "characters" / "character_e_slot0.png")
    output = _invoke_create_with_paths(tmp_path, (face_p, None), extra_args=["--json"])
    parsed = json.loads(output)
    assert parsed["character"]["image_paths"] == [face_p, None]


_UNREAD = {
    "type": "character_media_unread",
    "slot": "body",
    "workflow_id": "wf-body-1",
    "message": "the body image was generated but gflow could not read its media id.",
}


def test_create_reports_an_unread_media_id_in_json(tmp_path: Path) -> None:
    """#1811: the slot whose media id is missing is named in `warnings`, not left silent."""
    output = _invoke_create_with_paths(
        tmp_path, ("face.png", None), extra_args=["--json"], warnings=(_UNREAD,)
    )
    assert json.loads(output)["warnings"] == [_UNREAD]


def test_create_prints_an_unread_media_id_warning(tmp_path: Path) -> None:
    output = _invoke_create_with_paths(tmp_path, ("face.png", None), warnings=(_UNREAD,))
    assert "Warning: the body image was generated" in " ".join(output.split())


def test_create_id_output_still_prints_the_warning(tmp_path: Path) -> None:
    """``-o id`` prints the entity id on stdout and the warning on stderr."""
    result = _invoke_create(
        tmp_path, ("face.png", None), extra_args=["-o", "id"], warnings=(_UNREAD,)
    )
    assert result.stdout.split() == ["entity-abc"]
    assert "Warning: the body image was generated" in " ".join(result.stderr.split())


def test_create_json_has_no_warnings_key_when_all_ids_were_read(tmp_path: Path) -> None:
    output = _invoke_create_with_paths(tmp_path, ("face.png", "body.png"), extra_args=["--json"])
    assert "warnings" not in json.loads(output)


# ---------------------------------------------------------------------------
# Body prompt — saga receives non-None body CharacterImageRequest
# ---------------------------------------------------------------------------


def test_create_with_body_prompt(tmp_path: Path) -> None:
    """--body-prompt passes a non-None body CharacterImageRequest to the saga."""
    result = _make_result(workflow_ids=("wf-face-1", "wf-body-1"))
    mock_settings = MagicMock()
    mock_settings.flow_host = "labs.google"  # the labs saga (#1587 routes the rest)
    mock_settings.headless = True
    mock_settings.resolved_db_path.return_value = tmp_path / "gflow.db"
    mock_settings.history_prompts = "hash"

    mock_recorder = MagicMock()
    mock_client_cm = MagicMock()
    mock_client_cm.__aenter__ = AsyncMock(return_value=AsyncMock())
    mock_client_cm.__aexit__ = AsyncMock(return_value=False)

    with (
        patch(_GET_SETTINGS, return_value=mock_settings),
        patch(_RESOLVE_PROFILE, return_value="default"),
        patch(_MAKE_PROVIDER_DIR, return_value=tmp_path / "profiles" / "default"),
        patch(_CLIENT, return_value=mock_client_cm),
        patch(_RECORDER_OPEN, return_value=mock_recorder),
        patch(_SAGA, new=AsyncMock(return_value=result)) as mock_saga,
    ):
        runner = CliRunner()
        cli_result = runner.invoke(
            character,
            [
                "create",
                "--project",
                "proj-1",
                "--name",
                "Knight",
                "--face-prompt",
                "knight face",
                "--body-prompt",
                "full body",
            ],
            catch_exceptions=False,
        )

    assert cli_result.exit_code == 0, cli_result.output
    call_kwargs = mock_saga.call_args.kwargs
    assert call_kwargs["body"] is not None
    assert isinstance(call_kwargs["body"], CharacterImageRequest)
    assert call_kwargs["body"].prompt == "full body"


# ---------------------------------------------------------------------------
# Scenario #18 — accented unicode round-trip (Windows PYTHONUTF8=1 note)
# ---------------------------------------------------------------------------


def test_create_accented_personality_and_face_prompt(tmp_path: Path) -> None:
    """Scenario #18: accented --personality and --face-prompt reach saga intact.

    On Windows, the PYTHONUTF8=1 env var must be set so Click's stdin/stdout
    codec handles non-ASCII without mojibake.  CliRunner uses in-process
    strings so the codec issue doesn't surface here, but the intent is that
    the CLI passes the unicode value through without modification.
    """
    accented_personality = "Café à façade"
    accented_face_prompt = "guerrière élégante"

    result = _make_result()
    mock_settings = MagicMock()
    mock_settings.flow_host = "labs.google"  # the labs saga (#1587 routes the rest)
    mock_settings.headless = True
    mock_settings.resolved_db_path.return_value = tmp_path / "gflow.db"
    mock_settings.history_prompts = "hash"

    mock_recorder = MagicMock()
    mock_client_cm = MagicMock()
    mock_client_cm.__aenter__ = AsyncMock(return_value=AsyncMock())
    mock_client_cm.__aexit__ = AsyncMock(return_value=False)

    with (
        patch(_GET_SETTINGS, return_value=mock_settings),
        patch(_RESOLVE_PROFILE, return_value="default"),
        patch(_MAKE_PROVIDER_DIR, return_value=tmp_path / "profiles" / "default"),
        patch(_CLIENT, return_value=mock_client_cm),
        patch(_RECORDER_OPEN, return_value=mock_recorder),
        patch(_SAGA, new=AsyncMock(return_value=result)) as mock_saga,
    ):
        runner = CliRunner()
        cli_result = runner.invoke(
            character,
            [
                "create",
                "--project",
                "proj-1",
                "--name",
                "Guerrière",
                "--face-prompt",
                accented_face_prompt,
                "--personality",
                accented_personality,
            ],
            catch_exceptions=False,
        )

    assert cli_result.exit_code == 0, cli_result.output
    call_kwargs = mock_saga.call_args.kwargs
    # Exact unicode values must reach the saga unchanged
    assert call_kwargs["face"].prompt == accented_face_prompt
    assert call_kwargs["personality"] == accented_personality


# ---------------------------------------------------------------------------
# Scenario #21 — headless/profile error → non-zero exit
# ---------------------------------------------------------------------------


def test_create_configuration_error_exits_nonzero(tmp_path: Path) -> None:
    """Scenario #21: ConfigurationError from saga maps to non-zero exit code (11)."""
    mock_settings = MagicMock()
    mock_settings.flow_host = "labs.google"  # the labs saga (#1587 routes the rest)
    mock_settings.headless = True
    mock_settings.resolved_db_path.return_value = tmp_path / "gflow.db"
    mock_settings.history_prompts = "hash"

    mock_recorder = MagicMock()
    mock_client_cm = MagicMock()
    mock_client_cm.__aenter__ = AsyncMock(return_value=AsyncMock())
    mock_client_cm.__aexit__ = AsyncMock(return_value=False)

    err = ConfigurationError("No headless-compatible Chrome profile found")

    with (
        patch(_GET_SETTINGS, return_value=mock_settings),
        patch(_RESOLVE_PROFILE, return_value="default"),
        patch(_MAKE_PROVIDER_DIR, return_value=tmp_path / "profiles" / "default"),
        patch(_CLIENT, return_value=mock_client_cm),
        patch(_RECORDER_OPEN, return_value=mock_recorder),
        patch(_SAGA, new=AsyncMock(side_effect=err)),
    ):
        runner = CliRunner()
        cli_result = runner.invoke(
            character,
            ["create", "--project", "proj-1", "--name", "X", "--face-prompt", "test"],
        )

    assert cli_result.exit_code != 0
    # ConfigurationError maps to exit code 11 per EXIT_CODE_MAP
    assert cli_result.exit_code == 11


def test_create_wire_format_error_exits_nonzero(tmp_path: Path) -> None:
    """WireFormatError from saga maps to exit code 7."""
    mock_settings = MagicMock()
    mock_settings.flow_host = "labs.google"  # the labs saga (#1587 routes the rest)
    mock_settings.headless = True
    mock_settings.resolved_db_path.return_value = tmp_path / "gflow.db"
    mock_settings.history_prompts = "hash"

    mock_recorder = MagicMock()
    mock_client_cm = MagicMock()
    mock_client_cm.__aenter__ = AsyncMock(return_value=AsyncMock())
    mock_client_cm.__aexit__ = AsyncMock(return_value=False)

    err = WireFormatError("parentEntityId mismatch")

    with (
        patch(_GET_SETTINGS, return_value=mock_settings),
        patch(_RESOLVE_PROFILE, return_value="default"),
        patch(_MAKE_PROVIDER_DIR, return_value=tmp_path / "profiles" / "default"),
        patch(_CLIENT, return_value=mock_client_cm),
        patch(_RECORDER_OPEN, return_value=mock_recorder),
        patch(_SAGA, new=AsyncMock(side_effect=err)),
    ):
        runner = CliRunner()
        cli_result = runner.invoke(
            character,
            ["create", "--project", "proj-1", "--name", "X", "--face-prompt", "test"],
        )

    assert cli_result.exit_code != 0
    assert cli_result.exit_code == 7


# ---------------------------------------------------------------------------
# Voice option reaches the saga
# ---------------------------------------------------------------------------


def _invoke_with_voice(tmp_path: Path, voice_arg: str) -> tuple[int, str, object]:
    """Run create with the given --voice; return (exit_code, output, voice kwarg)."""
    result = _make_result(voice="Gacrux")
    mock_settings = MagicMock()
    mock_settings.flow_host = "labs.google"  # the labs saga (#1587 routes the rest)
    mock_settings.headless = True
    mock_settings.resolved_db_path.return_value = tmp_path / "gflow.db"
    mock_settings.history_prompts = "hash"

    mock_recorder = MagicMock()
    mock_client_cm = MagicMock()
    mock_client_cm.__aenter__ = AsyncMock(return_value=AsyncMock())
    mock_client_cm.__aexit__ = AsyncMock(return_value=False)

    with (
        patch(_GET_SETTINGS, return_value=mock_settings),
        patch(_RESOLVE_PROFILE, return_value="default"),
        patch(_MAKE_PROVIDER_DIR, return_value=tmp_path / "profiles" / "default"),
        patch(_CLIENT, return_value=mock_client_cm),
        patch(_RECORDER_OPEN, return_value=mock_recorder),
        patch(_SAGA, new=AsyncMock(return_value=result)) as mock_saga,
    ):
        runner = CliRunner()
        cli_result = runner.invoke(
            character,
            [
                "create",
                "--project",
                "proj-1",
                "--name",
                "Knight",
                "--face-prompt",
                "knight",
                "--voice",
                voice_arg,
            ],
        )
    voice_kwarg = mock_saga.call_args.kwargs["voice"] if mock_saga.call_args is not None else None
    return cli_result.exit_code, cli_result.output, voice_kwarg


def test_create_voice_passed_to_saga(tmp_path: Path) -> None:
    """--voice Charon (canonical) is forwarded to character_create unchanged."""
    code, _out, voice = _invoke_with_voice(tmp_path, "Charon")
    assert code == 0
    assert voice == "Charon"


def test_create_voice_normalizes_lowercase(tmp_path: Path) -> None:
    """--voice charon (lowercase) normalizes to the canonical 'Charon'."""
    code, _out, voice = _invoke_with_voice(tmp_path, "charon")
    assert code == 0
    assert voice == "Charon"


def test_create_voice_case_insensitive_mixed(tmp_path: Path) -> None:
    """--voice cHaRoN (mixed case) normalizes to 'Charon'."""
    code, _out, voice = _invoke_with_voice(tmp_path, "cHaRoN")
    assert code == 0
    assert voice == "Charon"


def test_create_unknown_voice_rejected(tmp_path: Path) -> None:
    """An unknown voice fails with a non-zero exit and a helpful message."""
    code, out, _voice = _invoke_with_voice(tmp_path, "notavoice")
    assert code != 0
    # Language-agnostic guidance points at the voices command
    assert "gflow character voices" in out


# ---------------------------------------------------------------------------
# Missing required options → exit 2 (Click usage error)
# ---------------------------------------------------------------------------


def test_create_missing_required_options() -> None:
    """Missing --project, --name, or --face-prompt each cause exit code 2."""
    runner = CliRunner()

    # Missing --project
    r1 = runner.invoke(character, ["create", "--name", "X", "--face-prompt", "p"])
    assert r1.exit_code == 2

    # Missing --name
    r2 = runner.invoke(character, ["create", "--project", "P", "--face-prompt", "p"])
    assert r2.exit_code == 2

    # Missing --face-prompt
    r3 = runner.invoke(character, ["create", "--project", "P", "--name", "X"])
    assert r3.exit_code == 2


# ---------------------------------------------------------------------------
# Model / aspect surface — characters have no ratio; model is a 2-value Choice
# ---------------------------------------------------------------------------


def test_create_aspect_option_removed() -> None:
    """--aspect no longer exists — passing it is a Click usage error (exit 2)."""
    runner = CliRunner()
    r = runner.invoke(
        character,
        [
            "create",
            "--project",
            "P",
            "--name",
            "X",
            "--face-prompt",
            "p",
            "--aspect",
            "9:16",
        ],
    )
    assert r.exit_code == 2
    assert "no such option" in r.output.lower()


def test_create_model_choice_rejects_invalid() -> None:
    """--model only accepts nano2 / nanopro; anything else is exit 2."""
    runner = CliRunner()
    r = runner.invoke(
        character,
        [
            "create",
            "--project",
            "P",
            "--name",
            "X",
            "--face-prompt",
            "p",
            "--model",
            "narwhal",
        ],
    )
    assert r.exit_code == 2
    assert "invalid value" in r.output.lower() or "is not one of" in r.output.lower()


def _invoke_with_model(tmp_path: Path, model_arg: str) -> tuple[int, CharacterImageRequest]:
    """Run create with the given --model and return (exit_code, face request)."""
    result = _make_result()
    mock_settings = MagicMock()
    mock_settings.flow_host = "labs.google"  # the labs saga (#1587 routes the rest)
    mock_settings.headless = True
    mock_settings.resolved_db_path.return_value = tmp_path / "gflow.db"
    mock_settings.history_prompts = "hash"

    mock_recorder = MagicMock()
    mock_client_cm = MagicMock()
    mock_client_cm.__aenter__ = AsyncMock(return_value=AsyncMock())
    mock_client_cm.__aexit__ = AsyncMock(return_value=False)

    with (
        patch(_GET_SETTINGS, return_value=mock_settings),
        patch(_RESOLVE_PROFILE, return_value="default"),
        patch(_MAKE_PROVIDER_DIR, return_value=tmp_path / "profiles" / "default"),
        patch(_CLIENT, return_value=mock_client_cm),
        patch(_RECORDER_OPEN, return_value=mock_recorder),
        patch(_SAGA, new=AsyncMock(return_value=result)) as mock_saga,
    ):
        runner = CliRunner()
        cli_result = runner.invoke(
            character,
            [
                "create",
                "--project",
                "proj-1",
                "--name",
                "Knight",
                "--face-prompt",
                "knight",
                "--model",
                model_arg,
            ],
            catch_exceptions=False,
        )
    return cli_result.exit_code, mock_saga.call_args.kwargs["face"]


def test_create_model_nano2_reaches_saga(tmp_path: Path) -> None:
    code, face = _invoke_with_model(tmp_path, "nano2")
    assert code == 0
    assert face.model == "nano2"


def test_create_model_nanopro_reaches_saga(tmp_path: Path) -> None:
    code, face = _invoke_with_model(tmp_path, "nanopro")
    assert code == 0
    assert face.model == "nanopro"


# ---------------------------------------------------------------------------
# --format-prompt reaches the saga
# ---------------------------------------------------------------------------


def _invoke_with_format_flag(tmp_path: Path, *, flag: bool) -> tuple[int, object]:
    """Run create with/without --format-prompt; return (exit_code, format_prompt kwarg)."""
    result = _make_result()
    mock_settings = MagicMock()
    mock_settings.flow_host = "labs.google"  # the labs saga (#1587 routes the rest)
    mock_settings.headless = True
    mock_settings.resolved_db_path.return_value = tmp_path / "gflow.db"
    mock_settings.history_prompts = "hash"

    mock_recorder = MagicMock()
    mock_client_cm = MagicMock()
    mock_client_cm.__aenter__ = AsyncMock(return_value=AsyncMock())
    mock_client_cm.__aexit__ = AsyncMock(return_value=False)

    args = ["create", "--project", "proj-1", "--name", "Knight", "--face-prompt", "knight"]
    if flag:
        args.append("--format-prompt")

    with (
        patch(_GET_SETTINGS, return_value=mock_settings),
        patch(_RESOLVE_PROFILE, return_value="default"),
        patch(_MAKE_PROVIDER_DIR, return_value=tmp_path / "profiles" / "default"),
        patch(_CLIENT, return_value=mock_client_cm),
        patch(_RECORDER_OPEN, return_value=mock_recorder),
        patch(_SAGA, new=AsyncMock(return_value=result)) as mock_saga,
    ):
        runner = CliRunner()
        cli_result = runner.invoke(character, args)

    kwarg = mock_saga.call_args.kwargs["format_prompt"] if mock_saga.call_args else None
    return cli_result.exit_code, kwarg


def test_create_format_prompt_defaults_off(tmp_path: Path) -> None:
    """Without the flag the prompt is submitted as typed."""
    code, format_prompt = _invoke_with_format_flag(tmp_path, flag=False)
    assert code == 0
    assert format_prompt is False


def test_create_format_prompt_flag_forwarded(tmp_path: Path) -> None:
    """--format-prompt is forwarded to the saga."""
    code, format_prompt = _invoke_with_format_flag(tmp_path, flag=True)
    assert code == 0
    assert format_prompt is True


# ---------------------------------------------------------------------------
# --image / --body-image: build a character from local files (#639)
# ---------------------------------------------------------------------------

_FILES_SAGA = "gflow_cli.cli_character.character_create_from_files"


def _jpeg(path: Path) -> Path:
    from PIL import Image

    Image.new("RGB", (72, 128), (90, 60, 40)).save(path)
    return path


def _invoke_files(tmp_path: Path, *extra: str) -> tuple[object, AsyncMock, AsyncMock]:
    settings = MagicMock(headless=True, history_prompts="hash")
    client_cm = MagicMock()
    client_cm.__aenter__ = AsyncMock(return_value=AsyncMock())
    client_cm.__aexit__ = AsyncMock(return_value=False)
    with (
        patch(_GET_SETTINGS, return_value=settings),
        patch(_RESOLVE_PROFILE, return_value="default"),
        patch(_MAKE_PROVIDER_DIR, return_value=tmp_path / "profiles" / "default"),
        patch(_CLIENT, return_value=client_cm),
        patch(_RECORDER_OPEN, return_value=MagicMock()),
        patch(_FILES_SAGA, new=AsyncMock(return_value=_make_result())) as files_saga,
        patch(_SAGA, new=AsyncMock(return_value=_make_result())) as prompt_saga,
    ):
        out = CliRunner().invoke(
            character, ["create", "--project", "proj-1", "--name", "Nora", *extra]
        )
    return out, files_saga, prompt_saga


def test_create_from_files_routes_to_the_files_saga(tmp_path: Path) -> None:
    face, body = _jpeg(tmp_path / "face.jpg"), _jpeg(tmp_path / "body.jpg")

    out, files_saga, prompt_saga = _invoke_files(
        tmp_path,
        "--image",
        str(face),
        "--body-image",
        str(body),
        "--voice",
        "aoede",
        "--personality",
        "calm",
    )

    assert out.exit_code == 0, out.output  # type: ignore[attr-defined]
    prompt_saga.assert_not_awaited()
    kwargs = files_saga.await_args.kwargs
    assert (kwargs["portrait"], kwargs["body"], kwargs["voice"], kwargs["personality"]) == (
        face,
        body,
        "Aoede",
        "calm",
    )
    assert "Character created" in out.output  # type: ignore[attr-defined]


def test_create_from_files_emits_the_same_json_as_a_generated_create(tmp_path: Path) -> None:
    face = _jpeg(tmp_path / "face.jpg")
    out, _, _ = _invoke_files(tmp_path, "--image", str(face), "--json")
    assert out.exit_code == 0, out.output  # type: ignore[attr-defined]
    payload = json.loads(out.output)  # type: ignore[attr-defined]
    assert payload["status"] == "ok"
    assert payload["character"]["entity_id"] == _make_result().entity_id


def test_create_from_files_prints_only_the_id_with_output_id(tmp_path: Path) -> None:
    face = _jpeg(tmp_path / "face.jpg")
    out, _, _ = _invoke_files(tmp_path, "--image", str(face), "-o", "id")
    assert out.exit_code == 0, out.output  # type: ignore[attr-defined]
    assert out.output.strip() == _make_result().entity_id  # type: ignore[attr-defined]


def test_image_or_face_prompt_is_required(tmp_path: Path) -> None:
    out, files_saga, prompt_saga = _invoke_files(tmp_path)
    assert out.exit_code == 2  # type: ignore[attr-defined]
    assert "--face-prompt or --image" in out.output  # type: ignore[attr-defined]
    files_saga.assert_not_awaited()
    prompt_saga.assert_not_awaited()


def test_image_and_face_prompt_are_exclusive(tmp_path: Path) -> None:
    face = _jpeg(tmp_path / "face.jpg")
    out, files_saga, _ = _invoke_files(tmp_path, "--image", str(face), "--face-prompt", "a knight")
    assert out.exit_code == 2  # type: ignore[attr-defined]
    files_saga.assert_not_awaited()


def test_a_body_prompt_cannot_ride_on_a_file_built_character(tmp_path: Path) -> None:
    face = _jpeg(tmp_path / "face.jpg")
    out, files_saga, _ = _invoke_files(tmp_path, "--image", str(face), "--body-prompt", "armor")
    assert out.exit_code == 2  # type: ignore[attr-defined]
    assert "--body-image" in out.output  # type: ignore[attr-defined]
    files_saga.assert_not_awaited()


@pytest.mark.parametrize("flag", ["--image", "--body-image"])
def test_a_repeated_image_option_is_a_usage_error_not_a_silent_last_wins(
    tmp_path: Path, flag: str
) -> None:
    # #1385: Click kept only the last value, so a second --body-image was silently dropped.
    face, a, b = (_jpeg(tmp_path / f"{n}.jpg") for n in ("face", "a", "b"))
    base = [] if flag == "--image" else ["--image", str(face)]
    out, files_saga, _ = _invoke_files(tmp_path, *base, flag, str(a), flag, str(b))
    assert out.exit_code == 2, out.output  # type: ignore[attr-defined]
    assert f"{flag} given more than once" in out.output  # type: ignore[attr-defined]
    files_saga.assert_not_awaited()


def test_a_body_image_needs_a_portrait_image(tmp_path: Path) -> None:
    body = _jpeg(tmp_path / "body.jpg")
    out, files_saga, prompt_saga = _invoke_files(
        tmp_path, "--face-prompt", "x", "--body-image", str(body)
    )
    assert out.exit_code == 2  # type: ignore[attr-defined]
    files_saga.assert_not_awaited()
    prompt_saga.assert_not_awaited()


def test_generation_only_flags_are_refused_with_files(tmp_path: Path) -> None:
    face = _jpeg(tmp_path / "face.jpg")
    for flags in (["--format-prompt"], ["--model", "nanopro"], ["--locale", "fr"]):
        out, files_saga, _ = _invoke_files(tmp_path, "--image", str(face), *flags)
        assert out.exit_code == 2, flags  # type: ignore[attr-defined]
        files_saga.assert_not_awaited()


def test_a_missing_image_file_is_a_usage_error(tmp_path: Path) -> None:
    out, files_saga, _ = _invoke_files(tmp_path, "--image", str(tmp_path / "nope.jpg"))
    assert out.exit_code == 2  # type: ignore[attr-defined]
    files_saga.assert_not_awaited()


def test_a_blank_name_is_refused_before_any_client(tmp_path: Path) -> None:
    face = _jpeg(tmp_path / "face.jpg")
    out, files_saga, _ = _invoke_files(tmp_path, "--image", str(face), "--name", "   ")
    assert out.exit_code == 2  # type: ignore[attr-defined]
    assert "name must not be empty" in out.output  # type: ignore[attr-defined]
    files_saga.assert_not_awaited()


def test_canonical_voice_is_case_and_space_insensitive() -> None:
    from gflow_cli.api.character import canonical_voice

    assert canonical_voice("  aOEDE ") == "Aoede"
    assert canonical_voice("Nobody") is None


# ---------------------------------------------------------------------------
# --face-prompt on flow.google.com: the character editor generates it (#1587)
# ---------------------------------------------------------------------------

_PROMPTS_SAGA = "gflow_cli.cli_character.character_create_from_prompts"


def _invoke_prompts(
    tmp_path: Path, *extra: str, flow_host: str = "auto"
) -> tuple[object, AsyncMock, AsyncMock]:
    settings = MagicMock(headless=True, history_prompts="hash", flow_host=flow_host)
    client_cm = MagicMock()
    client_cm.__aenter__ = AsyncMock(return_value=AsyncMock())
    client_cm.__aexit__ = AsyncMock(return_value=False)
    with (
        patch(_GET_SETTINGS, return_value=settings),
        patch(_RESOLVE_PROFILE, return_value="default"),
        patch(_MAKE_PROVIDER_DIR, return_value=tmp_path / "profiles" / "default"),
        patch(_CLIENT, return_value=client_cm),
        patch(_RECORDER_OPEN, return_value=MagicMock()),
        patch(_PROMPTS_SAGA, new=AsyncMock(return_value=_make_result())) as prompts_saga,
        patch(_SAGA, new=AsyncMock(return_value=_make_result())) as labs_saga,
    ):
        out = CliRunner().invoke(
            character,
            ["create", "--project", "proj-1", "--name", "Nora", "--face-prompt", "a face", *extra],
        )
    return out, prompts_saga, labs_saga


@pytest.mark.parametrize("flow_host", ["auto", "flow.google.com"])
def test_a_face_prompt_goes_to_the_editor_unless_labs_is_pinned(
    tmp_path: Path, flow_host: str
) -> None:
    out, prompts_saga, labs_saga = _invoke_prompts(
        tmp_path, "--body-prompt", "red coat", "--voice", "aoede", flow_host=flow_host
    )
    assert out.exit_code == 0, out.output  # type: ignore[attr-defined]
    labs_saga.assert_not_awaited()
    kwargs = prompts_saga.await_args.kwargs
    assert (kwargs["face_prompt"], kwargs["body_prompt"], kwargs["voice"]) == (
        "a face",
        "red coat",
        "Aoede",
    )


def test_labs_pinned_keeps_the_labs_saga(tmp_path: Path) -> None:
    out, prompts_saga, labs_saga = _invoke_prompts(tmp_path, flow_host="labs.google")
    assert out.exit_code == 0, out.output  # type: ignore[attr-defined]
    prompts_saga.assert_not_awaited()
    labs_saga.assert_awaited_once()


def test_the_default_model_named_explicitly_is_accepted(tmp_path: Path) -> None:
    out, prompts_saga, _ = _invoke_prompts(tmp_path, "--model", "nano2")
    assert out.exit_code == 0, out.output  # type: ignore[attr-defined]
    prompts_saga.assert_awaited_once()


@pytest.mark.parametrize(
    ("extra", "named"),
    [
        (("--model", "nanopro"), "--model nanopro"),
    ],
)
def test_unavailable_model_exits_36_before_anything_is_created(
    tmp_path: Path, extra: tuple[str, ...], named: str
) -> None:
    out, prompts_saga, labs_saga = _invoke_prompts(tmp_path, *extra, "--json")
    assert out.exit_code == 36, out.output  # type: ignore[attr-defined]
    prompts_saga.assert_not_awaited()
    labs_saga.assert_not_awaited()
    text: str = out.stdout  # type: ignore[attr-defined]
    error = json.loads(text[text.index("{\n") :])["error"]  # a structlog line comes first
    assert named in error["detail"]
    assert "choose a model offered" in error["remediation_hint"]
    assert error["charged"] == "no"


def test_format_prompt_and_locale_reach_the_migrated_create_saga(tmp_path: Path) -> None:
    out, prompts_saga, labs_saga = _invoke_prompts(
        tmp_path, "--format-prompt", "--locale", "pt-BR", "--json"
    )
    assert out.exit_code == 0, out.output  # type: ignore[attr-defined]
    labs_saga.assert_not_awaited()
    assert prompts_saga.await_args.kwargs["format_prompt"] is True
    assert prompts_saga.await_args.kwargs["locale"] == "pt-BR"


@pytest.mark.parametrize("locale", [" ", "-", "not_a_locale!"])
def test_invalid_locale_is_a_usage_error(locale: str) -> None:
    with patch(_CLIENT, side_effect=AssertionError("invalid locale must be rejected first")):
        out = CliRunner().invoke(
            character,
            [
                "create",
                "--project",
                "proj-1",
                "--name",
                "Nora",
                "--face-prompt",
                "face",
                "--locale",
                locale,
            ],
        )
    assert out.exit_code == 2, out.output
    assert "--locale" in out.output


def test_locale_help_describes_the_omitted_flow_parameter() -> None:
    out = CliRunner().invoke(character, ["create", "--help"])
    assert "flow.google.com receives no hl parameter" in out.output
    assert "resolved live" not in out.output


def test_locale_underscores_are_normalised_before_the_saga(tmp_path: Path) -> None:
    out, prompts_saga, labs_saga = _invoke_prompts(tmp_path, "--locale", "pt_BR")
    assert out.exit_code == 0, out.output
    labs_saga.assert_not_awaited()
    assert prompts_saga.await_args.kwargs["locale"] == "pt-BR"


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_face_prompt_is_a_usage_error(blank: str) -> None:
    out = CliRunner().invoke(
        character, ["create", "--project", "proj-1", "--name", "Nora", "--face-prompt", blank]
    )
    assert out.exit_code == 2, out.output
    assert "--face-prompt" in out.output


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_body_prompt_is_a_usage_error_before_any_client(blank: str) -> None:
    with patch(_CLIENT, side_effect=AssertionError("no client for a blank body prompt")):
        out = CliRunner().invoke(
            character,
            [
                "create",
                "--project",
                "proj-1",
                "--name",
                "Nora",
                "--face-prompt",
                "a portrait",
                "--body-prompt",
                blank,
            ],
        )
    assert out.exit_code == 2, out.output
    assert "--body-prompt" in out.output
