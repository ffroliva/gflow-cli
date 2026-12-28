"""FlowApiClient — typed wrapper around Flow's private REST surface.

Architecture: the client manages its own Playwright persistent-context
lifecycle (async context manager). All HTTP goes through page.request so
Google's session cookies attach automatically.

Usage:
    async with FlowApiClient(profile_dir) as client:
        project = await client.create_project()
        asset = await client.upload_image(project.project_id, Path("hero.png"))
        ...
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import time
from typing import Any, Self

import structlog
from playwright.async_api import BrowserContext, Page

from gflow_cli.api._engine import (
    CONTEXT_TEARDOWN_TIMEOUT_S,
    DRIVER_STOP_TIMEOUT_S,
    active_engine,
    close_context_bounded,
    log_engine_selected,
    resolve_async_playwright,
    run_teardown_step,
)
from gflow_cli.api._flow_bootstrap import AccountBootstrap
from gflow_cli.api._flow_characters import CharacterSurface
from gflow_cli.api._flow_media_edit import MAX_UPSAMPLE_B64_LEN as MAX_UPSAMPLE_B64_LEN
from gflow_cli.api._flow_session import (
    _AISANDBOX_CONTENT_TYPE as _AISANDBOX_CONTENT_TYPE,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.api._flow_session import (
    _LABS_ORIGIN,  # pyright: ignore[reportPrivateUsage]
    JsonObject,
    RelaunchFailed,
)
from gflow_cli.api._flow_session import (
    _extract_provider_error_message as _extract_provider_error_message,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.api._flow_session import (
    _is_target_closed as _is_target_closed,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.api._flow_session import (
    _raise_for_non_retryable as _raise_for_non_retryable,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.api._flow_session import (
    _storage_key_from_path as _storage_key_from_path,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.api._flow_workspace import MAX_CONCAT_B64_LEN as MAX_CONCAT_B64_LEN
from gflow_cli.api._flow_workspace import MAX_IMAGE_BYTES as MAX_IMAGE_BYTES
from gflow_cli.api._flow_workspace import MAX_VIDEO_BYTES as MAX_VIDEO_BYTES
from gflow_cli.api._flow_workspace import (
    _default_project_title as _default_project_title,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.api._flow_workspace import (
    _is_supported_image_header as _is_supported_image_header,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.api._flow_workspace import (
    _is_supported_video_header as _is_supported_video_header,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.api._flow_workspace import (
    _unwrap_trpc as _unwrap_trpc,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.api._flow_workspace import validate_image_file as validate_image_file
from gflow_cli.api._flow_workspace import validate_video_file as validate_video_file
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports import (
    STANDALONE_ONLY_TRANSPORTS,
    make_transport,
    resolve_transport_name,
)
from gflow_cli.api.transports.base import (
    FlowTransportStrategy,
    SupportsQuiesce,
    SupportsTransportSetup,
    TransportSetup,
)
from gflow_cli.auth.verification import has_migrated_app_session
from gflow_cli.browser_manager import (
    browser_proxy_kwargs,
    disable_features_args,
    disable_translate_offer,
    hide_offscreen_window_on_macos,
    launch_browser_identity,
    profile_in_use_error,
    raise_if_sandbox_unavailable,
    window_position_args,
)
from gflow_cli.config import BrowserEngine
from gflow_cli.diagnostics import IncidentRecorder, run_retention, validated_incidents_root
from gflow_cli.engine_guard import async_playwright
from gflow_cli.errors import (
    ConfigurationError,
    FlowApiError,  # re-exported via gflow_cli.api.__init__
    ProfileAccessError,
    ProfileLockedError,
    UiModeUnavailableError,
)
from gflow_cli.errors import (
    WafRejectionError as WafRejectionError,  # read here by scripts/dev/spike_patchright.py
)
from gflow_cli.profile_lease import ProfileLease
from gflow_cli.profile_store import refuse_if_account_mismatch
from gflow_cli.winsec import ensure_profile_hardened


def _on_linux() -> bool:
    return sys.platform.startswith("linux")


def _check_display_server(visibility: BrowserVisibility) -> None:
    """Refuse a headed launch on Linux if no display server is available."""
    if visibility == BrowserVisibility.HEADED and _on_linux():
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            error = UiModeUnavailableError(
                BrowserVisibility.HEADED,
                remediation_hint=(
                    "A headed browser launch requires a display server on Linux, but neither "
                    "DISPLAY nor WAYLAND_DISPLAY is set. Run under xvfb-run (e.g. "
                    "'xvfb-run -a gflow ...') or use --browser-visibility headless."
                ),
            )
            error.detail = "A headed browser cannot start: no display server (DISPLAY is unset)."
            # The class default says retry (a flapping UI arm); a missing display never flaps.
            error.retryable = False
            error.next_action = "fix_input"
            raise error


def _is_profile_access_denied(exc: BaseException) -> bool:
    """True when Chrome's ProcessSingleton failed because the profile is read-only.

    Matches the Win32 code (ERROR_ACCESS_DENIED = 5), never the message text: Chrome
    embeds the OS's *localized* description (``拒绝访问。 (0x5)``, ``Acesso negado.
    (0x5)``), so only the code is the same on every Windows display language.
    """
    message = str(exc)
    return "ProcessSingleton" in message and ("(0x5)" in message or "Error code: 5" in message)


# Silence "imported but unused" — FlowApiError is re-exported from this module
# via ``gflow_cli.api.__init__`` for back-compat with Phase 3 call sites.
__all__ = ["FlowApiClient", "FlowApiError", "RelaunchFailed"]

logger = structlog.get_logger(__name__)
# issue #222: the NextAuth Flow session cookie + the URL used to seed it.
_FLOW_SESSION_COOKIE = "__Secure-next-auth.session-token"
_FLOW_COOKIE_URL = _LABS_ORIGIN


class FlowApiClient(CharacterSurface, AccountBootstrap):
    """Async context-managed client for Flow's REST surface.

    Holds a Playwright persistent context and a single page (used as the HTTP
    transport via `page.request`). Auth = whatever cookies the profile dir
    has from a prior `gflow auth login`.
    """

    # --- lifecycle --------------------------------------------------------

    async def __aenter__(self) -> Self:
        refuse_if_account_mismatch(self.profile_dir)  # #773: before anything opens the profile
        _check_display_server(self.visibility)
        # --- Step 1: Launch Playwright FIRST so self._page is ready before
        # transport.setup() is called.  This order is load-bearing for S1
        # (EvaluateFetchTransport): it needs a live Page passed via the
        # ``page=`` kwarg so it can reuse the client's context instead of
        # opening a second Playwright process against the same profile dir
        # (which would conflict on the Chromium lockfile — spec § 5.4.4).
        # Engine selection: the default (playwright) path uses this module's
        # ``async_playwright`` symbol unchanged — byte-identical behaviour and the
        # existing test monkeypatches still apply. Only the opt-in patchright
        # engine routes through the resolver (which raises a typed exit-24 error
        # if the optional package is missing).
        # Incident recorder first (design §6.2 step 1): settings + correlation
        # context are available, and lease contention below must be able to
        # produce a metadata-only incident. Retention is pure cleanup and runs
        # even when capture is DISABLED (an opt-out must not freeze previously
        # accumulated bundles — incl. sensitive/ screenshots — on disk forever);
        # the existing-dir guard just avoids creating incidents/ for users who
        # never captured. to_thread keeps the sweep's stat/parse work off the
        # event loop (the daemon/MCP server enter clients on their shared loop).
        self._recorder = IncidentRecorder(self.settings)
        if self._recorder.enabled or (self.settings.home / "incidents").is_dir():
            try:
                root = validated_incidents_root(self.settings.home)
                if root is not None:
                    await asyncio.to_thread(run_retention, root)
            except Exception:  # noqa: BLE001 — retention must never block a command
                logger.warning("incident.retention_error", exc_info=True)
        engine = active_engine()
        log_engine_selected(engine)
        if engine == BrowserEngine.PATCHRIGHT:
            self._pw = await resolve_async_playwright(engine)().start()
        else:
            self._pw = await async_playwright().start()
        # Partial-setup leak guard: __aexit__ is NOT invoked when __aenter__
        # raises, so a launched persistent context (and its chrome process)
        # would leak and lock the profile dir — the next run then fails to
        # acquire it and spirals into about:blank / TargetClosedError. Tear
        # down everything opened after the driver starts on any failure.
        try:
            # issue #222 (macOS): pre-read the profile's Flow cookies BEFORE launching
            # the headed context, so _ensure_context_session_cookie can seed them if the
            # headed context can't decrypt the on-disk store. Must run pre-launch and
            # pre-lease — the snapshot's fallback opens a headless context on the same
            # profile, which would deadlock on the singleton lock once the headed
            # context holds it. Once per client: relaunch() reuses this snapshot.
            await self._preread_flow_session_cookies()
            await self._enter_setup()
        except BaseException:
            await self._close_browser_resources(release_lease=True)
            raise
        return self

    def _persistent_context_kwargs(self) -> JsonObject:
        """Keyword arguments for the persistent browser-context launch.

        Extracted as an overridable seam so out-of-core tooling (e.g. a
        dev-scoped recording subclass that adds ``record_video_dir``) can
        augment the launch without any recording/test concern living in this
        core path. The returned dict is identical to the previous inline call,
        plus an optional ``record_har_path`` when ``GFLOW_CLI_HAR_PATH`` is set,
        and the browser selection comes from ``launch_browser_identity`` so
        ``CHROME_BINARY`` reaches generation (``executable_path``) and a profile
        without one keeps the ``channel`` it always had.
        """
        kwargs: JsonObject = {
            "user_data_dir": str(self.profile_dir),
            "headless": self.headless,
            "viewport": {"width": 1280, "height": 720},
            "locale": "en-US",
            "extra_http_headers": {"Accept-Language": "en-US,en;q=0.9"},
            # CHROME_BINARY names the browser when the user has Chromium, Helium, Brave or
            # Vivaldi; otherwise this is the profile's channel ("chrome" or nothing).
            **launch_browser_identity(self.profile_dir),
            "ignore_default_args": [
                "--enable-automation",
                "--no-sandbox",
            ],
            # Pass --password-store=basic EXPLICITLY (issue #222). auth login
            # (auth/real_chrome.py:69) and verification (auth/verification.py:246)
            # seal and read the profile's cookies with Chrome's *basic* store —
            # as does every other launch site in the codebase (auth/cookies.py,
            # auth/internal_chromium.py, browser_manager.py, ui_automation.py).
            # This shared generation context was the ONE path that omitted the
            # flag and merely relied on Playwright's internal default; on macOS
            # that let Chrome read cookies via the OS Keychain ("Chrome Safe
            # Storage"), which cannot decrypt the basic-sealed cookies -> a
            # logged-out context -> HTTP 401 at project.createProject (login and
            # verify succeed, generation fails). #225 added a comment but never
            # the flag here. Passing it explicitly keeps all paths symmetric
            # regardless of Playwright's defaults.
            "args": [
                "--password-store=basic",
                "--disable-blink-features=AutomationControlled",
                "--disable-dev-shm-usage",
                *window_position_args(self.settings.browser_window_position),
                *disable_features_args(),
            ],
            **browser_proxy_kwargs(self.settings.browser_proxy),
        }
        if self.settings.har_path is not None:
            self.settings.har_path.parent.mkdir(parents=True, exist_ok=True)
            kwargs["record_har_path"] = str(self.settings.har_path)
            logger.warning(
                "client.har_capture_enabled",
                har_path=str(self.settings.har_path),
                hint="HAR file will contain full request/response bodies, headers, "
                "and cookies — do not share it publicly or attach it to a public "
                "bug report.",
            )
        return kwargs

    def _log_and_guard_launch(self, kwargs: dict[str, Any]) -> None:
        """Log the resolved browser-launch identity and fail loud on a silent
        chrome->bundled downgrade (issue #222).

        Under the 'chrome' strategy ``channel`` must resolve to ``"chrome"``
        (system Chrome). If it resolved to ``None`` Chrome wasn't found and
        Playwright would fall back to bundled Chromium. On macOS that bundled
        Chromium cannot decrypt cookies written by real Chrome (per-app Keychain
        'Chrome Safe Storage'), producing a logged-out context and a confusing
        HTTP 401 at project.createProject. Make that fatal with a clear
        remediation on every platform. Even where the cookie key is shared,
        Playwright's bundled build must not open a profile created by real Chrome.

        The diagnostic event names the resolved channel / executable /
        user-data-dir / cookie-db presence — the data needed to tell a channel
        downgrade apart from a cookie-decryption failure.
        """
        from gflow_cli.browser_manager import (
            chrome_strategy_requested,
            ensure_profile_engine_compatible,
            resolved_chrome_binary,
        )
        from gflow_cli.paths import get_cookies_path

        channel = kwargs.get("channel")
        executable_path = kwargs.get("executable_path")
        wants_chrome = chrome_strategy_requested(self.profile_dir)
        executable = resolved_chrome_binary()
        # Resolve the cookie file the way auth/verification does (Chrome 130+
        # Default/Network/Cookies, then legacy Default/Cookies, then bundled
        # Cookies). Logging the actual path discriminates the H2 cookie-location
        # mismatch (the persistent context reading a different file than the one
        # the session was written to) from a plain decryption failure. See #222.
        cookies_db = None
        try:
            cookies_db = get_cookies_path(self.profile_dir)
        except FileNotFoundError:
            pass
        launch_args: list[str] = kwargs.get("args") or []
        proxy_spec: dict[str, str] = kwargs.get("proxy") or {}
        logger.info(
            "client.persistent_context_launch",
            channel=channel,
            executable_path=executable_path,
            chrome_strategy_requested=wants_chrome,
            chrome_executable=executable,
            user_data_dir=str(self.profile_dir),
            cookies_db_present=cookies_db is not None,
            cookies_db_path=str(cookies_db) if cookies_db else None,
            platform=sys.platform,
            # issue #222: surface the actual launch args so we can confirm the
            # generation context passes --password-store=basic (cookie-store
            # symmetry with login/verification) on the failing macOS path.
            launch_args=launch_args,
            ignore_default_args=kwargs.get("ignore_default_args"),
            password_store_basic="--password-store=basic" in launch_args,
            # #1036: scheme://host:port (credentials are refused by Settings).
            proxy=proxy_spec.get("server"),
        )
        if wants_chrome and channel is None and executable_path is None:
            msg = (
                "Profile requests the 'chrome' browser strategy "
                "(.gflow_browser_strategy=chrome) but Playwright's 'chrome' channel is "
                "unavailable (Google Chrome is not at the location Playwright probes — "
                "note a Chrome binary resolved elsewhere is logged as chrome_executable "
                "but does not satisfy the channel), so generation would fall back to "
                "Playwright's bundled Chromium. On macOS the bundled Chromium cannot "
                "decrypt cookies written by real Chrome (Keychain 'Chrome Safe Storage'), "
                "yielding a logged-out session and an HTTP 401 at project.createProject. "
                "Install Google Chrome in its default location, set CHROME_BINARY to the "
                "browser you sign in with, then retry; or re-run `gflow auth login` to "
                "re-capture the session."
            )
            raise ConfigurationError(msg)
        # #477: refuse a bundled-Chromium open of a profile last written by a
        # newer Chromium — downgrade cleanup can shred the session store.
        ensure_profile_engine_compatible(self.profile_dir, channel, executable_path=executable_path)

    async def _preread_flow_session_cookies(self) -> None:
        """#222: read the profile's Flow cookies BEFORE the headed generation
        context launches, so _ensure_context_session_cookie can seed them if the
        headed context fails to decrypt the on-disk store (macOS Keychain vs
        basic-store mismatch).

        Why pre-launch: ``get_chrome_cookie_snapshot``'s fallback opens a
        *headless* ``--password-store=basic`` Chrome context on the same profile —
        the one read path that decrypts on macOS — and a second persistent context
        cannot be opened once the headed context holds the profile's singleton
        lock.

        Best-effort: any failure leaves the pre-read empty and the launch proceeds
        unchanged. Cheap where browser_cookie3 succeeds (no browser is launched).
        """
        try:
            from gflow_cli.auth.cookies import get_chrome_cookie_snapshot

            snapshot = await get_chrome_cookie_snapshot(self.profile_dir)
            self._preread_flow_cookies = dict(snapshot.httpx_cookies)
            logger.info(
                "client.preread_flow_cookies",
                preread_count=len(self._preread_flow_cookies),
                preread_session=_FLOW_SESSION_COOKIE in self._preread_flow_cookies,
            )
        except Exception as exc:  # noqa: BLE001 — best-effort; must never break launch
            logger.warning("client.preread_flow_cookies_failed", error=type(exc).__name__)
            self._preread_flow_cookies = {}

    async def _ensure_context_session_cookie(self) -> None:
        """Diagnostic + seed (issue #222): log whether the launched persistent
        context loaded the Flow session cookie and, if it did not, seed it from
        the pre-launch snapshot.

        The accepting path (auth ``verify_flow_profile``) reads cookies via
        browser_cookie3 + httpx and never uses a persistent context; generation
        uses THIS persistent Chrome context. On macOS that headed context can load
        ZERO cookies — it cannot decrypt the profile's basic-store-sealed jar — so
        the Flow session never loads and project.createProject 401s, even though
        login + verification succeed (they read via the headless
        ``--password-store=basic`` path, which DOES decrypt). We seed from
        ``self._preread_flow_cookies`` (captured pre-launch via that same working
        reader; see ``_preread_flow_session_cookies``) so the context carries the
        session. No-op where the context loads the cookie itself (e.g. Windows).

        The diagnostic logs presence / count / expiry only — never values, so it
        is safe to paste into a public issue. Pure best-effort: never raises,
        never breaks the launch.
        """
        if self._context is None:
            return
        try:
            cookies = await self._context.cookies()
        except Exception as exc:  # noqa: BLE001 — must never break the launch
            logger.warning("client.context_cookie_probe_error", error=type(exc).__name__)
            return
        now = time.time()
        flow_cookie = next(
            (c for c in cookies if c.get("name") == _FLOW_SESSION_COOKIE),
            None,
        )
        flow_expires = flow_cookie.get("expires") if flow_cookie is not None else None
        logger.info(
            "client.context_cookie_state",
            context_cookie_count=len(cookies),
            flow_session_cookie_present=flow_cookie is not None,
            # expires == -1 -> a session cookie (no persisted expiry); otherwise
            # epoch seconds. Chromium prunes already-expired cookies from the
            # jar, so the common "logged out" signal is present=False; this flag
            # only catches a near-boundary expiry that survived into the jar.
            flow_session_cookie_expired=(
                flow_expires is not None and flow_expires != -1 and flow_expires < now
            ),
            google_sapisid_present=any(c.get("name") == "SAPISID" for c in cookies),
        )
        if flow_cookie is not None:
            return  # context loaded the session cookie — nothing to seed
        if not self._preread_flow_cookies:
            # The labs cookie is absent by design on an account Flow serves on
            # flow.google.com (#1400); only a jar without that session is a warning.
            log = logger.info if has_migrated_app_session(cookies) else logger.warning
            log("client.context_cookie_seed_unavailable")
            return
        try:
            await self._context.add_cookies(
                [
                    {"name": name, "value": value, "url": _FLOW_COOKIE_URL}
                    for name, value in self._preread_flow_cookies.items()
                ]
            )
            logger.info(
                "client.context_cookies_seeded",
                seeded_count=len(self._preread_flow_cookies),
                seeded_session=_FLOW_SESSION_COOKIE in self._preread_flow_cookies,
            )
        except Exception as exc:  # noqa: BLE001 — seeding must never break the launch
            logger.warning("client.context_cookie_seed_error", error=type(exc).__name__)

    async def _acquire_lease(self) -> None:
        """Take the profile lease, unless this client already holds it."""
        if self._lease is None:
            try:
                # aacquire so a #478 opt-in wait polls with asyncio.sleep instead
                # of blocking the event loop (daemon tasks share it).
                self._lease = await ProfileLease(self.profile_dir).aacquire()
            except ProfileLockedError as exc:
                # Metadata-only incident BEFORE any Chrome exists (S07); the
                # partial-setup guard's _close_browser_resources finalizes it.
                if self._recorder is not None:
                    ref = await self._recorder.capture_metadata_only(exc, phase="profile_lease")
                    if ref is not None and exc.incident_ref is None:
                        exc.incident_ref = ref
                raise

    async def _enter_setup(self) -> None:
        """Body of __aenter__ after the Playwright driver starts.

        Extracted so __aenter__ can wrap it in a partial-setup leak guard
        (a failed launch must not orphan a chrome process).
        """
        # Invariant: __aenter__ sets self._pw immediately before calling us.
        assert self._pw is not None
        kwargs = self._persistent_context_kwargs()
        if self._recorder is not None:
            self._recorder.note_har_pre_launch(self.settings.har_path)
        # Own the profile BEFORE Chrome launches. Acquire here (not earlier):
        # _preread_flow_session_cookies (run by __aenter__ just before) may itself momentarily own a
        # headless context on this profile (its cookie-decrypt fallback), which
        # takes and releases its own lease first — acquiring earlier would make
        # this a same-process double-acquire. Contention raises ProfileLockedError
        # (exit 11) here, before any Chrome process starts.
        await self._acquire_lease()
        # Guard AFTER the lease (#478 review): during an opt-in lease wait the
        # holder rewrites 'Last Version' exactly as it releases, so a
        # pre-wait check would validate a stale value (TOCTOU). A raise here
        # is safe post-acquire: the partial-setup leak guard releases the
        # lease via _close_browser_resources.
        await asyncio.to_thread(self._log_and_guard_launch, kwargs)
        # We own the profile now — one-time Windows DACL sweep for profiles
        # created before #472 (marker-gated stat afterwards; no-op off Windows).
        ensure_profile_hardened(self.profile_dir)
        disable_translate_offer(self.profile_dir)
        self._context = await self._launch_persistent_context(kwargs)
        # Attach journal listeners BEFORE any navigation/submission that can
        # produce relevant traffic (design §6.2 step 2, S30).
        self._attach_recorder_context(self._context)
        # Hide the automation flag so reCAPTCHA Enterprise doesn't score
        # the session as a bot — navigator.webdriver=true causes low-score
        # tokens and HTTP 403 on batchGenerateImages.
        await self._context.add_init_script(
            "Object.defineProperty(navigator,'webdriver',{get:()=>undefined})",
        )
        # issue #222: log whether the headed context loaded the Flow session
        # cookie and, if not (macOS can't decrypt the on-disk store), seed it
        # from the pre-launch snapshot.
        await self._ensure_context_session_cookie()
        # Open ``Settings.concurrency`` Pages inside the one persistent
        # BrowserContext. ``launch_persistent_context`` opens one Page by
        # default; reuse it as slot 0 to avoid an unused N+1 Page.
        n = max(1, self.settings.concurrency)
        self._pages = await self._open_page_pool(n)
        # Console/page-error listeners on every pooled page; the context-level
        # "page" event (attached above) covers pages observed later (S16).
        for pooled in self._pages:
            self._attach_recorder_page(pooled)
        # asyncio.Queue gives FIFO checkout/checkin with no manual locking.
        # ``maxsize=n`` makes the upper bound STRUCTURAL — a double-checkin
        # (bug in a future caller) raises QueueFull rather than silently
        # corrupting the pool. The generic parameter satisfies pyright strict.
        self._page_queue = asyncio.Queue[Page](maxsize=n)
        for p in self._pages:
            self._page_queue.put_nowait(p)
        # Back-compat alias for callers that still touch ``self._page``
        # directly. T3 removes the field entirely.
        self._page = self._pages[0]
        # Bootstrap navigation so cookies + JS context are loaded before any
        # API call. Many endpoints 401 if you POST cold without an active page.
        # (Phase 3 deferred ``_new_session_id`` flake is addressed in T3 by
        # re-minting reCAPTCHA inside each retry loop on the worker's own
        # Page; no session-id work happens in T2.)
        await self._bootstrap_and_resolve_locale()

        # --- Step 2: Resolve and set up transport, passing the live Page so
        # S1 can share this context rather than opening its own.
        await self._setup_transport()

    async def _launch_persistent_context(self, kwargs: JsonObject) -> BrowserContext:
        """Launch the context and classify profile access versus contention failures."""
        assert self._pw is not None
        try:
            context = await self._pw.chromium.launch_persistent_context(**kwargs)
        except Exception as exc:
            raise_if_sandbox_unavailable(exc)
            # Before _is_target_closed: an access denial can arrive as a
            # TargetClosedError too, and must not be reported as contention.
            if _is_profile_access_denied(exc):
                raise ProfileAccessError(
                    detail=(
                        f"Chrome cannot create runtime files under {self.profile_dir}; "
                        "the directory is not writable by this process"
                    ),
                ) from exc
            if _is_target_closed(exc):
                # A TargetClosedError at LAUNCH usually means the profile dir
                # is held by another Chrome — most commonly a stale browser
                # leaked by a crashed prior run (issue #293) or a concurrent
                # gflow run. It CAN also be an unrelated startup crash, so
                # the original error is carried in the detail and the wording
                # hedges rather than asserts.
                first_line = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
                locked = ProfileLockedError(
                    detail=(
                        f"the browser exited immediately while launching on profile "
                        f"dir {self.profile_dir} — most likely another Chrome holds "
                        f"it (original error: {first_line})"
                    ),
                    remediation_hint=(
                        "Another gflow run — or a stale Chrome left by a crashed one "
                        "— may hold this profile. Close Chrome windows using this "
                        "profile (or kill the Chrome processes — chrome.exe on "
                        "Windows — whose command line names the profile dir) and "
                        "re-run, or use a different --profile. If no such process "
                        "exists, the browser crashed at startup for another reason; "
                        "see the original error above."
                    ),
                )
                # This launch-crash contention (#293's stale-Chrome case) is the
                # COMMON profile-lock path — it gets the same metadata-only
                # incident the lease-contention raise does (S07).
                if self._recorder is not None:
                    ref = await self._recorder.capture_metadata_only(locked, phase="browser_launch")
                    if ref is not None and locked.incident_ref is None:
                        locked.incident_ref = ref
                raise locked from exc
            # Last: a generic Error that names the profile as in use (#984, the user's
            # own Chrome). A read-only profile and #293's TargetClosedError share the
            # header and are handled above, with their own hints and incident.
            if (in_use := profile_in_use_error(exc, self.profile_dir)) is not None:
                raise in_use from exc
            raise
        if not kwargs.get("headless", False):
            hide_offscreen_window_on_macos(self.profile_dir, self.settings.browser_window_position)
        return context

    async def _open_page_pool(self, n: int) -> list[Page]:
        """Open ``n`` Pages in the context, reusing the default Page as slot 0."""
        assert self._context is not None
        pages: list[Page] = []
        if self._context.pages:
            pages.append(self._context.pages[0])
            for _ in range(n - 1):
                pages.append(await self._context.new_page())
        else:
            for _ in range(n):
                pages.append(await self._context.new_page())
        return pages

    async def _setup_transport(self) -> None:
        """Resolve and set up ``self.transport``, passing the live Page so S1 can share it.

        Branch on the discriminating types (str, None) so pyright narrows
        the else-branch to FlowTransportStrategy. We deliberately avoid
        `@runtime_checkable` on the Protocol — that would freeze its
        public surface and constrain future evolution.
        """
        inp = self._transport_input
        config = self._build_transport_setup()
        if inp is None or isinstance(inp, str):
            # Standalone-only guard: bearer/sapisidhash (S2/S3) discard the shared
            # page and re-acquire the profile lease in their own setup(), so with
            # this client already holding self._lease they self-lock with an opaque
            # ProfileLockedError. Refuse fast with a clear message. Only fires when
            # the lease is actually held (i.e. inside a live client), so the same
            # transports stay usable standalone.
            if self._lease is not None:
                resolved = resolve_transport_name(inp)
                if resolved in STANDALONE_ONLY_TRANSPORTS:
                    raise ConfigurationError(
                        f"Transport {resolved!r} cannot run inside FlowApiClient: it "
                        "acquires its own profile lease during setup and would "
                        "self-lock against the client's lease. Use 'ui_automation' or "
                        f"'evaluate_fetch', or drive {resolved!r} standalone.",
                    )
            # Client-owned: resolve from factory, run full lifecycle.
            # Pass self._page so S1 can reuse the already-open context.
            # S2 and S3 accept and ignore the page= kwarg.
            self.transport = make_transport(inp)
            # Hand the transport its output/storage wiring through the public
            # typed seam so debug screenshots (#18) + video downloads land where
            # the caller expects. Transports that don't opt in are left alone.
            self._apply_transport_setup(self.transport, config)
            await self.transport.setup(self.profile_dir, page=self._page)
            self._owns_transport = True
        else:
            # Caller-owned: pre-initialized FlowTransportStrategy instance.
            # Do NOT call setup() — the caller already did that. Config is still
            # applied (it's plain wiring, not a lifecycle resource we own).
            self.transport = inp
            self._owns_transport = False
            self._apply_transport_setup(self.transport, config)
        if self._recorder is not None:
            self._recorder.transport = getattr(
                self.transport, "name", type(self.transport).__name__
            )

    def _build_transport_setup(self) -> TransportSetup:
        """Assemble the immutable output/storage wiring handed to the transport."""
        rec = self._recorder
        return TransportSetup(
            account_locale=self._account_locale,
            out_dir=self._out_dir,
            storage_uri=self.settings.storage_uri,
            output_dir=self.settings.output_dir,
            # #528: the transport sees request bodies the context-level network
            # listeners cannot decode. None when capture is off.
            record_generation_request=(
                rec.record_generation_request if rec is not None and rec.enabled else None
            ),
        )

    def _apply_transport_setup(
        self, transport: FlowTransportStrategy, config: TransportSetup
    ) -> None:
        """Pass typed setup through the public seam, if the transport opts in.

        Replaces the old ``hasattr``-guarded writes into ``transport.__dict__``:
        the ``isinstance`` gate keeps transports that need no such wiring
        untouched, exactly as the old guard did."""
        if isinstance(transport, SupportsTransportSetup):
            transport.apply_setup(config)

    async def __aexit__(self, *exc: object) -> None:
        # _close_browser_resources is fully guarded internally and always resets
        # the pool fields (even if context.close raises), so the client is left
        # in a clean state without a separate finally block here.
        try:
            if self._owns_transport and self.transport is not None:
                try:
                    await self.transport.teardown()
                except Exception:
                    logger.warning("transport_teardown_error", exc_info=True)
        finally:
            await self._close_browser_resources(release_lease=True)

    def _release_lease(self) -> None:
        """Release the profile lease if held."""
        if self._lease is not None:
            self._lease.release()
            self._lease = None

    async def _close_browser_resources(self, *, release_lease: bool = True) -> None:
        """Close the BrowserContext and stop the Playwright driver, best-effort.

        Shared by :meth:`__aexit__` and :meth:`__aenter__`'s partial-setup
        guard so a failed launch can't orphan a chrome process that then locks
        the profile dir.

        Cancellation-complete (D4): each teardown step runs through
        :func:`run_teardown_step` (bounded + shielded), so a ``CancelledError``
        landing mid-context-close cannot skip the driver stop below and cannot
        skip the lease release in ``finally``. The original cancellation is
        captured and re-raised LAST, after every ownership-release step has run.
        Teardown order: (4) close context/browser -> stop driver;
        (6) release the profile lease if release_lease is True.
        """
        # Stop accepting incident events and detach listeners BEFORE the
        # context closes — late callbacks become no-ops (design §6.2 step 7).
        self._detach_recorder()
        cancelled: BaseException | None = None
        # Cell (not a bare bool) so the wrapper coroutine below can record the
        # GRACEFUL-close outcome through run_teardown_step, which discards
        # coroutine results and returns only cancellation. "not cancelled" is
        # NOT "closed cleanly" — a timed-out/force-closed context must reach
        # the recorder as close_ok=False or a truncated HAR could be stamped
        # "complete" (har-honesty contract, design §5.6).
        close_result = [False]
        try:
            if self._context is not None:
                # Bounded close + force-close fallback (issue #293) — shared
                # with the transports' own-context teardowns via _engine.
                context = self._context

                async def _close_context_recording() -> None:
                    close_result[0] = await close_context_bounded(context, owner="client")

                cancelled = (
                    await run_teardown_step(
                        _close_context_recording(),
                        timeout=CONTEXT_TEARDOWN_TIMEOUT_S,
                        owner="client",
                        step="context_close",
                    )
                    or cancelled
                )
                # HAR files hold live auth cookies/bearer tokens — higher
                # sensitivity than the CDP lockfile the (now-removed) packaged
                # CDP lifecycle used to harden in browser_manager.py. Playwright
                # writes the HAR lazily on this close, so this is the earliest
                # point the file exists; best-effort only (never fail teardown
                # over a permission tweak). Belongs on the context-present path:
                # a context was launched, so the HAR was written here.
                if self.settings.har_path is not None:
                    try:
                        self.settings.har_path.chmod(0o600)
                    except OSError:
                        logger.warning("client.har_chmod_failed", exc_info=True)
            else:
                # No context was ever launched (metadata-only incidents):
                # nothing to flush, so finalization state is trivially clean.
                close_result[0] = True
            # Context close established the HAR state — finalize every staged
            # manifest now (design §6.2 step 8). Bounded + shielded like every
            # teardown step; finalize_all itself never raises, so it cannot
            # mask a close/driver/lease failure.
            if self._recorder is not None:
                cancelled = (
                    await run_teardown_step(
                        self._recorder.finalize_all(close_ok=close_result[0] and cancelled is None),
                        timeout=CONTEXT_TEARDOWN_TIMEOUT_S,
                        owner="client",
                        step="incident_finalize",
                    )
                    or cancelled
                )
            if self._pw is not None:
                # pw.stop() awaits the Node driver's exit with no deadline of
                # its own — a wedged driver would hang teardown forever, so it
                # is bounded here. It runs even when the context close above was
                # abandoned by cancellation (driver stop force-kills chrome).
                cancelled = (
                    await run_teardown_step(
                        self._pw.stop(),
                        timeout=DRIVER_STOP_TIMEOUT_S,
                        owner="client",
                        step="driver_stop",
                    )
                    or cancelled
                )
        finally:
            # Field resets must survive even cancellation (Ctrl-C mid-close),
            # or a reused client holds references to a dead BrowserContext.
            self._pages = []
            self._page_queue = None
            self._page = None
            self._context = None
            self._pw = None
            if release_lease:
                self._release_lease()
        # Re-raise the original cancellation only after teardown completed, so a
        # cancelled close still stopped Playwright and released the lease.
        if cancelled is not None:
            raise cancelled

    async def relaunch(
        self, visibility: BrowserVisibility, *, unless_since: int | None = None
    ) -> None:
        """Relaunch the browser process under the held profile lease.

        Checks the display before touching anything, so a refused headed launch
        leaves the client intact. Then, inside ``transport.quiesce()`` when the
        transport has one, waits for every pool page to check back in, closes the
        context and driver, and launches a fresh browser at ``visibility``
        without releasing the lease. Relaunches are serialised; a page checkout
        arriving meanwhile waits for the new pool (or the failure). Each completed
        relaunch increments ``relaunch_generation`` before the gate reopens.

        ``unless_since`` is the generation a caller saw when its attempt started: when a
        relaunch has completed since, the fresh process already exists and nothing is done,
        so concurrent refusals in one window cost one relaunch.

        A failure marks the client unusable and raises :class:`RelaunchFailed`;
        a cancellation marks it unusable, closes best-effort and is re-raised.
        Either way the lease stays held until ``__aexit__``.
        """
        async with self._relaunch_lock:
            if self._unusable:
                raise RelaunchFailed("FlowApiClient is unusable after a failed browser relaunch")
            if unless_since is not None and self.relaunch_generation != unless_since:
                logger.info("client.relaunch_skipped", generation=self.relaunch_generation)
                return
            if self._lease is None:
                raise RuntimeError(
                    "FlowApiClient.relaunch() requires an active entered client holding a lease"
                )
            if not self._owns_transport:
                raise ConfigurationError(
                    "FlowApiClient cannot relaunch with a caller-owned transport: it was set "
                    "up on the current browser page and would be left on a closed context. "
                    "Pass a transport name instead of an instance.",
                )
            _check_display_server(visibility)
            quiesce = (
                self.transport.quiesce()
                if isinstance(self.transport, SupportsQuiesce)
                else contextlib.nullcontext()
            )
            # Lock order: quiesce first, then the old transport's page lock (a mint holds that
            # lock inside a gate slot). Holding it lets a running UI fallback finish before
            # the teardown, and makes one queued behind it find its transport torn down.
            page_lock = getattr(self.transport, "_generate_lock", None)
            if not isinstance(page_lock, asyncio.Lock):
                page_lock = contextlib.nullcontext()
            self._relaunch_gate.clear()
            try:
                async with quiesce, page_lock:
                    await self._drain_and_relaunch(visibility)
                    self.relaunch_generation += 1
            finally:
                self._relaunch_gate.set()

    async def _drain_page_pool(self) -> None:
        """Wait until every pool page is checked back in."""
        if self._page_queue is None:
            return
        for _ in self._pages:
            await self._page_queue.get()

    async def _drain_and_relaunch(self, visibility: BrowserVisibility) -> None:
        try:
            await self._drain_page_pool()
            if self.transport is not None:
                try:
                    await self.transport.teardown()
                except Exception:
                    logger.warning("transport_teardown_error", exc_info=True)
            await self._close_browser_resources(release_lease=False)
            self.visibility = visibility
            self.headless = visibility == BrowserVisibility.HEADLESS
            # The old recorder was frozen by the close; journal the new browser afresh.
            self._recorder = IncidentRecorder(self.settings)
            engine = active_engine()
            log_engine_selected(engine)
            if engine == BrowserEngine.PATCHRIGHT:
                self._pw = await resolve_async_playwright(engine)().start()
            else:
                self._pw = await async_playwright().start()
            await self._enter_setup()
        except Exception as exc:
            self._unusable = True
            await self._close_after_failed_relaunch()
            raise RelaunchFailed(f"Browser relaunch failed: {exc}") from exc
        except (asyncio.CancelledError, KeyboardInterrupt):
            self._unusable = True
            await self._close_after_failed_relaunch()
            raise

    async def _close_after_failed_relaunch(self) -> None:
        """Best-effort close that keeps the lease; never masks the original error."""
        try:
            await self._close_browser_resources(release_lease=False)
        except (Exception, asyncio.CancelledError):  # the caller re-raises the original
            logger.warning("client.relaunch_cleanup_error", exc_info=True)

    async def set_archived_media(
        self, media_id: str, project_id: str, *, archived: bool
    ) -> dict[str, Any]:
        """Move or restore a media item in Flow's restorable Trash via pGCYOe.

        Operates via browser page-context evaluation when the direct wire path
        falls back.
        """
        from gflow_cli.api.transports import _media_trash_wire  # noqa: PLC0415

        page = await self._checkout_page()
        try:
            return await _media_trash_wire.page_set_archived(
                page, media_id, project_id, archived=archived
            )
        finally:
            self._checkin_page(page)

    async def read_composer(self, project_id: str) -> str:
        """Which composer Flow serves on ``project_id``, no click on the project page (#1386)."""
        from gflow_cli.api.transports import _mc_agent_mode  # noqa: PLC0415

        page = await self._checkout_page()
        try:
            return await _mc_agent_mode.probe_composer(page, project_id)
        finally:
            self._checkin_page(page)

    async def trash_media(self, media_id: str, project_id: str) -> dict[str, Any]:
        """Move a media item to Flow's restorable Trash via pGCYOe."""
        return await self.set_archived_media(media_id, project_id, archived=True)

    async def restore_media(self, media_id: str, project_id: str) -> dict[str, Any]:
        """Restore a media item from Flow's Trash via pGCYOe."""
        return await self.set_archived_media(media_id, project_id, archived=False)

    async def list_collections(
        self, project_id: str, *, frames: list[object] | None = None
    ) -> tuple[list[Any], list[Any]]:
        """List Flow collections and items in ``project_id`` via ``Zzl0ze``."""
        from gflow_cli.api.transports import _collections_wire  # noqa: PLC0415

        page = await self._checkout_page()
        try:
            return await _collections_wire.page_list_collections(page, project_id, frames=frames)
        finally:
            self._checkin_page(page)

    async def create_collection(
        self,
        project_id: str,
        title: str,
        *,
        parent_collection_id: str | None = None,
    ) -> Any:
        """Create a Flow collection via ``Uxbujd``."""
        from gflow_cli.api.transports import _collections_wire  # noqa: PLC0415

        page = await self._checkout_page()
        try:
            return await _collections_wire.page_create_collection(
                page, project_id, title, parent_collection_id=parent_collection_id
            )
        finally:
            self._checkin_page(page)

    async def rename_collection(self, collection_id: str, project_id: str, title: str) -> Any:
        """Rename a Flow collection via ``O2COMe``."""
        from gflow_cli.api.transports import _collections_wire  # noqa: PLC0415

        page = await self._checkout_page()
        try:
            return await _collections_wire.page_rename_collection(
                page, collection_id, project_id, title
            )
        finally:
            self._checkin_page(page)

    async def delete_collection(self, collection_id: str, project_id: str) -> None:
        """Delete a Flow collection via ``cz8Z4b``."""
        from gflow_cli.api.transports import _collections_wire  # noqa: PLC0415

        page = await self._checkout_page()
        try:
            await _collections_wire.page_delete_collection(page, collection_id, project_id)
        finally:
            self._checkin_page(page)

    async def move_media_to_collection(
        self,
        item_ids: list[str],
        project_id: str,
        collection_id: str | None,
    ) -> list[dict[str, Any]]:
        """Move media items into ``collection_id`` (or root) via ``pGCYOe``."""
        from gflow_cli.api.transports import _collections_wire  # noqa: PLC0415

        page = await self._checkout_page()
        try:
            return await _collections_wire.page_move_to_collection(
                page, item_ids, project_id, collection_id
            )
        finally:
            self._checkin_page(page)

    async def health_check(self) -> bool:
        """Return True if the browser context is alive and on a Google domain.

        Safe to call from long-lived workers. Returns False (never raises) on
        TargetClosedError or any other exception so callers can branch without
        try/except.
        """
        if self._page_queue is None:
            return False
        try:
            page = await self._checkout_page()
            try:
                hostname: str = await page.evaluate("() => document.location.hostname")
                # #690: ".google" alone covered only the OLD host (labs.google).
                # A migrated account sits on flow.google.com, which ends in
                # ".com" and is not "google.com", so a perfectly healthy page
                # was reported unhealthy. The leading dot is load-bearing —
                # it is what keeps "evilgoogle.com" out.
                return hostname == "google.com" or hostname.endswith((".google", ".google.com"))
            finally:
                self._checkin_page(page)
        except Exception:
            logger.debug("health_check_failed", exc_info=True)
            return False
