from __future__ import annotations

import pytest

from gflow_cli.errors import ConfigurationError
from gflow_cli.mcp.audio_tools import gflow_narrate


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

_OLD_DESCRIPTION = (
    "Synthesize a local narration audio file. Narration text is sent to the selected "
    "provider (Microsoft Edge Read Aloud or Google Gemini); this uses no Flow credits. "
    "Gemini requires GFLOW_CLI_GEMINI_TTS_API_KEY. Output paths stay inside the configured "
    "output directory."
)

# The input schema of gflow_narrate before gflow_voice_tts was added.
_NARRATE_SCHEMA = {
    "properties": {
        "text": {"title": "Text", "type": "string"},
        "out_file": {"title": "Out File", "type": "string"},
        "provider": {
            "default": "edge",
            "enum": ["edge", "gemini"],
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
    },
    "required": ["text", "out_file"],
    "title": "gflow_narrateArguments",
    "type": "object",
}


def _strip_titles(node: object) -> object:
    if isinstance(node, dict):
        return {k: _strip_titles(v) for k, v in node.items() if k != "title"}
    if isinstance(node, list):
        return [_strip_titles(v) for v in node]
    return node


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
    assert _strip_titles(tts) == _strip_titles(narrate)
    assert tts["required"] == narrate["required"]


def test_narrate_tool_keeps_its_schema(mcp_server) -> None:
    assert _tool(mcp_server, "gflow_narrate").parameters == _NARRATE_SCHEMA


def test_descriptions(mcp_server) -> None:
    assert _tool(mcp_server, "gflow_voice_tts").description == _OLD_DESCRIPTION
    assert (
        _tool(mcp_server, "gflow_narrate").description
        == "Deprecated: use gflow_voice_tts. " + _OLD_DESCRIPTION
    )


def test_manifest_matches_live_tools(mcp_server) -> None:
    import json
    from pathlib import Path

    manifest = json.loads(
        (Path(__file__).resolve().parents[2] / "lhm.plugin.json").read_text(encoding="utf-8")
    )
    entries = {t["name"]: t for t in manifest["tools"]}
    for name in ("gflow_narrate", "gflow_voice_tts"):
        live = _tool(mcp_server, name)
        assert entries[name]["inputSchema"] == live.parameters
        assert entries[name]["description"] == live.description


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
