"""Audit every page of a built site: WCAG 2.2 A to AAA and best practices
with axe-core, and the basics of SEO.

    python scripts/site/audit_site.py http://127.0.0.1:8000/gflow-cli/ --axe axe.min.js

Pages come from ``sitemap.xml`` and ``docs/sitemap.xml`` under the address. Every page is
checked in the light and the dark scheme. Exit 1 lists every problem. An automated check covers
only part of WCAG: a clean run is not a conformance claim.
"""

from __future__ import annotations

import argparse
import asyncio
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Literal
from urllib.parse import urljoin, urlsplit
from urllib.request import urlopen

SITEMAPS = ("sitemap.xml", "docs/sitemap.xml")
# Published, but in no sitemap.
UNLISTED = ("docs/404.html", "docs/onboarding-mockup.html")
DESCRIPTION = range(50, 171)
# axe leaves these off unless asked
_OPT_IN = (
    "color-contrast-enhanced",
    "identical-links-same-purpose",
    "meta-refresh-no-exceptions",
    "target-size",
)
_FACTS = """() => ({
  title: document.title,
  description: document.querySelector('meta[name=description]')?.content ?? '',
  canonical: document.querySelector('link[rel=canonical]')?.href ?? '',
  image: document.querySelector('meta[property="og:image"]')?.content ?? '',
  h1: document.querySelectorAll('h1').length,
})"""
# The documentation theme names its scheme on an element; other pages follow the browser.
_SCHEMES: dict[Literal["light", "dark"], str] = {"light": "default", "dark": "slate"}
# Some text is transparent until it is scrolled into view, and axe skips transparent text.
_REVEAL = """async () => {
  for (let y = 0; y < document.body.scrollHeight; y += innerHeight / 2) {
    scrollTo({ top: y, behavior: 'instant' });
    await new Promise(done => setTimeout(done, 60));
  }
  await new Promise(done => setTimeout(done, 700));
}"""
_PLAIN = "*, *::before, *::after { background-image: none !important; }"
_AXE = """async ([scheme, optIn]) => {
  const themed = document.querySelector('[data-md-color-scheme]');
  if (themed) themed.dataset.mdColorScheme = scheme;
  await new Promise(done => setTimeout(done, 150));
  const rules = Object.fromEntries(optIn.map(id => [id, { enabled: true }]));
  const { violations } = await axe.run(document, { rules });
  return violations.map(v => `${v.id} x${v.nodes.length}: ${v.nodes[0].target.join(' ')}`);
}"""


def seo_problems(facts: dict[str, str | int]) -> list[str]:
    """What a search result or a shared link would miss on this page."""
    found = [f"no {name}" for name in ("title", "canonical", "image") if not facts[name]]
    if len(str(facts["description"])) not in DESCRIPTION:
        found.append(f"description of {len(str(facts['description']))} characters")
    if facts["h1"] != 1:
        found.append(f"{facts['h1']} h1 headings")
    return found


def page_paths(sitemap: str) -> list[str]:
    """The path of every HTML page a sitemap lists."""
    paths = [urlsplit(loc).path for loc in re.findall(r"<loc>\s*(.*?)\s*</loc>", sitemap)]
    return [path for path in paths if path.endswith(("/", ".html"))]


def _pages(base: str) -> list[str]:
    paths: set[str] = set()
    for name in SITEMAPS:
        with urlopen(urljoin(base, name), timeout=30) as answer:  # noqa: S310 - own site
            found = page_paths(answer.read().decode())
        if not found:
            raise SystemExit(f"{name} lists no page")
        paths.update(found)
    return [urljoin(base, path) for path in (*sorted(paths), *UNLISTED)]


def _audit(urls: list[str], axe: Path) -> Iterator[tuple[str, str]]:
    from playwright.async_api import Browser, async_playwright

    async def audit_scheme(
        browser: Browser, browser_scheme: Literal["light", "dark"], theme_scheme: str
    ) -> list[tuple[str, str]]:
        context = await browser.new_context(color_scheme=browser_scheme, reduced_motion="reduce")
        found: list[tuple[str, str]] = []
        try:
            page = await context.new_page()
            for url in urls:
                answer = await page.goto(url)
                if answer is None or not answer.ok:
                    found.append((url, "does not open"))
                    continue
                await page.wait_for_timeout(300)  # the theme finishes the page after load
                # No search result shows an error page.
                if browser_scheme == "light" and not url.endswith("/404.html"):
                    for problem in seo_problems(await page.evaluate(_FACTS)):
                        found.append((url, problem))
                await page.evaluate(_REVEAL)
                # axe cannot decide the contrast of text over a gradient or an image.
                await page.add_style_tag(content=_PLAIN)
                await page.add_script_tag(path=axe)
                for problem in await page.evaluate(_AXE, [theme_scheme, _OPT_IN]):
                    found.append((url, f"{browser_scheme}: {problem}"))
        finally:
            await context.close()
        return found

    async def audit() -> list[tuple[str, str]]:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                results = await asyncio.gather(
                    *(
                        audit_scheme(browser, browser_scheme, theme_scheme)
                        for browser_scheme, theme_scheme in _SCHEMES.items()
                    ),
                    return_exceptions=True,
                )
            finally:
                await browser.close()
        found: list[tuple[str, str]] = []
        for result in results:
            if isinstance(result, BaseException):
                raise result
            found.extend(result)
        return found

    yield from asyncio.run(audit())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="The site's address, with the trailing slash.")
    parser.add_argument("--axe", type=Path, required=True, help="axe-core's axe.min.js.")
    args = parser.parse_args()
    urls = _pages(args.base)
    problems = list(_audit(urls, args.axe))
    for url, problem in problems:
        print(f"{url}  {problem}")
    print(f"{len(urls)} pages, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
