from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from gflow_cli.config import Settings
from gflow_cli.data.store import DataStore
from gflow_cli.mcp import image_tools, tasks_extension, tools
from gflow_cli.services.image_ports import GEMINI_PROFILE, ImageResult
from gflow_cli.worker.queue import QueueRepository
from tests.mcp.openai_fakes import PNG


def test_gemini_docs_limit_prequeue_validation_to_local_and_catalogued_inputs() -> None:
    docs = Path("docs/MCP.md").read_text(encoding="utf-8")
    section = docs.split("### Gemini API images", maxsplit=1)[1].split("\n---", maxsplit=1)[0]
    section = " ".join(section.split())
    assert "local paths or catalogued media ids" in section
    assert "an unknown id fails after queueing" in section


@pytest.mark.asyncio
async def test_gemini_provider_queues_without_resolving_a_flow_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queued: dict[str, Any] = {}

    async def run(**kwargs: Any) -> dict[str, Any]:
        queued.update(kwargs)
        return {"status": "pending", "task_id": "job-1"}

    monkeypatch.setattr(image_tools.common, "_run_generation_task", run)
    resolve_profile = AsyncMock(side_effect=AssertionError("Flow profile resolution called"))
    monkeypatch.setattr(image_tools.common, "_resolve_and_validate_profile", resolve_profile)

    result = await image_tools.gflow_generate_image(prompt="a red boat", provider="gemini")

    assert result["status"] == "pending"
    assert queued["profile"] == "gemini.api"
    assert queued["payload"]["provider"] == "gemini"
    resolve_profile.assert_not_awaited()


@pytest.mark.asyncio
async def test_gemini_provider_refuses_flow_only_parameters_before_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = AsyncMock(side_effect=AssertionError("task was queued"))
    monkeypatch.setattr(image_tools.common, "_run_generation_task", run)

    result = await image_tools.gflow_generate_image(
        prompt="a red boat", provider="gemini", project="flow-project"
    )

    assert result["status"] in {"error", "failed"}
    assert result["error"]["charged"] == "no"
    run.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("arguments", "named"),
    [
        ({"reference_entities": ["id"]}, "reference_entities"),
        ({"reference_entity_names": ["Ada"]}, "reference_entity_names"),
        ({"tools": [{"name": "creative-director"}]}, "tools"),
        (
            {"prompt": "a portrait of @Ada", "instructions": ["card"], "project": "p"},
            "instructions, @Name mentions, project",
        ),
    ],
)
async def test_gemini_refusal_names_the_mcp_parameters_passed(
    arguments: dict[str, Any], named: str
) -> None:
    result = await image_tools.gflow_generate_image(
        **{"prompt": "a red boat", "provider": "gemini"} | arguments
    )

    assert result["error"]["detail"] == f"The Gemini API provider does not support {named}."


async def test_gemini_i2i_is_queued_without_flow_reference_resolution(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(
        _env_file=None,
        home=tmp_path / "home",
        output_dir=tmp_path / "out",
        db_path=tmp_path / "gflow.db",
    )
    monkeypatch.setattr(tools, "get_settings", lambda: settings)
    monkeypatch.setattr(
        tools,
        "_resolve_payload_refs",
        lambda *_: (_ for _ in ()).throw(AssertionError("Flow reference resolver called")),
    )

    result = await tools._enqueue_generation_task(
        profile=GEMINI_PROFILE,
        task_type="i2i",
        payload={"provider": "gemini", "prompt": "make it blue", "refs": ["catalog-media-id"]},
        task_id="queued",
    )

    assert result["status"] == "pending"
    with DataStore.open(settings.resolved_db_path()) as store:
        task = QueueRepository(store).get_task(result["task_id"])
    assert task is not None
    assert task.profile_name == GEMINI_PROFILE
    assert task.payload["refs"] == ["catalog-media-id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("catalogued", [True, False])
async def test_gemini_wait_false_task_reaches_completed_status(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, catalogued: bool
) -> None:
    settings = Settings(
        _env_file=None,
        home=tmp_path / "home",
        output_dir=tmp_path / "out",
        db_path=tmp_path / "gflow.db",
    )

    class Provider:
        async def generate(self, _call: Any) -> ImageResult:
            return ImageResult(PNG, "image/png", "interaction-wait-false", {})

    monkeypatch.setattr(tools, "get_settings", lambda: settings)
    monkeypatch.setattr("gflow_cli.worker.api_image_task.get_settings", lambda: settings)
    monkeypatch.setattr(
        "gflow_cli.worker.api_image_task.gemini_image_provider", lambda _: Provider()
    )
    if not catalogued:  # a failed catalog write leaves a completed run with no asset row
        monkeypatch.setattr(
            "gflow_cli.data.recorder.OperationRecorder.add_api_image",
            Mock(side_effect=RuntimeError("catalog down")),
        )
    reply = await image_tools.gflow_generate_image(
        prompt="a red boat", provider="gemini", wait=False
    )
    assert reply["status"] == "pending"
    task = tasks_extension.DETACHED[reply["task_id"]]
    await task
    with DataStore.open(settings.resolved_db_path()) as store:
        completed = QueueRepository(store).get_task(reply["task_id"])
    assert completed is not None and completed.status == "completed"
    status = tools.task_payload(GEMINI_PROFILE, reply["task_id"], settings.resolved_db_path())
    assert status["status"] == "completed"
    assert status["files"]
    assert (status["route"], status["provider"]) == ("api", "gemini")
    tasks_extension.DETACHED.clear()


def test_gemini_provider_is_published_as_a_billed_choice(mcp_server: Any) -> None:
    tool = mcp_server._tool_manager._tools["gflow_generate_image"]
    provider = tool.parameters["properties"]["provider"]
    assert provider["type"] == "string"
    for text in (provider["description"], tool.description):
        assert "bills the configured Gemini API key per call" in text
        assert "refuses Flow-only parameters" in text


@pytest.mark.asyncio
async def test_catalog_project_listing_accepts_gemini_profile_without_profile_dir(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(
        _env_file=None,
        home=tmp_path / "home",
        output_dir=tmp_path / "out",
        db_path=tmp_path / "gflow.db",
    )
    monkeypatch.setattr(tools, "get_settings", lambda: settings)

    # Pins existing behaviour: the catalog listing never needed a profile directory.
    result = await tools.gflow_list_projects(profile=GEMINI_PROFILE)

    assert result["status"] == "ok"
    assert result["projects"] == []


_MEDIA_ID = "00000000-0000-4000-8000-0000000000aa"


def _queue_recorder(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    queued: list[dict[str, Any]] = []

    async def run(**kwargs: Any) -> dict[str, Any]:
        queued.append(kwargs)
        return {"status": "pending", "task_id": "job-1"}

    monkeypatch.setattr(image_tools.common, "_run_generation_task", run)
    return queued


@pytest.mark.parametrize(
    ("overrides", "title"),
    [
        ({"prompt": ""}, "Invalid Gemini Image Request"),
        ({"prompt": "   "}, "Invalid Gemini Image Request"),
        ({"model": "bogus"}, "Invalid Gemini Image Request"),
        ({"model": "image4"}, "Invalid Gemini Image Request"),
        ({"aspect": "7:3"}, "Invalid Gemini Image Request"),
        ({"aspect": ""}, "Invalid Gemini Image Request"),
        ({"count": 0}, "Invalid Gemini Image Request"),
        ({"count": 5}, "Invalid Gemini Image Request"),
        ({"reference_images": ["missing.png"]}, "Invalid Reference Image"),
    ],
)
@pytest.mark.asyncio
async def test_gemini_invalid_request_is_a_bad_parameter_and_queues_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, overrides: dict[str, Any], title: str
) -> None:
    monkeypatch.chdir(tmp_path)
    queued = _queue_recorder(monkeypatch)
    arguments: dict[str, Any] = {"prompt": "a red boat", "provider": "gemini", **overrides}

    result = await image_tools.gflow_generate_image(**arguments)

    assert queued == []
    assert result["status"] == "error"
    assert result["error"]["status"] == 400 and result["error"]["title"] == title
    assert (result["error"]["charged"], result["error"]["next_action"]) == ("no", "fix_input")


@pytest.mark.asyncio
async def test_gemini_provider_accepts_any_letter_case(monkeypatch: pytest.MonkeyPatch) -> None:
    queued = _queue_recorder(monkeypatch)
    monkeypatch.setattr(
        image_tools.common,
        "_resolve_and_validate_profile",
        lambda _profile: {"status": "error", "error": {"title": "Flow path taken"}},
    )

    result = await image_tools.gflow_generate_image(prompt="a red boat", provider="Gemini")

    assert result.get("params", {}).get("provider") == "gemini"
    assert [q["profile"] for q in queued] == [GEMINI_PROFILE]


@pytest.mark.asyncio
async def test_gemini_unknown_provider_is_a_bad_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    queued = _queue_recorder(monkeypatch)

    result = await image_tools.gflow_generate_image(prompt="a red boat", provider="openai")

    assert queued == []
    assert result["status"] == "error" and result["error"]["title"] == "Invalid provider"


@pytest.mark.asyncio
async def test_gemini_rate_limit_queues_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    queued = _queue_recorder(monkeypatch)
    limited = {"status": "error", "error": {"title": "Rate Limited"}}

    async def refuse() -> dict[str, Any]:
        return limited

    monkeypatch.setattr(image_tools, "_rate_limited", refuse)

    result = await image_tools.gflow_generate_image(prompt="a red boat", provider="gemini")

    assert result is limited and queued == []


@pytest.mark.asyncio
async def test_gemini_queued_payload_keeps_typed_reference_order_with_absolute_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    (tmp_path / "style.png").write_bytes(PNG)
    monkeypatch.chdir(tmp_path)
    queued = _queue_recorder(monkeypatch)

    result = await image_tools.gflow_generate_image(
        prompt="make it blue",
        provider="gemini",
        reference_images=[_MEDIA_ID, "style.png"],
        out_file=None,
    )

    assert result["status"] == "pending"
    [job] = queued
    style = str((tmp_path / "style.png").resolve())
    assert job["task_type"] == "i2i"
    assert job["payload"]["references"] == [_MEDIA_ID, style]
    assert (job["payload"]["refs"], job["payload"]["ref_paths"]) == ([_MEDIA_ID], [style])


@pytest.mark.asyncio
async def test_gemini_queued_mixed_references_reach_the_call_in_typed_order(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    from gflow_cli.data.models import AssetRecord, LocalFileRecord
    from gflow_cli.data.repository import DataRepository

    settings = Settings(
        _env_file=None,
        home=tmp_path / "home",
        output_dir=tmp_path / "out",
        db_path=tmp_path / "gflow.db",
    )
    catalogued, style = PNG + b"catalogued", PNG + b"style"
    stored = tmp_path / "catalogued.png"
    stored.write_bytes(catalogued)
    (tmp_path / "style.png").write_bytes(style)
    with DataStore.open(settings.resolved_db_path()) as store:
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

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(tools, "get_settings", lambda: settings)
    monkeypatch.setattr("gflow_cli.worker.api_image_task.get_settings", lambda: settings)
    monkeypatch.setattr(
        "gflow_cli.worker.api_image_task.gemini_image_provider", lambda _: Provider()
    )
    reply = await image_tools.gflow_generate_image(
        prompt="make it blue",
        provider="gemini",
        reference_images=[_MEDIA_ID, "style.png"],
        wait=False,
    )
    assert reply["status"] == "pending", reply
    await tasks_extension.DETACHED[reply["task_id"]]
    tasks_extension.DETACHED.clear()

    [call] = calls
    assert [ref.data for ref in call.references] == [catalogued, style]


@pytest.mark.asyncio
async def test_gemini_out_file_is_queued_resolved(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    queued = _queue_recorder(monkeypatch)
    target = tmp_path / "bird.png"
    monkeypatch.setattr(image_tools.common, "_resolve_out_file", lambda _raw: str(target))

    result = await image_tools.gflow_generate_image(
        prompt="a red boat", provider="gemini", out_file="bird.png"
    )

    assert result["status"] == "pending"
    [job] = queued
    assert job["payload"]["output_file"] == str(target) and job["task_type"] == "t2i"


@pytest.mark.asyncio
async def test_gemini_params_preserve_flow_tool_context_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def run(**_kwargs: Any) -> dict[str, Any]:
        return {
            "status": "completed",
            "params": {
                "tools": [],
                "tool_specs": [],
                "requested_profile": "default",
                "project": None,
            },
        }

    monkeypatch.setattr(image_tools.common, "_run_generation_task", run)
    result = await image_tools.gflow_generate_image(prompt="a red boat", provider="gemini")
    assert {"tools", "tool_specs", "requested_profile", "project"} <= set(result["params"])


def test_gemini_provider_schema_publishes_the_enum(mcp_server: Any) -> None:
    tool = mcp_server._tool_manager._tools["gflow_generate_image"]
    assert tool.parameters["properties"]["provider"]["enum"] == ["flow", "gemini"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["ui_mode", "thinking_level", "resolution", "browser_visibility"])
async def test_gemini_refuses_an_explicitly_empty_flow_option(name: str) -> None:
    result = await image_tools.gflow_generate_image(
        prompt="a red boat", provider="gemini", **{name: ""}
    )

    assert result["error"]["detail"] == f"The Gemini API provider does not support {name}."
