"""E2E: the flow.google.com image model menu opens and binds the model (#1773).

Binds ``tests/features/migrated_image_model_switch.feature``. Selected by ``-m e2e_image``;
see ``docs/E2E_TESTING.md`` § BDD-bound e2e::

    GFLOW_CLI_E2E_PROFILE=<profile> GFLOW_CLI_E2E_PROJECT=<project-uuid> \\
        uv run pytest -m e2e_image tests/e2e/test_migrated_image_model_switch_bdd.py -v

**Why an e2e.** #1773 reported the picker's menu not opening on Flow build
20261203.00_p0. Offline tests model the menu; only the real pane shows that clicking the
picker still renders ``[role='menuitem']`` entries and that the pick is bound.

**Cost.** $0 in credits; two images from Flow's daily image quota.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from tests.e2e._redacted_env import RedactedEnv

scenarios("../features/migrated_image_model_switch.feature")


@pytest.fixture
def world() -> dict[str, Any]:
    return {}


@given("a project on flow.google.com and two local reference images")
def _project(world: dict[str, Any], tmp_path: Path) -> None:
    from PIL import Image

    project = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip()
    if not project:
        pytest.skip("GFLOW_CLI_E2E_PROJECT must be set (see the module docstring)")
    world["project"] = project
    world["refs"] = []
    for i, color in enumerate(((200, 120, 40), (40, 120, 200))):
        ref = tmp_path / f"ref{i}.png"
        Image.new("RGB", (640, 640), color).save(ref)
        world["refs"].append(ref)


@when(parsers.parse('the CLI runs image i2i with model "{model}"'))
def _run(world: dict[str, Any], model: str, e2e_env: RedactedEnv, tmp_path: Path) -> None:
    out = tmp_path / model
    refs = [arg for ref in world["refs"] for arg in ("--ref", str(ref))]
    world["out"] = out
    world["proc"] = subprocess.run(  # noqa: S603 - fixed argv, our own CLI
        [
            sys.executable,
            "-m",
            "gflow_cli",
            "image",
            "i2i",
            "a quiet lakeside at dawn combining both references",
            *refs,
            "--model",
            model,
            "--aspect",
            "9:16",
            "--project",
            world["project"],
            "--out",
            str(out),
        ],
        # A direct request can succeed without ever opening the menu under test.
        env=e2e_env
        | {
            "GFLOW_CLI_TRANSPORT": "ui_automation",
            "GFLOW_CLI_LOG_LEVEL": "INFO",
            "GFLOW_CLI_LOG_FORMAT": "json",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=900,
        check=False,
    )


@then(parsers.parse('the command succeeds and the menu bound "{label}"'))
def _bound(world: dict[str, Any], label: str) -> None:
    proc = world["proc"]
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-2000:]
    images = [p for p in world["out"].iterdir() if p.is_file()]
    assert images and all(p.stat().st_size > 10_000 for p in images), images
    events = [json.loads(line) for line in proc.stderr.splitlines() if line.startswith("{")]
    selected = [e for e in events if e.get("event") == "migrated.image_model_selected"]
    # The menu, not the "already selected" shortcut: this is the path #1773 timed out on.
    assert selected, [e.get("event") for e in events if "model" in str(e.get("event"))]
    assert label in selected[-1]["model"], selected[-1]
