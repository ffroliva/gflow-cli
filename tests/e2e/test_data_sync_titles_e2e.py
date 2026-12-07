"""Live E2E for `gflow data sync --names` on flow.google.com: project titles (#1799).

Drives `gflow data sync --names --json` in a subprocess against an ISOLATED catalog and
asserts:

1. Routing comes from the command: under ``GFLOW_CLI_FLOW_HOST=auto``, a profile whose last
   observed host is flow.google.com runs the title sync. Nothing in the test process reads
   Flow before that run, because a direct read records the host itself.
2. A dry run over the whole listing reads ``ceil(listed / 100)`` pages (more than one when the
   account lists more than 100 projects), writes nothing and is not truncated; its one
   warning says media captions and presence are not synced on this host (#1815).
3. Seeded with one project Flow lists, under a stale title, and with the host now pinned to
   flow.google.com, a ``--project`` run reads one page (the project is on page 1), takes
   Flow's title, and keeps ``source`` and ``created_at`` (#1022); no other listed project is
   inserted. A second run writes nothing.
4. With direct reads switched off (``GFLOW_CLI_WIRE_READS=0``) the command says so (exit 11,
   ``ConfigurationError``, ``charged: no``) and the stale title stays.

**Costs ZERO credits**: read-only ``UpteDb`` pages (100 projects a page) over the direct read;
no project is created or renamed, nothing is generated. Titles and ids are never printed.

    GFLOW_CLI_E2E_PROFILE=<profile-name> \\
        uv run pytest -m e2e_auth -v tests/e2e/test_data_sync_titles_e2e.py
"""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

from gflow_cli.data.models import ProjectRecord
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from tests.e2e._redacted_env import RedactedEnv

pytestmark = pytest.mark.e2e

_STALE = "stale title before a rename in Flow"
_CREATED = "2026-01-01T00:00:00.000Z"


def _run(args: list[str], env: RedactedEnv) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "gflow_cli", *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def _use_the_childs_home(env: RedactedEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve profiles in the home the subprocess uses, not the autouse isolated one."""
    from gflow_cli.config import reset_settings

    if "GFLOW_CLI_HOME" in env:
        monkeypatch.setenv("GFLOW_CLI_HOME", env["GFLOW_CLI_HOME"])
    else:
        monkeypatch.delenv("GFLOW_CLI_HOME", raising=False)
    reset_settings()


def _first_listed_project(profile_name: str) -> tuple[str, str]:
    """(project id, title) of the first titled project on Flow's first listing page."""
    from gflow_cli.api import flow_wire
    from gflow_cli.auth import profile_dir

    pdir = profile_dir(profile_name)
    if not pdir.exists():
        pytest.skip("e2e profile dir not found")
    frame: Any = asyncio.run(flow_wire.read_project_page(pdir, None))
    for row in frame[0] if isinstance(frame, list) and frame else []:
        meta = row[1] if isinstance(row, list) and len(row) > 1 else None
        title = meta[0] if isinstance(meta, list) and meta else None
        if isinstance(title, str) and title.strip() and title != _STALE:
            return str(row[0]), title
    pytest.skip("Flow listed no titled project on this profile")


def _rows(db: Path) -> list[tuple[str, str | None, str, str | None]]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(
            "SELECT flow_project_id, title, source, created_at FROM projects"
        ).fetchall()
    finally:
        conn.close()


@pytest.mark.e2e_auth
@pytest.mark.e2e_data
def test_e2e_title_sync_takes_flows_title_and_says_so_when_unavailable(
    e2e_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli import profile_store

    profile_name = e2e_env["GFLOW_CLI_PROFILE"]
    _use_the_childs_home(e2e_env, monkeypatch)
    observed = profile_store.observed_host_for(profile_name)  # a file read, no request
    if observed is None or observed.host != "flow.google.com":
        pytest.skip(
            "the profile has not observed flow.google.com; "
            f"run `gflow credits user --profile {profile_name}` once"
        )
    # Routing from the observation alone: the host stays ``auto``. Direct reads are pinned on
    # (off by default on macOS); that gate refuses on the title route, it does not pick it.
    env = e2e_env | {"GFLOW_CLI_FLOW_HOST": "auto", "GFLOW_CLI_WIRE_READS": "1"}
    db = Path(e2e_env["GFLOW_CLI_DB_PATH"])

    # 1-2. The first request of the test: routing and paging, on an empty catalog.
    dry = _run(["data", "sync", "--names", "--json", "--dry-run"], env)
    assert dry.returncode == 0, f"exit {dry.returncode}; stderr tail: {dry.stderr[-300:]!r}"
    listing = json.loads(dry.stdout)
    assert (listing["mode"], listing["route"]) == ("titles", "project_titles_wire")
    listed = listing["projects_listed"]
    assert listing["truncated"] is False
    # #1815: the one warning says captions and presence were not synced on this host.
    assert len(listing["warnings"]) == 1, listing["warnings"]
    assert "captions" in listing["warnings"][0] and "presence" in listing["warnings"][0]
    assert listing["pages"] == max(1, math.ceil(listed / 100)), listing
    if listed > 100:
        assert listing["pages"] > 1
    assert listing["titles_written"] == 0
    assert _rows(db) == [], "a listed project missing from the catalog was inserted"

    # 3-4. Routing is proven; now pick a listed project and seed it under a stale title.
    project_id, flow_title = _first_listed_project(profile_name)
    with DataStore.open(db) as store:
        repo = DataRepository(store)
        repo.upsert_profile(profile_name, Path(e2e_env["GFLOW_CLI_OUTPUT_DIR"]))
        repo.upsert_project(
            ProjectRecord(
                id=str(uuid.uuid4()),
                profile_name=profile_name,
                flow_project_id=project_id,
                title=_STALE,
                source="gflow-cli",
                created_at=_CREATED,
            )
        )
    args = ["data", "sync", "--names", "--json", "--project", project_id]
    # Routing is asserted above; the runs below pin the host, so only the title route is tested.
    env = env | {"GFLOW_CLI_FLOW_HOST": "flow.google.com"}

    # Unavailable first, so the stale title is still there to prove "changes nothing".
    off = _run(args, env | {"GFLOW_CLI_WIRE_READS": "0"})
    assert off.returncode == 11, f"exit {off.returncode}; stderr tail: {off.stderr[-300:]!r}"
    error = json.loads(off.stdout)["error"]
    assert (error["class"], error["charged"]) == ("ConfigurationError", "no")
    unchanged = _rows(db) == [(project_id, _STALE, "gflow-cli", _CREATED)]
    assert unchanged, "a refused sync wrote"  # a boolean: a failure prints no title or id

    first = _run(args, env)
    assert first.returncode == 0, f"exit {first.returncode}; stderr tail: {first.stderr[-300:]!r}"
    summary = json.loads(first.stdout)
    assert summary["titles_written"] == 1
    assert summary["pages"] == 1, "paging went on after the wanted project was listed"
    rows = _rows(db)
    assert len(rows) == 1, "a listed project missing from the catalog was inserted"
    took_flows_title = rows[0][1] == flow_title
    assert took_flows_title, "the row did not take Flow's title"
    assert rows[0][2:] == ("gflow-cli", _CREATED), "source or created_at moved"

    second = _run(args, env)
    assert second.returncode == 0, f"exit {second.returncode}; stderr: {second.stderr[-300:]!r}"
    assert json.loads(second.stdout)["titles_written"] == 0
    print(  # counts only: no title or id
        f"pages={listing['pages']} listed={listed} project_pages={summary['pages']} "
        f"written={summary['titles_written']} rerun_written=0 refused_exit=11"
    )
