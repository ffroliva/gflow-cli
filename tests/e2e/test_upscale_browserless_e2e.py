"""Live E2E: ``video upscale`` with no browser, and a clip the catalog lacks (#1554).

Spike 2026-12-08 (``scripts/dev/spike_upscale_browserless_reads.py``): the token-free reads
answer with the profile's stored cookies, and the project's ``Zzl0ze`` listing names a clip's
workflow id and aspect. So, over the CLI and the MCP tool:

* the 270p GIF and the 720p original of a 720p clip are saved with no browser at all;
* a 1080p export Flow already holds is downloaded with no browser (the first run of the pair
  may create it through the direct route: 0 credits);
* a clip absent from the catalog still takes the direct route, resolved from the listing.

"No browser" is asserted from the result (``visibility`` is null) and, for the CLI, from the
log: ``direct.upscale_browserless`` present, ``client.persistent_context_launch`` absent. The
balance must not change. 4K is never sent. A 1080p case skips when Flow names its refusal of
1080p for the account's plan (exit 22), never on an exit-10 unusual-activity refusal alone.

    GFLOW_CLI_E2E_PROFILE=<profile> uv run pytest -m e2e_auth -o faulthandler_timeout=0 \\
        tests/e2e/test_upscale_browserless_e2e.py -v
"""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

from gflow_cli.config import reset_settings
from gflow_cli.mcp import tools as mcp_tools
from tests.e2e._visibility import OUTER_VISIBILITY
from tests.e2e.conftest import skip_if_1080p_refused_on_plan, skip_if_refused_and_scale_disabled
from tests.e2e.test_direct_upscale_scales_e2e import (
    _CASES,
    _balance,
    _check_output,
    _gflow,
    _real_rows,
    _seed,
    _skip_if_refused_on_plan,
)

if TYPE_CHECKING:
    from tests.e2e._redacted_env import RedactedEnv

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]

_LAUNCH = "client.persistent_context_launch"
_WIRE_READS = "GFLOW_CLI_WIRE_READS"


def _cli(env: RedactedEnv, media_id: str, project_id: str, scale: str, out: Path) -> Any:
    env[_WIRE_READS] = "1"  # the no-browser reads are what is under test (off on macOS)
    proc = _gflow(
        env,
        *("video", "upscale", media_id, "--scale", scale, "--json"),
        *("--project", project_id, "--out", str(out)),
    )
    _skip_if_refused_on_plan(proc)
    if proc.returncode == 10:
        error = json.loads(proc.stdout).get("error")
        skip_if_refused_and_scale_disabled(error, env, project_id, media_id, scale)
    assert proc.returncode == 0, f"exit {proc.returncode}: {proc.stderr[-2000:]}"
    return json.loads(proc.stdout), proc.stderr


def _assert_no_browser(result: dict[str, Any], stderr: str | None = None) -> None:
    assert (result["route"], result["visibility"]) == ("direct", None), result
    if stderr is not None:
        assert "direct.upscale_browserless" in stderr
        assert _LAUNCH not in stderr, "a browser was launched"


@pytest.mark.parametrize("case", ["270p_gif", "720p_original_of_veo"])
def test_cli_reads_with_no_browser(
    case: str, e2e_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    scale, where, short_side = _CASES[case]
    row = _real_rows(e2e_env, monkeypatch, where)[0]
    before = _balance(e2e_env)
    _seed(e2e_env, row)

    result, stderr = _cli(e2e_env, row[0], row[1], scale, tmp_path)

    _assert_no_browser(result, stderr)
    _check_output(Path(result["path"]), short_side)
    assert _balance(e2e_env) == before


def test_cli_existing_1080p_export_with_no_browser(
    e2e_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    row = _real_rows(e2e_env, monkeypatch, "AND model = 'omni_1_2_flash'")[0]
    before = _balance(e2e_env)
    _seed(e2e_env, row)

    first, _ = _cli(e2e_env, row[0], row[1], "1080p", tmp_path / "first")
    assert first["route"] == "direct", first
    second, stderr = _cli(e2e_env, row[0], row[1], "1080p", tmp_path / "second")

    _assert_no_browser(second, stderr)
    _check_output(Path(second["path"]), 1080)
    assert _balance(e2e_env) == before


@pytest.mark.parametrize("case", ["270p_gif", "720p_original_of_veo"])
def test_cli_uncatalogued_clip_resolves_from_the_listing(
    case: str, e2e_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The test's own catalog is empty: only ``--project`` and the listing name the clip."""
    scale, where, short_side = _CASES[case]
    row = _real_rows(e2e_env, monkeypatch, where)[0]
    before = _balance(e2e_env)

    result, stderr = _cli(e2e_env, row[0], row[1], scale, tmp_path)

    _assert_no_browser(result, stderr)
    _check_output(Path(result["path"]), short_side)
    assert _balance(e2e_env) == before


def _clip_without_1080p_export(env: RedactedEnv, monkeypatch: pytest.MonkeyPatch) -> Any:
    """An Omni clip whose ``<wf>_upsampled`` record is absent (read with no browser), ``wf``
    being the listing's current workflow, as the product reads it: a catalog row can name an
    older one."""
    from gflow_cli.api import flow_wire
    from gflow_cli.api.transports.direct_http._parse import existing_record
    from gflow_cli.api.transports.direct_http._upscale import read_listed_row
    from gflow_cli.config import get_settings

    monkeypatch.setattr("tests.e2e.test_direct_upscale_scales_e2e._TRIES", 12)
    rows = _real_rows(env, monkeypatch, "AND model = 'omni_1_2_flash'")
    if home := env.get("GFLOW_CLI_HOME"):
        monkeypatch.setenv("GFLOW_CLI_HOME", home)
    reset_settings()
    profile_dir = get_settings().profile_subdir(env["GFLOW_CLI_PROFILE"])
    for row in rows:
        listed = asyncio.run(read_listed_row(profile_dir, row[1], row[0]))
        if listed is None:
            continue
        derived = f"{listed['workflow_id']}_upsampled"
        text = asyncio.run(flow_wire.read_text(profile_dir, "jwpduf", [None, None, [[derived]]]))
        if existing_record(text, "jwpduf", derived) is None:
            reset_settings()
            return row
    reset_settings()
    pytest.skip("every candidate clip already holds its 1080p export")


def test_cli_uncatalogued_clip_mints_on_the_direct_route(
    e2e_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """No catalog row and no export: the listing routes it direct; the browser mints only."""
    row = _clip_without_1080p_export(e2e_env, monkeypatch)
    before = _balance(e2e_env)

    result, stderr = _cli(e2e_env, row[0], row[1], "1080p", tmp_path)

    assert result["route"] == "direct", result
    assert "direct.upscale_post" in stderr, "no export request was sent"
    assert _LAUNCH in stderr, "the token mint needs a browser"
    _check_output(Path(result["path"]), 1080)
    assert _balance(e2e_env) == before


#: Project listings read when looking for a naturally stale catalog row: few, so the burst
#: does not throttle the command's own listing read that follows.
_STALE_PROJECTS = 12


def _older_workflows(node: Any, media_id: str, current: str) -> list[str]:
    """Workflow ids of the listing's other records for ``media_id`` (``[wf, project, media,
    ...]``, wherever the payload nests them): the versions before an extension."""
    if not isinstance(node, list):
        return []
    items = cast("list[Any]", node)
    own = len(items) > 2 and items[2] == media_id and isinstance(items[0], str)
    found = [items[0]] if own and items[0] != current else []
    return found + [wf for item in items for wf in _older_workflows(item, media_id, current)]


def _stale_row(env: RedactedEnv, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, str]:
    """A real clip whose catalog row names an older workflow than Flow's listing (it was
    extended after it was catalogued), with the listing's current workflow. Without one, a
    listed clip is given an older workflow the listing holds for it, else one Flow never
    issued: either stands in for a row written before an extension. A listing that cannot
    be read (a throttle included) skips the test: it is the precondition, not the subject."""
    from gflow_cli.api import flow_wire
    from gflow_cli.api.transports._mc_common import LISTING_RPC
    from gflow_cli.api.transports.batchexecute import parse_frames
    from gflow_cli.api.transports.direct_http._upscale import listed_source_row
    from gflow_cli.config import get_settings

    monkeypatch.setattr("tests.e2e.test_direct_upscale_scales_e2e._TRIES", 1000)
    rows = _real_rows(env, monkeypatch, "")
    if home := env.get("GFLOW_CLI_HOME"):
        monkeypatch.setenv("GFLOW_CLI_HOME", home)
    reset_settings()
    profile_dir = get_settings().profile_subdir(env["GFLOW_CLI_PROFILE"])

    def listing(project_id: str) -> Any:
        rpc = [f"projects/{project_id}", None, None, None, [1]]
        try:
            text = asyncio.run(flow_wire.read_text(profile_dir, LISTING_RPC, rpc))
        except Exception as exc:  # noqa: BLE001 - the precondition read, not the subject
            pytest.skip(f"the project listing could not be read: {type(exc).__name__}")
        return next((p for rpcid, p in parse_frames(text) if rpcid == LISTING_RPC), None)

    fallback: tuple[Any, str, list[str]] | None = None
    try:
        for project_id in list(dict.fromkeys(r[1] for r in rows))[:_STALE_PROJECTS]:
            payload = listing(project_id)
            for row in (r for r in rows if r[1] == project_id):
                listed = listed_source_row(payload, row[0])  # None: not listed (trashed)
                if listed is None or "aspect" not in listed:  # unroutable: the menu, by design
                    continue
                current = listed["workflow_id"]
                if current != row[2]:
                    return row, current
                if fallback is None:
                    fallback = (row, current, _older_workflows(payload, row[0], current))
    finally:
        reset_settings()
    if fallback is None:
        pytest.skip("no catalogued clip has a routable record in its project's listing")
    row, current, older = fallback
    return (row[0], row[1], older[0] if older else str(uuid.uuid4()), *row[3:]), current


@pytest.mark.parametrize(("scale", "short_side"), [("270p", 0), ("720p", 720)])
def test_cli_stale_catalog_row_exports_the_listed_workflow(
    scale: str,
    short_side: int,
    e2e_env: RedactedEnv,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """#1900: the catalog row names a workflow from before an extension; the export is made
    from the workflow the listing names now, at 0 credits (never 4K). 270p is read with no
    browser. 720p is either the current version's 720p original (no token) or, for a smaller
    one, Flow's 720p upscale (a token minted headless); both are checked for a 720p track."""
    row, current = _stale_row(e2e_env, monkeypatch)
    before = _balance(e2e_env)
    _seed(e2e_env, row)

    result, stderr = _cli(e2e_env, row[0], row[1], scale, tmp_path)

    assert result["route"] == "direct", result
    if scale == "270p":
        _assert_no_browser(result, stderr)
    done = [ln for ln in stderr.splitlines() if "direct.upscale" in ln and "workflow_id" in ln]
    assert done, "no direct upscale was logged"
    assert all(current in ln and row[2] not in ln for ln in done), done
    _check_output(Path(result["path"]), short_side)
    assert _balance(e2e_env) == before


@pytest.fixture()
def mcp_env(
    e2e_env: RedactedEnv, e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> RedactedEnv:
    del e2e_profile_dir  # selects the real authenticated gflow home
    return e2e_env


def _mcp(env: RedactedEnv, monkeypatch: pytest.MonkeyPatch, row: Any, scale: str) -> Any:
    for key in ("GFLOW_CLI_DB_PATH", "GFLOW_CLI_OUTPUT_DIR"):
        monkeypatch.setenv(key, env[key])
    monkeypatch.setenv("GFLOW_CLI_TRANSPORT", "direct_http")
    monkeypatch.setenv(_WIRE_READS, "1")
    monkeypatch.delenv("GFLOW_CLI_BROWSER_VISIBILITY", raising=False)
    monkeypatch.delenv("GFLOW_CLI_MAX_CREDITS", raising=False)
    reset_settings()
    result = asyncio.run(
        mcp_tools.gflow_upscale_video(
            media_id=row[0],
            scale=scale,
            project=row[1],
            profile=env["GFLOW_CLI_PROFILE"],
            browser_visibility=OUTER_VISIBILITY,
        )
    )
    reset_settings()
    if result.get("status") != "ok":
        skip_if_1080p_refused_on_plan(result.get("error"))
        skip_if_refused_and_scale_disabled(result.get("error"), env, row[1], row[0], scale)
    assert result.get("status") == "ok", result
    return result


@pytest.mark.parametrize(
    ("case", "catalogued"),
    [("270p_gif", True), ("270p_gif", False), ("720p_original_of_veo", True)],
)
def test_mcp_reads_with_no_browser(
    case: str, catalogued: bool, mcp_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    scale, where, short_side = _CASES[case]
    row = _real_rows(mcp_env, monkeypatch, where)[0]
    before = _balance(mcp_env)
    if catalogued:
        _seed(mcp_env, row)

    result = _mcp(mcp_env, monkeypatch, row, scale)

    _assert_no_browser(result)
    _check_output(Path(result["path"]), short_side)
    assert _balance(mcp_env) == before


def test_mcp_stale_catalog_row_exports_the_listed_workflow(
    mcp_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The MCP twin of #1900: the export is read from the listed workflow, with no browser."""
    row, current = _stale_row(mcp_env, monkeypatch)
    stale = row[2]
    before = _balance(mcp_env)
    _seed(mcp_env, row)
    sent: list[Any] = []
    from gflow_cli.api import flow_wire

    real_read = flow_wire.read_text

    async def spy(profile_dir: Path, rpcid: str, payload: list[Any]) -> str:
        sent.append((rpcid, payload))
        return await real_read(profile_dir, rpcid, payload)

    monkeypatch.setattr(flow_wire, "read_text", spy)

    result = _mcp(mcp_env, monkeypatch, row, "270p")

    _assert_no_browser(result)
    assert ("QZasKb", [None, current]) in sent and ("QZasKb", [None, stale]) not in sent
    _check_output(Path(result["path"]), 0)
    assert _balance(mcp_env) == before


def test_mcp_existing_1080p_export_with_no_browser(
    mcp_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _real_rows(mcp_env, monkeypatch, "AND model = 'omni_1_2_flash'")[0]
    before = _balance(mcp_env)

    first = _mcp(mcp_env, monkeypatch, row, "1080p")  # uncatalogued: resolved from the listing
    assert first["route"] == "direct", first
    second = _mcp(mcp_env, monkeypatch, row, "1080p")

    _assert_no_browser(second)
    _check_output(Path(second["path"]), 1080)
    assert _balance(mcp_env) == before


def test_mcp_uncatalogued_clip_mints_on_the_direct_route(
    mcp_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The MCP twin of the listing-resolved mint: direct route, a browser for the token."""
    row = _clip_without_1080p_export(mcp_env, monkeypatch)
    before = _balance(mcp_env)

    result = _mcp(mcp_env, monkeypatch, row, "1080p")

    assert result["route"] == "direct", result
    assert result["visibility"] is not None, "the token mint needs a browser"
    _check_output(Path(result["path"]), 1080)
    assert _balance(mcp_env) == before
