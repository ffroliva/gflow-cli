r"""How does Flow Music count credits, and which billing routes exist? (#1539) Read-only, 0 credits.

Plan: docs/superpowers/plans/2026-12-05-audio-spikes/PLAN.md, Task 7 (credit debit).

    python scripts/dev/spike_flow_music_credits.py --profile denon82

Opens the profile headless under its ProfileLease at https://www.flowmusic.app/ so the page
renews its own session, takes the session from the profile's cookies (as the sign-in spike
does), then reads the billing routes with the bearer token from Python. It also lists every
`/__api/billing...` and `/__api/...credit...` path named in the JavaScript the page loaded.
Numbers are printed as they are; only JWT-looking strings and secret-named string fields are
redacted.

Pre-registered readings (2026-12-06, before the run):

| Observation | Reading |
|---|---|
| grant `amount / credits == 12`, `hours * 3600 == amount` | 1 credit = 12 s; `amount` is seconds |
| `tokens_remaining == credits_remaining * 12` | balance kept in seconds, shown as credits |
| a route lists debits per clip | the per-song debit is readable without spending |
| no debit history route | the per-song debit needs a before/after read around one song |
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

import httpx
from playwright.async_api import async_playwright

sys.path.insert(0, str(Path(__file__).parent))
from spike_flow_music_signin import _find_session  # noqa: E402

from gflow_cli.auth import profile_dir as resolve_profile_dir  # noqa: E402
from gflow_cli.browser_manager import channel_for_profile  # noqa: E402
from gflow_cli.profile_lease import ProfileLease  # noqa: E402

SITE = "https://www.flowmusic.app"
_SECRET_STR = re.compile(r"access_token|refresh_token|provider|secret|password|apikey|cookie", re.I)
_ROUTE = re.compile(r"/__api/[A-Za-z0-9_\-/${}.]*")


def scrub(value: Any, key: str = "") -> Any:
    if isinstance(value, dict):
        return {k: scrub(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, key) for v in value]
    if isinstance(value, str) and (
        _SECRET_STR.search(key) or (value.startswith("eyJ") and value.count(".") >= 2)
    ):
        return "<redacted>"
    return value


async def probe(profile: str) -> dict[str, Any]:
    profile_dir = resolve_profile_dir(profile)
    async with ProfileLease(profile_dir), async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            str(profile_dir),
            headless=True,
            channel=channel_for_profile(profile_dir),
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto(SITE)
            await page.wait_for_timeout(6000)
            found = await _find_session(context, page)
            scripts: list[str] = await page.evaluate(
                "() => performance.getEntriesByType('resource')"
                ".filter(e => e.initiatorType === 'script').map(e => e.name)"
            )
            routes: set[str] = set()
            for url in scripts:
                try:
                    text = await (await page.request.get(url)).text()
                except Exception:  # noqa: BLE001 - one unreadable chunk must not end the probe
                    continue
                routes.update(
                    r
                    for r in _ROUTE.findall(text)
                    if re.search(r"bill|credit|quota|usage|plan|price|subscri", r, re.I)
                )
        finally:
            await context.close()
    if found is None:
        return {"session": None}
    session = found[1]
    out: dict[str, Any] = {"billing_routes_in_js": sorted(routes)}
    headers = {"Authorization": f"Bearer {session['access_token']}"}
    with httpx.Client(timeout=30) as client:
        for path in ("/__api/billing/credits", "/__api/billing/subscription"):
            reply = client.get(SITE + path, headers=headers)
            try:
                body: Any = reply.json()
            except ValueError:
                body = reply.text[:300]
            out[path] = {"status": reply.status_code, "body": scrub(body)}
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", required=True)
    args = parser.parse_args()
    print(json.dumps(asyncio.run(probe(args.profile)), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
