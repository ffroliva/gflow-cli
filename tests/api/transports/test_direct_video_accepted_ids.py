"""#1701 on the direct route: once Flow accepts a video submit, every failure that ends the
run names the accepted media, may be charged, is never retried and asks for a reconcile.

The migrated composer gained this in #1698; the direct route is the default for an
uncapped video, so the same failure there must keep the same evidence.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from gflow_cli.api.submit_policy import DirectAttemptEnded, Indeterminate, note_finished
from gflow_cli.api.transports.batchexecute import UNUSUAL_ACTIVITY_REASON
from gflow_cli.api.transports.direct_http._gateway import SubmitAttempt
from gflow_cli.errors import AuthExpiredError, GFlowError, MediaDownloadError, NetworkError
from tests.api.transports.test_direct_http_gateway import _SPEC, FakeTokenSource
from tests.api.transports.test_direct_http_video import (
    _MEDIA,
    _MP4,
    _OMNI_T2V,
    _PROJECT,
    Flow,
    _as29s_sized,
    _client,
    _done,
    _error_frame,
    _frame,
    _happy,
    _offline,  # noqa: F401 - the autouse fixture that keeps every test off the network
    _record,
)

pytestmark = pytest.mark.asyncio

_STUB = _frame("jwpduf", [[_record(4, media=None)]])


async def _fails(tmp_path: Path, flow: Flow, **kwargs: Any) -> GFlowError:
    """Run one direct video through the client and return the error it ends with."""
    client, _ = _client(tmp_path, flow)
    with pytest.raises(GFlowError) as caught:
        await client.generate_video(req=_OMNI_T2V, project_id=_PROJECT, out_dir=tmp_path, **kwargs)
    assert flow.count("YhhmEf") == 1, "an accepted submit is never sent again"
    return caught.value


def _assert_accepted_evidence(err: GFlowError, *, charged: str = "maybe") -> None:
    problem = err.to_problem_details()
    assert problem["completed_media_ids"] == [_MEDIA]
    assert problem["charged"] == charged
    assert problem["next_action"] == "reconcile"
    assert err.retryable is False
    assert _MEDIA in err.detail
    assert _MEDIA in str(err)  # `video chain` and the human renderer copy str(exc)


def _closing_cookies(flow: Flow) -> Any:
    good = [{"name": "SID", "value": "sid-1", "domain": ".google.com"}]

    async def cookies(*_: Any) -> list[dict[str, str]]:
        if "YhhmEf" in flow.events:
            raise RuntimeError("Target page, context or browser has been closed")
        return good

    return cookies


async def test_poll_timeout_after_accept_names_the_accepted_media(tmp_path: Path) -> None:
    err = await _fails(tmp_path, _happy(jwpduf=[_STUB]), poll_timeout_s=0.0)
    _assert_accepted_evidence(err)


async def test_untyped_error_after_accept_names_the_accepted_media(tmp_path: Path) -> None:
    def explode(_started: object) -> None:
        raise RuntimeError("caller bookkeeping failed")

    err = await _fails(tmp_path, _happy(), on_started=explode)
    _assert_accepted_evidence(err)


async def test_closed_page_after_accept_names_the_accepted_media(tmp_path: Path) -> None:
    flow = _happy()
    client, _ = _client(tmp_path, flow)
    client.transport._page.context.cookies = _closing_cookies(flow)  # type: ignore[attr-defined]
    with pytest.raises(GFlowError) as caught:
        await client.generate_video(req=_OMNI_T2V, project_id=_PROJECT, out_dir=tmp_path)
    assert flow.count("YhhmEf") == 1
    assert caught.value.problem_type != "browser-session-closed"
    _assert_accepted_evidence(caught.value)


async def test_read_without_a_url_after_accept_names_the_accepted_media(tmp_path: Path) -> None:
    err = await _fails(tmp_path, _happy(as29s=[_done("as29s", url=None)]))
    _assert_accepted_evidence(err)


async def test_download_refused_after_accept_names_the_accepted_media(tmp_path: Path) -> None:
    err = await _fails(tmp_path, _happy(as29s=[_as29s_sized(len(_MP4) + 1)]))
    _assert_accepted_evidence(err)


async def test_download_http_error_after_accept_names_the_accepted_media(tmp_path: Path) -> None:
    flow = _happy()
    flow.download = lambda: httpx.Response(500)
    err = await _fails(tmp_path, flow)
    _assert_accepted_evidence(err, charged="yes")  # a finished clip: billed (#941)


async def test_a_refused_submit_names_no_media(tmp_path: Path) -> None:
    """Nothing was accepted, so there is nothing to reconcile by id."""
    near_miss = _error_frame("YhhmEf", UNUSUAL_ACTIVITY_REASON + "_V2")
    err = await _fails(tmp_path, _happy(YhhmEf=[near_miss]))
    assert "completed_media_ids" not in err.to_problem_details()


async def test_an_accepted_reply_without_a_media_id_names_none(tmp_path: Path) -> None:
    """A submit reply with no media id is unreadable (no generation record): it ends as a
    reconcile that is never retried, with no id invented."""
    no_media = _frame("YhhmEf", [[_record(6, media=None)]])
    err = await _fails(tmp_path, _happy(YhhmEf=[no_media], jwpduf=[_STUB]), poll_timeout_s=0.0)
    assert "completed_media_ids" not in err.to_problem_details()
    assert err.retryable is False
    assert err.resolved_next_action() == "reconcile"


async def test_the_happy_path_is_unchanged(tmp_path: Path) -> None:
    client, _ = _client(tmp_path, _happy())
    result = await client.generate_video(req=_OMNI_T2V, project_id=_PROJECT, out_dir=tmp_path)
    assert result.status.succeeded
    assert result.status.media_id == _MEDIA


# --- SubmitAttempt: each way an attempt can end once Flow accepted --------------------


def _sent_attempt(tmp_path: Path, accepted: str | None = _MEDIA) -> SubmitAttempt:
    attempt = SubmitAttempt(_SPEC, tmp_path, FakeTokenSource())
    attempt.sent = True  # past the billed write
    attempt.note_accepted(accepted, recover_hint="recover with `gflow data download <media-id>`")
    return attempt


async def _ended_by(attempt: SubmitAttempt, exc: BaseException) -> DirectAttemptEnded:
    with pytest.raises(DirectAttemptEnded) as ended:
        async with attempt:
            raise exc
    return ended.value


async def test_a_user_action_is_kept_while_the_media_is_named(tmp_path: Path) -> None:
    """A signed-out session past the accept still asks for reauth, and names the media."""
    ended = await _ended_by(_sent_attempt(tmp_path), AuthExpiredError(detail="signed out"))
    assert isinstance(ended.error, AuthExpiredError)
    problem = ended.error.to_problem_details()
    assert problem["next_action"] == "reauth"
    assert (problem["charged"], problem["completed_media_ids"]) == ("maybe", [_MEDIA])
    assert ended.error.retryable is False


async def test_an_ended_attempt_raised_inside_names_the_media(tmp_path: Path) -> None:
    inner = DirectAttemptEnded(
        Indeterminate(rpcid="as29s", cause="read failed"),
        error=NetworkError(detail="read failed", next_action="reconcile"),
    )
    attempt = _sent_attempt(tmp_path)
    with pytest.raises(DirectAttemptEnded) as ended:
        async with attempt:
            raise inner
    assert ended.value is inner
    assert inner.error is not None
    assert inner.error.to_problem_details()["completed_media_ids"] == [_MEDIA]


async def test_media_already_named_is_not_named_twice(tmp_path: Path) -> None:
    error = NetworkError(detail="read failed", next_action="reconcile")
    error.completed_media_ids = ["other-id"]
    ended = await _ended_by(_sent_attempt(tmp_path), error)
    assert ended.error is error
    assert error.completed_media_ids == ["other-id"]
    assert _MEDIA not in error.detail


async def test_without_an_accepted_id_nothing_is_added(tmp_path: Path) -> None:
    ended = await _ended_by(_sent_attempt(tmp_path, accepted=None), RuntimeError("boom"))
    assert ended.error is not None
    assert "completed_media_ids" not in ended.error.to_problem_details()
    assert "may be billed" not in ended.error.detail


async def test_a_cancellation_passes_through_unchanged(tmp_path: Path) -> None:
    attempt = _sent_attempt(tmp_path)
    with pytest.raises(asyncio.CancelledError):
        async with attempt:
            raise asyncio.CancelledError


async def test_a_known_charge_is_never_weakened_to_maybe() -> None:
    """A finished, billed clip reads ``yes`` (#941); marking it possibly billed keeps it."""
    billed = MediaDownloadError(detail="HTTP 500", media_id=_MEDIA, retryable=False)
    note_finished(billed, [_MEDIA], "")
    assert billed.charged == "yes"
    unknown = NetworkError(detail="read failed", charged="no")
    note_finished(unknown, [_MEDIA], "")
    assert unknown.charged == "maybe"
