from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from structlog.testing import capture_logs

from gflow_cli.auth.internal_chromium import UNVERIFIED_HINT, UNVERIFIED_MESSAGE
from gflow_cli.auth.real_chrome import GEMINI_URL
from gflow_cli.auth.strategies import InternalChromiumStrategy, RealChromeStrategy
from gflow_cli.auth.verification import FlowSessionOutcome, FlowSessionStatus
from gflow_cli.errors import (
    AuthBrowserRejectedError,
    AuthLoginTimeoutError,
    AuthMissingError,
    BrowserSandboxUnavailableError,
    ConfigurationError,
    ProfileEngineDowngradeError,
    ProfileLockedError,
    SecurityError,
)
from tests.fixtures.settings_mock import NO_PROXY


def _status(outcome: FlowSessionOutcome, email: str | None = None) -> FlowSessionStatus:
    """Build a FlowSessionStatus for mocking verify_flow_session."""
    return FlowSessionStatus(outcome=outcome, user_email=email, source="chrome")


def _build_mock_proc() -> MagicMock:
    """Return a mock asyncio subprocess Process that exits cleanly.

    ``wait`` is async (awaited by the strategy); ``terminate`` / ``kill`` are
    synchronous on :class:`asyncio.subprocess.Process`.
    """
    mock_proc = MagicMock(name="proc")
    mock_proc.wait = AsyncMock(return_value=0)
    mock_proc.terminate = MagicMock()
    mock_proc.kill = MagicMock()
    return mock_proc


def _force_subprocess_path() -> Any:
    """Pin RealChromeStrategy to its RETAINED subprocess path.

    The default is now the owned-Playwright browser; without this pin these
    tests would launch a real Chrome on any machine that has one.
    """
    return patch(
        "gflow_cli.auth.real_chrome.is_playwright_chrome_channel_available",
        return_value=False,
    )


def _record_lease_events(monkeypatch: pytest.MonkeyPatch, events: list[str]) -> None:
    """Patch ProfileLease.acquire/release to append to ``events`` — no real locks."""
    from gflow_cli.profile_lease import ProfileLease

    def acq(self: ProfileLease) -> ProfileLease:
        events.append("acquire")
        return self

    def rel(self: ProfileLease) -> None:
        events.append("release")

    monkeypatch.setattr(ProfileLease, "acquire", acq)
    monkeypatch.setattr(ProfileLease, "release", rel)


# ---------------------------------------------------------------------------
# RealChromeStrategy — Passive Capture (v0.6.0a3)
# ---------------------------------------------------------------------------


class TestRealChromeStrategy:
    @pytest.mark.asyncio
    async def test_real_chrome_launch_flags(self, tmp_path: Path) -> None:
        """Verify Chrome launches WITHOUT --remote-debugging-port or --enable-automation."""
        strategy = RealChromeStrategy()
        gflow_home = tmp_path / "gflow_home"
        profile_dir = gflow_home / "profile_default"
        gflow_home.mkdir()

        mock_proc = _build_mock_proc()
        mock_create = AsyncMock(return_value=mock_proc)
        fake_chrome = r"C:\fake\chrome.exe"
        verified = _status(FlowSessionOutcome.AUTHENTICATED, "test@example.com")

        with (
            patch("gflow_cli.auth.real_chrome.get_settings", **NO_PROXY) as mock_settings,
            _force_subprocess_path(),
            patch("gflow_cli.auth.real_chrome.find_chrome_executable", return_value=fake_chrome),
            patch("gflow_cli.auth.real_chrome.asyncio.create_subprocess_exec", mock_create),
            patch(
                "gflow_cli.auth.real_chrome.verify_flow_profile",
                AsyncMock(return_value=verified),
            ),
        ):
            mock_settings.return_value.home = gflow_home
            await strategy.login(profile_dir, headless=False)

        args_list = mock_create.call_args.args
        assert args_list[0] == fake_chrome
        assert f"--user-data-dir={profile_dir}" in args_list
        assert "--password-store=basic" in args_list
        assert "--enable-automation" not in args_list
        assert not any("--remote-debugging-port" in a for a in args_list)
        assert GEMINI_URL in args_list  # Chrome opens directly on the Flow page
        # Login window matches the generation viewport (#315 consistency).
        assert "--window-size=1920,1080" in args_list

    @pytest.mark.asyncio
    async def test_real_chrome_success_writes_marker(self, tmp_path: Path) -> None:
        """On an authenticated Flow session, login writes the .gflow_browser_strategy marker."""
        strategy = RealChromeStrategy()
        gflow_home = tmp_path / "gflow_home"
        profile_dir = gflow_home / "profile_default"
        gflow_home.mkdir()

        mock_proc = _build_mock_proc()
        verified = _status(FlowSessionOutcome.AUTHENTICATED, "test@example.com")

        with (
            patch("gflow_cli.auth.real_chrome.get_settings", **NO_PROXY) as mock_settings,
            _force_subprocess_path(),
            patch(
                "gflow_cli.auth.real_chrome.find_chrome_executable",
                return_value=r"C:\fake\chrome.exe",
            ),
            patch(
                "gflow_cli.auth.real_chrome.asyncio.create_subprocess_exec",
                AsyncMock(return_value=mock_proc),
            ),
            patch(
                "gflow_cli.auth.real_chrome.verify_flow_profile",
                AsyncMock(return_value=verified),
            ),
        ):
            mock_settings.return_value.home = gflow_home
            await strategy.login(profile_dir, headless=False)

        marker = profile_dir / ".gflow_browser_strategy"
        assert marker.exists()
        assert marker.read_text(encoding="utf-8") == "chrome"
        account_file = profile_dir / ".gflow_account"
        assert account_file.exists(), ".gflow_account must be written on successful login"
        assert account_file.read_text(encoding="utf-8") == "test@example.com"

    @pytest.mark.asyncio
    async def test_real_chrome_lease_released_before_verification(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The passive-capture profile lease wraps ONLY the running Chrome and is
        released BEFORE verify_flow_profile runs (which owns its own probe lease
        on the same profile — a nested lease would be a same-process
        double-acquire) (D3)."""
        strategy = RealChromeStrategy()
        gflow_home = tmp_path / "gflow_home"
        profile_dir = gflow_home / "profile_default"
        gflow_home.mkdir()

        events: list[str] = []
        _record_lease_events(monkeypatch, events)

        async def _verify(*_a: object, **_k: object) -> FlowSessionStatus:
            events.append("verify")
            return _status(FlowSessionOutcome.AUTHENTICATED, "test@example.com")

        with (
            patch("gflow_cli.auth.real_chrome.get_settings", **NO_PROXY) as mock_settings,
            _force_subprocess_path(),
            patch(
                "gflow_cli.auth.real_chrome.find_chrome_executable",
                return_value=r"C:\fake\chrome.exe",
            ),
            patch(
                "gflow_cli.auth.real_chrome.asyncio.create_subprocess_exec",
                AsyncMock(return_value=_build_mock_proc()),
            ),
            patch("gflow_cli.auth.real_chrome.verify_flow_profile", _verify),
        ):
            mock_settings.return_value.home = gflow_home
            await strategy.login(profile_dir, headless=False)

        # Lease acquired then released around Chrome, THEN verification runs.
        assert events == ["acquire", "release", "verify"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "outcome",
        [
            FlowSessionOutcome.GOOGLE_SESSION_ONLY,
            FlowSessionOutcome.NO_SESSION,
            FlowSessionOutcome.VERIFICATION_ERROR,
            FlowSessionOutcome.COOKIE_STORE_UNREADABLE,  # #796: no KeyError on login
        ],
    )
    async def test_real_chrome_unverified_raises_auth_missing(
        self, tmp_path: Path, outcome: FlowSessionOutcome
    ) -> None:
        """A non-authenticated outcome fails the login with AuthMissingError."""
        strategy = RealChromeStrategy()
        gflow_home = tmp_path / "gflow_home"
        profile_dir = gflow_home / "profile_default"
        gflow_home.mkdir()

        mock_proc = _build_mock_proc()

        with (
            patch("gflow_cli.auth.real_chrome.get_settings", **NO_PROXY) as mock_settings,
            _force_subprocess_path(),
            patch(
                "gflow_cli.auth.real_chrome.find_chrome_executable",
                return_value=r"C:\fake\chrome.exe",
            ),
            patch(
                "gflow_cli.auth.real_chrome.asyncio.create_subprocess_exec",
                AsyncMock(return_value=mock_proc),
            ),
            patch(
                "gflow_cli.auth.real_chrome.verify_flow_profile",
                AsyncMock(return_value=_status(outcome)),
            ),
        ):
            mock_settings.return_value.home = gflow_home
            with pytest.raises(AuthMissingError) as exc_info:
                await strategy.login(profile_dir, headless=False)

        assert exc_info.value.detail == UNVERIFIED_MESSAGE[outcome]
        assert exc_info.value.remediation_hint == UNVERIFIED_HINT[outcome]
        assert not (profile_dir / ".gflow_browser_strategy").exists()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "probe",
        [
            AsyncMock(return_value=_status(FlowSessionOutcome.PROFILE_UNAVAILABLE)),
            AsyncMock(side_effect=ProfileLockedError("profile is locked (held)")),
        ],
        ids=["cookie-read-could-not-run", "profile-held"],
    )
    async def test_real_chrome_keeps_the_marker_when_the_check_could_not_run(
        self, tmp_path: Path, probe: AsyncMock
    ) -> None:
        """#1400 item 2: a check that could not run is no evidence of a missing session.
        Rolling the marker back made later commands open the Chrome-written profile with
        the bundled Chromium (ProfileEngineDowngradeError), so the marker stays and the
        login still fails with the local cause."""
        strategy = RealChromeStrategy()
        gflow_home = tmp_path / "gflow_home"
        profile_dir = gflow_home / "profile_default"
        gflow_home.mkdir()

        with (
            patch("gflow_cli.auth.real_chrome.get_settings", **NO_PROXY) as mock_settings,
            _force_subprocess_path(),
            patch(
                "gflow_cli.auth.real_chrome.find_chrome_executable",
                return_value=r"C:\fake\chrome.exe",
            ),
            patch(
                "gflow_cli.auth.real_chrome.asyncio.create_subprocess_exec",
                AsyncMock(return_value=_build_mock_proc()),
            ),
            patch("gflow_cli.auth.real_chrome.verify_flow_profile", probe),
        ):
            mock_settings.return_value.home = gflow_home
            with pytest.raises((AuthMissingError, ProfileLockedError)) as exc_info:
                await strategy.login(profile_dir, headless=False)

        if isinstance(exc_info.value, AuthMissingError):
            outcome = FlowSessionOutcome.PROFILE_UNAVAILABLE
            assert exc_info.value.remediation_hint == UNVERIFIED_HINT[outcome]
        assert (profile_dir / ".gflow_browser_strategy").read_text(encoding="utf-8") == "chrome"

    @pytest.mark.asyncio
    async def test_real_chrome_preserves_preexisting_marker_on_transient_failure(
        self, tmp_path: Path
    ) -> None:
        """A re-login on a previously-verified chrome profile that hits a
        transient VERIFICATION_ERROR must NOT delete the pre-existing marker —
        otherwise channel_for_profile stops returning 'chrome' and FlowApiClient
        downgrades to bundled Chromium on a real-Chrome profile."""
        strategy = RealChromeStrategy()
        gflow_home = tmp_path / "gflow_home"
        profile_dir = gflow_home / "profile_default"
        profile_dir.mkdir(parents=True)
        # Profile was verified-chrome on a previous successful login.
        marker = profile_dir / ".gflow_browser_strategy"
        marker.write_text("chrome", encoding="utf-8")

        mock_proc = _build_mock_proc()

        with (
            patch("gflow_cli.auth.real_chrome.get_settings", **NO_PROXY) as mock_settings,
            _force_subprocess_path(),
            patch(
                "gflow_cli.auth.real_chrome.find_chrome_executable",
                return_value=r"C:\fake\chrome.exe",
            ),
            patch(
                "gflow_cli.auth.real_chrome.asyncio.create_subprocess_exec",
                AsyncMock(return_value=mock_proc),
            ),
            patch(
                "gflow_cli.auth.real_chrome.verify_flow_profile",
                AsyncMock(return_value=_status(FlowSessionOutcome.VERIFICATION_ERROR)),
            ),
        ):
            mock_settings.return_value.home = gflow_home
            with pytest.raises(AuthMissingError):
                await strategy.login(profile_dir, headless=False)

        # The marker the profile already had must survive the transient failure.
        assert marker.exists(), "pre-existing chrome marker must survive a transient failure"
        assert marker.read_text(encoding="utf-8") == "chrome"

    @pytest.mark.asyncio
    async def test_real_chrome_marker_rollback_is_logged(self, tmp_path: Path) -> None:
        """#644: rolling the speculative marker back must be observable.

        The rollback flips ``channel_for_profile`` away from 'chrome', which
        silently downgrades generation to bundled Chromium. It previously
        emitted nothing at all, so the first real occurrence was visible only
        as a user report weeks later.
        """
        strategy = RealChromeStrategy()
        gflow_home = tmp_path / "gflow_home"
        profile_dir = gflow_home / "profile_default"
        gflow_home.mkdir()

        with (
            patch("gflow_cli.auth.real_chrome.get_settings", **NO_PROXY) as mock_settings,
            _force_subprocess_path(),
            patch(
                "gflow_cli.auth.real_chrome.find_chrome_executable",
                return_value=r"C:\fake\chrome.exe",
            ),
            patch(
                "gflow_cli.auth.real_chrome.asyncio.create_subprocess_exec",
                AsyncMock(return_value=_build_mock_proc()),
            ),
            patch(
                "gflow_cli.auth.real_chrome.verify_flow_profile",
                AsyncMock(return_value=_status(FlowSessionOutcome.VERIFICATION_ERROR)),
            ),
            capture_logs() as logs,
        ):
            mock_settings.return_value.home = gflow_home
            with pytest.raises(AuthMissingError):
                await strategy.login(profile_dir, headless=False)

        rollbacks = [e for e in logs if e.get("event") == "auth_chrome_marker_rolled_back"]
        assert len(rollbacks) == 1, f"expected exactly one rollback event, got {logs}"
        # The outcome separates "the probe endpoint was unreachable" from
        # "genuinely signed out" — the #644 discriminator. It is an enum value,
        # never response content, so it cannot carry a token or cookie.
        assert rollbacks[0]["outcome"] == FlowSessionOutcome.VERIFICATION_ERROR.value

    @pytest.mark.asyncio
    async def test_real_chrome_no_rollback_event_when_marker_survives(self, tmp_path: Path) -> None:
        """No rollback happened, so no rollback event — the signal must stay rare."""
        strategy = RealChromeStrategy()
        gflow_home = tmp_path / "gflow_home"
        profile_dir = gflow_home / "profile_default"
        profile_dir.mkdir(parents=True)
        (profile_dir / ".gflow_browser_strategy").write_text("chrome", encoding="utf-8")

        with (
            patch("gflow_cli.auth.real_chrome.get_settings", **NO_PROXY) as mock_settings,
            _force_subprocess_path(),
            patch(
                "gflow_cli.auth.real_chrome.find_chrome_executable",
                return_value=r"C:\fake\chrome.exe",
            ),
            patch(
                "gflow_cli.auth.real_chrome.asyncio.create_subprocess_exec",
                AsyncMock(return_value=_build_mock_proc()),
            ),
            patch(
                "gflow_cli.auth.real_chrome.verify_flow_profile",
                AsyncMock(return_value=_status(FlowSessionOutcome.VERIFICATION_ERROR)),
            ),
            capture_logs() as logs,
        ):
            mock_settings.return_value.home = gflow_home
            with pytest.raises(AuthMissingError):
                await strategy.login(profile_dir, headless=False)

        assert not [e for e in logs if e.get("event") == "auth_chrome_marker_rolled_back"]

    @pytest.mark.asyncio
    async def test_real_chrome_privacy_guard(self, tmp_path: Path) -> None:
        """Verify SecurityError when profile_dir is outside GFLOW_CLI_HOME."""
        strategy = RealChromeStrategy()
        gflow_home = tmp_path / "gflow_home"
        gflow_home.mkdir()
        outside_dir = tmp_path / "system_chrome_profile"
        outside_dir.mkdir()

        with patch("gflow_cli.auth.real_chrome.get_settings", **NO_PROXY) as mock_settings:
            mock_settings.return_value.home = gflow_home
            with pytest.raises(SecurityError) as excinfo:
                await strategy.login(outside_dir, headless=False)

        assert "outside of GFLOW_CLI_HOME" in str(excinfo.value)

    @pytest.mark.asyncio
    async def test_real_chrome_timeout_raises(self, tmp_path: Path) -> None:
        """AuthLoginTimeoutError raised when asyncio.wait_for times out.

        Mocks asyncio.wait_for to raise asyncio.TimeoutError, simulating the
        case where the user never closes Chrome within timeout_seconds.
        """
        strategy = RealChromeStrategy(timeout_seconds=0)
        gflow_home = tmp_path / "gflow_home"
        profile_dir = gflow_home / "profile_default"
        gflow_home.mkdir()

        mock_proc = _build_mock_proc()

        async def _raise_timeout(awaitable: object, *_a: object, **_kw: object) -> None:
            # wait_for normally consumes the awaitable; close the un-awaited
            # proc.wait() coroutine so it doesn't emit a RuntimeWarning.
            close = getattr(awaitable, "close", None)
            if callable(close):
                close()
            raise TimeoutError

        with (
            patch("gflow_cli.auth.real_chrome.get_settings", **NO_PROXY) as mock_settings,
            _force_subprocess_path(),
            patch(
                "gflow_cli.auth.real_chrome.find_chrome_executable",
                return_value=r"C:\fake\chrome.exe",
            ),
            patch(
                "gflow_cli.auth.real_chrome.asyncio.create_subprocess_exec",
                AsyncMock(return_value=mock_proc),
            ),
            patch("gflow_cli.auth.real_chrome.asyncio.wait_for", side_effect=_raise_timeout),
        ):
            mock_settings.return_value.home = gflow_home
            with pytest.raises(AuthLoginTimeoutError) as excinfo:
                await strategy.login(profile_dir, headless=False)

        assert "0s" in str(excinfo.value)
        mock_proc.terminate.assert_called_once()


# ---------------------------------------------------------------------------
# InternalChromiumStrategy
# ---------------------------------------------------------------------------


class TestInternalChromiumStrategy:
    @pytest.mark.asyncio
    async def test_profile_in_use_launch_failure_remains_profile_locked(
        self, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        profile = home / "profile"
        profile.mkdir(parents=True)
        pw = MagicMock()
        pw.chromium.launch_persistent_context = AsyncMock(
            side_effect=RuntimeError("profile is already in use by another instance")
        )
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=pw)
        cm.__aexit__ = AsyncMock(return_value=False)
        with (
            patch("gflow_cli.auth.internal_chromium.get_settings", **NO_PROXY) as settings,
            patch("gflow_cli.auth.strategies.async_playwright", return_value=cm),
            pytest.raises(ProfileLockedError),
        ):
            settings.return_value.home = home
            await InternalChromiumStrategy().login(profile, headless=False)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("message", "hint"),
        [
            ("Executable doesn't exist at C:/x/chrome.exe", "playwright install chromium"),
            ("Chromium distribution 'chrome' is not found at C:/x", "Install Google Chrome"),
        ],
    )
    async def test_missing_browser_names_the_install_command(
        self, tmp_path: Path, message: str, hint: str
    ) -> None:
        profile = tmp_path / "home" / "profile"
        profile.mkdir(parents=True)
        pw = MagicMock()
        pw.chromium.launch_persistent_context = AsyncMock(side_effect=RuntimeError(message))
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=pw)
        cm.__aexit__ = AsyncMock(return_value=False)
        with (
            patch("gflow_cli.auth.internal_chromium.get_settings", **NO_PROXY) as settings,
            patch("gflow_cli.auth.strategies.async_playwright", return_value=cm),
            pytest.raises(ConfigurationError) as info,
        ):
            settings.return_value.home = tmp_path / "home"
            await InternalChromiumStrategy().login(profile, headless=False)
        assert hint in (info.value.remediation_hint or "")

    @pytest.mark.asyncio
    async def test_sandbox_launch_failure_is_typed(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        profile = home / "profile"
        profile.mkdir(parents=True)
        pw = MagicMock()
        pw.chromium.launch_persistent_context = AsyncMock(
            side_effect=RuntimeError("Chromium sandboxing failed! No usable sandbox!")
        )
        cm = MagicMock()
        cm.__aenter__ = AsyncMock(return_value=pw)
        cm.__aexit__ = AsyncMock(return_value=False)
        with (
            patch("gflow_cli.auth.internal_chromium.get_settings", **NO_PROXY) as settings,
            patch("gflow_cli.auth.strategies.async_playwright", return_value=cm),
            pytest.raises(BrowserSandboxUnavailableError) as info,
        ):
            settings.return_value.home = home
            await InternalChromiumStrategy().login(profile, headless=False)
        assert isinstance(info.value, ConfigurationError)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("configured", [False, True])
    async def test_internal_chromium_standard_behavior(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, configured: bool
    ) -> None:
        """Internal Chromium detects success via the /api/auth/session probe."""
        strategy = InternalChromiumStrategy()
        gflow_home = tmp_path / "gflow_home"
        gflow_home.mkdir()
        profile_dir = gflow_home / "profile_internal"
        binary = tmp_path / "chromium"
        binary.write_text("browser", encoding="utf-8")
        binary.chmod(0o755)
        if configured:
            monkeypatch.setenv("CHROME_BINARY", str(binary))
        else:
            monkeypatch.delenv("CHROME_BINARY", raising=False)

        def refuse_downgrade(*_args: object, **_kwargs: object) -> None:
            raise ProfileEngineDowngradeError(detail="re-login is the recovery path")

        monkeypatch.setattr(
            "gflow_cli.auth.internal_chromium.ensure_profile_engine_compatible",
            refuse_downgrade,
            raising=False,
        )

        mock_resp = MagicMock(name="resp")
        mock_resp.status = 200
        mock_resp.text = AsyncMock(return_value='{"user": {"email": "test@example.com"}}')

        mock_page = MagicMock(name="page")
        # Mirror the runtime contract: the strategy has just navigated to GEMINI_URL,
        # so the page IS on the Flow host. Left as a bare MagicMock attribute this is
        # not a str, the poll's host guard reads "still mid-OAuth" and the loop spins
        # until the 600 s timeout instead of polling once.
        mock_page.url = "https://labs.google/fx/tools/flow"
        mock_page.goto = AsyncMock()
        # Explicit, because a bare MagicMock attribute is TRUTHY: left unset,
        # `page.is_closed()` reports "the user already closed the window" on the
        # first poll and the loop breaks before doing anything under test.
        mock_page.is_closed = MagicMock(return_value=False)
        mock_page.request.get = AsyncMock(return_value=mock_resp)

        mock_ctx = MagicMock(name="ctx")
        mock_ctx.pages = [mock_page]
        mock_ctx.cookies = AsyncMock(return_value=[{"name": "SAPISID", "value": "x"}])
        mock_ctx.close = AsyncMock()
        mock_ctx.new_page = AsyncMock(return_value=mock_page)

        mock_pw_obj = MagicMock(name="pw")
        mock_launch_pctx = AsyncMock(return_value=mock_ctx)
        mock_pw_obj.chromium.launch_persistent_context = mock_launch_pctx

        mock_cm = MagicMock(name="cm")
        mock_cm.__aenter__ = AsyncMock(return_value=mock_pw_obj)
        mock_cm.__aexit__ = AsyncMock(return_value=False)
        mock_ap = MagicMock(name="async_playwright", return_value=mock_cm)

        with (
            patch("gflow_cli.auth.internal_chromium.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
            patch(
                "gflow_cli.auth.internal_chromium.verify_flow_profile",
                AsyncMock(
                    return_value=_status(FlowSessionOutcome.AUTHENTICATED, "test@example.com")
                ),
            ),
            patch("asyncio.sleep", AsyncMock()),
        ):
            mock_settings.return_value.home = gflow_home
            await strategy.login(profile_dir, headless=False)

        _, kwargs = mock_launch_pctx.call_args
        assert kwargs.get("executable_path") == (str(binary) if configured else None)
        assert "channel" not in kwargs or kwargs["channel"] != "chrome"
        launch_args = kwargs.get("args", [])
        # G12 stealth flags. Measured 2026-09-08 (docs/superpowers/spikes/
        # 2026-09-08-g12-blocks-webdriver-not-playwright.md): without them
        # navigator.webdriver is True and Google routes to /v3/signin/rejected
        # in 17.5s; with them both real Chrome and bundled Chromium signed in.
        assert "--disable-blink-features=AutomationControlled" in launch_args
        assert kwargs.get("ignore_default_args") == ["--enable-automation"]
        # Playwright defaults chromium_sandbox=False, injecting --no-sandbox —
        # an extra automation signal plus Chrome's unsupported-flag banner.
        assert kwargs.get("chromium_sandbox") is True
        # #315: log in at the size generation runs at — through the REAL OS
        # window. An explicit viewport makes Playwright emulate that size and
        # pushes Google's sign-in form off-screen on smaller/scaled displays.
        assert "--window-size=1920,1080" in launch_args
        assert kwargs.get("no_viewport") is True
        assert "viewport" not in kwargs
        # Load-bearing beyond auth: macOS keychain prompt on the profile (#222).
        assert "--password-store=basic" in launch_args
        mock_page.request.get.assert_awaited()
        account_file = profile_dir / ".gflow_account"
        assert account_file.exists(), ".gflow_account must be written on successful login"
        assert account_file.read_text(encoding="utf-8") == "test@example.com"

    @pytest.mark.asyncio
    async def test_internal_chromium_wraps_launch_in_profile_lease(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Internal Chromium login owns the profile: acquire before launch,
        release after the login context closes (D3)."""
        strategy = InternalChromiumStrategy()
        gflow_home = tmp_path / "gflow_home"
        gflow_home.mkdir()
        profile_dir = gflow_home / "profile_internal"

        events: list[str] = []
        _record_lease_events(monkeypatch, events)

        mock_resp = MagicMock(name="resp")
        mock_resp.status = 200
        mock_resp.text = AsyncMock(return_value='{"user": {"email": "test@example.com"}}')
        mock_page = MagicMock(name="page")
        # Mirror the runtime contract: the strategy has just navigated to GEMINI_URL,
        # so the page IS on the Flow host. Left as a bare MagicMock attribute this is
        # not a str, the poll's host guard reads "still mid-OAuth" and the loop spins
        # until the 600 s timeout instead of polling once.
        mock_page.url = "https://labs.google/fx/tools/flow"
        mock_page.goto = AsyncMock()
        # Explicit, because a bare MagicMock attribute is TRUTHY: left unset,
        # `page.is_closed()` reports "the user already closed the window" on the
        # first poll and the loop breaks before doing anything under test.
        mock_page.is_closed = MagicMock(return_value=False)
        mock_page.request.get = AsyncMock(return_value=mock_resp)
        mock_ctx = MagicMock(name="ctx")
        mock_ctx.pages = [mock_page]
        mock_ctx.cookies = AsyncMock(return_value=[{"name": "SAPISID", "value": "x"}])
        mock_ctx.close = AsyncMock()
        mock_ctx.new_page = AsyncMock(return_value=mock_page)

        async def _launch(*_a: object, **_k: object) -> MagicMock:
            events.append("launch")
            return mock_ctx

        mock_pw_obj = MagicMock(name="pw")
        mock_pw_obj.chromium.launch_persistent_context = AsyncMock(side_effect=_launch)
        mock_cm = MagicMock(name="cm")
        mock_cm.__aenter__ = AsyncMock(return_value=mock_pw_obj)
        mock_cm.__aexit__ = AsyncMock(return_value=False)
        mock_ap = MagicMock(name="async_playwright", return_value=mock_cm)

        with (
            patch("gflow_cli.auth.internal_chromium.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
            patch(
                "gflow_cli.auth.internal_chromium.verify_flow_profile",
                AsyncMock(
                    return_value=_status(FlowSessionOutcome.AUTHENTICATED, "test@example.com")
                ),
            ),
            patch("asyncio.sleep", AsyncMock()),
        ):
            mock_settings.return_value.home = gflow_home
            await strategy.login(profile_dir, headless=False)

        assert events == ["acquire", "launch", "release"]

    @pytest.mark.asyncio
    async def test_internal_chromium_timeout_raises(self, tmp_path: Path) -> None:
        """AuthLoginTimeoutError is raised when the session never authenticates."""
        strategy = InternalChromiumStrategy(timeout_seconds=0)
        gflow_home = tmp_path / "gflow_home"
        gflow_home.mkdir()
        profile_dir = gflow_home / "profile_internal"

        mock_resp = MagicMock(name="resp")
        mock_resp.status = 200
        mock_resp.text = AsyncMock(return_value="{}")

        mock_page = MagicMock(name="page")
        # Mirror the runtime contract: the strategy has just navigated to GEMINI_URL,
        # so the page IS on the Flow host. Left as a bare MagicMock attribute this is
        # not a str, the poll's host guard reads "still mid-OAuth" and the loop spins
        # until the 600 s timeout instead of polling once.
        mock_page.url = "https://labs.google/fx/tools/flow"
        mock_page.goto = AsyncMock()
        # Explicit, because a bare MagicMock attribute is TRUTHY: left unset,
        # `page.is_closed()` reports "the user already closed the window" on the
        # first poll and the loop breaks before doing anything under test.
        mock_page.is_closed = MagicMock(return_value=False)
        mock_page.request.get = AsyncMock(return_value=mock_resp)

        mock_ctx = MagicMock(name="ctx")
        mock_ctx.pages = [mock_page]
        mock_ctx.cookies = AsyncMock(return_value=[])
        mock_ctx.close = AsyncMock()
        mock_ctx.new_page = AsyncMock(return_value=mock_page)

        mock_pw_obj = MagicMock(name="pw")
        mock_pw_obj.chromium.launch_persistent_context = AsyncMock(return_value=mock_ctx)

        mock_cm = MagicMock(name="cm")
        mock_cm.__aenter__ = AsyncMock(return_value=mock_pw_obj)
        mock_cm.__aexit__ = AsyncMock(return_value=False)
        mock_ap = MagicMock(name="async_playwright", return_value=mock_cm)

        with (
            patch("gflow_cli.auth.internal_chromium.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
            patch("asyncio.sleep", AsyncMock()),
        ):
            mock_settings.return_value.home = gflow_home
            with pytest.raises(AuthLoginTimeoutError) as excinfo:
                await strategy.login(profile_dir, headless=False)

        assert "0s" in str(excinfo.value)
        mock_ctx.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_internal_chromium_rejected_browser_raises_guidance(
        self,
        tmp_path: Path,
    ) -> None:
        """Google's rejected-browser page should fail fast with Chrome guidance."""
        strategy = InternalChromiumStrategy(timeout_seconds=600)
        gflow_home = tmp_path / "gflow_home"
        gflow_home.mkdir()
        profile_dir = gflow_home / "profile_internal"

        mock_success_loc = MagicMock()
        mock_success_loc.is_visible = AsyncMock(return_value=False)

        mock_page = MagicMock(name="page")
        mock_page.url = "https://accounts.google.com/v3/signin/rejected?continue=flow"
        mock_page.goto = AsyncMock()
        # Explicit, because a bare MagicMock attribute is TRUTHY: left unset,
        # `page.is_closed()` reports "the user already closed the window" on the
        # first poll and the loop breaks before doing anything under test.
        mock_page.is_closed = MagicMock(return_value=False)
        mock_page.get_by_text.return_value = mock_success_loc

        mock_ctx = MagicMock(name="ctx")
        mock_ctx.pages = [mock_page]
        mock_ctx.cookies = AsyncMock(return_value=[])
        mock_ctx.close = AsyncMock()
        mock_ctx.new_page = AsyncMock(return_value=mock_page)

        mock_pw_obj = MagicMock(name="pw")
        mock_pw_obj.chromium.launch_persistent_context = AsyncMock(return_value=mock_ctx)

        mock_cm = MagicMock(name="cm")
        mock_cm.__aenter__ = AsyncMock(return_value=mock_pw_obj)
        mock_cm.__aexit__ = AsyncMock(return_value=False)
        mock_ap = MagicMock(name="async_playwright", return_value=mock_cm)

        with (
            patch("gflow_cli.auth.internal_chromium.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
            patch("asyncio.sleep", AsyncMock()),
        ):
            mock_settings.return_value.home = gflow_home
            with pytest.raises(AuthBrowserRejectedError) as excinfo:
                await strategy.login(profile_dir, headless=False)

        # This used to assert the hint said "--browser chrome" / "GFLOW_CLI_AUTH_BROWSER=chrome",
        # i.e. "you picked the wrong binary, pick Chrome". The 2026-09-08 spike disproved
        # that: bundled Chromium signed in fine WITH the anti-automation flags, and real
        # Chrome was rejected WITHOUT them. Pinning the old advice would have kept a
        # now-wrong remediation on the one exit code whose whole job is to explain this.
        # Assert the cause, which is what stays true.
        hint = excinfo.value.remediation_hint
        assert hint is not None
        assert "navigator.webdriver" in hint
        assert "gflow auth login" in hint
        mock_ctx.close.assert_called_once()


class TestInternalChromiumLabsGone:
    """#1026 — since 2026-10-22 labs answers `410 {"error"}` to every account, so the
    labs probe can never say AUTHENTICATED. The internal strategy must stop on the
    migrated-cookie signal and let `verify_flow_profile` (the #791 server-attested
    check) decide, exactly as the chrome strategy does — not wait to its deadline."""

    MIGRATED_JAR = [
        {"name": "SAPISID", "value": "x", "domain": ".google.com"},
        {"name": "__Secure-OSID", "value": "y", "domain": ".flow.google.com"},
    ]

    def _playwright(self) -> tuple[MagicMock, MagicMock]:
        resp = MagicMock(name="resp")
        resp.status = 410
        resp.text = AsyncMock(return_value='{"error":"gone"}')
        page = MagicMock(name="page")
        page.url = "https://flow.google.com/project/abc123"
        page.goto = AsyncMock()
        page.is_closed = MagicMock(return_value=False)
        page.request.get = AsyncMock(return_value=resp)
        ctx = MagicMock(name="ctx")
        ctx.pages = [page]
        ctx.cookies = AsyncMock(return_value=self.MIGRATED_JAR)
        ctx.close = AsyncMock()
        pw = MagicMock(name="pw")
        pw.chromium.launch_persistent_context = AsyncMock(return_value=ctx)
        cm = MagicMock(name="cm")
        cm.__aenter__ = AsyncMock(return_value=pw)
        cm.__aexit__ = AsyncMock(return_value=False)
        return MagicMock(name="async_playwright", return_value=cm), ctx

    async def _login(self, tmp_path: Path, verdict: FlowSessionStatus) -> tuple[Path, AsyncMock]:
        gflow_home = tmp_path / "gflow_home"
        gflow_home.mkdir()
        profile_dir = gflow_home / "profile_internal"
        mock_ap, _ = self._playwright()
        verify = AsyncMock(return_value=verdict)
        with (
            patch("gflow_cli.auth.internal_chromium.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.strategies.async_playwright", mock_ap),
            patch("gflow_cli.auth.internal_chromium.verify_flow_profile", verify, create=True),
            patch("asyncio.sleep", AsyncMock()),
        ):
            mock_settings.return_value.home = gflow_home
            # 1 s, not 600: before the fix this spins on real time until the deadline.
            await InternalChromiumStrategy(timeout_seconds=1).login(profile_dir, headless=False)
        return profile_dir, verify

    @pytest.mark.asyncio
    async def test_410_stream_with_migrated_cookies_is_verified_on_disk(
        self, tmp_path: Path
    ) -> None:
        verdict = FlowSessionStatus(
            outcome=FlowSessionOutcome.AUTHENTICATED,
            user_email="test@example.com",
            source="internal",
        )
        profile_dir, verify = await self._login(tmp_path, verdict)

        verify.assert_awaited_once_with(profile_dir, source="internal")
        assert (profile_dir / ".gflow_account").read_text(encoding="utf-8") == "test@example.com"
        # Bundled Chromium is not a chrome-strategy profile; never claim it is.
        assert not (profile_dir / ".gflow_browser_strategy").exists()

    @pytest.mark.asyncio
    async def test_unverified_disk_raises_auth_missing(self, tmp_path: Path) -> None:
        verdict = _status(FlowSessionOutcome.GOOGLE_SESSION_ONLY)
        with pytest.raises(AuthMissingError) as excinfo:
            await self._login(tmp_path, verdict)

        assert UNVERIFIED_MESSAGE[FlowSessionOutcome.GOOGLE_SESSION_ONLY] in str(excinfo.value)
        assert not (tmp_path / "gflow_home" / "profile_internal" / ".gflow_account").exists()


class TestRaiseOnCloseDefault:
    """`raise_on_close` defaults to True, and that default is load-bearing.

    The keyword means "the caller owns an on-disk fallback oracle": both login
    strategies now pass False and run `verify_flow_profile` afterwards (#1026). Any
    caller WITHOUT that oracle must keep the default, so a browser closed before the
    Flow sign-in completes raises. Nothing pinned that default —
    flipping it to False left the whole auth suite green while silently turning a failed
    login into a reported success with no `.gflow_account` written.
    """

    @pytest.mark.asyncio
    async def test_closed_before_auth_raises_by_default(self) -> None:
        from playwright.async_api import Error as PlaywrightError

        from gflow_cli.auth.internal_chromium import poll_session_until_authenticated

        page = MagicMock(name="page")
        page.url = "https://labs.google/fx/tools/flow"
        page.is_closed = MagicMock(return_value=True)
        page.request.get = AsyncMock(side_effect=PlaywrightError("Target closed"))

        ctx = MagicMock(name="ctx")
        ctx.cookies = AsyncMock(return_value=[])

        with pytest.raises(AuthLoginTimeoutError) as excinfo:
            # No `raise_on_close=` — the default is the thing under test.
            await poll_session_until_authenticated(ctx, page, 600, "internal")

        assert "closed" in str(excinfo.value).lower()

    @pytest.mark.asyncio
    async def test_closed_before_auth_returns_none_when_opted_out(self) -> None:
        from playwright.async_api import Error as PlaywrightError

        from gflow_cli.auth.internal_chromium import poll_session_until_authenticated

        page = MagicMock(name="page")
        page.url = "https://labs.google/fx/tools/flow"
        page.is_closed = MagicMock(return_value=True)
        page.request.get = AsyncMock(side_effect=PlaywrightError("Target closed"))

        ctx = MagicMock(name="ctx")
        ctx.cookies = AsyncMock(return_value=[])

        assert (
            await poll_session_until_authenticated(ctx, page, 600, "chrome", raise_on_close=False)
            is None
        )


class TestSessionPollStaysOffTheOAuthHandshake:
    """The session poll must not touch `/fx/api/auth/session` mid-OAuth.

    Observed live 2026-09-08: a sign-in driven through the owned browser landed on
    `labs.google/fx/api/auth/signin?error=OAuthCallback` and then timed out at 600 s.
    `/fx/api/auth/session` is a NextAuth route that can rotate session cookies, and the
    poll was hitting it every 3 s for the whole login — including while Google held the
    page for the callback. The spike that signed in successfully twice never made this
    request at all: it read the cookie jar locally over CDP. This pins that property.
    """

    @pytest.mark.asyncio
    async def test_no_session_request_while_on_google(self) -> None:
        from gflow_cli.auth.internal_chromium import poll_session_until_authenticated

        page = MagicMock(name="page")
        # Mid-handshake on Google's host, not Flow's.
        page.url = "https://accounts.google.com/v3/signin/challenge/pwd?flow=1"
        page.is_closed = MagicMock(return_value=False)
        page.request.get = AsyncMock()

        ctx = MagicMock(name="ctx")
        ctx.cookies = AsyncMock(return_value=[])

        with patch("gflow_cli.auth.internal_chromium.asyncio.sleep", AsyncMock()):
            # timeout_seconds=0 would skip the loop entirely; give it a real budget and
            # let the patched sleep spin it, then assert on what it did NOT do.
            with pytest.raises(AuthLoginTimeoutError):
                await poll_session_until_authenticated(ctx, page, 1, "chrome")

        page.request.get.assert_not_awaited()
        ctx.cookies.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_session_request_resumes_once_back_on_flow(self) -> None:
        from gflow_cli.auth.internal_chromium import poll_session_until_authenticated

        resp = MagicMock(name="resp")
        resp.status = 200
        resp.text = AsyncMock(
            return_value='{"user":{"email":"test@example.com"},"expires":"2099-01-01"}'
        )

        page = MagicMock(name="page")
        page.url = "https://labs.google/fx/tools/flow"
        page.is_closed = MagicMock(return_value=False)
        page.request.get = AsyncMock(return_value=resp)

        ctx = MagicMock(name="ctx")
        ctx.cookies = AsyncMock(return_value=[{"name": "SAPISID", "value": "x"}])

        with patch("gflow_cli.auth.internal_chromium.asyncio.sleep", AsyncMock()):
            session = await poll_session_until_authenticated(ctx, page, 5, "chrome")

        assert session is not None
        assert session.user_email == "test@example.com"
        page.request.get.assert_awaited()

    @pytest.mark.parametrize(
        ("url", "safe"),
        [
            ("https://labs.google/fx/tools/flow", True),
            ("https://flow.google.com/project/abc", True),
            # NextAuth runs the callback on the APP's origin, so a host check alone
            # sails straight through the one phase this guard exists to protect.
            ("https://labs.google/fx/api/auth/callback/google?state=S&code=C", False),
            ("https://labs.google/fx/api/auth/signin?error=OAuthCallback", False),
            ("https://accounts.google.com/v3/signin/identifier", False),
            # `urlparse(...).hostname` raises ValueError here; an earlier version let
            # that escape into the loop's catch-all, which reported "browser closed"
            # for a browser that was open.
            ("https://[bad", False),
            ("about:blank", False),
        ],
    )
    def test_session_probe_is_gated_on_route_not_just_host(self, url: str, safe: bool) -> None:
        """The probe gate must exclude NextAuth's own auth routes, not only Google's host."""
        from gflow_cli.auth.internal_chromium import _is_safe_to_probe_session

        page = MagicMock(name="page")
        page.url = url
        assert _is_safe_to_probe_session(page) is safe

    def test_session_probe_rejects_a_bare_mock_url(self) -> None:
        """A bare MagicMock attribute is truthy — it must not read as a Flow host."""
        from gflow_cli.auth.internal_chromium import _is_safe_to_probe_session

        assert _is_safe_to_probe_session(MagicMock(name="page")) is False

    @pytest.mark.asyncio
    async def test_close_during_2fa_is_noticed_immediately(self) -> None:
        """Closing the window mid-2FA must end the poll, not run to the deadline.

        The host guard `continue`s without touching Playwright, so on Google's host
        nothing ever raises and the reactive `except PlaywrightError -> is_closed()`
        detection never fires. Measured before the liveness check: a full run to the
        deadline with the session endpoint touched 0 times — a user who abandoned a
        2FA challenge after 30 s would wait the whole 600 s for exit 12.
        """
        from gflow_cli.auth.internal_chromium import poll_session_until_authenticated

        page = MagicMock(name="page")
        # Abandoned mid-challenge: still on Google's host, window gone.
        page.url = "https://accounts.google.com/v3/signin/challenge/totp?x=1"
        page.is_closed = MagicMock(return_value=True)
        page.request.get = AsyncMock()

        ctx = MagicMock(name="ctx")
        ctx.cookies = AsyncMock(return_value=[])

        # A SMALL deadline on purpose. The passing path returns instantly, so the
        # value only matters when this regresses — and then it decides whether CI
        # fails in seconds or hangs for the full production timeout. Verified by
        # neutering the check: the run spins to the deadline, so 600 here would be
        # a ten-minute hang instead of a red test.
        with patch("gflow_cli.auth.internal_chromium.asyncio.sleep", AsyncMock()):
            assert (
                await poll_session_until_authenticated(ctx, page, 5, "chrome", raise_on_close=False)
                is None
            )

        # Never reached the session endpoint, and never waited out the deadline.
        page.request.get.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_migrated_host_still_polls(self) -> None:
        """A migrated account lands on flow.google.com and must still be detected.

        The labs app `location.replace`s a migrated account onto flow.google.com right
        after the callback returns. Gating the poll on labs alone would go False there
        and never come back, reproducing the 600 s timeout this guard exists to fix —
        on every account the maintainer actually owns.
        """
        from gflow_cli.auth.internal_chromium import poll_session_until_authenticated

        resp = MagicMock(name="resp")
        resp.status = 200
        resp.text = AsyncMock(
            return_value='{"user":{"email":"test@example.com"},"expires":"2099-01-01"}'
        )

        page = MagicMock(name="page")
        page.url = "https://flow.google.com/project/abc123"
        page.is_closed = MagicMock(return_value=False)
        page.request.get = AsyncMock(return_value=resp)

        ctx = MagicMock(name="ctx")
        ctx.cookies = AsyncMock(return_value=[{"name": "SAPISID", "value": "x"}])

        with patch("gflow_cli.auth.internal_chromium.asyncio.sleep", AsyncMock()):
            session = await poll_session_until_authenticated(ctx, page, 5, "chrome")

        assert session is not None
        assert session.user_email == "test@example.com"
        page.request.get.assert_awaited()


class TestMigratedHostStopSignal:
    """#849 — the labs oracle never answers for an account served flow.google.com,
    so without a second stop signal the login window is held open to the deadline
    while the banner promises gflow will close it.

    The signal is deliberately NOT an authentication decision: it ends a wait, and
    `verify_flow_profile` still asks a server about what landed on disk. Which is
    exactly why it is gated on `raise_on_close=False` — the flag that already means
    "this caller owns that fallback oracle".
    """

    @staticmethod
    def _page(url: str = "https://flow.google.com/project/abc123", status: int = 200) -> MagicMock:
        page = MagicMock(name="page")
        page.url = url
        page.is_closed = MagicMock(return_value=False)
        # `200 {}` with a Google session: the migrated account's forever-answer. Since
        # 2026-10-22 labs answers `410 {"error"}` to everyone instead (#1023).
        resp = MagicMock(name="resp")
        resp.status = status
        resp.text = AsyncMock(return_value="{}" if status == 200 else '{"error":"gone"}')
        page.request.get = AsyncMock(return_value=resp)
        return page

    #: Both halves of a migrated session, as Chrome reports them.
    MIGRATED_JAR = [
        {"name": "SAPISID", "value": "x", "domain": ".google.com"},
        {"name": "__Secure-OSID", "value": "y", "domain": ".flow.google.com"},
    ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", [200, 410])
    async def test_stops_waiting_when_the_migrated_pair_is_present(self, status: int) -> None:
        from gflow_cli.auth.internal_chromium import poll_session_until_authenticated
        from gflow_cli.auth.verification import FlowSessionOutcome

        page = self._page(status=status)
        ctx = MagicMock(name="ctx")
        ctx.cookies = AsyncMock(return_value=self.MIGRATED_JAR)

        with patch("gflow_cli.auth.internal_chromium.asyncio.sleep", AsyncMock()):
            session = await poll_session_until_authenticated(
                ctx, page, 600, "chrome", raise_on_close=False
            )

        # Returned, not timed out — and honest about what it saw: the labs oracle
        # still says GOOGLE_SESSION_ONLY. Nothing here claims authentication.
        assert session is not None
        assert session.outcome is FlowSessionOutcome.GOOGLE_SESSION_ONLY

    @pytest.mark.asyncio
    async def test_google_sso_cookie_alone_is_not_the_signal(self) -> None:
        """Signed in to Google is not signed in to Flow — it is the state the poll
        exists to wait through, and the one every non-migrated login passes through."""
        from gflow_cli.auth.internal_chromium import poll_session_until_authenticated

        page = self._page()
        ctx = MagicMock(name="ctx")
        ctx.cookies = AsyncMock(return_value=[{"name": "SAPISID", "domain": ".google.com"}])

        with (
            patch("gflow_cli.auth.internal_chromium.asyncio.sleep", AsyncMock()),
            pytest.raises(AuthLoginTimeoutError),
        ):
            await poll_session_until_authenticated(ctx, page, 1, "chrome", raise_on_close=False)

    @pytest.mark.asyncio
    async def test_a_caller_without_a_fallback_oracle_keeps_waiting(self) -> None:
        """A caller that never runs `verify_flow_profile` must not stop on a signal
        that proves nothing: it would hold an unverified profile and call the login
        a success."""
        from gflow_cli.auth.internal_chromium import poll_session_until_authenticated

        page = self._page()
        ctx = MagicMock(name="ctx")
        ctx.cookies = AsyncMock(return_value=self.MIGRATED_JAR)

        with (
            patch("gflow_cli.auth.internal_chromium.asyncio.sleep", AsyncMock()),
            pytest.raises(AuthLoginTimeoutError),
        ):
            await poll_session_until_authenticated(ctx, page, 1, "internal")

    @pytest.mark.asyncio
    async def test_a_signed_out_window_is_never_closed_out_from_under_the_user(self) -> None:
        """The cookie pair can be stale — a previous session's — while the user is
        typing their password on accounts.google.com. `_is_safe_to_probe_session`
        short-circuits the loop there, so the signal is never even reached."""
        from gflow_cli.auth.internal_chromium import poll_session_until_authenticated

        page = self._page(url="https://accounts.google.com/v3/signin/identifier")
        ctx = MagicMock(name="ctx")
        ctx.cookies = AsyncMock(return_value=self.MIGRATED_JAR)

        with (
            patch("gflow_cli.auth.internal_chromium.asyncio.sleep", AsyncMock()),
            pytest.raises(AuthLoginTimeoutError),
        ):
            await poll_session_until_authenticated(ctx, page, 1, "chrome", raise_on_close=False)

        ctx.cookies.assert_not_awaited()


class TestPendingIdentityRecheck:
    """#902 — valid cookies, but Flow routes the account to `/about` because Google
    wants it to "Confirm it's you". The session probe says yes in 0.4 s, so the login
    used to close Chrome before the hop and report `[OK]` on an account that stayed
    broken. The login must watch where the page LANDS, not only what the cookies say.
    Evidence: docs/superpowers/spikes/2026-09-23-about-cta-leads-to-google-reauth.md.
    """

    ABOUT = "https://flow.google.com/about"
    APP = "https://flow.google.com/"

    @staticmethod
    def _page(urls: list[str], *, closed_after: int | None = None) -> MagicMock:
        """A page whose URL advances one step per session probe.

        ``closed_after`` = number of probes after which the window reports closed.
        """
        page = MagicMock(name="page")
        page.url = urls[0]
        probes = {"n": 0}
        resp = MagicMock(name="resp")
        resp.status = 200
        resp.text = AsyncMock(
            return_value='{"user":{"email":"test@example.com"},"expires":"2099-01-01"}'
        )

        async def _get(*_a: object, **_k: object) -> MagicMock:
            probes["n"] += 1
            page.url = urls[min(probes["n"], len(urls) - 1)]
            return resp

        page.request.get = AsyncMock(side_effect=_get)
        page.is_closed = MagicMock(
            side_effect=lambda: closed_after is not None and probes["n"] >= closed_after
        )
        return page

    @staticmethod
    def _ctx() -> MagicMock:
        ctx = MagicMock(name="ctx")
        ctx.cookies = AsyncMock(return_value=[{"name": "SAPISID", "value": "x"}])
        return ctx

    @pytest.mark.asyncio
    async def test_close_on_about_is_not_a_success(self) -> None:
        """The 2026-09-23 denon82 run: valid session, page on `/about`, window closed.
        Returning None would hand the decision to `verify_flow_profile`, which reads
        the same healthy cookies and prints `[OK]` — the bug, one layer down."""
        from gflow_cli.auth.internal_chromium import poll_session_until_authenticated
        from gflow_cli.errors import IdentityRecheckPendingError

        page = self._page([self.ABOUT], closed_after=1)
        with (
            patch("gflow_cli.auth.internal_chromium.asyncio.sleep", AsyncMock()),
            pytest.raises(IdentityRecheckPendingError) as excinfo,
        ):
            await poll_session_until_authenticated(
                self._ctx(), page, 600, "chrome", raise_on_close=False
            )

        assert "Confirm it's you" in (excinfo.value.remediation_hint or "")
        # Exit 12 via the isinstance walk — no new exit code.
        assert isinstance(excinfo.value, AuthLoginTimeoutError)

    @pytest.mark.asyncio
    async def test_timeout_on_about_names_the_recheck(self) -> None:
        from gflow_cli.auth.internal_chromium import poll_session_until_authenticated
        from gflow_cli.errors import IdentityRecheckPendingError

        page = self._page([self.ABOUT])
        with (
            patch("gflow_cli.auth.internal_chromium.asyncio.sleep", AsyncMock()),
            pytest.raises(IdentityRecheckPendingError),
        ):
            await poll_session_until_authenticated(
                self._ctx(), page, 1, "chrome", raise_on_close=False
            )

    @pytest.mark.asyncio
    async def test_hop_after_the_probe_is_still_seen(self) -> None:
        """The race that produced #902: the probe answers while the page is still on
        the app URL, and Flow's client-side hop to `/about` lands afterwards."""
        from gflow_cli.auth.internal_chromium import poll_session_until_authenticated
        from gflow_cli.errors import IdentityRecheckPendingError

        page = self._page(["https://flow.google.com/fx/tools/flow"], closed_after=2)

        # The probe has answered with the page still on the app URL; the hop lands
        # during the first settle tick, as it does ~340 ms after navigation live.
        async def _sleep(_s: float) -> None:
            page.url = self.ABOUT

        with (
            patch("gflow_cli.auth.internal_chromium.asyncio.sleep", _sleep),
            pytest.raises(IdentityRecheckPendingError),
        ):
            await poll_session_until_authenticated(
                self._ctx(), page, 600, "chrome", raise_on_close=False
            )

    @pytest.mark.asyncio
    async def test_completing_the_recheck_ends_in_success(self) -> None:
        """Measured: finishing "Confirm it's you" by hand cleared `/about` (0/2 after,
        6/6 before). Once the page reaches the app, the login succeeds as before."""
        from gflow_cli.auth.internal_chromium import poll_session_until_authenticated

        # probe 1 on /about -> user goes to Google -> back on the app.
        page = self._page(
            [
                self.ABOUT,
                self.ABOUT,
                "https://accounts.google.com/v3/signin/challenge/pwd",
                self.APP,
            ]
        )

        # Once on Google's host the probe is (rightly) skipped, so advance the URL
        # from the sleep instead, to model the user finishing the password step.
        async def _sleep(_s: float) -> None:
            if page.url.startswith("https://accounts.google.com"):
                page.url = self.APP

        with patch("gflow_cli.auth.internal_chromium.asyncio.sleep", _sleep):
            session = await poll_session_until_authenticated(
                self._ctx(), page, 600, "chrome", raise_on_close=False
            )

        assert session is not None
        assert session.user_email == "test@example.com"

    @pytest.mark.asyncio
    async def test_labs_landing_is_not_watched(self) -> None:
        """`/about` was measured on flow.google.com only (`flow_landing_kind` scopes
        "public" to it), so a labs-served login keeps today's instant close."""
        from gflow_cli.auth.internal_chromium import poll_session_until_authenticated

        page = self._page(["https://labs.google/fx/tools/flow"])
        sleep = AsyncMock()
        with patch("gflow_cli.auth.internal_chromium.asyncio.sleep", sleep):
            session = await poll_session_until_authenticated(self._ctx(), page, 600, "chrome")

        assert session is not None
        sleep.assert_not_awaited()
