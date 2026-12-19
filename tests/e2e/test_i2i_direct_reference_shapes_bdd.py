"""E2E: image-reference shapes sent over direct HTTP on flow.google.com (#1906).

Binds ``tests/features/i2i_direct_reference_shapes.feature``. Selected by ``-m e2e_image``;
see ``docs/E2E_TESTING.md`` § BDD-bound e2e. Needs ``GFLOW_CLI_E2E_PROFILE`` and
``GFLOW_CLI_E2E_PROJECT`` (an existing project on an account served flow.google.com).

**Why an e2e.** Whether Flow accepts each shape, and uses the references, only a live run
shows; offline tests prove only that gflow routes and builds the request.

**Cost.** Daily image quota only (one or two seeds plus one i2i per scenario), zero Veo
credits. Select one scenario with ``-k``.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import structlog
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli.config import reset_settings
from gflow_cli.mcp import image_tools
from tests.e2e.conftest import skip_if_nano_pro_unavailable

from .test_cross_project_ref_by_id_bdd import e2e_project  # noqa: F401 - shared fixture
from .test_earlier_run_ref_in_place_bdd import _event_records
from .test_image_uuid_ref_e2e import _json_payload, _run_gflow

scenarios("../features/i2i_direct_reference_shapes.feature")

_PROMPT = "the same scene at night, watercolor style"


def _t2i(env: Any, out: Path, prompt: str, *where: str) -> dict[str, Any]:
    proc = _run_gflow(["image", "t2i", prompt, *where, "--out", str(out), "--json"], env)
    assert proc.returncode == 0, f"seed generation failed; stderr tail: {proc.stderr[-600:]!r}"
    return _json_payload(proc.stdout)


def _world(env: dict[str, str], tmp_path: Path, project: str, ids: list[str]) -> dict[str, Any]:
    return {"env": env, "out": tmp_path / "out", "project": project, "media_ids": ids}


@given("an image generated in a fresh project", target_fixture="world")
def _seed_foreign(
    e2e_env: dict[str, str],
    e2e_project: str,  # noqa: F811 - the shared fixture
    tmp_path: Path,
) -> dict[str, Any]:
    payload = _t2i(
        e2e_env, tmp_path / "out", "a red lighthouse on a cliff", "--project-name", "e2e-1906"
    )
    assert payload["project_id"] != e2e_project, payload
    return _world(e2e_env, tmp_path, e2e_project, [str(payload["images"][0]["media_name"])])


@given("two images generated in a fresh project", target_fixture="world")
def _seed_two(
    e2e_env: dict[str, str],
    e2e_project: str,  # noqa: F811 - the shared fixture
    tmp_path: Path,
) -> dict[str, Any]:
    payload = _t2i(
        e2e_env,
        tmp_path / "out",
        "a red lighthouse on a cliff",
        "--project-name",
        "e2e-1906-two",
        "--count",
        "2",
    )
    ids = [str(image["media_name"]) for image in payload["images"]]
    assert len(ids) == 2, payload
    return _world(e2e_env, tmp_path, e2e_project, ids)


@given(
    "an image generated in the e2e project whose catalog row has no caption",
    target_fixture="world",
)
def _seed_uncaptioned(
    e2e_env: dict[str, str],
    e2e_project: str,  # noqa: F811 - the shared fixture
    tmp_path: Path,
) -> dict[str, Any]:
    payload = _t2i(
        e2e_env, tmp_path / "out", "a red lighthouse on a cliff", "--project", e2e_project
    )
    image = payload["images"][0]
    media_id = str(image["media_name"])
    # The usual catalogued shape: the downloaded file is kept and the caption is not. The
    # composer refuses an uncaptioned ref, so the media id must go direct (#1906).
    assert Path(image["local_path"]).is_file()
    with sqlite3.connect(e2e_env["GFLOW_CLI_DB_PATH"]) as db:
        (meta,) = db.execute(
            "SELECT metadata_json FROM assets WHERE flow_media_id = ?", (media_id,)
        ).fetchone()
        data = json.loads(meta)
        data.pop("display_name", None)
        db.execute(
            "UPDATE assets SET metadata_json = ? WHERE flow_media_id = ?",
            (json.dumps(data), media_id),
        )
    return _world(e2e_env, tmp_path, e2e_project, [media_id])


def _i2i(world: dict[str, Any], *extra: str) -> None:
    refs = [arg for media_id in world["media_ids"] for arg in ("--ref", media_id)]
    proc = _run_gflow(
        ["image", "i2i", _PROMPT, *refs, "--project", world["project"], *extra]
        + ["--out", str(world["out"]), "--json"],
        world["env"],
    )
    world["proc"] = proc
    world["events"] = _event_records(proc.stderr)


@when("image i2i runs with that image's uuid as --ref in the e2e project")
@when("image i2i runs with both uuids as --ref in the e2e project")
def _i2i_default(world: dict[str, Any]) -> None:
    _i2i(world)


@when("image i2i runs with that image's uuid as --ref and model nano2-lite in the e2e project")
def _i2i_lite(world: dict[str, Any]) -> None:
    _i2i(world, "--model", "nano2-lite")


@when("image i2i runs with that image's uuid as --ref and model nano3 in the e2e project")
def _i2i_nano3(world: dict[str, Any]) -> None:
    _i2i(world, "--model", "nano3")


def _mcp(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> None:
    for key in ("GFLOW_CLI_DB_PATH", "GFLOW_CLI_OUTPUT_DIR", "GFLOW_CLI_HISTORY_PROMPTS"):
        monkeypatch.setenv(key, world["env"][key])
    reset_settings()

    async def call() -> dict[str, Any]:
        return await image_tools.gflow_generate_image(
            prompt=_PROMPT,
            reference_images=world["media_ids"],
            profile=world["env"]["GFLOW_CLI_PROFILE"],
            project=world["project"],
            wait=True,
            **kwargs,
        )

    world["result"] = asyncio.run(call())


@when("the MCP image tool runs i2i with that image's uuid, nano-pro and 9:16 in the e2e project")
def _mcp_pro(
    world: dict[str, Any],
    e2e_profile_dir: Path,
    install_log_capture: structlog.testing.LogCapture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del e2e_profile_dir, install_log_capture  # the real gflow home; events captured
    _mcp(world, monkeypatch, model="nano-pro", aspect="9:16")
    result = world["result"]
    skip_if_nano_pro_unavailable(result.get("status") != "completed", json.dumps(result))


@when("the MCP image tool runs i2i with that image's uuid, nano3 and 9:16 in the e2e project")
def _mcp_nano3(
    world: dict[str, Any],
    e2e_profile_dir: Path,
    install_log_capture: structlog.testing.LogCapture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del e2e_profile_dir, install_log_capture
    _mcp(world, monkeypatch, model="nano3", aspect="9:16")


@when("the MCP image tool runs i2i with both uuids and 9:16 in the e2e project")
def _mcp_two(
    world: dict[str, Any],
    e2e_profile_dir: Path,
    install_log_capture: structlog.testing.LogCapture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del e2e_profile_dir, install_log_capture
    # The MCP tool defaults to 1:1; several references were measured at 9:16 only.
    _mcp(world, monkeypatch, aspect="9:16")


@then("the invocation succeeds and saves one image")
def _succeeds(world: dict[str, Any]) -> None:
    proc = world["proc"]
    assert proc.returncode == 0, f"exit {proc.returncode}; stderr tail: {proc.stderr[-800:]!r}"
    payload = _json_payload(proc.stdout)
    assert len(payload.get("images") or []) == 1, payload
    world["payload"] = payload


@then(parsers.parse("the request went direct carrying {count:d} media ids"))
def _direct(world: dict[str, Any], count: int) -> None:
    assert world["payload"].get("route") == "direct", world["payload"]
    built = [e for e in world["events"] if e.get("event") == "direct.frame_built"]
    assert built and built[-1].get("body_media") == count, built


@then("the MCP task completes with one image on disk")
def _mcp_succeeds(world: dict[str, Any]) -> None:
    result = world["result"]
    assert result.get("status") == "completed", result
    assert result.get("route") == "direct", result
    files = [Path(p) for p in result.get("files") or []]
    assert len(files) == 1 and files[0].stat().st_size > 10_000, files
