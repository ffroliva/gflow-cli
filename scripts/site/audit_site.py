"""Audit every page of a built site: WCAG 2.2 A to AAA with axe-core, and the basics of SEO.

    python scripts/site/audit_site.py http://127.0.0.1:8000/gflow-cli/ --axe axe.min.js

Pages come from ``sitemap.xml`` and ``docs/sitemap.xml`` under the address. A page with a colour
scheme switch is checked in both schemes. Exit 1 lists every problem. An automated check covers
only part of WCAG: a clean run is not a conformance claim.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import urlopen

SITEMAPS = ("sitemap.xml", "docs/sitemap.xml")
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
_SCHEMES = "() => document.body.dataset.mdColorScheme ? ['default', 'slate'] : [null]"
_AXE = """async ([scheme, optIn]) => {
  if (scheme) document.body.dataset.mdColorScheme = scheme;
  await new Promise(done => setTimeout(done, 150));
  const rules = Object.fromEntries(optIn.map(id => [id, { enabled: true }]));
  const { violations } = await axe.run(document, { rules });
  return violations.filter(v => v.tags.some(tag => tag.startsWith('wcag')))
    .map(v => `${v.id} x${v.nodes.length}: ${v.nodes[0].target.join(' ')}`);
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
        try:
            with urlopen(urljoin(base, name), timeout=30) as answer:  # noqa: S310 - own site
                paths.update(page_paths(answer.read().decode()))
        except HTTPError as exc:
            if exc.code != 404:
                raise
    return [urljoin(base, path) for path in sorted(paths)]


def _audit(urls: list[str], axe: Path) -> Iterator[tuple[str, str]]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(reduced_motion="reduce")
        for url in urls:
            answer = page.goto(url)
            if answer is None or not answer.ok:
                yield url, "does not open"
                continue
            page.wait_for_timeout(300)  # the theme finishes the page after load
            yield from ((url, problem) for problem in seo_problems(page.evaluate(_FACTS)))
            page.add_script_tag(path=axe)
            for scheme in page.evaluate(_SCHEMES):
                for problem in page.evaluate(_AXE, [scheme, _OPT_IN]):
                    yield url, f"{scheme or 'page'}: {problem}"
        browser.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="The site's address, with the trailing slash.")
    parser.add_argument("--axe", type=Path, required=True, help="axe-core's axe.min.js.")
    args = parser.parse_args()
    urls = _pages(args.base)
    if not urls:
        print("no page found in the sitemaps", file=sys.stderr)
        return 1
    problems = list(_audit(urls, args.axe))
    for url, problem in problems:
        print(f"{url}  {problem}")
    print(f"{len(urls)} pages, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
