"""CLI entry point — Click app exposing the gflow commands."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import uuid
from typing import Any, NoReturn

import click
import structlog
from pydantic import ValidationError as PydanticValidationError
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from gflow_cli import (
    __version__,
    cli_idempotency,
    json_output,
    profile_store,
    telemetry,
    telemetry_upload,
)
from gflow_cli import auth as auth_mod
from gflow_cli._cli_helpers import (
    OutputFormat,
    _handle_gflow_error,  # pyright: ignore[reportPrivateUsage]
    _handle_unhandled_error,  # pyright: ignore[reportPrivateUsage]
    _resolve_profile,
    command_tree,
    help_json_path,
    output_format_option,
    spends_credits,
    wants_json_output,
)
from gflow_cli.cli_audio import audio as _audio_group
from gflow_cli.cli_auth_upload_terms import accept_upload_terms as _accept_upload_terms
from gflow_cli.cli_auth_upload_terms import is_interactive_terminal
from gflow_cli.cli_cancel import cancel as _cancel_command
from gflow_cli.cli_capabilities import capabilities as _capabilities_command
from gflow_cli.cli_character import character as _character_group
from gflow_cli.cli_collections import collection_group as _collection_group
from gflow_cli.cli_config import config as _config_group
from gflow_cli.cli_credits import credits as _credits_group
from gflow_cli.cli_data import data as _data_group
from gflow_cli.cli_data import register_catalog_aliases
from gflow_cli.cli_docs import docs as _docs_command
from gflow_cli.cli_doctor import doctor as _doctor_command
from gflow_cli.cli_feedback import feedback as _feedback_command
from gflow_cli.cli_gen import image_gen as _image_gen_command
from gflow_cli.cli_gen import video_gen as _video_gen_command
from gflow_cli.cli_image import image as _image_group
from gflow_cli.cli_image_pptx import pptx as _image_pptx_command
from gflow_cli.cli_instructions import instructions as _instructions_group
from gflow_cli.cli_logs import logs as _logs_group
from gflow_cli.cli_media import media as _media_group
from gflow_cli.cli_models import models as _models_command
from gflow_cli.cli_movie import movie as _movie_group
from gflow_cli.cli_project import project as _project_group
from gflow_cli.cli_reconcile import reconcile as _reconcile_command
from gflow_cli.cli_request_key import request_key as _request_key_command
from gflow_cli.cli_run import run as _run_command
from gflow_cli.cli_scene import scene as _scene_group
from gflow_cli.cli_setup import setup as _setup_command
from gflow_cli.cli_telemetry import telemetry as _telemetry_group
from gflow_cli.cli_tools import tools as _tools_group
from gflow_cli.cli_update import update as _update_command
from gflow_cli.cli_video import video as _video_group
from gflow_cli.cli_voice import voice as _voice_group
from gflow_cli.config import (
    env_file_override,
    get_settings,
    set_env_file,
    warn_if_removed_gemini_key_set,
)
from gflow_cli.errors import ConfigurationError, exit_code_for
from gflow_cli.observability import (
    DEBUG_LEVEL,
    configure_logging,
    tolerate_a_dead_stderr,
)
from gflow_cli.update_check import UpdateNotice, maybe_notify_update

logger = structlog.get_logger(__name__)
console = Console()


def _stderr_is_terminal() -> bool:
    # The literal gate the docs promise ("one line when piped"). Rich's own
    # `is_terminal` says True under FORCE_COLOR even when piped, which would
    # put a 6-line panel into a `2>&1 | jq` stream.
    return sys.stderr.isatty()


def _start_telemetry(subcommand: str | None) -> None:
    """Show the one-time notice and start the weekly upload, where the command allows it."""
    if not subcommand or subcommand in ("telemetry", "config"):
        return
    if sys.argv[1:3] not in (["auth", "login"], ["mcp", "setup"]):
        telemetry.maybe_show_notice()
    # The detached uploader runs this install's python.exe, which `update` refuses on.
    if subcommand != "update":
        telemetry_upload.maybe_upload()


def _print_update_notice(notice: UpdateNotice) -> None:
    """Claude-Code-style banner on stderr when it is a terminal; the one-line
    form when piped, so a log file or a `2>&1 | jq` stays one line per event.
    Rich substitutes ASCII box glyphs where the console codec cannot draw
    them (Windows cp1252), so this is safe without PYTHONUTF8."""
    if not _stderr_is_terminal():
        click.secho(notice.text, err=True, fg="yellow")
        return
    # `latest` is a PyPI-fetched string; fetch_latest() admits only version
    # characters, and escape() keeps a stray `[` from becoming Rich markup.
    latest, installed = escape(notice.latest), escape(notice.installed)
    if notice.needs_python is not None:
        # `gflow update` cannot install this release here; say what can.
        action = (
            f"It needs Python {escape(notice.needs_python)}; this install runs another.\n"
            "Run [bold cyan]gflow update --check[/bold cyan] to see how to reinstall.\n"
        )
    else:
        action = "Run [bold cyan]gflow update[/bold cyan] to upgrade.\n"
    body = (
        f"[bold]gflow-cli {latest}[/bold] is available (installed {installed}).\n"
        f"{action}"
        f"[dim]Release notes: {escape(notice.release_url)}\n"
        "Set GFLOW_CLI_UPDATE_CHECK=0 to silence this notice.[/dim]"
    )
    Console(stderr=True).print(
        Panel(body, title="Update available", border_style="yellow", expand=False)
    )


def _default_marker_glyph(encoding: str | None) -> str:
    """Return a default-profile marker glyph safe to render on `encoding`.

    Falls back to ASCII ``*`` when the console codec cannot encode ``●``
    (e.g. Windows ``cp1252`` PowerShell / cmd default). See issue #82.
    """
    if not encoding:
        return "*"
    try:
        "●".encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return "*"
    return "●"


def _profile_name_from_account(account: str) -> str | None:
    """Derive a filesystem-safe profile name from a Google account email.

    Takes the local-part (before ``@``), replaces every run of characters
    outside ``[A-Za-z0-9_-]`` with a single ``-``, and trims leading/trailing
    ``-``. Returns ``None`` when nothing usable remains so the caller keeps the
    existing name. The result always satisfies
    ``profile_store._SAFE_PROFILE_NAME_RE``; without this, dotted/aliased emails
    (``flavio.oliva@``, ``user+flow@``) would make ``rename_profile`` raise.
    """
    local_part = account.split("@", 1)[0]
    slug = re.sub(r"[^\w\-]+", "-", local_part).strip("-")[:128]
    return slug or None


def _render_profiles_table(profiles: list[profile_store.ProfileMeta]) -> None:
    """Pretty-print the profile inventory."""
    if not profiles:
        console.print("[yellow]No profiles found.[/yellow]")
        return
    root = auth_mod.default_profile_root()
    console.print(f"\n[bold]Profiles in[/bold] {root}\n")
    marker_glyph = _default_marker_glyph(getattr(sys.stdout, "encoding", None))
    table = Table(show_header=True, header_style="bold cyan")
    table.add_column("Default", justify="center")
    table.add_column("Name", style="bold")
    table.add_column("Google account")
    table.add_column("Session")
    table.add_column("Last used (UTC)")
    table.add_column("Profile dir", overflow="fold")
    for p in profiles:
        marker = f"[bold green]{marker_glyph}[/bold green]" if p.is_default else ""
        account = p.google_account or "unknown"
        session = "[green]present[/green]" if p.cookies_present else "[red]missing[/red]"
        last = p.last_used_at.strftime("%Y-%m-%d %H:%M:%S") if p.last_used_at else "-"
        table.add_row(marker, p.name, account, session, last, str(p.profile_dir))
    console.print(table)
    console.print("\nUse [bold]gflow auth use <name>[/bold] to set the default profile.")
    console.print(
        "Use [bold]gflow auth login --profile <name>[/bold] to add or refresh a profile.\n",
    )


def _takes_value(option: click.Option) -> bool:
    return not option.is_flag and not option.count and bool(option.nargs)


def _option_width(cmd: click.Command, arg: str) -> int:
    """How many tokens the option *arg* takes on *cmd*, itself included."""
    options = [p for p in cmd.params if isinstance(p, click.Option)]
    name = arg.split("=", 1)[0]
    exact = next((o for o in options if name in (*o.opts, *o.secondary_opts)), None)
    if exact is not None:
        return exact.nargs + 1 if _takes_value(exact) and "=" not in arg else 1
    return 1 if name.startswith("--") else _cluster_width(options, arg)


def _cluster_width(options: list[click.Option], arg: str) -> int:
    """The width of joined short options: only a last letter that takes a value reads on."""
    for pos, letter in enumerate(arg[1:], start=2):
        option = next((o for o in options if f"-{letter}" in o.opts), None)
        if option is not None and _takes_value(option):
            return 1 if arg[pos:] else option.nargs + 1
    return 1


def _global_width(root: click.Group, current: click.Command, args: list[str], i: int) -> int:
    """How many tokens the global option at *i* takes, or 0 when it is not one."""
    arg = args[i]
    if arg == "--env-file":
        if i + 1 >= len(args):  # in front, it would take the command's name as its path
            raise click.BadOptionUsage(arg, "Option '--env-file' requires an argument.")
        return 2
    if arg.startswith("--env-file="):
        return 1
    if arg == "--idempotency-key":
        if i + 1 >= len(args):  # in front, it would take the command's name as its key
            raise click.BadOptionUsage(arg, "Option '--idempotency-key' requires an argument.")
        return 2
    if arg.startswith("--idempotency-key="):
        return 1
    if arg not in ("-v", "--verbose"):
        return 0
    own = any({"-v", "--verbose"} & {*p.opts} for p in current.params)
    return 1 if current is root or not own else 0


def hoist_global_options(root: click.Group, args: list[str]) -> list[str]:
    """Accept global options before or after subcommands, respecting option widths (#2084)."""
    end = args.index("--") if "--" in args else len(args)
    head, tail = args[:end], args[end:]
    hoisted: list[str] = []
    rest: list[str] = []
    current: click.Command = root
    i = 0
    while i < end:
        arg = head[i]
        width = _global_width(root, current, head, i)
        target = hoisted if width else rest
        if not width:
            width = _option_width(current, arg) if arg.startswith("-") else 1
            if isinstance(current, click.Group):
                current = current.commands.get(arg, current)
        target.extend(head[i : i + width])
        i += width
    return [*hoisted, *rest, *tail]


class _RootGroup(telemetry.CountingGroup):
    """Answers ``--help --json`` anywhere in the tree before Click's eager --help prints."""

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        # Shell completion parses resiliently; like Click's own --help, stay out of it.
        if ctx.resilient_parsing:
            return super().parse_args(ctx, args)
        hoisted = hoist_global_options(self, list(args))
        path = help_json_path(self, hoisted)
        if path is not None:
            tree = command_tree(self, path)
            if tree["commands"]:  # a hidden-only prefix falls through to Click's usage error
                json_output.emit(tree)
                ctx.exit(0)
        return super().parse_args(ctx, hoisted)

    def invoke(self, ctx: click.Context) -> object:
        previous = env_file_override()
        try:
            return super().invoke(ctx)
        finally:
            cli_idempotency.clear()
            if env_file_override() != previous:
                set_env_file(previous)
                telemetry.killed.cache_clear()


def _exit_on_config_error(ctx: click.Context, exc: ConfigurationError) -> NoReturn:
    """Emit a start-up ``ConfigurationError`` (e.g. bad ``--env-file``) and exit 11."""
    args = ctx.meta.get(telemetry.ARGV_META, [])
    if wants_json_output(main, args):
        json_output.emit(json_output.error_payload(exc))
        sys.exit(exit_code_for(exc))
    sys.exit(_handle_gflow_error(exc, cli_command=telemetry.command_name(main, args), stderr=True))


def _exit_on_invalid_settings(ctx: click.Context, exc: PydanticValidationError) -> NoReturn:
    """A bad GFLOW_CLI_* value fails as a config error (exit 11), not a pydantic traceback."""
    from gflow_cli.cli_config import exit_on_invalid_settings

    args = ctx.meta.get(telemetry.ARGV_META, [])
    exit_on_invalid_settings(
        exc, as_json=wants_json_output(main, args), command=telemetry.command_name(main, args)
    )


def _apply_env_file_option(ctx: click.Context, env_file: str | None) -> None:
    if env_file is None:
        return
    if not env_file.strip():
        _exit_on_config_error(
            ctx,
            ConfigurationError(
                "Env file path cannot be empty.",
                remediation_hint="Pass a readable .env file path to --env-file.",
            ),
        )
    set_env_file(env_file)
    telemetry.killed.cache_clear()


def _bootstrap_settings_and_logging(ctx: click.Context) -> None:
    try:
        settings = get_settings()
        configure_logging(settings.log_format, settings.log_level)
    except ConfigurationError as exc:
        configure_logging()
        _exit_on_config_error(ctx, exc)
    except (PydanticValidationError, UnicodeDecodeError) as exc:
        # `gflow config` reads the files itself, so it can show and repair the value
        # that stops every other command; it runs with the default logging.
        if ctx.invoked_subcommand != "config":
            if isinstance(exc, UnicodeDecodeError):
                raise
            _exit_on_invalid_settings(ctx, exc)
        configure_logging()


@click.group(cls=_RootGroup)
@click.version_option(__version__, "-V", "--version")
@click.option("--verbose", "-v", is_flag=True, help="Verbose logging.")
@click.option(
    "--env-file",
    "env_file",
    type=str,
    default=None,
    help="Load this .env file instead of ./.env (overrides GFLOW_CLI_ENV_FILE).",
)
@click.option(
    "--idempotency-key",
    "idempotency_key",
    type=str,
    default=None,
    help=(
        "Repeat a single-request generation safely: an earlier call with this key returns "
        "its recorded outcome and submits nothing (same arguments and profile)."
    ),
)
@click.pass_context
def main(
    ctx: click.Context, verbose: bool, env_file: str | None, idempotency_key: str | None
) -> None:
    """gflow — drive Google Flow Veo I2V from the terminal."""
    # Process-boundary bootstrap. Order matters:
    # 1. bind_contextvars() attaches process-scoped fields that flow through
    #    every event emitted in this invocation, the start-up config error's
    #    included, so it runs first. We bind these ONLY here — binding inside
    #    async tasks risks cross-task leakage (spec C6).
    # 2. configure_logging() installs structlog processors (TTY-aware renderer,
    #    exception formatters that omit frame locals, etc.).
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        cli_version=__version__,
        correlation_id=str(uuid.uuid4()),
    )
    # An MCP host can close its end of stderr. Before anything writes to it.
    if ctx.invoked_subcommand == "mcp":
        tolerate_a_dead_stderr()
    _apply_env_file_option(ctx, env_file)
    _bootstrap_settings_and_logging(ctx)
    if idempotency_key is not None:
        argv = ctx.meta.get(telemetry.ARGV_META, [])
        cli_idempotency.activate(idempotency_key, argv)
        cli_idempotency.check_invocation(argv, idempotency_key)
    if verbose:
        # Lower the structlog filter to DEBUG. We DO NOT call
        # `logging.basicConfig` — structlog owns logging in v0.4+. The
        # `DEBUG_LEVEL` constant is defined in `observability.py` so this
        # module doesn't need to `import logging` solely for one constant.
        structlog.configure(
            wrapper_class=structlog.make_filtering_bound_logger(DEBUG_LEVEL),
        )
    # GFLOW_CLI_GEMINI_API_KEY was removed in v0.46.0 and is not forwarded. The
    # prompt tools never raise, so an unmigrated user would otherwise see no
    # error at all — just silently un-rewritten prompts on full-price
    # generations. config.py also emits a DeprecationWarning for library/MCP
    # consumers; this stderr line is what a CLI user actually sees, since
    # DeprecationWarning is hidden by default and structlog may be JSON-piped.
    if warn_if_removed_gemini_key_set():
        click.secho(
            "warning: GFLOW_CLI_GEMINI_API_KEY is no longer read. Set "
            "GFLOW_CLI_LLM_API_KEY instead (your existing key still works "
            "against the default endpoint) — until then --tool leaves prompts "
            "unchanged. See docs/CONFIGURATION.md.",
            err=True,
            fg="yellow",
        )
    # #479: once-a-day PyPI update notice. Best-effort and cache-served — it
    # never blocks (a stale cache refreshes on a daemon thread for the next
    # run) and never raises; stderr so piped/JSON stdout stays clean.
    # #1163: never show the cached banner on `gflow update` (or `gflow update --check`),
    # which does its own live PyPI query and would contradict the result.
    if ctx.invoked_subcommand != "update":
        update_notice = maybe_notify_update()
        if update_notice:
            _print_update_notice(update_notice)
    _start_telemetry(ctx.invoked_subcommand)
    ctx.ensure_object(dict)


# --- auth -------------------------------------------------------------------


@spends_credits(False)
@main.group(invoke_without_command=True)
@click.pass_context
def auth(ctx: click.Context) -> None:
    """Manage Google sessions for Flow.

    Bare `gflow auth` shows the profile inventory. If no profiles exist yet,
    it kicks off `gflow auth login` automatically.
    """
    if ctx.invoked_subcommand is not None:
        return
    profiles = profile_store.list_profiles()
    if not profiles:
        console.print("[yellow]No profiles found.[/yellow] Launching first-time login...\n")
        ctx.invoke(auth_login)
        return
    _render_profiles_table(profiles)


def _maybe_rename_first_profile(
    profile: str | None,
    profiles: list[profile_store.ProfileMeta],
) -> list[profile_store.ProfileMeta]:
    """Auto-rename an opaque 'default' profile to the email local-part on first login.

    Only fires when no explicit ``--profile`` was given, there is exactly one
    profile, it is still named ``"default"``, and a google_account is present.
    Returns the (possibly refreshed) profiles list.
    """
    if not (
        profile is None
        and len(profiles) == 1
        and profiles[0].name == "default"
        and profiles[0].google_account
    ):
        return profiles
    local_part = _profile_name_from_account(profiles[0].google_account)
    if not local_part or local_part == "default":
        return profiles
    try:
        profile_store.rename_profile("default", local_part)
        profiles = profile_store.list_profiles()
        console.print(
            f"[dim]Renamed profile from [bold]default[/bold] to "
            f"[bold]{local_part}[/bold] (derived from Google account).[/dim]",
        )
    except FileExistsError:
        console.print(
            f"[dim]Profile [bold]{local_part}[/bold] already exists — "
            "keeping name [bold]default[/bold].[/dim]",
        )
    return profiles


def _login_profile_name(profile: str | None) -> str:
    """The profile `auth login` writes to; exits on the name Gemini history is kept under."""
    from gflow_cli.errors import ConfigurationError, exit_code_for
    from gflow_cli.services.image_ports import is_reserved_profile_dir

    name = profile or _resolve_or_prompt(default_for_first_run="default")
    if is_reserved_profile_dir(get_settings().profile_subdir(name)):
        error = ConfigurationError(
            detail=f"'{name}' is reserved for Gemini API history. Choose another profile name."
        )
        console.print(f"[red]{escape(str(error))}[/red]")
        sys.exit(exit_code_for(error))
    return name


@spends_credits(False)
@auth.command("login")
@click.option(
    "--profile",
    default=None,
    help="Profile name. Defaults to the resolved default (env > config > auto).",
)
@click.option(
    "--browser",
    default=None,
    type=click.Choice(["auto", "chrome", "internal"], case_sensitive=False),
    help="Browser strategy for login. 'chrome' bypasses Google secure blocks.",
    envvar="GFLOW_CLI_AUTH_BROWSER",
)
@click.option(
    "--account",
    default=None,
    help="Assert that login authenticates as this exact Google account (email address).",
)
@click.option(
    "--music",
    is_flag=True,
    default=False,
    help="Sign in to Google Flow Music (www.flowmusic.app) in this profile.",
)
def auth_login(
    profile: str | None,
    browser: str | None,
    account: str | None = None,
    music: bool = False,
) -> None:
    """One-time interactive sign-in. Opens a browser window."""
    from gflow_cli.errors import GFlowError, exit_code_for

    if music and account:
        raise click.UsageError("--account cannot be combined with --music.")

    name = _login_profile_name(profile)
    # Resolve browser strategy: CLI > Env > auto
    selected_browser = browser or "auto"
    _announce_login_browser(selected_browser)

    if music:
        _run_music_login(name, selected_browser)
        return

    try:
        pdir = asyncio.run(auth_mod.login(name, browser=selected_browser))
        # #773: an --account assertion, else the account a marked profile still requires.
        required = account.strip() if account else profile_store.read_account_mismatch(pdir)
        if required is not None:
            from gflow_cli.errors import FlowAccountChooserError

            actual_account = profile_store.read_account_file(pdir)
            if actual_account is None or actual_account.lower() != required.lower():
                held = actual_account or "nothing recorded"
                logger.warning(
                    "auth.account_assert_failed",
                    # Not the addresses: redact_sensitive_text maps every address to
                    # one constant, so those two fields were identical tokens and no
                    # signal, while the console prints both in the clear below. What
                    # the event can carry is the distinction it exists to make.
                    held_recorded=actual_account is not None,
                )
                try:  # the next run refuses this profile until a login signs in as `required`
                    profile_store.mark_account_mismatch(pdir, required)
                except OSError as exc:  # the refusal below still stands
                    logger.warning("auth.account_mismatch_mark_failed", error=type(exc).__name__)
                raise FlowAccountChooserError(
                    detail=(
                        f"Login completed but the profile now holds '{held}', which does not "
                        f"match the required account '{required}'. Re-run "
                        f"`gflow auth login --profile {name} --account {required}` "
                        f"while signed in as the required account."
                    )
                )
            profile_store.clear_account_mismatch(pdir)
    except GFlowError as e:
        # Escape: Rich silently drops an unrecognised `[...]` tag, which would
        # eat the extra out of any "install gflow-cli[extra]" hint (#813).
        console.print(f"[red]{escape(str(e))}[/red]")
        if e.remediation:
            console.print(f"[dim]{escape(e.remediation)}[/dim]")
        sys.exit(exit_code_for(e))
    except Exception as e:
        sys.exit(_handle_unhandled_error(e, cli_command="auth login"))
    console.print(f"[green]Session saved.[/green] Profile dir: {pdir}")
    telemetry.maybe_show_notice()

    # Auto-rename an opaque "default" profile to the email local-part on first
    # login so the profile inventory is immediately human-readable. Only fires
    # when no explicit --profile was given (profile is None), so `gflow auth
    # login --profile default` never silently renames the user's named profile.
    profiles = profile_store.list_profiles()
    profiles = _maybe_rename_first_profile(profile, profiles)

    # If this was the very first profile, set it as default automatically so
    # subsequent commands work without explicit --profile / GFLOW_CLI_PROFILE.
    if len(profiles) == 1:
        profile_store.set_default_profile(profiles[0].name)
        console.print(f"[dim]Set [bold]{profiles[0].name}[/bold] as default profile.[/dim]")


def _announce_login_browser(selected_browser: str) -> None:
    """Print which browser strategy ``gflow auth login`` will launch."""
    from gflow_cli.browser_manager import is_chrome_available

    if selected_browser == "internal":
        console.print("Launching internal Chromium...")
    elif selected_browser == "chrome":
        console.print("Launching real Chrome...")
    else:
        console.print(
            "Launching real Chrome..."
            if is_chrome_available()
            else "Launching internal Chromium...",
        )


def _run_music_login(name: str, selected_browser: str) -> None:
    """Sign in to www.flowmusic.app in profile *name* and persist the session."""
    from gflow_cli.errors import GFlowError, exit_code_for

    console.print("Sign in with Google on www.flowmusic.app in the opened browser window...")
    try:
        pdir = asyncio.run(auth_mod.login_flow_music(name, browser=selected_browser))
    except GFlowError as e:
        console.print(f"[red]{escape(str(e))}[/red]")
        if e.remediation:
            console.print(f"[dim]{escape(e.remediation)}[/dim]")
        sys.exit(exit_code_for(e))
    except Exception as e:
        sys.exit(_handle_unhandled_error(e, cli_command="auth login"))
    console.print(f"[green]Flow Music session saved.[/green] Profile dir: {pdir}")
    telemetry.maybe_show_notice()


@spends_credits(False)
@auth.command("open")
@click.option(
    "--profile",
    default=None,
    help="Profile name. Defaults to the resolved default profile.",
)
@click.option(
    "--browser",
    default="auto",
    type=click.Choice(["auto", "chrome", "internal"], case_sensitive=False),
    help="Browser strategy ('auto' matches the profile's saved strategy).",
)
@click.option(
    "--url",
    default=None,
    help=(
        "Initial https:// URL to open (defaults to Flow's labs URL, "
        "which redirects to flow.google.com)."
    ),
)
def auth_open(profile: str | None, browser: str, url: str | None) -> None:
    """Open an existing profile's browser for manual steps without auto-closing.

    A person runs this in a terminal: the window stays open, and the profile stays locked,
    until they close it.
    """
    from gflow_cli.errors import GFlowError, exit_code_for

    # An agent following an error hint would open a window nobody closes (#2005).
    if not is_interactive_terminal():
        raise click.UsageError(
            "a person must run this in a terminal: the browser stays open, and the profile "
            "locked, until they close it"
        )
    name = profile or _resolve_or_exit()
    try:
        result = asyncio.run(auth_mod.open_browser(name, browser=browser.lower(), url=url))
    except KeyboardInterrupt:
        console.print("\n[dim]Interrupted; profile lock released.[/dim]")
        sys.exit(130)
    except GFlowError as e:
        console.print(f"[red]{escape(str(e))}[/red]")
        if e.remediation:
            console.print(f"[dim]{escape(e.remediation)}[/dim]")
        sys.exit(exit_code_for(e))
    except Exception as e:
        from gflow_cli.data.redaction import scrub_secrets

        console.print(
            f"[red]Unexpected error opening browser: {escape(scrub_secrets(str(e)))}[/red]"
        )
        sys.exit(1)
    if result.clean_teardown:
        console.print(
            f"[green]Browser closed.[/green] Profile released: {escape(str(result.profile_dir))}"
        )
    else:
        console.print(
            "[yellow]Browser teardown did not finish cleanly.[/yellow] "
            "Profile lock released, but a browser process may still hold "
            f"{escape(str(result.profile_dir))} — close any remaining Chrome window "
            "using this profile before running gflow again."
        )


@spends_credits(False)
@auth.command("status")
@click.option("--profile", default=None)
def auth_status(profile: str | None) -> None:
    """Show whether a profile has a saved session and verify it against Flow.

    Probes the Flow session endpoint with the profile's cookies (no browser,
    no credits). Exits 0 when the session is verified, 1 otherwise, and 38 when
    a failed `gflow auth login --account` marked the profile.
    """
    name = profile or _resolve_or_exit()
    s = auth_mod.status(name)
    for k, v in s.items():
        click.echo(f"  {k}: {v}", color=True)
    # Surface the active browser engine so a two-engine setup is debuggable.
    from gflow_cli.config import get_settings

    console.print(f"  browser_engine: {get_settings().browser_engine}")

    if not (s["exists"] and s["cookies_present"]):
        console.print(
            f"[yellow]Profile '{name}' has no session.[/yellow] "
            f"Run [bold]gflow auth login --profile {name}[/bold].",
        )
        sys.exit(1)
    from gflow_cli.errors import FlowAccountChooserError

    try:  # #773: a marked profile holds the wrong account, whatever Flow says of the session
        profile_store.refuse_if_account_mismatch(auth_mod.profile_dir(name))
    except FlowAccountChooserError as exc:
        sys.exit(_handle_gflow_error(exc, cli_command="auth status"))

    # Files on disk say nothing about whether the session still works — prove
    # it (issue #471). Fail-closed: only a verified session exits 0.
    from gflow_cli.auth import verification

    console.print("[dim]Probing Flow session (may take up to ~2 min on a slow network)...[/dim]")
    from gflow_cli.errors import ConfigurationError, ProfileLockedError

    try:
        status_result = asyncio.run(
            verification.verify_flow_profile(auth_mod.profile_dir(name), source="status")
        )
    except (ConfigurationError, ProfileLockedError) as exc:
        # #1400: held by another gflow process or a Chrome window; its own hint says which.
        sys.exit(_handle_gflow_error(exc, cli_command="auth status"))
    if not status_result.authenticated:
        if status_result.outcome is verification.FlowSessionOutcome.PROFILE_MARKER_MISSING:
            # #796: local profile state, not the network. Sending this user to
            # "check connectivity" is the wrong place to look — and it is exactly
            # the state a failed first login leaves behind (real_chrome.py:433).
            console.print(
                f"[yellow]{escape(str(status_result.detail))}[/yellow] "
                f"Re-run [bold]gflow auth login --browser chrome --profile {name}[/bold] "
                "to rewrite it.",
            )
        elif status_result.outcome is verification.FlowSessionOutcome.COOKIE_STORE_UNREADABLE:
            # #796: a corrupt cookie DB on disk, not the network.
            console.print(
                f"[yellow]{escape(str(status_result.detail))}[/yellow] "
                "Close any Chrome window using this profile, then re-run "
                f"[bold]gflow auth login --profile {name}[/bold].",
            )
        elif status_result.outcome is verification.FlowSessionOutcome.PROFILE_UNAVAILABLE:
            # #1400: the headless cookie read could not run; local, not the network.
            console.print(
                f"[yellow]{escape(str(status_result.detail))}[/yellow] "
                "The cause is on this machine, not the network. Close any Chrome window "
                "using this profile, then retry.",
            )
        elif status_result.outcome is verification.FlowSessionOutcome.VERIFICATION_ERROR:
            # Re-login cannot fix an unreachable endpoint — don't send the
            # user into an interactive browser flow for a network problem.
            console.print(
                f"[yellow]{escape(str(status_result.detail))}[/yellow] "
                "Check network connectivity and retry; re-login is only needed "
                "if the session is actually dead.",
            )
        else:
            console.print(
                f"[yellow]{escape(str(status_result.detail))}[/yellow] "
                f"Run [bold]gflow auth login --profile {name}[/bold] to refresh the session.",
            )
        sys.exit(1)
    who = f" as [bold]{escape(status_result.user_email)}[/bold]" if status_result.user_email else ""
    console.print(f"[green]Flow session verified{who}.[/green]")


def _render_renew_row(
    r: dict[str, Any],
    authenticated: str,
    about: str,
    console: Console,
) -> None:
    from gflow_cli.auth.verification import FlowSessionOutcome

    name = escape(str(r["profile"]))
    if r["result"] == authenticated:
        who = f" as [bold]{escape(r['email'])}[/bold]" if r["email"] else ""
        console.print(f"[green]{name}: session renewed and verified{who}.[/green]")
    elif r["result"] == "in_use":
        console.print(
            f"[dim]{name}: in use by another gflow process or a Chrome window — skipped.[/dim]"
        )
    elif r["result"] in ("engine_downgrade", "launch_error", "configuration_error"):
        reason = {
            "engine_downgrade": "profile was written by a newer browser",
            "launch_error": "the browser could not start",
            "configuration_error": "the browser setting is not usable",
        }[r["result"]]
        console.print(f"[yellow]{name}: {reason} — skipped.[/yellow]")
        if r["hint"]:
            console.print(f"[dim]{escape(r['hint'])}[/dim]")
    elif r["result"] == "public_landing":
        console.print(
            f"[yellow]{name}: not renewed — Flow is holding this account at its public "
            f"page, waiting for Google to confirm it's you.[/yellow] Run "
            f'[bold]gflow auth login --profile {name}[/bold] and finish the "Confirm '
            f"it's you\" step ({about}).",
        )
    elif r["result"] in ("labs_stale", "labs_unverified"):
        reason = (
            "labs.google did not finish its silent sign-in in time"
            if r["result"] == "labs_stale"
            else "labs.google did not return a readable session"
        )
        console.print(
            f"[yellow]{name}: not renewed — {reason}.[/yellow] Retry later; if it "
            f"persists, run [bold]gflow auth login --profile {name}[/bold].",
        )
    elif r["result"] == "account_mismatch":
        console.print(f"[red]{name}: not renewed — signed in as the wrong account.[/red]")
        console.print(f"[dim]{escape(r['hint'] or '')}[/dim]")
    elif r["result"] == FlowSessionOutcome.PROFILE_UNAVAILABLE.value:
        console.print(
            f"[yellow]{name}: the session check could not run on this machine.[/yellow] "
            "Close any Chrome window using this profile, then retry.",
        )
    elif r["result"] == FlowSessionOutcome.VERIFICATION_ERROR.value:
        console.print(
            f"[yellow]{name}: could not verify the session.[/yellow] Check network "
            "connectivity and retry; re-login is only needed if the session is dead.",
        )
    else:
        console.print(
            f"[yellow]{name}: session could not be renewed.[/yellow] "
            f"Run [bold]gflow auth login --profile {name}[/bold].",
        )


def _render_renew_results(
    results: list[dict[str, Any]],
    output_format: str,
    authenticated: str,
    exit_code: int,
    console: Console,
) -> None:
    if output_format == "json":
        click.echo(json.dumps(results))
        sys.exit(exit_code)
    elif output_format == "id":
        for r in results:
            if r["result"] == authenticated:
                click.echo(r["profile"])
        sys.exit(exit_code)

    about = "see KNOWN_ISSUES.md, 'Every command lands on flow.google.com/about'"
    for r in results:
        _render_renew_row(r, authenticated, about, console)
    sys.exit(exit_code)


@spends_credits(False)
@auth.command("renew")
@click.option("--profile", default=None, help="Profile to renew. Defaults to the default profile.")
@click.option("--all", "renew_all", is_flag=True, help="Renew every saved profile, one at a time.")
@output_format_option()
def auth_renew(profile: str | None, renew_all: bool, output_format: str, as_json: bool) -> None:
    """Refresh saved sessions headlessly, without signing in again.

    Opens each profile in a hidden browser, loads Flow and labs.google so Google
    and Flow can rotate their session cookies, then verifies the session like
    `gflow auth status`. No credits are spent. A session Google has revoked, or
    an account Flow holds at its public /about page, still needs `gflow auth login`.

    Exits 0 when every renewed profile verifies, 1 otherwise. A profile that
    another gflow process is using is skipped, not failed. A profile a failed
    `gflow auth login --account` marked is not renewed, and the exit is 38.
    A profile whose browser setting is not usable (for example `CHROME_BINARY`) is reported
    and the others still renew; the exit is then 11.
    """
    import json

    from playwright.async_api import Error as PlaywrightError

    from gflow_cli.auth import renew
    from gflow_cli.auth.verification import FlowSessionOutcome
    from gflow_cli.errors import ConfigurationError, ProfileEngineDowngradeError, ProfileLockedError

    def _refuse(message: str, code: int) -> NoReturn:
        if as_json:
            click.echo(json.dumps({"status": "error", "error": message}))
        elif output_format == OutputFormat.ID.value:
            click.echo(message, err=True)
        else:
            console.print(
                f"[red]{escape(message)}[/red]" if code == 2 else f"[yellow]{message}[/yellow]"
            )
        sys.exit(code)

    if renew_all and profile:
        _refuse("Use either --profile or --all, not both.", 2)
    if renew_all:
        names = [p.name for p in profile_store.list_profiles() if p.cookies_present]
        if not names:
            _refuse("No profiles with a saved session.", 1)
    else:
        names = [_resolve_profile(profile)]

    authenticated = FlowSessionOutcome.AUTHENTICATED.value
    results: list[dict[str, str | None]] = []
    for name in names:
        row: dict[str, str | None] = {"profile": name, "result": "", "email": None, "hint": None}
        results.append(row)
        s = auth_mod.status(name)
        if not (s["exists"] and s["cookies_present"]):
            row["result"] = FlowSessionOutcome.NO_SESSION.value
            continue
        pdir = auth_mod.profile_dir(name)
        if (required := profile_store.read_account_mismatch(pdir)) is not None:  # #773
            row["result"] = "account_mismatch"
            row["hint"] = profile_store.account_mismatch_error(pdir, required).remediation
            continue
        if not (as_json or output_format == OutputFormat.ID.value):
            console.print(f"[dim]Renewing {escape(name)}...[/dim]")
        try:
            renewal = asyncio.run(renew.renew_profile(pdir))
        except ProfileLockedError:
            row["result"] = "in_use"
            continue
        except ProfileEngineDowngradeError as exc:
            row["result"] = "engine_downgrade"
            row["hint"] = exc.remediation
            continue
        except ConfigurationError as exc:
            # Like a launch error: this profile's row, and the other profiles still renew.
            row["result"] = "configuration_error"
            row["hint"] = " ".join(p for p in (exc.detail, exc.remediation) if p)
            continue
        except PlaywrightError as exc:
            # The browser never started: the user's own Chrome holds the profile, or
            # the channel is not installed. One profile's failure must not drop the
            # rows already collected.
            row["result"] = "launch_error"
            row["hint"] = (
                f"The browser could not start ({type(exc).__name__}). "
                "Close any Chrome window using this profile and retry."
            )
            continue
        row["email"] = renewal.verdict.user_email
        row["result"] = renewal.result

    failed = any(r["result"] not in (authenticated, "in_use") for r in results)
    mismatched = any(r["result"] == "account_mismatch" for r in results)
    misconfigured = any(r["result"] == "configuration_error" for r in results)
    exit_code = 38 if mismatched else 11 if misconfigured else int(failed)
    _render_renew_results(results, output_format, authenticated, exit_code, console)


@spends_credits(False)
@auth.command("list")
@output_format_option()
def auth_list(output_format: str, as_json: bool) -> None:
    """List every profile and indicate the current default."""
    profiles = profile_store.list_profiles()
    if output_format == "json":
        import json

        click.echo(
            json.dumps(
                [
                    {
                        "name": p.name,
                        "google_account": p.google_account,
                        "is_default": p.is_default,
                        "cookies_present": p.cookies_present,
                        "last_used_at": p.last_used_at.isoformat() if p.last_used_at else None,
                        "profile_dir": str(p.profile_dir),
                    }
                    for p in profiles
                ],
            ),
        )
        return
    elif output_format == "id":
        for p in profiles:
            click.echo(p.name)
        return
    _render_profiles_table(profiles)


@spends_credits(False)
@auth.command("use")
@click.argument("name")
def auth_use(name: str) -> None:
    """Set NAME as the default profile."""
    try:
        cfg = profile_store.set_default_profile(name)
    except FileNotFoundError as e:
        console.print(f"[red]{escape(str(e))}[/red]")
        sys.exit(2)
    console.print(
        f"[green]Default profile set to[/green] [bold]{name}[/bold]\n[dim]Persisted in {cfg}[/dim]",
    )


@spends_credits(False)
@auth.command("logout")
@click.option("--profile", default=None)
@click.option("--yes", "-y", is_flag=True, help="Skip the confirmation prompt.")
def auth_logout(profile: str | None, yes: bool) -> None:
    """Delete a profile's saved session (irreversible)."""
    name = profile or _resolve_or_exit()
    if not yes:
        click.confirm(
            f"Delete profile '{name}' and all cookies/state?",
            abort=True,
        )
    try:
        deleted = profile_store.delete_profile(name)
    except FileNotFoundError as e:
        console.print(f"[red]{escape(str(e))}[/red]")
        sys.exit(2)
    console.print(f"[yellow]Profile '{name}' removed.[/yellow]\n[dim]Deleted dir: {deleted}[/dim]")


def _resolve_or_exit() -> str:
    """Resolve the active profile or print a friendly error and exit."""
    try:
        return profile_store.resolve_profile(None)
    except profile_store.NoProfilesError as e:
        console.print(f"[yellow]{escape(str(e))}[/yellow]")
        sys.exit(2)
    except profile_store.NoDefaultProfileError as e:
        console.print(f"[yellow]{escape(str(e))}[/yellow]")
        sys.exit(2)


def _resolve_or_prompt(default_for_first_run: str) -> str:
    """Like _resolve_or_exit but for `auth login` — accept any name to create."""
    try:
        return profile_store.resolve_profile(None)
    except profile_store.NoProfilesError:
        return default_for_first_run
    except profile_store.NoDefaultProfileError:
        return click.prompt(
            "Multiple profiles exist; pick a name to login or refresh",
            default=default_for_first_run,
        )


auth.add_command(_accept_upload_terms)
main.add_command(_cancel_command)
main.add_command(_reconcile_command)
main.add_command(_audio_group)
main.add_command(_voice_group)
main.add_command(_capabilities_command)
main.add_command(_character_group)
main.add_command(_collection_group)
main.add_command(_config_group)
main.add_command(_credits_group)
main.add_command(_data_group)
register_catalog_aliases(main)
main.add_command(_doctor_command)
main.add_command(_docs_command)
main.add_command(_feedback_command)
main.add_command(_update_command)
main.add_command(_movie_group)
main.add_command(_project_group)
main.add_command(_video_group)
main.add_command(_image_group)
_image_group.add_command(_image_pptx_command)
main.add_command(_media_group)
main.add_command(_logs_group)
for _name in ("generate", "gen"):  # bridge verbs (#1193), kept in cli_gen; `gen` is an alias
    _video_group.add_command(_video_gen_command, name=_name)
    _image_group.add_command(_image_gen_command, name=_name)
main.add_command(_instructions_group)
main.add_command(_request_key_command)
main.add_command(_run_command)
main.add_command(_models_command)
main.add_command(_scene_group)
main.add_command(_setup_command)
main.add_command(_telemetry_group)
main.add_command(_tools_group)
cli_idempotency.install_guards(main)


# --- mcp --------------------------------------------------------------------


@main.group()
def mcp() -> None:
    """Model Context Protocol server for IDE/agent integration."""


# One flag definition for both server entry points (#496 post-merge review).
# Deliberately NO envvar= here: Click's boolean parsing ('off' -> False,
# junk -> UsageError) disagrees with the server-side no_spend_active() reader,
# and two parsers of one variable meant the flag state could contradict the
# actual registration policy. The flag sets the env var; only
# gflow_cli.mcp.server.no_spend_active() ever reads it.
_no_spend_option = click.option(
    "--no-spend",
    is_flag=True,
    help=(
        "Do not register the credit-spending generate tools (image AND video "
        "— image generation is only empirically free). Connected agents "
        "cannot see them in tools/list. Also settable via GFLOW_MCP_NO_SPEND=1."
    ),
)


def _activate_no_spend(no_spend: bool) -> None:
    if no_spend:
        os.environ["GFLOW_MCP_NO_SPEND"] = "1"
    from gflow_cli.mcp.server import no_spend_active  # noqa: PLC0415 - the server's own reader

    # Stated whatever the source (flag, environment or .env), so a .env setting shows (#1700).
    if no_spend_active():
        sys.stderr.write("[gflow] no-spend mode: generate tools not registered\n")


@spends_credits(False)
@mcp.command("run")
@click.option(
    "--profile",
    default=None,
    envvar="GFLOW_CLI_PROFILE",
    help=(
        "Profile to use for generation tools. "
        "Defaults to the profile set as default (gflow auth use <name>). "
        "Can also be set via the GFLOW_CLI_PROFILE environment variable."
    ),
)
@_no_spend_option
def mcp_run(profile: str | None, no_spend: bool) -> None:
    """Start the MCP server over stdio transport.

    Use this with Claude Desktop, Cursor, or other MCP-aware clients.
    The server communicates via stdin/stdout JSON-RPC.

    The server auto-selects your default profile (set via `gflow auth use`).
    Pass --profile or set GFLOW_CLI_PROFILE to pin a specific profile.

    \b
    Configuration example (claude_desktop_config.json):
      {
        "mcpServers": {
          "gflow": {
            "command": "gflow",
            "args": ["mcp", "run"]
          }
        }
      }
    """
    from gflow_cli.mcp.server import main_stdio

    # Pin the profile for all tool calls in this server process.
    # _resolve_and_validate_profile() in tools.py reads GFLOW_CLI_PROFILE.
    if profile:
        os.environ["GFLOW_CLI_PROFILE"] = profile
        sys.stderr.write(f"[gflow] MCP server using profile: {profile}\n")

    _activate_no_spend(no_spend)
    main_stdio()


@spends_credits(False)
@mcp.command("setup")
@click.option(
    "--target",
    type=click.Choice(["claude-desktop", "cursor", "vscode", "codex", "claude-code"]),
    help="Configure only this client. Default: every client found on this machine.",
)
def mcp_setup(target: str | None) -> None:
    """Add the gflow MCP server to your AI clients.

    Without --target, configures every supported client found on this machine.
    An existing gflow entry is left untouched, and a config file that changes
    is first backed up as <name>.gflow-backup (Claude Code is configured
    through its own `claude mcp add` command).
    """
    from gflow_cli.mcp import setup as setup_mod

    targets = [target] if target else setup_mod.detect()
    if not targets:
        console.print(
            "[yellow]No supported MCP client found.[/yellow] Name one with "
            f"--target ({', '.join(setup_mod.TARGETS)})."
        )
        sys.exit(11)
    results = [_setup_mcp_client(name) for name in targets]  # a failure never skips the rest
    if not all(results):
        sys.exit(11)
    telemetry.maybe_show_notice()


def _setup_mcp_client(target: str) -> bool:
    """Configure one client and report it; False when it could not be done."""
    from gflow_cli.errors import ConfigurationError
    from gflow_cli.mcp import setup as setup_mod

    try:
        path, changed = setup_mod.apply(target)
    except ConfigurationError as exc:
        console.print(
            f"[red]{ConfigurationError.title} ({target}):[/red] {escape(str(exc.detail or exc))}"
        )
        return False
    except OSError as exc:
        # Read-only/locked config file, permission problems, disk errors.
        console.print(
            f"[red]Could not write the client config ({target}):[/red] "
            f"{type(exc).__name__}: {escape(str(exc))}"
        )
        return False
    if not changed and path.name == "settings.json":
        console.print(
            f"[green]Already configured[/green] ({target}) — the gflow plugin already "
            "provides the server."
        )
    elif changed:
        console.print(f"[green]gflow MCP server configured for {target}.[/green]")
        console.print(f"  config: {escape(str(path))}")
        console.print(f"[dim]Restart {target} to load the server.[/dim]")
    else:
        console.print(
            f"[green]Already configured[/green] ({target}) — an existing gflow entry in "
            f"{escape(str(path))} was left untouched."
        )
    return True


# --- serve ------------------------------------------------------------------


@spends_credits(False)
@main.command()
@click.option("--port", default=8000, show_default=True, help="Port to bind the daemon to.")
@click.option(
    "--host",
    default="127.0.0.1",
    show_default=True,
    help=(
        "Host to bind. Use 0.0.0.0 with caution (requires GFLOW_DAEMON_TOKEN, "
        "which every request must then present as 'Authorization: Bearer <token>')."
    ),
)
@click.option(
    "--profile",
    default=None,
    help=(
        "Profile for requests that name none, the OpenAI image route included "
        "(sets GFLOW_CLI_PROFILE for this server process)."
    ),
)
@click.option(
    "--transport",
    type=click.Choice(["http", "sse"]),
    default="http",
    show_default=True,
    help="MCP HTTP transport. 'sse' is deprecated by the MCP 2026-07-28 spec.",
)
@_no_spend_option
def serve(port: int, host: str, profile: str | None, transport: str, no_spend: bool) -> None:
    """Start the gflow MCP server over HTTP.

    \b
    Foundation for Gflow Studio and external API consumers:
      • MCP Streamable HTTP at /mcp — the current spec transport (default)
      • MCP-SSE at /sse — DEPRECATED (--transport sse), one cycle only
      • OpenAI-compatible POST /v1/images/generations and /v1/images/edits,
        GET /v1/models — Flow image models only, b64_json responses
        (docs/MCP.md)
      • REST /api/v1/* — CRUD + generation queue (planned)
      • Background FlowWorker — sequential generation (planned)

    \b
    Auth: when GFLOW_DAEMON_TOKEN (or GFLOW_CLI_DAEMON_TOKEN) is set, EVERY
    request must carry 'Authorization: Bearer <token>' or it is answered 401.
    A non-loopback --host requires the token and is refused without one; a
    loopback bind with no token serves unauthenticated requests, as before.

    \b
    Example:
      gflow serve --port 8000
      gflow serve --transport sse --port 8000   # deprecated transport
      gflow serve --host 0.0.0.0 --port 8000  # requires GFLOW_DAEMON_TOKEN
    """
    _activate_no_spend(no_spend)
    # As in `gflow mcp run`: _resolve_and_validate_profile() reads GFLOW_CLI_PROFILE.
    if profile:
        os.environ["GFLOW_CLI_PROFILE"] = profile

    if host != "127.0.0.1":
        token = get_settings().daemon_token if hasattr(get_settings(), "daemon_token") else None
        if not token:
            console.print(
                "[red]Error:[/red] Binding to a non-localhost address requires "
                "[bold]GFLOW_DAEMON_TOKEN[/bold] to be set.\n"
                "[dim]Set it in .env (CWD or $GFLOW_CLI_HOME) or as an environment variable.[/dim]"
            )
            sys.exit(11)
        console.print(
            "[yellow]Warning:[/yellow] gflow serve does not encrypt. On a network, others can "
            "read the token and use your account.\n"
            "[dim]Use an SSH tunnel or a TLS proxy (gflow docs mcp).[/dim]"
        )

    if transport == "sse":
        console.print(
            f"\n[bold]🎬 gflow daemon[/bold] starting on [cyan]{host}:{port}[/cyan]\n"
            f"  MCP-SSE: [cyan]http://{host}:{port}/sse[/cyan]\n"
            "[yellow]Warning:[/yellow] HTTP+SSE is deprecated by the MCP 2026-07-28 spec.\n"
            "[dim]Drop --transport sse to serve Streamable HTTP at /mcp instead.[/dim]\n"
        )

        from gflow_cli.mcp.server import main_sse

        main_sse(host=host, port=port)
        return

    from gflow_cli.mcp.server import HTTP_PATH, main_http

    console.print(
        f"\n[bold]🎬 gflow daemon[/bold] starting on [cyan]{host}:{port}[/cyan]\n"
        f"  MCP (Streamable HTTP): [cyan]http://{host}:{port}{HTTP_PATH}[/cyan]\n"
    )

    main_http(host=host, port=port)


if __name__ == "__main__":
    main()
