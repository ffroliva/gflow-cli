"""structlog bootstrap + structured error event emitters.

Public API:
    * :func:`configure_logging` — bootstrap structlog. TTY auto-detection
      decides between text (human) and JSON (machine-parseable) renderers
      when ``LogFormat.AUTO`` is selected. Exceptions render without
      frame-local variables (which can contain auth tokens, signed URLs, ...):
      ``show_locals=False`` on the JSON path, ``plain_traceback`` on the text path.
    * :func:`emit_error_event` — structured ``error_raised`` event for any
      caught :class:`gflow_cli.errors.GFlowError`. Stable fields:
      ``error_class``, ``problem`` (RFC 9457 Problem Details), ``cli_command``.
      ``correlation_id`` and ``cli_version`` flow via ``contextvars`` (bound at
      the process boundary in :mod:`gflow_cli.cli`).
    * :func:`emit_unhandled_event` — privacy-safe ``error_unhandled`` event
      for any non-GFlowError. Hashes the message and stack with SHA-256 so
      log aggregators can group recurring errors without storing the raw
      payload (which could include PII or tokens).

This module is part of the Phase 4 modular monolith — keep it a single
top-level file under ``src/gflow_cli/`` per spec C8. Public exports are
imported directly from :mod:`gflow_cli.observability` (no submodules).
"""

from __future__ import annotations

import hashlib
import io
import os
import sys
import traceback
from typing import TYPE_CHECKING, Any, TextIO

import structlog

from gflow_cli.config import LogFormat, LogLevel
from gflow_cli.data.redaction import scrub_secrets, scrub_value
from gflow_cli.errors import ContentPolicyError, GFlowError, WireFormatError

if TYPE_CHECKING:
    from _typeshed import ReadableBuffer
    from structlog.types import FilteringBoundLogger

# Numeric stdlib-logging level constants, mirrored here so observability.py and
# cli.py do NOT need to `import logging` solely for one constant each. Source
# of truth: Python's logging module (logging.DEBUG == 10, logging.INFO == 20).
# Single point of definition prevents the half-and-half state the council
# flagged (cli.py inlined 10, observability.py imported logging.INFO).
DEBUG_LEVEL: int = 10
_LEVELS: dict[LogLevel, int] = {
    LogLevel.DEBUG: DEBUG_LEVEL,
    LogLevel.INFO: 20,
    LogLevel.WARNING: 30,
    LogLevel.ERROR: 40,
}

__all__ = [
    "DEBUG_LEVEL",
    "configure_logging",
    "emit_error_event",
    "emit_unhandled_event",
    "is_terminal",
    "resolves_to_json",
    "tolerate_a_dead_stderr",
]


def is_terminal(stream: TextIO | None) -> bool:
    """A closed stream, or the Windows ``NUL`` device (``isatty()`` is True for it), is not one."""
    if stream is None:
        return False
    try:
        if not stream.isatty():
            return False
        if sys.platform != "win32":
            return True
        import ctypes
        import msvcrt

        handle = msvcrt.get_osfhandle(stream.fileno())  # pyright: ignore[reportAttributeAccessIssue]
        mode = ctypes.c_uint32()
        return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))  # pyright: ignore[reportAttributeAccessIssue]
    except (OSError, ValueError):
        return False


class _DroppableStderr(io.FileIO):
    """The stderr descriptor of a process whose host may stop reading it."""

    def isatty(self) -> bool:
        # Never wraps a terminal, but Windows reports the null device below as one.
        return False

    def write(self, data: ReadableBuffer, /) -> int:
        try:
            return super().write(data)
        except OSError:
            # Repoint the descriptor, not only this object: child processes and holders of
            # the original stream write to it too.
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, self.fileno())
            os.close(devnull)
            return super().write(data)


def tolerate_a_dead_stderr() -> None:
    """Discard stderr output from the first write that fails; until then change nothing.

    Call it before :func:`configure_logging`, which keeps the stream it finds.
    """
    stream = sys.stderr
    # Only the process's own pipe or file: a console cannot lose its reader, and a stream
    # that a caller put in place stays.
    if stream is None or stream is not sys.__stderr__ or stream.isatty():
        return
    sys.stderr = io.TextIOWrapper(
        io.BufferedWriter(_DroppableStderr(stream.fileno(), "w", closefd=False)),
        encoding=stream.encoding,
        errors=stream.errors,
        line_buffering=True,
    )


def resolves_to_json(fmt: LogFormat) -> bool:
    """True when *fmt* resolves to the JSON renderer.

    ``LogFormat.AUTO`` renders TEXT only on a stderr TTY (logs go to stderr).
    Single point of truth for the AUTO resolution — shared by
    :func:`configure_logging` and ``cli_data._logs_narrate_progress``.
    """
    if fmt == LogFormat.AUTO:
        return not bool(getattr(sys.stderr, "isatty", lambda: False)())
    return fmt == LogFormat.JSON


# Left for the renderer: ``ConsoleRenderer`` formats it through ``_scrubbed_traceback``.
_EXC_INFO = "exc_info"


def _scrub_event(_logger: Any, _method: str, event_dict: Any) -> Any:
    """Remove credentials from a finished event, whichever call site put them there."""
    exc_info = event_dict.pop(_EXC_INFO, None)
    scrubbed = scrub_value(event_dict)
    if exc_info is not None:
        scrubbed[_EXC_INFO] = exc_info
    return scrubbed


def _scrubbed_traceback(sio: TextIO, exc_info: Any) -> None:
    text = io.StringIO()
    structlog.dev.plain_traceback(text, exc_info)
    sio.write(scrub_secrets(text.getvalue()))


def configure_logging(
    log_format: LogFormat = LogFormat.AUTO, log_level: LogLevel = LogLevel.WARNING
) -> None:
    """Bootstrap structlog.

    Logs are written to **stderr** (stdout is reserved for command output such
    as ``--json`` payloads, so a consumer can ``json.loads(stdout)`` cleanly).
    Renders text on a TTY, JSON when stderr is piped (``LogFormat.AUTO``).
    Keeps frame locals out of exception output because they can contain auth
    tokens or signed URLs.

    JSON logs use an explicit
    :class:`structlog.processors.ExceptionRenderer` +
    :class:`structlog.tracebacks.ExceptionDictTransformer` pair to keep frame
    locals out of serialized exceptions. TEXT logs let ``ConsoleRenderer``
    format the exception with ``plain_traceback``: its default formatter is
    Rich's, which prints frame locals.

    The last step before either renderer removes credentials from the event
    (:func:`~gflow_cli.data.redaction.scrub_value`). It is a backstop for a call
    site that forgot to, not a reason to log one: a secret in a format no rule
    knows still passes.
    """
    log_format = LogFormat.JSON if resolves_to_json(log_format) else LogFormat.TEXT

    processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
    ]
    if log_format == LogFormat.TEXT:
        processors += [
            _scrub_event,
            structlog.dev.ConsoleRenderer(colors=True, exception_formatter=_scrubbed_traceback),
        ]
    else:
        processors += [
            structlog.processors.ExceptionRenderer(
                structlog.tracebacks.ExceptionDictTransformer(show_locals=False),
            ),
            _scrub_event,
            structlog.processors.JSONRenderer(),
        ]
    structlog.configure(
        processors=processors,
        # WARNING by default: a command prints its result, not its progress (#1041).
        wrapper_class=structlog.make_filtering_bound_logger(_LEVELS[log_level]),
        # Route to stderr: the default PrintLoggerFactory writes to stdout,
        # which corrupts `--json` output (logs interleave with the payload).
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=False,
    )


def emit_error_event(
    logger: FilteringBoundLogger,
    exc: GFlowError,
    *,
    cli_command: str,
) -> None:
    """Emit ``error_raised`` for a caught :class:`GFlowError`.

    Stable fields:

    * ``error_class`` — concrete subclass name (``AuthExpiredError``, ...)
    * ``problem`` — RFC 9457 Problem Details dict (see
      :meth:`GFlowError.to_problem_details`)
    * ``cli_command`` — the subcommand path (``"image t2i"``, ``"video i2v"``)

    ``correlation_id`` and ``cli_version`` flow from ``contextvars`` bound
    at the process boundary in :mod:`gflow_cli.cli`.

    Per-class extensions:

    * :class:`ContentPolicyError` → ``upstream_status``. Flow returns
      HTTP 200 with empty ``media[]`` for content rejections, or HTTP 400
      with a content-safety reason (``PUBLIC_ERROR_UNSAFE_GENERATION``,
      ``PUBLIC_ERROR_IMAGE_OUTPUT_IP_FILTER`` et al.). RFC 9457 forbids a 2xx ``status`` on a
      Problem Details payload, so we surface the literal upstream status only as an event extension.
    * :class:`WireFormatError` → ``discovery`` payload (``route_name``,
      ``http_status``, ``content_type``, ``top_level_keys``, ...). Lets
      ``grep error_class=WireFormatError`` reveal what was unexpected.
    """
    payload: dict[str, Any] = {
        "error_class": type(exc).__name__,
        "problem": exc.to_problem_details(),
        "cli_command": cli_command,
    }
    if isinstance(exc, ContentPolicyError):
        payload["upstream_status"] = exc.status if exc.status is not None else 200
    if isinstance(exc, WireFormatError):
        payload["discovery"] = exc.discovery
    logger.error("error_raised", **payload)


def emit_unhandled_event(
    logger: FilteringBoundLogger,
    exc: BaseException,
    *,
    cli_command: str,
) -> None:
    """Emit ``error_unhandled`` for non-:class:`GFlowError`. Privacy-safe.

    NEVER includes the raw exception message or formatted traceback — only
    hashes and class/function names. Aggregators can group recurring errors
    without storing PII or tokens that may have ended up in ``str(exc)`` or a
    frame local.
    """
    tb_bytes = "".join(traceback.format_tb(exc.__traceback__)).encode("utf-8", errors="replace")
    from gflow_cli.telemetry import crash_key, record_crash

    fingerprint: str | None = None
    try:
        fingerprint = crash_key(exc)
    except Exception:
        pass
    if fingerprint is not None:
        try:
            record_crash("cli", exc, fingerprint=fingerprint)
        except Exception:
            pass
    payload: dict[str, object] = {
        "exception_class": type(exc).__name__,
        "message_hash": exception_message_hash(exc),
        "stack_hash": hashlib.sha256(tb_bytes).hexdigest(),
        "cli_command": cli_command,
    }
    if fingerprint is not None:
        payload["fingerprint"] = fingerprint
    logger.error("error_unhandled", **payload)


def exception_message_hash(exc: BaseException) -> str:
    """SHA-256 hex digest of ``str(exc)`` — the privacy-safe stand-in for a
    message that may carry PII or tokens. Shared by ``emit_unhandled_event``
    and the data layer's FAILED-operation recorder (#341) so log events and
    catalog rows hash identically and can be correlated.
    """
    return hashlib.sha256(str(exc).encode("utf-8", errors="replace")).hexdigest()
