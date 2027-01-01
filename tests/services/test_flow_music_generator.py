"""Google Flow Music sound-generation adapter and PyAV audio fitting tests (#1539)."""

from __future__ import annotations

import io
import json
import time
import wave
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import av
import httpx
import pytest

from gflow_cli import config
from gflow_cli.auth.flow_music import FlowMusicSession, save_music_session
from gflow_cli.errors import ConfigurationError, GFlowError, ProviderCreditsError, exit_code_for
from gflow_cli.services import sound_generation
from gflow_cli.services.sound_generation import generate_sounds
from gflow_cli.services.sound_generators import FlowMusicSoundGenerator, flow_music
from gflow_cli.services.sound_generators._audio_fit import fit_audio_to_mp3
from gflow_cli.services.sound_plan import Cost, Sound

_PUBLIC_URL = "https://media.flowmusic.app/clips/clip-1.m4a"
_ACCESS = "eyJsecret-flow-music-access-token"
_REFRESH = "secret-flow-music-refresh-token"


def _wav_bytes(seconds: float, rate: int = 48_000) -> bytes:
    buf = io.BytesIO()
    n_frames = max(1, round(seconds * rate))
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x01\x00\xff\xff" * n_frames)
    return buf.getvalue()


def _mp3_duration(mp3_bytes: bytes) -> float:
    with av.open(io.BytesIO(mp3_bytes), mode="r") as container:
        stream = next(s for s in container.streams if s.type == "audio")
        samples = sum(frame.samples for frame in container.decode(stream))
        return samples / float(stream.rate)


@pytest.fixture
def profile_with_music(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    config.reset_settings()
    pdir = home / "profile_demo"
    save_music_session(
        pdir,
        FlowMusicSession(
            access_token=_ACCESS,
            refresh_token=_REFRESH,
            apikey="public-anon",
            expires_at=int(time.time()) + 3600,
        ),
    )
    yield pdir
    config.reset_settings()


def _sse_body() -> str:
    """Both tool results in one stream: each call reads only its own tool's."""
    return (
        'event: conversation_id\ndata: {"id":"conv-1"}\n\n'
        'event: message\ndata: {"parts":[{"part_kind":"tool-return",'
        '"tool_name":"lyria__write_song_plan","content":{"song_plan_id":"plan-1"}}]}\n\n'
        'event: part\ndata: {"status":"final","part":{"part_kind":"tool-return",'
        '"tool_name":"lyria__generate_song","content":{"operation_id":"op-1","clip_id":"clip-1"}}}\n\n'
        "event: final\ndata: {}\n\n"
    )


def test_fit_audio_to_mp3_trims_longer_and_loops_shorter_audio() -> None:
    trimmed_mp3, trimmed_s = fit_audio_to_mp3(_wav_bytes(4.0), 2.0)
    assert trimmed_s == 2.0
    assert abs(_mp3_duration(trimmed_mp3) - 2.0) <= 0.15

    looped_mp3, looped_s = fit_audio_to_mp3(_wav_bytes(0.6), 2.0)
    assert looped_s == 2.0
    assert abs(_mp3_duration(looped_mp3) - 2.0) <= 0.15


def test_check_enforces_public_clips_flag_range_and_no_influence() -> None:
    sound = Sound("cue", "ambient piano", 30.0, source="flow-music")
    with pytest.raises(ConfigurationError, match="allow-public-clips") as caught:
        FlowMusicSoundGenerator(allow_public_clips=False).check(sound)
    assert caught.value.charged == "no"

    with pytest.raises(ConfigurationError, match="influence"):
        FlowMusicSoundGenerator(allow_public_clips=True).check(
            Sound("cue", "ambient piano", 30.0, influence=0.4, source="flow-music")
        )

    with pytest.raises(ConfigurationError, match="0.5 to 600"):
        FlowMusicSoundGenerator(allow_public_clips=True).check(
            Sound("cue", "ambient piano", 601.0, source="flow-music")
        )

    assert FlowMusicSoundGenerator(allow_public_clips=True).expected_cost(sound) == 5


def test_generate_full_wire_roundtrip_trims_audio_and_keeps_bearer_off_gcs(
    profile_with_music: Path,
) -> None:
    audio_fixture = _wav_bytes(3.5)
    state: dict[str, Any] = {"tokens": 600, "requests": [], "calls": [], "naps": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"].append(request)
        host, path = request.url.host, request.url.path
        if host == "media.flowmusic.app":
            assert "authorization" not in {k.lower() for k in request.headers}
            return httpx.Response(200, content=audio_fixture)
        assert request.headers["Authorization"] == f"Bearer {_ACCESS}"
        if path == "/__api/billing/credits":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "tokens_remaining": state["tokens"],
                        "credits_remaining": state["tokens"] // 12,
                    }
                },
            )
        if path == "/__api/producer/tool-call":
            state["calls"].append(json.loads(request.content))
            return httpx.Response(200, json={"job_id": "job-1"})
        if path == "/__api/messages/job-1/stream":
            return httpx.Response(
                200, text=_sse_body(), headers={"content-type": "text/event-stream"}
            )
        if path == "/__api/audio-create-song-status/op-1":
            return httpx.Response(200, json={"status": "complete"})
        if path == "/__api/clips":
            return httpx.Response(
                200,
                json={
                    "clips": {
                        "clip-1": {
                            "duration": {"status": "completed", "value": 3.5},
                            "audio_url": _PUBLIC_URL,
                        }
                    }
                },
            )
        raise AssertionError(f"unexpected request {request.method} {request.url}")

    def nap(_s: float) -> None:
        state["naps"] += 1
        if state["naps"] == 3:  # Flow Music debits the song seconds after delivering it
            state["tokens"] = 540

    gen = FlowMusicSoundGenerator(
        profile_dir=profile_with_music,
        allow_public_clips=True,
        transport=httpx.MockTransport(handler),
        sleep=nap,
    )
    made = gen.generate(Sound("cue", "calm felt piano", 2.0, source="flow-music"))
    assert abs(_mp3_duration(made.audio_bytes) - 2.0) <= 0.15
    prov = made.provenance
    assert prov.source == "flow-music"
    assert prov.cost is None  # not debited yet: the caller saves the file, then settles
    assert state["naps"] == 0
    assert made.settle_cost is not None
    assert made.settle_cost() == Cost(5, "credits")
    assert prov.requested_seconds == 2.0
    assert prov.delivered_seconds == 2.0
    assert prov.public_url == _PUBLIC_URL
    assert "Google Terms of Service" in prov.licence
    plan, song = state["calls"]
    assert plan["part"]["tool_name"] == "lyria__write_song_plan"
    assert plan["part"]["args"] == {
        "user_intent": "calm felt piano, length 0:03, instrumental, no vocals",
        "reference_clip_ids": [],
        "region_edits": [],
        "title": "cue",
    }
    assert "conversation_id" not in plan
    assert song["part"]["tool_name"] == "lyria__generate_song"
    assert song["part"]["args"] == {"song_plan_id": "plan-1", "prompt_strength": 1}
    assert song["conversation_id"] == "conv-1"
    assert {call["client_context"]["selected_model"] for call in (plan, song)} == {"Lyria 4"}


def test_a_song_flow_music_never_debits_states_no_cost(
    profile_with_music: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        flow_music,
        "fit_audio_with_duration",
        lambda _raw, seconds, **_kw: (b"mp3", seconds, seconds),
    )
    naps: list[float] = []
    monkeypatch.setattr(flow_music.time, "monotonic", lambda: 1000.0 + sum(naps))
    gen = FlowMusicSoundGenerator(
        profile_dir=profile_with_music,
        allow_public_clips=True,
        transport=_failing_at("nowhere", 200),  # the balance stays at 600
        sleep=naps.append,
    )
    made = gen.generate(Sound("cue", "calm felt piano", 2.0, source="flow-music"))
    assert made.settle_cost is not None
    assert made.settle_cost() is None
    assert 30 <= sum(naps) <= 40  # the debit was measured up to 17 s late


@pytest.mark.parametrize("failure", [429, 503, "timeout", "no plan", "no conversation"])
def test_a_song_plan_that_fails_is_free_and_nothing_is_submitted(
    profile_with_music: Path, failure: int | str
) -> None:
    tools: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/__api/billing/credits":
            return httpx.Response(200, json={"data": {"tokens_remaining": 600}})
        if request.url.path == "/__api/producer/tool-call":
            tools.append(json.loads(request.content)["part"]["tool_name"])
            if failure == "timeout":
                raise httpx.ReadTimeout("no reply", request=request)
            if isinstance(failure, int):
                return httpx.Response(failure)
            return httpx.Response(200, json={"job_id": "job-1"})
        if failure == "no conversation":
            return httpx.Response(200, text=_sse_body().replace("conversation_id", "other"))
        return httpx.Response(200, text="event: final\ndata: {}\n\n")

    error = _generate_error(profile_with_music, httpx.MockTransport(handler))
    assert error.charged == "no"
    assert tools == ["lyria__write_song_plan"]


def _music_plan(folder: Path) -> Path:
    plan = folder / "plan.toml"
    plan.write_text(
        'out = "out"\n[[sounds]]\nid = "cue"\nprompt = "calm piano"\nseconds = 2\n'
        'source = "flow-music"\n',
        encoding="utf-8",
    )
    return plan


def test_a_stop_during_the_free_plan_buys_no_song(
    profile_with_music: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools: list[str] = []
    wire = _failing_at("nowhere", 200)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/__api/producer/tool-call":
            tools.append(json.loads(request.content)["part"]["tool_name"])
        return wire.handle_request(request)

    real = FlowMusicSoundGenerator

    def build(**kwargs: Any) -> FlowMusicSoundGenerator:
        kwargs |= {"profile_dir": profile_with_music, "transport": httpx.MockTransport(handler)}
        return real(**kwargs)

    monkeypatch.setattr(sound_generation, "FlowMusicSoundGenerator", build)
    report = generate_sounds(
        _music_plan(tmp_path), allow_public_clips=True, should_stop=lambda: bool(tools)
    )
    assert tools == ["lyria__write_song_plan"]
    assert [outcome.status for outcome in report.outcomes] == ["skipped"]
    assert report.payload()["spent_is_lower_bound"] is False


def test_a_paid_song_is_on_disk_before_the_wait_for_its_debit(
    profile_with_music: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        flow_music,
        "fit_audio_with_duration",
        lambda _raw, seconds, **_kw: (b"mp3", seconds, seconds),
    )
    saved = tmp_path / "out" / "cue.mp3"

    def killed(_s: float) -> None:
        assert saved.read_bytes() == b"mp3"
        raise KeyboardInterrupt

    plan = _music_plan(tmp_path)
    gen = FlowMusicSoundGenerator(
        profile_dir=profile_with_music,
        allow_public_clips=True,
        transport=_failing_at("nowhere", 200),
        sleep=killed,
    )
    with pytest.raises(KeyboardInterrupt):
        generate_sounds(plan, generator=gen)
    [again] = generate_sounds(plan, generator=gen).outcomes  # sends nothing: the file is kept
    assert again.status == "kept"
    assert again.provenance is not None and again.provenance.public_url == _PUBLIC_URL


def test_a_paid_song_whose_manifest_cannot_be_written_is_reported_charged(
    profile_with_music: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        flow_music,
        "fit_audio_with_duration",
        lambda _raw, seconds, **_kw: (b"mp3", seconds, seconds),
    )

    write = sound_generation._write_atomically
    manifest_writes = 0

    def disk_full_once(path: Path, data: bytes, *, charged: Any) -> None:
        nonlocal manifest_writes
        if path.name == "manifest.json":
            manifest_writes += 1
            if manifest_writes == 1:  # recording the paid file, before its rename
                raise ConfigurationError(
                    "disk full", charged=charged, remediation_hint="Free space."
                )
        write(path, data, charged=charged)

    monkeypatch.setattr(sound_generation, "_write_atomically", disk_full_once)
    gen = FlowMusicSoundGenerator(
        profile_dir=profile_with_music,
        allow_public_clips=True,
        transport=_failing_at("nowhere", 200),
        sleep=lambda _s: None,
    )
    report = generate_sounds(_music_plan(tmp_path), generator=gen)
    assert report.halted is not None and report.halted.charged == "yes"
    assert report.unknown == ["cue"]


def test_a_late_debit_replaces_the_unknown_charge(
    profile_with_music: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        flow_music,
        "fit_audio_with_duration",
        lambda _raw, seconds, **_kw: (b"mp3", seconds, seconds),
    )
    monkeypatch.setattr(FlowMusicSoundGenerator, "_settled_cost", lambda *_a: Cost(5, "credits"))
    gen = FlowMusicSoundGenerator(
        profile_dir=profile_with_music,
        allow_public_clips=True,
        transport=_failing_at("nowhere", 200),
    )
    report = generate_sounds(_music_plan(tmp_path), generator=gen, max_credits=5).payload()
    assert (report["spent"], report["spent_is_lower_bound"]) == (5, False)
    assert report["sounds"][0]["cost"] == {"amount": 5, "unit": "credits"}


def test_the_wait_for_a_debit_ends_on_time_when_balance_reads_are_slow(
    profile_with_music: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = iter(range(0, 10_000, 20))  # every look at the clock is 20 s later
    reads: list[int] = []
    monkeypatch.setattr(flow_music.time, "monotonic", lambda: float(next(clock)))
    monkeypatch.setattr(flow_music, "_read_tokens_best_effort", lambda _c: reads.append(1) or None)
    gen = FlowMusicSoundGenerator(profile_dir=profile_with_music, sleep=lambda _s: None)
    session = FlowMusicSession(_ACCESS, _REFRESH, "public-anon", 0)
    assert gen._settled_cost(session, 600) is None  # noqa: SLF001
    assert len(reads) <= 3


def test_preflight_refuses_insufficient_credits_without_submitting(
    profile_with_music: Path,
) -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(200, json={"data": {"tokens_remaining": 36, "credits_remaining": 3}})

    gen = FlowMusicSoundGenerator(
        profile_dir=profile_with_music,
        allow_public_clips=True,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(ProviderCreditsError) as caught:
        gen.generate(Sound("cue", "ambient", 10.0, source="flow-music"))
    assert exit_code_for(caught.value) == 37
    assert paths == ["/__api/billing/credits"]


def test_401_on_balance_refreshes_session_once_and_retries(profile_with_music: Path) -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.host, request.url.path))
        if request.url.host == "sb.flowmusic.app":
            return httpx.Response(
                200,
                json={
                    "access_token": "fresh-access",
                    "refresh_token": "fresh-refresh",
                    "expires_in": 3600,
                },
            )
        if request.headers.get("Authorization") == f"Bearer {_ACCESS}":
            return httpx.Response(401)
        return httpx.Response(200, json={"data": {"tokens_remaining": 12, "credits_remaining": 1}})

    gen = FlowMusicSoundGenerator(
        profile_dir=profile_with_music,
        allow_public_clips=True,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(ProviderCreditsError):
        gen.generate(Sound("cue", "ambient", 10.0, source="flow-music"))
    assert calls == [
        ("www.flowmusic.app", "/__api/billing/credits"),
        ("sb.flowmusic.app", "/auth/v1/token"),
        ("www.flowmusic.app", "/__api/billing/credits"),
    ]


def test_mixed_source_plan_with_max_credits_is_refused_before_any_request(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "mixed.toml"
    plan.write_text(
        'out = "sounds"\n'
        '[[sounds]]\nid = "sfx"\nprompt = "knock"\nseconds = 2\nsource = "elevenlabs"\n'
        '[[sounds]]\nid = "cue"\nprompt = "piano"\nseconds = 10\nsource = "flow-music"\n',
        encoding="utf-8",
    )
    with pytest.raises(ConfigurationError, match="mixes multiple providers") as caught:
        generate_sounds(plan, max_credits=20, allow_public_clips=True)
    assert caught.value.charged == "no"


def test_a_free_source_does_not_make_a_plan_mixed_for_max_credits(tmp_path: Path) -> None:
    plan = tmp_path / "free.toml"
    plan.write_text(
        'out = "sounds"\n'
        '[[sounds]]\nid = "sfx"\nprompt = "knock"\nseconds = 2\nsource = "elevenlabs"\n'
        '[[sounds]]\nid = "door"\nprompt = "door slam"\nseconds = 3\nsource = "openverse"\n',
        encoding="utf-8",
    )

    report = generate_sounds(plan, max_credits=20, dry_run=True)

    assert report.expected_cost == 20  # the free sound adds nothing
    assert report.halted is None


def test_audio_fit_errors_and_ffmpeg_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    from gflow_cli.services.sound_generators import _audio_fit

    with pytest.raises(ConfigurationError, match="Could not decode"):
        fit_audio_to_mp3(b"not-audio", 1.0)

    monkeypatch.setattr(_audio_fit.importlib.util, "find_spec", lambda _name: None)
    monkeypatch.setattr(_audio_fit.shutil, "which", lambda _name: None)
    with pytest.raises(ConfigurationError, match="requires PyAV"):
        _audio_fit.require_audio_transcoder()

    monkeypatch.setattr(_audio_fit.shutil, "which", lambda _name: "ffmpeg")

    def fake_run(argv: list[str], **_kw: Any) -> Any:
        Path(argv[-1]).write_bytes(b"ID3ffmpeg")
        return type("Proc", (), {"returncode": 0})()

    monkeypatch.setattr(_audio_fit.subprocess, "run", fake_run)
    mp3, delivered = _audio_fit.fit_audio_to_mp3(b"raw", 1.5)
    assert mp3 == b"ID3ffmpeg"
    assert delivered == 1.5

    monkeypatch.setattr(
        _audio_fit.subprocess, "run", lambda _argv, **_kw: type("Proc", (), {"returncode": 1})()
    )
    with pytest.raises(ConfigurationError, match="ffmpeg could not trim"):
        _audio_fit.fit_audio_to_mp3(b"raw", 1.5)


def test_fit_audio_to_mp3_empty_frames_message_is_source_neutral() -> None:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(48_000)
        wav.writeframes(b"")

    with pytest.raises(ConfigurationError, match="empty audio frames") as caught:
        fit_audio_to_mp3(buf.getvalue(), 1.0)

    assert "Flow Music" not in caught.value.detail


def test_flow_music_wire_helpers_and_error_mappings(profile_with_music: Path) -> None:
    from gflow_cli.errors import NetworkError, RateLimitError, TransportTimeoutError
    from gflow_cli.services.sound_generators import flow_music as fm

    parts = fm.parse_sse_parts(
        [
            ": keep-alive",
            "id: 1",
            "event: message",
            'data: {"parts":[{"part_kind":"tool-return","tool_name":"lyria__generate_song",'
            '"content":"{\\"operation_id\\":\\"o9\\",\\"clip_id\\":\\"c9\\"}"}]}',
            "",
        ]
    )
    assert fm.extract_tool_return(parts, "lyria__generate_song") == {
        "operation_id": "o9",
        "clip_id": "c9",
    }
    assert fm._compute_cost(None, 50) is None  # noqa: SLF001
    assert fm._compute_cost(50, 60) is None  # noqa: SLF001

    with pytest.raises(ProviderCreditsError):
        fm._check_status(httpx.Response(402), charged="no")  # noqa: SLF001
    with pytest.raises(RateLimitError):
        fm._check_status(httpx.Response(429, headers={"Retry-After": "10"}), charged="no")  # noqa: SLF001
    with pytest.raises(NetworkError):
        fm._check_status(httpx.Response(502), charged="maybe")  # noqa: SLF001
    with pytest.raises(ConfigurationError, match="redirected"):
        fm._check_status(httpx.Response(302), charged="no")  # noqa: SLF001
    with pytest.raises(ConfigurationError, match="refused"):
        fm._check_status(httpx.Response(400), charged="no")  # noqa: SLF001
    with pytest.raises(ConfigurationError, match="non-JSON"):
        fm._json_dict(httpx.Response(200, text="oops"), charged="maybe")  # noqa: SLF001
    with pytest.raises(ConfigurationError, match="unexpected JSON shape"):
        fm._json_dict(httpx.Response(200, json=[1, 2]), charged="maybe")  # noqa: SLF001

    def timeout_handler(_r: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout")

    def connect_handler(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    gen_to = FlowMusicSoundGenerator(
        profile_dir=profile_with_music,
        allow_public_clips=True,
        transport=httpx.MockTransport(timeout_handler),
    )
    with pytest.raises(TransportTimeoutError):
        gen_to.generate(Sound("cue", "piano", 2.0, source="flow-music"))

    gen_net = FlowMusicSoundGenerator(
        profile_dir=profile_with_music,
        allow_public_clips=True,
        transport=httpx.MockTransport(connect_handler),
    )
    with pytest.raises(NetworkError):
        gen_net.generate(Sound("cue", "piano", 2.0, source="flow-music"))

    def failed_op_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/__api/billing/credits":
            return httpx.Response(200, json={"data": {"credits_remaining": 20}})
        if request.url.path == "/__api/producer/tool-call":
            return httpx.Response(200, json={"job_id": "job-x"})
        if request.url.path == "/__api/messages/job-x/stream":
            return httpx.Response(200, text=_sse_body())
        return httpx.Response(200, json={"status": "failed"})

    gen_fail = FlowMusicSoundGenerator(
        profile_dir=profile_with_music,
        allow_public_clips=True,
        transport=httpx.MockTransport(failed_op_handler),
    )
    with pytest.raises(ConfigurationError, match="status=failed"):
        gen_fail.generate(Sound("cue", "piano", 2.0, source="flow-music"))


def test_flow_music_edge_responses_and_profile_resolution(
    profile_with_music: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing_job_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/__api/billing/credits":
            return httpx.Response(200, json={"data": {"tokens_remaining": 600}})
        return httpx.Response(200, json={})

    with pytest.raises(ConfigurationError, match="job_id"):
        FlowMusicSoundGenerator(
            profile_dir=profile_with_music,
            allow_public_clips=True,
            transport=httpx.MockTransport(missing_job_handler),
        ).generate(Sound("cue", "piano", 2.0, source="flow-music"))

    def empty_stream_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/__api/billing/credits":
            return httpx.Response(200, json={"data": {"tokens_remaining": 600}})
        if request.url.path == "/__api/producer/tool-call":
            return httpx.Response(200, json={"job_id": "job-empty"})
        return httpx.Response(200, text="event: final\ndata: {}\n\n")

    with pytest.raises(ConfigurationError, match="without a lyria__write_song_plan"):
        FlowMusicSoundGenerator(
            profile_dir=profile_with_music,
            allow_public_clips=True,
            transport=httpx.MockTransport(empty_stream_handler),
        ).generate(Sound("cue", "piano", 2.0, source="flow-music"))

    def empty_download_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "media.flowmusic.app":
            return httpx.Response(200, content=b"")
        if request.url.path == "/__api/billing/credits":
            return httpx.Response(200, json={"data": {"tokens_remaining": 600}})
        if request.url.path == "/__api/producer/tool-call":
            return httpx.Response(200, json={"job_id": "job-dl"})
        if request.url.path == "/__api/messages/job-dl/stream":
            return httpx.Response(200, text=_sse_body())
        if request.url.path == "/__api/audio-create-song-status/op-1":
            return httpx.Response(200, json={"status": "complete"})
        return httpx.Response(
            200,
            json={
                "clips": {
                    "clip-1": {
                        "duration": {"status": "completed"},
                        "audio_url": _PUBLIC_URL,
                    }
                }
            },
        )

    with pytest.raises(ConfigurationError, match="empty bytes"):
        FlowMusicSoundGenerator(
            profile_dir=profile_with_music,
            allow_public_clips=True,
            transport=httpx.MockTransport(empty_download_handler),
        ).generate(Sound("cue", "piano", 2.0, source="flow-music"))

    empty_home = tmp_path / "empty_home"
    empty_home.mkdir()
    monkeypatch.setenv("GFLOW_CLI_HOME", str(empty_home))
    config.reset_settings()
    with pytest.raises(ConfigurationError):
        FlowMusicSoundGenerator(allow_public_clips=True)._resolved_profile_dir()  # noqa: SLF001


def test_flow_music_parses_float_billing_credits(profile_with_music: Path) -> None:
    audio_bytes = _wav_bytes(3.0)
    calls = {"credits": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "media.flowmusic.app":
            return httpx.Response(200, content=audio_bytes)
        if request.url.path == "/__api/billing/credits":
            calls["credits"] += 1
            tokens = 360360.0 if calls["credits"] == 1 else 360300.0
            credits_rem = 30030.0 if calls["credits"] == 1 else 30025.0
            return httpx.Response(
                200, json={"data": {"tokens_remaining": tokens, "credits_remaining": credits_rem}}
            )
        if request.url.path == "/__api/producer/tool-call":
            return httpx.Response(200, json={"job_id": "job-float"})
        if request.url.path == "/__api/messages/job-float/stream":
            return httpx.Response(200, text=_sse_body())
        if request.url.path == "/__api/audio-create-song-status/op-1":
            return httpx.Response(200, json={"status": "complete"})
        return httpx.Response(
            200,
            json={
                "clips": {
                    "clip-1": {
                        "duration": {"status": "completed"},
                        "audio_url": _PUBLIC_URL,
                    }
                }
            },
        )

    gen = FlowMusicSoundGenerator(
        profile_dir=profile_with_music,
        allow_public_clips=True,
        transport=httpx.MockTransport(handler),
    )
    generated = gen.generate(Sound("float_cue", "ambient strings", 2.0, source="flow-music"))
    assert generated.settle_cost is not None
    assert generated.settle_cost() == Cost(5, "credits")

    low_gen = FlowMusicSoundGenerator(
        profile_dir=profile_with_music,
        allow_public_clips=True,
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(200, json={"data": {"tokens_remaining": 24.0}})
        ),
    )
    with pytest.raises(ProviderCreditsError):
        low_gen.generate(Sound("low_float", "piano", 2.0, source="flow-music"))


def _failing_at(stage: str, status: int) -> httpx.MockTransport:
    """The happy wire, except that *stage* (a path fragment) answers *status*."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/__api/producer/tool-call":
            path += "/" + json.loads(request.content)["part"]["tool_name"]
        if stage in path:
            return httpx.Response(status)
        if path == "/__api/billing/credits":
            return httpx.Response(200, json={"data": {"tokens_remaining": 600}})
        if path.startswith("/__api/producer/tool-call"):
            return httpx.Response(200, json={"job_id": "job-1"})
        if path == "/__api/messages/job-1/stream":
            return httpx.Response(200, text=_sse_body())
        if path == "/__api/audio-create-song-status/op-1":
            return httpx.Response(200, json={"status": "complete"})
        if path == "/__api/clips":
            done = {"duration": {"status": "completed"}, "audio_url": _PUBLIC_URL}
            return httpx.Response(200, json={"clips": {"clip-1": done}})
        return httpx.Response(200, content=b"not audio")

    return httpx.MockTransport(handler)


def _generate_error(profile: Path, transport: httpx.MockTransport) -> GFlowError:
    gen = FlowMusicSoundGenerator(
        profile_dir=profile,
        allow_public_clips=True,
        transport=transport,
        sleep=lambda _s: None,
    )
    with pytest.raises(GFlowError) as raised:
        gen.generate(Sound("cue", "calm felt piano", 2.0, source="flow-music"))
    return raised.value


def test_a_5xx_submit_may_have_billed_and_is_not_retryable(profile_with_music: Path) -> None:
    error = _generate_error(profile_with_music, _failing_at("generate_song", 503))
    assert (error.charged, error.next_action, error.retryable) == ("maybe", "reconcile", False)


@pytest.mark.parametrize("status", [402, 429])
def test_no_failure_after_an_accepted_job_claims_nothing_was_charged(
    profile_with_music: Path, status: int
) -> None:
    error = _generate_error(profile_with_music, _failing_at("song-status", status))
    assert error.charged == "maybe"
    assert error.retryable is False
    assert "job-1" in error.detail


def test_a_paid_clip_that_cannot_be_transcoded_is_reported_with_its_url(
    profile_with_music: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: Any, **_kwargs: Any) -> tuple[bytes, float, float]:
        raise RuntimeError("encoder exploded")

    monkeypatch.setattr(flow_music, "fit_audio_with_duration", boom)
    error = _generate_error(profile_with_music, _failing_at("nowhere", 200))
    assert error.charged == "yes"
    assert _PUBLIC_URL in error.detail


def test_a_submit_that_times_out_is_not_retryable(profile_with_music: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/__api/producer/tool-call":
            if b"generate_song" in request.content:
                raise httpx.ReadTimeout("no reply", request=request)
            return httpx.Response(200, json={"job_id": "job-1"})
        if request.url.path == "/__api/messages/job-1/stream":
            return httpx.Response(200, text=_sse_body())
        return httpx.Response(200, json={"data": {"tokens_remaining": 600}})

    error = _generate_error(profile_with_music, httpx.MockTransport(handler))
    assert (error.charged, error.next_action, error.retryable) == ("maybe", "reconcile", False)
    assert "retry" not in (error.remediation_hint or "")
    plan = profile_with_music / "plan.toml"
    plan.write_text(
        'out = "out"\n[[sounds]]\nid = "cue"\nprompt = "calm piano"\nseconds = 2\n'
        'source = "flow-music"\n',
        encoding="utf-8",
    )
    gen = FlowMusicSoundGenerator(
        profile_dir=profile_with_music,
        allow_public_clips=True,
        transport=httpx.MockTransport(handler),
        sleep=lambda _s: None,
    )
    assert generate_sounds(plan, generator=gen).payload()["spent_is_lower_bound"] is True


@pytest.mark.parametrize("status", [402, 429])
def test_a_refused_submit_claims_nothing_was_charged(profile_with_music: Path, status: int) -> None:
    error = _generate_error(profile_with_music, _failing_at("generate_song", status))
    assert error.charged == "no"


def test_a_paid_failure_is_counted_and_its_clip_url_survives_a_rerun(
    profile_with_music: Path, tmp_path: Path
) -> None:
    plan = tmp_path / "plan.toml"
    plan.write_text(
        'out = "out"\n[[sounds]]\nid = "cue"\nprompt = "calm piano"\nseconds = 2\n'
        'source = "flow-music"\n',
        encoding="utf-8",
    )
    gen = FlowMusicSoundGenerator(
        profile_dir=profile_with_music,
        allow_public_clips=True,
        transport=_failing_at("never", 500),  # every call succeeds; the clip is not audio
        sleep=lambda _s: None,
    )

    report = generate_sounds(plan, generator=gen)

    assert report.payload()["spent_is_lower_bound"] is True
    generate_sounds(plan, generator=gen, should_stop=lambda: True)  # a rerun that skips it
    record = json.loads((tmp_path / "out" / "manifest.json").read_text(encoding="utf-8"))
    [attempt] = record["sounds"]["cue"]["failed_attempts"]
    assert (attempt["job"], attempt["charged"]) == ("job-1", "yes")
    assert _PUBLIC_URL in attempt["error"]


def test_resampled_audio_carries_no_frame_padding(monkeypatch: pytest.MonkeyPatch) -> None:
    from gflow_cli.services.sound_generators import _audio_fit

    seen: list[int] = []
    real = _audio_fit._slice_or_loop_pcm

    def spy(pcm: bytes, target_bytes: int) -> bytes:
        seen.append(len(pcm))
        return real(pcm, target_bytes)

    monkeypatch.setattr(_audio_fit, "_slice_or_loop_pcm", spy)
    _audio_fit._fit_with_pyav(_wav_bytes(1.0, rate=44_100), 1.0)

    assert abs(seen[0] - 48_000 * 4) <= 4 * 4  # a few samples of resampler delay, no padding


@pytest.mark.parametrize(
    ("seconds", "asked"), [(0.5, "0:01"), (60.0, "1:03"), (180.0, "3:09"), (300.0, "5:15")]
)
def test_a_song_is_asked_for_longer_so_that_it_is_trimmed_not_looped(
    seconds: float, asked: str
) -> None:
    args = flow_music._song_plan_args(Sound("cue", "piano", seconds, source="flow-music"))
    assert f", length {asked}, " in args["user_intent"]


def test_a_failed_tool_call_quotes_what_flow_music_said(profile_with_music: Path) -> None:
    said = '{"type": "tool_call_failure", "message": "Error while streaming parts"}'  # live shape
    wire = _failing_at("nowhere", 200)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/stream"):
            return httpx.Response(200, text=f"event: error\ndata: {said}\n\n")
        return wire.handle_request(request)

    error = _generate_error(profile_with_music, httpx.MockTransport(handler))
    assert "Error while streaming parts" in error.detail
    assert error.charged == "no"


def test_a_quoted_flow_music_error_is_masked_and_printable(profile_with_music: Path) -> None:
    secret = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJlLXZhbHVl"  # noqa: S105
    said = json.dumps({"message": f"refused\x1b[31m\nAuthorization: Bearer {secret}"})
    wire = _failing_at("nowhere", 200)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/stream"):
            return httpx.Response(200, text=f"event: error\ndata: {said}\n\n")
        return wire.handle_request(request)

    detail = _generate_error(profile_with_music, httpx.MockTransport(handler)).detail
    assert "refused" in detail
    assert secret not in detail
    assert detail.isprintable()


# 480: an earlier song's late debit landed with this one's, so neither amount is this song's.
@pytest.mark.parametrize("after", [600, 570, 480])
def test_a_balance_that_did_not_move_by_one_song_states_no_charge(after: int) -> None:
    assert flow_music._compute_cost(600, after) is None


def test_a_balance_too_large_to_convert_is_unknown() -> None:
    reply = httpx.Response(200, content=b'{"data": {"credits_remaining": 1e308}}')
    assert flow_music._parse_tokens(reply) is None


def test_a_stream_that_never_ends_a_line_stops_at_the_deadline(
    profile_with_music: Path,
) -> None:
    sent: list[int] = []

    def trickle() -> Iterator[bytes]:
        for i in range(1000):
            sent.append(i)
            yield b"x"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=trickle())

    gen = FlowMusicSoundGenerator(profile_dir=profile_with_music, poll_timeout_s=0)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(GFlowError):
            gen._follow_stream(client, "job-1", "lyria__generate_song", charged="maybe")

    assert len(sent) < 10


@pytest.mark.parametrize("status", [429, 503])
def test_a_clip_read_that_fails_after_completion_is_charged(
    profile_with_music: Path, status: int
) -> None:
    error = _generate_error(profile_with_music, _failing_at("clips", status))
    assert error.charged == "yes"
    assert "Run the plan again" not in (error.remediation_hint or "")
    assert "check www.flowmusic.app" in (error.remediation_hint or "").lower()


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_stream_lines_split_on_every_sse_separator_across_chunks(newline: str) -> None:
    body = newline.join(["event: final", "data: x", "", "tail"]).encode()
    reply = httpx.Response(200, content=iter([bytes([b]) for b in body]))
    lines = list(flow_music._lines_until(reply, time.monotonic() + 60))
    assert lines == ["event: final", "data: x", "", "tail"]


def test_a_final_bare_cr_is_delivered_without_another_read() -> None:
    def body() -> Iterator[bytes]:
        yield b"event: final\rdata: {}\r\r"
        raise AssertionError("read past the finished event")

    lines = flow_music._lines_until(httpx.Response(200, content=body()), time.monotonic() + 60)

    assert [next(lines), next(lines), next(lines)] == ["event: final", "data: {}", ""]


def test_fit_audio_with_duration_supports_start_offset_and_wav_output() -> None:
    from gflow_cli.services.sound_generators._audio_fit import fit_audio_with_duration

    raw = _wav_bytes(4.0)
    wav_out, delivered, full = fit_audio_with_duration(
        raw, 1.5, start_seconds=1.0, output_format="wav", charged="no"
    )
    assert abs(full - 4.0) <= 0.05
    assert abs(delivered - 1.5) <= 0.05
    with wave.open(io.BytesIO(wav_out), "rb") as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (2, 2, 48_000)
        assert abs(w.getnframes() / 48_000 - 1.5) <= 0.05

    with pytest.raises(ConfigurationError, match="past the end") as caught:
        fit_audio_with_duration(raw, 1.0, start_seconds=5.0, output_format="mp3", charged="no")
    assert caught.value.charged == "no"


def test_generate_prefers_wav_url_and_saves_rich_metadata(profile_with_music: Path) -> None:
    import hashlib

    wav_fixture = _wav_bytes(3.0)
    wav_url = "https://media.flowmusic.app/clips/clip-1.wav"
    fetched: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host == "media.flowmusic.app":
            assert "authorization" not in {k.lower() for k in request.headers}
            fetched.append(str(request.url))
            return httpx.Response(200, content=wav_fixture, headers={"content-type": "audio/wav"})
        if path == "/__api/billing/credits":
            return httpx.Response(200, json={"data": {"tokens_remaining": 600}})
        if path == "/__api/producer/tool-call":
            return httpx.Response(200, json={"job_id": "job-1"})
        if path == "/__api/messages/job-1/stream":
            return httpx.Response(200, text=_sse_body())
        if path == "/__api/audio-create-song-status/op-1":
            return httpx.Response(200, json={"status": "complete"})
        if path == "/__api/clips":
            return httpx.Response(
                200,
                json={
                    "clips": {
                        "clip-1": {
                            "duration": {"status": "completed", "value": 3.0},
                            "audio_url": _PUBLIC_URL,
                            "wav_url": wav_url,
                            "title": "Felt Piano",
                            "model": "Lyria 4",
                            "lyrics": "[instrumental]",
                        }
                    }
                },
            )
        raise AssertionError(f"unexpected {request.url}")

    gen = FlowMusicSoundGenerator(
        profile_dir=profile_with_music,
        allow_public_clips=True,
        transport=httpx.MockTransport(handler),
    )
    sound = Sound("cue", "calm piano", 1.5, start=0.5, format="wav", source="flow-music")
    made = gen.generate(sound)
    assert fetched == [wav_url]
    assert made.complete_audio == wav_fixture
    assert made.complete_ext == "wav"
    prov = made.provenance
    assert prov.clip_id == "clip-1"
    assert prov.audio_url == _PUBLIC_URL
    assert prov.wav_url == wav_url
    assert prov.full_file == "cue.full.wav"
    assert prov.full_duration_seconds == 3.0
    assert prov.full_sha256 == hashlib.sha256(wav_fixture).hexdigest()
    assert prov.title == "Felt Piano"
    assert prov.model == "Lyria 4"
    assert prov.lyrics == "[instrumental]"
    assert prov.start == 0.5
    assert prov.generated_at is not None and prov.generated_at.endswith("Z")


def test_restore_complete_audio_refreshes_clip_and_refuses_missing_or_corrupt(
    profile_with_music: Path,
) -> None:
    import hashlib

    raw_bytes = _wav_bytes(2.0)
    fresh_url = "https://media.flowmusic.app/clips/clip-1-fresh.wav"
    digest = hashlib.sha256(raw_bytes).hexdigest()
    state: dict[str, Any] = {"mode": "refresh"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "media.flowmusic.app":
            assert "authorization" not in {k.lower() for k in request.headers}
            if str(request.url) == _PUBLIC_URL:
                return httpx.Response(404)
            if str(request.url) == fresh_url:
                return httpx.Response(
                    200, content=b"tampered" if state["mode"] == "bad_sha" else raw_bytes
                )
        if request.url.path == "/__api/clips":
            if state["mode"] == "missing":
                return httpx.Response(200, json={"clips": {}})
            return httpx.Response(
                200,
                json={
                    "clips": {
                        "clip-1": {
                            "duration": {"status": "completed", "value": 2.0},
                            "audio_url": fresh_url,
                        }
                    }
                },
            )
        raise AssertionError(f"unexpected {request.url}")

    gen = FlowMusicSoundGenerator(
        profile_dir=profile_with_music,
        allow_public_clips=True,
        transport=httpx.MockTransport(handler),
    )
    sound = Sound("cue", "piano", 1.0, source="flow-music")
    earlier = {
        "clip_id": "clip-1",
        "audio_url": _PUBLIC_URL,
        "full_file": "cue.full.wav",
        "full_sha256": digest,
    }
    restored, ext, updates = gen.restore_complete_audio(sound, earlier)
    assert restored == raw_bytes
    assert ext == "wav"
    assert updates["audio_url"] == fresh_url

    state["mode"] = "bad_sha"
    with pytest.raises(ConfigurationError, match="SHA-256") as sha_err:
        gen.restore_complete_audio(sound, earlier)
    assert sha_err.value.charged == "no"
    assert sha_err.value.next_action == "fix_input"

    state["mode"] = "missing"
    with pytest.raises(ConfigurationError, match="could not be restored") as miss_err:
        gen.restore_complete_audio(sound, earlier)
    assert miss_err.value.charged == "no"
    assert miss_err.value.next_action == "fix_input"


def test_fit_audio_rejects_huge_finite_start_without_overflow() -> None:
    from gflow_cli.services.sound_generators._audio_fit import fit_audio_with_duration

    with pytest.raises(ConfigurationError, match="past the end") as caught:
        fit_audio_with_duration(_wav_bytes(1.0), 0.5, start_seconds=1e308, charged="no")
    assert caught.value.charged == "no"

    with pytest.raises(ConfigurationError, match="past the end") as near_end:
        fit_audio_with_duration(_wav_bytes(1.0), 0.5, start_seconds=0.999999, charged="no")
    assert near_end.value.charged == "no"


def test_ffmpeg_fallback_trims_before_looping_and_does_not_fake_full_duration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.services.sound_generators import _audio_fit

    calls: list[list[str]] = []
    monkeypatch.setattr(_audio_fit.importlib.util, "find_spec", lambda _name: None)
    monkeypatch.setattr(
        _audio_fit.shutil, "which", lambda name: "ffmpeg" if name == "ffmpeg" else None
    )

    def fake_run(argv: list[str], **_kw: Any) -> Any:
        calls.append(argv)
        out = Path(argv[-1])
        if "-ss" in argv and "-stream_loop" not in argv:
            out.write_bytes(_wav_bytes(1.0))
        else:
            out.write_bytes(b"ID3trimmed")
        return type("Proc", (), {"returncode": 0, "stdout": ""})()

    monkeypatch.setattr(_audio_fit.subprocess, "run", fake_run)
    encoded, delivered, full_s = _audio_fit.fit_audio_with_duration(
        _wav_bytes(3.0), 2.0, start_seconds=2.0, output_format="mp3", charged="no"
    )
    assert encoded == b"ID3trimmed"
    assert delivered == 2.0
    assert full_s is None
    assert len(calls) == 2
    assert "-stream_loop" not in calls[0] and "-ss" in calls[0]
    assert "-stream_loop" in calls[1]

    # Empty trimmed segment with ffprobe absent raises ConfigurationError with caller's charged.
    def empty_trim(argv: list[str], **_kw: Any) -> Any:
        Path(argv[-1]).write_bytes(b"")
        return type("Proc", (), {"returncode": 0, "stdout": ""})()

    monkeypatch.setattr(_audio_fit.subprocess, "run", empty_trim)
    with pytest.raises(ConfigurationError, match="past the end") as caught:
        _audio_fit.fit_audio_with_duration(
            _wav_bytes(3.0), 1.0, start_seconds=5.0, output_format="mp3", charged="no"
        )
    assert caught.value.charged == "no"


def test_generate_attaches_complete_audio_when_fit_fails(profile_with_music: Path) -> None:
    wav_fixture = _wav_bytes(2.0)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "media.flowmusic.app":
            return httpx.Response(200, content=wav_fixture, headers={"content-type": "audio/wav"})
        path = request.url.path
        if path == "/__api/billing/credits":
            return httpx.Response(200, json={"data": {"tokens_remaining": 600}})
        if path == "/__api/producer/tool-call":
            return httpx.Response(200, json={"job_id": "job-1"})
        if path == "/__api/messages/job-1/stream":
            return httpx.Response(200, text=_sse_body())
        if path == "/__api/audio-create-song-status/op-1":
            return httpx.Response(200, json={"status": "complete"})
        if path == "/__api/clips":
            return httpx.Response(
                200,
                json={
                    "clips": {
                        "clip-1": {
                            "duration": {"status": "completed", "value": 2.0},
                            "audio_url": _PUBLIC_URL,
                        }
                    }
                },
            )
        raise AssertionError(f"unexpected {request.url}")

    gen = FlowMusicSoundGenerator(
        profile_dir=profile_with_music,
        allow_public_clips=True,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(ConfigurationError, match="past the end") as caught:
        gen.generate(Sound("cue", "calm piano", 1.0, start=10.0, source="flow-music"))
    assert vars(caught.value)["complete_audio"] == wav_fixture
    assert vars(caught.value)["accepted_provenance"].clip_id == "clip-1"
