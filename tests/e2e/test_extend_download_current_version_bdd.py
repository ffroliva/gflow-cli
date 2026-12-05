"""E2E: an extended clip is saved from its current version, not the first one listed (#1352).

Binds ``tests/features/extend_download_current_version.feature``. Selected by
``-m e2e_video``; see ``docs/E2E_TESTING.md`` § BDD-bound e2e.

**Why an e2e.** An extension keeps the source's media id, so the clip's own route lists
more than one version. Only Flow can say which one the run made and whether the bytes
behind it are the longer clip.

**How.** One real extend of a finished clip from the profile's catalog, through the CLI in
this process. The only change is ``MigratedComposer.submit_and_observe``: the finished
record it returns loses its ``video_url``, so ``MigratedComposer.clip_bytes`` takes its
``as29s`` fallback (``read_clip``) instead of fetching the URL. ``clip_bytes`` and
``read_clip`` themselves run unchanged; ``_await_signed_record`` is wrapped only to read
the workflow id of the version it hands back.

**Cost.** One billed extend (opt in with ``GFLOW_CLI_E2E_RUN_VIDEO=1``). The source clip is
downloaded first with ``gflow data download`` (free) for its size.

Run with:
    GFLOW_CLI_E2E_PROFILE=<profile> GFLOW_CLI_E2E_RUN_VIDEO=1 uv run pytest -m e2e_video \
        -o faulthandler_timeout=0 tests/e2e/test_extend_download_current_version_bdd.py -v
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api.transports import migrated_recover
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.cli import main
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.store import DataStore

if TYPE_CHECKING:
    from tests.e2e._redacted_env import RedactedEnv

scenarios("../features/extend_download_current_version.feature")

# Read at import: the autouse `_isolate_settings` points every test at an empty catalog, and
# the source clip is picked from the real one.
_REAL_DB_PATH = get_settings().resolved_db_path()

_PROMPT = "the camera keeps drifting forward, same light"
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
    reset_settings()
    return {
        "profile": e2e_env["GFLOW_CLI_PROFILE"],
        "db": _REAL_DB_PATH,
        "tmp": tmp_path,
        "reported": [],  # workflow ids of the records the extend run finished with
        "read": [],  # workflow ids of the versions the fallback read handed back
        "loads": 0,  # clip route loads the fallback made
        "fallback_s": None,  # seconds the fallback read took (#1769)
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
    result = CliRunner().invoke(
        main,
        [
            "data", "download", world["media_id"], "--profile", world["profile"],
            "--out", str(world["tmp"] / "source"), "--json",
        ],
    )  # fmt: skip
    assert result.exit_code == 0, result.output[-800:]
    source = _json_with(result.output, "path")
    world["source_bytes"] = Path(source["path"]).stat().st_size


@when('"gflow video extend" runs with Flow\'s finished reply stripped of its video URL')
def _extend(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    real_observe = MigratedComposer.submit_and_observe
    real_await = migrated_recover._await_signed_record  # pyright: ignore[reportPrivateUsage]

    async def observe_without_url(self: MigratedComposer, *args: Any, **kwargs: Any) -> Any:
        record = await real_observe(self, *args, **kwargs)
        world["reported"].append(record.workflow_id)
        return replace(record, video_url=None)

    real_open = migrated_recover._open_route  # pyright: ignore[reportPrivateUsage]

    async def opening(*args: Any, **kwargs: Any) -> Any:
        world["loads"] += 1
        return await real_open(*args, **kwargs)

    async def reading(*args: Any, **kwargs: Any) -> dict[str, Any]:
        started = time.monotonic()
        try:
            found = await real_await(*args, **kwargs)
        finally:
            world["fallback_s"] = time.monotonic() - started
        world["read"].append(found["workflow_id"])
        return found

    monkeypatch.setattr(migrated_recover, "_open_route", opening)

    monkeypatch.setattr(MigratedComposer, "submit_and_observe", observe_without_url)
    monkeypatch.setattr(migrated_recover, "_await_signed_record", reading)
    result = CliRunner().invoke(
        main,
        [
            "video", "extend", world["media_id"], _PROMPT,
            "--project", world["project_id"], "--profile", world["profile"],
            "--out-file", str(world["tmp"] / "out" / "extended.mp4"), "--yes", "--json",
        ],
    )  # fmt: skip
    world["exit_code"] = result.exit_code
    world["output"] = result.output


@then("the run never saves an older version, and the extension can always be recovered")
def _never_an_older_version(world: dict[str, Any]) -> None:
    # Printed outside CliRunner so the run records how long Flow took to list the version.
    print(f"fallback read: {world['fallback_s']} s over {world['loads']} route load(s)")
    assert len(world["reported"]) == 1, world["reported"]
    if world["exit_code"] == 0:
        # The fallback read the version the run made, and saved it (#1769: it reloads the
        # route while only the older version is listed).
        assert world["read"] == world["reported"], (world["read"], world["reported"])
        saved = Path(_json_with(world["output"], "local_path")["local_path"]).read_bytes()
    else:
        # Flow listed the new version later than the wait (measured: minutes, #1769): a
        # billed download failure naming the clip, never an older version saved in its
        # place (#1352).
        assert world["exit_code"] == 6, world["output"][-1500:]
        problem = _json_with(world["output"], "error")["error"]
        assert problem["class"] == "MediaDownloadError", problem
        assert problem["charged"] == "yes", problem
        assert world["media_id"] in problem["remediation_hint"], problem
        result = CliRunner().invoke(
            main,
            [
                "data", "download", world["media_id"], "--profile", world["profile"],
                "--out", str(world["tmp"] / "recovered"), "--json",
            ],
        )  # fmt: skip
        assert result.exit_code == 0, result.output[-800:]
        recovered = _json_with(result.output, "path")
        assert recovered.get("workflow_id") == world["reported"][0], recovered
        saved = Path(recovered["path"]).read_bytes()
    assert saved[4:8] == b"ftyp"
    assert len(saved) > world["source_bytes"], (len(saved), world["source_bytes"])
