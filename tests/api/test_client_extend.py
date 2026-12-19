"""Tests for `FlowApiClient.extend_video` — the direct-wire extend transport.

`fetch_project_listing`, `_mint_recaptcha_token` and `_post_json` are all
monkey-patched, so these need no Playwright, no reCAPTCHA and no credits.

The behaviours pinned here are the ones the predict council flagged as the
difference between a safe implementation and an expensive one: resolve before
minting, validate before minting, cache the capability listing, and refuse
rather than send a key the account cannot order.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from structlog.testing import capture_logs

from gflow_cli.api.client import FlowApiClient
from gflow_cli.errors import (
    ConfigurationError,
    CreditCapExceededError,
    ExtendUnavailableError,
    WireFormatError,
)

_FIXTURE = Path(__file__).parent / "fixtures" / "project_initial_data_extend_models.json"

MEDIA = "b9458021-fc2d-4d95-ab53-cf844c6f1079"
PROJECT = "7d3d6bd9-a39f-4c2d-b772-146e73e539cf"
SCENE = "d7d1cc78-7a31-4924-a4aa-0669141a1ed8"
NEW_MEDIA = "37930141-ee54-4fe2-9f60-9eb959ca11ff"


def _listing() -> dict[str, Any]:
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))


def _generate_response() -> dict[str, Any]:
    """The captured 200 body, trimmed."""
    return {
        "remainingCredits": 1015,
        "workflows": [{"name": "c83c6aa6-be52-4b67-8eed-dd753f381854"}],
        "media": [{"name": NEW_MEDIA, "workflowId": "c83c6aa6-be52-4b67-8eed-dd753f381854"}],
    }


def _client(
    tmp_path: Path,
    *,
    listing: dict[str, Any] | None = None,
    post_return: Any = None,
    post_side_effect: Any = None,
) -> FlowApiClient:
    c = FlowApiClient(profile_dir=tmp_path / "prof")
    c.fetch_project_listing = AsyncMock(  # type: ignore[method-assign]
        return_value=listing if listing is not None else _listing()
    )
    c._mint_recaptcha_token = AsyncMock(return_value="tok-abc")  # type: ignore[method-assign]
    c._post_json = AsyncMock(  # type: ignore[method-assign]
        return_value=post_return if post_return is not None else _generate_response(),
        side_effect=post_side_effect,
    )
    return c


@pytest.mark.asyncio
async def test_happy_path_returns_new_media(tmp_path: Path) -> None:
    c = _client(tmp_path)
    started = await c.extend_video(
        media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, position=1, prompt="the wave recedes"
    )
    assert started.media_id == NEW_MEDIA
    assert started.model_key == "veo_3_1_extension_lite"


@pytest.mark.asyncio
async def test_credit_cap_refuses_before_recaptcha_mint(tmp_path: Path) -> None:
    c = _client(tmp_path)
    with pytest.raises(CreditCapExceededError) as caught:
        await c.extend_video(
            media_id=MEDIA,
            project_id=PROJECT,
            scene_id=SCENE,
            position=1,
            prompt="p",
            max_credits=0,
        )
    assert caught.value.quoted > 0
    assert caught.value.charged == "no"
    c._mint_recaptcha_token.assert_not_awaited()  # type: ignore[attr-defined]
    c._post_json.assert_not_awaited()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_whitespace_prompt_is_pre_submit_configuration_error(tmp_path: Path) -> None:
    c = _client(tmp_path)
    with pytest.raises(ConfigurationError) as caught:
        await c.extend_video(
            media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, position=1, prompt="  \t "
        )
    assert (caught.value.charged, caught.value.resolved_next_action()) == ("no", "fix_input")
    assert "non-empty prompt" in (caught.value.remediation_hint or "")
    c._mint_recaptcha_token.assert_not_awaited()  # type: ignore[attr-defined]
    c._post_json.assert_not_awaited()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_malformed_submit_reply_is_wire_error_with_parse_cause(tmp_path: Path) -> None:
    c = _client(tmp_path, post_return={"workflows": []})
    with pytest.raises(WireFormatError) as caught:
        await c.extend_video(
            media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, position=1, prompt="continue"
        )
    assert isinstance(caught.value.__cause__, ValueError)
    c._post_json.assert_awaited_once()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_migrated_extend_forwards_cap_duration_and_refs_to_driver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mp4 = b"\x00\x00\x00\x18ftypmp42"
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
    c, page, run, outcome = _migrated_client(tmp_path, monkeypatch, mp4)
    out = tmp_path / "out" / "cap.mp4"
    got, target = await c.extend_video_migrated(
        media_id=MEDIA,
        project_id=PROJECT,
        prompt="continue",
        aspect=None,
        duration=6,
        reference_images=(ref,),
        out_path=out,
        max_credits=20,
    )
    assert got is outcome
    assert Path(str(target)).read_bytes() == mp4
    assert run.await_args.args == (page,)
    assert run.await_args.kwargs["duration"] == 6
    assert run.await_args.kwargs["reference_images"] == (ref,)
    assert run.await_args.kwargs["max_credits"] == 20


@pytest.mark.asyncio
async def test_migrated_extend_local_video_never_creates_a_project_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.api.dto import ProjectInfo

    mp4 = b"\x00\x00\x00\x18ftypmp42"
    src = tmp_path / "local.mp4"
    src.write_bytes(mp4)
    c, _page, run, _outcome = _migrated_client(tmp_path, monkeypatch, mp4)
    c.create_project = AsyncMock(return_value=ProjectInfo(project_id=PROJECT, title="auto"))  # type: ignore[method-assign]
    out = tmp_path / "out" / "ext.mp4"
    # The caller creates the project after validating inputs, so a refusal leaves none.
    await c.extend_video_migrated(
        source_video=src,
        project_id=PROJECT,
        prompt="continue smoothly",
        out_path=out,
        duration=5,
        max_credits=15,
    )
    c.create_project.assert_not_awaited()
    assert run.await_args.kwargs["project_id"] == PROJECT
    assert run.await_args.kwargs["source_video"] == src
    assert run.await_args.kwargs["media_id"] is None


@pytest.mark.asyncio
async def test_sends_the_resolved_key_not_a_pinned_one(tmp_path: Path) -> None:
    c = _client(tmp_path)
    await c.extend_video(media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, position=1, prompt="p")
    body = c._post_json.await_args[0][1]  # type: ignore[attr-defined]
    assert body["requests"][0]["videoModelKey"] == "veo_3_1_extension_lite"
    assert body["clientContext"]["projectId"] == PROJECT
    assert body["mediaGenerationContext"]["sceneContext"] == {"sceneId": SCENE, "position": 1}


@pytest.mark.asyncio
async def test_validates_before_minting(tmp_path: Path) -> None:
    """A malformed id must not cost a reCAPTCHA token — tokens are single-use,
    ~2 min TTL, and minting is itself a scored action."""
    c = _client(tmp_path)
    with pytest.raises(ConfigurationError) as caught:
        await c.extend_video(
            media_id="not-a-uuid", project_id=PROJECT, scene_id=SCENE, position=1, prompt="p"
        )
    assert (caught.value.charged, caught.value.resolved_next_action()) == ("no", "fix_input")
    c._mint_recaptcha_token.assert_not_awaited()  # type: ignore[attr-defined]
    c._post_json.assert_not_awaited()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_refuses_when_no_model_is_orderable(tmp_path: Path) -> None:
    """Never fall back to a pinned key: one the account cannot order 403s every
    time, which is exactly how the third-party CLI fails."""
    c = _client(tmp_path, listing={"result": {"data": {"json": {"modelConfig": {}}}}})
    with pytest.raises(ExtendUnavailableError):
        await c.extend_video(
            media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, position=1, prompt="p"
        )
    c._mint_recaptcha_token.assert_not_awaited()  # type: ignore[attr-defined]
    c._post_json.assert_not_awaited()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_rejects_square_aspect_before_any_call(tmp_path: Path) -> None:
    c = _client(tmp_path)
    with pytest.raises(ExtendUnavailableError):
        await c.extend_video(
            media_id=MEDIA,
            project_id=PROJECT,
            scene_id=SCENE,
            position=1,
            prompt="p",
            aspect="1:1",
        )
    c._mint_recaptcha_token.assert_not_awaited()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_caches_the_capability_listing(tmp_path: Path) -> None:
    """It cannot change mid-run. Uncached at N=15 this is 15 extra requests at a
    WAF-scored host for a constant."""
    c = _client(tmp_path)
    for pos in (1, 2, 3):
        await c.extend_video(
            media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, position=pos, prompt="p"
        )
    assert c.fetch_project_listing.await_count == 1  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_mints_after_resolving(tmp_path: Path) -> None:
    """Ordering matters: the token has a ~2 min TTL, so it must be the last
    thing acquired before the POST, never before a slow capability fetch."""
    order: list[str] = []

    c = _client(tmp_path)

    async def _listing_call(*_a: Any, **_k: Any) -> dict[str, Any]:
        order.append("listing")
        return _listing()

    async def _mint(*_a: Any, **_k: Any) -> str:
        order.append("mint")
        return "tok"

    async def _post(*_a: Any, **_k: Any) -> dict[str, Any]:
        order.append("post")
        return _generate_response()

    c.fetch_project_listing = _listing_call  # type: ignore[method-assign]
    c._mint_recaptcha_token = _mint  # type: ignore[method-assign]
    c._post_json = _post  # type: ignore[method-assign]

    await c.extend_video(media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, position=1, prompt="p")
    assert order == ["listing", "mint", "post"]


@pytest.mark.asyncio
async def test_logs_the_resolved_model(tmp_path: Path) -> None:
    """When Flow moves the family again, this one line is the diagnosis."""
    c = _client(tmp_path)
    with capture_logs() as logs:
        await c.extend_video(
            media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, position=1, prompt="p"
        )
    resolved = [e for e in logs if e.get("event") == "extend_model_resolved"]
    assert resolved, [e.get("event") for e in logs]
    assert resolved[0]["model_key"] == "veo_3_1_extension_lite"
    assert resolved[0]["service_tier"] == "SERVICE_TIER_INTERMEDIATE"
    assert resolved[0]["unit_cost"] == 10


@pytest.mark.asyncio
async def test_never_logs_the_recaptcha_token(tmp_path: Path) -> None:
    c = _client(tmp_path)
    with capture_logs() as logs:
        await c.extend_video(
            media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, position=1, prompt="p"
        )
    assert "tok-abc" not in json.dumps(logs)


@pytest.mark.asyncio
async def test_reports_the_unit_cost(tmp_path: Path) -> None:
    """The chain tallies spend from this. If it were left None the running
    total would silently read 0 and the interrupt banner would understate what
    the user had already paid."""
    c = _client(tmp_path)
    started = await c.extend_video(
        media_id=MEDIA, project_id=PROJECT, scene_id=SCENE, position=1, prompt="p"
    )
    assert started.unit_cost == 10


# --- extend_video_migrated: the flow.google.com arm (#882) ---------------------


def _migrated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, video: bytes | None) -> Any:
    from unittest.mock import MagicMock

    from gflow_cli.api.transports import migrated_extend

    c = FlowApiClient(profile_dir=tmp_path / "prof")
    c.settings.storage_uri = None
    page = MagicMock()
    c._checkout_page = AsyncMock(return_value=page)  # type: ignore[method-assign]
    c._checkin_page = MagicMock()  # type: ignore[method-assign]
    outcome = migrated_extend.ExtendOutcome(
        record=MagicMock(), video=video, model_key="k", aspect="16:9", scene_id=SCENE
    )
    run = AsyncMock(return_value=outcome)
    monkeypatch.setattr(migrated_extend, "run_extend", run)
    return c, page, run, outcome


@pytest.mark.asyncio
async def test_migrated_extend_writes_the_new_clip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mp4 = b"\x00\x00\x00\x18ftypmp42"
    c, page, run, outcome = _migrated_client(tmp_path, monkeypatch, mp4)
    out = tmp_path / "out" / "x.mp4"
    got, target = await c.extend_video_migrated(
        media_id=MEDIA, project_id=PROJECT, prompt="go", aspect=None, out_path=out
    )
    assert got is outcome
    assert Path(str(target)).read_bytes() == mp4
    assert run.await_args.args == (page,)
    c._checkin_page.assert_called_once_with(page)


@pytest.mark.asyncio
async def test_migrated_extend_without_a_video_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, page, _run, outcome = _migrated_client(tmp_path, monkeypatch, None)
    out = tmp_path / "out" / "x.mp4"
    got, target = await c.extend_video_migrated(
        media_id=MEDIA, project_id=PROJECT, prompt="go", aspect=None, out_path=out
    )
    assert (got, target) == (outcome, None)
    assert not out.exists()
    c._checkin_page.assert_called_once_with(page)


@pytest.mark.asyncio
async def test_migrated_extend_respects_labs_host_kill_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.errors import FlowHostMigratedError

    c, _page, run, _outcome = _migrated_client(tmp_path, monkeypatch, b"\x00\x00\x00\x18ftypmp42")
    c.settings.flow_host = "labs.google"
    with pytest.raises(FlowHostMigratedError, match="labs.google"):
        await c.extend_video_migrated(
            media_id=MEDIA,
            project_id=PROJECT,
            prompt="go",
            aspect=None,
            out_path=tmp_path / "x.mp4",
        )
    run.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("headless", [True, False])
async def test_a_refused_migrated_extend_is_never_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, headless: bool
) -> None:
    """#1554: extend now runs headless by default, and Flow may score that page lower. A
    refusal arrives after the page sent its billed submit, so a second run (headed or not)
    would drive another one: the refusal surfaces once. A headless run names the headed
    retry the user can choose."""
    from gflow_cli.errors import WafRejectionError

    c, page, run, _outcome = _migrated_client(tmp_path, monkeypatch, None)
    c.headless = headless
    run.side_effect = WafRejectionError(
        detail="Flow refused the submit: PUBLIC_ERROR_UNUSUAL_ACTIVITY (gRPC 7)",
        remediation_hint="Wait a few hours before retrying on this profile.",
    )
    with pytest.raises(WafRejectionError) as caught:
        await c.extend_video_migrated(
            media_id=MEDIA, project_id=PROJECT, prompt="go", aspect=None, out_path=tmp_path / "x"
        )
    assert run.await_count == 1
    c._checkin_page.assert_called_once_with(page)
    assert ("--browser-visibility headed" in caught.value.remediation_hint) is headless


@pytest.mark.asyncio
async def test_migrated_extend_rechecks_output_root_before_writing_and_preserves_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2066: a staging dir swapped to an escaping link mid-extend cannot write outside root."""
    out_root = tmp_path / "out"
    videos = out_root / "videos"
    videos.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    staged = videos / "clip_extend.mp4"

    mp4 = b"\x00\x00\x00\x18ftypmp42"
    c, _page, run, outcome = _migrated_client(tmp_path, monkeypatch, mp4)
    outcome.record.media_id = NEW_MEDIA

    async def _run_and_swap(*_args: Any, **_kwargs: Any) -> Any:
        videos.rmdir()
        try:
            videos.symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks are not permitted here")
        return outcome

    run.side_effect = _run_and_swap

    with pytest.raises(ConfigurationError) as caught:
        await c.extend_video_migrated(
            media_id=MEDIA,
            project_id=PROJECT,
            prompt="go",
            aspect=None,
            out_path=staged,
            output_root=out_root,
        )
    assert "outside the configured output directory" in str(caught.value)
    assert caught.value.charged == "maybe"
    assert getattr(caught.value, "completed_media_ids", None) == [NEW_MEDIA]
    assert not (outside / "clip_extend.mp4").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [PermissionError("denied"), ConfigurationError(detail="escaped", next_action="fix_input")],
    ids=["oserror", "confinement"],
)
async def test_migrated_extend_parent_oserror_is_typed_and_charged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    out_root = tmp_path / "out"
    videos = out_root / "videos" / "2026-12-19"
    videos.mkdir(parents=True)
    staged = videos / "clip_extend.mp4"
    c, _page, run, outcome = _migrated_client(tmp_path, monkeypatch, b"\x00\x00\x00\x18ftypmp42")
    outcome.record.media_id = NEW_MEDIA

    async def _run_and_remove(*_args: Any, **_kwargs: Any) -> Any:
        videos.rmdir()
        return outcome

    run.side_effect = _run_and_remove
    from gflow_cli.api import _flow_media_edit

    def _deny_parent(*_args: Any, **_kwargs: Any) -> None:
        raise failure

    monkeypatch.setattr(_flow_media_edit, "ensure_output_parent", _deny_parent)
    with pytest.raises(ConfigurationError) as caught:
        await c.extend_video_migrated(
            media_id=MEDIA,
            project_id=PROJECT,
            prompt="go",
            aspect=None,
            out_path=staged,
            output_root=out_root,
        )
    assert caught.value.charged == "maybe"
    assert caught.value.next_action == "reconcile"
    assert getattr(caught.value, "completed_media_ids", None) == [NEW_MEDIA]
