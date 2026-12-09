"""E2E: an accepted extend that fails while saving names the extension (#1761).

Binds ``tests/features/extend_accepted_ids.feature``. Selected by ``-m e2e_video``; see
``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why an e2e.** The offline tests feed a scripted page. Only a real run proves that the
media id gflow names is the one Flow accepted and billed: the last step downloads that id
with ``gflow data download`` and gets the clip, with no second submit.

**How.** One real extend of a finished clip from the profile's catalog, through the CLI in
this process. The submit, the observation and Flow's finished record are real. Only
``MigratedComposer.clip_bytes`` is replaced by one that raises an untyped ``RuntimeError``,
so the extension is finished on Flow's side when the run fails: the failure an interrupted
read or a closed page produces after Flow accepted. ``submit_and_observe`` is wrapped only
to count its calls and read the media id of the record it returns.

**Cost.** One billed extend (opt in with ``GFLOW_CLI_E2E_RUN_VIDEO=1``) on a profile where
Flow offers Extend.

Run with:
    GFLOW_CLI_E2E_PROFILE=<profile> GFLOW_CLI_E2E_RUN_VIDEO=1 uv run pytest -m e2e_video \
        -o faulthandler_timeout=0 tests/e2e/test_extend_accepted_ids_bdd.py -v
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner
from pytest_bdd import given, parsers, scenarios, then, when

from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.cli import main
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.store import DataStore

if TYPE_CHECKING:
    from tests.e2e._redacted_env import RedactedEnv

scenarios("../features/extend_accepted_ids.feature")

# Read at import: the autouse `_isolate_settings` points every test at an empty catalog, and
# the source clip is picked from the real one.
_REAL_DB_PATH = get_settings().resolved_db_path()

_PROMPT = "the camera keeps drifting forward, same light"
_INJECTED = "injected after Flow accepted: reading the extension failed"
_NEWEST_VIDEO = """
SELECT flow_media_id, flow_project_id FROM assets
WHERE profile_name = ? AND kind = 'video' AND flow_project_id IS NOT NULL
  AND status = 'MEDIA_GENERATION_STATUS_SUCCESSFUL'
ORDER BY created_at DESC LIMIT 1
"""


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
    monkeypatch.setenv("GFLOW_CLI_OUTPUT_DIR", e2e_env["GFLOW_CLI_OUTPUT_DIR"])
    # The source clip and its project live in the real catalog; download and extend read it.
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(_REAL_DB_PATH))
    monkeypatch.delenv("GFLOW_CLI_BROWSER_VISIBILITY", raising=False)
    reset_settings()
    return {
        "profile": e2e_env["GFLOW_CLI_PROFILE"],
        "db": _REAL_DB_PATH,
        "tmp": tmp_path,
        "observed": [],  # media ids of the records the extend run finished with
    }


def _json_with(text: str, key: str) -> dict[str, Any]:
    """The JSON object in mixed CLI output that carries ``key``."""
    decoder = json.JSONDecoder()
    for start in (i for i, ch in enumerate(text) if ch == "{"):
        try:
            value, _ = decoder.raw_decode(text, start)
        except ValueError:
            continue
        if isinstance(value, dict) and key in value:
            return value
    raise AssertionError(f"no JSON with {key!r} in output:\n{text[-2000:]}")


@given("a finished clip on a profile served flow.google.com")
def _source(world: dict[str, Any]) -> None:
    if not world["db"].exists():
        pytest.skip("no local catalog for this profile")
    with DataStore.open(world["db"]) as store:
        row = store.conn.execute(_NEWEST_VIDEO, (world["profile"],)).fetchone()
    if row is None:
        pytest.skip("no successful video in the local catalog of this profile")
    world["media_id"], world["project_id"] = row[0], row[1]


@when('"gflow video extend" fails with an untyped error while reading the finished clip')
def _extend(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    real_observe = MigratedComposer.submit_and_observe

    async def observing(self: MigratedComposer, *args: Any, **kwargs: Any) -> Any:
        record = await real_observe(self, *args, **kwargs)
        world["observed"].append(record.media_id)
        return record

    async def failing_clip_bytes(*_: object, **__: object) -> bytes:
        raise RuntimeError(_INJECTED)

    monkeypatch.setattr(MigratedComposer, "submit_and_observe", observing)
    monkeypatch.setattr(MigratedComposer, "clip_bytes", staticmethod(failing_clip_bytes))
    result = CliRunner().invoke(
        main,
        [
            "video", "extend", world["media_id"], _PROMPT,
            "--project", world["project_id"], "--profile", world["profile"],
            "--out-file", str(world["tmp"] / "out" / "extended.mp4"), "--yes", "--json",
        ],
    )  # fmt: skip
    assert result.exit_code == 1, result.output[-1500:]  # the accepted-submit wrapper (#1698)
    # The `--json` envelope's error, not the `error_raised` log line: only it has `retryable`.
    world["problem"] = _json_with(result.output, "retryable")


@then(
    parsers.parse(
        'the error names the accepted extension, charged "maybe" and next_action "reconcile"'
    )
)
def _evidence(world: dict[str, Any]) -> None:
    problem = world["problem"]
    ids = problem.get("completed_media_ids")
    assert isinstance(ids, list) and len(ids) == 1, problem
    assert (problem["charged"], problem["next_action"]) == ("maybe", "reconcile"), problem
    assert problem.get("retryable") is False, problem
    assert ids[0] in problem["detail"], problem
    assert "accepted the video submission" in problem["detail"], problem
    world["accepted_id"] = ids[0]


@then("exactly one extend submit was observed")
def _one_submit(world: dict[str, Any]) -> None:
    assert world["observed"] == [world["accepted_id"]], world["observed"]


@then('"gflow data download" of that media id saves an mp4')
def _recovered(world: dict[str, Any]) -> None:
    out = world["tmp"] / "recovered"
    result = CliRunner().invoke(
        main,
        [
            "data", "download", world["accepted_id"],
            "--out", str(out), "--profile", world["profile"], "--json",
        ],
    )  # fmt: skip
    assert result.exit_code == 0, result.output[-1500:]
    saved = Path(_json_with(result.output, "path")["path"]).read_bytes()
    assert saved[4:8] == b"ftyp", "the saved file is not an mp4"
    assert len(world["observed"]) == 1, "recovery submitted"
