"""Live E2E for `gflow image upload` on the host Flow serves (#1200).

The upload is the same write a local `image i2i --ref` file takes (`maseQ` on
flow.google.com, the REST upload on labs.google), and its id is only useful if a
later `--ref <id>` in the same project binds it without uploading the file again.

Costs zero credits: two uploads and one image generation (daily image quota).

Opt in with::

    GFLOW_CLI_E2E_PROFILE=<profile-name> uv run pytest -m e2e_image -v \\
        tests/e2e/test_image_upload_e2e.py
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from PIL import Image

from gflow_cli.api.video import is_media_uuid
from tests.e2e.test_image_uuid_ref_e2e import _events, _json_payload, _run_gflow

if TYPE_CHECKING:
    from pathlib import Path

    from tests.e2e._redacted_env import RedactedEnv

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_image]

#: Logged by an upload on either path: the direct write, or the composer's own upload.
_UPLOAD_EVENTS = {"direct.upload", "migrated.reference_uploaded"}


def _upload(env: RedactedEnv, path: Path, *extra: str) -> tuple[dict[str, object], set[str]]:
    """Run one upload; return its JSON payload and the names of the events it logged."""
    proc = _run_gflow(["image", "upload", str(path), "--json", *extra], env)
    assert proc.returncode == 0, proc.stderr[-2000:]
    payload = _json_payload(proc.stdout)
    assert payload["status"] == "ok"
    assert is_media_uuid(str(payload["media_id"]))
    assert payload["mime"] == "image/png"
    assert payload["bytes"] == path.stat().st_size
    return payload, set(_events(proc.stderr))


def test_e2e_upload_returns_an_id_that_ref_binds_in_the_same_project(
    e2e_env: RedactedEnv, tmp_path: Path
) -> None:
    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    Image.new("RGB", (512, 512), (40, 110, 180)).save(first)
    Image.new("RGB", (512, 512), (180, 110, 40)).save(second)

    created, _ = _upload(e2e_env, first)  # no --project: a new project is created
    project = str(created["project_id"])

    into, events = _upload(e2e_env, second, "--project", project)
    # The upload event is observable, so its absence in the i2i run below means something.
    assert _UPLOAD_EVENTS & events, f"no upload event in the upload run: {sorted(events)}"
    assert into["project_id"] == project
    assert into["media_id"] != created["media_id"]

    proc = _run_gflow(
        [
            "image",
            "i2i",
            "the same colour, as a wooden block on a table",
            "--ref",
            str(into["media_id"]),
            "--project",
            project,
            "--model",
            "nano2",
            "--json",
        ],
        e2e_env,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    reuploads = _UPLOAD_EVENTS & set(_events(proc.stderr))
    assert not reuploads, f"the uploaded id was uploaded again: {reuploads}"
