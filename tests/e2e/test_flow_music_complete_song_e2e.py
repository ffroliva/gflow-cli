"""Hermetic end-to-end tests for Flow Music complete song saving, re-cut, and restore (#2370).

Cost: zero. Uses httpx.MockTransport + synthetic WAV audio + real PyAV/manifest I/O; no live
Flow Music account or credits required.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import struct
import time
import wave
from pathlib import Path
from typing import Any

import httpx
import pytest
from click.testing import CliRunner

from gflow_cli import config
from gflow_cli.auth.flow_music import FlowMusicSession, save_music_session
from gflow_cli.cli import main
from gflow_cli.mcp.audio_tools import gflow_generate_audio
from gflow_cli.services import sound_generation
from gflow_cli.services.sound_generators import FlowMusicSoundGenerator

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_audio]

_WAV_URL = "https://media.flowmusic.app/clips/clip-e2e.wav"
_AUDIO_URL = "https://media.flowmusic.app/clips/clip-e2e.m4a"


def _synthetic_wav(seconds: float = 2.5) -> bytes:
    rate = 48_000
    n_frames = max(1, round(seconds * rate))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(2)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        data = bytearray()
        for i in range(n_frames):
            s = int(6000 * math.sin(2 * math.pi * 220 * i / rate))
            data.extend(struct.pack("<hh", s, s))
        wav.writeframes(bytes(data))
    return buf.getvalue()


def _sse() -> str:
    return (
        'event: conversation_id\ndata: {"id":"conv-e2e"}\n\n'
        'event: message\ndata: {"parts":[{"part_kind":"tool-return",'
        '"tool_name":"lyria__write_song_plan","content":{"song_plan_id":"plan-e2e"}}]}\n\n'
        'event: part\ndata: {"status":"final","part":{"part_kind":"tool-return",'
        '"tool_name":"lyria__generate_song","content":{"operation_id":"op-e2e","clip_id":"clip-e2e"}}}\n\n'
        "event: final\ndata: {}\n\n"
    )


def _setup_fake_music(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw_wav: bytes
) -> dict[str, Any]:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    config.reset_settings()
    pdir = home / "profile_demo"
    save_music_session(
        pdir,
        FlowMusicSession(
            access_token="eyJfake-access-token",
            refresh_token="fake-refresh-token",
            apikey="public-anon",
            expires_at=int(time.time()) + 3600,
        ),
    )
    state: dict[str, Any] = {"tokens": 600, "gen_calls": 0, "missing_remote": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "media.flowmusic.app":
            assert "authorization" not in {k.lower() for k in request.headers}
            if state["missing_remote"]:
                return httpx.Response(404)
            return httpx.Response(200, content=raw_wav, headers={"content-type": "audio/wav"})
        path = request.url.path
        if path == "/__api/billing/credits":
            return httpx.Response(200, json={"data": {"tokens_remaining": state["tokens"]}})
        if path == "/__api/producer/tool-call":
            if b"lyria__generate_song" in request.content:
                state["gen_calls"] += 1
                state["tokens"] -= 60
            return httpx.Response(200, json={"job_id": "job-e2e"})
        if path == "/__api/messages/job-e2e/stream":
            return httpx.Response(200, text=_sse())
        if path == "/__api/audio-create-song-status/op-e2e":
            return httpx.Response(200, json={"status": "complete"})
        if path == "/__api/clips":
            if state["missing_remote"]:
                return httpx.Response(200, json={"clips": {}})
            return httpx.Response(
                200,
                json={
                    "clips": {
                        "clip-e2e": {
                            "duration": {"status": "completed", "value": 2.5},
                            "audio_url": _AUDIO_URL,
                            "wav_url": _WAV_URL,
                            "title": "E2E Piano",
                            "model": "Lyria 4",
                        }
                    }
                },
            )
        raise AssertionError(f"unexpected request {request.url}")

    transport = httpx.MockTransport(handler)
    real = FlowMusicSoundGenerator

    def build(**kwargs: Any) -> FlowMusicSoundGenerator:
        kwargs |= {"profile_dir": pdir, "transport": transport, "sleep": lambda _s: None}
        return real(**kwargs)

    monkeypatch.setattr(sound_generation, "FlowMusicSoundGenerator", build)
    return state


def _write_plan(tmp_path: Path, *, start: float = 0.0, fmt: str | None = None) -> Path:
    fmt_line = f'format = "{fmt}"\n' if fmt is not None else ""
    plan = tmp_path / "plan.toml"
    plan.write_text(
        'out = "sounds"\n'
        "[[sounds]]\n"
        'id = "cue"\n'
        'prompt = "calm piano"\n'
        "seconds = 1.0\n"
        f"start = {start}\n"
        'source = "flow-music"\n'
        f"{fmt_line}",
        encoding="utf-8",
    )
    return plan


def test_cli_flow_music_complete_song_recut_and_restore_e2e(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw_wav = _synthetic_wav(2.5)
    expected_sha = hashlib.sha256(raw_wav).hexdigest()
    state = _setup_fake_music(tmp_path, monkeypatch, raw_wav)
    plan = _write_plan(tmp_path, start=0.0, fmt="wav")
    runner = CliRunner()

    # 1) Generate once: saves trimmed cue.wav and untouched cue.full.wav.
    r1 = runner.invoke(main, ["audio", "generate", str(plan), "--allow-public-clips", "--json"])
    assert r1.exit_code == 0, r1.output
    p1 = json.loads(r1.stdout)
    assert p1["spent"] == 5
    assert state["gen_calls"] == 1
    full_path = tmp_path / "sounds" / "cue.full.wav"
    assert full_path.read_bytes() == raw_wav
    assert p1["sounds"][0]["full_sha256"] == expected_sha

    # 2) Re-cut with new start: 0 credits, zero generation requests.
    _write_plan(tmp_path, start=0.5, fmt="wav")
    r2 = runner.invoke(main, ["audio", "generate", str(plan), "--allow-public-clips", "--json"])
    assert r2.exit_code == 0, r2.output
    p2 = json.loads(r2.stdout)
    assert p2["spent"] == 0
    assert p2["sounds"][0]["status"] == "kept"
    assert state["gen_calls"] == 1

    # 3) Delete complete song locally -> restore for 0 credits with matching SHA-256.
    full_path.unlink()
    r3 = runner.invoke(main, ["audio", "generate", str(plan), "--allow-public-clips", "--json"])
    assert r3.exit_code == 0, r3.output
    assert state["gen_calls"] == 1
    assert hashlib.sha256(full_path.read_bytes()).hexdigest() == expected_sha

    # 4) Delete locally and remove remotely -> typed error, charged="no", never regenerates.
    full_path.unlink()
    state["missing_remote"] = True
    r4 = runner.invoke(main, ["audio", "generate", str(plan), "--allow-public-clips", "--json"])
    assert r4.exit_code != 0
    p4 = json.loads(r4.stdout)
    assert p4["status"] == "fail"
    assert p4["error"]["charged"] == "no"
    assert state["gen_calls"] == 1
    config.reset_settings()


@pytest.mark.asyncio
async def test_mcp_flow_music_complete_song_recut_and_restore_e2e(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw_wav = _synthetic_wav(2.5)
    expected_sha = hashlib.sha256(raw_wav).hexdigest()
    state = _setup_fake_music(tmp_path, monkeypatch, raw_wav)
    _write_plan(tmp_path, start=0.0, fmt="wav")

    p1 = await gflow_generate_audio("plan.toml", allow_public_clips=True)
    assert p1["status"] == "ok", p1
    assert p1["spent"] == 5
    full_path = tmp_path / "sounds" / "cue.full.wav"
    assert full_path.read_bytes() == raw_wav

    _write_plan(tmp_path, start=0.5, fmt="wav")
    p2 = await gflow_generate_audio("plan.toml", allow_public_clips=True)
    assert p2["status"] == "ok", p2
    assert p2["spent"] == 0
    assert state["gen_calls"] == 1

    full_path.unlink()
    p3 = await gflow_generate_audio("plan.toml", allow_public_clips=True)
    assert p3["status"] == "ok", p3
    assert p3["spent"] == 0
    assert hashlib.sha256(full_path.read_bytes()).hexdigest() == expected_sha

    full_path.unlink()
    state["missing_remote"] = True
    p4 = await gflow_generate_audio("plan.toml", allow_public_clips=True)
    assert p4["status"] == "error", p4
    assert p4["error"]["charged"] == "no"
    assert state["gen_calls"] == 1
    config.reset_settings()
