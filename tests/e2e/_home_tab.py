"""Put a profile on flow.google.com's quick-flows home tab, as a user who last viewed it has it.

Flow remembers the home page's selected tab between visits, and renders the projects grid (with
its New project button) for the projects tab only. A profile that has once shown the grid keeps
opening on it, so a run of the project-create path proves nothing about the other tab unless the
test first puts the profile there. The tab pill is a ``button[role=tab]`` carrying a ligature
(``spark`` / ``grid_view``), selected when ``aria-selected="true"``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from gflow_cli.api.transports import migrated_composer as mc
from gflow_cli.auth.strategies import async_playwright
from gflow_cli.browser_manager import channel_for_profile, ensure_profile_engine_compatible
from gflow_cli.config import BrowserEngine
from gflow_cli.profile_lease import ProfileLease

QUICK_FLOWS_TAB = "flow-home-page button[role='tab']:has(mat-icon:text-is('spark'))"
#: Where Flow records that the home walkthrough was shown and ended (measured 2026-12-16).
WALKTHROUGH_SEEN_KEY = "flow-home-walkthrough-seen"
WALKTHROUGH_BUTTON = "flow-home-walkthrough-card .walkthrough-actions button"


async def _open_home(
    pw: Any, profile_dir: Path, *, select: bool, forget_walkthrough: bool = False
) -> None:
    """Open the profile in a new session, select the tab when asked, and check what it shows.

    ``forget_walkthrough`` drops Flow's record of the home walkthrough, then reloads and waits
    for the tour, which Flow opens over the quick-flows tab a few seconds after load."""
    channel = channel_for_profile(profile_dir)
    # As the CLI's own launch does, against the engine this helper launches: Playwright's,
    # whatever GFLOW_CLI_BROWSER_ENGINE selects for the command under test.
    ensure_profile_engine_compatible(profile_dir, channel, engine=BrowserEngine.PLAYWRIGHT)
    ctx = await pw.chromium.launch_persistent_context(
        str(profile_dir),
        channel=channel,
        headless=True,
        args=["--password-store=basic"],
    )
    try:
        page = await ctx.new_page()
        await page.goto(mc.MIGRATED_ROOT_URL, wait_until="domcontentloaded", timeout=60_000)
        tab = page.locator(QUICK_FLOWS_TAB).first
        await tab.wait_for(state="visible", timeout=45_000)
        if select and await tab.get_attribute("aria-selected") != "true":
            await tab.click(timeout=15_000)
        await page.wait_for_timeout(2_000)
        if forget_walkthrough:
            await page.evaluate(f"() => localStorage.removeItem('{WALKTHROUGH_SEEN_KEY}')")
            await page.reload(wait_until="domcontentloaded", timeout=60_000)
            await page.locator(WALKTHROUGH_BUTTON).first.wait_for(state="visible", timeout=45_000)
        assert await tab.get_attribute("aria-selected") == "true"
        assert await page.locator(mc.NEW_PROJECT_BUTTON).count() == 0, (
            "the quick-flows tab is selected but Flow still renders the New project button"
        )
    finally:
        await ctx.close()


async def show_quick_flows_tab(profile_dir: Path) -> None:
    """Select the quick-flows tab, then reopen the profile and check a new session starts on it.

    The second session is what the command under test gets: a selection Flow did not persist
    would leave that command on the projects grid and make the test pass without the tab path.
    Holds the profile lease while it works and releases it before returning, so the command
    under test can take the profile next."""
    async with ProfileLease(profile_dir), async_playwright() as pw:
        await _open_home(pw, profile_dir, select=True)
        await _open_home(pw, profile_dir, select=False)


async def show_home_walkthrough(profile_dir: Path) -> None:
    """Put the profile where Flow's home walkthrough opens: the quick-flows tab, the tour unseen.

    Flow records the tour in localStorage once it ends and opens it only over the quick-flows
    tab, so a profile that has skipped it once never meets it again. The tour is left open when
    this returns, and Flow shows it again to the command under test, since it was never ended.
    Holds the profile lease while it works and releases it before returning."""
    async with ProfileLease(profile_dir), async_playwright() as pw:
        await _open_home(pw, profile_dir, select=True, forget_walkthrough=True)
