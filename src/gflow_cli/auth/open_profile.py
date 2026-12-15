"""Open a managed profile browser interactively without auto-closing (#1788)."""

from __future__ import annotations

import asyncio
import urllib.parse
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import structlog
from rich.console import Console
from rich.markup import escape

from gflow_cli.api._engine import (
    CONTEXT_TEARDOWN_TIMEOUT_S,
    DRIVER_STOP_TIMEOUT_S,
    close_context_bounded,
)
from gflow_cli.api._engine import run_teardown_step as _teardown_step
from gflow_cli.auth.internal_chromium import GEMINI_URL, login_launch_kwargs
from gflow_cli.browser_manager import (
    chrome_strategy_requested,
    configured_browser_binary,
    ensure_profile_engine_compatible,
    is_playwright_chrome_channel_available,
    launch_browser_identity,
    profile_in_use_error,
)
from gflow_cli.config import BrowserEngine, Settings, get_settings
from gflow_cli.data.redaction import scrub_secrets
from gflow_cli.errors import AuthMissingError, ConfigurationError, SecurityError
from gflow_cli.profile_lease import ProfileLease
from gflow_cli.winsec import ensure_profile_hardened

if TYPE_CHECKING:
    from pathlib import Path

logger = structlog.get_logger(__name__)
_console = Console()

DEFAULT_OPEN_URL = GEMINI_URL


@dataclass(frozen=True)
class OpenProfileResult:
    """Outcome of an interactive ``gflow auth open`` session."""

    profile_dir: Path
    clean_teardown: bool = True


def _validate_open_url(url: str) -> str:
    """Require an https:// URL with a non-empty host before navigating."""
    candidate = url.strip()
    try:
        parsed = urllib.parse.urlsplit(candidate)
        _ = parsed.port
    except ValueError:
        parsed = None
    if parsed is None or parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ConfigurationError(
            detail="Invalid --url: expected an https:// URL with a valid host.",
            remediation_hint=(
                "Pass a full https:// URL such as https://flow.google.com/ or omit --url."
            ),
        )
    return candidate


def _sanitize_url_for_display(url: str) -> str:
    """Strip credentials, query params, and fragments before logging or display."""
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parsed.port}" if parsed.port is not None else host
    sanitized = urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))
    return scrub_secrets(sanitized)


def _persist_chrome_strategy(profile_dir: Path, channel: str | None) -> None:
    """Persist the chrome marker once Chrome opens a profile without one."""
    if channel == "chrome" and not chrome_strategy_requested(profile_dir):
        (profile_dir / ".gflow_browser_strategy").write_text("chrome", encoding="utf-8")


def _validate_profile_boundary(profile_dir: Path, settings: Settings) -> None:
    """Reject profile directories outside GFLOW_CLI_HOME."""
    try:
        profile_dir.resolve(strict=False).relative_to(settings.home.resolve())
    except ValueError:
        msg = (
            f"Profile directory {profile_dir} is outside of GFLOW_CLI_HOME "
            f"({settings.home}) boundaries."
        )
        raise SecurityError(msg) from None


def _resolve_open_channel(profile_dir: Path, browser: str) -> str | None:
    """Pick the Playwright channel without silently downgrading a Chrome profile."""
    if configured_browser_binary() is not None:
        return "chrome"
    if browser == "internal":
        return None
    if browser == "chrome":
        if not is_playwright_chrome_channel_available():
            raise ConfigurationError(
                detail="Google Chrome was not found at Playwright's expected paths.",
                remediation_hint=(
                    "Set CHROME_BINARY to a Chromium-based browser executable or install "
                    "Google Chrome at Playwright's expected paths."
                ),
            )
        return "chrome"
    if chrome_strategy_requested(profile_dir):
        if not is_playwright_chrome_channel_available():
            raise ConfigurationError(
                detail=(
                    f"Profile {profile_dir} uses the chrome strategy, but Google Chrome "
                    "was not found at Playwright's expected paths."
                ),
                remediation_hint=(
                    "Install Google Chrome before opening this profile to avoid a "
                    "bundled-Chromium downgrade, or set CHROME_BINARY to the browser that "
                    "created the profile."
                ),
            )
        return "chrome"
    return None


def _attach_close_listener(ctx: Any) -> asyncio.Event:
    """Attach a ``close`` listener before navigation so early closes are never missed."""
    closed = asyncio.Event()

    def _on_close(*_args: object) -> None:
        closed.set()

    ctx.on("close", _on_close)
    return closed


async def _wait_until_context_closed(ctx: Any, closed: asyncio.Event) -> None:
    """Suspend until the user closes the browser window or all pages close."""
    while not closed.is_set():
        if not ctx.pages:
            break
        try:
            await asyncio.wait_for(closed.wait(), timeout=0.5)
        except TimeoutError:
            continue


async def _navigate_initial_page(
    page: Any,
    ctx: Any,
    closed: asyncio.Event,
    target_url: str,
) -> None:
    """Navigate to ``target_url`` without closing the browser on recoverable load errors."""
    try:
        await page.goto(target_url, wait_until="domcontentloaded", timeout=60_000)
    except Exception as exc:  # noqa: BLE001 - keep interactive window open on load/net errors
        if closed.is_set() or not ctx.pages:
            return
        display_url = _sanitize_url_for_display(target_url)
        logger.warning(
            "auth_open_initial_navigation_failed",
            url=display_url,
            error=type(exc).__name__,
        )
        _console.print(
            f"[yellow]Initial navigation to {escape(display_url)} did not complete "
            f"({escape(type(exc).__name__)}).[/yellow] The browser remains open so you "
            "can retry or navigate manually; close it or press Ctrl-C when done."
        )


async def _close_open_session(ctx: Any, pw: Any) -> tuple[BaseException | None, bool]:
    """Close the context and stop Playwright with bounded, shielded teardown steps."""
    cancelled: BaseException | None = None
    close_ok = ctx is None
    if ctx is not None:
        close_result = [False]

        async def _do_close() -> None:
            close_result[0] = await close_context_bounded(ctx, owner="auth_open")

        cancelled = await _teardown_step(
            _do_close(),
            timeout=CONTEXT_TEARDOWN_TIMEOUT_S,
            owner="auth_open",
            step="context_close",
        )
        close_ok = close_result[0]

    stop_ok = pw is None
    if pw is not None:
        driver_stopped = [False]

        async def _do_stop() -> None:
            await pw.stop()
            driver_stopped[0] = True

        cancelled = (
            await _teardown_step(
                _do_stop(),
                timeout=DRIVER_STOP_TIMEOUT_S,
                owner="auth_open",
                step="driver_stop",
            )
            or cancelled
        )
        stop_ok = driver_stopped[0]
    return cancelled, close_ok and stop_ok


async def open_profile_browser(
    profile_dir: Path,
    *,
    browser: str = "auto",
    url: str | None = None,
) -> OpenProfileResult:
    """Launch a headed browser on an existing profile and wait until it closes."""
    from .strategies import async_playwright

    settings = get_settings()
    _validate_profile_boundary(profile_dir, settings)
    if not profile_dir.exists():
        profile_name = profile_dir.name.removeprefix("profile_") or profile_dir.name
        raise AuthMissingError(
            f"Profile directory {profile_dir} does not exist.",
            remediation_hint=(
                f"Run `gflow auth login --profile {profile_name}` to create a profile first."
            ),
        )

    target_url = _validate_open_url(DEFAULT_OPEN_URL if url is None else url)
    display_url = _sanitize_url_for_display(target_url)

    async with ProfileLease(profile_dir):
        channel = _resolve_open_channel(profile_dir, browser)
        # CHROME_BINARY names the browser when the user has Chromium, Helium, Brave or
        # Vivaldi: this window is the one they sign in with, so it must be that browser.
        identity = launch_browser_identity(profile_dir)
        identity["channel"] = channel if identity.get("executable_path") is None else None
        ensure_profile_engine_compatible(
            profile_dir,
            identity.get("channel"),
            engine=BrowserEngine.PLAYWRIGHT,
            executable_path=identity.get("executable_path"),
        )
        # Same one-time Windows DACL sweep generation runs (#472): the window writes cookies.
        ensure_profile_hardened(profile_dir)

        logger.info(
            "auth_open_started",
            profile_dir=str(profile_dir),
            channel=channel or "internal",
            url=display_url,
        )
        _console.print(f"\nOpening profile browser at [cyan]{escape(display_url)}[/cyan]")
        _console.print(f"  profile dir: {escape(str(profile_dir))}")
        _console.print(
            "[dim]Complete any manual steps, then close the browser window or press "
            "Ctrl-C to release the profile lock.[/dim]\n"
        )

        pw: Any = None
        ctx: Any = None
        cancelled: BaseException | None = None
        clean_teardown = True
        raising = False
        try:
            pw = await async_playwright().start()
            try:
                ctx = await pw.chromium.launch_persistent_context(
                    **login_launch_kwargs(
                        profile_dir,
                        False,
                        channel=identity.get("channel"),
                        executable_path=identity.get("executable_path"),
                        proxy=settings.browser_proxy,
                    ),
                )
            except Exception as exc:
                if (in_use := profile_in_use_error(exc, profile_dir)) is not None:
                    raise in_use from exc
                raise

            _persist_chrome_strategy(profile_dir, channel)
            closed = _attach_close_listener(ctx)
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await _navigate_initial_page(page, ctx, closed, target_url)
            await _wait_until_context_closed(ctx, closed)
        except BaseException:
            raising = True
            raise
        finally:
            cancelled, clean_teardown = await _close_open_session(ctx, pw)
            if not clean_teardown:
                logger.warning("auth_open_teardown_incomplete", profile_dir=str(profile_dir))
                if raising or cancelled is not None:
                    _console.print(
                        "[yellow]Browser teardown did not finish cleanly; a browser process "
                        f"may still hold {escape(str(profile_dir))}.[/yellow]"
                    )
            # In ``finally``: an interrupt during teardown outranks a launch error.
            if cancelled is not None:
                raise cancelled

    logger.info(
        "auth_open_closed",
        profile_dir=str(profile_dir),
        clean_teardown=clean_teardown,
    )
    return OpenProfileResult(profile_dir=profile_dir, clean_teardown=clean_teardown)
