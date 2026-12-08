"""E2E: `image i2i --ref <uuid>` of an image in ANOTHER project, over direct HTTP (#933).

Binds ``tests/features/cross_project_ref_by_id.feature``. Selected by ``-m e2e_image``;
see ``docs/E2E_TESTING.md`` § BDD-bound e2e. Needs ``GFLOW_CLI_E2E_PROFILE`` and
``GFLOW_CLI_E2E_PROJECT`` (an existing project on an account served flow.google.com).

**Why an e2e.** Whether Flow accepts a reference id from another project, and uses it,
only a live run shows; offline tests prove only that gflow routes and builds the request.

**Cost.** Two images of daily quota per seeded scenario (seed + i2i), zero Veo credits; the
unknown-id scenario generates nothing (Flow answers NOT_FOUND). Select one with ``-k``.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest
import structlog
from pytest_bdd import given, scenarios, then, when

from gflow_cli.config import reset_settings
from gflow_cli.mcp import tools as mcp_tools

from .test_earlier_run_ref_in_place_bdd import _event_records
from .test_image_uuid_ref_e2e import _json_payload, _run_gflow

scenarios("../features/cross_project_ref_by_id.feature")

_UNKNOWN_ID = "4f1b2c3d-1111-4222-8333-944455556666"


@pytest.fixture
def e2e_project() -> str:
    project = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip()
    if not project:
        pytest.skip("GFLOW_CLI_E2E_PROJECT must name an existing flow.google.com project")
    return project


@given("an image generated in a fresh project", target_fixture="world")
def _seed(e2e_env: dict[str, str], e2e_project: str, tmp_path: Path) -> dict[str, Any]:
    out = tmp_path / "out"
    seed = _run_gflow(
        [
            "image",
            "t2i",
            "a red lighthouse on a cliff at dawn, watercolor",
            "--project-name",
            "e2e-933-seed",
            "--out",
            str(out),
            "--json",
        ],
        e2e_env,
    )
    assert seed.returncode == 0, f"seed generation failed; stderr tail: {seed.stderr[-600:]!r}"
    payload = _json_payload(seed.stdout)
    seed_project = str(payload.get("project_id") or "")
    assert seed_project and seed_project != e2e_project, payload
    return {
        "env": e2e_env,
        "out": out,
        "project": e2e_project,
        "media_id": str(payload["images"][0]["media_name"]),
    }


def _i2i(world: dict[str, Any], ref: str) -> None:
    proc = _run_gflow(
        [
            "image",
            "i2i",
            "the same lighthouse at night",
            "--ref",
            ref,
            "--project",
            world["project"],
            "--out",
            str(world["out"]),
            "--json",
        ],
        world["env"],
    )
    world["proc"] = proc
    world["events"] = _event_records(proc.stderr)


@when("image i2i runs with that image's uuid as --ref in the e2e project")
def _i2i_seed(world: dict[str, Any]) -> None:
    _i2i(world, world["media_id"])


@when("image i2i runs with an unknown uuid as --ref in the e2e project", target_fixture="world")
def _i2i_unknown(e2e_env: dict[str, str], e2e_project: str, tmp_path: Path) -> dict[str, Any]:
    world: dict[str, Any] = {"env": e2e_env, "out": tmp_path / "out", "project": e2e_project}
    _i2i(world, _UNKNOWN_ID)
    return world


@when("the MCP image tool runs i2i with that image's uuid in the e2e project")
def _mcp_i2i(
    world: dict[str, Any],
    e2e_profile_dir: Path,
    install_log_capture: structlog.testing.LogCapture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del e2e_profile_dir, install_log_capture  # the real gflow home; events captured
    for key in ("GFLOW_CLI_DB_PATH", "GFLOW_CLI_OUTPUT_DIR", "GFLOW_CLI_HISTORY_PROMPTS"):
        monkeypatch.setenv(key, world["env"][key])
    reset_settings()
    world["result"] = asyncio.run(
        mcp_tools.gflow_generate_image(
            prompt="the same lighthouse at night",
            reference_images=[world["media_id"]],
            profile=world["env"]["GFLOW_CLI_PROFILE"],
            project=world["project"],
            wait=True,
        )
    )


@then("the invocation succeeds and saves one image")
def _succeeds(world: dict[str, Any]) -> None:
    proc = world["proc"]
    assert proc.returncode == 0, f"exit {proc.returncode}; stderr tail: {proc.stderr[-800:]!r}"
    payload = _json_payload(proc.stdout)
    assert len(payload.get("images") or []) == 1, payload
    assert payload.get("ref_count") == 1, payload
    world["payload"] = payload


@then("the request went direct carrying that one media id")
def _direct(world: dict[str, Any]) -> None:
    assert world["payload"].get("route") == "direct", world["payload"]
    built = [e for e in world["events"] if e.get("event") == "direct.frame_built"]
    assert built and built[-1].get("body_media") == 1, built


@then("the MCP task completes with one image on disk")
def _mcp_succeeds(world: dict[str, Any]) -> None:
    result = world["result"]
    assert result.get("status") == "completed", result
    files = [Path(p) for p in result.get("files") or []]
    assert len(files) == 1 and files[0].stat().st_size > 10_000, files


@then("the invocation exits 32 asking to fix the input")
def _not_found(world: dict[str, Any]) -> None:
    proc = world["proc"]
    assert proc.returncode == 32, f"exit {proc.returncode}; stderr tail: {proc.stderr[-800:]!r}"
    error = _json_payload(proc.stdout)["error"]
    assert error["class"] == "ReferenceNotFoundError", error
    # Past the send the retry loop reports every error as possibly billed; the action is
    # still the user's (fix the id), never a reconcile.
    assert error["next_action"] == "fix_input", error
