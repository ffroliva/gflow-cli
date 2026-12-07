r"""Does ``localStorage['flow-video-upload-consent-dismissed']`` alone gate Flow's video
upload-rights dialog? ($0, #1496)

The 2026-12-01 spike record rests on a contributor's report that Flow keeps the video
consent only in the page's localStorage under that key, with no request. #1496 would let
the account owner record the acceptance in a gflow profile by writing the key (the design
adopted is a per-profile command, ``gflow auth accept-upload-terms``). That is only sound
if the key is the whole gate, and if gflow can write it at a moment the app honours.

Each arm drives the shipped upload path (``_mc_upload_video._upload``) and records
whether ``<flow-upload-consent-dialog>`` appeared and whether the upload request left the
page. **Every request to the video upload route is aborted by ``page.route``**, so no file
is stored. The dialog is never clicked: a probe must not affirm rights for the owner.
Between arms the page is reloaded, which dismisses an open dialog without answering it.
The key's original value is restored at the end.

Arms:
  A  key = "false", no reload          (control: expect the dialog, no request)
  B  key = "true",  set after load      (does the app read the key when the dialog is due?)
  C  key = "true",  then reload         (does the app keep, or overwrite, a value set
                                         before it boots?)
  D  key removed,   then reload         (what does the app write by itself on load?)
  E  the home page (no project): key removed + reload, then "true" + reload
  F  back in the editor after E          (is a value written on the home page honoured?)

Readings for E/F (registered 2026-12-07, before the home-page run): E writes "false" and keeps
"true", F proceeds -> a per-profile command can work on the home page. E writes nothing ->
the home page does not boot the code that owns the key; the command must open a project.

Pre-registered readings (written before the run):

| A | B | C | Reading |
|---|---|---|---|
| dialog | request | request | key is the gate; writing it at upload time works |
| dialog | dialog | request | the app reads it only at boot -> write it before load |
| dialog | dialog | dialog | the key alone is not the gate -> design does NOT hold; re-spike |
| no dialog | - | - | control failed (profile already consented elsewhere?) -> settles nothing |

    uv run python scripts/dev/spike_video_upload_consent_key.py <profile> <project-id>
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from gflow_cli.api.transports import _mc_upload_video  # noqa: E402
from gflow_cli.api.transports._mc_upload_consent import UPLOAD_CONSENT_DIALOG  # noqa: E402
from gflow_cli.api.transports._mc_upload_video import VIDEO_UPLOAD_PATH_MARKER  # noqa: E402
from gflow_cli.api.transports.migrated_composer import MigratedComposer  # noqa: E402

from _spike_common import build_client, default_out_path, resolve_profile_dir, step  # noqa: E402, isort: skip

KEY = "flow-video-upload-consent-dismissed"
#: Long enough for the dialog or the request to show; the full size-scaled budget is not
#: needed, because an aborted request never gets a reply.
_ARM_BUDGET_S = 25.0
_HOME = "https://flow.google.com/"
#: The home page has no editor to wait for; give the app time to boot and write its default.
_HOME_SETTLE_MS = 8_000


def _make_clip() -> Path:
    clip = default_out_path("spike_consent_clip", ".mp4")
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise SystemExit("ffmpeg is required to synthesise the 1 s test clip")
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


async def _get_key(page: Any) -> str | None:
    return await page.evaluate(f"() => localStorage.getItem({json.dumps(KEY)})")


async def _set_key(page: Any, value: str | None) -> None:
    if value is None:
        await page.evaluate(f"() => localStorage.removeItem({json.dumps(KEY)})")
    else:
        await page.evaluate(f"() => localStorage.setItem({json.dumps(KEY)}, {json.dumps(value)})")


async def _arm(
    page: Any, project_id: str, clip: Path, label: str, aborted: list[str]
) -> dict[str, Any]:
    before = len(aborted)
    key_at_start = await _get_key(page)
    t0 = time.monotonic()
    outcome: str
    try:
        await asyncio.wait_for(_mc_upload_video._upload(page, project_id, clip), _ARM_BUDGET_S)  # noqa: SLF001
        outcome = "uploaded (abort did not hold!)"
    except TimeoutError:
        outcome = "timeout"
    except Exception as exc:  # noqa: BLE001 - the failure IS the measurement
        outcome = f"{type(exc).__name__}: {str(exc)[:160]}"
    dialog = await page.locator(UPLOAD_CONSENT_DIALOG).count()
    row = {
        "arm": label,
        "key_at_start": key_at_start,
        "key_after": await _get_key(page),
        "consent_dialog_count": dialog,
        "upload_requests_left_page": len(aborted) - before,
        "outcome": outcome,
        "seconds": round(time.monotonic() - t0, 1),
    }
    step(label, json.dumps(row))
    return row


async def _main(profile: str, project_id: str, out: Path) -> int:
    clip = _make_clip()
    rows: list[dict[str, Any]] = []
    aborted: list[str] = []
    async with build_client(resolve_profile_dir(profile)) as client:
        page = client._page  # noqa: SLF001 - dev instrument
        assert page is not None

        async def abort_upload(route: Any) -> None:
            aborted.append(route.request.url[:120])
            await route.abort()

        await page.route(f"**{VIDEO_UPLOAD_PATH_MARKER}**", abort_upload)
        composer = MigratedComposer()

        async def fresh() -> None:
            await page.reload()
            await composer.ensure_editor(page, project_id)

        await composer.ensure_editor(page, project_id)
        original = await _get_key(page)
        step("baseline", f"{KEY}={original!r}")
        try:
            await _set_key(page, "false")
            rows.append(await _arm(page, project_id, clip, "A false/no-reload", aborted))
            await fresh()
            await _set_key(page, "true")
            rows.append(await _arm(page, project_id, clip, "B true/set-after-load", aborted))
            await _set_key(page, "true")
            await fresh()
            rows.append(await _arm(page, project_id, clip, "C true/reload", aborted))
            await _set_key(page, None)
            await fresh()
            rows.append({"arm": "D removed/reload", "key_written_by_app": await _get_key(page)})
            step("D", json.dumps(rows[-1]))
            # E/F: the home page, which a per-profile command would open (no project).
            await page.goto(_HOME)
            await _set_key(page, None)
            await page.reload()
            await page.wait_for_timeout(_HOME_SETTLE_MS)
            home_default = await _get_key(page)
            await _set_key(page, "true")
            await page.reload()
            await page.wait_for_timeout(_HOME_SETTLE_MS)
            rows.append(
                {
                    "arm": "E home",
                    "url": page.url[:80],
                    "key_written_by_app": home_default,
                    "true_after_reload": await _get_key(page),
                }
            )
            step("E", json.dumps(rows[-1]))
            await composer.ensure_editor(page, project_id)
            rows.append(await _arm(page, project_id, clip, "F home-true/editor", aborted))
        finally:
            # Written first so the rows survive a restore that fails on a dead page.
            out.write_text(
                json.dumps({"profile": profile, "original": original, "arms": rows}, indent=2)
            )
            step("out", str(out))
            await _set_key(page, original)
            step("restore", f"{KEY}={await _get_key(page)!r}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="video upload consent key spike (#1496)")
    parser.add_argument("profile")
    parser.add_argument("project_id")
    args = parser.parse_args()
    return asyncio.run(_main(args.profile, args.project_id, default_out_path("spike_consent_key")))


if __name__ == "__main__":
    raise SystemExit(main())
