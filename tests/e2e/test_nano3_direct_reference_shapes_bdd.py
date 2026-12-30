"""One Nano Banana 3 image per selected case, zero Veo credits, daily image quota applies.

Set GFLOW_CLI_E2E_PROFILE and GFLOW_CLI_E2E_PROJECT to a migrated test project.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from PIL import Image
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli.config import reset_settings
from gflow_cli.mcp import image_tools
from tests.e2e._visibility import expected_visibility
from tests.e2e.test_cross_project_ref_by_id_bdd import e2e_project  # noqa: F401 - shared fixture
from tests.e2e.test_earlier_run_ref_in_place_bdd import _event_records
from tests.e2e.test_image_upload_e2e import _upload
from tests.e2e.test_image_uuid_ref_e2e import _json_payload, _run_gflow

if TYPE_CHECKING:
    from collections.abc import Callable

    import structlog

    from tests.e2e._redacted_env import RedactedEnv

scenarios("../features/nano3_direct_reference_shapes.feature")

_PROMPT = "two painted paper boats beside a blue river"


@given(
    parsers.parse("an existing test project with {count:d} uploaded reference images"),
    target_fixture="world",
)
def _project(
    e2e_env: RedactedEnv,
    e2e_project: str,  # noqa: F811 - shared fixture
    tmp_path: Path,
    count: int,
) -> dict[str, Any]:
    refs = []
    colors = ((210, 50, 40), (40, 80, 210))
    for index, color in enumerate(colors[:count]):
        path = tmp_path / f"reference-{index}.png"
        Image.new("RGB", (512, 512), color).save(path)
        uploaded, events = _upload(e2e_env, path, "--project", e2e_project)
        if "mint.retried" in events:
            pytest.fail("An upload needed a retry. Stop before sending another request.")
        assert "direct.upload" in events
        assert uploaded["project_id"] == e2e_project
        caption = uploaded["display_name"]
        assert isinstance(caption, str) and caption.strip()
        refs.append(str(uploaded["media_id"]))
        path.unlink()  # The command must use the ID, with no fallback file.
    assert len(set(refs)) == count
    target = Path(e2e_env["GFLOW_CLI_OUTPUT_DIR"]) / "nano3.jpg"
    return {"env": e2e_env, "project": e2e_project, "refs": refs, "target": target}


@when(parsers.parse("the CLI generates a Nano Banana 3 image at {aspect}"))
def _cli(world: dict[str, Any], aspect: str) -> None:
    refs = [arg for media_id in world["refs"] for arg in ("--ref", media_id)]
    proc = _run_gflow(
        [
            "image",
            "i2i" if refs else "t2i",
            _PROMPT,
            *refs,
            "--model",
            "nano3",
            "--aspect",
            aspect,
            "--project",
            world["project"],
            "--out-file",
            str(world["target"]),
            "--json",
        ],
        world["env"],
    )
    assert proc.returncode == 0
    world["result"] = _json_payload(proc.stdout)
    world["events"] = _event_records(proc.stderr)


@when(parsers.parse("the MCP generates a Nano Banana 3 image at {aspect}"))
def _mcp(
    world: dict[str, Any],
    aspect: str,
    e2e_profile_dir: Path,
    install_log_capture: structlog.testing.LogCapture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del e2e_profile_dir  # Use the signed-in profile with the test's disposable catalog.
    env = world["env"]
    for key in ("GFLOW_CLI_DB_PATH", "GFLOW_CLI_OUTPUT_DIR", "GFLOW_CLI_HISTORY_PROMPTS"):
        monkeypatch.setenv(key, env[key])
    reset_settings()
    world["result"] = asyncio.run(
        image_tools.gflow_generate_image(
            prompt=_PROMPT,
            model="nano3",
            aspect=aspect,
            reference_images=world["refs"],
            profile=env["GFLOW_CLI_PROFILE"],
            project=world["project"],
            out_file=str(world["target"]),
            wait=True,
        )
    )
    world["events"] = install_log_capture.entries


@then(
    parsers.parse(
        "the direct request carries {count:d} reference IDs and saves a {width:d}x{height:d} image"
    )
)
def _direct_image(
    world: dict[str, Any],
    width: int,
    height: int,
    count: int,
    record_property: Callable[[str, object], None],
) -> None:
    result = world["result"]
    assert result["status"] in ("completed", "ok")
    assert result["route"] == "direct"
    assert result["visibility"] == expected_visibility()
    with Image.open(world["target"]) as image:
        assert image.size == (width, height)
        image.verify()
    built = [event for event in world["events"] if event.get("event") == "direct.frame_built"]
    assert built
    assert isinstance(result["retried"], bool)
    record_property("gflow_retried", result["retried"])
    record_property("gflow_direct_frames", len(built))
    assert built[-1]["model"] == "BELUGA_THINKING_MED"
    assert built[-1]["count"] == 1
    assert built[-1]["body_media"] == count
