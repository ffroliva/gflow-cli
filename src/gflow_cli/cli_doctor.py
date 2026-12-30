"""``gflow doctor`` — read-only diagnostics over the catalog, DB, env, and auth (#542).

Two checks reach flow.google.com for the default profile, unless the direct read
is disabled: ``auth.wire_read`` (#1229, one GET and one POST) and
``models.catalog_drift`` (#1550, at most one more GET and POST reading Flow's model catalog).
``--composer PROJECT_ID`` opts in to ``composer.served`` (#1386), which opens a browser.

Rendering only: every finding string arrives pre-redacted from
:mod:`gflow_cli.services.doctor` (UUIDs not display names, safe paths,
control chars stripped) and is echoed VERBATIM — nothing here re-composes
text from raw DB values. Exit contract: 0 clean, 33 on any warn/fail
finding, 16 on :class:`~gflow_cli.errors.DataStoreError`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import click

from gflow_cli import json_output
from gflow_cli._cli_helpers import OutputFormat, output_format_option, spends_credits
from gflow_cli.cli_data import _db_path, _guard
from gflow_cli.config import get_settings

# run_all is bound in THIS module's namespace so tests can monkeypatch
# ``gflow_cli.cli_doctor.run_all``.
from gflow_cli.services.doctor import run_all

if TYPE_CHECKING:
    from gflow_cli.services.doctor import DoctorReport, Finding

_TAGS = {"pass": "[PASS]", "info": "[INFO]", "warn": "[WARN]", "fail": "[FAIL]"}

# Report groups: header -> check-id prefixes (frozen v1 inventory).
_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("catalog", ("catalog.",)),
    ("db", ("db.",)),
    ("operations & queue", ("operations.", "queue.")),
    ("env & auth", ("env.", "auth.")),
    ("models", ("models.",)),
    ("composer", ("composer.",)),
)

# Brew-style caveat: shown before the first warning, ASCII only.
_CAVEAT = (
    "Note: doctor findings are diagnostic signals, not a to-do list."
    " If everything is working as expected, there is no need to chase them."
)


def _render_finding(finding: Finding) -> None:
    click.echo(f"{_TAGS[finding.severity]} {finding.check}: {finding.summary}")
    if finding.remediation:
        click.echo(f"       remediation: {finding.remediation}")
    if finding.row_uuids:
        click.echo(f"       rows: {', '.join(finding.row_uuids)}")


def _render_text(report: DoctorReport) -> None:
    if report.overall_status == "issues":
        click.echo(_CAVEAT)
        click.echo()
    for title, prefixes in _GROUPS:
        group = [f for f in report.findings if f.check.startswith(prefixes)]
        if not group:  # only the opt-in composer group can be empty
            continue
        click.echo(f"== {title} ==")
        for finding in group:
            _render_finding(finding)
        click.echo()
    click.echo(f"Overall: {report.overall_status}")


@spends_credits(False)
@click.command()
@output_format_option(allow_id=False, help="Output format (json|table; json is experimental).")
@click.option(
    "--composer",
    "composer_project",
    metavar="PROJECT_ID",
    default=None,
    help="Also open this project in the profile's browser and report which composer Flow "
    "serves (classic, direct_command, agent_mode, agent_panel, agent_only, unknown). "
    "Clicks nothing on the project page. Browser startup may pick the profile's own account "
    "on Google's account chooser.",
)
@click.option(
    "--profile",
    default=None,
    help="Profile for --composer only (default: the default profile); needs --composer.",
)
@click.pass_context
@_guard
def doctor(
    ctx: click.Context,
    as_json: bool,
    composer_project: str | None,
    profile: str | None,
    output_format: str = "table",
) -> None:
    """Run read-only health checks over the catalog, database, and environment.

    Diagnoses, never heals: nothing is migrated, repaired, or written. Unless
    disabled (GFLOW_CLI_WIRE_READS=0), it also sends one GET and two POSTs to
    flow.google.com with the default profile: one checks the direct credits
    read, the other compares Flow's model catalog with gflow's model list.
    With --composer PROJECT_ID it also opens that project in the profile's browser,
    under the profile lease, and names the composer that rendered. It clicks nothing
    on the project page; the usual browser startup may pick the profile's own account
    on Google's account chooser and refresh the profile's cached account locale.
    Exit code 0 when clean, 33 when any warn/fail finding is reported.
    """
    if profile is not None and composer_project is None:
        raise click.UsageError("--profile applies only to --composer PROJECT_ID")
    report = run_all(_db_path(), get_settings(), composer_project=composer_project, profile=profile)
    if as_json or output_format == OutputFormat.JSON.value:
        json_output.emit(json_output.doctor_payload(report))
    else:
        _render_text(report)
    if report.overall_status == "issues":
        ctx.exit(33)
