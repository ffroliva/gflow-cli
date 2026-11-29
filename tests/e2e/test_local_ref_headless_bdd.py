"""E2E: image i2i with only local reference files runs headless under ``auto`` (#1554).

Binds ``tests/features/local_ref_headless.feature``. Selected by ``-m e2e_image``.

**Why an e2e.** The routing rule is unit-tested; only a live run shows that Flow's UI uploads
the file and generates in a headless browser, through the CLI and the MCP queued path.

**Two paths.** The t2i run's own image file, which the catalog holds in the project, is
attached through Flow's UI; a newly drawn file is uploaded over the wire and generated directly.
Both launch from the same planned headless browser.

**Cost.** Two images of daily quota per scenario, zero Veo credits.
"""

from __future__ import annotations

import asyncio
import random
from pathlib import Path
from typing import Any

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli.config import reset_settings
from gflow_cli.mcp import tools as mcp_tools
from tests.e2e._redacted_env import RedactedEnv
from tests.e2e._visibility import expected_visibility

from .test_image_i2i_ref_cap_e2e import _tiny_png
from .test_image_uuid_ref_e2e import _json_payload, _run_gflow

scenarios("../features/local_ref_headless.feature")


def _fresh_png(tmp_path: Path) -> Path:
    color = (random.randrange(256), random.randrange(256), random.randrange(256))  # noqa: S311
    return _tiny_png(tmp_path / "fresh.png", color=color)


@given("an existing project from a direct text-to-image run", target_fixture="world")
def _project(e2e_env: RedactedEnv, tmp_path: Path) -> dict[str, Any]:
    args = ["image", "t2i", "a plain grey tile", "--model", "nano2", "--out", str(tmp_path)]
    seed = _run_gflow([*args, "--json"], e2e_env)
    assert seed.returncode == 0, f"t2i failed; stderr tail: {seed.stderr[-800:]!r}"
    images = sorted(p for p in tmp_path.iterdir() if p.suffix in (".jpg", ".png", ".webp"))
    assert images, f"t2i saved no image in {tmp_path}"
    project_id = str(_json_payload(seed.stdout)["project_id"])
    return {"env": e2e_env, "project_id": project_id, "seed_image": images[0]}


def _cli_i2i(world: dict[str, Any], ref: Path, out: Path) -> None:
    args = ["image", "i2i", "the same tile, painted blue", "--ref", str(ref)]
    args += ["--project", world["project_id"], "--model", "nano2", "--out", str(out)]
    world["proc"] = _run_gflow([*args, "--json"], world["env"])


@when("image i2i runs with that run's image file as --ref in that project")
def _cli_catalogued(world: dict[str, Any], tmp_path: Path) -> None:
    _cli_i2i(world, world["seed_image"], tmp_path / "out")


@when("image i2i runs with a fresh local --ref file in that project")
def _cli_fresh(world: dict[str, Any], tmp_path: Path) -> None:
    _cli_i2i(world, _fresh_png(tmp_path), tmp_path / "out")


@when("the MCP image tool runs with that run's image file as a reference in that project")
def _mcp(
    world: dict[str, Any],
    e2e_profile_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del e2e_profile_dir  # selects the real authenticated gflow home
    for key in ("GFLOW_CLI_DB_PATH", "GFLOW_CLI_OUTPUT_DIR"):
        monkeypatch.setenv(key, world["env"][key])
    reset_settings()
    world["result"] = asyncio.run(
        mcp_tools.gflow_generate_image(
            prompt="the same tile, painted green",
            model="nano2",
            reference_images=[str(world["seed_image"])],
            profile=world["env"]["GFLOW_CLI_PROFILE"],
            project=world["project_id"],
            wait=True,
        )
    )


@then(
    parsers.parse('the CLI result reports the "{route}" route, headless under auto, with one image')
)
def _cli_result(world: dict[str, Any], route: str) -> None:
    proc = world["proc"]
    assert proc.returncode == 0, f"exit {proc.returncode}; stderr tail: {proc.stderr[-800:]!r}"
    payload = _json_payload(proc.stdout)
    assert (payload.get("route"), payload.get("visibility")) == (route, expected_visibility())
    assert len(payload.get("images") or []) == 1, payload


@then(
    parsers.parse('the MCP result reports the "{route}" route, headless under auto, with one image')
)
def _mcp_result(world: dict[str, Any], route: str) -> None:
    result = world["result"]
    assert result.get("status") == "completed", result
    assert (result.get("route"), result.get("visibility")) == (route, expected_visibility())
    assert len(result.get("files") or []) == 1, result
