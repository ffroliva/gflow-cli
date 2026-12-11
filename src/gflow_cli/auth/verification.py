"""Flow app-session verification — the single source of truth for
"is this profile signed in to the Flow app?".

A profile can hold Google SSO cookies (e.g. SAPISID) without holding the Flow
app's NextAuth session (`__Secure-next-auth.session-token`). Only the latter
authenticates Flow's tRPC API. This module probes the same surface
`FlowApiClient` authenticates on — the NextAuth session endpoint — so a login
is never reported successful unless a real, usable Flow session exists.

See docs/superpowers/specs/2026-05-17-issue-15-auth-verification-fix-design.md
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, cast

import structlog
from playwright.async_api import Error as PlaywrightError

from gflow_cli.config import BrowserEngine, get_settings
from gflow_cli.errors import ProfileLockedError, SecurityError
from gflow_cli.profile_lease import ProfileLease

from .cookies import get_chrome_cookie_snapshot

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

    from playwright.async_api import BrowserContext

_FLOW_HOST = "flow.google.com"
logger = structlog.get_logger(__name__)

# The NextAuth session endpoint. Expected authenticated 200 body shape:
#   {"user": {"name": ..., "email": ..., "image": ...}, "expires": "..."}
# An unauthenticated request returns `200 {}`. This contract is pinned by the
# AUTHENTICATED_BODY fixture in tests/auth/test_verification.py — if Google
# changes the shape, that test fails rather than the change going silent.
SESSION_API_URL = "https://labs.google/fx/api/auth/session"
#: HTTP 410 Gone: what that URL has answered since 2026-10-22, with or without cookies (#1023).
LABS_GONE_STATUS = 410

# Per-request timeout for the session probe (milliseconds).
_REQUEST_TIMEOUT_MS = 15_000
# Total fetch attempts (initial + retries) before giving up.
_MAX_ATTEMPTS = 3
# HTTP statuses worth retrying — transient server-side conditions only.
_RETRYABLE_STATUSES = frozenset({429, 503, 504})
_SESSION_HEADERS = {
    "accept": "*/*",
    "cache-control": "no-cache",
    "pragma": "no-cache",
    "referer": "https://labs.google/fx/tools/flow",
}


class FlowSessionOutcome(StrEnum):
    """Mutually-exclusive results of probing a profile for a Flow session."""

    AUTHENTICATED = "authenticated"
    GOOGLE_SESSION_ONLY = "google_session_only"
    NO_SESSION = "no_session"
    VERIFICATION_ERROR = "verification_error"
    #: The profile's `.gflow_browser_strategy` marker is missing, so the
    #: Playwright cookie reader refuses to open it (#796). Distinct from
    #: VERIFICATION_ERROR because the cause is local profile state, not the
    #: network — and telling the user to "check connectivity" sends them
    #: looking in the wrong place, on a profile a failed login just rolled back.
    PROFILE_MARKER_MISSING = "profile_marker_missing"
    #: Chrome's cookie DB raised `sqlite3.DatabaseError` (corrupt, or not a
    #: database at all), so it cannot be read (#796). Local file state, not the
    #: network — and not retried through Playwright, which would raze the file.
    COOKIE_STORE_UNREADABLE = "cookie_store_unreadable"
    #: The headless Chrome read (or migrated-host fallback probe) could not run: a
    #: Playwright error from its launch or its read (#1400, #1640). Local, not the
    #: network, and not a corrupt store: deleting the cookie file (that outcome's
    #: last resort) would not help. A profile held by another gflow process, or one
    #: Chrome refuses as already in use, raises ProfileLockedError instead; a holder
    #: that makes Chrome fail some other way still lands here.
    PROFILE_UNAVAILABLE = "profile_unavailable"


_DETAIL_BY_OUTCOME: dict[FlowSessionOutcome, str] = {
    FlowSessionOutcome.AUTHENTICATED: "Flow app session verified.",
    FlowSessionOutcome.GOOGLE_SESSION_ONLY: "Signed in to Google, but not to the Flow app.",
    FlowSessionOutcome.NO_SESSION: "No sign-in detected.",
    FlowSessionOutcome.VERIFICATION_ERROR: "Could not verify the Flow session.",
    FlowSessionOutcome.PROFILE_MARKER_MISSING: (
        "This profile is missing its Chrome-strategy marker."
    ),
    FlowSessionOutcome.COOKIE_STORE_UNREADABLE: (
        "This profile's cookie store is corrupt or unreadable."
    ),
    FlowSessionOutcome.PROFILE_UNAVAILABLE: (
        "The headless Chrome read of this profile's session could not run."
    ),
}


@dataclass(frozen=True)
class FlowSessionStatus:
    """The verdict of a Flow-session probe.

    `detail` is a derived property — always one of the fixed strings in
    `_DETAIL_BY_OUTCOME`, plus the class name in `cause` when one is set, never
    built from response, cookie, or exception content. Deriving it (rather than
    storing a free string) makes it structurally impossible to leak a secret
    through this field.
    """

    outcome: FlowSessionOutcome
    user_email: str | None
    source: str  # caller-supplied log label ("chrome"/"internal"); never from response/cookie data
    cause: str | None = None  # class name of a local failure, never its message

    @property
    def detail(self) -> str:
        base = _DETAIL_BY_OUTCOME[self.outcome]
        return f"{base[:-1]} ({self.cause})." if self.cause else base

    @property
    def authenticated(self) -> bool:
        return self.outcome is FlowSessionOutcome.AUTHENTICATED


def _validate_profile_in_home(profile_dir: Path) -> None:
    """Raise SecurityError when a profile escapes GFLOW_CLI_HOME."""
    from gflow_cli.config import active_cdp_url

    home = get_settings().home.resolve()
    strict = active_cdp_url() is None
    try:
        profile_dir.resolve(strict=strict).relative_to(home)
    except (ValueError, OSError):
        msg = f"Profile directory {profile_dir} is outside of GFLOW_CLI_HOME ({home})."
        raise SecurityError(
            msg,
        ) from None


def evaluate_session_response(
    status_code: int,
    body: str,
    *,
    google_session: bool,
    source: str,
) -> FlowSessionStatus:
    """Map a raw /api/auth/session response to a FlowSessionStatus.

    Pure and total: no I/O, no exceptions raised or used for control flow.
    Every (status_code, body) maps to exactly one outcome. Fail-closed — only
    a 200 carrying a usable `user.email` yields AUTHENTICATED. Only `email` is
    read; `name`, `image`, and `expires` are ignored, and the parsed dict is
    never retained beyond this function.
    """

    def _result(outcome: FlowSessionOutcome, email: str | None = None) -> FlowSessionStatus:
        return FlowSessionStatus(outcome=outcome, user_email=email, source=source)

    if status_code == LABS_GONE_STATUS:
        # #1023: since 2026-10-22 labs answers 410 Gone for every account, signed in or
        # not (spike 2026-10-22-labs-session-oracle-gone). No labs session exists any
        # more, so this is labs' "no user": the Google-cookie split below still says
        # NO_SESSION vs GOOGLE_SESSION_ONLY, and callers send the latter to the host that
        # serves the app. A transient status (5xx, 429) stays VERIFICATION_ERROR.
        status_code, body = 200, "{}"

    if status_code != 200:
        return _result(FlowSessionOutcome.VERIFICATION_ERROR)

    try:
        parsed: Any = json.loads(body)
    except ValueError:
        # json.JSONDecodeError is a subclass of ValueError, so this catches both.
        return _result(FlowSessionOutcome.VERIFICATION_ERROR)

    if not isinstance(parsed, dict):
        return _result(FlowSessionOutcome.VERIFICATION_ERROR)

    parsed_dict = cast("dict[str, Any]", parsed)
    user = parsed_dict.get("user")
    if user is None or user == {}:
        # Authenticated-shaped endpoint reachable, but no Flow session.
        if google_session:
            return _result(FlowSessionOutcome.GOOGLE_SESSION_ONLY)
        return _result(FlowSessionOutcome.NO_SESSION)

    if not isinstance(user, dict):
        return _result(FlowSessionOutcome.VERIFICATION_ERROR)

    user_dict = cast("dict[str, Any]", user)
    email = user_dict.get("email")
    if isinstance(email, str) and email:
        return _result(FlowSessionOutcome.AUTHENTICATED, email)

    # `user` present but no usable email — unexpected shape (see spec §10).
    return _result(FlowSessionOutcome.VERIFICATION_ERROR)


async def _fetch_session(ctx: BrowserContext) -> tuple[int, str]:
    """Fetch /api/auth/session, retrying transient failures.

    Returns the final (status_code, body). Makes up to `_MAX_ATTEMPTS`
    attempts; an attempt is retried only on a network/timeout error or an
    HTTP status in `_RETRYABLE_STATUSES`, with exponential backoff (1s, 2s;
    capped at 8s). Re-raises the last error if no attempt produced a response.

    An explicit loop (rather than a `tenacity` decorator) is used so the final
    `(status_code, body)` survives — the caller logs the real status code as a
    durability signal (spec §10). The spec (§4.1) sanctions either form.
    """
    last_exc: Exception | None = None
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            resp = await ctx.request.get(SESSION_API_URL, timeout=_REQUEST_TIMEOUT_MS)
            body = await resp.text()
        # A network/timeout error is retried below, or re-raised on the final attempt.
        except Exception as exc:
            last_exc = exc
            if attempt == _MAX_ATTEMPTS:
                raise
        else:
            if resp.status not in _RETRYABLE_STATUSES or attempt == _MAX_ATTEMPTS:
                return resp.status, body
        await asyncio.sleep(float(min(2 ** (attempt - 1), 8)))
    # Unreachable — the loop always returns or raises by the final attempt.
    raise last_exc or RuntimeError("session probe produced no response")


async def _fetch_session_httpx(client: Any) -> tuple[int, str]:
    """Fetch /api/auth/session via httpx, retrying transient failures.

    Mirrors `_fetch_session` exactly — same attempt count, same retryable
    statuses, same exponential backoff — so the httpx fast path and the
    Playwright path have identical durability characteristics. A single
    transient 429/503/504 or network blip will not reject a valid login.
    """
    last_exc: Exception | None = None
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            resp = await client.get(SESSION_API_URL)
            status_code: int = resp.status_code
            body: str = resp.text
        except Exception as exc:
            last_exc = exc
            if attempt == _MAX_ATTEMPTS:
                raise
        else:
            if status_code not in _RETRYABLE_STATUSES or attempt == _MAX_ATTEMPTS:
                return status_code, body
        await asyncio.sleep(float(min(2 ** (attempt - 1), 8)))
    # Unreachable — the loop always returns or raises by the final attempt.
    raise last_exc or RuntimeError("session probe produced no response")


async def fetch_flow_session_httpx(
    profile_dir: Path,
) -> tuple[int, str, bool]:
    """Read a profile's cookies and probe Flow's session endpoint with retries.

    The client created here is scoped to ``labs.google`` and is closed before
    the caller receives the response. Callers must use a separate client for
    any other host so Flow session cookies cannot cross an origin boundary.
    """
    _validate_profile_in_home(profile_dir)

    import httpx

    cookie_snapshot = await get_chrome_cookie_snapshot(profile_dir)
    async with httpx.AsyncClient(
        cookies=cookie_snapshot.httpx_cookies,
        headers=_SESSION_HEADERS,
        follow_redirects=False,
        timeout=15.0,
    ) as client:
        status_code, body = await _fetch_session_httpx(client)
    return status_code, body, cookie_snapshot.google_session


async def verify_flow_session(
    profile_dir: Path,
    *,
    channel: str | None = "chrome",
    source: str = "chrome",
) -> FlowSessionStatus:
    """Headlessly probe `profile_dir` for a usable Flow app session.

    NOTE: since PR #168, `verify_flow_profile` is the production entry point
    (`RealChromeStrategy.login` calls it): it reads cookies straight from
    Chrome's SQLite store via `browser_cookie3` and only launches Playwright
    when that decryption fails. This function is the original full-Playwright
    probe, retained for the tests and as a standalone verification primitive.

    Launches a headless persistent context on the profile, reads cookies, and
    calls the NextAuth session endpoint. Fail-closed: any failure — boundary
    violation aside — yields VERIFICATION_ERROR, never AUTHENTICATED.

    Precondition: `profile_dir` must resolve inside GFLOW_CLI_HOME. The check
    uses `strict=True` (the directory exists by the time verification runs);
    `RealChromeStrategy.login`'s own pre-`mkdir` check deliberately stays
    `strict=False` — see the design spec §4.2.
    """
    _validate_profile_in_home(profile_dir)

    # Lazy import — a top-level `from .strategies import ...` would create the
    # cycle strategies -> real_chrome -> verification -> strategies.
    from .strategies import async_playwright

    status_code: int
    body: str
    try:
        from gflow_cli.browser_manager import (
            browser_proxy_kwargs,
            disable_features_args,
            ensure_profile_engine_compatible,
        )

        # Own the profile for this headless probe context (D3). Lease is the
        # OUTER context so it releases only after the driver stops. Contention
        # raises ProfileLockedError before Chrome launches; the fail-closed
        # wrapper below maps it (like any probe failure) to VERIFICATION_ERROR.
        async with ProfileLease(profile_dir):
            # #477 guard AFTER the lease (a pre-wait check would validate a
            # 'Last Version' the holder rewrites as it releases): the probe
            # must not trigger downgrade cleanup either. Inside the
            # fail-closed wrapper, so the refusal maps to VERIFICATION_ERROR.
            ensure_profile_engine_compatible(profile_dir, channel)
            async with async_playwright() as pw:
                ctx = await pw.chromium.launch_persistent_context(
                    user_data_dir=str(profile_dir),
                    channel=channel,
                    headless=True,
                    args=[
                        "--password-store=basic",
                        *disable_features_args(BrowserEngine.PLAYWRIGHT),
                    ],
                    **browser_proxy_kwargs(get_settings().browser_proxy),
                )
                try:
                    cookies = await ctx.cookies()
                    google_session = any(c.get("name") == "SAPISID" for c in cookies)
                    status_code, body = await _fetch_session(ctx)
                finally:
                    await ctx.close()
    # Fail-closed: any failure here yields VERIFICATION_ERROR, never AUTHENTICATED.
    except Exception as exc:
        logger.warning("auth_flow_session_probe_error", source=source, error=type(exc).__name__)
        return FlowSessionStatus(
            outcome=FlowSessionOutcome.VERIFICATION_ERROR,
            user_email=None,
            source=source,
        )

    result = evaluate_session_response(
        status_code,
        body,
        google_session=google_session,
        source=source,
    )
    if result.outcome is FlowSessionOutcome.VERIFICATION_ERROR:
        # Observable durability signal — distinguishes a moved/changed endpoint
        # from a flaky link. The status code is safe to log; the body is not.
        logger.warning(
            "auth_flow_session_unexpected_response",
            source=source,
            status_code=status_code,
        )
    return result


#: The migrated-host fallback probe. `myaccount` is the first oracle because it is
#: server-side: a revoked session is redirected off it. Only when that request cannot
#: complete does `_verify_migrated_workspace` read Flow's rendered workspace instead.
_MYACCOUNT_ORIGIN = "https://myaccount.google.com"
#: Any domain, not just gmail.com — an `@gmail.com`-only pattern declined every
#: Google Workspace account (dev@axelate.io, user@mycompany.com, user@googlemail.com
#: all failed to match), leaving #791 open for them with no signal it had refused.
#:
#: Split in two, and anchored on the `@`, because one combined pattern was
#: quadratic (#852). `[\w.+-]+@…` retries from every start position and rescans
#: its run before failing to find an `@`, so an unbroken run of characters that
#: class accepts costs O(n²) — measured 12.1 s for 40 000 of them, and the class
#: covers the whole URL-safe base64 alphabet, which a Google page is full of.
#: Leading with the literal `@` lets CPython's `re` use its literal-prefix fast
#: search, so the work becomes proportional to the number of `@` in the document.
_DOMAIN_RE = re.compile(r"@[\w.-]+\.[A-Za-z]{2,}")
#: The non-alphanumeric half of `[\w.+-]`. Python's `\w` is exactly
#: "`str.isalnum()` or underscore" (its own docs say so), so the two together
#: reproduce that class character for character.
#:
#: Spelled out rather than left as a regex because `[\w.+-]+\Z` is itself
#: super-linear (Sonar python:S8786) — the window below bounds it in practice,
#: but a reader cannot see that from the pattern, and neither can a scanner. A
#: backwards scan is O(1) per character and visibly so.
_LOCAL_PART_PUNCT = "_.+-"
#: RFC 5321 caps a local part at 64 octets. It is also what keeps the scan
#: linear: the window is constant, so each `@` costs the same regardless of the
#: page. ponytail: a longer local part is truncated rather than dropped — raise
#: this if a real address is ever found past it.
_MAX_LOCAL_PART = 64
_MYACCOUNT_URL = f"{_MYACCOUNT_ORIGIN}/?hl=en"
#: 15 s was measured too tight: the probe answers in 2.6-7.2 s idle but timed out under
#: browser contention during a 10-profile sweep.
_MIGRATED_PROBE_TIMEOUT_MS = 30_000


def find_emails(body: str) -> list[str]:
    """Every address in `body`, in document order, in one linear pass.

    Behaviourally the same as the single pattern it replaces for anything that
    looks like an address; see `_DOMAIN_RE` for why that pattern could not stay.
    """
    found: list[str] = []
    consumed = 0  # end of the last address emitted — matches never overlap
    for match in _DOMAIN_RE.finditer(body):
        at = match.start()
        # `findall` resumed scanning at the end of its previous match, so a local
        # part could never reach back into one. Two `@` within 64 characters of
        # each other is the only shape where that shows, and fuzzing against the
        # old pattern is what turned it up: 2 differences in 4 000 random bodies.
        floor = max(consumed, at - _MAX_LOCAL_PART)
        start = at
        while start > floor and (body[start - 1].isalnum() or body[start - 1] in _LOCAL_PART_PUNCT):
            start -= 1
        if start < at:  # an `@` with no local part in front of it is not an address
            found.append(body[start:at] + match.group())
            consumed = match.end()
    return found


def has_migrated_app_session(cookies: Iterable[Mapping[str, Any]]) -> bool:
    """Both halves of a migrated Flow session are present in this jar.

    The `.google.com` SSO cookie alone means "signed in to Google"; the
    `flow.google.com` app-session cookie alone means nothing without it. Only
    the pair says an account has a session on the host that serves the app.

    This is a NECESSARY condition, never a sufficient one — a cookie on disk
    outlives a password change or a "sign out of all devices". Everything that
    decides authentication goes on to ask a server (`_verify_migrated_host_fallback`
    below). What the pair IS good for on its own is deciding when to stop
    *waiting*: the labs oracle never answers for these accounts, so without some
    other signal the login poll runs to its deadline (#849).
    """
    names = {(c.get("name"), c.get("domain", "")) for c in cookies}
    has_sso = any(n == "SAPISID" and "google.com" in d for n, d in names)
    has_flow_osid = any(n in ("__Secure-OSID", "OSID") and _FLOW_HOST in d for n, d in names)
    return has_sso and has_flow_osid


def _origin_of(url: str) -> str:
    """Scheme + host only — never log a URL with a query string from an auth page."""
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme else "(unparseable)"


def record_account(profile_dir: Path, email: str | None) -> None:
    """Keep `.gflow_account` true after a verified login.

    With no readable address the old file goes, so `--account` and the account chooser
    fail closed rather than act on the account signed in before.
    """
    account_file = profile_dir / ".gflow_account"
    if email:
        account_file.write_text(email, encoding="utf-8")
    else:
        account_file.unlink(missing_ok=True)


async def _verify_migrated_workspace(ctx: BrowserContext, source: str) -> FlowSessionStatus | None:
    """Read Flow's signed-in workspace after the My Account request cannot complete.

    Cookie presence and HTTP 200 alone never authenticate. The real migrated app
    must render its visible project-creation control on its own exact origin.
    No control is clicked and no login/challenge is followed.
    """
    from urllib.parse import urlsplit

    from gflow_cli.api.transports.migrated_composer import NEW_PROJECT_BUTTON

    page = await ctx.new_page()
    try:
        resp = await page.goto(
            "https://flow.google.com/", wait_until="domcontentloaded", timeout=30_000
        )
        if resp is None or resp.status != 200:
            return None
        await page.locator(NEW_PROJECT_BUTTON).first.wait_for(state="visible", timeout=30_000)
        landed = urlsplit(page.url)
        if (landed.scheme, landed.netloc, landed.path) != ("https", _FLOW_HOST, "/"):
            return None
        if not await page.locator(NEW_PROJECT_BUTTON).first.is_visible():
            return None
        account = page.locator('a[href*="SignOutOptions"]').first
        label = await account.get_attribute("aria-label") if await account.count() else ""
        found = find_emails(label or "")
        logger.info("auth_migrated_workspace_verified", source=source)
        return FlowSessionStatus(
            outcome=FlowSessionOutcome.AUTHENTICATED,
            user_email=found[0] if len(set(found)) == 1 else None,
            source=source,
        )
    except Exception as exc:
        logger.warning(
            "auth_migrated_workspace_probe_error", source=source, error=type(exc).__name__
        )
        return None


async def _verify_migrated_host_fallback(
    profile_dir: Path, source: str
) -> FlowSessionStatus | None:
    """ai4u delta (2026-09-12) — migrated-host session oracle.

    For accounts Google has moved to flow.google.com, the labs.google NextAuth
    session is never minted (the labs app hands off immediately; observed:
    47 cookies, zero on labs.google, but OSID/__Secure-OSID present on
    .flow.google.com and SAPISID/SID on .google.com). The labs oracle then
    reports GOOGLE_SESSION_ONLY although the workspace is fully usable —
    gflow's own migrated-host driver authenticates via exactly these cookies
    (spike 2026-09-05-migrated-host-wire-protocol: ".google.com SSO cookies
    already in the profile authenticate the host").

    Fail-closed: upgrades GOOGLE_SESSION_ONLY to AUTHENTICATED only when BOTH
    the .google.com SSO cookie (SAPISID) AND the flow.google.com app session
    cookie (__Secure-OSID/OSID) are present, AND either the request stays on
    myaccount.google.com or, if that request cannot complete,
    ``_verify_migrated_workspace`` attests the workspace. Anything else returns
    None (caller keeps the original outcome). Never touches other outcomes.
    The email is a label, not the decision, so either path can return it as None.

    The profile is opened with the engine that owns it — ``channel_for_profile``,
    the same resolver generation uses — not a hard-coded ``channel="chrome"``.
    That literal made the probe raise on every host without Google Chrome at
    Playwright's fixed path (``/opt/google/chrome/chrome`` on Linux), so a
    bundled-Chromium profile that generation drove fine was reported as
    GOOGLE_SESSION_ONLY. On the bundled path the #477 engine-downgrade guard
    runs first; a non-Playwright refusal returns None, while a held profile raises
    ``ProfileLockedError`` and a Playwright launch/probe failure yields
    ``PROFILE_UNAVAILABLE`` so a valid session is not misreported as signed out
    (#1640).
    """
    from gflow_cli.browser_manager import (
        browser_proxy_kwargs,
        channel_for_profile,
        disable_features_args,
        ensure_profile_engine_compatible,
        profile_in_use_error,
    )
    from gflow_cli.config import active_cdp_url

    from .strategies import async_playwright

    if (cdp_url := active_cdp_url()) is not None:
        try:
            async with async_playwright() as pw:
                browser = await pw.chromium.connect_over_cdp(cdp_url)
                if not browser.contexts:
                    return None
                ctx = browser.contexts[0]
                if not has_migrated_app_session(await ctx.cookies()):
                    return None
                resp = await ctx.request.get(_MYACCOUNT_URL, timeout=_MIGRATED_PROBE_TIMEOUT_MS)
                page_body = await resp.text()
                final_url = str(resp.url)
        except PlaywrightError as exc:
            logger.warning(
                "auth_migrated_fallback_probe_error", source=source, error=type(exc).__name__
            )
            return FlowSessionStatus(
                outcome=FlowSessionOutcome.PROFILE_UNAVAILABLE,
                user_email=None,
                source=source,
                cause=type(exc).__name__,
            )
        except Exception as exc:
            logger.warning(
                "auth_migrated_fallback_probe_error", source=source, error=type(exc).__name__
            )
            return None
        if not final_url.startswith(_MYACCOUNT_ORIGIN):
            return None
        found = find_emails(page_body)
        email = Counter(found).most_common(1)[0][0] if found else None
        return FlowSessionStatus(
            outcome=FlowSessionOutcome.AUTHENTICATED,
            user_email=email,
            source=source,
        )

    try:
        async with ProfileLease(profile_dir):
            channel = channel_for_profile(profile_dir)
            ensure_profile_engine_compatible(profile_dir, channel)
            async with async_playwright() as pw:
                try:
                    ctx = await pw.chromium.launch_persistent_context(
                        user_data_dir=str(profile_dir),
                        channel=channel,
                        headless=True,
                        # Same flags as renew.py: the workspace read below visits Flow itself.
                        ignore_default_args=["--enable-automation", "--no-sandbox"],
                        args=[
                            "--password-store=basic",
                            "--disable-blink-features=AutomationControlled",
                            "--disable-dev-shm-usage",
                            *disable_features_args(BrowserEngine.PLAYWRIGHT),
                        ],
                        **browser_proxy_kwargs(get_settings().browser_proxy),
                    )
                except Exception as exc:
                    if (in_use := profile_in_use_error(exc, profile_dir)) is not None:
                        raise in_use from exc
                    raise
                try:
                    if not has_migrated_app_session(await ctx.cookies()):
                        return None
                    try:
                        resp = await ctx.request.get(
                            _MYACCOUNT_URL, timeout=_MIGRATED_PROBE_TIMEOUT_MS
                        )
                        page_body = await resp.text()
                        final_url = str(resp.url)
                    except Exception as exc:
                        logger.warning(
                            "auth_myaccount_probe_unavailable",
                            source=source,
                            error=type(exc).__name__,
                        )
                        await ctx.add_init_script(
                            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined})",
                        )
                        workspace = await _verify_migrated_workspace(ctx, source)
                        if workspace is not None and workspace.authenticated:
                            from gflow_cli.profile_store import write_observed_host

                            write_observed_host(profile_dir, _FLOW_HOST)
                        return workspace
                finally:
                    # A close that fails after a good probe must not turn it into a failure.
                    with contextlib.suppress(PlaywrightError):
                        await ctx.close()
    except ProfileLockedError:
        raise
    except PlaywrightError as exc:
        logger.warning(
            "auth_migrated_fallback_probe_error", source=source, error=type(exc).__name__
        )
        return FlowSessionStatus(
            outcome=FlowSessionOutcome.PROFILE_UNAVAILABLE,
            user_email=None,
            source=source,
            cause=type(exc).__name__,
        )
    except Exception as exc:
        logger.warning(
            "auth_migrated_fallback_probe_error", source=source, error=type(exc).__name__
        )
        return None

    # THE auth signal, and it is server-attested: a dead or revoked session cannot stay
    # on myaccount — Google redirects it to the sign-in page. Checking where we landed
    # is therefore the decision; the address below is only a label.
    #
    # The address must NOT be the decision. It used to be, via an `@gmail.com`-only
    # regex, which silently declined every Google Workspace account (measured:
    # `dev@axelate.io`, `user@mycompany.com`, even `user@googlemail.com` all failed to
    # match) — so #791 stayed open for them with no signal that the fallback had
    # refused. Widening that regex alone would have been worse: any address on a
    # signed-out page would then read as proof of a session.
    if not final_url.startswith(_MYACCOUNT_ORIGIN):
        logger.warning(
            "auth_migrated_fallback_not_signed_in", source=source, landed=_origin_of(final_url)
        )
        return None

    # Most frequent, not first. Measured on a live myaccount response (1.28 MB,
    # 2026-09-16): 9 matches, all 9 the account's own address, 0 competing candidates —
    # so first-match happened to be right. It is right by luck, though: one support or
    # noreply address rendered above the account's would silently relabel the user.
    # Counting costs nothing and removes the coin flip. Ties keep document order, so
    # the single-candidate case is unchanged.
    found = find_emails(page_body)
    email = Counter(found).most_common(1)[0][0] if found else None
    return FlowSessionStatus(
        outcome=FlowSessionOutcome.AUTHENTICATED,
        # Absent when the page shape changes — the session is still proven by the URL,
        # so a missing label must not cost the user their login.
        user_email=email,
        source=source,
    )


async def _maybe_migrated_fallback(
    profile_dir: Path, result: FlowSessionStatus, source: str
) -> FlowSessionStatus:
    if result.outcome is not FlowSessionOutcome.GOOGLE_SESSION_ONLY:
        return result
    # ai4u delta (2026-09-12): migrated-host fallback — see
    # _verify_migrated_host_fallback docstring. Fail-closed.
    fallback = await _verify_migrated_host_fallback(profile_dir, source)
    if fallback is None:
        return result
    if fallback.authenticated:
        logger.info(
            "auth_migrated_host_fallback_authenticated",
            source=source,
            detail=(
                "labs NextAuth absent; flow.google.com session "
                "confirmed by the myaccount/workspace probe"
            ),
        )
    return fallback


async def verify_flow_profile(
    profile_dir: Path,
    *,
    source: str = "chrome",
) -> FlowSessionStatus:
    """Probe `profile_dir` for a usable Flow app session via the fast httpx path.

    Reads Chrome cookies directly from the SQLite store using browser_cookie3
    (falling back to a marker-gated Playwright context on decryption failure;
    on macOS the Playwright read is the only one), then calls the NextAuth session
    endpoint with up to `_MAX_ATTEMPTS` attempts. Fail-closed: no failure yields
    AUTHENTICATED. Local causes get their own outcome: PROFILE_MARKER_MISSING (no
    Chrome-strategy marker), COOKIE_STORE_UNREADABLE (a corrupt cookie database) and
    PROFILE_UNAVAILABLE (the headless read could not run). A profile another process
    holds raises its ProfileLockedError. Only unclassified failures become
    VERIFICATION_ERROR.

    ai4u delta (2026-09-12): when the labs oracle yields GOOGLE_SESSION_ONLY,
    a migrated-host fallback probe runs (see _verify_migrated_host_fallback).
    """
    _validate_profile_in_home(profile_dir)

    status_code: int
    body: str
    try:
        status_code, body, google_session = await fetch_flow_session_httpx(profile_dir)

    # #796: the marker gate is local profile state, not a network fault. It was
    # flattened into VERIFICATION_ERROR, whose remediation says "check network
    # connectivity" — wrong advice, and specifically wrong on a profile whose
    # marker a failed login had just rolled back (real_chrome.py:433-434).
    # `_validate_profile_in_home` raises SecurityError too, but above the try, so
    # a path violation still propagates instead of being classified here.
    except SecurityError:
        logger.warning("auth_profile_marker_missing", source=source)
        return FlowSessionStatus(
            outcome=FlowSessionOutcome.PROFILE_MARKER_MISSING,
            user_email=None,
            source=source,
        )

    # #796: same misdirection, different trigger — a corrupt cookie DB on the
    # user's own disk was reported as "check network connectivity".
    except sqlite3.DatabaseError as exc:
        logger.warning("auth_cookie_store_unreadable", source=source, error=type(exc).__name__)
        return FlowSessionStatus(
            outcome=FlowSessionOutcome.COOKIE_STORE_UNREADABLE,
            user_email=None,
            source=source,
        )

    # #1400: another gflow process leases the profile, or a Chrome window holds it.
    # Each raise site wrote its own remediation (the lease's owner and wait setting, or
    # the Chrome window), so the typed error reaches the caller unchanged.
    except ProfileLockedError:
        raise

    # #1400: the headless cookie read could not run. Inside this `try` only that read
    # drives Playwright (the probe itself is httpx), so a Playwright error is local too.
    except PlaywrightError as exc:
        logger.warning("auth_profile_unavailable", source=source, error=type(exc).__name__)
        return FlowSessionStatus(
            outcome=FlowSessionOutcome.PROFILE_UNAVAILABLE,
            user_email=None,
            source=source,
            cause=type(exc).__name__,
        )

    # Fail-closed: any failure here yields VERIFICATION_ERROR, never AUTHENTICATED.
    except Exception as exc:
        logger.warning("auth_flow_session_probe_error", source=source, error=type(exc).__name__)
        return FlowSessionStatus(
            outcome=FlowSessionOutcome.VERIFICATION_ERROR,
            user_email=None,
            source=source,
        )

    if status_code == LABS_GONE_STATUS:
        logger.info("auth_labs_session_gone", source=source)
    result = evaluate_session_response(
        status_code,
        body,
        google_session=google_session,
        source=source,
    )
    if result.outcome is FlowSessionOutcome.VERIFICATION_ERROR:
        # Observable durability signal — distinguishes a moved/changed endpoint
        # from a flaky link. The status code is safe to log; the body is not.
        logger.warning(
            "auth_flow_session_unexpected_response",
            source=source,
            status_code=status_code,
        )
    return await _maybe_migrated_fallback(profile_dir, result, source)
