"""``--idempotency-key`` for the CLI generation commands (#2238).

The MCP tools take a caller's ``idempotency_key`` and keep the attempt in the worker queue
(``gflow_cli.mcp.idempotency``). This module is the CLI half: a single-request generation
command repeated with the same key and the same arguments returns its recorded outcome and
submits nothing.

A keyed call claims a row in the local catalog (``cli_idempotency``) before the command
body runs. The row starts ``running``; a crash leaves it there, so a repeat is refused
rather than silently resubmitted. When the command ends, the row records ``completed`` or
``failed`` with its exit code and captured stdout/stderr, which a repeat replays. A key is
free again only when the call was refused before it could submit anything: a usage error
(exit 2) or an error the CLI boundary knows submitted nothing (``GFlowError.charged ==
"no"``, e.g. a locked profile, or an exception marked by ``nothing_submitted``). The raw
key is never stored: the row is keyed by its SHA-256.

Limits, shared with ``gflow request-key``: only the single-request generation commands
(image t2i/i2i, video t2v/i2v/r2v/edit/extend and their generate bridges), one prompt (not
--prompts-file or --stdin), no --tool. Movies, layers, batch and upscale have no key.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import sys
from contextvars import ContextVar
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, ParamSpec, TypeVar, cast

import click

from gflow_cli import json_output
from gflow_cli.canonical import canonical_request_and_args
from gflow_cli.config import get_settings
from gflow_cli.data.idempotency_repo import CliIdempotencyRepository, IdempotencyRecord
from gflow_cli.data.store import DataStore
from gflow_cli.display_names import NameRuleError
from gflow_cli.errors import DataStoreError, GFlowError, exit_code_for

if TYPE_CHECKING:
    from collections.abc import Callable

    from gflow_cli.canonical import CanonicalRequest

__all__ = [
    "active_key",
    "activate",
    "check_invocation",
    "clear",
    "idempotent_generation",
    "install_guards",
    "note_nothing_submitted",
    "run_guarded",
]

_MAX_KEY_LENGTH = 255
#: Partial image results exit 80 after printing the result (#1477): a completed outcome.
_PARTIAL_RESULT_EXIT_CODE = 80
#: Bridge verbs: they resolve to one of the supported mode verbs when they run.
_BRIDGE_PATHS = frozenset({"image generate", "video generate"})

_ACTIVE_KEY: ContextVar[str | None] = ContextVar("gflow_idempotency_key", default=None)
_ACTIVE_ARGV: ContextVar[tuple[str, ...]] = ContextVar("gflow_idempotency_argv", default=())
_NOTHING_SUBMITTED: ContextVar[bool] = ContextVar(
    "gflow_idempotency_nothing_submitted", default=False
)

_P = ParamSpec("_P")
_R = TypeVar("_R")


def activate(key: str | None, argv: list[str] | tuple[str, ...]) -> None:
    """Bind the invocation's ``--idempotency-key`` (or None) for the command callbacks."""
    _ACTIVE_KEY.set(key)
    _ACTIVE_ARGV.set(tuple(argv))
    _NOTHING_SUBMITTED.set(False)


def clear() -> None:
    """Forget the active key once the invocation ends."""
    _ACTIVE_KEY.set(None)
    _ACTIVE_ARGV.set(())
    _NOTHING_SUBMITTED.set(False)


def note_nothing_submitted() -> None:
    """Tell the guard the call is failing with proof that nothing was submitted.

    The CLI error boundaries call this when a refusal carries explicit pre-submit
    evidence: a ``GFlowError`` with ``charged == "no"`` (e.g. a locked profile) or an
    exception stamped by ``gflow_cli.errors.nothing_submitted``. The guard then discards
    the claimed key instead of recording a failure, so a repeat may run once the refusal
    clears. Without the mark only a usage error or exit 2 frees the key.
    """
    _NOTHING_SUBMITTED.set(True)


def active_key() -> str | None:
    """The ``--idempotency-key`` value given to this invocation, if any."""
    return _ACTIVE_KEY.get()


def key_id_of(key: str) -> str:
    """The catalog primary key for a caller key; the raw key is never stored."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _canonical_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Enum):
        return _canonical_value(value.value)
    if isinstance(value, (list, tuple)):
        items = cast("list[Any] | tuple[Any, ...]", value)
        return [_canonical_value(item) for item in items]
    if isinstance(value, dict):
        mapping = cast("dict[Any, Any]", value)
        return {str(k): _canonical_value(v) for k, v in mapping.items()}
    return str(value)


def _effective_profile(cli_profile: object) -> str:
    """The profile name this call resolves to, or the flag value when none resolves."""
    from gflow_cli import profile_store  # noqa: PLC0415 - keeps the module import light

    name = cli_profile if isinstance(cli_profile, str) else None
    try:
        return profile_store.resolve_profile(name)
    except (profile_store.NoProfilesError, profile_store.NoDefaultProfileError):
        return name or ""


def _fingerprint(request: CanonicalRequest, given: dict[str, Any], profile: str) -> str:
    """SHA-256 of the canonical request, the parsed options and the profile.

    The canonical request normalizes spellings; the parsed options cover what the request
    key leaves out (output destination, project, transport, output format). A repeat with
    any other option is a different request and is refused.
    """
    args = {name: _canonical_value(value) for name, value in given.items() if name != "profile"}
    body = json.dumps(
        {"profile": profile, "path": request.path, "params": request.params, "args": args},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _strip_global_options(argv: list[str]) -> list[str]:
    """Drop root options from a hoisted argv before ``canonical_request_and_args``."""
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg in ("-v", "--verbose"):
            index += 1
        elif arg in ("--env-file", "--idempotency-key"):
            index += 2
        elif arg.startswith(("--env-file=", "--idempotency-key=")):
            index += 1
        else:
            break
    return argv[index:]


def _wants_json(argv: tuple[str, ...]) -> bool:
    from gflow_cli._cli_helpers import wants_json_output  # noqa: PLC0415
    from gflow_cli.cli import main  # noqa: PLC0415 - cli imports this module

    try:
        return wants_json_output(main, _strip_global_options(list(argv)))
    except Exception:  # noqa: BLE001 - a broken detection must not hide the error
        return False


def _fail_usage(message: str, argv: tuple[str, ...]) -> NoReturn:
    """Refuse the keyed call before anything is submitted; exit 2."""
    if _wants_json(argv):
        json_output.emit(
            json_output.preflight_payload(
                message,
                kind="bad-parameter",
                cls="UsageError",
                exit_code=2,
                title="Idempotency Key Refused",
            )
        )
        sys.exit(2)
    raise click.UsageError(message)


def check_invocation(argv: list[str] | tuple[str, ...], key: str) -> None:
    """Refuse ``--idempotency-key`` on a command that is not a single-request generation."""
    from gflow_cli import canonical  # noqa: PLC0415
    from gflow_cli.cli import main  # noqa: PLC0415 - cli imports this module
    from gflow_cli.telemetry import resolve_command  # noqa: PLC0415

    clean = _strip_global_options(list(argv))
    path, _command, _args = resolve_command(main, clean)
    if path in canonical.SUPPORTED or path in _BRIDGE_PATHS:
        return
    _fail_usage(
        f"`gflow {path}` is not one generation command; --idempotency-key exists for: "
        f"{', '.join(sorted(canonical.SUPPORTED))} and the image/video generate bridges.",
        tuple(argv),
    )


def _fail_canonical(exc: click.UsageError, argv: tuple[str, ...]) -> NoReturn:
    if _wants_json(argv):
        json_output.emit(
            json_output.preflight_payload(
                exc.format_message(),
                kind="bad-parameter",
                cls=type(exc).__name__,
                exit_code=exc.exit_code,
            )
        )
        sys.exit(exc.exit_code)
    raise exc


def _fail_gflow(exc: GFlowError, argv: tuple[str, ...]) -> NoReturn:
    """Report a GFlowError raised by the guard itself (e.g. catalog unreadable)."""
    from gflow_cli._cli_helpers import _handle_gflow_error  # noqa: PLC0415
    from gflow_cli.cli import main  # noqa: PLC0415
    from gflow_cli.telemetry import command_name  # noqa: PLC0415

    if _wants_json(argv):
        json_output.emit(json_output.error_payload(exc))
    else:
        clean = _strip_global_options(list(argv))
        _handle_gflow_error(exc, cli_command=command_name(main, clean))
    sys.exit(exit_code_for(exc))


class _Tee:
    """Write-through stream proxy that keeps a copy for the recorded outcome."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream
        self._chunks: list[str] = []

    def write(self, text: Any) -> int:
        if isinstance(text, bytes):
            self._chunks.append(text.decode("utf-8", errors="replace"))
        else:
            self._chunks.append(text)
        return int(self._stream.write(text))

    def flush(self) -> None:
        self._stream.flush()

    def value(self) -> str:
        return "".join(self._chunks)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def _exit_code_of(exc: BaseException) -> int:
    if isinstance(exc, click.exceptions.Exit):
        return int(exc.exit_code)
    if isinstance(exc, SystemExit):
        code = exc.code
        if code is None:
            return 0
        if isinstance(code, int):
            return code
        return 1
    return 1


def _replay(record: IdempotencyRecord) -> NoReturn:
    """Print the recorded outcome and exit with its code; submit nothing."""
    payload: dict[str, Any] | None = None
    if record.stdout:
        try:
            parsed = json.loads(record.stdout)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            payload = {**parsed, "idempotent_replay": True}
    if payload is not None:
        json_output.emit(payload)
    elif record.stdout:
        sys.stdout.write(record.stdout)
        sys.stdout.flush()
    if record.stderr:
        sys.stderr.write(record.stderr)
        sys.stderr.flush()
    if payload is None:
        sys.stderr.write("gflow: idempotent replay; this key already ran, nothing was submitted.\n")
        sys.stderr.flush()
    sys.exit(record.exit_code if record.exit_code is not None else 0)


def _handle_existing(
    record: IdempotencyRecord, fingerprint: str, argv: tuple[str, ...]
) -> NoReturn:
    if record.request_sha256 != fingerprint:
        _fail_usage(
            "Idempotency Key Reused: this key belongs to a different request: an argument, "
            "the profile or a local file's content differs. Use a new key for a new "
            "generation.",
            argv,
        )
    if record.status == "running":
        _fail_usage(
            "Idempotency Key In Use: an earlier call with this key did not record an "
            "outcome (it may still be running, or its process stopped before recording "
            "one). Nothing was submitted again. Check your Flow project before retrying; "
            "use a new key if that attempt did not reach Flow.",
            argv,
        )
    _replay(record)


def _settle(key_id: str, status: str, exit_code: int, stdout: str, stderr: str) -> None:
    """Record, or discard, the claimed row after the command body ended."""
    try:
        settings = get_settings()
        with DataStore.open(settings.resolved_db_path()) as store:
            repo = CliIdempotencyRepository(store)
            if status == "discard":
                repo.discard(key_id)
            else:
                repo.finish(
                    key_id,
                    status=status,
                    exit_code=exit_code,
                    stdout=stdout,
                    stderr=stderr,
                )
    except Exception as exc:  # noqa: BLE001 - recording must never replace the command result
        sys.stderr.write(
            "gflow: could not record the idempotency outcome "
            f"({type(exc).__name__}); a repeat will not submit again.\n"
        )
        sys.stderr.flush()


def _claim(key_id: str, fingerprint: str, argv: tuple[str, ...]) -> tuple[bool, IdempotencyRecord]:
    try:
        settings = get_settings()
        with DataStore.open(settings.resolved_db_path()) as store:
            return CliIdempotencyRepository(store).claim(key_id, fingerprint)
    except DataStoreError as exc:
        _fail_gflow(exc, argv)


def _status_for_exit(exit_code: int) -> str:
    """Exit 2 is a usage/preflight refusal: nothing was submitted, so free the key."""
    if exit_code == 2:
        return "discard"
    return "completed" if exit_code in (0, _PARTIAL_RESULT_EXIT_CODE) else "failed"


def _run_and_record(key_id: str, call: Callable[[], Any]) -> Any:
    status = "running"
    exit_code = 0
    settle = True
    _NOTHING_SUBMITTED.set(False)
    out = _Tee(sys.stdout)
    err = _Tee(sys.stderr)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            call()
    except (SystemExit, click.exceptions.Exit) as exc:
        exit_code = _exit_code_of(exc)
        status = "discard" if _NOTHING_SUBMITTED.get() else _status_for_exit(exit_code)
        raise
    except (click.UsageError, NameRuleError):
        status = "discard"
        raise
    except click.Abort:
        # Click raises Abort from an interactive prompt; only a prompt that called
        # note_nothing_submitted() proves nothing was submitted. Any other Abort is an
        # unknown outcome and leaves the row running.
        if _NOTHING_SUBMITTED.get():
            status = "discard"
        else:
            settle = False
        raise
    except GFlowError as exc:
        # A typed refusal raised outside run_with_handlers: charged "no" proves nothing
        # was submitted; anything else is an unknown outcome.
        if exc.charged == "no":
            status = "discard"
        else:
            settle = False
        raise
    except BaseException:
        # Unknown outcome, including an interrupt: leave the row running so a repeat is
        # refused, never resubmitted.
        settle = False
        raise
    else:
        status = "completed"
        exit_code = 0
        return None
    finally:
        if settle:
            _settle(key_id, status, exit_code, out.value(), err.value())


def run_guarded(key: str, argv: tuple[str, ...], call: Callable[[], Any]) -> Any:
    """Run one generation callback under ``key``: claim, execute, record or replay."""
    if not key.strip() or len(key) > _MAX_KEY_LENGTH:
        _fail_usage("idempotency_key must be 1 to 255 characters and not only spaces.", argv)
    clean = _strip_global_options(list(argv))
    try:
        request, given = canonical_request_and_args(clean)
    except click.UsageError as exc:
        _fail_canonical(exc, argv)
    if given.get("dry_run"):
        # --dry-run submits nothing; leaving it out of the guard keeps the key usable.
        return call()
    profile = _effective_profile(given.get("profile"))
    fingerprint = _fingerprint(request, given, profile)
    key_id = key_id_of(key)
    inserted, record = _claim(key_id, fingerprint, argv)
    if not inserted:
        _handle_existing(record, fingerprint, argv)
    return _run_and_record(key_id, call)


def idempotent_generation(fn: Callable[_P, _R]) -> Callable[_P, _R]:
    """Decorate a CLI generation command callback with the ``--idempotency-key`` guard."""

    @functools.wraps(fn)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        key = active_key()
        if key is None:
            return fn(*args, **kwargs)
        return run_guarded(key, _ACTIVE_ARGV.get(), lambda: fn(*args, **kwargs))

    wrapper._gflow_idempotent_generation = True  # type: ignore[attr-defined]
    return wrapper


def _command_at(root: click.Group, path: str) -> click.Command | None:
    parent: click.Group = root
    command: click.Command | None = None
    for part in path.split():
        command = parent.commands.get(part)
        if command is None:
            return None
        if isinstance(command, click.Group):
            parent = command
    return command


def install_guards(root: click.Group) -> None:
    """Wrap every supported generation command callback with the key guard, once."""
    from gflow_cli import canonical  # noqa: PLC0415

    for path in sorted(canonical.SUPPORTED):
        command = _command_at(root, path)
        if command is None or command.callback is None:
            continue
        if getattr(command.callback, "_gflow_idempotent_generation", False):
            continue
        command.callback = idempotent_generation(command.callback)
