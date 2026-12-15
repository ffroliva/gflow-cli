"""S1 EvaluateFetchTransport — Playwright page.evaluate(fetch).

Mirrors the existing Compiled Growth Worker's proven approach. Flow's own
JavaScript layer attaches the Authorization: Bearer header before fetch()
leaves the browser. page.request.post() bypasses that JS layer — this
strategy avoids that pitfall by firing fetch from inside the page context.

Lifecycle:
    setup(profile_dir)           — launch own persistent context, open page, navigate to Flow.
    setup(profile_dir, page=p)   — shared-page path: reuse caller's Page, skip own launch.
    generate_images(*)           — page.evaluate("async (args) => fetch(...)").
    refresh_auth()               — re-navigate to Flow URL to refresh page-context tokens.
    teardown()                   — close page + context + stop playwright (idempotent).
                                   No-op when _owns_playwright is False (caller owns context).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from playwright.async_api import Page

    from gflow_cli.api.dto import GeneratedImage

import structlog

from gflow_cli.api.generation_route import MEASURED_DIRECT_ASPECTS
from gflow_cli.api.image import (
    GenerateImageRequest,
    _build_batch_generate_images_body,
)
from gflow_cli.api.transports._common import (
    FLOW_URL,
    PER_CALL_TIMEOUT_S,
    await_url_settled,
    interpret_response,
    mint_batch_id,
    unsupported_image_aspect_error,
)
from gflow_cli.errors import (
    AuthExpiredError,
    TransportTimeoutError,
    WafRejectionError,
)
from gflow_cli.profile_lease import ProfileLease

log = structlog.get_logger(__name__)

# JS snippet fired from inside the page context — credentials:'include' ensures
# Flow's own JS attaches the Bearer header before the request leaves the browser.
_FETCH_JS = """
async (args) => {
    const r = await fetch(args.url, {
        method: 'POST',
        headers: {'content-type': 'text/plain;charset=UTF-8'},
        body: args.body,
        credentials: 'include',
    });
    return {status: r.status, body: await r.text()};
}
""".strip()

_BATCH_GENERATE_URL_TEMPLATE = (
    "https://aisandbox-pa.googleapis.com/v1/projects/{project_id}/flowMedia:batchGenerateImages"
)


class _ResponseLike:
    """Adapts the dict returned by page.evaluate to the httpx-like interface
    expected by interpret_response (which reads .status_code and .text)."""

    __slots__ = ("status_code", "text")

    def __init__(self, status_code: int, text: str) -> None:
        self.status_code = status_code
        self.text = text


class EvaluateFetchTransport:
    """S1 — page.evaluate fetch strategy.

    The safest known-working approach: fetch fires from inside the page's JS
    context so Flow's own scripts attach the Authorization header.

    Single-flight per ``profile_dir`` — do not share a profile directory across
    concurrent processes. Chromium holds an exclusive lockfile on the
    user-data-dir; two ``EvaluateFetchTransport.setup()`` calls against the
    same profile will conflict. See spec § 5.4.4. S2 and S3 are
    concurrent-safe after their initial setup capture.
    """

    name = "evaluate_fetch"

    def __init__(self) -> None:
        self._pw_cm: Any | None = None
        self._ctx: Any | None = None
        self._page: Any | None = None
        self._setup_done: bool = False
        # Tracks whether THIS instance opened its own Playwright context.
        # False when setup() was called with page= (shared-page path, spec § 5.4.4).
        # teardown() is a no-op for Playwright resources when False.
        self._owns_playwright: bool = False
        # Cross-process profile lease (D3). Held only on the own-context path;
        # None on the shared-page path (caller owns the context and its lease).
        self._lease: ProfileLease | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def setup(self, profile_dir: Path, *, page: Page | None = None) -> None:
        """Launch a persistent Playwright context and navigate to Flow.

        Idempotent — a second call is a no-op.

        When ``page`` is provided (shared-page path), the strategy stores the
        caller's Page and marks ``_owns_playwright = False`` — teardown() will
        NOT close the context or stop playwright; that responsibility stays with
        the caller (FlowApiClient).  This eliminates the Chromium lockfile
        conflict described in spec § 5.4.4.

        When ``page`` is None (back-compat / standalone use), the strategy
        opens its own context as before with ``_owns_playwright = True``.
        """
        if self._setup_done:
            return

        if page is not None:
            # Shared-page path: caller owns Playwright lifecycle.
            self._page = page
            self._owns_playwright = False
            self._setup_done = True
            log.info("evaluate_fetch.setup_shared_page")
            return

        # Own-context path: strategy owns the full Playwright lifecycle.
        # Lazy import: keeps module-level import cheap when other transports
        # are selected; only imported when S1 is actually used.
        from playwright.async_api import async_playwright

        pw_cm = async_playwright()
        self._pw_cm = pw_cm
        # Mark ownership BEFORE the risky operations so partial-setup teardown
        # can correctly identify "we own this pw_cm, close it on failure".
        # Without this, a failure between __aenter__ and the end of setup would
        # leak the open Playwright handles (teardown's `if _owns_playwright`
        # guard would skip the close).
        self._owns_playwright = True
        try:
            # Own the profile BEFORE Chrome launches (D3). Contention raises
            # ProfileLockedError here; the except below routes to teardown, which
            # releases the lease. aacquire so a #478 opt-in wait polls with
            # asyncio.sleep instead of blocking the event loop.
            self._lease = await ProfileLease(profile_dir).aacquire()
            # #477 guard AFTER the lease: a pre-wait check would validate a
            # 'Last Version' the holder rewrites as it releases (TOCTOU).
            from gflow_cli.browser_manager import (
                configured_browser_binary,
                disable_features_args,
                ensure_profile_engine_compatible,
            )
            from gflow_cli.config import BrowserEngine

            # Only the configured binary is added here: this transport launched bundled
            # Chromium before, and a profile marker must not silently change that.
            binary = configured_browser_binary()
            ensure_profile_engine_compatible(profile_dir, None, executable_path=binary)
            pw = await pw_cm.__aenter__()
            ctx = await pw.chromium.launch_persistent_context(
                str(profile_dir),
                **cast("Any", {"executable_path": binary} if binary is not None else {}),
                headless=True,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--password-store=basic",
                    *disable_features_args(BrowserEngine.PLAYWRIGHT),
                ],
                viewport={"width": 1280, "height": 720},
                locale="en-US",
            )
            self._ctx = ctx
            new_page = await ctx.new_page()
            self._page = new_page
            await new_page.goto(FLOW_URL, wait_until="domcontentloaded", timeout=30_000)
            # #584: this transport's whole job is `page.evaluate` fetch calls.
            # A locale redirect landing mid-evaluate raises "Execution context
            # was destroyed", intermittently and unattributably.
            await await_url_settled(new_page)
            self._setup_done = True
            log.info("evaluate_fetch.setup_done", profile=str(profile_dir))
        except BaseException:
            await self.teardown()
            raise

    async def refresh_auth(self) -> None:
        """Re-navigate to Flow URL to refresh page-context tokens.

        For S1 the browser still holds valid cookies — a simple re-nav is
        enough to let Flow's JS re-attach fresh Bearer tokens. If navigation
        itself fails, raise AuthExpiredError so the caller can surface a
        clear remediation hint.
        """
        if not self._setup_done or self._page is None:
            msg = "evaluate_fetch: cannot refresh — setup not done"
            raise AuthExpiredError(msg)
        try:
            await self._page.goto(FLOW_URL, wait_until="domcontentloaded", timeout=30_000)
            # #584: do not report auth as refreshed while the page is still
            # moving — the caller acts on that signal immediately.
            await await_url_settled(self._page)
            log.info("evaluate_fetch.refresh_auth_done")
        except Exception as exc:
            msg = f"evaluate_fetch: refresh navigation failed: {exc}"
            raise AuthExpiredError(msg) from exc

    async def generate_images(
        self,
        *,
        project_id: str | None,
        request: GenerateImageRequest,
        name_resolver: Callable[[str], str | None] | None = None,  # noqa: ARG002 - picker-only (#546)
    ) -> list[GeneratedImage]:
        """Generate images via page.evaluate fetch.

        Enforces a 30 s wall-clock budget. On HTTP 401, calls refresh_auth()
        and retries exactly once; a second 401 raises AuthExpiredError.

        ``project_id`` is required by this transport (used in the REST URL).
        Pass ``None`` only via :class:`UiAutomationTransport`, which creates
        its own project internally.
        """
        if request.aspect not in MEASURED_DIRECT_ASPECTS:
            raise unsupported_image_aspect_error(
                request.aspect,
                surface="the experimental evaluate_fetch transport",
                remedy="drop --transport / GFLOW_CLI_TRANSPORT to use the default transport",
            )
        if project_id is None:
            msg = "EvaluateFetchTransport requires an explicit project_id"
            raise ValueError(msg)
        return await self._generate_images_inner(
            project_id=project_id,
            request=request,
            is_retry=False,
        )

    async def _generate_images_inner(
        self,
        *,
        project_id: str,
        request: GenerateImageRequest,
        is_retry: bool,
    ) -> list[GeneratedImage]:
        """Internal implementation; ``is_retry`` tracks single-retry state."""
        if self._page is None:
            msg = "evaluate_fetch: setup() must be called before generate_images()"
            raise RuntimeError(msg)

        seed = (
            int(hashlib.sha256(request.refs[0].name.encode("utf-8")).hexdigest(), 16) % 2**31
            if request.refs
            else int(time.time())
        )
        body = _build_batch_generate_images_body(
            request,
            project_id=project_id,
            batch_id=mint_batch_id(),
            seed=seed,
            session_id=f";{int(time.time() * 1000)}",
        )
        url = _BATCH_GENERATE_URL_TEMPLATE.format(project_id=project_id)

        try:
            raw: dict[str, Any] = await asyncio.wait_for(
                self._page.evaluate(
                    _FETCH_JS,
                    {"url": url, "body": json.dumps(body)},
                ),
                timeout=PER_CALL_TIMEOUT_S,
            )
        except TimeoutError as exc:
            msg = f"evaluate_fetch: page.evaluate hung > {PER_CALL_TIMEOUT_S}s"
            raise TransportTimeoutError(
                msg,
            ) from exc

        return await self._handle_response(
            raw,
            project_id=project_id,
            request=request,
            is_retry=is_retry,
        )

    async def teardown(self) -> None:
        """Close the page, context, and playwright instance. Idempotent.

        When ``_owns_playwright`` is False (shared-page path), this method is a
        no-op for Playwright resources — the caller (FlowApiClient) owns the
        context and is responsible for closing it.  Internal state flags are
        still reset so a reused instance is clean.
        """
        if self._owns_playwright:
            if self._ctx is not None:
                from gflow_cli.api._engine import close_context_bounded  # noqa: PLC0415

                try:
                    await close_context_bounded(self._ctx, owner="evaluate_fetch")
                finally:
                    self._ctx = None
                    self._page = None

            if self._pw_cm is not None:
                try:
                    await self._pw_cm.__aexit__(None, None, None)
                except Exception:
                    log.warning("evaluate_fetch.teardown: pw_cm.__aexit__() failed", exc_info=True)
                finally:
                    self._pw_cm = None

        # Release the profile lease last — after context + driver are down (D3).
        # No-op on the shared-page path (lease is None).
        if self._lease is not None:
            self._lease.release()
            self._lease = None
        self._setup_done = False
        self._owns_playwright = False
        log.info("evaluate_fetch.teardown_done")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _handle_response(
        self,
        raw: dict[str, Any],
        *,
        project_id: str,
        request: GenerateImageRequest,
        is_retry: bool,
    ) -> list[GeneratedImage]:
        status: int = int(raw.get("status", 0))
        body_text: str = raw.get("body", "")

        if status == 401:
            if is_retry:
                msg = "evaluate_fetch: HTTP 401 persisted after refresh — session expired"
                raise AuthExpiredError(
                    msg,
                )
            # First 401: refresh then retry exactly once.
            await self.refresh_auth()
            return await self._generate_images_inner(
                project_id=project_id,
                request=request,
                is_retry=True,
            )

        if status == 403:
            msg = f"evaluate_fetch: HTTP 403 — WAF/fingerprint rejection: {body_text[:200]}"
            raise WafRejectionError(
                msg,
            )

        # Delegate all other status codes (200, 429, 5xx, etc.) to the shared
        # interpreter from _common so error taxonomy stays consistent across
        # all three strategies.
        resp = _ResponseLike(status_code=status, text=body_text)
        return interpret_response("evaluate_fetch", resp)
