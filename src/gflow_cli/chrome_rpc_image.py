"""Generate one Flow image or image-to-video clip with Flow's own RPC from a signed-in tab.

The tab may live in any Chromium that exposes a loopback debugging endpoint: regular Chrome
started with remote debugging, or an anti-detect browser such as AdsPower. This module only
attaches, picks the exact project tab and checks the account; the request itself is
:func:`gflow_cli.api.transports.migrated_tab_image.submit_image`, sent from that tab.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from playwright.async_api import async_playwright

from gflow_cli.api.image import Aspect
from gflow_cli.api.transports.migrated_tab_image import submit_image
from gflow_cli.api.transports.migrated_tab_video import submit_video
from gflow_cli.cli_chrome_i2v import account_check_script
from gflow_cli.cli_existing_chrome import find_project_page

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from playwright.async_api import Page


def project_id_of(project_url: str) -> str:
    return project_url.rstrip("/").rsplit("/", 1)[1]


_ACCOUNT_WAIT_S = 30.0


async def verify_account(page: Page, account: str) -> None:
    """Wait for Flow's account control, then require exactly ``account``.

    A tab opened a moment ago (a profile the browser just started) renders the control after a
    few seconds, so a miss is retried until the deadline before it counts.
    """
    deadline = asyncio.get_running_loop().time() + _ACCOUNT_WAIT_S
    while await page.evaluate(account_check_script(account)) is not True:
        if asyncio.get_running_loop().time() >= deadline:
            raise ValueError(
                "The visible Flow account does not match the requested account; nothing was sent."
            )
        await asyncio.sleep(1.0)


async def _in_tab(
    endpoint: str,
    project_url: str,
    account: str,
    work: Callable[[Page, str], Awaitable[bytes]] | None,
) -> bytes | None:
    """Attach over CDP, pick the project tab, verify the account, then run ``work`` in it."""
    async with async_playwright() as playwright:
        # Attach only: leaving the context disconnects without closing the user's browser.
        browser = await playwright.chromium.connect_over_cdp(endpoint, timeout=10_000)
        page = find_project_page(browser.contexts, project_url)
        await verify_account(page, account)
        return None if work is None else await work(page, project_id_of(project_url))


def _save(output: Path, data: bytes, what: str) -> None:
    try:
        with output.open("xb") as handle:  # never overwrite
            handle.write(data)
    except OSError as exc:
        raise ValueError(
            f"The {what} was generated in Flow but could not be saved ({exc}); download it "
            "from the project instead of running again."
        ) from exc


async def rpc_generate_image(
    *,
    endpoint: str,
    project_url: str,
    account: str,
    check: bool,
    prompt: str | None = None,
    output: Path | None = None,
    aspect: Aspect = Aspect.PORTRAIT,
) -> None:
    """Attach over CDP, verify the account, and (unless ``check``) save one image."""
    if check:
        await _in_tab(endpoint, project_url, account, None)
        return
    assert prompt is not None and output is not None
    data = await _in_tab(
        endpoint, project_url, account, lambda page, pid: submit_image(page, pid, prompt, aspect)
    )
    assert data is not None
    _save(output, data, "image")


async def rpc_generate_video(
    *,
    endpoint: str,
    project_url: str,
    account: str,
    prompt: str,
    frame: Path,
    output: Path,
    poll_timeout_s: float,
) -> None:
    """Attach over CDP, verify the account, and save one image-to-video clip."""
    data = await _in_tab(
        endpoint,
        project_url,
        account,
        lambda page, pid: submit_video(page, pid, prompt, frame, poll_timeout_s),
    )
    assert data is not None
    _save(output, data, "video")
