"""flow.google.com's home walkthrough must not stop a project create (2026-12-16).

Flow opens a three-step tour on the home a few seconds after load until it is ended. Opening
it switches the home to the quick-flows tab, even from the projects tab, and its full-viewport
click shield takes the Projects tab click. Every create then ended in exit 23: either the tab
click was swallowed (``select_projects_tab`` ignores its timeout by design), or the tab was
already selected, nothing was clicked, and the tour took the New project button away while
the create waited for it.

``mark_home_walkthrough_seen`` keeps the tour from opening; the page guard skips it, through
its Skip button and never its Next button, if it opens anyway.

Real DOM: the reduced capture in ``tests/fixtures/home_walkthrough_page.html``, served at
Flow's origin by a route and driven by a headless Chromium. No account, network or credits;
skipped when Chromium is absent.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from gflow_cli.api.transports import _mc_common as mc
from gflow_cli.api.transports import _mc_page_guards as guards

if TYPE_CHECKING:  # pragma: no cover
    from playwright.async_api import Page, Route

_FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "home_walkthrough_page.html"
_TOUR = "flow-home-walkthrough-card"


async def _open_home(page: Page, *, tab: str = "quick", tour_delay_ms: int = 0) -> None:
    html = _FIXTURE.read_text(encoding="utf-8")

    async def serve(route: Route) -> None:
        await route.fulfill(body=html, content_type="text/html")

    await page.route("https://flow.google.com/**", serve)
    await page.goto(f"{mc.MIGRATED_ROOT_URL}?tab={tab}&tourDelay={tour_delay_ms}")


async def test_the_skip_selector_matches_only_the_skip_button(page: Page) -> None:
    await _open_home(page)
    await page.locator(guards.HOME_WALKTHROUGH_SKIP).wait_for()

    skip = page.locator(guards.HOME_WALKTHROUGH_SKIP)
    assert await skip.count() == 1
    assert await skip.get_attribute("id") == "skip"


async def test_the_tour_covers_the_projects_tab_without_the_guard(page: Page) -> None:
    await _open_home(page)
    await page.locator(guards.HOME_WALKTHROUGH_SKIP).wait_for()

    await mc.select_projects_tab(page, timeout_s=1)

    assert await page.locator(mc.NEW_PROJECT_BUTTON).count() == 0


async def test_the_guard_skips_the_tour_and_the_projects_tab_opens(page: Page) -> None:
    await _open_home(page)
    await page.locator(guards.HOME_WALKTHROUGH_SKIP).wait_for()
    await guards.guard_promo(page)

    await mc.select_projects_tab(page, timeout_s=5)

    await page.locator(mc.NEW_PROJECT_BUTTON).wait_for(state="visible", timeout=5000)
    assert await page.evaluate("window.tourLog") == ["open", "skip"]


async def test_a_tour_opening_over_the_projects_tab_takes_the_button_away(page: Page) -> None:
    # The second failure: the projects tab is already selected, so there is nothing to click,
    # and the tour switches the home away while the create waits for the button. The guard
    # skips the tour during that wait but cannot bring the projects tab back.
    # The test opens the tour itself: a timer could fire before the tab selection below.
    await _open_home(page, tab="projects", tour_delay_ms=600_000)
    await guards.guard_promo(page)
    await mc.select_projects_tab(page, timeout_s=1)
    assert await page.locator(mc.NEW_PROJECT_BUTTON).count() == 1

    await page.evaluate("openTour()")
    # Waiting on the card runs the handler and ends as soon as it has skipped the tour.
    await page.locator(_TOUR).wait_for(state="detached", timeout=10_000)

    assert await page.evaluate("window.tourLog") == ["open", "skip"]
    assert await page.locator(mc.NEW_PROJECT_BUTTON).count() == 0


async def test_a_tour_marked_seen_never_opens(page: Page) -> None:
    await guards.mark_home_walkthrough_seen(page)
    await _open_home(page, tab="projects", tour_delay_ms=300)

    await page.wait_for_timeout(800)

    assert await page.locator(_TOUR).count() == 0
    assert await page.locator(mc.NEW_PROJECT_BUTTON).is_visible()
    assert await page.evaluate(f"localStorage.getItem('{guards.HOME_WALKTHROUGH_SEEN_KEY}')") == (
        "true"
    )


async def test_a_shared_page_gets_one_seen_script() -> None:
    class _Page:
        scripts: list[str] = []

        async def add_init_script(self, script: str) -> None:
            self.scripts.append(script)

    shared = _Page()
    await guards.mark_home_walkthrough_seen(shared)  # type: ignore[arg-type]
    await guards.mark_home_walkthrough_seen(shared)  # type: ignore[arg-type]

    assert len(shared.scripts) == 1


async def test_the_seen_mark_writes_nothing_on_other_hosts(page: Page) -> None:
    await guards.mark_home_walkthrough_seen(page)

    async def serve(route: Route) -> None:
        await route.fulfill(body="<html><body>labs</body></html>", content_type="text/html")

    await page.route("https://labs.google/**", serve)
    await page.goto("https://labs.google/fx/tools/flow")

    assert (
        await page.evaluate(f"localStorage.getItem('{guards.HOME_WALKTHROUGH_SEEN_KEY}')") is None
    )


async def test_a_mark_that_cannot_install_is_logged(install_log_capture: Any) -> None:
    class _Closed:
        async def add_init_script(self, script: str) -> None:
            raise RuntimeError("page closed")

    await guards.mark_home_walkthrough_seen(_Closed())  # type: ignore[arg-type]

    assert any(
        e["event"] == "migrated.walkthrough_mark_failed" for e in install_log_capture.entries
    )
