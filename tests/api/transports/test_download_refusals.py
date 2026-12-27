"""#2279: a refused download link says why, is counted, and never says to generate again."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from gflow_cli import telemetry
from gflow_cli.api._flow_generation import (
    _guard_image_download,
    _validate_fife_final_url,
    _validate_fife_url,
)
from gflow_cli.api.submit_policy import CLIP_RECOVER_HINT, note_finished
from gflow_cli.api.transports import _agent_only_download, migrated_recover
from gflow_cli.api.transports._mc_multi_submit import _finish_variant
from gflow_cli.api.transports._ui_common import _is_allowed_download_host
from gflow_cli.api.transports.batchexecute import STATUS_DONE, GenerationRecord
from gflow_cli.api.transports.direct_http import _video as direct_video
from gflow_cli.api.transports.direct_http._image_layers import _validate_cdn_url
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.api.transports.ui_automation import UiAutomationTransport
from gflow_cli.errors import (
    GFlowError,
    MediaDownloadError,
    WireFormatError,
    free_read,
    is_retryable,
    legacy_exit_code_for,
)

BAD = "https://cdn.evil.example/asb/SECRET?Signature=SECRET"
CLIP = "clip-1"


def _clip(url: str | None = BAD) -> GenerationRecord:
    return GenerationRecord(
        workflow_id="w-1",
        project_id="p-1",
        media_id=CLIP,
        status=STATUS_DONE,
        video_url=url,
        poster_url=None,
        size_bytes=None,
    )


def _page(final_url: str = "") -> Any:
    response = MagicMock(status=200, url=final_url)
    response.body = AsyncMock(return_value=b"\x00\x00\x00\x18ftypmp42")
    page = MagicMock()
    page.request.get = AsyncMock(return_value=response)
    return page


async def _no_save(media_id: str, body: bytes) -> Path:
    raise AssertionError("a refused clip was stored")


async def _image_first_link(_tmp: Path) -> None:
    _guard_image_download(_validate_fife_url, BAD)


async def _image_redirect(_tmp: Path) -> None:
    _guard_image_download(_validate_fife_final_url, BAD)


async def _layer(_tmp: Path) -> None:
    _validate_cdn_url(BAD)


async def _flow_page_clip(_tmp: Path) -> None:
    await MigratedComposer.fetch_mp4(_page(), _clip())


async def _agent_source(_tmp: Path) -> None:
    await _agent_only_download.download_video(_page(), BAD, CLIP, _no_save)


async def _agent_redirect(_tmp: Path) -> None:
    source = "https://flow.google.com/asb/x"
    await _agent_only_download.download_video(_page(BAD), source, CLIP, _no_save)


async def _labs_redirect(tmp: Path) -> None:
    await UiAutomationTransport()._download_video(CLIP, tmp, _page(BAD))


async def _recovery(_tmp: Path) -> None:
    await migrated_recover._fetch_verified(_page(), url=BAD, expected=None, media_id=CLIP)


async def _direct_clip(_tmp: Path) -> None:
    async def read(rpcid: str, payload: object) -> str:
        return ""

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(direct_video, "original_video_url", lambda *_: BAD)
        async with httpx.AsyncClient() as client:
            await direct_video._fetch_clip(client, read, _clip())


IMAGE_SITES = [_image_first_link, _image_redirect, _layer]
CLIP_SITES = [
    _flow_page_clip,
    _agent_source,
    _agent_redirect,
    _labs_redirect,
    _recovery,
    _direct_clip,
]


@pytest.mark.parametrize("site", IMAGE_SITES + CLIP_SITES)
async def test_every_refusal_is_identified_counted_and_correctly_advised(
    site: Any, tmp_path: Path
) -> None:
    run = telemetry.begin_run()
    try:
        with pytest.raises(WireFormatError) as caught:
            await site(tmp_path)
        noted = telemetry._take_run_facts()
    finally:
        telemetry.end_run(run)
    problem = caught.value.to_problem_details()
    assert problem.get("reason") == "host-not-listed"
    assert noted == [("crash", "download-refused host-not-listed")]
    assert "cdn.evil.example" in str(caught.value)  # users report the host
    assert "SECRET" not in f"{caught.value} {json.dumps(problem)}"
    advice = caught.value.remediation
    assert "is in your Flow project" in advice
    assert "host-not-listed" in advice and "/issues" in advice
    assert "simpler prompt" not in advice and "data download" not in advice
    assert legacy_exit_code_for(caught.value) == 7
    assert is_retryable(caught.value) is False


@pytest.mark.parametrize("site", CLIP_SITES)
async def test_a_refused_clip_is_named(site: Any, tmp_path: Path) -> None:
    with pytest.raises(WireFormatError) as caught:
        await site(tmp_path)
    assert caught.value.operation_id == CLIP
    assert CLIP in caught.value.remediation


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("http://lh3.google.com/x", "not-https"),
        ("data:image/png;base64,AAAA", "not-https"),
        ("https://[bad/x", "malformed-link"),
        ("https:///x", "malformed-link"),
        ("", "malformed-link"),
        ("https://127.0.0.1\\.google/x", "malformed-link"),
        ("https://127.0.0.1/x", "host-not-listed"),
    ],
)
@pytest.mark.parametrize("check", ["image", "redirect", "layer", "clip"])
async def test_the_reason_names_the_fault(check: str, url: str, reason: str) -> None:
    with pytest.raises(WireFormatError) as caught:
        if check == "image":
            _guard_image_download(_validate_fife_url, url)
        elif check == "redirect":
            _guard_image_download(_validate_fife_final_url, url)
        elif check == "layer":
            _validate_cdn_url(url)
        else:
            await _agent_only_download.download_video(_page(), url, CLIP, _no_save)
    assert caught.value.to_problem_details().get("reason") == reason


@pytest.mark.parametrize(
    "url", ["https://lh3.google.com/rd-asb/x=s0", "https://lh3.googleusercontent.com/gg-dl/x"]
)
def test_the_first_image_link_may_be_on_the_image_hosts_a_redirect_may_end_on(url: str) -> None:
    _validate_fife_url(url)
    _validate_cdn_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://lh3.google.com.evil.test/x",
        "https://lh3.googleusercontent.com.evil.test/x",
        "https://lh3.google.com@evil.test/x",  # userinfo that looks like the host
        "https://evil.test\\@lh3.google.com/x",
        "https://lh3.google.com\\.evil.test/x",
        "https://lh3.google.com./x",
        "https://x.lh3.google.com/x",
        "https://lh4.google.com/x",
        "https://lh4.googleusercontent.com/x",
        "http://lh3.google.com/x",
        "https://google/x",
        "https://www.google.com/x",
        "https://storage.googleapis.com/x",
    ],
)
def test_the_first_image_link_accepts_nothing_else(url: str) -> None:
    with pytest.raises(ValueError, match="(?i)refusing"):
        _validate_fife_url(url)
    with pytest.raises(WireFormatError):
        _validate_cdn_url(url)


def test_the_clip_check_is_not_widened() -> None:
    assert _is_allowed_download_host("https://storage.googleapis.com/x")
    assert not _is_allowed_download_host("https://other.google/x")  # an image host only


async def test_the_route_wrapper_keeps_the_reason_and_the_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def refused(page: Any, **_kw: Any) -> None:
        await _recovery(tmp_path)

    monkeypatch.setattr(migrated_recover, "read_clip", refused)
    with pytest.raises(MediaDownloadError) as caught:
        await MigratedComposer.clip_bytes(_page(), _clip(url=None))
    assert caught.value.to_problem_details().get("reason") == "host-not-listed"
    assert "cdn.evil.example" in str(caught.value)
    assert "data download" not in caught.value.remediation
    assert caught.value.charged == "yes"


async def test_a_refused_variant_names_the_reason() -> None:
    item, error = await _finish_variant(
        MigratedComposer(),
        _page(),
        _clip(),
        project_id="p-1",
        quoted_credits=None,
        save=_no_save,
        download=True,
    )
    assert isinstance(error, WireFormatError)
    assert item.download_error == "WireFormatError: download failed (host-not-listed)"


async def test_the_accepted_clip_note_does_not_repeat_the_same_check(tmp_path: Path) -> None:
    with pytest.raises(WireFormatError) as caught:
        await _direct_clip(tmp_path)
    note_finished(caught.value, [CLIP], CLIP_RECOVER_HINT)
    assert CLIP in caught.value.detail
    assert "data download" not in caught.value.detail


async def test_a_free_read_does_not_turn_a_refusal_into_a_retry(tmp_path: Path) -> None:
    with pytest.raises(WireFormatError) as caught, free_read():
        await _recovery(tmp_path)
    problem = caught.value.to_problem_details()
    assert (problem["charged"], problem["next_action"]) == ("no", "none")
    assert is_retryable(caught.value) is False


# --- counting -------------------------------------------------------------------------------


@pytest.fixture
def tele_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    monkeypatch.delenv("GFLOW_CLI_TELEMETRY", raising=False)
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)
    telemetry.killed.cache_clear()
    yield tmp_path
    telemetry.killed.cache_clear()


def _report() -> dict[str, Any]:
    return telemetry.build_report(telemetry.iso_week())


def _refuse(url: str) -> None:
    with pytest.raises(GFlowError):
        _guard_image_download(_validate_fife_url, url)


@pytest.mark.usefixtures("tele_home")
def test_two_refused_downloads_in_one_run_count_once() -> None:
    _refuse(BAD)
    _refuse("http://other.example/x")
    telemetry.record("cli", "image t2i", [], "7", 1.0)
    telemetry.record("cli", "image t2i", [], "0", 1.0)  # the next run refused nothing
    report = _report()
    assert report["crashes"] == {"cli": {"download-refused host-not-listed": 1}}
    assert "example" not in json.dumps(report)


@pytest.mark.usefixtures("tele_home")
async def test_a_queued_job_s_refusals_count_once_as_mcp() -> None:
    from gflow_cli.worker.daemon import run_counted

    async def job() -> None:
        await asyncio.gather(*(asyncio.to_thread(_refuse, BAD) for _ in range(2)))

    await run_counted(job())
    assert _report()["crashes"] == {"mcp": {"download-refused host-not-listed": 1}}


@pytest.mark.usefixtures("tele_home")
async def test_an_mcp_tool_s_refusal_is_returned_and_counts_as_mcp() -> None:
    from gflow_cli.mcp.tools import _guarded

    async def gflow_probe() -> dict[str, Any]:
        _guard_image_download(_validate_fife_url, BAD)
        return {}

    result = await _guarded(gflow_probe)()
    assert result["error"]["reason"] == "host-not-listed"
    assert _report()["crashes"] == {"mcp": {"download-refused host-not-listed": 1}}


@pytest.mark.usefixtures("tele_home")
@pytest.mark.parametrize("check", [_validate_fife_url, _validate_fife_final_url])
def test_a_refusal_the_caller_swallows_is_still_counted(check: Any) -> None:
    """The character image fetch drops the bare ``ValueError`` and carries on."""
    with pytest.raises(ValueError, match="(?i)refusing"):
        check(BAD)
    telemetry.record("cli", "character create", [], "0", 1.0)
    assert _report()["crashes"] == {"cli": {"download-refused host-not-listed": 1}}
