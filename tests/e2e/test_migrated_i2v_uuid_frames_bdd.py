"""Free ($0) live BDD e2e for migrated `video i2v` in-project UUID frames (#1542).

Binds ``tests/features/migrated_i2v_uuid_frames.feature``. Selected by ``-m e2e_auth``.

**Cost: zero credits.** Both scenarios drive the real ``flow.google.com`` Frames picker
through ``migrated_existing_frames`` and abort the outgoing ``batchexecute`` submit
request via ``page.route`` before it leaves Chromium, asserting zero ``maseQ`` uploads
and verifying the intercepted submit body with ``_i2v_body_problem`` /
``_interpolation_body_problem``.

Requires ``GFLOW_CLI_E2E_PROFILE`` and ``GFLOW_CLI_E2E_PROJECT`` (a project whose local
catalog already holds at least two captioned images).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import pytest
from playwright.async_api import Route
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.transports import migrated_existing_frames as mef
from gflow_cli.api.transports._mc_common import (
    BATCHEXECUTE_GLOB,
    INTERPOLATION_SUBMIT_RPC,
    SUBMIT_RPCS,
    UPLOAD_RPC,
    UUID_RE,
    _i2v_body_problem,
    _interpolation_body_problem,
    _ligature,
    _unported_form,
    body_rpcid,
    request_body,
    url_rpcid,
)
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.api.video import Aspect, GenerateVideoRequest, Mode, VideoModel
from gflow_cli.config import Settings
from gflow_cli.data.queries import list_images
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore

scenarios("../features/migrated_i2v_uuid_frames.feature")


def _find_images(
    profile_dir: Path, profile_name: str, project_id: str, *, captioned: bool = True
) -> list[tuple[str, str]]:
    """Return up to two ``(flow_media_id, display_name)`` pairs catalogued in ``project_id``."""
    # Read-only lookup against the real profile's catalog (tests/conftest.py redirects
    # GFLOW_CLI_DB_PATH to an empty tmp dir for test isolation).
    db_path = profile_dir.parent / "gflow.db"
    if not db_path.is_file():
        return []
    found: list[tuple[str, str]] = []
    rows = list_images(db_path=db_path, profile=profile_name, limit=200, offset=0)
    with DataStore.open_readonly(db_path) as store:
        repo = DataRepository(store)
        for row in rows:
            if row.project_id != project_id or not row.media_id:
                continue
            asset = repo.get_asset_by_flow_media_id(profile_name, row.media_id)
            if asset is None:
                continue
            name = asset.metadata_json.get("display_name")
            caption = name.strip() if isinstance(name, str) else ""
            if bool(caption) is captioned:
                found.append((row.media_id, caption))
            if len(found) == 2:
                break
    return found


def _extract_nprqif_frame_slots(post_data: str) -> list[str]:
    """Decode ``f.req`` from an ``nprQif`` POST body and return its ordered frame UUID slots."""
    raw = parse_qs(post_data, keep_blank_values=True).get("f.req", [post_data])[0]
    outer = json.loads(raw)
    inner = json.loads(outer[0][0][1])
    item = inner[0][0]
    slots: list[str] = []
    for elem in item:
        if (
            isinstance(elem, list)
            and len(elem) >= 2
            and elem[0] is None
            and isinstance(elem[1], str)
            and UUID_RE.fullmatch(elem[1])
        ):
            slots.append(elem[1])
    return slots


def _probe_png(directory: Path, name: str) -> Path:
    """A real 256x256 PNG so Flow's ``maseQ`` upload accepts it (1x1 files are rejected)."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (256, 256), (70, 70, 70))
    ImageDraw.Draw(img).ellipse((64, 64, 192, 192), fill=(40, 90, 220))
    path = directory / name
    img.save(path, format="PNG")
    return path


@given("an existing migrated Flow project with two catalogued images", target_fixture="world")
def _project_assets(e2e_profile_dir: Path, tmp_path: Path) -> dict[str, Any]:
    profile_name = os.environ.get("GFLOW_CLI_E2E_PROFILE", "").strip()
    project_id = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip()
    if not project_id:
        pytest.skip("GFLOW_CLI_E2E_PROJECT must name an existing migrated Flow project")
    assets = _find_images(e2e_profile_dir, profile_name, project_id)
    if len(assets) < 2:
        pytest.skip(
            f"Project {project_id} needs at least 2 catalogued captioned images for #1542 e2e"
        )
    return {
        "profile_dir": e2e_profile_dir,
        "tmp_path": tmp_path,
        "project_id": project_id,
        "start_id": assets[0][0],
        "start_caption": assets[0][1],
        "end_id": assets[1][0],
        "end_caption": assets[1][1],
    }


@given(
    "an existing migrated Flow project with an image that has no caption", target_fixture="world"
)
def _project_uncaptioned_asset(e2e_profile_dir: Path, tmp_path: Path) -> dict[str, Any]:
    profile_name = os.environ.get("GFLOW_CLI_E2E_PROFILE", "").strip()
    project_id = os.environ.get("GFLOW_CLI_E2E_UNCAPTIONED_PROJECT", "").strip()
    if not project_id:
        pytest.skip("GFLOW_CLI_E2E_UNCAPTIONED_PROJECT must name a project with such an image")
    assets = _find_images(e2e_profile_dir, profile_name, project_id, captioned=False)
    if not assets:
        pytest.skip(f"Project {project_id} has no catalogued image without a caption (#2280)")
    return {
        "profile_dir": e2e_profile_dir,
        "tmp_path": tmp_path,
        "project_id": project_id,
        "start_id": assets[0][0],
        "start_caption": assets[0][1],
    }


async def _drive_aborted_submit(
    world: dict[str, Any],
    *,
    with_end: bool,
    local_start: bool = False,
    same_uuid_end: bool = False,
) -> None:
    project_id: str = world["project_id"]
    start_path = _probe_png(world["tmp_path"], "mixed_start.png") if local_start else None
    start_id: str | None = None if local_start else world["start_id"]
    start_caption: str = "" if local_start else world["start_caption"]
    if same_uuid_end:
        end_id: str | None = world["start_id"]
        end_caption = world["start_caption"]
    elif with_end:
        end_id = world["end_id"]
        end_caption = world["end_caption"]
    else:
        end_id = None
        end_caption = ""

    request = GenerateVideoRequest(
        prompt="slow gentle camera push",
        mode=Mode.I2V,
        aspect=Aspect.PORTRAIT,
        model=VideoModel.VEO_3_1_LITE,
        start_image=start_path,
        start_image_ref_id=start_id,
        start_image_ref_display_name=start_caption,
        start_image_ref_in_project=bool(start_id),
        end_image_ref_id=end_id,
        end_image_ref_display_name=end_caption,
        end_image_ref_in_project=bool(end_id),
    )
    assert _unported_form(request) is None

    uploads: list[str] = []
    intercepted: dict[str, Any] = {}
    bound_ids: dict[str, str | None] = {"start": start_id, "end": end_id}

    async with FlowApiClient(
        profile_dir=world["profile_dir"],
        settings=Settings(flow_host="flow.google.com", ui_mode="classic"),
        transport="ui_automation",
    ) as client:
        page = client._page  # noqa: SLF001 - route-aborted live DOM + wire probe
        assert page is not None
        composer = MigratedComposer()
        surface = await composer.ensure_editor(page, project_id)
        if surface == "agent_only":
            pytest.skip("account served agent-only composer (#799); i2v needs classic composer")

        wanted = mef.existing_frame_ref_ids(request)
        submit_seen = asyncio.Event()

        async def _guard_route(route: Route) -> None:
            req = route.request
            body = request_body(req)
            rpc = url_rpcid(req.url) or body_rpcid(body) or ""
            if rpc == UPLOAD_RPC:
                uploads.append(rpc)
            if rpc in SUBMIT_RPCS:
                # Judge the body here without storing raw f.req (which holds reCAPTCHA tokens).
                exp_start = bound_ids["start"] or ""
                exp_end = bound_ids["end"]
                problem = (
                    _interpolation_body_problem(body, rpc, exp_start, exp_end)
                    if exp_end is not None
                    else _i2v_body_problem(body, rpc, exp_start)
                )
                intercepted["rpc"] = rpc
                intercepted["problem"] = problem
                if rpc == INTERPOLATION_SUBMIT_RPC:
                    intercepted["frame_slots"] = _extract_nprqif_frame_slots(req.post_data or "")
                submit_seen.set()
                with contextlib.suppress(Exception):
                    await route.abort("aborted")
                return
            with contextlib.suppress(Exception):
                await route.continue_()

        # Install the batchexecute route BEFORE lookup/frame binding so any accidental
        # `maseQ` upload during picker binding is observed and fails the upload-count assertion.
        await page.route(BATCHEXECUTE_GLOB, _guard_route)
        try:
            tokens = await mef.await_existing_frame_tokens(composer, page, project_id, wanted)
            await composer.apply_video_settings(page, request)
            actual_start, actual_end = await mef.attach_video_frames(
                composer, page, project_id, request, tokens
            )
            bound_ids["start"] = actual_start
            bound_ids["end"] = actual_end
            await composer.send_prompt(page, request.prompt, append=False)
            submit_btn = page.locator("button").filter(has=_ligature(page, "arrow_forward")).first
            await composer._await_submit_enabled(  # noqa: SLF001
                page, submit_btn, disabled="submit button stayed disabled"
            )
            await composer._click(page, submit_btn, named="submit", timeout=5000)  # noqa: SLF001
            await asyncio.wait_for(submit_seen.wait(), timeout=15.0)
        finally:
            await page.unroute(BATCHEXECUTE_GLOB, _guard_route)

    world["uploads"] = uploads
    world["bound_ids"] = bound_ids
    world["intercepted"] = intercepted


@when("the migrated composer binds the Start UUID frame and intercepts the submit")
def _run_start_only(world: dict[str, Any]) -> None:
    asyncio.run(_drive_aborted_submit(world, with_end=False))


@when("the migrated composer binds the Start and End UUID frames and intercepts the submit")
def _run_start_and_end(world: dict[str, Any]) -> None:
    asyncio.run(_drive_aborted_submit(world, with_end=True))


@when(
    "the migrated composer binds a local Start image and the End UUID frame "
    "and intercepts the submit"
)
def _run_mixed_local_start_uuid_end(world: dict[str, Any]) -> None:
    asyncio.run(_drive_aborted_submit(world, with_end=True, local_start=True))


@when(
    "the migrated composer binds the same Start UUID for both Start and End frames "
    "and intercepts the submit"
)
def _run_same_uuid_start_and_end(world: dict[str, Any]) -> None:
    asyncio.run(_drive_aborted_submit(world, with_end=True, same_uuid_end=True))


@when(
    "the migrated composer binds the Start UUID frame with no catalog caption "
    "and intercepts the submit"
)
def _run_uncaptioned_start_only(world: dict[str, Any]) -> None:
    asyncio.run(_drive_aborted_submit(world, with_end=False))


@then("zero maseQ uploads were sent")
def _assert_zero_uploads(world: dict[str, Any]) -> None:
    assert world["uploads"] == [], f"unexpected maseQ upload(s): {world['uploads']}"


@then("exactly one maseQ upload was sent")
def _assert_one_upload(world: dict[str, Any]) -> None:
    assert len(world["uploads"]) == 1, f"expected 1 maseQ upload, got: {world['uploads']}"


@then("the intercepted eb1hJf submit body carries the Start media id")
def _assert_eb1hjf_body(world: dict[str, Any]) -> None:
    intercepted = world["intercepted"]
    assert intercepted.get("rpc") == "eb1hJf", intercepted
    assert intercepted.get("problem") is None, f"eb1hJf body rejected: {intercepted['problem']}"


@then("the intercepted nprQif submit body carries both Start and End media ids")
def _assert_nprqif_body(world: dict[str, Any]) -> None:
    intercepted = world["intercepted"]
    assert intercepted.get("rpc") == INTERPOLATION_SUBMIT_RPC, intercepted
    assert intercepted.get("problem") is None, f"nprQif body rejected: {intercepted['problem']}"
    assert intercepted.get("frame_slots") == [world["start_id"], world["end_id"]], intercepted


@then("the intercepted nprQif submit body carries the uploaded Start id and the End media id")
def _assert_mixed_nprqif_body(world: dict[str, Any]) -> None:
    bound = world["bound_ids"]
    assert bound["start"] and bound["start"] != world["end_id"], bound
    assert bound["end"] == world["end_id"], bound
    intercepted = world["intercepted"]
    assert intercepted.get("rpc") == INTERPOLATION_SUBMIT_RPC, intercepted
    assert intercepted.get("problem") is None, f"nprQif body rejected: {intercepted['problem']}"
    assert intercepted.get("frame_slots") == [bound["start"], world["end_id"]], intercepted


@then("the intercepted nprQif submit body carries the Start media id for both Start and End")
def _assert_same_uuid_nprqif_body(world: dict[str, Any]) -> None:
    bound = world["bound_ids"]
    assert bound["start"] == world["start_id"] and bound["end"] == world["start_id"], bound
    intercepted = world["intercepted"]
    assert intercepted.get("rpc") == INTERPOLATION_SUBMIT_RPC, intercepted
    assert intercepted.get("problem") is None, f"nprQif body rejected: {intercepted['problem']}"
    assert intercepted.get("frame_slots") == [world["start_id"], world["start_id"]], intercepted
