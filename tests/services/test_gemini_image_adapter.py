"""The Gemini API image adapter over a mocked HTTP transport.

Reply bodies are the shapes measured on 2026-12-12 unless a case says "documented".
"""

from __future__ import annotations

import asyncio
import base64
import copy
import io
import json
import logging
import subprocess
import sys
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from PIL import Image
from pydantic import SecretStr

from gflow_cli.config import Settings
from gflow_cli.errors import (
    ConfigurationError,
    ContentPolicyError,
    GFlowError,
    NetworkError,
    ProviderCreditsError,
    RateLimitError,
    TransportTimeoutError,
    WireFormatError,
    is_retryable,
    legacy_exit_code_for,
)
from gflow_cli.services.image_generators import GeminiImageProvider, gemini_image_provider
from gflow_cli.services.image_ports import ImageCall, ReferenceImage

_KEY = "AIza-test-media-key-000000000000000"
_CALL = ImageCall(prompt="a red square", model="nano2", aspect="16:9")


def _encoded_image(fmt: str, size: tuple[int, int] = (8, 8)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buf, format=fmt)
    return buf.getvalue()


_IMAGE = _encoded_image("JPEG")

_OK: dict[str, Any] = {
    "id": "v1_interaction",
    "status": "completed",
    "usage": {
        "total_tokens": 2386,
        "total_input_tokens": 1133,
        "input_tokens_by_modality": [{"modality": "image", "tokens": 1120}],
        "total_output_tokens": 1253,
    },
    "steps": [
        {"signature": "opaque", "type": "thought"},
        {
            "content": [
                {
                    "data": base64.b64encode(_IMAGE).decode(),
                    "mime_type": "image/jpeg",
                    "type": "image",
                }
            ],
            "type": "model_output",
        },
    ],
    "object": "interaction",
    "model": "gemini-3.1-flash-lite-image",
}

_BAD_KEY = {
    "error": {
        "code": 400,
        "message": "API key not valid. Please pass a valid API key.",
        "status": "INVALID_ARGUMENT",
        "details": [
            {
                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                "reason": "API_KEY_INVALID",
                "domain": "googleapis.com",
                "metadata": {"service": "generativelanguage.googleapis.com"},
            },
            {
                "@type": "type.googleapis.com/google.rpc.LocalizedMessage",
                "locale": "en-US",
                "message": "API key not valid. Please pass a valid API key.",
            },
        ],
    }
}

Handler = Callable[[httpx.Request], httpx.Response]


def _error(code: str, message: str = "said the API") -> dict[str, Any]:
    return {"error": {"message": message, "code": code}}


def _no_image(**changes: Any) -> dict[str, Any]:
    return {**_OK, "steps": [{"signature": "opaque", "type": "thought"}], **changes}


def _image_block(**changes: Any) -> dict[str, Any]:
    body = copy.deepcopy(_OK)
    body["steps"][1]["content"][0].update(changes)
    return body


def _reply(status: int, body: Any = None, headers: dict[str, str] | None = None) -> Handler:
    return lambda _request: httpx.Response(status, json=body, headers=headers)


def _raw(status: int, content: bytes) -> Handler:
    return lambda _request: httpx.Response(status, content=content)


def _raise(error: type[httpx.TransportError]) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error(f"failed with {request.headers['x-goog-api-key']}", request=request)

    return handler


def _provider(
    handler: Handler, requests: list[httpx.Request] | None = None, *, store: bool = True
) -> GeminiImageProvider:
    def record(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(request)
        return handler(request)

    return GeminiImageProvider(SecretStr(_KEY), store=store, transport=httpx.MockTransport(record))


async def _failure(handler: Handler, call: ImageCall = _CALL) -> GFlowError:
    with pytest.raises(GFlowError) as caught:
        await _provider(handler).generate(call)
    return caught.value


async def test_request_shape() -> None:
    requests: list[httpx.Request] = []
    references = (ReferenceImage(b"png bytes", "image/png"), ReferenceImage(b"webp", "image/webp"))
    await _provider(_reply(200, _OK), requests).generate(
        ImageCall("a red square", "nano2", "16:9", references)
    )
    [request] = requests
    assert request.method == "POST"
    assert str(request.url) == "https://generativelanguage.googleapis.com/v1beta/interactions"
    assert request.headers["x-goog-api-key"] == _KEY
    assert request.headers["x-goog-api-client"].startswith("gflow-cli/")
    assert request.headers["api-revision"] == "2026-05-20"
    assert request.extensions["timeout"]["connect"] == 10.0
    assert request.extensions["timeout"]["read"] == 300.0
    assert json.loads(request.content) == {
        "model": "gemini-nano-banana-2.1",
        "input": [
            {"type": "text", "text": "a red square"},
            {
                "type": "image",
                "data": base64.b64encode(b"png bytes").decode(),
                "mime_type": "image/png",
            },
            {
                "type": "image",
                "data": base64.b64encode(b"webp").decode(),
                "mime_type": "image/webp",
            },
        ],
        "response_format": {"type": "image", "image_size": "1K", "aspect_ratio": "16:9"},
        "store": True,
    }


async def test_continuation_and_storage_off_reach_the_request() -> None:
    requests: list[httpx.Request] = []
    call = ImageCall("darker", "nano3", "1:1", previous_interaction_id="v1_before")
    await _provider(_reply(200, _OK), requests, store=False).generate(call)
    body = json.loads(requests[0].content)
    assert body["previous_interaction_id"] == "v1_before"
    assert body["store"] is False


@pytest.mark.parametrize(
    ("alias", "model"),
    [
        ("nano2", "gemini-nano-banana-2.1"),
        ("nano3", "gemini-nano-banana-3"),
        ("nano-pro", "gemini-3-pro-image"),
        ("nano2-lite", "gemini-3.1-flash-lite-image"),
    ],
)
async def test_each_alias_names_its_api_model(alias: str, model: str) -> None:
    requests: list[httpx.Request] = []
    await _provider(_reply(200, _OK), requests).generate(ImageCall("p", alias, "1:1"))
    assert json.loads(requests[0].content)["model"] == model


_PNG_REF = b"\x89PNG\r\n\x1a\nreference"


async def test_success_reads_model_output_image() -> None:
    body = copy.deepcopy(_OK)
    other = {"type": "image", "mime_type": "image/png", "data": base64.b64encode(_PNG_REF).decode()}
    body["steps"].insert(0, {"type": "user_input", "content": [other]})
    result = await _provider(_reply(200, body)).generate(_CALL)
    assert result.data == _IMAGE
    assert result.mime_type == "image/jpeg"
    assert result.interaction_id == "v1_interaction"
    assert result.usage == {
        "total_tokens": 2386,
        "total_input_tokens": 1133,
        "total_output_tokens": 1253,
    }


async def test_a_paid_image_is_kept_when_its_metadata_is_missing() -> None:
    body = _image_block(mime_type=None)
    del body["id"], body["usage"]
    result = await _provider(_reply(200, body)).generate(_CALL)
    assert (result.data, result.interaction_id, result.usage) == (_IMAGE, None, {})


_DEPLETED = "Your prepayment credits are depleted."
_CLASSIC_402 = {"error": {"code": 402, "message": _DEPLETED, "status": "RESOURCE_EXHAUSTED"}}
_429 = {"error": {"code": 429, "message": "Quota exceeded.", "status": "RESOURCE_EXHAUSTED"}}

# id, reply, class, legacy exit code, charged, next_action
_ROWS: list[tuple[str, Handler, type[GFlowError], int, str, str]] = [
    ("bad key", _reply(400, _BAD_KEY), ConfigurationError, 11, "no", "fix_input"),
    ("bad key in array", _reply(400, [_BAD_KEY]), ConfigurationError, 11, "no", "fix_input"),
    (
        "401",
        _reply(401, _error("unauthenticated")),
        ConfigurationError,
        11,
        "no",
        "fix_input",
    ),
    (
        "403",
        _reply(403, _error("permission_denied")),
        ConfigurationError,
        11,
        "no",
        "fix_input",
    ),
    (
        "402",
        _reply(402, _error("payment_required", _DEPLETED)),
        ProviderCreditsError,
        37,
        "no",
        "fix_input",
    ),
    ("402 classic", _reply(402, _CLASSIC_402), ProviderCreditsError, 37, "no", "fix_input"),
    ("429", _reply(429, _429), RateLimitError, 4, "no", "retry_after"),
    (
        "other 400",
        _reply(400, _error("invalid_request")),
        ConfigurationError,
        11,
        "no",
        "fix_input",
    ),
    ("404", _reply(404, _error("not_found")), ConfigurationError, 11, "no", "fix_input"),
    ("500", _reply(500, _error("internal")), NetworkError, 6, "no", "retry"),
    ("501", _reply(501), NetworkError, 6, "no", "retry"),
    ("502", _raw(502, b"<html>bad gateway"), NetworkError, 6, "no", "retry"),
    ("503", _reply(503, _error("unavailable")), NetworkError, 6, "no", "retry"),
    ("499", _reply(499, _error("cancelled")), TransportTimeoutError, 9, "maybe", "reconcile"),
    ("504", _raw(504, b""), TransportTimeoutError, 9, "maybe", "reconcile"),
    ("connect refused", _raise(httpx.ConnectError), NetworkError, 6, "no", "retry"),
    ("connect timeout", _raise(httpx.ConnectTimeout), NetworkError, 6, "no", "retry"),
    ("proxy refused", _raise(httpx.ProxyError), NetworkError, 6, "no", "retry"),
    ("read timeout", _raise(httpx.ReadTimeout), TransportTimeoutError, 9, "maybe", "reconcile"),
    ("write timeout", _raise(httpx.WriteTimeout), TransportTimeoutError, 9, "maybe", "reconcile"),
    ("read error", _raise(httpx.ReadError), TransportTimeoutError, 9, "maybe", "reconcile"),
    (
        "server hung up",
        _raise(httpx.RemoteProtocolError),
        TransportTimeoutError,
        9,
        "maybe",
        "reconcile",
    ),
    # Blocked and no-image replies: documented, not measured.
    ("blocked 400", _reply(400, _error("safety")), ContentPolicyError, 5, "maybe", "fix_input"),
    (
        "blocked 200",
        _reply(200, _no_image(status="failed", **_error("image_safety"))),
        ContentPolicyError,
        5,
        "maybe",
        "fix_input",
    ),
    (
        "no_image",
        _reply(200, _no_image(status="failed", **_error("no_image"))),
        ContentPolicyError,
        5,
        "maybe",
        "fix_input",
    ),
    ("200 no image", _reply(200, _no_image()), WireFormatError, 7, "maybe", "reconcile"),
    ("200 not json", _raw(200, b"<html>"), WireFormatError, 7, "maybe", "reconcile"),
    ("200 not an object", _reply(200, ["x"]), WireFormatError, 7, "maybe", "reconcile"),
    (
        "200 steps not a list",
        _reply(200, {**_OK, "steps": 3}),
        WireFormatError,
        7,
        "maybe",
        "reconcile",
    ),
    (
        "200 bad base64",
        _reply(200, _image_block(data="@@")),
        WireFormatError,
        7,
        "maybe",
        "reconcile",
    ),
    (
        "200 invalid base64 with valid suffix",
        _reply(200, _image_block(data="!!!!" + base64.b64encode(_IMAGE).decode())),
        WireFormatError,
        7,
        "maybe",
        "reconcile",
    ),
    (
        "200 empty data",
        _reply(200, _image_block(data="")),
        WireFormatError,
        7,
        "maybe",
        "reconcile",
    ),
    # Not in the design table: an unknown reply is never "no".
    ("redirect", _reply(302), WireFormatError, 7, "maybe", "reconcile"),
    ("409", _reply(409, _error("aborted")), WireFormatError, 7, "maybe", "reconcile"),
    ("529", _reply(529), WireFormatError, 7, "maybe", "reconcile"),
]
_row = pytest.mark.parametrize("row", _ROWS, ids=[row[0] for row in _ROWS])


@_row
async def test_error_mapping(row: tuple[str, Handler, type[GFlowError], int, str, str]) -> None:
    _, handler, cls, exit_code, charged, next_action = row
    error = await _failure(handler)
    assert isinstance(error, cls)
    assert legacy_exit_code_for(error) == exit_code
    details = error.to_problem_details()
    assert (error.charged, details["charged"]) == (charged, charged)
    assert (error.next_action, details["next_action"]) == (next_action, next_action)
    assert is_retryable(error) is (next_action in ("retry", "retry_after"))
    assert details["route"] == "gemini:interactions"


@pytest.mark.parametrize(
    "reply",
    [
        _reply(200, {"steps": None}),
        _reply(200, {"steps": [{"type": "model_output", "content": {"type": "image"}}]}),
        _reply(
            200,
            {"steps": [{"type": "model_output", "content": [{"type": "image", "data": 3}]}]},
        ),
        _reply(200, {"steps": [{"type": "model_output", "content": [{"type": "image"}]}]}),
        _reply(
            200,
            {
                "steps": [
                    {
                        "type": "model_output",
                        "content": [{"type": "image", "data": "A" * 1_000_000 + "!"}],
                    }
                ]
            },
        ),
        _reply(598, {"status": ["unknown"], "error": "wrong type"}),
        _raw(200, b"[" * 100_000 + b"null" + b"]" * 100_000),
    ],
)
async def test_malformed_or_unknown_replies_are_charged_errors(reply: Handler) -> None:
    error = await _failure(reply)
    assert error.charged == "maybe"
    assert error.next_action == "reconcile"


@_row
async def test_no_title_says_flow(
    row: tuple[str, Handler, type[GFlowError], int, str, str],
) -> None:
    error = await _failure(row[1])
    shown = f"{error.title} {error} {error.remediation_hint}"
    assert "Gemini" in error.title
    assert "Flow" not in shown
    assert "gflow auth" not in shown


async def test_refusals_carry_the_api_message_and_http_status() -> None:
    error = await _failure(_reply(404, _error("not_found", "Requested entity was not found.")))
    assert error.status == 404  # what tells a gone interaction from another refusal
    assert "Requested entity was not found." in str(error)


@pytest.mark.parametrize(("previous", "named"), [("v1_before", True), (None, False)])
async def test_403_on_continuation_names_the_reference(previous: str | None, named: bool) -> None:
    call = ImageCall("darker", "nano2", "1:1", previous_interaction_id=previous)
    error = await _failure(_reply(403, _error("permission_denied")), call)
    assert isinstance(error, ConfigurationError)
    assert (legacy_exit_code_for(error), error.charged) == (11, "no")
    phrase = "or the referenced earlier image is not available to this key"
    assert (phrase in error.detail) is named


async def test_a_reply_without_an_image_names_its_status_and_interaction() -> None:
    error = await _failure(_reply(200, _no_image(status="incomplete")))
    assert "incomplete" in error.detail
    assert "v1_interaction" in error.detail
    assert "status" not in error.to_problem_details()


async def test_a_reply_that_echoes_the_prompt_does_not_expose_it() -> None:
    prompt = "a private scene description"
    call = ImageCall(prompt, "nano2", "1:1")
    error = await _failure(_reply(400, _error("invalid_request", prompt)), call)
    assert prompt not in str(error)
    assert prompt not in json.dumps(error.to_problem_details())


@pytest.mark.parametrize("prompt", ["x" * 7, "x" * 8])
async def test_prompt_redaction_floor_is_eight_characters(prompt: str) -> None:
    error = await _failure(
        _reply(400, _error("invalid_request", prompt)), ImageCall(prompt, "nano2", "1:1")
    )
    assert (prompt not in str(error)) is (len(prompt) == 8)


async def test_a_short_prompt_does_not_corrupt_an_ordinary_error_message() -> None:
    prompt = "a"
    message = "The catalog cannot be reached."
    error = await _failure(
        _reply(400, _error("invalid_request", message)), ImageCall(prompt, "nano2", "1:1")
    )
    assert message in str(error)
    assert "<redacted:prompt>" not in str(error)


async def test_an_empty_prompt_does_not_add_a_redaction_marker() -> None:
    error = await _failure(_reply(400, _error("invalid_request")), ImageCall("", "nano2", "1:1"))
    assert "<redacted:prompt>" not in str(error)


async def test_non_image_blocks_before_the_image_are_skipped() -> None:
    body = copy.deepcopy(_OK)
    body["steps"][1]["content"].insert(0, {"type": "text", "text": "not an image"})
    result = await _provider(_reply(200, body)).generate(_CALL)
    assert result.data == _IMAGE


async def test_rate_limit_passes_on_retry_after() -> None:
    error = await _failure(_reply(429, _429, {"retry-after": "17"}))
    assert error.to_problem_details().get("retry_after") == 17.0


@pytest.mark.parametrize("value", ["NaN", "-inf", "-5"])
async def test_a_retry_after_that_is_not_a_delay_is_omitted(value: str) -> None:
    error = await _failure(_reply(429, _429, {"retry-after": value}))
    assert "retry_after" not in error.to_problem_details()


@pytest.mark.parametrize("value", ["inf", "9" * 309])
async def test_an_overflowing_retry_after_keeps_the_cap(value: str) -> None:
    error = await _failure(_reply(429, _429, {"retry-after": value}))
    assert error.to_problem_details().get("retry_after") == 60.0


async def test_model_output_non_image_block_does_not_become_image() -> None:
    body = copy.deepcopy(_OK)
    body["steps"][1]["content"] = [{"type": "text", "data": base64.b64encode(_IMAGE).decode()}]
    error = await _failure(_reply(200, body))
    assert isinstance(error, WireFormatError)


def _chain(error: BaseException) -> list[BaseException]:
    seen: list[BaseException] = []
    todo: list[BaseException | None] = [error]
    while todo:
        link = todo.pop()
        if link is not None and link not in seen:
            seen.append(link)
            todo += [link.__cause__, link.__context__]
    return seen


_ECHO = f"API key {_KEY} is not allowed here."


@pytest.mark.parametrize(
    "handler",
    [
        _reply(400, _error("invalid_request", _ECHO)),
        _reply(400, [{"error": {**_BAD_KEY["error"], "message": _ECHO}}]),
        _reply(400, _error("invalid_request", "x" * 455 + _KEY)),  # straddles the 500-char cap
        _reply(403, _error("permission_denied", _ECHO)),
        _reply(402, _error("payment_required", _ECHO)),
        _reply(429, _error("rate_limited", _ECHO)),
        _reply(503, _error("unavailable", _ECHO)),
        _reply(504, _error("timeout", _ECHO)),
        _reply(418, _error("teapot", _ECHO)),
        _reply(200, _no_image(**_error("safety", _ECHO))),
        _reply(200, _no_image(status=_ECHO, id=_KEY)),
        _raw(200, _ECHO.encode()),
        _raise(httpx.ConnectError),
        _raise(httpx.ReadTimeout),
        _raise(httpx.LocalProtocolError),
    ],
)
async def test_key_never_in_error(
    handler: Handler, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    error = await _failure(handler)
    captured = capsys.readouterr()
    links = _chain(error)
    places = [
        *(text for link in links for text in (str(link), repr(link), repr(vars(link)))),
        json.dumps(error.to_problem_details()),
        caplog.text,
        captured.out,
        captured.err,
    ]
    # Any long piece of it: a cut at the length cap must not leave most of a key behind.
    assert not any(_KEY[:12] in place for place in places)
    assert links == [error]  # a chained httpx error holds the request, and so the key header


@pytest.mark.parametrize("key", [f"{_KEY}\n", f"{_KEY} ", "clé-" + _KEY, "", "  "])
async def test_a_key_that_cannot_be_a_header_is_refused_without_naming_it(key: str) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_OK)

    with pytest.raises(ConfigurationError) as caught:
        await GeminiImageProvider(
            SecretStr(key), store=True, transport=httpx.MockTransport(handler)
        ).generate(_CALL)
    assert requests == []
    assert (caught.value.charged, caught.value.next_action) == ("no", "fix_input")
    assert "GFLOW_CLI_GEMINI_MEDIA_API_KEY" in str(caught.value)
    assert _KEY not in "".join(repr(link) for link in _chain(caught.value))


def test_key_not_in_the_provider_repr() -> None:
    provider = _provider(_reply(200, _OK))
    assert _KEY not in repr(provider) + repr(vars(provider))


async def test_redirect_not_followed() -> None:
    requests: list[httpx.Request] = []
    handler = _reply(307, None, {"location": "https://elsewhere.example/v1beta/interactions"})
    with pytest.raises(WireFormatError):
        await _provider(handler, requests).generate(_CALL)
    assert [request.url.host for request in requests] == ["generativelanguage.googleapis.com"]


@pytest.mark.parametrize("handler", [_reply(503), _reply(429), _raise(httpx.ReadTimeout)])
async def test_a_create_is_never_sent_twice(handler: Handler) -> None:
    requests: list[httpx.Request] = []
    with pytest.raises(GFlowError):
        await _provider(handler, requests).generate(_CALL)
    assert len(requests) == 1


async def test_unsupported_model_refused_without_request() -> None:
    requests: list[httpx.Request] = []
    with pytest.raises(ConfigurationError) as caught:
        await _provider(_reply(200, _OK), requests).generate(ImageCall("p", "imagen4", "1:1"))
    assert requests == []
    assert "imagen4" in str(caught.value)
    assert (caught.value.charged, caught.value.next_action) == ("no", "fix_input")


@pytest.mark.parametrize("stop", [asyncio.CancelledError("stop"), KeyboardInterrupt("stop")])
def test_an_interrupted_request_propagates_unchanged(stop: BaseException) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise stop

    # Driven by hand: an event loop treats both specially and would hide a replacement.
    coroutine = _provider(handler).generate(_CALL)
    with pytest.raises(type(stop)) as caught:
        coroutine.send(None)
    assert caught.value is stop


def _settings(key: SecretStr | None, *, store: bool = True) -> Settings:
    """Only the two settings the factory may read; any other read fails."""
    return cast(Settings, SimpleNamespace(gemini_media_api_key=key, gemini_store=store))


@pytest.mark.parametrize("key", [None, SecretStr("")])
def test_factory_without_key_exits_11(key: SecretStr | None) -> None:
    with pytest.raises(ConfigurationError) as caught:
        gemini_image_provider(_settings(key))
    error = caught.value
    assert legacy_exit_code_for(error) == 11
    assert (error.charged, error.next_action) == ("no", "fix_input")
    assert error.route == "gemini:interactions"
    assert "GFLOW_CLI_GEMINI_MEDIA_API_KEY" in str(error)


@pytest.mark.parametrize("store", [True, False])
async def test_factory_passes_the_key_and_the_storage_choice(
    monkeypatch: pytest.MonkeyPatch, store: bool
) -> None:
    requests: list[httpx.Request] = []

    async def send(_self: object, request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_OK)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    await gemini_image_provider(_settings(SecretStr(_KEY), store=store)).generate(_CALL)
    assert requests[0].headers["x-goog-api-key"] == _KEY
    assert json.loads(requests[0].content)["store"] is store


def test_the_adapter_loads_no_flow_transport_or_browser() -> None:
    code = (
        "import gflow_cli.services.image_generators, sys; "
        "loaded = [m for m in sys.modules if m.startswith('gflow_cli.api.transports') "
        "or m in ('playwright', 'patchright')]; "
        "assert not loaded, loaded"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


async def test_an_image_block_that_is_not_an_image_is_skipped() -> None:
    body = _image_block(data=base64.b64encode(b"hello").decode())
    body["steps"][1]["content"].append(copy.deepcopy(_OK)["steps"][1]["content"][0])
    result = await _provider(_reply(200, body)).generate(_CALL)
    assert result.data == _IMAGE


async def test_an_image_in_an_unrecognised_format_is_still_returned() -> None:
    """The call is billed: a format gflow cannot name is saved, not thrown away."""
    other = b"\x00\x00\x00\x1cftypavif and the rest"
    body = _image_block(data=base64.b64encode(other).decode(), mime_type="image/avif")
    result = await _provider(_reply(200, body)).generate(_CALL)
    assert result.data == other


async def test_a_truncated_image_block_does_not_beat_a_later_valid_image_block() -> None:
    valid = _encoded_image("PNG")
    truncated = valid[: len(valid) // 2]
    body = _image_block(data=base64.b64encode(truncated).decode(), mime_type="image/png")
    body["steps"][1]["content"].append(
        {"type": "image", "mime_type": "image/png", "data": base64.b64encode(valid).decode()}
    )
    requests: list[httpx.Request] = []
    result = await _provider(_reply(200, body), requests).generate(_CALL)
    assert result.data == valid
    assert len(requests) == 1


async def test_a_sole_truncated_image_block_is_still_returned_not_dropped() -> None:
    """The call is billed: raw truncated bytes are returned so the caller can preserve them."""
    valid = _encoded_image("PNG")
    truncated = valid[: len(valid) // 2]
    body = _image_block(data=base64.b64encode(truncated).decode(), mime_type="image/png")
    requests: list[httpx.Request] = []
    result = await _provider(_reply(200, body), requests).generate(_CALL)
    assert result.data == truncated
    assert len(requests) == 1
