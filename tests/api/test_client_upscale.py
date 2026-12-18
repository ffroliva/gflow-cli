"""Tests for FlowApiClient.upsample_image — image upscale transport (issue #171).

`_post_json` and `_mint_recaptcha_token` are monkey-patched so no Playwright
context / real reCAPTCHA is needed. Covers the must-cover scenarios from
/gflow:scenario: happy path, oversized/missing/undecodable/non-image response
guards, the 4K-403 -> UpscaleUnavailableError disambiguation (no auto-retry),
the 2K-403 -> WafRejectionError passthrough, and the base64-never-logged mandate.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import ANY, AsyncMock, MagicMock

import pytest
from structlog.testing import capture_logs

from gflow_cli.api.client import MAX_UPSAMPLE_B64_LEN, FlowApiClient
from gflow_cli.api.image_upscale import TargetResolution
from gflow_cli.api.transports.migrated_upscale import IMAGE_UPSCALE_WRONG_SIZE
from gflow_cli.errors import UpscaleUnavailableError, WafRejectionError, WireFormatError
from tests.api._upscale_fakes import FakeItem, emit_response, fake_page, png_bytes, sprcad_body

if TYPE_CHECKING:
    from pathlib import Path

_MEDIA_ID = "3a56bb5e-92a2-44f4-9992-3c6a9bf0cd14"
_PROJECT_ID = "ffb768fb-cf2d-48b7-a135-92978667c37d"
_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
_PNG_B64 = base64.b64encode(_PNG).decode()


def _client(tmp_path: Path, *, post_return=None, post_side_effect=None) -> FlowApiClient:
    c = FlowApiClient(profile_dir=tmp_path / "prof")
    c._mint_recaptcha_token = AsyncMock(return_value="tok-abc")  # type: ignore[method-assign]
    c._post_json = AsyncMock(  # type: ignore[method-assign]
        return_value=post_return, side_effect=post_side_effect
    )
    return c


@pytest.mark.asyncio
async def test_upsample_happy_2k_writes_png(tmp_path: Path) -> None:
    out = tmp_path / "out" / f"{_MEDIA_ID}_2k.png"
    c = _client(tmp_path, post_return={"encodedImage": _PNG_B64})

    target = await c.upsample_image(
        media_id=_MEDIA_ID,
        project_id=_PROJECT_ID,
        target_resolution=TargetResolution.RES_2K,
        out_path=out,
    )

    assert target.read_bytes() == _PNG
    c._post_json.assert_awaited_once()  # type: ignore[attr-defined]
    # The minted token rides the body's recaptchaContext.
    body = c._post_json.call_args.args[1]  # type: ignore[attr-defined]
    assert body["mediaId"] == _MEDIA_ID
    assert body["targetResolution"] == "UPSAMPLE_IMAGE_RESOLUTION_2K"
    assert body["clientContext"]["recaptchaContext"]["token"] == "tok-abc"


@pytest.mark.asyncio
async def test_upsample_oversized_rejected_before_decode(tmp_path: Path) -> None:
    out = tmp_path / "big.png"
    oversized = "A" * (MAX_UPSAMPLE_B64_LEN + 4)
    c = _client(tmp_path, post_return={"encodedImage": oversized})

    with pytest.raises(WireFormatError, match="size cap"):
        await c.upsample_image(
            media_id=_MEDIA_ID,
            project_id=_PROJECT_ID,
            target_resolution=TargetResolution.RES_2K,
            out_path=out,
        )
    assert not out.exists()  # rejected before any write


@pytest.mark.asyncio
async def test_upsample_missing_encoded_image(tmp_path: Path) -> None:
    c = _client(tmp_path, post_return={"somethingElse": 1})

    with pytest.raises(WireFormatError, match="missing encodedImage"):
        await c.upsample_image(
            media_id=_MEDIA_ID,
            project_id=_PROJECT_ID,
            target_resolution=TargetResolution.RES_2K,
            out_path=tmp_path / "x.png",
        )


@pytest.mark.asyncio
async def test_upsample_undecodable_base64(tmp_path: Path) -> None:
    c = _client(tmp_path, post_return={"encodedImage": "A"})  # invalid base64 length

    with pytest.raises(WireFormatError, match="undecodable"):
        await c.upsample_image(
            media_id=_MEDIA_ID,
            project_id=_PROJECT_ID,
            target_resolution=TargetResolution.RES_2K,
            out_path=tmp_path / "x.png",
        )


@pytest.mark.asyncio
async def test_upsample_non_image_bytes_rejected(tmp_path: Path) -> None:
    garbage = base64.b64encode(b"not an image at all").decode()
    out = tmp_path / "x.png"
    c = _client(tmp_path, post_return={"encodedImage": garbage})

    with pytest.raises(WireFormatError, match="not a valid PNG/JPEG"):
        await c.upsample_image(
            media_id=_MEDIA_ID,
            project_id=_PROJECT_ID,
            target_resolution=TargetResolution.RES_2K,
            out_path=out,
        )
    assert not out.exists()


@pytest.mark.asyncio
async def test_upsample_4k_403_maps_to_unavailable(tmp_path: Path) -> None:
    """4K + HTTP 403 -> UpscaleUnavailableError (exit 22), NOT WafRejectionError."""
    c = _client(tmp_path, post_side_effect=WafRejectionError(detail="HTTP 403", status=403))

    with pytest.raises(UpscaleUnavailableError, match="Ultra"):
        await c.upsample_image(
            media_id=_MEDIA_ID,
            project_id=_PROJECT_ID,
            target_resolution=TargetResolution.RES_4K,
            out_path=tmp_path / "x.png",
        )
    # Exactly one POST — the tier 403 is never auto-retried.
    c._post_json.assert_awaited_once()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_upsample_8k_403_maps_to_unavailable(tmp_path: Path) -> None:
    """8K + HTTP 403 is the same tier refusal as 4K, and is never retried."""
    c = _client(tmp_path, post_side_effect=WafRejectionError(detail="HTTP 403", status=403))

    with pytest.raises(UpscaleUnavailableError, match="8K upscale rejected"):
        await c.upsample_image(
            media_id=_MEDIA_ID,
            project_id=_PROJECT_ID,
            target_resolution=TargetResolution.RES_8K,
            out_path=tmp_path / "x.png",
        )
    c._post_json.assert_awaited_once()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_upsample_2k_403_stays_waf(tmp_path: Path) -> None:
    """A 403 on a 2K request is a genuine WAF rejection — propagated as-is."""
    c = _client(tmp_path, post_side_effect=WafRejectionError(detail="HTTP 403", status=403))

    with pytest.raises(WafRejectionError):
        await c.upsample_image(
            media_id=_MEDIA_ID,
            project_id=_PROJECT_ID,
            target_resolution=TargetResolution.RES_2K,
            out_path=tmp_path / "x.png",
        )


@pytest.mark.asyncio
async def test_upsample_encoded_image_never_logged(tmp_path: Path) -> None:
    """The multi-MB base64 must never appear in any structlog event (mitigation)."""
    out = tmp_path / "x.png"
    c = _client(tmp_path, post_return={"encodedImage": _PNG_B64})

    with capture_logs() as logs:
        await c.upsample_image(
            media_id=_MEDIA_ID,
            project_id=_PROJECT_ID,
            target_resolution=TargetResolution.RES_2K,
            out_path=out,
        )

    for entry in logs:
        for value in entry.values():
            assert _PNG_B64 not in str(value), f"base64 leaked into log: {entry}"
    # The completion event reports size as an int, not the payload.
    completed = [e for e in logs if e.get("event") == "image.upscale_completed"]
    assert completed and completed[0]["bytes"] == len(_PNG)


@pytest.mark.asyncio
async def test_upsample_migrated_host_routes_to_migrated_upscale(
    tmp_path: Path, monkeypatch
) -> None:
    c = FlowApiClient(profile_dir=tmp_path / "prof")
    c.settings.flow_host = "flow.google.com"

    mock_page = MagicMock()
    c._checkout_page = AsyncMock(return_value=mock_page)  # type: ignore[method-assign]
    c._checkin_page = MagicMock()  # type: ignore[method-assign]

    out = tmp_path / "migrated_out.png"
    mock_upscale = AsyncMock(return_value=_PNG)
    monkeypatch.setattr(
        "gflow_cli.api.transports.migrated_upscale.upscale_image_migrated", mock_upscale
    )

    res = await c.upsample_image(
        media_id=_MEDIA_ID,
        project_id=_PROJECT_ID,
        target_resolution=TargetResolution.RES_2K,
        out_path=out,
    )

    assert Path(str(res)).read_bytes() == _PNG
    mock_upscale.assert_awaited_once_with(
        mock_page,
        project_id=_PROJECT_ID,
        media_id=_MEDIA_ID,
        target_resolution=TargetResolution.RES_2K,
    )
    c._checkin_page.assert_called_once_with(mock_page)  # type: ignore[attr-defined]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("resolution", "label", "floor", "charged", "next_action"),
    [
        (TargetResolution.RES_2K, "2K", 2000, "no", "retry"),
        (TargetResolution.RES_4K, "4K", 3000, "maybe", "reconcile"),
        (TargetResolution.RES_8K, "8K", 6000, "maybe", "reconcile"),
    ],
)
async def test_upsample_migrated_menu_rejects_undersized_image_and_writes_nothing(
    tmp_path: Path,
    resolution: TargetResolution,
    label: str,
    floor: int,
    charged: str,
    next_action: str,
) -> None:
    c = FlowApiClient(profile_dir=tmp_path / "prof")
    c.settings.flow_host = "flow.google.com"

    undersized = png_bytes(floor - 1, floor // 2)
    body = sprcad_body(base64.b64encode(undersized).decode("ascii"))
    holder: list = []

    async def reply() -> None:
        await emit_response(holder[0], body, rpcid="SPrCad")

    page = fake_page([FakeItem(label, on_click=reply)])
    holder.append(page)
    c._checkout_page = AsyncMock(return_value=page)  # type: ignore[method-assign]
    c._checkin_page = MagicMock()  # type: ignore[method-assign]

    out = tmp_path / "out" / f"{_MEDIA_ID}_upscaled.png"
    with pytest.raises(WireFormatError) as exc_info:
        await c.upsample_image(
            media_id=_MEDIA_ID,
            project_id=_PROJECT_ID,
            target_resolution=resolution,
            out_path=out,
        )

    err = exc_info.value
    assert err.route == IMAGE_UPSCALE_WRONG_SIZE
    assert (err.charged, err.next_action) == (charged, next_action)
    assert not out.exists()
    assert not out.parent.exists()
    c._checkin_page.assert_called_once_with(page)  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_upsample_fallback_when_mint_raises_flow_host_migrated(
    tmp_path: Path, monkeypatch
) -> None:
    from gflow_cli.errors import FlowHostMigratedError

    c = FlowApiClient(profile_dir=tmp_path / "prof")
    c._mint_recaptcha_token = AsyncMock(side_effect=FlowHostMigratedError("host migrated"))  # type: ignore[method-assign]

    mock_page = MagicMock()
    c._checkout_page = AsyncMock(return_value=mock_page)  # type: ignore[method-assign]
    c._checkin_page = MagicMock()  # type: ignore[method-assign]

    out = tmp_path / "fallback_out.png"
    mock_upscale = AsyncMock(return_value=_PNG)
    monkeypatch.setattr(
        "gflow_cli.api.transports.migrated_upscale.upscale_image_migrated", mock_upscale
    )

    res = await c.upsample_image(
        media_id=_MEDIA_ID,
        project_id=_PROJECT_ID,
        target_resolution=TargetResolution.RES_2K,
        out_path=out,
    )

    assert Path(str(res)).read_bytes() == _PNG
    mock_upscale.assert_awaited_once_with(
        mock_page,
        project_id=_PROJECT_ID,
        media_id=_MEDIA_ID,
        target_resolution=TargetResolution.RES_2K,
    )
    c._checkin_page.assert_called_once_with(mock_page)  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_upsample_video_happy_path(tmp_path: Path, monkeypatch) -> None:
    c = FlowApiClient(profile_dir=tmp_path / "prof")

    mock_page = MagicMock()
    c._checkout_page = AsyncMock(return_value=mock_page)  # type: ignore[method-assign]
    c._checkin_page = MagicMock()  # type: ignore[method-assign]

    dummy_mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32
    mock_upscale = AsyncMock(return_value=dummy_mp4)
    monkeypatch.setattr(
        "gflow_cli.api.transports.migrated_video_upscale.upscale_video_migrated", mock_upscale
    )

    out = tmp_path / "video.mp4"
    res = await c.upsample_video(
        media_id=_MEDIA_ID,
        project_id=_PROJECT_ID,
        scale="1080p",
        out_path=out,
    )

    assert Path(str(res)).read_bytes() == dummy_mp4
    mock_upscale.assert_awaited_once_with(
        mock_page,
        project_id=_PROJECT_ID,
        media_id=_MEDIA_ID,
        scale="1080p",
        on_scale=ANY,
        default_scales=None,
    )
    c._checkin_page.assert_called_once_with(mock_page)  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_upsample_video_storage_uri(tmp_path: Path, monkeypatch) -> None:
    c = FlowApiClient(profile_dir=tmp_path / "prof")
    c.settings.storage_uri = "gs://my-bucket/prefix"

    mock_page = MagicMock()
    c._checkout_page = AsyncMock(return_value=mock_page)  # type: ignore[method-assign]
    c._checkin_page = MagicMock()  # type: ignore[method-assign]

    local_target = tmp_path / "cloud_dest" / "video.mp4"
    monkeypatch.setattr(
        "gflow_cli.api._flow_session.storage_path",
        lambda uri, out_dir, key: local_target,
    )

    dummy_mp4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32
    mock_upscale = AsyncMock(return_value=dummy_mp4)
    monkeypatch.setattr(
        "gflow_cli.api.transports.migrated_video_upscale.upscale_video_migrated", mock_upscale
    )

    out = tmp_path / "video.mp4"
    res = await c.upsample_video(
        media_id=_MEDIA_ID,
        project_id=_PROJECT_ID,
        scale="1080p",
        out_path=out,
    )

    assert res == local_target
    assert local_target.read_bytes() == dummy_mp4
    c._checkin_page.assert_called_once_with(mock_page)  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_upsample_video_refused_under_labs_google_kill_switch(
    tmp_path: Path, monkeypatch
) -> None:
    """Video upscale exists only on flow.google.com; GFLOW_CLI_FLOW_HOST=labs.google
    switches that host off, so the request fails with exit 36 before any page is used."""
    from gflow_cli.errors import FlowHostMigratedError

    c = FlowApiClient(profile_dir=tmp_path / "prof")
    c.settings.flow_host = "labs.google"
    c._checkout_page = AsyncMock()  # type: ignore[method-assign]
    mock_upscale = AsyncMock()
    monkeypatch.setattr(
        "gflow_cli.api.transports.migrated_video_upscale.upscale_video_migrated", mock_upscale
    )

    with pytest.raises(FlowHostMigratedError, match="labs.google"):
        await c.upsample_video(
            media_id=_MEDIA_ID,
            project_id=_PROJECT_ID,
            scale="1080p",
            out_path=tmp_path / "video.mp4",
        )

    mock_upscale.assert_not_awaited()
    c._checkout_page.assert_not_awaited()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_page_served_labs_keeps_the_headed_launch_under_auto(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1592 plans image upscale direct (launched headless); the labs path was never measured
    headless, so a page Flow served on labs.google relaunches headed before minting."""
    from gflow_cli.api.submit_policy import BrowserVisibility
    from gflow_cli.config import reset_settings

    monkeypatch.delenv("GFLOW_CLI_BROWSER_VISIBILITY", raising=False)
    reset_settings()
    c = _client(tmp_path, post_return={"encodedImage": _PNG_B64})
    c.visibility = BrowserVisibility.HEADLESS
    events: list[str] = []

    async def relaunch(visibility: BrowserVisibility, **_: object) -> None:
        events.append(f"relaunch:{visibility.value}")
        c.visibility = visibility

    async def mint(_action: str) -> str:
        events.append("mint")
        return "tok-abc"

    c.relaunch = relaunch  # type: ignore[method-assign]
    c._mint_recaptcha_token = mint  # type: ignore[method-assign]
    monkeypatch.setattr(c, "served_route", lambda **_: "labs")

    try:
        await c.upsample_image(
            media_id=_MEDIA_ID,
            project_id=_PROJECT_ID,
            target_resolution=TargetResolution.RES_2K,
            out_path=tmp_path / "out" / "x.png",
        )
    finally:
        reset_settings()

    assert events == ["relaunch:headed", "mint"]
