"""$0 headed e2e test for `gflow auth open` (#1788).

Follows ``tests/e2e/test_login_window_position_e2e.py``: launches a real headed
browser on a throwaway, signed-out profile (``https://flow.google.com/`` is
served by route interception so no account, network, or credits are needed),
confirms ``ProfileLease`` stays held while the window is open, closes the pages,
and verifies clean teardown releases the lease.
"""

from __future__ import annotations

import asyncio
import shutil
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from gflow_cli.auth import strategies
from gflow_cli.auth.open_profile import OpenProfileResult, open_profile_browser
from gflow_cli.browser_manager import is_playwright_chrome_channel_available
from gflow_cli.cli import main
from gflow_cli.config import reset_settings
from gflow_cli.errors import ProfileLockedError
from gflow_cli.profile_lease import ProfileLease

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]

_APPARMOR_USERNS = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")


def _apparmor_restriction_enabled() -> bool | None:
    try:
        return _APPARMOR_USERNS.read_text().strip() == "1"
    except (OSError, ValueError):
        return None


_APPARMOR_RESTRICTED = _apparmor_restriction_enabled()
_APPARMOR_SKIP_REASON = (
    "AppArmor restriction sysctl is unavailable"
    if _APPARMOR_RESTRICTED is None
    else "AppArmor user namespace restriction is not enabled"
)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux AppArmor only")
@pytest.mark.skipif(not _APPARMOR_RESTRICTED, reason=_APPARMOR_SKIP_REASON)
def test_auth_open_reports_app_armor_sandbox_remediation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Playwright's bundled Chromium has no AppArmor profile, so a restricted host refuses it.

    Synchronous on purpose: the CLI starts its own event loop, which cannot nest in a running one.
    """
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        try:
            pw.chromium.launch(chromium_sandbox=True).close()
        except Exception:  # noqa: BLE001 - the host refuses the sandbox: the case under test
            pass
        else:
            pytest.skip("the bundled Chromium can start its sandbox on this host")
        monkeypatch.setenv("CHROME_BINARY", pw.chromium.executable_path)
    home = tmp_path / "gflow_home"
    (home / "profile_default").mkdir(parents=True)
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_LEASE_WAIT_SECONDS", "0")
    reset_settings()
    # CliRunner is not a terminal, and `auth open` refuses such a caller (#2005).
    monkeypatch.setattr("gflow_cli.cli.is_interactive_terminal", lambda: True)

    result = CliRunner().invoke(main, ["auth", "open"])

    assert result.exit_code == 11, result.output
    assert "AppArmor profile" in result.output
    assert "kernel.apparmor_restrict_unprivileged_userns=0" in result.output


async def test_auth_open_launches_the_browser_named_by_chrome_binary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CHROME_BINARY is the browser `auth open` starts, not a marker or a fallback.

    The value names a real Chromium-family executable (the installed Chrome on Linux when
    there is one, else the Chromium Playwright itself would use): the assertion is that the
    launch carries that exact path as `executable_path` with no channel, and that the page it
    opens is served - which a binary Playwright cannot drive would fail.
    """
    home = tmp_path / "gflow_home"
    profile = home / "profile_e2e"
    profile.mkdir(parents=True)

    # The env is read before any launch, so it has to be set before the call. Sign-in keeps
    # Chromium's sandbox on, and Ubuntu 23.10+ refuses it to a binary without an AppArmor
    # profile ("No usable sandbox!", measured on the CI runner), which includes Playwright's
    # bundled Chromium. So on Linux the installed Chrome is named when there is one; the
    # bundled Chromium is the fallback, the only browser a hermetic run is sure to have.
    installed = shutil.which("google-chrome") if sys.platform.startswith("linux") else None
    if installed is not None:
        chromium_path = installed
    else:
        async with strategies.async_playwright() as pw:
            chromium_path = pw.chromium.executable_path
    monkeypatch.setenv("CHROME_BINARY", chromium_path)

    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_LEASE_WAIT_SECONDS", "0")
    reset_settings()

    launched = asyncio.Event()
    navigated = asyncio.Event()
    holder: dict[str, Any] = {}
    orig_async_playwright = strategies.async_playwright

    async def _fulfill(route: Any) -> None:
        await route.fulfill(
            status=200,
            content_type="text/html",
            body="<!doctype html><html><body>chrome binary e2e</body></html>",
        )
        navigated.set()

    def _wrapped_async_playwright() -> Any:
        cm = orig_async_playwright()
        orig_start = cm.start

        async def _start() -> Any:
            pw = await orig_start()
            orig_launch = pw.chromium.launch_persistent_context

            async def _launch(*args: Any, **kwargs: Any) -> Any:
                assert kwargs.get("executable_path") == chromium_path
                assert kwargs.get("channel") is None
                ctx = await orig_launch(*args, **kwargs)
                await ctx.route("https://flow.google.com/**", _fulfill)
                holder["ctx"] = ctx
                launched.set()
                return ctx

            monkeypatch.setattr(pw.chromium, "launch_persistent_context", _launch)
            return pw

        monkeypatch.setattr(cm, "start", _start)
        return cm

    monkeypatch.setattr(strategies, "async_playwright", _wrapped_async_playwright)

    task = asyncio.create_task(
        # "internal" because this machine has no Google Chrome, which is exactly the case
        # the override serves; the configured binary is what opens the profile.
        open_profile_browser(profile, browser="internal", url="https://flow.google.com/")
    )
    try:
        # Wait on the launch OR the task: a launch that fails must surface its own error,
        # not a blind timeout on an event that will never be set.
        launch_wait = asyncio.ensure_future(launched.wait())
        done, _ = await asyncio.wait(
            {launch_wait, task}, timeout=60.0, return_when="FIRST_COMPLETED"
        )
        if task in done:
            launch_wait.cancel()
            task.result()  # raises the launch failure
        assert launch_wait in done, "the browser did not launch within 60 s"
        await asyncio.wait_for(navigated.wait(), timeout=30.0)
        ctx = holder["ctx"]
        for page in list(ctx.pages):
            await page.close()
        result = await asyncio.wait_for(task, timeout=30.0)
        assert result == OpenProfileResult(profile_dir=profile, clean_teardown=True)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        reset_settings()


async def test_auth_open_holds_lease_until_pages_close(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "gflow_home"
    profile = home / "profile_e2e"
    profile.mkdir(parents=True)

    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv("GFLOW_CLI_LEASE_WAIT_SECONDS", "0")
    reset_settings()

    launched = asyncio.Event()
    navigated = asyncio.Event()
    holder: dict[str, Any] = {}
    orig_async_playwright = strategies.async_playwright

    async def _fulfill(route: Any) -> None:
        await route.fulfill(
            status=200,
            content_type="text/html",
            body="<!doctype html><html><body>auth open e2e</body></html>",
        )
        navigated.set()

    def _wrapped_async_playwright() -> Any:
        cm = orig_async_playwright()
        orig_start = cm.start

        async def _start() -> Any:
            pw = await orig_start()
            orig_launch = pw.chromium.launch_persistent_context

            async def _launch(*args: Any, **kwargs: Any) -> Any:
                ctx = await orig_launch(*args, **kwargs)
                await ctx.route("https://flow.google.com/**", _fulfill)
                holder["ctx"] = ctx
                launched.set()
                return ctx

            monkeypatch.setattr(pw.chromium, "launch_persistent_context", _launch)
            return pw

        monkeypatch.setattr(cm, "start", _start)
        return cm

    monkeypatch.setattr(strategies, "async_playwright", _wrapped_async_playwright)

    browser = "chrome" if is_playwright_chrome_channel_available() else "internal"
    task = asyncio.create_task(
        open_profile_browser(profile, browser=browser, url="https://flow.google.com/")
    )
    try:
        await asyncio.wait_for(launched.wait(), timeout=30.0)
        await asyncio.wait_for(navigated.wait(), timeout=30.0)
        await asyncio.sleep(0.1)
        assert not task.done()

        with (
            patch("gflow_cli.profile_lease._registry", {}),
            pytest.raises(ProfileLockedError),
            ProfileLease(profile),
        ):
            pass

        ctx = holder["ctx"]
        for page in list(ctx.pages):
            await page.close()

        result = await asyncio.wait_for(task, timeout=30.0)
        assert result == OpenProfileResult(profile_dir=profile, clean_teardown=True)
        if browser == "chrome":
            assert (profile / ".gflow_browser_strategy").read_text(encoding="utf-8") == "chrome"
        with ProfileLease(profile):
            pass
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        reset_settings()
