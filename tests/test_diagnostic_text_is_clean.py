"""Errors, logs and debug files carry no signed link or token. Values are made up."""

from __future__ import annotations

import json
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from playwright._impl import connection as engine_connection

import gflow_cli.engine_guard  # noqa: F401
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.transports import _video_common
from gflow_cli.errors import FlowApiError, WireFormatError

_SIGNATURE = "FAKESIGNATURE12345"
_LINK = f"https://storage.googleapis.com/a/b.jpg?Expires=1&Signature={_SIGNATURE}"
_TOKEN = "FAKEBEARER12345"
_BODY = f"<html>Bearer {_TOKEN} {_LINK}</html>"


def _clean(text: str) -> bool:
    return _SIGNATURE not in text and _TOKEN not in text


def test_the_engine_does_not_quote_a_link_from_the_page() -> None:
    """Page HTML is in the message or in the log; each engine passes the error in its own shape."""
    html = f'<img src="{_LINK}"> intercepts pointer events'
    log = engine_connection.format_call_log([html])
    enveloped = str(engine_connection.parse_error({"error": {"message": html}}))
    assert "intercepts pointer events" in log
    assert "intercepts pointer events" in enveloped
    assert _clean(log)
    assert _clean(enveloped)


def test_an_api_error_does_not_quote_a_secret() -> None:
    error = FlowApiError(500, _BODY)
    assert "HTTP 500: <html>" in str(error)
    assert _clean(str(error))


@pytest.mark.parametrize("call", ["post", "get", "listing"])
async def test_an_unreadable_reply_is_quoted_without_secrets(
    call: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def text() -> str:
        return _BODY

    async def reply(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(status=200, headers={}, url="https://flow.google.com/x", text=text)

    client: Any = FlowApiClient.__new__(FlowApiClient)
    client._context = object()
    monkeypatch.setattr(FlowApiClient, "_run_with_aisandbox_retry", reply)
    monkeypatch.setattr(FlowApiClient, "_run_with_retry", reply)
    requests = {
        "post": lambda: client._post_json("https://flow.google.com/x", {}),
        "get": lambda: client._get_json("https://flow.google.com/x"),
        "listing": lambda: client.fetch_project_listing(str(uuid.uuid4())),
    }
    with pytest.raises(WireFormatError) as error:
        await requests[call]()
    assert "<html>" in str(error.value)
    assert _clean(str(error.value))
    assert _clean(json.dumps(error.value.to_problem_details(), default=str))


@pytest.mark.parametrize("name", ["_capture_picker_dom_dump", "_write_project_menu_dump"])
async def test_a_debug_dump_holds_no_signed_link(name: str, tmp_path: Path) -> None:
    async def evaluate(*_args: Any) -> dict[str, Any]:
        return {"items": [f'<img src="{_LINK}"><b role="option">Harbour</b>']}

    if name == "_capture_picker_dom_dump":
        page = SimpleNamespace(evaluate=evaluate)
        path = await _video_common._capture_picker_dom_dump(page, tmp_path, "m" * 36, "p" * 36)
    else:
        path = _video_common._write_project_menu_dump(tmp_path, "p" * 36, await evaluate())
    assert path is not None
    text = path.read_text(encoding="utf-8")
    dump = json.loads(text)
    items = dump.get("picker", dump)["items"]
    assert items == ['<img src="<redacted:url>"><b role="option">Harbour</b>']
    assert _clean(text)


def test_a_library_caller_without_log_setup_gets_no_frame_locals() -> None:
    code = (
        "import gflow_cli, structlog\n"
        "def send():\n"
        f"    header = 'Bearer {_TOKEN}'\n"
        "    raise RuntimeError('lost')\n"
        "try:\n"
        "    send()\n"
        "except RuntimeError:\n"
        "    structlog.get_logger().warning('failed', exc_info=True)\n"
        "assert not structlog.is_configured()\n"
    )
    # a file, so the traceback shows no source line with the value in it
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "RuntimeError" in done.stdout + done.stderr
    assert _clean(done.stdout + done.stderr)
