"""Flow's upload-terms consent modal: fail fast when it blocks an upload (#719, #1540).

gflow never accepts the modal: accepting affirms the account owner holds the rights
to the content, which a tool may not claim on their behalf.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING

from gflow_cli.errors import MediaUploadRejectedError

if TYPE_CHECKING:
    from playwright.async_api import Page

#: Flow's upload consent modal, anchored on its custom element (locale-invariant).
UPLOAD_CONSENT_DIALOG = "flow-upload-consent-dialog"
_POLL_S = 0.5

# Reported on #1540 (not re-measured here): Flow keeps the video "rights" consent in the
# browser, not on the account, under localStorage key ``flow-video-upload-consent-dismissed``.
# docs/superpowers/spikes/2026-12-01-video-upload-consent-storage.md
VIDEO_CONSENT_NOTE = (
    " Unlike the image consent, the video one is kept in this gflow profile's browser "
    "storage, not on your Google account, so accepting it in your everyday Chrome does not "
    "carry over. With no gflow command running on the profile (a running `gflow serve` or "
    "`gflow mcp run` counts), start Chrome with `--user-data-dir=<profile_dir> "
    "--password-store=basic` (`gflow auth list --json` shows `profile_dir`; without that "
    "flag Chrome cannot read gflow's saved sign-in, and signing in again there breaks the "
    "next gflow run), upload a video on flow.google.com by hand and accept it there."
)


async def consent_count(page: Page) -> int:
    return await page.locator(UPLOAD_CONSENT_DIALOG).count()


async def await_reply_or_consent(  # noqa: PLR0913
    page: Page,
    reply: asyncio.Future[tuple[int, str | None]],
    *,
    timeout_s: float,
    consent_before: int,
    request_name: str,
    route: str,
    remediation: str,
    sent: Callable[[], bool],
) -> tuple[int, str | None]:
    """Wait for ``reply``; raise exit 27 as soon as the consent modal appears unsent.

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
                raise MediaUploadRejectedError(
                    detail=(
                        f"migrated host: Flow's upload-terms consent dialog "
                        f"({UPLOAD_CONSENT_DIALOG}) opened and no {request_name} request "
                        "left the page (host=migrated)"
                    ),
                    route=route,
                    remediation_hint=remediation,
                ) from None
    if reply.done():  # it landed while the last consent probe ran
        return reply.result()
    raise TimeoutError
