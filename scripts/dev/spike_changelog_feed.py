"""Spike ($0): where do flow.google.com/changelogs entries come from, and can they be read
without a profile or a browser?

Question: the wire observatory (#1229 Phase 2) wants to diff Flow's public changelog every
night. The page answers 200 with a 172 KB Angular shell whose HTML holds no entry text, so the
entries arrive some other way. Which request carries them, and does it need cookies?

Method: bundled Chromium, headless, a fresh context (no profile, no cookies). Load
``https://flow.google.com/changelogs``, wait for the network to settle, then record:

* every request: method, host, path, ``rpcids`` query value (batchexecute), status, content type;
* for each response body that is JSON, ``batchexecute`` or JS: whether it contains a marker
  string taken from the RENDERED page (the first entry's heading), so the carrier is found by
  content rather than guessed;
* the rendered entries: count of dated headings and the first three heading texts (public text).

Then, without a browser, replay the carrier request with ``httpx`` and no cookies.

Pre-registered readings (written before the run):

* A batchexecute response carries the marker, and the cookieless httpx replay returns the same
  marker -> "cookieless RPC feed": the observatory reads it with httpx (rpcid recorded).
* A JS bundle (``/_/js/``) carries the marker -> "entries ship in the bundle": the observatory
  reads the bundle like ``scripts/canary/rpc_drift.py`` does.
* The marker appears only after login, or the page renders no entries in a cookieless context
  -> "needs a session": the observatory reads it on the canary's profile instead.
* No captured body carries the marker -> "carrier not found": record the request list, nothing
  is concluded about absence (a selector or marker miss is evidence about the method).

Nothing private is printed: no cookies are present, and only public page text and request
paths are shown.

Usage:
    uv run python scripts/dev/spike_changelog_feed.py
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from urllib.parse import parse_qs, urlparse

import httpx
from playwright.async_api import async_playwright

URL = "https://flow.google.com/changelogs"
_TEXTY = ("json", "javascript", "text/plain", "text/html", "x-protobuf")


async def main(profile: str | None) -> None:
    records: list[dict[str, str]] = []
    bodies: dict[str, str] = {}

    from gflow_cli.config import get_settings  # noqa: PLC0415
    from gflow_cli.profile_lease import ProfileLease  # noqa: PLC0415

    profile_dir = get_settings().profile_subdir(profile) if profile else None
    # The profile arm holds the profile's lease, so a second session gets ProfileLockedError.
    lease = ProfileLease(profile_dir) if profile_dir else contextlib.nullcontext()
    async with lease, async_playwright() as pw:
        if profile_dir:
            # Profile arm: the session the canary would hold. Headless real Chrome on the
            # gflow profile dir.
            context = await pw.chromium.launch_persistent_context(
                str(profile_dir),
                channel="chrome",
                headless=True,
                locale="en-US",
            )
            browser = None
        else:
            browser = await pw.chromium.launch(headless=True)
            context = await browser.new_context(locale="en-US")
        page = await context.new_page()

        async def on_response(resp) -> None:  # noqa: ANN001 - playwright Response
            url = resp.url
            parsed = urlparse(url)
            ctype = resp.headers.get("content-type", "")
            rpc = parse_qs(parsed.query).get("rpcids", [""])[0]
            rec = {
                "method": resp.request.method,
                "host": parsed.netloc,
                "path": parsed.path[:90],
                "rpcids": rpc,
                "status": str(resp.status),
                "ctype": ctype.split(";")[0],
            }
            records.append(rec)
            if any(t in ctype for t in _TEXTY):
                try:
                    bodies[url] = await resp.text()
                except Exception:  # noqa: BLE001 - redirects/evicted bodies are fine to skip
                    pass

        page.on("response", on_response)
        await page.goto(URL, wait_until="networkidle", timeout=60_000)
        await page.wait_for_timeout(3000)
        final_url = page.url
        headings = await page.eval_on_selector_all(
            "h1, h2, h3, h4",
            "els => els.map(e => e.innerText.trim()).filter(t => t.length > 0)",
        )
        body_text = await page.inner_text("body")
        await (browser.close() if browser else context.close())

    dated = re.findall(r"\b\d{1,2}/\d{1,2}/20\d\d\b", body_text)
    print(f"final_url={final_url}")
    print(f"rendered headings={len(headings)} first={headings[:6]}")
    print(f"dated tokens in rendered text={len(dated)} first={dated[:5]}")

    print("\n== requests (non-static)")
    for r in records:
        if any(r["path"].endswith(x) for x in (".woff2", ".png", ".svg", ".ico", ".css")):
            continue
        print(
            f"{r['status']} {r['method']} {r['host']}{r['path']} "
            f"rpcids={r['rpcids'] or '-'} {r['ctype']}"
        )

    # Marker: entry text next to a date, never page chrome ("Google Flow" matched every bundle
    # on the first run and proved nothing). Take the 30 characters after the first date token.
    marker = ""
    if dated:
        tail = body_text.split(dated[0], 1)[1].strip()
        marker = tail.splitlines()[0][:30] if tail else ""
    print(f"\nmarker={marker!r}")
    carriers = [u for u, b in bodies.items() if marker and marker in b]
    print(f"carriers containing marker={len(carriers)}")
    for u in carriers:
        p = urlparse(u)
        rpc = parse_qs(p.query).get("rpcids", [""])[0]
        print(f"  {p.netloc}{p.path[:90]} rpcids={rpc or '-'} len={len(bodies[u])}")

    # Cookieless replay of GET carriers (a batchexecute POST needs its f.req; reported, not sent).
    for u in carriers:
        if "batchexecute" in u:
            print(f"  replay skipped (POST with f.req): {urlparse(u).path}")
            continue
        async with httpx.AsyncClient(follow_redirects=False, timeout=30) as client:
            resp = await client.get(u)
        print(
            f"  cookieless httpx GET {urlparse(u).path[:60]} -> {resp.status_code} "
            f"marker_present={marker in resp.text}"
        )


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", default=None, help="gflow profile for the session arm")
    asyncio.run(main(ap.parse_args().profile))
