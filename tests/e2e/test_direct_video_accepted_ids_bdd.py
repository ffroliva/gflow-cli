"""E2E: an accepted direct video that fails while saving names the accepted media (#1701).

Binds ``tests/features/direct_video_accepted_ids.feature``. Selected by ``-m e2e_video``;
see ``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why an e2e.** The offline tests feed a scripted Flow. Only a real run proves that the
media id gflow names is the one Flow accepted and billed: the last step downloads that id
with ``gflow data download`` and gets the clip, with no second submit.

**How.** Each scenario runs one real direct text-to-video at the measured key (Omni 1.2
Flash, 4 s, 360p, 16:9) through the surface it names, in this process. The mint, the
submit, the ``jwpduf`` poll and the ``as29s`` read are real. Only the final download step
is replaced by one that raises an untyped ``RuntimeError``, so the clip is finished on
Flow's side when the run fails: the failure an interrupted save or a crashed caller hook
produces after Flow accepted. Submits are counted at ``SubmitAttempt.send``.

**Cost.** Each scenario is one billed Veo video (opt in with ``GFLOW_CLI_E2E_RUN_VIDEO=1``)
and leaves that clip in a new project.

Run with:
    GFLOW_CLI_E2E_PROFILE=<profile> GFLOW_CLI_E2E_RUN_VIDEO=1 uv run pytest -m e2e_video \
        -o faulthandler_timeout=0 tests/e2e/test_direct_video_accepted_ids_bdd.py -v
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli.api.transports.direct_http import _video
from gflow_cli.api.transports.direct_http._gateway import SubmitAttempt
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.cli import main
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.mcp import tools as mcp_tools
from tests.e2e._visibility import OUTER_VISIBILITY

if TYPE_CHECKING:
    from tests.e2e._redacted_env import RedactedEnv

scenarios("../features/direct_video_accepted_ids.feature")

_PROMPT = "a paper boat drifting on a still pond, soft morning light"
_KEY_CLI = ["--model", "omni-1.2-flash", "--duration", "4", "--resolution", "360p"]
_KEY_MCP: dict[str, Any] = {
    "model": "omni_1_2_flash",
    "duration": 4,
    "resolution": "360p",
    "aspect": "16:9",
}
_INJECTED = "injected after Flow accepted: saving the clip failed"
#: Above the measured key's quote (4 credits), so the cap routes without refusing.
_CAP = 10


@pytest.fixture
def world(
    e2e_env: RedactedEnv,
    e2e_profile_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> dict[str, Any]:
    if os.environ.get("GFLOW_CLI_E2E_RUN_VIDEO", "") != "1":
        pytest.skip("set GFLOW_CLI_E2E_RUN_VIDEO=1 to spend Veo credits on this e2e")
    del e2e_profile_dir  # selects the real authenticated gflow home
    world: dict[str, Any] = {"profile": e2e_env["GFLOW_CLI_PROFILE"], "tmp": tmp_path}
    world["submits"] = []
    world["accepted"] = []
    for key in ("GFLOW_CLI_DB_PATH", "GFLOW_CLI_OUTPUT_DIR"):
        monkeypatch.setenv(key, e2e_env[key])

    real_send = SubmitAttempt.send

    async def counting_send(self: SubmitAttempt, client: Any, request: Any) -> Any:
        rpcid = request.url.params.get("rpcids", "")
        world["submits"].append(rpcid)
        response = await real_send(self, client, request)
        world["accepted"].append(rpcid)  # send returns only for an accepted reply
        return response

    async def failing_download(*_: object, **__: object) -> Path:
        raise RuntimeError(_INJECTED)

    monkeypatch.setattr(SubmitAttempt, "send", counting_send)
    monkeypatch.setattr(_video, "_download", failing_download)
    return world


def _problem_in(text: str) -> dict[str, Any]:
    """The JSON object in mixed CLI output that carries the problem's ``charged`` field."""
    decoder = json.JSONDecoder()
    for start in (i for i, ch in enumerate(text) if ch == "{"):
        try:
            value, _ = decoder.raw_decode(text, start)
        except ValueError:
            continue
        if isinstance(value, dict) and "charged" in value:
            return value
    raise AssertionError(f"no problem JSON in output:\n{text[-2000:]}")


@given("a profile on the direct transport with no credit cap")
def _direct(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GFLOW_CLI_TRANSPORT", "direct_http")
    monkeypatch.delenv("GFLOW_CLI_MAX_CREDITS", raising=False)
    monkeypatch.delenv("GFLOW_CLI_BROWSER_VISIBILITY", raising=False)
    reset_settings()
    if get_settings().max_credits is not None:
        # A cap (e.g. from <home>/.env) routes the video to the UI, which this test does
        # not intercept: it would bill a clip and prove nothing.
        pytest.skip("GFLOW_CLI_MAX_CREDITS is set in a .env file; unset it for this e2e")


@when('"gflow video t2v" at the measured direct key fails with an untyped error while saving')
def _cli_run(world: dict[str, Any]) -> None:
    result = CliRunner().invoke(
        main,
        [
            "video", "t2v", _PROMPT, *_KEY_CLI, "--aspect", "16:9",
            "--profile", world["profile"], "--no-max-credits",
            "--out-dir", str(world["tmp"] / "out"), "--json",
        ],
    )  # fmt: skip
    assert result.exit_code not in (0, 2), result.output
    world["problem"] = _problem_in(result.output)
    world["marker"] = "RuntimeError"


@when('"gflow_generate_video" at the measured direct key fails with an untyped error while saving')
def _mcp_run(world: dict[str, Any]) -> None:
    result = asyncio.run(
        mcp_tools.gflow_generate_video(
            prompt=_PROMPT,
            profile=world["profile"],
            browser_visibility=OUTER_VISIBILITY,
            wait=True,
            **_KEY_MCP,
        )
    )
    assert result.get("status") in ("error", "failed"), result
    world["problem"] = result["error"]
    world["marker"] = "RuntimeError"


@given("a profile with a credit cap that routes the video to Flow's composer")
def _composer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GFLOW_CLI_BROWSER_VISIBILITY", raising=False)
    reset_settings()


@when(
    '"gflow video t2v" at the measured key with a credit cap fails with an untyped error '
    "while the composer saves it"
)
def _composer_run(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    async def failing_composer_download(*_: object, **__: object) -> Path:
        raise RuntimeError(_INJECTED)

    monkeypatch.setattr(MigratedComposer, "download", failing_composer_download)
    result = CliRunner().invoke(
        main,
        [
            "video", "t2v", _PROMPT, *_KEY_CLI, "--aspect", "16:9",
            "--profile", world["profile"], "--max-credits", str(_CAP),
            "--out-dir", str(world["tmp"] / "out"), "--json",
        ],
    )  # fmt: skip
    assert result.exit_code == 1, result.output  # the accepted-submit wrapper (#1698)
    assert world["submits"] == [], "a credit cap must take the composer, not the direct send"
    world["problem"] = _problem_in(result.output)
    world["marker"] = "accepted the video submission"
    world["submits_before_recovery"] = 0


@then(
    parsers.parse(
        'the error names one accepted media id, charged "maybe" and next_action "reconcile"'
    )
)
def _evidence(world: dict[str, Any]) -> None:
    problem = world["problem"]
    ids = problem.get("completed_media_ids")
    assert isinstance(ids, list) and len(ids) == 1, problem
    assert (problem["charged"], problem["next_action"]) == ("maybe", "reconcile"), problem
    assert problem.get("retryable") in (False, None), problem
    assert ids[0] in problem["detail"], problem
    assert world["marker"] in problem["detail"], "the failure was not the injected one"
    world["media_id"] = ids[0]


@then("exactly one video submit was accepted")
def _one_submit(world: dict[str, Any]) -> None:
    # The retry loop may resend once after an unbilled unusual-activity refusal; the run
    # failed after an accept, so the last send is the accepted one and none follows it.
    assert world["accepted"] == ["YhhmEf"], (world["accepted"], world["submits"])
    assert set(world["submits"]) == {"YhhmEf"} and len(world["submits"]) <= 2, world["submits"]
    world["submits_before_recovery"] = len(world["submits"])


@then('"gflow data download" of that media id saves an mp4')
def _recovered(world: dict[str, Any]) -> None:
    out = world["tmp"] / "recovered"
    result = CliRunner().invoke(
        main,
        [
            "data", "download", world["media_id"],
            "--out", str(out), "--profile", world["profile"], "--json",
        ],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    clips = [p for p in out.glob("*.mp4") if p.stat().st_size > 0]
    assert clips, f"nothing saved under {out}: {result.output[-1500:]}"
    assert clips[0].read_bytes()[4:8] == b"ftyp", "the saved file is not an mp4"
    assert len(world["submits"]) == world["submits_before_recovery"], "recovery submitted"
