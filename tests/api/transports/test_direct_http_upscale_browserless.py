"""Video upscale reads with no browser, and a clip resolved from the project listing (#1554).

Spike 2026-12-08 (``scripts/dev/spike_upscale_browserless_reads.py``): ``as29s``, ``QZasKb``,
``jwpduf`` answer with the profile's stored cookies and the shell's ``at``; ``Zzl0ze`` names a
clip's current workflow and, at ``record[5][6][1][0][4]``, the ``p0UkFb`` aspect slot.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from gflow_cli.api import flow_wire
from gflow_cli.api.flow_wire import WireFallbackReason, WireReadUnavailable
from gflow_cli.api.transports.direct_http._upscale import (
    UpscaleSource,
    browserless_upscale,
    listed_source_row,
)
from gflow_cli.api.transports.frame_builder import build_rpc_body
from gflow_cli.errors import RateLimitError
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
    _downloads,
    _reply,
)
from tests.api.transports.test_direct_http_video import _PROJECT, _PROJECT_UUID, _WF, _frame

_PROFILE_DIR = Path("profile_upscaler")


def _wire(monkeypatch: pytest.MonkeyPatch, flow: UpscaleFlow) -> None:
    """``flow_wire.read_text`` answered by ``flow`` (its own tests cover the HTTP)."""

    async def read_text(_profile: Path, rpcid: str, payload: list[Any]) -> str:
        body = build_rpc_body(rpcid, payload, "at")
        url = f"https://flow.google.com/b?rpcids={rpcid}&source-path=/"
        return flow(httpx.Request("POST", url, content=body)).text

    monkeypatch.setattr(flow_wire, "read_text", read_text)


async def _run(flow: UpscaleFlow, scale: str) -> bytes | None:
    source = UpscaleSource(_SOURCE, _WF, scale, 2)
    return await browserless_upscale(
        _PROFILE_DIR, source, _PROJECT, http_transport=httpx.MockTransport(flow)
    )


@pytest.mark.asyncio
async def test_the_270p_gif_is_read_with_no_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    flow = UpscaleFlow({"QZasKb": [_frame("QZasKb", [base64.b64encode(_GIF).decode()])]})
    _wire(monkeypatch, flow)

    assert await _run(flow, "270p") == _GIF
    assert flow.events == ["QZasKb"]


@pytest.mark.asyncio
async def test_the_720p_original_is_read_with_no_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    flow = UpscaleFlow({"as29s": [_reply("as29s", _WF, 3, url=_ORIG_URL, size=len(_MP4_720))]})
    _downloads(flow, _MP4_720)
    _wire(monkeypatch, flow)

    assert await _run(flow, "720p") == _MP4_720
    assert flow.events == ["as29s", "GET flow-content.google"]


@pytest.mark.asyncio
async def test_a_360p_clip_with_no_720p_export_needs_the_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The upscale needs a token: nothing is submitted here, the browser path takes over."""
    flow = UpscaleFlow(
        {
            "as29s": [_reply("as29s", _WF, 3, url=_ORIG_URL, size=len(_MP4_360))],
            "jwpduf": [_reply("jwpduf", _UP_720, 4)],
        }
    )
    _downloads(flow, _MP4_360)
    _wire(monkeypatch, flow)

    assert await _run(flow, "720p") is None
    assert flow.events == ["as29s", "GET flow-content.google", "jwpduf"]


@pytest.mark.asyncio
async def test_an_existing_1080p_export_is_downloaded_with_no_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    flow = UpscaleFlow(
        {
            "jwpduf": [_reply("jwpduf", _UP, 3)],
            "as29s": [_reply("as29s", _UP, 3, url=_UP_URL, size=len(_MP4_1080))],
        }
    )
    _downloads(flow, _MP4_1080)
    _wire(monkeypatch, flow)

    assert await _run(flow, "1080p") == _MP4_1080
    assert "p0UkFb" not in flow.events


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [4, 7])  # no export yet; a failed one is resubmitted
async def test_1080p_with_no_usable_export_needs_the_browser(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    flow = UpscaleFlow({"jwpduf": [_reply("jwpduf", _UP, status)]})
    _wire(monkeypatch, flow)

    assert await _run(flow, "1080p") is None
    assert flow.events == ["jwpduf"]


@pytest.mark.asyncio
async def test_a_wire_read_that_fails_hands_over_to_the_browser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def refused(*_a: object) -> str:
        raise WireReadUnavailable(WireFallbackReason.HTTP_401)

    monkeypatch.setattr(flow_wire, "read_text", refused)

    assert await _run(UpscaleFlow({}), "270p") is None


@pytest.mark.asyncio
async def test_a_running_export_is_read_once_and_left_to_the_browser_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The browser path polls it; a second 10-minute poll here would double the wait."""
    flow = UpscaleFlow({"jwpduf": [_reply("jwpduf", _UP, 2)] * 3})
    _wire(monkeypatch, flow)

    assert await _run(flow, "1080p") is None
    assert flow.events == ["jwpduf"]  # the existence check is the status read


@pytest.mark.asyncio
@pytest.mark.parametrize("scale", ["270p", "720p", "1080p"])
async def test_a_throttled_pre_check_leaves_the_browser_path_to_decide(
    scale: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Throttling on a read is unmeasured for the page's own requests: never fail here."""

    async def throttled(*_a: object) -> str:
        raise RateLimitError("throttled")

    monkeypatch.setattr(flow_wire, "read_text", throttled)

    assert await _run(UpscaleFlow({}), scale) is None


# --- Zzl0ze: the current workflow and the aspect slot of a clip the catalog lacks ---------

_OLD_WF = "11111111-2222-4333-8444-555555555555"


def _listing(slot: object, *, media: str = _SOURCE, model: str = "veo_3_1_t2v_lite") -> Any:
    def record(wf: str) -> list[Any]:
        details: list[Any] = [None] * 14
        details[6] = [None, [[model, 3, [5], None, slot, 1]]]
        return [wf, _PROJECT_UUID, media, None, None, details]

    entry = [media, None, None, [None, None, None, None, _WF]]
    return [[record(_OLD_WF), record(_WF)], [entry]]


@pytest.mark.parametrize(("slot", "aspect"), [(2, "16:9"), (1, "9:16")])
def test_the_listing_names_the_current_workflow_and_aspect(slot: int, aspect: str) -> None:
    row = {"workflow_id": _WF, "aspect": aspect, "source": "listing"}
    assert listed_source_row(_listing(slot), _SOURCE) == row
    # The wire's model keys, measured on a live listing (2026-12-08): Omni 1.2 Flash is
    # ``macaron_cookie_*``, an extension ``models/omni_*``, an upscale ``omni_upsampler_*``.
    for model in ("macaron_cookie_r2v_5s", "models/omni_1p5_pro_flow", "omni_upsampler_360p"):
        assert listed_source_row(_listing(slot, model=model), _SOURCE) == row


@pytest.mark.parametrize(
    "payload",
    [
        _listing(3),  # an aspect slot never measured (no square video exists to measure)
        _listing(None),
        _listing([2]),  # a changed shape: not a slot number
        _listing(True),  # a bool is not a slot number
        _listing(2, model="nano_banana_2"),  # an image: never sent to p0UkFb
        _listing(2, model=None),  # type: ignore[arg-type]
    ],
)
def test_a_listed_clip_without_a_measured_answer_is_unroutable(payload: Any) -> None:
    """The current workflow is still named, so a stale catalog row is never used (#1900)."""
    assert listed_source_row(payload, _SOURCE) == {"workflow_id": _WF, "source": "unroutable"}


@pytest.mark.parametrize(
    "payload",
    [
        _listing(2, media="99999999-2222-4333-8444-555555555555"),  # the clip is not listed
        None,
        json.loads("[]"),
    ],
)
def test_a_listing_that_does_not_name_the_clip_resolves_nothing(payload: Any) -> None:
    assert listed_source_row(payload, _SOURCE) is None
