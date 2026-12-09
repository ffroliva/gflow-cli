r"""Can a gflow profile's Google session sign in to Flow Music, and is the session usable without
the browser? (#1539) $0. Plan: docs/superpowers/plans/2026-12-05-audio-spikes/PLAN.md, Task 5.

    python scripts/dev/spike_flow_music_signin.py --profile denon82 [--fresh]

Opens the profile's Chrome headed under its ProfileLease and loads https://www.flowmusic.app/.
A human clicks "Sign in with Google" once; the script only watches. It records main-frame
navigations (host and path, never the query), the time spent on Google's pages, and the
`sb.flowmusic.app` and `/__api/` requests (method, path, status). When a Supabase session
appears (localStorage or cookie `sb-*-auth-token`), it records the session's shape, closes the
browser, and then, outside any browser:

  1. GET sb.flowmusic.app/auth/v1/user with the access token        (is it a plain bearer?)
  2. GET /__api/billing/credits and /__api/models, once with the token as a bearer and once
     with the site's cookies                                         (how /__api/ authenticates)
  3. POST sb.flowmusic.app/auth/v1/token?grant_type=refresh_token    (renewal without a browser)

Step 3 rotates the refresh token, so the browser's stored session may stop working afterwards.
`--fresh` first clears the profile's flowmusic.app cookies and storage, to time a repeat
sign-in. No token, cookie value or API key is written or printed: only status codes, lifetimes,
booleans and top-level JSON keys, to scripts/dev/_spike_out/.

Pre-registered readings (2026-12-05, before the run):

| Observation | Reading |
|---|---|
| first sign-in shows a consent screen | expected once per Google account |
| `--fresh` sign-in leaves Google's pages in under 3 s with no click | silent re-sign-in |
| step 1 is 200 | the access token is a plain bearer outside the browser |
| step 2 is 200 with a bearer | /__api/ is REST with a bearer token |
| step 2 is 200 only with cookies | /__api/ reads the session cookie; the client sends cookies |
| step 2 is 401/403 both ways | settles nothing: the routes may be wrong; Task 7 captures them |
| step 3 is 200 with a new refresh token | renewal needs no browser |
| rotated session written back reads again, token gets 200 | gflow can keep it in the profile |
| written-back session does not read again | the site rewrote or rejected it |
| no session within the wait | unmeasured; say where the flow stopped |
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx
from playwright.async_api import BrowserContext, Page, Request, Response, async_playwright
from playwright.async_api import Error as PlaywrightError

from gflow_cli.auth import profile_dir as resolve_profile_dir
from gflow_cli.browser_manager import channel_for_profile
from gflow_cli.profile_lease import ProfileLease

SITE = "https://www.flowmusic.app"
SUPABASE = "https://sb.flowmusic.app"
OUT = Path(__file__).parent / "_spike_out"
WAIT_S = 300
_API_READS = ("/__api/billing/credits", "/__api/models")
_DIAG: dict[str, Any] = {}  # why decoding failed: shapes only, never values


def _where(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.netloc}{parts.path}"


def _decode_session(raw: str) -> dict[str, Any] | None:
    raw = unquote(raw)
    if raw.startswith("base64-"):  # @supabase/ssr cookie format: base64url, unpadded
        body = raw[len("base64-") :]
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode("utf-8", "replace")
    try:
        data = json.loads(raw)
    except ValueError as exc:
        _DIAG["json_error"] = f"{type(exc).__name__} at {getattr(exc, 'pos', '?')}"
        return None
    _DIAG["json_type"] = type(data).__name__
    _DIAG["json_keys"] = sorted(data)[:12] if isinstance(data, dict) else None
    if isinstance(data, list) and data and isinstance(data[0], str):  # older array form
        return {"access_token": data[0], "refresh_token": data[1] if len(data) > 1 else None}
    return data if isinstance(data, dict) and "access_token" in data else None


async def _find_session(context: BrowserContext, page: Page) -> tuple[str, dict[str, Any]] | None:
    try:
        stored: dict[str, str] = await page.evaluate(
            "() => Object.fromEntries(Object.entries(localStorage)"
            ".filter(([k, v]) => /auth-token/.test(k) || /access_token/.test(v)))"
        )
    except Exception:  # noqa: BLE001 - mid-navigation; try again next poll
        stored = {}
    for value in stored.values():
        session = _decode_session(value)
        if session:
            return "localStorage", session
    cookies = [c for c in await context.cookies() if "flowmusic" in c.get("domain", "")]
    groups: dict[str, list[Any]] = {}
    for c in cookies:
        if "auth-token" in c.get("name", ""):
            groups.setdefault(c.get("name", "").split(".")[0], []).append(c)
    for chunks in groups.values():
        chunks.sort(key=lambda c: c.get("name", ""))
        joined = "".join(c.get("value", "") for c in chunks)
        _DIAG["cookie"] = {"chunks": len(chunks), "length": len(joined), "prefix": joined[:7]}
        session = _decode_session(joined)
        if session:
            return "cookie", session
    return None


async def _me_shape(page: Page) -> dict[str, Any]:
    """The in-page /__api/users/me reply as status plus top-level keys, never values."""
    try:
        shape: dict[str, Any] = await page.evaluate(
            """async () => {
                const r = await fetch('/__api/users/me', {credentials: 'include'});
                let keys = null;
                try { const b = await r.json(); keys = b && typeof b === 'object'
                    ? Object.keys(b).sort() : typeof b; } catch (e) {}
                return {status: r.status, keys};
            }"""
        )
    except PlaywrightError:
        return {"status": None, "keys": None, "signed_in": False}
    keys = shape.get("keys") or []
    shape["signed_in"] = shape.get("status") == 200 and isinstance(keys, list) and len(keys) > 2
    return shape


async def _inventory(context: BrowserContext, page: Page) -> dict[str, Any]:
    """Names only, never values: where could the session live?"""
    try:
        keys = await page.evaluate("() => [Object.keys(localStorage), Object.keys(sessionStorage)]")
        dbs = await page.evaluate("async () => (await indexedDB.databases()).map(d => d.name)")
    except Exception:  # noqa: BLE001 - recorded as unknown
        keys, dbs = [[], []], []
    cookies = [
        {"domain": c.get("domain"), "name": c.get("name"), "httpOnly": c.get("httpOnly")}
        for c in await context.cookies()
        if "flowmusic" in c.get("domain", "")
    ]
    return {
        "localStorage": keys[0],
        "sessionStorage": keys[1],
        "indexedDB": dbs,
        "cookies": cookies,
    }


async def _clear_site(context: BrowserContext, page: Page) -> None:
    for domain in ("www.flowmusic.app", ".flowmusic.app", "flowmusic.app", "sb.flowmusic.app"):
        await context.clear_cookies(domain=domain)
    await page.goto(SITE)
    await page.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")


def _top_keys(reply: httpx.Response) -> list[str] | str:
    try:
        body = reply.json()
    except ValueError:
        return reply.headers.get("content-type", "")
    return sorted(body)[:20] if isinstance(body, dict) else type(body).__name__


async def watch(profile: str, *, fresh: bool, rotate: bool, wait_s: int = WAIT_S) -> dict[str, Any]:
    profile_dir = resolve_profile_dir(profile)
    record: dict[str, Any] = {"profile_role": "probe", "fresh": fresh, "navigations": []}
    api_calls: list[dict[str, Any]] = []
    secrets: dict[str, str] = {}
    started = time.monotonic()

    def on_request(request: Request) -> None:
        if request.url.startswith(SUPABASE) and "apikey" in request.headers:
            secrets["apikey"] = request.headers["apikey"]

    async def on_response(response: Response) -> None:
        url = response.url
        if url.startswith(SUPABASE) or "/__api/" in url:
            api_calls.append(
                {
                    "t": round(time.monotonic() - started, 2),
                    "method": response.request.method,
                    "where": _where(url),
                    "status": response.status,
                }
            )

    async with ProfileLease(profile_dir), async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            str(profile_dir),
            headless=False,
            channel=channel_for_profile(profile_dir),
            args=["--disable-blink-features=AutomationControlled", "--window-position=0,0"],
        )
        context.on("request", on_request)  # context-wide: sign-in may run in a popup
        context.on("response", on_response)

        def track(tab: Page) -> None:
            tab.on(
                "framenavigated",
                lambda frame: (
                    record["navigations"].append(
                        {"t": round(time.monotonic() - started, 2), "where": _where(frame.url)}
                    )
                    if frame == tab.main_frame
                    else None
                ),
            )

        context.on("page", track)
        page = context.pages[0] if context.pages else await context.new_page()
        track(page)
        if fresh:
            await _clear_site(context, page)
        await page.goto(SITE)
        found = await _find_session(context, page)
        record["already_signed_in"] = found is not None
        before = {
            c.get("name") for c in await context.cookies() if "flowmusic" in c.get("domain", "")
        }
        record["inventory_before"] = await _inventory(context, page)
        me_before = await _me_shape(page)
        record["users_me_before"] = me_before
        print("Click 'Sign in with Google' in the browser window.", flush=True)
        deadline = time.monotonic() + wait_s
        new_names: set[Any] = set()
        site_cookies: list[Any] = []
        try:
            while found is None and not new_names and time.monotonic() < deadline:
                if me_before.get("signed_in"):
                    break
                await asyncio.sleep(2)
                now_shape = await _me_shape(page)
                # status None is the failure fallback (e.g. navigation), not a completed sign-in
                if now_shape.get("status") is not None and now_shape != me_before:
                    break
                found = await _find_session(context, page)
                now = {
                    c.get("name")
                    for c in await context.cookies()
                    if "flowmusic" in c.get("domain", "")
                }
                new_names = now - before
            await asyncio.sleep(5)  # let the post-sign-in redirects settle
            found = found or await _find_session(context, page)
            record["users_me_after"] = await _me_shape(page)
            record["storage_inventory"] = await _inventory(context, page)
            site_cookies = await context.cookies(SITE)
            await context.close()
        except PlaywrightError as exc:  # window closed by hand: keep what was observed
            record["browser_closed_early"] = type(exc).__name__
        record["new_cookie_names"] = sorted(str(n) for n in new_names)

    record["api_calls"] = api_calls
    record["decode_diag"] = _DIAG
    google = [n for n in record["navigations"] if "google.com" in n["where"]]
    record["google_pages"] = [n["where"] for n in google]
    if google:
        after = [n["t"] for n in record["navigations"] if n["t"] > google[-1]["t"]]
        record["seconds_on_google"] = round(
            (after[0] if after else google[-1]["t"]) - google[0]["t"], 2
        )
    if found is None:
        record["session"] = None
        if site_cookies:  # server-side session: test the cookies alone, outside the browser
            jar = "; ".join(f"{c.get('name')}={c.get('value')}" for c in site_cookies)
            with httpx.Client(timeout=30) as client:
                record["api_reads"] = [
                    {"path": p, "mode": "cookie", "status": r.status_code, "keys": _top_keys(r)}
                    for p in ("/__api/users/me", *_API_READS)
                    for r in [client.get(f"{SITE}{p}", headers={"Cookie": jar})]
                ]
        return record

    store, session = found
    access = str(session.get("access_token", ""))
    refresh = session.get("refresh_token")
    record["session"] = {
        "store": store,
        "expires_in": session.get("expires_in"),
        "expires_at": session.get("expires_at"),
        "token_type": session.get("token_type"),
        "has_refresh_token": bool(refresh),
        "provider": (session.get("user") or {}).get("app_metadata", {}).get("provider"),
    }
    apikey = secrets.get("apikey", "")
    bearer = {"Authorization": f"Bearer {access}"}
    cookie_header = "; ".join(f"{c['name']}={c['value']}" for c in site_cookies)
    with httpx.Client(timeout=30) as client:
        user = client.get(f"{SUPABASE}/auth/v1/user", headers={**bearer, "apikey": apikey})
        record["auth_user"] = {"status": user.status_code, "apikey_seen": bool(apikey)}
        reads: list[dict[str, Any]] = []
        for path in _API_READS:
            for mode, headers in (("bearer", bearer), ("cookie", {"Cookie": cookie_header})):
                reply = client.get(f"{SITE}{path}", headers=headers)
                reads.append(
                    {
                        "path": path,
                        "mode": mode,
                        "status": reply.status_code,
                        "keys": _top_keys(reply),
                    }
                )
        record["api_reads"] = reads
        if rotate and refresh and apikey:  # rotates the token: opt in with --refresh
            renewed = client.post(
                f"{SUPABASE}/auth/v1/token",
                params={"grant_type": "refresh_token"},
                headers={"apikey": apikey},
                json={"refresh_token": refresh},
            )
            body = renewed.json() if renewed.status_code == 200 else {}
            record["refresh"] = {
                "status": renewed.status_code,
                "expires_in": body.get("expires_in"),
                "rotated": bool(body.get("refresh_token")) and body.get("refresh_token") != refresh,
                "new_access_differs": bool(body.get("access_token"))
                and body.get("access_token") != access,
                "returned_keys": sorted(body)[:12],
                "error": None if renewed.status_code == 200 else renewed.text[:200],
            }
            if renewed.status_code == 200 and store == "cookie":
                record["write_back"] = await _write_back(
                    profile_dir, {**session, **body}, site_cookies
                )
    return record


_CHUNK = 3180  # @supabase/ssr's cookie chunk size


async def _write_back(
    profile_dir: Path, session: dict[str, Any], old_cookies: list[Any]
) -> dict[str, Any]:
    """Store the rotated session in the profile the way the site does, then read it back."""
    chunks_old = sorted(
        (c for c in old_cookies if "auth-token" in c.get("name", "")),
        key=lambda c: c.get("name", ""),
    )
    base = chunks_old[0]
    stem = str(base.get("name", "")).split(".")[0]
    encoded = "base64-" + base64.urlsafe_b64encode(
        json.dumps(session, separators=(",", ":")).encode()
    ).decode().rstrip("=")
    parts = [encoded[i : i + _CHUNK] for i in range(0, len(encoded), _CHUNK)]
    keep = ("domain", "path", "expires", "httpOnly", "secure", "sameSite")
    async with ProfileLease(profile_dir), async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            str(profile_dir), headless=True, channel=channel_for_profile(profile_dir)
        )
        for c in chunks_old:
            await context.clear_cookies(name=c.get("name"), domain=c.get("domain"))
        await context.add_cookies(
            [
                {"name": f"{stem}.{i}", "value": part, **{k: base[k] for k in keep if k in base}}
                for i, part in enumerate(parts)
            ]
        )
        page = context.pages[0] if context.pages else await context.new_page()
        await page.goto(SITE)
        await asyncio.sleep(3)
        reread = await _find_session(context, page)
        await context.close()
    if reread is None:
        return {"chunks": len(parts), "reread": False}
    fresh_access = str(reread[1].get("access_token", ""))
    with httpx.Client(timeout=30) as client:
        check = client.get(
            f"{SITE}/__api/billing/credits", headers={"Authorization": f"Bearer {fresh_access}"}
        )
    return {
        "chunks": len(parts),
        "reread": True,
        "reread_is_new_session": fresh_access == session.get("access_token"),
        "credits_with_new_token": check.status_code,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", required=True)
    parser.add_argument("--fresh", action="store_true")
    parser.add_argument("--wait", type=int, default=WAIT_S, help="seconds to wait for a sign-in")
    parser.add_argument("--refresh", action="store_true", help="test renewal (rotates the token)")
    args = parser.parse_args()
    record = asyncio.run(
        watch(args.profile, fresh=args.fresh, rotate=args.refresh, wait_s=args.wait)
    )
    OUT.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    (OUT / f"flow_music_signin_{stamp}.json").write_text(json.dumps(record, indent=2))
    print(json.dumps(record, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
