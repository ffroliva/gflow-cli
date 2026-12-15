"""Red spec for the `gflow doctor` service layer (#542, Task D1).

These tests ARE the contract for `gflow_cli.services.doctor` (Task D2):

- ``Finding`` — frozen dataclass ``(check, severity, summary, remediation,
  row_uuids)`` with severity in {"pass", "info", "warn", "fail"}.
- ``DoctorReport`` — ``.findings`` (per-check entries, every check id present)
  and ``.overall_status`` ("ok" when nothing is warn/fail, else "issues").
- ``run_all(db_path, settings) -> DoctorReport`` — read-only, never migrates.

Env-shaped checks are pinned to their source modules: tests monkeypatch
``gflow_cli.browser_manager.installed_chromium_version`` and
``gflow_cli.profile_store.list_profiles``, so the implementation must call
them through their module namespaces (no ``from x import y`` re-binding).
"""

from __future__ import annotations

import dataclasses
import json
import sqlite3
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from gflow_cli._cli_helpers import safe_path_text
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.store import DataStore
from gflow_cli.errors import ConfigurationError
from gflow_cli.profile_store import NoProfilesError, ProfileMeta
from gflow_cli.services.config_store import env_paths
from gflow_cli.services.doctor import DoctorReport, Finding, run_all
from tests.fixtures.doctor_env import CHECK_IDS

if TYPE_CHECKING:
    from collections.abc import Callable

SEVERITIES = frozenset({"pass", "info", "warn", "fail"})


def _ts(dt: datetime) -> str:
    """Timestamp in the recorder's on-disk format (see data/recorder.py)."""
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


_NOW = datetime.now(UTC)


# ---------------------------------------------------------------------------
# Fixture DB builders — real migrations via DataStore.open, rows via .conn
# ---------------------------------------------------------------------------


def _new_db(tmp_path: Path) -> Path:
    db = tmp_path / "doctor.db"
    with DataStore.open(db) as store:
        store.conn.execute(
            "INSERT INTO profiles(name, first_seen_at) VALUES ('default', ?)",
            (_ts(_NOW),),
        )
    return db


def _insert_asset(
    conn: sqlite3.Connection, *, display_name: str | None, profile: str = "default"
) -> str:
    asset_id = str(uuid.uuid4())
    metadata = json.dumps({"display_name": display_name}) if display_name else None
    conn.execute(
        "INSERT INTO assets(id, profile_name, flow_media_id, kind, status, created_at,"
        " metadata_json) VALUES (?, ?, ?, 'image', 'ready', ?, ?)",
        (asset_id, profile, str(uuid.uuid4()), _ts(_NOW), metadata),
    )
    return asset_id


def _insert_local_file(
    conn: sqlite3.Connection,
    *,
    asset_id: str,
    path: Path,
    sha256: str | None,
    profile: str = "default",
) -> None:
    conn.execute(
        "INSERT INTO local_files(id, profile_name, asset_id, path, sha256, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (str(uuid.uuid4()), profile, asset_id, str(path), sha256, _ts(_NOW)),
    )


def _insert_operation(
    conn: sqlite3.Connection,
    *,
    status: str,
    started_at: datetime,
    completed_at: datetime | None = None,
) -> str:
    op_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO operations(id, profile_name, mode, status, started_at, completed_at)"
        " VALUES (?, 'default', 't2i', ?, ?, ?)",
        (op_id, status, _ts(started_at), _ts(completed_at) if completed_at else None),
    )
    return op_id


def _insert_queue_task(
    conn: sqlite3.Connection,
    *,
    status: str,
    claimed_at: datetime | None = None,
) -> str:
    task_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO generation_queue(task_id, profile_name, task_type, payload_json,"
        " status, claimant, claimed_at, created_at, updated_at)"
        " VALUES (?, 'default', 'image', '{}', ?, ?, ?, ?, ?)",
        (
            task_id,
            status,
            "worker-1" if claimed_at else None,
            _ts(claimed_at) if claimed_at else None,
            _ts(_NOW),
            _ts(_NOW),
        ),
    )
    return task_id


def _healthy_asset(conn: sqlite3.Connection, tmp_path: Path) -> str:
    """Asset with display_name, an existing local file, and a sha256."""
    asset_id = _insert_asset(conn, display_name="good asset")
    good = tmp_path / "good.png"
    good.write_bytes(b"png")
    _insert_local_file(conn, asset_id=asset_id, path=good, sha256="ab" * 32)
    return asset_id


def _clean_db(tmp_path: Path) -> Path:
    """DB where every check should come back severity 'pass'.

    Includes a RECENT started operation and a RECENT processing queue task:
    recency, not status alone, is what makes them 'stuck'.
    """
    db = _new_db(tmp_path)
    with DataStore.open(db) as store:
        _healthy_asset(store.conn, tmp_path)
        _insert_operation(
            store.conn,
            status="succeeded",
            started_at=_NOW - timedelta(minutes=5),
            completed_at=_NOW,
        )
        _insert_operation(store.conn, status="started", started_at=_NOW - timedelta(minutes=1))
        _insert_queue_task(store.conn, status="completed")
        _insert_queue_task(store.conn, status="processing", claimed_at=_NOW - timedelta(minutes=1))
    return db


def _flagged(report: DoctorReport, check: str) -> list[Finding]:
    return [f for f in report.findings if f.check == check and f.severity in ("warn", "fail")]


# ---------------------------------------------------------------------------
# Finding / DoctorReport shape
# ---------------------------------------------------------------------------


def test_finding_is_frozen_with_expected_fields() -> None:
    finding = Finding(
        check="catalog.sha256_null",
        severity="warn",
        summary="1 local file has no sha256",
        remediation="run gflow data sync",
        row_uuids=("a" * 36,),
    )
    assert finding.check == "catalog.sha256_null"
    assert finding.severity in SEVERITIES
    assert isinstance(finding.row_uuids, tuple)
    with pytest.raises(dataclasses.FrozenInstanceError):
        finding.severity = "pass"  # type: ignore[misc]


def test_clean_run_reports_every_check_as_pass(
    tmp_path: Path,
    healthy_doctor_env: None,
) -> None:
    report = run_all(_clean_db(tmp_path), get_settings())
    by_check = {f.check for f in report.findings}
    assert by_check == set(CHECK_IDS)
    assert all(f.severity == "pass" for f in report.findings), [
        (f.check, f.severity) for f in report.findings if f.severity != "pass"
    ]
    assert report.overall_status == "ok"


def test_any_warn_or_fail_flips_overall_status(tmp_path: Path, healthy_doctor_env: None) -> None:
    db = _new_db(tmp_path)
    with DataStore.open(db) as store:
        _insert_asset(store.conn, display_name=None)
    report = run_all(db, get_settings())
    assert report.overall_status == "issues"


def test_gemini_api_assets_never_count_as_missing_a_display_name(
    tmp_path: Path, healthy_doctor_env: None
) -> None:
    # The API gives no name and `data sync --names` cannot fetch one.
    db = _new_db(tmp_path)
    with DataStore.open(db) as store:
        store.conn.execute(
            "INSERT INTO profiles(name, first_seen_at) VALUES ('gemini.api', ?)", (_ts(_NOW),)
        )
        _insert_asset(store.conn, display_name=None, profile="gemini.api")
        flow_id = _insert_asset(store.conn, display_name=None)
    [finding] = [
        f for f in run_all(db, get_settings()).findings if f.check == "catalog.display_name_missing"
    ]
    assert finding.summary == "1 asset(s) have no display name"
    assert flow_id in str(finding)
    assert "gemini.api" not in str(finding)


# ---------------------------------------------------------------------------
# DB-shaped checks: each flags its seeded defect, stays silent on a clean DB
# ---------------------------------------------------------------------------


def _seed_display_name_missing(conn: sqlite3.Connection, tmp_path: Path) -> str:
    return _insert_asset(conn, display_name=None)


def _seed_local_file_missing(conn: sqlite3.Connection, tmp_path: Path) -> str:
    asset_id = _insert_asset(conn, display_name="has a name")
    _insert_local_file(conn, asset_id=asset_id, path=tmp_path / "gone.png", sha256="cd" * 32)
    return asset_id


def _seed_sha256_null(conn: sqlite3.Connection, tmp_path: Path) -> str:
    asset_id = _insert_asset(conn, display_name="has a name")
    present = tmp_path / "present.png"
    present.write_bytes(b"png")
    _insert_local_file(conn, asset_id=asset_id, path=present, sha256=None)
    return asset_id


def _seed_stuck_started(conn: sqlite3.Connection, tmp_path: Path) -> str:
    return _insert_operation(conn, status="started", started_at=_NOW - timedelta(days=2))


def _seed_stuck_processing(conn: sqlite3.Connection, tmp_path: Path) -> str:
    return _insert_queue_task(conn, status="processing", claimed_at=_NOW - timedelta(days=2))


DB_SEEDERS: list[tuple[str, Callable[[sqlite3.Connection, Path], str]]] = [
    ("catalog.display_name_missing", _seed_display_name_missing),
    ("catalog.local_file_missing", _seed_local_file_missing),
    ("catalog.sha256_null", _seed_sha256_null),
    ("operations.stuck_started", _seed_stuck_started),
    ("queue.stuck_processing", _seed_stuck_processing),
]


@pytest.mark.parametrize(("check_id", "seeder"), DB_SEEDERS, ids=[c for c, _ in DB_SEEDERS])
def test_db_check_flags_seeded_defect(
    tmp_path: Path,
    healthy_doctor_env: None,
    check_id: str,
    seeder: Callable[[sqlite3.Connection, Path], str],
) -> None:
    db = _new_db(tmp_path)
    with DataStore.open(db) as store:
        seeded_uuid = seeder(store.conn, tmp_path)
    report = run_all(db, get_settings())
    flagged = _flagged(report, check_id)
    assert flagged, f"{check_id} did not flag its seeded defect"
    assert seeded_uuid in {u for f in flagged for u in f.row_uuids}


# ---------------------------------------------------------------------------
# db.migration_drift
# ---------------------------------------------------------------------------


def _forget_last_migration(db: Path) -> None:
    conn = sqlite3.connect(db)
    try:
        row = conn.execute(
            "SELECT version FROM schema_migrations ORDER BY CAST(version AS INTEGER) DESC LIMIT 1"
        ).fetchone()
        conn.execute("DELETE FROM schema_migrations WHERE version = ?", (row[0],))
        conn.execute(f"PRAGMA user_version = {int(row[0]) - 1}")
        conn.commit()
    finally:
        conn.close()


def test_migration_drift_flags_stale_schema(tmp_path: Path, healthy_doctor_env: None) -> None:
    db = _clean_db(tmp_path)
    _forget_last_migration(db)
    assert _flagged(run_all(db, get_settings()), "db.migration_drift")


def test_migration_drift_flags_db_newer_than_binary(
    tmp_path: Path, healthy_doctor_env: None
) -> None:
    db = _clean_db(tmp_path)
    conn = sqlite3.connect(db)
    try:
        conn.execute(
            "INSERT INTO schema_migrations(version, filename, checksum, applied_at)"
            " VALUES ('9999', '9999_future.sql', 'deadbeef', ?)",
            (_ts(_NOW),),
        )
        conn.execute("PRAGMA user_version = 9999")
        conn.commit()
    finally:
        conn.close()
    assert _flagged(run_all(db, get_settings()), "db.migration_drift")


def test_migration_drift_survives_tampered_version(
    tmp_path: Path, healthy_doctor_env: None
) -> None:
    """A tampered schema_migrations version (non-numeric) must degrade to a
    fail finding on db.migration_drift — run_all must not raise."""
    db = _clean_db(tmp_path)
    conn = sqlite3.connect(db)
    try:
        conn.execute(
            "UPDATE schema_migrations SET version = 'not-a-number' WHERE version ="
            " (SELECT version FROM schema_migrations"
            "  ORDER BY CAST(version AS INTEGER) DESC LIMIT 1)"
        )
        conn.commit()
    finally:
        conn.close()
    report = run_all(db, get_settings())
    flagged = _flagged(report, "db.migration_drift")
    assert flagged
    assert flagged[0].severity == "fail"


def test_check_exception_becomes_fail_finding_naming_the_check(
    tmp_path: Path, healthy_doctor_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The _guarded never-crash contract: an arbitrary exception inside any
    check becomes a fail finding for that check id — run_all never raises."""
    import gflow_cli.services.doctor as doctor_mod

    def _boom(conn: sqlite3.Connection) -> list[Finding]:
        msg = "boom"
        raise RuntimeError(msg)

    monkeypatch.setattr(doctor_mod, "_check_stuck_started", _boom)
    report = run_all(_clean_db(tmp_path), get_settings())
    (finding,) = [f for f in report.findings if f.check == "operations.stuck_started"]
    assert finding.severity == "fail"
    assert "RuntimeError" in finding.summary


def test_doctor_never_writes_the_database(tmp_path: Path, healthy_doctor_env: None) -> None:
    """Byte-identical DB before/after a run against a stale-schema DB.

    Doctor must diagnose drift, not heal it — no migration applied, no WAL
    sidecars created. Fixture uses journal_mode=DELETE so the main file is the
    whole database.
    """
    db = _clean_db(tmp_path)
    conn = sqlite3.connect(db)
    try:
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.commit()
    finally:
        conn.close()
    _forget_last_migration(db)

    before = db.read_bytes()
    report = run_all(db, get_settings())
    assert _flagged(report, "db.migration_drift")
    assert db.read_bytes() == before
    assert not db.with_name(db.name + "-wal").exists()
    assert not db.with_name(db.name + "-shm").exists()


# ---------------------------------------------------------------------------
# db.wal_state
# ---------------------------------------------------------------------------


def _set_journal_delete(db: Path) -> None:
    conn = sqlite3.connect(db)
    try:
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.commit()
    finally:
        conn.close()


def test_wal_state_flags_stale_sidecar(tmp_path: Path, healthy_doctor_env: None) -> None:
    # ponytail: quick_check-failure seeding (a corrupted page) is left to D2's
    # implementation tests; a stale sidecar is the deterministic seedable defect.
    # DELETE-journal DB: a -wal file next to a non-WAL database IS stale.
    db = _clean_db(tmp_path)
    _set_journal_delete(db)
    db.with_name(db.name + "-wal").write_bytes(b"\x00" * 128)
    assert _flagged(run_all(db, get_settings()), "db.wal_state")


def test_wal_state_ignores_sidecars_on_wal_mode_db(
    tmp_path: Path, healthy_doctor_env: None
) -> None:
    """Sidecars are normal for a WAL DB — doctor must not warn about its own.

    Regression for the live-smoke self-trigger: doctor's read-only open leaves
    -wal/-shm behind, so an immediately repeated run warned about itself.
    """
    db = _clean_db(tmp_path)  # DataStore.open leaves the DB in WAL mode
    DataStore.open_readonly(db).close()  # induces real -wal/-shm sidecars
    assert db.with_name(db.name + "-wal").exists()
    report = run_all(db, get_settings())
    assert not _flagged(report, "db.wal_state")
    assert report.overall_status == "ok"


# ---------------------------------------------------------------------------
# env.deprecated_vars
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("var", "successor"),
    [
        ("GFLOW_CLI_PREFER_CLASSIC", "GFLOW_CLI_UI_MODE"),
        ("GFLOW_CLI_FORCE_AGENT_UI", "GFLOW_CLI_UI_MODE"),
        ("GEMINI_API_KEY", None),
    ],
)
def test_deprecated_env_var_flags(
    tmp_path: Path,
    healthy_doctor_env: None,
    monkeypatch: pytest.MonkeyPatch,
    var: str,
    successor: str | None,
) -> None:
    db = _clean_db(tmp_path)
    monkeypatch.setenv(var, "1")
    reset_settings()  # never let a cached Settings hide the env change
    flagged = _flagged(run_all(db, get_settings()), "env.deprecated_vars")
    assert flagged
    text = " ".join(f.summary + " " + f.remediation for f in flagged)
    assert var in text
    if successor is not None:
        assert successor in text


def test_doctor_flags_gflow_cli_headless(
    tmp_path: Path,
    healthy_doctor_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _clean_db(tmp_path)
    monkeypatch.setenv("GFLOW_CLI_HEADLESS", "false")
    reset_settings()
    flagged = _flagged(run_all(db, get_settings()), "env.deprecated_vars")
    assert flagged
    text = " ".join(f.summary + " " + f.remediation for f in flagged)
    assert "GFLOW_CLI_HEADLESS" in text
    assert "GFLOW_CLI_BROWSER_VISIBILITY" in text
    assert "false now means auto" in text


def test_db_path_env_settings_disagreement_flags(
    tmp_path: Path,
    healthy_doctor_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _clean_db(tmp_path)
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db))
    reset_settings()
    settings = get_settings()  # resolved_db_path() == db
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(tmp_path / "somewhere_else.db"))
    assert _flagged(run_all(db, settings), "env.deprecated_vars")


# ---------------------------------------------------------------------------
# env.browsers_missing / auth.files_present
# ---------------------------------------------------------------------------


def test_browsers_missing_flags_when_no_chromium(
    tmp_path: Path,
    healthy_doctor_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("gflow_cli.browser_manager.installed_chromium_version", lambda *_args: None)
    flagged = _flagged(run_all(_clean_db(tmp_path), get_settings()), "env.browsers_missing")
    assert flagged
    assert flagged[0].severity == "warn"


def test_browsers_missing_still_warns_with_a_key_and_a_flow_profile(
    tmp_path: Path,
    healthy_doctor_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GFLOW_CLI_GEMINI_MEDIA_API_KEY", "fake-gemini-key-value")
    reset_settings()
    monkeypatch.setattr("gflow_cli.browser_manager.installed_chromium_version", lambda *_args: None)
    flagged = _flagged(run_all(_clean_db(tmp_path), get_settings()), "env.browsers_missing")
    assert [f.severity for f in flagged] == ["warn"]


def test_auth_files_present_flags_profile_without_cookies(
    tmp_path: Path,
    healthy_doctor_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "gflow_cli.profile_store.list_profiles",
        lambda: [
            ProfileMeta(
                name="default",
                profile_dir=tmp_path / "profile_default",
                cookies_present=False,
                last_used_at=None,
                is_default=True,
            )
        ],
    )
    assert _flagged(run_all(_clean_db(tmp_path), get_settings()), "auth.files_present")


# ---------------------------------------------------------------------------
# Redaction rules (service layer)
# ---------------------------------------------------------------------------


def test_findings_use_uuids_never_display_name_values(
    tmp_path: Path,
    healthy_doctor_env: None,
) -> None:
    db = _new_db(tmp_path)
    with DataStore.open(db) as store:
        asset_id = _insert_asset(store.conn, display_name="TOP-SECRET-CLIENT-NAME")
        _insert_local_file(
            store.conn,
            asset_id=asset_id,
            path=tmp_path / "gone.png",
            sha256="ef" * 32,
        )
    report = run_all(db, get_settings())
    all_text = " ".join(f.summary + " " + f.remediation for f in report.findings)
    assert "TOP-SECRET-CLIENT-NAME" not in all_text
    assert asset_id in {u for f in report.findings for u in f.row_uuids}


def test_catalog_summaries_split_counts_per_profile_when_multiple(
    tmp_path: Path,
    healthy_doctor_env: None,
) -> None:
    """When affected rows span profiles, the three catalog checks append a
    per-profile breakdown (count desc, then name) and display_name_missing's
    remediation names one sync command per affected profile. Single-profile
    DBs keep the shorter summary (covered by the seeded-defect tests)."""
    db = _new_db(tmp_path)
    with DataStore.open(db) as store:
        store.conn.execute(
            "INSERT INTO profiles(name, first_seen_at) VALUES ('work', ?)",
            (_ts(_NOW),),
        )
        # display_name_missing: 2 under default, 1 under work.
        _insert_asset(store.conn, display_name=None)
        _insert_asset(store.conn, display_name=None)
        _insert_asset(store.conn, display_name=None, profile="work")
        # local_file_missing: one vanished file per profile.
        a_def = _insert_asset(store.conn, display_name="named")
        _insert_local_file(
            store.conn, asset_id=a_def, path=tmp_path / "gone1.png", sha256="ab" * 32
        )
        a_work = _insert_asset(store.conn, display_name="named", profile="work")
        _insert_local_file(
            store.conn,
            asset_id=a_work,
            path=tmp_path / "gone2.png",
            sha256="cd" * 32,
            profile="work",
        )
        # sha256_null: one existing-but-unhashed file per profile.
        present = tmp_path / "here.png"
        present.write_bytes(b"png")
        b_def = _insert_asset(store.conn, display_name="named")
        _insert_local_file(store.conn, asset_id=b_def, path=present, sha256=None)
        b_work = _insert_asset(store.conn, display_name="named", profile="work")
        _insert_local_file(store.conn, asset_id=b_work, path=present, sha256=None, profile="work")

    report = run_all(db, get_settings())
    by_check = {f.check: f for f in report.findings}

    name_finding = by_check["catalog.display_name_missing"]
    assert "(default: 2, work: 1)" in name_finding.summary
    assert "gflow data sync --names --profile default" in name_finding.remediation
    assert "gflow data sync --names --profile work" in name_finding.remediation

    assert "(default: 1, work: 1)" in by_check["catalog.local_file_missing"].summary
    assert "(default: 1, work: 1)" in by_check["catalog.sha256_null"].summary


def test_display_name_missing_is_info_under_redacted_privacy(
    tmp_path: Path,
    healthy_doctor_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _new_db(tmp_path)
    with DataStore.open(db) as store:
        _insert_asset(store.conn, display_name=None)
    monkeypatch.setenv("GFLOW_CLI_HISTORY_PROMPTS", "redacted")
    reset_settings()
    report = run_all(db, get_settings())
    findings = [f for f in report.findings if f.check == "catalog.display_name_missing"]
    assert findings
    assert findings[0].severity == "info"
    assert "suppress" in findings[0].remediation.lower()


# ---------------------------------------------------------------------------
# env.browser_proxy (#1036)
# ---------------------------------------------------------------------------


def test_browser_proxy_reported_and_never_flips_status(
    tmp_path: Path,
    healthy_doctor_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GFLOW_CLI_BROWSER_PROXY", "http://127.0.0.1:7897")
    reset_settings()
    report = run_all(_clean_db(tmp_path), get_settings())
    [row] = [f for f in report.findings if f.check == "env.browser_proxy"]
    assert row.severity == "info"
    assert "http://127.0.0.1:7897" in row.summary
    assert report.overall_status == "ok"


def test_browser_proxy_unset_is_a_pass(
    tmp_path: Path,
    healthy_doctor_env: None,
) -> None:
    report = run_all(_clean_db(tmp_path), get_settings())
    [row] = [f for f in report.findings if f.check == "env.browser_proxy"]
    assert row.severity == "pass"
    assert "GFLOW_CLI_BROWSER_PROXY" in row.summary


# ---------------------------------------------------------------------------
# env.unknown_keys (#1726)
# ---------------------------------------------------------------------------


def test_unknown_keys_flag_each_key_and_file_never_the_value(
    tmp_path: Path,
    healthy_doctor_env: None,
) -> None:
    local = Path.cwd() / ".env"
    home = env_paths()[0]
    home.parent.mkdir(parents=True, exist_ok=True)
    local.write_text("GFLOW_CLI_MAX_CREDIT=sk-local-secret\nOTHER=1\n", encoding="utf-8")
    home.write_text("FLOW_CLI_TYPO=sk-home-secret\n", encoding="utf-8")
    report = run_all(_clean_db(tmp_path), get_settings())
    rows = [f for f in report.findings if f.check == "env.unknown_keys"]
    assert [f.severity for f in rows] == ["warn", "warn"]
    for row, key, path in zip(
        rows, ("GFLOW_CLI_MAX_CREDIT", "FLOW_CLI_TYPO"), (local, home), strict=True
    ):
        assert key in row.summary
        assert safe_path_text(path) in row.summary
    # #1735: `gflow config unset` removes an unknown key from the file that holds it.
    assert rows[0].remediation.endswith("gflow config unset GFLOW_CLI_MAX_CREDIT --local")
    assert rows[1].remediation.endswith("gflow config unset FLOW_CLI_TYPO")
    assert "secret" not in repr(report)
    assert report.overall_status == "issues"


def test_unknown_key_with_shell_syntax_is_quoted_in_the_repair_command(
    tmp_path: Path,
    healthy_doctor_env: None,
) -> None:
    # The dotenv reader accepts any non-space key, so a copied command must not run `id`.
    (Path.cwd() / ".env").write_text("GFLOW_CLI_OLD$(id)=x\n", encoding="utf-8")
    report = run_all(_clean_db(tmp_path), get_settings())
    [row] = _flagged(report, "env.unknown_keys")
    assert row.remediation.endswith("gflow config unset 'GFLOW_CLI_OLD$(id)' --local")


def test_unreadable_dotenv_file_is_a_fail_finding(
    tmp_path: Path,
    healthy_doctor_env: None,
) -> None:
    settings = get_settings()  # cached before the file turns unreadable
    (Path.cwd() / ".env").write_bytes(b"\xff\xfe\x00")
    report = run_all(_clean_db(tmp_path), settings)
    [row] = _flagged(report, "env.unknown_keys")
    assert row.severity == "fail"
    assert "ConfigurationError" in row.summary


def test_home_key_in_home_env_is_flagged_as_no_effect_without_echoing_value(
    tmp_path: Path,
    healthy_doctor_env: None,
) -> None:
    """#1746: GFLOW_CLI_HOME in <home>/.env has no effect; doctor flags it (names only)."""
    home = env_paths()[0]
    home.parent.mkdir(parents=True, exist_ok=True)
    home.write_text("GFLOW_CLI_HOME=/secret-relocated-home\n", encoding="utf-8")

    report = run_all(_clean_db(tmp_path), get_settings())

    [row] = _flagged(report, "env.unknown_keys")
    assert row.severity == "warn"
    assert "GFLOW_CLI_HOME" in row.summary
    assert safe_path_text(home) in row.summary
    assert "no effect" in row.summary
    assert "gflow config unset GFLOW_CLI_HOME" in row.remediation
    assert "secret-relocated-home" not in repr(report)
    assert report.overall_status == "issues"


def test_home_key_in_local_env_is_not_flagged(
    tmp_path: Path,
    healthy_doctor_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """./.env legitimately sets GFLOW_CLI_HOME; doctor must not flag it."""
    moved = tmp_path / "moved-home"
    moved.mkdir()
    (Path.cwd() / ".env").write_text(f"GFLOW_CLI_HOME={moved}\n", encoding="utf-8")
    monkeypatch.delenv("GFLOW_CLI_HOME", raising=False)
    reset_settings()

    report = run_all(_clean_db(tmp_path), get_settings())

    assert not _flagged(report, "env.unknown_keys")


# ---------------------------------------------------------------------------
# Absent vs corrupt/unreadable catalog DB
# ---------------------------------------------------------------------------

_DB_REQUIRED_CHECK_IDS = frozenset(
    {
        "catalog.display_name_missing",
        "catalog.local_file_missing",
        "catalog.sha256_null",
        "db.migration_drift",
        "operations.stuck_started",
        "queue.stuck_processing",
    }
)
_ALL_DB_CHECK_IDS = _DB_REQUIRED_CHECK_IDS | {"db.wal_state"}


def test_absent_db_reports_info_and_overall_ok(
    tmp_path: Path,
    healthy_doctor_env: None,
) -> None:
    missing_dir = tmp_path / "missing"
    db = missing_dir / "gflow.db"
    report = run_all(db, get_settings())
    by_check = {f.check: f for f in report.findings}
    assert set(by_check) == set(CHECK_IDS)
    for check_id in _ALL_DB_CHECK_IDS:
        finding = by_check[check_id]
        assert finding.severity == "info", (check_id, finding)
        assert "no catalog database yet" in finding.summary
        assert finding.remediation == ""
        assert finding.row_uuids == ()
    assert report.overall_status == "ok"
    assert not db.exists()
    assert not missing_dir.exists()
    assert not db.with_name(db.name + "-wal").exists()
    assert not db.with_name(db.name + "-shm").exists()


def test_absent_db_still_surfaces_env_and_auth_warnings(
    tmp_path: Path,
    healthy_doctor_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("gflow_cli.profile_store.list_profiles", list)
    report = run_all(tmp_path / "fresh" / "gflow.db", get_settings())
    by_check = {f.check: f for f in report.findings}
    for check_id in _ALL_DB_CHECK_IDS:
        assert by_check[check_id].severity == "info"
    assert by_check["auth.files_present"].severity == "warn"
    assert report.overall_status == "issues"


def test_absent_db_still_flags_orphan_wal_sidecar(
    tmp_path: Path,
    healthy_doctor_env: None,
) -> None:
    db = tmp_path / "gflow.db"
    db.with_name(db.name + "-wal").write_bytes(b"\x00" * 128)
    report = run_all(db, get_settings())
    by_check = {f.check: f for f in report.findings}
    for check_id in _DB_REQUIRED_CHECK_IDS:
        assert by_check[check_id].severity == "info"
    assert by_check["db.wal_state"].severity == "warn"
    assert report.overall_status == "issues"


def test_corrupt_existing_db_still_fails_db_checks(
    tmp_path: Path,
    healthy_doctor_env: None,
) -> None:
    db = tmp_path / "corrupt.db"
    db.write_bytes(b"not a sqlite database")
    report = run_all(db, get_settings())
    by_check = {f.check: f for f in report.findings}
    for check_id in _DB_REQUIRED_CHECK_IDS:
        assert by_check[check_id].severity == "fail", (check_id, by_check[check_id])
        assert "DataStoreError" in by_check[check_id].summary
    assert report.overall_status == "issues"


def test_directory_at_db_path_still_fails_db_checks(
    tmp_path: Path,
    healthy_doctor_env: None,
) -> None:
    db = tmp_path / "dir_as_db.db"
    db.mkdir()
    report = run_all(db, get_settings())
    by_check = {f.check: f for f in report.findings}
    for check_id in _DB_REQUIRED_CHECK_IDS:
        assert by_check[check_id].severity == "fail", (check_id, by_check[check_id])
    assert report.overall_status == "issues"


def test_dangling_symlink_at_db_path_still_fails_db_checks(
    tmp_path: Path,
    healthy_doctor_env: None,
) -> None:
    db = tmp_path / "dangling.db"
    try:
        db.symlink_to(tmp_path / "missing_target.db")
    except OSError:
        pytest.skip("symlinks unavailable")
    report = run_all(db, get_settings())
    by_check = {f.check: f for f in report.findings}
    for check_id in _DB_REQUIRED_CHECK_IDS:
        assert by_check[check_id].severity == "fail", (check_id, by_check[check_id])
    assert report.overall_status == "issues"


def test_browsers_missing_stands_down_when_a_browser_is_configured(
    tmp_path: Path,
    healthy_doctor_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With CHROME_BINARY every launch drives that binary, so "playwright install chromium"
    is advice for a browser the user does not run."""
    monkeypatch.setattr("gflow_cli.browser_manager.installed_chromium_version", lambda: None)
    monkeypatch.setenv("CHROME_BINARY", "/usr/bin/helium-browser")
    monkeypatch.setattr(
        "gflow_cli.browser_manager.configured_browser_binary", lambda: "/usr/bin/helium-browser"
    )
    assert not _flagged(run_all(_clean_db(tmp_path), get_settings()), "env.browsers_missing")


def test_browser_binary_reports_the_configured_path(
    tmp_path: Path,
    healthy_doctor_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "gflow_cli.browser_manager.configured_browser_binary", lambda: "/usr/bin/helium-browser"
    )
    report = run_all(_clean_db(tmp_path), get_settings())
    found = [f for f in report.findings if f.check == "env.browser_binary"]
    assert found and found[0].severity == "info"
    assert "/usr/bin/helium-browser" in found[0].summary


def test_browser_binary_reports_a_value_that_is_not_a_file(
    tmp_path: Path,
    healthy_doctor_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The resolver raises rather than falling back, so the doctor must report that instead of
    crashing or claiming the variable is unset."""

    def _raise() -> str | None:
        msg = "CHROME_BINARY names /nope, which is not a file."
        raise ConfigurationError(msg)

    monkeypatch.setattr("gflow_cli.browser_manager.configured_browser_binary", _raise)
    found = _flagged(run_all(_clean_db(tmp_path), get_settings()), "env.browser_binary")
    assert found and found[0].severity == "warn"
    assert "CHROME_BINARY" in found[0].summary


def test_a_bad_browser_binary_does_not_fail_the_browsers_missing_check(
    tmp_path: Path,
    healthy_doctor_env: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The resolver raises for a value that is not a file. The runner's guard would turn
    that into a `fail` on env.browsers_missing ("check could not run"), which is a lie: the
    check did run, and env.browser_binary is the finding that owns the bad value."""
    monkeypatch.setattr("gflow_cli.browser_manager.installed_chromium_version", lambda: None)

    def _raise() -> str | None:
        msg = "CHROME_BINARY names /nope, which is not an executable file."
        raise ConfigurationError(msg)

    monkeypatch.setattr("gflow_cli.browser_manager.configured_browser_binary", _raise)
    report = run_all(_clean_db(tmp_path), get_settings())
    by_check = {f.check: f.severity for f in report.findings}
    # Nothing of its own to say: installing Chromium cannot repair a bad override, and
    # env.browser_binary is the finding that owns it.
    assert by_check["env.browsers_missing"] == "pass"
    assert by_check["env.browser_binary"] == "warn"
    assert "fail" not in by_check.values()
    hints = [f.remediation for f in report.findings if f.check == "env.browsers_missing"]
    assert all("playwright install chromium" not in h for h in hints)


# ---------------------------------------------------------------------------
# env.gemini_api and the Gemini-only user
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("store", "expected"), [("1", "interaction storage on"), ("0", "interaction storage off")]
)
def test_gemini_finding_reports_key_and_storage_never_the_value(
    tmp_path: Path,
    healthy_doctor_env: None,
    monkeypatch: pytest.MonkeyPatch,
    store: str,
    expected: str,
) -> None:
    monkeypatch.setenv("GFLOW_CLI_GEMINI_MEDIA_API_KEY", "fake-gemini-key-value")
    monkeypatch.setenv("GFLOW_CLI_GEMINI_STORE", store)
    reset_settings()

    report = run_all(_clean_db(tmp_path), get_settings())

    (finding,) = [f for f in report.findings if f.check == "env.gemini_api"]
    assert finding.severity == "info"
    assert "key set" in finding.summary
    assert expected in finding.summary
    assert "fake-gemini-key-value" not in str(report)
    assert report.overall_status == "ok"


def test_gemini_finding_with_no_key_passes(
    tmp_path: Path, healthy_doctor_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_GEMINI_MEDIA_API_KEY", "")
    reset_settings()

    report = run_all(_clean_db(tmp_path), get_settings())

    (finding,) = [f for f in report.findings if f.check == "env.gemini_api"]
    assert finding.severity == "pass"
    assert "no key" in finding.summary
    assert report.overall_status == "ok"


@pytest.mark.parametrize(
    ("key", "severity", "status"),
    [("fake-gemini-key-value", "info", "ok"), ("", "warn", "issues")],
)
def test_no_flow_profile_warns_only_without_a_gemini_key(
    tmp_path: Path,
    healthy_doctor_env: None,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    severity: str,
    status: str,
) -> None:
    monkeypatch.setenv("GFLOW_CLI_GEMINI_MEDIA_API_KEY", key)
    reset_settings()
    monkeypatch.setattr("gflow_cli.profile_store.list_profiles", list)

    def no_profile(_flag: str | None) -> str:
        raise NoProfilesError

    monkeypatch.setattr("gflow_cli.profile_store.resolve_profile", no_profile)
    monkeypatch.setattr("gflow_cli.browser_manager.installed_chromium_version", lambda *_args: None)

    report = run_all(_clean_db(tmp_path), get_settings())

    (finding,) = [f for f in report.findings if f.check == "auth.files_present"]
    assert finding.severity == severity
    # A Gemini image run starts no browser, so Chromium follows the profile check.
    (browsers,) = [f for f in report.findings if f.check == "env.browsers_missing"]
    assert browsers.severity == severity
    assert ("only Flow" in browsers.summary) == bool(key)
    # The exit code follows overall_status: "ok" is 0, "issues" is 33.
    assert report.overall_status == status
    if key:
        bad = [f for f in report.findings if f.severity in ("warn", "fail")]
        assert not any("gflow auth login" in f.remediation for f in bad)
