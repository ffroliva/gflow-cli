"""structlog bootstrap + emit_*_event tests (T5)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tomllib
import warnings
from io import StringIO
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import structlog
from packaging.requirements import Requirement

from gflow_cli.config import LogFormat, LogLevel, Settings
from gflow_cli.errors import AuthExpiredError, ContentPolicyError, WireFormatError
from gflow_cli.observability import (
    _DroppableStderr,
    configure_logging,
    emit_error_event,
    emit_unhandled_event,
    is_terminal,
    tolerate_a_dead_stderr,
)

_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _reset_structlog():
    """Reset structlog state between tests to avoid bleed-over from
    `cache_logger_on_first_use=True` in `configure_logging`."""
    structlog.reset_defaults()
    structlog.contextvars.clear_contextvars()
    yield
    structlog.reset_defaults()
    structlog.contextvars.clear_contextvars()


def test_auto_detects_tty_renders_text(monkeypatch):
    """When stderr.isatty() == True, AUTO selects text format (logs go to stderr)."""
    fake_tty = StringIO()
    fake_tty.isatty = lambda: True  # type: ignore[method-assign]
    monkeypatch.setattr("sys.stderr", fake_tty)
    configure_logging(LogFormat.AUTO, LogLevel.INFO)
    log = structlog.get_logger("test")
    log.info("hello", extra="value")
    output = fake_tty.getvalue()
    # Text format renders 'hello' but is NOT valid JSON.
    assert "hello" in output
    with pytest.raises(json.JSONDecodeError):
        json.loads(output.strip().splitlines()[0])


def test_auto_detects_pipe_renders_json(monkeypatch):
    fake_pipe = StringIO()
    fake_pipe.isatty = lambda: False  # type: ignore[method-assign]
    monkeypatch.setattr("sys.stderr", fake_pipe)
    configure_logging(LogFormat.AUTO, LogLevel.INFO)
    log = structlog.get_logger("test")
    log.info("hello", extra="value")
    output = fake_pipe.getvalue().strip().splitlines()[0]
    parsed = json.loads(output)
    assert parsed["event"] == "hello"
    assert parsed["extra"] == "value"


def test_show_locals_is_false_in_exception_renderer():
    """show_locals=False — secrets in local frames must NOT leak into output."""
    fake_pipe = StringIO()
    fake_pipe.isatty = lambda: False  # type: ignore[method-assign]
    with patch("sys.stderr", fake_pipe):
        configure_logging(LogFormat.JSON)
        log = structlog.get_logger("test")
        try:
            secret_token = "DO_NOT_LEAK_xyz123"  # noqa: F841
            raise ValueError("boom")
        except ValueError:
            log.exception("oops")
        output = fake_pipe.getvalue()
    assert "DO_NOT_LEAK_xyz123" not in output


def test_text_renderer_formats_exceptions_without_leaking_locals(monkeypatch):
    fake_stderr = StringIO()
    monkeypatch.setattr("sys.stderr", fake_stderr)
    configure_logging(LogFormat.TEXT, LogLevel.INFO)
    log = structlog.get_logger("test")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            _secret_token = "DO_NOT_LEAK_text_xyz123"
            raise ValueError("boom")
        except ValueError:
            log.exception("oops")
    output = fake_stderr.getvalue()
    assert "oops" in output
    assert "ValueError: boom" in output
    assert "DO_NOT_LEAK_text_xyz123" not in output
    # structlog 24.x/25.x warn when a pre-rendered string reaches ConsoleRenderer.
    assert not [w for w in caught if "format_exc_info" in str(w.message)]


def test_logs_go_to_stderr_not_stdout(monkeypatch):
    """Logs must land on stderr, leaving stdout clean for command output.

    Regression guard: structlog's default PrintLoggerFactory writes to stdout,
    which interleaves log lines with a `--json` payload and breaks a
    consumer's `json.loads(stdout)`. Logs belong on stderr.
    """
    fake_out = StringIO()
    fake_out.isatty = lambda: False  # type: ignore[method-assign]
    fake_err = StringIO()
    fake_err.isatty = lambda: False  # type: ignore[method-assign]
    monkeypatch.setattr("sys.stdout", fake_out)
    monkeypatch.setattr("sys.stderr", fake_err)
    configure_logging(LogFormat.JSON, LogLevel.INFO)
    structlog.get_logger("test").info("diagnostic-event")
    assert fake_out.getvalue() == ""  # stdout untouched
    assert "diagnostic-event" in fake_err.getvalue()  # log on stderr


def _stderr(monkeypatch: pytest.MonkeyPatch) -> StringIO:
    err = StringIO()
    err.isatty = lambda: False  # type: ignore[method-assign]
    monkeypatch.setattr("sys.stderr", err)
    return err


def test_default_level_keeps_info_off_the_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1041: a command prints its result, not ~10 info lines; warnings still show."""
    err = _stderr(monkeypatch)
    configure_logging(LogFormat.JSON, Settings().log_level)
    log = structlog.get_logger("test")
    log.info("chatter")
    log.warning("worth-seeing")
    assert "chatter" not in err.getvalue()
    assert "worth-seeing" in err.getvalue()


def test_log_level_setting_is_honoured(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1041: GFLOW_CLI_LOG_LEVEL was documented but configure_logging ignored it."""
    monkeypatch.setenv("GFLOW_CLI_LOG_LEVEL", "INFO")
    err = _stderr(monkeypatch)
    configure_logging(LogFormat.JSON, Settings().log_level)
    structlog.get_logger("test").info("chatter")
    assert "chatter" in err.getvalue()


def test_cli_passes_the_log_level_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    from click.testing import CliRunner

    from gflow_cli import cli

    seen: list[tuple[object, ...]] = []
    monkeypatch.setattr(cli, "configure_logging", lambda *a: seen.append(a))
    monkeypatch.setenv("GFLOW_CLI_LOG_LEVEL", "ERROR")
    result = CliRunner().invoke(cli.main, ["docs"])
    assert result.exit_code == 0, result.output
    assert seen and seen[0][1] == LogLevel.ERROR


_TOKEN = "ya29." + "a0AfB_0123456789abcdef"  # built from parts: no scanner reads a literal token


class _Opaque:
    def __repr__(self) -> str:
        return f"<Opaque {_TOKEN}>"


@pytest.mark.parametrize("log_format", [LogFormat.JSON, LogFormat.TEXT])
@pytest.mark.parametrize(
    "fields",
    [
        {"detail": f"refused {_TOKEN}"},
        {"problem": {"errors": [{"detail": (f"Bearer {_TOKEN}",)}]}},
        {"headers": {"Authorization": "short"}, "password": "short"},
        {"token": "short", "secret": "short"},
        {"nested": [{"recaptchaToken": "short", "TOKEN": "short", "Secret": "short"}]},
        {"jar": [{"name": "SAPISID", "value": "short"}]},
        {"payload": _Opaque()},
        {"body": f"cookie: SAPISID={_TOKEN}".encode()},
    ],
)
def test_no_field_of_a_log_event_carries_a_credential(
    monkeypatch: pytest.MonkeyPatch, log_format: LogFormat, fields: dict[str, Any]
) -> None:
    """The last step before the renderer: a call site that forgot to scrub does not leak."""
    err = _stderr(monkeypatch)
    configure_logging(log_format, LogLevel.INFO)
    structlog.get_logger("test").warning(f"event {_TOKEN}", safe="kept", count=3, **fields)
    out = err.getvalue()
    assert _TOKEN not in out and "short" not in out, out
    assert "<redacted" in out and "kept" in out


@pytest.mark.parametrize("log_format", [LogFormat.JSON, LogFormat.TEXT])
def test_an_exception_in_a_log_is_scrubbed(
    monkeypatch: pytest.MonkeyPatch, log_format: LogFormat
) -> None:
    err = _stderr(monkeypatch)
    configure_logging(log_format, LogLevel.INFO)
    try:
        try:
            raise ValueError(f"inner {_TOKEN}")
        except ValueError as exc:
            raise RuntimeError(f"outer {_TOKEN}") from exc
    except RuntimeError:
        structlog.get_logger("test").exception("failed")
    out = err.getvalue()
    assert _TOKEN not in out
    assert "RuntimeError" in out and "ValueError" in out and "inner" in out


def test_ordinary_log_fields_are_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    err = _stderr(monkeypatch)
    configure_logging(LogFormat.JSON, LogLevel.INFO)
    fields = {
        "task_id": "3a56bb5e-92a2-44f4-9992-3c6a9bf0cd14",
        "count": 2,
        "ratio": 0.5,
        "done": True,
        "none": None,
        "path": "/home/me/out/clip.mp4",
        "ids": ["a", "b"],
    }
    structlog.get_logger("test").warning("event", **fields)
    line = json.loads(err.getvalue())
    assert {key: line[key] for key in fields} == fields


def _install_log_capture() -> structlog.testing.LogCapture:
    """Install a fresh ``LogCapture`` processor (also merges contextvars).

    structlog 25.x's ``LogCapture()`` takes no constructor args and exposes
    captured events via ``.entries``. The plan's verbatim code (``LogCapture(list)``)
    targets a pre-25 API; we wrap the modern call to keep the tests stable.
    """
    cap = structlog.testing.LogCapture()
    # merge_contextvars must run BEFORE LogCapture so contextvar-bound fields
    # (correlation_id, cli_version) land in the captured event dict.
    structlog.configure(
        processors=[structlog.contextvars.merge_contextvars, cap],
    )
    return cap


def test_emit_error_event_shape():
    cap = _install_log_capture()
    log = structlog.get_logger("test")
    structlog.contextvars.bind_contextvars(correlation_id="abc-123")
    exc = AuthExpiredError(
        detail="401",
        status=401,
        route="createProject",
        instance="gflow:error:abc-123",
    )
    emit_error_event(log, exc, cli_command="image t2i")
    assert cap.entries
    e = cap.entries[0]
    assert e["event"] == "error_raised"
    assert e["error_class"] == "AuthExpiredError"
    assert e["problem"]["type"] == "https://gflow-cli.dev/errors/auth-expired"
    assert e["cli_command"] == "image t2i"


def test_emit_error_event_content_policy_adds_upstream_status():
    cap = _install_log_capture()
    log = structlog.get_logger("test")
    exc = ContentPolicyError(detail="empty media[]")
    emit_error_event(log, exc, cli_command="image t2i")
    e = cap.entries[0]
    # ContentPolicyError omits `status` from Problem Details (RFC 9457 forbids
    # 2xx on the status field). The literal upstream status (200) surfaces as
    # an event extension.
    assert e.get("upstream_status") == 200
    assert "status" not in e["problem"]


def test_emit_error_event_wire_format_includes_discovery():
    cap = _install_log_capture()
    log = structlog.get_logger("test")
    exc = WireFormatError(
        detail="unknown shape",
        discovery={
            "route_name": "batchGenerateImages",
            "http_status": 200,
            "content_type": "application/json",
            "top_level_keys": ["error"],
            "body_prefix_redacted": "{...}",
        },
    )
    emit_error_event(log, exc, cli_command="image t2i")
    e = cap.entries[0]
    assert e["discovery"]["top_level_keys"] == ["error"]


def test_emit_unhandled_event_hashes_message_and_stack():
    cap = _install_log_capture()
    log = structlog.get_logger("test")
    try:
        raise ValueError("secret-value")
    except ValueError as e:
        emit_unhandled_event(log, e, cli_command="image t2i")
    ev = cap.entries[0]
    assert ev["event"] == "error_unhandled"
    assert ev["exception_class"] == "ValueError"
    assert ev["message_hash"] == hashlib.sha256(b"secret-value").hexdigest()
    assert len(ev["stack_hash"]) == 64
    # Privacy: raw message text MUST NOT appear in the event payload.
    assert "secret-value" not in json.dumps(ev)


def test_correlation_id_bound_at_boundary_appears_in_events():
    cap = _install_log_capture()
    structlog.contextvars.bind_contextvars(correlation_id="zzz-111", cli_version="0.4.0a1")
    log = structlog.get_logger("test")
    log.info("any_event")
    assert cap.entries[0]["correlation_id"] == "zzz-111"
    assert cap.entries[0]["cli_version"] == "0.4.0a1"


def test_colorama_is_a_declared_windows_runtime_dependency() -> None:
    """`ConsoleRenderer(colors=True)` makes colorama mandatory on Windows (#846).

    `configure_logging` builds `structlog.dev.ConsoleRenderer(colors=True)` for
    every TEXT render, and structlog's Windows `_init_terminal` raises
    `SystemError` outright when colorama is absent. Because that call lives in
    the Click *group* callback it runs before any subcommand body, so a clean
    Windows install with no colorama aborts every interactive command — the
    install looks broken rather than incomplete, and the error names structlog,
    never gflow.

    Nothing in the runtime closure supplies it: structlog treats colorama as an
    optional extra and rich implements its own Windows console handling. The
    only edge to colorama in `uv.lock` comes from **pytest**, a dev dependency,
    which is exactly why this survived every developer machine and shipped to
    users in 0.76.0.
    """
    data = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps: list[str] = data["project"]["dependencies"]
    colorama = next((Requirement(raw) for raw in deps if Requirement(raw).name == "colorama"), None)
    assert colorama is not None, (
        "colorama is not declared in [project.dependencies]; a clean Windows "
        "install then dies with SystemError before any subcommand runs (#846)"
    )
    assert colorama.marker is not None and colorama.marker.evaluate({"sys_platform": "win32"}), (
        f"colorama's marker {str(colorama.marker)!r} excludes win32, which is "
        "the only platform that needs it"
    )


def test_a_failed_stderr_write_points_the_descriptor_at_the_null_device() -> None:
    # A pipe of the test's own: the worker's stderr is never touched.
    read_end, write_end = os.pipe()
    os.close(read_end)
    with _DroppableStderr(write_end, "w") as raw:
        assert raw.write(b"lost") == 4
        # The descriptor itself, so child processes and the original stream are covered.
        assert os.write(write_end, b"also lost") == 9
        # Windows calls the null device a terminal; the telemetry notice would count as shown.
        assert not raw.isatty()


def test_the_null_device_is_not_a_terminal() -> None:
    """Windows reports ``NUL`` as one, so a notice sent there would count as shown."""
    with open(os.devnull, "w", encoding="utf-8") as null:
        assert not is_terminal(null)


def test_the_process_stderr_keeps_receiving_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log = tmp_path / "stderr.log"
    with log.open("w", encoding="utf-8") as real:
        monkeypatch.setattr(sys, "__stderr__", real)
        monkeypatch.setattr(sys, "stderr", real)
        tolerate_a_dead_stderr()
        assert sys.stderr is not real
        print("kept", file=sys.stderr)
        assert log.read_text(encoding="utf-8") == "kept\n"


@pytest.mark.parametrize("console", [True, False], ids=["console", "callers-stream"])
def test_a_console_or_a_callers_stream_is_left_alone(
    monkeypatch: pytest.MonkeyPatch, console: bool
) -> None:
    stream = StringIO()
    if console:
        stream.isatty = lambda: True  # type: ignore[method-assign]
        monkeypatch.setattr(sys, "__stderr__", stream)
    monkeypatch.setattr(sys, "stderr", stream)
    tolerate_a_dead_stderr()
    assert sys.stderr is stream
