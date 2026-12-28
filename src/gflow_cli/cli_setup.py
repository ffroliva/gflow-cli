"""``gflow setup``: guided first-run onboarding, or one ``gflow doctor`` when unattended.

Every action is a child ``gflow`` command, so ``auth login``, ``mcp setup`` and ``doctor``
stay the owners of what they do. Exit contract: 0 clean or only skips, the status of the
first failed action, else doctor's own status (33 = findings), 130 on Ctrl+C or end of input.
Nothing is saved: running it again resumes.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass, field

import click

from gflow_cli import __version__, profile_store
from gflow_cli._cli_helpers import spends_credits
from gflow_cli.auth.real_chrome import find_chrome_executable
from gflow_cli.cli_auth_upload_terms import is_interactive_terminal
from gflow_cli.config import explicit_env_file
from gflow_cli.errors import ConfigurationError, exit_code_for
from gflow_cli.mcp import setup as mcp_setup
from gflow_cli.services.image_ports import GEMINI_PROFILE, is_reserved_profile_dir
from gflow_cli.services.movie_run import has_display
from gflow_cli.update_check import _in_ci  # pyright: ignore[reportPrivateUsage]

_LOGIN = ("auth", "login", "--browser", "chrome")
_INTERRUPTED = 130
_CHILD_STOP_SECONDS = 15.0

#: Printed, never run: enabling a skill in an assistant is the user's own step.
_SKILL_HINTS = {
    "claude-code": (
        "claude plugin marketplace add ffroliva/gflow-cli, then "
        "claude plugin install gflow@gflow-cli. The plugin includes an MCP server. "
        "Remove the standalone entry before enabling the plugin to avoid duplicate tools."
    ),
    "codex": (
        "from a clone of the repository, codex plugin marketplace add . then "
        "codex plugin add gflow@gflow-cli"
    ),
}


@dataclass
class _Report:
    done: list[str] = field(default_factory=list[str])
    skipped: list[str] = field(default_factory=list[str])
    failed: list[str] = field(default_factory=list[str])
    code: int = 0

    def fail(self, what: str, code: int) -> None:
        self.failed.append(what)
        self.code = self.code or code

    def run(self, what: str, *args: str) -> bool:
        code = _run_child(*args)
        if code:
            self.fail(f"{what} (exit {code}). Try again: gflow {' '.join(args)}", code)
        else:
            self.done.append(what)
        return code == 0


@spends_credits(False)
@click.command("setup")
@click.option(
    "--non-interactive",
    is_flag=True,
    help="Never ask: only run `gflow doctor`. Implied in CI and without a terminal.",
)
def setup(non_interactive: bool) -> None:
    """Set up gflow on this machine, step by step.

    Offers the Google Flow sign-in and the connection to the AI assistants found here,
    asks before each, then runs `gflow doctor`. Run it again at any time.
    """
    interactive = not non_interactive and not _in_ci() and is_interactive_terminal()
    report = _Report()
    try:
        if interactive:
            click.echo(
                f"gflow-cli {__version__} setup. Nothing changes without your consent.\n"
                "It ends with `gflow doctor`, which may read your account status from Flow "
                "(read-only, no credits)."
            )
            _sign_in(report)
            _connect_assistants(report)
        doctor = _run_child("doctor")
    except (click.Abort, KeyboardInterrupt):
        click.echo("\nSetup stopped. Run `gflow setup` to continue.")
        doctor = report.code = _INTERRUPTED
    code = report.code or doctor
    if interactive:
        _summarize(report, doctor, code)
    sys.exit(code)


def _run_child(*args: str) -> int:
    """Run this install's own ``gflow ARGS`` on the inherited terminal; return its status."""
    env = dict(os.environ)
    if env_file := explicit_env_file():  # `gflow --env-file X setup` holds for every step
        env["GFLOW_CLI_ENV_FILE"] = str(env_file)
    # -P: a gflow_cli folder in the current directory must not shadow the install.
    argv = [sys.executable, "-P", "-m", "gflow_cli.cli", *args]
    with subprocess.Popen(argv, env=env) as child:  # noqa: S603 - fixed argv, no shell
        try:
            code = child.wait()
        except KeyboardInterrupt:
            try:  # the child got the same Ctrl+C: let it close its browser
                child.wait(timeout=_CHILD_STOP_SECONDS)
            except subprocess.TimeoutExpired:
                child.kill()
            raise
    code = code if code >= 0 else 128 - code  # POSIX: ended by a signal
    if code == _INTERRUPTED:
        raise KeyboardInterrupt
    return code


def _sign_in(report: _Report) -> None:
    stored = profile_store.list_profiles()
    profiles = [p.name for p in stored if not is_reserved_profile_dir(p.profile_dir)]
    # An implicit login would otherwise select the sole Gemini history directory.
    history_only = stored and not profiles and profile_store.resolve_profile(None) == GEMINI_PROFILE
    login = (*_LOGIN, "--profile", "default") if history_only else _LOGIN
    retry = f"gflow {' '.join(login)}"
    try:
        chrome = find_chrome_executable()
    except ConfigurationError as exc:
        report.fail(f"sign-in: {exc.detail or exc}", exit_code_for(exc))
        return
    if chrome is None:
        report.skipped.append(
            "sign-in: Google Chrome was not found. Install it from https://www.google.com/chrome/ "
            f"or set CHROME_BINARY, then run {retry}"
        )
    elif not has_display():
        report.skipped.append(f"sign-in: no display here. From a desktop session, run {retry}")
    elif profiles:
        report.skipped.append(
            f"sign-in: kept the existing profiles ({', '.join(profiles)}). Check one with "
            f"gflow auth status --profile {profiles[0]}"
        )
    elif click.confirm(
        "\nSign in to Google Flow now? This opens Chrome and saves a gflow profile", default=False
    ):
        if report.run("sign-in", *login) and history_only:
            click.echo("To make this profile active for CLI and MCP, run gflow auth use default.")
    else:
        report.skipped.append(f"sign-in: when you are ready, run {retry}")


def _connect_assistants(report: _Report) -> None:
    found = mcp_setup.detect()
    if not found:
        report.skipped.append("assistants: none found. Later, run gflow mcp setup --target NAME")
        return
    chosen = _choose(found)
    if not chosen:
        report.skipped.append("assistants: none selected")
        return
    launcher = _launcher()
    if launcher is None:
        report.fail(
            "assistants: no permanent gflow command on PATH, so nothing was written. Run "
            "uv tool install gflow-cli, open a new terminal, then gflow setup",
            exit_code_for(ConfigurationError()),
        )
        return
    click.echo(f"\nThis adds a gflow server that runs {launcher} to:")
    for name in chosen:
        click.echo(f"  {name}: {mcp_setup.config_path_for(name)}")
    click.echo("An existing gflow entry is kept. A file that changes is backed up first.")
    if not click.confirm("Continue?", default=False):
        report.skipped.append("assistants: declined, nothing was written")
        return
    connected = [n for n in chosen if report.run(n, "mcp", "setup", "--target", n)]
    if connected:
        click.echo(f"\nRestart {', '.join(connected)} to load gflow.")
    for name in connected:
        if hint := _SKILL_HINTS.get(name):
            click.echo(f"Optional gflow skills for {name}: {hint}")


def _choose(found: list[str]) -> list[str]:
    """Ask for assistants by number; an unknown number is asked again."""
    numbers = {str(i): name for i, name in enumerate(found, 1)}

    def parse(raw: str) -> list[str]:
        picks = [part.strip() for part in raw.split(",")] if raw.strip() else []
        if unknown := [pick for pick in picks if pick not in numbers]:
            raise click.BadParameter(f"{', '.join(map(repr, unknown))} is not in the list.")
        return list(dict.fromkeys(numbers[pick] for pick in picks))

    click.echo("\nAI assistants found:")
    for number, name in numbers.items():
        click.echo(f"  {number}. {name}")
    return click.prompt(
        "Connect gflow to which? Numbers separated by commas, empty to skip",
        default="",
        show_default=False,
        value_proc=parse,
    )


def _launcher() -> str | None:
    """The path `mcp setup` would write, or None when it would not outlive this run."""
    try:
        command = mcp_setup.gflow_command()
    except ConfigurationError:
        return None
    return command if os.path.isabs(command) else None


def _summarize(report: _Report, doctor: int, code: int) -> None:
    click.echo(f"\nSummary: gflow-cli {__version__} is installed.")
    if doctor not in (0, _INTERRUPTED):
        what = "has findings, listed above" if doctor == 33 else "failed"
        report.failed.append(f"gflow doctor {what} (exit {doctor}). Check again: gflow doctor")
    rows = [("Done", report.done), ("Skipped", report.skipped), ("Needs attention", report.failed)]
    for label, items in rows:
        for item in items:
            click.echo(f"  {label}: {item}")
    if code == 0:
        click.echo("Setup finished. Run `gflow setup` again at any time.")
