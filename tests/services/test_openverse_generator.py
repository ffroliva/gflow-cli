"""The Openverse sound-effect adapter over a mocked HTTP transport (#1797)."""

from __future__ import annotations

import io
import wave
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from gflow_cli.errors import (
    ConfigurationError,
    NetworkError,
    RateLimitError,
    TransportTimeoutError,
)
from gflow_cli.services.sound_generators import (
    OpenverseSoundGenerator,
    SourceRouterSoundGenerator,
    _audio_fit,
)
from gflow_cli.services.sound_generators import openverse as openverse_module
from gflow_cli.services.sound_generators._audio_fit import has_audio_transcoder
from gflow_cli.services.sound_plan import Cost, Sound

_SOUND = Sound("door", "door slam", 2.0, source="openverse")


def _hit(
    ident: str,
    seconds: float | None,
    *,
    licence: str = "by",
    version: str = "4.0",
    url: str | None = None,
) -> dict[str, Any]:
    return {
        "id": ident,
        "title": f"Title {ident}",
        "creator": "bennstir",
        "license": licence,
        "license_version": version,
        "url": url or f"https://cdn.example/{ident}.mp3",
        "foreign_landing_url": f"https://freesound.example/{ident}",
        "attribution": f'"Title {ident}" by bennstir is licensed under CC BY {version}.',
        "duration": None if seconds is None else int(seconds * 1000),
    }


def _wav(seconds: float) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(22_050)
        out.writeframes(b"\x00\x00" * int(22_050 * seconds))
    return buffer.getvalue()


def _generator(
    hits: list[dict[str, Any]],
    requests: list[httpx.Request],
    *,
    audio: bytes = b"ID3audio",
    content_type: str = "audio/mpeg",
) -> OpenverseSoundGenerator:
    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "api.openverse.org":
            return httpx.Response(200, json={"results": hits})
        return httpx.Response(200, content=audio, headers={"content-type": content_type})

    return OpenverseSoundGenerator(transport=httpx.MockTransport(handle))


def _failing(response: Callable[[], httpx.Response]) -> OpenverseSoundGenerator:
    return OpenverseSoundGenerator(transport=httpx.MockTransport(lambda _r: response()))


def test_a_sound_is_searched_with_the_prompt_and_only_reusable_licences() -> None:
    requests: list[httpx.Request] = []
    _generator([_hit("a", 2.0)], requests).generate(_SOUND)

    query = parse_qs(requests[0].url.query.decode())
    assert query["q"] == ["door slam"]
    assert query["license"] == ["cc0,by"]
    assert query["license_type"] == ["commercial,modification"]
    assert "gflow" in requests[0].headers["user-agent"]


def test_search_limits_sources_to_freesound_and_jamendo() -> None:
    requests: list[httpx.Request] = []
    _generator([_hit("a", 2.0)], requests).generate(_SOUND)

    query = parse_qs(requests[0].url.query.decode())
    assert query["source"] == ["freesound,jamendo"]


def test_the_clip_closest_above_the_requested_length_is_downloaded_unchanged() -> None:
    requests: list[httpx.Request] = []
    hits = [_hit("long", 9.0), _hit("close", 2.0), _hit("short", 1.0)]

    made = _generator(hits, requests).generate(_SOUND)

    assert requests[1].url.path == "/close.mp3"
    assert made.audio_bytes == b"ID3audio"
    assert made.provenance.delivered_seconds == 2.0
    assert made.provenance.requested_seconds == 2.0


def test_when_every_clip_is_shorter_the_longest_is_kept_and_its_length_recorded() -> None:
    requests: list[httpx.Request] = []

    made = _generator([_hit("a", 0.5), _hit("b", 1.4)], requests).generate(_SOUND)

    assert requests[1].url.path == "/b.mp3"
    assert made.provenance.delivered_seconds == 1.4


def test_provenance_carries_the_licence_credit_and_a_zero_cost() -> None:
    made = _generator([_hit("a", 2.0)], []).generate(_SOUND)

    provenance = made.provenance
    assert provenance.source == "openverse"
    assert provenance.licence == "CC BY 4.0"
    assert provenance.attribution == '"Title a" by bennstir is licensed under CC BY 4.0.'
    assert provenance.public_url == "https://freesound.example/a"
    assert provenance.cost == Cost(0, "credits")
    assert provenance.prompt == "door slam"


def test_a_cc0_clip_is_recorded_as_cc0() -> None:
    hit = _hit("a", 2.0, licence="cc0", version="1.0")

    made = _generator([hit], []).generate(_SOUND)

    assert made.provenance.licence == "CC0 1.0"


@pytest.mark.parametrize("licence", ["by-sa", "by-nc", "by-nd", "pdm"])
def test_a_licence_a_film_cannot_carry_is_never_chosen(licence: str) -> None:
    requests: list[httpx.Request] = []

    with pytest.raises(ConfigurationError) as caught:
        _generator([_hit("a", 2.0, licence=licence)], requests).generate(_SOUND)

    assert caught.value.charged == "no"
    assert len(requests) == 1  # nothing was downloaded


def test_a_clip_without_a_length_is_skipped() -> None:
    requests: list[httpx.Request] = []

    made = _generator([_hit("blank", None), _hit("b", 2.0)], requests).generate(_SOUND)

    assert requests[1].url.path == "/b.mp3"
    assert made.provenance.delivered_seconds == 2.0


def test_no_match_is_a_refusal_naming_the_prompt_and_charging_nothing() -> None:
    with pytest.raises(ConfigurationError) as caught:
        _generator([], []).generate(_SOUND)

    assert "door slam" in caught.value.detail
    assert caught.value.charged == "no"


def test_a_reply_that_is_not_audio_is_refused() -> None:
    generator = _generator([_hit("a", 2.0)], [], audio=b"<html>", content_type="text/html")

    with pytest.raises(ConfigurationError) as caught:
        generator.generate(_SOUND)

    assert caught.value.charged == "no"


def test_the_search_rate_limit_is_a_rate_limit_error() -> None:
    generator = _failing(lambda: httpx.Response(429, headers={"retry-after": "7"}))

    with pytest.raises(RateLimitError):
        generator.generate(_SOUND)


def test_a_server_failure_is_a_network_error_that_charged_nothing() -> None:
    with pytest.raises(NetworkError) as caught:
        _failing(lambda: httpx.Response(503)).generate(_SOUND)

    assert caught.value.charged == "no"


def test_an_unreachable_host_is_a_network_error_that_charged_nothing() -> None:
    def refuse(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    generator = OpenverseSoundGenerator(transport=httpx.MockTransport(refuse))

    with pytest.raises(NetworkError) as caught:
        generator.generate(_SOUND)

    assert caught.value.charged == "no"


def test_a_malformed_search_reply_is_refused() -> None:
    generator = _failing(lambda: httpx.Response(200, content=b"not json"))

    with pytest.raises(ConfigurationError):
        generator.generate(_SOUND)


def test_a_redirect_is_not_followed() -> None:
    generator = _failing(lambda: httpx.Response(302, headers={"location": "https://evil.example"}))

    with pytest.raises(ConfigurationError):
        generator.generate(_SOUND)


def test_the_source_is_free_and_any_length_is_accepted() -> None:
    generator = OpenverseSoundGenerator()

    generator.check(Sound("x", "rain", 600.0, source="openverse"))
    assert generator.expected_cost(_SOUND) == 0


def test_influence_is_refused_because_a_search_cannot_follow_it() -> None:
    with pytest.raises(ConfigurationError, match="influence") as caught:
        OpenverseSoundGenerator().check(Sound("x", "rain", 2.0, 0.5, source="openverse"))

    assert caught.value.charged == "no"


def test_a_missing_transcoder_is_refused_before_any_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_audio_fit, "has_audio_transcoder", lambda: False)

    with pytest.raises(ConfigurationError, match="PyAV") as caught:
        OpenverseSoundGenerator().check(_SOUND)

    assert caught.value.charged == "no"


@pytest.mark.parametrize(
    "url",
    [
        "http://cdn.example/a.mp3",
        "https://127.0.0.1/a.mp3",
        "https://169.254.169.254/a.mp3",
        "file:///etc/passwd",
    ],
)
def test_a_file_url_that_is_not_a_public_https_host_is_never_fetched(url: str) -> None:
    requests: list[httpx.Request] = []

    with pytest.raises(ConfigurationError):
        _generator([_hit("a", 2.0, url=url)], requests).generate(_SOUND)

    assert len(requests) == 1  # only the search


@pytest.mark.parametrize(
    "url",
    [
        "https://localhost/a.mp3",
        "https://localhost./a.mp3",
        "https://sub.localhost/a.mp3",
        "https://intranet/a.mp3",
        "https://intranet./a.mp3",
        "https://[::1]/a.mp3",
        "https://127.0.0.1./a.mp3",
        "https://127.1/a.mp3",
        "https://2852039166/a.mp3",
        "https://0x7f000001/a.mp3",
        "https://0x7f.0.0.1/a.mp3",
        "https://0x7f.0x00.0x00.0x01/a.mp3",
        "https://0177.0.0.1/a.mp3",
        "https://0177.0000.0000.0001/a.mp3",
    ],
)
def test_localhost_single_label_and_alternate_ip_hosts_are_refused(url: str) -> None:
    assert not openverse_module._is_https_hostname(url)  # pyright: ignore[reportPrivateUsage]


def test_multi_label_https_host_with_numeric_subdomain_is_accepted() -> None:
    assert openverse_module._is_https_hostname("https://01.cdn.example/a.mp3")  # pyright: ignore[reportPrivateUsage]


def test_a_file_over_the_size_cap_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(openverse_module, "_MAX_BYTES", 10)

    with pytest.raises(ConfigurationError) as caught:
        _generator([_hit("a", 2.0)], [], audio=b"ID3" + b"x" * 50).generate(_SOUND)

    assert caught.value.charged == "no"


def test_audio_that_is_not_mp3_is_converted_rather_than_saved_under_an_mp3_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[float] = []

    def fit(raw: bytes, seconds: float, *, loop: bool = True) -> tuple[bytes, float]:
        asked.append(seconds)
        return b"ID3converted", 1.9

    monkeypatch.setattr(openverse_module, "fit_audio_to_mp3", fit)

    made = _generator([_hit("a", 2.0)], [], audio=b"RIFFwav", content_type="audio/wav").generate(
        _SOUND
    )

    assert asked == [2.0]
    assert made.audio_bytes == b"ID3converted"
    assert made.provenance.delivered_seconds == 1.9


def test_a_rate_limit_charged_nothing() -> None:
    with pytest.raises(RateLimitError) as caught:
        _failing(lambda: httpx.Response(429)).generate(_SOUND)

    assert caught.value.charged == "no"


@pytest.mark.skipif(not has_audio_transcoder(), reason="needs PyAV or ffmpeg")
def test_a_clip_longer_than_requested_is_trimmed_to_the_requested_length() -> None:
    generator = _generator([_hit("long", 4.0)], [], audio=_wav(4.0), content_type="audio/wav")

    made = generator.generate(_SOUND)

    assert made.provenance.delivered_seconds == pytest.approx(2.0, abs=0.1)
    assert made.audio_bytes != _wav(4.0)


def test_the_trim_is_asked_for_only_when_the_clip_is_longer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[float] = []

    def fit(raw: bytes, seconds: float, *, loop: bool = True) -> tuple[bytes, float]:
        asked.append(seconds)
        return b"trimmed", seconds

    monkeypatch.setattr(openverse_module, "fit_audio_to_mp3", fit)

    _generator([_hit("a", 2.0)], []).generate(_SOUND)
    assert asked == []
    made = _generator([_hit("a", 5.0)], []).generate(_SOUND)

    assert asked == [2.0]
    assert made.audio_bytes == b"trimmed"


def test_the_router_dispatches_the_openverse_source() -> None:
    router = SourceRouterSoundGenerator({"openverse": _generator([_hit("a", 2.0)], [])})

    assert router.expected_cost(_SOUND) == 0
    assert router.generate(_SOUND).provenance.source == "openverse"


@pytest.mark.parametrize(
    ("head", "is_mp3"),
    [(b"ID3\x04", True), (b"\xff\xfb\x90", True), (b"\xff\xf1\x50", False), (b"RIFF", False)],
)
def test_only_mp3_bytes_are_saved_unconverted(head: bytes, is_mp3: bool) -> None:
    assert openverse_module._is_mp3(head + b"\x00" * 8) is is_mp3  # pyright: ignore[reportPrivateUsage]


def test_a_shorter_non_mp3_clip_is_converted_at_its_own_length_never_looped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[float] = []

    def fit(raw: bytes, seconds: float, *, loop: bool = True) -> tuple[bytes, float]:
        asked.append(seconds)
        return b"ID3converted", seconds

    monkeypatch.setattr(openverse_module, "fit_audio_to_mp3", fit)

    _generator([_hit("a", 1.4)], [], audio=b"RIFFwav", content_type="audio/wav").generate(_SOUND)

    assert asked == [1.4]


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (httpx.ReadTimeout("slow"), TransportTimeoutError),
        (httpx.ConnectError("down"), NetworkError),
    ],
)
def test_a_failure_fetching_the_file_is_mapped_and_charged_nothing(
    failure: httpx.HTTPError, error: type[Exception]
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.openverse.org":
            return httpx.Response(200, json={"results": [_hit("a", 2.0)]})
        raise failure

    generator = OpenverseSoundGenerator(transport=httpx.MockTransport(handle))

    with pytest.raises(error) as caught:
        generator.generate(_SOUND)

    assert getattr(caught.value, "charged", None) == "no"


def test_the_files_own_rate_limit_is_a_rate_limit_error() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.openverse.org":
            return httpx.Response(200, json={"results": [_hit("a", 2.0)]})
        return httpx.Response(429)

    with pytest.raises(RateLimitError):
        OpenverseSoundGenerator(transport=httpx.MockTransport(handle)).generate(_SOUND)


@pytest.mark.parametrize("attribution", [None, "", "   "])
def test_a_cc_by_clip_without_a_credit_line_is_never_chosen(attribution: str | None) -> None:
    uncredited = {**_hit("a", 2.0), "attribution": attribution}
    credited = _hit("b", 2.0)

    made = _generator([uncredited, credited], []).generate(_SOUND)

    assert made.provenance.public_url == "https://freesound.example/b"


def test_a_cc0_clip_needs_no_credit_line() -> None:
    hit = {**_hit("a", 2.0, licence="cc0", version="1.0"), "attribution": None}

    made = _generator([hit], []).generate(_SOUND)

    assert made.provenance.attribution == ""


def test_a_clip_that_cannot_be_decoded_charged_nothing() -> None:
    generator = _generator([_hit("a", 9.0)], [], audio=b"ID3 not really audio")

    with pytest.raises(ConfigurationError) as caught:
        generator.generate(_SOUND)

    assert caught.value.charged == "no"


def _generator_by_path(
    hits: list[dict[str, Any]],
    files: dict[str, httpx.Response],
    requests: list[httpx.Request],
) -> OpenverseSoundGenerator:
    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "api.openverse.org":
            return httpx.Response(200, json={"results": hits})
        return files[request.url.path]

    return OpenverseSoundGenerator(transport=httpx.MockTransport(handle))


_GOOD = httpx.Response(200, content=b"ID3audio", headers={"content-type": "audio/mpeg"})


@pytest.mark.parametrize(
    "refused",
    [
        httpx.Response(404),
        httpx.Response(302, headers={"location": "https://evil.example"}),
        httpx.Response(200, content=b"<html>", headers={"content-type": "text/html"}),
    ],
)
def test_a_refused_file_falls_back_to_the_next_ranked_clip(refused: httpx.Response) -> None:
    requests: list[httpx.Request] = []
    hits = [_hit("close", 2.0), _hit("next", 2.2)]  # within the trim tolerance
    files = {"/close.mp3": refused, "/next.mp3": _GOOD}

    made = _generator_by_path(hits, files, requests).generate(_SOUND)

    assert [r.url.path for r in requests[1:]] == ["/close.mp3", "/next.mp3"]
    assert made.provenance.public_url == "https://freesound.example/next"


def test_at_most_three_clips_are_tried_before_the_last_refusal_is_raised() -> None:
    requests: list[httpx.Request] = []
    hits = [_hit(name, 2.0 + i) for i, name in enumerate("abcd")]
    files = {f"/{name}.mp3": httpx.Response(404) for name in "abcd"}

    with pytest.raises(ConfigurationError) as caught:
        _generator_by_path(hits, files, requests).generate(_SOUND)

    assert [r.url.path for r in requests[1:]] == ["/a.mp3", "/b.mp3", "/c.mp3"]
    assert caught.value.charged == "no"
    assert "file" in caught.value.detail
    assert "run the plan again" not in (caught.value.remediation_hint or "").lower()


def test_a_licence_without_a_version_names_only_the_licence() -> None:
    hit = {**_hit("a", 2.0), "license_version": None}

    made = _generator([hit], []).generate(_SOUND)

    assert made.provenance.licence == "CC BY"


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (httpx.Response(429, headers={"retry-after": "5"}), RateLimitError),
        (httpx.Response(503), NetworkError),
        (httpx.ConnectError("down"), NetworkError),
    ],
)
def test_rate_limit_or_network_error_on_first_file_stops_without_trying_next(
    outcome: httpx.Response | httpx.HTTPError, expected: type[Exception]
) -> None:
    requests: list[httpx.Request] = []
    hits = [_hit("close", 2.0), _hit("next", 2.2)]

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "api.openverse.org":
            return httpx.Response(200, json={"results": hits})
        if request.url.path == "/close.mp3":
            if isinstance(outcome, httpx.HTTPError):
                raise outcome
            return outcome
        return _GOOD

    generator = OpenverseSoundGenerator(transport=httpx.MockTransport(handle))

    with pytest.raises(expected) as caught:
        generator.generate(_SOUND)

    assert [r.url.path for r in requests[1:]] == ["/close.mp3"]
    assert getattr(caught.value, "charged", None) == "no"


@pytest.mark.parametrize("url", ["https://a\u00ad.example/a.mp3", "https://xn--a.example/a.mp3"])
def test_a_file_url_httpx_cannot_send_is_refused_as_charging_nothing(url: str) -> None:
    with pytest.raises(ConfigurationError) as caught:
        _generator([_hit("a", 2.0, url=url)], []).generate(_SOUND)

    assert caught.value.charged == "no"


@pytest.mark.parametrize(
    "broken",
    [{"license": ["by"]}, {"url": "https://[bad"}],
)
def test_a_malformed_result_is_skipped_and_the_rest_are_kept(broken: dict[str, Any]) -> None:
    requests: list[httpx.Request] = []
    hits = [{**_hit("bad", 2.0), **broken}, _hit("good", 2.0)]

    _generator(hits, requests).generate(_SOUND)

    assert requests[1].url.path == "/good.mp3"


def test_a_result_with_a_length_that_is_not_a_number_is_not_a_clip() -> None:
    # Python's JSON reader accepts a bare NaN, so a reply can carry one.
    assert openverse_module._clip({**_hit("bad", 2.0), "duration": float("nan")}) is None


@pytest.mark.parametrize("seconds", [float("inf"), float("nan")])
def test_a_length_that_is_not_finite_is_refused_before_any_request(seconds: float) -> None:
    with pytest.raises(ConfigurationError) as caught:
        OpenverseSoundGenerator().check(Sound("door", "door slam", seconds, source="openverse"))

    assert caught.value.charged == "no"


@pytest.mark.skipif(not has_audio_transcoder(), reason="needs PyAV or ffmpeg")
@pytest.mark.parametrize("transcoder", ["pyav", "ffmpeg"])
def test_a_clip_shorter_than_its_reported_length_is_never_looped(
    transcoder: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if transcoder == "ffmpeg":
        if _audio_fit.shutil.which("ffmpeg") is None:
            pytest.skip("needs ffmpeg")
        real_find_spec = _audio_fit.importlib.util.find_spec
        monkeypatch.setattr(
            _audio_fit.importlib.util,
            "find_spec",
            lambda name, *a: None if name == "av" else real_find_spec(name, *a),  # pyright: ignore[reportUnknownLambdaType]
        )
    generator = _generator([_hit("a", 4.0)], [], audio=_wav(1.0), content_type="audio/wav")

    made = generator.generate(_SOUND)

    assert made.provenance.delivered_seconds == pytest.approx(1.0, abs=0.1)
