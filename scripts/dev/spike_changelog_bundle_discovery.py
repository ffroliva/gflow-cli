"""Spike (#1800): can a cookieless client find the bundle that carries flow.google.com/changelogs?

The 2026-12-05 spike found the changelog entries inside one public
``/_/mss/boq-labs-ai-sandbox/_/js/`` bundle, by loading the page on a signed-in profile. A
watcher on hosted CI has no profile, so it must find that bundle from the cookieless shell, as
``scripts/canary/rpc_drift.py`` finds its descriptor bundle.

Arms, each a cookieless ``httpx`` GET, $0, no browser, no account:

* ``shell``: the cookieless shell's own ``/_/js/`` script URL, as served.
* ``features``: that URL with ``m=`` swapped for ``rpc_drift.FEATURE_MODULES``.
* ``changelogs``: the shell served for ``/changelogs`` (it redirects to ``/about`` on the client,
  but the server may still name other scripts).

For each fetched script: its length and how many ``changelog``-shaped markers it carries:
the known entry text ``MARKER`` and dates written as ``Month D, YYYY``.

Pre-registered reading:

* an arm's script carries ``MARKER`` -> the watcher fetches that URL, no profile needed.
* no arm carries it -> the entries live in a module the shell does not name; record the
  module list and look for the changelog module's name in the shell or base script next.
"""

from __future__ import annotations

import re
import sys
from urllib.parse import urljoin

import httpx

sys.path.insert(0, "scripts/canary")
import rpc_drift  # noqa: E402

#: Public entry text after the first date on /changelogs (the 2026-12-05 profile arm).
MARKER = "Easier asset management: undo,"
_DATE_RE = re.compile(
    r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
    r" \d{1,2}, 20\d\d"
)
_SCRIPTS_RE = re.compile(r'<script[^>]+src="([^"]+)"')


def scan(label: str, url: str, client: httpx.Client) -> None:
    resp = client.get(url)
    text = resp.text
    path = url.split("gstatic.com")[-1]
    print(
        f"{label}: {resp.status_code} len={len(text)} marker={MARKER in text} "
        f"dates={len(_DATE_RE.findall(text))} path={path[:160]}"
    )


def main() -> None:
    headers = {"User-Agent": rpc_drift.UA, "Accept-Language": "en-US,en;q=0.9"}
    with httpx.Client(headers=headers, follow_redirects=True, timeout=60) as client:
        for page in ("https://flow.google.com/", "https://flow.google.com/changelogs"):
            shell = client.get(page)
            srcs = [urljoin(page, s.replace("&amp;", "&")) for s in _SCRIPTS_RE.findall(shell.text)]
            js = [s for s in srcs if "/_/js/" in s]
            print(f"\n{page} -> {shell.status_code} scripts={len(srcs)} js={len(js)}")
            for i, src in enumerate(js):
                scan(f"  shell[{i}]", src, client)
            features = rpc_drift.bundle_url(shell.text, page)
            if features:
                scan("  features", features, client)


if __name__ == "__main__":
    main()
