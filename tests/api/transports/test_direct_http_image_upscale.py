"""Direct image upscale (#1592): ``SPrCad`` with a minted token, no download menu.

Evidence: the spike ``scripts/dev/spike_direct_image_upscale.py``.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from structlog.testing import capture_logs

from gflow_cli.api import flow_wire
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.generation_route import Route
from gflow_cli.api.image_upscale import TargetResolution
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports.batchexecute import UNUSUAL_ACTIVITY_REASON
from gflow_cli.api.transports.direct_http import DirectHttpTransport
from gflow_cli.api.transports.migrated_upscale import IMAGE_UPSCALE_WRONG_SIZE
from gflow_cli.config import reset_settings
from gflow_cli.errors import (
    GFlowError,
    NetworkError,
    RateLimitError,
    UpscaleUnavailableError,
    WafRejectionError,
    WireFormatError,
)
from tests.api.transports.test_direct_http_video import _PROJECT_UUID, Flow, _frame, _page

_MEDIA = "c55c37ec-4550-4b50-a24b-023730f0f86e"


def _jpeg(width: int, height: int) -> bytes:
    """A JPEG header whose SOF0 frame carries ``width`` x ``height`` (enough for the size check)."""
    sof = b"\xff\xc0\x00\x11\x08" + height.to_bytes(2, "big") + width.to_bytes(2, "big")
    return b"\xff\xd8" + sof + b"\x03" + b"\x01\x22\x00\x02\x11\x01\x03\x11\x01" + b"\x00" * 32


_JPEG = _jpeg(1536, 2752)  # the measured 2K output of a 768x1376 image
_JPEG_4K = _jpeg(3072, 5504)
_MENU = b"\x89PNG\r\n\x1a\n" + b"\x01" * 16


def _image_reply(data: bytes = _JPEG) -> str:
    return _frame("SPrCad", [[["meta"]], base64.b64encode(data).decode()])


def _refusal(reason: str, code: int = 7) -> str:
    row = [["wrb.fr", "SPrCad", None, None, None, [code, None, [[reason]]], "generic"]]
    return f")]}}'\n{json.dumps(row)}"


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> Any:
    flow_wire.reset_state()
    monkeypatch.setattr(flow_wire, "getproxies", dict)
    monkeypatch.setattr(flow_wire, "_native_os_proxies", dict)
    monkeypatch.setattr(
        "gflow_cli.api.recaptcha.TokenMinter.mint", AsyncMock(return_value="mock_token")
    )
    for key in ("GFLOW_CLI_FLOW_HOST", "GFLOW_CLI_BROWSER_VISIBILITY", "GFLOW_CLI_TRANSPORT"):
        monkeypatch.delenv(key, raising=False)
    reset_settings()
    yield
    flow_wire.reset_state()
    reset_settings()


def _client(tmp_path: Path, flow: Flow) -> tuple[FlowApiClient, AsyncMock]:
    profile_dir = tmp_path / "profile_up"
    profile_dir.mkdir()
    client = FlowApiClient(profile_dir, visibility=BrowserVisibility.HEADLESS)
    transport = DirectHttpTransport(http_transport=httpx.MockTransport(flow))
    transport._setup_done = True
    transport._profile_dir = profile_dir
    transport._page = _page()
    client.transport = transport
    client._page = _page()

    async def relaunch(visibility: BrowserVisibility, **_: object) -> None:
        flow.events.append(f"relaunch:{visibility.value}")
        client.visibility = visibility

    client.relaunch = relaunch  # type: ignore[method-assign]
    client._checkout_page = AsyncMock(return_value=_page())  # type: ignore[method-assign]
    client._checkin_page = lambda page: None  # type: ignore[method-assign]
    return client, AsyncMock(return_value=_MENU)


async def _upscale(
    client: FlowApiClient,
    menu: AsyncMock,
    tmp_path: Path,
    resolution: TargetResolution = TargetResolution.RES_2K,
) -> Path:
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("gflow_cli.api.transports.migrated_upscale.upscale_image_migrated", menu)
        target = await client.upsample_image(
            media_id=_MEDIA,
            project_id=_PROJECT_UUID,
            target_resolution=resolution,
            out_path=tmp_path / "out" / f"{_MEDIA}_2k.png",
        )
    return Path(str(target))


@pytest.mark.asyncio
async def test_2k_goes_direct_with_the_page_payload(tmp_path: Path) -> None:
    """S1: one ``SPrCad`` carrying the captured payload; the JPEG is saved; no menu."""
    flow = Flow({"SPrCad": [_image_reply()]})
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path)

    assert flow.bodies["SPrCad"] == [
        [
            _MEDIA,
            1,
            [None, 22, None, None, None, _PROJECT_UUID, None, None, None, None, ["mock_token", 1]],
        ]
    ]
    assert target.suffix == ".jpg"
    assert target.read_bytes() == _JPEG
    assert client.upscale_route is Route.DIRECT
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_4k_sends_resolution_two(tmp_path: Path) -> None:
    """S6: 4K is ``[media, 2, ctx]`` (Flow's bundle maps 2 to 4K; by decision, unmeasured)."""
    flow = Flow({"SPrCad": [_image_reply(_JPEG_4K)]})
    client, menu = _client(tmp_path, flow)

    await _upscale(client, menu, tmp_path, TargetResolution.RES_4K)

    assert flow.bodies["SPrCad"][0][1] == 2
    assert client.upscale_route is Route.DIRECT


@pytest.mark.asyncio
async def test_a_refused_token_is_retried_once_headed_under_auto(tmp_path: Path) -> None:
    """S2: headless was refused on one account while headed passed (spike 2026-12-08)."""
    flow = Flow({"SPrCad": [_refusal(UNUSUAL_ACTIVITY_REASON), _image_reply()]})
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path)

    assert flow.events == ["SPrCad", "relaunch:headed", "SPrCad"]
    assert target.read_bytes() == _JPEG
    assert client.upscale_route is Route.DIRECT
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_explicit_headless_setting_retries_headless(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S10: an explicit setting wins over the headed retry."""
    monkeypatch.setenv("GFLOW_CLI_BROWSER_VISIBILITY", "headless")
    reset_settings()
    refused = _refusal(UNUSUAL_ACTIVITY_REASON)
    flow = Flow({"SPrCad": [refused, refused]})
    client, menu = _client(tmp_path, flow)

    with pytest.raises(WafRejectionError) as raised:
        await _upscale(client, menu, tmp_path)

    assert "--browser-visibility" not in raised.value.remediation_hint
    assert "GFLOW_CLI_BROWSER_VISIBILITY=headed" in raised.value.remediation_hint
    assert flow.events == ["SPrCad", "relaunch:headless", "SPrCad"]
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_nothing_sent_falls_back_to_the_menu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S3: a failed mint sends nothing, so the download menu runs instead."""
    monkeypatch.setattr(
        "gflow_cli.api.recaptcha.TokenMinter.mint", AsyncMock(side_effect=RuntimeError("no page"))
    )
    flow = Flow({"SPrCad": [_image_reply()]})
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path)

    assert "SPrCad" not in flow.events
    menu.assert_awaited_once()
    assert target.read_bytes() == _MENU
    assert client.upscale_route is Route.UI


@pytest.mark.asyncio
async def test_a_2k_flow_refuses_is_exit_22_and_not_resent(tmp_path: Path) -> None:
    """S4: Flow named a reason for this image; the menu would send the same request."""
    flow = Flow({"SPrCad": [_refusal("PUBLIC_ERROR_IMAGE_NOT_UPSCALABLE", code=9)]})
    client, menu = _client(tmp_path, flow)

    with pytest.raises(UpscaleUnavailableError) as raised:
        await _upscale(client, menu, tmp_path)

    assert raised.value.route == "batchexecute:SPrCad:refused"
    assert (raised.value.charged, raised.value.retryable) == ("no", False)
    assert flow.events == ["SPrCad"]
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_4k_refused_before_acceptance_goes_to_the_menu(tmp_path: Path) -> None:
    """S5: the unmeasured 4K item; the menu reads availability (exit 22 when disabled)."""
    flow = Flow({"SPrCad": [_refusal("PUBLIC_ERROR_TIER", code=3)]})
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path, TargetResolution.RES_4K)

    assert flow.events == ["SPrCad", "relaunch:headed"]
    menu.assert_awaited_once()
    assert target.read_bytes() == _MENU
    assert client.upscale_route is Route.UI


@pytest.mark.asyncio
async def test_a_reply_without_an_image_is_not_resent(tmp_path: Path) -> None:
    """S8: the reply is accepted but carries no image; nothing is resent."""
    flow = Flow({"SPrCad": [_frame("SPrCad", [[["meta"]], None])]})
    client, menu = _client(tmp_path, flow)

    with pytest.raises(WireFormatError) as raised:
        await _upscale(client, menu, tmp_path)

    assert raised.value.route == "batchexecute:SPrCad:no_image"
    assert raised.value.charged == "no"  # a 2K upscale spends nothing
    assert flow.events == ["SPrCad"]
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_lost_reply_is_not_resent(tmp_path: Path) -> None:
    """S4: an HTTP 500 after the POST is indeterminate; never resent."""
    flow = Flow({"SPrCad": [_image_reply()]})
    client, menu = _client(tmp_path, flow)
    original = flow.__call__

    def broken(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            flow.events.append("SPrCad")
            return httpx.Response(500, text="")
        return original(request)

    client.transport._http_transport = httpx.MockTransport(broken)  # type: ignore[attr-defined]

    with pytest.raises(NetworkError) as raised:
        await _upscale(client, menu, tmp_path)

    # a 2K upscale spends nothing, so a lost reply is a free rerun (never resent here)
    assert (raised.value.charged, raised.value.next_action) == ("no", "retry")
    assert flow.events == ["SPrCad"]
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_proxy_keeps_the_menu(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S7: a configured proxy keeps the download menu (the direct wire refuses proxies)."""
    flow = Flow({"SPrCad": [_image_reply()]})
    client, menu = _client(tmp_path, flow)
    monkeypatch.setattr(flow_wire, "proxy_configured", lambda: True)

    target = await _upscale(client, menu, tmp_path)

    assert "SPrCad" not in flow.events
    assert target.read_bytes() == _MENU
    assert client.upscale_route is Route.UI


@pytest.mark.asyncio
async def test_the_transport_refuses_before_setup() -> None:
    transport = DirectHttpTransport()
    with pytest.raises(RuntimeError, match="setup"):
        await transport.upscale_image_direct(
            project_id=_PROJECT_UUID, media_id=_MEDIA, resolution=TargetResolution.RES_2K
        )


@pytest.mark.asyncio
async def test_the_transport_sends_nothing_without_a_profile(tmp_path: Path) -> None:
    from gflow_cli.api.submit_policy import DirectAttemptEnded, NotSent

    flow = Flow({"SPrCad": [_image_reply()]})
    client, _ = _client(tmp_path, flow)
    transport = client.transport
    transport._profile_dir = None  # type: ignore[attr-defined]

    with pytest.raises(DirectAttemptEnded) as ended:
        await transport.upscale_image_direct(  # type: ignore[attr-defined]
            project_id=_PROJECT_UUID, media_id=_MEDIA, resolution=TargetResolution.RES_2K
        )

    assert isinstance(ended.value.outcome, NotSent)
    assert flow.events == []


def test_undecodable_image_data_is_a_wire_format_error() -> None:
    from gflow_cli.api.transports.migrated_upscale import decode_upscaled_image

    with pytest.raises(WireFormatError, match="undecodable"):
        decode_upscaled_image("not base64!", "2K")


def _status(flow: Flow, status: int) -> None:
    original = flow.__call__

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            flow.events.append("SPrCad")
            return httpx.Response(status, text="")
        return original(request)

    flow.answer = answer  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_4k_http_4xx_is_refused_before_acceptance_and_goes_to_the_menu(
    tmp_path: Path,
) -> None:
    """A tier gate answered as HTTP 403 upscaled nothing: the menu reads 4K availability."""
    flow = Flow({"SPrCad": [_image_reply()]})
    client, menu = _client(tmp_path, flow)
    _status(flow, 403)
    client.transport._http_transport = httpx.MockTransport(flow.answer)  # type: ignore[attr-defined]

    target = await _upscale(client, menu, tmp_path, TargetResolution.RES_4K)

    assert flow.events == ["SPrCad", "relaunch:headed"]
    menu.assert_awaited_once()
    assert target.read_bytes() == _MENU


@pytest.mark.asyncio
@pytest.mark.parametrize("resolution", [TargetResolution.RES_2K, TargetResolution.RES_4K])
async def test_resource_exhausted_is_a_rate_limit_not_a_resend(
    tmp_path: Path, resolution: TargetResolution
) -> None:
    """gRPC 8 is Flow's throttle: wait and retry later; the menu would hit the same window."""
    flow = Flow({"SPrCad": [_refusal("RESOURCE_EXHAUSTED", code=8)]})
    client, menu = _client(tmp_path, flow)

    with pytest.raises(RateLimitError) as raised:
        await _upscale(client, menu, tmp_path, resolution)

    assert raised.value.charged == "no"
    assert flow.events == ["SPrCad"]
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_2k_invalid_argument_goes_to_the_menu(tmp_path: Path) -> None:
    """gRPC 3 before acceptance produced nothing and spent nothing: the menu decides."""
    flow = Flow({"SPrCad": [_refusal("PUBLIC_ERROR_BAD_REQUEST", code=3)]})
    client, menu = _client(tmp_path, flow)

    target = await _upscale(client, menu, tmp_path)

    assert flow.events == ["SPrCad", "relaunch:headed"]
    menu.assert_awaited_once()
    assert target.read_bytes() == _MENU
    assert client.upscale_route is Route.UI


@pytest.mark.asyncio
async def test_a_refusal_raised_by_the_menu_is_not_rerun(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retry loop's own menu step already ran: its refusal propagates once."""
    monkeypatch.setattr(
        "gflow_cli.api.recaptcha.TokenMinter.mint", AsyncMock(side_effect=RuntimeError("no page"))
    )
    flow = Flow({"SPrCad": [_image_reply()]})
    client, _ = _client(tmp_path, flow)
    menu = AsyncMock(
        side_effect=UpscaleUnavailableError(detail="4K disabled", route="batchexecute:SPrCad")
    )

    with pytest.raises(UpscaleUnavailableError):
        await _upscale(client, menu, tmp_path, TargetResolution.RES_4K)

    menu.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_4k_http_429_is_a_rate_limit_not_the_menu(tmp_path: Path) -> None:
    """HTTP 429 opens the same throttle window as gRPC 8: the menu would hit it too."""
    flow = Flow({"SPrCad": [_image_reply()]})
    client, menu = _client(tmp_path, flow)
    _status(flow, 429)
    client.transport._http_transport = httpx.MockTransport(flow.answer)  # type: ignore[attr-defined]

    with pytest.raises(RateLimitError):
        await _upscale(client, menu, tmp_path, TargetResolution.RES_4K)

    menu.assert_not_awaited()


def _frames(*rows: list[object]) -> str:
    return f")]}}'\n{json.dumps(list(rows))}"


def _error_row(reason: str, code: int) -> list[object]:
    return ["wrb.fr", "SPrCad", None, None, None, [code, None, [[reason]]], "generic"]


@pytest.mark.asyncio
async def test_8k_sends_resolution_three(tmp_path: Path) -> None:
    """8K is ``[media, 3, ctx]``: Flow's bundle maps 3 to "8K" (``UPSAMPLE_IMAGE_RESOLUTION_E``)."""
    flow = Flow({"SPrCad": [_image_reply(_jpeg(8192, 8192))]})
    client, menu = _client(tmp_path, flow)

    await _upscale(client, menu, tmp_path, TargetResolution.RES_8K)

    assert flow.bodies["SPrCad"][0][1] == 3
    assert client.upscale_route is Route.DIRECT
    menu.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("edge", "saved"), [(5999, False), (6000, True)])
async def test_the_8k_floor_is_exactly_6000_px(tmp_path: Path, edge: int, saved: bool) -> None:
    flow = Flow({"SPrCad": [_image_reply(_jpeg(edge, edge))]})
    client, menu = _client(tmp_path, flow)

    if saved:
        await _upscale(client, menu, tmp_path, TargetResolution.RES_8K)
        assert (tmp_path / "out").exists()
    else:
        with pytest.raises(WireFormatError):
            await _upscale(client, menu, tmp_path, TargetResolution.RES_8K)
        assert not (tmp_path / "out").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("resolution", "floor", "charged", "next_action"),
    [
        (TargetResolution.RES_2K, 2000, "no", "retry"),
        (TargetResolution.RES_4K, 3000, "maybe", "reconcile"),
        (TargetResolution.RES_8K, 6000, "maybe", "reconcile"),
    ],
)
@pytest.mark.parametrize("edge_offset", [-1, 0])
async def test_each_scale_floor_is_exact_on_the_direct_route(
    tmp_path: Path,
    resolution: TargetResolution,
    floor: int,
    charged: str,
    next_action: str,
    edge_offset: int,
) -> None:
    edge = floor + edge_offset
    data = _jpeg(edge, edge // 2)
    flow = Flow({"SPrCad": [_image_reply(data)]})
    client, menu = _client(tmp_path, flow)

    if edge_offset == 0:
        target = await _upscale(client, menu, tmp_path, resolution)
        assert Path(str(target)).read_bytes() == data
    else:
        with pytest.raises(WireFormatError) as raised:
            await _upscale(client, menu, tmp_path, resolution)
        assert raised.value.route == IMAGE_UPSCALE_WRONG_SIZE
        assert (raised.value.charged, raised.value.next_action) == (charged, next_action)
        assert not (tmp_path / "out").exists()
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_8k_reply_that_is_only_4k_is_not_saved(tmp_path: Path) -> None:
    """An 8K request answered with a 4K-class image is an error that may have billed."""
    flow = Flow({"SPrCad": [_image_reply(_JPEG_4K)]})
    client, menu = _client(tmp_path, flow)

    with pytest.raises(WireFormatError) as raised:
        await _upscale(client, menu, tmp_path, TargetResolution.RES_8K)

    assert (raised.value.charged, raised.value.next_action) == ("maybe", "reconcile")
    menu.assert_not_awaited()
    assert not (tmp_path / "out").exists()


@pytest.mark.asyncio
async def test_an_8k_http_4xx_goes_to_the_menu_like_4k(tmp_path: Path) -> None:
    flow = Flow({"SPrCad": [_image_reply()]})
    client, menu = _client(tmp_path, flow)
    _status(flow, 400)
    client.transport._http_transport = httpx.MockTransport(flow.answer)  # type: ignore[attr-defined]

    await _upscale(client, menu, tmp_path, TargetResolution.RES_8K)

    menu.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_4k_lost_reply_stays_maybe_charged(tmp_path: Path) -> None:
    """4K billing is unmeasured: a reply lost after the send keeps ``maybe`` / reconcile."""
    flow = Flow({"SPrCad": [_image_reply()]})
    client, menu = _client(tmp_path, flow)
    _status(flow, 500)
    client.transport._http_transport = httpx.MockTransport(flow.answer)  # type: ignore[attr-defined]

    with pytest.raises(NetworkError) as raised:
        await _upscale(client, menu, tmp_path, TargetResolution.RES_4K)

    assert raised.value.charged == "maybe"
    menu.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("resolution", [TargetResolution.RES_2K, TargetResolution.RES_4K])
async def test_unusual_activity_beside_another_frame_is_never_not_offered(
    tmp_path: Path, resolution: TargetResolution
) -> None:
    """Unusual activity in a multi-frame reply is a refusal of the token, not of the scale:
    never exit 22 and never a 4K menu resend."""
    reply = _frames(_error_row(UNUSUAL_ACTIVITY_REASON, 7), _error_row("PUBLIC_ERROR_X", 9))
    flow = Flow({"SPrCad": [reply]})
    client, menu = _client(tmp_path, flow)

    with pytest.raises(Exception) as raised:  # noqa: PT011 - any type but exit 22
        await _upscale(client, menu, tmp_path, resolution)

    assert not isinstance(raised.value, UpscaleUnavailableError)
    assert flow.events == ["SPrCad"]
    menu.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [13, 14])
async def test_a_transient_grpc_code_at_2k_is_a_free_retry(tmp_path: Path, code: int) -> None:
    """INTERNAL / UNAVAILABLE with a reason is transient, not "scale not offered"."""
    flow = Flow({"SPrCad": [_refusal("PUBLIC_ERROR_BACKEND", code=code)]})
    client, menu = _client(tmp_path, flow)

    with pytest.raises(Exception) as raised:  # noqa: PT011 - any type but exit 22
        await _upscale(client, menu, tmp_path)

    assert not isinstance(raised.value, UpscaleUnavailableError)
    error = raised.value
    assert isinstance(error, GFlowError)
    assert (error.charged, error.retryable) == ("no", True)
    menu.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_throttle_names_no_status_model_or_refusal_route(tmp_path: Path) -> None:
    flow = Flow({"SPrCad": [_refusal("RESOURCE_EXHAUSTED", code=8)]})
    client, menu = _client(tmp_path, flow)

    with pytest.raises(RateLimitError) as raised:
        await _upscale(client, menu, tmp_path)

    assert raised.value.status is None
    assert raised.value.route == "batchexecute:SPrCad:throttled"
    assert "model" not in raised.value.remediation_hint.lower()


@pytest.mark.asyncio
async def test_a_4k_reply_that_is_not_larger_than_2k_is_not_saved(tmp_path: Path) -> None:
    """#1894: the 4K value is unmeasured; a 2K-class image for a 4K request is an error."""
    flow = Flow({"SPrCad": [_image_reply(_JPEG)]})
    client, menu = _client(tmp_path, flow)

    with pytest.raises(WireFormatError) as raised:
        await _upscale(client, menu, tmp_path, TargetResolution.RES_4K)

    assert (raised.value.charged, raised.value.next_action) == ("maybe", "reconcile")
    assert flow.events == ["SPrCad"]
    menu.assert_not_awaited()
    assert not (tmp_path / "out").exists()


@pytest.mark.asyncio
async def test_a_2k_reply_below_2k_is_not_saved(tmp_path: Path) -> None:
    flow = Flow({"SPrCad": [_image_reply(_jpeg(768, 1376))]})
    client, menu = _client(tmp_path, flow)

    with pytest.raises(WireFormatError) as raised:
        await _upscale(client, menu, tmp_path)

    assert raised.value.charged == "no"
    assert flow.events == ["SPrCad"]


@pytest.mark.asyncio
async def test_the_4k_menu_fallback_is_logged(tmp_path: Path) -> None:
    flow = Flow({"SPrCad": [_refusal("PUBLIC_ERROR_TIER", code=9)]})
    client, menu = _client(tmp_path, flow)

    with capture_logs() as logs:
        await _upscale(client, menu, tmp_path, TargetResolution.RES_4K)

    assert any(entry["event"] == "direct.fallback_to_ui" for entry in logs)


@pytest.mark.asyncio
async def test_the_final_refusal_under_auto_does_not_name_a_flag(tmp_path: Path) -> None:
    refused = _refusal(UNUSUAL_ACTIVITY_REASON)
    flow = Flow({"SPrCad": [refused, refused]})
    client, menu = _client(tmp_path, flow)

    with pytest.raises(WafRejectionError) as raised:
        await _upscale(client, menu, tmp_path)

    assert "--browser-visibility" not in raised.value.remediation_hint
    assert "headed" in raised.value.remediation_hint  # it already retried headed
