"""Unit tests for migrated_upscale (flow.google.com)."""

from __future__ import annotations

import base64
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from playwright.async_api import Error as PlaywrightError

from gflow_cli.api.image_upscale import TargetResolution
from gflow_cli.api.transports.migrated_upscale import (
    IMAGE_UPSCALE_WRONG_SIZE,
    menu_token_pattern,
    upscale_image_migrated,
)
from gflow_cli.errors import (
    TransportTimeoutError,
    UiSelectorDriftError,
    UpscaleUnavailableError,
    WafRejectionError,
    WireFormatError,
)
from tests.api._upscale_fakes import (
    BATCHEXECUTE_URL,
    FakeItem,
    emit_response,
    fake_page,
    png_bytes,
)
from tests.api._upscale_fakes import sprcad_body as _make_sprcad_body

_PROJECT_ID = "00000000-0000-4000-8000-000000000001"
_MEDIA_ID = "00000000-0000-4000-8000-000000000002"
_PROJECT = f"https://flow.google.com/project/{_PROJECT_ID}"
_EDITOR = f"{_PROJECT}/edit/{_MEDIA_ID}"
_PNG_BYTES = png_bytes(2048, 2048)
_PNG_B64 = base64.b64encode(_PNG_BYTES).decode("ascii")


def _make_sprcad_error_body() -> str:
    status = [7, None, [["type.googleapis.com/google.rpc.ErrorInfo", ["FAILED"]]]]
    row = json.dumps([["wrb.fr", "SPrCad", None, None, None, status]])
    return ")]}'\n\n1234\n" + row


async def _run(page, resolution=TargetResolution.RES_2K, timeout_s=5.0) -> bytes:
    return await upscale_image_migrated(
        page,
        project_id=_PROJECT_ID,
        media_id=_MEDIA_ID,
        target_resolution=resolution,
        timeout_s=timeout_s,
    )


def _replying_item(text: str, body: str, rpcid: str = "SPrCad") -> tuple[FakeItem, list]:
    holder: list = []

    async def reply() -> None:
        await emit_response(holder[0], body, rpcid=rpcid)

    return FakeItem(text, on_click=reply), holder


@pytest.mark.parametrize(
    ("token", "text", "matches"),
    [
        ("2K", "2K", True),
        ("2K", "2K (Aprimorada)", True),
        ("2K", "Upscaled 2k", True),
        ("2K", "12K", False),
        ("2K", "2KB", False),
        ("1K", "1K Tamanho original", True),
        ("1080p", "1080p Full HD", True),
        ("080p", "1080p", False),
        ("720p", "1080p", False),
        ("270p", "GIF animado 270p", True),
    ],
)
def test_menu_token_pattern_matches_whole_token(token: str, text: str, matches: bool) -> None:
    assert bool(menu_token_pattern(token).search(text)) is matches


async def test_editor_can_upscale_an_image_absent_from_the_grid() -> None:
    item, holder = _replying_item("2K", _make_sprcad_body(_PNG_B64))
    page = fake_page([item], tile=False)
    holder.append(page)
    page.url = _EDITOR + "?view=detail#image"

    assert await _run(page) == _PNG_BYTES
    assert [c.args[0] for c in page.goto.await_args_list] == [_EDITOR]
    page.reload.assert_not_awaited()


@pytest.mark.parametrize("failure", ["redirect", "navigation", "missing_button", "wrong_media"])
async def test_only_pre_submit_editor_failures_use_the_grid(failure: str) -> None:
    item, holder = _replying_item("2K", _make_sprcad_body(_PNG_B64))
    page = fake_page([item])
    holder.append(page)

    async def navigate(url: str, **_: object) -> None:
        page.url = url
        if url == _EDITOR:
            if failure == "navigation":
                raise PlaywrightError("navigation interrupted")
            if failure == "redirect":
                page.url = _PROJECT
            if failure == "missing_button":
                page.locator.side_effect = fake_page([], download=False).locator.side_effect
        else:
            page.locator.side_effect = fake_page([item]).locator.side_effect

    async def settling(_ms: int) -> None:
        if failure == "wrong_media" and page.url == _EDITOR:
            page.url += "0"

    page.goto.side_effect = navigate
    page.wait_for_timeout.side_effect = settling
    assert await _run(page) == _PNG_BYTES
    assert [c.args[0] for c in page.goto.await_args_list] == [_EDITOR, _PROJECT]


async def test_editor_disabled_item_does_not_retry_on_the_grid() -> None:
    item = FakeItem("8K", disabled=True)
    page = fake_page([item], tile=False)
    page.url = _EDITOR
    with pytest.raises(UpscaleUnavailableError):
        await _run(page, TargetResolution.RES_8K)
    assert not item.clicked
    page.goto.assert_awaited_once()


async def test_editor_does_not_fall_back_after_the_export_click() -> None:
    item = FakeItem("4K")
    page = fake_page([item], tile=False)
    page.url = _EDITOR
    with pytest.raises(TransportTimeoutError):
        await _run(page, TargetResolution.RES_4K, timeout_s=0)
    assert item.clicked
    page.goto.assert_awaited_once()


async def test_migrated_upscale_2k_happy_path() -> None:
    item_2k, holder = _replying_item("2K", _make_sprcad_body(_PNG_B64))
    page = fake_page([FakeItem("1K"), item_2k, FakeItem("4K", disabled=True)])
    holder.append(page)

    assert await _run(page) == _PNG_BYTES
    assert item_2k.clicked


async def test_migrated_upscale_picks_token_from_pt_labels_in_any_order() -> None:
    """pt labels and a reordered menu still select the 2K item, never 12K or 1K."""
    item_2k, holder = _replying_item("2K (Aprimorada)", _make_sprcad_body(_PNG_B64))
    decoys = [FakeItem("4K (Aprimorada)", disabled=True), FakeItem("12K"), FakeItem("1K")]
    page = fake_page([decoys[0], decoys[1], item_2k, decoys[2]])
    holder.append(page)

    assert await _run(page) == _PNG_BYTES
    assert item_2k.clicked
    assert not any(d.clicked for d in decoys)


async def test_migrated_upscale_4k_disabled_raises_unavailable() -> None:
    page = fake_page([FakeItem("1K"), FakeItem("2K"), FakeItem("4K", disabled=True)])

    with pytest.raises(UpscaleUnavailableError, match="4K upscale requires a Flow Ultra"):
        await _run(page, TargetResolution.RES_4K)


async def test_migrated_upscale_8k_disabled_raises_unavailable() -> None:
    page = fake_page([FakeItem("2K"), FakeItem("4K"), FakeItem("8K", disabled=True)])

    with pytest.raises(UpscaleUnavailableError, match="8K upscale requires a Flow Ultra"):
        await _run(page, TargetResolution.RES_8K)


async def test_migrated_upscale_scale_flow_does_not_list_is_unavailable() -> None:
    page = fake_page([FakeItem("1K"), FakeItem("2K"), FakeItem("14K")])

    with pytest.raises(UpscaleUnavailableError, match="Flow does not offer 4K") as exc_info:
        await _run(page, TargetResolution.RES_4K)
    assert "lists 1K, 2K, 14K" in exc_info.value.detail
    assert "gflow can export: 2K." in exc_info.value.remediation_hint


async def test_migrated_upscale_menu_without_any_scale_token_raises_drift() -> None:
    page = fake_page([FakeItem("Original size"), FakeItem("Enhanced")])

    with pytest.raises(UiSelectorDriftError, match="menu item for 4K was not found"):
        await _run(page, TargetResolution.RES_4K)


async def test_migrated_upscale_menu_never_opens_raises_drift() -> None:
    page = fake_page([])

    with pytest.raises(UiSelectorDriftError, match="download menu did not open") as exc_info:
        await _run(page)
    assert exc_info.value.charged == "no"  # #1320: before the billed menu click


async def test_migrated_upscale_missing_tile_raises_drift() -> None:
    page = fake_page([FakeItem("2K")], tile=False)

    with pytest.raises(UiSelectorDriftError, match="image tile for media_id") as exc_info:
        await _run(page)
    # A wrong id/project is likelier than a frontend change; the class default blames Google.
    assert "--project" in exc_info.value.remediation_hint
    # #1067: the 30 s wait spans three grid loads, not one.
    assert page.reload.await_count == 2


async def test_migrated_upscale_missing_download_button_raises_drift() -> None:
    page = fake_page([FakeItem("2K")], download=False)

    with pytest.raises(UiSelectorDriftError, match="download button not found"):
        await _run(page)


async def test_migrated_upscale_timeout_raises_transport_timeout() -> None:
    page = fake_page([FakeItem("2K")])

    with pytest.raises(TransportTimeoutError, match="Timed out after 0.01s"):
        await _run(page, timeout_s=0.01)


async def test_migrated_upscale_rpc_error_raises_wireformat() -> None:
    item_2k, holder = _replying_item("2K", _make_sprcad_error_body())
    page = fake_page([item_2k])
    holder.append(page)

    with pytest.raises(WireFormatError, match="SPrCad RPC refused") as exc_info:
        await _run(page)
    err = exc_info.value
    assert (err.charged, err.next_action) == ("no", "retry")  # 2K spends no credits
    assert "spends no credits" in err.remediation_hint


@pytest.mark.parametrize(
    ("resolution", "label", "charged", "next_action"),
    [
        (TargetResolution.RES_2K, "2K", "no", "wait"),
        (TargetResolution.RES_4K, "4K", "maybe", "reconcile"),
        (TargetResolution.RES_8K, "8K", "maybe", "reconcile"),
    ],
)
# The menu click sends SPrCad or, since 2026-12-12, LcEY2c (#559).
@pytest.mark.parametrize("rpcid", ["SPrCad", "LcEY2c"])
async def test_migrated_upscale_unusual_activity_raises_waf_rejection(
    rpcid: str, resolution: TargetResolution, label: str, charged: str, next_action: str
) -> None:
    reasons = ["PUBLIC_ERROR_UNUSUAL_ACTIVITY"]
    status = [7, None, [["type.googleapis.com/google.rpc.ErrorInfo", reasons]]]
    body = ")]}'\n\n1234\n" + json.dumps([["wrb.fr", rpcid, None, None, None, status]])
    item, holder = _replying_item(label, body, rpcid)
    page = fake_page([item])
    holder.append(page)

    with pytest.raises(WafRejectionError, match="PUBLIC_ERROR_UNUSUAL_ACTIVITY") as exc_info:
        await _run(page, resolution=resolution)
    err = exc_info.value
    assert err.route == f"batchexecute:{rpcid}"
    assert (err.charged, err.next_action) == (charged, next_action)


async def test_migrated_upscale_lcey2c_record_leaves_the_image_to_the_blob() -> None:
    """A successful ``LcEY2c`` reply is a media record, not the image."""
    record = json.dumps([["342fc037", "9936110a"]])
    body = ")]}'\n\n99\n" + json.dumps([["wrb.fr", "LcEY2c", record]])
    item, holder = _replying_item("2K", body, "LcEY2c")
    page = fake_page([item], captured_b64=_PNG_B64)
    holder.append(page)

    assert await _run(page) == _PNG_BYTES


async def test_migrated_upscale_non_image_payload_raises_wireformat() -> None:
    """A JPEG needs FF D8 FF, not just FF D8."""
    bogus = base64.b64encode(b"\xff\xd8\x00not-a-jpeg").decode("ascii")
    item_2k, holder = _replying_item("2K", _make_sprcad_body(bogus))
    page = fake_page([item_2k])
    holder.append(page)

    with pytest.raises(WireFormatError, match="not a valid PNG/JPEG"):
        await _run(page)


def _lost_reply_item() -> tuple[FakeItem, list]:
    """A 2K item whose SPrCad reply body Chrome no longer has (#1027)."""
    holder: list = []

    async def lost() -> None:
        res = MagicMock()
        res.url = f"{BATCHEXECUTE_URL}?rpcids=SPrCad"
        res.text = AsyncMock(
            side_effect=RuntimeError(
                "Response.text: Protocol error (Network.getResponseBody): "
                "No data found for resource with given identifier"
            )
        )
        for handler in list(holder[0].response_handlers):
            await handler(res)

    return FakeItem("2K", on_click=lost), holder


async def test_migrated_upscale_unreadable_reply_still_returns_the_image() -> None:
    """#1027: Chrome lost the SPrCad body; the image the page received is still returned."""
    item, holder = _lost_reply_item()
    page = fake_page([item], captured_b64=_PNG_B64)
    holder.append(page)

    assert await _run(page) == _PNG_BYTES


async def test_migrated_upscale_unreadable_reply_and_no_capture_times_out() -> None:
    item, holder = _lost_reply_item()
    page = fake_page([item])
    holder.append(page)

    with pytest.raises(TransportTimeoutError, match="Timed out after 0.2s"):
        await _run(page, timeout_s=0.2)


async def test_migrated_upscale_readable_refusal_wins_over_a_captured_blob() -> None:
    item_2k, holder = _replying_item("2K", _make_sprcad_error_body())
    page = fake_page([item_2k], captured_b64=_PNG_B64)
    holder.append(page)

    with pytest.raises(WireFormatError, match="SPrCad RPC refused"):
        await _run(page)


async def test_migrated_upscale_closes_the_promo_over_the_menu() -> None:
    """The image menu gets the same promo handler as the video menu, kept for the page (#1641)."""
    from gflow_cli.api.transports._mc_common import PROMO_DIALOG_CLOSE

    page = fake_page([FakeItem("2K")])

    with pytest.raises(TransportTimeoutError):
        await _run(page, timeout_s=0.01)

    page.locator.assert_any_call(PROMO_DIALOG_CLOSE)
    page.add_locator_handler.assert_awaited_once()
    page.remove_locator_handler.assert_not_awaited()  # #1641: kept for the page's life


# --- a timeout or wrong bytes after the click, per scale (#1571) ----------------------


@pytest.mark.parametrize(
    ("resolution", "label", "charged", "next_action"),
    [
        (TargetResolution.RES_2K, "2K", "no", "retry"),
        (TargetResolution.RES_4K, "4K", "maybe", "reconcile"),
        (TargetResolution.RES_8K, "8K", "maybe", "reconcile"),
    ],
)
async def test_image_upscale_timeout_outcome_follows_the_scale(
    resolution: TargetResolution, label: str, charged: str, next_action: str
) -> None:
    page = fake_page([FakeItem(label)])

    with pytest.raises(TransportTimeoutError) as exc_info:
        await _run(page, resolution=resolution, timeout_s=0.01)
    err = exc_info.value
    assert (err.charged, err.resolved_next_action()) == (charged, next_action)
    from gflow_cli.errors import is_retryable

    assert is_retryable(err) is (next_action == "retry")


async def test_image_upscale_wrong_bytes_at_2k_is_a_free_retry() -> None:
    bogus = base64.b64encode(b"\xff\xd8\x00not-a-jpeg").decode("ascii")
    item_2k, holder = _replying_item("2K", _make_sprcad_body(bogus))
    page = fake_page([item_2k])
    holder.append(page)

    with pytest.raises(WireFormatError) as exc_info:
        await _run(page)
    assert (exc_info.value.charged, exc_info.value.resolved_next_action()) == ("no", "retry")


async def test_an_unresponsive_image_download_button_is_drift_not_an_unexpected_error() -> None:
    """#1868, the shared helper: the detail view's download button will not take the click."""
    page = fake_page([FakeItem("2K")], download_clickable=False)

    with pytest.raises(UiSelectorDriftError, match="download button .* did not respond") as exc:
        await _run(page)
    assert exc.value.charged == "no"


# --- the minimum long edge per scale on the download menu route (#2130) -------------


@pytest.mark.parametrize(
    ("resolution", "label", "floor", "charged", "next_action"),
    [
        (TargetResolution.RES_2K, "2K", 2000, "no", "retry"),
        (TargetResolution.RES_4K, "4K", 3000, "maybe", "reconcile"),
        (TargetResolution.RES_8K, "8K", 6000, "maybe", "reconcile"),
    ],
)
async def test_migrated_upscale_rejects_an_image_below_the_scale_floor(
    resolution: TargetResolution,
    label: str,
    floor: int,
    charged: str,
    next_action: str,
) -> None:
    undersized = png_bytes(floor - 1, floor // 2)
    b64 = base64.b64encode(undersized).decode("ascii")
    item, holder = _replying_item(label, _make_sprcad_body(b64))
    page = fake_page([item])
    holder.append(page)

    with pytest.raises(WireFormatError) as exc_info:
        await _run(page, resolution=resolution)

    err = exc_info.value
    assert err.route == IMAGE_UPSCALE_WRONG_SIZE
    assert (err.charged, err.next_action) == (charged, next_action)
    assert err.detail.startswith("Flow returned a ")
    assert f"for a {label} upscale" in err.detail


@pytest.mark.parametrize(
    ("resolution", "label", "floor"),
    [
        (TargetResolution.RES_2K, "2K", 2000),
        (TargetResolution.RES_4K, "4K", 3000),
        (TargetResolution.RES_8K, "8K", 6000),
    ],
)
async def test_migrated_upscale_accepts_an_image_at_the_scale_floor(
    resolution: TargetResolution, label: str, floor: int
) -> None:
    sized = png_bytes(floor, floor // 2)
    b64 = base64.b64encode(sized).decode("ascii")
    item, holder = _replying_item(label, _make_sprcad_body(b64))
    page = fake_page([item])
    holder.append(page)

    assert await _run(page, resolution=resolution) == sized


async def test_migrated_upscale_rejects_an_unreadable_image_as_wrong_size() -> None:
    """An image whose dimensions cannot be read is refused like the direct route does."""
    unreadable = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    b64 = base64.b64encode(unreadable).decode("ascii")
    item, holder = _replying_item("2K", _make_sprcad_body(b64))
    page = fake_page([item])
    holder.append(page)

    with pytest.raises(WireFormatError) as exc_info:
        await _run(page)

    assert exc_info.value.route == IMAGE_UPSCALE_WRONG_SIZE
    assert "unreadable" in exc_info.value.detail
