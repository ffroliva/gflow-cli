"""Interactive commands sharing one owner-approved Chrome connection."""

from __future__ import annotations

import asyncio
import shlex
from dataclasses import dataclass

import click

from gflow_cli._cli_helpers import spends_credits
from gflow_cli.chrome_devtools_mcp import (
    call_tool,
    chrome_session,
    persistent_chrome_session,
    run_chrome,
)
from gflow_cli.cli_chrome_accounts import discover_accounts

_COMMANDS = {
    ("auth", "chrome-list"),
    ("video", "chrome-check"),
    ("video", "chrome-i2v"),
    ("image", "chrome-t2i"),
}


@dataclass
class ProjectSelection:
    account: str | None = None
    url: str | None = None


def _choose_project(
    state: ProjectSelection, account: str | None = None, url: str | None = None
) -> bool:
    try:
        rows = run_chrome(asyncio.wait_for(discover_accounts(), timeout=30))
    except Exception as exc:
        click.echo(f"Could not inspect open Flow projects: {exc}", err=True)
        return False
    choices = [
        (a, u) for a, u in rows if a and (not account or a == account) and (not url or u == url)
    ]
    if not choices:
        click.echo(
            "No matching Flow project with a visible account. Open its project tab and try again.",
            err=True,
        )
        return False
    for index, (candidate, project) in enumerate(choices, 1):
        click.echo(f"{index}. {candidate}  {project}")
    selected = (
        1
        if len(choices) == 1
        else click.prompt("Choose a project", type=click.IntRange(1, len(choices)))
    )
    state.account, state.url = choices[selected - 1]
    return True


def _option(args: list[str], name: str) -> str | None:
    for index, arg in enumerate(args):
        if arg == name:
            return args[index + 1] if index + 1 < len(args) else None
        if arg.startswith(name + "="):
            return arg.split("=", 1)[1]
    return None


def _apply_selection(args: list[str], state: ProjectSelection) -> bool:
    url, account = _option(args, "--project-url"), _option(args, "--account")
    if url and account:
        return True
    if not (
        state.url
        and state.account
        and (not url or state.url == url)
        and (not account or state.account == account)
    ) and not _choose_project(state, account, url):
        return False
    if not url:
        args.extend(["--project-url", state.url or ""])
    if not account:
        args.extend(["--account", state.account or ""])
    return True


def _dispatch(line: str, state: ProjectSelection | None = None) -> bool:
    try:
        args = shlex.split(line)
    except ValueError as exc:
        click.echo(f"Invalid command: {exc}", err=True)
        return True
    if not args:
        return True
    if args in (["exit"], ["quit"]):
        return False
    state = state or ProjectSelection()
    if args == ["project"]:
        _choose_project(state)
        return True
    if args[0] == "gflow":
        args = args[1:]
    if len(args) < 2 or tuple(args[:2]) not in _COMMANDS:
        click.echo("Use a Chrome command, project, or exit.", err=True)
        return True
    if (
        tuple(args[:2]) in {("image", "chrome-t2i"), ("video", "chrome-i2v")}
        and "--help" not in args
        and not _apply_selection(args, state)
    ):
        return True
    from gflow_cli.cli import main

    try:
        main.main(args=args, prog_name="gflow", standalone_mode=False)
    except click.ClickException as exc:
        exc.show()
    except click.Abort:
        click.echo("Aborted.", err=True)
    return True


async def interactive_session() -> None:
    async with persistent_chrome_session():
        async with chrome_session() as session:
            await call_tool(session, "list_pages", {})
        click.echo(
            "Chrome connected. Enter Chrome commands; type project to choose or exit to disconnect."
        )
        state = ProjectSelection()
        while True:
            try:
                line = await asyncio.to_thread(input, "gflow-chrome> ")
            except EOFError:
                break
            if not await asyncio.to_thread(_dispatch, line, state):
                break


@spends_credits(False)
@click.command("chrome-session")
def chrome_session_command() -> None:
    """Keep one approved Chrome connection for multiple interactive commands."""
    try:
        asyncio.run(interactive_session())
    except KeyboardInterrupt:
        click.echo("\nChrome session closed.")
    except Exception as exc:
        raise click.ClickException(str(exc)) from exc
