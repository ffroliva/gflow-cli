"""``gflow update`` — upgrade gflow-cli in place through the installer that
put it here (``uv tool`` / ``pipx`` / the venv's own ``pip``).

Rendering only: the decisions live in :func:`gflow_cli.update_check.run_update`.
Exit contract: 0 (upgraded, already current, or ``--check``), 11
(:class:`~gflow_cli.errors.ConfigurationError`: not an index install, manager
missing from PATH, launcher in use, missing launcher, the manager failed, or the
manager changed nothing because the newest release needs another Python).
"""

from __future__ import annotations

import platform

import click

from gflow_cli import json_output
from gflow_cli._cli_helpers import (
    OutputFormat,
    output_format_option,
    run_with_handlers,
    spends_credits,
)

# Bound in THIS module's namespace so tests can monkeypatch
# ``gflow_cli.cli_update.run_update`` and never spawn a package manager.
from gflow_cli.update_check import UpdateReport, run_update, shown_command


@spends_credits(False)
@click.command("update")
@click.option(
    "--check",
    is_flag=True,
    help="Only report the installed and latest versions; change nothing.",
)
@click.option(
    "--verbose",
    "-v",
    is_flag=True,
    help="Stream the package manager's output live (not with --json).",
)
@output_format_option(allow_id=False, help="Output format (json|table).")
def update(
    check: bool,
    verbose: bool,
    as_json: bool,
    output_format: str = "table",
) -> None:
    """Upgrade gflow-cli to the latest PyPI release.

    Runs the package manager that installed gflow-cli (uv tool, pipx, or the
    venv's own pip). Raw installer output is hidden unless --verbose is given
    or the upgrade fails. Source / editable installs are refused (exit 11) —
    update those the way they were installed.
    """
    is_json = as_json or output_format == OutputFormat.JSON.value
    # --json keeps stdout one JSON document, so it always captures.
    stream_output = verbose and not is_json
    run_with_handlers(
        lambda: _run(check, is_json, stream_output=stream_output),
        cli_command="update",
        as_json=is_json,
    )


async def _run(check: bool, as_json: bool, *, stream_output: bool) -> None:
    def _status(msg: str) -> None:
        if not as_json:
            click.echo(msg)

    report = run_update(check=check, stream_output=stream_output, status_callback=_status)
    if as_json:
        json_output.emit(
            {
                "status": "ok",
                "installed": report.installed,
                "latest": report.latest,
                "update_available": report.update_available,
                "installer": report.installer,
                "command": list(report.command),
                "upgraded": report.upgraded,
                "notes": list(report.notes),
                "blocked_by_python": report.blocked_by_python,
                "reinstall_command": report.reinstall_command,
            }
        )
        return
    for line in _render(report):
        click.echo(line)


def _render(report: UpdateReport) -> list[str]:
    latest = report.latest or "unknown (PyPI unreachable)"
    shown = shown_command(report.command)
    if report.upgraded:
        return [
            f"Updated to {latest}. Restart any running `gflow serve` / MCP server.",
            *report.notes,
        ]
    if report.update_available is False:
        return [f"gflow-cli {report.installed} is up to date."]
    lines = [
        f"gflow-cli {report.installed} installed; latest on PyPI: {latest}.",
        f"Installer: {report.installer} -> `{shown}`",
    ]
    if report.blocked_by_python:
        lines.append(
            f"The newest release, {latest}, needs Python {report.blocked_by_python}; this install "
            f"runs Python {platform.python_version()}, so `gflow update` will not reach it."
        )
        if report.reinstall_command:
            lines.append(f"Reinstall under a supported Python: `{report.reinstall_command}`")
    elif report.update_available:
        lines.append("Run `gflow update` to upgrade.")
    elif report.update_available is None:
        lines.append("Run `gflow update` to let the installer decide.")
    return lines
