"""``gflow clean-logs`` — remove session values that gflow before v0.123.0 left in logs."""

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


@spends_credits(False)
@click.command("clean-logs")
@click.argument("paths", nargs=-1, type=click.Path(exists=True, path_type=Path))
@click.option("--yes", is_flag=True, help="Replace the values. Without it, files are only read.")
@output_format_option(allow_id=False)
@click.pass_context
def clean_logs(
    ctx: click.Context,
    paths: tuple[Path, ...],
    yes: bool,
    as_json: bool,
    output_format: str = "table",
) -> None:
    """Find session cookies, tokens and signed links in saved logs, and remove them.

    \b
      gflow clean-logs                    check Claude Desktop's gflow logs
      gflow clean-logs run.log out/       check a file, and the logs in a folder
      gflow clean-logs run.log --yes      replace the values in place, no backup

    gflow before v0.123.0 could log these values when a browser request failed. It
    writes to stderr only, so name the files you saved. In a folder, files ending in
    .log, .txt, .json, .jsonl, .ndjson, .err and .out are read. Values are counted, never
    shown. Close the program that writes a log before cleaning it. Deleting a log you
    do not need is safer still.

    Exit code 0 when nothing is left, 33 when values or unreadable files remain.
    """
    results = [scan(path, clean=yes) for path in (log_files(paths) if paths else client_logs())]
    found = [r for r in results if r.values or r.error]
    if as_json or output_format == OutputFormat.JSON.value:
        json_output.emit(
            {
                "status": "ok",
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
        _render(results, found, named=bool(paths))
    if any(not r.cleaned for r in found):
        ctx.exit(33)


def _render(results: list[LogScan], found: list[LogScan], *, named: bool) -> None:
    for r in found:
        state = r.error or f"{r.values} value(s) {'removed' if r.cleaned else 'found'}"
        click.echo(f"{r.path}: {state}")
    click.echo(f"Checked {len(results)} file(s), {len(found)} to report.")
    if not named:
        click.echo("Only Claude Desktop's gflow logs were checked. Name any other file you saved.")
    if any(r.values and not r.cleaned for r in found):
        click.echo("Run it again with --yes to remove the values.")
    if found:
        click.echo(_NEXT)
