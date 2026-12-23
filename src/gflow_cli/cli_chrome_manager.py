"""Start the local browser manager for the owner's existing Chrome session."""

from __future__ import annotations

import secrets

import click
import uvicorn

from gflow_cli._cli_helpers import spends_credits
from gflow_cli.chrome_manager import create_manager


@spends_credits(False)
@click.command("manager")
@click.option("--port", type=click.IntRange(1024, 65535), default=18765, show_default=True)
def chrome_manager_command(port: int) -> None:
    """Manage open Chrome Flow accounts and projects in a local web interface."""
    token = secrets.token_urlsafe(32)
    click.echo("Approve the Chrome connection when prompted. Keep this terminal open.")
    click.echo(f"Open: http://127.0.0.1:{port}/#{token}")
    click.echo("Stop with Ctrl-C when finished; an interrupted generation may still use quota.")
    uvicorn.run(create_manager(token, port), host="127.0.0.1", port=port, log_level="warning")
