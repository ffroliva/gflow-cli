"""Direct 1080p upscale (Task 15): ``p0UkFb``, the ``_upsampled`` poll, read and download.

Rows cite docs/superpowers/plans/2026-11-27-headless-direct-transport/SCENARIO.md.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from gflow_cli.api import flow_wire
from gflow_cli.api._flow_session import RelaunchFailed
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.dto import CreditsInfo
from gflow_cli.api.generation_route import Route
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports.batchexecute import UNUSUAL_ACTIVITY_REASON
from gflow_cli.api.transports.direct_http import DirectHttpTransport
from gflow_cli.api.transports.direct_http._upscale import UpscaleSource, upscale_source
from gflow_cli.api.video import Aspect as VideoAspect
from gflow_cli.api.video import (
    GenerateVideoRequest,
    Mode,
    VideoModel,
    VideoResult,
    VideoStarted,
    VideoStatus,
)
from gflow_cli.config import get_settings
from gflow_cli.data.models import AssetKind, AssetRecord
from gflow_cli.data.queries import get_video_source
from gflow_cli.data.recorder import OperationRecorder
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.errors import (
    GFlowError,
    NetworkError,
    RateLimitError,
    UiModeUnavailableError,
    UpscaleUnavailableError,
    WafRejectionError,
    WireFormatError,
    exit_code_for,
    legacy_exit_code_for,
)
from tests.api.test_migrated_video_upscale import _mp4
from tests.api.transports.test_direct_http_video import (
    _PROJECT,
    _PROJECT_UUID,
    _WF,
    Flow,
    _error_frame,
    _frame,
    _page,
)

_SOURCE = "0e0b9575-b6d4-47a8-adc4-306560b8ee63"  # the clip being upscaled
_UP = f"{_WF}_upsampled"
_UP_MEDIA = "62bda194-68ee-4e1b-b305-be4c5e84a999"
_UP_URL = f"https://flow-content.google/video/{_UP}?Expires=1&Signature=s"
_MP4_1080 = _mp4((1920, 1080), (0, 0))
_PROFILE = "upscaler"


def _up_record(
    status: int, *, media: str | None = _UP_MEDIA, size: int | None = None, url: str | None = None
) -> list[Any]:
    details: list[Any] = [None] * 14
    details[8] = [status]
    details[13] = size
    return [_UP, _PROJECT_UUID if media else None, media, None, None, details, [url]]


def _done(rpcid: str, *, size: int, url: str | None = None) -> str:
    return _frame(rpcid, [[_up_record(3, size=size, url=url)]])


def _errors(rpcid: str, *reasons: str, code: int = 9) -> str:
    """One ``wrb.fr`` error frame per reason, each with gRPC ``code`` (9 FAILED_PRECONDITION)."""
    rows = [["wrb.fr", rpcid, None, None, None, [code, None, [[r]]], "generic"] for r in reasons]
    return f")]}}'\n{json.dumps(rows)}"


class UpscaleFlow(Flow):
    """``Flow`` that also keeps each POST's ``source-path``; ``http_errors`` answers an rpcid
    with that HTTP status instead of its reply."""

    def __init__(self, replies: dict[str, list[str]], *, mp4: bytes = _MP4_1080) -> None:
        super().__init__(replies)
        self.source_paths: dict[str, list[str]] = {}
        self.http_errors: dict[str, int] = {}
        #: How many calls of an rpcid answer normally before ``http_errors`` applies.
        self.errors_after: dict[str, int] = {}
        self.download = lambda: httpx.Response(200, content=mp4)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            rpcid = request.url.params["rpcids"]
            self.source_paths.setdefault(rpcid, []).append(request.url.params["source-path"])
            calls = self.events.count(rpcid)
            if rpcid in self.http_errors and calls >= self.errors_after.get(rpcid, 0):
                self.events.append(rpcid)
                return httpx.Response(self.http_errors[rpcid], text="")
        return super().__call__(request)


#: ``jwpduf`` for a derived id with no record yet: the read before the submit finds nothing.
_STUB = _frame("jwpduf", [[_up_record(4, media=None)]])


def _happy(*, mp4: bytes = _MP4_1080, **over: list[str]) -> UpscaleFlow:
    replies = {
        "p0UkFb": [_frame("p0UkFb", [[_up_record(6)]])],
        "jwpduf": [_STUB, _done("jwpduf", size=len(mp4))],
        "as29s": [_done("as29s", size=len(mp4), url=_UP_URL)],
    }
    return UpscaleFlow(replies | over, mp4=mp4)


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> Any:
    flow_wire.reset_state()
    monkeypatch.setattr(flow_wire, "getproxies", dict)
    monkeypatch.setattr(
        "gflow_cli.api.recaptcha.TokenMinter.mint", AsyncMock(return_value="mock_token")
    )
    monkeypatch.setattr(flow_wire, "read_credits", AsyncMock(return_value=CreditsInfo(100)))
    yield
    flow_wire.reset_state()


def _catalog(
    *,
    model: str | None = "omni_1_2_flash",
    aspect: str | None = "landscape",
    workflow_id: str | None = _WF,
    duration: float | None = 4.0,
) -> None:
    """Record the source clip in the per-test catalog."""
    with DataStore.open(get_settings().resolved_db_path()) as store:
        repo = DataRepository(store)
        repo.upsert_profile(_PROFILE, Path(f"profile_{_PROFILE}"))
        repo.upsert_asset(
            AssetRecord(
                id="asset-1",
                profile_name=_PROFILE,
                flow_project_id=None,  # a projects row is not needed for the route
                flow_media_id=_SOURCE,
                flow_workflow_id=workflow_id,
                flow_media_generation_id=None,
                kind=AssetKind.VIDEO,
                status="ready",
                model=model,
                aspect_ratio=aspect,
                width=None,
                height=None,
                duration_seconds=duration,
                seed=None,
                metadata_json={},
            )
        )


def _client(tmp_path: Path, flow: UpscaleFlow) -> tuple[FlowApiClient, AsyncMock]:
    profile_dir = tmp_path / f"profile_{_PROFILE}"
    profile_dir.mkdir()
    client = FlowApiClient(profile_dir, visibility=BrowserVisibility.HEADLESS)
    transport = DirectHttpTransport(http_transport=httpx.MockTransport(flow))
    transport._setup_done = True
    transport._profile_dir = profile_dir
    transport._page = _page()
    transport._poll_interval_s = 0.0
    client.transport = transport

    async def relaunch(visibility: BrowserVisibility, **_: object) -> None:
        flow.events.append(f"relaunch:{visibility.value}")

    client.relaunch = relaunch  # type: ignore[method-assign]
    client._checkout_page = AsyncMock(return_value=_page())  # type: ignore[method-assign]
    client._checkin_page = lambda page: None  # type: ignore[method-assign]
    menu = AsyncMock(return_value=b"menu-bytes")
    return client, menu


async def _upscale(client: FlowApiClient, menu: AsyncMock, tmp_path: Path, **kw: Any) -> Path:
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("gflow_cli.api.transports.migrated_video_upscale.upscale_video_migrated", menu)
        target = await client.upsample_video(
            media_id=_SOURCE,
            project_id=_PROJECT,
            scale=kw.get("scale", "1080p"),
            out_path=tmp_path / "out" / f"{_SOURCE}.mp4",
        )
    return Path(str(target))


@pytest.mark.asyncio
async def test_p0ukfb_frame_carries_workflow_and_aspect(tmp_path: Path) -> None:
    """Row 26: the 32-slot item names the source's workflow, aspect and media id."""
    _catalog()
    flow = _happy()
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path)

    payload = flow.bodies["p0UkFb"][0]
    item = payload[0][0]
    assert len(item) == 32
    assert item[0] == [None, _WF]
    assert item[2] == 2  # 16:9
    assert item[4][:4] == [None, _SOURCE, None, None]
    assert isinstance(item[4][4], str)
    assert item[4][4]
    assert item[6] == 2
    assert item[31] == "veo_3_1_upsampler_1080p"
    assert all(item[i] is None for i in (1, 3, *range(7, 31)))
    assert payload[1] == [
        None,
        22,
        None,
        None,
        None,
        _PROJECT,
        None,
        None,
        None,
        None,
        ["mock_token", 1],
    ]
    assert flow.source_paths["p0UkFb"] == [f"/project/{_PROJECT}/edit/{_SOURCE}"]
    assert target.read_bytes() == _MP4_1080
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_upsampled_suffix_found_by_exact_id(tmp_path: Path) -> None:
    """Row 26: a stub for ``<wf>_upsampled`` is not done; the poll waits for the media id,
    then reads ``as29s`` with the derived id and downloads the original mp4."""
    _catalog()
    flow = _happy(jwpduf=[_STUB, _STUB, _done("jwpduf", size=len(_MP4_1080))])
    client, menu = _client(tmp_path, flow)

    await _upscale(client, menu, tmp_path)

    assert flow.events == [
        "jwpduf",  # the read before the submit: no record yet
        "p0UkFb",
        "jwpduf",
        "jwpduf",
        "as29s",
        "GET flow-content.google",
    ]
    assert flow.bodies["jwpduf"] == [[None, None, [[_UP]]]] * 3
    assert flow.bodies["as29s"] == [[_UP]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("catalogued", "scale", "aspect", "workflow"),
    [
        (False, "1080p", "landscape", _WF),  # not in the local catalog
        (True, "1080p", None, _WF),  # no aspect recorded
        (True, "720p", "1:1", _WF),  # a square upscale is not measured
        (True, "270p", "landscape", None),  # no workflow id recorded
    ],
)
async def test_uncatalogued_source_uses_menu(
    tmp_path: Path, catalogued: bool, scale: str, aspect: str | None, workflow: str | None
) -> None:
    """Row 26: what the catalog cannot describe goes to the menu, with no direct attempt."""
    if catalogued:
        _catalog(aspect=aspect, workflow_id=workflow)
    flow = _happy()
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path, scale=scale)

    assert flow.events == []
    menu.assert_awaited_once()
    assert target.read_bytes() == b"menu-bytes"


@pytest.mark.asyncio
async def test_wrong_dimensions_raise_existing_error(tmp_path: Path) -> None:
    """A 640x360 mp4 is the original, not the export: the menu path's error, never resent."""
    _catalog()
    small = _mp4((640, 360))
    flow = _happy(mp4=small)
    client, menu = _client(tmp_path, flow)

    with pytest.raises(WireFormatError, match="640x360") as info:
        await _upscale(client, menu, tmp_path)

    assert flow.count("p0UkFb") == 1
    assert info.value.retryable is False
    menu.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("replies", "detail"),
    [
        (
            {"p0UkFb": [_errors("p0UkFb", "PUBLIC_ERROR_UNSUPPORTED_ITEM")]},
            "PUBLIC_ERROR_UNSUPPORTED_ITEM, gRPC 9",
        ),
        (
            {"jwpduf": [_frame("jwpduf", [[[_UP, None, None, None, None, [None] * 8 + [[7]]]]])]},
            "Flow refused the 1080p upscale",
        ),
    ],
    ids=["error_frame", "failed_record"],
)
async def test_flow_refusal_maps_to_exit_22(
    tmp_path: Path, replies: dict[str, list[str]], detail: str
) -> None:
    """Flow refusing the item (an error frame, or a failed ``_upsampled`` record) is exit
    22, as the menu path's unlisted scale is (#1338); it is not sent again."""
    _catalog()
    flow = _happy(**replies)
    client, menu = _client(tmp_path, flow)

    with pytest.raises(UpscaleUnavailableError) as info:
        await _upscale(client, menu, tmp_path)

    assert legacy_exit_code_for(info.value) == 22
    assert detail in info.value.detail
    assert info.value.retryable is False
    assert flow.count("p0UkFb") == 1
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_unusual_activity_retries_once_through_the_loop(tmp_path: Path) -> None:
    """``UNUSUAL_ACTIVITY`` on ``p0UkFb`` goes through the retry loop like any submit."""
    _catalog()
    flow = _happy(
        p0UkFb=[
            _error_frame("p0UkFb", UNUSUAL_ACTIVITY_REASON),
            _frame("p0UkFb", [[_up_record(6)]]),
        ],
        jwpduf=[_STUB, _STUB, _done("jwpduf", size=len(_MP4_1080))],
    )
    client, menu = _client(tmp_path, flow)

    await _upscale(client, menu, tmp_path)

    assert flow.events[:5] == ["jwpduf", "p0UkFb", "relaunch:headless", "jwpduf", "p0UkFb"]
    menu.assert_not_awaited()


async def _twice_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, visibility: str | None, scale: str | None
) -> WafRejectionError:
    if visibility is not None:
        monkeypatch.setenv("GFLOW_CLI_BROWSER_VISIBILITY", visibility)
    get_settings.cache_clear()
    _catalog()
    refused = _error_frame("p0UkFb", UNUSUAL_ACTIVITY_REASON)
    flow = _happy(p0UkFb=[refused, refused], jwpduf=[_STUB, _STUB])
    client, menu = _client(tmp_path, flow)
    try:
        with pytest.raises(WafRejectionError) as info:
            await _upscale(client, menu, tmp_path, scale=scale)
    finally:
        get_settings.cache_clear()
    assert flow.count("p0UkFb") == 2
    menu.assert_not_awaited()
    return info.value


@pytest.mark.asyncio
@pytest.mark.parametrize("visibility", [None, "headless"])
async def test_twice_refused_upscale_points_to_the_download_options_and_headed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, visibility: str | None
) -> None:
    """#1573: on one account whose download menu did not offer the scale, every ``p0UkFb``
    was refused as unusual activity. Under ``auto`` / ``headless`` the retry ran headless, so
    the hint keeps the headed retry and adds the download options."""
    err = await _twice_refused(tmp_path, monkeypatch, visibility, "1080p")

    from gflow_cli.api.refusal import COOLDOWN_GUIDANCE

    assert legacy_exit_code_for(err) == 10
    assert (err.charged, err.next_action, err.retryable) == ("no", "wait", False)
    assert "download options in Google Flow offer 1080p." in err.remediation_hint
    assert "--browser-visibility headed" in err.remediation_hint
    assert COOLDOWN_GUIDANCE in err.remediation_hint


@pytest.mark.asyncio
async def test_twice_refused_headed_upscale_does_not_offer_headed_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under ``headed`` the second attempt already ran headed: the download options and the
    cooldown only, as the image upscale's own final hint says."""
    err = await _twice_refused(tmp_path, monkeypatch, "headed", "1080p")

    assert "download options" in err.remediation_hint
    assert "--browser-visibility headed" not in err.remediation_hint
    assert "already ran in a headed browser" in err.remediation_hint


def _twice_refused_default(tmp_path: Path) -> tuple[FlowApiClient, UpscaleFlow]:
    _catalog()
    refused = _error_frame("p0UkFb", UNUSUAL_ACTIVITY_REASON)
    flow = _happy(p0UkFb=[refused, refused], jwpduf=[_STUB, _STUB])
    client, _ = _client(tmp_path, flow)
    return client, flow


@pytest.mark.asyncio
async def test_twice_refused_default_upscale_falls_back_to_the_menu(tmp_path: Path) -> None:
    """#1911: no ``--scale`` and both direct 1080p attempts refused (not charged): the
    download menu exports 720p or the 270p GIF, never 1080p again, instead of exit 10."""
    client, flow = _twice_refused_default(tmp_path)
    menu = _menu_exporting("720p")

    target = await _upscale(client, menu, tmp_path, scale=None)

    assert flow.count("p0UkFb") == 2
    assert menu.await_args is not None
    assert menu.await_args.kwargs["scale"] is None
    assert menu.await_args.kwargs["default_scales"] == ("720p", "270p")
    assert client.upscale_route is Route.UI
    assert target.name == f"{_SOURCE}_720p.mp4"


@pytest.mark.asyncio
async def test_twice_refused_default_upscale_with_no_smaller_scale_keeps_the_refusal(
    tmp_path: Path,
) -> None:
    """A menu offering no 720p or 270p (only 1080p) re-raises the exit-10 refusal and its
    cooldown hint, chained from the menu's exit 22."""
    client, _ = _twice_refused_default(tmp_path)
    menu_err = UpscaleUnavailableError(detail="Flow offers none of 720p, 270p: lists 1080p")
    menu = AsyncMock(side_effect=menu_err)

    with pytest.raises(WafRejectionError) as info:
        await _upscale(client, menu, tmp_path, scale=None)

    from gflow_cli.api.refusal import COOLDOWN_GUIDANCE

    err = info.value
    assert legacy_exit_code_for(err) == 10
    assert (err.charged, err.next_action) == ("no", "wait")
    assert COOLDOWN_GUIDANCE in err.remediation_hint
    assert err.__cause__ is menu_err
    menu.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "make_error",
    [
        pytest.param(lambda: UiModeUnavailableError(BrowserVisibility.HEADED), id="no_display"),
        pytest.param(lambda: RelaunchFailed("chrome did not start"), id="relaunch_failed"),
    ],
)
async def test_twice_refused_default_upscale_keeps_the_refusal_when_the_ui_cannot_start(
    tmp_path: Path, make_error: Any
) -> None:
    """Under ``auto`` the menu relaunches headed; on a host with no display (exit 28), or
    when the new browser process fails to start (exit 15), the refusal, not the launch
    failure, is what the caller sees."""
    client, flow = _twice_refused_default(tmp_path)
    launch_err = make_error()
    real_relaunch = client.relaunch

    async def relaunch(visibility: BrowserVisibility, **kw: object) -> None:
        if visibility is BrowserVisibility.HEADED:
            raise launch_err
        await real_relaunch(visibility, **kw)

    client.relaunch = relaunch  # type: ignore[method-assign]
    menu = _menu_exporting("720p")

    with pytest.raises(WafRejectionError) as info:
        await _upscale(client, menu, tmp_path, scale=None)

    assert legacy_exit_code_for(info.value) == 10
    assert info.value.__cause__ is launch_err
    assert flow.count("p0UkFb") == 2
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_twice_refused_default_upscale_menu_refusal_propagates_once(
    tmp_path: Path,
) -> None:
    """The fallback menu raising its own refusal propagates as itself: no loop."""
    client, flow = _twice_refused_default(tmp_path)
    own = WafRejectionError(detail="menu refused", charged="no", next_action="wait")
    menu = AsyncMock(side_effect=own)

    with pytest.raises(WafRejectionError) as info:
        await _upscale(client, menu, tmp_path, scale=None)

    assert info.value is own
    assert info.value.__cause__ is not None  # chained from the direct refusal
    assert flow.count("p0UkFb") == 2
    menu.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("scale", ["1080p", None])
async def test_a_wait_refusal_from_the_menu_keeps_its_own_hint(
    tmp_path: Path, scale: str | None
) -> None:
    """The override is for the direct route only: the download menu, reached when nothing
    was sent, raising its own ``wait`` refusal keeps that refusal's hint."""
    _catalog()
    flow = _happy()
    flow.http_errors["jwpduf"] = 500  # the read before p0UkFb fails: nothing sent, menu runs
    client, menu = _client(tmp_path, flow)
    own = WafRejectionError(
        detail="menu refused",
        remediation_hint="the menu's own hint",
        charged="no",
        next_action="wait",
    )
    menu.side_effect = own

    with pytest.raises(WafRejectionError) as info:
        await _upscale(client, menu, tmp_path, scale=scale)

    assert info.value is own
    assert info.value.remediation_hint == "the menu's own hint"
    assert flow.count("p0UkFb") == 0
    menu.assert_awaited_once()  # the retry loop's menu step: no second menu


def test_recorded_omni_clip_routes_direct(tmp_path: Path) -> None:
    """A clip gflow itself recorded (model ``omni_1_2_flash``, 16:9, 4 s) routes direct:
    the recorder stores the CLI model value, and the allowlist must match that."""
    db = tmp_path / "recorded.db"
    request = GenerateVideoRequest(
        prompt="a lighthouse at dusk",
        mode=Mode.T2V,
        aspect=VideoAspect.LANDSCAPE,
        model=VideoModel.OMNI_1_2_FLASH,
        duration=4,
    )
    with DataStore.open(db) as store:
        recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
        recorder.record_started_video(
            profile_name=_PROFILE,
            profile_dir=tmp_path / f"profile_{_PROFILE}",
            request=request,
            started=VideoStarted(
                media_id=_SOURCE, project_id=_PROJECT, flow_operation_id=_SOURCE, workflow_id=_WF
            ),
        )
        recorder.record_completed_video(
            profile_name=_PROFILE,
            _profile_dir=tmp_path / f"profile_{_PROFILE}",
            request=request,
            result=VideoResult(
                status=VideoStatus(media_id=_SOURCE, status="MEDIA_GENERATION_STATUS_SUCCESSFUL"),
                local_path=None,
                project_id=_PROJECT,
                flow_operation_id=_SOURCE,
                workflow_id=_WF,
            ),
        )

    row = get_video_source(db_path=db, profile_name=_PROFILE, media_id=_SOURCE)
    source = upscale_source(_SOURCE, "1080p", row)

    assert source is not None
    assert source == UpscaleSource(_SOURCE, _WF, "1080p", 2)


_MEASURED_ROW = {"model": "omni_1_2_flash", "aspect": "landscape", "duration_seconds": 4.0}


@pytest.mark.parametrize(
    ("ids", "expected"),
    [
        (
            {"workflow_id": _WF},
            UpscaleSource(_SOURCE, _WF, "1080p", 2),
        ),  # the route's alias key only
        ({}, None),  # no workflow id at all
        ({"flow_workflow_id": None}, None),
        ({"flow_workflow_id": ""}, None),
    ],
)
def test_upscale_row_missing_workflow_routes_ui(
    ids: dict[str, str | None], expected: UpscaleSource | None
) -> None:
    """The route accepts either workflow key; the source reads the same field, so a row
    without a usable workflow id goes to the menu (``None``), never a ``KeyError``."""
    assert upscale_source(_SOURCE, "1080p", _MEASURED_ROW | ids) == expected


@pytest.mark.asyncio
async def test_any_model_and_duration_routes_direct(tmp_path: Path) -> None:
    """Spike 2026-12-07: the model and duration are not limits; no recorded model goes direct."""
    _catalog(model=None, duration=None)
    flow = _happy()
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path)

    assert flow.count("p0UkFb") == 1
    menu.assert_not_awaited()
    assert target.read_bytes() == _MP4_1080


async def _reconcile(client: FlowApiClient, menu: AsyncMock, tmp_path: Path) -> NetworkError:
    with pytest.raises(NetworkError) as caught:
        await _upscale(client, menu, tmp_path)
    assert caught.value.resolved_next_action() == "reconcile"
    menu.assert_not_awaited()
    return caught.value


@pytest.mark.asyncio
async def test_invalid_argument_frame_is_not_exit_22(tmp_path: Path) -> None:
    """gRPC 3 (INVALID_ARGUMENT) names our request, not Flow refusing the clip: reconcile."""
    _catalog()
    flow = _happy(p0UkFb=[_errors("p0UkFb", "PUBLIC_ERROR_UNSUPPORTED_ITEM", code=3)])
    client, menu = _client(tmp_path, flow)

    await _reconcile(client, menu, tmp_path)

    assert flow.count("p0UkFb") == 1


@pytest.mark.asyncio
async def test_double_unusual_activity_is_not_exit_22(tmp_path: Path) -> None:
    """Two ``UNUSUAL_ACTIVITY`` frames are not the one-frame refusal, nor exit 22: reconcile."""
    _catalog()
    reasons = (UNUSUAL_ACTIVITY_REASON, UNUSUAL_ACTIVITY_REASON)
    flow = _happy(p0UkFb=[_errors("p0UkFb", *reasons, code=7)])
    client, menu = _client(tmp_path, flow)

    await _reconcile(client, menu, tmp_path)

    assert flow.count("p0UkFb") == 1
    assert not any(e.startswith("relaunch") for e in flow.events)


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["p0UkFb", "jwpduf"])
async def test_post_send_failure_never_resends_or_opens_menu(tmp_path: Path, failing: str) -> None:
    """HTTP 500 on the submit, or on the poll after it: one ``p0UkFb``, no menu, reconcile."""
    _catalog()
    flow = _happy()
    flow.http_errors[failing] = 500
    flow.errors_after["jwpduf"] = 1  # the read before the submit answers
    client, menu = _client(tmp_path, flow)

    await _reconcile(client, menu, tmp_path)

    assert flow.count("p0UkFb") == 1


@pytest.mark.asyncio
async def test_not_sent_falls_back_to_menu_once(tmp_path: Path) -> None:
    """Nothing reached Flow (``NotSent``): the retry loop's UI step, the menu, runs once."""
    _catalog()
    flow = _happy()
    client, menu = _client(tmp_path, flow)
    client.transport._why_not_direct_upload = lambda: "proxy_configured"  # type: ignore[attr-defined]

    target = await _upscale(client, menu, tmp_path)

    assert flow.count("p0UkFb") == 0
    menu.assert_awaited_once()
    assert target.read_bytes() == b"menu-bytes"
    assert client.upscale_route is Route.UI  # the route taken, not the one planned


@pytest.mark.asyncio
async def test_video_upscale_mint_failure_falls_back_to_menu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "gflow_cli.api.recaptcha.TokenMinter.mint", AsyncMock(side_effect=RuntimeError("no page"))
    )
    _catalog()
    flow = _happy()
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path)

    assert flow.count("p0UkFb") == 0
    menu.assert_awaited_once()
    assert target.read_bytes() == b"menu-bytes"


def _menu_exporting(scale: str) -> AsyncMock:
    """The download menu's default resolution (#1344): reports ``scale`` and returns bytes."""

    async def export(*_: object, on_scale: Any = None, **__: object) -> bytes:
        on_scale(scale)
        return b"menu-bytes"

    return AsyncMock(side_effect=export)


@pytest.mark.asyncio
async def test_default_scale_falls_back_to_the_menu_when_flow_refuses_1080p(
    tmp_path: Path,
) -> None:
    """#1344: a refused direct 1080p (0 credits) is not the end of a default upscale: the
    menu exports the highest scale Flow lists below it, and the file is named for it."""
    _catalog()
    flow = _happy(p0UkFb=[_errors("p0UkFb", "PUBLIC_ERROR_UNSUPPORTED_ITEM")])
    client, _ = _client(tmp_path, flow)
    menu = _menu_exporting("720p")

    target = await _upscale(client, menu, tmp_path, scale=None)

    assert flow.count("p0UkFb") == 1
    assert menu.await_args is not None
    assert menu.await_args.kwargs["scale"] is None
    assert client.upscale_scale == "720p"
    assert client.upscale_route is Route.UI
    assert target.name == f"{_SOURCE}_720p.mp4"
    assert target.read_bytes() == b"menu-bytes"
    # The menu export runs at the UI's visibility (headed under auto), not in the mint browser.
    assert "relaunch:headed" in flow.events


@pytest.mark.asyncio
async def test_default_scale_menu_error_after_a_refused_1080p_is_chained_to_it(
    tmp_path: Path,
) -> None:
    """#1344's fallback: the menu's own error propagates, caused by the direct refusal."""
    _catalog()
    flow = _happy(p0UkFb=[_errors("p0UkFb", "PUBLIC_ERROR_UNSUPPORTED_ITEM")])
    client, _ = _client(tmp_path, flow)
    menu_err = UpscaleUnavailableError(detail="Flow offers none of 1080p, 720p, 270p")
    menu = AsyncMock(side_effect=menu_err)

    with pytest.raises(UpscaleUnavailableError) as info:
        await _upscale(client, menu, tmp_path, scale=None)

    assert info.value is menu_err
    assert isinstance(info.value.__cause__, UpscaleUnavailableError)
    assert menu.await_args is not None
    assert menu.await_args.kwargs["default_scales"] is None  # the full default rule


@pytest.mark.asyncio
async def test_default_scale_render_failure_after_acceptance_is_not_resent(
    tmp_path: Path,
) -> None:
    """A failed ``_upsampled`` record means Flow accepted the 1080p: it propagates, no menu."""
    _catalog()
    failed = _frame("jwpduf", [[[_UP, None, None, None, None, [None] * 8 + [[7]]]]])
    flow = _happy(jwpduf=[failed])
    client, _ = _client(tmp_path, flow)
    menu = _menu_exporting("720p")

    with pytest.raises(UpscaleUnavailableError):
        await _upscale(client, menu, tmp_path, scale=None)
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_default_scale_menu_step_refusal_does_not_run_the_menu_twice(
    tmp_path: Path,
) -> None:
    """The retry loop's own menu step raising exit 22 is final: the menu runs once."""
    _catalog()
    client, _ = _client(tmp_path, _happy())
    client.transport._why_not_direct_upload = lambda: "proxy_configured"  # type: ignore[attr-defined]
    menu = AsyncMock(side_effect=UpscaleUnavailableError(detail="no free scale listed"))

    with pytest.raises(UpscaleUnavailableError):
        await _upscale(client, menu, tmp_path, scale=None)
    menu.assert_awaited_once()


@pytest.mark.asyncio
async def test_default_scale_goes_direct_at_1080p_for_a_measured_source(tmp_path: Path) -> None:
    _catalog()
    client, menu = _client(tmp_path, _happy())

    target = await _upscale(client, menu, tmp_path, scale=None)

    menu.assert_not_awaited()
    assert client.upscale_scale == "1080p"
    assert client.upscale_route is Route.DIRECT
    assert target.name == f"{_SOURCE}_1080p.mp4"


@pytest.mark.asyncio
async def test_default_scale_without_a_catalog_row_resolves_in_the_menu(tmp_path: Path) -> None:
    client, _ = _client(tmp_path, _happy())
    menu = _menu_exporting("270p")

    target = await _upscale(client, menu, tmp_path, scale=None)

    assert client.upscale_scale == "270p"
    assert target.name == f"{_SOURCE}_270p.gif"


@pytest.mark.asyncio
async def test_named_refusal_before_render_is_not_charged(tmp_path: Path) -> None:
    """#559: Flow refusing the ``p0UkFb`` item itself (``MODEL_ACCESS_DENIED``, gRPC 7,
    measured 2026-12-10) accepted nothing, so it is ``charged: no``, never a reconcile."""
    _catalog()
    flow = _happy(p0UkFb=[_errors("p0UkFb", "PUBLIC_ERROR_MODEL_ACCESS_DENIED", code=7)])
    client, menu = _client(tmp_path, flow)

    with pytest.raises(UpscaleUnavailableError) as info:
        await _upscale(client, menu, tmp_path, scale="1080p")

    err = info.value
    assert (err.charged, err.resolved_next_action(), err.retryable) == ("no", "none", False)
    assert "PUBLIC_ERROR_MODEL_ACCESS_DENIED, gRPC 7" in err.detail
    assert flow.count("p0UkFb") == 1
    menu.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("scale", ["1080p", "4k"])
async def test_resource_exhausted_is_a_rate_limit_not_a_refusal(tmp_path: Path, scale: str) -> None:
    """gRPC 8 is Flow's throttle, as on the image upscale: not "scale not offered", nothing
    accepted, wait and rerun. Neither resent nor sent to the menu, which hits the same window."""
    _catalog()
    flow = _happy(p0UkFb=[_errors("p0UkFb", "PUBLIC_ERROR_RESOURCE_EXHAUSTED", code=8)])
    client, menu = _client(tmp_path, flow)

    with pytest.raises(RateLimitError) as info:
        await _upscale(client, menu, tmp_path, scale=scale)

    assert info.value.charged == "no"
    assert flow.count("p0UkFb") == 1
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_4k_credit_shortfall_is_not_a_throttle(tmp_path: Path) -> None:
    """gRPC 8 naming ``INSUFFICIENT_CREDITS`` is a shortfall, not a throttle: waiting does
    not fix it. It stays Flow refusing the item, so the menu reads 4K's quote, as before."""
    _catalog()
    flow = _happy(p0UkFb=[_errors("p0UkFb", "PUBLIC_ERROR_INSUFFICIENT_CREDITS", code=8)])
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path, scale="4k")

    assert target.read_bytes() == b"menu-bytes"
    assert flow.count("p0UkFb") == 1


@pytest.mark.asyncio
async def test_a_transient_grpc_code_with_no_scale_is_a_free_retry(tmp_path: Path) -> None:
    """With no ``--scale``, a transient code is still a free retry, not a menu export of
    another scale: the menu runs only after Flow refused the item itself."""
    _catalog()
    flow = _happy(p0UkFb=[_errors("p0UkFb", "PUBLIC_ERROR_BACKEND", code=14)])
    client, menu = _client(tmp_path, flow)

    with pytest.raises(GFlowError) as info:
        await _upscale(client, menu, tmp_path, scale=None)

    assert (info.value.charged, info.value.resolved_next_action()) == ("no", "retry")
    assert "rerun" in (info.value.remediation_hint or "")
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_http_429_on_the_submit_is_a_rate_limit(tmp_path: Path) -> None:
    """HTTP 429 opens the same throttle window as gRPC 8."""
    _catalog()
    flow = _happy()
    flow.http_errors["p0UkFb"] = 429
    client, menu = _client(tmp_path, flow)

    with pytest.raises(RateLimitError) as info:
        await _upscale(client, menu, tmp_path)

    assert (info.value.charged, info.value.status) == ("no", 429)
    assert flow.count("p0UkFb") == 1
    menu.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [13, 14])
async def test_a_transient_grpc_code_at_1080p_is_a_free_retry(tmp_path: Path, code: int) -> None:
    """INTERNAL / UNAVAILABLE with a reason is transient, not exit 22; a 1080p upscale spends
    nothing and a rerun polls any record Flow made, so it is ``charged: no``, retryable."""
    _catalog()
    flow = _happy(p0UkFb=[_errors("p0UkFb", "PUBLIC_ERROR_BACKEND", code=code)])
    client, menu = _client(tmp_path, flow)

    with pytest.raises(GFlowError) as info:
        await _upscale(client, menu, tmp_path, scale="1080p")

    err = info.value
    assert not isinstance(err, UpscaleUnavailableError)
    assert (err.charged, err.resolved_next_action(), err.retryable) == ("no", "retry", True)
    assert flow.count("p0UkFb") == 1
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_transient_grpc_code_at_4k_stays_a_reconcile(tmp_path: Path) -> None:
    """4K bills credits and is unmeasured: a transient code after the send keeps reconcile."""
    _catalog()
    flow = _happy(p0UkFb=[_errors("p0UkFb", "PUBLIC_ERROR_BACKEND", code=13)])
    client, menu = _client(tmp_path, flow)

    with pytest.raises(GFlowError) as info:
        await _upscale(client, menu, tmp_path, scale="4k")

    assert not isinstance(info.value, UpscaleUnavailableError)
    assert info.value.resolved_next_action() == "reconcile"
    assert flow.count("p0UkFb") == 1
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_explicit_1080p_refusal_does_not_fall_back(tmp_path: Path) -> None:
    _catalog()
    flow = _happy(p0UkFb=[_errors("p0UkFb", "PUBLIC_ERROR_UNSUPPORTED_ITEM")])
    client, menu = _client(tmp_path, flow)

    with pytest.raises(UpscaleUnavailableError):
        await _upscale(client, menu, tmp_path, scale="1080p")
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_direct_upscale_records_the_direct_route(tmp_path: Path) -> None:
    _catalog()
    client, menu = _client(tmp_path, _happy())
    await _upscale(client, menu, tmp_path)
    assert client.upscale_route is Route.DIRECT


@pytest.mark.asyncio
@pytest.mark.parametrize("scale", ["1080p", None])
async def test_unusual_activity_on_the_poll_is_a_reconcile_refusal(
    tmp_path: Path, scale: str | None
) -> None:
    """#1569: a ``jwpduf`` refusal ends the poll at once as exit 10, ``maybe`` / ``reconcile``,
    instead of a 600 s timeout; nothing is resent and the menu does not run, with no scale
    given too (#1911: only a refusal before acceptance falls back)."""
    _catalog()
    flow = _happy(jwpduf=[_STUB, _errors("jwpduf", UNUSUAL_ACTIVITY_REASON, code=7)])
    client, menu = _client(tmp_path, flow)

    with pytest.raises(WafRejectionError) as caught:
        await _upscale(client, menu, tmp_path, scale=scale)

    err = caught.value
    assert exit_code_for(err) == 10
    assert (err.charged, err.resolved_next_action(), err.retryable) == ("maybe", "reconcile", False)
    assert err.route == "batchexecute:jwpduf"
    assert "download options" not in err.remediation_hint  # #1573: reconcile keeps its hint
    assert (flow.count("p0UkFb"), flow.count("jwpduf"), flow.count("as29s")) == (1, 2, 0)
    assert not any(e.startswith("relaunch") for e in flow.events)
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_unusual_activity_on_the_download_read_is_a_reconcile_refusal(tmp_path: Path) -> None:
    """#1597: a direct 1080p upscale whose ``as29s`` read is refused ends as exit 10."""
    _catalog()
    flow = _happy(as29s=[_errors("as29s", UNUSUAL_ACTIVITY_REASON, code=7)])
    client, menu = _client(tmp_path, flow)

    with pytest.raises(WafRejectionError) as caught:
        await _upscale(client, menu, tmp_path)

    err = caught.value
    assert (err.charged, err.resolved_next_action()) == ("maybe", "reconcile")
    assert err.route == "batchexecute:as29s"
    assert (flow.count("p0UkFb"), flow.count("as29s")) == (1, 1)
    assert not any(e.startswith("GET flow-content") for e in flow.events)
    menu.assert_not_awaited()


# --- Every scale over direct HTTP (spike 2026-12-07-direct-video-upscale-scales) ---------

_UP_720 = f"{_WF}_720p_upsampled"
_UP_4K = f"{_WF}_4k_upsampled"
_ORIG_URL = f"https://flow-content.google/video/{_WF}?Expires=1&Signature=s"
_MP4_360 = _mp4((640, 360), (0, 0))
_MP4_720 = _mp4((1280, 720), (0, 0))
_MP4_4K = _mp4((3840, 2160), (0, 0))
_GIF = b"GIF89a" + b"\x00" * 32


def _rec(record_id: str, status: int, *, url: str | None = None, size: int | None = None) -> str:
    """One ``jwpduf``/``as29s``-shaped record frame for ``record_id`` (the rpcid is set later)."""
    details: list[Any] = [None] * 14
    details[8] = [status]
    details[13] = size
    media = None if status == 4 else _UP_MEDIA
    return json.dumps(
        [record_id, _PROJECT_UUID if media else None, media, None, None, details, [url]]
    )


def _reply(rpcid: str, record_id: str, status: int, **kw: Any) -> str:
    return _frame(rpcid, [[json.loads(_rec(record_id, status, **kw))]])


def _downloads(flow: UpscaleFlow, *bodies: bytes) -> None:
    """Serve each GET the next body in turn (the original, then the export)."""
    queue = list(bodies)
    flow.download = lambda: httpx.Response(200, content=queue.pop(0))


@pytest.fixture
def mint(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    minted = AsyncMock(return_value="mock_token")
    monkeypatch.setattr("gflow_cli.api.recaptcha.TokenMinter.mint", minted)
    return minted


@pytest.mark.asyncio
async def test_1080p_of_a_portrait_clip_sends_the_portrait_slot(tmp_path: Path) -> None:
    """The aspect slot comes from the catalog: 9:16 is ``item[2] = 1`` (1080x1920 measured)."""
    _catalog(aspect="portrait", model="veo_3_1_lite", duration=None)
    flow = _happy(mp4=_mp4((1080, 1920), (0, 0)))
    client, menu = _client(tmp_path, flow)

    await _upscale(client, menu, tmp_path)

    item = flow.bodies["p0UkFb"][0][0][0]
    assert (item[2], item[6], item[31]) == (1, 2, "veo_3_1_upsampler_1080p")
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_720p_of_a_360p_clip_is_upscaled_with_the_omni_key(tmp_path: Path) -> None:
    """A source below 720p: ``omni_upsampler_360p``, ``item[6] = 1``, ``<wf>_720p_upsampled``."""
    _catalog()
    flow = UpscaleFlow(
        {
            "as29s": [
                _reply("as29s", _WF, 3, url=_ORIG_URL, size=len(_MP4_360)),
                _reply("as29s", _UP_720, 3, url=_ORIG_URL.replace(_WF, _UP_720)),
            ],
            "jwpduf": [_reply("jwpduf", _UP_720, 4), _reply("jwpduf", _UP_720, 3)],
            "p0UkFb": [_reply("p0UkFb", _UP_720, 6)],
        }
    )
    _downloads(flow, _MP4_360, _MP4_720)
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path, scale="720p")

    assert flow.events == [
        "as29s",  # the original first: 640x360
        "GET flow-content.google",
        "jwpduf",  # no export yet
        "p0UkFb",
        "jwpduf",
        "as29s",
        "GET flow-content.google",
    ]
    item = flow.bodies["p0UkFb"][0][0][0]
    assert (item[2], item[6], item[31]) == (2, 1, "omni_upsampler_360p")
    assert flow.bodies["jwpduf"][-1] == [None, None, [[_UP_720]]]
    assert target.read_bytes() == _MP4_720
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_720p_of_a_720p_clip_is_the_original_with_no_token(
    tmp_path: Path, mint: AsyncMock
) -> None:
    """A 720p source is read as the original: ``as29s`` and a GET, no submit, no token."""
    _catalog(model="veo_3_1_lite")
    flow = UpscaleFlow({"as29s": [_reply("as29s", _WF, 3, url=_ORIG_URL, size=len(_MP4_720))]})
    _downloads(flow, _MP4_720)
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path, scale="720p")

    assert flow.events == ["as29s", "GET flow-content.google"]
    assert flow.bodies["as29s"] == [[_WF]]
    assert target.read_bytes() == _MP4_720
    mint.assert_not_awaited()
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_270p_gif_is_read_with_qzaskb_and_no_token(tmp_path: Path, mint: AsyncMock) -> None:
    """``QZasKb [null, <wf>]`` answers the GIF in base64; it is checked for ``GIF8``."""
    _catalog(aspect="9:16")
    flow = UpscaleFlow({"QZasKb": [_frame("QZasKb", [base64.b64encode(_GIF).decode()])]})
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path, scale="270p")

    assert flow.events == ["QZasKb"]
    assert flow.bodies["QZasKb"] == [[None, _WF]]
    assert target.suffix == ".gif"
    assert target.read_bytes() == _GIF
    mint.assert_not_awaited()
    menu.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        _frame("QZasKb", [base64.b64encode(b"not a gif").decode()]),  # wrong header
        _frame("QZasKb", [None]),  # no GIF in the reply
    ],
)
async def test_unreadable_gif_falls_back_to_the_menu(tmp_path: Path, reply: str) -> None:
    """A token-free read sent nothing billed: its failure is ``NotSent``, the menu runs."""
    _catalog()
    flow = UpscaleFlow({"QZasKb": [reply]})
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path, scale="270p")

    menu.assert_awaited_once()
    assert target.read_bytes() == b"menu-bytes"


@pytest.mark.asyncio
async def test_read_before_the_submit_failing_falls_back_to_the_menu(tmp_path: Path) -> None:
    """HTTP 500 on the derived-record read before ``p0UkFb``: nothing sent, the menu runs."""
    _catalog()
    flow = _happy()
    flow.http_errors["jwpduf"] = 500
    client, menu = _client(tmp_path, flow)

    await _upscale(client, menu, tmp_path)

    assert flow.count("p0UkFb") == 0
    menu.assert_awaited_once()


@pytest.mark.asyncio
async def test_existing_export_is_downloaded_without_a_submit(
    tmp_path: Path, mint: AsyncMock
) -> None:
    """The derived record already exists (an earlier export): no ``p0UkFb``, no token."""
    _catalog()
    flow = _happy(jwpduf=[_done("jwpduf", size=len(_MP4_1080))])
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path)

    assert flow.events == ["jwpduf", "jwpduf", "as29s", "GET flow-content.google"]
    assert target.read_bytes() == _MP4_1080
    mint.assert_not_awaited()


@pytest.mark.asyncio
async def test_4k_sends_the_4k_key_and_polls_the_id_flow_returns(tmp_path: Path) -> None:
    """4K by decision (unmeasured): the 1080p item with ``veo_3_1_upsampler_4k``; the record
    is read by the id Flow's reply names (here ``<wf>_upsampled``), not the guessed suffix."""
    _catalog()
    flow = _happy(
        mp4=_MP4_4K, jwpduf=[_reply("jwpduf", _UP_4K, 4), _done("jwpduf", size=len(_MP4_4K))]
    )
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path, scale="4k")

    item = flow.bodies["p0UkFb"][0][0][0]
    assert (item[2], item[6], item[31]) == (2, 2, "veo_3_1_upsampler_4k")
    assert flow.bodies["jwpduf"] == [[None, None, [[_UP_4K]]], [None, None, [[_UP]]]]
    assert target.read_bytes() == _MP4_4K
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_4k_polls_the_guessed_id_when_the_reply_names_none(tmp_path: Path) -> None:
    _catalog()
    flow = UpscaleFlow(
        {
            "p0UkFb": [_frame("p0UkFb", [[]])],
            "jwpduf": [_reply("jwpduf", _UP_4K, 4), _reply("jwpduf", _UP_4K, 3)],
            "as29s": [_reply("as29s", _UP_4K, 3, url=_ORIG_URL.replace(_WF, _UP_4K))],
        },
        mp4=_MP4_4K,
    )
    client, menu = _client(tmp_path, flow)

    await _upscale(client, menu, tmp_path, scale="4k")

    assert flow.bodies["jwpduf"][-1] == [None, None, [[_UP_4K]]]
    assert flow.bodies["as29s"] == [[_UP_4K]]


@pytest.mark.asyncio
async def test_4k_refused_before_acceptance_falls_back_to_the_menu(tmp_path: Path) -> None:
    """Flow refusing the 4K item itself accepted nothing: the menu reads 4K's quote and
    availability. One ``p0UkFb``, never resent."""
    _catalog()
    flow = _happy(p0UkFb=[_errors("p0UkFb", "PUBLIC_ERROR_UPSCALE_NOT_ALLOWED")])
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path, scale="4k")

    assert flow.count("p0UkFb") == 1
    menu.assert_awaited_once()
    assert menu.await_args is not None
    assert menu.await_args.kwargs["scale"] == "4k"
    assert target.read_bytes() == b"menu-bytes"
    assert client.upscale_route is Route.UI


@pytest.mark.asyncio
async def test_4k_failure_after_acceptance_is_never_resent(tmp_path: Path) -> None:
    """4K accepted, then the poll fails: one ``p0UkFb``, no menu, reconcile."""
    _catalog()
    flow = _happy(mp4=_MP4_4K)
    flow.http_errors["jwpduf"] = 500
    flow.errors_after["jwpduf"] = 1
    client, menu = _client(tmp_path, flow)

    with pytest.raises(NetworkError) as caught:
        await _upscale(client, menu, tmp_path, scale="4k")

    assert caught.value.resolved_next_action() == "reconcile"
    assert flow.count("p0UkFb") == 1
    menu.assert_not_awaited()


def test_capped_4k_routes_to_the_menu(monkeypatch: pytest.MonkeyPatch) -> None:
    """``GFLOW_CLI_MAX_CREDITS`` set: 4K keeps the menu, whose item carries the quote."""
    row = {"flow_workflow_id": _WF, "aspect_ratio": "16:9"}
    assert upscale_source(_SOURCE, "4k", row) == UpscaleSource(_SOURCE, _WF, "4k", 2)
    monkeypatch.setenv("GFLOW_CLI_MAX_CREDITS", "10")
    get_settings.cache_clear()
    try:
        assert upscale_source(_SOURCE, "4k", row) is None
        assert upscale_source(_SOURCE, "1080p", row) is not None
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_720p_upscale_refused_before_acceptance_falls_back_to_the_menu(
    tmp_path: Path,
) -> None:
    """720p always had the menu: Flow refusing the 360p upsampler item goes back to it."""
    _catalog()
    flow = UpscaleFlow(
        {
            "as29s": [_reply("as29s", _WF, 3, url=_ORIG_URL, size=len(_MP4_360))],
            "jwpduf": [_reply("jwpduf", _UP_720, 4)],
            "p0UkFb": [_errors("p0UkFb", "PUBLIC_ERROR_UPSCALE_NOT_ALLOWED")],
        }
    )
    _downloads(flow, _MP4_360)
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path, scale="720p")

    assert flow.count("p0UkFb") == 1
    menu.assert_awaited_once()
    assert target.read_bytes() == b"menu-bytes"


@pytest.mark.asyncio
async def test_failed_export_record_is_submitted_again(tmp_path: Path) -> None:
    """A failed derived record is not an export Flow holds: one new ``p0UkFb``."""
    _catalog()
    failed = _reply("jwpduf", _UP, 7)
    flow = _happy(jwpduf=[failed, _done("jwpduf", size=len(_MP4_1080))])
    client, menu = _client(tmp_path, flow)

    await _upscale(client, menu, tmp_path)

    assert flow.count("p0UkFb") == 1
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_network_error_before_the_submit_falls_back_headless(tmp_path: Path) -> None:
    """A transport error on the 720p original read sent nothing: the menu runs, and under
    ``auto`` it stays headless (the 720p menu is a measured headless surface)."""
    _catalog()
    flow = UpscaleFlow({"as29s": [_reply("as29s", _WF, 3, url=_ORIG_URL)]})

    def timeout() -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    flow.download = timeout
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path, scale="720p")

    assert flow.count("p0UkFb") == 0
    assert "relaunch:headed" not in flow.events
    menu.assert_awaited_once()
    assert target.read_bytes() == b"menu-bytes"


@pytest.mark.asyncio
async def test_4k_invalid_argument_refusal_falls_back_to_the_menu(tmp_path: Path) -> None:
    """At 4K (unmeasured item) Flow rejecting the item as invalid is still nothing accepted."""
    _catalog()
    flow = _happy(p0UkFb=[_errors("p0UkFb", "PUBLIC_ERROR_UNSUPPORTED_ITEM", code=3)])
    client, menu = _client(tmp_path, flow)

    await _upscale(client, menu, tmp_path, scale="4k")

    assert flow.count("p0UkFb") == 1
    assert "relaunch:headed" not in flow.events
    menu.assert_awaited_once()


@pytest.mark.asyncio
async def test_unreadable_original_size_falls_back_to_the_menu(tmp_path: Path) -> None:
    """720p: an original whose size cannot be read picks no upsampler; the menu decides."""
    _catalog()
    flow = UpscaleFlow({"as29s": [_reply("as29s", _WF, 3, url=_ORIG_URL)]})
    _downloads(flow, b"\x00\x00\x00\x08ftyp")
    client, menu = _client(tmp_path, flow)

    await _upscale(client, menu, tmp_path, scale="720p")

    assert flow.count("p0UkFb") == 0
    menu.assert_awaited_once()
