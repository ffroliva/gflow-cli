from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import structlog
from playwright.async_api import Error as PlaywrightError
from rich.console import Console

from gflow_cli.browser_manager import (
    browser_proxy_kwargs,
    disable_features_args,
    ensure_profile_engine_compatible,
    launch_browser_identity,
    profile_in_use_error,
)
from gflow_cli.config import BrowserEngine, get_settings
from gflow_cli.errors import (
    AuthBrowserRejectedError,
    AuthLoginTimeoutError,
    AuthMissingError,
    IdentityRecheckPendingError,
    SecurityError,
)
from gflow_cli.profile_lease import ProfileLease

from .base import AuthStrategy
from .verification import (
    SESSION_API_URL,
    FlowSessionOutcome,
    evaluate_session_response,
    has_migrated_app_session,
    record_account,
    verify_flow_profile,
)

if TYPE_CHECKING:
    from pathlib import Path

    from .verification import FlowSessionStatus

logger = structlog.get_logger(__name__)
_console = Console()

GEMINI_URL = "https://labs.google/fx/tools/flow?hl=en"
GOOGLE_REJECTED_BROWSER_ROUTE = "accounts.google.com/v3/signin/rejected"
POLL_INTERVAL_SECONDS = 3

#: How long a flow.google.com landing is watched, after the session probe says yes,
#: for Flow's client-side hop to `/about`. The hop was measured about 340 ms after
#: navigation (docs/superpowers/spikes/2026-09-11-about-redirect-is-decided-client-side.md),
#: so this allows roughly ten times that.
LANDING_SETTLE_SECONDS = 3.0
_LANDING_SETTLE_STEP_SECONDS = 0.25

# User-facing guidance per non-authenticated verification outcome (issue #15).
UNVERIFIED_MESSAGE: dict[FlowSessionOutcome, str] = {
    FlowSessionOutcome.GOOGLE_SESSION_ONLY: (
        "Signed in to your Google account, but the Flow app sign-in wasn't completed."
    ),
    FlowSessionOutcome.NO_SESSION: "No sign-in detected.",
    FlowSessionOutcome.VERIFICATION_ERROR: (
        "Could not verify the Flow session — this is often a network problem."
    ),
    FlowSessionOutcome.PROFILE_MARKER_MISSING: (
        "This profile is missing its Chrome-strategy marker, so its cookies cannot be read."
    ),
    FlowSessionOutcome.COOKIE_STORE_UNREADABLE: (
        "This profile's cookie store is corrupt or unreadable."
    ),
    FlowSessionOutcome.PROFILE_UNAVAILABLE: (
        "The headless Chrome read of this profile's cookies could not run, so the "
        "session could not be checked. The cause is on this machine, not the network."
    ),
}
UNVERIFIED_HINT: dict[FlowSessionOutcome, str] = {
    FlowSessionOutcome.GOOGLE_SESSION_ONLY: (
        "Re-run `gflow auth login` and continue until the Flow editor "
        "(the prompt box / your projects) loads."
    ),
    FlowSessionOutcome.NO_SESSION: (
        "Re-run `gflow auth login`, sign in to Google, and continue until the Flow editor loads."
    ),
    FlowSessionOutcome.VERIFICATION_ERROR: ("Check your connection and re-run `gflow auth login`."),
    FlowSessionOutcome.PROFILE_MARKER_MISSING: (
        "Re-run `gflow auth login --browser chrome` to rewrite the profile marker."
    ),
    FlowSessionOutcome.COOKIE_STORE_UNREADABLE: (
        "Close any Chrome window using this profile, then re-run `gflow auth login`. "
        "If it repeats, delete the profile's `Default/Network/Cookies` file (this signs "
        "the profile out) and log in again."
    ),
    FlowSessionOutcome.PROFILE_UNAVAILABLE: (
        "The warning above names the error class. Close any Chrome window using this "
        "profile, then retry with `gflow auth status`; the sign-in itself was kept."
    ),
}


def login_launch_kwargs(
    profile_dir: Path,
    headless: bool,
    *,
    channel: str | None = None,
    executable_path: str | None = None,
    proxy: str | None = None,
) -> dict[str, Any]:
    """Launch kwargs for a browser a HUMAN signs into — shared by both strategies.

    Defined once because the stealth set is measured, not chosen: 2026-09-08
    (docs/superpowers/spikes/2026-09-08-g12-blocks-webdriver-not-playwright.md)
    real Chrome WITHOUT these flags reported ``navigator.webdriver == True`` and
    Google routed the sign-in to ``/v3/signin/rejected`` in 17.5 s, while both
    real Chrome and bundled Chromium WITH them signed in normally. Whether
    either flag alone suffices is untested — keep both, on both strategies.

    ``channel="chrome"`` selects the system Chrome binary. It is not what gets
    past the sign-in gate (the bundled arm passed too) — it is what makes the
    resulting profile a chrome-strategy profile, without which
    ``channel_for_profile()`` returns None and generation silently downgrades.

    ``executable_path`` is the alternative for a Chromium-based browser that
    ``channel`` cannot express (Chromium, Helium, Brave, Vivaldi), sourced from
    ``CHROME_BINARY``. The two are mutually exclusive — Playwright rejects a
    launch that sets both — so the caller passes one or the other, and the
    binary it names is also what generation must launch later.
    """
    kwargs: dict[str, Any] = {
        "user_data_dir": str(profile_dir),
        "channel": channel,
        "headless": headless,
        # A human signs into this window, so let it be a REAL window: an
        # explicit viewport makes Playwright emulate that size independently of
        # the OS window and pushes Google's sign-in form off-screen on
        # smaller/scaled displays. The #315 "log in at the size you generate at"
        # rationale is preserved by --window-size below, on the real window.
        "no_viewport": True,
        # Playwright defaults chromium_sandbox=False, which injects
        # --no-sandbox: an extra automation signal plus Chrome's "unsupported
        # command-line flag" banner.
        "chromium_sandbox": True,
        "ignore_default_args": ["--enable-automation"],
        "args": [
            "--disable-blink-features=AutomationControlled",
            "--window-size=1920,1080",
            # Chrome restores the off-screen spot a generation run saved in the profile.
            "--window-position=0,0",
            # Load-bearing beyond auth: keeps the profile off the macOS
            # keychain, which api/client.py also depends on (#222).
            "--password-store=basic",
            *disable_features_args(BrowserEngine.PLAYWRIGHT),
        ],
        **browser_proxy_kwargs(proxy),
    }
    if executable_path is not None:
        kwargs["executable_path"] = executable_path
    return kwargs


async def open_sign_in_page(page: Any) -> None:
    """Open the sign-in page, retrying once when the navigation itself is aborted.

    Measured 2026-12-08 with Helium 158 (a Chromium build named through ``CHROME_BINARY``):
    a brand-new profile aborts the first navigation to the Flow landing page
    (``net::ERR_ABORTED``, the labs URL redirects to flow.google.com) and the same profile
    loads it on the next attempt. Without the retry the login is reported as an unexpected
    error, which reads as a gflow defect. Only an aborted navigation is retried; every other
    failure propagates as before. Shared by both login strategies because both navigate the
    same URL on a freshly created profile.
    """
    from playwright.async_api import Error as PlaywrightError

    try:
        await page.goto(GEMINI_URL, wait_until="domcontentloaded", timeout=60_000)
    except PlaywrightError as exc:
        if "ERR_ABORTED" not in str(exc):
            raise
        logger.info("auth_login_navigation_aborted_retry", url=GEMINI_URL)
        await page.goto(GEMINI_URL, wait_until="domcontentloaded", timeout=60_000)


async def poll_session_until_authenticated(
    ctx: Any,
    page: Any,
    timeout_seconds: int,
    strategy_name: str,
    *,
    raise_on_close: bool = True,
) -> FlowSessionStatus | None:
    """Poll the Flow NextAuth session endpoint until the sign-in completes.

    Returns the status that ended the wait, or None when the browser closed
    first. The STATUS, not the email: a session can be proven without a label
    (the migrated-host stop signal below has no email to report), and returning
    a bare ``str | None`` made those two cases indistinguishable — the caller
    read "no email" as "window closed" and skipped both the "Signed in" notice
    and the cookie-flush wait for a login that had in fact just succeeded.

    Raises ``AuthBrowserRejectedError`` if Google rejects the browser.
    Raises ``AuthLoginTimeoutError`` if the timeout elapses, and — when
    ``raise_on_close`` — also when the browser closes before authentication is
    verified.

    ``raise_on_close=False`` means "I own a fallback oracle": both login strategies
    re-check the on-disk store with ``verify_flow_profile`` (the internal one since
    #1026). Three releases told users to close the window themselves, so doing so
    must not turn a successful login red — and, for the same reason, only such a
    caller may stop on the migrated-host signal below, which ends a wait without
    claiming to have authenticated anything.

    The one exception to "a close returns None": a window closed while Flow is still
    routing the account to `/about` (#902) raises ``IdentityRecheckPendingError``
    whatever ``raise_on_close`` says. The fallback oracle reads the same healthy
    cookies and would report the login a success.
    """
    timeout_at = asyncio.get_running_loop().time() + timeout_seconds
    success = False
    recheck_pending = False
    _status: FlowSessionStatus | None = None

    while asyncio.get_running_loop().time() < timeout_at:
        try:
            # Liveness FIRST, because the host guard below can `continue` without
            # touching Playwright at all. A user who abandons a 2FA challenge closes
            # the window while still on accounts.google.com, so the guard short-circuits
            # every iteration, nothing raises, and the close is never noticed: measured
            # as a full run to the deadline with the session endpoint touched 0 times.
            # Reactive detection via `except PlaywrightError` only works once some
            # operation actually runs, which on the Google host it never does.
            if page.is_closed():
                break

            if _is_google_rejected_browser_page(page):
                raise AuthBrowserRejectedError

            # Do not touch the session endpoint while a sign-in is in flight.
            # `/fx/api/auth/session` is a NextAuth route that can rotate session
            # cookies, and a poll landing mid-callback can clobber the `state`/PKCE
            # cookies the callback needs — observed live 2026-09-08 as
            # `labs.google/fx/api/auth/signin?error=OAuthCallback`, a sign-in that
            # failed and then timed out at 600 s. The spike that signed in twice
            # never made this request at all: it read the jar locally over CDP.
            #
            # A HOST check alone does not do this. NextAuth's callback runs on the
            # app's own origin, so `/fx/api/auth/callback/google` passes any
            # labs.google test — see `_is_safe_to_probe_session`, which excludes the
            # auth routes as well as the host.
            if not _is_safe_to_probe_session(page):
                await asyncio.sleep(POLL_INTERVAL_SECONDS)
                continue

            cookies = await ctx.cookies()
            google_session = any(c.get("name") == "SAPISID" for c in cookies)
            resp = await page.request.get(SESSION_API_URL, timeout=15_000)
            status = evaluate_session_response(
                resp.status,
                await resp.text(),
                google_session=google_session,
                source=strategy_name,
            )
            migrated_stop = (
                not raise_on_close
                and status.outcome is FlowSessionOutcome.GOOGLE_SESSION_ONLY
                and has_migrated_app_session(cookies)
            )
            # #902: a session that probes healthy can still be one Flow refuses to
            # serve. When Google wants the account to "Confirm it's you", the cookies
            # stay valid and Flow hops to `/about` client-side, AFTER this probe has
            # answered. Closing on the probe alone reported `[OK]` on an account that
            # stayed broken. So look at where the page lands before ending the wait.
            if (
                status.outcome is FlowSessionOutcome.AUTHENTICATED or migrated_stop
            ) and await _landed_on_public_page(page):
                if not recheck_pending:
                    logger.warning("auth_login_identity_recheck_pending", strategy=strategy_name)
                    _console.print(
                        "\n[bold yellow]Google wants to confirm it's you.[/bold yellow] "
                        "Flow sent this account to its public page. Press the page's main "
                        "button and finish Google's check (it asks for your password). "
                        "Keep the window open: gflow closes it once the Flow app loads.",
                    )
                recheck_pending = True
            elif status.outcome is FlowSessionOutcome.AUTHENTICATED:
                logger.info(
                    "auth_flow_session_verified",
                    strategy=strategy_name,
                    source=status.source,
                    user_email=status.user_email,
                    # Which oracle spoke. RealChromeStrategy runs BOTH — this live probe
                    # decides when to close, then verify_flow_profile re-checks what
                    # actually landed on disk — and a live run on 2026-09-08 emitted two
                    # identical events, leaving "did the on-disk check pass?"
                    # unanswerable from the log.
                    probe="in_context",
                )
                success = True
                _status = status
                break
            # The labs endpoint is the oracle, and for an account Google serves
            # from flow.google.com it is an oracle that never answers: labs
            # hands off without minting a session, so this arm is reached on
            # every iteration until the deadline while the banner promises an
            # auto-close (#849). The cookie pair is NOT a second authentication
            # decision — `verify_flow_profile` still makes that, against a
            # server, on what actually landed on disk. It only ends a wait that
            # has no other way to end. Gated on `raise_on_close` because that
            # flag already means "the caller owns that fallback oracle": a
            # caller without one would be left holding a profile nothing had
            # verified.
            #
            # Reached only past `_is_safe_to_probe_session` above, so the page
            # is on a Flow host and off NextAuth's own routes — a user still on
            # Google's password screen never gets here, and their window is
            # never closed out from under them.
            elif migrated_stop:
                logger.info(
                    "auth_login_migrated_session_detected",
                    strategy=strategy_name,
                    probe="migrated_cookies",
                )
                success = True
                _status = status
                break
        except asyncio.CancelledError:
            raise
        except AuthBrowserRejectedError:
            raise
        except PlaywrightError as exc:
            # NOT every PlaywrightError means the window is gone. `TimeoutError`
            # subclasses `Error`, so a 15 s request timeout, a DNS hiccup or a Wi-Fi
            # reassociation lands here too — and breaking on those made gflow close
            # Chrome out from under a user still on Google's password screen, then
            # report exit 8 "No sign-in detected" for a sign-in that had not failed.
            # Ask the page whether it is actually closed; anything else is transient
            # and retries until the deadline. (HTTP-level failures never reached this
            # arm at all: they come back as VERIFICATION_ERROR and keep polling.)
            if page.is_closed():
                break
            logger.warning(
                "auth_flow_session_poll_error",
                strategy=strategy_name,
                error=type(exc).__name__,
            )
        except Exception as exc:
            logger.warning(
                "auth_flow_session_poll_error",
                strategy=strategy_name,
                error=type(exc).__name__,
            )
            break

        await asyncio.sleep(POLL_INTERVAL_SECONDS)
    else:
        if recheck_pending:
            msg = f"Google's identity check was not completed within {timeout_seconds}s."
            raise IdentityRecheckPendingError(msg)
        msg = f"Flow sign-in not completed within {timeout_seconds}s."
        raise AuthLoginTimeoutError(
            msg,
            remediation_hint=(
                "Run `gflow auth login` again and continue until the Flow "
                "editor loads. Set GFLOW_CLI_AUTH_LOGIN_TIMEOUT higher if "
                f"needed (current: {timeout_seconds}s)."
            ),
        )

    if not success:
        if recheck_pending:
            logger.warning("auth_login_closed_during_identity_recheck", strategy=strategy_name)
            msg = "Chrome was closed while Google still wanted this account to confirm it's you."
            raise IdentityRecheckPendingError(msg)
        if not raise_on_close:
            logger.info("auth_login_browser_closed_by_user", strategy=strategy_name)
            return None
        msg = "Browser closed before the Flow editor sign-in was verified."
        raise AuthLoginTimeoutError(
            msg,
            remediation_hint=(
                "Complete the Flow sign-in — until the editor loads — "
                "before closing the browser. Run `gflow auth login` to retry."
            ),
        )

    return _status


async def _landed_on_public_page(page: Any) -> bool:
    """True when Flow has routed this page to its public `/about` page (#902).

    Watches for up to ``LANDING_SETTLE_SECONDS``, because the hop is client-side and
    lands after the session probe has answered. Only a flow.google.com landing is
    watched: `/about` was measured there and nowhere else, and ``flow_landing_kind``
    scopes "public" to that host, so a labs-served login closes as fast as before.
    """
    # Deferred for the same import cycle as `_is_safe_to_probe_session`.
    from gflow_cli.api.transports._common import flow_host_kind, flow_landing_kind

    if flow_host_kind(page.url) != "migrated":
        return False
    # ponytail: a fixed watch window, not a positive "the app loaded" anchor. A hop
    # slower than the window is missed, which is the pre-#902 behaviour and never a
    # false alarm: `/about` in the URL is the evidence itself. If misses are seen,
    # end the window early on the app's first batchexecute request instead (the
    # healthy arm's first came at 275 ms; the /about arm made none).
    for _ in range(int(LANDING_SETTLE_SECONDS / _LANDING_SETTLE_STEP_SECONDS)):
        if flow_landing_kind(page.url) == "public":
            return True
        await asyncio.sleep(_LANDING_SETTLE_STEP_SECONDS)
    return flow_landing_kind(page.url) == "public"


def _is_google_rejected_browser_page(page: object) -> bool:
    """Return True when Google has already routed login to its rejection page."""
    url = getattr(page, "url", "")
    return isinstance(url, str) and GOOGLE_REJECTED_BROWSER_ROUTE in url


def _is_safe_to_probe_session(page: object) -> bool:
    """Return True when the session endpoint can be read without disturbing a sign-in.

    Two conditions, and the second is the one a host check alone gets wrong.

    **On a Flow host.** ``flow_host_kind`` is the codebase's existing classifier
    (``api/transports/_common.py``) rather than a fourth copy of the host set: it
    requires https, matches the host exactly instead of by substring, and returns
    ``None`` for a non-str or an unparseable URL. That last part is load-bearing —
    ``urlparse("https://[bad").hostname`` raises ``ValueError``, which escaped an
    earlier version of this helper into the loop's catch-all and reported "browser
    closed" for a browser that was open.

    **Not on NextAuth's own auth routes.** NextAuth runs the OAuth callback on the
    *app's* origin, so a host test passes straight through it — verified:
    ``/fx/api/auth/callback/google?state=…&code=…`` and
    ``/fx/api/auth/signin?error=OAuthCallback`` both satisfy a labs.google host check.
    Reading ``/fx/api/auth/session`` while that callback is in flight is precisely the
    cookie-rotation hazard this guard exists to avoid, so excluding only
    ``accounts.google.com`` excluded the one phase where the callback is NOT running.
    """
    # Deferred: a module-level import cycles. `_common` reaches `profile_store`, which
    # imports `gflow_cli.auth` — verified as
    # "cannot import name 'default_profile_root' from partially initialized module".
    from gflow_cli.api.transports._common import flow_host_kind, flow_landing_kind

    url = getattr(page, "url", "")
    if flow_host_kind(url) is None:
        return False
    # The NextAuth prefix used to be a private constant here. It is now
    # `flow_landing_kind`, next to `flow_host_kind`, because the transports need the
    # same knowledge and could not reach it: a signed-out session sits on one of these
    # routes while passing every host check, which is #756 / the 2026-09-10 RED canary.
    return flow_landing_kind(url) != "signin"


class InternalChromiumStrategy(AuthStrategy):
    """Legacy login strategy using bundled Playwright Chromium.

    This strategy is kept as a fallback for cases where Real Chrome is not available
    or desired, although it may be blocked by Google's "browser not secure" check.
    """

    name = "internal"

    def __init__(self, *, timeout_seconds: int = 600) -> None:
        self._timeout_seconds = timeout_seconds

    async def login(self, profile_dir: Path, headless: bool) -> None:
        """Execute the login flow using internal Chromium."""
        settings = get_settings()
        try:
            profile_dir.resolve(strict=False).relative_to(settings.home.resolve())
        except ValueError:
            msg = (
                f"Profile directory {profile_dir} is outside of GFLOW_CLI_HOME "
                f"({settings.home}) boundaries."
            )
            raise SecurityError(
                msg,
            ) from None

        # Deferred import to avoid circular dependency and support test patching
        from .strategies import async_playwright

        profile_dir.mkdir(parents=True, exist_ok=True)
        logger.info("auth_login_started", profile_dir=str(profile_dir), strategy=self.name)

        # Own the profile for this login context (D3). The lease is the OUTER
        # context so it releases only after the driver stops — and before
        # verify_flow_profile below, which opens its own probe context on this profile.
        # Contention raises ProfileLockedError before Chromium launches.
        async with ProfileLease(profile_dir), async_playwright() as pw:
            identity = launch_browser_identity(profile_dir)
            ensure_profile_engine_compatible(
                profile_dir,
                identity.get("channel"),
                executable_path=identity.get("executable_path"),
            )
            # We use launch_persistent_context to ensure cookies are saved to profile_dir
            # The configured browser wins; with no override, a new internal profile keeps
            # the bundled engine. Everything else — stealth and window geometry — is shared.
            try:
                ctx = await pw.chromium.launch_persistent_context(
                    **login_launch_kwargs(
                        profile_dir,
                        headless,
                        channel=identity.get("channel"),
                        executable_path=identity.get("executable_path"),
                        proxy=settings.browser_proxy,
                    ),
                )
            except Exception as exc:
                if (in_use := profile_in_use_error(exc, profile_dir)) is not None:
                    raise in_use from exc  # the user's own Chrome holds it (#1059)
                raise
            try:
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                await open_sign_in_page(page)

                if not headless:
                    _console.print(
                        "\n  Sign into your Google account in the open window.\n"
                        "  Once you reach the Flow editor, gflow will automatically detect "
                        "success and exit.\n",
                    )

                # Poll until the Flow app sign-in completes; raises on timeout/rejection.
                # `raise_on_close=False` because this strategy now owns the on-disk
                # oracle below (#1026). Since 2026-10-22 labs answers 410 to every
                # account, so the poll can only end on the migrated-cookie stop, which
                # is gated on this flag; with the default it waited to its deadline.
                await poll_session_until_authenticated(
                    ctx,
                    page,
                    self._timeout_seconds,
                    self.name,
                    raise_on_close=False,
                )
                # Small delay to ensure state is flushed to disk
                await asyncio.sleep(1)

            finally:
                await ctx.close()

        # The disk is the authority, as for the chrome strategy: the #791
        # server-attested flow.google.com check runs inside. No chrome marker —
        # this is a bundled-Chromium profile.
        status = await verify_flow_profile(profile_dir, source=self.name)
        if not status.authenticated:
            logger.warning(
                "auth_flow_session_unverified",
                strategy=self.name,
                outcome=status.outcome.value,
            )
            raise AuthMissingError(
                UNVERIFIED_MESSAGE[status.outcome],
                remediation_hint=UNVERIFIED_HINT[status.outcome],
            )
        record_account(profile_dir, status.user_email)
