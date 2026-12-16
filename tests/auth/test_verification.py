from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from playwright.async_api import Error as PlaywrightError

from gflow_cli.auth.verification import (
    FlowSessionOutcome,
    FlowSessionStatus,  # noqa: F401 — imported to assert it's part of the public API
    evaluate_session_response,
    verify_flow_profile,
    verify_flow_session,
)
from gflow_cli.errors import ProfileLockedError, SecurityError
from tests.fixtures.settings_mock import NO_PROXY

# Representative authenticated /api/auth/session body. Sanitised — no real
# PII. Pins the endpoint contract: if Google changes the response shape, the
# AUTHENTICATED assertions below fail loudly instead of the change going silent.
AUTHENTICATED_BODY = json.dumps(
    {
        "user": {
            "name": "Test User",
            "email": "test.user@example.com",
            "image": "https://lh3.googleusercontent.com/a/fake",
        },
        "expires": "2026-06-16T08:39:21.000Z",
    }
)


class TestEvaluateSessionResponse:
    def test_authenticated_user_with_email(self) -> None:
        status = evaluate_session_response(
            200, AUTHENTICATED_BODY, google_session=True, source="chrome"
        )
        assert status.outcome is FlowSessionOutcome.AUTHENTICATED
        assert status.authenticated is True
        assert status.user_email == "test.user@example.com"
        assert status.detail == "Flow app session verified."

    def test_empty_session_with_google_cookie(self) -> None:
        status = evaluate_session_response(200, "{}", google_session=True, source="chrome")
        assert status.outcome is FlowSessionOutcome.GOOGLE_SESSION_ONLY
        assert status.authenticated is False
        assert status.user_email is None

    def test_empty_session_no_google_cookie(self) -> None:
        status = evaluate_session_response(200, "{}", google_session=False, source="chrome")
        assert status.outcome is FlowSessionOutcome.NO_SESSION

    def test_null_user_does_not_crash(self) -> None:
        status = evaluate_session_response(
            200, '{"user": null}', google_session=False, source="chrome"
        )
        assert status.outcome is FlowSessionOutcome.NO_SESSION

    def test_null_user_with_google_cookie(self) -> None:
        status = evaluate_session_response(
            200, '{"user": null}', google_session=True, source="chrome"
        )
        assert status.outcome is FlowSessionOutcome.GOOGLE_SESSION_ONLY

    @pytest.mark.parametrize(
        "body",
        [
            '{"user": {"name": "x"}}',  # user present, no email key
            '{"user": {"email": ""}}',  # empty-string email
            '{"user": ["not", "a", "dict"]}',  # user is not a dict
            "[]",  # JSON array, not an object
            '{"user":',  # truncated JSON
            "",  # empty body
            "   ",  # whitespace only
            "not json at all",  # garbage
        ],
    )
    def test_unexpected_or_malformed_body_is_verification_error(self, body: str) -> None:
        status = evaluate_session_response(200, body, google_session=True, source="chrome")
        assert status.outcome is FlowSessionOutcome.VERIFICATION_ERROR
        assert status.detail == "Could not verify the Flow session."

    @pytest.mark.parametrize("status_code", [302, 401, 403, 404, 500, 503])
    def test_non_200_is_verification_error(self, status_code: int) -> None:
        # google_session is irrelevant on the error path.
        status = evaluate_session_response(
            status_code, AUTHENTICATED_BODY, google_session=True, source="chrome"
        )
        assert status.outcome is FlowSessionOutcome.VERIFICATION_ERROR

    def test_source_is_passed_through(self) -> None:
        status = evaluate_session_response(200, "{}", google_session=False, source="internal")
        assert status.source == "internal"


# ---------------------------------------------------------------------------
# verify_flow_session — async headless probe
# ---------------------------------------------------------------------------


def _build_verify_mock(
    *,
    cookies: list[dict] | None = None,
    response_status: int = 200,
    response_body: str = "{}",
    get_side_effect: object = None,
) -> tuple[MagicMock, MagicMock]:
    """Return (mock_async_playwright, mock_ctx) for verify_flow_session.

    Mocks the headless persistent context: ctx.cookies(), ctx.request.get()
    (an APIResponse-like object with `.status` and async `.text()`), and
    ctx.close(). Patch target for the shim is gflow_cli.auth.strategies.
    """
    if cookies is None:
        cookies = [{"name": "SAPISID", "value": "x"}]

    mock_resp = MagicMock(name="resp")
    mock_resp.status = response_status
    mock_resp.text = AsyncMock(return_value=response_body)

    mock_request = MagicMock(name="request")
    if get_side_effect is not None:
        mock_request.get = AsyncMock(side_effect=get_side_effect)
    else:
        mock_request.get = AsyncMock(return_value=mock_resp)

    mock_ctx = MagicMock(name="ctx")
    mock_ctx.cookies = AsyncMock(return_value=cookies)
    mock_ctx.request = mock_request
    mock_ctx.close = AsyncMock()

    mock_pw_obj = MagicMock(name="pw")
    mock_pw_obj.chromium.launch_persistent_context = AsyncMock(return_value=mock_ctx)

    mock_cm = MagicMock(name="cm")
    mock_cm.__aenter__ = AsyncMock(return_value=mock_pw_obj)
    mock_cm.__aexit__ = AsyncMock(return_value=False)

    mock_ap = MagicMock(name="async_playwright", return_value=mock_cm)
    return mock_ap, mock_ctx


class TestVerifyFlowSession:
    @pytest.fixture(autouse=True)
    def _browser_cookie3_route(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """These tests drive the browser_cookie3 read, which macOS skips (see
        tests/auth/test_cookies.py); run them on the non-macOS route there too."""
        monkeypatch.setattr("gflow_cli.auth.cookies._SKIP_DIRECT_READ", False)

    @pytest.fixture
    def gflow_home(self, tmp_path: Path) -> Path:
        home = tmp_path / "gflow_home"
        home.mkdir()
        return home

    @pytest.mark.asyncio
    async def test_authenticated_profile(self, gflow_home: Path) -> None:
        profile = gflow_home / "profile_default"
        profile.mkdir()
        mock_ap, mock_ctx = _build_verify_mock(response_body=AUTHENTICATED_BODY)
        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_session(profile, channel="chrome", source="chrome")
        assert status.outcome is FlowSessionOutcome.AUTHENTICATED
        assert status.user_email == "test.user@example.com"
        mock_ctx.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_probe_wraps_launch_in_profile_lease(
        self, gflow_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """verify_flow_session owns the profile for its headless probe context:
        acquire before launch, release after the context closes (D3)."""
        from gflow_cli.profile_lease import ProfileLease

        profile = gflow_home / "profile_default"
        profile.mkdir()

        events: list[str] = []

        def acq(self: ProfileLease) -> ProfileLease:
            events.append("acquire")
            return self

        monkeypatch.setattr(ProfileLease, "acquire", acq)
        monkeypatch.setattr(ProfileLease, "release", lambda self: events.append("release"))

        mock_ap, mock_ctx = _build_verify_mock(response_body=AUTHENTICATED_BODY)
        chromium = mock_ap.return_value.__aenter__.return_value.chromium
        original_launch = chromium.launch_persistent_context

        async def _launch(*a: object, **k: object) -> object:
            events.append("launch")
            return await original_launch(*a, **k)

        chromium.launch_persistent_context = _launch

        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
        ):
            mock_settings.return_value.home = gflow_home
            await verify_flow_session(profile, channel="chrome", source="chrome")
        assert events == ["acquire", "launch", "release"]

    @pytest.mark.asyncio
    async def test_authenticated_profile_httpx(self, gflow_home: Path) -> None:
        profile = gflow_home / "profile_default"
        profile.mkdir()

        fake_bc3 = MagicMock()
        fake_bc3.chrome.return_value = [
            SimpleNamespace(name="SAPISID", value="google", domain=".google.com"),
            SimpleNamespace(
                name="__Secure-next-auth.session-token",
                value="flow-session",
                domain="labs.google",
            ),
        ]

        fake_resp = MagicMock(status_code=200, text=AUTHENTICATED_BODY)
        fake_client = MagicMock()
        fake_client.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client.__aexit__ = AsyncMock(return_value=False)
        fake_client.get = AsyncMock(return_value=fake_resp)

        fake_httpx = MagicMock()
        fake_httpx.AsyncClient.return_value = fake_client

        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch(
                "gflow_cli.auth.cookies.get_cookies_path",
                return_value=Path("/fake/Cookies"),
            ),
            patch.dict(sys.modules, {"browser_cookie3": fake_bc3, "httpx": fake_httpx}),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_profile(profile)

        assert status.outcome is FlowSessionOutcome.AUTHENTICATED
        assert status.user_email == "test.user@example.com"
        _, client_kwargs = fake_httpx.AsyncClient.call_args
        assert client_kwargs["cookies"] == {"__Secure-next-auth.session-token": "flow-session"}
        assert client_kwargs["follow_redirects"] is False

    @pytest.mark.asyncio
    async def test_profile_outside_home_raises_security_error_httpx(self, gflow_home: Path) -> None:
        outside = gflow_home.parent / "outside_profile"
        outside.mkdir()
        with patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings:
            mock_settings.return_value.home = gflow_home
            with pytest.raises(SecurityError):
                await verify_flow_profile(outside)

    @pytest.mark.asyncio
    async def test_missing_cookie_store_is_no_session(self, gflow_home: Path) -> None:
        profile = gflow_home / "profile_default"
        profile.mkdir()

        fake_resp = MagicMock(status_code=200, text="{}")
        fake_client = MagicMock()
        fake_client.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client.__aexit__ = AsyncMock(return_value=False)
        fake_client.get = AsyncMock(return_value=fake_resp)

        fake_httpx = MagicMock()
        fake_httpx.AsyncClient.return_value = fake_client

        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch(
                "gflow_cli.auth.cookies.get_cookies_path",
                side_effect=FileNotFoundError,
            ),
            patch.dict(sys.modules, {"httpx": fake_httpx}),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_profile(profile)

        assert status.outcome is FlowSessionOutcome.NO_SESSION
        _, client_kwargs = fake_httpx.AsyncClient.call_args
        assert client_kwargs["cookies"] == {}

    @pytest.mark.asyncio
    async def test_verification_error_on_browser_cookie_permission_error(
        self, gflow_home: Path
    ) -> None:
        profile = gflow_home / "profile_default"
        profile.mkdir()

        fake_bc3 = MagicMock()
        fake_bc3.chrome.side_effect = PermissionError("Permission denied")

        fake_httpx = MagicMock()

        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch(
                "gflow_cli.auth.cookies.get_cookies_path",
                return_value=Path("/fake/Cookies"),
            ),
            patch.dict(sys.modules, {"browser_cookie3": fake_bc3, "httpx": fake_httpx}),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_profile(profile)

        assert status.outcome is FlowSessionOutcome.VERIFICATION_ERROR

    @pytest.mark.asyncio
    async def test_playwright_fallback_requires_chrome_marker(self, gflow_home: Path) -> None:
        profile = gflow_home / "profile_default"
        profile.mkdir()

        class BrowserCookieError(Exception):
            pass

        fake_bc3 = MagicMock()
        fake_bc3.BrowserCookieError = BrowserCookieError
        fake_bc3.chrome.side_effect = BrowserCookieError("Unable to get key")

        fake_httpx = MagicMock()
        fake_async_playwright = MagicMock()

        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch(
                "gflow_cli.auth.cookies.get_cookies_path",
                return_value=Path("/fake/Cookies"),
            ),
            patch.dict(sys.modules, {"browser_cookie3": fake_bc3, "httpx": fake_httpx}),
            patch("gflow_cli.auth.strategies.async_playwright", fake_async_playwright),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_profile(profile)

        # #796: the gate itself is unchanged (Playwright is never launched), but a
        # missing marker is local profile state, not a network fault. Reporting it
        # as VERIFICATION_ERROR told the user to "check network connectivity" for a
        # file on their own disk — and that is precisely the state a failed first
        # login leaves behind, since it rolls the marker back (real_chrome.py:433).
        assert status.outcome is FlowSessionOutcome.PROFILE_MARKER_MISSING
        assert not status.authenticated
        fake_async_playwright.assert_not_called()

    @pytest.mark.skipif(
        sys.platform != "win32",
        reason=(
            "browser_cookie3 reads the keyring key before opening the DB on Linux/macOS; "
            "without a keyring (CI) it falls back first and never reaches the corrupt file"
        ),
    )
    @pytest.mark.asyncio
    async def test_corrupt_cookie_store_is_not_reported_as_a_network_fault(
        self, gflow_home: Path
    ) -> None:
        """#796: a corrupt cookie DB raises sqlite3.DatabaseError from the real
        browser_cookie3 read. It is local profile state, so it must not land in
        VERIFICATION_ERROR ("check network connectivity"), nor launch the
        Playwright fallback — Chrome would raze the file during a status probe."""
        profile = gflow_home / "profile_default"
        cookies = profile / "Default" / "Network" / "Cookies"
        cookies.parent.mkdir(parents=True)
        cookies.write_bytes(b"SQLite format 3\x00" + b"\xa5" * 4080)  # real file, not a mock
        (profile / ".gflow_browser_strategy").write_text("chrome", encoding="utf-8")
        fake_async_playwright = MagicMock()

        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", fake_async_playwright),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_profile(profile)

        assert status.outcome is FlowSessionOutcome.COOKIE_STORE_UNREADABLE
        assert not status.authenticated
        assert "network" not in status.detail.lower()
        fake_async_playwright.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_database_error_from_the_cookie_read_is_unreadable_on_every_os(
        self, gflow_home: Path
    ) -> None:
        """#796, portable: the exception the real corrupt file raises on Windows,
        injected where browser_cookie3 raises it, classifies the same everywhere."""
        import sqlite3

        profile = gflow_home / "profile_default"
        cookies = profile / "Default" / "Network" / "Cookies"
        cookies.parent.mkdir(parents=True)
        cookies.write_bytes(b"x")
        (profile / ".gflow_browser_strategy").write_text("chrome", encoding="utf-8")
        fake_async_playwright = MagicMock()

        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", fake_async_playwright),
            patch(
                "browser_cookie3.chrome",
                side_effect=sqlite3.DatabaseError("file is not a database"),
            ),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_profile(profile)

        assert status.outcome is FlowSessionOutcome.COOKIE_STORE_UNREADABLE
        assert "network" not in status.detail.lower()
        fake_async_playwright.assert_not_called()

    @pytest.mark.asyncio
    async def test_verification_error_on_browser_cookie_decryption_error(
        self, gflow_home: Path
    ) -> None:
        profile = gflow_home / "profile_default"
        profile.mkdir()

        # Define a mock exception mimicking browser_cookie3.BrowserCookieError
        class BrowserCookieError(Exception):
            pass

        fake_bc3 = MagicMock()
        fake_bc3.BrowserCookieError = BrowserCookieError
        fake_bc3.chrome.side_effect = BrowserCookieError("Unable to get key for cookie decryption")

        fake_httpx = MagicMock()
        # The marker must EXIST here, or the run stops at the marker gate and is
        # classified PROFILE_MARKER_MISSING (#796) — which the sibling test above
        # already covers. This test is about the decryption path itself: the
        # fallback is entered and then fails, which is a genuine VERIFICATION_ERROR.
        (profile / ".gflow_browser_strategy").write_text("chrome", encoding="utf-8")
        fake_async_playwright = MagicMock(side_effect=RuntimeError("no browser here"))

        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch(
                "gflow_cli.auth.cookies.get_cookies_path",
                return_value=Path("/fake/Cookies"),
            ),
            patch.dict(sys.modules, {"browser_cookie3": fake_bc3, "httpx": fake_httpx}),
            patch("gflow_cli.auth.strategies.async_playwright", fake_async_playwright),
            # The fallback is gated on Chrome being installed; a CI runner has it, a
            # developer's Linux may not.
            patch(
                "gflow_cli.browser_manager.is_playwright_chrome_channel_available",
                return_value=True,
            ),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_profile(profile)

        assert status.outcome is FlowSessionOutcome.VERIFICATION_ERROR

    @pytest.mark.asyncio
    async def test_dpapi_runtime_error_triggers_playwright_fallback(
        self, gflow_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Regression for fix #1: RuntimeError('Failed to decrypt the cipher text with DPAPI')

        browser-cookie3==0.20.1 raises RuntimeError (not BrowserCookieError) from
        _crypt_unprotect_data on Windows when the DPAPI master key is unavailable.
        This must be caught and re-raised as PermissionError so get_chrome_cookie_snapshot
        routes it to the Playwright fallback, not silently returns VERIFICATION_ERROR.
        """
        monkeypatch.setattr(
            "gflow_cli.browser_manager.is_playwright_chrome_channel_available", lambda: True
        )
        profile = gflow_home / "profile_default"
        profile.mkdir()
        # Write chrome marker so the Playwright fallback is allowed.
        (profile / ".gflow_browser_strategy").write_text("chrome", encoding="utf-8")

        # Simulate DPAPI failure — RuntimeError, not BrowserCookieError.
        class BrowserCookieError(Exception):
            pass

        fake_bc3 = MagicMock()
        fake_bc3.BrowserCookieError = BrowserCookieError
        fake_bc3.chrome.side_effect = RuntimeError("Failed to decrypt the cipher text with DPAPI")

        # httpx mock: returns the authenticated session body.
        fake_resp = MagicMock(status_code=200, text=AUTHENTICATED_BODY)
        fake_client = MagicMock()
        fake_client.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client.__aexit__ = AsyncMock(return_value=False)
        fake_client.get = AsyncMock(return_value=fake_resp)
        fake_httpx = MagicMock()
        fake_httpx.AsyncClient.return_value = fake_client

        # Playwright fallback mock — called by _get_chrome_cookies_playwright.
        # It must return cookies so verify_flow_profile can probe via httpx.
        mock_ap, _ = _build_verify_mock(
            cookies=[
                {"name": "SAPISID", "value": "google", "domain": ".google.com"},
                {
                    "name": "__Secure-next-auth.session-token",
                    "value": "flow-session",
                    "domain": "labs.google",
                },
            ]
        )

        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch(
                "gflow_cli.auth.cookies.get_cookies_path",
                return_value=Path("/fake/Cookies"),
            ),
            patch.dict(sys.modules, {"browser_cookie3": fake_bc3, "httpx": fake_httpx}),
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_profile(profile)

        # DPAPI RuntimeError must trigger the Playwright fallback, yielding AUTHENTICATED.
        assert status.outcome is FlowSessionOutcome.AUTHENTICATED
        assert status.user_email == "test.user@example.com"

    @pytest.mark.asyncio
    async def test_macos_route_verifies_without_browser_cookie3(
        self, gflow_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#1400 on the #1397 route: current Chrome on macOS stores every cookie as v11,
        which browser_cookie3 0.20.1 cannot read there. macOS never asks it: the real
        SQLite store passes the header and quick_check, then the headless Chrome read
        supplies the cookies and the session verifies end to end."""
        import sqlite3

        monkeypatch.setattr("gflow_cli.auth.cookies._SKIP_DIRECT_READ", True)
        monkeypatch.setattr(
            "gflow_cli.browser_manager.is_playwright_chrome_channel_available", lambda: True
        )
        profile = gflow_home / "profile_default"
        jar = profile / "Default" / "Network" / "Cookies"
        jar.parent.mkdir(parents=True)
        conn = sqlite3.connect(jar)
        conn.execute("create table cookies(x)")
        conn.close()
        (profile / ".gflow_browser_strategy").write_text("chrome", encoding="utf-8")

        fake_bc3 = MagicMock()
        fake_bc3.chrome.side_effect = AssertionError("v11 keys should only appear on Linux.")

        fake_resp = MagicMock(status_code=200, text=AUTHENTICATED_BODY)
        fake_client = MagicMock()
        fake_client.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client.__aexit__ = AsyncMock(return_value=False)
        fake_client.get = AsyncMock(return_value=fake_resp)
        fake_httpx = MagicMock()
        fake_httpx.AsyncClient.return_value = fake_client

        mock_ap, _ = _build_verify_mock(
            cookies=[
                {"name": "SAPISID", "value": "google", "domain": ".google.com"},
                {
                    "name": "__Secure-next-auth.session-token",
                    "value": "flow-session",
                    "domain": "labs.google",
                },
            ]
        )

        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch.dict(sys.modules, {"browser_cookie3": fake_bc3, "httpx": fake_httpx}),
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_profile(profile, source="status")

        assert status.outcome is FlowSessionOutcome.AUTHENTICATED
        assert status.user_email == "test.user@example.com"
        fake_bc3.chrome.assert_not_called()

    def _fail_the_browser_read(self, monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
        from gflow_cli.auth import cookies as cookies_mod

        monkeypatch.setattr(cookies_mod, "_SKIP_DIRECT_READ", False)
        monkeypatch.setattr(
            cookies_mod, "_get_chrome_cookies3", MagicMock(side_effect=PermissionError("x"))
        )
        monkeypatch.setattr(
            cookies_mod, "_get_chrome_cookies_playwright", AsyncMock(side_effect=failure)
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "failure",
        [
            ProfileLockedError(
                detail="profile is locked (held)",
                remediation_hint="set GFLOW_CLI_LEASE_WAIT_SECONDS to wait for the holder",
            ),
            ProfileLockedError(
                detail="Chrome reports the profile dir is already in use",
                remediation_hint="Close the Chrome window that is using this profile",
            ),
        ],
        ids=["gflow-lease", "chrome-holds-it"],
    )
    async def test_a_held_profile_raises_its_own_profile_locked_error(
        self, gflow_home: Path, monkeypatch: pytest.MonkeyPatch, failure: ProfileLockedError
    ) -> None:
        """#1400 item 1: a profile another gflow process leases, or a Chrome window
        holds, is not a network fault. Each raise site's own remediation (the lease's
        owner and GFLOW_CLI_LEASE_WAIT_SECONDS, or the Chrome window) must reach the
        user, so the typed error propagates instead of becoming VERIFICATION_ERROR."""
        profile = gflow_home / "profile_default"
        profile.mkdir()
        self._fail_the_browser_read(monkeypatch, failure)

        with patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings:
            mock_settings.return_value.home = gflow_home
            with pytest.raises(ProfileLockedError) as raised:
                await verify_flow_profile(profile, source="status")

        assert raised.value is failure

    @pytest.mark.asyncio
    async def test_a_browser_read_that_cannot_run_is_local_and_names_its_class(
        self, gflow_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#1400 item 1: the headless cookie read failed (a launch error, a timeout, a
        read-only profile, a cookies() failure). Local, not the network; the detail
        names the error class and never its text."""
        profile = gflow_home / "profile_default"
        profile.mkdir()
        self._fail_the_browser_read(
            monkeypatch, PlaywrightError("secret-ish launch text /home/someone")
        )

        with patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings:
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_profile(profile, source="status")

        assert status.outcome is FlowSessionOutcome.PROFILE_UNAVAILABLE
        assert "could not run" in status.detail
        assert "(Error)" in status.detail
        assert "network" not in status.detail.lower()
        assert "launch text" not in status.detail

    @pytest.mark.asyncio
    async def test_httpx_retryable_status_retried_then_verification_error(
        self, gflow_home: Path
    ) -> None:
        """Regression for fix #3: verify_flow_profile must retry on 429/503/504.

        The httpx fast path previously performed a single client.get() with no retry.
        A transient 503 should be retried up to _MAX_ATTEMPTS times (matching the
        Playwright path), then resolve to VERIFICATION_ERROR.
        """
        profile = gflow_home / "profile_default"
        profile.mkdir()

        fake_bc3 = MagicMock()

        class BrowserCookieError(Exception):
            pass

        fake_bc3.BrowserCookieError = BrowserCookieError
        fake_bc3.chrome.return_value = [
            SimpleNamespace(name="SAPISID", value="google", domain=".google.com"),
        ]

        # Every attempt returns 503.
        fake_resp_503 = MagicMock(status_code=503, text="{}")
        fake_client = MagicMock()
        fake_client.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client.__aexit__ = AsyncMock(return_value=False)
        fake_client.get = AsyncMock(return_value=fake_resp_503)

        fake_httpx = MagicMock()
        fake_httpx.AsyncClient.return_value = fake_client

        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch(
                "gflow_cli.auth.cookies.get_cookies_path",
                return_value=Path("/fake/Cookies"),
            ),
            patch.dict(sys.modules, {"browser_cookie3": fake_bc3, "httpx": fake_httpx}),
            patch("asyncio.sleep", AsyncMock()),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_profile(profile)

        assert status.outcome is FlowSessionOutcome.VERIFICATION_ERROR
        # Must have attempted exactly _MAX_ATTEMPTS (3) times, not just once.
        assert fake_client.get.await_count == 3

    @pytest.mark.asyncio
    async def test_google_session_only(self, gflow_home: Path) -> None:
        profile = gflow_home / "profile_default"
        profile.mkdir()
        mock_ap, _ = _build_verify_mock(
            cookies=[{"name": "SAPISID", "value": "x"}], response_body="{}"
        )
        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_session(profile, source="chrome")
        assert status.outcome is FlowSessionOutcome.GOOGLE_SESSION_ONLY

    @pytest.mark.asyncio
    async def test_migrated_host_fallback_success_logs_at_info(self, gflow_home: Path) -> None:
        """#1400: the normal path on a flow.google.com profile is not a warning."""
        from structlog.testing import capture_logs

        profile = gflow_home / "profile_default"
        profile.mkdir()
        fallback = FlowSessionStatus(
            outcome=FlowSessionOutcome.AUTHENTICATED, user_email="a@b.co", source="chrome"
        )
        with (
            patch(
                "gflow_cli.auth.verification.fetch_flow_session_httpx",
                AsyncMock(return_value=(200, "{}", True)),
            ),
            patch(
                "gflow_cli.auth.verification._verify_migrated_host_fallback",
                AsyncMock(return_value=fallback),
            ),
            capture_logs() as logs,
        ):
            status = await verify_flow_profile(profile)
        assert status is fallback
        events = [e for e in logs if e["event"] == "auth_migrated_host_fallback_authenticated"]
        assert [e["log_level"] for e in events] == ["info"]

    @pytest.mark.asyncio
    async def test_no_session(self, gflow_home: Path) -> None:
        profile = gflow_home / "profile_default"
        profile.mkdir()
        mock_ap, _ = _build_verify_mock(cookies=[], response_body="{}")
        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_session(profile, source="chrome")
        assert status.outcome is FlowSessionOutcome.NO_SESSION

    @pytest.mark.asyncio
    async def test_launch_failure_is_verification_error(self, gflow_home: Path) -> None:
        profile = gflow_home / "profile_default"
        profile.mkdir()
        mock_ap, _ = _build_verify_mock()
        mock_ap.return_value.__aenter__.return_value.chromium.launch_persistent_context = AsyncMock(
            side_effect=RuntimeError("launch failed")
        )
        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_session(profile, source="chrome")
        assert status.outcome is FlowSessionOutcome.VERIFICATION_ERROR

    @pytest.mark.asyncio
    async def test_transient_errors_exhaust_to_verification_error(self, gflow_home: Path) -> None:
        profile = gflow_home / "profile_default"
        profile.mkdir()
        # Every fetch attempt raises a network error -> retries exhausted.
        mock_ap, mock_ctx = _build_verify_mock(get_side_effect=[RuntimeError("net::ERR")] * 3)
        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
            patch("asyncio.sleep", AsyncMock()),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_session(profile, source="chrome")
        assert status.outcome is FlowSessionOutcome.VERIFICATION_ERROR
        assert mock_ctx.request.get.await_count == 3

    @pytest.mark.asyncio
    async def test_retryable_status_retried_then_verification_error(self, gflow_home: Path) -> None:
        profile = gflow_home / "profile_default"
        profile.mkdir()
        # HTTP 503 every time -> retried 3x, then evaluated as VERIFICATION_ERROR.
        mock_ap, mock_ctx = _build_verify_mock(response_status=503)
        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
            patch("asyncio.sleep", AsyncMock()),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_session(profile, source="chrome")
        assert status.outcome is FlowSessionOutcome.VERIFICATION_ERROR
        assert mock_ctx.request.get.await_count == 3

    @pytest.mark.asyncio
    async def test_mixed_transient_failures_exhaust_to_verification_error(
        self, gflow_home: Path
    ) -> None:
        profile = gflow_home / "profile_default"
        profile.mkdir()
        # Sequence: exception -> retryable 503 -> exception.
        # All three retry branches are exercised in one pass.
        resp_503 = MagicMock(name="resp_503")
        resp_503.status = 503
        resp_503.text = AsyncMock(return_value="{}")
        mock_ap, mock_ctx = _build_verify_mock(
            get_side_effect=[RuntimeError("net::ERR"), resp_503, RuntimeError("net::ERR")]
        )
        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
            patch("asyncio.sleep", AsyncMock()),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_session(profile, source="chrome")
        assert status.outcome is FlowSessionOutcome.VERIFICATION_ERROR
        assert mock_ctx.request.get.await_count == 3

    @pytest.mark.asyncio
    async def test_non_retryable_status_not_retried(self, gflow_home: Path) -> None:
        profile = gflow_home / "profile_default"
        profile.mkdir()
        # HTTP 401 -> not retried; one attempt, then VERIFICATION_ERROR.
        mock_ap, mock_ctx = _build_verify_mock(response_status=401)
        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
            patch("asyncio.sleep", AsyncMock()),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_session(profile, source="chrome")
        assert status.outcome is FlowSessionOutcome.VERIFICATION_ERROR
        assert mock_ctx.request.get.await_count == 1

    @pytest.mark.asyncio
    async def test_ctx_closed_on_error_path(self, gflow_home: Path) -> None:
        profile = gflow_home / "profile_default"
        profile.mkdir()
        mock_ap, mock_ctx = _build_verify_mock(get_side_effect=[RuntimeError("net::ERR")] * 3)
        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
            patch("asyncio.sleep", AsyncMock()),
        ):
            mock_settings.return_value.home = gflow_home
            await verify_flow_session(profile, source="chrome")
        mock_ctx.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_profile_outside_home_raises_security_error(self, gflow_home: Path) -> None:
        outside = gflow_home.parent / "outside_profile"
        outside.mkdir()
        with patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings:
            mock_settings.return_value.home = gflow_home
            with pytest.raises(SecurityError):
                await verify_flow_session(outside, source="chrome")


# ---------------------------------------------------------------------------
# #477: profile-engine downgrade guard in the headless probe
# ---------------------------------------------------------------------------


class TestVerifyFlowSessionEngineDowngrade:
    @pytest.mark.asyncio
    async def test_probe_refuses_downgrade_without_launching(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#477: a profile last written by a newer Chromium maps to
        VERIFICATION_ERROR (fail-closed contract) and the persistent context is
        never launched — the probe must not trigger downgrade cleanup either."""
        import gflow_cli.browser_manager as bm

        gflow_home = tmp_path / "gflow_home"
        gflow_home.mkdir()
        profile = gflow_home / "profile_default"
        profile.mkdir()
        (profile / "Last Version").write_text("999.0.0.0", encoding="utf-8")
        monkeypatch.setattr(bm, "installed_chromium_version", lambda *_args: "149.0.7827.55")

        mock_ap, mock_ctx = _build_verify_mock()
        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_session(profile, channel=None, source="internal")
        assert status.outcome is FlowSessionOutcome.VERIFICATION_ERROR
        mock_ap.return_value.__aenter__.assert_not_awaited()
        mock_ctx.cookies.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_configured_binary_reaches_the_guard_without_the_default_channel(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The guard must see what is launched. It used to receive the parameter's
        default channel "chrome" while the launch used a configured binary, which made
        it return early and skip the compare entirely."""
        import gflow_cli.browser_manager as bm

        gflow_home = tmp_path / "gflow_home"
        gflow_home.mkdir()
        profile = gflow_home / "profile_default"
        profile.mkdir()
        binary = tmp_path / "helium-browser"
        binary.write_text("#!/bin/sh\n", encoding="utf-8")
        binary.chmod(0o755)
        monkeypatch.setenv("CHROME_BINARY", str(binary))

        seen: list[tuple[object, object]] = []
        monkeypatch.setattr(
            bm,
            "ensure_profile_engine_compatible",
            lambda _p, channel, **kw: seen.append((channel, kw.get("executable_path"))),
        )
        mock_ap, _mock_ctx = _build_verify_mock()
        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
        ):
            mock_settings.return_value.home = gflow_home
            # channel defaults to "chrome" here, as the standalone verifier uses it
            await verify_flow_session(profile)

        assert seen == [(None, str(binary))]


# ---------------------------------------------------------------------------
# _verify_migrated_host_fallback — the migrated-host session oracle (#791)
# ---------------------------------------------------------------------------


def _migrated_mock(
    *,
    cookies: list[dict] | None = None,
    final_url: str = "https://myaccount.google.com/?hl=en",
    body: str = "<div>someone@gmail.com</div>",
    get_side_effect: object = None,
) -> MagicMock:
    """A persistent context whose `request.get` reports BOTH a body and a final URL.

    The URL is the part that matters: it is the server-attested half of the oracle.
    `_build_verify_mock` predates that and sets no `.url`, so this cannot reuse it.
    """
    if cookies is None:
        cookies = [
            {"name": "SAPISID", "domain": ".google.com"},
            {"name": "__Secure-OSID", "domain": ".flow.google.com"},
        ]
    resp = MagicMock(name="resp")
    resp.status = 200
    resp.url = final_url
    resp.text = AsyncMock(return_value=body)

    request = MagicMock(name="request")
    request.get = (
        AsyncMock(side_effect=get_side_effect)
        if get_side_effect is not None
        else AsyncMock(return_value=resp)
    )

    ctx = MagicMock(name="ctx")
    ctx.cookies = AsyncMock(return_value=cookies)
    ctx.request = request
    ctx.close = AsyncMock()
    ctx.add_init_script = AsyncMock()

    pw = MagicMock(name="pw")
    pw.chromium.launch_persistent_context = AsyncMock(return_value=ctx)
    cm = MagicMock(name="cm")
    cm.__aenter__ = AsyncMock(return_value=pw)
    cm.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(name="async_playwright", return_value=cm)


class TestMigratedHostFallback:
    """#791: labs never mints a session for some migrated accounts.

    The whole point of this probe is to upgrade a usable workspace out of
    GOOGLE_SESSION_ONLY. Every case below is about NOT upgrading something that
    should not be — an oracle that says yes too easily is worse than none.
    """

    @pytest.mark.asyncio
    async def test_sandbox_launch_failure_propagates_as_typed_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from gflow_cli.auth.verification import _verify_migrated_host_fallback
        from gflow_cli.errors import BrowserSandboxUnavailableError

        mock_ap = _migrated_mock()
        launch = mock_ap.return_value.__aenter__.return_value.chromium.launch_persistent_context
        launch.side_effect = PlaywrightError("Chromium sandboxing failed! No usable sandbox!")
        self._patch(monkeypatch, mock_ap)

        with pytest.raises(BrowserSandboxUnavailableError):
            await _verify_migrated_host_fallback(tmp_path, "status")

    @pytest.mark.asyncio
    async def test_a_bad_browser_override_propagates_as_configuration_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from gflow_cli.auth.verification import _verify_migrated_host_fallback
        from gflow_cli.errors import ConfigurationError

        def invalid(_profile: Path) -> dict[str, str]:
            raise ConfigurationError("CHROME_BINARY is invalid")

        monkeypatch.setattr("gflow_cli.browser_manager.launch_browser_identity", invalid)

        with pytest.raises(ConfigurationError, match="CHROME_BINARY"):
            await _verify_migrated_host_fallback(tmp_path, "status")

    @staticmethod
    def _patch(monkeypatch: pytest.MonkeyPatch, mock_ap: MagicMock) -> None:
        monkeypatch.setattr("gflow_cli.auth.strategies.async_playwright", mock_ap)

    @pytest.mark.asyncio
    async def test_a_workspace_address_authenticates(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The regression that shipped: an `@gmail.com`-only pattern declined these.

        Measured against the old expression — `dev@axelate.io`, `user@mycompany.com`
        and even `user@googlemail.com` all failed to match, so #791 stayed open for
        every Google Workspace account with no signal that the fallback had refused.
        """
        from gflow_cli.auth.verification import _verify_migrated_host_fallback

        self._patch(monkeypatch, _migrated_mock(body="<b>dev@axelate.io</b>"))
        result = await _verify_migrated_host_fallback(tmp_path, "t")
        assert result is not None, "a Workspace account must not be declined"
        assert result.user_email == "dev@axelate.io"

    @pytest.mark.asyncio
    async def test_the_accounts_own_address_wins_over_a_stray_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Most frequent, not first — the label must not be decided by page order.

        Measured on a live myaccount response: 9 matches, all 9 the account's own
        address, 0 competing candidates. First-match was therefore right by luck. A
        single support or noreply address rendered ABOVE the account's would have
        relabelled the user, and the user would have no way to tell.
        """
        from gflow_cli.auth.verification import _verify_migrated_host_fallback

        body = (
            "<a>noreply@google.com</a>"  # rendered first, appears once
            "<b>dev@axelate.io</b><i>dev@axelate.io</i><u>dev@axelate.io</u>"
        )
        self._patch(monkeypatch, _migrated_mock(body=body))
        result = await _verify_migrated_host_fallback(tmp_path, "t")
        assert result is not None
        assert result.user_email == "dev@axelate.io", "a stray address won the label"

    @pytest.mark.asyncio
    async def test_a_redirect_off_myaccount_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A revoked session is redirected to sign-in — and cookies outlive revocation.

        This is the case the cookie check alone cannot catch: the jar on disk survives a
        password change or a "sign out of all devices", so cookie presence is a gate,
        never a proof. The landing URL is what the server actually attests.
        """
        from gflow_cli.auth.verification import _verify_migrated_host_fallback

        self._patch(
            monkeypatch,
            _migrated_mock(
                final_url="https://accounts.google.com/v3/signin/identifier?continue=...",
                # The sign-in page carries addresses too; body content must not save it.
                body="<a>support@google.com</a>",
            ),
        )
        assert await _verify_migrated_host_fallback(tmp_path, "t") is None

    @pytest.mark.asyncio
    async def test_a_missing_address_still_authenticates_without_a_label(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The URL proves the session; the address is only a display label.

        If Google reshapes the page, the user must not lose their login over a cosmetic
        field — which is exactly what making the address the decision would cost them.
        """
        from gflow_cli.auth.verification import _verify_migrated_host_fallback

        self._patch(monkeypatch, _migrated_mock(body="<div>no address here</div>"))
        result = await _verify_migrated_host_fallback(tmp_path, "t")
        assert result is not None
        assert result.user_email is None

    @pytest.mark.asyncio
    async def test_no_flow_cookie_refuses_before_any_request(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Four of five local profiles reproducing #791 look exactly like this."""
        from gflow_cli.auth.verification import _verify_migrated_host_fallback

        mock_ap = _migrated_mock(cookies=[{"name": "SAPISID", "domain": ".google.com"}])
        self._patch(monkeypatch, mock_ap)
        assert await _verify_migrated_host_fallback(tmp_path, "t") is None

    @pytest.mark.asyncio
    async def test_a_probe_that_cannot_run_never_upgrades(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Fail-closed: My Account cannot answer and the workspace does not attest either."""
        from gflow_cli.auth import verification

        oracle = AsyncMock(return_value=None)
        monkeypatch.setattr(verification, "_verify_migrated_workspace", oracle)
        self._patch(monkeypatch, _migrated_mock(get_side_effect=TimeoutError("slow")))
        assert await verification._verify_migrated_host_fallback(tmp_path, "t") is None
        oracle.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_an_unreachable_my_account_hands_off_to_the_workspace(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The handoff the workspace oracle exists for, with the bot flags masked first."""
        from gflow_cli.auth import verification

        attested = verification.FlowSessionStatus(
            outcome=verification.FlowSessionOutcome.AUTHENTICATED,
            user_email="a@example.com",
            source="t",
        )
        oracle = AsyncMock(return_value=attested)
        monkeypatch.setattr(verification, "_verify_migrated_workspace", oracle)
        mock_ap = _migrated_mock(get_side_effect=TimeoutError("slow"))
        self._patch(monkeypatch, mock_ap)

        assert await verification._verify_migrated_host_fallback(tmp_path, "t") is attested
        pw = mock_ap.return_value.__aenter__.return_value
        kwargs = pw.chromium.launch_persistent_context.await_args.kwargs
        assert "--enable-automation" in kwargs["ignore_default_args"]
        assert "--disable-blink-features=AutomationControlled" in kwargs["args"]
        ctx = pw.chromium.launch_persistent_context.return_value
        assert "webdriver" in ctx.add_init_script.await_args.args[0]


class TestMigratedHostFallbackChannel:
    """The probe must open the profile with the engine that owns it.

    It hard-coded ``channel="chrome"``. On a host without Google Chrome at
    ``/opt/google/chrome/chrome`` (the only Linux path Playwright's channel
    resolves), the launch raised, the fail-closed wrapper swallowed it as
    ``auth_migrated_fallback_probe_error``, and ``gflow auth status`` reported
    "Signed in to Google, but not to the Flow app" for a profile that
    generation — which picks its channel via ``channel_for_profile`` — drove
    successfully on bundled Chromium.
    """

    @staticmethod
    def _launch_kwargs(mock_ap: MagicMock) -> dict:
        pw = mock_ap.return_value.__aenter__.return_value
        return pw.chromium.launch_persistent_context.await_args.kwargs

    @pytest.mark.asyncio
    async def test_a_bundled_chromium_profile_is_probed_with_bundled_chromium(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """No strategy marker = an `--browser internal` profile: channel must be None."""
        from gflow_cli.auth.verification import _verify_migrated_host_fallback

        mock_ap = _migrated_mock()
        monkeypatch.setattr("gflow_cli.auth.strategies.async_playwright", mock_ap)

        result = await _verify_migrated_host_fallback(tmp_path, "t")

        assert result is not None, "a bundled-Chromium profile must still verify"
        assert self._launch_kwargs(mock_ap)["channel"] is None

    @pytest.mark.asyncio
    async def test_a_chrome_profile_without_chrome_refuses_bundled_fallback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A Chrome marker cannot be opened by Playwright's bundled engine."""
        from gflow_cli.auth.verification import _verify_migrated_host_fallback
        from gflow_cli.errors import ConfigurationError

        (tmp_path / ".gflow_browser_strategy").write_text("chrome", encoding="utf-8")
        mock_ap = _migrated_mock()
        monkeypatch.setattr("gflow_cli.auth.strategies.async_playwright", mock_ap)
        monkeypatch.setattr(
            "gflow_cli.browser_manager.is_playwright_chrome_channel_available", lambda: False
        )
        with pytest.raises(ConfigurationError, match="bundled Chromium"):
            await _verify_migrated_host_fallback(tmp_path, "t")
        mock_ap.return_value.__aenter__.return_value.chromium.launch_persistent_context.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_chrome_profile_is_probed_with_chrome(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The Chrome-strategy path keeps its behaviour exactly."""
        from gflow_cli.auth.verification import _verify_migrated_host_fallback

        (tmp_path / ".gflow_browser_strategy").write_text("chrome", encoding="utf-8")
        mock_ap = _migrated_mock()
        monkeypatch.setattr("gflow_cli.auth.strategies.async_playwright", mock_ap)
        monkeypatch.setattr(
            "gflow_cli.browser_manager.is_playwright_chrome_channel_available", lambda: True
        )

        result = await _verify_migrated_host_fallback(tmp_path, "t")

        assert result is not None
        assert self._launch_kwargs(mock_ap)["channel"] == "chrome"

    @pytest.mark.asyncio
    async def test_the_engine_downgrade_guard_still_fails_closed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#477: opening the profile with bundled Chromium must not skip the guard.

        A refusal is a probe that cannot run — it maps to None, and Chromium is
        never launched against the newer profile.
        """
        from gflow_cli.auth.verification import _verify_migrated_host_fallback
        from gflow_cli.errors import ProfileEngineDowngradeError

        mock_ap = _migrated_mock()
        monkeypatch.setattr("gflow_cli.auth.strategies.async_playwright", mock_ap)

        refused: list[dict[str, object]] = []

        def _refuse(_profile_dir: Path, _channel: str | None, **kwargs: object) -> None:
            refused.append(kwargs)
            raise ProfileEngineDowngradeError("older bundled Chromium")

        monkeypatch.setattr("gflow_cli.browser_manager.ensure_profile_engine_compatible", _refuse)

        with pytest.raises(ProfileEngineDowngradeError):
            await _verify_migrated_host_fallback(tmp_path, "t")
        assert refused == [{"executable_path": None}]
        pw = mock_ap.return_value.__aenter__.return_value
        pw.chromium.launch_persistent_context.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_playwright_launch_failure_returns_profile_unavailable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#1640: Playwright launch/read errors yield PROFILE_UNAVAILABLE, not signed-out."""
        from playwright._impl._errors import TargetClosedError

        from gflow_cli.auth.verification import _verify_migrated_host_fallback

        mock_ap = _migrated_mock()
        pw = mock_ap.return_value.__aenter__.return_value
        pw.chromium.launch_persistent_context = AsyncMock(
            side_effect=TargetClosedError("Target page, context or browser has been closed")
        )
        monkeypatch.setattr("gflow_cli.auth.strategies.async_playwright", mock_ap)

        status = await _verify_migrated_host_fallback(tmp_path, "t")

        assert status is not None
        assert status.outcome is FlowSessionOutcome.PROFILE_UNAVAILABLE
        assert status.cause == "TargetClosedError"
        assert "(TargetClosedError)" in status.detail
        assert "closed" not in status.detail

    @pytest.mark.asyncio
    async def test_a_held_profile_propagates_profile_locked_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#1640: lease contention and Chrome-in-use propagate ProfileLockedError."""
        from gflow_cli.auth.verification import _verify_migrated_host_fallback
        from gflow_cli.profile_lease import ProfileLease

        mock_ap = _migrated_mock()
        monkeypatch.setattr("gflow_cli.auth.strategies.async_playwright", mock_ap)

        with ProfileLease(tmp_path), pytest.raises(ProfileLockedError):
            await _verify_migrated_host_fallback(tmp_path, "t")
        mock_ap.return_value.__aenter__.return_value.chromium.launch_persistent_context.assert_not_awaited()

        pw = mock_ap.return_value.__aenter__.return_value
        pw.chromium.launch_persistent_context = AsyncMock(
            side_effect=PlaywrightError(
                "ProcessSingleton: The profile appears to be in use by another Chromium process; "
                "profile is already in use by another instance"
            )
        )
        with pytest.raises(ProfileLockedError, match="already in use"):
            await _verify_migrated_host_fallback(tmp_path, "t")


class TestFindEmails:
    """#852 — the address scan must stay linear.

    It reads a 1.28 MB `myaccount` response synchronously inside an `async def`,
    so a stall there blocks the event loop and `CancelledError` cannot land until
    it returns.
    """

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            ("hello dev@axelate.io world", ["dev@axelate.io"]),
            # Workspace and custom domains — the #791 regression this must not undo.
            ("user@mycompany.com", ["user@mycompany.com"]),
            ("user@googlemail.com", ["user@googlemail.com"]),
            ("first.last+tag@sub.example.co.uk", ["first.last+tag@sub.example.co.uk"]),
            # Document order preserved, duplicates kept: `Counter.most_common`
            # upstream depends on both.
            (
                "<a>noreply@google.com</a> me@corp.io and me@corp.io",
                ["noreply@google.com", "me@corp.io", "me@corp.io"],
            ),
            (
                "edge@x.io,other_one@y-z.com;third@a.b.cd",
                ["edge@x.io", "other_one@y-z.com", "third@a.b.cd"],
            ),
            ("no addresses here at all", []),
            # Matches never overlap: the local part of the second address may
            # not reach back into the first. Found by fuzzing this against the
            # pattern it replaces — 2 differences in 4 000 random bodies, all of
            # this shape, two `@` within the 64-character window.
            ("a@b.co7-x+y@d.com", ["a@b.co", "7-x+y@d.com"]),
            # An `@` with nothing usable on either side yields nothing, not a crash.
            ("@", []),
            ("@example.com", []),
            ("trailing@", []),
        ],
    )
    def test_matches_what_the_single_pattern_matched(self, body: str, expected: list[str]) -> None:
        from gflow_cli.auth.verification import find_emails

        assert find_emails(body) == expected

    def test_a_long_unbroken_run_does_not_stall(self) -> None:
        r"""The exact shape that made the old pattern quadratic.

        `[\w.+-]` accepts every character of the URL-safe base64 alphabet, so a
        Google page's blobs are precisely this. Measured on the old pattern:
        5k->0.12s, 10k->0.48s, 20k->2.0s, 40k->12.1s — clean 4x per doubling, so
        200k would be minutes. The bound below is ~300x the linear cost and still
        orders of magnitude under the old curve; it fails loudly on a regression
        without being a stopwatch race.
        """
        import time

        from gflow_cli.auth.verification import find_emails

        blob = "abcDEF012_-" * 20_000  # 220 000 chars, no `@` anywhere
        started = time.perf_counter()
        assert find_emails(blob) == []
        assert time.perf_counter() - started < 1.0

    def test_a_local_part_is_read_over_a_bounded_window(self) -> None:
        """What keeps it linear: the scan left of each `@` is capped, so one `@`
        costs the same whatever precedes it. RFC 5321 caps a local part at 64,
        so no real address is truncated by this."""
        from gflow_cli.auth.verification import _MAX_LOCAL_PART, find_emails

        local = "x" * (_MAX_LOCAL_PART + 10)
        assert find_emails(f"{local}@example.com") == ["x" * _MAX_LOCAL_PART + "@example.com"]


class TestLabsSessionGone:
    """#1023: since 2026-10-22 labs answers ``410 Gone`` on its session URL for every
    account (spike 2026-10-22, with and without cookies). That was VERIFICATION_ERROR
    ("check your network"), the #791 fallback never ran, and ``auth login`` rolled its
    marker back on a session flow.google.com served fine."""

    @pytest.fixture
    def gflow_home(self, tmp_path: Path) -> Path:
        home = tmp_path / "gflow_home"
        home.mkdir()
        return home

    @staticmethod
    def _labs(
        monkeypatch: pytest.MonkeyPatch, status: int, gflow_home: Path, *, google: bool = True
    ) -> Path:
        profile = gflow_home / "profile_default"
        profile.mkdir()
        monkeypatch.setattr(
            "gflow_cli.auth.verification.fetch_flow_session_httpx",
            AsyncMock(return_value=(status, '{"error":"gone"}', google)),
        )
        settings = MagicMock()
        settings.home = gflow_home
        monkeypatch.setattr("gflow_cli.auth.verification.get_settings", lambda: settings)
        return profile

    @pytest.mark.asyncio
    async def test_a_gone_labs_oracle_defers_to_the_migrated_host_probe(
        self, gflow_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        profile = self._labs(monkeypatch, 410, gflow_home)
        attested = FlowSessionStatus(
            outcome=FlowSessionOutcome.AUTHENTICATED, user_email="a@b.co", source="t"
        )
        probe = AsyncMock(return_value=attested)
        monkeypatch.setattr("gflow_cli.auth.verification._verify_migrated_host_fallback", probe)

        status = await verify_flow_profile(profile, source="t")

        assert status is attested
        probe.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_gone_labs_oracle_is_still_fail_closed(
        self, gflow_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Google cookies, but the server-attested probe declines: never AUTHENTICATED,
        and the advice is to sign in again, not to check the network."""
        profile = self._labs(monkeypatch, 410, gflow_home)
        monkeypatch.setattr(
            "gflow_cli.auth.verification._verify_migrated_host_fallback",
            AsyncMock(return_value=None),
        )
        status = await verify_flow_profile(profile, source="t")
        assert status.outcome is FlowSessionOutcome.GOOGLE_SESSION_ONLY

    @pytest.mark.asyncio
    async def test_a_gone_labs_oracle_without_google_cookies_is_no_session(
        self, gflow_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The e2e `no_session` case: an empty profile read as a network problem."""
        profile = self._labs(monkeypatch, 410, gflow_home, google=False)
        probe = AsyncMock(return_value=None)
        monkeypatch.setattr("gflow_cli.auth.verification._verify_migrated_host_fallback", probe)
        status = await verify_flow_profile(profile, source="t")
        assert status.outcome is FlowSessionOutcome.NO_SESSION
        probe.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_transient_labs_error_does_not_launch_the_probe(
        self, gflow_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        profile = self._labs(monkeypatch, 503, gflow_home)
        probe = AsyncMock(return_value=None)
        monkeypatch.setattr("gflow_cli.auth.verification._verify_migrated_host_fallback", probe)
        status = await verify_flow_profile(profile, source="t")
        assert status.outcome is FlowSessionOutcome.VERIFICATION_ERROR
        probe.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_bad_browser_override_propagates_as_configuration_error(
        self, gflow_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from gflow_cli.errors import ConfigurationError

        profile = self._labs(monkeypatch, 410, gflow_home)
        monkeypatch.setattr(
            "gflow_cli.auth.verification.fetch_flow_session_httpx",
            AsyncMock(side_effect=ConfigurationError("CHROME_BINARY is invalid")),
        )

        with pytest.raises(ConfigurationError, match="CHROME_BINARY"):
            await verify_flow_profile(profile, source="status")

    @pytest.mark.asyncio
    async def test_a_gone_labs_oracle_with_unavailable_probe_is_profile_unavailable(
        self, gflow_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#1640: a Playwright failure in migrated fallback surfaces PROFILE_UNAVAILABLE."""
        from structlog.testing import capture_logs

        profile = self._labs(monkeypatch, 410, gflow_home)
        mock_ap = _migrated_mock()
        mock_ap.return_value.__aenter__.return_value.chromium.launch_persistent_context = AsyncMock(
            side_effect=PlaywrightError("TargetClosedError /secret/profile/path")
        )
        monkeypatch.setattr("gflow_cli.auth.strategies.async_playwright", mock_ap)

        with (
            patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings,
            capture_logs() as logs,
        ):
            mock_settings.return_value.home = gflow_home
            status = await verify_flow_profile(profile, source="status")

        assert status.outcome is FlowSessionOutcome.PROFILE_UNAVAILABLE
        assert status.cause == "Error"
        assert "/secret/profile/path" not in status.detail
        assert not [e for e in logs if e["event"] == "auth_migrated_host_fallback_authenticated"]

    @pytest.mark.asyncio
    async def test_a_gone_labs_oracle_with_held_profile_raises_profile_locked(
        self, gflow_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#1640: holding ProfileLease stops verify_flow_profile from reporting signed out."""
        from gflow_cli.profile_lease import ProfileLease

        profile = self._labs(monkeypatch, 410, gflow_home)
        mock_ap = _migrated_mock()
        monkeypatch.setattr("gflow_cli.auth.strategies.async_playwright", mock_ap)

        with patch("gflow_cli.auth.verification.get_settings", **NO_PROXY) as mock_settings:
            mock_settings.return_value.home = gflow_home
            with ProfileLease(profile), pytest.raises(ProfileLockedError):
                await verify_flow_profile(profile, source="status")


@pytest.mark.parametrize(
    ("google_session", "expected"),
    [(False, FlowSessionOutcome.NO_SESSION), (True, FlowSessionOutcome.GOOGLE_SESSION_ONLY)],
)
def test_a_gone_labs_session_reads_as_no_labs_user(
    google_session: bool, expected: FlowSessionOutcome
) -> None:
    """#1023, at the shared classifier: the login poll, `verify_flow_session` and
    `verify_flow_profile` all read labs through it, so all three see the same answer."""
    from gflow_cli.auth.verification import evaluate_session_response

    status = evaluate_session_response(
        410, '{"error":"gone"}', google_session=google_session, source="t"
    )
    assert status.outcome is expected
