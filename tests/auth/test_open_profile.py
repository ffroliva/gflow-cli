"""Tests for `gflow_cli.auth.open_profile` (#1788)."""

from __future__ import annotations

import asyncio
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from rich.console import Console
from structlog.testing import capture_logs

from gflow_cli.auth.internal_chromium import GEMINI_URL
from gflow_cli.auth.open_profile import (
    OpenProfileResult,
    _resolve_open_channel,
    _validate_open_url,
    _wait_until_context_closed,
    open_profile_browser,
)
from gflow_cli.config import BrowserEngine
from gflow_cli.errors import (
    AuthMissingError,
    BrowserSandboxUnavailableError,
    ConfigurationError,
    ProfileLockedError,
    SecurityError,
)
from gflow_cli.profile_lease import ProfileLease
from tests.fixtures.settings_mock import NO_PROXY

if TYPE_CHECKING:
    from collections.abc import Callable


def _build_fake_playwright(
    *,
    order: list[str] | None = None,
    auto_close_after_goto: bool = True,
    launch_error: Exception | None = None,
    goto_error: Exception | None = None,
    close_error: Exception | None = None,
    stop_delay_s: float = 0.0,
) -> tuple[MagicMock, MagicMock, MagicMock, MagicMock]:
    """Build (async_playwright_factory, pw, ctx, page) doubles."""
    close_handlers: list[Callable[..., Any]] = []

    page = MagicMock(name="page")
    page.is_closed = MagicMock(return_value=False)

    ctx = MagicMock(name="ctx")
    ctx.pages = [page]
    ctx.new_page = AsyncMock(return_value=page)
    if close_error is not None:
        ctx.browser = None

    def _on(event: str, handler: Callable[..., Any]) -> None:
        if event == "close":
            close_handlers.append(handler)

    def _fire_close() -> None:
        for handler in list(close_handlers):
            handler()

    ctx.on = MagicMock(side_effect=_on)
    ctx.fire_close = _fire_close

    async def _goto(*_args: Any, **_kwargs: Any) -> None:
        if order is not None:
            order.append("goto")
        if goto_error is not None:
            raise goto_error
        if auto_close_after_goto:
            _fire_close()

    page.goto = AsyncMock(side_effect=_goto)

    async def _close() -> None:
        if order is not None:
            order.append("close_context")
        if close_error is not None:
            raise close_error

    ctx.close = AsyncMock(side_effect=_close)

    pw = MagicMock(name="pw")
    pw.chromium.launch_persistent_context = AsyncMock(
        return_value=ctx,
        side_effect=launch_error,
    )

    async def _start() -> MagicMock:
        if order is not None:
            order.append("start_driver")
        return pw

    async def _stop() -> None:
        if stop_delay_s:
            await asyncio.sleep(stop_delay_s)
        if order is not None:
            order.append("stop_driver")

    pw.stop = AsyncMock(side_effect=_stop)

    cm = MagicMock(name="cm")
    cm.start = AsyncMock(side_effect=_start)
    return MagicMock(name="async_playwright", return_value=cm), pw, ctx, page


def _make_profile(tmp_path: Path, *, strategy: str | None = "chrome") -> tuple[Path, Path]:
    home = tmp_path / "gflow_home"
    home.mkdir(parents=True, exist_ok=True)
    pdir = home / "profile_default"
    pdir.mkdir(parents=True, exist_ok=True)
    if strategy is not None:
        (pdir / ".gflow_browser_strategy").write_text(strategy, encoding="utf-8")
    return home, pdir


class TestValidateOpenUrl:
    def test_accepts_https_and_strips_whitespace(self) -> None:
        assert (
            _validate_open_url("  https://flow.google.com/project/abc  ")
            == "https://flow.google.com/project/abc"
        )

    @pytest.mark.parametrize(
        "bad_url",
        [
            "http://flow.google.com/",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "https://",
            "https://[::1",
            "https://flow.google.com:99999/",
            "not-a-url",
            "",
        ],
    )
    def test_rejects_non_https_or_empty_host(self, bad_url: str) -> None:
        with pytest.raises(ConfigurationError, match="https://"):
            _validate_open_url(bad_url)

    def test_error_detail_does_not_echo_url_credentials(self) -> None:
        with pytest.raises(ConfigurationError) as caught:
            _validate_open_url("http://user:s3cret@flow.google.com/?token=tok123")
        assert "s3cret" not in caught.value.detail
        assert "tok123" not in caught.value.detail


class TestResolveOpenChannel:
    def test_internal_mode_always_returns_none(self, tmp_path: Path) -> None:
        _, pdir = _make_profile(tmp_path, strategy="chrome")
        assert _resolve_open_channel(pdir, "internal") is None

    def test_chrome_mode_returns_chrome_when_available(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, pdir = _make_profile(tmp_path, strategy=None)
        monkeypatch.setattr(
            "gflow_cli.auth.open_profile.is_playwright_chrome_channel_available",
            lambda: True,
        )
        assert _resolve_open_channel(pdir, "chrome") == "chrome"

    def test_chrome_mode_errors_when_unavailable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, pdir = _make_profile(tmp_path, strategy=None)
        monkeypatch.setattr(
            "gflow_cli.auth.open_profile.is_playwright_chrome_channel_available",
            lambda: False,
        )
        with pytest.raises(ConfigurationError, match="Google Chrome"):
            _resolve_open_channel(pdir, "chrome")

    def test_configured_binary_allows_chrome_mode_without_google_chrome(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, pdir = _make_profile(tmp_path, strategy=None)
        binary = tmp_path / "helium-browser"
        binary.write_text("browser", encoding="utf-8")
        binary.chmod(0o755)
        monkeypatch.setenv("CHROME_BINARY", str(binary))
        monkeypatch.setattr(
            "gflow_cli.auth.open_profile.is_playwright_chrome_channel_available",
            lambda: False,
        )

        assert _resolve_open_channel(pdir, "chrome") == "chrome"

    def test_auto_mode_with_chrome_marker_refuses_silent_downgrade(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, pdir = _make_profile(tmp_path, strategy="chrome")
        monkeypatch.setattr(
            "gflow_cli.auth.open_profile.is_playwright_chrome_channel_available",
            lambda: False,
        )
        with pytest.raises(ConfigurationError, match="uses the chrome strategy") as caught:
            _resolve_open_channel(pdir, "auto")
        assert "bundled-Chromium downgrade" in (caught.value.remediation_hint or "")
        assert "--browser internal" not in (caught.value.remediation_hint or "")

    def test_auto_mode_without_chrome_marker_returns_none(self, tmp_path: Path) -> None:
        _, pdir = _make_profile(tmp_path, strategy=None)
        assert _resolve_open_channel(pdir, "auto") is None


class TestWaitUntilContextClosed:
    @pytest.mark.asyncio
    async def test_returns_when_pages_become_empty(self) -> None:
        ctx = MagicMock(name="ctx")
        ctx.pages = []
        await _wait_until_context_closed(ctx, asyncio.Event())


class TestOpenProfileBrowser:
    @pytest.mark.asyncio
    async def test_rejects_outside_home_boundary(self, tmp_path: Path) -> None:
        home = tmp_path / "gflow_home"
        home.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        with patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings:
            mock_settings.return_value.home = home
            with pytest.raises(SecurityError, match="outside of GFLOW_CLI_HOME"):
                await open_profile_browser(outside)

    @pytest.mark.asyncio
    async def test_rejects_missing_profile(self, tmp_path: Path) -> None:
        home = tmp_path / "gflow_home"
        home.mkdir()
        missing = home / "profile_missing"
        with patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings:
            mock_settings.return_value.home = home
            with pytest.raises(AuthMissingError, match="does not exist") as caught:
                await open_profile_browser(missing)
        assert "gflow auth login --profile missing" in (caught.value.remediation_hint or "")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("empty_url", ["", "   "])
    async def test_rejects_empty_or_whitespace_url(self, tmp_path: Path, empty_url: str) -> None:
        home, pdir = _make_profile(tmp_path, strategy=None)
        with patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings:
            mock_settings.return_value.home = home
            with pytest.raises(ConfigurationError, match="https://"):
                await open_profile_browser(pdir, url=empty_url)

    @pytest.mark.asyncio
    async def test_opens_chrome_profile_waits_for_close_and_releases_lease_in_order(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, pdir = _make_profile(tmp_path, strategy="chrome")
        order: list[str] = []
        ap, pw, ctx, page = _build_fake_playwright(order=order, auto_close_after_goto=True)

        orig_acquire = ProfileLease.acquire
        orig_release = ProfileLease.release

        def tracked_acquire(self: ProfileLease) -> ProfileLease:
            order.append("acquire_lease")
            return orig_acquire(self)

        def tracked_release(self: ProfileLease) -> None:
            order.append("release_lease")
            orig_release(self)

        def tracked_guard(
            profile: Path,
            channel: str | None,
            *,
            engine: BrowserEngine | None = None,
            **kwargs: object,
        ) -> None:
            order.append("engine_guard")
            assert profile == pdir
            assert channel == "chrome"
            assert engine is BrowserEngine.PLAYWRIGHT
            assert kwargs == {"executable_path": None}

        monkeypatch.setattr(ProfileLease, "acquire", tracked_acquire)
        monkeypatch.setattr(ProfileLease, "release", tracked_release)
        monkeypatch.setattr(
            "gflow_cli.auth.open_profile.ensure_profile_hardened",
            lambda path: order.append(f"harden:{path.name}") or True,
        )
        monkeypatch.setenv("GFLOW_CLI_HOME", str(home))

        with (
            patch("gflow_cli.auth.open_profile.get_settings") as mock_settings,
            patch(
                "gflow_cli.auth.open_profile.is_playwright_chrome_channel_available",
                return_value=True,
            ),
            patch(
                "gflow_cli.auth.open_profile.ensure_profile_engine_compatible",
                side_effect=tracked_guard,
            ),
            patch("gflow_cli.auth.strategies.async_playwright", ap),
            capture_logs() as logs,
        ):
            mock_settings.return_value.home = home
            mock_settings.return_value.browser_proxy = "http://127.0.0.1:7897"
            mock_settings.return_value.lease_wait_seconds = 0.0
            returned = await open_profile_browser(
                pdir, browser="auto", url="https://flow.google.com/project/p1"
            )

        assert returned == OpenProfileResult(profile_dir=pdir, clean_teardown=True)
        kwargs = pw.chromium.launch_persistent_context.call_args.kwargs
        assert kwargs["user_data_dir"] == str(pdir)
        assert kwargs["channel"] == "chrome"
        assert kwargs["headless"] is False
        assert kwargs["proxy"] == {"server": "http://127.0.0.1:7897"}
        assert "--password-store=basic" in kwargs["args"]
        assert "--window-position=0,0" in kwargs["args"]
        page.goto.assert_awaited_once_with(
            "https://flow.google.com/project/p1",
            wait_until="domcontentloaded",
            timeout=60_000,
        )
        ctx.close.assert_awaited()
        pw.stop.assert_awaited_once()
        assert order == [
            "acquire_lease",
            "engine_guard",
            "harden:profile_default",  # cookies must not inherit a readable DACL (#472)
            "start_driver",
            "goto",
            "close_context",
            "stop_driver",
            "release_lease",
        ]
        events = [entry["event"] for entry in logs]
        assert "auth_open_started" in events
        assert "auth_open_closed" in events

    @pytest.mark.asyncio
    async def test_default_url_is_gemini_url_and_internal_runs_engine_guard(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, pdir = _make_profile(tmp_path, strategy=None)
        ap, pw, _ctx, page = _build_fake_playwright(auto_close_after_goto=True)
        monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
        guard_calls: list[tuple[Path, str | None, BrowserEngine | None]] = []

        def record_guard(
            p: Path,
            c: str | None,
            *,
            engine: BrowserEngine | None = None,
            **_kwargs: object,
        ) -> None:
            guard_calls.append((p, c, engine))

        with (
            patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings,
            patch(
                "gflow_cli.auth.open_profile.ensure_profile_engine_compatible",
                side_effect=record_guard,
            ),
            patch("gflow_cli.auth.strategies.async_playwright", ap),
        ):
            mock_settings.return_value.home = home
            mock_settings.return_value.lease_wait_seconds = 0.0
            await open_profile_browser(pdir, browser="auto")

        assert guard_calls == [(pdir, None, BrowserEngine.PLAYWRIGHT)]
        assert pw.chromium.launch_persistent_context.call_args.kwargs["channel"] is None
        page.goto.assert_awaited_once_with(
            GEMINI_URL,
            wait_until="domcontentloaded",
            timeout=60_000,
        )

    @pytest.mark.asyncio
    async def test_cancellation_tears_down_context_and_releases_lease(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, pdir = _make_profile(tmp_path, strategy=None)
        order: list[str] = []
        ap, _pw, ctx, _page = _build_fake_playwright(order=order, auto_close_after_goto=False)
        monkeypatch.setenv("GFLOW_CLI_HOME", str(home))

        with (
            patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.open_profile.ensure_profile_engine_compatible"),
            patch("gflow_cli.auth.strategies.async_playwright", ap),
        ):
            mock_settings.return_value.home = home
            mock_settings.return_value.lease_wait_seconds = 0.0
            task = asyncio.create_task(open_profile_browser(pdir, browser="internal"))
            await asyncio.sleep(0.05)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        ctx.close.assert_awaited()
        assert "close_context" in order
        assert "stop_driver" in order
        # Lease was released: re-acquiring immediately succeeds.
        with ProfileLease(pdir):
            pass

    @pytest.mark.asyncio
    async def test_ctrl_c_during_teardown_after_a_failed_launch_is_an_interrupt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, pdir = _make_profile(tmp_path, strategy=None)
        ap, pw, _ctx, _page = _build_fake_playwright(
            launch_error=RuntimeError("launch failed"), stop_delay_s=0.2
        )
        monkeypatch.setenv("GFLOW_CLI_HOME", str(home))

        with (
            patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.open_profile.ensure_profile_engine_compatible"),
            patch("gflow_cli.auth.open_profile.ensure_profile_hardened"),
            patch("gflow_cli.auth.strategies.async_playwright", ap),
        ):
            mock_settings.return_value.home = home
            mock_settings.return_value.lease_wait_seconds = 0.0
            task = asyncio.create_task(open_profile_browser(pdir, browser="internal"))
            while not pw.stop.await_count:
                await asyncio.sleep(0.01)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    @pytest.mark.asyncio
    async def test_fails_fast_when_profile_lease_is_held(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, pdir = _make_profile(tmp_path, strategy=None)
        ap, pw, _ctx, _page = _build_fake_playwright()
        monkeypatch.setenv("GFLOW_CLI_HOME", str(home))

        with (
            patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.open_profile.ensure_profile_engine_compatible"),
            patch("gflow_cli.auth.strategies.async_playwright", ap),
        ):
            mock_settings.return_value.home = home
            mock_settings.return_value.lease_wait_seconds = 0.0
            with ProfileLease(pdir):
                # Force cross-process lock check via a second ProfileLease instance.
                with (
                    patch("gflow_cli.profile_lease._registry", {}),
                    pytest.raises(ProfileLockedError),
                ):
                    await open_profile_browser(pdir, browser="internal")

        pw.chromium.launch_persistent_context.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_maps_browser_in_use_launch_error_to_profile_locked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, pdir = _make_profile(tmp_path, strategy=None)
        ap, pw, _ctx, _page = _build_fake_playwright(
            launch_error=RuntimeError("ProcessSingleton: profile is in use")
        )
        monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
        mapped = ProfileLockedError(detail="profile locked by another Chrome")

        with (
            patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.open_profile.ensure_profile_engine_compatible"),
            patch("gflow_cli.auth.open_profile.profile_in_use_error", return_value=mapped),
            patch("gflow_cli.auth.strategies.async_playwright", ap),
            pytest.raises(ProfileLockedError, match="profile locked"),
        ):
            mock_settings.return_value.home = home
            mock_settings.return_value.lease_wait_seconds = 0.0
            await open_profile_browser(pdir, browser="internal")

        pw.stop.assert_awaited_once()
        with ProfileLease(pdir):
            pass

    @pytest.mark.asyncio
    async def test_maps_sandbox_launch_error_to_typed_configuration_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, pdir = _make_profile(tmp_path, strategy=None)
        ap, _pw, _ctx, _page = _build_fake_playwright(
            launch_error=RuntimeError("Chromium sandboxing failed! No usable sandbox!")
        )
        monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
        with (
            patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.open_profile.ensure_profile_engine_compatible"),
            patch("gflow_cli.auth.strategies.async_playwright", ap),
            pytest.raises(BrowserSandboxUnavailableError) as info,
        ):
            mock_settings.return_value.home = home
            mock_settings.return_value.lease_wait_seconds = 0.0
            await open_profile_browser(pdir, browser="internal")
        assert isinstance(info.value, ConfigurationError)
        assert "AppArmor profile" in info.value.remediation_hint

    @pytest.mark.asyncio
    async def test_driver_stop_timeout_is_bounded_and_releases_lease(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, pdir = _make_profile(tmp_path, strategy=None)
        ap, pw, ctx, _page = _build_fake_playwright(
            auto_close_after_goto=True,
            stop_delay_s=5.0,
        )
        monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
        monkeypatch.setattr("gflow_cli.auth.open_profile.DRIVER_STOP_TIMEOUT_S", 0.05)

        with (
            patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.open_profile.ensure_profile_engine_compatible"),
            patch("gflow_cli.auth.strategies.async_playwright", ap),
        ):
            mock_settings.return_value.home = home
            mock_settings.return_value.lease_wait_seconds = 0.0
            returned = await asyncio.wait_for(
                open_profile_browser(pdir, browser="internal"),
                timeout=1.0,
            )

        assert returned == OpenProfileResult(profile_dir=pdir, clean_teardown=False)
        ctx.close.assert_awaited_once()
        pw.stop.assert_awaited_once()
        with ProfileLease(pdir):
            pass

    @pytest.mark.asyncio
    async def test_context_close_failure_reports_unclean_teardown(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, pdir = _make_profile(tmp_path, strategy=None)
        ap, pw, ctx, _page = _build_fake_playwright(
            auto_close_after_goto=True,
            close_error=RuntimeError("wedged"),
        )
        monkeypatch.setenv("GFLOW_CLI_HOME", str(home))

        with (
            patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.open_profile.ensure_profile_engine_compatible"),
            patch("gflow_cli.auth.strategies.async_playwright", ap),
            capture_logs() as logs,
        ):
            mock_settings.return_value.home = home
            mock_settings.return_value.lease_wait_seconds = 0.0
            returned = await open_profile_browser(pdir, browser="internal")

        assert returned == OpenProfileResult(profile_dir=pdir, clean_teardown=False)
        ctx.close.assert_awaited_once()
        pw.stop.assert_awaited_once()
        assert any(e["event"] == "auth_open_teardown_incomplete" for e in logs)
        with ProfileLease(pdir):
            pass

    @pytest.mark.asyncio
    async def test_recoverable_goto_error_keeps_browser_open_until_closed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, pdir = _make_profile(tmp_path, strategy=None)
        ap, pw, ctx, _page = _build_fake_playwright(
            auto_close_after_goto=False,
            goto_error=TimeoutError("net::ERR_TIMED_OUT"),
        )
        monkeypatch.setenv("GFLOW_CLI_HOME", str(home))

        with (
            patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.open_profile.ensure_profile_engine_compatible"),
            patch("gflow_cli.auth.strategies.async_playwright", ap),
            capture_logs() as logs,
        ):
            mock_settings.return_value.home = home
            mock_settings.return_value.lease_wait_seconds = 0.0
            task = asyncio.create_task(open_profile_browser(pdir, browser="internal"))
            await asyncio.sleep(0.05)
            assert not task.done()
            ctx.close.assert_not_awaited()
            with (
                patch("gflow_cli.profile_lease._registry", {}),
                pytest.raises(ProfileLockedError),
                ProfileLease(pdir),
            ):
                pass

            ctx.fire_close()
            returned = await asyncio.wait_for(task, timeout=1.0)

        assert returned == OpenProfileResult(profile_dir=pdir, clean_teardown=True)
        ctx.close.assert_awaited_once()
        pw.stop.assert_awaited_once()
        assert any(e["event"] == "auth_open_initial_navigation_failed" for e in logs)
        with ProfileLease(pdir):
            pass

    @pytest.mark.asyncio
    async def test_chrome_switch_persists_strategy_only_after_launch_succeeds(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, pdir = _make_profile(tmp_path, strategy=None)
        ap_fail, _pw_f, _ctx_f, _page_f = _build_fake_playwright(
            launch_error=RuntimeError("launch failed")
        )
        monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
        monkeypatch.delenv("CHROME_BINARY", raising=False)

        with (
            patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings,
            patch(
                "gflow_cli.auth.open_profile.is_playwright_chrome_channel_available",
                return_value=True,
            ),
            patch("gflow_cli.auth.open_profile.ensure_profile_engine_compatible"),
            patch("gflow_cli.auth.strategies.async_playwright", ap_fail),
            pytest.raises(RuntimeError, match="launch failed"),
        ):
            mock_settings.return_value.home = home
            mock_settings.return_value.lease_wait_seconds = 0.0
            await open_profile_browser(pdir, browser="chrome")

        assert not (pdir / ".gflow_browser_strategy").exists()

        ap_ok, _pw_o, _ctx_o, _page_o = _build_fake_playwright(auto_close_after_goto=True)
        with (
            patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings,
            patch(
                "gflow_cli.auth.open_profile.is_playwright_chrome_channel_available",
                return_value=True,
            ),
            patch("gflow_cli.auth.open_profile.ensure_profile_engine_compatible"),
            patch("gflow_cli.auth.strategies.async_playwright", ap_ok),
        ):
            mock_settings.return_value.home = home
            mock_settings.return_value.lease_wait_seconds = 0.0
            await open_profile_browser(pdir, browser="chrome")

        assert _pw_o.chromium.launch_persistent_context.call_args.kwargs["channel"] == "chrome"
        assert (pdir / ".gflow_browser_strategy").read_text(encoding="utf-8") == "chrome"

        # Existing marker with trailing newline stays untouched.
        (pdir / ".gflow_browser_strategy").write_text("chrome\n", encoding="utf-8")
        ap_again, _pw_a, _ctx_a, _page_a = _build_fake_playwright(auto_close_after_goto=True)
        with (
            patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings,
            patch(
                "gflow_cli.auth.open_profile.is_playwright_chrome_channel_available",
                return_value=True,
            ),
            patch("gflow_cli.auth.open_profile.ensure_profile_engine_compatible"),
            patch("gflow_cli.auth.strategies.async_playwright", ap_again),
        ):
            mock_settings.return_value.home = home
            mock_settings.return_value.lease_wait_seconds = 0.0
            await open_profile_browser(pdir, browser="chrome")

        assert (pdir / ".gflow_browser_strategy").read_text(encoding="utf-8") == "chrome\n"

    @pytest.mark.asyncio
    async def test_logs_and_console_strip_sensitive_url_parts_while_goto_keeps_full_url(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, pdir = _make_profile(tmp_path, strategy=None)
        secret_url = (
            "https://user:s3cret@flow.google.com/project/abc"
            "?X-Goog-Signature=sig123&token=tok456#frag789"
        )
        ap, _pw, ctx, page = _build_fake_playwright(
            auto_close_after_goto=False,
            goto_error=RuntimeError(f"Page.goto failed at {secret_url}"),
        )
        monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
        buf = StringIO()
        test_console = Console(file=buf, force_terminal=False, no_color=True, width=300)

        with (
            patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings,
            patch("gflow_cli.auth.open_profile.ensure_profile_engine_compatible"),
            patch("gflow_cli.auth.open_profile._console", test_console),
            patch("gflow_cli.auth.strategies.async_playwright", ap),
            capture_logs() as logs,
        ):
            mock_settings.return_value.home = home
            mock_settings.return_value.lease_wait_seconds = 0.0
            task = asyncio.create_task(
                open_profile_browser(pdir, browser="internal", url=secret_url)
            )
            await asyncio.sleep(0.05)
            ctx.fire_close()
            await asyncio.wait_for(task, timeout=1.0)

        page.goto.assert_awaited_once_with(
            secret_url,
            wait_until="domcontentloaded",
            timeout=60_000,
        )
        started = next(e for e in logs if e["event"] == "auth_open_started")
        assert started["url"] == "https://flow.google.com/project/abc"
        failed = next(e for e in logs if e["event"] == "auth_open_initial_navigation_failed")
        assert failed["url"] == "https://flow.google.com/project/abc"
        assert failed["error"] == "RuntimeError"
        rendered = buf.getvalue()
        assert "https://flow.google.com/project/abc" in rendered
        for leaked in ("s3cret", "user:", "sig123", "tok456", "frag789"):
            assert leaked not in started["url"]
            assert leaked not in failed["url"]
            assert leaked not in failed["error"]
            assert leaked not in rendered

    @pytest.mark.asyncio
    async def test_resolves_channel_after_acquiring_profile_lease(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, pdir = _make_profile(tmp_path, strategy=None)
        ap, pw, _ctx, _page = _build_fake_playwright(auto_close_after_goto=True)
        orig_acquire = ProfileLease.acquire

        def acquire_and_upgrade_strategy(self: ProfileLease) -> ProfileLease:
            acquired = orig_acquire(self)
            (pdir / ".gflow_browser_strategy").write_text("chrome", encoding="utf-8")
            return acquired

        monkeypatch.setattr(ProfileLease, "acquire", acquire_and_upgrade_strategy)
        monkeypatch.setenv("GFLOW_CLI_HOME", str(home))

        with (
            patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings,
            patch(
                "gflow_cli.auth.open_profile.is_playwright_chrome_channel_available",
                return_value=True,
            ),
            patch("gflow_cli.auth.open_profile.ensure_profile_engine_compatible"),
            patch("gflow_cli.auth.strategies.async_playwright", ap),
        ):
            mock_settings.return_value.home = home
            mock_settings.return_value.lease_wait_seconds = 0.0
            await open_profile_browser(pdir, browser="auto")

        assert pw.chromium.launch_persistent_context.call_args.kwargs["channel"] == "chrome"
