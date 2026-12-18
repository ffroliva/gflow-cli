"""Offline BDD coverage for `gflow audio generate` (#1797).

The CLI runs end to end; only ElevenLabs is replaced, by an ``httpx.MockTransport``
injected into the adapter, so every request the command would send is counted.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from click.testing import CliRunner
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli import config
from gflow_cli.cli import main
from gflow_cli.services.sound_generators import elevenlabs

scenarios("audio_generate.feature")

_KEY = "sk-bdd-secret-key-9876"


@pytest.fixture
def case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    config.reset_settings()
    state: dict[str, Any] = {"root": tmp_path, "requests": 0, "reply": _audio_reply}

    def handler(request: httpx.Request) -> httpx.Response:
        state["requests"] += 1
        return state["reply"](request)

    real_client = httpx.Client

    def client(**kwargs: Any) -> httpx.Client:
        return real_client(**{**kwargs, "transport": httpx.MockTransport(handler)})

    monkeypatch.setattr(elevenlabs.httpx, "Client", client)
    yield state
    config.reset_settings()


def _audio_reply(request: httpx.Request) -> httpx.Response:
    seconds = json.loads(request.content)["duration_seconds"]
    return httpx.Response(
        200,
        content=b"ID3fake",
        headers={"content-type": "audio/mpeg", "character-cost": str(round(seconds * 10))},
    )


def _write_plan(case: Any, sounds: list[tuple[str, Any]]) -> None:
    body = 'out = "sounds"\n' + "".join(
        f'[[sounds]]\nid = "{sid}"\nprompt = "{sid}"\nseconds = {secs}\n' for sid, secs in sounds
    )
    (case["root"] / "plan.toml").write_text(body, encoding="utf-8")


@given(parsers.parse('a sound plan with a sound whose seconds is "{value}"'))
def plan_with_bad_seconds(case: Any, value: str) -> None:
    _write_plan(case, [("door", f'"{value}"')])


@given(parsers.parse('a sound plan with sounds "{first}" and "{second}"'))
def plan_with_two(case: Any, first: str, second: str) -> None:
    _write_plan(case, [tuple(s.split(":")) for s in (first, second)])  # type: ignore[misc]


@given(parsers.parse('a sound plan with the single sound "{only}"'))
def plan_with_one(case: Any, only: str) -> None:
    _write_plan(case, [tuple(only.split(":"))])  # type: ignore[misc]


@given(parsers.parse('a Flow Music plan with the single sound "{only}"'))
def flow_music_plan_with_one(case: Any, only: str) -> None:
    sid, secs = only.split(":")
    body = (
        'out = "sounds"\n'
        f'[[sounds]]\nid = "{sid}"\nprompt = "{sid}"\nseconds = {secs}\nsource = "flow-music"\n'
    )
    (case["root"] / "plan.toml").write_text(body, encoding="utf-8")


@given("the provider has a configured key")
def configured_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ELEVENLABS_API_KEY", _KEY)
    config.reset_settings()


@given("no provider key is configured")
def no_key() -> None:
    """The fixture already removed the key."""


@given("the provider refuses the key")
def refused_key(case: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    configured_key(monkeypatch)
    case["reply"] = lambda _r: httpx.Response(
        401, json={"detail": {"status": "invalid_api_key", "message": "Invalid API key"}}
    )


@given(parsers.parse('the sound file "{name}" already exists'))
def existing_file(case: Any, name: str) -> None:
    folder = case["root"] / "sounds"
    folder.mkdir(exist_ok=True)
    (folder / name).write_bytes(b"earlier")


@when("I run audio generate on the plan")
def run_plain(case: Any) -> None:
    run_with(case, "")


@when(parsers.parse('I run audio generate on the plan with "{flags}"'))
def run_with(case: Any, flags: str) -> None:
    case["result"] = CliRunner().invoke(main, ["audio", "generate", "plan.toml", *flags.split()])


@then(parsers.parse("the command exits {code:d}"))
def exits(case: Any, code: int) -> None:
    assert case["result"].exit_code == code, case["result"].output


@then("no provider request is sent")
def no_request(case: Any) -> None:
    assert case["requests"] == 0


@then(parsers.parse("{count:d} provider request is sent"))
def requests_sent(case: Any, count: int) -> None:
    assert case["requests"] == count


def _report(case: Any) -> dict[str, Any]:
    return json.loads(case["result"].stdout)


@then(parsers.parse('the JSON report lists "{sound_id}" as "{status}"'))
def listed(case: Any, sound_id: str, status: str) -> None:
    statuses = {s["id"]: s["status"] for s in _report(case)["sounds"]}
    assert statuses[sound_id] == status


@then(parsers.parse("the JSON report gives {seconds:f} seconds to generate"))
def seconds_to_generate(case: Any, seconds: float) -> None:
    assert _report(case)["seconds"] == seconds


@then("the output omits the key")
def key_omitted(case: Any) -> None:
    assert _KEY not in case["result"].output
    assert _KEY not in case["result"].stderr


@then(parsers.parse('the manifest records "{sound_id}" with source "{source}" and cost {cost:d}'))
def manifest_records(case: Any, sound_id: str, source: str, cost: int) -> None:
    manifest = json.loads((case["root"] / "sounds" / "manifest.json").read_text("utf-8"))
    record = manifest["sounds"][sound_id]
    assert record["source"] == source
    assert record["cost"] == {"amount": cost, "unit": "credits"}
    assert record["status"] == "made"
