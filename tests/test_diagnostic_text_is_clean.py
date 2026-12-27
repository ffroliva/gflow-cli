"""Errors, logs and debug files carry no signed link or token. Values are made up."""

from __future__ import annotations

import json
import subprocess
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import pytest
from playwright._impl import connection as engine_connection
from playwright._impl import page as engine_page
from playwright._impl import waiter as engine_waiter

import gflow_cli.engine_guard  # noqa: F401
from gflow_cli.api import _flow_session
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.transports import _video_common
from gflow_cli.api.transports._media_trash_wire import parse_mutation_response
from gflow_cli.data.redaction import scrub_secrets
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
    error = engine_connection.parse_error({"error": {"message": html, "stack": html}})
    enveloped = str(error)
    assert _clean(error.stack or "")
    assert engine_page.parse_error is engine_connection.parse_error
    assert _clean(engine_waiter.format_log_recording([f'navigated to "{_LINK}"']))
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


@pytest.mark.parametrize(
    "written",
    [
        _LINK.replace("Signature=", "Signature\\u003d").replace("Expires=", "Expires\\u003d"),
        "https://x.example/?next=" + quote(_LINK, safe=""),
        f"https://accounts.google.com/v3/signin?TL={_SIGNATURE}&state={_SIGNATURE}",
        f"https://accounts.google.com/v3/signin?at=x&TL={_SIGNATURE}&state={_SIGNATURE}",
    ],
)
def test_every_spelling_of_a_private_link_is_removed(written: str) -> None:
    text = scrub_secrets(f'<a href="{written}">Go</a>')
    assert _SIGNATURE not in text
    assert text.endswith('">Go</a>')
    assert scrub_secrets(text) == text


def test_many_sign_in_addresses_are_read_once() -> None:
    text = (
        "https://accounts.google.com/" * 20_000
    )  # 560 KB: over a minute when each start rescans the rest
    started = time.perf_counter()
    scrub_secrets(text)
    assert time.perf_counter() - started < 10


def test_the_logged_prefix_of_a_json_reply_is_clean() -> None:
    reply: Any = SimpleNamespace(status=404, headers={"content-type": "application/json"})
    body = json.dumps({"error": {"message": "x"}, "url": _LINK})
    found = _flow_session._build_wire_format_discovery(reply, body, "r")
    assert _clean(json.dumps(found))
    assert "error" in found["body_prefix_redacted"]


@pytest.mark.parametrize(
    "reply",
    [
        [[[], _LINK]],
        [[[_LINK]]],
        [[["m", None, None, [None, None, _LINK]]]],
    ],
)
@pytest.mark.parametrize("archived", [True, False])
def test_an_unexpected_trash_reply_is_quoted_without_the_link(reply: Any, archived: bool) -> None:
    with pytest.raises(WireFormatError) as error:
        parse_mutation_response(reply, "m", archived=archived)
    assert _clean(str(error.value))


@pytest.mark.parametrize(
    "setup", ["", "structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(20))\n"]
)
def test_a_library_caller_without_a_traceback_format_gets_no_frame_locals(setup: str) -> None:
    code = (
        "import structlog\n" + setup + "import gflow_cli\n"
        "def send():\n"
        f"    header = 'Bearer {_TOKEN}'\n"
        "    raise RuntimeError('lost')\n"
        "try:\n"
        "    send()\n"
        "except RuntimeError:\n"
        "    structlog.get_logger().warning('failed', exc_info=True)\n"
    )
    # a file, so the traceback shows no source line with the value in it
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "RuntimeError" in done.stdout + done.stderr
    assert _clean(done.stdout + done.stderr)
