"""The ElevenLabs sound-generation adapter over a mocked HTTP transport (#1797)."""

from __future__ import annotations

import json
import traceback
from collections.abc import Callable

import httpx
import pytest

from gflow_cli.errors import (
    ConfigurationError,
    NetworkError,
    ProviderCreditsError,
    RateLimitError,
    TransportTimeoutError,
    exit_code_for,
)
from gflow_cli.services.sound_generators import ElevenLabsSoundGenerator
from gflow_cli.services.sound_plan import Cost, Sound

_KEY = "sk-test-secret-key-1234"
_SOUND = Sound("door", "a door kicked open", 2.0, influence=0.3)


def _generator(
    handler: Callable[[httpx.Request], httpx.Response], requests: list[httpx.Request]
) -> ElevenLabsSoundGenerator:
    def record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    return ElevenLabsSoundGenerator(api_key=_KEY, transport=httpx.MockTransport(record))


def _refusal(status: int, detail_status: str) -> Callable[[httpx.Request], httpx.Response]:
    body = {"detail": {"status": detail_status, "message": "refused"}}
    return lambda _request: httpx.Response(status, json=body)


def test_a_generated_sound_carries_its_audio_and_provenance() -> None:
    requests: list[httpx.Request] = []
    generator = _generator(
        lambda _r: httpx.Response(
            200,
            content=b"ID3audio",
            headers={"content-type": "audio/mpeg", "character-cost": "20"},
        ),
        requests,
    )
    sound = generator.generate(_SOUND)
    assert sound.audio_bytes == b"ID3audio"
    record = sound.provenance
    assert record.source == "elevenlabs"
    assert record.prompt == "a door kicked open"
    assert record.cost == Cost(20, "credits")
    assert (record.requested_seconds, record.delivered_seconds) == (2.0, 2.0)
    assert record.public_url is None
    assert "output terms" in record.licence
    [request] = requests
    assert str(request.url) == "https://api.elevenlabs.io/v1/sound-generation"
    assert request.headers["xi-api-key"] == _KEY
    assert json.loads(request.content) == {
        "text": "a door kicked open",
        "duration_seconds": 2.0,
        "prompt_influence": 0.3,
    }


def test_influence_is_left_to_the_provider_when_the_plan_omits_it() -> None:
    requests: list[httpx.Request] = []
    generator = _generator(
        lambda _r: httpx.Response(200, content=b"x", headers={"content-type": "audio/mpeg"}),
        requests,
    )
    sound = generator.generate(Sound("wind", "wind", 1.0))
    assert "prompt_influence" not in json.loads(requests[0].content)
    assert sound.provenance.cost is None  # no character-cost header: cost unknown


def test_expected_cost_follows_the_measured_ten_per_second() -> None:
    generator = ElevenLabsSoundGenerator()
    assert generator.expected_cost(_SOUND) == 20
    assert generator.expected_cost(Sound("x", "x", 0.55)) == 6  # rounded up


@pytest.mark.parametrize("seconds", [0.4, 30.5])
def test_a_length_outside_the_range_is_refused_without_a_key_or_request(seconds: float) -> None:
    with pytest.raises(ConfigurationError) as caught:
        ElevenLabsSoundGenerator().check(Sound("x", "x", seconds))
    assert "0.5 to 30" in caught.value.detail
    assert caught.value.charged == "no"


def test_generate_also_enforces_the_range() -> None:
    requests: list[httpx.Request] = []
    with pytest.raises(ConfigurationError):
        _generator(lambda _r: httpx.Response(200), requests).generate(Sound("x", "x", 31))
    assert requests == []


def test_a_missing_key_is_refused_before_any_request() -> None:
    with pytest.raises(ConfigurationError) as caught:
        ElevenLabsSoundGenerator(transport=httpx.MockTransport(pytest.fail)).generate(_SOUND)
    assert "ELEVENLABS_API_KEY" in caught.value.detail


def test_an_invalid_key_is_a_configuration_error_that_never_shows_the_key() -> None:
    requests: list[httpx.Request] = []
    with pytest.raises(ConfigurationError) as caught:
        _generator(_refusal(401, "invalid_api_key"), requests).generate(_SOUND)
    assert caught.value.charged == "no"
    assert exit_code_for(caught.value) == 11
    assert "ELEVENLABS_API_KEY" in (caught.value.remediation_hint or "")
    assert _KEY not in str(caught.value.to_problem_details())
    assert _KEY not in repr(ElevenLabsSoundGenerator(api_key=_KEY))


@pytest.mark.parametrize("status", [400, 422])
def test_a_refused_setting_is_a_configuration_error(status: int) -> None:
    with pytest.raises(ConfigurationError) as caught:
        _generator(_refusal(status, "invalid_generation_settings"), []).generate(_SOUND)
    assert f"HTTP {status}" in caught.value.detail
    assert "invalid_generation_settings" in caught.value.detail


@pytest.mark.parametrize("status", [401, 402, 429])
def test_an_exhausted_quota_is_a_provider_credits_error(status: int) -> None:
    with pytest.raises(ProviderCreditsError) as caught:
        _generator(_refusal(status, "quota_exceeded"), []).generate(_SOUND)
    assert exit_code_for(caught.value) == 37
    assert caught.value.charged == "no"
    assert "Flow" not in caught.value.title


@pytest.mark.parametrize("code", ["insufficient_credits", "payment_required"])
def test_the_current_refusal_code_is_read_too(code: str) -> None:
    reply = httpx.Response(402, json={"detail": {"code": code}})
    with pytest.raises(ProviderCreditsError, match=code):
        _generator(lambda _r: reply, []).generate(_SOUND)


def test_a_plan_restriction_is_not_a_credit_shortfall() -> None:
    reply = httpx.Response(402, json={"detail": {"code": "paid_plan_required"}})
    with pytest.raises(ConfigurationError, match="paid_plan_required") as caught:
        _generator(lambda _r: reply, []).generate(_SOUND)
    assert "plan" in caught.value.remediation
    assert "prompt" not in caught.value.remediation
    assert caught.value.charged == "no"


def test_a_rate_limit_is_a_rate_limit_error() -> None:
    with pytest.raises(RateLimitError) as caught:
        _generator(
            lambda _r: httpx.Response(429, headers={"retry-after": "7"}, json={}), []
        ).generate(_SOUND)
    assert caught.value.retry_after == 7


@pytest.mark.parametrize("status", [500, 503])
def test_a_server_failure_is_a_network_error_that_may_have_charged(status: int) -> None:
    with pytest.raises(NetworkError) as caught:
        _generator(lambda _r: httpx.Response(status, text="busy"), []).generate(_SOUND)
    assert caught.value.charged == "maybe"


@pytest.mark.parametrize("status", [300, 302])
def test_a_redirect_is_refused(status: int) -> None:
    with pytest.raises(ConfigurationError, match="redirect"):
        _generator(
            lambda _r: httpx.Response(status, headers={"location": "https://elsewhere"}), []
        ).generate(_SOUND)


def test_a_reply_that_is_not_audio_is_refused() -> None:
    with pytest.raises(ConfigurationError) as caught:
        _generator(lambda _r: httpx.Response(200, json={"ok": True}), []).generate(_SOUND)
    assert caught.value.charged == "maybe"


def test_an_unreadable_error_body_still_maps_by_status() -> None:
    with pytest.raises(ConfigurationError, match="HTTP 401"):
        _generator(lambda _r: httpx.Response(401, text="<html>"), []).generate(_SOUND)


def _raise(exc: Exception) -> Callable[[httpx.Request], httpx.Response]:
    def handler(_request: httpx.Request) -> httpx.Response:
        raise exc

    return handler


def test_a_connection_failure_charges_nothing() -> None:
    with pytest.raises(NetworkError) as caught:
        _generator(_raise(httpx.ConnectError("down")), []).generate(_SOUND)
    assert caught.value.charged == "no"


def test_a_malformed_key_is_not_in_the_traceback() -> None:
    error = httpx.LocalProtocolError(f"Illegal header value b'{_KEY}'")  # what httpx raises
    with pytest.raises(NetworkError) as caught:
        _generator(_raise(error), []).generate(_SOUND)
    assert _KEY not in "".join(traceback.format_exception(caught.value))


def test_a_read_timeout_may_have_charged() -> None:
    with pytest.raises(TransportTimeoutError) as caught:
        _generator(_raise(httpx.ReadTimeout("slow")), []).generate(_SOUND)
    assert caught.value.charged == "maybe"


def test_provider_credits_have_their_own_documented_problem_type() -> None:
    from pathlib import Path

    from gflow_cli.errors import InsufficientCreditsError, ProviderCreditsError

    problem_type = ProviderCreditsError("quota").problem_type
    assert problem_type == "https://gflow-cli.dev/errors/provider-credits"
    assert problem_type != InsufficientCreditsError("x").problem_type
    errors_doc = (Path(__file__).parents[2] / "docs" / "ERRORS.md").read_text(encoding="utf-8")
    assert f"`{problem_type}` | `ProviderCreditsError`" in errors_doc
    assert "### Provider credits" in errors_doc


@pytest.mark.parametrize(("start", "fmt"), [(1.0, None), (0.0, "wav")])
def test_non_flow_music_sources_refuse_start_and_wav(start: float, fmt: str | None) -> None:
    from typing import Any, cast

    from gflow_cli.services.sound_generators import OpenverseSoundGenerator

    sound = Sound("door", "door slam", 2.0, source="elevenlabs", start=start, format=cast(Any, fmt))
    with pytest.raises(ConfigurationError) as el_err:
        ElevenLabsSoundGenerator(api_key=_KEY).check(sound)
    assert el_err.value.charged == "no"

    ov_sound = Sound(
        "door", "door slam", 2.0, source="openverse", start=start, format=cast(Any, fmt)
    )
    with pytest.raises(ConfigurationError) as ov_err:
        OpenverseSoundGenerator().check(ov_sound)
    assert ov_err.value.charged == "no"
