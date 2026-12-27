# SPDX-License-Identifier: MIT
"""Offline tests for ElevenLabs text-to-speech adapter (#2103)."""

from __future__ import annotations

import json

import httpx
import pytest

from gflow_cli.errors import (
    ConfigurationError,
    GFlowError,
    NetworkError,
    ProviderCreditsError,
    RateLimitError,
    TransportTimeoutError,
    is_retryable,
)
from gflow_cli.services.speech_ports import SynthesisRequest
from gflow_cli.services.speech_synthesizers.elevenlabs import (
    ElevenLabsTtsSynthesizer,
    expected_tts_cost,
)

_SECRET_KEY = "sk-el-super-secret-key-987654"
_VOICE = "JBFqnCBsd6RMkjVDRZzb"
_TEXT = "Narration line that must never leak."


def _client_transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def test_expected_tts_cost_counts_characters() -> None:
    assert expected_tts_cost("hello") == 5
    assert expected_tts_cost("你好世界") == 4


def test_repr_hides_api_key() -> None:
    adapter = ElevenLabsTtsSynthesizer(api_key=_SECRET_KEY)
    assert _SECRET_KEY not in repr(adapter)


def test_synthesize_posts_expected_payload_and_parses_cost() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "audio/mpeg; charset=binary", "character-cost": "12"},
            content=b"ID3mp3bytes",
        )

    adapter = ElevenLabsTtsSynthesizer(api_key=_SECRET_KEY, transport=_client_transport(handler))
    result = adapter.synthesize(SynthesisRequest(_TEXT, _VOICE))

    assert len(seen) == 1
    req = seen[0]
    assert req.method == "POST"
    assert str(req.url) == f"https://api.elevenlabs.io/v1/text-to-speech/{_VOICE}"
    assert req.headers["xi-api-key"] == _SECRET_KEY
    assert req.headers["accept"] == "audio/mpeg"
    assert json.loads(req.content) == {"text": _TEXT, "model_id": "eleven_multilingual_v2"}
    assert result.audio_bytes == b"ID3mp3bytes"
    assert result.media_type == "audio/mpeg"
    assert result.cost == 12


@pytest.mark.parametrize("raw_cost", [None, "abc", "-5"])
def test_synthesize_ignores_missing_or_invalid_character_cost(raw_cost: str | None) -> None:
    headers = {"content-type": "audio/mpeg"}
    if raw_cost is not None:
        headers["character-cost"] = raw_cost
    adapter = ElevenLabsTtsSynthesizer(
        api_key=_SECRET_KEY,
        transport=_client_transport(lambda _: httpx.Response(200, headers=headers, content=b"mp3")),
    )
    assert adapter.synthesize(SynthesisRequest("hi", _VOICE)).cost is None


@pytest.mark.parametrize(
    ("voice", "key", "rate", "pitch", "match"),
    [
        (None, _SECRET_KEY, "+0%", "+0Hz", "voice ID"),
        ("", _SECRET_KEY, "+0%", "+0Hz", "voice ID"),
        ("../user/subscription", _SECRET_KEY, "+0%", "+0Hz", "voice ID"),
        ("bad/voice?x=1", _SECRET_KEY, "+0%", "+0Hz", "voice ID"),
        ("voice\n", _SECRET_KEY, "+0%", "+0Hz", "voice ID"),
        (_VOICE, None, "+0%", "+0Hz", "ELEVENLABS_API_KEY"),
        (_VOICE, "", "+0%", "+0Hz", "ELEVENLABS_API_KEY"),
        (_VOICE, _SECRET_KEY, "+10%", "+0Hz", "rate or pitch"),
        (_VOICE, _SECRET_KEY, "+0%", "-5Hz", "rate or pitch"),
    ],
)
def test_pre_request_validation_refuses_without_sending(
    voice: str | None, key: str | None, rate: str, pitch: str, match: str
) -> None:
    def boom(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("request must not be sent")

    adapter = ElevenLabsTtsSynthesizer(api_key=key, transport=_client_transport(boom))
    with pytest.raises(ConfigurationError, match=match) as caught:
        adapter.synthesize(SynthesisRequest(_TEXT, voice, rate, pitch))
    assert caught.value.charged == "no"
    assert _SECRET_KEY not in str(caught.value)
    assert _TEXT not in str(caught.value)


@pytest.mark.parametrize(
    ("status", "body", "exc_cls", "charged", "match"),
    [
        (
            401,
            {"detail": {"status": "invalid_api_key"}},
            ConfigurationError,
            "no",
            "invalid_api_key",
        ),
        (
            403,
            {"detail": {"status": "forbidden"}},
            ConfigurationError,
            "no",
            "forbidden",
        ),
        (
            401,
            {"detail": {"status": "quota_exceeded"}},
            ProviderCreditsError,
            "no",
            "quota_exceeded",
        ),
        (
            402,
            {"detail": {"type": "payment_required", "code": "insufficient_credits"}},
            ProviderCreditsError,
            "no",
            "insufficient_credits",
        ),
        (
            401,
            {"detail": {"code": "unauthorized", "status": "quota_exceeded"}},
            ProviderCreditsError,
            "no",
            "unauthorized",
        ),
        (402, None, ProviderCreditsError, "no", "HTTP 402"),
        (
            400,
            {"detail": {"code": "text_too_long", "status": "invalid_request"}},
            ConfigurationError,
            "no",
            "text_too_long",
        ),
        (
            404,
            {"detail": {"status": "voice_not_found"}},
            ConfigurationError,
            "no",
            "voice was not found",
        ),
        (
            400,
            {"detail": {"status": "invalid_request"}},
            ConfigurationError,
            "no",
            "invalid_request",
        ),
        (
            400,
            {"detail": {"status": f"{_SECRET_KEY} {_TEXT}"}},
            ConfigurationError,
            "no",
            r"HTTP 400\)\.$",
        ),
        (
            302,
            None,
            ConfigurationError,
            "no",
            "redirected",
        ),
        (
            429,
            {"detail": {"status": "too_many_requests"}},
            RateLimitError,
            "no",
            "rate limit",
        ),
        (
            503,
            "backend error",
            NetworkError,
            "maybe",
            "HTTP 503",
        ),
    ],
)
def test_http_error_mapping_and_redaction(
    status: int,
    body: object,
    exc_cls: type[Exception],
    charged: str,
    match: str,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        headers = {"Retry-After": "15"} if status == 429 else {}
        if status == 302:
            headers["Location"] = "https://evil.example/steal"
        if isinstance(body, dict):
            return httpx.Response(status, json=body, headers=headers)
        return httpx.Response(status, text=str(body or ""), headers=headers)

    adapter = ElevenLabsTtsSynthesizer(api_key=_SECRET_KEY, transport=_client_transport(handler))
    with pytest.raises(exc_cls, match=match) as caught:
        adapter.synthesize(SynthesisRequest(_TEXT, _VOICE))
    err = caught.value
    assert err.charged == charged  # type: ignore[attr-defined]
    if isinstance(err, RateLimitError):
        assert err.retry_after == 15.0
    text = f"{err} {getattr(err, 'remediation', '')}"
    assert _SECRET_KEY not in text
    assert _TEXT not in text


@pytest.mark.parametrize(
    ("exc", "expected_cls", "charged"),
    [
        (httpx.ConnectTimeout("connect"), TransportTimeoutError, "no"),
        (httpx.ReadTimeout("read"), TransportTimeoutError, "maybe"),
        (httpx.ConnectError("refused"), NetworkError, "no"),
        (httpx.ReadError("reset"), NetworkError, "maybe"),
    ],
)
def test_transport_exception_charging(
    exc: httpx.HTTPError, expected_cls: type[Exception], charged: str
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise exc

    adapter = ElevenLabsTtsSynthesizer(api_key=_SECRET_KEY, transport=_client_transport(handler))
    with pytest.raises(expected_cls) as caught:
        adapter.synthesize(SynthesisRequest(_TEXT, _VOICE))
    assert caught.value.charged == charged  # type: ignore[attr-defined]


def test_transport_error_drops_cause_so_api_key_cannot_leak() -> None:
    """CWE-209: raw httpx errors (e.g. invalid header value) must not stay on __cause__."""
    import traceback

    bad_key = f"{_SECRET_KEY}\r\n"

    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.LocalProtocolError(f"Illegal header value b'{bad_key}'")

    adapter = ElevenLabsTtsSynthesizer(api_key=_SECRET_KEY, transport=_client_transport(handler))
    with pytest.raises(NetworkError) as caught:
        adapter.synthesize(SynthesisRequest(_TEXT, _VOICE))
    assert caught.value.__cause__ is None
    formatted = "".join(traceback.format_exception(caught.value))
    assert _SECRET_KEY not in formatted
    assert _TEXT not in formatted


@pytest.mark.parametrize(
    ("content_type", "content"),
    [("application/json", b'{"ok": true}'), ("audio/mpeg", b"")],
)
def test_non_audio_or_empty_reply_reports_maybe_charged(content_type: str, content: bytes) -> None:
    adapter = ElevenLabsTtsSynthesizer(
        api_key=_SECRET_KEY,
        transport=_client_transport(
            lambda _: httpx.Response(200, headers={"content-type": content_type}, content=content)
        ),
    )
    with pytest.raises(ConfigurationError, match="not audio") as caught:
        adapter.synthesize(SynthesisRequest(_TEXT, _VOICE))
    assert caught.value.charged == "maybe"


@pytest.mark.parametrize("key", ["sk-é-not-ascii", "sk-with\nnewline"])
def test_unsendable_api_key_is_refused_before_the_request(key: str) -> None:
    def unreachable(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("must not send")

    adapter = ElevenLabsTtsSynthesizer(api_key=key, transport=_client_transport(unreachable))
    with pytest.raises(ConfigurationError) as raised:
        adapter.synthesize(SynthesisRequest(_TEXT, _VOICE, "+0%", "+0Hz"))
    assert raised.value.charged == "no"
    assert key not in str(raised.value)


def test_api_key_with_surrounding_space_is_a_configuration_error() -> None:
    adapter = ElevenLabsTtsSynthesizer(api_key=f"{_SECRET_KEY} ")
    with pytest.raises(ConfigurationError) as raised:
        adapter.synthesize(SynthesisRequest(_TEXT, _VOICE))
    assert raised.value.charged == "no"


@pytest.mark.parametrize(
    "handler",
    [
        lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("slow")),
        lambda request: (_ for _ in ()).throw(httpx.RemoteProtocolError("dropped")),
        lambda request: httpx.Response(503),
        lambda request: httpx.Response(200, headers={"content-type": "text/html"}, content=b"x"),
    ],
    ids=["read-timeout", "dropped-connection", "server-error", "not-audio"],
)
def test_a_possibly_billed_failure_is_never_marked_safe_to_retry(handler) -> None:
    adapter = ElevenLabsTtsSynthesizer(api_key="k", transport=_client_transport(handler))
    with pytest.raises(GFlowError) as caught:
        adapter.synthesize(SynthesisRequest("hello", "voice123", "+0%", "+0Hz"))
    payload = caught.value.to_problem_details()
    assert payload["charged"] == "maybe"
    assert payload["next_action"] == "reconcile"
    assert is_retryable(caught.value) is False


def test_a_request_that_never_left_stays_safe_to_retry() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unreachable")

    adapter = ElevenLabsTtsSynthesizer(api_key="k", transport=_client_transport(handler))
    with pytest.raises(GFlowError) as caught:
        adapter.synthesize(SynthesisRequest("hello", "voice123", "+0%", "+0Hz"))
    payload = caught.value.to_problem_details()
    assert (payload["charged"], payload["next_action"]) == ("no", "retry")


def test_voice_not_found_is_named_even_behind_a_generic_code() -> None:
    body = {"detail": {"code": "invalid_request", "status": "voice_not_found"}}
    adapter = ElevenLabsTtsSynthesizer(
        api_key="k", transport=_client_transport(lambda request: httpx.Response(400, json=body))
    )
    with pytest.raises(ConfigurationError, match="voice was not found"):
        adapter.synthesize(SynthesisRequest("hello", "voice123", "+0%", "+0Hz"))


def test_a_voice_the_plan_does_not_include_is_not_a_credit_shortfall() -> None:
    # Reported by free-plan users of Voice Library voices: credits are left, so waiting never helps.
    body = {"detail": {"type": "payment_required", "code": "paid_plan_required"}}
    adapter = ElevenLabsTtsSynthesizer(
        api_key="k", transport=_client_transport(lambda request: httpx.Response(402, json=body))
    )
    with pytest.raises(ConfigurationError, match="paid_plan_required") as caught:
        adapter.synthesize(SynthesisRequest("hello", "voice123", "+0%", "+0Hz"))
    assert "plan" in caught.value.remediation
    assert caught.value.charged == "no"
