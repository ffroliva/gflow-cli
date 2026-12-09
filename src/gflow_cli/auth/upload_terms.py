"""Record the account owner's video upload acceptance in one profile (#1496).

Flow keeps the one-time "rights to use this video" acceptance in the browser profile's
``localStorage`` and reads it when the project editor boots. Written on Flow's home
page, the value applies to every later editor load of that profile (2026-12-07 spike).
The CLI command is the only caller: the acceptance is the account owner's to give.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, TypeVar
from urllib.parse import urlsplit

import structlog

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports._common import raise_if_known_landing, safe_page_url
from gflow_cli.api.transports._mc_upload_consent import (
    VIDEO_CONSENT_KEY,
    read_video_consent,
    write_video_consent,
)
from gflow_cli.errors import ConfigurationError, UiSelectorDriftError

if TYPE_CHECKING:
    from pathlib import Path

log = structlog.get_logger(__name__)

FLOW_HOME = "https://flow.google.com/"
_FLOW_ORIGIN = "https://flow.google.com"
_SETTLE_MS = 10_000
_AT = "auth.accept_upload_terms"
_T = TypeVar("_T")


async def accept_video_upload_terms(profile_dir: Path, *, profile: str) -> bool:
    """Write ``"true"`` under Flow's key; ``False`` when it was already recorded.

    "Recorded" is returned only after a reload, with the page on flow.google.com and
    the key reading ``"true"``. An existing ``"true"`` is never rewritten or cleared.
    """
    # Headed by decision: headless persistence of the value is unmeasured.
    async with FlowApiClient(profile_dir=profile_dir, visibility=BrowserVisibility.HEADED) as c:
        page: Any = c.page
        await page.goto(FLOW_HOME, wait_until="domcontentloaded")
        await _check_origin(page)
        if await _on_flow(page, read_video_consent) == "true":
            return False
        await _on_flow(page, write_video_consent)
        await page.reload(wait_until="domcontentloaded")
        await _check_origin(page)
        value = await _on_flow(page, read_video_consent)
        if value != "true":
            raise UiSelectorDriftError(
                detail=(
                    f"Flow did not keep {VIDEO_CONSENT_KEY}='true' across a reload of its "
                    f"home page (read back: {value!r}); nothing was recorded"
                ),
            )
    log.info("upload_consent.recorded", profile=profile)
    return True


async def _check_origin(page: Any) -> None:
    """Raise unless the settled page is Flow's own origin."""
    try:
        await page.wait_for_load_state("networkidle", timeout=_SETTLE_MS)
    except Exception:  # noqa: BLE001 - a page that never idles is still classified below
        pass
    await raise_if_known_landing(page, requested=FLOW_HOME, at=_AT)
    url = str(page.url)
    parts = urlsplit(url)
    if f"{parts.scheme}://{parts.netloc}" != _FLOW_ORIGIN:
        raise ConfigurationError(
            detail=(
                f"opening {FLOW_HOME} landed on {safe_page_url(url)}; the video upload "
                "acceptance is recorded on flow.google.com only"
            ),
            remediation_hint=(
                "Check that this profile's account is served flow.google.com "
                "(`gflow doctor`), then run the command again."
            ),
        )


async def _on_flow(page: Any, op: Callable[[Any], Awaitable[_T]]) -> _T | None:
    """Run a key operation; a navigation in the middle goes through the origin check.

    ``None`` then means "unknown": before the write it leads to a write, and after the
    reload the read-back reports it as drift. Playwright's error is never surfaced raw.
    """
    try:
        return await op(page)
    except Exception as exc:
        if "Execution context was destroyed" not in str(exc):
            raise
        await _check_origin(page)
        return None
