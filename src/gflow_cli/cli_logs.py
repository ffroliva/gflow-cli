"""``gflow logs`` — logs of gflow that were saved: remove session values left in them."""

from __future__ import annotations

from pathlib import Path

import click

from gflow_cli import json_output
from gflow_cli._cli_helpers import OutputFormat, output_format_option, spends_credits
from gflow_cli.services.log_secrets import LogScan, client_logs, log_files, scan

_NEXT = (
    "Cleaning a file does not end the session. If you shared one of these files, remove that "
    "session at https://myaccount.google.com/device-activity or change the Google password, "
    "then run gflow auth login."
)


@click.group("logs")
def logs() -> None:
    """Work with logs of gflow that you or other programs saved."""


@spends_credits(False)
@logs.command("clean")
@click.option(
    "-f",
    "--file",
    "paths",
    multiple=True,
    metavar="PATH",
    type=click.Path(exists=True, path_type=Path),
    help="A log file, or a folder of logs. Repeatable. Default: Claude Desktop's gflow logs.",
)
@click.option("--dry-run", is_flag=True, help="Only report what would be removed (the default).")
@click.option("-y", "--yes", is_flag=True, help="Remove the values from the files. No backup.")
@output_format_option(allow_id=False)
@click.pass_context
def clean(
    ctx: click.Context,
    paths: tuple[Path, ...],
    dry_run: bool,
    yes: bool,
    as_json: bool,
    output_format: str = "table",
) -> None:
    """Remove session cookies, tokens and signed links from saved logs. Keeps the logs.

    \b
      gflow logs clean                            dry run on Claude Desktop's gflow logs
      gflow logs clean --file run.log -f out/     dry run on a file and a folder
      gflow logs clean --file run.log --yes       remove the values, keep the rest

    A dry run is the default: nothing changes without --yes. gflow before v0.123.0 could
    log these values when a browser request failed. It writes to stderr only, so name the
    files you saved. In a folder, files ending in .log, .txt, .json, .jsonl, .ndjson, .err
    and .out are read. Values are counted, never shown. Close the program that writes a log
    before cleaning it. Deleting a log you do not need is safer still.

    Exit code 0 when nothing is left, 33 when values or unreadable files remain.
    """
    if dry_run and yes:
        raise click.UsageError("--dry-run and --yes exclude each other")
    results = [scan(path, clean=yes) for path in (log_files(paths) if paths else client_logs())]
    found = [r for r in results if r.values or r.error]
    if as_json or output_format == OutputFormat.JSON.value:
        json_output.emit(
            {
                "status": "ok",
                "dry_run": not yes,
                "files_checked": len(results),
                "files": [
                    {
                        "path": str(r.path),
                        "values": r.values,
                        "cleaned": r.cleaned,
                        "error": r.error,
                    }
                    for r in found
                ],
            }
        )
    else:
        _render(results, found, named=bool(paths), dry_run=not yes)
    if any(not r.cleaned for r in found):
        ctx.exit(33)


def _render(results: list[LogScan], found: list[LogScan], *, named: bool, dry_run: bool) -> None:
    if dry_run:
        click.echo("Dry run: no file is changed.")
    for r in found:
        state = r.error or f"{r.values} value(s) {'removed' if r.cleaned else 'found'}"
        click.echo(f"{r.path}: {state}")
    click.echo(f"Checked {len(results)} file(s), {len(found)} to report.")
    if not named:
        click.echo("Only Claude Desktop's gflow logs were checked. Name others with --file.")
    if any(r.values and not r.cleaned for r in found):
        click.echo("Run it again with --yes to remove the values.")
    if found:
        click.echo(_NEXT)
