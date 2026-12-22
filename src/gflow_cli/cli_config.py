"""``gflow config`` — read and change gflow's settings in the dotenv files it loads (#1726).

Settings that live in another store are delegated to the command that owns it:
``GFLOW_CLI_PROFILE`` to ``gflow auth use`` and ``GFLOW_CLI_TELEMETRY`` to
``gflow telemetry on|off``, so both doors write the same state with the same output.
"""

from __future__ import annotations

import contextlib
import re
import shlex
import subprocess
import sys
from collections.abc import Generator
from typing import NoReturn

import click
import structlog
from pydantic import ValidationError

from gflow_cli import dotenv_file, json_output
from gflow_cli._cli_helpers import (
    _handle_gflow_error,  # pyright: ignore[reportPrivateUsage]
    output_format_option,
    spends_credits,
)
from gflow_cli.config import explicit_env_file
from gflow_cli.errors import ConfigurationError, GFlowError, exit_code_for
from gflow_cli.services import config_store
from gflow_cli.services.config_keys import lookup, suggest
from gflow_cli.services.config_store import ConfigUsageError, Entry

_TELEMETRY_ON = ("on", "1", "true", "yes")
_TELEMETRY_OFF = ("off", "0", "false", "no")


@contextlib.contextmanager
def _errors(command: str, *, as_json: bool = False) -> Generator[None]:
    """Refusals exit 2 as usage errors; file problems exit with their Problem Details code."""
    try:
        yield
    except ConfigUsageError as exc:
        raise click.UsageError(str(exc)) from None
    except GFlowError as exc:
        if as_json:
            json_output.emit(json_output.error_payload(exc))
            sys.exit(json_output.exit_code_for(exc))
        sys.exit(_handle_gflow_error(exc, cli_command=f"config {command}", stderr=True))


@contextlib.contextmanager
def _delegated_store(store: str) -> Generator[None]:
    """A delegated store reads the .env files, which a bad value or byte stops (exit 11)."""
    try:
        yield
    except (ValidationError, UnicodeDecodeError):
        raise ConfigurationError(
            f"a .env file holds a value gflow cannot read, and {store} reads those files",
            remediation_hint="Find it with `gflow config list --show-origin`; fix or unset it.",
        ) from None


def _echo_notes(entries: list[Entry]) -> None:
    for e in entries:
        if e.note:
            click.echo(f"{e.key}: {e.note}", err=True)


def _where(e: Entry) -> str:
    return e.path or e.origin


def _line(e: Entry) -> str:
    """``KEY=value`` as stored; what applies for a key left unset or set by a deprecated key."""
    if e.via is not None:
        return f"{e.key}={e.effective}   (from {e.via})"
    return f"{e.key}={(e.value if e.state == 'set' else e.effective) or ''}"


def _count_line(set_keys: int, unknown: int, *, include_unset: bool) -> str:
    defaults = config_store.canonical_count() - set_keys
    keys = "key" if set_keys == 1 else "keys"
    use = "key uses its default" if defaults == 1 else "keys use their defaults"
    line = f"{set_keys} {keys} set, {unknown} unknown; {defaults} {use}"
    return line if include_unset else f"{line} (gflow config list --all)"


@spends_credits(False)
@click.group("config")
def config() -> None:
    """Read and change gflow's settings in the .env files it loads."""


@spends_credits(False)
@config.command("list")
@click.option("--show-origin", is_flag=True, help="Prefix each setting with where it comes from.")
@click.option("--all", "include_unset", is_flag=True, help="Include keys left at their default.")
@output_format_option(allow_id=False)
def list_cmd(show_origin: bool, include_unset: bool, as_json: bool, output_format: str) -> None:
    """List the settings gflow uses, then the unknown GFLOW_* keys by name and file."""
    with _errors("list", as_json=as_json):
        if as_json:
            json_output.emit(
                config_store.as_json(show_origin=show_origin, include_unset=include_unset)
            )
            return
        found = config_store.entries(include_unset=include_unset)
        unknown = config_store.unknown_keys()
    for e in found:
        line = _line(e)
        click.echo(f"{_where(e)}\t{line}" if show_origin else line)
    _echo_notes(found)
    if unknown:
        click.echo("\nunknown:")
        for key, path in unknown:
            click.echo(f"  {key}\t{path}")
    if found or unknown:
        click.echo()
    set_keys = sum(e.state == "set" for e in found)
    click.echo(_count_line(set_keys, len(unknown), include_unset=include_unset))


@spends_credits(False)
@config.command("get")
@click.argument("key")
@click.option("--show-origin", is_flag=True, help="Prefix the value with where it comes from.")
@output_format_option(allow_id=False)
def get_cmd(key: str, show_origin: bool, as_json: bool, output_format: str) -> None:
    """Print the value gflow uses for KEY; exit 1, printing nothing, when no value applies.

    With --json, exit 0 and report `effective: null` instead.
    """
    with _errors("get", as_json=as_json):
        e = config_store.get(key)
    if as_json:  # always the same fields, so a reader never guesses which are missing
        json_output.emit(config_store.row(e, show_origin=True))
        return
    if e.effective is not None:
        click.echo(f"{_where(e)}\t{e.effective}" if show_origin else e.effective)
    if e.note:
        click.echo(f"note: {e.note}", err=True)
    if e.effective is None:
        sys.exit(1)


def _rotate_advice(key: str) -> str:
    return (
        "a secret on the command line is now in your shell history: rotate it, then use "
        f"`gflow config set {key}` or `--stdin`"
    )


_DEDICATED = {
    "profile": ("GFLOW_CLI_PROFILE", "gflow auth use NAME", "config.toml"),
    "telemetry": ("GFLOW_CLI_TELEMETRY", "gflow telemetry on|off", "the telemetry state files"),
}


def _read_value(
    key: str,
    value: str | None,
    *,
    from_stdin: bool,
    sensitive: bool,
    delegation: str | None = None,
) -> str:
    if value is not None:
        if sensitive:  # checked before --stdin so the rotate advice is never lost
            raise click.UsageError(_rotate_advice(key))
        if from_stdin:
            raise click.UsageError("give VALUE or --stdin, not both")
        return value
    if from_stdin:
        return _read_stdin(key, delegation)
    if _stdin_is_a_terminal():
        return click.prompt(key, hide_input=sensitive)
    raise click.UsageError(f"no value for {key}: give VALUE, or pipe it in with --stdin")


def _read_stdin(key: str, delegation: str | None) -> str:
    try:
        text = sys.stdin.buffer.read().decode("utf-8-sig")
    except UnicodeDecodeError:
        raise click.UsageError("--stdin must be UTF-8 text") from None
    text = text.removesuffix("\r\n") if text.endswith("\r\n") else text.removesuffix("\n")
    if not text:
        remedy = (
            f"set it with `{_DEDICATED[delegation][1]}`"
            if delegation
            else f"to remove {key}, run `gflow config unset {key}`"
        )
        raise click.UsageError(f"--stdin sent no value; {remedy}")
    return text


def _stdin_is_a_terminal() -> bool:
    return sys.stdin.isatty()


def _refuse_local(key: str, local: bool) -> None:
    if local:
        raise click.UsageError(f"{key} is kept in a machine-wide store: drop --local")


@spends_credits(False)
@config.command("set")
@click.argument("key")
@click.argument("value", required=False)
@click.option(
    "--local",
    is_flag=True,
    help="Write ./.env (or --env-file / GFLOW_CLI_ENV_FILE) instead of <home>/.env.",
)
@click.option("--stdin", "from_stdin", is_flag=True, help="Read the value from standard input.")
@click.pass_context
def set_cmd(ctx: click.Context, key: str, value: str | None, local: bool, from_stdin: bool) -> None:
    """Set KEY in <home>/.env (or ./.env with --local). Secrets: omit VALUE or use --stdin."""
    spec = lookup(key)
    name = key.upper()
    if spec is None:  # refused before any value is asked for, as config_store words it
        hint = suggest(key)
        message = f"unknown key {name}" + (f"; did you mean {hint}?" if hint else "")
        hinted = lookup(hint) if hint else None
        if value is not None and hinted is not None and hinted.sensitive:
            message += f" {_rotate_advice(hinted.name)}"
        raise click.UsageError(message)
    if spec.delegation is not None:
        _refuse_local(spec.name, local)
    else:
        with _errors("set"):
            config_store.check_settable(key, local=local)
    raw = _read_value(
        name,
        value,
        from_stdin=from_stdin,
        sensitive=spec.sensitive,
        delegation=spec.delegation,
    )
    if spec.delegation is not None:
        if spec.delegation == "profile":
            from gflow_cli.cli import auth_use

            with _errors("set"), _delegated_store("the profile store"):
                ctx.invoke(auth_use, name=raw)
            return
        with _errors("set"), _delegated_store("the telemetry store"):
            _set_telemetry(ctx, raw)
        return
    with _errors("set"):
        warnings = config_store.set_value(key, raw, local=local)
    for warning in warnings:
        click.echo(f"warning: {warning}", err=True)


def _set_telemetry(ctx: click.Context, raw: str) -> None:
    from gflow_cli import cli_telemetry

    choice = raw.strip().lower()
    if choice in _TELEMETRY_ON:
        ctx.invoke(cli_telemetry.on_cmd)
    elif choice in _TELEMETRY_OFF:
        ctx.invoke(cli_telemetry.off_cmd, delete=False)
    else:
        raise click.UsageError("GFLOW_CLI_TELEMETRY takes on or off")


@spends_credits(False)
@config.command("unset")
@click.argument("key")
@click.option(
    "--local",
    is_flag=True,
    help="Remove it from ./.env (or --env-file / GFLOW_CLI_ENV_FILE) instead of <home>/.env.",
)
def unset_cmd(key: str, local: bool) -> None:
    """Remove every spelling of KEY from <home>/.env (or ./.env with --local)."""
    spec = lookup(key)
    if spec is not None and spec.delegation is not None:
        _refuse_local(spec.name, local)
        name, command, store = _DEDICATED[spec.delegation]
        raise click.UsageError(
            f"{name} is managed by `{command}`; it is stored in {store} and has no unset"
        )
    if spec is None:
        with _errors("unset"):
            removed, path = config_store.unset_unknown(key, local=local)
            still = [p for k, p in config_store.unknown_keys() if k.upper() == removed.upper()]
        click.echo(f"removed {removed} from {path}")
        for other in still:
            click.echo(f"warning: {removed} is still in {other}", err=True)
        return
    with _errors("unset"):
        warnings = config_store.unset_value(key, local=local)
    for warning in warnings:
        click.echo(f"warning: {warning}", err=True)


@spends_credits(False)
@config.command("path")
@click.option(
    "--local",
    is_flag=True,
    help="Print ./.env (or --env-file / GFLOW_CLI_ENV_FILE) instead of <home>/.env.",
)
def path_cmd(local: bool) -> None:
    """Print the file `gflow config set` writes."""
    with _errors("path"):
        # The home is resolved from ./.env too: read it first so a bad file exits 11.
        dotenv_file.read(config_store.local_env_path())
        home_path, local_path = config_store.env_paths()
        click.echo(local_path if local else home_path)


# --- the start-up error (#1735 item 3) ---------------------------------------------------------

_FIND_IT = "Find it with `gflow config list --show-origin`, then fix or unset it."


def exit_on_invalid_settings(exc: ValidationError, *, as_json: bool, command: str) -> NoReturn:
    """A value that stops every command but this one: name it, its source and its repair (exit 11).

    The text goes to stderr: stdout carries command output, and the MCP protocol under
    ``gflow mcp run``. The value is masked like everywhere in ``gflow config``.
    """
    from gflow_cli.error_docs import cli_docs_pointer
    from gflow_cli.observability import configure_logging, emit_error_event

    bad = config_store.describe_invalid(exc)
    fix, restore = _repairs(bad)
    where = "the environment" if bad.path is None else str(bad.path)
    key = bad.key or (bad.spec.name if bad.spec else None)  # no source: the canonical name
    head = f"{key}={bad.shown} in {where}: " if bad.origin else f"{key}: " if key else ""
    error = ConfigurationError(f"{head}{bad.reason}", remediation_hint=restore)
    configure_logging()  # defaults: the settings that would configure it are the broken ones
    emit_error_event(structlog.get_logger(__name__), error, cli_command=command)
    if as_json:
        payload = json_output.error_payload(error)
        origin = None if bad.origin is None else str(bad.path or "env")
        payload["error"].update(key=key, origin=origin)
        json_output.emit(payload)
    else:
        for line in (*_headline(bad), *fix, f"Docs: {cli_docs_pointer(error.problem_type)}"):
            click.echo(line, err=True)
    sys.exit(exit_code_for(error))


def _headline(bad: config_store.InvalidValue) -> tuple[str, ...]:
    title = ConfigurationError.title
    if bad.origin is None:
        subject = f"{bad.spec.name}: " if bad.spec else ""
        return (f"{title}: {subject}{bad.reason}",)
    where = "the environment" if bad.path is None else f"{bad.origin} ({bad.path})"
    return (f"{title}: {bad.key}={bad.shown} in {where}:", f"  {bad.reason}")


_WIN_SAFE_ARG = re.compile(r"[A-Za-z0-9_./:\\-]+")


def _quote_arg(value: str) -> str:
    """Quote a path for repair commands across POSIX and Windows shells."""
    if sys.platform != "win32":
        return shlex.quote(value)
    if _WIN_SAFE_ARG.fullmatch(value):
        return value
    if "$" not in value and "`" not in value and '"' not in value:
        return f'"{value}"'
    return subprocess.list2cmdline([value])


def _repairs(bad: config_store.InvalidValue) -> tuple[tuple[str, ...], str]:
    """The text lines that repair *bad*, and the one command that restores the default."""
    if bad.spec is None or bad.origin is None:
        return (f"-> {_FIND_IT}",), _FIND_IT
    if bad.path is None:
        restore = f"unset {bad.key} in your shell environment"
        return (f"-> Fix it: {restore}",), restore
    local_flag = " --local" if bad.origin in ("./.env", "env-file") else ""
    explicit = explicit_env_file()
    env_flag = f" --env-file {_quote_arg(str(explicit.absolute()))}" if explicit is not None else ""
    flag = f"{local_flag}{env_flag}"
    restore = f"gflow config unset {bad.spec.name}{flag}"
    if bad.spec.deprecated_by is not None:  # `set` refuses a deprecated key
        return (f"-> Fix it: {restore}",), restore
    change = f"gflow config set {bad.spec.name} <value>{flag}"
    return (f"-> Fix it: {change}", f"   or use the default: {restore}"), restore
