"""Live E2E for `gflow data sync --names` on flow.google.com: project titles (#1799).

Seeds an ISOLATED catalog with one project Flow lists, under a stale title (what the catalog
holds after the project is renamed in Flow), then drives `gflow data sync --names --json` in a
subprocess and asserts:

1. The row takes Flow's title; its ``source`` and ``created_at`` are unchanged (#1022).
2. No other listed project is inserted.
3. A second run writes nothing.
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


def _first_listed_project(profile_name: str, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """(project id, title) of the first titled project on Flow's first listing page."""
    from gflow_cli.api import flow_wire
    from gflow_cli.auth import profile_dir
    from gflow_cli.config import reset_settings

    monkeypatch.delenv("GFLOW_CLI_HOME", raising=False)  # the real home, where the session is
    reset_settings()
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
    profile_name = e2e_env["GFLOW_CLI_PROFILE"]
    project_id, flow_title = _first_listed_project(profile_name, monkeypatch)
    db = Path(e2e_env["GFLOW_CLI_DB_PATH"])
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
    args = ["data", "sync", "--names", "--json"]

    # Unavailable first, so the stale title is still there to prove "changes nothing".
    off = _run(args, e2e_env | {"GFLOW_CLI_WIRE_READS": "0"})
    assert off.returncode == 11, f"exit {off.returncode}; stderr tail: {off.stderr[-300:]!r}"
    error = json.loads(off.stdout)["error"]
    assert (error["class"], error["charged"]) == ("ConfigurationError", "no")
    assert _rows(db) == [(project_id, _STALE, "gflow-cli", _CREATED)], "a refused sync wrote"

    first = _run(args, e2e_env)
    assert first.returncode == 0, f"exit {first.returncode}; stderr tail: {first.stderr[-300:]!r}"
    summary = json.loads(first.stdout)
    assert (summary["mode"], summary["route"]) == ("titles", "project_titles_wire")
    assert summary["titles_written"] == 1
    assert summary["truncated"] is False
    assert summary["projects_listed"] >= 1
    rows = _rows(db)
    assert len(rows) == 1, "a listed project missing from the catalog was inserted"
    assert rows[0][1] == flow_title, "the row did not take Flow's title"
    assert rows[0][2:] == ("gflow-cli", _CREATED), "source or created_at moved"

    second = _run(args, e2e_env)
    assert second.returncode == 0, f"exit {second.returncode}; stderr: {second.stderr[-300:]!r}"
    assert json.loads(second.stdout)["titles_written"] == 0
    print(  # counts only: no title or id
        f"pages={summary['pages']} listed={summary['projects_listed']} "
        f"written={summary['titles_written']} rerun_written=0 refused_exit=11"
    )
