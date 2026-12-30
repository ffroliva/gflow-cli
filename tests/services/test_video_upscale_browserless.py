"""``video upscale`` before any browser launch (#1554): one service for the CLI and MCP."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from gflow_cli.api import _flow_media_edit, flow_wire
from gflow_cli.api._flow_media_edit import (
    listed_row_scope,
    remember_listed_row,
    upscale_catalog_row,
)
from gflow_cli.api.flow_wire import WireFallbackReason, WireReadUnavailable
from gflow_cli.api.generation_route import catalog_workflow_id, upscale_aspect_slot
from gflow_cli.api.transports.direct_http import _upscale
from gflow_cli.api.transports.direct_http._upscale import upscale_source
from gflow_cli.config import get_settings
from gflow_cli.data.store import DataStore
from gflow_cli.errors import RateLimitError, UpscaleUnavailableError, WireFormatError
from gflow_cli.services import video_upscale
from gflow_cli.services.video_upscale import upscale_without_browser
from tests.api.transports.test_direct_http_upscale import (
    _GIF,
    _MP4_360,
    _MP4_720,
    _MP4_1080,
    _ORIG_URL,
    _SOURCE,
    _UP,
    _UP_720,
    _UP_URL,
    UpscaleFlow,
    _catalog,
    _downloads,
    _reply,
)
from tests.api.transports.test_direct_http_upscale_browserless import _OLD_WF, _listing, _wire
from tests.api.transports.test_direct_http_video import _PROJECT, _WF, _frame

_GIF_REPLY = _frame("QZasKb", [base64.b64encode(_GIF).decode()])


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_flow_media_edit, "_listed_rows", {})
    monkeypatch.setattr(flow_wire, "proxy_configured", lambda: False)
    monkeypatch.setenv("GFLOW_CLI_WIRE_READS", "1")  # tests/conftest.py turns it off


@pytest.fixture
def profile_dir(tmp_path: Path) -> Path:
    path = tmp_path / "profile_upscaler"
    path.mkdir()
    return path


def _replies(monkeypatch: pytest.MonkeyPatch, replies: dict[str, Any]) -> list[str]:
    sent: list[str] = []

    async def read_text(_p: Path, rpcid: str, _payload: list[Any]) -> str:
        sent.append(rpcid)
        if rpcid not in replies:
            raise WireReadUnavailable(WireFallbackReason.HTTP_ERROR)
        reply = replies[rpcid]
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(flow_wire, "read_text", read_text)
    return sent


async def _run(profile_dir: Path, tmp_path: Path, scale: str | None = "270p") -> Any:
    return await upscale_without_browser(
        settings=get_settings(),
        profile_dir=profile_dir,
        media_id=_SOURCE,
        project_id=_PROJECT,
        scale=scale,
        out_path=tmp_path / "out" / f"{_SOURCE}_{scale or '1080p'}.mp4",
    )


@pytest.mark.asyncio
async def test_a_catalogued_gif_is_saved_with_no_browser(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path
) -> None:
    _catalog()
    sent = _replies(monkeypatch, {"QZasKb": _GIF_REPLY})

    result = await _run(profile_dir, tmp_path)

    assert result is not None
    assert Path(str(result.target)).suffix == ".gif"
    assert Path(str(result.target)).read_bytes() == _GIF
    assert result.scale == "270p"
    assert sent == ["Zzl0ze", "QZasKb"]  # an unread listing leaves the catalog row


@pytest.mark.asyncio
async def test_an_uncatalogued_clip_is_resolved_from_the_listing(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path
) -> None:
    sent = _replies(monkeypatch, {"Zzl0ze": _frame("Zzl0ze", _listing(1)), "QZasKb": _GIF_REPLY})

    result = await _run(profile_dir, tmp_path)

    assert result is not None
    assert sent == ["Zzl0ze", "QZasKb"]
    # The browser path that may follow (another scale, a mint) routes on the listed row too.
    row = upscale_catalog_row(get_settings(), profile_dir, _SOURCE)
    assert row is not None
    assert (row["workflow_id"], row["aspect"]) == (_WF, "9:16")


@pytest.mark.asyncio
async def test_a_listing_that_agrees_with_the_catalog_keeps_the_catalog_row(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path
) -> None:
    """Nothing is laid over, so a catalogued clip keeps the direct route at 4K too."""
    _catalog()  # landscape: the listing's slot 2 (16:9)
    _replies(monkeypatch, {"Zzl0ze": _frame("Zzl0ze", _listing(2)), "QZasKb": _GIF_REPLY})

    assert await _run(profile_dir, tmp_path) is not None
    assert _flow_media_edit._listed_rows == {}  # pyright: ignore[reportPrivateUsage]


@pytest.mark.asyncio
@pytest.mark.parametrize("listing", [_listing(3), None])
async def test_an_unresolved_clip_leaves_the_menu_path(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path, listing: Any
) -> None:
    replies = {} if listing is None else {"Zzl0ze": _frame("Zzl0ze", listing)}
    sent = _replies(monkeypatch, replies)

    assert await _run(profile_dir, tmp_path) is None
    assert sent == ["Zzl0ze"]
    row = upscale_catalog_row(get_settings(), profile_dir, _SOURCE)
    assert upscale_source(_SOURCE, "270p", row) is None  # the menu path


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scale", "stays_direct"), [("1080p", False), ("720p", False), ("270p", True)]
)
async def test_an_aspect_the_listing_does_not_confirm_is_never_sent_1929(
    monkeypatch: pytest.MonkeyPatch,
    profile_dir: Path,
    tmp_path: Path,
    scale: str,
    stays_direct: bool,
) -> None:
    """The token-free reads carry no aspect and still run; the export request does."""
    _catalog()
    sent = _replies(monkeypatch, {"Zzl0ze": _frame("Zzl0ze", _listing(3))})

    assert await _run(profile_dir, tmp_path, scale=scale) is None

    assert len(sent) > 1  # the listing, then the free reads
    row = upscale_catalog_row(get_settings(), profile_dir, _SOURCE)
    assert (upscale_source(_SOURCE, scale, row) is not None) is stays_direct


def _unconfirmed_export(monkeypatch: pytest.MonkeyPatch, **replies: list[str]) -> UpscaleFlow:
    """Same workflow, known aspect slot, but no recognized video model (#1929)."""
    _catalog()
    listing = _frame("Zzl0ze", _listing(2, model="unrecognized"))
    flow = UpscaleFlow({"Zzl0ze": [listing], **replies})
    _wire(monkeypatch, flow)
    client = _upscale._client
    monkeypatch.setattr(_upscale, "_client", lambda _: client(httpx.MockTransport(flow)))
    return flow


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [4, 7])
async def test_unconfirmed_aspect_without_a_usable_export_keeps_the_menu(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path, status: int
) -> None:
    flow = _unconfirmed_export(monkeypatch, jwpduf=[_reply("jwpduf", _UP, status)])
    assert await _run(profile_dir, tmp_path, "1080p") is None
    row = upscale_catalog_row(get_settings(), profile_dir, _SOURCE)
    assert upscale_source(_SOURCE, "1080p", row) is None
    assert flow.events == ["Zzl0ze", "jwpduf"]


@pytest.mark.asyncio
@pytest.mark.parametrize("scale", [None, "1080p", "720p"])
@pytest.mark.parametrize("running", [True, False])
async def test_unconfirmed_aspect_reads_existing_export_without_menu_or_submit(
    monkeypatch: pytest.MonkeyPatch,
    profile_dir: Path,
    tmp_path: Path,
    scale: str | None,
    running: bool,
) -> None:
    small = scale == "720p"
    derived, mp4 = (_UP_720, _MP4_720) if small else (_UP, _MP4_1080)
    states = [2, 3] if running else [3]
    downloads = [_reply("as29s", derived, 3, url=_UP_URL.replace(_UP, derived))]
    if small:
        downloads.insert(0, _reply("as29s", _WF, 3, url=_ORIG_URL))
    flow = _unconfirmed_export(
        monkeypatch,
        jwpduf=[_reply("jwpduf", derived, status) for status in states],
        as29s=downloads,
    )
    _downloads(flow, *([_MP4_360, mp4] if small else [mp4]))

    result = await _run(profile_dir, tmp_path, scale)

    assert result and Path(str(result.target)).read_bytes() == mp4
    fetch = ["as29s", "GET flow-content.google"]
    assert flow.events == ["Zzl0ze"] + (fetch if small else []) + ["jwpduf"] * len(states) + fetch


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [2, 3])
@pytest.mark.parametrize("throttle", [True, False])
async def test_unconfirmed_aspect_does_not_fall_through_after_an_export_read_fails(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path, status: int, throttle: bool
) -> None:
    flow = _unconfirmed_export(monkeypatch, jwpduf=[_reply("jwpduf", _UP, status)])
    read = flow_wire.read_text

    async def fail_after_record(*args: Any) -> str:
        if "jwpduf" in flow.events:
            if throttle:
                raise RateLimitError("throttled")
            raise WireReadUnavailable(WireFallbackReason.HTTP_ERROR)
        return await read(*args)

    monkeypatch.setattr(flow_wire, "read_text", fail_after_record)
    with pytest.raises(RateLimitError if throttle else WireFormatError) as caught:
        await _run(profile_dir, tmp_path, "1080p")
    assert caught.value.charged == "no"
    assert caught.value.resolved_next_action() == ("retry_after" if throttle else "none")
    assert flow.events == ["Zzl0ze", "jwpduf"]


@pytest.mark.asyncio
async def test_unconfirmed_aspect_failed_render_stops_before_the_menu(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path
) -> None:
    flow = _unconfirmed_export(
        monkeypatch, jwpduf=[_reply("jwpduf", _UP, state) for state in (2, 7)]
    )
    with pytest.raises(UpscaleUnavailableError) as caught:
        await _run(profile_dir, tmp_path, "1080p")
    assert caught.value.charged == "no"
    assert flow.events == ["Zzl0ze", "jwpduf", "jwpduf"]


@pytest.mark.asyncio
async def test_unconfirmed_aspect_failed_download_cannot_resubmit_or_leak_the_url(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path
) -> None:
    flow = _unconfirmed_export(
        monkeypatch, jwpduf=[_reply("jwpduf", _UP, 3)], as29s=[_reply("as29s", _UP, 3, url=_UP_URL)]
    )

    def timeout() -> httpx.Response:
        raise httpx.ReadTimeout("private URL: " + _UP_URL)

    flow.download = timeout
    with pytest.raises(WireFormatError) as caught:
        await _run(profile_dir, tmp_path, "1080p")
    assert caught.value.charged == "no"
    assert "private URL" not in str(caught.value) and _UP_URL not in str(caught.value)
    assert flow.events == ["Zzl0ze", "jwpduf", "as29s", "GET flow-content.google"]


@pytest.mark.asyncio
async def test_a_read_that_needs_a_token_returns_nothing(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path
) -> None:
    """1080p with no export: the token mint needs the browser, which then runs as before."""
    _catalog()
    sent = _replies(monkeypatch, {"jwpduf": _frame("jwpduf", [[]])})

    assert await _run(profile_dir, tmp_path, scale="1080p") is None
    assert sent == ["Zzl0ze", "jwpduf"]
    assert not (tmp_path / "out").exists()


@pytest.mark.asyncio
async def test_the_default_scale_is_tried_as_1080p(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path
) -> None:
    _catalog()
    sent = _replies(monkeypatch, {})

    assert await _run(profile_dir, tmp_path, scale=None) is None
    assert sent == ["Zzl0ze", "jwpduf"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "setting",
    [
        {"wire_reads": False},
        {"flow_host": "labs.google"},
        {"max_credits": 10},  # a capped 4K reads its quote from the menu
    ],
)
async def test_no_browserless_read_where_the_direct_route_is_off(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path, setting: dict[str, Any]
) -> None:
    _catalog()
    sent = _replies(monkeypatch, {"QZasKb": _GIF_REPLY})
    settings = get_settings().model_copy(update=setting)

    result = await upscale_without_browser(
        settings=settings,
        profile_dir=profile_dir,
        media_id=_SOURCE,
        project_id=_PROJECT,
        scale="4k" if "max_credits" in setting else "270p",
        out_path=tmp_path / "x.mp4",
    )

    assert result is None
    assert sent == []


@pytest.mark.asyncio
async def test_the_ui_automation_kill_switch_sends_nothing_without_the_browser(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path
) -> None:
    _catalog()
    monkeypatch.setenv("GFLOW_CLI_TRANSPORT", "ui_automation")
    sent = _replies(monkeypatch, {"QZasKb": _GIF_REPLY})

    assert await _run(profile_dir, tmp_path) is None
    assert sent == []


@pytest.mark.asyncio
async def test_a_throttled_listing_read_leaves_the_browser_path(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path
) -> None:
    async def throttled(*_a: object) -> str:
        raise RateLimitError("throttled")

    monkeypatch.setattr(flow_wire, "read_text", throttled)

    assert await _run(profile_dir, tmp_path) is None


def test_a_remembered_listing_wins_over_a_complete_catalog_row(profile_dir: Path) -> None:
    """The listing is read in this call, so it names the clip's current workflow (#1900)."""
    _catalog(workflow_id=_OLD_WF)
    remember_listed_row(profile_dir, _SOURCE, {"workflow_id": _WF, "aspect": "9:16"})

    row = upscale_catalog_row(get_settings(), profile_dir, _SOURCE)

    assert catalog_workflow_id(row) == _WF


@pytest.mark.asyncio
async def test_a_clip_extended_since_it_was_catalogued_exports_the_listed_workflow(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path
) -> None:
    """The catalog names the pre-extension workflow; the listing the current one (#1900)."""
    _catalog(workflow_id=_OLD_WF)
    payloads: dict[str, list[Any]] = {}
    replies = {"Zzl0ze": _frame("Zzl0ze", _listing(1)), "QZasKb": _GIF_REPLY}

    async def read_text(_p: Path, rpcid: str, payload: list[Any]) -> str:
        payloads[rpcid] = payload
        return replies[rpcid]

    monkeypatch.setattr(flow_wire, "read_text", read_text)

    assert await _run(profile_dir, tmp_path) is not None
    assert payloads["QZasKb"] == [None, _WF]
    # The browser path that may follow routes on the listed row as well.
    assert catalog_workflow_id(upscale_catalog_row(get_settings(), profile_dir, _SOURCE)) == _WF


@pytest.mark.asyncio
async def test_a_catalog_row_without_an_aspect_takes_it_from_an_agreeing_listing(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path
) -> None:
    """Same workflow, no catalogued aspect (as a ``video edit`` result is catalogued): the
    listing fills it, and the read goes direct."""
    _catalog(aspect=None)
    sent = _replies(monkeypatch, {"Zzl0ze": _frame("Zzl0ze", _listing(1)), "QZasKb": _GIF_REPLY})

    assert await _run(profile_dir, tmp_path) is not None
    assert sent == ["Zzl0ze", "QZasKb"]


@pytest.mark.asyncio
async def test_an_agreeing_complete_row_at_4k_stays_direct(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path
) -> None:
    """Nothing is laid over a catalog row the listing confirms, so 4K keeps the direct route."""
    _catalog()
    _replies(monkeypatch, {"Zzl0ze": _frame("Zzl0ze", _listing(2))})

    await _run(profile_dir, tmp_path, scale="4k")

    row = upscale_catalog_row(get_settings(), profile_dir, _SOURCE)
    assert upscale_source(_SOURCE, "4k", row) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("unconfirmed", "catalogued"),
    [
        ("wire_reads_off", _OLD_WF),
        ("listing_throttled", _OLD_WF),
        ("unroutable", _OLD_WF),  # a newer workflow whose aspect slot is unmeasured
        ("unroutable", _WF),  # the same workflow, but the listing cannot confirm the aspect
        ("aspect_differs", _WF),  # the catalogued aspect is not the listed one
    ],
)
async def test_a_catalog_row_the_listing_did_not_confirm_keeps_the_menu_at_4k(
    monkeypatch: pytest.MonkeyPatch,
    profile_dir: Path,
    tmp_path: Path,
    unconfirmed: str,
    catalogued: str,
) -> None:
    """A billed 4K never goes direct on a workflow and aspect the listing did not confirm:
    the row may predate an extension (#1900)."""
    _catalog(workflow_id=catalogued)  # landscape
    settings = get_settings()
    replies = {
        "wire_reads_off": {},
        "listing_throttled": {"Zzl0ze": RateLimitError("throttled")},
        "unroutable": {"Zzl0ze": _frame("Zzl0ze", _listing(3))},
        "aspect_differs": {"Zzl0ze": _frame("Zzl0ze", _listing(1))},  # 9:16
    }[unconfirmed]
    if unconfirmed == "wire_reads_off":
        settings = settings.model_copy(update={"wire_reads": False})
    sent = _replies(monkeypatch, replies)

    result = await upscale_without_browser(
        settings=settings,
        profile_dir=profile_dir,
        media_id=_SOURCE,
        project_id=_PROJECT,
        scale="4k",
        out_path=tmp_path / "x.mp4",
    )

    assert result is None
    assert sent == ([] if unconfirmed == "wire_reads_off" else ["Zzl0ze"])  # no 4K read
    row = upscale_catalog_row(get_settings(), profile_dir, _SOURCE)
    assert upscale_source(_SOURCE, "4k", row) is None  # the download menu, with its quote


@pytest.mark.asyncio
async def test_a_newer_workflow_the_listing_cannot_route_keeps_the_menu_at_every_scale(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path
) -> None:
    """The listing names a newer workflow with an unmeasured aspect: the catalog's older
    workflow is never exported, at 0 credits either (#1900)."""
    _catalog(workflow_id=_OLD_WF)
    sent = _replies(monkeypatch, {"Zzl0ze": _frame("Zzl0ze", _listing(3)), "QZasKb": _GIF_REPLY})

    with patch.object(video_upscale, "upscale_source", wraps=upscale_source) as route:
        assert await _run(profile_dir, tmp_path) is None
    assert upscale_aspect_slot(route.call_args.args[2]) is None
    assert sent == ["Zzl0ze"]
    row = upscale_catalog_row(get_settings(), profile_dir, _SOURCE)
    assert upscale_source(_SOURCE, "270p", row) is None


@pytest.mark.asyncio
async def test_the_listed_aspect_wins_over_a_catalogued_one(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path
) -> None:
    """A row recorded without a requested aspect is catalogued 16:9; the listing measures it."""
    _catalog()  # landscape
    _replies(monkeypatch, {"Zzl0ze": _frame("Zzl0ze", _listing(1)), "QZasKb": _GIF_REPLY})

    assert await _run(profile_dir, tmp_path) is not None
    row = upscale_catalog_row(get_settings(), profile_dir, _SOURCE)
    assert upscale_source(_SOURCE, "270p", row) == (_SOURCE, _WF, "270p", 1)


@pytest.mark.asyncio
async def test_a_stale_catalog_row_at_4k_leaves_the_menu_path(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path
) -> None:
    """A billed 4K never goes direct on a stale catalogued workflow (#1900)."""
    _catalog(workflow_id=_OLD_WF)
    sent = _replies(monkeypatch, {"Zzl0ze": _frame("Zzl0ze", _listing(1))})

    assert await _run(profile_dir, tmp_path, scale="4k") is None
    assert sent == ["Zzl0ze"]
    row = upscale_catalog_row(get_settings(), profile_dir, _SOURCE)
    assert upscale_source(_SOURCE, "4k", row) is None  # the menu drives the current clip


def test_a_listed_row_lives_for_one_upscale_call_only(profile_dir: Path) -> None:
    """Under serve/MCP a clip extended later must not route on a remembered workflow."""
    with listed_row_scope(profile_dir, _SOURCE):
        remember_listed_row(profile_dir, _SOURCE, {"workflow_id": _WF, "aspect": "9:16"})
        assert catalog_workflow_id(upscale_catalog_row(get_settings(), profile_dir, _SOURCE))

    assert upscale_catalog_row(get_settings(), profile_dir, _SOURCE) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("workflow", "aspect"), [(_OLD_WF, "portrait"), (_WF, "landscape")])
async def test_a_gif_read_cannot_promote_a_listed_clip_to_direct_4k(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path, workflow: str, aspect: str
) -> None:
    """A menu export might be invisible to a later direct 4K check (#1929)."""
    from gflow_cli.data import queries

    _catalog(workflow_id=workflow, aspect=aspect)
    sent = _replies(monkeypatch, {"Zzl0ze": _frame("Zzl0ze", _listing(1)), "QZasKb": _GIF_REPLY})
    listed = {"workflow_id": _WF, "aspect": "9:16", "source": "listing"}
    snapshot = "SELECT * FROM assets WHERE flow_media_id = ?"
    with DataStore.open(get_settings().resolved_db_path()) as store:
        original = store.conn.execute(snapshot, (_SOURCE,)).fetchone()
        assert original is not None
        for scale in ("4k", "270p", "4k"):
            with (
                listed_row_scope(profile_dir, _SOURCE),
                patch.object(queries, "get_video_source", wraps=queries.get_video_source) as read,
                patch.object(video_upscale, "upscale_source", wraps=upscale_source) as route,
            ):
                saved = await _run(profile_dir, tmp_path, scale=scale)
                read.assert_called_once()
                media_id, requested, row = route.call_args.args
                assert (media_id, requested) == (_SOURCE, scale)
                assert listed.items() <= row.items()
                assert _flow_media_edit._listed_rows[profile_dir, _SOURCE] == listed
                if scale == "4k":
                    assert saved is None
                    assert upscale_source(_SOURCE, scale, row) is None
                else:
                    assert saved and Path(str(saved.target)).read_bytes() == _GIF
            assert not _flow_media_edit._listed_rows
            assert store.conn.execute(snapshot, (_SOURCE,)).fetchone() == original

    assert sent == ["Zzl0ze", "Zzl0ze", "QZasKb", "Zzl0ze"]


@pytest.mark.asyncio
async def test_an_uncatalogued_clip_at_4k_sends_no_upscale_read(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path
) -> None:
    sent = _replies(monkeypatch, {"Zzl0ze": _frame("Zzl0ze", _listing(2))})

    assert await _run(profile_dir, tmp_path, scale="4k") is None
    assert sent == []  # a listed clip keeps the menu at 4K, so the listing is not read


@pytest.mark.asyncio
async def test_a_saved_read_is_written_as_uncharged(
    monkeypatch: pytest.MonkeyPatch, profile_dir: Path, tmp_path: Path
) -> None:
    """A 0-credit read: nothing to reconcile; a failed save is a local path to fix."""
    seen: dict[str, object] = {}

    async def write(_target: object, _data: bytes, **kw: object) -> None:
        seen.update(kw)

    monkeypatch.setattr(video_upscale, "write_asset_async", write)
    _catalog()
    _replies(monkeypatch, {"QZasKb": _GIF_REPLY})

    assert await _run(profile_dir, tmp_path) is not None
    assert seen == {"charged": "no", "next_action": "fix_input"}
