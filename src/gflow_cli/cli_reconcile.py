"""``gflow reconcile <id>``: settle a queued job whose outcome gflow lost (#1199)."""

from __future__ import annotations

import sys

import click
from rich.console import Console

from gflow_cli import json_output
from gflow_cli._cli_helpers import (
    OutputFormat,
    output_format_option,
    run_with_handlers,
    spends_credits,
)
from gflow_cli.errors import MediaAttributionError
from gflow_cli.services.reconcile import ReconcileResult, reconcile_task


@spends_credits(False)
@click.command("reconcile")
@click.argument("task_id")
@output_format_option(help="Output format (json|table|id).")
def reconcile(task_id: str, as_json: bool, output_format: str = "table") -> None:
    """Settle a queued job whose outcome gflow lost, by reading its Flow project.

    For a job that is indeterminate or abandoned: gflow stopped, or was told to cancel,
    after the submit. One read, no browser, 0 credits; it submits and downloads nothing.

    \b
    Flow finished or failed it -> outcome recorded, exit 0
    still running, or unknown  -> job left as it is, exit 26; it may have been charged
    any other job              -> state echoed, exit 0
    """
    is_json = as_json or output_format == OutputFormat.JSON.value

    async def _run() -> None:
        _report(await reconcile_task(task_id), is_json, output_format)

    run_with_handlers(
        _run,
        cli_command="reconcile",
        as_json=is_json,
        output_format=output_format,
    )


def _unsettled(result: ReconcileResult) -> MediaAttributionError:
    exc = MediaAttributionError(
        detail=f"Job {result.task_id} is not settled. {result.reason}",
        route="reconcile",
        next_action=result.next_action,
        operation_id=result.task_id,
        remediation_hint="Run `gflow reconcile` again later."
        if result.outcome == "running"
        else "Check the project in Flow before generating again; the job may have been charged.",
    )
    exc.title = "Generation outcome not settled"
    return exc


def _report(result: ReconcileResult, as_json: bool, output_format: str) -> None:
    exc = _unsettled(result) if result.unsettled else None
    if as_json:
        head = json_output.error_payload(exc) if exc is not None else {"status": "ok"}
        json_output.emit({**head, **result.as_dict()})
    elif output_format == OutputFormat.ID.value:
        click.echo(result.task_id)
    else:
        _print(result)
    if exc is not None:
        sys.exit(json_output.exit_code_for(exc))


def _print(result: ReconcileResult) -> None:
    console = Console()
    if result.changed:
        console.print(
            f"{result.task_id} is {result.outcome}. {result.reason} Charged: {result.charged}.",
            markup=False,
            soft_wrap=True,
        )
        return
    state = result.outcome or result.state
    console.print(
        f"{result.task_id} is {state}. {result.reason} Nothing changed.",
        markup=False,
        soft_wrap=True,
    )
