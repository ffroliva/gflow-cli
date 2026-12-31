"""Live E2E: ``video upscale`` goes over direct HTTP at 1080p, 720p and 270p (#1554).

Spike 2026-12-07-direct-video-upscale-scales measured each scale direct at 0 credits. This
module runs each on clips already in the profile's real catalog, copied into the test's own
catalog (the route reads only that row), over the CLI and over the MCP tool:

* 1080p of a clip that is not the old allowlisted shape (9:16, or not 4 s);
* 720p of an Omni 1.2 Flash clip (360p): Flow's 720p upscale;
* 720p of a Veo 3.1 Lite clip (720p): the original, read with no token;
* 270p: the GIF, read with ``QZasKb`` and no token.

Each asserts the direct route (``route == "direct"`` and the transport's ``direct.upscale``
log event, so no download menu ran), the output's track size or ``GIF8`` header, and a
balance the run left unchanged. A clip that already carries the export takes the
no-submit path, which is still direct. 4K is never sent (it bills credits).

On an account whose download menu does not offer 1080p, Flow refuses every ``p0UkFb`` as
unusual activity (exit 10), or names the refusal (``MODEL_ACCESS_DENIED``, exit 22); the
refusal tests assert that the final error points to the clip's download
options (#1573), and skip on an account Flow accepts. The success cases skip when Flow
names that refusal for the account's plan (exit 22), or refuses as unusual activity while
every candidate's menu lists the scale disabled (#559). The refusal alone still fails them.

    GFLOW_CLI_E2E_PROFILE=<profile> uv run pytest -m e2e_auth -o faulthandler_timeout=0 \\
        tests/e2e/test_direct_upscale_scales_e2e.py -v
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from gflow_cli.api.transports.migrated_video_upscale import mp4_track_dimensions
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.models import AssetKind, AssetRecord
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.mcp import tools as mcp_tools
from tests.e2e._visibility import OUTER_VISIBILITY
from tests.e2e.conftest import (
    OMNI_AT_720P,
    add_saved_short_side,
    skip_if_1080p_refused_on_plan,
    skip_if_refused_and_scale_disabled,
)

if TYPE_CHECKING:
    from tests.e2e._redacted_env import RedactedEnv

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]

#: Candidate clips tried per case before it fails.
_TRIES = 3
#: case -> (scale, SQL filter on the real catalog, expected short side; 0 = a GIF).
_CASES: dict[str, tuple[str, str, int]] = {
    "1080p_portrait_or_long": (
        "1080p",
        f"{OMNI_AT_720P} AND (aspect_ratio = 'portrait' OR duration_seconds > 4)",
        1080,
    ),
    "720p_upscale_of_360p": ("720p", "AND model = 'omni_1_2_flash'", 720),
    "720p_original_of_veo": ("720p", "AND model = 'veo_3_1_lite'", 720),
    "270p_gif": ("270p", "", 0),
}
_COLUMNS = "flow_media_id, flow_project_id, flow_workflow_id, model, aspect_ratio, duration_seconds"


def _real_rows(
    env: RedactedEnv, monkeypatch: pytest.MonkeyPatch, where: str
) -> list[tuple[Any, ...]]:
    """Recent catalogued clips with a workflow id and a measured aspect, newest first."""
    profile = env["GFLOW_CLI_PROFILE"]
    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)
    if home := env.get("GFLOW_CLI_HOME"):
        monkeypatch.setenv("GFLOW_CLI_HOME", home)
    else:
        monkeypatch.delenv("GFLOW_CLI_HOME", raising=False)
    reset_settings()
    with sqlite3.connect(get_settings().resolved_db_path()) as conn:
        add_saved_short_side(conn)
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM assets WHERE kind = 'video' AND profile_name = ? "
            "AND flow_project_id IS NOT NULL AND flow_workflow_id IS NOT NULL "
            "AND aspect_ratio IN ('landscape', 'portrait', '16:9', '9:16') "
            "AND status IN ('ready', 'MEDIA_GENERATION_STATUS_SUCCESSFUL') "
            f"{where} ORDER BY created_at DESC LIMIT ?",
            (profile, _TRIES),
        ).fetchall()
    reset_settings()
    if not rows:
        pytest.skip(f"no catalogued clip matches {where!r} for profile {profile!r}")
    return rows


def _seed(env: RedactedEnv, row: tuple[Any, ...]) -> None:
    """Copy one real catalog row into the test's own catalog: the row the route reads."""
    media_id, project_id, workflow_id, model, aspect, duration = row
    with DataStore.open(Path(env["GFLOW_CLI_DB_PATH"])) as store:
        repo = DataRepository(store)
        repo.upsert_profile(env["GFLOW_CLI_PROFILE"], Path(env["GFLOW_CLI_PROFILE"]))
        repo.upsert_asset(
            AssetRecord(
                id=f"e2e-{media_id}",
                profile_name=env["GFLOW_CLI_PROFILE"],
                flow_project_id=None,  # a projects row is not needed for the route
                flow_media_id=media_id,
                flow_workflow_id=workflow_id,
                flow_media_generation_id=None,
                kind=AssetKind.VIDEO,
                status="ready",
                model=model,
                aspect_ratio=aspect,
                width=None,
                height=None,
                duration_seconds=duration,
                seed=None,
                metadata_json={},
            )
        )


def _gflow(env: RedactedEnv, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "gflow_cli", *args],
        capture_output=True,
        text=True,
        check=False,
        env=env
        | {
            "GFLOW_CLI_TRANSPORT": "direct_http",
            "GFLOW_CLI_BROWSER_VISIBILITY": OUTER_VISIBILITY,
            "GFLOW_CLI_LOG_LEVEL": "INFO",
        },
    )


def _reason(proc: subprocess.CompletedProcess[str]) -> str:
    """The failed run's problem detail, so a red run names why each candidate failed."""
    try:
        payload = json.loads(proc.stdout)
        error = payload.get("error")  # --json nests the problem under "error"
        return str((error if isinstance(error, dict) else payload).get("detail"))
    except (ValueError, AttributeError):
        return (proc.stderr.strip().splitlines() or ["no output"])[-1]


def _skip_if_refused_on_plan(proc: subprocess.CompletedProcess[str]) -> None:
    """A failed ``--json`` run whose error is Flow's named 1080p plan refusal skips."""
    if proc.returncode != 0 and proc.stdout.lstrip().startswith("{"):
        skip_if_1080p_refused_on_plan(json.loads(proc.stdout).get("error"))


def _record_failure(
    error: object,
    env: RedactedEnv,
    rows: list[tuple[Any, ...]],
    scale: str,
    failures: list[str],
    before: int,
) -> None:
    if not isinstance(error, dict) or error.get("charged") != "no":
        pytest.fail("Cannot rule out a charge. No further upscale attempted.")
    if not failures:  # a later disabled clip must never hide an earlier failure
        try:
            skip_if_1080p_refused_on_plan(error)
            skip_if_refused_and_scale_disabled(
                error,
                env,
                rows[0][1],
                rows[0][0],
                scale,
                alternatives=((row[1], row[0]) for row in rows[1:]),
            )
        except pytest.skip.Exception:
            if _balance(env) != before:
                pytest.fail("The refused upscale changed the credit balance.")
            raise
    failures.append(f"{error.get('title')}: {error.get('detail')}")
    if error.get("next_action") == "wait":
        pytest.fail(f"Flow requested a wait before another upscale: {failures}")


def _balance(env: RedactedEnv) -> int:
    proc = _gflow(env, "credits", "user", "--json")
    assert proc.returncode == 0, f"gflow credits failed (exit {proc.returncode})"
    return int(json.loads(proc.stdout)["credits"])


def _check_output(path: Path, short_side: int) -> None:
    data = path.read_bytes()
    if short_side == 0:
        assert data[:4] == b"GIF8", f"{path.name} is not a GIF"
        return
    dims = mp4_track_dimensions(data)
    assert dims is not None, f"{path.name} has no readable track"
    assert min(dims) == short_side, f"{path.name} is {dims}"


@pytest.mark.parametrize("case", list(_CASES))
def test_cli_upscale_goes_direct(
    case: str, e2e_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    scale, where, short_side = _CASES[case]
    rows = _real_rows(e2e_env, monkeypatch, where)
    before = _balance(e2e_env)
    failures: list[str] = []
    for row in rows:
        media_id, project_id = row[0], row[1]
        _seed(e2e_env, row)
        out_dir = tmp_path / media_id
        proc = _gflow(
            e2e_env,
            *("video", "upscale", media_id, "--scale", scale, "--json"),
            *("--project", project_id, "--out", str(out_dir)),
        )
        if proc.returncode != 0:
            assert proc.stdout.lstrip().startswith("{"), _reason(proc)
            _record_failure(
                json.loads(proc.stdout).get("error"), e2e_env, rows, scale, failures, before
            )
            continue
        result = json.loads(proc.stdout)
        assert result["route"] == "direct", result
        assert "direct.upscale" in proc.stderr, "the upscale did not take the direct route"
        _check_output(Path(result["path"]), short_side)
        break
    else:
        pytest.fail(f"no candidate clip upscaled at {scale}: {failures}")
    assert _balance(e2e_env) == before


@pytest.fixture()
def mcp_env(
    e2e_env: RedactedEnv, e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> RedactedEnv:
    del e2e_profile_dir  # selects the real authenticated gflow home
    return e2e_env


@pytest.mark.parametrize("case", ["1080p_portrait_or_long", "720p_upscale_of_360p", "270p_gif"])
def test_mcp_upscale_goes_direct(
    case: str, mcp_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    scale, where, short_side = _CASES[case]
    rows = _real_rows(mcp_env, monkeypatch, where)
    before = _balance(mcp_env)
    for key in ("GFLOW_CLI_DB_PATH", "GFLOW_CLI_OUTPUT_DIR"):
        monkeypatch.setenv(key, mcp_env[key])
    monkeypatch.setenv("GFLOW_CLI_TRANSPORT", "direct_http")
    monkeypatch.delenv("GFLOW_CLI_BROWSER_VISIBILITY", raising=False)
    monkeypatch.delenv("GFLOW_CLI_MAX_CREDITS", raising=False)
    reset_settings()
    failures: list[str] = []
    for row in rows:
        _seed(mcp_env, row)
        result = asyncio.run(
            mcp_tools.gflow_upscale_video(
                media_id=row[0],
                scale=scale,
                project=row[1],
                profile=mcp_env["GFLOW_CLI_PROFILE"],
                browser_visibility=OUTER_VISIBILITY,
            )
        )
        if result.get("status") not in ("completed", "ok"):
            _record_failure(result.get("error"), mcp_env, rows, scale, failures, before)
            continue
        assert result["route"] == "direct", result
        _check_output(Path(result["path"]), short_side)
        break
    else:
        pytest.fail(f"no candidate clip upscaled at {scale}: {failures}")
    reset_settings()
    assert _balance(mcp_env) == before


#: #1573: on one account whose download menu did not offer 1080p, Flow refused every
#: ``p0UkFb`` as unusual activity; Flow can also name the refusal (exit 22). A success never
#: counts as a pass: these tests skip when Flow accepts the upscale (the account is offered
#: the scale) or every candidate already holds a 1080p export (no ``p0UkFb`` is sent).
_OMNI = "AND model = 'omni_1_2_flash'"


def _assert_refusal_hint(error: dict[str, Any]) -> None:
    hint = error["remediation_hint"]
    if error["type"].endswith("/upscale-unavailable"):
        # Flow named the refusal (PUBLIC_ERROR_MODEL_ACCESS_DENIED, gRPC 7, with a headed token
        # too), or the headed menu said the scale is "disabled on your account plan" (both
        # 2026-12-10): exit 22, nothing accepted, so not charged and no retry offered.
        assert (error["charged"], error["next_action"]) == ("no", "none"), error
        assert "download options" in hint or "account plan" in hint, hint
        assert "--browser-visibility headed" not in hint, hint
        return
    assert "download options" in hint, hint
    assert (error["charged"], error["next_action"]) == ("no", "wait"), error
    # The headed retry is offered only when the retry ran headless (#1573 review).
    assert ("--browser-visibility headed" in hint) == (OUTER_VISIBILITY != "headed"), hint


def test_cli_refused_upscale_points_to_the_download_options(
    e2e_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rows = _real_rows(e2e_env, monkeypatch, _OMNI)
    before = _balance(e2e_env)
    exported: list[str] = []
    for media_id, project_id, *rest in rows:
        _seed(e2e_env, (media_id, project_id, *rest))
        proc = _gflow(
            e2e_env,
            *("video", "upscale", media_id, "--scale", "1080p", "--json"),
            *("--project", project_id, "--out", str(tmp_path / media_id)),
        )
        if proc.returncode == 0 and "direct.upscale_post" not in proc.stderr:
            exported.append(media_id)  # an existing export: nothing was sent, try the next
            continue
        if proc.returncode == 0:
            pytest.skip("Flow accepted the 1080p upscale: this account is offered it (#1573)")
        assert proc.returncode in (10, 22), _reason(proc)
        _assert_refusal_hint(json.loads(proc.stdout)["error"])
        break
    else:
        pytest.skip(f"every candidate already holds a 1080p export: {exported}")
    assert _balance(e2e_env) == before


def test_mcp_refused_upscale_points_to_the_download_options(
    mcp_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = _real_rows(mcp_env, monkeypatch, _OMNI)
    before = _balance(mcp_env)
    for key in ("GFLOW_CLI_DB_PATH", "GFLOW_CLI_OUTPUT_DIR"):
        monkeypatch.setenv(key, mcp_env[key])
    monkeypatch.setenv("GFLOW_CLI_TRANSPORT", "direct_http")
    monkeypatch.delenv("GFLOW_CLI_BROWSER_VISIBILITY", raising=False)
    reset_settings()
    for row in rows:
        _seed(mcp_env, row)
        result = asyncio.run(
            mcp_tools.gflow_upscale_video(
                media_id=row[0],
                scale="1080p",
                project=row[1],
                profile=mcp_env["GFLOW_CLI_PROFILE"],
                browser_visibility=OUTER_VISIBILITY,
            )
        )
        if result.get("status") in ("completed", "ok"):
            continue  # accepted, or an existing export: never a pass
        error = result["error"]  # the MCP error envelope nests the problem, as --json does
        # The exit-10 class, or exit 22 when Flow names the refusal (MODEL_ACCESS_DENIED).
        assert error["type"].endswith(("/waf-rejection", "/upscale-unavailable")), result
        _assert_refusal_hint(error)
        break
    else:
        reset_settings()
        pytest.skip("Flow accepted, or every candidate already holds a 1080p export (#1573)")
    reset_settings()
    assert _balance(mcp_env) == before
