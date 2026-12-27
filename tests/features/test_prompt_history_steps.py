"""Steps for ``prompt_history.feature``: tool chain, recorder and CLI in one path (#2237)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli import _cli_helpers
from gflow_cli.api.dto import GeneratedImage, ProjectInfo
from gflow_cli.api.image import Aspect, GenerateImageRequest, Model
from gflow_cli.cli import main
from gflow_cli.config import reset_settings
from gflow_cli.data.recorder import OperationRecorder
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.tools.expander import ExpansionResult

scenarios("prompt_history.feature")

_IMAGE = GeneratedImage(
    media_name="media-1",
    workflow_id="workflow-1",
    seed=1,
    prompt="as Flow echoes it",
    model_name_type="NARWHAL",
    aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
    fife_url="https://flow-content.google/path",
    dimensions=(1024, 1792),
    media_generation_id="generation-1",
)


@pytest.fixture
def world() -> dict[str, Any]:
    return {"mode": "store"}


@given("prompt history is redacted")
def redacted(world: dict[str, Any]) -> None:
    world["mode"] = "redacted"


@given(parsers.re(r'the tools answer "(?P<first>[^"]+)" and (?:"(?P<second>[^"]+)"|nothing)'))
def tools_answer(monkeypatch: pytest.MonkeyPatch, first: str, second: str | None) -> None:
    replies = iter((first, second))

    def apply(_spec: object, prompt: str, _options: object, **_kwargs: object) -> ExpansionResult:
        text = next(replies)
        return ExpansionResult(prompt, text or prompt, bool(text), None if text else "timeout")

    monkeypatch.setattr(_cli_helpers, "apply_tool", apply)


@when(parsers.parse('an image is generated from "{prompt}" and read back'))
def generate_and_read(
    world: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prompt: str
) -> None:
    sent, original, tool = _cli_helpers.apply_tool_option(
        prompt, ("creative-director", "creative-director"), category="image", quiet=True
    )
    saved = tmp_path / "image.png"
    saved.write_bytes(b"image-bytes")
    db = tmp_path / "gflow.db"
    with DataStore.open(db) as store:
        OperationRecorder(DataRepository(store), prompt_mode=world["mode"]).record_generated_images(
            profile_name="default",
            profile_dir=tmp_path / "profile_default",
            project=ProjectInfo(project_id="p1", title="t"),
            request=GenerateImageRequest(
                prompt=sent,
                aspect=Aspect.PORTRAIT,
                model=Model.NARWHAL,
                original_prompt=original,
                tool=tool,
            ),
            images=[_IMAGE],
            saved_paths=[saved],
            input_media_ids=[],
            operation_kind="t2i",
        )
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db))
    reset_settings()  # the tool step above already loaded them
    result = CliRunner().invoke(main, ["data", "media", _IMAGE.media_name, "--json"])
    assert result.exit_code == 0, result.output
    world["raw"], world["record"] = result.output, json.loads(result.output)


@then(parsers.parse('the original prompt is "{text}"'))
def original_is(world: dict[str, Any], text: str) -> None:
    assert world["record"]["prompt"] == text


@then(parsers.parse('the submitted prompt is "{text}"'))
def submitted_is(world: dict[str, Any], text: str) -> None:
    assert world["record"]["submitted_prompt"] == text


@then(parsers.parse('the tool steps are "{steps}"'))
def steps_are(world: dict[str, Any], steps: str) -> None:
    got = [
        step["outcome"] + (f": {step['text']}" if step["text"] else "")
        for step in world["record"]["tools"]
    ]
    assert " | ".join(got) == steps


@then("no prompt text is readable")
def nothing_readable(world: dict[str, Any]) -> None:
    assert world["record"]["prompt"] is None
    assert world["record"]["submitted_prompt"] is None
    assert "filmed" not in world["raw"]
