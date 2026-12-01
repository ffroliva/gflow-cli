"""E2E: ``video r2v`` refuses a local video ``--ref`` and names ``video edit`` (#1540).

    GFLOW_CLI_E2E_PROFILE=<profile> \\
        uv run pytest -m e2e_auth tests/e2e/test_video_r2v_clip_ref_e2e.py -v

**Why an e2e.** A local clip plus a reference image is ``gflow video edit <clip> "<prompt>"
--ref <image>`` (Flow's ``jIps6`` edit wire, covered by ``test_video_edit_migrated_e2e.py``).
``video r2v`` takes images only, so a clip there is a usage error. This test runs the
installed CLI as a user would, to prove the refusal happens before any browser starts.

**Cost.** $0: the refusal exits 2 before a browser, a project or a submit.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from tests.e2e._redacted_env import RedactedEnv

pytestmark = [pytest.mark.e2e]


@pytest.mark.e2e_auth
def test_a_video_ref_is_refused_before_any_browser_naming_video_edit(
    e2e_env: RedactedEnv, tmp_path: Path
) -> None:
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom")
    image = tmp_path / "ref.png"
    Image.new("RGB", (64, 36), (238, 174, 86)).save(image)
    proc = subprocess.run(  # noqa: S603 - fixed argv, our own CLI
        [sys.executable, "-m", "gflow_cli", "video", "r2v", "a quiet sunrise",
         "--ref", str(clip), "--ref", str(image), "--json"],
        env=e2e_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
    )  # fmt: skip
    assert proc.returncode == 2, proc.stderr[-2000:]
    detail = json.loads(proc.stdout)["error"]["detail"]
    assert 'gflow video edit <clip> "<prompt>" --ref <image>' in detail
