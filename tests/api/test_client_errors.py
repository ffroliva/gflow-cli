"""Unit tests for provider error message extraction and redaction in FlowApiClient."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from gflow_cli.api.client import _extract_provider_error_message, _raise_for_non_retryable
from gflow_cli.errors import (
    AuthExpiredError,
    ContentPolicyError,
    RateLimitError,
    WireFormatError,
)
from gflow_cli.redaction import redact_sensitive_text


def test_extract_provider_error_message_shapes() -> None:
    """Test extracting error message across various provider JSON shapes."""
    # error.json.message
    body1 = '{"error": {"json": {"message": "Invalid auth token"}}}'
    assert _extract_provider_error_message(body1) == "Invalid auth token"

    # error.message
    body2 = '{"error": {"message": "Quota exceeded"}}'
    assert _extract_provider_error_message(body2) == "Quota exceeded"

    # error string
    body3 = '{"error": "Bad request format"}'
    assert _extract_provider_error_message(body3) == "Bad request format"

    # message string
    body4 = '{"message": "Resource not found"}'
    assert _extract_provider_error_message(body4) == "Resource not found"

    # detail string
    body5 = '{"detail": "Rate limit exceeded"}'
    assert _extract_provider_error_message(body5) == "Rate limit exceeded"

    # Non-JSON or empty
    assert _extract_provider_error_message("plain text error") is None
    assert _extract_provider_error_message("") is None
    assert _extract_provider_error_message("{}") is None


def test_redact_sensitive_text() -> None:
    """Verify secrets and signed URLs are redacted from free-text strings."""
    assert redact_sensitive_text("Bearer ya29.a0AfH6SMA") == "<redacted:secret>"
    assert (
        redact_sensitive_text("Error with SAPISIDHASH abc123def") == "Error with <redacted:secret>"
    )
    assert (
        redact_sensitive_text("File at https://storage.googleapis.com/f.png?signature=123")
        == "File at <redacted:url>"
    )
    assert redact_sensitive_text("Normal error message") == "Normal error message"


def test_raise_for_non_retryable_auth_expired() -> None:
    """Verify 401 extracts provider message and sets AuthExpiredError.detail."""
    resp = MagicMock(status=401)
    body = '{"error": {"message": "Session expired or token invalid: Bearer ya29.secret"}}'

    with pytest.raises(AuthExpiredError) as exc_info:
        _raise_for_non_retryable(resp, body, route="createProject")

    err = exc_info.value
    assert err.status == 401
    assert "Bearer" not in err.detail
    assert "<redacted:secret>" in err.detail
    assert "Session expired or token invalid:" in err.detail


def test_raise_for_non_retryable_rate_limit() -> None:
    """Verify 429 extracts provider message and sets RateLimitError.detail."""
    resp = MagicMock(status=429)
    body = '{"error": {"json": {"message": "Daily generation quota reached"}}}'

    with pytest.raises(RateLimitError) as exc_info:
        _raise_for_non_retryable(resp, body, route="batchGenerateImages")

    err = exc_info.value
    assert err.status == 429
    assert err.detail == "Daily generation quota reached"


def test_raise_for_non_retryable_content_policy() -> None:
    """Verify 400 with safety reason extracts provider message and sets detail."""
    resp = MagicMock(status=400)
    body = (
        '{"error": {"details": [{"reason": "PUBLIC_ERROR_UNSAFE_GENERATION"}]}, '
        '"message": "Prompt violates policy"}'
    )

    with pytest.raises(ContentPolicyError) as exc_info:
        _raise_for_non_retryable(resp, body, route="generateImage")

    err = exc_info.value
    assert "Prompt violates policy" in err.detail


def test_raise_for_non_retryable_wire_format() -> None:
    """Verify 4xx fallthrough extracts provider message and sets WireFormatError.detail."""
    resp = MagicMock(status=422)
    body = '{"error": {"message": "Invalid field value"}}'

    with pytest.raises(WireFormatError) as exc_info:
        _raise_for_non_retryable(resp, body, route="createProject")

    err = exc_info.value
    assert err.status == 422
    assert err.detail == "Invalid field value"


# --- #875: a retired labs tRPC route must not blame the payload or the prompt ---

#: The body Flow actually returned, captured 2026-09-20 on `gflow character list`
#: (profile denon82, healthy session) — HTTP 404 on `projectInitialData`, exit 7.
_RETIRED_BODY = (
    '{"error": {"json": {"message": "Flow RPCs have been deprecated and disabled. '
    'Flow has migrated to https://flow.google.com.", "code": -32004, '
    '"data": {"code": "NOT_FOUND", "httpStatus": 404, "path": "flow.projectInitialData"}}}}'
)


def test_retired_labs_rpc_does_not_tell_the_user_to_simplify_a_prompt() -> None:
    resp = MagicMock(status=404)

    with pytest.raises(WireFormatError) as exc_info:
        _raise_for_non_retryable(resp, _RETIRED_BODY, route="projectInitialData")

    hint = exc_info.value.remediation_hint
    # The three claims the class default makes, none of which this response supports:
    # the payload is fine, `character list` has no prompt, and Flow documents this
    # condition in the body we just classified.
    assert "simpler prompt" not in hint
    assert "Check request payload parameters" not in hint
    assert "File a bug" not in hint
    assert "projectInitialData" in hint
    assert "flow.google.com" in hint
    assert "character list" in hint
    assert "has not ported this read" not in hint
    assert "no working path today" not in hint
    assert "GFLOW_CLI_FLOW_HOST" not in hint


def test_retired_labs_rpc_is_detected_by_body_not_by_route_or_host() -> None:
    """A route we have never observed is covered the day Flow retires it."""
    resp = MagicMock(status=404)

    with pytest.raises(WireFormatError) as exc_info:
        _raise_for_non_retryable(resp, _RETIRED_BODY, route="someRouteWeHaveNeverSeen")

    assert "someRouteWeHaveNeverSeen" in exc_info.value.remediation_hint


def test_an_ordinary_4xx_keeps_the_class_default_remediation() -> None:
    """The hint is additive: nothing else changes shape."""
    resp = MagicMock(status=422)
    body = '{"error": {"message": "unprocessable"}}'

    with pytest.raises(WireFormatError) as exc_info:
        _raise_for_non_retryable(resp, body, route="commitWorkflow")

    assert "File a bug" in exc_info.value.remediation_hint
    assert exc_info.value.charged == "maybe"
    assert exc_info.value.resolved_next_action() == "reconcile"


def test_retired_labs_rpc_reports_charged_no_and_next_action_none() -> None:
    from gflow_cli.errors import is_retryable
    from gflow_cli.json_output import error_payload

    resp = MagicMock(status=404)

    with pytest.raises(WireFormatError) as exc_info:
        _raise_for_non_retryable(resp, _RETIRED_BODY, route="projectInitialData")

    err = exc_info.value
    assert err.charged == "no"
    assert err.resolved_next_action() == "none"
    assert not is_retryable(err)
    problem = err.to_problem_details()
    assert problem["charged"] == "no"
    assert problem["next_action"] == "none"
    assert error_payload(err)["error"]["retryable"] is False


def test_read_only_non_retired_4xx_reports_charged_no_and_fix_input() -> None:
    from gflow_cli.errors import is_retryable
    from gflow_cli.json_output import error_payload

    resp = MagicMock(status=404)

    with pytest.raises(WireFormatError) as exc_info:
        _raise_for_non_retryable(
            resp, '{"error": {"message": "not found"}}', route="getSceneWorkflows", read_only=True
        )

    err = exc_info.value
    assert err.charged == "no"
    assert err.resolved_next_action() == "fix_input"
    assert not is_retryable(err)
    assert error_payload(err)["error"]["retryable"] is False


@pytest.mark.asyncio
async def test_free_read_methods_report_charged_no_and_next_action_none() -> None:
    from unittest.mock import AsyncMock

    from gflow_cli.api.client import FlowApiClient, _unwrap_trpc
    from gflow_cli.config import Settings

    class _FakeResp:
        def __init__(self, status: int, body: str) -> None:
            self.status = status
            self.url = "https://labs.google/fx/api/trpc/flow.projectInitialData"
            self.headers: dict[str, str] = {}
            self._body = body

        async def text(self) -> str:
            return self._body

    def _client(status: int, body: str) -> FlowApiClient:
        resp = _FakeResp(status, body)
        req = MagicMock()
        req.get = AsyncMock(return_value=resp)
        page = MagicMock()
        page.request = req
        ctx = MagicMock()
        ctx.request = req
        c = FlowApiClient.__new__(FlowApiClient)
        c.settings = Settings(flow_host="auto")
        c._page = page
        c._page_queue = None
        c._context = ctx
        c._access_token = "ya29.test"
        c._access_token_exp = 9_999_999_999
        return c

    # 1. Retired 404 on _get_json (instructions list path -> get_agent_info)
    with pytest.raises(WireFormatError) as exc_get:
        await _client(404, _RETIRED_BODY).get_agent_info("00000000-0000-4000-8000-000000000001")
    assert exc_get.value.charged == "no"
    assert exc_get.value.resolved_next_action() == "none"

    # 2. Non-JSON 200 on _get_json
    with pytest.raises(WireFormatError) as exc_bad_json:
        await _client(200, "not-json")._get_json("https://labs.google/x", route_name="r")
    assert exc_bad_json.value.charged == "no"
    assert exc_bad_json.value.resolved_next_action() == "none"

    # 3. Retired 404, non-JSON 200, and non-dict JSON on fetch_project_listing (data sync --names)
    pid = "00000000-0000-4000-8000-000000000001"
    for status, body in [(404, _RETIRED_BODY), (200, "not-json"), (200, "[]")]:
        with pytest.raises(WireFormatError) as exc_listing:
            await _client(status, body).fetch_project_listing(pid)
        assert exc_listing.value.charged == "no"
        assert exc_listing.value.resolved_next_action() == "none"

    # 4. Malformed tRPC envelope in get_agent_info -> read_only=True
    with pytest.raises(WireFormatError) as exc_trpc:
        await _client(200, '{"unexpected": 1}').get_agent_info(pid)
    assert exc_trpc.value.charged == "no"
    assert exc_trpc.value.resolved_next_action() == "none"

    # 5. _unwrap_trpc default remains maybe/reconcile for writes; read_only=True sets no/none
    with pytest.raises(WireFormatError) as exc_write_trpc:
        _unwrap_trpc({"unexpected": 1})
    assert exc_write_trpc.value.charged == "maybe"
    assert exc_write_trpc.value.resolved_next_action() == "reconcile"

    with pytest.raises(WireFormatError) as exc_read_trpc:
        _unwrap_trpc({"unexpected": 1}, read_only=True)
    assert exc_read_trpc.value.charged == "no"
    assert exc_read_trpc.value.resolved_next_action() == "none"

    # 6. _workflow_primary_media_id runs during billed character timeout recovery -> maybe/reconcile
    with pytest.raises(WireFormatError) as exc_wf_trpc:
        await _client(200, '{"unexpected": 1}')._workflow_primary_media_id(pid, "wf-1")
    assert exc_wf_trpc.value.charged == "maybe"
    assert exc_wf_trpc.value.resolved_next_action() == "reconcile"
