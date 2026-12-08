"""Direct image upscale (#1592): ``SPrCad`` with a minted token, no download menu.

Scenarios: ``.local/plans/2026-12-08-image-upscale-direct/PLAN.md`` (S1-S10); evidence: the
spike ``scripts/dev/spike_direct_image_upscale.py``.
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
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.generation_route import Route
from gflow_cli.api.image_upscale import TargetResolution
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports.batchexecute import UNUSUAL_ACTIVITY_REASON
from gflow_cli.api.transports.direct_http import DirectHttpTransport
from gflow_cli.config import reset_settings
from gflow_cli.errors import (
    NetworkError,
    UpscaleUnavailableError,
    WafRejectionError,
    WireFormatError,
)
from tests.api.transports.test_direct_http_video import _PROJECT_UUID, Flow, _frame, _page

_MEDIA = "c55c37ec-4550-4b50-a24b-023730f0f86e"
_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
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
    flow = Flow({"SPrCad": [_image_reply()]})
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

    with pytest.raises(WafRejectionError):
        await _upscale(client, menu, tmp_path)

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

    assert raised.value.route == "batchexecute:SPrCad"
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

    with pytest.raises(WireFormatError):
        await _upscale(client, menu, tmp_path)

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

    with pytest.raises(NetworkError):
        await _upscale(client, menu, tmp_path)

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
