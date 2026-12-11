"""``gflow_character_create``: the MCP twin of ``character create`` (#639, #691, #1587)."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from gflow_cli.api.character import CharacterCreateResult
from gflow_cli.errors import ConfigurationError
from gflow_cli.mcp import character_tools
from gflow_cli.mcp import server as mcp_server
from gflow_cli.mcp import tools as mcp_tools

_PROJECT = "00000000-0000-4000-8000-000000000003"
_CREATED = CharacterCreateResult(
    entity_id="new-entity",
    project_id=_PROJECT,
    workflow_ids=("w0", "w1"),
    primary_media_ids=("m0", "m1"),
    name="Nora",
    voice="Aoede",
    image_paths=(),
)


@pytest.fixture
def _no_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    async def always_allow() -> bool:
        return True

    monkeypatch.setattr(mcp_tools._rate_limiter, "acquire", always_allow)  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(mcp_tools, "_resolve_and_validate_profile", lambda p: "testprofile")


def _client() -> Any:
    ctx = AsyncMock()
    ctx.__aenter__.return_value = AsyncMock()
    ctx.__aexit__.return_value = False
    return ctx


@pytest.mark.usefixtures("_no_rate_limit")
async def test_builds_from_files_with_a_canonical_voice(tmp_path: Path) -> None:
    (tmp_path / "f.jpg").write_bytes(b"x")
    (tmp_path / "b.jpg").write_bytes(b"x")
    service = AsyncMock(return_value=_CREATED)
    recorder = MagicMock()
    with (
        patch.object(character_tools, "FlowApiClient", return_value=_client()),
        patch.object(character_tools, "character_create_from_files", service),
        patch.object(character_tools.OperationRecorder, "open", return_value=recorder),
    ):
        result = await character_tools.gflow_character_create(
            project=_PROJECT,
            name="Nora",
            image=str(tmp_path / "f.jpg"),
            body_image=str(tmp_path / "b.jpg"),
            voice="aoede",
            personality="calm",
        )
    assert result["status"] == "ok"
    assert result["character"]["entity_id"] == "new-entity"
    assert result["character"]["workflow_ids"] == ["w0", "w1"]
    kwargs = service.await_args.kwargs
    assert (kwargs["voice"], kwargs["body"], kwargs["portrait"], kwargs["personality"]) == (
        "Aoede",
        (tmp_path / "b.jpg").resolve(),
        (tmp_path / "f.jpg").resolve(),
        "calm",
    )
    assert kwargs["profile_name"] == "testprofile"
    recorder.close.assert_called_once()


@pytest.mark.usefixtures("_no_rate_limit")
@pytest.mark.parametrize("option", [{"format_prompt": True}, {"locale": "pt-BR"}])
async def test_prompt_options_are_refused_for_file_sources(
    tmp_path: Path, option: dict[str, Any]
) -> None:
    portrait = tmp_path / "face.png"
    portrait.write_bytes(b"x")
    with patch.object(character_tools, "FlowApiClient", side_effect=AssertionError):
        result = await character_tools.gflow_character_create(
            project=_PROJECT, name="Nora", image=str(portrait), **option
        )
    assert result["status"] == "error"
    assert result["error"]["title"] == "Invalid Character Source"


@pytest.mark.usefixtures("_no_rate_limit")
async def test_refuses_an_unknown_voice_before_any_browser(tmp_path: Path) -> None:
    (tmp_path / "x.jpg").write_bytes(b"x")

    def explode(*_: Any, **__: Any) -> Any:
        raise AssertionError("an unknown voice must be refused before a client opens")

    with patch.object(character_tools, "FlowApiClient", explode):
        result = await character_tools.gflow_character_create(
            project=_PROJECT, name="Nora", image=str(tmp_path / "x.jpg"), voice="NotAVoice"
        )
    assert result["status"] == "error"
    assert "gflow_character_voices" in result["error"]["detail"]


@pytest.mark.usefixtures("_no_rate_limit")
@pytest.mark.parametrize("locale", [" ", "-", "not_a_locale!"])
async def test_invalid_locale_is_a_bad_parameter(locale: str) -> None:
    result = await character_tools.gflow_character_create(
        project=_PROJECT,
        name="Nora",
        face_prompt="portrait",
        locale=locale,
    )
    assert result["status"] == "error"
    assert result["error"]["title"] == "Invalid Locale"


@pytest.mark.usefixtures("_no_rate_limit")
async def test_locale_underscores_are_normalised_before_the_saga() -> None:
    service = AsyncMock(return_value=_CREATED)
    with (
        patch.object(character_tools, "FlowApiClient", return_value=_client()),
        patch.object(character_tools, "character_create_from_prompts", service),
        patch.object(character_tools.OperationRecorder, "open", return_value=MagicMock()),
    ):
        result = await character_tools.gflow_character_create(
            project=_PROJECT, name="Nora", face_prompt="portrait", locale="pt_BR"
        )
    assert result["status"] == "ok"
    assert service.await_args.kwargs["locale"] == "pt-BR"


@pytest.mark.usefixtures("_no_rate_limit")
async def test_the_image_consent_dialog_reaches_the_caller_as_consent(tmp_path: Path) -> None:
    """#1496 scenario 17: an image tool hitting Flow's consent dialog returns exit 46's
    envelope, so the agent asks the account owner instead of fixing its input."""
    from gflow_cli.api.transports._mc_upload_consent import upload_terms_remediation
    from gflow_cli.errors import UploadConsentRequiredError

    (tmp_path / "face.png").write_bytes(b"x")
    err = UploadConsentRequiredError(remediation_hint=upload_terms_remediation("image"))
    with (
        patch.object(character_tools, "FlowApiClient", return_value=_client()),
        patch.object(character_tools, "character_create_from_files", AsyncMock(side_effect=err)),
        patch.object(character_tools.OperationRecorder, "open", return_value=MagicMock()),
    ):
        result = await character_tools.gflow_character_create(
            project=_PROJECT, name="Nora", image=str(tmp_path / "face.png")
        )
    assert result["status"] == "error"
    assert result["error"]["type"].endswith("/upload-consent-required")
    assert result["error"]["next_action"] == "consent"
    assert "once per account" in result["error"]["remediation_hint"]


@pytest.mark.usefixtures("_no_rate_limit")
async def test_a_refused_image_comes_back_as_a_problem_not_a_crash(tmp_path: Path) -> None:
    (tmp_path / "x.txt").write_bytes(b"x")
    service = AsyncMock(side_effect=ConfigurationError(detail="cannot use x.txt"))
    with (
        patch.object(character_tools, "FlowApiClient", return_value=_client()),
        patch.object(character_tools, "character_create_from_files", service),
        patch.object(character_tools.OperationRecorder, "open", return_value=MagicMock()),
    ):
        result = await character_tools.gflow_character_create(
            project=_PROJECT, name="Nora", image=str(tmp_path / "x.txt")
        )
    assert result["status"] == "error"
    assert "x.txt" in result["error"]["detail"]


async def test_a_bad_profile_is_returned_before_any_browser(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "x.jpg").write_bytes(b"x")

    async def always_allow() -> bool:
        return True

    refusal = {"status": "error", "error": {"detail": "unknown profile"}}
    monkeypatch.setattr(mcp_tools._rate_limiter, "acquire", always_allow)  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(mcp_tools, "_resolve_and_validate_profile", lambda p: refusal)
    with patch.object(character_tools, "FlowApiClient", side_effect=AssertionError):
        result = await character_tools.gflow_character_create(
            project=_PROJECT, name="Nora", image=str(tmp_path / "x.jpg"), profile="nobody"
        )
    assert result == refusal


def test_the_tool_is_registered_and_survives_the_no_spend_gate() -> None:
    assert "gflow_character_create" in mcp_server.server._tool_manager._tools  # pyright: ignore[reportPrivateUsage]
    assert "gflow_character_create" not in mcp_server._SPEND_TOOLS  # pyright: ignore[reportPrivateUsage]


_VALID_PROJECT = _PROJECT


@pytest.mark.usefixtures("_no_rate_limit")
@pytest.mark.parametrize(
    ("kwargs", "title"),
    [
        ({"project": "not a project", "name": "Nora"}, "Invalid Project Id"),
        ({"project": _VALID_PROJECT, "name": "   "}, "Invalid Parameter"),
        ({"project": _VALID_PROJECT, "name": "Nora", "image": ""}, "Invalid Image"),
        (
            {"project": _VALID_PROJECT, "name": "Nora", "body_image": "/no/such/body.png"},
            "Invalid Body Image",
        ),
    ],
)
async def test_bad_inputs_are_refused_before_any_browser(
    tmp_path: Path, kwargs: dict[str, Any], title: str
) -> None:
    face = tmp_path / "face.png"
    face.write_bytes(b"x")
    args: dict[str, Any] = {"image": str(face), **kwargs}
    with patch.object(character_tools, "FlowApiClient", side_effect=AssertionError):
        result = await character_tools.gflow_character_create(**args)
    assert result["status"] == "error"
    assert result["error"]["title"] == title


@pytest.mark.usefixtures("_no_rate_limit")
async def test_a_directory_is_not_an_image(tmp_path: Path) -> None:
    with patch.object(character_tools, "FlowApiClient", side_effect=AssertionError):
        result = await character_tools.gflow_character_create(
            project=_VALID_PROJECT, name="Nora", image=str(tmp_path)
        )
    assert result["status"] == "error"


@pytest.mark.usefixtures("_no_rate_limit")
async def test_generates_from_prompts_with_a_canonical_voice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(character_tools, "no_spend_active", lambda: False)
    service = AsyncMock(return_value=_CREATED)
    files = AsyncMock(side_effect=AssertionError)
    with (
        patch.object(character_tools, "FlowApiClient", return_value=_client()),
        patch.object(character_tools, "character_create_from_prompts", service),
        patch.object(character_tools, "character_create_from_files", files),
        patch.object(character_tools.OperationRecorder, "open", return_value=MagicMock()),
    ):
        result = await character_tools.gflow_character_create(
            project=_PROJECT,
            name="Nora",
            face_prompt="a calm face",
            body_prompt="red coat",
            voice="aoede",
            format_prompt=True,
            locale="pt-BR",
        )
    assert result["status"] == "ok"
    assert result["character"]["primary_media_ids"] == ["m0", "m1"]
    kwargs = service.await_args.kwargs
    assert (kwargs["face_prompt"], kwargs["body_prompt"], kwargs["voice"]) == (
        "a calm face",
        "red coat",
        "Aoede",
    )
    assert kwargs["format_prompt"] is True
    assert kwargs["locale"] == "pt-BR"


@pytest.mark.usefixtures("_no_rate_limit")
@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"image": "f.jpg", "face_prompt": "a face"},
        {"face_prompt": "a face", "body_image": "b.jpg"},
        {"image": "f.jpg", "body_prompt": "red coat"},
    ],
)
async def test_a_source_mismatch_is_refused_before_any_browser(kwargs: dict[str, Any]) -> None:
    with patch.object(character_tools, "FlowApiClient", side_effect=AssertionError):
        result = await character_tools.gflow_character_create(
            project=_PROJECT, name="Nora", **kwargs
        )
    assert result["status"] == "error"
    assert result["error"]["title"] == "Invalid Character Source"


@pytest.mark.usefixtures("_no_rate_limit")
async def test_no_spend_refuses_a_face_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(character_tools, "no_spend_active", lambda: True)
    with patch.object(character_tools, "FlowApiClient", side_effect=AssertionError):
        result = await character_tools.gflow_character_create(
            project=_PROJECT, name="Nora", face_prompt="a face"
        )
    assert result["status"] == "error"
    assert result["error"]["title"] == "Generation Disabled"


@pytest.mark.usefixtures("_no_rate_limit")
@pytest.mark.parametrize("blank", ["", "   "])
async def test_a_blank_face_prompt_is_refused_before_any_browser(blank: str) -> None:
    with patch.object(character_tools, "FlowApiClient", side_effect=AssertionError):
        result = await character_tools.gflow_character_create(
            project=_PROJECT, name="Nora", face_prompt=blank
        )
    assert result["status"] == "error"
    assert result["error"]["title"] == "Invalid Character Source"


def test_the_description_names_the_labs_pin() -> None:
    from gflow_cli.mcp.server import server

    tool = server._tool_manager._tools["gflow_character_create"]  # pyright: ignore[reportPrivateUsage]
    assert "GFLOW_CLI_FLOW_HOST=labs.google" in (tool.description or "")


@pytest.mark.usefixtures("_no_rate_limit")
@pytest.mark.parametrize("blank", ["", "   "])
async def test_a_blank_body_prompt_is_refused_before_any_browser(blank: str) -> None:
    with patch.object(character_tools, "FlowApiClient", side_effect=AssertionError):
        result = await character_tools.gflow_character_create(
            project=_PROJECT, name="Nora", face_prompt="a portrait", body_prompt=blank
        )
    assert result["status"] == "error"
    assert result["error"]["title"] == "Invalid Character Source"
