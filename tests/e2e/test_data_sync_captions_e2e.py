"""Live E2E for `gflow data sync --names` on flow.google.com: media captions and presence (#1815).

Reads one project's real ``Zzl0ze`` contents in-process (the same direct read the command
sends), seeds an ISOLATED catalog with up to three of its media as nameless rows plus one
fabricated UUID Flow cannot list, then drives `gflow data sync --names --project <id> --json`
in a subprocess with the host pinned to flow.google.com and asserts:

1. The nameless rows get Flow's captions, with ``sync.source == "sync"`` provenance.
2. The fabricated row is ghost-marked ``sync.status == "missing_remote"`` (never deleted).
3. A second run writes nothing and leaves every row's ``metadata_json`` byte-identical.

**Costs ZERO credits**: read-only ``UpteDb`` and ``Zzl0ze`` over the direct read, no browser,
nothing generated. Captions and ids are never printed.

    GFLOW_CLI_E2E_PROFILE=<profile-name> GFLOW_CLI_E2E_PROJECT=<project-id> \\
        uv run pytest -m e2e_auth -v tests/e2e/test_data_sync_captions_e2e.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from gflow_cli.data.store import DataStore
from gflow_cli.services.catalog_sync import ListingParse, parse_project_contents
from tests.e2e._redacted_env import RedactedEnv

pytestmark = pytest.mark.e2e

_SYNC_PROJECT_ENV = "GFLOW_CLI_E2E_PROJECT"


def _run(args: list[str], env: RedactedEnv) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "gflow_cli", *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def _require_usable_listing(parsed: ListingParse) -> None:
    # A configured project that cannot exercise the sweep is a failure, not a skip: the
    # nightly canary shows a skip only as a count, so it hid the lost coverage (#1904).
    if not parsed.names or not parsed.complete:
        pytest.fail(
            f"{_SYNC_PROJECT_ENV} names a project that lists no named media, or whose listing "
            "Flow returned incomplete; point it at a project of the e2e profile with named media"
        )


def _metas(db: Path, ids: list[str]) -> dict[str, str | None]:
    conn = sqlite3.connect(db)
    try:
        marks = ",".join("?" * len(ids))
        rows = conn.execute(
            f"SELECT flow_media_id, metadata_json FROM assets WHERE flow_media_id IN ({marks})",  # noqa: S608
            ids,
        ).fetchall()
    finally:
        conn.close()
    return {str(mid): meta for mid, meta in rows}


@pytest.mark.e2e_auth
@pytest.mark.e2e_data
def test_e2e_served_host_sync_restores_captions_marks_ghosts_idempotent(
    e2e_env: RedactedEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.api import flow_wire
    from gflow_cli.auth import profile_dir
    from gflow_cli.config import reset_settings

    project_id = os.environ.get(_SYNC_PROJECT_ENV, "").strip()
    if not project_id:
        pytest.skip(f"set {_SYNC_PROJECT_ENV} to a project of the e2e profile with named media")
    profile_name = e2e_env["GFLOW_CLI_PROFILE"]
    if "GFLOW_CLI_HOME" in e2e_env:  # resolve the profile in the home the child uses
        monkeypatch.setenv("GFLOW_CLI_HOME", e2e_env["GFLOW_CLI_HOME"])
    else:
        monkeypatch.delenv("GFLOW_CLI_HOME", raising=False)
    reset_settings()
    pdir = profile_dir(profile_name)
    if not pdir.exists():
        pytest.skip("e2e profile dir not found")

    parsed = parse_project_contents(asyncio.run(flow_wire.read_project_contents(pdir, project_id)))
    _require_usable_listing(parsed)
    named = dict(list(parsed.names.items())[:3])
    ghost = str(uuid.uuid4())
    assert ghost not in parsed.present

    db = Path(e2e_env["GFLOW_CLI_DB_PATH"])
    now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    with DataStore.open(db) as store:
        store.conn.execute(
            "INSERT INTO profiles(name, first_seen_at) VALUES (?, ?)", (profile_name, now)
        )
        for media_id in [*named, ghost]:
            store.conn.execute(
                "INSERT INTO assets(id, profile_name, flow_project_id, flow_media_id,"
                " kind, status, created_at, metadata_json)"
                " VALUES (?, ?, ?, ?, 'image', 'ready', ?, NULL)",
                (str(uuid.uuid4()), profile_name, project_id, media_id, now),
            )

    env = e2e_env | {"GFLOW_CLI_FLOW_HOST": "flow.google.com", "GFLOW_CLI_WIRE_READS": "1"}
    args = ["data", "sync", "--names", "--project", project_id, "--json"]
    first = _run(args, env)
    assert first.returncode == 0, f"exit {first.returncode}; stderr tail: {first.stderr[-300:]!r}"
    report = json.loads(first.stdout)
    assert (report["mode"], report["media_route"]) == ("titles_and_media", "project_contents_wire")
    assert (report["projects_visited"], report["failures"]) == (1, [])
    assert (report["names_written"], report["ghosts_marked"]) == (len(named), 1)

    metas = _metas(db, [*named, ghost])
    for media_id, caption in named.items():
        meta = json.loads(metas[media_id] or "{}")
        assert meta.get("display_name") == caption, "caption not restored"
        assert (meta.get("sync") or {}).get("source") == "sync"
    assert (json.loads(metas[ghost] or "{}").get("sync") or {}).get("status") == "missing_remote"

    second = _run(args, env)
    assert second.returncode == 0, f"re-run exit {second.returncode}: {second.stderr[-300:]!r}"
    again = json.loads(second.stdout)
    assert (again["names_written"], again["ghosts_marked"]) == (0, 0)
    assert _metas(db, [*named, ghost]) == metas, "metadata_json churned on an idempotent re-run"
