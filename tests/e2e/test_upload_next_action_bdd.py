"""E2E: a failed upload on flow.google.com names the action its cause needs (#1914).

Binds ``tests/features/upload_next_action.feature``. Selected by ``-m e2e_image``; needs
``GFLOW_CLI_E2E_PROJECT``, a project on the e2e profile. Every row needs the profile's
upload consent for its media and skips without it (for video, ``gflow auth
accept-upload-terms``, the account owner's to give); the video rows also need ``ffmpeg``. The
chooser rows skip under ``GFLOW_CLI_BROWSER_ENGINE=patchright``.

**Why an e2e.** Offline, a fake page proves each raise site sets its ``next_action``. Only
Flow's real editor proves the fault reaches that raise site: the real chooser, the real
upload request and the real reply, with one thing changed per row.

**How each fault is provoked.**

- *The chooser is handed nothing*: Playwright's ``FileChooser.set_files`` does nothing, so no upload
  request leaves the page and no dialog opens.
- *The reply is withheld*: the upload request is forwarded to Flow (``route.fetch``), so Flow
  stores the file, and the reply is then aborted before the app reads it (#719 shape B).
- *The 200 reply is altered*: Flow's real reply is forwarded with its ids removed, or with the
  project id put in place of the first one.

The upload budget is cut to 30 s so a timeout row does not wait the full minute.

**Cost.** Zero credits. Each image row leaves one image in the
project; each video row may leave a 1 s clip.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from playwright.async_api import FileChooser
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports import _mc_upload_frame, _mc_upload_video
from gflow_cli.api.transports._mc_common import (
    UUID_RE,
    _project_snapshot,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.api.transports._mc_upload_consent import read_video_consent
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.errors import MediaUploadRejectedError, UploadConsentRequiredError, is_retryable
from gflow_cli.json_output import exit_code_for

scenarios("../features/upload_next_action.feature")

_BUDGET_S = 30.0
_IMAGE_ROUTE = re.compile(r"batchexecute.*rpcids=maseQ")
_VIDEO_ROUTE = f"**{_mc_upload_video.VIDEO_UPLOAD_PATH_MARKER}**"
_UPLOAD_NAME = re.compile(r'\(upload=("(?:[^"\\]|\\.)*")\)')  # JSON-quoted (#1917)


@given(parsers.parse("the editor of an existing project where {fault}"), target_fixture="world")
def _world(fault: str, e2e_profile_dir: Path) -> dict[str, Any]:
    project = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip()
    if not project:
        pytest.skip("needs GFLOW_CLI_E2E_PROJECT, a project on the e2e profile")
    return {"fault": fault, "profile": e2e_profile_dir, "project": project}


def _route_handler(world: dict[str, Any]) -> Any:
    fault, project = world["fault"], world["project"]

    async def handle(route: Any) -> None:
        response = await route.fetch()  # Flow receives the upload in every row
        if "withheld" in fault:
            await route.abort()
            return
        body = await response.text()
        if "project id first" in fault:
            body = UUID_RE.sub(project, body, count=1)
        elif body.lstrip().startswith(("{", ")]}'")):  # the final reply, not a chunk ack
            body = UUID_RE.sub("removed", body)
        await route.fulfill(response=response, body=body)

    return handle


def _image(tmp_path: Path) -> Path:
    path = tmp_path / "upload.png"
    Image.new("RGB", (512, 512), (60, 120, 200)).save(path)
    return path


def _clip(tmp_path: Path) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg is required to make the 1 s test clip")
    clip = tmp_path / "upload.mp4"
    subprocess.run(  # noqa: S603 - fixed argv, local tool
        [ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=gray:s=320x240:d=1"]
        + ["-pix_fmt", "yuv420p", str(clip)],
        check=True,
    )
    return clip


async def _run(world: dict[str, Any], kind: str, path: Path) -> None:
    project, fault = world["project"], world["fault"]
    async with FlowApiClient(
        profile_dir=world["profile"], visibility=BrowserVisibility.HEADLESS
    ) as client:
        page: Any = client.page
        composer = MigratedComposer()
        await composer.ensure_editor(page, project)
        if kind == "video" and await read_video_consent(page) != "true":
            pytest.skip("the profile has not recorded video upload consent (owner-only)")
        if "chooser" not in fault:
            await page.route(
                _IMAGE_ROUTE if kind == "image" else _VIDEO_ROUTE, _route_handler(world)
            )
        try:
            if kind == "image":
                await composer.upload(page, project, path)
            else:
                await _mc_upload_video.upload_video(page, project, path)
        except UploadConsentRequiredError as exc:
            if "chooser" in fault:  # nothing was chosen, so no terms dialog can be the cause
                pytest.fail(f"exit 46 on a row that chose no file: {exc.detail}")
            pytest.skip("the profile has not accepted Flow's upload terms (owner-only)")
        except MediaUploadRejectedError as exc:
            world["error"] = exc
        else:
            pytest.fail(f"the {kind} upload succeeded under the fault: {fault}")
        named = _UPLOAD_NAME.search(world["error"].detail or "")
        if kind == "image" and named and world["error"].next_action == "reconcile":
            name = world["name"] = json.loads(named.group(1))
            try:  # only the "project holds" scenario asserts on the lookup
                _, tiles = await _project_snapshot(page, project, upload_name=name)
            except Exception as exc:  # noqa: BLE001 - reported by the step that needs it
                world["lookup_error"] = repr(exc)
            else:
                world["held"] = [t["id"] for t in tiles if t["name"] == name]


@when(parsers.parse("an {kind} upload runs"))
@when(parsers.parse("a {kind} upload runs"))
def _upload(
    world: dict[str, Any], kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_mc_upload_frame, "FRAME_UPLOAD_S", _BUDGET_S)
    monkeypatch.setattr(_mc_upload_video, "video_upload_timeout_s", lambda _size: _BUDGET_S)
    if "chooser" in world["fault"]:
        if os.environ.get("GFLOW_CLI_BROWSER_ENGINE", "").strip().lower() == "patchright":
            pytest.skip("the chooser fault patches Playwright's FileChooser, not patchright's")

        async def hand_nothing(self: FileChooser, *_args: Any, **_kwargs: Any) -> None:
            del self

        monkeypatch.setattr(FileChooser, "set_files", hand_nothing)
    path = _image(tmp_path) if kind == "image" else _clip(tmp_path)
    asyncio.run(_run(world, kind, path))


@then(parsers.parse('it fails with exit 27, next_action "{action}" and retryable {retryable}'))
def _envelope(world: dict[str, Any], action: str, retryable: str) -> None:
    error = world["error"]
    assert exit_code_for(error) == 27, repr(error)
    assert error.next_action == action, f"{error.next_action!r}: {error.detail}"
    assert is_retryable(error) is (retryable == "true")
    assert error.charged == "no"


@then("the project holds the upload the error names")
def _held(world: dict[str, Any]) -> None:
    assert world["error"].next_action == "reconcile", world["error"].detail
    assert "name" in world, f"no upload name in: {world['error'].detail}"
    assert "held" in world, world.get("lookup_error")
    assert len(world["held"]) == 1, f"{world['name']} found {len(world['held'])} times"
