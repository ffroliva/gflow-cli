"""End-to-end CLI error handling: typed errors -> exit codes + remediation prints + telemetry."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import structlog
from click.testing import CliRunner

from gflow_cli.cli import main
from gflow_cli.errors import (
    AuthBrowserRejectedError,
    AuthExpiredError,
    AuthLoginTimeoutError,
    ContentPolicyError,
    GFlowError,
    NetworkError,
    RateLimitError,
    SecurityError,
    WireFormatError,
)

_ANSI_SGR = re.compile(r"\x1b\[[0-9;]*m")


def _plain(output: str) -> str:
    """Strip ANSI and collapse Rich's line wrapping so substring asserts hold.

    Same helper as ``tests/cli/test_cli_video_chain.py`` — a ``FORCE_COLOR``
    environment leaks SGR codes into otherwise plain text (memory
    ``force-color-breaks-cli-tests``), and Rich soft-wraps at the console width.
    """
    return " ".join(_ANSI_SGR.sub("", output).split())


@pytest.fixture(autouse=True)
def _isolate_structlog(monkeypatch: pytest.MonkeyPatch):
    """structlog.configure() is global state. T4a tests repeatedly install
    LogCapture processors -- without this fixture, captured events from prior
    tests would leak into the current test's log_capture list and
    bind_contextvars values would persist. Reset both before AND after each
    test so order doesn't matter.

    Also patches the ``configure_logging`` calls that ``gflow_cli.cli.main``
    invokes at the process boundary (T5) to a no-op so the test's own
    ``LogCapture`` (installed BEFORE ``runner.invoke``) survives the CLI
    bootstrap. Without this, ``configure_logging`` overwrites the test's
    processor chain with the production stack and captured events vanish.
    """
    structlog.reset_defaults()
    structlog.contextvars.clear_contextvars()
    monkeypatch.setattr("gflow_cli.cli.configure_logging", lambda *a, **kw: None)
    yield
    structlog.reset_defaults()
    structlog.contextvars.clear_contextvars()


def _patch_profile_resolution(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, module: str) -> None:
    """Patch `_resolve_profile` and `_make_provider_dir` on the given CLI module so
    commands reach the `run_with_handlers` wrapper instead of bailing out with
    exit 2 during profile resolution. ``tmp_path`` is the real per-test temp dir
    so any code that touches the provider dir (e.g. mkdir checks) works on Windows."""
    monkeypatch.setattr(f"{module}._resolve_profile", lambda profile: "test")
    monkeypatch.setattr(f"{module}._make_provider_dir", lambda name: tmp_path)


@pytest.mark.parametrize(
    "exc, expected_exit_code, expected_in_output",
    [
        (
            AuthExpiredError(detail="401", status=401, route="createProject"),
            3,
            "Run `gflow auth login",
        ),
        (
            RateLimitError(detail="429", status=429, retry_after=42),
            4,
            "quota reset",
        ),
        (ContentPolicyError(detail="empty media[]"), 5, "content policy"),
        (NetworkError(detail="503 after retries", status=503), 6, "Check connectivity"),
        (WireFormatError(detail="unknown shape"), 7, "Check request payload"),
    ],
)
def test_cli_error_to_exit_code_and_remediation(
    exc: GFlowError,
    expected_exit_code: int,
    expected_in_output: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Each typed GFlowError surfaces with the right exit code + remediation hint."""
    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_image")
    monkeypatch.setattr("gflow_cli.cli_image._run_t2i", _make_raiser(exc))

    runner = CliRunner()
    result = runner.invoke(main, ["image", "t2i", "test prompt"])
    assert result.exit_code == expected_exit_code, result.output
    assert expected_in_output.lower() in result.output.lower()
    assert "Docs: gflow docs " in result.output


# ---- wiring smoke: all 6 wrapped _run_* helpers ----


def _make_image_file(parent: Path, name: str = "in.png") -> Path:
    """Create a real PNG-magic-byte file so Click's existence/path checks pass."""
    p = parent / name
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    return p


def test_image_upload_wires_run_with_handlers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_image_upload")
    img = _make_image_file(tmp_path)
    monkeypatch.setattr(
        "gflow_cli.cli_image_upload._run_upload",
        _make_raiser(AuthExpiredError(detail="401", status=401, route="upload")),
    )
    runner = CliRunner()
    result = runner.invoke(main, ["image", "upload", str(img)])
    assert result.exit_code == 3, result.output


def test_image_i2i_wires_run_with_handlers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_image")
    ref = _make_image_file(tmp_path, "ref.png")
    monkeypatch.setattr(
        "gflow_cli.cli_image._run_i2i",
        _make_raiser(AuthExpiredError(detail="401", status=401, route="batchGenerateImages")),
    )
    runner = CliRunner()
    result = runner.invoke(main, ["image", "i2i", "make it stormy", "--ref", str(ref)])
    assert result.exit_code == 3, result.output


def test_video_t2v_wires_run_with_handlers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_video")
    monkeypatch.setattr(
        "gflow_cli.cli_video._run_t2v",
        _make_raiser(AuthExpiredError(detail="401", status=401, route="generateVideo")),
    )
    runner = CliRunner()
    result = runner.invoke(main, ["video", "t2v", "a kite over a beach"])
    assert result.exit_code == 3, result.output


def test_video_i2v_wires_run_with_handlers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_video")
    img = _make_image_file(tmp_path, "first_frame.png")
    monkeypatch.setattr(
        "gflow_cli.cli_video._run_i2v",
        _make_raiser(AuthExpiredError(detail="401", status=401, route="generateVideo")),
    )
    runner = CliRunner()
    result = runner.invoke(main, ["video", "i2v", str(img), "make it move"])
    assert result.exit_code == 3, result.output


@pytest.mark.parametrize("flag", ["--initial-frame", "--end-frame"])
@pytest.mark.parametrize("kind", ["empty", "folder"])
def test_video_i2v_frame_that_is_not_a_file_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, flag: str, kind: str
) -> None:
    """A frame that resolves to a folder exits 2 before the run starts, like a missing file."""
    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_video")
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "frames"
    folder.mkdir()
    img = _make_image_file(tmp_path, "first_frame.png")
    frame = "" if kind == "empty" else str(folder)
    ran: list[object] = []

    async def _record(*args: Any, **kwargs: Any) -> None:
        ran.append(args)

    monkeypatch.setattr("gflow_cli.cli_video._run_i2v", _record)
    args = ["video", "i2v", "make it move", flag, frame]
    if flag == "--end-frame":
        args += ["--initial-frame", str(img)]
    result = CliRunner().invoke(main, args)

    assert result.exit_code == 2, result.output
    assert "is not a file" in result.output
    assert ran == []


def test_video_i2v_empty_initial_frame_does_not_fall_back_to_the_image(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An explicit empty --initial-frame is refused, not replaced by the positional IMAGE."""
    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_video")
    monkeypatch.chdir(tmp_path)
    img = _make_image_file(tmp_path, "first_frame.png")
    ran: list[object] = []

    async def _record(*args: Any, **kwargs: Any) -> None:
        ran.append(args)

    monkeypatch.setattr("gflow_cli.cli_video._run_i2v", _record)
    result = CliRunner().invoke(
        main, ["video", "i2v", str(img), "make it move", "--initial-frame", ""]
    )

    assert result.exit_code == 2, result.output
    assert "is not a file" in result.output
    assert ran == []


@pytest.mark.parametrize("flag", ["--initial-frame", "--end-frame"])
def test_video_i2v_unresolvable_frame_path_is_a_usage_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, flag: str
) -> None:
    """A path resolve() rejects outright (here a NUL byte) exits 2, not a traceback."""
    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_video")
    img = _make_image_file(tmp_path, "first_frame.png")
    args = ["video", "i2v", "make it move", flag, "bad\x00path.png"]
    if flag == "--end-frame":
        args += ["--initial-frame", str(img)]
    result = CliRunner().invoke(main, args)

    assert result.exit_code == 2, result.output
    assert "does not exist" in result.output


def test_video_r2v_wires_run_with_handlers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_video")
    ref = _make_image_file(tmp_path, "ref.png")
    monkeypatch.setattr(
        "gflow_cli.cli_video._run_r2v",
        _make_raiser(AuthExpiredError(detail="401", status=401, route="generateVideo")),
    )
    runner = CliRunner()
    result = runner.invoke(main, ["video", "r2v", "knight walks forward", "--ref", str(ref)])
    assert result.exit_code == 3, result.output


# ---- SIGINT / KeyboardInterrupt path ----


def test_cli_keyboard_interrupt_exits_130(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """`run_with_handlers` translates KeyboardInterrupt -> exit 130 (standard SIGINT code).
    Without this the user's Ctrl-C would surface as exit 1 (catch-all) and the telemetry
    layer would emit a noisy error_unhandled event for what is normal control flow."""
    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_image")

    async def _interrupt(*args: Any, **kwargs: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("gflow_cli.cli_image._run_t2i", _interrupt)

    runner = CliRunner()
    result = runner.invoke(main, ["image", "t2i", "test prompt"])
    assert result.exit_code == 130, result.output


# ---- telemetry events ----


def test_cli_unhandled_exception_exits_1_and_emits_unhandled_event(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """Non-GFlowError exception -> exit code 1 + error_unhandled event fires."""
    log_capture = install_log_capture.entries

    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_image")
    monkeypatch.setattr(
        "gflow_cli.cli_image._run_t2i",
        _make_raiser(ValueError("bad input")),
    )

    runner = CliRunner()
    result = runner.invoke(main, ["image", "t2i", "test prompt"])
    assert result.exit_code == 1
    events = [e for e in log_capture if e.get("event") == "error_unhandled"]
    assert events, "error_unhandled event MUST fire"
    e = events[0]
    assert e["exception_class"] == "ValueError"
    assert "message_hash" in e and len(e["message_hash"]) == 64  # SHA-256 hex
    assert "stack_hash" in e and len(e["stack_hash"]) == 64
    # Privacy: full message MUST NOT appear in event payload
    assert "bad input" not in str(e)


def test_cli_unhandled_exception_debug_traceback_prints_real_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """GFLOW_CLI_DEBUG_TRACEBACK=1 -> console shows the real message + traceback,
    with a yellow leak-risk warning, instead of the generic 'Unexpected error.'"""
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_DEBUG_TRACEBACK", "1")
    reset_settings()

    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_image")
    monkeypatch.setattr(
        "gflow_cli.cli_image._run_t2i",
        _make_raiser(ValueError("bad input")),
    )

    runner = CliRunner()
    result = runner.invoke(main, ["image", "t2i", "test prompt"])
    assert result.exit_code == 1
    assert "bad input" in result.output
    assert "ValueError" in result.output
    assert "GFLOW_CLI_DEBUG_TRACEBACK" in result.output  # the leak-risk warning
    assert "Unexpected error." not in result.output


def test_cli_unhandled_exception_debug_traceback_disables_markup_parsing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """A raw exception message containing Rich-markup-like brackets (e.g. a
    Playwright locator string) must NOT crash the catch-all handler with
    rich.errors.MarkupError, and must be printed verbatim -- not stripped or
    mangled by Rich's markup parser. Regression test for the ``markup=False``
    fix on the raw-traceback print in `_handle_unhandled_error`."""
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_DEBUG_TRACEBACK", "1")
    reset_settings()

    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_image")
    bracketed = 'selector not found: [data-testid="foo"]'
    monkeypatch.setattr(
        "gflow_cli.cli_image._run_t2i",
        _make_raiser(ValueError(bracketed)),
    )

    runner = CliRunner()
    result = runner.invoke(main, ["image", "t2i", "test prompt"])
    assert result.exit_code == 1, result.output
    assert bracketed in result.output


def test_cli_unhandled_exception_default_hides_real_error_from_console(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """Default (GFLOW_CLI_DEBUG_TRACEBACK unset) -> console never shows the raw
    message, and the hint now points at the real env var, not the misleading
    --verbose claim.

    Explicitly clears GFLOW_CLI_DEBUG_TRACEBACK: the autouse _isolate_settings
    fixture (tests/conftest.py) only pins GFLOW_CLI_HOME/GFLOW_CLI_DB_PATH, so
    a developer's shell or .env.local exporting this var would otherwise leak
    into "default" behavior and make this test flaky outside CI.
    """
    from gflow_cli.config import reset_settings

    monkeypatch.delenv("GFLOW_CLI_DEBUG_TRACEBACK", raising=False)
    reset_settings()
    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_image")
    monkeypatch.setattr(
        "gflow_cli.cli_image._run_t2i",
        _make_raiser(ValueError("bad input")),
    )

    runner = CliRunner()
    result = runner.invoke(main, ["image", "t2i", "test prompt"])
    assert result.exit_code == 1
    assert "bad input" not in result.output
    assert "GFLOW_CLI_DEBUG_TRACEBACK=1" in result.output


def test_cli_json_unhandled_exception_debug_traceback_includes_raw_detail(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """--json + GFLOW_CLI_DEBUG_TRACEBACK=1 -> the JSON payload's error.detail /
    error.traceback carry the real exception, same observability as console."""
    import json as json_mod

    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_DEBUG_TRACEBACK", "1")
    reset_settings()

    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_image")
    monkeypatch.setattr(
        "gflow_cli.cli_image._run_t2i",
        _make_raiser(ValueError("bad input")),
    )

    runner = CliRunner()
    result = runner.invoke(main, ["image", "t2i", "test prompt", "--json"])
    assert result.exit_code == 1
    payload = json_mod.loads(result.output)
    assert payload["error"]["detail"] == "bad input"
    assert "ValueError" in payload["error"]["traceback"]


def test_cli_json_unhandled_exception_default_stays_privacy_safe(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """--json without the debug flag -> no detail/traceback fields, same as today.

    Explicitly clears GFLOW_CLI_DEBUG_TRACEBACK for the same reason as
    test_cli_unhandled_exception_default_hides_real_error_from_console (Task 2)
    — the autouse fixture doesn't isolate this var, so a developer's shell
    exporting it would otherwise make this test environment-dependent.
    """
    import json as json_mod

    from gflow_cli.config import reset_settings

    monkeypatch.delenv("GFLOW_CLI_DEBUG_TRACEBACK", raising=False)
    reset_settings()
    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_image")
    monkeypatch.setattr(
        "gflow_cli.cli_image._run_t2i",
        _make_raiser(ValueError("bad input")),
    )

    runner = CliRunner()
    result = runner.invoke(main, ["image", "t2i", "test prompt", "--json"])
    assert result.exit_code == 1
    payload = json_mod.loads(result.output)
    assert "detail" not in payload["error"]
    assert "traceback" not in payload["error"]


def test_cli_gflow_error_emits_error_raised_event_with_correlation_id(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """A typed GFlowError -> exit 3 + structured error_raised event with Problem Details."""
    log_capture = install_log_capture.entries

    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_image")
    exc = AuthExpiredError(detail="401", status=401, route="createProject")
    monkeypatch.setattr("gflow_cli.cli_image._run_t2i", _make_raiser(exc))

    runner = CliRunner()
    result = runner.invoke(main, ["image", "t2i", "test prompt"])
    assert result.exit_code == 3
    events = [e for e in log_capture if e.get("event") == "error_raised"]
    assert events
    e = events[0]
    assert e["error_class"] == "AuthExpiredError"
    assert e["problem"]["type"] == "https://gflow-cli.dev/errors/auth-expired"
    assert e["problem"]["status"] == 401
    # T5: correlation_id flows from a contextvar bound at the cli.main
    # process boundary. merge_contextvars (installed above) folds it into
    # the event dict before LogCapture sees the call.
    assert "correlation_id" in e
    assert e["cli_command"].startswith("image t2i")
    # Cross-contamination guard — error_unhandled MUST NOT fire on a GFlowError.
    assert not [evt for evt in log_capture if evt.get("event") == "error_unhandled"]


def test_cli_wire_format_error_logs_full_discovery_payload(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """WireFormatError surfaces ALL 5 discovery payload fields in the structured event.

    Spec § 3.1 / C5: discovery must carry route_name, http_status, content_type,
    top_level_keys, body_prefix_redacted — the five log-grep-evolution fields that
    let log mining propose new error subclasses."""
    log_capture = install_log_capture.entries

    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_image")
    exc = WireFormatError(
        detail="unknown shape",
        status=200,
        route="batchGenerateImages",
        discovery={
            "route_name": "batchGenerateImages",
            "http_status": 200,
            "content_type": "application/json",
            "top_level_keys": ["error", "status"],
            "body_prefix_redacted": '{"error": "..."}',
        },
    )
    monkeypatch.setattr("gflow_cli.cli_image._run_t2i", _make_raiser(exc))

    runner = CliRunner()
    runner.invoke(main, ["image", "t2i", "test"])
    events = [e for e in log_capture if e.get("event") == "error_raised"]
    assert events
    discovery = events[0]["discovery"]
    # All 5 spec-mandated discovery fields present
    for field in (
        "route_name",
        "http_status",
        "content_type",
        "top_level_keys",
        "body_prefix_redacted",
    ):
        assert field in discovery, f"missing discovery field: {field}"
    assert discovery["route_name"] == "batchGenerateImages"
    assert discovery["http_status"] == 200
    assert discovery["content_type"] == "application/json"
    assert discovery["top_level_keys"] == ["error", "status"]
    assert discovery["body_prefix_redacted"] == '{"error": "..."}'


def test_content_policy_logs_upstream_status_200_extension(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """ContentPolicyError -> upstream_status=200 extension + RFC 9457 omits status."""
    log_capture = install_log_capture.entries

    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_image")
    exc = ContentPolicyError(detail="empty media[]")
    monkeypatch.setattr("gflow_cli.cli_image._run_t2i", _make_raiser(exc))

    runner = CliRunner()
    runner.invoke(main, ["image", "t2i", "test"])
    events = [e for e in log_capture if e.get("event") == "error_raised"]
    assert events
    assert events[0].get("upstream_status") == 200
    # Problem Details `status` field MUST be absent (RFC 9457 contract: no 2xx status on errors).
    assert "status" not in events[0]["problem"]


def _make_raiser(exc: BaseException):
    """Return an async function that raises *exc* when awaited."""

    async def _raise(*args: Any, **kwargs: Any) -> None:
        raise exc

    return _raise


# ---------------------------------------------------------------------------
# auth login — error handling (exit codes for timeout + security violation)
# ---------------------------------------------------------------------------


class TestAuthLoginErrors:
    """Verify `gflow auth login` exits with the right code for each GFlowError subclass.

    The CLI must NEVER print "Session saved" on error — agents rely on the
    exit code to distinguish success (0) from failure (non-zero).
    """

    def _invoke_auth_login(self, error: BaseException) -> Any:
        """Invoke `gflow auth login` with asyncio.run mocked to raise *error*.

        Typed ``BaseException`` rather than ``GFlowError`` so the broad
        ``except Exception`` arm below the typed handlers can be reached too —
        that arm exists precisely for errors this class hierarchy does not name.
        """
        from unittest.mock import patch

        def _raise_and_close(awaitable: object) -> None:
            close = getattr(awaitable, "close", None)
            if callable(close):
                close()
            raise error

        runner = CliRunner()
        with patch("gflow_cli.cli.asyncio.run", side_effect=_raise_and_close):
            return runner.invoke(
                main, ["auth", "login", "--browser", "internal", "--profile", "test"]
            )

    def test_timeout_exits_12(self) -> None:
        """AuthLoginTimeoutError → exit code 12 (distinct from all other errors)."""
        result = self._invoke_auth_login(AuthLoginTimeoutError("timed out after 0s"))
        assert result.exit_code == 12, result.output
        # Error class title must appear
        assert "Login timed out" in result.output
        # Must NOT claim success
        assert "Session saved" not in result.output

    def test_timeout_prints_remediation_hint(self) -> None:
        """Remediation hint is printed to help agents and users know what to do."""
        err = AuthLoginTimeoutError(
            "timed out",
            remediation_hint="Run `gflow auth login` again.",
        )
        result = self._invoke_auth_login(err)
        assert result.exit_code == 12
        assert "Run `gflow auth login` again." in result.output

    def test_security_error_exits_13(self) -> None:
        """SecurityError → exit code 13; never claims success."""
        result = self._invoke_auth_login(SecurityError("outside of GFLOW_CLI_HOME"))
        assert result.exit_code == 13, result.output
        assert "Security violation" in result.output
        assert "Session saved" not in result.output

    def test_configuration_error_exits_11(self) -> None:
        """ConfigurationError keeps its exit code 11 under the new broad catch."""
        from gflow_cli.errors import ConfigurationError

        result = self._invoke_auth_login(ConfigurationError("unknown browser mode"))
        assert result.exit_code == 11, result.output
        assert "Session saved" not in result.output

    def test_browser_rejected_exits_14_names_the_real_discriminator(self) -> None:
        """AuthBrowserRejectedError blames the automation signal, not the binary.

        This test previously asserted the guidance "rerun with `--browser chrome`"
        and "set GFLOW_CLI_AUTH_BROWSER=chrome", on the premise that Google rejects
        Playwright's bundled Chromium. The 2026-09-08 spike disproved that premise:
        bundled Chromium signed in normally *with* the stealth flags, while real
        Chrome *without* them was rejected at /v3/signin/rejected in 17.5 s. The
        discriminator is `navigator.webdriver`, not the browser.

        The message keeps naming that discriminator. It does name `--browser chrome`
        again since #1702, for a different reason: the chrome strategy catches the
        rejection and signs in again in a Chrome with no automation surface
        (auth/real_chrome.py), so exit 14 reaches the user only from the internal
        browser (auth/internal_chromium.py), where a plain re-run repeats it.
        """
        result = self._invoke_auth_login(AuthBrowserRejectedError())
        assert result.exit_code == 14, result.output
        assert "Login browser rejected" in result.output
        assert "navigator.webdriver" in result.output
        assert "not for being Chromium" in result.output
        assert "--browser chrome" in result.output
        # The claim that a plain re-run recovers on its own must stay gone.
        assert "retries automatically" not in result.output
        assert "GFLOW_CLI_AUTH_BROWSER=chrome" not in result.output
        assert "Session saved" not in result.output

    def test_untyped_exception_exits_1_and_hides_raw_message(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#2279: `auth login` uses the same privacy-safe unexpected-error output."""
        from gflow_cli.config import reset_settings

        monkeypatch.delenv("GFLOW_CLI_DEBUG_TRACEBACK", raising=False)
        reset_settings()
        monkeypatch.setenv("COLUMNS", "300")
        token = "ya29.fake_login_token_2279"
        signed = "https://storage.googleapis.com/bucket/clip.mp4?Signature=FakeSig2279&Expires=9999999999"

        result = self._invoke_auth_login(RuntimeError(f"failed with {token} at {signed}"))

        assert result.exit_code == 1, result.output
        plain = _plain(result.output)
        assert "Unexpected error." in plain
        assert "RuntimeError" in plain
        assert "Signature:" in plain
        assert "gflow feedback" not in plain  # no bundle was written
        assert "gflow-cli/issues" in plain
        assert token not in plain
        assert signed not in plain
        assert "FakeSig2279" not in plain
        assert "Session saved" not in plain

    def test_music_login_untyped_exception_exits_1_and_hides_raw_message(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#2279: `auth login --music` uses the same privacy-safe unexpected-error output."""
        from unittest.mock import patch

        from gflow_cli.config import reset_settings

        monkeypatch.delenv("GFLOW_CLI_DEBUG_TRACEBACK", raising=False)
        reset_settings()
        monkeypatch.setenv("COLUMNS", "300")
        token = "ya29.fake_music_token_2279"
        signed = "https://storage.googleapis.com/bucket/song.mp3?Signature=FakeMusicSig&Expires=9999999999"

        def _raise_and_close(awaitable: object) -> None:
            close = getattr(awaitable, "close", None)
            if callable(close):
                close()
            raise RuntimeError(f"music failed with {token} at {signed}")

        runner = CliRunner()
        with patch("gflow_cli.cli.asyncio.run", side_effect=_raise_and_close):
            result = runner.invoke(
                main,
                ["auth", "login", "--music", "--browser", "internal", "--profile", "test"],
            )

        assert result.exit_code == 1, result.output
        plain = _plain(result.output)
        assert "Unexpected error." in plain
        assert "RuntimeError" in plain
        assert "Signature:" in plain
        assert "gflow feedback" not in plain  # no bundle was written
        assert "gflow-cli/issues" in plain
        assert token not in plain
        assert signed not in plain
        assert "FakeMusicSig" not in plain
        assert "Flow Music session saved" not in plain


def test_cli_json_unhandled_inside_nothing_submitted_reports_charged_no_1968(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """#1968: an untyped exception inside nothing_submitted() reports charged='no' in --json."""
    import json as json_mod

    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    from gflow_cli.errors import nothing_submitted

    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_image")

    async def _fail_presubmit(*_args: Any, **_kwargs: Any) -> None:
        with nothing_submitted():
            raise PlaywrightTimeoutError("Locator.click: Timeout 4000ms exceeded")

    monkeypatch.setattr("gflow_cli.cli_image._run_t2i", _fail_presubmit)

    runner = CliRunner()
    result = runner.invoke(main, ["image", "t2i", "test prompt", "--json"])
    assert result.exit_code == 1
    payload = json_mod.loads(result.output)
    assert payload["status"] == "fail"
    assert payload["error"]["class"] == "UnexpectedError"
    assert payload["error"]["charged"] == "no"
    assert payload["error"]["next_action"] == "none"
    assert payload["error"]["retryable"] is False
    assert payload["error"]["exit_code"] == 1


def test_cli_json_unhandled_inside_free_read_reports_charged_no_1968(
    capsys: pytest.CaptureFixture[str],
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """#1968: an untyped exception inside free_read() reports charged='no' in --json."""
    import json as json_mod

    from gflow_cli._cli_helpers import run_with_handlers
    from gflow_cli.errors import free_read

    async def _fail_read() -> None:
        with free_read():
            raise RuntimeError("untyped read boom")

    with pytest.raises(SystemExit) as exit_info:
        run_with_handlers(_fail_read, cli_command="character list", as_json=True)
    assert exit_info.value.code == 1
    payload = json_mod.loads(capsys.readouterr().out)
    assert payload["error"]["class"] == "UnexpectedError"
    assert payload["error"]["charged"] == "no"
    assert payload["error"]["next_action"] == "none"
    assert payload["error"]["retryable"] is False


@pytest.mark.parametrize("sent", [None, True], ids=["unmarked", "sent_true"])
def test_cli_json_unhandled_when_sent_or_unmarked_reports_charged_maybe_1968(
    capsys: pytest.CaptureFixture[str],
    install_log_capture: structlog.testing.LogCapture,
    sent: bool | None,
) -> None:
    """#1968: unmarked or sent=True untyped exceptions stay charged='maybe'."""
    import json as json_mod

    from gflow_cli._cli_helpers import run_with_handlers
    from gflow_cli.errors import nothing_submitted

    async def _fail() -> None:
        if sent is None:
            raise RuntimeError("unmarked boom")
        with nothing_submitted(sent=lambda: True):
            raise RuntimeError("post-stray-submit boom")

    with pytest.raises(SystemExit) as exit_info:
        run_with_handlers(_fail, cli_command="video t2v", as_json=True)
    assert exit_info.value.code == 1
    payload = json_mod.loads(capsys.readouterr().out)
    assert payload["error"]["class"] == "UnexpectedError"
    assert payload["error"]["charged"] == "maybe"
    assert payload["error"]["next_action"] == "none"
    assert payload["error"]["retryable"] is False


def test_cli_unexpected_error_reports_class_signature_bundle_and_hides_secrets_2279(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """#2279: console unexpected error shows class, crash signature, bundle path,
    and gflow feedback guidance — never the raw exception message."""
    from gflow_cli.config import reset_settings
    from gflow_cli.diagnostics import IncidentRef

    monkeypatch.delenv("GFLOW_CLI_DEBUG_TRACEBACK", raising=False)
    reset_settings()
    monkeypatch.setenv("COLUMNS", "300")
    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_image")

    token = "ya29.fake_secret_token_2279"
    signed = (
        "https://storage.googleapis.com/bucket/clip.mp4?Signature=FakeSig2279&Expires=9999999999"
    )
    bundle_dir = tmp_path / "incidents" / "2026-12-25" / "corr-fp"

    async def _boom(*_args: Any, **_kwargs: Any) -> None:
        err = RuntimeError(f"upstream failed: Bearer {token} link={signed}")
        err.incident_ref = IncidentRef(  # type: ignore[attr-defined]
            id="corr-fp",
            capture_status="complete",
            path=bundle_dir,
            artifacts=("manifest.json",),
        )
        raise err

    monkeypatch.setattr("gflow_cli.cli_image._run_t2i", _boom)

    runner = CliRunner()
    result = runner.invoke(main, ["image", "t2i", "test prompt"])

    assert result.exit_code == 1
    combined = result.output + getattr(result, "stderr", "")
    assert token not in combined
    assert signed not in combined
    assert "FakeSig2279" not in combined
    assert "RuntimeError" in result.output
    assert "Signature: RuntimeError" in result.output
    assert str(bundle_dir) in result.output
    assert "gflow feedback" in result.output
    assert "Re-run with GFLOW_CLI_DEBUG_TRACEBACK=1" not in result.output
    assert "GFLOW_CLI_DEBUG_TRACEBACK=1" in result.output
    assert "may charge again" in result.output.lower()


def test_cli_json_unexpected_error_reports_class_signature_bundle_and_hides_secrets_2279(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    install_log_capture: structlog.testing.LogCapture,
) -> None:
    """#2279: --json unexpected error carries exception_class, fingerprint, incident path,
    and gflow feedback guidance — never the raw exception message."""
    import json as json_mod

    from gflow_cli.config import reset_settings
    from gflow_cli.diagnostics import IncidentRef

    monkeypatch.delenv("GFLOW_CLI_DEBUG_TRACEBACK", raising=False)
    reset_settings()
    _patch_profile_resolution(monkeypatch, tmp_path, "gflow_cli.cli_image")

    token = "ya29.fake_secret_token_json_2279"
    signed = (
        "https://storage.googleapis.com/bucket/img.png?Signature=FakeJsonSig&Expires=9999999999"
    )
    bundle_dir = tmp_path / "incidents" / "2026-12-25" / "corr-json"

    async def _boom(*_args: Any, **_kwargs: Any) -> None:
        err = RuntimeError(f"token={token} url={signed}")
        err.incident_ref = IncidentRef(  # type: ignore[attr-defined]
            id="corr-json",
            capture_status="complete",
            path=bundle_dir,
            artifacts=("manifest.json",),
        )
        raise err

    monkeypatch.setattr("gflow_cli.cli_image._run_t2i", _boom)

    runner = CliRunner()
    result = runner.invoke(main, ["image", "t2i", "test prompt", "--json"])

    assert result.exit_code == 1
    combined = result.output + getattr(result, "stderr", "")
    assert token not in combined
    assert signed not in combined
    assert "FakeJsonSig" not in combined
    payload = json_mod.loads(result.stdout)
    err = payload["error"]
    assert err["class"] == "UnexpectedError"
    assert err["exception_class"] == "RuntimeError"
    assert err["fingerprint"].startswith("RuntimeError")
    assert err["incident"]["path"] == str(bundle_dir)
    assert "gflow feedback" in err["remediation"]
    assert "may charge again" in err["remediation"].lower()
    assert "detail" not in err
    assert "traceback" not in err
