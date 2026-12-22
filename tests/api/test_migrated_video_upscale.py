"""Unit tests for migrated_video_upscale (flow.google.com)."""

from __future__ import annotations

import base64
import json
import struct
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from gflow_cli.api.transports.migrated_video_upscale import (
    mp4_track_dimensions,
    upscale_video_migrated,
)
from gflow_cli.errors import (
    CreditCapExceededError,
    TransportTimeoutError,
    UiSelectorDriftError,
    UpscaleUnavailableError,
    WafRejectionError,
    WireFormatError,
    exit_code_for,
)
from tests.api._upscale_fakes import FakeItem, emit_response, fake_page

_PROJECT_ID = "00000000-0000-4000-8000-000000000001"
_MEDIA_ID = "00000000-0000-4000-8000-000000000002"


@pytest.fixture(autouse=True)
def _fast_capture_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shorten the 1 s blob-capture poll interval on in-memory fake pages."""
    import gflow_cli.api.transports.migrated_video_upscale as mvu

    monkeypatch.setattr(mvu, "_CAPTURE_POLL_INTERVAL_S", 0.005)


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def _tkhd(width: int, height: int, *, version: int = 0) -> bytes:
    times = b"\x00" * (20 if version == 0 else 32)  # ctime, mtime, track_id, rsv, duration
    middle = b"\x00" * (8 + 2 + 2 + 2 + 2 + 36)  # rsv, layer, alt group, volume, rsv, matrix
    tail = struct.pack(">II", width << 16, height << 16)  # 16.16 fixed point
    return _box(b"tkhd", bytes([version, 0, 0, 7]) + times + middle + tail)


def _mp4(*tracks: tuple[int, int], version: int = 0) -> bytes:
    ftyp = _box(b"ftyp", b"mp42\x00\x00\x00\x00mp42isom")
    traks = b"".join(_box(b"trak", _tkhd(w, h, version=version)) for w, h in tracks)
    return ftyp + _box(b"moov", _box(b"mvhd", b"\x00" * 100) + traks) + _box(b"mdat", b"\x00" * 64)


_MP4_1080 = _mp4((1920, 1080), (0, 0))  # video + audio track
_GIF = b"GIF89a" + b"\x00" * 32


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _video_menu(**disabled: bool) -> list[FakeItem]:
    """The measured en order: 270p, 720p, 1080p, 4K (disabled)."""
    return [
        FakeItem("270p", disabled=disabled.get("270p", False)),
        FakeItem("720p", disabled=disabled.get("720p", False)),
        FakeItem("1080p", disabled=disabled.get("1080p", False)),
        FakeItem("4K", disabled=True),
    ]


async def _run(page, scale: str = "1080p", timeout_s: float = 5.0) -> bytes:
    return await upscale_video_migrated(
        page, project_id=_PROJECT_ID, media_id=_MEDIA_ID, scale=scale, timeout_s=timeout_s
    )


# --- tkhd helper ---------------------------------------------------------------


def test_mp4_track_dimensions_reads_the_video_track() -> None:
    assert mp4_track_dimensions(_MP4_1080) == (1920, 1080)


def test_mp4_track_dimensions_handles_tkhd_version_1() -> None:
    assert mp4_track_dimensions(_mp4((1080, 1920), version=1)) == (1080, 1920)


def test_mp4_track_dimensions_none_without_moov() -> None:
    assert mp4_track_dimensions(_box(b"ftyp", b"mp42") + _box(b"mdat", b"\x00" * 8)) is None


def test_mp4_track_dimensions_tolerates_truncated_box() -> None:
    assert mp4_track_dimensions(_box(b"ftyp", b"mp42") + b"\x00\x00\x10\x00moov") is None


# --- transport -----------------------------------------------------------------


async def test_migrated_video_upscale_1080p_happy_path() -> None:
    menu = _video_menu()
    page = fake_page(menu, captured_b64=_b64(_MP4_1080))

    assert await _run(page) == _MP4_1080
    assert menu[2].clicked


async def test_migrated_video_upscale_accepts_portrait_1080p() -> None:
    portrait = _mp4((1080, 1920))
    page = fake_page(_video_menu(), captured_b64=_b64(portrait))

    assert await _run(page) == portrait


async def test_migrated_video_upscale_rejects_the_720p_original_for_1080p() -> None:
    page = fake_page(_video_menu(), captured_b64=_b64(_mp4((1280, 720))))

    with pytest.raises(WireFormatError, match="1280x720") as exc_info:
        await _run(page)
    assert "simpler prompt" not in exc_info.value.remediation_hint


async def test_migrated_video_upscale_rejects_mp4_without_track_dimensions() -> None:
    no_moov = _box(b"ftyp", b"mp42\x00\x00\x00\x00") + _box(b"mdat", b"\x00" * 64)
    page = fake_page(_video_menu(), captured_b64=_b64(no_moov))

    with pytest.raises(WireFormatError, match="track dimensions"):
        await _run(page)


async def test_migrated_video_upscale_720p_accepts_720p() -> None:
    clip = _mp4((1280, 720))
    page = fake_page(_video_menu(), captured_b64=_b64(clip))

    assert await _run(page, "720p") == clip


async def test_migrated_video_upscale_picks_token_from_pt_menu_in_any_order() -> None:
    """The contributor's pt capture: 720p, 1080p, 270p with translated words."""
    menu = [
        FakeItem("720p Tamanho original"),
        FakeItem("1080p (Aprimorada)"),
        FakeItem("270p GIF animado"),
        FakeItem("4K", disabled=True),
    ]
    page = fake_page(menu, captured_b64=_b64(_MP4_1080))

    assert await _run(page) == _MP4_1080
    assert [i.clicked for i in menu] == [False, True, False, False]


_FAST_MENU = ["270p Animated GIF", "720p Original size", "1080p Upscaled", "4K Upscaled"]
_LITE_MENU = ["270p Animated GIF", "720p Original size"]
_OMNI_360P_MENU = ["270p Animated GIF", "360p Original size", "720p Upscaled"]
_NO_1080P_PAID_4K = ["270p Animated GIF", "720p Original size", "4K Upscaled · 50 credits"]


@pytest.mark.parametrize(
    ("labels", "picked"),
    [
        (_FAST_MENU, "1080p"),
        (_LITE_MENU, "720p"),
        (_OMNI_360P_MENU, "720p"),
        (_NO_1080P_PAID_4K, "720p"),  # never the paid 4K item by default
        (["270p Animated GIF"], "270p"),
    ],
    ids=["1080p_listed", "lite", "omni_360p", "4k_not_chosen", "gif_only"],
)
async def test_default_scale_is_1080p_or_the_highest_listed_below_it(
    labels: list[str], picked: str
) -> None:
    """#1344: with no scale asked for, 1080p when Flow lists it, else the highest lower one."""
    clip = {"1080p": _MP4_1080, "720p": _mp4((1280, 720)), "270p": _GIF}[picked]
    menu = [FakeItem(label) for label in labels]
    page = fake_page(menu, captured_b64=_b64(clip))
    seen: list[str] = []

    data = await upscale_video_migrated(
        page,
        project_id=_PROJECT_ID,
        media_id=_MEDIA_ID,
        scale=None,
        timeout_s=5.0,
        on_scale=seen.append,
    )

    assert data == clip
    assert seen == [picked]
    assert [i.clicked for i in menu] == [i.text.startswith(picked) for i in menu]


async def test_default_scale_skips_a_disabled_1080p_item() -> None:
    """#1344: a listed but disabled 1080p is not offered; the default takes 720p."""
    clip = _mp4((1280, 720))
    menu = [FakeItem("270p"), FakeItem("720p"), FakeItem("1080p", disabled=True)]
    page = fake_page(menu, captured_b64=_b64(clip))
    seen: list[str] = []

    data = await upscale_video_migrated(
        page, project_id=_PROJECT_ID, media_id=_MEDIA_ID, scale=None, on_scale=seen.append
    )

    assert data == clip
    assert seen == ["720p"]
    assert [i.clicked for i in menu] == [False, True, False]


async def test_restricted_default_scales_pass_over_a_listed_1080p() -> None:
    """#1911: after two refused direct 1080p attempts the menu may pick 720p or 270p only."""
    clip = _mp4((1280, 720))
    menu = [FakeItem("270p"), FakeItem("720p"), FakeItem("1080p")]
    page = fake_page(menu, captured_b64=_b64(clip))
    seen: list[str] = []

    data = await upscale_video_migrated(
        page,
        project_id=_PROJECT_ID,
        media_id=_MEDIA_ID,
        scale=None,
        on_scale=seen.append,
        default_scales=("720p", "270p"),
    )

    assert data == clip
    assert seen == ["720p"]
    assert [i.clicked for i in menu] == [False, True, False]


async def test_restricted_default_scales_on_a_1080p_only_menu_exit_22() -> None:
    menu = [FakeItem("1080p")]
    page = fake_page(menu)

    with pytest.raises(UpscaleUnavailableError) as info:
        await upscale_video_migrated(
            page,
            project_id=_PROJECT_ID,
            media_id=_MEDIA_ID,
            scale=None,
            timeout_s=5.0,
            default_scales=("720p", "270p"),
        )

    assert "lists 1080p" in info.value.detail
    assert not any(i.clicked for i in menu)


async def test_default_scale_with_no_free_scale_listed_never_suggests_4k() -> None:
    """No free scale enabled: exit 22 naming the free scales; 4K needs an explicit request."""
    menu = [FakeItem("360p Original size"), FakeItem("4K Upscaled · 50 credits")]
    page = fake_page(menu)

    with pytest.raises(UpscaleUnavailableError) as info:
        await upscale_video_migrated(
            page, project_id=_PROJECT_ID, media_id=_MEDIA_ID, scale=None, timeout_s=5.0
        )

    assert "1080p, 720p, 270p" in info.value.detail
    assert "explicit" in info.value.remediation_hint
    assert not any(i.clicked for i in menu)


async def test_explicit_1080p_on_a_menu_without_it_still_exits_22() -> None:
    page = fake_page([FakeItem(label) for label in _LITE_MENU])

    with pytest.raises(UpscaleUnavailableError, match="does not offer 1080p"):
        await _run(page, "1080p")


async def test_migrated_video_upscale_270p_gif() -> None:
    page = fake_page(_video_menu(), captured_b64=_b64(_GIF))

    assert await _run(page, "270p") == _GIF


async def test_migrated_video_upscale_4k_happy_path() -> None:
    clip_4k = _mp4((3840, 2160), (0, 0))
    menu = [
        FakeItem("270p"),
        FakeItem("720p"),
        FakeItem("1080p"),
        FakeItem("4K Upscaled · 50 credits", disabled=False),
    ]
    page = fake_page(menu, captured_b64=_b64(clip_4k))

    assert await _run(page, "4k") == clip_4k
    assert menu[3].clicked


async def test_migrated_video_upscale_4k_disabled_raises_unavailable() -> None:
    page = fake_page(_video_menu())

    with pytest.raises(UpscaleUnavailableError, match="4k video option is not available"):
        await _run(page, "4k")


async def test_migrated_video_upscale_4k_zh_cn_credit_cap() -> None:
    clip_4k = _mp4((3840, 2160), (0, 0))
    zh_label = "4K已高清重塑 · 消耗 50 个点数"
    ok_page = fake_page([FakeItem(zh_label)], captured_b64=_b64(clip_4k))
    assert (
        await upscale_video_migrated(
            ok_page,
            project_id=_PROJECT_ID,
            media_id=_MEDIA_ID,
            scale="4k",
            max_credits=50,
        )
        == clip_4k
    )

    capped_item = FakeItem(zh_label)
    capped_page = fake_page([capped_item], captured_b64=_b64(clip_4k))
    with pytest.raises(CreditCapExceededError) as exc_info:
        await upscale_video_migrated(
            capped_page,
            project_id=_PROJECT_ID,
            media_id=_MEDIA_ID,
            scale="4k",
            max_credits=49,
        )
    assert exc_info.value.charged == "no"
    assert not capped_item.clicked


async def test_migrated_video_upscale_4k_rpc_refusal_uses_4k_hint() -> None:
    status = [7, None, [["type.googleapis.com/google.rpc.ErrorInfo", ["FAILED"]]]]
    body = ")]}'\n\n1234\n" + json.dumps([["wrb.fr", "p0UkFb", None, None, None, status]])
    holder: list = []

    async def refuse() -> None:
        await emit_response(holder[0], body, rpcid="p0UkFb")

    page = fake_page([FakeItem("4K Upscaled · 50 credits", on_click=refuse)])
    holder.append(page)

    with pytest.raises(WireFormatError, match="p0UkFb refused") as exc_info:
        await _run(page, "4k", timeout_s=30.0)
    assert "spends credits" in exc_info.value.remediation_hint
    assert "simpler prompt" not in exc_info.value.remediation_hint


async def test_migrated_video_upscale_invalid_scale() -> None:
    with pytest.raises(ValueError, match="Unsupported video upscale scale"):
        await _run(MagicMock(), "8k")


async def test_migrated_video_upscale_disabled_raises_unavailable() -> None:
    page = fake_page(_video_menu(**{"1080p": True}))

    with pytest.raises(UpscaleUnavailableError, match="1080p video option is not available"):
        await _run(page)


@pytest.mark.parametrize(
    ("labels", "offered"),
    [
        # Measured 2026-11-18 (#1338): a Veo 3.1 Lite clip and an Omni 1.2 Flash clip.
        (["270p Animated GIF", "720p Original size"], "270p, 720p"),
        (["270p Animated GIF", "360p Original size", "720p Upscaled"], "270p, 360p, 720p"),
        (["270p", "720p", "11080p"], "270p, 720p, 11080p"),
    ],
)
async def test_migrated_video_upscale_scale_flow_does_not_list_is_unavailable(
    labels: list[str], offered: str
) -> None:
    page = fake_page([FakeItem(label) for label in labels])

    with pytest.raises(UpscaleUnavailableError, match="Flow does not offer 1080p") as exc_info:
        await _run(page)
    assert f"lists {offered}" in exc_info.value.detail
    assert exc_info.value.route == "video_upscale"
    assert "gflow can export: 270p, 720p." in exc_info.value.remediation_hint


async def test_migrated_video_upscale_unlisted_scale_with_nothing_exportable() -> None:
    page = fake_page([FakeItem("360p Original size")])

    with pytest.raises(UpscaleUnavailableError, match="lists 360p") as exc_info:
        await _run(page)
    assert "none of the listed ones" in exc_info.value.remediation_hint


async def test_migrated_video_upscale_token_in_text_but_unmatched_raises_drift() -> None:
    # The token filter missed an item whose text carries it: the anchor failed, not Flow.
    items = [FakeItem("270p"), FakeItem("720p"), FakeItem("1080pUpscaled", inner_text="1080p")]
    page = fake_page(items)

    with pytest.raises(UiSelectorDriftError, match="menu item for 1080p was not found"):
        await _run(page)


async def test_migrated_video_upscale_menu_without_any_scale_token_raises_drift() -> None:
    page = fake_page([FakeItem("Animated GIF"), FakeItem("Original size")])

    with pytest.raises(UiSelectorDriftError, match="menu item for 1080p was not found") as exc_info:
        await _run(page)
    assert exc_info.value.charged == "no"  # #1320: before the billed menu click


async def test_migrated_video_upscale_missing_download_button_raises_drift() -> None:
    page = fake_page(_video_menu(), download=False)

    with pytest.raises(UiSelectorDriftError, match="download button not found"):
        await _run(page)


async def test_migrated_video_upscale_missing_tile_raises_drift() -> None:
    page = fake_page(_video_menu(), tile=False, download=False)

    with pytest.raises(UiSelectorDriftError, match="video tile for media_id") as exc_info:
        await _run(page)
    assert "--project" in exc_info.value.remediation_hint


async def test_migrated_video_upscale_rpc_refusal_fails_fast() -> None:
    status = [7, None, [["type.googleapis.com/google.rpc.ErrorInfo", ["FAILED"]]]]
    body = ")]}'\n\n1234\n" + json.dumps([["wrb.fr", "p0UkFb", None, None, None, status]])
    holder: list = []

    async def refuse() -> None:
        await emit_response(holder[0], body, rpcid="p0UkFb")

    page = fake_page([FakeItem("1080p", on_click=refuse)])
    holder.append(page)

    started = time.monotonic()
    with pytest.raises(WireFormatError, match="p0UkFb refused"):
        await _run(page, timeout_s=30.0)
    assert time.monotonic() - started < 5.0


async def test_migrated_video_upscale_unreadable_response_is_not_a_refusal() -> None:
    """#1014: Chrome evicts unrelated bodies (`as29s` polls) mid-export; that is not a failure."""
    holder: list = []

    async def broken() -> None:
        res = MagicMock()
        res.url = "https://flow.google.com/_/x/data/batchexecute?rpcids=as29s"
        res.text = AsyncMock(
            side_effect=RuntimeError(
                "Protocol error (Network.getResponseBody): No data found for resource"
            )
        )
        for handler in list(holder[0].response_handlers):
            await handler(res)

    page = fake_page([FakeItem("1080p", on_click=broken)], captured_b64=_b64(_MP4_1080))
    holder.append(page)

    assert await _run(page, timeout_s=30.0) == _MP4_1080


async def test_migrated_video_upscale_timeout_raises_transport_timeout() -> None:
    page = fake_page(_video_menu())

    with pytest.raises(TransportTimeoutError, match="Timed out waiting for 1080p") as exc:
        await _run(page, timeout_s=0.01)
    # The class default ("a single API call exceeded the 30 s deadline") is false here.
    assert "30 s" not in exc.value.remediation_hint
    assert "no credits" in exc.value.remediation_hint


def test_a_gif_export_gets_a_longer_budget_than_an_mp4() -> None:
    """Measured 2026-10-07: Flow renders the 270p GIF client-side — blob at 40 s once,
    a whole run 104 s once, and one run past the 120 s MP4 budget."""
    from gflow_cli.api.transports.migrated_video_upscale import export_timeout_s

    assert export_timeout_s("270p") >= 300.0
    assert export_timeout_s("720p") == 240.0
    assert export_timeout_s("1080p") == export_timeout_s("720p") < export_timeout_s("270p")


async def test_migrated_video_upscale_invalid_magic_bytes() -> None:
    page = fake_page(_video_menu(), captured_b64=_b64(b"not an mp4 file"))

    with pytest.raises(WireFormatError, match="not a valid MP4"):
        await _run(page)


async def test_migrated_video_upscale_invalid_magic_bytes_gif() -> None:
    page = fake_page(_video_menu(), captured_b64=_b64(b"not a gif file"))

    with pytest.raises(WireFormatError, match="not a valid GIF"):
        await _run(page, "270p")


async def test_migrated_video_upscale_undecodable_base64() -> None:
    page = fake_page(_video_menu(), captured_b64="bad-base64-length-!")

    with pytest.raises(WireFormatError, match="undecodable stream data"):
        await _run(page)


async def test_open_download_menu_retries_click_when_menu_delayed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gflow_cli.api.transports.migrated_video_upscale as mvu

    clicks = 0

    class _Btn:
        async def click(self, **_: object) -> None:
            nonlocal clicks
            clicks += 1

    async def _fake_wait_for_or_none(_page: object, sel: str, _timeout_ms: int) -> object | None:
        if "download" in sel:
            return _Btn()
        return object() if clicks >= 2 else None

    monkeypatch.setattr(mvu, "wait_for_or_none", _fake_wait_for_or_none)
    page = MagicMock()
    page.goto = AsyncMock()
    page.wait_for_timeout = AsyncMock()

    await mvu._open_download_menu(page, project_id=_PROJECT_ID, media_id=_MEDIA_ID)  # noqa: SLF001
    assert clicks == 2


async def test_open_download_menu_waits_for_a_slow_menu_instead_of_clicking_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A menu that opens 2.5 s after the click is waited for: a second click would close it."""
    import gflow_cli.api.transports.migrated_video_upscale as mvu

    clicks = 0

    class _Btn:
        async def click(self, **_: object) -> None:
            nonlocal clicks
            clicks += 1

    async def _fake_wait_for_or_none(_page: object, sel: str, timeout_ms: int) -> object | None:
        if "download" in sel:
            return _Btn()
        return object() if timeout_ms >= 2_500 else None  # the menu renders at 2.5 s

    monkeypatch.setattr(mvu, "wait_for_or_none", _fake_wait_for_or_none)
    page = fake_page([])
    page.wait_for_timeout = AsyncMock()

    await mvu._open_download_menu(page, project_id=_PROJECT_ID, media_id=_MEDIA_ID)  # noqa: SLF001
    assert clicks == 1


async def test_open_download_menu_returns_after_two_clicks_when_no_menu_opens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No menu after the repeated click: two clicks, no settle wait, and the listener is gone;
    the scale lookup that follows reports the missing menu (exit 23)."""
    import gflow_cli.api.transports.migrated_video_upscale as mvu

    clicks = 0

    class _Btn:
        async def click(self, **_: object) -> None:
            nonlocal clicks
            clicks += 1

    async def _fake_wait_for_or_none(_page: object, sel: str, _timeout_ms: int) -> object | None:
        return _Btn() if "download" in sel else None

    monkeypatch.setattr(mvu, "wait_for_or_none", _fake_wait_for_or_none)
    page = fake_page([])
    page.wait_for_timeout = AsyncMock()

    await mvu._open_download_menu(page, project_id=_PROJECT_ID, media_id=_MEDIA_ID)  # noqa: SLF001
    assert clicks == 2
    assert 500 not in [c.args[0] for c in page.wait_for_timeout.await_args_list]
    assert page.response_handlers == []


async def test_open_download_menu_goes_on_when_hydration_is_not_seen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No ``as29s`` reply: the hydration wait gives up after 3 s and the click still runs."""
    import gflow_cli.api.transports.migrated_video_upscale as mvu

    clicks = 0

    class _Btn:
        async def click(self, **_: object) -> None:
            nonlocal clicks
            clicks += 1

    async def _fake_wait_for_or_none(_page: object, _sel: str, _timeout_ms: int) -> object:
        return _Btn()

    monkeypatch.setattr(mvu, "wait_for_or_none", _fake_wait_for_or_none)
    page = fake_page([])
    page.wait_for_timeout = AsyncMock()

    await mvu._open_download_menu(page, project_id=_PROJECT_ID, media_id=_MEDIA_ID)  # noqa: SLF001
    waits = [c.args[0] for c in page.wait_for_timeout.await_args_list]
    assert waits == [200] * 15 + [500]
    assert clicks == 1


async def test_open_download_menu_waits_for_clip_hydration_and_menu_settle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gflow_cli.api.transports.migrated_video_upscale as mvu

    timeouts: list[int] = []

    class _Btn:
        async def click(self, **_: object) -> None:
            return None

    async def _fake_wait_for_or_none(_page: object, _sel: str, _timeout_ms: int) -> object:
        return _Btn()

    page = fake_page([])

    async def _fake_wait_for_timeout(ms: int) -> None:
        timeouts.append(ms)
        if ms == 200 and len(timeouts) == 1:
            await emit_response(page, ")]}'\n\n2\n[]", rpcid="as29s")

    page.wait_for_timeout = AsyncMock(side_effect=_fake_wait_for_timeout)
    monkeypatch.setattr(mvu, "wait_for_or_none", _fake_wait_for_or_none)

    await mvu._open_download_menu(page, project_id=_PROJECT_ID, media_id=_MEDIA_ID)  # noqa: SLF001
    assert timeouts == [200, 500]
    assert page.response_handlers == []


@pytest.mark.parametrize(
    ("rpcid", "scale", "label", "charged", "next_action"),
    [
        ("p0UkFb", "1080p", "1080p Upscaled", "no", "wait"),
        ("p0UkFb", "720p", "720p Upscaled", "no", "wait"),
        ("p0UkFb", "270p", "270p Animated GIF", "no", "wait"),
        ("p0UkFb", "4k", "4K Upscaled 50 credits", "maybe", "reconcile"),
        ("jwpduf", "1080p", "1080p Upscaled", "maybe", "reconcile"),
        ("as29s", "1080p", "1080p Upscaled", "no", "wait"),  # a stored render (#1570)
    ],
)
async def test_migrated_video_upscale_unusual_activity_raises_waf_rejection(
    rpcid: str, scale: str, label: str, charged: str, next_action: str
) -> None:
    status = [
        7,
        None,
        [["type.googleapis.com/google.rpc.ErrorInfo", ["PUBLIC_ERROR_UNUSUAL_ACTIVITY"]]],
    ]
    body = ")]}'\n\n1234\n" + json.dumps([["wrb.fr", rpcid, None, None, None, status]])
    holder: list[MagicMock] = []

    async def refuse() -> None:
        await emit_response(holder[0], body, rpcid=rpcid)

    page = fake_page([FakeItem(label, on_click=refuse)])
    holder.append(page)

    with pytest.raises(WafRejectionError, match="PUBLIC_ERROR_UNUSUAL_ACTIVITY") as exc_info:
        await _run(page, scale, timeout_s=30.0)
    err = exc_info.value
    assert err.route == f"batchexecute:{rpcid}"
    assert (err.charged, err.next_action) == (charged, next_action)
    assert "Re-run the export" not in err.remediation_hint


async def test_migrated_video_upscale_closes_the_promo_over_the_menu() -> None:
    """#1557's promo covered the download button, so the menu click timed out (#1563 e2e).

    The handler must be on the page while the menu is clicked and gone afterwards, even
    when the export fails: the page goes back to the pool.
    """
    from gflow_cli.api.transports._mc_common import PROMO_DIALOG_CLOSE

    page = fake_page(_video_menu(), captured_b64="bad-base64-length-!")

    with pytest.raises(WireFormatError):
        await _run(page)

    page.locator.assert_any_call(PROMO_DIALOG_CLOSE)
    page.add_locator_handler.assert_awaited_once()
    page.remove_locator_handler.assert_not_awaited()  # #1641: kept for the page's life


# --- a timeout or wrong bytes after the click, per scale (#1571) ----------------------


@pytest.mark.parametrize(
    ("scale", "label", "charged", "next_action", "cost"),
    [
        ("1080p", "1080p Upscaled", "no", "retry", "spends no credits"),
        ("720p", "720p Upscaled", "no", "retry", "spends no credits"),
        ("270p", "270p Animated GIF", "no", "retry", "spends no credits"),
        ("4k", "4K Upscaled 50 credits", "maybe", "reconcile", "spends credits"),
    ],
)
async def test_export_timeout_outcome_follows_the_scale(
    scale: str, label: str, charged: str, next_action: str, cost: str
) -> None:
    page = fake_page([FakeItem(label)])

    with pytest.raises(TransportTimeoutError) as exc_info:
        await _run(page, scale, timeout_s=0.01)
    err = exc_info.value
    assert (err.charged, err.resolved_next_action()) == (charged, next_action)
    from gflow_cli.errors import is_retryable

    assert is_retryable(err) is (next_action == "retry")
    assert cost in err.remediation_hint


@pytest.mark.parametrize(
    ("scale", "label", "data", "charged", "next_action"),
    [
        ("1080p", "1080p Upscaled", _mp4((1280, 720)), "no", "retry"),
        ("720p", "720p Upscaled", b"not an mp4 file", "no", "retry"),
        ("270p", "270p Animated GIF", b"not a gif file", "no", "retry"),
    ],
)
async def test_wrong_export_bytes_outcome_follows_the_scale(
    scale: str, label: str, data: bytes, charged: str, next_action: str
) -> None:
    page = fake_page([FakeItem(label)], captured_b64=_b64(data))

    with pytest.raises(WireFormatError) as exc_info:
        await _run(page, scale)
    err = exc_info.value
    assert (err.charged, err.resolved_next_action()) == (charged, next_action)
    assert "spends no credits" in err.remediation_hint


@pytest.mark.parametrize(
    ("scale", "label", "charged", "next_action"),
    [
        ("1080p", "1080p Upscaled", "no", "retry"),
        ("720p", "720p Upscaled", "no", "retry"),
        ("270p", "270p Animated GIF", "no", "retry"),
        ("4k", "4K Upscaled · 50 credits", "maybe", "reconcile"),
    ],
)
async def test_other_export_rpc_error_outcome_follows_the_scale(
    scale: str, label: str, charged: str, next_action: str
) -> None:
    """A ``p0UkFb`` error that is not the unusual-activity refusal follows the scale rule."""
    status = [7, None, [["type.googleapis.com/google.rpc.ErrorInfo", ["FAILED"]]]]
    body = ")]}'\n\n1234\n" + json.dumps([["wrb.fr", "p0UkFb", None, None, None, status]])
    holder: list[MagicMock] = []

    async def refuse() -> None:
        await emit_response(holder[0], body, rpcid="p0UkFb")

    page = fake_page([FakeItem(label, on_click=refuse)])
    holder.append(page)

    with pytest.raises(WireFormatError, match="p0UkFb refused") as exc_info:
        await _run(page, scale, timeout_s=30.0)
    err = exc_info.value
    assert (err.charged, err.resolved_next_action()) == (charged, next_action)


# --- a refusal on as29s, which serves an export Flow already rendered (#1570) -----------


def _as29s_error(reason: str) -> str:
    status = [7, None, [["type.googleapis.com/google.rpc.ErrorInfo", [reason]]]]
    return ")]}'\n\n1234\n" + json.dumps([["wrb.fr", "as29s", None, None, None, status]])


async def test_other_as29s_error_during_the_export_is_not_a_failure() -> None:
    """``as29s`` also answers the page's own polls; only the refusal reason ends the export."""
    holder: list[MagicMock] = []

    async def noise() -> None:
        await emit_response(holder[0], _as29s_error("PUBLIC_ERROR_OTHER"), rpcid="as29s")

    page = fake_page([FakeItem("1080p Upscaled", on_click=noise)], captured_b64=_b64(_MP4_1080))
    holder.append(page)

    assert await _run(page, timeout_s=30.0) == _MP4_1080


async def test_an_unresponsive_clip_download_button_is_drift_not_an_unexpected_error() -> None:
    """#1868: the clip editor shows its download button, but the click never lands (the
    clip has not loaded). A bounded click ends in exit 23 with nothing charged, not exit 1."""
    page = fake_page(_video_menu(), download_clickable=False)

    with pytest.raises(UiSelectorDriftError, match="did not respond") as exc_info:
        await _run(page)
    assert exit_code_for(exc_info.value) == 23
    assert (exc_info.value.charged, exc_info.value.next_action) == ("no", "retry")
    assert "no credits" in exc_info.value.remediation_hint


async def test_an_unresponsive_grid_tile_is_drift_not_an_unexpected_error() -> None:
    """#1868, the grid fallback: a listed tile that will not take the click."""
    page = fake_page(_video_menu(), download=False, tile_clickable=False)

    with pytest.raises(UiSelectorDriftError, match="tile .* did not respond") as exc_info:
        await _run(page)
    assert exc_info.value.charged == "no"


async def test_capture_poll_interval_honours_module_constant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    import gflow_cli.api.transports.migrated_video_upscale as mvu

    assert hasattr(mvu, "_CAPTURE_POLL_INTERVAL_S")
    monkeypatch.setattr(mvu, "_CAPTURE_POLL_INTERVAL_S", 0.002)
    sleep = AsyncMock()
    monkeypatch.setattr(mvu.asyncio, "sleep", sleep)
    page = fake_page(_video_menu(), captured_b64=_b64(_MP4_1080))
    failed: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    got = await mvu._await_capture(page, failed, "1080p", timeout_s=5.0)  # noqa: SLF001

    assert got == _b64(_MP4_1080)
    sleep.assert_awaited_once_with(0.002)
