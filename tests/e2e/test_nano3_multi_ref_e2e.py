"""Live E2E: several image references with nano3 go over direct HTTP (#2142).

The references are uploaded images whose local files are gone, so they can only go by id.
Costs zero credits: five uploads and two image generations (daily image quota).

Opt in with::

    GFLOW_CLI_E2E_PROFILE=<profile-name> uv run pytest -m e2e_image -v \\
        tests/e2e/test_nano3_multi_ref_e2e.py
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from PIL import Image

from gflow_cli.config import reset_settings
from gflow_cli.mcp import image_tools
from tests.e2e.test_direct_image_e2e import _image_transports
from tests.e2e.test_image_upload_e2e import _upload
from tests.e2e.test_image_uuid_ref_e2e import _run_gflow

if TYPE_CHECKING:
    from pathlib import Path

    from tests.e2e._redacted_env import RedactedEnv

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_image]

_COLOURS = [(200, 40, 40), (40, 160, 60), (40, 80, 200), (230, 200, 40), (140, 60, 170)]
_PROMPT = "wooden blocks on a table, one block in each reference colour"


def test_e2e_nano3_references_go_direct_from_the_cli_and_mcp(
    e2e_env: RedactedEnv, e2e_profile_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    del e2e_profile_dir  # selects the real authenticated gflow home
    project, refs = "", []
    for index, colour in enumerate(_COLOURS):
        path = tmp_path / f"colour-{index}.png"
        Image.new("RGB", (512, 512), colour).save(path)
        made, _ = _upload(e2e_env, path, *(["--project", project] if project else []))
        project = str(made["project_id"])
        refs.append(str(made["media_id"]))
        path.unlink()  # a reference that keeps its file stays on the composer

    target = tmp_path / "blocks.jpg"
    flags = [flag for ref in refs[:3] for flag in ("--ref", ref)]
    shape = ["--model", "nano3", "--aspect", "3:4", "--project", project]
    proc = _run_gflow(["image", "i2i", _PROMPT, *flags, *shape, "--out-file", str(target)], e2e_env)
    assert proc.returncode == 0, proc.stderr[-2000:]
    with Image.open(target) as image:
        assert abs(image.width / image.height - 3 / 4) < 0.01
    assert _image_transports(e2e_env)[-1] == "direct_http"

    for key in ("GFLOW_CLI_DB_PATH", "GFLOW_CLI_OUTPUT_DIR"):
        monkeypatch.setenv(key, e2e_env[key])
    reset_settings()
    result = asyncio.run(
        image_tools.gflow_generate_image(
            prompt=_PROMPT,
            model="nano3",
            aspect="3:4",
            reference_images=refs,
            project=project,
            profile=e2e_env["GFLOW_CLI_PROFILE"],
            wait=True,
        )
    )
    assert result["status"] == "completed", result
    assert _image_transports(e2e_env)[-2:] == ["direct_http", "direct_http"]
