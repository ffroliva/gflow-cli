"""``gflow feedback [INCIDENT_ID]``: draft a GitHub issue from a local incident bundle (#1803).

It sends nothing and files nothing. It prints the draft and a URL that opens the
repository's Bug report form prefilled; the user reviews it before submitting. The MCP twin is
``gflow_feedback``.
"""

from __future__ import annotations

import click

from gflow_cli import json_output
from gflow_cli._cli_helpers import (
    OutputFormat,
    output_format_option,
    run_with_handlers,
    spends_credits,
)
from gflow_cli.config import get_settings
from gflow_cli.services.feedback import FeedbackDraft, build_draft
from gflow_cli.services.incident_reader import read_manifest


@spends_credits(False)
@click.command("feedback")
@click.argument("incident_id", required=False)
@output_format_option(allow_id=False)
def feedback(incident_id: str | None, as_json: bool, output_format: str = "table") -> None:
    """Draft a GitHub issue from the newest local incident bundle. Sends nothing.

    \b
      gflow feedback             draft from the newest complete bundle
      gflow feedback ID          draft from the bundle with incident id ID

    The draft holds allow-listed metadata only: versions, OS, the command and its
    flag names, the error class, exit code and Flow host. No prompt, path, project or
    media id, token or error text; the incident id is a local correlation id. The
    printed URL opens the repository's Bug report form, prefilled, for review.
    """
    is_json = as_json or output_format == OutputFormat.JSON.value

    async def _run() -> None:
        try:
            manifest = read_manifest(get_settings().home, incident_id)
        except ValueError as exc:
            raise click.BadParameter(str(exc), param_hint="INCIDENT_ID") from None
        _emit(build_draft(manifest), as_json=is_json)

    run_with_handlers(_run, cli_command="feedback", as_json=is_json)


def _emit(draft: FeedbackDraft, *, as_json: bool) -> None:
    if as_json:
        json_output.emit({"status": "ok", **draft.as_dict()})
        return
    click.echo(f"Title: {draft.title}\n")
    click.echo(draft.body)
    click.echo("Nothing has been sent. Open this URL to review the draft and file it on GitHub:")
    click.echo(draft.url)
