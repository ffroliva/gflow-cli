"""Flow's upload-terms consent modal: fail fast when it blocks an upload (#719, #1540).

gflow never accepts the modal on its own: accepting affirms the account owner holds the
rights to the content, which a tool may not claim on their behalf. For video, the account
owner records the acceptance in a profile with `gflow auth accept-upload-terms` (#1496),
which writes the value below through ``write_video_consent``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING

from gflow_cli.errors import MediaUploadRejectedError, UploadConsentRequiredError

if TYPE_CHECKING:
    from playwright.async_api import Page

#: Flow's upload consent modal, anchored on its custom element (locale-invariant).
UPLOAD_CONSENT_DIALOG = "flow-upload-consent-dialog"
_POLL_S = 0.5

# Measured on 2026-12-07 (#1496): Flow keeps the video "rights" acceptance in the browser
# profile's localStorage, not on the account, and reads it when the editor boots.
VIDEO_CONSENT_REMEDIATION = (
    "Ask the account owner: the account owner runs "
    "`gflow auth accept-upload-terms --profile <name>` in a terminal, once for this "
    "profile, then re-runs this command. An agent must not run it for them: it affirms "
    "that the owner holds the rights to what gflow uploads. If it was already run on this "
    "profile, Flow changed where it keeps the acceptance; report it. By hand instead: with "
    "no gflow command using the profile (a running `gflow serve` or `gflow mcp run` "
    "counts), start Chrome with `--user-data-dir=<profile_dir>` (`gflow auth list --json` "
    "shows `profile_dir`; on Linux add `--password-store=basic`, and on macOS add "
    "`--password-store=basic --use-mock-keychain` so Chrome can read gflow's saved "
    "sign-in, #222, #1787; Chrome ignores both on Windows), upload a video on "
    "flow.google.com and accept the one-time 'rights to use this video' dialog; do not "
    "sign in again in that window. Flow keeps the video acceptance in the browser "
    "profile, not on the Google account, so accepting it in an everyday Chrome does not "
    "carry over. If a different dialog is open instead (an error, a quota notice, a "
    "re-login), that is the one blocking the upload. Nothing was spent."
)


def unsent_remediation(dialog_open: bool) -> str:
    """The hint for a timeout where no upload request left the page and no dialog opened.

    With no dialog on the page, nothing blocks the next attempt, so it is re-run. A dialog
    already open before the file was chosen is not blamed as the terms (#26), but it may
    be what held the upload, so the caller closes it first (#1917).
    """
    if dialog_open:
        return (
            "No upload request left the page while a dialog was already open on "
            "flow.google.com, and that dialog may be what held it: open the project in "
            "Flow, close the dialog, then re-run the command. Nothing was spent."
        )
    return (
        "No upload request left the page and nothing on the page held it, so nothing "
        "reached Flow: re-run the command. Nothing was spent."
    )


def blocked_upload(
    consent: bool, blocked: str, *, route: str, noun: str
) -> MediaUploadRejectedError:
    """Exit 46 only on Flow's own consent element; any other dialog stays 27 (#1496).

    Both ask for the account owner's acceptance, so both read ``next_action: "consent"``.
    """
    error = UploadConsentRequiredError if consent else MediaUploadRejectedError
    return error(
        detail=f"migrated host: {blocked} (host=migrated)",
        route=route,
        remediation_hint=upload_terms_remediation(noun),
        next_action="consent",
    )


#: Flow's own ``localStorage`` key for the video acceptance; ``"true"`` suppresses the
#: dialog. Read once when the editor boots (2026-12-07 spike, #1496).
VIDEO_CONSENT_KEY = "flow-video-upload-consent-dismissed"


async def read_video_consent(page: Page) -> str | None:
    """The key's value on the page's origin, ``None`` when it is absent."""
    return await page.evaluate("k => window.localStorage.getItem(k)", VIDEO_CONSENT_KEY)


async def write_video_consent(page: Page) -> None:
    """Record the acceptance. There is deliberately no clear: an acceptance is never lost."""
    await page.evaluate(
        "([k, v]) => window.localStorage.setItem(k, v)", [VIDEO_CONSENT_KEY, "true"]
    )


async def consent_count(page: Page) -> int:
    return await page.locator(UPLOAD_CONSENT_DIALOG).count()


async def consent_opened(page: Page, before: int) -> bool:
    """True when the consent element count rose above ``before``; a failed probe is False."""
    try:
        return await consent_count(page) > before
    except Exception:  # noqa: BLE001 - a probe is never the failure it reports
        return False


def upload_terms_remediation(noun: str) -> str:
    """What to do about Flow's one-time "rights to use this <noun>" dialog (#719)."""
    if noun == "video":
        return VIDEO_CONSENT_REMEDIATION
    return (
        f"Open the project on flow.google.com, upload any {noun} by hand, "
        f"and accept the one-time 'rights to use this {noun}' dialog. gflow "
        "does not accept it for you: it affirms that YOU hold the rights "
        "to what you upload. It appears once per account — after that, uploads "
        "work unattended. If you see a different dialog instead "
        "(an error, a quota notice, a re-login), that is the one blocking "
        "the upload. Nothing was spent; re-run when done."
    )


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
