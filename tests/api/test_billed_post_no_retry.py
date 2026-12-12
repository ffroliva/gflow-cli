"""A billed POST is sent once, never replayed on a 5xx or 429 (#1260).

``extend_video`` and ``upsample_image`` carry a single-use reCAPTCHA token in their body.
A 5xx can arrive after Flow accepted the job, so replaying the same body either re-bills
or is refused for the spent token. #1010 already made the page-owned image submit single
shot; these are the credit-billed POSTs that go through ``_post_json``.

The tests drive the real ``_post_json`` against a fake page, so they see the requests Flow
would see, not a mock of the method.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
import structlog
from playwright.async_api import Error as PwError
from playwright.async_api import TimeoutError as PwTimeout

import gflow_cli.api._flow_session as session_mod
from gflow_cli.api import routes
from gflow_cli.api._retry import MAX_ATTEMPTS, _make_retrying  # pyright: ignore[reportPrivateUsage]
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.credit_cap import CreditBudget, account_failed_spend
from gflow_cli.api.image_upscale import TargetResolution
from gflow_cli.api.transports.migrated_composer import attach_submit_evidence
from gflow_cli.api.video import GenerateVideoRequest, Mode, VideoResult
from gflow_cli.config import Settings
from gflow_cli.diagnostics import IncidentRecorder
from gflow_cli.errors import (
    EXIT_CODE_MAP,
    AuthExpiredError,
    BrowserSessionClosedError,
    ContentPolicyError,
    GFlowError,
    NetworkError,
    RateLimitError,
    RpcResponseUnavailableError,
)
from gflow_cli.json_output import error_payload
from gflow_cli.mcp.tools import _gflow_error_dict  # pyright: ignore[reportPrivateUsage]
from gflow_cli.observability import emit_error_event
from gflow_cli.telemetry import crash_key
from gflow_cli.worker.daemon import _error_payload_for  # pyright: ignore[reportPrivateUsage]

_M = "3f4272fd-2897-4621-b0cd-0fb9576758d3"
_P = "0b6d3c1e-5a4f-4c2b-9e7d-1a2b3c4d5e6f"
_S = "9c8b7a6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"
_LISTING = Path(__file__).parent / "fixtures" / "project_initial_data_extend_models.json"
_PRIVATE_DETAIL = "synthetic-private-submit-sentinel"


class _Resp:
    def __init__(self, status: int) -> None:
        self.status = status
        self.headers: dict[str, str] = {}

    async def text(self) -> str:
        return "{}"


class _Request:
    """Answers each POST with the next status; the last one repeats."""

    def __init__(self, *statuses: int) -> None:
        self.statuses = list(statuses)
        self.posted: list[str] = []

    async def post(self, url: str, **_: Any) -> _Resp:
        self.posted.append(url)
        return _Resp(self.statuses[min(len(self.posted), len(self.statuses)) - 1])


class _Page:
    def __init__(self, *statuses: int) -> None:
        self.request = _Request(*statuses)
        self.url = "https://labs.google/fx/tools/flow"


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *statuses: int) -> tuple[Any, _Page]:
    monkeypatch.setattr(
        session_mod,
        "post_with_retry",
        lambda **kw: _make_retrying(wait_seconds=lambda _: 0, **kw).__aiter__(),
    )
    page = _Page(*statuses)
    c: Any = FlowApiClient(profile_dir=tmp_path / "prof")
    c._ensure_access_token = AsyncMock(return_value="ya29.fake")
    c._checkout_page = AsyncMock(return_value=page)
    c._checkin_page = lambda _page: None
    c._request_headers = AsyncMock(return_value={})
    c._mint_recaptcha_token = AsyncMock(return_value="tok-single-use")
    c._page = page
    return c, page


async def test_a_billed_post_is_sent_once_on_a_5xx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, page = _client(tmp_path, monkeypatch, 503)
    with pytest.raises(NetworkError) as caught:
        await c._post_json(routes.EXTEND_VIDEO, {"a": 1}, route_name="x", billed=True)
    assert len(page.request.posted) == 1
    assert caught.value.charged == "maybe"
    assert caught.value.next_action == "reconcile"  # check before re-running, never auto-retry
    assert caught.value.retryable is False
    hint = caught.value.to_problem_details()["remediation_hint"]
    assert "try again" not in hint.lower()  # the class default would invite a re-bill


async def test_a_billed_post_is_sent_once_on_a_429(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, page = _client(tmp_path, monkeypatch, 429)
    with pytest.raises(RateLimitError):
        await c._post_json(
            routes.EXTEND_VIDEO,
            {"a": 1},
            route_name="batchAsyncGenerateVideoExtendVideo",
            billed=True,
        )
    assert len(page.request.posted) == 1


async def test_a_billed_post_resends_once_after_a_401_but_never_retries_the_5xx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The 401 resend is kept (refused at auth, nothing billed); the resend is billed too,
    # so its 5xx must not be retried with the same single-use token.
    c, page = _client(tmp_path, monkeypatch, 401, 503)
    with pytest.raises(NetworkError) as caught:
        await c._post_json(
            routes.EXTEND_VIDEO,
            {"a": 1},
            route_name="batchAsyncGenerateVideoExtendVideo",
            billed=True,
        )
    assert len(page.request.posted) == 2
    assert caught.value.next_action == "reconcile"


async def test_an_unbilled_post_still_retries_a_5xx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, page = _client(tmp_path, monkeypatch, 503)
    with pytest.raises(NetworkError):
        await c._post_json(routes.CHECK_VIDEO_STATUS, {"a": 1}, route_name="poll")
    assert len(page.request.posted) == MAX_ATTEMPTS


async def test_extend_video_is_sent_once_on_a_5xx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    c, page = _client(tmp_path, monkeypatch, 503)
    c.fetch_project_listing = AsyncMock(return_value=json.loads(_LISTING.read_text("utf-8")))
    with pytest.raises(NetworkError):
        await c.extend_video(
            media_id=_M, project_id=_P, scene_id=_S, position=1, prompt="the wave recedes"
        )
    assert page.request.posted == [routes.EXTEND_VIDEO]


async def test_upsample_image_is_sent_once_on_a_5xx(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, page = _client(tmp_path, monkeypatch, 503)
    with pytest.raises(NetworkError):
        await c.upsample_image(
            media_id=_M,
            project_id=_P,
            target_resolution=TargetResolution.RES_2K,
            out_path=tmp_path / "out.png",
        )
    assert page.request.posted == [routes.UPSAMPLE_IMAGE]


class _RaisingRequest(_Request):
    """Every POST raises a Playwright engine error after being counted as sent (#1274)."""

    def __init__(self, exc: BaseException) -> None:
        super().__init__()
        self.exc = exc

    async def post(self, url: str, **_: Any) -> _Resp:
        self.posted.append(url)
        raise self.exc


@pytest.mark.parametrize(
    "exc",
    [PwTimeout("Timeout 30000ms exceeded"), PwError("net::ERR_CONNECTION_RESET")],
    ids=["timeout", "reset"],
)
async def test_a_billed_post_engine_error_is_sent_once_and_asks_to_reconcile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: BaseException
) -> None:
    c, page = _client(tmp_path, monkeypatch)
    page.request = _RaisingRequest(exc)
    with pytest.raises(NetworkError) as caught:
        await c._post_json(routes.EXTEND_VIDEO, {"a": 1}, route_name="x", billed=True)
    assert len(page.request.posted) == 1
    assert _exit_code_for(caught.value) == 6  # not the catch-all exit 1
    assert caught.value.charged == "maybe"
    assert caught.value.next_action == "reconcile"
    assert caught.value.retryable is False
    # The cause's first line is kept; Playwright's multi-line call log is not.
    assert caught.value.detail == f"{type(exc).__name__} on a billed request ({exc}); not resent"
    hint = caught.value.to_problem_details()["remediation_hint"]
    assert "check the project in flow" in hint.lower()


async def test_a_billed_post_detail_keeps_only_the_first_line_of_the_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, page = _client(tmp_path, monkeypatch)
    page.request = _RaisingRequest(PwError("net::ERR_CONNECTION_RESET\nCall log:\n  - POST ..."))
    with pytest.raises(NetworkError) as caught:
        await c._post_json(routes.EXTEND_VIDEO, {"a": 1}, route_name="x", billed=True)
    assert caught.value.detail == (
        "Error on a billed request (net::ERR_CONNECTION_RESET); not resent"
    )


async def test_a_billed_token_fetch_timeout_posts_nothing_and_is_not_a_reconcile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Nothing reached Flow, so "Flow may have accepted this" would be false.
    c, page = _client(tmp_path, monkeypatch)
    c._request_headers = AsyncMock(side_effect=PwTimeout("Timeout 30000ms exceeded"))
    with pytest.raises(PwTimeout):
        await c._post_json(routes.EXTEND_VIDEO, {"a": 1}, route_name="x", billed=True)
    assert page.request.posted == []


async def test_an_unbilled_post_engine_error_still_retries_and_surfaces_raw(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c, page = _client(tmp_path, monkeypatch)
    page.request = _RaisingRequest(PwTimeout("Timeout 30000ms exceeded"))
    with pytest.raises(PwTimeout):
        await c._post_json(routes.CHECK_VIDEO_STATUS, {"a": 1}, route_name="poll")
    assert len(page.request.posted) == MAX_ATTEMPTS


def _exit_code_for(err: Exception) -> int:
    """Mirror the CLI's EXIT_CODE_MAP isinstance walk."""
    return next((code for cls, code in EXIT_CODE_MAP.items() if isinstance(err, cls)), 1)


async def test_upsample_closed_browser_stays_a_reconcile_not_a_retryable_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CodeRabbit on #1278: upsample_image's boundary re-wrapped any error whose message
    names a closed target as BrowserSessionClosedError (retry, which invites a re-bill). The
    billed reconcile error carries that text in its detail, so it must survive the boundary."""
    c, page = _client(tmp_path, monkeypatch)
    page.request = _RaisingRequest(PwError("Target page, context or browser has been closed"))
    c._capture_incident = AsyncMock()
    with pytest.raises(NetworkError) as caught:
        await c.upsample_image(
            media_id=_M,
            project_id=_P,
            target_resolution=TargetResolution.RES_2K,
            out_path=tmp_path / "out.png",
        )
    assert page.request.posted == [routes.UPSAMPLE_IMAGE]
    assert caught.value.next_action == "reconcile"
    assert _exit_code_for(caught.value) == 6
    c._capture_incident.assert_awaited_once()  # the incident is still staged


def _assert_accepted_submit_envelopes(
    error: GFlowError, *, ids: list[str], action: str, docs_topic: str
) -> None:
    cli, mcp, worker = (
        error_payload(error)["error"],
        _gflow_error_dict(error),
        _error_payload_for(error),
    )
    for envelope in (cli, mcp, worker):
        assert envelope["type"] == error.problem_type
        assert envelope["completed_media_ids"] == ids
        assert (envelope["charged"], envelope["retryable"], envelope["next_action"]) == (
            "maybe",
            False,
            action,
        )
        assert _PRIVATE_DETAIL not in repr(envelope)
    assert cli["docs"] == worker["docs"] == f"gflow docs {docs_topic}"
    assert mcp["docs"] == f"gflow://docs/{docs_topic}"


@pytest.mark.parametrize(
    ("error_type", "message", "wrapper_type", "exit_code", "problem_type", "docs_topic"),
    [
        # Never BrowserSessionClosedError: library callers recreate the client and retry
        # on that class (docs/DEBUGGING.md), which would resubmit an accepted video.
        (PwError, f"Target closed: {_PRIVATE_DETAIL}", GFlowError, 1, "about:blank", "errors"),
        (RuntimeError, _PRIVATE_DETAIL, GFlowError, 1, "about:blank", "errors"),
    ],
    ids=["target-closed", "runtime"],
)
async def test_generate_video_preserves_accepted_ids_and_original_incident(
    tmp_path: Path,
    error_type: type[Exception],
    message: str,
    wrapper_type: type[GFlowError],
    exit_code: int,
    problem_type: str,
    docs_topic: str,
) -> None:
    error = error_type(message)
    ids = ["accepted-1", "accepted-2"]

    class FailingTransport:
        def __init__(self) -> None:
            self.calls = 0

        async def generate_video(self, **_: Any) -> VideoResult:
            self.calls += 1
            attach_submit_evidence(error, quoted_credits=3, started_ids=ids)
            raise error

    transport = FailingTransport()
    settings = Settings(home=tmp_path, incident_capture=True)
    recorder = IncidentRecorder(settings)
    client = FlowApiClient(profile_dir=tmp_path / "profile", settings=settings)
    client.transport = transport  # type: ignore[assignment]
    client._recorder = recorder
    assert recorder.should_capture(error)
    with pytest.raises(wrapper_type) as caught:
        await client.generate_video(
            req=GenerateVideoRequest(prompt="a wave recedes", mode=Mode.T2V), project_id=_P
        )
    assert transport.calls == 1
    wrapped = caught.value
    assert type(wrapped) is wrapper_type
    assert wrapped.__cause__ is error
    assert "accepted-1, accepted-2" in str(wrapped.detail)  # the console prints detail, not ids
    assert wrapped.problem_type == problem_type
    assert error_payload(wrapped)["error"]["exit_code"] == exit_code
    _assert_accepted_submit_envelopes(wrapped, ids=ids, action="reconcile", docs_topic=docs_topic)

    ref = wrapped.incident_ref
    assert ref is not None and ref.path is not None
    assert ref is getattr(error, "incident_ref", None)
    await recorder.finalize_all(close_ok=True)
    manifest = json.loads((ref.path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["error"]["class"] == error_type.__name__
    assert manifest["fingerprint"] == crash_key(error)
    assert manifest["fingerprint"].startswith(f"{error_type.__name__} <- ")
    assert "api._flow_generation:" in manifest["fingerprint"]
    assert _PRIVATE_DETAIL not in repr(manifest)

    budget = CreditBudget(10)
    assert account_failed_spend(budget, wrapped) == ids
    assert budget.remaining == 7

    with structlog.testing.capture_logs() as events:
        emit_error_event(structlog.get_logger(), wrapped, cli_command="video t2v")
    (event,) = events
    assert event["event"] == "error_raised"
    assert event["problem"]["completed_media_ids"] == ids
    assert event["problem"]["next_action"] == "reconcile"
    assert _PRIVATE_DETAIL not in repr(event)


async def test_accepted_submit_ids_keep_only_nonblank_strings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = _client(tmp_path, monkeypatch)
    error = RuntimeError(_PRIVATE_DETAIL)
    error.completed_media_ids = (  # type: ignore[attr-defined]
        "accepted-1",
        42,
        "",
        " \t",
        "has space",
        "accepted-2",
    )

    with pytest.raises(GFlowError) as caught:
        await client._raise_with_incident(error, phase="poll")

    assert caught.value.completed_media_ids == ["accepted-1", "accepted-2"]


@pytest.mark.parametrize(
    "ids",
    ["accepted", {"media_id": "accepted"}, {"accepted"}, [None, 42, "", " \t", "has space"]],
    ids=["string", "mapping", "set", "invalid-members"],
)
async def test_target_closed_with_unusable_ids_is_never_reported_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ids: object
) -> None:
    # #1274/#1658: any truthy completed_media_ids is evidence of a possible charge, even
    # when no id survives the filter, so the close must not read as a retryable one.
    client, _ = _client(tmp_path, monkeypatch)
    error = PwError("Target closed")
    error.completed_media_ids = ids  # type: ignore[attr-defined]

    with pytest.raises(PwError) as caught:
        await client._raise_with_incident(error, phase="poll")

    assert caught.value is error


@pytest.mark.parametrize("ids", [None, []], ids=["absent", "empty"])
async def test_target_closed_without_valid_submit_evidence_stays_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ids: object
) -> None:
    client, _ = _client(tmp_path, monkeypatch)
    error = PwError("Target closed")
    if ids is not None:
        error.completed_media_ids = ids  # type: ignore[attr-defined]

    with pytest.raises(BrowserSessionClosedError) as caught:
        await client._raise_with_incident(error, phase="poll")

    envelope = error_payload(caught.value)["error"]
    assert (envelope["retryable"], envelope["next_action"]) == (True, "retry")
    assert "completed_media_ids" not in envelope


@pytest.mark.parametrize(
    ("error_type", "action", "docs_topic"),
    [
        (AuthExpiredError, "reauth", "authentication"),
        (ContentPolicyError, "fix_input", "user-guide"),
    ],
)
async def test_closed_target_keeps_accepted_submit_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_type: type[AuthExpiredError | ContentPolicyError],
    action: str,
    docs_topic: str,
) -> None:
    client, _ = _client(tmp_path, monkeypatch)
    client._capture_incident = AsyncMock()
    error = error_type("Target closed")
    attach_submit_evidence(error, quoted_credits=None, started_ids=["accepted"])
    with pytest.raises(error_type) as caught:
        await client._raise_with_incident(error, phase="poll")
    assert caught.value is error
    _assert_accepted_submit_envelopes(
        caught.value, ids=["accepted"], action=action, docs_topic=docs_topic
    )
    client._capture_incident.assert_awaited_once_with(error, phase="poll")


@pytest.mark.parametrize("error_type", [AuthExpiredError, ContentPolicyError])
async def test_typed_target_closed_keeps_existing_submit_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_type: type[GFlowError],
) -> None:
    client, _ = _client(tmp_path, monkeypatch)
    error = error_type("Target closed")
    error.completed_media_ids = ["accepted\n"]
    with pytest.raises(error_type) as caught:
        await client._raise_with_incident(error, phase="poll")
    assert caught.value is error


async def test_closed_target_keeps_a_reconcile_by_class_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write whose outcome is unknown reconciles by class (retryable is never set on the
    instance); a closed-target detail must not turn it into a retryable close (#1274)."""
    client, _ = _client(tmp_path, monkeypatch)
    client._capture_incident = AsyncMock()
    error = RpcResponseUnavailableError(detail="write: Target closed")
    with pytest.raises(RpcResponseUnavailableError) as caught:
        await client._raise_with_incident(error, phase="poll")
    assert caught.value is error
    assert caught.value.next_action == "reconcile"


@pytest.mark.parametrize("sent", [False, True], ids=["presubmit", "sent_true"])
async def test_target_closed_inside_nothing_submitted_preserves_charged_no_1968(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: bool
) -> None:
    """#1968: a raw TargetClosedError inside nothing_submitted keeps charged='no' when wrapped."""
    from gflow_cli.errors import nothing_submitted

    client, _ = _client(tmp_path, monkeypatch)
    try:
        with nothing_submitted(sent=lambda: sent):
            raise PwError("Target closed")
    except PwError as exc:
        error = exc

    with pytest.raises(BrowserSessionClosedError) as caught:
        await client._raise_with_incident(error, phase="image_generation")

    envelope = error_payload(caught.value)["error"]
    assert envelope["charged"] == ("maybe" if sent else "no")
    assert envelope["next_action"] == "retry"
    assert envelope["retryable"] is True
