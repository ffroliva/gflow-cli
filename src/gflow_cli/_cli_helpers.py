"""CLI-boundary handlers + profile/provider helpers shared across cli.py /
cli_image.py / cli_video.py.

Top-level file (NOT a ``cli/`` package) to avoid file/package collision with
the existing ``cli.py``. Per Phase 4 modular-monolith rule (spec C8).

Exports:

* :func:`_handle_gflow_error` -- catches :class:`gflow_cli.errors.GFlowError`
  (and subclasses), emits a structured ``error_raised`` event with the
  RFC 9457 Problem Details payload, prints a Rich-formatted user-facing
  message + remediation hint, and returns the exit code mapped via
  :data:`gflow_cli.errors.EXIT_CODE_MAP`.
* :func:`_handle_unhandled_error` -- catches everything else. Privacy-safe:
  hashes the exception message + stack with SHA-256 and emits an
  ``error_unhandled`` event. Never logs the raw message or full stack.
* :func:`run_with_handlers` -- wraps an ``asyncio.run(coro)`` call in the two
  handlers above plus a ``KeyboardInterrupt`` / :class:`click.Abort` handler
  that exits with 130 (the conventional SIGINT exit code).
* :func:`_resolve_profile` -- normalize ``--profile`` flag against the profile
  precedence chain (CLI flag > ``GFLOW_CLI_PROFILE`` env > config.toml default
  > single discovered profile). Relocated from cli_image.py / cli_video.py in
  T4b; the negative-import test in ``tests/cli/test_helpers.py`` enforces no
  drift back into the call-site modules.
* :func:`_make_provider_dir` -- return the on-disk Playwright profile dir for
  a given profile name, or exit 2 if the user hasn't run ``gflow auth login``
  yet. Also relocated in T4b.

T5 (this commit) shipped :mod:`gflow_cli.observability`, so the lazy-import
fallback that T4a carried while observability was a forward reference has
been removed. Both error handlers now import
:func:`gflow_cli.observability.emit_error_event` /
:func:`gflow_cli.observability.emit_unhandled_event` at module load time.
"""

from __future__ import annotations

import contextlib
import copy
import functools
import inspect
import json
import os
import re
import sys
import traceback
from collections.abc import Callable
from dataclasses import replace
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal, NoReturn, TypeVar

import click
import structlog
from click.core import ParameterSource
from rich.console import Console
from rich.markup import escape

from gflow_cli import auth as auth_mod
from gflow_cli import json_output, profile_store
from gflow_cli.api.generation_route import Route, plan_visibility
from gflow_cli.api.transports.direct_http import _route as direct_route
from gflow_cli.api.video import is_media_uuid
from gflow_cli.config import UiMode, get_settings, reset_settings
from gflow_cli.diagnostics import CLI_FLAGS
from gflow_cli.display_names import NameRuleError, check_lookup_name, check_name
from gflow_cli.errors import (
    GFlowError,
    exit_code_for,
    is_marked_uncharged,
)
from gflow_cli.observability import emit_error_event, emit_unhandled_event, is_terminal
from gflow_cli.tools.runtime import IMAGE_EXTS, apply_tool, parse_panels_option

if TYPE_CHECKING:
    from collections.abc import (
        Callable,
        Coroutine,
        Generator,
        Iterable,
        Iterator,
        Mapping,
        Sequence,
    )

    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.submit_policy import BrowserVisibility
    from gflow_cli.api.video import GenerateVideoRequest
    from gflow_cli.config import Settings
    from gflow_cli.tools.expander import ExpansionResult
    from gflow_cli.tools.invocation import AppliedTool
    from gflow_cli.tools.spec import ToolSpec

_logger = structlog.get_logger(__name__)
_CommandT = TypeVar("_CommandT", bound=click.Command)
_console = Console()

# Explicit re-export list. The underscore prefix on ``_resolve_profile`` and
# ``_make_provider_dir`` (and the two error handlers) is historical — they
# were module-private helpers in cli_image.py / cli_video.py before T4b — and
# the negative-import test in ``tests/cli/test_helpers.py`` pins those exact
# names. Listing them in ``__all__`` tells pyright (`reportPrivateUsage`)
# that despite the leading underscore these are part of this module's
# documented API and cross-module imports are sanctioned. Pyright's
# `reportPrivateUsage` rule does NOT honor the PEP 484 `from X import Y as Y`
# re-export idiom for underscore names, so __all__ is the practical fix.
__all__ = [
    "OutputFormat",
    "OutputFormatOption",
    "OutputFormatType",
    "VALID_OUTPUT_FORMATS",
    "_FLOW_ID_RE",
    "_handle_gflow_error",
    "_handle_unhandled_error",
    "_make_provider_dir",
    "_profile_resolution_error",
    "_resolve_profile",
    "_validate_project_id",
    "apply_tool_option",
    "attach_result_warnings",
    "BridgeCommand",
    "bridge_params",
    "cli_leaves",
    "command_tree",
    "help_json_path",
    "default_project",
    "ensure_project",
    "out_file_option",
    "output_format_option",
    "print_result_warnings",
    "reported_on_failure",
    "run_with_handlers",
    "safe_path_text",
    "slugify_project_name",
    "run_bridged",
    "spends_credits",
    "spends_credits_decision",
    "deprecated",
    "replaced_by",
    "tool_option",
    "upscale_out_dir_option",
]

# Flow project ids are interpolated into navigation URLs and CSS selectors
# (page.goto, `data-tile-id='fe_id_<id>'`) before any other guard runs, so the
# `--project` option on both `image t2i`/`i2i` and `video t2v`/`i2v`/`r2v`
# validates against this allowlist at the CLI boundary. Mirrors
# `routes._PROJECT_ID_RE`. Relocated here (T4b follow-up) so the two call-site
# modules can't drift out of sync.
_FLOW_ID_RE = re.compile(r"^[A-Za-z0-9\-]{1,128}$")


class OutputFormat(StrEnum):
    """Supported machine-readable and tabular output formats (#1158)."""

    JSON = "json"
    TABLE = "table"
    ID = "id"


VALID_OUTPUT_FORMATS: frozenset[str] = frozenset({f.value for f in OutputFormat})


class OutputFormatOption(click.Option):
    """Marks an option as selecting the output format (json|table|id) (#1158)."""


class OutputFormatType(click.Choice[str]):
    """ParamType converting -o/--output values to lowercase and enforcing remediation."""

    name = "format"

    def __init__(
        self,
        *,
        allow_id: bool = True,
        has_out_file: bool = False,
        is_upscale_out: bool = False,
        valid_formats: frozenset[str] | None = None,
    ) -> None:
        self.allow_id = allow_id
        self.has_out_file = has_out_file
        self.is_upscale_out = is_upscale_out
        if valid_formats is not None:
            self.valid_formats = valid_formats
        elif allow_id:
            self.valid_formats = VALID_OUTPUT_FORMATS
        else:
            self.valid_formats = frozenset({OutputFormat.JSON.value, OutputFormat.TABLE.value})
        choices_list: list[str] = sorted(self.valid_formats)
        super().__init__(choices=choices_list, case_sensitive=False)

    def convert(self, value: Any, param: click.Parameter | None, ctx: click.Context | None) -> str:
        if not isinstance(value, str):
            return str(value)
        val_lower = value.lower()
        if val_lower in self.valid_formats:
            return val_lower
        if self.has_out_file:
            raise click.UsageError(
                f"--output now selects the format; use --out-file {value}", ctx=ctx
            )
        if self.is_upscale_out:
            raise click.UsageError(f"use --out {value}", ctx=ctx)
        choices = ", ".join(repr(f) for f in sorted(self.valid_formats))
        raise click.UsageError(
            f"Invalid value for '-o' / '--output': '{value}' is not one of {choices}.", ctx=ctx
        )


def _resolve_chosen_format(kwargs: dict[str, Any], dest: str, default: str) -> str:
    json_flag: bool = kwargs.pop("json_alias", False)
    fmt: str | None = kwargs.get(dest)
    if json_flag:
        if fmt is not None and fmt != "json":
            raise click.UsageError("Cannot combine --json with -o/--output")
        return "json"
    return default if fmt is None else fmt


def _sync_format_args(
    kwargs: dict[str, Any],
    chosen_fmt: str,
    dest: str,
    takes_dest: bool,
    takes_as_json: bool,
) -> None:
    if takes_dest:
        kwargs[dest] = chosen_fmt
    elif dest in kwargs:
        kwargs.pop(dest)

    if takes_as_json and "as_json" not in kwargs:
        kwargs["as_json"] = chosen_fmt == "json"

    current_ctx = click.get_current_context(silent=True)
    if current_ctx is not None:
        current_ctx.params[dest] = chosen_fmt
        current_ctx.params["as_json"] = chosen_fmt == "json"


#: ``click`` context key set when the command was asked for JSON output (#1589).
_JSON_OUTPUT_META: Final = "gflow.json_output"


@contextlib.contextmanager
def json_usage_errors(as_json: bool) -> Generator[None]:
    """Under ``--json``, flag the context for the preflight helpers and turn a
    ``ClickException`` raised in the block into one JSON error (#1589).

    A :class:`NameRuleError` is a usage error in both modes (#1808); under ``--json`` its
    ``errors`` member names the field, the rule and the limit."""
    ctx = click.get_current_context(silent=True)
    if as_json and ctx is not None:
        ctx.meta[_JSON_OUTPUT_META] = True
    try:
        yield
    except (click.ClickException, NameRuleError) as exc:
        usage = exc if isinstance(exc, click.ClickException) else click.BadParameter(str(exc))
        if not as_json:
            raise usage from None
        extra: dict[str, Any] = {"errors": [exc.member()]} if isinstance(exc, NameRuleError) else {}
        json_output.emit(
            json_output.preflight_payload(
                usage.format_message(),
                kind="bad-parameter",
                cls=type(usage).__name__,
                exit_code=usage.exit_code,
                **extra,
            )
        )
        sys.exit(usage.exit_code)


def output_format_option(
    dest: str = "output_format",
    *,
    default: str = "table",
    allow_id: bool = True,
    has_out_file: bool = False,
    is_upscale_out: bool = False,
    help: str | None = None,
) -> Callable[[Any], Any]:
    """Decorator adding ``-o/--output json|table|id`` and ``--json`` alias (#1158)."""
    if help is None:
        help = "Output format (json|table|id)." if allow_id else "Output format (json|table)."
    fmt_type = OutputFormatType(
        allow_id=allow_id,
        has_out_file=has_out_file,
        is_upscale_out=is_upscale_out,
    )

    def decorator(f: Callable[..., Any]) -> Callable[..., Any]:
        sig = inspect.signature(f)
        takes_dest = dest in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
        takes_as_json = "as_json" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )

        @functools.wraps(f)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            chosen_fmt = _resolve_chosen_format(kwargs, dest, default)
            _sync_format_args(kwargs, chosen_fmt, dest, takes_dest, takes_as_json)
            with json_usage_errors(chosen_fmt == OutputFormat.JSON.value):
                return f(*args, **kwargs)

        with_json = click.option(
            "--json",
            "json_alias",
            is_flag=True,
            default=False,
            help="Machine-readable JSON (alias for -o json).",
        )(wrapper)
        with_format = click.option(
            "-o",
            "--output",
            dest,
            type=fmt_type,
            default=None,
            help=help,
            cls=OutputFormatOption,
        )(with_json)
        return with_format

    return decorator


def _apply_browser_visibility(
    _ctx: click.Context, _param: click.Parameter, value: str | None
) -> None:
    """Make ``--browser-visibility`` the setting for this invocation (it beats the env)."""
    if value is None:
        return
    os.environ["GFLOW_CLI_BROWSER_VISIBILITY"] = value
    reset_settings()


def browser_visibility_option() -> Callable[[Any], Any]:
    """Decorator adding ``--browser-visibility [auto|headless|headed]``.

    Feeds the one ``GFLOW_CLI_BROWSER_VISIBILITY`` setting that :func:`client_visibility`
    reads, so the flag and the env var can never disagree about what runs.
    """
    return click.option(
        "--browser-visibility",
        type=click.Choice(["auto", "headless", "headed"]),
        default=None,
        expose_value=False,
        callback=_apply_browser_visibility,
        metavar="[auto|headless|headed]",
        help=(
            "Browser window policy; overrides GFLOW_CLI_BROWSER_VISIBILITY. 'auto' "
            "(default) mints headless and retries a not-charged refusal once from a "
            "fresh headless browser; shapes the direct path cannot send open a visible "
            "browser, except the Flow UI shapes measured headless (docs/BROWSER_MODES.md). "
            "'headed' always shows the window. An explicit 'headless' also runs other "
            "Flow UI shapes headless, which is unsupported."
        ),
    )


def out_file_option(
    dest: str = "output_file",
    *,
    help: str,
) -> Callable[[Any], Any]:
    """Decorator adding ``--out-file PATH`` (#1158)."""
    return click.option(
        "--out-file",
        dest,
        type=click.Path(dir_okay=False, path_type=Path),
        default=None,
        help=help,
    )


def upscale_out_dir_option(
    dest: str = "out_dir",
    *,
    help: str = "Output directory (defaults to the configured gflow output dir).",
) -> Callable[[Any], Any]:
    """Decorator adding ``--out DIR`` (#1158).

    Pair it with ``output_format_option(is_upscale_out=True)``: ``-o`` selects the output
    format, and ``-o DIR`` is refused with ``use --out DIR``.
    """

    def decorator(f: Callable[..., Any]) -> Callable[..., Any]:
        return click.option(
            "--out",
            dest,
            type=click.Path(path_type=Path, file_okay=False, dir_okay=True),
            default=None,
            help=help,
        )(f)

    return decorator


def _validate_project_id(
    _ctx: click.Context, param: click.Parameter, value: str | None
) -> str | None:
    """Reject a --project id that isn't alphanumeric/hyphen (1-128 chars)."""
    if value is not None and not _FLOW_ID_RE.fullmatch(value):
        msg = "project id must be 1-128 chars of letters, digits, or hyphens."
        raise click.BadParameter(msg, param=param)
    return value


def default_project(project_id: str | None, project_name: str | None, profile: str) -> str | None:
    """The project a generation runs in: ``--project``, else the ``GFLOW_CLI_PROJECT``
    pin unless ``--project-name`` asked for a new project (#1039). ``None`` = create one.

    ``GFLOW_CLI_PROJECT_NAME`` names the pinned project, so a ``--project-name`` that came
    from that variable (not the command line) does not ask for a new one. Project ids
    are account-scoped and the pin is not, so a pin the catalog records only under other
    profiles is refused before any browser starts.

    A ``project_name`` that will title a new project must pass the name rule (#1808); one
    that names an existing project is a lookup and is refused only when empty.
    """
    resolved = _pinned_or_given_project(project_id, project_name, profile)
    if project_name is not None:
        rule = check_name if resolved is None else check_lookup_name
        rule(project_name, field="project_name")
    return resolved


def _pinned_or_given_project(
    project_id: str | None, project_name: str | None, profile: str
) -> str | None:
    settings = get_settings()
    ctx = click.get_current_context(silent=True)
    if ctx is not None and ctx.get_parameter_source("project_name") == ParameterSource.ENVIRONMENT:
        project_name = None
    pinned = settings.project
    if project_id is not None or project_name is not None or pinned is None:
        return project_id
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.data.store import DataStore
    from gflow_cli.errors import DataStoreError

    owner = None
    try:
        with DataStore.open(settings.resolved_db_path()) as store:
            repo = DataRepository(store)
            if repo.get_project(profile, pinned) is None:
                owner = repo.get_project(None, pinned)
    except DataStoreError:
        pass  # an unreadable catalog never blocks generation
    if owner is not None:
        msg = (
            f"GFLOW_CLI_PROJECT={pinned} is a project of profile {owner.profile_name!r}, "
            f"not {profile!r}. Pass --project or --project-name, or change the setting."
        )
        raise click.UsageError(msg)
    click.echo(f"Using the default project {pinned} (GFLOW_CLI_PROJECT).", err=True)
    return pinned


def slugify_project_name(prompt: str | None, prefix: str = "gflow") -> str:
    """Derive a smart, URL-safe project title slug from prompt text.

    Strips special characters, lowercases, replaces spaces/hyphens with single dashes,
    caps length at 40 characters (removing trailing dashes), and defaults to
    ``f"{prefix}-project"`` if prompt is empty, whitespace, or contains no
    alphanumeric characters.
    """
    if not prompt or not prompt.strip():
        return f"{prefix}-project"

    text = prompt.lower()
    # Strip special characters, keeping letters, digits, spaces, and hyphens.
    text = re.sub(r"[^a-z0-9\s-]", "", text)
    # Replace whitespace and repeated hyphens with a single dash.
    slug = re.sub(r"[\s-]+", "-", text).strip("-")
    if not slug:
        return f"{prefix}-project"

    slug = slug[:40].rstrip("-")
    return slug or f"{prefix}-project"


async def ensure_project(
    client: FlowApiClient, project_id: str | None, title: str
) -> tuple[str, list[dict[str, str]]]:
    """The project a command runs in, and the result warnings from creating it (#1804).

    ``project_id`` as given; else a new project titled ``title``, whose
    ``project_title_unconfirmed`` warning is returned when Flow kept another title."""
    if project_id is not None:
        return project_id, []
    created = await client.create_project(title=title)
    return created.project_id, created.title_warnings()


def attach_result_warnings(exc: BaseException, warnings: list[dict[str, str]]) -> None:
    """#1804/#1820: *exc*, gflow's own or not, carries ``warnings`` (if any) to the error output."""
    if not warnings:
        return
    try:
        exc.result_warnings = warnings  # type: ignore[attr-defined]
    except (AttributeError, TypeError):  # __slots__/immutable exceptions
        pass


@contextlib.contextmanager
def reported_on_failure(warnings: list[dict[str, str]]) -> Generator[None]:
    """#1804: an error raised inside carries ``warnings`` to the CLI's error output."""
    try:
        yield
    except Exception as exc:
        attach_result_warnings(exc, warnings)
        raise


def print_result_warnings(console: Console, warnings: Iterable[Mapping[str, Any]]) -> None:
    """#1804: one yellow console line per result warning, the text ``image t2i`` prints."""
    from gflow_cli.api.image import describe_result_warning

    for warning in warnings:
        console.print(escape(describe_result_warning(warning)), style="yellow")


_TOOL_OPTION_HELP = (
    "Apply a prompt tool before generating, e.g. --tool creative-director or "
    "--tool creative-director:style=cinema. Repeatable. Needs an OpenAI-compatible "
    "endpoint via GFLOW_CLI_LLM_API_KEY and/or GFLOW_CLI_LLM_BASE_URL; falls back "
    "to the original prompt if unconfigured or on error."
)


def tool_option(
    category: Literal["image", "video"],
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Reusable ``-t/--tool`` Click option (DRY across t2i/i2i/t2v/i2v/r2v/chain/edit/batch).

    Binds to the ``tool_specs: tuple[str, ...]`` parameter. One definition keeps
    the help text and flag spelling identical on every generation command; ``category``
    is the command's, so a style for the other category is refused while parsing.
    """
    return click.option(
        "-t",
        "--tool",
        "tool_specs",
        multiple=True,
        callback=_TOOL_SPEC_CALLBACKS[category],
        help=_TOOL_OPTION_HELP,
    )


_SPENDS_CREDITS_ATTR = "gflow_spends_credits"


def _stdin_is_terminal() -> bool:
    return is_terminal(sys.stdin)


def confirm_or_require_yes(prompt: str, *, action: str, yes: bool, is_json: bool) -> None:
    """Ask *prompt* on a terminal; off one, refuse unless ``--yes`` was passed.

    ``click.confirm`` reads stdin even when it is not a terminal: under a script
    or an agent it either aborts with a bare ``Aborted!`` and exit 1, or answers
    from whatever stdin holds; under ``--json`` stdout then carries the question
    and no JSON document. Off a terminal this stops before anything is sent,
    with exit 2 and, under ``--json``, a ``confirmation-required`` problem.
    """
    if yes:
        return
    if _stdin_is_terminal():
        try:
            click.confirm(prompt, abort=True, err=True)
        except click.Abort:
            # The user declined at a prompt that runs before any submission.
            _note_nothing_submitted()
            raise
        return
    detail = f"--yes is required when running non-interactively to {action}."
    if is_json:
        json_output.emit(
            json_output.preflight_payload(
                detail, kind="confirmation-required", cls="ConfirmationRequired"
            )
        )
        sys.exit(2)
    click.echo(f"Error: Invalid value for '--yes': {detail}", err=True)
    sys.exit(2)


def spends_credits(value: bool) -> Callable[[_CommandT], _CommandT]:
    """Record whether a leaf command spends the user's credits on Flow or another provider (#1203).

    Goes OUTERMOST, above ``@<group>.command(...)``, so it marks the Command object.
    True means a new generation is submitted that the user pays for: a video spends Veo
    credits, an image spends the daily image quota, and ``audio generate`` spends the
    provider credits of the user's ElevenLabs account (#1797). Every leaf needs a decision;
    ``tests/cli/test_help_json.py`` fails on an undecorated one.
    """

    def mark(cmd: _CommandT) -> _CommandT:
        setattr(cmd, _SPENDS_CREDITS_ATTR, value)
        return cmd

    return mark


def spends_credits_decision(cmd: click.Command) -> bool | None:
    """The ``@spends_credits`` value of *cmd*, or None when it was never decided."""
    return getattr(cmd, _SPENDS_CREDITS_ATTR, None)


_REPLACED_BY_ATTR = "_gflow_replaced_by"


def deprecated(replaced_by: tuple[str, ...]) -> Callable[[_CommandT], _CommandT]:
    """Mark a leaf command as superseded by the command at path *replaced_by*.

    Goes below ``@spends_credits`` and above ``@<group>.command(...)``. It is not click's
    ``deprecated=`` flag, which makes ``--help`` print a warning; ``--help --json`` reads
    the marker instead and the command prints its own notice when it runs.
    """

    def mark(cmd: _CommandT) -> _CommandT:
        setattr(cmd, _REPLACED_BY_ATTR, replaced_by)
        return cmd

    return mark


def replaced_by(cmd: click.Command) -> tuple[str, ...] | None:
    """The path of the command that supersedes *cmd*, or None when it is current."""
    return getattr(cmd, _REPLACED_BY_ATTR, None)


def cli_leaves(
    group: click.Group, path: tuple[str, ...] = ()
) -> Iterator[tuple[tuple[str, ...], click.Command, list[str]]]:
    """Yield ``(path, command, aliases)`` for every runnable command under *group*.

    That is every plain command plus every ``invoke_without_command`` group (bare
    ``gflow auth`` runs). Hidden commands and groups are skipped. A command registered
    under several names in one group yields once, under its first name; the other names
    are its aliases.
    """
    names: dict[int, list[str]] = {}
    for name, cmd in group.commands.items():
        names.setdefault(id(cmd), []).append(name)
    for first, *aliases in names.values():
        cmd = group.commands[first]
        if cmd.hidden:
            continue
        if not isinstance(cmd, click.Group) or cmd.invoke_without_command:
            yield (*path, first), cmd, aliases
        if isinstance(cmd, click.Group):
            yield from cli_leaves(cmd, (*path, first))


def _jsonable(value: Any) -> Any:
    if callable(value):
        return None
    return json.loads(json.dumps(value, default=str))  # Path, tuple -> JSON-native


def _param_json(param: click.Parameter) -> dict[str, Any]:
    info = param.to_info_dict()
    is_option = isinstance(param, click.Option)
    long = [o for o in param.opts if o.startswith("--")]
    return {
        "name": (long or param.opts)[0] if is_option else param.human_readable_name,
        "opts": [*param.opts, *param.secondary_opts] if is_option else [],
        "type": "flag" if is_option and info["is_flag"] else param.type.name,
        "choices": _jsonable(info["type"].get("choices")),
        "multiple": param.multiple,
        "nargs": param.nargs,
        "default": _jsonable(info["default"]),
        "required": param.required,
        "help": getattr(param, "help", None),
    }


def command_tree(root: click.Group, prefix: tuple[str, ...] = ()) -> dict[str, Any]:
    """The ``--help --json`` payload: every runnable command at or under *prefix* (#1203)."""
    from gflow_cli import __version__

    return {
        "schema": 1,
        "name": "gflow",
        "version": __version__,
        "commands": [
            {
                "path": list(path),
                "summary": cmd.get_short_help_str(limit=300),
                "aliases": aliases,
                "params": [_param_json(p) for p in cmd.params if not getattr(p, "hidden", False)],
                "spends_credits": spends_credits_decision(cmd),
                "deprecated": (successor := replaced_by(cmd)) is not None,
                "replaced_by": list(successor) if successor is not None else None,
            }
            for path, cmd, aliases in cli_leaves(root)
            if path[: len(prefix)] == prefix
        ],
    }


# Parsed alongside each command's own options so a `--json` token is recognised where
# it is an option and not where another option consumes it as a value.
_HELP_JSON_FLAG = click.Option(["--json", "help_json"], is_flag=True, expose_value=False)


def help_json_path(root: click.Group, args: list[str]) -> tuple[str, ...] | None:
    """The command path a ``--help --json`` request names, or None when there is none.

    Resolution goes through Click's own parser and ``resolve_command``, level by level as
    ``click.shell_completion`` does, so option widths, option values and unknown commands
    are Click's, not a guess from the raw tokens.
    """
    for cmd, ctx, opts, path in _parsed_levels(root, args):
        help_option = cmd.get_help_option(ctx)
        if help_option and help_option.name in opts and "help_json" in opts:
            return path
    return None


def wants_json_output(root: click.Group, args: list[str]) -> bool:
    """Whether *args* ask the command they name for JSON (``--json`` or ``-o json``).

    For a failure raised before the command runs: Click's own parser decides, as for
    ``--help --json``, so a ``--json`` that is another option's value does not count. A
    level that picks no format other than ``table`` inherits its group's, as ``models``
    subcommands do.
    """
    levels = list(_parsed_levels(root, args))
    if not any(p.name == "json_alias" for p in levels[-1][0].params):
        return False
    chosen = ""
    for cmd, _, opts, _ in levels:
        if not any(p.name == "json_alias" for p in cmd.params):
            continue
        formats = (p.name for p in cmd.params if isinstance(p, OutputFormatOption) and p.name)
        picked = [str(opts.get(n, "")).lower() for n in formats]
        if "help_json" in opts:
            picked = ["json"]
        chosen = next((f for f in picked if f and f != "table"), chosen)
    return chosen == "json"


def _parsed_levels(
    root: click.Group, args: list[str]
) -> Iterator[tuple[click.Command, click.Context, dict[str, Any], tuple[str, ...]]]:
    """Each command level *args* reach, with its options parsed leniently and its path."""
    cmd: click.Command = root
    ctx = click.Context(root, info_name="gflow", resilient_parsing=True)
    path: list[str] = []
    while True:
        parser = cmd.make_parser(ctx)
        _HELP_JSON_FLAG.add_to_parser(parser, ctx)
        opts, rest, _ = parser.parse_args(args=list(args))
        yield cmd, ctx, opts, tuple(path)
        if not isinstance(cmd, click.Group) or not rest:
            return
        name, sub, args = cmd.resolve_command(ctx, rest)
        if sub is None or name is None:
            return
        cmd = sub
        path.append(sub.name or name)  # an alias resolves to the leaf's own name
        ctx = click.Context(sub, parent=ctx, info_name=name, resilient_parsing=True)


def _parse_tool_spec(spec: str) -> tuple[str, dict[str, str]]:
    name, _, raw_opts = spec.partition(":")
    options: dict[str, str] = {}
    if raw_opts:
        for pair in raw_opts.split(","):
            k, _, v = pair.partition("=")
            options[k.strip()] = v.strip()
    return name.strip(), options


def _resolve_tool_options(name: str, options: dict[str, str]) -> ToolSpec:
    from gflow_cli.errors import ConfigurationError
    from gflow_cli.tools.registry import get_tool

    try:
        spec = get_tool(name)
    except ConfigurationError as exc:
        raise click.UsageError(exc.detail or str(exc)) from exc
    unknown_keys = sorted(options.keys() - spec.options_schema.keys())
    if unknown_keys:
        raise click.UsageError(
            f"tool {name!r}: unknown option(s) {unknown_keys!r}; "
            f"valid options: {sorted(spec.options_schema)!r}"
        )
    if "panels" in options:
        try:
            parse_panels_option(options["panels"])
        except ValueError as exc:
            raise click.UsageError(f"tool {name!r}: {exc}") from exc
    return spec


def _preflight_tool_specs(
    ctx: click.Context,
    _param: click.Parameter,
    tool_specs: tuple[str, ...],
    *,
    category: Literal["image", "video"],
) -> tuple[str, ...]:
    """Check every ``--tool`` spec while Click parses (#1844, #1846): some commands resolve a
    project or open a browser before applying tools, and some apply them outside
    ``run_with_handlers``. No LLM call and no network here; the rewrite itself runs later."""
    if not tool_specs or ctx.resilient_parsing:  # tab completion must print nothing
        return tool_specs
    group, argv = _invocation(ctx)
    try:
        with json_usage_errors(group is not None and wants_json_output(group, argv)):
            resolve_tool_specs(tool_specs, category=category)
    except GFlowError as exc:  # a malformed user tool file: exit 11
        _exit_while_parsing(ctx, exc)
    return tool_specs


# One callback object per category: the gen bridge checks that same-named options agree.
_TOOL_SPEC_CALLBACKS = {
    category: functools.partial(_preflight_tool_specs, category=category)
    for category in ("image", "video")
}


def _invocation(ctx: click.Context) -> tuple[click.Group | None, list[str]]:
    """The root group and the argv it parsed, as option callbacks see them; no group when a
    command is invoked on its own."""
    from gflow_cli import telemetry

    root = ctx.find_root()
    group = root.command if isinstance(root.command, click.Group) else None
    return group, root.meta.get(telemetry.ARGV_META, [])


def _exit_while_parsing(ctx: click.Context, exc: GFlowError) -> NoReturn:
    """Exit as ``run_with_handlers`` would for an error raised while Click parses options,
    before any command body can catch it: JSON under ``--json``, otherwise text on stderr."""
    from gflow_cli import telemetry

    group, argv = _invocation(ctx)
    command = telemetry.command_name(group, argv) if group else ctx.command_path
    if group is not None and wants_json_output(group, argv):
        emit_error_event(_logger, exc, cli_command=command)
        json_output.emit(json_output.error_payload(exc))
        ctx.exit(exit_code_for(exc))
    ctx.exit(_handle_gflow_error(exc, cli_command=command, stderr=True))


def resolve_tool_specs(
    tool_specs: tuple[str, ...], *, category: Literal["image", "video"]
) -> list[tuple[ToolSpec, dict[str, str]]]:
    """Resolve ``--tool`` specs against the registry, pre-network. An unknown tool, option or
    style, invalid ``panels``, or a tool without ``category`` support raises UsageError; a
    malformed user tool file raises ConfigurationError.
    Shared by the CLI and the MCP tools, which refuse before queueing (#1831)."""
    if not tool_specs:
        return []
    from gflow_cli.tools.registry import tool_names

    tool_names()  # check user tool files once before looking up any spec
    resolved: list[tuple[ToolSpec, dict[str, str]]] = []
    for spec_str in tool_specs:
        name, options = _parse_tool_spec(spec_str)
        spec = _resolve_tool_options(name, options)
        if not spec.supports(category):
            raise click.UsageError(f"tool {name!r} does not support {category} generation.")
        # Validate the style value when provided — must match a declared domain
        # for THIS generation category (an image style is invalid on video, etc).
        style_val = options.get("style")
        if style_val is not None and spec.config.domain(style_val, category) is None:
            valid_styles = sorted(
                d.name for d in spec.config.domains if d.category in (category, "both")
            )
            raise click.UsageError(
                f"tool {name!r}: unknown {category} style {style_val!r}; "
                f"valid {category} styles: {valid_styles!r}"
            )
        resolved.append((spec, options))
    return resolved


def _tool_step(
    spec: ToolSpec, options: dict[str, str], result: ExpansionResult, previous: AppliedTool | None
) -> AppliedTool:
    """The provenance record of one ``--tool`` step, carrying the steps before it."""
    from gflow_cli.tools.invocation import applied_tool_from_spec

    outcome = "truncated" if result.was_truncated else "skipped"
    return replace(
        applied_tool_from_spec(spec, options),
        outcome="applied" if result.was_expanded else outcome,
        text=result.expanded if result.was_expanded else None,
        earlier=previous.steps() if previous is not None else (),
    )


def apply_tool_option(
    text: str,
    tool_specs: tuple[str, ...],
    *,
    category: Literal["image", "video"],
    quiet: bool,
    warning_sink: list[dict[str, str]] | None = None,
) -> tuple[str, str | None, AppliedTool | None]:
    """Apply ``--tool name[:k=v]`` specs in sequence. Returns ``(prompt_to_send,
    original_prompt|None, applied_tool|None)``. Unknown tool / wrong category →
    UsageError (pre-network). ``warning_sink`` collects failures for queued MCP replies.

    ``applied_tool`` is the provenance snapshot of the last tool requested, carrying the
    steps before it — recorded in ``operations.metadata_json.tools``, a tool that failed
    included (#2237). It is built from the
    resolved spec + options (not the tool's output), so it stays accurate even
    under a monkeypatched ``apply_tool`` in tests. ``apply_tool`` is imported at
    MODULE scope so tests can monkeypatch it.
    """
    if not tool_specs:
        return text, None, None
    # Validate the whole chain before making the first LLM request.
    resolved = resolve_tool_specs(tool_specs, category=category)

    original = text
    current = text
    changed = False
    applied: AppliedTool | None = None
    for spec, options in resolved:
        result = apply_tool(spec, current, options, category=category)
        applied = _tool_step(spec, options, result, applied)
        if result.was_expanded:
            changed = True
            current = result.expanded
            if not quiet:
                _console.print(f"[cyan]{spec.title} applied:[/cyan] [dim]{current}[/dim]")
        else:
            _warn_tool_skipped(
                spec.title,
                model_setting=llm_model_setting(spec),
                quiet=quiet,
                not_configured=result.not_configured,
                was_truncated=result.was_truncated,
            )
            _record_prompt_tool_warning(
                warning_sink,
                spec.name,
                not_configured=result.not_configured,
                was_truncated=result.was_truncated,
            )
    return current, (original if changed else None), applied


#: Latch so a 50-prompt batch emits one notice, not fifty.
_tool_skip_notified = False


def _record_prompt_tool_warning(
    warning_sink: list[dict[str, str]] | None,
    tool_name: str,
    *,
    not_configured: bool,
    was_truncated: bool = False,
) -> None:
    if warning_sink is not None:
        if was_truncated:
            message = (
                "Prompt tool reply was cut off at the token limit (finish_reason=length); "
                "the original prompt was used."
            )
        elif not_configured:
            message = (
                "Prompt-tool LLM is not configured; the original prompt was used. Set "
                "GFLOW_CLI_LLM_API_KEY or GFLOW_CLI_LLM_BASE_URL."
            )
        else:
            message = "Prompt tool expansion failed; the original prompt was used."
        warning_sink.append(
            {
                "type": "prompt_tool_fallback",
                "tool": tool_name,
                "message": message,
            }
        )


def llm_model_setting(spec: ToolSpec) -> str:
    """Name the model setting in effect: a tool's pin wins over GFLOW_CLI_LLM_MODEL."""
    if spec.config.model:
        return f"the model pinned in the tool's definition ({spec.config.model!r})"
    return "GFLOW_CLI_LLM_MODEL"


def _warn_tool_skipped(
    title: str,
    *,
    model_setting: str = "GFLOW_CLI_LLM_MODEL",
    quiet: bool,
    not_configured: bool,
    was_truncated: bool = False,
) -> None:
    """Tell the user a tool fell back, on stderr, at least once.

    The expander never raises, so a misconfigured endpoint is otherwise
    indistinguishable from success: the run exits 0, bills full credits, and
    silently uses the un-rewritten prompt. The batch and chain paths pass
    ``quiet=True``, which used to suppress this entirely -- so under quiet we
    still emit exactly one notice per process rather than none.
    """
    global _tool_skip_notified
    if quiet and _tool_skip_notified:
        return
    _tool_skip_notified = True
    if was_truncated:
        click.secho(
            f"{title} skipped — reply was cut off at the token limit (finish_reason=length); "
            f"the prompt was sent unchanged. Use a non-reasoning model in {model_setting}, lower "
            'its reasoning effort, or run `gflow tools run <tool> "test" --json` to see why.',
            err=True,
            fg="yellow",
        )
        return
    reason = (
        "the prompt-tool LLM is not configured" if not_configured else "prompt expansion failed"
    )
    click.secho(
        f"{title} skipped — {reason}; the prompt was sent unchanged. Check "
        "GFLOW_CLI_LLM_BASE_URL / GFLOW_CLI_LLM_API_KEY, or run "
        '`gflow tools run <tool> "test" --json` to see why.',
        err=True,
        fg="yellow",
    )


def _set_no_max_credits(ctx: click.Context, _param: click.Parameter, value: bool) -> None:
    if value:
        ctx.meta["no_max_credits"] = True


#: ``--no-max-credits``: ignore ``GFLOW_CLI_MAX_CREDITS`` for one command.
no_max_credits_option = click.option(
    "--no-max-credits",
    is_flag=True,
    expose_value=False,
    callback=_set_no_max_credits,
    help="Ignore GFLOW_CLI_MAX_CREDITS for this command.",
)


def resolve_max_credits(cli_value: int | None, configured: int | None) -> int | None:
    """``--max-credits``, else the configured cap unless ``--no-max-credits`` was given."""
    from gflow_cli.api.credit_cap import resolve_max_credits as _resolve  # noqa: PLC0415

    ctx = click.get_current_context(silent=True)
    if ctx is not None and ctx.meta.get("no_max_credits"):
        configured = None
    return _resolve(cli_value, configured)


# --- route-aware client construction ----------------------------------------
# Every FlowApiClient construction decides its routes before launch with the same rules the
# direct transport applies at run time, so a UI-bound request never runs on a headless page.


def _direct_transport(transport: str | None) -> bool:
    """Only ``direct_http`` has a direct route; the kill switch (``ui_automation``) has none."""
    from gflow_cli.api.transports import resolve_transport_name  # noqa: PLC0415

    return resolve_transport_name(transport) == "direct_http"


def image_route(request: GenerateImageRequest, *, transport: str | None = None) -> Route:
    """The route the direct transport takes for ``request``; agentic UI mode is the UI."""
    return direct_route.image_route(request) if _direct_transport(transport) else Route.UI


def image_visibility(
    settings: Settings,
    request: GenerateImageRequest,
    *,
    project_id: str | None,
    transport: str | None = None,
) -> BrowserVisibility:
    """The launch visibility of an image request: the measured ``image i2i --ref`` surface
    when local files are its only reason for the UI (``direct_route.local_file_refs_only``)
    in an existing project, otherwise :func:`client_visibility`."""
    if project_id is not None and direct_route.local_file_refs_only(request):
        return ui_surface_visibility(settings, "image i2i --ref", transport=transport)
    return client_visibility(settings, (image_route(request, transport=transport),))


def video_route(request: GenerateVideoRequest, *, transport: str | None = None) -> Route:
    """The route the direct transport takes for ``request``.

    The request carries its effective cap (callers resolve ``GFLOW_CLI_MAX_CREDITS`` and
    ``--no-max-credits`` into it), so a capped video routes to the UI, where the quote is
    read, and an explicitly uncapped one routes on its shape.
    """
    return direct_route.video_route(request) if _direct_transport(transport) else Route.UI


def upscale_route(scale: str, catalog_row: object | None, *, transport: str | None = None) -> Route:
    """The route a video upscale takes, from the local catalog row alone."""
    if not _direct_transport(transport):
        return Route.UI
    return direct_route.upscale_route(scale, catalog_row)


def image_upscale_route(scale: str, *, transport: str | None = None) -> Route:
    """The route an image upscale takes (``SPrCad`` over direct HTTP, #1592)."""
    if not _direct_transport(transport):
        return Route.UI
    return direct_route.image_upscale_route(scale.strip().lower())


def upscale_visibility(
    settings: Settings,
    profile_dir: Path,
    media_id: str,
    scale: str,
    kind: str = "video",
    *,
    transport: str | None = None,
    route: Route | None = None,
) -> BrowserVisibility:
    """An upscale's launch visibility (#1554).

    A video upscale routes on its local catalog row and an image upscale on the settings (no
    network read; a caller that already planned the route passes it). The download-menu path
    (an upscale routed to the UI) launches headless for a scale in
    :data:`HEADLESS_UI_SURFACES`, except with an explicit labs.google host: only
    flow.google.com was measured.
    """
    scale = scale.strip().lower()
    if kind == "video" and route is None:
        from gflow_cli.api._flow_media_edit import upscale_catalog_row  # noqa: PLC0415

        row = upscale_catalog_row(settings, profile_dir, media_id)
        route = upscale_route(scale, row, transport=transport)
    elif route is None:
        route = image_upscale_route(scale, transport=transport)
    if route is Route.DIRECT or settings.flow_host == "labs.google":
        return client_visibility(settings, (route or Route.UI,))
    return ui_surface_visibility(settings, f"{kind} upscale {scale}", transport=transport)


def client_visibility(
    settings: Settings, routes: Iterable[Route] = (Route.UI,)
) -> BrowserVisibility:
    """The launch visibility for a client that runs ``routes``.

    UI-only commands pass nothing and launch headed under ``auto``; a run with any UI item
    launches headed for the whole run; an explicit setting wins.
    """
    return plan_visibility(settings.browser_visibility, routes)


# Flow UI surfaces measured in a headless browser (#1554). ``auto`` launches these headless;
# every other UI surface stays headed until it is measured.
HEADLESS_UI_SURFACES: Final = frozenset(
    {
        "video t2v capped",
        "video r2v",
        "movie run",
        "video extend",
        "media trash",
        "image i2i --ref",
        "video upscale 720p",
        "video upscale 270p",
        # 4K needs an Ultra account, which was not available to measure: it follows the
        # measured video download-menu path by an explicit decision (#1554).
        "video upscale 4k",
    }
)


def ui_surface_visibility(
    settings: Settings, surface: str, *, transport: str | None = None
) -> BrowserVisibility:
    """The launch visibility of a Flow UI ``surface`` (#1554).

    A surface in :data:`HEADLESS_UI_SURFACES` launches headless under ``auto``; any other
    surface, and every surface under the kill switch (``GFLOW_CLI_TRANSPORT=ui_automation``),
    launches headed. An explicit setting wins. The evidence for each surface is in
    ``docs/BROWSER_MODES.md``.
    """
    measured = surface in HEADLESS_UI_SURFACES and _direct_transport(transport)
    return plan_visibility(settings.browser_visibility, () if measured else (Route.UI,))


async def video_client_visibility(
    settings: Settings,
    profile_dir: Path,
    routes: Sequence[Route] | None = None,
    *,
    request: GenerateVideoRequest | None = None,
    transport: str | None = None,
) -> BrowserVisibility:
    """:func:`client_visibility` for video, after the browser-free zero-balance check.

    A planned direct clip meeting a balance of 0 ends with exit 37 before any browser
    launches; an unreadable balance skips the check. This is the only balance check: once
    the profile's Chrome runs, it holds the on-disk cookie jar the read needs. With
    ``request``, a measured headless video surface (a capped text-to-video whose cap is its
    only reason for the UI, an r2v from one local image) launches headless (#1554); without
    ``routes``, the request's own route is planned.
    """
    if routes is None:  # one clip, planned on its own request
        assert request is not None
        routes = (video_route(request, transport=transport),)
    # shortcut: a bare t2v's selection is unread before launch, so a [Lower Priority] selection
    # is refused too; revisit on #1639
    if Route.DIRECT in routes:
        from gflow_cli.api.transports.direct_http._transport import (  # noqa: PLC0415
            refuse_empty_balance,
        )

        await refuse_empty_balance(profile_dir)
    surface = direct_route.headless_video_surface(request) if request is not None else None
    if surface is not None:
        return ui_surface_visibility(settings, surface, transport=transport)
    return client_visibility(settings, routes)


def forgive_console_encoding() -> None:
    """Make stdout replace characters it cannot encode instead of raising.

    Pages and prompts hold `—`, `→` and emoji, and a Windows console is frequently cp1252.
    Printing straight into one raises `UnicodeEncodeError` part-way through a page — the
    exact shape of #846, shipped one release ago.

    One `reconfigure` covers `click.echo`, Rich's tables **and** Rich's box-drawing
    glyphs; the per-string helper this replaces covered only the strings it was wrapped
    around, and a review proved it: replacing every one of its call sites with `str` left
    the whole suite green. A stdout without `reconfigure` (a captured stream in a test
    harness) is already text-mode and UTF-8, so there is nothing to forgive there.
    """
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is None:
        return
    try:
        reconfigure(errors="replace")
    except (ValueError, OSError):  # pragma: no cover - a stream that refuses to be retuned
        pass


def safe_path_text(path: Path) -> str:
    """Format a path for terminal display, avoiding absolute path leaks.

    Tries to:
    1. Make path relative to CWD if it's underneath.
    2. Replace Path.home() with '~' if it's underneath.
    3. Fall back to str(path) but warn in review that this might leak.
    """
    try:
        # 1. CWD relative
        cwd = Path.cwd().resolve()
        p_resolved = path.resolve()
        if p_resolved.is_relative_to(cwd):
            return str(p_resolved.relative_to(cwd))

        # 2. Home relative
        home = Path.home().resolve()
        if p_resolved.is_relative_to(home):
            # Using forward slashes for cross-platform feel in ~ paths
            rel = p_resolved.relative_to(home)
            return "~/" + str(rel).replace("\\", "/")

        # 3. If it's still absolute, and we're on Windows, check if it's in a drive root
        # that isn't the home drive, or just return the resolved path.
        return str(p_resolved)
    except (ValueError, RuntimeError, OSError):
        # Fallback for any resolution error (e.g. invalid chars on Win)
        return str(path)


def _handle_gflow_error(exc: GFlowError, *, cli_command: str, stderr: bool = False) -> int:
    """Print user-facing message + remediation, emit ``error_raised`` event,
    return exit code.
    """
    from gflow_cli.error_docs import cli_docs_pointer

    emit_error_event(_logger, exc, cli_command=cli_command)
    console = Console(stderr=True) if stderr else _console
    print_result_warnings(console, exc.result_warnings or [])  # #1804
    console.print(f"[red]{escape(exc.title)}:[/red] {escape(exc.detail or '')}")
    if exc.remediation:
        console.print(f"[yellow]-> {escape(exc.remediation)}[/yellow]")
    console.print(f"Docs: {cli_docs_pointer(exc.problem_type)}", markup=False)
    _print_incident_ref(exc.incident_ref, console=console)
    return exit_code_for(exc)


def _print_incident_ref(ref: Any, console: Console | None = None) -> None:
    """One incident sentence for both error paths (S04/S21); the report line
    keys on the ref's artifact tuple — the same source of truth as --json."""
    if ref is None or getattr(ref, "path", None) is None:
        return
    c = console or _console
    c.print(
        f"Incident bundle: {ref.path} — review before sharing; sensitive "
        "artifacts may contain account or media data.",
        markup=False,
    )
    if "report.md" in getattr(ref, "artifacts", ()):
        c.print(f"Pre-filled bug report: {ref.path / 'report.md'}", markup=False)


def _handle_unhandled_error(exc: BaseException, *, cli_command: str, stderr: bool = False) -> int:
    """Catch-all for non-:class:`GFlowError`. Privacy-safe by default: the
    console shows only a generic message (the structured telemetry event is
    always SHA-256-hashed regardless of this setting — see
    ``emit_unhandled_event``). Set GFLOW_CLI_DEBUG_TRACEBACK=1 to print the
    real exception + traceback to the console instead (local debugging only —
    the output may contain tokens/cookies). Always returns exit code 1.
    """
    emit_unhandled_event(_logger, exc, cli_command=cli_command)
    console = Console(stderr=True) if stderr else _console
    incident_ref = getattr(exc, "incident_ref", None)
    print_result_warnings(console, getattr(exc, "result_warnings", None) or [])  # #1820
    if get_settings().debug_traceback:
        console.print(
            "[yellow]GFLOW_CLI_DEBUG_TRACEBACK is set — the output below may "
            "contain tokens/cookies. Do not share it publicly.[/yellow]"
        )
        console.print("".join(traceback.format_exception(exc)), markup=False)
    else:
        console.print(f"[red]Unexpected error.[/red] ({escape(type(exc).__name__)})")
        if (signature := json_output.crash_signature(exc)) is not None:
            console.print(f"Signature: {signature}", markup=False)
        console.print(json_output.unexpected_remediation(incident_ref), markup=False)
    _print_incident_ref(incident_ref, console=console)
    return 1


# ------------------------------------------------------------ bridge verbs (#1193)
# `image generate` / `video generate` pick the mode verb from the inputs and then ARE that verb:
# the raw arguments are parsed again by the mode verb itself, so its envvars, callbacks,
# required checks, parameter sources and "No such option" errors are a direct call's.

_BRIDGE_ARGS_META = "gflow.bridge_args"


class BridgeCommand(click.Command):
    """A bridge verb: routes on its raw arguments, then hands them to the resolved verb.

    Only ``--help`` and shell completion parse against the union of the mode verbs'
    options. A run parses loosely (no types, callbacks, envvars or required checks) just
    to read the routing inputs, so every other option is judged by the resolved verb.
    """

    #: Deprecated spellings the mode verbs accept and a bridge refuses (set by bridge_params).
    refused: tuple[click.Option, ...] = ()

    #: The verb's routing rule: loosely read values -> the mode verb and why (#1193).
    route: Callable[[dict[str, Any]], tuple[click.Command, str]]

    def parse_args(self, ctx: click.Context, args: list[str]) -> list[str]:
        ahead = args[: args.index("--")] if "--" in args else args
        if ctx.resilient_parsing or any(a in ctx.help_option_names for a in ahead):
            return super().parse_args(ctx, args)
        ctx.meta[_BRIDGE_ARGS_META] = list(args)
        ctx.params = _routing_values(ctx, self, args)
        return []


def _routing_values(ctx: click.Context, cmd: BridgeCommand, args: list[str]) -> dict[str, Any]:
    """The bridge's arguments read loosely: ``positionals`` plus each option's raw value."""
    options = (p for p in (*cmd.params, *cmd.refused) if isinstance(p, click.Option))
    router = click.Command(
        cmd.name,
        params=[click.Argument(["positionals"], nargs=-1), *map(_loose_copy, options)],
        context_settings={"ignore_unknown_options": True, "help_option_names": []},
    )
    values = router.make_context(ctx.info_name, list(args), parent=ctx.parent).params
    for param in cmd.refused:
        if values.pop(param.name or "", None):
            typed = next((a for a in args if a.split("=", 1)[0] in param.opts), param.opts[0])
            raise click.NoSuchOption(typed, ctx=ctx)
    return values


def _loose_copy(param: click.Option) -> click.Option:
    """*param* reduced to its spelling and arity, so reading it can never fail or prompt."""
    loose = copy.copy(param)
    loose.required = False
    loose.callback = None
    loose.envvar = None
    loose.allow_from_autoenv = False
    loose.prompt = None
    loose.is_eager = False
    if not (param.is_flag or param.count):
        loose.type = click.STRING
        loose.default = None
    return loose


def bridge_params(
    cmd: BridgeCommand,
    *modes: click.Command,
    exclude: tuple[str, ...] = (),
    help_for: dict[str, str] | None = None,
) -> None:
    """Give *cmd* its own arguments plus every mode verb's options, for ``--help``.

    An option a mode requires (``--ref``) is relaxed, and ``help_for`` rewrites help that
    only reads right on one mode verb, each on a copy so the mode verb is untouched. A
    deprecated spelling (``-o/--output PATH``, #1158, and *exclude*) is refused instead: a
    new verb starts on the current flags.
    """
    overrides = help_for or {}
    params = list(cmd.params)
    refused: dict[str, click.Option] = {}
    seen = {p.name for p in params}
    for param in (p for mode in modes for p in mode.params):
        if isinstance(param, click.Option) and param.name in exclude:
            refused.setdefault(param.name or "", param)
        elif not isinstance(param, click.Argument) and param.name not in seen:
            seen.add(param.name)
            params.append(_bridge_copy(param, overrides))
    cmd.params = params
    cmd.refused = tuple(refused.values())


def _bridge_copy(param: click.Parameter, overrides: dict[str, str]) -> click.Parameter:
    """*param* as the bridge shows it: optional, and with its help rewritten if asked."""
    if not param.required and param.name not in overrides:
        return param
    param = copy.copy(param)
    param.required = False
    if isinstance(param, click.Option) and param.name in overrides:
        param.help = overrides[param.name]
    return param


def run_bridged(ctx: click.Context, mode: click.Command, why: str) -> None:
    """Run *mode* on the bridge's raw arguments, exactly as if it had been called.

    A usage error the mode raises names the verb the bridge resolved to and why.
    """
    group = ctx.parent.info_name if ctx.parent is not None else ""
    raw: list[str] | None = ctx.meta.get(_BRIDGE_ARGS_META)
    if raw is None:
        msg = (
            f"`gflow {group} {ctx.info_name}` routes on its command-line arguments; run it "
            "from the command line, not through ctx.invoke()."
        )
        raise click.UsageError(msg, ctx=ctx)
    ctx.meta[json_output.BRIDGE_MODE_META] = mode.name
    try:
        sub = mode.make_context(mode.name, list(raw), parent=ctx.parent)
        with sub:
            mode.invoke(sub)
    except click.UsageError as exc:
        msg = (
            f"{exc.format_message()}\n`gflow {group} {ctx.info_name}` resolved to "
            f"`gflow {group} {mode.name}` ({why})."
        )
        raise click.UsageError(msg, ctx=exc.ctx) from exc


def _note_nothing_submitted() -> None:
    """Tell an active idempotency guard the failure proves nothing was submitted."""
    from gflow_cli import cli_idempotency  # noqa: PLC0415 - cli imports this module

    cli_idempotency.note_nothing_submitted()


def run_with_handlers(
    coro_factory: Callable[[], Coroutine[Any, Any, Any]],
    *,
    cli_command: str,
    as_json: bool = False,
    output_format: str = "table",
) -> None:
    """Wrap an :func:`asyncio.run` call in the GFlowError + unhandled handlers.

    The factory pattern (``lambda: _run_t2i(...)``) is intentional: it defers
    coroutine creation until we're inside the try/except so any exception
    raised at construction time (e.g. by an eager validator) also hits the
    handler.

    Usage in a Click command body::

        run_with_handlers(
            lambda: _run_t2i(prompt, ...),
            cli_command="image t2i",
        )

    When ``as_json`` is set the error path emits a machine-readable JSON
    payload on stdout instead of the Rich message (the observability event
    still fires either way) so a programmatic caller gets a parseable failure
    with the same exit code. The success payload is the coroutine's own
    responsibility — it knows the result shape.
    """
    import asyncio

    # Bind the command name so downstream fixed-field consumers (the incident
    # manifest's `command`, log correlation) can read it from contextvars —
    # the CLI boundary is the one place that knows it.
    structlog.contextvars.bind_contextvars(cli_command=cli_command)
    flags_token = CLI_FLAGS.set(_cli_flag_names())
    # Long-lived processes (MCP server, `gflow serve`, the worker, a test
    # session) run many commands. Without this, a finished `video extend`
    # leaves its resume id behind and an unrelated Ctrl+C later prints it.
    clear_interrupt_context()
    is_id = output_format == OutputFormat.ID.value
    try:
        asyncio.run(coro_factory())
    except GFlowError as e:
        if e.charged == "no":
            _note_nothing_submitted()
        if as_json:
            emit_error_event(_logger, e, cli_command=cli_command)
            json_output.emit(json_output.error_payload(e))
            sys.exit(exit_code_for(e))
        sys.exit(_handle_gflow_error(e, cli_command=cli_command, stderr=is_id))
    except (KeyboardInterrupt, click.Abort):
        _report_interrupt()
        sys.exit(130)
    except (click.UsageError, NameRuleError):
        # Click (or the outer JSON usage handler) renders input errors and exits with 2.
        raise
    except SystemExit:
        # A coroutine that has already taken responsibility for its own exit
        # (e.g. `video t2v --json` emits the failed `video_result` payload and
        # then raises SystemExit(1) so we don't print a second "Saved:" / Rich
        # error). Propagate the exit code without emitting a SECOND JSON
        # `UnexpectedError` payload through the catch-all below — that would
        # leave stdout with two concatenated documents that no `json.loads`
        # call can parse, defeating the whole point of --json.
        raise
    except BaseException as e:
        uncharged = is_marked_uncharged(e)
        if uncharged:
            _note_nothing_submitted()
        if as_json:
            emit_unhandled_event(_logger, e, cli_command=cli_command)
            debug_exc = e if get_settings().debug_traceback else None
            json_output.emit(
                json_output.unexpected_payload(
                    debug=debug_exc,
                    exc=e,
                    incident_ref=getattr(e, "incident_ref", None),
                    warnings=getattr(e, "result_warnings", None),
                    charged="no" if uncharged else "maybe",
                )
            )
            sys.exit(1)
        sys.exit(_handle_unhandled_error(e, cli_command=cli_command, stderr=is_id))
    finally:
        # Same reasoning as `clear_interrupt_context()` above, applied to the binding
        # this function makes itself: a long-lived process runs many commands through
        # here without passing back through `cli.main()`, which is the only place that
        # clears contextvars. Left bound, a finished command labels the NEXT one's logs
        # with its own name -- and a wrong `cli_command` is worse than a missing one,
        # because it sends whoever is reading to the wrong command. Measured in the
        # 2026-09-07 e2e sweep: six captures labelled `project rename` whose request
        # bodies were `project.createProject`. `sys.exit` raises SystemExit, so this
        # runs on every path out, including the error ones.
        structlog.contextvars.unbind_contextvars("cli_command")
        CLI_FLAGS.reset(flags_token)


def _cli_flag_names() -> tuple[str, ...] | None:
    """The running command's registered flag names, no values; ``None`` outside Click.

    Best-effort metadata for the incident manifest: it never raises, so it cannot fail
    the command it describes (it runs before ``run_with_handlers``' ``try``)."""
    from gflow_cli import telemetry

    ctx = click.get_current_context(silent=True)
    if ctx is None or not isinstance(root := ctx.find_root().command, click.Group):
        return None
    try:
        return tuple(telemetry.leaf_and_flags(root, ctx.meta.get(telemetry.ARGV_META, []))[1])
    except Exception:  # noqa: BLE001 — a missing flag list beats a failed command
        return None


# ---------------------------------------------------------------------------
# Profile / provider helpers (relocated from cli_image.py + cli_video.py in T4b)
# ---------------------------------------------------------------------------


def _resolve_profile(profile: str | None) -> str:
    """Return the active profile name or exit with a friendly message.

    Precedence (delegated to :func:`profile_store.resolve_profile`):

    1. *profile* argument (the CLI ``--profile`` flag) if truthy
    2. ``GFLOW_CLI_PROFILE`` env var
    3. ``config.toml`` default under ``$GFLOW_CLI_HOME``
    4. single discovered ``profile_*`` directory under ``$GFLOW_CLI_HOME``
    5. raise — surfaced to the user as a yellow Rich message and exit 2
    """
    if profile:
        return profile
    try:
        return profile_store.resolve_profile(None)
    except (profile_store.NoProfilesError, profile_store.NoDefaultProfileError) as exc:
        _profile_resolution_error(exc)


def _profile_resolution_error(
    exc: profile_store.NoProfilesError | profile_store.NoDefaultProfileError,
) -> NoReturn:
    """Render the typed preflight error for a failed implicit profile selection."""
    if isinstance(exc, profile_store.NoProfilesError):
        _preflight_exit(
            f"[yellow]{escape(str(exc))}[/yellow]", str(exc), "no-profile", type(exc).__name__
        )
    _preflight_exit(
        f"[yellow]{escape(str(exc))}[/yellow]",
        str(exc),
        "no-default-profile",
        type(exc).__name__,
        available_profiles=exc.available,
    )


def _make_provider_dir(profile_name: str) -> Path:
    """Return the Playwright profile dir for *profile_name*, or exit if absent.

    Does NOT create the directory — that's :func:`gflow_cli.auth.login`'s
    responsibility. If the dir is missing the user is prompted to run
    ``gflow auth login`` and the process exits with code 2.
    """
    pdir = auth_mod.profile_dir(profile_name)
    if not pdir.exists():
        _preflight_exit(
            f"[red]No session for profile '{profile_name}'.[/red] "
            "Run [bold]gflow auth login[/bold] first.",
            f"No session for profile '{profile_name}'. Run gflow auth login first.",
            "no-profile",
            "ProfileDirectoryNotFound",
            title="Profile Directory Not Found",
        )
    return pdir


def _preflight_exit(
    rich_message: str, detail: str, kind: json_output.PreflightKind, cls: str, **payload: Any
) -> NoReturn:
    """Exit 2 before a Flow request. Keep ID output free of diagnostics."""
    ctx = click.get_current_context(silent=True)
    if ctx is not None and ctx.meta.get(_JSON_OUTPUT_META):
        json_output.emit(json_output.preflight_payload(detail, kind=kind, cls=cls, **payload))
    elif ctx is not None and ctx.params.get("output_format") == OutputFormat.ID.value:
        click.echo(detail, err=True)
    else:
        _console.print(rich_message)
    sys.exit(2)


# ---------------------------------------------------------------------------
# Interrupt context
# ---------------------------------------------------------------------------
# A long, billed run (chained extends, `video chain`, `movie run`) can be Ctrl+C'd
# mid-flight. Exiting 130 silently leaves the user unable to tell whether anything
# was charged or how to resume, which for a paid run is a data-loss-shaped bug.
# Commands publish their progress here; the boundary handler reads it on the way
# out. Module-level rather than threaded through every signature because the
# handler is shared and the alternative is changing every command's plumbing.
_INTERRUPT_CONTEXT: dict[str, object] = {}


def set_interrupt_context(
    *, credits_spent: int | None = None, resume_id: str | None = None, segments_done: int = 0
) -> None:
    """Publish what an interrupt would be abandoning. Call it as progress is made."""
    if credits_spent is not None:
        _INTERRUPT_CONTEXT["credits_spent"] = credits_spent
    if resume_id is not None:
        _INTERRUPT_CONTEXT["resume_id"] = resume_id
    _INTERRUPT_CONTEXT["segments_done"] = segments_done


def clear_interrupt_context() -> None:
    _INTERRUPT_CONTEXT.clear()


def _report_interrupt() -> None:
    """Print what was spent and how to resume. Silent when nothing was spent, so
    one-shot commands do not grow a spurious banner."""
    if not _INTERRUPT_CONTEXT:
        return
    spent = _INTERRUPT_CONTEXT.get("credits_spent")
    resume_id = _INTERRUPT_CONTEXT.get("resume_id")
    done = _INTERRUPT_CONTEXT.get("segments_done") or 0
    if not spent and not resume_id:
        return
    _console.print("")
    _console.print("[yellow]Interrupted.[/yellow]")
    if done:
        _console.print(f"  completed   : {done} segment(s), already generated and billed")
    if spent:
        _console.print(f"  credits spent: {spent}")
    if resume_id:
        _console.print(f"  resume with : --resume-from {resume_id}")


def thinking_level_option(func: Callable[..., Any]) -> Callable[..., Any]:
    """Shared ``--thinking-level`` Click option for image generation commands."""
    from gflow_cli.api.image import ThinkingLevel

    return click.option(
        "--thinking-level",
        "thinking_level",
        type=click.Choice([t.value for t in ThinkingLevel], case_sensitive=False),
        default=None,
        help=(
            "Image thinking level in Flow's settings pane: 'low', 'medium', or 'high' "
            "(when omitted, Flow's existing setting is left untouched). Single-prompt only."
        ),
    )(func)


def resolution_option(func: Callable[..., Any]) -> Callable[..., Any]:
    """Shared ``--resolution`` Click option for image generation commands (#1985)."""
    from gflow_cli.api.image import ImageResolution

    return click.option(
        "--resolution",
        "resolution",
        type=click.Choice([r.value for r in ImageResolution], case_sensitive=False),
        default=None,
        help=(
            "Native image resolution in Flow's settings pane, Nano Banana 3 only "
            "(--model nano3): '1k' or '2k'. When omitted, Flow's existing setting is left "
            "untouched (2K was the pane default on the measured account). 2K and 1K count "
            "against different daily quotas. Single-prompt only; always drives the UI."
        ),
    )(func)


def check_resolution_model(resolution: str | None, model: str) -> None:
    """Exit 2 before any browser when ``--resolution`` meets a model without the control."""
    from gflow_cli.api.image import RESOLUTION_MODEL_REFUSAL, RESOLUTION_MODELS, Model

    if resolution is not None and Model.from_cli(model) not in RESOLUTION_MODELS:
        raise click.UsageError(RESOLUTION_MODEL_REFUSAL)


def validate_t2i_flags(
    *,
    is_multi_prompt: bool,
    output_file: Path | None,
    instructions: tuple[str, ...],
    reference_entities: tuple[str, ...],
    as_json: bool,
    output_format: str,
    ui_mode: str | None,
    thinking_level: str | None,
    resolution: str | None = None,
    collection: str | None = None,
) -> None:
    """Validate single-prompt-only and arm-conflict flags on ``gflow image t2i``."""

    if ui_mode == UiMode.CLASSIC.value and instructions:
        raise click.UsageError(
            "--ui-mode classic is incompatible with -i (instructions need the agentic UI)."
        )
    if not is_multi_prompt:
        return
    multi_only_errors = (
        (
            output_file is not None,
            "--out-file is single-prompt only; remove the extra prompts or use --out for"
            " directory output.",
        ),
        (bool(instructions), "--instruction is single-prompt only; remove the extra prompts."),
        (
            bool(reference_entities),
            "--reference-entity is single-prompt only; remove the extra prompts.",
        ),
        (
            as_json or output_format != OutputFormat.TABLE.value,
            "--json is single-prompt only; remove the extra prompts.",
        ),
        (
            ui_mode is not None,
            "--ui-mode is single-prompt only; set GFLOW_CLI_UI_MODE for batch runs.",
        ),
        (
            thinking_level is not None,
            "--thinking-level is single-prompt only; remove the extra prompts.",
        ),
        (
            resolution is not None,
            "--resolution is single-prompt only; remove the extra prompts.",
        ),
        (
            bool(collection and collection.strip()),
            "--collection is single-prompt only; remove the extra prompts.",
        ),
    )
    for bad, msg in multi_only_errors:
        if bad:
            raise click.UsageError(msg)


def same_frame(first: str, second: str) -> bool:
    """True when two frame arguments name one media id or one file."""
    if is_media_uuid(first) or is_media_uuid(second):
        return first.lower() == second.lower()
    try:
        return os.path.samefile(first, second)
    except (OSError, ValueError):
        return first == second


def is_image_file(value: str) -> bool:
    """True when *value* names an existing image; a prompt too long to stat is not one."""
    path = Path(value)
    try:  # ENAMETOOLONG on POSIX < 3.13
        return path.suffix.lower() in {*IMAGE_EXTS, ".gif"} and path.is_file()
    except OSError:
        return False


def prompt_not_image(value: str) -> str:
    """Return *value* as the PROMPT; refuse a file or media id, which would be billed as text."""
    if is_media_uuid(value) or is_image_file(value):
        kind = "a media ID" if is_media_uuid(value) else "an image"
        msg = f"PROMPT is missing: {value} is {kind}, not a prompt."
        raise click.UsageError(msg)
    return value


def refuse_image_prompts(
    ctx: click.Context, _param: click.Parameter, value: str | tuple[str, ...]
) -> str | tuple[str, ...]:
    """Click callback for a PROMPT argument, one value or ``nargs=-1``."""
    if ctx.resilient_parsing:  # tab completion must print nothing
        return value
    group, argv = _invocation(ctx)
    with json_usage_errors(group is not None and wants_json_output(group, argv)):
        for prompt in (value,) if isinstance(value, str) else value:
            prompt_not_image(prompt)
    return value
