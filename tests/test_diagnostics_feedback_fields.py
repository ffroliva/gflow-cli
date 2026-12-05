"""The incident manifest records the served host and the command's flag names (#1803)."""

from __future__ import annotations

import json
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from gflow_cli import diagnostics, telemetry
from gflow_cli._cli_helpers import run_with_handlers
from gflow_cli.config import Settings
from gflow_cli.diagnostics import IncidentRecorder, build_manifest
from gflow_cli.errors import FlowAppError


def _manifest(**extra: object) -> dict[str, object]:
    return build_manifest(
        incident_id="abc",
        settings=Settings(),
        created_utc="2026-12-05T00:00:00+00:00",
        finalized_utc=None,
        cli_version="0.0.0",
        exc_class="FlowAppError",
        problem_type="https://gflow-cli.dev/errors/flow-app",
        exit_code=10,
        retryable=False,
        route="",
        phase="video_generation",
        command="video t2v",
        transport=None,
        artifacts={},
        artifact_status={},
        har_state="none",
        suppressed_count=0,
        **extra,  # type: ignore[arg-type]
    )


def test_host_and_flags_are_recorded_when_known() -> None:
    manifest = _manifest(host="flow", flags=("--model", "--json"))

    assert manifest["host"] == "flow"
    assert manifest["flags"] == ["--model", "--json"]


def test_host_and_flags_are_absent_when_unknown() -> None:
    manifest = _manifest()

    assert "host" not in manifest
    assert "flags" not in manifest


@pytest.mark.asyncio
async def test_the_recorder_writes_the_served_host_and_bound_flags(tmp_path: Path) -> None:
    token = diagnostics.CLI_FLAGS.set(("--model",))
    run = telemetry.begin_run()
    try:
        rec = IncidentRecorder(Settings(home=tmp_path))  # type: ignore[call-arg]
        telemetry.note_host("migrated")
        await rec.capture_failure(FlowAppError("crash"), page=None, phase="video_generation")
        await rec.finalize_all(close_ok=True)
    finally:
        telemetry.end_run(run)
        diagnostics.CLI_FLAGS.reset(token)

    (manifest_path,) = (tmp_path / "incidents").glob("*/*/manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["host"] == "flow"
    assert manifest["flags"] == ["--model"]


def test_run_with_handlers_binds_the_flag_names_without_values() -> None:
    seen: list[tuple[str, ...] | None] = []

    @click.group(cls=telemetry.CountingGroup)
    def root() -> None:
        pass

    @root.command("leaf")
    @click.option("--prompt")
    @click.option("--json", "as_json", is_flag=True)
    def leaf(prompt: str | None, as_json: bool) -> None:
        async def body() -> None:
            seen.append(diagnostics.CLI_FLAGS.get())

        run_with_handlers(body, cli_command="leaf")

    result = CliRunner().invoke(root, ["leaf", "--prompt", "secret words", "--json"])

    assert result.exit_code == 0, result.output
    assert seen == [("--prompt", "--json")]
    assert diagnostics.CLI_FLAGS.get() is None  # reset after the command


def _flags_seen(
    argv: list[str], group: type[click.Group] = telemetry.CountingGroup
) -> list[tuple[str, ...] | None]:
    seen: list[tuple[str, ...] | None] = []

    @click.group(cls=group)
    def root() -> None:
        pass

    @root.command("leaf")
    @click.option("--duck/--no-duck", default=True)
    @click.option("--model", "-m")
    def leaf(duck: bool, model: str | None) -> None:
        async def body() -> None:
            seen.append(diagnostics.CLI_FLAGS.get())

        run_with_handlers(body, cli_command="leaf")

    result = CliRunner().invoke(root, ["leaf", *argv])
    assert result.exit_code == 0, result.output
    return seen


def test_a_negated_boolean_flag_is_recorded_as_typed() -> None:
    assert _flags_seen(["--no-duck", "-m", "veo"]) == [("--no-duck", "--model")]
    assert _flags_seen(["--duck"]) == [("--duck",)]


def test_a_flag_name_failure_never_fails_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_args: object) -> object:
        raise RuntimeError("unreadable argv")

    monkeypatch.setattr(telemetry, "leaf_and_flags", boom)

    # A plain group: CountingGroup's own usage count calls leaf_and_flags as well.
    assert _flags_seen(["--duck"], click.Group) == [None]


@pytest.mark.asyncio
async def test_the_host_is_kept_when_the_bundle_finalizes_after_its_run(tmp_path: Path) -> None:
    run = telemetry.begin_run()
    try:
        rec = IncidentRecorder(Settings(home=tmp_path))  # type: ignore[call-arg]
        telemetry.note_host("migrated")
        await rec.capture_failure(FlowAppError("crash"), page=None, phase="video_generation")
    finally:
        telemetry.end_run(run)
    await rec.finalize_all(close_ok=True)  # outside the run scope, as a shared client can

    (manifest_path,) = (tmp_path / "incidents").glob("*/*/manifest.json")
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["host"] == "flow"
