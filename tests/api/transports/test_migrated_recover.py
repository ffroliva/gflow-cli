"""Recovering a stranded clip by media id (#865, #871).

The measured wire behaviour these tests stand in for lives in
``docs/superpowers/spikes/2026-09-17-stranded-clip-recovery.md``: the per-clip route
provokes ``as29s``, whose reply carries a signed ``flow-content.google`` URL, and the
bytes are checked against the size Flow reports for that clip.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from gflow_cli.api.transports import migrated_recover
from gflow_cli.api.transports.batchexecute import GenerationRecord
from gflow_cli.api.transports.migrated_recover import (
    MIGRATED_CLIP_URL,
    RecoveredClip,
    _verify,
    read_clip_record,
    recover_clip,
)
from gflow_cli.exceptions import WireFormatError

MEDIA_ID = "23620c34-f2ec-419f-8819-3e60ff5b5767"
WORKFLOW_ID = "d8e72026-e629-4259-8d2b-bed42386d7d1"
PROJECT_ID = "339f65ee-fec3-436e-bdd1-fa2acdbf4afd"
SIGNED = (
    f"https://flow-content.google/video/{WORKFLOW_ID}"
    "?Expires=1789700000&KeyName=labs-flow-prod-cdn-key&Signature=redacted"
)

MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 92  # 100 bytes, valid magic

#: The XSSI guard every batchexecute body starts with.
_XSSI = ")]}'\n\n"


@pytest.fixture(autouse=True)
def _no_listing_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fakes deliver every frame during `goto`, so no listing can still be on its way;
    the real-clock grace (#1352) would only slow each listing-less test down."""
    from gflow_cli.api.transports import migrated_recover

    monkeypatch.setattr(migrated_recover, "_LISTING_GRACE_S", 0.0)


def _as29s_frame(
    *,
    media_id: str = MEDIA_ID,
    url: str | None = SIGNED,
    size: int = len(MP4),
    rpcid: str = "as29s",
    marker: str | None = "CAE",
    status: int = 3,
    error: tuple[int, str] | None = None,
    workflow: str = WORKFLOW_ID,
) -> str:
    """One `batchexecute` envelope shaped like the status reply the app receives.

    Slots mirror `generation_record`: [0] workflow, [1] project, [2] media, a marker at [3]
    ('CAE', null since #948), status at [5][8][0] (Flow's error pair at [5][8][1], #1111),
    size at [5][13], url at [7][0][8].
    """
    details: list[Any] = [None] * 14
    details[8] = [status] if error is None else [status, list(error), [error[1]]]
    details[13] = size
    generation = [None] * 9
    generation[8] = url
    record = [workflow, PROJECT_ID, media_id, marker, None, details, None, [generation]]
    payload = json.dumps([["wrb.fr", rpcid, json.dumps(record)]])
    return _XSSI + str(len(payload)) + "\n" + payload


def _listing_frame(current: str, *, media_id: str = MEDIA_ID) -> str:
    """A `Zzl0ze` listing whose media entry (payload slot 1) names ``current`` at slot 3,
    item 4: the clip's current version (#1346)."""
    entry = [media_id, None, None, ["title", [1794044909, 0], None, None, current], PROJECT_ID]
    payload = json.dumps([["wrb.fr", "Zzl0ze", json.dumps([[], [entry]])]])
    return _XSSI + str(len(payload)) + "\n" + payload


class _Response:
    def __init__(self, url: str, body: bytes, status: int = 200) -> None:
        self.url = url
        self.status = status
        self._body = body

    async def body(self) -> bytes:
        return self._body


class _Frame:
    def __init__(self, text: str) -> None:
        self.url = "https://flow.google.com/_/FlowUi/data/batchexecute?rpcids=as29s"
        self._text = text

    async def text(self) -> str:
        return self._text


class _Other:
    """A non-`batchexecute` response — the listener must ignore it outright."""

    def __init__(self, url: str) -> None:
        self.url = url

    async def text(self) -> str:  # pragma: no cover - must never be called
        raise AssertionError("non-batchexecute traffic was read")


class _Unreadable:
    """A `batchexecute` response whose body cannot be read."""

    url = "https://flow.google.com/_/FlowUi/data/batchexecute?rpcids=as29s"

    async def text(self) -> str:
        raise RuntimeError("body aborted")


class _RequestApi:
    def __init__(self, page: FakePage) -> None:
        self._page = page

    async def get(self, url: str, **_: Any) -> _Response:
        self._page.fetched.append(url)
        return _Response(url, self._page.body, self._page.http_status)


class FakePage:
    """Replays scripted `batchexecute` frames once the clip route is opened."""

    def __init__(
        self,
        *,
        frames: list[str] | None = None,
        body: bytes = MP4,
        http_status: int = 200,
    ) -> None:
        self.frames = frames if frames is not None else [_as29s_frame()]
        self.body = body
        self.http_status = http_status
        self.gotos: list[str] = []
        self.fetched: list[str] = []
        self._handlers: list[Any] = []
        self.request = _RequestApi(self)

    def on(self, event: str, handler: Any) -> None:
        if event == "response":
            self._handlers.append(handler)

    def remove_listener(self, event: str, handler: Any) -> None:
        if event == "response" and handler in self._handlers:
            self._handlers.remove(handler)

    async def goto(self, url: str, **_: Any) -> None:
        self.gotos.append(url)
        for text in self.frames:
            for handler in list(self._handlers):
                await handler(_Frame(text))

    async def wait_for_timeout(self, _ms: float) -> None:
        await asyncio.sleep(0)


async def _read_record(page: FakePage, **kw: Any) -> GenerationRecord | None:
    kw.setdefault("wait_s", 1.0)
    return await read_clip_record(
        page,  # pyright: ignore[reportArgumentType] - structural fake
        project_id=PROJECT_ID,
        media_id=MEDIA_ID,
        **kw,
    )


class TestReadClipRecord:
    """#897: the download's own `as29s` oracle, answered without fetching any bytes."""

    @pytest.mark.asyncio
    async def test_a_running_clip_is_returned_as_running_not_as_no_url_897(self) -> None:
        """The download filter dropped URL-less records, so a running clip read as absent."""
        page = FakePage(frames=[_as29s_frame(status=2, url=None)])

        record = await _read_record(page)

        assert record is not None and record.is_running
        assert record.workflow_id == WORKFLOW_ID
        assert page.fetched == []

    @pytest.mark.asyncio
    async def test_a_failed_clip_carries_flows_failure_message_897(self) -> None:
        page = FakePage(
            frames=[_as29s_frame(status=4, url=None, error=(13, "Generation job failed"))]
        )

        record = await _read_record(page)

        assert record is not None and record.is_failed
        assert record.failure_message == (
            "Flow failed the generation (code 13): Generation job failed"
        )
        assert page.fetched == []

    @pytest.mark.asyncio
    async def test_a_done_clip_is_reported_without_downloading_it_897(self) -> None:
        page = FakePage()

        record = await _read_record(page)

        assert record is not None and record.is_done
        assert record.size_bytes == len(MP4)
        assert page.fetched == [], "the check must not GET the signed URL"
        assert page.gotos == [MIGRATED_CLIP_URL.format(project_id=PROJECT_ID, media_id=MEDIA_ID)]

    @pytest.mark.asyncio
    async def test_no_record_for_the_clip_is_none_not_an_error_897(self) -> None:
        page = FakePage(frames=[_as29s_frame(media_id="00000000-0000-0000-0000-000000000000")])

        assert await _read_record(page, wait_s=0.05) is None

    @pytest.mark.asyncio
    async def test_an_error_reply_is_not_reported_as_not_found_897(self) -> None:
        """A null-payload `as29s` frame says the lookup failed, not that the clip is gone."""
        refusal = ["wrb.fr", "as29s", None, None, None, [13]]
        page = FakePage(frames=[_XSSI + json.dumps([refusal])])

        with pytest.raises(WireFormatError, match=r"error \(code 13\)"):
            await _read_record(page, wait_s=0.05)

    @pytest.mark.asyncio
    async def test_the_download_still_waits_for_a_record_with_a_url_897(
        self, tmp_path: Path
    ) -> None:
        """Sharing the watch with the check must not let the download stop at a running
        record: it still needs the signed URL a later reply carries."""
        page = FakePage(frames=[_as29s_frame(status=2, url=None), _as29s_frame()])

        clip = await _recover(page, tmp_path)

        assert page.fetched == [SIGNED]
        assert clip.bytes == len(MP4)


async def _recover(page: FakePage, tmp_path: Path, **kw: Any) -> RecoveredClip:
    # The wait is a real-clock budget, so tests must cap it or a failing case burns 45s.
    kw.setdefault("wait_s", 1.0)
    return await recover_clip(
        page,  # pyright: ignore[reportArgumentType] - structural fake
        project_id=PROJECT_ID,
        media_id=MEDIA_ID,
        out_dir=tmp_path,
        **kw,
    )


class TestVerify:
    def test_accepts_mp4_matching_the_recorded_size(self) -> None:
        _verify(MP4, expected=len(MP4), media_id=MEDIA_ID)

    def test_rejects_a_body_without_ftyp_magic(self) -> None:
        with pytest.raises(WireFormatError, match="did not return an MP4"):
            _verify(b"<!DOCTYPE html><html>", expected=None, media_id=MEDIA_ID)

    def test_rejects_a_valid_mp4_of_the_wrong_size(self) -> None:
        """The transcode trap: Flow also serves 360p/720p re-encodes of this clip.

        They carry correct `ftyp` magic and are NOT the asset the user paid for, so a
        magic-byte check alone would save the wrong file (the #281 failure class).
        """
        with pytest.raises(WireFormatError, match="lower-resolution transcode"):
            _verify(MP4, expected=2_410_295, media_id=MEDIA_ID)

    def test_allows_an_unknown_size(self) -> None:
        """A record without `size_bytes` still downloads — magic bytes are the floor."""
        _verify(MP4, expected=None, media_id=MEDIA_ID)


class TestRecoverClip:
    @pytest.mark.asyncio
    async def test_writes_the_clip_from_the_signed_url(self, tmp_path: Path) -> None:
        page = FakePage()
        clip = await _recover(page, tmp_path)

        assert clip.media_id == MEDIA_ID
        assert clip.workflow_id == WORKFLOW_ID
        assert clip.path == tmp_path / f"{MEDIA_ID}.mp4"
        assert clip.path.read_bytes() == MP4
        assert clip.bytes == len(MP4)

    @pytest.mark.asyncio
    async def test_opens_the_per_clip_route(self, tmp_path: Path) -> None:
        """No DOM is involved: both ids come from the catalog and build the URL."""
        page = FakePage()
        await _recover(page, tmp_path)

        assert page.gotos == [MIGRATED_CLIP_URL.format(project_id=PROJECT_ID, media_id=MEDIA_ID)]

    @pytest.mark.asyncio
    async def test_ignores_records_for_other_media_ids(self, tmp_path: Path) -> None:
        """A project load reports many clips; only this media id may be downloaded."""
        page = FakePage(
            frames=[
                _as29s_frame(
                    media_id="00000000-0000-0000-0000-000000000000", url="https://x/other"
                ),
                _as29s_frame(),
            ]
        )
        clip = await _recover(page, tmp_path)

        assert page.fetched == [SIGNED]
        assert clip.media_id == MEDIA_ID

    @pytest.mark.asyncio
    async def test_takes_the_signed_url_from_as29s_not_the_project_listing(
        self, tmp_path: Path
    ) -> None:
        """Measured 2026-10-06: the project load's `Zzl0ze` listing carries this clip's
        record too, with an unsigned lh3.googleusercontent.com URL that answers 302."""
        listing_url = "https://lh3.googleusercontent.com/unsigned-rendition"
        page = FakePage(
            frames=[
                _as29s_frame(rpcid="Zzl0ze", url=listing_url, marker=None),
                _as29s_frame(marker=None),
            ]
        )
        clip = await _recover(page, tmp_path)

        assert page.fetched == [SIGNED]
        assert clip.media_id == MEDIA_ID

    @pytest.mark.asyncio
    async def test_raises_when_no_signed_url_arrives(self, tmp_path: Path) -> None:
        page = FakePage(frames=[])
        with pytest.raises(WireFormatError, match="no signed media URL"):
            await _recover(page, tmp_path, wait_s=0.05)

    @pytest.mark.asyncio
    async def test_refuses_a_non_google_host(self, tmp_path: Path) -> None:
        """A redirected or spoofed URL must not be fetched, even from a real reply."""
        page = FakePage(frames=[_as29s_frame(url="https://evil.example.com/video/x")])
        with pytest.raises(WireFormatError, match="not an allowed Google host"):
            await _recover(page, tmp_path)

        assert page.fetched == []

    @pytest.mark.asyncio
    async def test_raises_on_an_http_error_from_the_cdn(self, tmp_path: Path) -> None:
        page = FakePage(http_status=403)
        with pytest.raises(WireFormatError, match="HTTP 403"):
            await _recover(page, tmp_path)

    @pytest.mark.asyncio
    async def test_writes_nothing_when_the_bytes_are_wrong(self, tmp_path: Path) -> None:
        """A failed verification must not leave a partial file behind."""
        page = FakePage(frames=[_as29s_frame(size=999_999)])
        with pytest.raises(WireFormatError):
            await _recover(page, tmp_path)

        assert list(tmp_path.iterdir()) == []

    @pytest.mark.asyncio
    async def test_ignores_traffic_that_is_not_batchexecute(self, tmp_path: Path) -> None:
        """A project load pulls fonts, images and telemetry; none of it is a record."""

        class _Noise(FakePage):
            async def goto(self, url: str, **_: Any) -> None:
                self.gotos.append(url)
                for handler in list(self._handlers):
                    await handler(_Other("https://fonts.gstatic.com/s/x.woff2"))
                for text in self.frames:
                    for handler in list(self._handlers):
                        await handler(_Frame(text))

        clip = await _recover(_Noise(), tmp_path)
        assert clip.media_id == MEDIA_ID

    @pytest.mark.asyncio
    async def test_survives_a_body_that_cannot_be_read(self, tmp_path: Path) -> None:
        """An aborted or streamed body raises on `.text()` — that is not our frame."""

        class _Aborted(FakePage):
            async def goto(self, url: str, **_: Any) -> None:
                self.gotos.append(url)
                for handler in list(self._handlers):
                    await handler(_Unreadable())
                for text in self.frames:
                    for handler in list(self._handlers):
                        await handler(_Frame(text))

        clip = await _recover(_Aborted(), tmp_path)
        assert clip.media_id == MEDIA_ID

    @pytest.mark.asyncio
    async def test_skips_frames_that_are_not_generation_records(self, tmp_path: Path) -> None:
        """Most frames on a project load decode to something else entirely."""
        other = _XSSI + json.dumps([["wrb.fr", "Yizz8d", json.dumps({"unrelated": 1})]])
        clip = await _recover(FakePage(frames=[other, _as29s_frame()]), tmp_path)

        assert clip.media_id == MEDIA_ID

    @pytest.mark.asyncio
    async def test_removes_its_listener(self, tmp_path: Path) -> None:
        page = FakePage()
        await _recover(page, tmp_path)

        assert page._handlers == []  # noqa: SLF001 - asserting cleanup

    @pytest.mark.asyncio
    async def test_reloads_the_clip_route_when_the_first_as29s_body_is_evicted_1484(
        self, tmp_path: Path
    ) -> None:
        """#1484: `as29s` is sent once as the clip route loads; if Chrome evicts its body on
        the first load, sitting idle on the page never triggers a second `as29s`, whereas
        re-opening the route does."""

        class _EvictedFirstLoad(FakePage):
            async def goto(self, url: str, **_: Any) -> None:
                self.gotos.append(url)
                if len(self.gotos) == 1:
                    for handler in list(self._handlers):
                        await handler(_Unreadable())
                    return
                for text in self.frames:
                    for handler in list(self._handlers):
                        await handler(_Frame(text))

        page = _EvictedFirstLoad()
        clip = await _recover(page, tmp_path, wait_s=0.3)

        assert clip.media_id == MEDIA_ID
        expected_url = MIGRATED_CLIP_URL.format(project_id=PROJECT_ID, media_id=MEDIA_ID)
        assert page.gotos == [expected_url, expected_url]

    @pytest.mark.asyncio
    async def test_a_late_as29s_on_a_healthy_load_is_not_cut_short_by_a_reload_1484(
        self, tmp_path: Path
    ) -> None:
        """A cold profile or slow link answers late; re-opening the route would cancel the
        reply still in flight, so only an observed unreadable body earns a reload."""
        page = _SlowPage(reply_after_s=0.2)
        clip = await _recover(page, tmp_path, wait_s=0.3)

        assert clip.media_id == MEDIA_ID
        assert len(page.gotos) == 1

    @pytest.mark.asyncio
    async def test_the_wait_budget_starts_after_the_route_has_loaded_1484(
        self, tmp_path: Path
    ) -> None:
        """Navigation time must not eat the wait for the reply that follows it."""
        page = _SlowPage(navigate_s=0.2, reply_after_s=0.05)
        clip = await _recover(page, tmp_path, wait_s=0.15)

        assert clip.media_id == MEDIA_ID

    @pytest.mark.asyncio
    async def test_a_body_failing_from_the_previous_load_does_not_abort_the_next_1484(
        self, tmp_path: Path
    ) -> None:
        """A read still pending from load 1 fails once load 2 commits; that is load 1's
        failure and must not cut load 2 short."""

        class _StaleFailure(_SlowPage):
            async def goto(self, url: str, **kw: Any) -> None:
                if not self.gotos:
                    self.gotos.append(url)
                    for handler in list(self._handlers):
                        asyncio.ensure_future(handler(_FailsOnNextLoad(self)))
                        await handler(_Unreadable())
                    await asyncio.sleep(0)
                    return
                self.next_load.set()
                await super().goto(url, **kw)

        page = _StaleFailure(reply_after_s=0.1)
        clip = await _recover(page, tmp_path, wait_s=0.3)

        assert clip.media_id == MEDIA_ID
        assert len(page.gotos) == 2

    @pytest.mark.asyncio
    async def test_the_error_names_the_loads_and_includes_navigation_time(
        self, tmp_path: Path
    ) -> None:
        page = _SlowPage(navigate_s=0.0, reply_after_s=None)
        with pytest.raises(WireFormatError, match=r"after 1 load\(s\).*including navigation"):
            await _recover(page, tmp_path, wait_s=0.05)


class _SlowPage(FakePage):
    """Navigation takes ``navigate_s``; the `as29s` reply lands ``reply_after_s`` later."""

    def __init__(self, *, navigate_s: float = 0.0, reply_after_s: float | None) -> None:
        super().__init__()
        self.navigate_s = navigate_s
        self.reply_after_s = reply_after_s
        self.next_load = asyncio.Event()
        self._reply_at: float | None = None

    async def goto(self, url: str, **_: Any) -> None:
        self.gotos.append(url)
        await asyncio.sleep(self.navigate_s)
        loop = asyncio.get_running_loop()
        self._reply_at = None if self.reply_after_s is None else loop.time() + self.reply_after_s

    async def wait_for_timeout(self, _ms: float) -> None:
        await asyncio.sleep(0.01)
        if self._reply_at is not None and asyncio.get_running_loop().time() >= self._reply_at:
            self._reply_at = None
            for text in self.frames:
                for handler in list(self._handlers):
                    await handler(_Frame(text))


class _FailsOnNextLoad:
    """An `as29s` body whose read is still pending when the next load commits."""

    url = _Unreadable.url

    def __init__(self, page: _SlowPage) -> None:
        self._page = page

    async def text(self) -> str:
        await self._page.next_load.wait()
        raise RuntimeError("body discarded by the next navigation")


@pytest.mark.asyncio
async def test_recover_clip_refuses_an_unsafe_media_id_before_any_page_work(
    tmp_path: Path,
) -> None:
    """#1004: the id is the output filename; refuse a path in it before touching Flow."""
    from unittest.mock import MagicMock

    page = MagicMock(side_effect=AssertionError("no page work for an unsafe id"))
    with pytest.raises(ValueError, match="Unsafe"):
        await recover_clip(page, project_id="p", media_id="../escape", out_dir=tmp_path)
    assert list(tmp_path.iterdir()) == []


class _UnreadableFor(_Unreadable):
    """A lost `as29s` body whose request names ``media_id``."""

    def __init__(self, media_id: str) -> None:
        self.request = type("Req", (), {"post_data": f'[["as29s","[\\"{media_id}\\"]"]]'})()


@pytest.mark.asyncio
async def test_a_reload_that_times_out_is_the_typed_no_url_error_1484(tmp_path: Path) -> None:
    """A late reload gets only what is left of the wait; its timeout must keep the typed
    error and its remediation, not surface as a raw Playwright error."""
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    class _ReloadTimesOut(_SlowPage):
        reload_timeouts_ms: list[float]

        async def goto(self, url: str, **kw: Any) -> None:
            if self.gotos:
                self.gotos.append(url)
                self.reload_timeouts_ms.append(kw["timeout"])
                raise PlaywrightTimeoutError("page.goto: Timeout 12ms exceeded")
            await super().goto(url, **kw)
            for handler in list(self._handlers):
                await handler(_UnreadableFor(MEDIA_ID))

    page = _ReloadTimesOut(reply_after_s=None)
    page.reload_timeouts_ms = []
    with pytest.raises(WireFormatError, match=r"no signed media URL .* after 2 load\(s\)"):
        await _recover(page, tmp_path, wait_s=0.3)
    # The reload spends only what is left of the wait, never a fresh navigation timeout.
    assert len(page.reload_timeouts_ms) == 1 and 0 < page.reload_timeouts_ms[0] <= 300


@pytest.mark.asyncio
async def test_a_status_check_does_not_report_a_lost_reply_as_absent_1484() -> None:
    class _AlwaysUnreadable(FakePage):
        def __init__(self) -> None:
            super().__init__()
            self._request_handlers: list[Any] = []

        def on(self, event: str, handler: Any) -> None:
            if event == "request":
                self._request_handlers.append(handler)
            else:
                super().on(event, handler)

        def remove_listener(self, event: str, handler: Any) -> None:
            if event == "request" and handler in self._request_handlers:
                self._request_handlers.remove(handler)
            else:
                super().remove_listener(event, handler)

        async def goto(self, url: str, **_: Any) -> None:
            self.gotos.append(url)
            request = type("Req", (), {"url": _Unreadable.url})()
            for handler in list(self._request_handlers):
                handler(request)
            response = _UnreadableFor(MEDIA_ID)
            response.request = request  # type: ignore[attr-defined]
            for handler in list(self._handlers):
                await handler(response)

    with pytest.raises(WireFormatError, match=r"unreadable .* 3 load\(s\)") as exc:
        await _read_record(_AlwaysUnreadable(), wait_s=0.01)
    assert "re-run once" in (exc.value.remediation_hint or "")


@pytest.mark.asyncio
async def test_a_status_check_whose_reload_times_out_after_a_lost_reply_is_not_absent_897() -> None:
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    class _LostThenReloadTimesOut(_SlowPage):
        async def goto(self, url: str, **kw: Any) -> None:
            if self.gotos:
                self.gotos.append(url)
                raise PlaywrightTimeoutError("page.goto: Timeout 12ms exceeded")
            await super().goto(url, **kw)
            for handler in list(self._handlers):
                await handler(_UnreadableFor(MEDIA_ID))

    with pytest.raises(WireFormatError, match=r"unreadable .* 2 load\(s\)"):
        await _read_record(_LostThenReloadTimesOut(reply_after_s=None), wait_s=0.3)


@pytest.mark.asyncio
async def test_a_status_check_keeps_a_record_read_on_the_load_that_lost_a_reply_897() -> None:
    class _LostThenFound(FakePage):
        async def goto(self, url: str, **_: Any) -> None:
            self.gotos.append(url)
            for handler in list(self._handlers):
                await handler(_UnreadableFor(MEDIA_ID))
            for text in self.frames:
                for handler in list(self._handlers):
                    await handler(_Frame(text))

    assert await _read_record(_LostThenFound()) is not None


@pytest.mark.asyncio
async def test_a_reply_requested_by_the_previous_load_is_charged_to_that_load_1484() -> None:
    """The loss belongs to the load that SENT the request, even when its response handler
    only starts after the next load began."""
    from gflow_cli.api.transports.migrated_recover import _As29sWatch

    watch = _As29sWatch(MEDIA_ID)
    watch.attempt = 1
    watch.on_request(type("Req", (), {"url": _Unreadable.url})())  # another request
    stale = type("Req", (), {"url": _Unreadable.url})()
    watch.on_request(stale)
    watch.attempt = 2
    response = _Unreadable()
    response.request = stale  # type: ignore[attr-defined]
    await watch.on_response(response)
    assert watch.waiting, "a body lost by load 1 cut load 2 short"


@pytest.mark.asyncio
async def test_a_reload_failing_under_another_engine_is_the_typed_no_url_error_1484(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """patchright's Error is not playwright's; a reload timeout there must still end as
    the typed no-signed-URL error."""
    from playwright.async_api import Error as PwError

    from gflow_cli.api import _engine

    class _OtherEngineError(Exception):
        pass

    monkeypatch.setattr(_engine, "retryable_engine_errors", lambda: (PwError, _OtherEngineError))

    class _ReloadFails(_SlowPage):
        async def goto(self, url: str, **kw: Any) -> None:
            if self.gotos:
                self.gotos.append(url)
                raise _OtherEngineError("page.goto: Timeout exceeded")
            await super().goto(url, **kw)
            for handler in list(self._handlers):
                await handler(_Unreadable())

    with pytest.raises(WireFormatError, match="no signed media URL"):
        await _recover(_ReloadFails(reply_after_s=None), tmp_path, wait_s=0.3)


#: A clip extended twice: the clip route's two `as29s` replies name an older version first
#: and the current one second, and its `Zzl0ze` listing names the current one (measured
#: 2026-12-04, #1352, docs/superpowers/spikes/2026-12-04-as29s-records-for-extended-clips.md).
OLDER_WF = "633c7385-0000-4000-8000-000000000000"
CURRENT_WF = "49634578-0000-4000-8000-000000000000"
OLDER_URL = f"https://flow-content.google/video/{OLDER_WF}?Signature=redacted"
CURRENT_URL = f"https://flow-content.google/video/{CURRENT_WF}?Signature=redacted"


def _versions() -> list[str]:
    return [
        _as29s_frame(workflow=OLDER_WF, url=OLDER_URL),
        _as29s_frame(workflow=CURRENT_WF, url=CURRENT_URL),
    ]


class TestExtendedClipVersion1352:
    """An extended clip has one record per version; only the current one is the clip."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("listing_first", [False, True], ids=["listing-last", "listing-first"])
    async def test_download_saves_the_version_the_listing_names_current(
        self, tmp_path: Path, listing_first: bool
    ) -> None:
        listing = [_listing_frame(CURRENT_WF)]
        frames = listing + _versions() if listing_first else _versions() + listing
        page = FakePage(frames=frames)

        clip = await _recover(page, tmp_path)

        assert clip.workflow_id == CURRENT_WF
        assert page.fetched == [CURRENT_URL]

    @pytest.mark.asyncio
    async def test_a_caller_naming_the_version_gets_that_version(self) -> None:
        """`clip_bytes` knows the workflow it just ran; no listing is needed then."""
        from gflow_cli.api.transports.migrated_recover import read_clip

        page = FakePage(frames=_versions())

        workflow, _ = await read_clip(
            page,  # pyright: ignore[reportArgumentType] - structural fake
            project_id=PROJECT_ID,
            media_id=MEDIA_ID,
            workflow_id=CURRENT_WF,
            wait_s=1.0,
        )

        assert workflow == CURRENT_WF
        assert page.fetched == [CURRENT_URL]

    @pytest.mark.asyncio
    async def test_a_named_version_never_listed_is_no_url_not_another_version(self) -> None:
        from gflow_cli.api.transports.migrated_recover import read_clip

        page = FakePage(frames=[_as29s_frame(workflow=OLDER_WF, url=OLDER_URL)])

        with pytest.raises(WireFormatError, match=CURRENT_WF):
            await read_clip(
                page,  # pyright: ignore[reportArgumentType] - structural fake
                project_id=PROJECT_ID,
                media_id=MEDIA_ID,
                workflow_id=CURRENT_WF,
                wait_s=0.05,
            )
        assert page.fetched == []

    @pytest.mark.asyncio
    async def test_a_named_version_not_listed_yet_reloads_the_route_1769(self) -> None:
        """Right after an extend, the route can list only the previous version; a reload
        a moment later lists the extension (live, 2026-12-03, #1769)."""
        from gflow_cli.api.transports.migrated_recover import read_clip

        class _ListsLater(FakePage):
            async def goto(self, url: str, **kw: Any) -> None:
                older_only = [_as29s_frame(workflow=OLDER_WF, url=OLDER_URL)]
                self.frames = older_only if not self.gotos else _versions()
                await super().goto(url, **kw)

        page = _ListsLater()

        workflow, _ = await read_clip(
            page,  # pyright: ignore[reportArgumentType] - structural fake
            project_id=PROJECT_ID,
            media_id=MEDIA_ID,
            workflow_id=CURRENT_WF,
            wait_s=1.0,
        )

        assert workflow == CURRENT_WF
        assert page.fetched == [CURRENT_URL]
        assert len(page.gotos) == 2

    @pytest.mark.asyncio
    async def test_an_unlisted_third_load_after_two_lost_replies_still_reloads_1769(
        self,
    ) -> None:
        """Two loads lose their reply, the third lists only the older version: that reload
        is free, so a fourth load runs and reads the extension (review of #1780)."""
        from gflow_cli.api.transports.migrated_recover import read_clip

        class _LostLostOlderThenListed(FakePage):
            async def goto(self, url: str, **kw: Any) -> None:
                if len(self.gotos) < 2:
                    self.gotos.append(url)
                    for handler in list(self._handlers):
                        await handler(_Unreadable())
                    return
                older_only = [_as29s_frame(workflow=OLDER_WF, url=OLDER_URL)]
                self.frames = older_only if len(self.gotos) == 2 else _versions()
                await super().goto(url, **kw)

        page = _LostLostOlderThenListed()

        workflow, _ = await read_clip(
            page,  # pyright: ignore[reportArgumentType] - structural fake
            project_id=PROJECT_ID,
            media_id=MEDIA_ID,
            workflow_id=CURRENT_WF,
            wait_s=2.0,
        )

        assert workflow == CURRENT_WF
        assert len(page.gotos) == 4

    @pytest.mark.asyncio
    async def test_a_named_version_never_listed_reloads_a_bounded_number_of_times_1769(
        self,
    ) -> None:
        """With a zero grace (this module's autouse fixture), the reloads are paced: the
        wait ends at its deadline, no other version is taken, and the loads stay few."""
        from gflow_cli.api.transports.migrated_recover import read_clip

        page = FakePage(frames=[_as29s_frame(workflow=OLDER_WF, url=OLDER_URL)])
        loop = asyncio.get_running_loop()
        started = loop.time()

        with pytest.raises(WireFormatError, match=CURRENT_WF):
            await read_clip(
                page,  # pyright: ignore[reportArgumentType] - structural fake
                project_id=PROJECT_ID,
                media_id=MEDIA_ID,
                workflow_id=CURRENT_WF,
                wait_s=1.2,
            )

        assert loop.time() - started >= 1.2
        assert page.fetched == []
        assert 2 <= len(page.gotos) <= 4

    @pytest.mark.asyncio
    async def test_the_status_check_reports_the_current_version(self) -> None:
        page = FakePage(frames=[*_versions(), _listing_frame(CURRENT_WF)])

        record = await _read_record(page)

        assert record is not None and record.workflow_id == CURRENT_WF

    @pytest.mark.asyncio
    async def test_with_no_listing_the_first_record_stands(self, tmp_path: Path) -> None:
        """Unmeasured case (the route has brought the listing on every load seen): the
        first record is taken, as before #1352, rather than no file."""
        page = FakePage(frames=_versions())

        clip = await _recover(page, tmp_path)

        assert clip.workflow_id == OLDER_WF

    @pytest.mark.asyncio
    async def test_a_record_waits_out_the_grace_for_a_late_listing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The older version's record must not be taken while the listing that names the
        current one can still arrive."""
        from gflow_cli.api.transports import migrated_recover

        monkeypatch.setattr(migrated_recover, "_LISTING_GRACE_S", 5.0)
        page = _SlowPage(reply_after_s=0.05)
        page.frames = [_listing_frame(CURRENT_WF)]

        async def goto(url: str, **_: Any) -> None:
            await FakePage.goto(page, url)  # the versions land as the route loads
            page.frames = [_listing_frame(CURRENT_WF)]
            page._reply_at = asyncio.get_running_loop().time() + 0.05  # pyright: ignore[reportPrivateUsage]

        page.frames = _versions()
        page.goto = goto  # type: ignore[method-assign]
        clip = await _recover(page, tmp_path)

        assert clip.workflow_id == CURRENT_WF


@pytest.mark.asyncio
@pytest.mark.parametrize("workflow_id", ["wf-extension", None])
async def test_a_read_keeps_the_short_wait_unless_the_caller_asks_1769(
    monkeypatch: pytest.MonkeyPatch, workflow_id: str | None
) -> None:
    """Live, 2026-12-04: Flow listed an extension's version about 50 s after its reply, so
    extend asks for :data:`NAMED_VERSION_WAIT_S`; every other read, named or not, keeps the
    45 s it had (#1769)."""
    seen: list[float] = []

    async def capture(*_args: Any, wait_s: float, **_kwargs: Any) -> dict[str, Any]:
        seen.append(wait_s)
        raise RuntimeError("stop after the budget is read")

    monkeypatch.setattr(migrated_recover, "_await_signed_record", capture)
    with pytest.raises(RuntimeError, match="stop after"):
        await migrated_recover.read_clip(
            MagicMock(), project_id="p", media_id="m", workflow_id=workflow_id
        )
    assert seen == [migrated_recover.SIGNED_URL_WAIT_S]


class TestSharedReadKeepsTheClassOutcome:
    """#1810: these helpers also serve billed fetches, so they keep ``maybe`` /
    ``reconcile``; only a free entry point (``data media --check``, ``data download``)
    reclassifies its own failure."""

    def test_verify_failures_keep_maybe_and_reconcile(self) -> None:
        for body, expected in ((b"<!DOCTYPE html><html>", None), (MP4, 2_410_295)):
            with pytest.raises(WireFormatError) as exc:
                _verify(body, expected=expected, media_id=MEDIA_ID)
            problem = exc.value.to_problem_details()
            assert (problem["charged"], problem["next_action"]) == ("maybe", "reconcile")

    @pytest.mark.asyncio
    async def test_recover_failures_keep_maybe_and_reconcile(self, tmp_path: Path) -> None:
        pages = (
            FakePage(frames=[]),
            FakePage(frames=[_as29s_frame(url="https://evil.example.com/v")]),
            FakePage(http_status=403),
        )
        for page in pages:
            with pytest.raises(WireFormatError) as exc:
                await _recover(page, tmp_path, wait_s=0.05)
            problem = exc.value.to_problem_details()
            assert (problem["charged"], problem["next_action"]) == ("maybe", "reconcile")

    @pytest.mark.asyncio
    async def test_billed_clip_bytes_still_wraps_into_charged_yes_media_download_error(
        self,
    ) -> None:
        from gflow_cli.api.transports._mc_media import MediaMixin
        from gflow_cli.api.transports.batchexecute import GenerationRecord
        from gflow_cli.errors import MediaDownloadError

        rec = GenerationRecord(
            workflow_id=WORKFLOW_ID,
            project_id=PROJECT_ID,
            media_id=MEDIA_ID,
            status=2,
        )
        with pytest.raises(MediaDownloadError) as exc:
            await MediaMixin.clip_bytes(FakePage(frames=[]), rec, wait_s=0.05)  # type: ignore[arg-type]
        assert exc.value.charged == "yes"
        assert exc.value.resolved_next_action() == "reconcile"


class TestPreserveExistingClip2060:
    @pytest.mark.asyncio
    async def test_preserves_differing_existing_file_with_workflow_tag(
        self, tmp_path: Path
    ) -> None:
        base = tmp_path / f"{MEDIA_ID}.mp4"
        earlier = b"\x00\x00\x00\x18ftypmp42\x00\x00earlier-version"
        base.write_bytes(earlier)

        clip = await _recover(FakePage(), tmp_path)

        assert base.read_bytes() == earlier
        assert clip.path != base
        assert clip.path.name.startswith(f"{MEDIA_ID}_")
        assert clip.path.read_bytes() == MP4

    @pytest.mark.asyncio
    async def test_reuses_identical_existing_file_idempotently(self, tmp_path: Path) -> None:
        base = tmp_path / f"{MEDIA_ID}.mp4"
        base.write_bytes(MP4)

        clip = await _recover(FakePage(), tmp_path)

        assert clip.path == base
        assert [p.name for p in tmp_path.iterdir()] == [f"{MEDIA_ID}.mp4"]

    @pytest.mark.asyncio
    async def test_falls_back_to_unique_tag_when_workflow_tagged_file_also_differs(
        self, tmp_path: Path
    ) -> None:
        import re

        base = tmp_path / f"{MEDIA_ID}.mp4"
        base.write_bytes(b"\x00\x00\x00\x18ftypmp42earlier")
        tag = re.sub(r"[^A-Za-z0-9_-]", "", WORKFLOW_ID)[:8]
        first_tagged = tmp_path / f"{MEDIA_ID}_{tag}.mp4"
        first_tagged.write_bytes(b"\x00\x00\x00\x18ftypmp42mid-edit")

        clip = await _recover(FakePage(), tmp_path)

        assert base.read_bytes() == b"\x00\x00\x00\x18ftypmp42earlier"
        assert first_tagged.read_bytes() == b"\x00\x00\x00\x18ftypmp42mid-edit"
        assert clip.path not in (base, first_tagged)
        assert clip.path.read_bytes() == MP4

    @pytest.mark.asyncio
    async def test_does_not_overwrite_symlink_at_default_target(self, tmp_path: Path) -> None:
        outside = tmp_path / "outside.mp4"
        outside.write_bytes(b"keep-me")
        out_dir = tmp_path / "out"
        out_dir.mkdir()
        link = out_dir / f"{MEDIA_ID}.mp4"
        try:
            link.symlink_to(outside)
        except OSError:
            pytest.skip("symlinks are not permitted here")

        clip = await _recover(FakePage(), out_dir)

        assert outside.read_bytes() == b"keep-me"
        assert clip.path != link
        assert clip.path.read_bytes() == MP4

    def test_write_atomic_cleans_temp_on_close_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = tmp_path / f"{MEDIA_ID}.mp4"
        real_fdopen = os.fdopen

        class _FailingCloseWrapper:
            def __init__(self, inner: Any) -> None:
                self._inner = inner

            def write(self, data: bytes) -> int:
                return self._inner.write(data)

            def flush(self) -> None:
                self._inner.flush()

            def close(self) -> None:
                self._inner.close()
                raise OSError(28, "delayed flush error on close")

            def __enter__(self) -> _FailingCloseWrapper:
                return self

            def __exit__(self, *_exc: object) -> None:
                self.close()

        monkeypatch.setattr(
            os,
            "fdopen",
            lambda fd, mode="r", *a, **kw: _FailingCloseWrapper(real_fdopen(fd, mode, *a, **kw)),
        )
        with pytest.raises(OSError, match="delayed flush error"):
            migrated_recover._write_atomic(target, MP4)

        assert not target.exists()
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.skipif(os.name == "nt", reason="POSIX file mode bits are not enforced on Windows")
    def test_write_atomic_uses_umask_not_0600(self, tmp_path: Path) -> None:
        old_umask = os.umask(0o022)
        try:
            target = tmp_path / f"{MEDIA_ID}.mp4"
            migrated_recover._write_atomic(target, MP4)
            assert stat.S_IMODE(target.stat().st_mode) == 0o644
        finally:
            os.umask(old_umask)


@pytest.mark.asyncio
async def test_repeated_collision_reuses_existing_hex_tag(tmp_path: Path) -> None:
    (tmp_path / f"{MEDIA_ID}.mp4").write_bytes(b"earlier")
    (tmp_path / f"{MEDIA_ID}_{WORKFLOW_ID[:8]}.mp4").write_bytes(b"middle")
    first = await _recover(FakePage(), tmp_path)
    second = await _recover(FakePage(), tmp_path)
    assert second.path == first.path
    assert len(list(tmp_path.glob("*.mp4"))) == 3


@pytest.mark.asyncio
async def test_identical_tagged_copy_wins_over_a_vacant_base_name(tmp_path: Path) -> None:
    tagged = tmp_path / f"{MEDIA_ID}_{WORKFLOW_ID[:8]}.mp4"
    tagged.write_bytes(MP4)
    clip = await _recover(FakePage(), tmp_path)
    assert clip.path == tagged
    assert list(tmp_path.iterdir()) == [tagged]


def test_an_unreadable_copy_does_not_match(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    copy = tmp_path / f"{MEDIA_ID}.mp4"
    copy.write_bytes(MP4)

    def _deny(_self: Path) -> bytes:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "read_bytes", _deny)
    assert migrated_recover._matches_existing(copy, MP4) is False


def test_write_atomic_closes_the_descriptor_when_fdopen_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[int] = []
    real_close = os.close

    def _fail(*_args: object, **_kwargs: object) -> None:
        raise MemoryError

    def _close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    monkeypatch.setattr(os, "fdopen", _fail)
    monkeypatch.setattr(os, "close", _close)
    with pytest.raises(MemoryError):
        migrated_recover._write_atomic(tmp_path / f"{MEDIA_ID}.mp4", MP4)
    assert len(closed) == 1
    assert list(tmp_path.iterdir()) == []
