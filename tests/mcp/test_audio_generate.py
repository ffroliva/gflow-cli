"""The `gflow_generate_audio` MCP twin of `gflow audio generate` (#1797)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from gflow_cli import config
from gflow_cli.mcp import server as mcp_server_module
from gflow_cli.mcp.audio_tools import gflow_generate_audio
from gflow_cli.services.sound_generators import elevenlabs

_KEY = "sk-mcp-secret-key-5555"


@pytest.fixture
def output_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("ELEVENLABS_API_KEY", _KEY)
    config.reset_settings()
    yield tmp_path
    config.reset_settings()


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"requests": 0, "status": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"] += 1
        if state["status"] != 200:
            return httpx.Response(state["status"], json={"detail": {"status": "quota_exceeded"}})
        seconds = json.loads(request.content)["duration_seconds"]
        return httpx.Response(
            200,
            content=b"ID3fake",
            headers={"content-type": "audio/mpeg", "character-cost": str(round(seconds * 10))},
        )

    real_client = httpx.Client
    monkeypatch.setattr(
        elevenlabs.httpx,
        "Client",
        lambda **kw: real_client(**{**kw, "transport": httpx.MockTransport(handler)}),
    )
    return state


def _plan(folder: Path, *sounds: tuple[str, float]) -> str:
    body = 'out = "sounds"\n' + "".join(
        f'[[sounds]]\nid = "{sid}"\nprompt = "{sid}"\nseconds = {secs}\n' for sid, secs in sounds
    )
    (folder / "plan.toml").write_text(body, encoding="utf-8")
    return "plan.toml"


@pytest.mark.asyncio
async def test_a_plan_is_generated_and_recorded(output_dir: Path, provider: dict[str, Any]) -> None:
    response = await gflow_generate_audio(_plan(output_dir, ("door", 2), ("wind", 1)))
    assert response["status"] == "ok"
    assert [s["status"] for s in response["sounds"]] == ["made", "made"]
    assert response["spent"] == 30
    assert (output_dir / "sounds" / "manifest.json").is_file()
    assert provider["requests"] == 2


@pytest.mark.asyncio
async def test_a_dry_run_sends_nothing(output_dir: Path, provider: dict[str, Any]) -> None:
    response = await gflow_generate_audio(_plan(output_dir, ("door", 2)), dry_run=True)
    assert response["status"] == "ok"
    assert response["expected_cost"] == 20
    assert provider["requests"] == 0


@pytest.mark.asyncio
async def test_force_and_the_cap_reach_the_use_case(
    output_dir: Path, provider: dict[str, Any]
) -> None:
    plan = _plan(output_dir, ("door", 2), ("wind", 3))
    await gflow_generate_audio(plan)
    response = await gflow_generate_audio(plan, force=True, max_credits=25)
    assert [s["status"] for s in response["sounds"]] == ["made", "skipped"]
    assert response["status"] == "error"
    assert response["error"]["type"] == "https://gflow-cli.dev/errors/credit-cap-exceeded"
    assert response["error"]["exit_code"] == 45
    assert provider["requests"] == 3


@pytest.mark.asyncio
async def test_a_quota_refusal_is_a_typed_error_without_the_key(
    output_dir: Path, provider: dict[str, Any]
) -> None:
    provider["status"] = 401
    response = await gflow_generate_audio(_plan(output_dir, ("door", 2), ("wind", 3)))
    assert response["status"] == "error"
    assert response["error"]["title"] == "Insufficient provider credits"
    assert [s["status"] for s in response["sounds"]] == ["failed", "skipped"]
    assert _KEY not in json.dumps(response)


@pytest.mark.asyncio
async def test_a_plan_outside_the_output_directory_is_refused(output_dir: Path) -> None:
    response = await gflow_generate_audio("../plan.toml")
    assert response["status"] == "error"
    assert "outside the configured output directory" in json.dumps(response)


@pytest.mark.asyncio
async def test_network_plan_output_folder_is_refused_before_resolve(
    output_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (output_dir / "plan.toml").write_text(
        'out = \'\\\\nas\\share\\sounds\'\n[[sounds]]\nid = "door"\nprompt = "door"\nseconds = 2\n',
        encoding="utf-8",
    )

    real_resolve = Path.resolve

    def refuse_network_resolve(path: Path, *args: Any, **kwargs: Any) -> Path:
        if "nas" in str(path).lower() and "share" in str(path).lower():
            raise AssertionError(f"resolved network output: {path}")
        return real_resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", refuse_network_resolve)
    response = await gflow_generate_audio("plan.toml", dry_run=True)
    assert response["status"] == "error"
    assert response["error"]["title"] == "Invalid Plan"
    assert "network" in response["error"]["detail"].lower()


@pytest.mark.asyncio
async def test_a_missing_plan_is_refused(output_dir: Path) -> None:
    response = await gflow_generate_audio("nope.toml")
    assert response["status"] == "error"
    assert "does not exist" in json.dumps(response)


@pytest.mark.asyncio
async def test_a_negative_cap_is_refused(output_dir: Path) -> None:
    response = await gflow_generate_audio(_plan(output_dir, ("door", 2)), max_credits=-1)
    assert response["status"] == "error"


@pytest.mark.asyncio
async def test_an_invalid_plan_is_a_configuration_error(output_dir: Path) -> None:
    (output_dir / "plan.toml").write_text('[[sounds]]\nid = "x"\n', encoding="utf-8")
    response = await gflow_generate_audio("plan.toml")
    assert response["error"]["type"] == "https://gflow-cli.dev/errors/configuration"


@pytest.mark.asyncio
async def test_flow_music_plan_requires_allow_public_clips_and_supports_dry_run(
    output_dir: Path,
) -> None:
    (output_dir / "music.toml").write_text(
        'out = "sounds"\n[[sounds]]\nid = "cue"\nprompt = "calm piano"\n'
        'seconds = 15\nsource = "flow-music"\n',
        encoding="utf-8",
    )
    refused = await gflow_generate_audio("music.toml", dry_run=True)
    assert refused["status"] == "error"
    assert "allow-public-clips" in json.dumps(refused)

    allowed = await gflow_generate_audio("music.toml", dry_run=True, allow_public_clips=True)
    assert allowed["status"] == "ok"
    assert allowed["expected_cost"] == 5
    assert [s["status"] for s in allowed["sounds"]] == ["planned"]


def test_the_tool_spends_and_is_hidden_by_no_spend(mcp_server: Any) -> None:
    assert "gflow_generate_audio" in mcp_server_module._SPEND_TOOLS
    tool = mcp_server._tool_manager._tools["gflow_generate_audio"]
    assert "ELEVENLABS_API_KEY" in tool.description
    assert "no Flow credits" in tool.description


@pytest.fixture
def empty_bucket(monkeypatch: pytest.MonkeyPatch) -> None:
    from gflow_cli.mcp import tools as common

    async def refuse() -> bool:
        return False

    monkeypatch.setattr(common._rate_limiter, "acquire", refuse)


@pytest.mark.asyncio
@pytest.mark.usefixtures("empty_bucket")
async def test_a_billed_run_passes_the_generation_rate_limit(
    output_dir: Path, provider: dict[str, Any]
) -> None:
    response = await gflow_generate_audio(_plan(output_dir, ("door", 2)))
    assert response["status"] == "rate_limited"
    assert response["error"]["type"] == "https://gflow-cli.dev/errors/rate-limit"
    assert provider["requests"] == 0


@pytest.mark.asyncio
@pytest.mark.usefixtures("empty_bucket")
async def test_a_dry_run_is_not_rate_limited(output_dir: Path, provider: dict[str, Any]) -> None:
    response = await gflow_generate_audio(_plan(output_dir, ("door", 2)), dry_run=True)
    assert response["status"] == "ok"


def test_a_halted_run_is_an_mcp_failure_with_the_cli_exit_code_and_problem_type(
    output_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from click.testing import CliRunner

    from gflow_cli.cli import main
    from gflow_cli.errors import ProviderCreditsError
    from gflow_cli.mcp.envelope_status import is_failure
    from gflow_cli.services.sound_generation import SoundOutcome, SoundReport
    from gflow_cli.services.sound_plan import Sound

    plan = output_dir / _plan(output_dir, ("door", 2))
    report = SoundReport(plan, output_dir / "sounds", dry_run=False, spent=20)
    door = Sound("door", "door", 2.0)
    report.outcomes = [SoundOutcome(door, output_dir / "sounds" / "door.mp3", "failed")]
    report.halted = ProviderCreditsError("quota spent")
    for surface in ("gflow_cli.cli_audio", "gflow_cli.mcp.audio_tools"):
        monkeypatch.setattr(f"{surface}.generate_sounds", lambda *_a, **_k: report)

    mcp = asyncio.run(gflow_generate_audio("plan.toml"))
    cli = CliRunner().invoke(main, ["audio", "generate", str(plan), "--json"])

    assert cli.exit_code == 37
    cli_error = json.loads(cli.stdout)["error"]
    assert is_failure(mcp)
    assert mcp["error"]["exit_code"] == cli_error["exit_code"] == 37
    assert mcp["error"]["type"] == cli_error["type"]
    assert mcp["error"]["message"].startswith("[ProviderCreditsError]")
    assert mcp["error"]["docs"].startswith("gflow://docs/")
    assert [s["status"] for s in mcp["sounds"]] == ["failed"]
    assert mcp["spent"] == 20


@pytest.mark.asyncio
async def test_an_invalid_plan_is_refused_before_a_rate_limit_token_is_taken(
    output_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.mcp import tools as common

    taken: list[bool] = []

    async def take() -> bool:
        taken.append(True)
        return True

    monkeypatch.setattr(common._rate_limiter, "acquire", take)
    (output_dir / "plan.toml").write_text('[[sounds]]\nid = "x"\n', encoding="utf-8")
    response = await gflow_generate_audio("plan.toml")
    assert response["error"]["type"] == "https://gflow-cli.dev/errors/configuration"
    assert taken == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        'out = "../elsewhere"\n[[sounds]]\nid = "door"\nprompt = "door"\nseconds = 2\n',
        'out = "sounds"\n[[sounds]]\nid = "door"\nprompt = "door"\nseconds = 40\n',
    ],
    ids=["out-folder", "provider-limit"],
)
async def test_a_refused_out_folder_or_limit_takes_no_rate_limit_token(
    output_dir: Path, provider: dict[str, Any], monkeypatch: pytest.MonkeyPatch, body: str
) -> None:
    from gflow_cli.mcp import tools as common

    taken: list[bool] = []

    async def take() -> bool:
        taken.append(True)
        return True

    monkeypatch.setattr(common._rate_limiter, "acquire", take)
    (output_dir / "plan.toml").write_text(body, encoding="utf-8")
    response = await gflow_generate_audio("plan.toml")
    assert response["error"]["type"] == "https://gflow-cli.dev/errors/configuration"
    assert taken == []
    assert provider["requests"] == 0
    assert not (output_dir / "sounds").exists()
