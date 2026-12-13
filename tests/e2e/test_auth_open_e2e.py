"""$0 headed e2e test for `gflow auth open` (#1788).

Follows ``tests/e2e/test_login_window_position_e2e.py``: launches a real headed
browser on a throwaway, signed-out profile (``https://flow.google.com/`` is
served by route interception so no account, network, or credits are needed),
confirms ``ProfileLease`` stays held while the window is open, closes the pages,
and verifies clean teardown releases the lease.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

from gflow_cli.auth import strategies
from gflow_cli.auth.open_profile import OpenProfileResult, open_profile_browser
from gflow_cli.browser_manager import is_playwright_chrome_channel_available
from gflow_cli.config import reset_settings
from gflow_cli.errors import ProfileLockedError
from gflow_cli.profile_lease import ProfileLease

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]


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
