"""Flow's upload-terms consent modal: fail fast when it blocks an upload (#719, #1540).

gflow never accepts the modal: accepting affirms the account owner holds the rights
to the content, which a tool may not claim on their behalf.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from playwright.async_api import Page

#: Flow's upload consent modal, anchored on its custom element (locale-invariant).
UPLOAD_CONSENT_DIALOG = "flow-upload-consent-dialog"
_POLL_S = 0.5

# Reported on #1540 (not re-measured here): Flow keeps the video "rights" consent in the
# browser, not on the account, under localStorage key ``flow-video-upload-consent-dismissed``.
# docs/superpowers/spikes/2026-12-01-video-upload-consent-storage.md
VIDEO_CONSENT_REMEDIATION = (
    "Accept it once in Chrome on this gflow profile: with no gflow command using the "
    "profile (a running `gflow serve` or `gflow mcp run` counts), run "
    "`gflow auth open --profile <name>` (or start Chrome manually with "
    "`--user-data-dir=<profile_dir>`, where `gflow auth list --json` shows `profile_dir`; "
    "on Linux add `--password-store=basic`, and on macOS add `--password-store=basic "
    "--use-mock-keychain` so Chrome can read gflow's saved sign-in, #222, #1787; Chrome "
    "ignores both on Windows), upload a video on flow.google.com by hand and accept "
    "the one-time 'rights to use this video' dialog; do not sign in again in that window, "
    "which would break gflow's saved sign-in. Flow keeps the video acceptance in the "
    "browser profile, not on your Google account (reported on #1540), so accepting it in "
    "your everyday Chrome does not carry over. gflow does not accept it for you: it affirms "
    "that YOU hold the rights to what you upload. If you see a different dialog instead "
    "(an error, a quota notice, a re-login), that is the one blocking the upload. Nothing "
    "was spent; re-run when done."
)


async def consent_count(page: Page) -> int:
    return await page.locator(UPLOAD_CONSENT_DIALOG).count()


async def await_reply_or_consent(
    page: Page,
    reply: asyncio.Future[tuple[int, str | None]],
    *,
    timeout_s: float,
    consent_before: int,
    sent: Callable[[], bool],
) -> tuple[int, str | None] | None:
    """Wait for ``reply``; return ``None`` as soon as the consent modal appears unsent.

    The modal blocks the send until a human accepts it, so waiting out a video's
    size-scaled budget (minutes) would only delay the same answer. A modal that opens
    after ``sent()`` turned true did not block this upload, so the wait goes on. Raises
    ``TimeoutError`` when the budget runs out.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while (remaining := deadline - loop.time()) > 0:
        try:
            return await asyncio.wait_for(asyncio.shield(reply), timeout=min(_POLL_S, remaining))
        except TimeoutError:
            try:
                shown = await consent_count(page) > consent_before
            except Exception:  # noqa: BLE001 - a probe is never the failure it reports
                shown = False
            if shown and not sent() and not reply.done():
                return None
    if reply.done():  # it landed while the last consent probe ran
        return reply.result()
    raise TimeoutError
