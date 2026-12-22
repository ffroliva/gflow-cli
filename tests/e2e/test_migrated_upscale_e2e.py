"""Live proof that image and video upscaling work on Flow's migrated host (#914, #880).

Spends zero credits for 2K image upscale (uses an already-generated image from the catalog).
The video 1080p arm is opt-in: `-m e2e_video` AND `GFLOW_CLI_E2E_RUN_VIDEO=1`, like every
other video e2e. Its export was measured free (1 observation, 2026-10-07: balance 700 ->
690 across the export plus a 10-credit veo-lite control), but one observation is not a
guarantee, so it stays behind the paid-video opt-in.

Run with:
    GFLOW_CLI_E2E_PROFILE=<profile> uv run pytest -m e2e tests/e2e/test_migrated_upscale_e2e.py -v
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import structlog
from PIL import Image

from gflow_cli._cli_helpers import upscale_visibility
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.image_upscale import TargetResolution
from gflow_cli.api.transports._mc_common import promo_dismissed
from gflow_cli.api.transports.migrated_upscale import _image_menu_item
from gflow_cli.api.transports.migrated_video_upscale import mp4_track_dimensions
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.queries import list_images, list_videos
from gflow_cli.errors import UpscaleUnavailableError
from tests.e2e._visibility import OUTER_VISIBILITY, expected_visibility

pytestmark = [pytest.mark.e2e]

#: 2K's nominal long side is 2048; a 1K source tops out well below this.
_2K_LONG_SIDE_FLOOR = 2000


def _events(capture: structlog.testing.LogCapture) -> list[str]:
    return [str(e["event"]) for e in capture.entries]


#: Clips tried before a capability refusal (#967) or a run of stored exports (#1891) becomes
#: a skip; a refusal clicks nothing.
_CLIP_TRIES = 5
#: The only catalog status of a clip Flow finished rendering.
_SUCCESSFUL = "MEDIA_GENERATION_STATUS_SUCCESSFUL"


async def _export_first_offered(
    client: FlowApiClient,
    rows: list[Any],
    *,
    scale: str,
    out_for: Any,
) -> tuple[Any, Any]:
    """Export ``scale`` from the newest clip Flow offers it for: ``(row, result)``.

    Exit 22 (``UpscaleUnavailableError``) is Flow declining that scale for that clip,
    an answer about the account, not about gflow, so the next clip is tried. Every
    other error propagates: selector drift (exit 23) must stay a failure (#967).
    """
    refused: list[str] = []
    for row in rows[:_CLIP_TRIES]:
        try:
            result = await client.upsample_video(
                media_id=row.media_id,
                project_id=row.project_id,
                scale=scale,
                out_path=out_for(row),
            )
        except UpscaleUnavailableError as exc:
            refused.append(f"{row.media_id}: {exc.detail}")
            continue
        return row, result
    # Exit 22 is raised only once the menu opened and its other items carried scale
    # tokens (#1338), so the driver did reach the menu; only Flow's offer was missing.
    pytest.skip(f"Flow offers no {scale} for the newest {len(refused)} clip(s): {refused}")


def _newest_per_model(rows: list[Any]) -> list[Any]:
    """The newest clip of each known model: the 2026-11-18 offers differed by model (#1338).

    Rows with no recorded model are left out: the one measured had a disabled download
    button, which is a different question from which scales Flow lists.
    """
    seen: set[str] = set()
    picked = []
    for row in rows:
        if row.model and row.model not in seen:
            seen.add(row.model)
            picked.append(row)
    return picked


@pytest.fixture
def real_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read the user's actual catalog, not the per-test isolated one."""
    from gflow_cli.config import reset_settings

    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)
    reset_settings()


def _image_upscale_visibility() -> str:
    """The image download menu is headed under ``auto`` (#1554); an explicit setting wins."""
    return "headed" if OUTER_VISIBILITY == "auto" else OUTER_VISIBILITY


@pytest.fixture()
def menu_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """2K and 4K go over direct HTTP by default (#1592); the kill switch keeps these tests on
    the download menu they exist to cover (the direct route has its own e2e)."""
    monkeypatch.setenv("GFLOW_CLI_TRANSPORT", "ui_automation")
    reset_settings()


@pytest.mark.e2e_auth
@pytest.mark.asyncio
async def test_image_menu_without_grid_e2e(
    e2e_profile_dir: Path, menu_path: None, install_log_capture: structlog.testing.LogCapture
) -> None:
    """Inspect an older image still available in the editor. Never click a scale."""
    project = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip()
    media = os.environ.get("GFLOW_CLI_E2E_UPSCALE_IMAGE", "").strip()
    if not project or not media:
        pytest.skip(
            "set GFLOW_CLI_E2E_PROJECT and GFLOW_CLI_E2E_UPSCALE_IMAGE to an existing image"
        )
    visibility = upscale_visibility(get_settings(), e2e_profile_dir, media, "2k", kind="image")
    async with FlowApiClient(profile_dir=e2e_profile_dir, visibility=visibility) as client:
        page = await client._checkout_page()  # noqa: SLF001 - observe the menu without exporting
        try:
            async with promo_dismissed(page):
                item = await _image_menu_item(page, project, media, "2K")
                assert await item.is_visible()
        finally:
            client._checkin_page(page)  # noqa: SLF001
    assert "migrated_upscale.image_editor_ready" in _events(install_log_capture)


@pytest.mark.e2e_image
@pytest.mark.asyncio
async def test_migrated_image_upscale_2k_e2e(
    e2e_profile_dir: Path,
    real_catalog: None,
    menu_path: None,
    tmp_path: Path,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """Live proof: 2K image upscale on flow.google.com via SPrCad wire ($0)."""
    profile = os.environ.get("GFLOW_CLI_E2E_PROFILE", "").strip()
    if not profile:
        pytest.skip("GFLOW_CLI_E2E_PROFILE required")

    db_path = get_settings().resolved_db_path()
    rows = list_images(db_path=db_path, profile=profile, limit=20, offset=0)
    usable = [r for r in rows if r.project_id]
    if not usable:
        pytest.skip(f"no catalogued images for profile {profile!r} to upscale")

    # The NEWEST row, not the first one with a file on disk: the on-disk preference
    # reached back to an image no longer on its project's grid and failed exit 23 on
    # untouched develop as well (A/B-controlled, 2026-10-10, #957). The size comparison
    # below still runs whenever this row's original happens to be on disk.
    row = usable[0]
    assert row.project_id is not None
    out_file = tmp_path / f"{row.media_id}_2k.jpg"

    # The production launch rule (#1554): an image upscale stays headed under ``auto``.
    visibility = upscale_visibility(
        get_settings(), e2e_profile_dir, row.media_id, "2k", kind="image"
    )
    assert visibility.value == _image_upscale_visibility()
    async with FlowApiClient(profile_dir=e2e_profile_dir, visibility=visibility) as client:
        result = await client.upsample_image(
            media_id=row.media_id,
            project_id=row.project_id,
            target_resolution=TargetResolution.RES_2K,
            out_path=out_file,
        )

    saved_path = Path(str(result))
    assert saved_path.exists(), f"reported {saved_path} but nothing written"
    data = saved_path.read_bytes()
    assert len(data) > 100_000, f"implausibly small for 2K image: {len(data)} bytes"
    assert data[:8] == b"\x89PNG\r\n\x1a\n" or data[:3] == b"\xff\xd8\xff", (
        "output is not a valid PNG or JPEG"
    )
    with Image.open(saved_path) as im:
        out_w, out_h = im.size
    assert max(out_w, out_h) >= _2K_LONG_SIDE_FLOOR, f"not 2K: {out_w}x{out_h}"
    if row.local_path and Path(row.local_path).is_file():
        with Image.open(row.local_path) as src:
            src_w, src_h = src.size
        assert out_w > src_w and out_h > src_h, (
            f"upscale {out_w}x{out_h} is not larger than source {src_w}x{src_h}"
        )
    # flow.google.com was the host driven: the migrated transport ran end to end.
    seen = _events(install_log_capture)
    for required in (
        "migrated_upscale.navigate",
        "migrated_upscale.image_editor_ready",  # not the grid fallback
        "migrated_upscale.completed",
    ):
        assert required in seen, f"{required} missing; events: {seen}"


@pytest.mark.e2e_image
@pytest.mark.asyncio
async def test_mcp_upscale_image_2k_e2e(
    e2e_profile_dir: Path,
    real_catalog: None,
    menu_path: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The MCP twin, run separately: ``gflow_upscale_image`` resolves the profile, finds
    the project and drives the same migrated transport ($0). The CLI run proves the
    service; only this proves the adapter an agent actually calls (#957)."""
    from gflow_cli.mcp import tools

    profile = os.environ.get("GFLOW_CLI_E2E_PROFILE", "").strip()
    if not profile:
        pytest.skip("GFLOW_CLI_E2E_PROFILE required")
    rows = list_images(
        db_path=get_settings().resolved_db_path(), profile=profile, limit=20, offset=0
    )
    row = next((r for r in rows if r.project_id), None)
    if row is None:
        pytest.skip(f"no catalogued images for profile {profile!r} to upscale")

    # MCP may only write inside the output dir (GHSA-hqfj-4jww-76f2).
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    reset_settings()
    try:
        result: dict[str, Any] = await tools.gflow_upscale_image(
            media_id=row.media_id, scale="2k", out_dir=str(tmp_path), profile=profile
        )
    finally:
        reset_settings()

    assert result.get("status") == "ok", f"MCP upscale failed: {result}"
    assert result.get("visibility") == _image_upscale_visibility(), result
    saved = Path(result["path"])
    assert saved.is_file(), f"reported {saved} but nothing written"
    with Image.open(saved) as im:
        assert max(im.size) >= _2K_LONG_SIDE_FLOOR, f"not 2K: {im.size}"


@pytest.mark.e2e_video
@pytest.mark.asyncio
async def test_migrated_video_upscale_1080p_e2e(
    e2e_profile_dir: Path,
    real_catalog: None,
    tmp_path: Path,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """Live proof: 1080p video upscale on flow.google.com."""
    if os.environ.get("GFLOW_CLI_E2E_RUN_VIDEO", "") != "1":
        pytest.skip("set GFLOW_CLI_E2E_RUN_VIDEO=1 to include the 1080p video export e2e")
    profile = os.environ.get("GFLOW_CLI_E2E_PROFILE", "").strip()
    if not profile:
        pytest.skip("GFLOW_CLI_E2E_PROFILE required")

    db_path = get_settings().resolved_db_path()
    rows = list_videos(db_path=db_path, profile=profile, limit=100, offset=0)
    usable = [r for r in rows if r.project_id]
    if not usable:
        pytest.skip(f"no catalogued videos for profile {profile!r} to upscale")

    async with FlowApiClient(profile_dir=e2e_profile_dir) as client:
        _row, result = await _export_first_offered(
            client,
            # Veo 3.1 Lite and Omni 1.2 Flash clips list no 1080p (#1338): try other models.
            _newest_per_model(usable),
            scale="1080p",
            out_for=lambda r: tmp_path / f"{r.media_id}_1080p.mp4",
        )

    saved_path = Path(str(result))
    assert saved_path.exists(), f"reported {saved_path} but nothing written"
    data = saved_path.read_bytes()
    assert len(data) > 100_000, f"implausibly small for 1080p video: {len(data)} bytes"
    assert data[4:8] == b"ftyp", "output is not a valid MP4"
    dims = mp4_track_dimensions(data)
    assert dims is not None and min(dims) >= 1080, f"not 1080p: track {dims}"
    seen = _events(install_log_capture)
    for required in ("migrated_video_upscale.navigate", "migrated_video_upscale.completed"):
        assert required in seen, f"{required} missing; events: {seen}"


@pytest.mark.e2e_video
@pytest.mark.asyncio
async def test_migrated_video_export_270p_gif_e2e(
    e2e_profile_dir: Path,
    real_catalog: None,
    tmp_path: Path,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """Live proof: the 270p animated-GIF export lands within its longer budget.

    Flow renders the GIF client-side with a variable delay (40 s to past 120 s measured on
    2026-10-07), which is why this arm exists apart from the 1080p one.
    """
    if os.environ.get("GFLOW_CLI_E2E_RUN_VIDEO", "") != "1":
        pytest.skip("set GFLOW_CLI_E2E_RUN_VIDEO=1 to include the 270p GIF export e2e")
    profile = os.environ.get("GFLOW_CLI_E2E_PROFILE", "").strip()
    if not profile:
        pytest.skip("GFLOW_CLI_E2E_PROFILE required")

    db_path = get_settings().resolved_db_path()
    usable = [
        r for r in list_videos(db_path=db_path, profile=profile, limit=20, offset=0) if r.project_id
    ]
    if not usable:
        pytest.skip(f"no catalogued videos for profile {profile!r} to export")
    # The production launch rule (#1554): the 270p menu export is headless under ``auto``.
    visibility = upscale_visibility(
        get_settings(), e2e_profile_dir, usable[0].media_id, "270p", kind="video"
    )
    assert visibility.value == expected_visibility()
    async with FlowApiClient(profile_dir=e2e_profile_dir, visibility=visibility) as client:
        _row, result = await _export_first_offered(
            client,
            usable,
            scale="270p",
            out_for=lambda r: tmp_path / f"{r.media_id}_270p.gif",
        )

    data = Path(str(result)).read_bytes()
    assert data[:4] == b"GIF8", "output is not a GIF"
    assert len(data) > 100_000, f"implausibly small for an animated GIF: {len(data)} bytes"
    seen = _events(install_log_capture)
    assert "migrated_video_upscale.completed" in seen, f"events: {seen}"


@pytest.mark.e2e_video
@pytest.mark.asyncio
async def test_mcp_video_upscale_720p_runs_headless_e2e(
    e2e_profile_dir: Path,
    real_catalog: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The MCP twin of the 720p menu export: headless under ``auto`` (#1554), 0 credits."""
    from gflow_cli.mcp import tools

    if os.environ.get("GFLOW_CLI_E2E_RUN_VIDEO", "") != "1":
        pytest.skip("set GFLOW_CLI_E2E_RUN_VIDEO=1 to include the 720p export e2e")
    profile = os.environ.get("GFLOW_CLI_E2E_PROFILE", "").strip()
    if not profile:
        pytest.skip("GFLOW_CLI_E2E_PROFILE required")
    rows = [
        r
        for r in list_videos(
            db_path=get_settings().resolved_db_path(), profile=profile, limit=20, offset=0
        )
        if r.project_id
    ]
    if not rows:
        pytest.skip(f"no catalogued videos for profile {profile!r} to export")
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    reset_settings()
    result: dict[str, Any] = {}
    try:
        # Flow decides per clip which scales its menu offers: a clip without 720p is exit 22.
        for row in rows:
            result = await tools.gflow_upscale_video(
                media_id=row.media_id, scale="720p", out_dir=str(tmp_path), profile=profile
            )
            if (result.get("error") or {}).get("exit_code") != 22:
                break
    finally:
        reset_settings()
    if (result.get("error") or {}).get("exit_code") == 22:
        pytest.skip("no catalogued clip offers a 720p export")

    assert result.get("status") == "ok", f"MCP 720p export failed: {result}"
    assert (result.get("route"), result.get("visibility")) == ("ui", expected_visibility())
    assert Path(result["path"]).stat().st_size > 10_000


@pytest.mark.e2e_auth  # zero credits: at most one 1080p export runs, and the balance is checked
@pytest.mark.asyncio
async def test_migrated_video_upscale_unlisted_scale_is_unavailable_e2e(
    e2e_profile_dir: Path,
    real_catalog: None,
    tmp_path: Path,
) -> None:
    """Live proof (#1338): a scale the clip's menu does not list is exit 22, not drift.

    The clip is an Omni 1.2 Flash one, whose menu listed 270p, 360p and 720p but no 1080p
    (measured 2026-11-18, 2026-11-30 and 2026-12-08), so nothing is clicked. A Veo 3.1 Lite
    clip served this proof until Flow began listing 1080p for it (measured 2026-11-30, #559).
    The client is pinned to ``ui_automation`` because the contract under test is the menu's:
    the direct 1080p route never reads it.

    A clip Flow already holds a 1080p export for lists 1080p (measured 2026-12-08, #1891),
    and the direct 1080p e2e tests leave such exports on the newest Omni clips. So clips are
    tried oldest first, and a clip whose menu served a stored export (no ``p0UkFb``) is
    passed over; every candidate stored is a skip. A fresh render (``p0UkFb`` sent) means
    Flow lists 1080p for an Omni clip it holds no export for: the test fails, which is the
    signal wanted. That render is free (measured), and the balance is read either side.
    """
    from gflow_cli.api.transports import migrated_composer as mc
    from gflow_cli.mcp import tools

    profile = os.environ.get("GFLOW_CLI_E2E_PROFILE", "").strip()
    if not profile:
        pytest.skip("GFLOW_CLI_E2E_PROFILE required")
    rows = list_videos(
        db_path=get_settings().resolved_db_path(), profile=profile, limit=200, offset=0
    )
    omni = [
        r
        for r in reversed(rows)  # oldest first: the newest carry the direct tests' exports
        if r.project_id and r.model == "omni_1_2_flash" and r.status == _SUCCESSFUL
    ]
    if not omni:
        pytest.skip(f"no successful catalogued Omni 1.2 Flash clip for profile {profile!r}")

    before = await tools.gflow_get_credits(profile=profile)
    assert before.get("status") == "ok", before
    passed: list[str] = []
    rendered: str | None = None
    seen: set[str] = set()

    def on_request(req: Any) -> None:
        query = parse_qs(urlsplit(req.url).query).get("rpcids", [""])[0]
        seen.update(i for i in query.split(",") if i)
        if body := mc.body_rpcid(req.post_data or ""):
            seen.add(body)

    async with FlowApiClient(profile_dir=e2e_profile_dir, transport="ui_automation") as client:
        assert client._context is not None  # noqa: SLF001
        client._context.on("request", on_request)  # noqa: SLF001
        for row in omni[:_CLIP_TRIES]:
            seen.clear()
            try:
                await client.upsample_video(
                    media_id=row.media_id,
                    project_id=row.project_id,
                    scale="1080p",
                    out_path=tmp_path / f"{row.media_id}_1080p.mp4",
                )
            except UpscaleUnavailableError as exc:
                if "disabled on this account" in exc.detail:  # listed but disabled: next clip
                    passed.append(f"{row.media_id}: {exc.detail}")
                    continue
                assert "Flow does not offer 1080p" in exc.detail, exc.detail
                assert "720p" in exc.detail, exc.detail
                break
            if "p0UkFb" in seen:
                rendered = row.media_id
                break
            passed.append(f"{row.media_id}: stored 1080p export (no p0UkFb)")
        else:
            pytest.skip(f"no candidate without a 1080p export among {len(passed)}: {passed}")
    after = await tools.gflow_get_credits(profile=profile)
    assert after.get("status") == "ok", after
    assert after["credits"] == before["credits"], (before["credits"], after["credits"])
    assert rendered is None, (
        f"Flow listed and rendered 1080p for Omni clip {rendered}, which held no export"
    )


@pytest.mark.e2e_auth  # zero credits: the default never picks 4K; 1080p and 720p measured free
@pytest.mark.asyncio
async def test_mcp_video_upscale_default_scale_on_a_lite_clip_e2e(
    e2e_profile_dir: Path,
    real_catalog: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1344, the MCP twin: ``scale`` omitted on a Veo 3.1 Lite clip exports what Flow lists.

    Explicit 1080p on that clip is exit 22 (the test above); the default exports 1080p when
    the menu lists it, otherwise 720p, and the reply's ``scale`` names the one exported.
    """
    from gflow_cli.mcp import tools

    profile = os.environ.get("GFLOW_CLI_E2E_PROFILE", "").strip()
    if not profile:
        pytest.skip("GFLOW_CLI_E2E_PROFILE required")
    rows = list_videos(
        db_path=get_settings().resolved_db_path(), profile=profile, limit=100, offset=0
    )
    lite = [r for r in rows if r.project_id and r.model == "veo_3_1_lite"]
    if not lite:
        pytest.skip(f"no catalogued Veo 3.1 Lite clip for profile {profile!r}")
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    reset_settings()
    try:
        result = await tools.gflow_upscale_video(
            media_id=lite[0].media_id, out_dir=str(tmp_path), profile=profile
        )
    finally:
        reset_settings()

    assert result.get("status") == "ok", f"MCP default upscale failed: {result}"
    assert result["scale"] in {"1080p", "720p"}, result
    assert Path(result["path"]).name == f"{lite[0].media_id}_{result['scale']}.mp4"
    assert Path(result["path"]).stat().st_size > 10_000
