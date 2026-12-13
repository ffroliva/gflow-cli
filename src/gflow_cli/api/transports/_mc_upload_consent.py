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

from gflow_cli.errors import (
    AuthExpiredError,
    GFlowError,
    MediaUploadRejectedError,
    UploadConsentRequiredError,
)

if TYPE_CHECKING:
    from playwright.async_api import Page

    from gflow_cli._errors.base import NextAction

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
    "profile, Flow changed where it keeps the acceptance; report it. By hand instead: run "
    "`gflow auth open --profile <name>` (or, as a last resort with no gflow command using "
    "the profile — a running `gflow serve` or `gflow mcp run` counts — start Chrome with "
    "`--user-data-dir=<profile_dir>`, where `gflow auth list --json` shows `profile_dir`, "
    "adding `--password-store=basic` on Linux and "
    "`--password-store=basic --use-mock-keychain` on macOS so Chrome can read gflow's "
    "saved sign-in, #222, #1787; Chrome ignores both on Windows), upload a video on "
    "flow.google.com, accept the one-time 'rights to use this video' dialog, and close the "
    "browser; do not sign in again in that window. Flow keeps the video acceptance in the "
    "browser profile, not on the Google account, so accepting it in an everyday Chrome does "
    "not carry over. If a different dialog is open instead (an error, a quota notice, a "
    "re-login), that is the one blocking the upload. Nothing was spent."
)


#: Only a SHOWN dialog can hold an upload, so a hidden node carrying the role is not counted
#: (#1917). Some working surfaces carry the role while shown (the character composer,
#: ``_ui_common.py``); the live chooser rows measure that the editor shows none.
_VISIBLE_DIALOG = "[role='dialog']:visible"


async def visible_dialogs(page: Page) -> int:
    return await page.locator(_VISIBLE_DIALOG).count()


async def dialog_opened(page: Page, before: int) -> bool:
    """True when more dialogs are shown than ``before``; a failed probe is False (#752)."""
    try:
        return await visible_dialogs(page) > before
    except Exception:  # noqa: BLE001 - a probe is never the failure it reports
        return False


def timeout_error(
    *,
    sent: bool,
    dialogs_before: int,
    consent_before: int,
    what: str,
    named: str,
    route: str,
    noun: str,
    timeout_hint: str,
) -> MediaUploadRejectedError:
    """The error for an upload with no reply in its budget and no dialog opened by it.

    A sent request may have stored the file (#719), so it is reconciled. Unsent, Flow's
    consent element already open is the terms (exit 46); another dialog already open must
    be closed by hand; with nothing on the page, it is re-run (#1917).
    """
    if not sent and consent_before:
        return blocked_upload(
            True,
            f"Flow's upload-terms consent dialog ({UPLOAD_CONSENT_DIALOG}) was already open "
            f"and no upload request left the page{named}",
            route=route,
            noun=noun,
        )
    went_out = (
        "the request left the page and Flow did not answer in time"
        if sent
        else "no upload request ever left the page"
        + (" while a dialog was already open" if dialogs_before else "")
    )
    action: NextAction = "reconcile" if sent else ("fix_input" if dialogs_before else "retry")
    return MediaUploadRejectedError(
        detail=f"migrated host: no {what} of choosing the file — {went_out}{named}",
        route=route,
        remediation_hint=timeout_hint if sent else unsent_remediation(dialogs_before > 0),
        next_action=action,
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
        "reached Flow: re-run the command. Uploads earlier in this run are already in the "
        "project, and a re-run uploads them again. Nothing was spent."
    )


def http_upload_error(
    status: int, reply_from: str, named: str, *, route: str, noun: str, found_hint: str
) -> GFlowError:
    """The exit 27 for an upload the endpoint answered with HTTP ``status`` (#1917).

    A 5xx answered a request that carried the file and can follow a committed write, so it
    is reconciled with the caller's found-copy hint. A 401 is a signed-out session and a 429
    Flow's rate limit. Any other 4xx is Flow refusing the file.
    """
    detail = f"migrated host: {reply_from} answered HTTP {status}{named}"
    if status == 401:  # noqa: PLR2004 - Unauthorized
        return AuthExpiredError(detail=detail, status=status, route=route, charged="no")
    if status == 429:  # noqa: PLR2004 - Too Many Requests
        action: NextAction = "retry_after"
        hint = "Flow is rate-limiting uploads: wait before re-running. Nothing was spent."
    elif status >= 500:  # noqa: PLR2004 - the HTTP server-error class
        action = "reconcile"
        hint = (
            f"Flow answered HTTP {status} after receiving the {noun}, so it may still hold "
            f"it: check the project for the upload named in this error. {found_hint}"
        )
    elif noun == "video":
        action = "fix_input"
        hint = (
            "Flow's upload endpoint refused the video file, so nothing was spent: check that "
            "it is a supported video (MP4 with H.264) under the size cap, or re-encode it, "
            "e.g. `ffmpeg -i in.mov -c:v libx264 -c:a aac out.mp4`."
        )
    else:
        return MediaUploadRejectedError(
            detail=detail,
            status=status,
            route=route,
        )  # the class default: Flow refused the image
    return MediaUploadRejectedError(
        detail=detail,
        status=status,
        route=route,
        next_action=action,
        remediation_hint=hint,
    )


def blocked_upload(
    consent: bool, blocked: str, *, route: str, noun: str
) -> MediaUploadRejectedError:
    """Exit 46 and ``consent`` only on Flow's own consent element (#1496).

    Any other dialog stays exit 27 with ``none``: `gflow auth accept-upload-terms` cannot
    clear an error, quota or re-login dialog, so a person reads it (#1917).
    """
    if consent:
        return UploadConsentRequiredError(
            detail=f"migrated host: {blocked} (host=migrated)",
            route=route,
            remediation_hint=upload_terms_remediation(noun),
            next_action="consent",
        )
    return MediaUploadRejectedError(
        detail=f"migrated host: {blocked} (host=migrated)",
        route=route,
        remediation_hint=(
            f"A dialog Flow opened held the {noun} upload, and it is not Flow's upload-terms "
            "confirmation: open the project on flow.google.com, read the dialog (an error, a "
            "quota notice or a re-login) and act on it, then re-run. If it is the one-time "
            f"'rights to use this {noun}' confirmation, only the account owner accepts it. "
            "Nothing was spent."
        ),
        next_action="none",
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
