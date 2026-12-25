"""Centralized MCP tool error funnel (issue #473).

Raw exception text must never reach an MCP client: an unexpected exception
gets a masked RFC-9457 envelope (exception class name only — messages can
embed filesystem paths, profile names, or token text) while the real message
goes to the server-side log. GFlowErrors keep their structured
problem-details envelope. Every registered tool routes through the funnel.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

CANARY = "SECRET token=abc123 at /home/victim/profile_default"


def test_every_registered_tool_is_guarded(mcp_server: Any) -> None:
    """The funnel only works if EVERY tool routes through it — a new tool
    registered without the guard reverts to the framework's raw str(exc)."""
    tools = mcp_server._tool_manager._tools
    unguarded = [
        name for name, tool in tools.items() if not getattr(tool.fn, "__gflow_guarded__", False)
    ]
    assert unguarded == [], f"tools bypassing the error funnel: {unguarded}"


@pytest.mark.asyncio
async def test_unexpected_exception_is_masked(mcp_server: Any) -> None:
    tool = mcp_server._tool_manager._tools["gflow_list_tools"]
    with patch("gflow_cli.tools.registry.iter_tools", side_effect=RuntimeError(CANARY)):
        result = await tool.fn()
    assert result["status"] == "error"
    dumped = json.dumps(result)
    assert CANARY not in dumped
    assert "victim" not in dumped
    # The class name IS safe and useful for a bug report.
    assert "RuntimeError" in result["error"]["detail"]
    assert result["error"]["status"] == 500
    assert result["error"]["retryable"] is False
    # Same key set as the GFlowError envelope — clients see ONE schema.
    assert result["error"]["message"] == result["error"]["detail"]


@pytest.mark.asyncio
async def test_gflow_error_keeps_structured_envelope(mcp_server: Any) -> None:
    from gflow_cli.errors import ConfigurationError

    tool = mcp_server._tool_manager._tools["gflow_list_tools"]
    with patch(
        "gflow_cli.tools.registry.iter_tools",
        side_effect=ConfigurationError("bad setting"),
    ):
        result = await tool.fn()
    assert result["status"] == "error"
    assert result["error"]["title"] == ConfigurationError.title
    assert "retryable" in result["error"]
    assert "ConfigurationError" in result["error"]["message"]


@pytest.mark.asyncio
async def test_list_projects_gflow_error_reaches_the_funnel(mcp_server: Any, tmp_path: Any) -> None:
    """The tool's old inner `except Exception` swallowed GFlowErrors into a
    masked string — a DataStoreError must keep its structured envelope."""
    from gflow_cli.errors import DataStoreError

    tool = mcp_server._tool_manager._tools["gflow_list_projects"]
    with (
        patch("gflow_cli.mcp.tools.list_projects", side_effect=DataStoreError("schema drift")),
        patch(
            "gflow_cli.mcp.tools.get_settings",
            return_value=MagicMock(resolved_db_path=lambda: tmp_path / "gflow.db"),
        ),
    ):
        result = await tool.fn()
    assert result["status"] == "error"
    assert result["error"]["title"] == DataStoreError.title
    assert "retryable" in result["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("region", ["nothing_submitted", "free_read", "sent_true", "unmarked"])
async def test_guarded_untyped_exception_charged_propagation_1968(
    mcp_server: Any, region: str
) -> None:
    """#1968: @_guarded reports charged='no' when marked by nothing_submitted / free_read."""
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    from gflow_cli.errors import free_read, nothing_submitted

    def _boom() -> Any:
        if region == "nothing_submitted":
            with nothing_submitted():
                raise PlaywrightTimeoutError(CANARY)
        if region == "free_read":
            with free_read():
                raise PlaywrightTimeoutError(CANARY)
        if region == "sent_true":
            with nothing_submitted(sent=lambda: True):
                raise PlaywrightTimeoutError(CANARY)
        raise PlaywrightTimeoutError(CANARY)

    tool = mcp_server._tool_manager._tools["gflow_list_tools"]
    with patch("gflow_cli.tools.registry.iter_tools", side_effect=_boom):
        result = await tool.fn()
    expected_charged = "no" if region in ("nothing_submitted", "free_read") else "maybe"
    assert result["status"] == "error"
    assert CANARY not in json.dumps(result)
    assert result["error"]["charged"] == expected_charged
    assert result["error"]["next_action"] == "none"
    assert result["error"]["retryable"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("marked", [True, False], ids=["presubmit", "unmarked"])
async def test_run_generation_task_untyped_exception_charged_1968(
    tmp_path: Any, marked: bool
) -> None:
    """#1968: _run_generation_task catch-all carries charged='no' for pre-submit untyped errors."""
    from gflow_cli.errors import nothing_submitted
    from gflow_cli.mcp import tools

    async def _fail_exec(*_args: Any, **_kwargs: Any) -> None:
        if marked:
            with nothing_submitted():
                raise RuntimeError("pre-submit boom")
        raise RuntimeError("unmarked boom")

    fake_settings = MagicMock(
        resolved_db_path=lambda: tmp_path / "gflow.db",
        profile_subdir=lambda name: tmp_path / f"profile_{name}",
    )
    with (
        patch.object(tools, "get_settings", return_value=fake_settings),
        patch.object(tools, "_execute_claimed", side_effect=_fail_exec),
    ):
        result = await tools._run_generation_task(  # pyright: ignore[reportPrivateUsage]
            profile="default",
            task_type="t2i",
            payload={"prompt": "a blue cup"},
            wait=True,
        )
    assert result["status"] == "error"
    assert result["error"]["charged"] == ("no" if marked else "maybe")
    assert result["error"]["next_action"] == "none"
    assert result["error"]["retryable"] is False


@pytest.mark.parametrize("marked", [True, False], ids=["presubmit", "unmarked"])
def test_openai_tool_failure_forwards_uncharged_from_mcp_and_worker_1968(marked: bool) -> None:
    """#1968: OpenAI HTTP error translator forwards charged='no' from MCP & worker envelopes."""
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    from gflow_cli.errors import nothing_submitted
    from gflow_cli.mcp import openai_errors, tools
    from gflow_cli.worker.daemon import error_payload_for

    try:
        if marked:
            with nothing_submitted():
                raise PlaywrightTimeoutError("timeout")
        raise PlaywrightTimeoutError("timeout")
    except PlaywrightTimeoutError as exc:
        caught = exc

    expected_charged = "no" if marked else "maybe"
    for envelope in (
        {"status": "error", "task_id": "t-1", "error": tools._masked_unexpected_dict(caught)},  # pyright: ignore[reportPrivateUsage]
        {"status": "failed", "task_id": "t-2", "error": error_payload_for(caught)},
    ):
        resp = openai_errors.tool_failure(envelope)
        assert resp.status_code == 500
        assert resp.headers.get("x-should-retry") == "false"
        body = json.loads(bytes(resp.body))["error"]
        assert body["charged"] == expected_charged
        assert body["next_action"] == "none"
        assert body["retryable"] is False
        assert body["gflow_type"] == "https://gflow-cli.dev/errors/unknown"


@pytest.mark.asyncio
async def test_mcp_unexpected_error_reports_class_signature_incident_and_hides_secrets_2279(
    mcp_server: Any,
) -> None:
    """#2279: MCP unexpected error names exception class, crash signature, opaque incident
    ref (S21 — never local path), and gflow_feedback guidance — never the raw message."""
    from pathlib import Path

    from gflow_cli.diagnostics import IncidentRef

    token = "ya29.mcp_secret_token_2279"
    signed = "https://storage.googleapis.com/bucket/v.mp4?Signature=McpSig2279&Expires=9999999999"
    bundle_dir = Path("C:/private/home/incidents/2026-12-25/corr-mcp")

    def _boom() -> Any:
        err = RuntimeError(f"Bearer {token} {signed}")
        err.incident_ref = IncidentRef(  # type: ignore[attr-defined]
            id="corr-mcp",
            capture_status="complete",
            path=bundle_dir,
            artifacts=("manifest.json",),
        )
        raise err

    tool = mcp_server._tool_manager._tools["gflow_list_tools"]
    with patch("gflow_cli.tools.registry.iter_tools", side_effect=_boom):
        result = await tool.fn()

    assert result["status"] == "error"
    dumped = json.dumps(result)
    assert token not in dumped
    assert signed not in dumped
    assert "McpSig2279" not in dumped
    assert str(bundle_dir) not in dumped
    err = result["error"]
    assert err["exception_class"] == "RuntimeError"
    assert err["fingerprint"].startswith("RuntimeError")
    assert err["fingerprint"] in err["detail"]
    assert "gflow feedback corr-mcp" in err["detail"]
    assert err["message"] == err["detail"]
    assert err["incident"] == {"id": "corr-mcp", "capture_status": "complete"}
    assert "remediation_hint" not in err
