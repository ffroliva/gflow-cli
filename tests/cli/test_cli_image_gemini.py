"""CLI routing tests for the Gemini image provider."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from gflow_cli.api.dto import GeneratedImage
from gflow_cli.api.image import ImageRef
from gflow_cli.cli import main
from gflow_cli.cli_image_gemini import browser_visibility_was_set
from gflow_cli.errors import ConfigurationError


def test_t2i_gemini_routes_without_a_flow_profile(tmp_path: Path, monkeypatch: Any) -> None:
    home = tmp_path / "empty-home"
    home.mkdir()
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", lambda _s: object())

    async def generated(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(images=[], saved_paths=[], warnings=[], error=None)

    monkeypatch.setattr("gflow_cli.cli_image_gemini.generate_api_images", generated)
    result = CliRunner().invoke(
        main, ["image", "t2i", "a blue bird", "--provider", "gemini", "--json"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["provider"] == "gemini"
    assert payload["route"] == "api"
    assert payload["project_id"] is None


def test_browser_visibility_is_unset_without_click_context() -> None:
    assert browser_visibility_was_set() is False


def test_t2i_gemini_prints_saved_path_and_warning_in_table_mode(monkeypatch: Any) -> None:
    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", lambda _s: object())

    async def generated(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(
            images=[],
            saved_paths=[Path("generated.png")],
            warnings=[{"type": "catalog_not_updated", "message": "catalog stale"}],
            error=None,
        )

    monkeypatch.setattr("gflow_cli.cli_image_gemini.generate_api_images", generated)
    result = CliRunner().invoke(main, ["image", "t2i", "bird", "--provider", "gemini"])

    assert result.exit_code == 0, result.output
    assert "Saved: generated.png" in result.output
    assert "catalog stale" in result.output


def test_t2i_gemini_prints_ids_in_id_mode(monkeypatch: Any) -> None:
    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", lambda _s: object())
    image = GeneratedImage(
        media_name="generated-image",
        workflow_id="workflow-1",
        seed=1,
        prompt="bird",
        model_name_type="nano2",
        aspect_ratio="IMAGE_ASPECT_RATIO_SQUARE",
        fife_url="https://example.invalid/image.png",
        dimensions=(512, 512),
    )

    async def generated(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(images=[image], saved_paths=[], warnings=[], error=None)

    monkeypatch.setattr("gflow_cli.cli_image_gemini.generate_api_images", generated)
    result = CliRunner().invoke(main, ["image", "t2i", "bird", "--provider", "gemini", "-o", "id"])

    assert result.exit_code == 0, result.output
    assert result.output.strip() == "generated-image"


def test_t2i_gemini_passes_count_and_output_paths(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", lambda _s: object())
    seen: dict[str, Any] = {}

    async def generated(_provider: Any, _request: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return SimpleNamespace(images=[], saved_paths=[], warnings=[], error=None)

    monkeypatch.setattr("gflow_cli.cli_image_gemini.generate_api_images", generated)
    output_dir = tmp_path / "images"
    output_file = tmp_path / "one.png"
    result = CliRunner().invoke(
        main,
        [
            "image",
            "t2i",
            "bird",
            "--provider",
            "gemini",
            "--count",
            "4",
            "--out",
            str(output_dir),
            "--out-file",
            str(output_file),
        ],
    )
    assert result.exit_code == 0, result.output
    assert seen["count"] == 4
    assert seen["out"] == output_dir
    assert seen["output_file"] == output_file


def test_t2i_gemini_rejects_count_outside_supported_range(monkeypatch: Any) -> None:
    called = False

    def provider(_settings: Any) -> object:
        nonlocal called
        called = True
        return object()

    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", provider)
    for count in ("0", "5"):
        result = CliRunner().invoke(
            main,
            ["image", "t2i", "bird", "--provider", "gemini", "--count", count],
        )
        assert result.exit_code == 2
        assert not called


def test_gemini_refuses_explicit_project_before_provider_call(
    monkeypatch: Any,
) -> None:
    called = False

    def provider(_settings: Any) -> object:
        nonlocal called
        called = True
        return object()

    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", provider, raising=False)
    result = CliRunner().invoke(
        main,
        ["image", "t2i", "a blue bird", "--provider", "gemini", "--project", "abc"],
    )
    assert result.exit_code == 11
    assert "--project" in result.output
    assert not called


def test_gemini_refuses_browser_visibility_before_provider_call(monkeypatch: Any) -> None:
    called = False

    def provider(_settings: Any) -> object:
        nonlocal called
        called = True
        return object()

    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", provider)
    # The option writes GFLOW_CLI_BROWSER_VISIBILITY; keep it from reaching later tests.
    with patch.dict(os.environ):
        result = CliRunner().invoke(
            main,
            [
                "image",
                "t2i",
                "a blue bird",
                "--provider",
                "gemini",
                "--browser-visibility",
                "headed",
            ],
        )
    assert result.exit_code == 11
    assert "--browser-visibility" in result.output
    assert not called


def test_image_generate_gemini_uses_t2i_provider_path(monkeypatch: Any) -> None:
    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", lambda _s: object())

    async def generated(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(images=[], saved_paths=[], warnings=[], error=None)

    monkeypatch.setattr("gflow_cli.cli_image_gemini.generate_api_images", generated)
    result = CliRunner().invoke(
        main,
        ["image", "generate", "a blue bird", "--provider", "gemini", "--json"],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["provider"] == "gemini"


def test_t2i_gemini_without_key_exits_configuration_error(tmp_path: Path, monkeypatch: Any) -> None:
    home = tmp_path / "empty-home"
    home.mkdir()
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.delenv("GFLOW_CLI_GEMINI_MEDIA_API_KEY", raising=False)
    result = CliRunner().invoke(main, ["image", "t2i", "a blue bird", "--provider", "gemini"])
    assert result.exit_code == 11
    assert "GFLOW_CLI_GEMINI_MEDIA_API_KEY" in result.output


def test_gemini_partial_result_exits_80_with_failure_charge(monkeypatch: Any) -> None:
    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", lambda _s: object())
    failure = ConfigurationError("second image failed")
    failure.charged = "maybe"
    failure.next_action = "reconcile"

    async def generated(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(
            requested=2,
            images=[
                GeneratedImage(
                    media_name="image-1",
                    workflow_id="workflow-1",
                    seed=1,
                    prompt="a blue bird",
                    model_name_type="nano2",
                    aspect_ratio="IMAGE_ASPECT_RATIO_SQUARE",
                    fife_url="https://example.invalid/image.png",
                    dimensions=(512, 512),
                )
            ],
            saved_paths=[Path("saved.png")],
            warnings=[{"code": "saved-image-warning"}],
            error=failure,
        )

    monkeypatch.setattr("gflow_cli.cli_image_gemini.generate_api_images", generated)
    result = CliRunner().invoke(
        main,
        ["image", "t2i", "a blue bird", "--provider", "gemini", "--json", "-n", "2"],
    )
    assert result.exit_code == 80
    payload = json.loads(result.output)
    assert payload["charged"] == "maybe"
    assert payload["next_action"] == "reconcile"
    assert payload["status"] == "ok"
    assert (payload["partial"], payload["requested"], payload["returned"]) == (True, 2, 1)
    assert {"code": "saved-image-warning"} in payload["warnings"]


def test_gemini_partial_result_prints_saved_path_in_table_mode(monkeypatch: Any) -> None:
    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", lambda _s: object())
    image = GeneratedImage(
        media_name="image-1",
        workflow_id="workflow-1",
        seed=1,
        prompt="bird",
        model_name_type="nano2",
        aspect_ratio="IMAGE_ASPECT_RATIO_SQUARE",
        fife_url="https://example.invalid/image.png",
        dimensions=(512, 512),
    )
    failure = ConfigurationError(
        "second image failed",
        charged="yes",
        next_action="reconcile",
        remediation_hint="1 of 2 images were billed and saved; ask only for the missing ones.",
    )

    async def generated(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(
            requested=2, images=[image], saved_paths=[Path("saved.png")], warnings=[], error=failure
        )

    monkeypatch.setattr("gflow_cli.cli_image_gemini.generate_api_images", generated)
    result = CliRunner().invoke(main, ["image", "t2i", "bird", "--provider", "gemini", "-n", "2"])
    assert result.exit_code == 80
    assert "Saved: saved.png" in result.output
    assert "second image failed" in result.output
    assert "charged: yes; next action: reconcile" in result.output
    # A terminal user sees the advice, not only the JSON reader.
    assert "ask only for the missing ones" in result.output


def test_gemini_partial_result_prints_ids_in_id_mode(monkeypatch: Any) -> None:
    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", lambda _s: object())
    image = GeneratedImage(
        media_name="image-1",
        workflow_id="workflow-1",
        seed=1,
        prompt="bird",
        model_name_type="nano2",
        aspect_ratio="IMAGE_ASPECT_RATIO_SQUARE",
        fife_url="https://example.invalid/image.png",
        dimensions=(512, 512),
    )
    failure = ConfigurationError("second image failed", charged="maybe", next_action="reconcile")

    async def generated(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(
            requested=2, images=[image], saved_paths=[Path("saved.png")], warnings=[], error=failure
        )

    monkeypatch.setattr("gflow_cli.cli_image_gemini.generate_api_images", generated)
    result = CliRunner().invoke(
        main, ["image", "t2i", "bird", "--provider", "gemini", "-o", "id", "-n", "2"]
    )
    assert result.exit_code == 80
    assert "image-1" in result.output
    assert "second image failed" in result.output
    assert "charged: maybe; next action: reconcile" in result.output


def test_i2i_gemini_passes_media_id_refs_to_the_use_case(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", lambda _s: object())
    seen: dict[str, Any] = {}

    async def generated(_provider: Any, request: Any, **kwargs: Any) -> Any:
        seen.update(request=request, **kwargs)
        return SimpleNamespace(images=[], saved_paths=[], warnings=[], error=None)

    monkeypatch.setattr("gflow_cli.cli_image_gemini.generate_api_images", generated)
    media_id = "123e4567-e89b-12d3-a456-426614174000"
    ref_path = tmp_path / "ref.png"
    ref_path.touch()
    result = CliRunner().invoke(
        main,
        [
            "image",
            "i2i",
            "make it blue",
            "--ref",
            media_id,
            "--ref",
            str(ref_path),
            "--provider",
            "gemini",
        ],
    )
    assert result.exit_code == 0, result.output
    assert seen["request"].refs == (ImageRef(media_id),)
    assert seen["request"].ref_paths == (ref_path,)


def test_gemini_refusal_with_json_emits_the_error_envelope(monkeypatch: Any) -> None:
    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", lambda _s: object())
    constructor_options: list[dict[str, Any]] = []
    original_error = ConfigurationError

    def make_error(detail: str, **options: Any) -> ConfigurationError:
        constructor_options.append(options)
        return original_error(detail, **options)

    monkeypatch.setattr("gflow_cli.cli_image_gemini.ConfigurationError", make_error)
    result = CliRunner().invoke(
        main,
        ["image", "t2i", "--stdin", "--provider", "gemini", "--json"],
        input="one\n",
    )
    assert result.exit_code == 11
    payload = json.loads(result.output[result.output.find("\n") + 1 :])
    assert payload["status"] == "fail"
    assert payload["error"]["class"] == "ConfigurationError"
    assert payload["error"]["charged"] == "no"
    assert payload["error"]["next_action"] == "fix_input"
    assert constructor_options[-1] == {"charged": "no", "next_action": "fix_input"}
    assert "--stdin" in payload["error"]["detail"]


def test_gemini_ctrl_c_says_the_call_may_have_been_charged(monkeypatch: Any) -> None:
    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", lambda _s: object())

    async def cancelled(*_args: Any, **_kwargs: Any) -> Any:
        import asyncio

        raise asyncio.CancelledError

    monkeypatch.setattr("gflow_cli.cli_image_gemini.generate_api_images", cancelled)
    result = CliRunner().invoke(main, ["image", "t2i", "a blue bird", "--provider", "gemini"])
    assert result.exit_code != 0
    assert "may have been charged" in result.output


def test_gemini_keyboard_interrupt_exits_130_with_charge_warning(monkeypatch: Any) -> None:
    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", lambda _s: object())

    async def interrupted(*_args: Any, **_kwargs: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr("gflow_cli.cli_image_gemini.generate_api_images", interrupted)
    result = CliRunner().invoke(main, ["image", "t2i", "a blue bird", "--provider", "gemini"])
    assert result.exit_code == 130
    assert "may have been charged" in result.output


_MEDIA_ID = "00000000-0000-4000-8000-000000000001"


def _fail_envelope(output: str) -> dict[str, Any]:
    """The `--json` failure document, skipping any log line printed before it."""
    decoder = json.JSONDecoder()
    for index, char in enumerate(output):
        if char != "{":
            continue
        try:
            document, _ = decoder.raw_decode(output, index)
        except ValueError:
            continue
        if isinstance(document, dict) and document.get("status") == "fail":
            return document
    raise AssertionError(f"no --json failure envelope in: {output!r}")


@pytest.mark.parametrize(
    "args",
    [
        ["image", "t2i", "", "--provider", "gemini"],
        ["image", "t2i", "   ", "--provider", "gemini"],
        [
            "image",
            "i2i",
            "",
            "--ref",
            "00000000-0000-4000-8000-000000000001",
            "--provider",
            "gemini",
        ],
    ],
)
def test_gemini_empty_prompt_is_a_typed_refusal(monkeypatch: Any, args: list[str]) -> None:
    called = False

    def provider(_settings: Any) -> object:
        nonlocal called
        called = True
        return object()

    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", provider)
    result = CliRunner().invoke(main, [*args, "--json"])

    assert result.exit_code == 11, result.output
    error = _fail_envelope(result.output)["error"]
    assert error["class"] == "ConfigurationError"
    assert (error["charged"], error["next_action"]) == ("no", "fix_input")
    assert not called


@pytest.mark.parametrize("command", ["t2i", "i2i"])
def test_gemini_refuses_resolution_before_any_provider_call(monkeypatch: Any, command: str) -> None:
    """--resolution drives Flow's settings pane; Gemini has no such control."""
    called = False

    def provider(_settings: Any) -> object:
        nonlocal called
        called = True
        return object()

    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", provider)
    ref = ["--ref", "00000000-0000-4000-8000-000000000001"] if command == "i2i" else []
    result = CliRunner().invoke(
        main,
        ["image", command, "a red boat", *ref, "--provider", "gemini", "--model", "nano3"]
        + ["--resolution", "2k", "--json"],
    )

    assert result.exit_code == 11, result.output
    assert "--resolution is not available with --provider gemini" in result.output
    assert not called


def test_i2i_gemini_sends_mixed_references_in_typed_order(monkeypatch: Any, tmp_path: Path) -> None:
    import hashlib

    from gflow_cli.config import reset_settings
    from gflow_cli.data.models import AssetRecord, LocalFileRecord
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.data.store import DataStore
    from gflow_cli.services.image_ports import ImageResult
    from tests.mcp.openai_fakes import PNG

    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(tmp_path / "gflow.db"))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path / "out"))
    reset_settings()
    catalogued, style = PNG + b"catalogued", PNG + b"style"
    stored = tmp_path / "catalogued.png"
    stored.write_bytes(catalogued)
    style_path = tmp_path / "style.png"
    style_path.write_bytes(style)
    with DataStore.open(tmp_path / "gflow.db") as store:
        repo = DataRepository(store)
        repo.upsert_profile("default", tmp_path / "profile_default")
        repo.upsert_asset(
            AssetRecord.minimal_image(
                id="flow-asset",
                profile_name="default",
                flow_project_id=None,
                flow_media_id=_MEDIA_ID,
            )
        )
        repo.upsert_local_file(
            LocalFileRecord(
                id="flow-file",
                profile_name="default",
                asset_id="flow-asset",
                path=stored.resolve(),
                media_type="image/png",
                bytes=len(catalogued),
                sha256=hashlib.sha256(catalogued).hexdigest(),
            )
        )
    calls: list[Any] = []

    class Provider:
        async def generate(self, call: Any) -> ImageResult:
            calls.append(call)
            return ImageResult(PNG, "image/png", "interaction-order", {})

    monkeypatch.setattr("gflow_cli.cli_image_gemini.gemini_image_provider", lambda _s: Provider())
    result = CliRunner().invoke(
        main,
        [
            "image",
            "i2i",
            "make it blue",
            "--ref",
            _MEDIA_ID,
            "--ref",
            str(style_path),
            "--provider",
            "gemini",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    [call] = calls
    assert [ref.data for ref in call.references] == [catalogued, style]


@pytest.mark.parametrize("command", ["t2i", "i2i", "generate"])
def test_provider_help_says_gemini_is_billed_to_the_api_key(command: str) -> None:
    result = CliRunner().invoke(main, ["image", command, "--help"], terminal_width=200)

    assert result.exit_code == 0, result.output
    assert "Gemini is billed to your API key." in " ".join(result.output.split())
