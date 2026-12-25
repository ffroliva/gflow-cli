"""E2E: ``gflow image|video upscale --json`` prints the saved result as JSON (#1572).

Runs the CLI as a subprocess on a live profile: a 2K image upscale and a 1080p video export
of items already in the profile's catalog, with ``--project`` given (the subprocess gets an
empty catalog; the route, direct or the download menu, is the product's choice). Asserts
that stdout is exactly one JSON object with the fields the MCP tool returns and that the
file it names exists. An item Flow offers no such scale for must print the JSON error with
exit 22, and the next one is tried.

**Cost.** 0 credits: a 2K image upscale and a 1080p export measured 0 credits (2026-10-07,
menu path). Each run can leave one 1080p export of a clip in its project.

A third test runs ``video upscale`` with no ``--scale`` on a Veo 3.1 Lite clip (#1344).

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
from tests.e2e.conftest import (
    OMNI_AT_720P,
    add_saved_short_side,
    skip_if_1080p_refused_on_plan,
    skip_if_refused_and_scale_disabled,
)

if TYPE_CHECKING:
    from tests.e2e._redacted_env import RedactedEnv

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]

#: Items tried before a missing scale offer becomes a skip.
_TRIES = 8
#: kind -> (scale, extra SQL filter): see ``OMNI_AT_720P`` for the 1080p clips.
_CASES = {
    "video": ("1080p", OMNI_AT_720P),
    "image": ("2k", ""),
}


def _catalogued(
    kind: str, env: RedactedEnv, monkeypatch: pytest.MonkeyPatch, where: str | None = None
) -> list[tuple[str, str]]:
    """Recent catalogued items of ``kind`` from the user's real catalog, newest first.

    The catalog is read from the real home ``e2e_env`` restored for the subprocess (a custom
    ``GFLOW_CLI_HOME`` included); the subprocess keeps its own empty database.
    """
    profile = env["GFLOW_CLI_PROFILE"]
    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)
    if home := env.get("GFLOW_CLI_HOME"):
        monkeypatch.setenv("GFLOW_CLI_HOME", home)
    else:
        monkeypatch.delenv("GFLOW_CLI_HOME", raising=False)
    reset_settings()
    with sqlite3.connect(get_settings().resolved_db_path()) as conn:
        add_saved_short_side(conn)
        rows = conn.execute(
            "SELECT flow_media_id, flow_project_id FROM assets WHERE kind = ? "
            "AND profile_name = ? AND flow_project_id IS NOT NULL "
            # A failed generation has no media for Flow's editor to load (#1868).
            "AND status IN ('ready', 'MEDIA_GENERATION_STATUS_SUCCESSFUL') "
            f"{where or _CASES[kind][1]} "
            "ORDER BY created_at DESC LIMIT ?",
            (kind, profile, _TRIES),
        ).fetchall()
    reset_settings()
    if not rows:
        pytest.skip(f"no catalogued {kind} matches {where or _CASES[kind][1]!r} for {profile!r}")
    return [(str(r[0]), str(r[1])) for r in rows]


@pytest.mark.parametrize("kind", ["image", "video"])
def test_upscale_json_prints_the_saved_result(
    kind: str, e2e_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    scale = _CASES[kind][0]
    out_dir = tmp_path / "upscaled"
    for media_id, project_id in _catalogued(kind, e2e_env, monkeypatch):
        proc = subprocess.run(
            [sys.executable, "-m", "gflow_cli", kind, "upscale", media_id, "--scale", scale]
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
        if proc.returncode == 10 and kind == "video":
            skip_if_refused_and_scale_disabled(
                payload["error"], e2e_env, project_id, media_id, scale
            )
        if proc.returncode != 22:
            break
        # Flow does not offer this scale for the item: the failure is the JSON error, exit 22.
        assert payload["status"] == "fail"
        assert payload["error"]["exit_code"] == 22
        skip_if_1080p_refused_on_plan(payload["error"])  # the account, not this item
    else:
        pytest.skip(f"Flow offered {scale} for none of {_TRIES} catalogued {kind} items")
    assert proc.returncode == 0, f"exit {proc.returncode}: {proc.stdout[-2000:]}"
    assert payload["status"] == "ok"
    assert (payload["media_id"], payload["project_id"]) == (media_id, project_id)
    assert payload["scale"] == scale
    # The route is not this test's subject (test_direct_upscale_scales_e2e pins it): a 2K image
    # goes direct since #1888, and a clip goes direct when Flow's listing confirms it (#1890).
    assert payload["route"] in {"direct", "ui"}
    # A direct read of an export Flow already holds launches no browser (visibility null).
    no_browser = {None} if payload["route"] == "direct" else set()
    assert payload["visibility"] in {"headed", "headless"} | no_browser
    saved = Path(payload["path"])
    assert saved.is_file()
    assert payload["bytes"] == saved.stat().st_size > 0


def test_video_upscale_without_scale_exports_a_scale_flow_lists(
    e2e_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """#1344: no ``--scale`` on a Veo 3.1 Lite clip exports instead of exiting 22.

    That clip's menu listed 270p and 720p on 2026-11-18, and 720p, 1080p and 4K on other
    accounts later, so the default is 1080p or 720p: both measured free. Never 4K.
    """
    out_dir = tmp_path / "upscaled"
    clips = _catalogued("video", e2e_env, monkeypatch, where="AND model = 'veo_3_1_lite'")
    media_id, project_id = clips[0]
    proc = subprocess.run(
        [sys.executable, "-m", "gflow_cli", "video", "upscale", media_id]
        + ["--project", project_id, "--out", str(out_dir), "--json"],
        capture_output=True,
        text=True,
        check=False,
        env=e2e_env,
    )
    assert proc.returncode == 0, (
        f"exit {proc.returncode}: {proc.stdout[-2000:]} {proc.stderr[-2000:]}"
    )
    payload = json.loads(proc.stdout)
    assert payload["scale"] in {"1080p", "720p"}, payload
    saved = Path(payload["path"])
    assert saved.name == f"{media_id}_{payload['scale']}.mp4"
    assert payload["bytes"] == saved.stat().st_size > 0
