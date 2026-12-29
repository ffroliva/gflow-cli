from __future__ import annotations

import os

import pytest

from gflow_cli.errors import ConfigurationError
from gflow_cli.mcp.audio_tools import gflow_narrate
from tests.mcp._schema import without_titles


@pytest.mark.asyncio
async def test_gflow_narrate_returns_local_audio_result(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from gflow_cli import config
    from gflow_cli.services.audio_narration import NarrationResult

    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    config.reset_settings()
    result = NarrationResult(tmp_path / "voice.mp3", "edge", "audio/mpeg")
    monkeypatch.setattr("gflow_cli.mcp.audio_tools.narrate", lambda **_: result)
    response = await gflow_narrate(text="hello", out_file="voice.mp3")
    assert response == {
        "status": "ok",
        "out_file": str(result.out_file),
        "provider": "edge",
        "media_type": "audio/mpeg",
    }
    config.reset_settings()


@pytest.mark.asyncio
async def test_mcp_narration_provider_errors_are_typed_and_redacted(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from gflow_cli import config

    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    config.reset_settings()
    monkeypatch.setattr(
        "gflow_cli.mcp.audio_tools.narrate",
        lambda **_: (_ for _ in ()).throw(
            ConfigurationError("provider key rejected", charged="no")
        ),
    )
    response = await gflow_narrate(text="private narration", out_file="voice.wav")
    assert response["status"] == "error"
    assert response["error"]["type"] == "https://gflow-cli.dev/errors/configuration"
    assert "private narration" not in str(response)
    config.reset_settings()


@pytest.mark.asyncio
async def test_gflow_narrate_creates_missing_output_parent(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from gflow_cli import config
    from gflow_cli.services.audio_narration import NarrationResult

    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    config.reset_settings()
    target = tmp_path / "nested" / "sub" / "voice.mp3"
    assert not target.parent.exists()

    def fake_narrate(**kwargs):
        assert kwargs["out_file"].parent.is_dir()
        return NarrationResult(kwargs["out_file"], "edge", "audio/mpeg")

    monkeypatch.setattr("gflow_cli.mcp.audio_tools.narrate", fake_narrate)
    response = await gflow_narrate(text="hello", out_file="nested/sub/voice.mp3")
    assert response["status"] == "ok"
    assert target.parent.is_dir()
    config.reset_settings()


@pytest.mark.asyncio
async def test_gflow_narrate_accepts_storage_uri_configured(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from gflow_cli import config
    from gflow_cli.services.audio_narration import NarrationResult

    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("GFLOW_CLI_STORAGE_URI", "memory://test-bucket")
    config.reset_settings()
    result = NarrationResult(tmp_path / "voice.mp3", "edge", "audio/mpeg")
    monkeypatch.setattr("gflow_cli.mcp.audio_tools.narrate", lambda **_: result)
    response = await gflow_narrate(text="hello", out_file="voice.mp3")
    assert response == {
        "status": "ok",
        "out_file": str(result.out_file),
        "provider": "edge",
        "media_type": "audio/mpeg",
    }
    config.reset_settings()


@pytest.mark.asyncio
async def test_gflow_narrate_rejects_path_traversal(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from gflow_cli import config

    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path / "sandbox"))
    config.reset_settings()
    response = await gflow_narrate(text="hello", out_file="../escape.mp3")
    assert response["status"] == "error"
    assert response["error"]["type"] == "https://gflow-cli.dev/errors/bad-parameter"
    assert "output" in str(response).lower()
    config.reset_settings()


def test_gflow_narrate_is_registered_with_provider_disclosure(mcp_server) -> None:
    tool = mcp_server._tool_manager._tools["gflow_narrate"]
    properties = tool.parameters["properties"]
    assert {"text", "out_file", "provider", "voice", "rate", "pitch"} <= set(properties)
    assert "text_file" not in properties
    assert {"out_file"} <= set(tool.parameters["required"])
    assert "text is sent to the selected provider" in tool.description.lower()
    assert "flow credits" in tool.description.lower()


@pytest.mark.asyncio
async def test_gflow_narrate_parent_that_is_a_file_is_a_bad_parameter(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from gflow_cli import config

    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    config.reset_settings()
    (tmp_path / "blocked").write_text("not a directory")

    response = await gflow_narrate(text="hello", out_file="blocked/voice.mp3")

    assert response["status"] == "error"
    assert response["error"]["type"] == "https://gflow-cli.dev/errors/bad-parameter"
    assert "blocked" in response["error"]["detail"]
    config.reset_settings()


@pytest.mark.asyncio
async def test_gflow_narrate_rejects_bad_input_before_creating_folders(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from gflow_cli import config

    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    config.reset_settings()

    response = await gflow_narrate(text="   ", out_file="nested/voice.mp3")

    assert response["status"] == "error"
    assert not (tmp_path / "nested").exists()
    assert "--" not in str(response["error"].get("remediation_hint", ""))
    config.reset_settings()


# ---- gflow_voice_tts and the deprecated gflow_narrate name --------------------------------

_DESCRIPTION = (
    "Synthesize a local narration audio file. Narration text is sent to the selected "
    "provider (Microsoft Edge Read Aloud, Google Gemini, or ElevenLabs); this uses no Flow "
    "credits. Gemini requires GFLOW_CLI_GEMINI_TTS_API_KEY. ElevenLabs requires "
    "ELEVENLABS_API_KEY, a voice ID, and max_credits (1 credit per character expected), and is "
    "disabled under --no-spend. Output paths stay inside the configured output directory. "
    "With timings=true, Edge and ElevenLabs require PyAV [chain] and write "
    "<out_file>.words.json. Gemini bills for synthesis and saves audio, then returns an "
    "error because timings are unavailable."
)

# The input schema of gflow_narrate and gflow_voice_tts.
_NARRATE_SCHEMA = {
    "properties": {
        "text": {"title": "Text", "type": "string"},
        "out_file": {"title": "Out File", "type": "string"},
        "provider": {
            "default": "edge",
            "enum": ["edge", "gemini", "elevenlabs"],
            "title": "Provider",
            "type": "string",
        },
        "voice": {
            "anyOf": [{"type": "string"}, {"type": "null"}],
            "default": None,
            "title": "Voice",
        },
        "rate": {"default": "+0%", "title": "Rate", "type": "string"},
        "pitch": {"default": "+0Hz", "title": "Pitch", "type": "string"},
        "max_credits": {
            "anyOf": [{"minimum": 0, "type": "integer"}, {"type": "null"}],
            "default": None,
            "title": "Max Credits",
        },
        "timings": {"default": False, "title": "Timings", "type": "boolean"},
    },
    "required": ["text", "out_file"],
    "title": "gflow_narrateArguments",
    "type": "object",
}


def _tool(server, name: str):
    return server._tool_manager._tools[name]


@pytest.mark.asyncio
async def test_voice_tts_matches_narrate_output(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from gflow_cli import config
    from gflow_cli.mcp.audio_tools import gflow_voice_tts
    from gflow_cli.services.audio_narration import NarrationResult

    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    config.reset_settings()
    result = NarrationResult(tmp_path / "voice.mp3", "edge", "audio/mpeg")
    monkeypatch.setattr("gflow_cli.mcp.audio_tools.narrate", lambda **_: result)
    tts = await gflow_voice_tts(text="hello", out_file="voice.mp3")
    assert tts["status"] == "ok"
    assert tts == await gflow_narrate(text="hello", out_file="voice.mp3")
    config.reset_settings()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["gflow_voice_tts", "gflow_narrate"])
async def test_tools_forward_every_argument(
    monkeypatch: pytest.MonkeyPatch, tmp_path, tool_name: str
) -> None:
    from gflow_cli import config
    from gflow_cli.mcp import audio_tools
    from gflow_cli.services.audio_narration import NarrationResult

    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("GFLOW_CLI_GEMINI_TTS_API_KEY", "test-key")
    config.reset_settings()
    seen: dict = {}

    def fake_narrate(**kwargs):
        seen.update(kwargs)
        return NarrationResult(tmp_path / "voice.wav", "gemini", "audio/wav")

    monkeypatch.setattr("gflow_cli.mcp.audio_tools.narrate", fake_narrate)
    response = await getattr(audio_tools, tool_name)(
        text="hello",
        out_file="voice.wav",
        provider="gemini",
        voice="Kore",
        rate="+5%",
        pitch="+2Hz",
    )
    assert response["status"] == "ok"
    assert {k: seen[k] for k in ("text", "provider", "voice", "rate", "pitch")} == {
        "text": "hello",
        "provider": "gemini",
        "voice": "Kore",
        "rate": "+5%",
        "pitch": "+2Hz",
    }
    assert seen["out_file"].name == "voice.wav"
    config.reset_settings()


def test_schemas_match_on_substance(mcp_server) -> None:
    narrate = _tool(mcp_server, "gflow_narrate").parameters
    tts = _tool(mcp_server, "gflow_voice_tts").parameters
    assert without_titles(tts) == without_titles(narrate)
    assert tts["required"] == narrate["required"]


def test_narrate_tool_keeps_its_schema(mcp_server) -> None:
    assert without_titles(_tool(mcp_server, "gflow_narrate").parameters) == without_titles(
        _NARRATE_SCHEMA
    )


def test_descriptions(mcp_server) -> None:
    assert _tool(mcp_server, "gflow_voice_tts").description == _DESCRIPTION
    assert (
        _tool(mcp_server, "gflow_narrate").description
        == "Deprecated: use gflow_voice_tts. " + _DESCRIPTION
    )


@pytest.mark.asyncio
async def test_fresh_server_lists_both_tools(tmp_path) -> None:
    import sys

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "GFLOW_CLI_HOME": str(tmp_path),
        "GFLOW_CLI_OUTPUT_DIR": str(tmp_path / "out"),
        "GFLOW_CLI_UPDATE_CHECK": "0",
    }
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "gflow_cli", "mcp", "run", "--no-spend"], env=env
    )
    import asyncio

    async def list_names() -> set[str]:
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                return {tool.name for tool in (await session.list_tools()).tools}

    names = await asyncio.wait_for(list_names(), timeout=60)
    assert {"gflow_narrate", "gflow_voice_tts"} <= names


@pytest.mark.asyncio
async def test_mcp_elevenlabs_success_and_redaction(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    import httpx

    from gflow_cli import config
    from gflow_cli.mcp.audio_tools import gflow_voice_tts
    from gflow_cli.services.speech_synthesizers.elevenlabs import ElevenLabsTtsSynthesizer

    secret = "sk-el-mcp-secret-4242"
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("ELEVENLABS_API_KEY", secret)
    config.reset_settings()
    adapter = ElevenLabsTtsSynthesizer(
        api_key=secret,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                headers={"content-type": "audio/mpeg", "character-cost": "5"},
                content=b"mp3data",
            )
        ),
    )
    monkeypatch.setattr("gflow_cli.services.audio_narration._make_synthesizer", lambda *_: adapter)
    response = await gflow_voice_tts(
        text="hello",
        out_file="voice.mp3",
        provider="elevenlabs",
        voice="voice123",
        max_credits=10,
    )
    assert response["status"] == "ok"
    assert response["provider"] == "elevenlabs"
    assert response["expected_cost"] == 5
    assert response["cost"] == 5
    assert secret not in str(response)
    config.reset_settings()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("voice", "api_key", "status", "detail_status", "expected_type"),
    [
        (None, "sk-el-mcp-1", 200, "", "https://gflow-cli.dev/errors/configuration"),
        (
            "voice123",
            "sk-el-mcp-2",
            401,
            "invalid_api_key",
            "https://gflow-cli.dev/errors/configuration",
        ),
        (
            "voice123",
            "sk-el-mcp-3",
            401,
            "quota_exceeded",
            "https://gflow-cli.dev/errors/provider-credits",
        ),
    ],
    ids=["missing-voice", "rejected-key", "quota-exceeded"],
)
async def test_mcp_elevenlabs_maps_refusals_to_rfc9457(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    voice: str | None,
    api_key: str,
    status: int,
    detail_status: str,
    expected_type: str,
) -> None:
    import httpx

    from gflow_cli import config
    from gflow_cli.mcp.audio_tools import gflow_voice_tts
    from gflow_cli.services.speech_synthesizers.elevenlabs import ElevenLabsTtsSynthesizer

    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("ELEVENLABS_API_KEY", api_key)
    config.reset_settings()
    adapter = ElevenLabsTtsSynthesizer(
        api_key=api_key,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(status, json={"detail": {"status": detail_status}})
        ),
    )
    monkeypatch.setattr("gflow_cli.services.audio_narration._make_synthesizer", lambda *_: adapter)
    response = await gflow_voice_tts(
        text="hello",
        out_file="voice.mp3",
        provider="elevenlabs",
        voice=voice,
        max_credits=10,
    )
    assert response["status"] == "error"
    assert response["error"]["type"] == expected_type
    assert response["error"]["charged"] == "no"
    assert api_key not in str(response)
    config.reset_settings()


@pytest.mark.asyncio
async def test_mcp_voice_tts_rejects_boolean_max_credits(mcp_server) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError, match="max_credits"):
        await mcp_server.call_tool(
            "gflow_voice_tts",
            {
                "text": "hello",
                "out_file": "voice.mp3",
                "provider": "elevenlabs",
                "voice": "voice123",
                "max_credits": True,
            },
        )


@pytest.mark.asyncio
async def test_mcp_elevenlabs_acquires_server_rate_limiter_before_mkdir(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from unittest.mock import AsyncMock

    from gflow_cli import config
    from gflow_cli.mcp import tools as common
    from gflow_cli.mcp.audio_tools import gflow_voice_tts
    from gflow_cli.services.audio_narration import NarrationResult

    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    config.reset_settings()
    acquire = AsyncMock(return_value=False)
    monkeypatch.setattr(common._rate_limiter, "acquire", acquire)
    narrate_mock = AsyncMock(side_effect=AssertionError("must not run"))
    monkeypatch.setattr("gflow_cli.mcp.audio_tools.narrate", narrate_mock)

    limited = await gflow_voice_tts(
        text="hello",
        out_file="nested/voice.mp3",
        provider="elevenlabs",
        voice="voice123",
        max_credits=10,
    )
    assert limited["status"] == "rate_limited"
    assert not (tmp_path / "nested").exists()
    acquire.assert_awaited_once()
    narrate_mock.assert_not_called()

    # Free Edge provider bypasses the spend rate limiter.
    edge_result = NarrationResult(tmp_path / "edge.mp3", "edge", "audio/mpeg")
    monkeypatch.setattr("gflow_cli.mcp.audio_tools.narrate", lambda **_: edge_result)
    ok = await gflow_voice_tts(text="hello", out_file="edge.mp3", provider="edge")
    assert ok["status"] == "ok"
    assert acquire.await_count == 1
    config.reset_settings()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "refused",
    [
        {"max_credits": None},
        {"max_credits": 1},
        {"voice": None},
        {"rate": "+10%"},
    ],
    ids=["no-cap", "over-cap", "no-voice", "custom-rate"],
)
async def test_mcp_elevenlabs_refusal_takes_no_rate_token_and_makes_no_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path, refused
) -> None:
    from unittest.mock import AsyncMock

    from gflow_cli import config
    from gflow_cli.mcp import tools as common
    from gflow_cli.mcp.audio_tools import gflow_voice_tts

    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    config.reset_settings()
    acquire = AsyncMock(return_value=True)
    monkeypatch.setattr(common._rate_limiter, "acquire", acquire)

    arguments = {"voice": "voice123", "max_credits": 10, **refused}
    response = await gflow_voice_tts(
        text="hello", out_file="nested/voice.mp3", provider="elevenlabs", **arguments
    )

    assert response["status"] == "error"
    acquire.assert_not_awaited()
    assert not (tmp_path / "nested").exists()
    config.reset_settings()


@pytest.mark.asyncio
async def test_mcp_elevenlabs_existing_output_takes_no_rate_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from unittest.mock import AsyncMock

    from gflow_cli import config
    from gflow_cli.mcp import tools as common
    from gflow_cli.mcp.audio_tools import gflow_voice_tts

    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    config.reset_settings()
    acquire = AsyncMock(return_value=True)
    monkeypatch.setattr(common._rate_limiter, "acquire", acquire)
    (tmp_path / "voice.mp3").write_bytes(b"already here")

    response = await gflow_voice_tts(
        text="hello", out_file="voice.mp3", provider="elevenlabs", voice="v1", max_credits=10
    )

    assert response["status"] == "error"
    acquire.assert_not_awaited()
    config.reset_settings()


@pytest.mark.asyncio
async def test_mcp_elevenlabs_fresh_empty_output_takes_no_rate_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from unittest.mock import AsyncMock

    from gflow_cli import config
    from gflow_cli.mcp import tools as common
    from gflow_cli.mcp.audio_tools import gflow_voice_tts

    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    config.reset_settings()
    acquire = AsyncMock(return_value=True)
    monkeypatch.setattr(common._rate_limiter, "acquire", acquire)
    (tmp_path / "voice.mp3").write_bytes(b"")  # another run's reservation, under 60 s old

    response = await gflow_voice_tts(
        text="hello", out_file="voice.mp3", provider="elevenlabs", voice="v1", max_credits=10
    )

    assert response["status"] == "error"
    acquire.assert_not_awaited()
    config.reset_settings()


@pytest.mark.asyncio
@pytest.mark.parametrize("dangling", [False, True])
async def test_mcp_elevenlabs_existing_sidecar_takes_no_rate_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path, dangling: bool
) -> None:
    from unittest.mock import AsyncMock

    from gflow_cli import config
    from gflow_cli.mcp import tools as common
    from gflow_cli.mcp.audio_tools import gflow_voice_tts

    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-key")
    config.reset_settings()
    acquire = AsyncMock(return_value=False)
    monkeypatch.setattr(common._rate_limiter, "acquire", acquire)
    sidecar = tmp_path / "voice.mp3.words.json"
    if dangling:
        try:
            sidecar.symlink_to(tmp_path / "missing")
        except (OSError, NotImplementedError):  # Windows without symlink privileges
            lexists = os.path.lexists
            monkeypatch.setattr(os.path, "lexists", lambda path: path == sidecar or lexists(path))
    else:
        sidecar.write_text("{}", encoding="utf-8")

    response = await gflow_voice_tts(
        text="hello",
        out_file="voice.mp3",
        provider="elevenlabs",
        voice="v1",
        max_credits=10,
        timings=True,
    )

    assert response["status"] == "error"
    acquire.assert_not_awaited()
    config.reset_settings()
