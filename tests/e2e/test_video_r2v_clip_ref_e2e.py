"""E2E: ``video r2v`` with a local video ``--ref`` runs on Flow's edit wire (#1540).

    GFLOW_CLI_E2E_PROFILE=<profile> GFLOW_CLI_E2E_RUN_VIDEO=1 \\
        uv run pytest -m e2e_video tests/e2e/test_video_r2v_clip_ref_e2e.py -v

**Why an e2e.** A clip in Main Composer Ingredients makes Flow submit ``jIps6``
(``macaron_cookie_edit``), not the image r2v RPC. Offline tests can only show that gflow
routes the run to the edit driver; whether Flow still binds the clip and an image and
returns a clip of the source's length needs the real page.

**Cost.** The generating test spends Veo credits (6 for a 6 s 360p clip, measured
2026-12-01) and runs only with ``GFLOW_CLI_E2E_RUN_VIDEO=1``. The two-clip refusal is $0
and starts no browser. The first video upload on a gflow profile meets Flow's rights
dialog, which gflow never accepts (#719): accept it once by hand on that profile.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import av
import numpy as np
import pytest
from PIL import Image

from tests.e2e._redacted_env import RedactedEnv

pytestmark = [pytest.mark.e2e]

_PROMPT = "A quiet landscape at sunrise, slow gentle camera movement"
_CLIP_SECONDS = 6


def _clip(path: Path) -> Path:
    with av.open(str(path), "w", format="mp4") as output:
        stream = output.add_stream("mpeg4", rate=10)
        stream.width, stream.height = 640, 360
        stream.pix_fmt = "yuv420p"
        for index in range(10 * _CLIP_SECONDS):
            pixels = np.full((360, 640, 3), (index * 4) % 255, dtype=np.uint8)
            frame = av.VideoFrame.from_ndarray(pixels, format="rgb24")
            output.mux(stream.encode(frame))
        output.mux(stream.encode())
    return path


def _image(path: Path) -> Path:
    Image.new("RGB", (640, 360), (238, 174, 86)).save(path)
    return path


def _r2v(env: RedactedEnv, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed argv, our own CLI
        [sys.executable, "-m", "gflow_cli", "video", "r2v", _PROMPT, *args, "--json"],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=1200,
        check=False,
    )


@pytest.mark.e2e_auth
def test_two_video_refs_are_refused_before_any_browser(
    e2e_env: RedactedEnv, tmp_path: Path
) -> None:
    proc = _r2v(
        e2e_env,
        "--ref",
        str(_clip(tmp_path / "a.mp4")),
        "--ref",
        str(_clip(tmp_path / "b.mov")),
    )
    assert proc.returncode == 2, proc.stderr[-2000:]
    assert "at most one video --ref" in json.loads(proc.stdout)["error"]["detail"]


@pytest.mark.e2e_video
def test_a_clip_and_an_image_render_one_edit_of_the_clip(
    e2e_env: RedactedEnv, tmp_path: Path
) -> None:
    if os.environ.get("GFLOW_CLI_E2E_RUN_VIDEO", "") != "1":
        pytest.skip("set GFLOW_CLI_E2E_RUN_VIDEO=1 to spend credits on the clip r2v e2e")
    out = tmp_path / "edited.mp4"
    proc = _r2v(
        e2e_env,
        "--ref",
        str(_clip(tmp_path / "clip.mp4")),
        "--ref",
        str(_image(tmp_path / "ref.png")),
        "--model",
        "omni-1.2-flash",
        "--aspect",
        "16:9",
        "--resolution",
        "360p",
        "--out-file",
        str(out),
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    payload = json.loads(proc.stdout)
    assert payload["command"] == "video r2v"
    assert payload["request"]["mode"] == "edit"
    assert payload["request"]["reference_count"] == 1
    with av.open(str(out)) as container:
        assert float(container.duration or 0) / av.time_base == pytest.approx(
            _CLIP_SECONDS, abs=0.5
        )
