"""#1808: every MCP parameter that creates or renames a project or character obeys the name rule.

Sent through the server: the tool returns the ``bad-parameter`` envelope with an ``errors``
member before any Flow client exists, and the refused value appears nowhere in the result or
the logs.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import structlog
from mcp import Client

from gflow_cli.api.client import FlowApiClient

MARKER = "SEEDED-MARKER-1808"
BAD = f"{MARKER}‮evil"
_PROJECT_ID = "ffb768fb-cf2d-48b7-a135-92978667c37d"
_MEDIA_ID = "3a56bb5e-92a2-44f4-9992-3c6a9bf0cd14"
_MANIFEST = (
    f'title = "Film"\nproject = "{_PROJECT_ID}"\n\n'
    f'[[characters]]\nname = "{MARKER}\\u202e"\nidentity = "entity"\n'
    'face_prompt = "a face"\n\n'
    '[[scenes]]\nid = "s1"\naction = "a scene"\n'
)

#: tool -> (arguments, the ``field`` the refusal names). The parity gate in
#: ``tests/mcp/test_cli_parity.py`` requires every creating parameter to be listed here.
SURFACES: dict[str, tuple[dict[str, Any], str]] = {
    "gflow_generate_image": (
        {"prompt": "a cat", "project_name": BAD, "profile": "probe"},
        "project_name",
    ),
    "gflow_generate_video": (
        {"prompt": "a cat", "project_name": BAD, "profile": "probe"},
        "project_name",
    ),
    "gflow_edit_video": (
        {"source": _MEDIA_ID, "prompt": "rain", "project_name": BAD, "profile": "probe"},
        "project_name",
    ),
    "gflow_extend_video": (
        {"source": _MEDIA_ID, "prompt": "more", "project_name": BAD, "profile": "probe"},
        "project_name",
    ),
    "gflow_character_create": (
        {"project": _PROJECT_ID, "name": BAD, "image": "unused.png", "profile": "probe"},
        "name",
    ),
    "gflow_movie_run": (
        {"manifest_toml": _MANIFEST, "run_id": "film-1808", "max_credits": 10},
        "characters[0].name",
    ),
}


@pytest.fixture
def no_flow() -> Iterator[None]:
    def _refuse(*_a: object, **_k: object) -> None:
        raise AssertionError("a Flow client was created for a refused name")

    with patch.object(FlowApiClient, "__init__", _refuse):
        yield


async def _call(server: Any, tool: str, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    with structlog.testing.capture_logs() as logs:
        async with Client(server, mode="2026-07-28") as client:
            result = await client.call_tool(tool, args)
    assert result.is_error is True
    assert result.structured_content is not None
    return result.structured_content, repr(logs)


@pytest.mark.parametrize("tool", list(SURFACES))
async def test_a_refused_value_returns_the_bad_parameter_envelope(
    tool: str, mcp_server: Any, no_flow: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.mcp import tools as common

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(common, "_resolve_and_validate_profile", lambda _p: "probe")
    args, field = SURFACES[tool]
    payload, logs = await _call(mcp_server, tool, args)

    error = payload["error"]
    assert error["type"] == "https://gflow-cli.dev/errors/bad-parameter"
    assert (error["charged"], error["next_action"]) == ("no", "fix_input")
    assert error["errors"] == [{"field": field, "rule": "forbidden_character", "limit": None}]
    assert MARKER not in json.dumps(payload)
    assert MARKER not in logs


async def test_a_character_lookup_refuses_only_an_empty_name(
    mcp_server: Any, no_flow: None
) -> None:
    payload, _ = await _call(
        mcp_server, "gflow_character_show", {"project": _PROJECT_ID, "name": " "}
    )
    assert payload["error"]["errors"] == [{"field": "name", "rule": "required", "limit": 1}]


def test_a_refused_name_in_queued_work_fails_as_bad_parameter() -> None:
    # A task queued before the rule, or a manifest edited after queuing, fails as input (#1808).
    from gflow_cli.display_names import NameRuleError
    from gflow_cli.worker.daemon import _error_payload_for  # pyright: ignore[reportPrivateUsage]

    payload = _error_payload_for(
        NameRuleError("characters[0].name", "forbidden_character", None, "has U+202E.")
    )

    assert payload["type"] == "https://gflow-cli.dev/errors/bad-parameter"
    assert (payload["exit_code"], payload["charged"], payload["next_action"]) == (
        2,
        "no",
        "fix_input",
    )
    assert payload["retryable"] is False
    assert payload["errors"] == [
        {"field": "characters[0].name", "rule": "forbidden_character", "limit": None}
    ]
