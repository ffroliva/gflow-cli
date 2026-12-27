"""Local usage-counter store and kill switches (#1164). No network anywhere."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from gflow_cli import telemetry


@pytest.fixture(autouse=True)
def _tele_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """conftest turns telemetry off; these tests exercise it, so undo that."""
    monkeypatch.delenv("GFLOW_CLI_TELEMETRY", raising=False)
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)
    home = tmp_path / "gflow_home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    telemetry.killed.cache_clear()
    # Another test in this worker may have launched an engine (#1326 facts are per process).
    telemetry._PROCESS_FACTS.clear()  # pyright: ignore[reportPrivateUsage]
    yield home
    telemetry.killed.cache_clear()
    telemetry._PROCESS_FACTS.clear()  # pyright: ignore[reportPrivateUsage]


@pytest.fixture
def tmp_home(_tele_env: Path) -> Path:
    return _tele_env


def _rows(home: Path) -> dict[tuple[str, str], int]:
    con = sqlite3.connect(home / "telemetry.db")
    try:
        return {(k, key): n for k, key, n in con.execute("SELECT kind, key, n FROM counters")}
    finally:
        con.close()


def _meta(home: Path) -> dict[str, str]:
    con = sqlite3.connect(home / "telemetry.db")
    try:
        return dict(con.execute("SELECT key, value FROM meta"))
    finally:
        con.close()


def _sql(home: Path, sql: str, args: tuple[object, ...] = ()) -> None:
    con = sqlite3.connect(home / "telemetry.db")
    con.execute(sql, args)
    con.commit()
    con.close()


def test_record_counts_command_flag_exit_duration(tmp_home: Path) -> None:
    for _ in range(2):
        telemetry.record("cli", "video t2v", ["--ref"], "0", 12.0)
    rows = _rows(tmp_home)
    assert rows[("command", "video t2v")] == 2
    assert rows[("flag", "video t2v --ref")] == 2
    assert rows[("exit", "video t2v 0")] == 2
    assert rows[("duration", "video t2v <1m")] == 2
    counters = telemetry.read_counters()
    assert counters
    assert all(c.surface == "cli" and c.week == telemetry.iso_week() for c in counters)


@pytest.mark.parametrize(
    ("seconds", "bucket"), [(9.9, "<10s"), (10, "<1m"), (299, "<5m"), (300, "5m+")]
)
def test_duration_buckets(tmp_home: Path, seconds: float, bucket: str) -> None:
    telemetry.record("cli", "x", [], "0", seconds)
    assert _rows(tmp_home)[("duration", f"x {bucket}")] == 1


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1", "DO_NOT_TRACK"),
        ("true", "DO_NOT_TRACK"),
        ("TRUE", "DO_NOT_TRACK"),
        ("0", None),
        ("false", None),
        ("", None),
    ],
)
def test_do_not_track(value: str, expected: str | None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DO_NOT_TRACK", value)
    assert telemetry.killed() == expected


@pytest.mark.parametrize("value", ["0", "false", "off", "maybe", "OFF"])
def test_gflow_cli_telemetry_turns_off(value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GFLOW_CLI_TELEMETRY", value)
    assert telemetry.killed() == "GFLOW_CLI_TELEMETRY"


@pytest.mark.parametrize("value", ["1", "true", "on", "ON", ""])
def test_gflow_cli_telemetry_on_values(value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GFLOW_CLI_TELEMETRY", value)
    assert telemetry.killed() is None


def test_gflow_cli_telemetry_preferred_when_both(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GFLOW_CLI_TELEMETRY", "0")
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    assert telemetry.killed() == "GFLOW_CLI_TELEMETRY"


def test_a_bad_value_never_fails_a_command(monkeypatch: pytest.MonkeyPatch) -> None:
    from gflow_cli.cli import main

    monkeypatch.setenv("GFLOW_CLI_TELEMETRY", "maybe")
    assert CliRunner().invoke(main, ["--help"]).exit_code == 0


def test_either_dotenv_can_turn_off_and_neither_can_turn_on(
    tmp_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_home / ".env").write_text("DO_NOT_TRACK=1\n")
    assert telemetry.killed() == "DO_NOT_TRACK"
    (tmp_home / ".env").unlink()
    Path(".env").write_text("GFLOW_CLI_TELEMETRY=off\n")
    telemetry.killed.cache_clear()
    assert telemetry.killed() == "GFLOW_CLI_TELEMETRY"
    # an "on" value in a dotenv cannot override an off switch in the environment
    monkeypatch.setenv("GFLOW_CLI_TELEMETRY", "0")
    Path(".env").write_text("GFLOW_CLI_TELEMETRY=1\n")
    telemetry.killed.cache_clear()
    assert telemetry.killed() == "GFLOW_CLI_TELEMETRY"


def test_killed_records_nothing(tmp_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    telemetry.record("cli", "x", [], "0", 1.0)
    assert not (tmp_home / "telemetry.db").exists()


def test_missing_explicit_env_file_fails_closed_for_telemetry(
    tmp_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.config import set_env_file

    (tmp_home / ".env").write_text("GFLOW_CLI_TELEMETRY=0\n", encoding="utf-8")
    monkeypatch.delenv("GFLOW_CLI_TELEMETRY", raising=False)
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)
    set_env_file(tmp_home / "missing.env")
    telemetry.killed.cache_clear()
    try:
        assert telemetry.killed() == "GFLOW_CLI_TELEMETRY"
        telemetry.record("cli", "x", [], "0", 1.0)
        assert not (tmp_home / "telemetry.db").exists()
    finally:
        set_env_file(None)
        telemetry.killed.cache_clear()


def test_opted_out_records_nothing(tmp_home: Path) -> None:
    (tmp_home / "telemetry.off").write_text("")
    assert telemetry.opted_out()
    telemetry.record("cli", "x", [], "0", 1.0)
    assert not (tmp_home / "telemetry.db").exists()
    (tmp_home / "telemetry.off").unlink()  # not cached: a running server notices
    assert not telemetry.opted_out()


@pytest.mark.sharpit(allow_swallowed=True, reason="telemetry never affects a command")
def test_corrupt_db_is_silent(tmp_home: Path) -> None:
    (tmp_home / "telemetry.db").write_bytes(b"not a database" * 100)
    assert telemetry.record("cli", "x", [], "0", 1.0) is None


def test_read_only_home_is_silent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A regular file where the home should be: the db can never be created.
    blocker = tmp_path / "blocker"
    blocker.write_text("x")
    monkeypatch.setenv("GFLOW_CLI_HOME", str(blocker / "home"))
    assert telemetry.record("cli", "x", [], "0", 1.0) is None


_WORKER = (
    "from gflow_cli import telemetry\n"
    "for i in range(50):\n"
    "    telemetry.record('cli', 'video t2v', ['--ref'], '0', 1.0)\n"
)


def _run(code: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )


def test_contention_is_lossy_and_silent(tmp_home: Path) -> None:
    procs = [_run(_WORKER) for _ in range(4)]
    for p in procs:
        out, err = p.communicate(timeout=60)
        assert p.returncode == 0
        assert out == b""
        assert err == b""
    assert 0 < _rows(tmp_home)[("command", "video t2v")] <= 200


def test_forced_lock_is_silent_and_drops_the_record(tmp_home: Path) -> None:
    telemetry.record("cli", "seed", [], "0", 1.0)  # create the db
    holder = sqlite3.connect(tmp_home / "telemetry.db", isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")  # writer lock held for the whole subprocess run
    try:
        code = (
            "import sys\nfrom gflow_cli import telemetry\n"
            "r = telemetry.record('cli', 'locked', [], '0', 1.0)\n"
            "sys.exit(0 if r is None else 3)\n"
        )
        out, err = _run(code).communicate(timeout=60)
    finally:
        holder.rollback()
        holder.close()
    assert out == b""
    assert b"database is locked" not in err
    assert ("command", "locked") not in _rows(tmp_home)


def test_forced_lock_exit_zero_and_stdout_empty_even_with_unconfigured_structlog(
    tmp_home: Path,
) -> None:
    telemetry.record("cli", "seed", [], "0", 1.0)
    holder = sqlite3.connect(tmp_home / "telemetry.db", isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    try:
        proc = _run("from gflow_cli import telemetry; telemetry.record('cli','x',[],'0',1.0)")
        out, err = proc.communicate(timeout=60)
    finally:
        holder.rollback()
        holder.close()
    assert proc.returncode == 0
    assert out == b""
    assert b"database is locked" not in err


def test_non_utf8_dotenv_never_raises(tmp_home: Path) -> None:
    Path(".env").write_bytes(b"X=\xff\n")
    telemetry.killed.cache_clear()
    assert telemetry.killed() is None
    assert telemetry.opted_out() in (True, False)  # must not raise
    assert telemetry.record("cli", "x", [], "0", 1.0) is None


def test_opted_out_fails_closed_when_home_cannot_resolve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom() -> Path:
        raise RuntimeError("no home")

    monkeypatch.setattr(telemetry, "_resolve_home", boom)
    assert telemetry.opted_out() is True


def test_rows_older_than_53_weeks_are_pruned(tmp_home: Path) -> None:
    telemetry.record("cli", "x", [], "0", 1.0)
    old = telemetry.iso_week(datetime.now(UTC) - timedelta(weeks=60))
    _sql(tmp_home, "INSERT INTO counters VALUES (?, 'cli', 'command', 'old', 1)", (old,))
    telemetry.record("cli", "x", [], "0", 1.0)
    assert ("command", "old") not in _rows(tmp_home)
    assert _rows(tmp_home)[("command", "x")] == 2


def test_first_seen_is_set_once(tmp_home: Path) -> None:
    telemetry.record("cli", "x", [], "0", 1.0)
    assert _meta(tmp_home)["first_seen"] != "2020-01-01"
    _sql(tmp_home, "UPDATE meta SET value='2020-01-01' WHERE key='first_seen'")
    telemetry.record("cli", "x", [], "0", 1.0)
    assert _meta(tmp_home)["first_seen"] == "2020-01-01"


def test_transition_within_30_minutes_counts_a_pair(tmp_home: Path) -> None:
    telemetry.record("cli", "image t2i", [], "0", 1.0)
    telemetry.record("cli", "video i2v", [], "0", 1.0)
    assert _rows(tmp_home)[("transition", "image t2i -> video i2v")] == 1


def test_mcp_transition_within_30_minutes_counts_a_pair(tmp_home: Path) -> None:
    telemetry.record("mcp", "gflow_a", [], "0", 1.0)
    telemetry.record("mcp", "gflow_b", [], "0", 1.0)
    assert _rows(tmp_home)[("transition", "gflow_a -> gflow_b")] == 1


def test_transition_between_surfaces_counts_nothing(tmp_home: Path) -> None:
    telemetry.record("mcp", "gflow_x", [], "0", 1.0)
    telemetry.record("cli", "mcp run", [], "0", 1.0)
    assert not [key for key in _rows(tmp_home) if key[0] == "transition"]


def test_transition_after_30_minutes_counts_nothing(tmp_home: Path) -> None:
    telemetry.record("cli", "image t2i", [], "0", 1.0)
    stale = (datetime.now(UTC) - timedelta(minutes=31)).timestamp()
    _sql(tmp_home, "UPDATE meta SET value=? WHERE key='prev_time'", (str(stale),))
    telemetry.record("cli", "video i2v", [], "0", 1.0)
    assert not [k for k in _rows(tmp_home) if k[0] == "transition"]


def test_no_connection_outlives_record(tmp_home: Path) -> None:
    telemetry.record("cli", "x", [], "0", 1.0)
    # An open connection would hold the file on Windows; deletion proves none is left.
    for f in tmp_home.glob("telemetry.db*"):
        f.unlink()


# --- #1326: browser engine and served Flow host ------------------------------------------


def _report() -> dict[str, object]:
    return telemetry.build_report(telemetry.iso_week())


def test_a_browser_run_counts_its_engine_and_host_once(tmp_home: Path) -> None:
    telemetry.note_engine("patchright")
    telemetry.note_host("migrated")
    telemetry.note_host("migrated")  # routing reads the URL again on a retry
    telemetry.record("cli", "image t2i", [], "0", 3.0)
    report = _report()
    assert report["engines"] == {"patchright": 1}
    assert report["hosts"] == {"flow": 1}


def test_a_command_that_launched_no_browser_counts_neither(tmp_home: Path) -> None:
    telemetry.record("cli", "docs", [], "0", 0.1)
    report = _report()
    assert "engines" not in report and "hosts" not in report


def test_a_launch_that_never_reached_flow_counts_host_unknown(tmp_home: Path) -> None:
    telemetry.note_engine("playwright")
    telemetry.note_host(None)  # about:blank, or an unparseable URL
    telemetry.record("cli", "video t2v", [], "23", 5.0)
    assert _report()["hosts"] == {"unknown": 1}


def test_an_engine_outside_the_enum_is_other_and_facts_reset_per_command(tmp_home: Path) -> None:
    telemetry.note_engine("chromium-nightly")
    telemetry.note_host("labs")
    telemetry.record("cli", "image t2i", [], "0", 3.0)
    telemetry.record("cli", "docs", [], "0", 0.1)  # the next command launched nothing
    report = _report()
    assert report["engines"] == {"other": 1}
    assert report["hosts"] == {"labs": 1}


def test_a_transport_run_counts_its_transport_once(tmp_home: Path) -> None:
    telemetry.note_transport("direct")
    telemetry.record("cli", "image t2i", [], "0", 3.0)
    report = _report()
    assert report["transports"] == {"direct": 1}


def test_a_transport_ui_counts_ui(tmp_home: Path) -> None:
    telemetry.note_transport("ui")
    telemetry.record("cli", "image t2i", [], "0", 3.0)
    report = _report()
    assert report["transports"] == {"ui": 1}


def test_api_transport_is_a_known_run_fact(tmp_home: Path) -> None:
    telemetry.note_transport("api")
    telemetry.record("cli", "image t2i", [], "0", 3.0)
    assert _report()["transports"] == {"api": 1}


def test_a_transport_outside_the_enum_is_other(tmp_home: Path) -> None:
    telemetry.note_transport("custom-grpc")
    telemetry.record("cli", "image t2i", [], "0", 3.0)
    report = _report()
    assert report["transports"] == {"other": 1}


def test_an_unlisted_transport_counts_other(tmp_home: Path) -> None:
    telemetry.note_transport("direct_http")  # a raw transport name never reaches the totals
    telemetry.record("cli", "image t2i", [], "0", 3.0)
    report = _report()
    assert report["transports"] == {"other": 1}


def test_the_worker_flushes_a_queued_job_s_facts(tmp_home: Path) -> None:
    telemetry.note_engine("playwright")
    telemetry.note_host("migrated")
    telemetry.flush_run_facts("mcp")
    telemetry.flush_run_facts("mcp")  # nothing noted since: no second count
    assert _report()["engines"] == {"playwright": 1}


def test_telemetry_off_records_no_run_facts(
    tmp_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_TELEMETRY", "0")
    telemetry.killed.cache_clear()
    telemetry.note_engine("playwright")
    telemetry.flush_run_facts("mcp")
    monkeypatch.delenv("GFLOW_CLI_TELEMETRY")
    telemetry.killed.cache_clear()
    assert "engines" not in _report()


def test_a_browser_launch_and_its_route_note_the_facts(tmp_home: Path) -> None:
    from gflow_cli.api._engine import log_engine_selected
    from gflow_cli.api.transports._common import migrated_route

    log_engine_selected("playwright")
    migrated_route("https://flow.google.com/project/p1", "auto", prefer_migrated=True)
    migrated_route(None, "auto")  # the url-less pre-check classifies nothing
    telemetry.record("cli", "video t2v", [], "0", 60.0)
    report = _report()
    assert report["engines"] == {"playwright": 1}
    assert report["hosts"] == {"flow": 1}


async def test_the_worker_counts_a_job_s_facts_even_when_it_fails(tmp_home: Path) -> None:
    from types import SimpleNamespace

    from gflow_cli.worker.daemon import FlowWorker

    async def _boom(_task: object) -> None:
        telemetry.note_engine("patchright")
        telemetry.note_transport("api")
        raise RuntimeError("job failed after launch")

    with pytest.raises(RuntimeError):
        await FlowWorker.run_task(SimpleNamespace(process_task=_boom), SimpleNamespace(payload={}))  # type: ignore[arg-type]
    assert _report()["engines"] == {"patchright": 1}
    assert _report()["transports"] == {"api": 1}


async def test_concurrent_runs_keep_their_own_facts(tmp_home: Path) -> None:
    """Review: a long-lived MCP server runs jobs and tool calls at once; one run's facts
    must neither overwrite nor be taken by another's."""
    import asyncio

    async def job(engine: str, host: str, gate: asyncio.Event) -> None:
        run = telemetry.begin_run()
        try:
            telemetry.note_engine(engine)
            await gate.wait()  # both runs have noted before either counts
            telemetry.note_host(host)
            telemetry.flush_run_facts("mcp")
        finally:
            telemetry.end_run(run)

    gate = asyncio.Event()
    tasks = [
        asyncio.create_task(job("playwright", "migrated", gate)),
        asyncio.create_task(job("patchright", "labs", gate)),
    ]
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(*tasks)
    report = _report()
    assert report["engines"] == {"playwright": 1, "patchright": 1}
    assert report["hosts"] == {"flow": 1, "labs": 1}


def test_a_host_noted_without_a_launch_does_not_carry_into_a_later_run(tmp_home: Path) -> None:
    telemetry.note_host("labs")  # routed, but no browser launch was noted
    telemetry.record("cli", "credits", [], "0", 1.0)
    telemetry.note_engine("playwright")  # a later run that never routed
    telemetry.record("cli", "video t2v", [], "23", 5.0)
    assert _report()["hosts"] == {"unknown": 1}


def test_a_run_made_while_telemetry_was_off_is_not_counted_later(
    tmp_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_TELEMETRY", "0")
    telemetry.killed.cache_clear()
    telemetry.note_engine("patchright")
    telemetry.record("cli", "image t2i", [], "0", 3.0)  # off: dropped, facts consumed
    monkeypatch.delenv("GFLOW_CLI_TELEMETRY")
    telemetry.killed.cache_clear()
    telemetry.record("cli", "docs", [], "0", 0.1)
    assert "engines" not in _report()


def test_build_report_monetization_buckets_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(tmp_path / "missing.db"))
    report = telemetry.build_report("2026-W48")
    assert report["gen_bucket"] == "0"
    assert report["active_days"] == "0"
    assert report["surface"] == "none"
    assert report["media_mix"] == "none"


def test_build_report_ignores_unreadable_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    db_path = tmp_path / "broken.db"
    db_path.write_text("not a sqlite database", encoding="utf-8")
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))

    report = telemetry.build_report("2026-W48")

    assert report["models"] == {}
    assert report["modes"] == {}
    assert report["outcomes"] == {}
    assert report["gen_bucket"] == "0"
    assert "transport_models" not in report
    assert "transport_outcomes" not in report


def _seed_ops(db_path: Path, ops: list[tuple[str, str, str, str]]) -> None:
    """Seed (mode, model, status, started_at) rows into the catalog operations table."""
    from gflow_cli.data.models import OperationKind, OperationRecord, OperationStatus, ProjectRecord
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.data.store import DataStore

    with DataStore.open(db_path) as store:
        repo = DataRepository(store)
        repo.upsert_profile(name="alice", profile_dir=Path("/home/alice"))
        repo.upsert_project(
            ProjectRecord(
                id="proj-1",
                profile_name="alice",
                flow_project_id="flow-proj-1",
                title="test",
                source="cli",
                created_at="2026-11-23T00:00:00Z",
            )
        )
        for idx, (mode, model, status, started_at) in enumerate(ops):
            repo.insert_operation(
                OperationRecord(
                    id=f"op-{idx}",
                    profile_name="alice",
                    flow_project_id="flow-proj-1",
                    command="video" if mode in {"t2v", "i2v", "r2v", "extend"} else "image",
                    mode=OperationKind(mode),
                    status=OperationStatus(status),
                    flow_operation_id=None,
                    flow_batch_id=None,
                    prompt="p",
                    prompt_hash=None,
                    prompt_redacted=False,
                    model=model,
                    aspect_ratio="16:9",
                    error_type=None,
                    error_detail=None,
                    started_at=started_at,
                    completed_at=started_at,
                )
            )


def test_api_catalog_counts_are_added_only_when_gemini_rows_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.services.image_ports import GEMINI_PROFILE

    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    db_path = tmp_path / "catalog.db"
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    report_without_api = telemetry.build_report("2026-W48")
    assert "transport_models" not in report_without_api
    assert "transport_outcomes" not in report_without_api

    _seed_ops(db_path, [("t2i", "unknown-image-model", "succeeded", "2026-11-25T12:00:00Z")])
    with sqlite3.connect(db_path) as con:
        con.execute(
            "UPDATE operations SET profile_name=?, status='unrecognized'", (GEMINI_PROFILE,)
        )
    report = telemetry.build_report("2026-W48")

    assert report["models"] == {"other": 1}
    assert report["modes"] == {"t2i": 1}
    assert report["outcomes"] == {"other": 1}
    assert report["transport_models"] == {"api": {"other": 1}}
    assert report["transport_outcomes"] == {"api": {"other": 1}}


def test_flow_only_catalog_keeps_legacy_report_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    empty_db = tmp_path / "empty.db"
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(empty_db))
    without_catalog = telemetry.build_report("2026-W48")

    flow_db = tmp_path / "flow.db"
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(flow_db))
    _seed_ops(flow_db, [("t2i", "imagen_4", "succeeded", "2026-11-25T12:00:00Z")])
    report = telemetry.build_report("2026-W48")

    assert "transport_models" not in report
    assert "transport_outcomes" not in report
    catalog_fields = {
        "models",
        "modes",
        "aspects",
        "outcomes",
        "gen_bucket",
        "active_days",
        "media_mix",
    }
    assert {key: value for key, value in report.items() if key not in catalog_fields} == {
        key: value for key, value in without_catalog.items() if key not in catalog_fields
    }


def test_build_report_excludes_failed_and_started_from_monetization_buckets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    db_path = tmp_path / "catalog.db"
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    ops = [
        ("t2v", "veo_3", "failed" if idx % 2 == 0 else "started", f"{day}T12:00:00Z")
        for day in ("2026-11-23", "2026-11-24", "2026-11-25")
        for idx in range(10)
    ]
    _seed_ops(db_path, ops)

    report = telemetry.build_report("2026-W48")
    assert report["gen_bucket"] == "0"
    assert report["active_days"] == "0"
    assert report["media_mix"] == "none"
    assert report["outcomes"] == {"failed": 15, "started": 15}


@pytest.mark.parametrize(
    ("count", "expected_bucket"),
    [
        (0, "0"),
        (1, "1-10"),
        (10, "1-10"),
        (11, "11-50"),
        (50, "11-50"),
        (51, "51-250"),
        (250, "51-250"),
        (251, "251+"),
    ],
)
def test_gen_bucket_boundaries(count: int, expected_bucket: str) -> None:
    assert telemetry._gen_bucket(count) == expected_bucket  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    ("days", "expected"),
    [(0, "0"), (1, "1"), (2, "2-3"), (3, "2-3"), (4, "4-5"), (5, "4-5"), (6, "6-7"), (7, "6-7")],
)
def test_active_days_bucket(days: int, expected: str) -> None:
    assert telemetry._active_days_bucket(days) == expected  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    ("commands", "expected"),
    [
        ({"cli": {}, "mcp": {}}, "none"),
        ({"cli": {"image t2i": 1}, "mcp": {}}, "cli"),
        ({"cli": {}, "mcp": {"gflow_generate_image": 1}}, "mcp"),
        ({"cli": {"image t2i": 1}, "mcp": {"gflow_generate_image": 1}}, "both"),
    ],
)
def test_surface_summary(commands: dict[str, dict[str, int]], expected: str) -> None:
    assert telemetry._surface_summary(commands) == expected  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    ("modes", "expected"),
    [
        ({}, "none"),
        ({"t2i": 2}, "image_only"),
        ({"i2i": 1, "edit": 1}, "image_only"),
        ({"t2v": 1}, "video_only"),
        ({"i2v": 1, "r2v": 1, "extend": 1}, "video_only"),
        ({"t2i": 1, "t2v": 1}, "both"),
        ({"upload_image": 3, "character": 1, "scene_create": 2}, "none"),
    ],
)
def test_monetization_buckets_media_mix_helper(modes: dict[str, int], expected: str) -> None:
    assert telemetry._media_mix(modes) == expected  # pyright: ignore[reportPrivateUsage]


def test_build_report_monetization_buckets_non_generation_ops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    db_path = tmp_path / "catalog.db"
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    _seed_ops(
        db_path,
        [
            ("upload_image", "veo_3", "succeeded", "2026-11-24T12:00:00Z"),
            ("character", "veo_3", "succeeded", "2026-11-24T12:00:00Z"),
            ("scene_create", "veo_3", "succeeded", "2026-11-24T12:00:00Z"),
        ],
    )

    report = telemetry.build_report("2026-W48")
    assert report["gen_bucket"] == "0"
    assert report["active_days"] == "0"
    assert report["media_mix"] == "none"


def test_build_report_monetization_buckets_utc_normalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    db_path = tmp_path / "catalog.db"
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    monkeypatch.setenv("TZ", "America/New_York")
    _seed_ops(
        db_path,
        [
            # Naive timestamp on Monday of 2026-W48 -> treated as UTC (2026-11-23)
            ("t2i", "imagen_4", "succeeded", "2026-11-23T00:30:00"),
            # Offset 2026-11-22T23:30:00-02:00 == 2026-11-23T01:30:00Z (2026-W48, same UTC day)
            ("t2v", "veo_3", "succeeded", "2026-11-22T23:30:00-02:00"),
            # Offset 2026-11-29T23:30:00-02:00 == 2026-11-30T01:30:00Z (2026-W49, excluded)
            ("t2v", "veo_3", "succeeded", "2026-11-29T23:30:00-02:00"),
        ],
    )

    report = telemetry.build_report("2026-W48")
    assert report["gen_bucket"] == "1-10"
    assert report["active_days"] == "1"
    assert report["media_mix"] == "both"
    assert report["outcomes"] == {"succeeded": 2}


def test_build_report_skips_bad_and_non_string_started_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert telemetry._parse_utc_started_at(9999) is None  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    db_path = tmp_path / "catalog.db"
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db_path))
    _seed_ops(db_path, [("t2i", "imagen_4", "succeeded", "2026-11-24T12:00:00Z")])

    from gflow_cli.data.store import DataStore

    with DataStore.open(db_path) as store:
        # BLOB sorts after TEXT in SQLite, so it passes `started_at >= ...` and yields bytes
        cols = "(id, profile_name, flow_project_id, command, mode, status, model, started_at)"
        store.conn.execute(
            f"INSERT INTO operations {cols} VALUES "
            "('bad-blob', 'alice', 'flow-proj-1', 'image', 't2i', 'succeeded', "
            "'imagen_4', X'deadbeef')"
        )
        store.conn.execute(
            f"INSERT INTO operations {cols} VALUES "
            "('bad-str', 'alice', 'flow-proj-1', 'image', 't2i', 'succeeded', "
            "'imagen_4', 'not-a-date')"
        )
        store.conn.commit()

    report = telemetry.build_report("2026-W48")
    assert report["gen_bucket"] == "1-10"
    assert report["active_days"] == "1"
    assert report["media_mix"] == "image_only"
    assert report["outcomes"] == {"succeeded": 1}
