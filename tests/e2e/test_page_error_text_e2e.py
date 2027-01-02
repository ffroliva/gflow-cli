"""A click that the page prevents must not put a signed link into the error (real Chromium).

Cost: zero. The page is local and its requests are aborted: no Google, no profile. Values are
made up.
"""

from __future__ import annotations

import pytest

from gflow_cli.engine_guard import async_playwright

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_auth]

_SIGNATURE = "FAKESIGNATURE12345"
_LINK = f"https://storage.googleapis.com/a/b.jpg?Expires=1&Signature={_SIGNATURE}"


async def test_a_covered_button_does_not_quote_the_link_over_it() -> None:
    cover = "position:fixed;inset:0;width:100%;height:100%"
    page_html = f'<button id="b">Go</button><img src="{_LINK}" style="{cover}">'
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page()
        await page.route("**/*", lambda route: route.abort())
        await page.set_content(page_html, wait_until="commit")
        with pytest.raises(Exception) as covered:
            await page.click("#b", timeout=1500)
        await page.set_content(page_html * 2, wait_until="commit")
        with pytest.raises(Exception) as ambiguous:
            await page.locator("img").click(timeout=1500)
        await page.unroute("**/*")
        await page.route("**/*", lambda route: route.fulfill(body="<p>Opened</p>"))
        with pytest.raises(Exception) as elsewhere:
            async with page.expect_navigation(url="**/never", timeout=1500):
                await page.goto(_LINK)
        await browser.close()
    assert "intercepts pointer events" in str(covered.value)
    assert "strict mode violation" in str(ambiguous.value)
    assert _SIGNATURE not in str(covered.value)
    assert _SIGNATURE not in str(ambiguous.value)
    assert "navigated to" in str(elsewhere.value)
    assert _SIGNATURE not in str(elsewhere.value)


async def test_an_asb_image_link_stays_out_of_the_error() -> None:
    """GHSA-pwg7-8jv5-fv5w: the covering image and the frame picker's own selector."""
    cover = "position:fixed;inset:0;width:100%;height:100%"
    page_html = (
        '<button id="b">Go</button>'
        f'<img src="https://flow.google.com/asb/FAKEASBCOVER=s512-rw" style="{cover}">'
    )
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        page = await browser.new_page()
        await page.route("**/*", lambda route: route.abort())
        await page.set_content(page_html, wait_until="commit")
        with pytest.raises(Exception) as covered:
            await page.click("#b", timeout=1500)
        with pytest.raises(Exception) as missing:
            await page.click("img[src$='/asb/FAKEASBSELECTOR']", timeout=1500)
        await browser.close()
    assert "intercepts pointer events" in str(covered.value)
    assert "Timeout" in str(missing.value)
    assert "FAKEASBCOVER" not in str(covered.value)
    assert "FAKEASBSELECTOR" not in str(missing.value)
