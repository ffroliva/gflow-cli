"""`gflow auth accept-upload-terms`: the account owner records Flow's video upload terms (#1496).

CLI-only by design: the acceptance affirms that the account owner holds the rights to
the videos gflow uploads, so it needs a person at a terminal and the profile name typed
back. There is no ``--yes``, no ``--json`` and no MCP twin.
"""

from __future__ import annotations

import sys

import click

from gflow_cli import profile_store
from gflow_cli._cli_helpers import (
    _make_provider_dir,
    _resolve_profile,
    run_with_handlers,
    spends_credits,
)
from gflow_cli.api.transports._mc_upload_consent import VIDEO_CONSENT_KEY
from gflow_cli.auth.upload_terms import accept_video_upload_terms

_STATEMENT = """\
Flow asks once, before the first video upload, that you confirm you have the rights to
use the video. This command records that confirmation in gflow profile '{profile}'.

By typing the profile name you affirm, as the owner of the Google account signed in to
this profile, that you hold the rights to every video gflow uploads with this profile.

- It is stored in the profile and stays there. It covers every later upload by any gflow
  process using this profile (CLI commands, `gflow serve`, `gflow mcp run`, agents), with
  no further prompt.
- It is tied to this gflow profile, not to the Google account.
- gflow has no command to undo it yet. To undo it by hand, clear the localStorage key
  {key} on flow.google.com in this profile's Chrome.
"""


def _stdin_is_a_terminal() -> bool:
    return sys.stdin.isatty()


def _stdout_is_a_terminal() -> bool:
    return sys.stdout.isatty()


def is_interactive_terminal() -> bool:
    """True when both stdin and stdout are a terminal, so a person can be at this command."""
    return _stdin_is_a_terminal() and _stdout_is_a_terminal()


@spends_credits(False)
@click.command("accept-upload-terms")
@click.option("--profile", default=None, help="The gflow profile to record the acceptance in.")
def accept_upload_terms(profile: str | None) -> None:
    """Record, as the account owner, Flow's one-time video upload terms in a profile.

    Run it yourself in a terminal; an agent must never run it for you. It opens Chrome
    on flow.google.com (headed) once.
    """
    if not is_interactive_terminal():
        raise click.UsageError(
            "the account owner must run this in a terminal: it affirms that they hold "
            "the rights to the videos gflow uploads"
        )
    if profile is not None and not profile_store.is_valid_profile_name(profile):
        raise click.BadParameter(f"{profile!r} is not a valid profile name", param_hint="--profile")
    name = _resolve_profile(profile)
    profile_dir = _make_provider_dir(name)
    click.echo(_STATEMENT.format(profile=name, key=VIDEO_CONSENT_KEY))
    typed = click.prompt("Type the profile name to confirm", default="", show_default=False)
    if typed.strip() != name:
        raise click.UsageError("the typed name does not match the profile; nothing was recorded")

    async def _run() -> None:
        recorded = await accept_video_upload_terms(profile_dir, profile=name)
        state = "recorded" if recorded else "already recorded"
        click.echo(f"Video upload acceptance {state} in profile '{name}'.")

    run_with_handlers(_run, cli_command="auth accept-upload-terms")
