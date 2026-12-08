"""E2E: the video upload consent, before and after `gflow auth accept-upload-terms` (#1496).

One $0 ``e2e_auth`` test on a profile served flow.google.com:

1. With Flow's key set to ``"false"`` (and the editor reloaded, since Flow reads it at
   boot), the production upload path (``_mc_upload_video._upload``) meets
   ``<flow-upload-consent-dialog>`` and raises ``UploadConsentRequiredError``, exit 46.
2. The real command runs through ``CliRunner`` with its terminal checks patched and the
   profile name typed back, and reports the acceptance recorded.
3. A new browser on the profile reads ``"true"``: the value outlived the browser.
4. A second upload shows no dialog and its request leaves the page.

Every request to the video upload route is aborted, so nothing is stored and nothing is
spent. The key's original value is restored at the end, whatever happened.

Opt in with ``GFLOW_CLI_E2E_RUN_CONSENT=1``: it changes the profile's consent state for
the duration of the test. Env: ``GFLOW_CLI_E2E_PROFILE``, ``GFLOW_CLI_E2E_PROJECT`` (a
project on that profile). Needs ``ffmpeg`` to make the 1 s clip.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from gflow_cli import cli_auth_upload_terms
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports import _mc_upload_video
from gflow_cli.api.transports._mc_upload_consent import (
    UPLOAD_CONSENT_DIALOG,
    VIDEO_CONSENT_KEY,
    read_video_consent,
)
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.cli import main
from gflow_cli.errors import UploadConsentRequiredError
from gflow_cli.json_output import exit_code_for

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]

_UPLOAD_ROUTE = f"**{_mc_upload_video.VIDEO_UPLOAD_PATH_MARKER}**"
_UPLOAD_BUDGET_S = 25.0


def _clip(tmp_path: Path) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg is required to make the 1 s test clip")
    clip = tmp_path / "consent.mp4"
    subprocess.run(  # noqa: S603 - fixed argv, local tool
        [
            ffmpeg,
            "-y",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=gray:s=320x240:d=1",
            "-pix_fmt",
            "yuv420p",
            str(clip),
        ],
        check=True,
    )
    return clip


async def _in_editor(
    profile_dir: Path, project: str, body: Callable[[Any, list[str]], Awaitable[Any]]
) -> Any:
    """Open the project editor with the upload route aborted, then run ``body``."""
    async with FlowApiClient(profile_dir=profile_dir, visibility=BrowserVisibility.HEADED) as c:
        page: Any = c.page
        aborted: list[str] = []

        async def abort(route: Any) -> None:
            aborted.append(route.request.url)
            await route.abort()

        await page.route(_UPLOAD_ROUTE, abort)
        await MigratedComposer().ensure_editor(page, project)
        return await body(page, aborted)


async def _set_and_reboot(page: Any, project: str, value: str | None) -> None:
    script = (
        "k => window.localStorage.removeItem(k)"
        if value is None
        else f"k => window.localStorage.setItem(k, {json.dumps(value)})"
    )
    await page.evaluate(script, VIDEO_CONSENT_KEY)
    await page.reload()
    await MigratedComposer().ensure_editor(page, project)


async def _upload(page: Any, project: str, clip: Path) -> BaseException | None:
    try:
        upload = _mc_upload_video._upload  # pyright: ignore[reportPrivateUsage]
        await asyncio.wait_for(upload(page, project, clip), _UPLOAD_BUDGET_S)
    except BaseException as exc:  # noqa: BLE001 - the outcome is the measurement
        return exc
    return None


def test_the_owner_command_clears_the_consent_dialog_for_later_uploads(
    e2e_profile_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.environ.get("GFLOW_CLI_E2E_RUN_CONSENT") != "1":
        pytest.skip("changes the profile's upload consent; opt in with GFLOW_CLI_E2E_RUN_CONSENT=1")
    project = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip()
    if not project:
        pytest.skip("needs GFLOW_CLI_E2E_PROJECT, a project on the e2e profile")
    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    clip = _clip(tmp_path)

    async def read(page: Any, _aborted: list[str]) -> str | None:
        return await read_video_consent(page)

    async def before(page: Any, aborted: list[str]) -> tuple[Any, int]:
        await _set_and_reboot(page, project, "false")
        return await _upload(page, project, clip), len(aborted)

    original = asyncio.run(_in_editor(e2e_profile_dir, project, read))
    try:
        # The write is inside the try, so a failure after it still restores the value.
        refused, sent_before = asyncio.run(_in_editor(e2e_profile_dir, project, before))
        # Scenario 1: the consent element, exit 46, nothing left the page.
        assert isinstance(refused, UploadConsentRequiredError), repr(refused)
        assert exit_code_for(refused) == 46
        assert sent_before == 0

        monkeypatch.setattr(cli_auth_upload_terms, "_stdin_is_a_terminal", lambda: True)
        monkeypatch.setattr(cli_auth_upload_terms, "_stdout_is_a_terminal", lambda: True)
        result = CliRunner().invoke(
            main, ["auth", "accept-upload-terms", "--profile", profile], input=f"{profile}\n"
        )
        assert result.exit_code == 0, result.output
        assert result.output.splitlines()[-1].startswith("Video upload acceptance recorded")

        async def after(page: Any, aborted: list[str]) -> tuple[str | None, Any, int, int]:
            value = await read_video_consent(page)
            outcome = await _upload(page, project, clip)
            return value, outcome, len(aborted), await page.locator(UPLOAD_CONSENT_DIALOG).count()

        value, outcome, sent_after, dialogs = asyncio.run(
            _in_editor(e2e_profile_dir, project, after)
        )
        assert value == "true"  # scenario 8: a new browser on the profile still reads it
        # Scenario 20: no dialog, and the request left the page (where the route aborted it).
        assert not isinstance(outcome, UploadConsentRequiredError), repr(outcome)
        assert dialogs == 0
        assert sent_after > 0
    finally:

        async def restore(page: Any, _aborted: list[str]) -> str | None:
            await _set_and_reboot(page, project, original)
            return await read_video_consent(page)

        assert asyncio.run(_in_editor(e2e_profile_dir, project, restore)) == original
