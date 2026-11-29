"""E2E: ``gflow video upscale --json`` prints the saved result as JSON (#1572).

Runs the CLI as a subprocess on a live profile: a 1080p export of a clip already
in the profile's catalog, with ``--project`` given (the subprocess gets an empty catalog, so
the download-menu route runs). Asserts that stdout is exactly one JSON object with the
fields the MCP tool returns and that the file it names exists.

**Cost.** 1080p only: the export measured 0 credits (2026-10-07 on the menu path). Each run
can leave one 1080p export of that clip in its project.

Run with:
    GFLOW_CLI_E2E_PROFILE=<profile> uv run pytest -m e2e_auth -o faulthandler_timeout=0 \
        tests/e2e/test_upscale_json_cli_e2e.py -v
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from gflow_cli.config import get_settings, reset_settings

if TYPE_CHECKING:
    from tests.e2e._redacted_env import RedactedEnv

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]


#: Clips tried before a missing 1080p offer becomes a skip.
_CLIP_TRIES = 8


def _catalogued_clips(profile: str, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Recent Omni 1.2 Flash clips from the user's real catalog, newest first."""
    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)
    monkeypatch.delenv("GFLOW_CLI_HOME", raising=False)
    reset_settings()
    with sqlite3.connect(get_settings().resolved_db_path()) as conn:
        rows = conn.execute(
            "SELECT flow_media_id, flow_project_id FROM assets WHERE kind = 'video' "
            "AND profile_name = ? AND model = 'omni_1_2_flash' AND flow_project_id IS NOT NULL "
            "ORDER BY created_at DESC LIMIT ?",
            (profile, _CLIP_TRIES),
        ).fetchall()
    reset_settings()
    if not rows:
        pytest.skip(f"no catalogued Omni 1.2 Flash clip for profile {profile!r}")
    return [(str(r[0]), str(r[1])) for r in rows]


def test_video_upscale_json_prints_the_saved_result(
    e2e_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out_dir = tmp_path / "upscaled"
    for media_id, project_id in _catalogued_clips(e2e_env["GFLOW_CLI_PROFILE"], monkeypatch):
        proc = subprocess.run(
            [sys.executable, "-m", "gflow_cli", "video", "upscale", media_id, "--scale", "1080p"]
            + ["--project", project_id, "--out", str(out_dir), "--json"],
            capture_output=True,
            text=True,
            check=False,
            env=e2e_env,
        )
        assert proc.stdout.lstrip().startswith("{"), (
            f"exit {proc.returncode}: {proc.stderr[-2000:]}"
        )
        payload = json.loads(proc.stdout)  # success or failure, stdout is one JSON object
        if proc.returncode != 22:
            break
        # Flow does not offer 1080p for this clip: the failure is the JSON error, exit 22.
        assert payload["status"] == "fail"
        assert payload["error"]["exit_code"] == 22
    else:
        pytest.skip(f"Flow offered 1080p for none of {_CLIP_TRIES} catalogued clips")
    assert proc.returncode == 0, f"exit {proc.returncode}: {proc.stdout[-2000:]}"
    assert payload["status"] == "ok"
    assert (payload["media_id"], payload["project_id"]) == (media_id, project_id)
    assert (payload["scale"], payload["route"]) == ("1080p", "ui")
    assert payload["visibility"] in {"headed", "headless"}
    saved = Path(payload["path"])
    assert saved.is_file()
    assert payload["bytes"] == saved.stat().st_size > 0
