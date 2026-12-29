# SPDX-License-Identifier: MIT
"""Offline tests for ``words/1`` word-level timing sidecars (#2102)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import sys
import types
import wave
from pathlib import Path
from typing import Any

import httpx
import pytest

from gflow_cli.errors import ConfigurationError, WireFormatError
from gflow_cli.services.audio_narration import narrate
from gflow_cli.services.sound_generators._audio_fit import fit_audio_to_mp3
from gflow_cli.services.speech_ports import SynthesisRequest
from gflow_cli.services.speech_synthesizers.edge import EdgeTtsSynthesizer
from gflow_cli.services.speech_synthesizers.elevenlabs import ElevenLabsTtsSynthesizer
from gflow_cli.services.word_timings import (
    SCHEMA_VERSION,
    WordTiming,
    audio_duration_ms,
    build_sidecar_document,
    infer_language,
    sidecar_path_for,
    validate_word_timings,
    words_from_character_alignment,
    write_sidecar_atomic,
)


def _wav_bytes(frames: int = 1600, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x00\x00" * frames)
    return buf.getvalue()


def test_sidecar_path_preserves_audio_extension(tmp_path: Path) -> None:
    assert sidecar_path_for(tmp_path / "narration.mp3") == tmp_path / "narration.mp3.words.json"


def test_validate_word_timings_accepts_monotonic_tokens() -> None:
    validate_word_timings(
        [WordTiming("The", 0, 120), WordTiming("harbour,", 120, 480), WordTiming("now.", 480, 480)],
        duration_ms=500,
    )


@pytest.mark.parametrize(
    ("words", "duration_ms", "match"),
    [
        ([], 100, "no word-level timings"),
        ([WordTiming("", 0, 10)], 100, "empty text"),
        ([WordTiming("\ud800", 0, 10)], 100, "valid UTF-8"),
        ([WordTiming("a", 0, 10)], -1, "non-negative"),
        ([WordTiming("a", 0, 10)], True, "non-negative"),  # type: ignore[arg-type]
        ([WordTiming("a", True, 10)], 100, "integer"),  # type: ignore[arg-type]
        ([WordTiming("a", 0, 1.5)], 100, "integer"),  # type: ignore[arg-type]
        ([WordTiming("a", -1, 10)], 100, "out-of-range"),
        ([WordTiming("a", 20, 10)], 100, "out-of-range"),
        ([WordTiming("a", 50, 60), WordTiming("b", 40, 70)], 100, "backwards"),
    ],
)
def test_validate_word_timings_rejects_bad_inputs(
    words: list[WordTiming], duration_ms: int, match: str
) -> None:
    with pytest.raises(WireFormatError, match=match):
        validate_word_timings(words, duration_ms)


def test_words_from_character_alignment_groups_tokens_and_punctuation() -> None:
    chars = list("Hi,  you!")
    starts = [0.0, 0.1, 0.2, 0.25, 0.3, 0.35, 0.45, 0.55, 0.65]
    ends = [0.1, 0.2, 0.25, 0.3, 0.35, 0.45, 0.55, 0.65, 0.8]

    assert words_from_character_alignment(chars, starts, ends) == (
        WordTiming("Hi,", 0, 250),
        WordTiming("you!", 350, 800),
    )


@pytest.mark.parametrize(
    ("chars", "starts", "ends", "match"),
    [
        ([], [], [], "mismatched"),
        (["a", "b"], [0.0], [0.1], "mismatched"),
        (["a"], [-0.1], [0.1], "negative"),
        (["a"], [float("nan")], [0.1], "finite"),
        (["a"], [1e308], [1e308], "finite"),
        (["a"], [10**400], [10**400], "overflow"),
        (["a"], [True], [0.1], "finite"),  # type: ignore[list-item]
        (["a"], [0.5], [0.2], "precedes"),
        (["a", "b"], [0.5, 0.1], [0.6, 0.7], "backward"),
        (["a", "b"], [0.1, 0.2], [0.6, 0.4], "backward"),
        ([None], [0.0], [0.1], "character at index 0 is not a string"),
        ([" ", " "], [0.0, 0.1], [0.1, 0.2], "no spoken word"),
    ],
)
def test_words_from_character_alignment_rejects_corrupt_data(
    chars: list[object], starts: list[float], ends: list[float], match: str
) -> None:
    with pytest.raises(WireFormatError, match=match):
        words_from_character_alignment(chars, starts, ends)


def test_audio_duration_ms_requires_readable_audio() -> None:
    assert audio_duration_ms(_wav_bytes(frames=1600, rate=16000), "audio/wav") == 100
    with pytest.raises(WireFormatError, match="duration"):
        audio_duration_ms(b"not-audio", "audio/mpeg")


def test_sidecar_temp_collision_preserves_unowned_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("secrets.token_hex", lambda _: "collision")
    other = tmp_path / ".words-collision.tmp"
    other.write_bytes(b"unrelated")
    with pytest.raises(ConfigurationError):
        write_sidecar_atomic(tmp_path / "voice.words.json", {})
    assert other.read_bytes() == b"unrelated"


@pytest.mark.parametrize(
    ("voice", "provider", "expected"),
    [
        ("en-US-AndrewNeural", "edge", "en"),
        ("zh-CN-XiaoxiaoNeural", "edge", "zh"),
        ("voice123", "elevenlabs", "und"),
        (None, "edge", "und"),
    ],
)
def test_infer_language(voice: str | None, provider: str, expected: str) -> None:
    assert infer_language(voice, provider) == expected


def test_build_and_write_sidecar_document_atomically(tmp_path: Path) -> None:
    audio = b"mp3bytes"
    out_file = tmp_path / "narration.mp3"
    doc = build_sidecar_document(
        out_file=out_file,
        audio_bytes=audio,
        duration_ms=400,
        language="en",
        provider="edge",
        source="native",
        words=[WordTiming("Hello", 10, 200), WordTiming("world.", 210, 390)],
    )
    assert doc == {
        "schema": SCHEMA_VERSION,
        "audio": {
            "file": "narration.mp3",
            "duration_ms": 400,
            "sha256": hashlib.sha256(audio).hexdigest(),
        },
        "language": "en",
        "provider": "edge",
        "source": "native",
        "words": [
            {"text": "Hello", "start_ms": 10, "end_ms": 200},
            {"text": "world.", "start_ms": 210, "end_ms": 390},
        ],
    }
    sidecar = sidecar_path_for(out_file)
    write_sidecar_atomic(sidecar, doc)
    assert json.loads(sidecar.read_text(encoding="utf-8")) == doc
    with pytest.raises(ConfigurationError, match="audio was saved") as caught:
        write_sidecar_atomic(sidecar, doc, saved_audio=out_file)
    assert str(out_file) in str(caught.value)


def _install_fake_edge_tts(
    monkeypatch: pytest.MonkeyPatch, chunks: list[dict[str, Any]], seen_kwargs: list[dict[str, Any]]
) -> None:
    fake_mod = types.ModuleType("edge_tts")
    exc_mod = types.ModuleType("edge_tts.exceptions")

    class NoAudioReceived(Exception):  # noqa: N818 - matches edge_tts.exceptions name
        pass

    exc_mod.NoAudioReceived = NoAudioReceived  # type: ignore[attr-defined]

    class Communicate:
        def __init__(
            self,
            text: str,
            voice: str = "",
            rate: str = "+0%",
            pitch: str = "+0Hz",
            boundary: str = "SentenceBoundary",
            connect_timeout: int = 10,
            receive_timeout: int = 60,
        ) -> None:
            seen_kwargs.append({"text": text, "voice": voice, "boundary": boundary})

        async def stream(self):
            for chunk in chunks:
                yield chunk

    fake_mod.Communicate = Communicate  # type: ignore[attr-defined]
    fake_mod.exceptions = exc_mod  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "edge_tts", fake_mod)
    monkeypatch.setitem(sys.modules, "edge_tts.exceptions", exc_mod)


def test_edge_tts_collects_native_word_boundaries(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    _install_fake_edge_tts(
        monkeypatch,
        [
            {"type": "WordBoundary", "offset": 1_200_000, "duration": 1_400_000, "text": "The"},
            {"type": "audio", "data": b"mp3"},
            {"type": "WordBoundary", "offset": 2_600_000, "duration": 4_600_000, "text": "harbour"},
        ],
        seen,
    )
    res = EdgeTtsSynthesizer().synthesize(
        SynthesisRequest("The harbour", "en-GB-SoniaNeural", timings=True)
    )
    assert seen == [
        {"text": "The harbour", "voice": "en-GB-SoniaNeural", "boundary": "WordBoundary"}
    ]
    assert res.audio_bytes == b"mp3"
    assert res.timing_source == "native"
    assert res.language == "en"
    assert res.words == (WordTiming("The", 120, 260), WordTiming("harbour", 260, 720))


def test_edge_tts_timings_rejects_missing_or_malformed_word_boundaries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []
    _install_fake_edge_tts(monkeypatch, [{"type": "audio", "data": b"mp3"}], seen)
    with pytest.raises(WireFormatError, match="no word-boundary"):
        EdgeTtsSynthesizer().synthesize(SynthesisRequest("Hi", "en-US-AndrewNeural", timings=True))

    _install_fake_edge_tts(
        monkeypatch,
        [
            {"type": "WordBoundary", "offset": -10, "duration": 100, "text": "Hi"},
            {"type": "audio", "data": b"mp3"},
        ],
        seen,
    )
    with pytest.raises(WireFormatError, match="malformed WordBoundary"):
        EdgeTtsSynthesizer().synthesize(SynthesisRequest("Hi", "en-US-AndrewNeural", timings=True))


def test_elevenlabs_timings_uses_with_timestamps_endpoint() -> None:
    secret = "sk-el-timings-secret-123"
    seen: list[httpx.Request] = []
    audio_b64 = base64.b64encode(b"ID3mp3").decode("ascii")

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(
            200,
            headers={"character-cost": "6"},
            json={
                "audio_base64": audio_b64,
                "alignment": {
                    "characters": list("Hi ya"),
                    "character_start_times_seconds": [0.0, 0.1, 0.2, 0.3, 0.4],
                    "character_end_times_seconds": [0.1, 0.2, 0.3, 0.4, 0.5],
                },
            },
        )

    adapter = ElevenLabsTtsSynthesizer(api_key=secret, transport=httpx.MockTransport(handler))
    res = adapter.synthesize(SynthesisRequest("Hi ya", "voice123", timings=True))
    assert (
        str(seen[0].url) == "https://api.elevenlabs.io/v1/text-to-speech/voice123/with-timestamps"
    )
    assert seen[0].headers["accept"] == "application/json"
    assert res.audio_bytes == b"ID3mp3"
    assert res.cost == 6
    assert res.timing_source == "native"
    assert res.words == (WordTiming("Hi", 0, 200), WordTiming("ya", 300, 500))


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        json.dumps([]).encode(),
        json.dumps({"alignment": {}}).encode(),
        json.dumps({"audio_base64": "!!!bad!!!", "alignment": {}}).encode(),
        json.dumps({"audio_base64": "é", "alignment": {}}).encode(),
        json.dumps({"audio_base64": base64.b64encode(b"").decode(), "alignment": {}}).encode(),
    ],
)
def test_elevenlabs_timings_malformed_reply_is_charged_maybe(body: bytes) -> None:
    secret = "sk-el-timings-secret-999"
    adapter = ElevenLabsTtsSynthesizer(
        api_key=secret,
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=body)),
    )
    with pytest.raises(WireFormatError) as caught:
        adapter.synthesize(SynthesisRequest("Secret narration", "voice123", timings=True))
    assert caught.value.charged == "maybe"
    assert caught.value.route == "voice.tts.elevenlabs.timings"
    assert caught.value.to_problem_details()["next_action"] == "reconcile"
    assert secret not in str(caught.value)
    assert "Secret narration" not in str(caught.value)


@pytest.mark.parametrize(
    "alignment",
    [
        None,
        {"characters": ["a"]},
        {
            "characters": ["a", "b"],
            "character_start_times_seconds": [0.5, 0.1],
            "character_end_times_seconds": [0.6, 0.2],
        },
        {
            "characters": ["\ud800"],
            "character_start_times_seconds": [0.0],
            "character_end_times_seconds": [0.2],
        },
        {
            "characters": ["a"],
            "character_start_times_seconds": [-1.0],
            "character_end_times_seconds": [0.2],
        },
    ],
)
def test_elevenlabs_invalid_alignment_keeps_billed_audio(tmp_path: Path, alignment: Any) -> None:
    target = tmp_path / "voice.mp3"
    audio, _ = fit_audio_to_mp3(_wav_bytes(), 1.0)
    payload = {"audio_base64": base64.b64encode(audio).decode(), "alignment": alignment}
    adapter = ElevenLabsTtsSynthesizer(
        api_key="test-key",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=json.dumps(payload))),
    )
    result = adapter.synthesize(SynthesisRequest("hello", "v1", timings=True))
    assert result.timing_error is not None
    with pytest.raises(WireFormatError) as caught:
        narrate(
            text="hello",
            voice="v1",
            provider="elevenlabs",
            max_credits=10,
            out_file=target,
            timings=True,
            synthesizer=adapter,
        )
    assert target.read_bytes() == audio
    assert str(target) in caught.value.detail
    assert "alignment" in caught.value.detail.lower()
    assert caught.value.charged == "yes"
    assert caught.value.resolved_next_action() == "reconcile"
    assert not sidecar_path_for(target).exists()


def test_write_sidecar_atomic_non_utf8_filename_preserves_error_contract(tmp_path: Path) -> None:
    saved_audio = tmp_path / "voice-\udcff.mp3"
    sidecar = tmp_path / "voice.words.json"
    doc = build_sidecar_document(
        out_file=saved_audio,
        audio_bytes=b"ID3",
        duration_ms=400,
        language="en",
        provider="elevenlabs",
        source="native",
        words=[WordTiming("Hello", 10, 200)],
    )
    with pytest.raises(ConfigurationError, match="audio was saved") as caught:
        write_sidecar_atomic(sidecar, doc, charged="yes", saved_audio=saved_audio)
    assert caught.value.charged == "yes"
    assert caught.value.to_problem_details()["next_action"] == "reconcile"
    assert str(saved_audio) in str(caught.value)
    assert not sidecar.exists()
    assert list(tmp_path.glob(".words-*.tmp")) == []
