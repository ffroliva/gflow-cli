"""Red spec for the `gflow data sync` CLI surface (#543, Task S1 -> S5).

Contract pinned here:

- ``sync`` lives under the ``data`` group; bare ``gflow data sync`` (no
  ``--names`` scope) is a Click usage error (exit 2). Sync WRITES BY DEFAULT
  (locked decision) — ``--dry-run`` is the opt-in preview, there is no
  ``--apply``.
- flags: ``--names``, ``--project`` (repeatable), ``--limit``, ``--since``,
  ``--all``, ``--max-projects`` (default 50), ``--dry-run``, ``--json``,
  ``--profile``.
- the command binds ``run_sync`` in its own module namespace — tests
  monkeypatch ``gflow_cli.cli_data.run_sync`` (same pattern as
  ``cli_doctor.run_all`` in test_cli_doctor.py).
- ``history_prompts=redacted`` -> exit 11 with remediation naming
  ``GFLOW_CLI_HISTORY_PROMPTS``.
- ``SyncPartialError`` -> exit 34, retryable.
- progress/summary: a summary line reaches the output — formatting is NOT
  pinned beyond the counts appearing.

Red reason (by design, STRICT TDD): ``SyncPartialError`` does not exist in
``gflow_cli.errors`` yet — the module-top import fails, so this whole file is
red at collection until the errors change lands (S5).
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner

from gflow_cli import cli_data
from gflow_cli.cli import main
from gflow_cli.config import reset_settings
from gflow_cli.data.store import DataStore
from gflow_cli.errors import EXIT_CODE_MAP, SyncPartialError, is_retryable
from tests.fixtures.listing_payload import listing_payload, named_pair


def _summary(**overrides: Any) -> SimpleNamespace:
    fields: dict[str, Any] = {
        "projects_visited": 7,
        "names_written": 42,
        "ghosts_marked": 1,
        "ghosts_cleared": 2,
        "rows_still_nameless": 3,
        "failures": (),
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


class _RunSyncSpy:
    def __init__(self, result: Any = None, raises: Exception | None = None) -> None:
        self.result = result if result is not None else _summary()
        self.raises = raises
        self.calls: list[dict[str, Any]] = []

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.raises is not None:
            raise self.raises
        return self.result


def _install(monkeypatch: pytest.MonkeyPatch, spy: _RunSyncSpy) -> None:
    monkeypatch.setattr(cli_data, "run_sync", spy)


def test_bare_data_sync_is_usage_error_exit_2() -> None:
    result = CliRunner().invoke(main, ["data", "sync"])
    assert result.exit_code == 2, result.output


def test_sync_names_runs_writes_by_default_and_prints_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spy = _RunSyncSpy()
    _install(monkeypatch, spy)
    result = CliRunner().invoke(main, ["data", "sync", "--names"])
    assert result.exit_code == 0, result.output
    assert len(spy.calls) == 1
    assert spy.calls[0]["dry_run"] is False  # write by default — no --apply
    assert spy.calls[0]["max_projects"] == 50
    # A summary line reaches the output (counts only — format not pinned).
    assert "42" in result.output
    # ghosts_cleared is surfaced too (count appears; wording not pinned).
    assert "cleared" in result.output


def test_sync_dry_run_flag_passes_dry_run_true(monkeypatch: pytest.MonkeyPatch) -> None:
    spy = _RunSyncSpy()
    _install(monkeypatch, spy)
    result = CliRunner().invoke(main, ["data", "sync", "--names", "--dry-run"])
    assert result.exit_code == 0, result.output
    assert spy.calls[0]["dry_run"] is True


def test_sync_max_projects_flag_overrides_default(monkeypatch: pytest.MonkeyPatch) -> None:
    spy = _RunSyncSpy()
    _install(monkeypatch, spy)
    result = CliRunner().invoke(main, ["data", "sync", "--names", "--max-projects", "5"])
    assert result.exit_code == 0, result.output
    assert spy.calls[0]["max_projects"] == 5


def test_sync_accepts_scoping_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    """Flag inventory: --profile / --project (repeatable) / --limit / --since
    and --all must all be accepted (pass-through semantics are pinned at the
    repository layer, not here)."""
    spy = _RunSyncSpy()
    _install(monkeypatch, spy)
    runner = CliRunner()
    result = runner.invoke(
        main,
        [
            "data",
            "sync",
            "--names",
            "--profile",
            "default",
            "--project",
            "11111111-1111-4111-8111-111111111111",
            "--project",
            "22222222-2222-4222-8222-222222222222",
            "--limit",
            "3",
            "--since",
            "2026-08-01",
        ],
    )
    assert result.exit_code == 0, result.output
    scoped = spy.calls[0]
    assert scoped["profile_name"] == "default"
    assert scoped["project_ids"] == (
        "11111111-1111-4111-8111-111111111111",
        "22222222-2222-4222-8222-222222222222",
    )
    assert scoped["limit"] == 3
    # --since crosses the Click boundary as a real datetime (S5 bridge pin) —
    # the repo layer takes datetime, never a raw string.
    assert scoped["since"] == datetime(2026, 8, 1)
    result = runner.invoke(main, ["data", "sync", "--names", "--all"])
    assert result.exit_code == 0, result.output
    assert len(spy.calls) == 2
    # --all is the explicit spelling of the default scope: no narrowing.
    full = spy.calls[1]
    assert full["project_ids"] is None
    assert full["limit"] is None
    assert full["since"] is None


def test_sync_json_outputs_parseable_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    spy = _RunSyncSpy()
    _install(monkeypatch, spy)
    result = CliRunner().invoke(main, ["data", "sync", "--names", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["projects_visited"] == 7
    assert payload["names_written"] == 42
    assert payload["ghosts_cleared"] == 2


def test_sync_redacted_exits_11_naming_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    """Privacy gate end-to-end: no mocking — the refusal must fire from the
    real settings BEFORE any transport/client work, mapping to exit 11 (the
    ConfigurationError code) with remediation naming the env var."""
    monkeypatch.setenv("GFLOW_CLI_HISTORY_PROMPTS", "redacted")
    reset_settings()
    result = CliRunner().invoke(main, ["data", "sync", "--names"])
    assert result.exit_code == 11, result.output
    assert "GFLOW_CLI_HISTORY_PROMPTS" in result.output


def test_sync_partial_error_maps_to_exit_34(monkeypatch: pytest.MonkeyPatch) -> None:
    spy = _RunSyncSpy(raises=SyncPartialError("2 of 3 projects failed"))
    _install(monkeypatch, spy)
    result = CliRunner().invoke(main, ["data", "sync", "--names"])
    assert result.exit_code == 34, result.output


def test_sync_real_bridge_opens_store_in_worker_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression for the live-caught ``sqlite3.ProgrammingError`` (#543).

    ``run_sync`` executes in a worker thread (``asyncio.to_thread``) while the
    sqlite connection defaults to ``check_same_thread=True`` — so the store
    MUST be opened inside that worker thread. This test exercises the REAL
    ``run_sync`` + REAL store through the real bridge (no monkeypatched
    ``run_sync``); only the remote listing fetch is canned, so no browser
    launches. On the broken code (store opened on the main thread) it fails
    with exit 1 / ProgrammingError instead of exit 0.
    """
    media_id, media, workflow = named_pair("Restored name")
    project_id = str(uuid.uuid4())
    payload = listing_payload(media=[media], workflows=[workflow])
    monkeypatch.setattr(
        cli_data._ThreadSafeListingClient,
        "fetch_project_listing",
        lambda self, pid: payload,
    )

    # Seed one nameless asset row in the isolated per-test DB (autouse
    # ``_isolate_settings`` already points GFLOW_CLI_DB_PATH at tmp).
    db = Path(os.environ["GFLOW_CLI_DB_PATH"])
    now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    with DataStore.open(db) as store:
        store.conn.execute(
            "INSERT INTO profiles(name, first_seen_at) VALUES (?, ?)", ("default", now)
        )
        store.conn.execute(
            "INSERT INTO assets(id, profile_name, flow_project_id, flow_media_id,"
            " kind, status, created_at, metadata_json)"
            " VALUES (?, 'default', ?, ?, 'image', 'ready', ?, NULL)",
            (str(uuid.uuid4()), project_id, media_id, now),
        )

    result = CliRunner().invoke(
        main, ["data", "sync", "--names", "--project", project_id, "--profile", "default"]
    )
    assert result.exit_code == 0, result.output

    with DataStore.open(db) as store:
        row = store.conn.execute(
            "SELECT metadata_json FROM assets WHERE flow_media_id = ?", (media_id,)
        ).fetchone()
    meta = json.loads(row["metadata_json"])
    assert meta["display_name"] == "Restored name"
    assert meta["sync"]["source"] == "sync"
    assert meta["sync"]["named_at"]


def test_sync_partial_error_exit_code_and_retryability_pinned() -> None:
    assert EXIT_CODE_MAP[SyncPartialError] == 34
    assert is_retryable(SyncPartialError("partial"))


@pytest.mark.parametrize(
    ("level", "fmt", "narrated"),
    [
        ("WARNING", "text", False),  # #1041 default: INFO events hidden, so echo progress
        ("INFO", "text", True),
        ("DEBUG", "text", True),
        ("INFO", "json", False),
    ],
)
def test_sync_progress_echo_follows_the_log_level(
    monkeypatch: pytest.MonkeyPatch, level: str, fmt: str, narrated: bool
) -> None:
    monkeypatch.setenv("GFLOW_CLI_LOG_LEVEL", level)
    monkeypatch.setenv("GFLOW_CLI_LOG_FORMAT", fmt)
    reset_settings()
    assert cli_data._logs_narrate_progress() is narrated  # pyright: ignore[reportPrivateUsage]


# --- #1799: on flow.google.com, --names syncs project titles from Flow's listing ----------


class _TitleSyncSpy:
    def __init__(self, result: Any = None, raises: Exception | None = None) -> None:
        from gflow_cli.services.project_title_sync import TitleSyncSummary

        self.result = result or TitleSyncSummary(
            projects_listed=2198, pages=22, titles_written=3, truncated=False
        )
        self.raises = raises
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append({"args": args, **kwargs})
        if self.raises is not None:
            raise self.raises
        return self.result


def _served(host: str, profile: str = "default") -> Path:
    from gflow_cli import profile_store

    pdir = profile_store.profile_dir(profile)
    pdir.mkdir(parents=True, exist_ok=True)
    profile_store.write_observed_host(pdir, host)
    return pdir


def _install_titles(monkeypatch: pytest.MonkeyPatch, spy: _TitleSyncSpy) -> _RunSyncSpy:
    labs = _RunSyncSpy()
    monkeypatch.setattr(cli_data, "run_sync", labs)
    monkeypatch.setattr(cli_data, "sync_titles_from_flow", spy)
    return labs


def test_served_flow_google_com_syncs_titles_then_media_names_from_zzl0ze(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.services.catalog_sync import parse_project_contents

    pdir = _served("flow.google.com")
    spy = _TitleSyncSpy()
    media = _install_titles(monkeypatch, spy)

    result = CliRunner().invoke(
        main, ["data", "sync", "--names", "--profile", "default", "--project", "p1", "--dry-run"]
    )

    assert result.exit_code == 0, result.output
    assert len(media.calls) == 1  # #1815: captions and presence from the project's Zzl0ze
    assert media.calls[0]["parse_listing"] is parse_project_contents
    assert media.calls[0]["project_ids"] == ("p1",)
    assert media.calls[0]["dry_run"] is True
    assert "42 name(s) written" in result.output
    assert len(spy.calls) == 1
    call = spy.calls[0]
    assert call["args"][0] == pdir
    assert call["args"][2] == "default"
    assert call["project_ids"] == ("p1",)
    assert call["dry_run"] is True
    assert "3 title(s) written" in result.output
    assert "2198 project(s) listed" in result.output


def test_flow_host_setting_routes_to_titles_without_an_observation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli import profile_store

    profile_store.profile_dir("default").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "flow.google.com")
    reset_settings()
    spy = _TitleSyncSpy()
    labs = _install_titles(monkeypatch, spy)

    result = CliRunner().invoke(main, ["data", "sync", "--names", "--profile", "default"])

    assert result.exit_code == 0, result.output
    assert len(spy.calls) == 1
    assert "parse_listing" in labs.calls[0]


def test_labs_host_setting_keeps_the_media_name_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    _served("flow.google.com")
    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "labs.google")
    reset_settings()
    spy = _TitleSyncSpy()
    labs = _install_titles(monkeypatch, spy)

    result = CliRunner().invoke(main, ["data", "sync", "--names", "--profile", "default"])

    assert result.exit_code == 0, result.output
    assert spy.calls == []
    assert len(labs.calls) == 1
    assert "parse_listing" not in labs.calls[0]


def test_title_sync_json_reports_counts_and_a_truncation_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.services.project_title_sync import TitleSyncSummary

    _served("flow.google.com")
    spy = _TitleSyncSpy(TitleSyncSummary(5000, 50, 7, truncated=True))
    _install_titles(monkeypatch, spy)

    result = CliRunner().invoke(main, ["data", "sync", "--names", "--profile", "default", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["mode"] == "titles_and_media"
    assert payload["route"] == "project_titles_wire"
    assert (payload["projects_listed"], payload["pages"], payload["titles_written"]) == (
        5000,
        50,
        7,
    )
    assert payload["truncated"] is True
    assert len(payload["warnings"]) == 1
    assert "50" in payload["warnings"][0]


def test_served_host_sync_reports_titles_and_media_counts_without_a_not_synced_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1815: captions and presence are synced on flow.google.com now; the notice is gone."""
    _served("flow.google.com")
    _install_titles(monkeypatch, _TitleSyncSpy())

    as_json = CliRunner().invoke(
        main, ["data", "sync", "--names", "--profile", "default", "--json"]
    )
    as_text = CliRunner().invoke(main, ["data", "sync", "--names", "--profile", "default"])

    assert as_json.exit_code == 0, as_json.output
    payload = json.loads(as_json.output)
    assert payload["warnings"] == []
    assert payload["mode"] == "titles_and_media"
    assert (payload["route"], payload["media_route"]) == (
        "project_titles_wire",
        "project_contents_wire",
    )
    assert (payload["titles_written"], payload["names_written"], payload["ghosts_marked"]) == (
        3,
        42,
        1,
    )
    assert as_text.exit_code == 0, as_text.output
    assert "not synced" not in as_text.output
    assert "3 title(s) written" in as_text.stdout
    assert "42 name(s) written" in as_text.stdout


def test_served_host_media_sync_reads_each_project_through_the_wire(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real run_sync and store, through the real wire bridge; only the read is canned."""
    from gflow_cli.services import project_title_sync

    _served("flow.google.com")
    monkeypatch.setenv("GFLOW_CLI_WIRE_READS", "1")
    reset_settings()
    monkeypatch.setattr(cli_data, "sync_titles_from_flow", _TitleSyncSpy())
    media_id, wf_id, project_id = (str(uuid.uuid4()) for _ in range(3))
    frame = [None, [[wf_id, None, None, ["Quiet lakeside", [1, 0], None, None, media_id],
                     project_id]], [], None, None, None, None, None]  # fmt: skip
    reads: list[tuple[Path, str]] = []

    async def _read(profile_dir: Path, pid: str) -> object:
        reads.append((profile_dir, pid))
        return frame

    monkeypatch.setattr(project_title_sync.flow_wire, "read_project_contents", _read)
    db = Path(os.environ["GFLOW_CLI_DB_PATH"])
    now = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    with DataStore.open(db) as store:
        store.conn.execute(
            "INSERT INTO profiles(name, first_seen_at) VALUES (?, ?)", ("default", now)
        )
        store.conn.execute(
            "INSERT INTO assets(id, profile_name, flow_project_id, flow_media_id,"
            " kind, status, created_at, metadata_json)"
            " VALUES (?, 'default', ?, ?, 'image', 'ready', ?, NULL)",
            (str(uuid.uuid4()), project_id, media_id, now),
        )

    result = CliRunner().invoke(main, ["data", "sync", "--names", "--profile", "default"])

    assert result.exit_code == 0, result.output
    assert [pid for _, pid in reads] == [project_id]
    with DataStore.open(db) as store:
        row = store.conn.execute(
            "SELECT metadata_json FROM assets WHERE flow_media_id = ?", (media_id,)
        ).fetchone()
    assert json.loads(row["metadata_json"])["display_name"] == "Quiet lakeside"


def test_a_served_host_media_failure_still_reports_the_titles_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _served("flow.google.com")
    _install_titles(monkeypatch, _TitleSyncSpy())
    monkeypatch.setattr(
        cli_data, "run_sync", _RunSyncSpy(raises=SyncPartialError("1 of 2", summary=_summary()))
    )

    result = CliRunner().invoke(main, ["data", "sync", "--names", "--profile", "default"])

    assert result.exit_code == 34, result.output
    assert "3 title(s) written" in result.output


def test_title_sync_text_warns_when_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    from gflow_cli.services.project_title_sync import TitleSyncSummary

    _served("flow.google.com")
    _install_titles(monkeypatch, _TitleSyncSpy(TitleSyncSummary(5000, 50, 0, truncated=True)))

    result = CliRunner().invoke(main, ["data", "sync", "--names", "--profile", "default"])

    assert result.exit_code == 0, result.output
    assert "cut short" in result.output


@pytest.mark.parametrize(
    ("error_class", "exit_code"),
    [
        ("ConfigurationError", 11),
        ("WireFormatError", 7),
        ("FlowApiError", 1),
        ("AuthMissingError", 8),
        ("AuthExpiredError", 3),
        ("RateLimitError", 4),
    ],
)
def test_an_unavailable_title_read_exits_with_its_typed_code(
    monkeypatch: pytest.MonkeyPatch, error_class: str, exit_code: int
) -> None:
    from gflow_cli import errors

    error = getattr(errors, error_class)("direct read unavailable", route="project_titles_wire")
    _served("flow.google.com")
    _install_titles(monkeypatch, _TitleSyncSpy(raises=error))

    result = CliRunner().invoke(main, ["data", "sync", "--names", "--profile", "default", "--json"])

    assert result.exit_code == exit_code, result.output
    assert json.loads(result.stdout)["error"]["class"] == error_class


class _ProgressSpy(_TitleSyncSpy):
    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if (on_progress := kwargs.get("on_progress")) is not None:
            on_progress("reading page 1")
        return await super().__call__(*args, **kwargs)


def test_title_sync_text_mode_prints_one_progress_line_per_page_to_stderr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _served("flow.google.com")
    _install_titles(monkeypatch, _ProgressSpy())

    result = CliRunner().invoke(main, ["data", "sync", "--names", "--profile", "default"])

    assert result.exit_code == 0, result.output
    assert "reading page 1" in result.stderr
    assert "reading page 1" not in result.stdout


def test_title_sync_json_mode_prints_no_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    _served("flow.google.com")
    spy = _ProgressSpy()
    _install_titles(monkeypatch, spy)

    result = CliRunner().invoke(main, ["data", "sync", "--names", "--profile", "default", "--json"])

    assert result.exit_code == 0, result.output
    assert spy.calls[0]["on_progress"] is None
    assert result.stderr == ""
    json.loads(result.stdout)


@pytest.mark.parametrize("option", ["limit", "since", "max_projects"])
def test_labs_only_options_say_so_in_help(option: str) -> None:
    param = next(p for p in cli_data.sync_cmd.params if p.name == option)
    assert "flow.google.com" in (getattr(param, "help", "") or "")


def test_a_labs_wire_format_failure_under_auto_hints_at_recording_the_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no observed host, the labs sync runs; on an account Flow serves on
    flow.google.com it then meets a reply it cannot read (exit 7)."""
    from gflow_cli.errors import WireFormatError

    _install(monkeypatch, _RunSyncSpy(raises=WireFormatError("non-JSON projectInitialData")))

    result = CliRunner().invoke(main, ["data", "sync", "--names", "--profile", "default", "--json"])

    assert result.exit_code == 7, result.output
    error = json.loads(result.stdout)["error"]
    hint = error["remediation_hint"]
    assert "gflow credits user --profile default" in hint  # bare `gflow credits` only shows help
    assert error["remediation"] == hint  # #2140: both members on the CLI's --json error


def test_a_labs_auth_failure_under_auto_hints_at_recording_the_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1815: with no labs token the labs route answers 401, and signing in again cannot help
    an account Flow serves on flow.google.com."""
    from gflow_cli.errors import AuthExpiredError

    _install(monkeypatch, _RunSyncSpy(raises=AuthExpiredError("projectInitialData answered 401")))

    result = CliRunner().invoke(main, ["data", "sync", "--names", "--profile", "default", "--json"])

    assert result.exit_code == 3, result.output
    hint = json.loads(result.stdout)["error"]["remediation_hint"]
    # The host hint comes first, so an agent does not loop on signing in again; both stay.
    assert "gflow credits user --profile default" in hint and "gflow auth login" in hint
    assert hint.index("gflow credits user") < hint.index("gflow auth login")


@pytest.mark.parametrize("error_class", ["WireFormatError", "AuthExpiredError"])
def test_a_labs_failure_under_auto_with_an_observed_labs_host_keeps_its_hint(
    monkeypatch: pytest.MonkeyPatch, error_class: str
) -> None:
    """A profile whose last observed host is labs.google has already been recorded: telling
    it to record the host would send it in a circle."""
    from gflow_cli import errors

    _served("labs.google")
    _install(monkeypatch, _RunSyncSpy(raises=getattr(errors, error_class)("labs listing")))

    result = CliRunner().invoke(main, ["data", "sync", "--names", "--profile", "default", "--json"])

    assert result.exit_code in (3, 7), result.output
    assert "gflow credits" not in json.loads(result.stdout)["error"]["remediation_hint"]


def test_a_labs_wire_format_failure_under_an_explicit_host_keeps_its_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli.errors import WireFormatError

    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "labs.google")
    reset_settings()
    _install(monkeypatch, _RunSyncSpy(raises=WireFormatError("non-JSON projectInitialData")))

    result = CliRunner().invoke(main, ["data", "sync", "--names", "--profile", "default", "--json"])

    assert result.exit_code == 7, result.output
    assert "gflow credits" not in json.loads(result.stdout)["error"]["remediation_hint"]


def test_a_failed_served_host_sweep_keeps_the_title_counts_in_its_json_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _served("flow.google.com")
    _install_titles(monkeypatch, _TitleSyncSpy())
    monkeypatch.setattr(
        cli_data, "run_sync", _RunSyncSpy(raises=SyncPartialError("1 of 2", summary=_summary()))
    )

    result = CliRunner().invoke(main, ["data", "sync", "--names", "--profile", "default", "--json"])

    assert result.exit_code == 34, result.output
    report = json.loads(result.stdout)["error"]["sync_report"]
    assert (report["titles_written"], report["projects_listed"], report["truncated"]) == (
        3,
        2198,
        False,
    )
    assert report["names_written"] == 42


def test_served_host_reports_gone_and_incomplete_projects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _served("flow.google.com")
    _install_titles(monkeypatch, _TitleSyncSpy())
    monkeypatch.setattr(
        cli_data, "run_sync", _RunSyncSpy(_summary(projects_gone=2, incomplete_projects=1))
    )

    as_json = CliRunner().invoke(
        main, ["data", "sync", "--names", "--profile", "default", "--json"]
    )

    payload = json.loads(as_json.stdout)
    assert (payload["projects_gone"], payload["incomplete_projects"]) == (2, 1)
    assert any("deleted" in w for w in payload["warnings"])
    assert any("ghost" in w for w in payload["warnings"])
