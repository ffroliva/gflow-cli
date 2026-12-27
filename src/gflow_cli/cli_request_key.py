# SPDX-License-Identifier: MIT
"""``gflow request-key``: the canonical form and key of a generation command line."""

from __future__ import annotations

import json

import click
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from gflow_cli import json_output
from gflow_cli._cli_helpers import OutputFormat, output_format_option, spends_credits
from gflow_cli.canonical import canonicalize_argv

console = Console()


@spends_credits(False)
@click.command(
    "request-key",
    short_help="Print one key per generation request, however it is spelled.",
    help=(
        "Print the canonical form of a generation command and a SHA-256 key over it, "
        "without running it: it opens no browser, uses no profile and does not contact Flow. "
        "Two command lines that ask for the same generation in different spellings get the "
        "same key.\n\n"
        "Give the command after --, without the leading gflow. Covers image t2i/i2i, "
        "video t2v/i2v/r2v/edit/extend and the generate verbs; any other command, and --tool, "
        "exits 2. The profile, project, output, transport and credit-cap options are not part of "
        "the key. Different keys do not prove different requests, and equal keys do not stop a "
        "second submit: it is a new generation and is charged again.\n\n"
        "\b\n"
        "Examples:\n"
        '  gflow request-key -- video i2v hero.png "slow pan left"\n'
        '  gflow request-key --json -- image generate "a lake" --ref hero.png\n'
        '  gflow request-key -o id -- video t2v "a lake at dawn"   # only the key'
    ),
)
@click.argument(
    "argv", nargs=-1, required=True, type=click.UNPROCESSED, metavar="-- COMMAND [ARGS]..."
)
@output_format_option(help="Output format (json|table|id); id prints only the key.")
def request_key(argv: tuple[str, ...], as_json: bool, output_format: str = "table") -> None:
    """Print the key of the generation *argv* asks for."""
    request = canonicalize_argv(argv)
    if as_json or output_format == OutputFormat.JSON.value:
        json_output.emit(request.as_dict())
        return
    if output_format == OutputFormat.ID.value:
        click.echo(request.sha256)
        return
    table = Table(title=f"gflow {request.path}", show_header=False)
    table.add_column()
    table.add_column(overflow="fold")
    for name, value in request.params.items():
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        table.add_row(name, escape(text))
    console.print(table)
    click.echo(request.sha256)


__all__ = ["request_key"]
