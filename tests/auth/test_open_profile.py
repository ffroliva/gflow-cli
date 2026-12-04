"""Tests for `gflow_cli.auth.open_profile` (#1788)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from structlog.testing import capture_logs

from gflow_cli.auth.internal_chromium import GEMINI_URL
from gflow_cli.auth.open_profile import (
    _resolve_open_channel,
    _validate_open_url,
    _wait_until_context_closed,
    open_profile_browser,
)
from gflow_cli.errors import (
    AuthMissingError,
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
) -> tuple[MagicMock, MagicMock, MagicMock, MagicMock]:
    """Build (async_playwright_factory, pw, ctx, page) doubles."""
    close_handlers: list[Callable[..., Any]] = []

    page = MagicMock(name="page")
    page.is_closed = MagicMock(return_value=False)

    ctx = MagicMock(name="ctx")
    ctx.pages = [page]
    ctx.new_page = AsyncMock(return_value=page)

    def _on(event: str, handler: Callable[..., Any]) -> None:
        if event == "close":
            close_handlers.append(handler)

    ctx.on = MagicMock(side_effect=_on)

    async def _goto(*_args: Any, **_kwargs: Any) -> None:
        if order is not None:
            order.append("goto")
        if auto_close_after_goto:
            for handler in list(close_handlers):
                handler()

    page.goto = AsyncMock(side_effect=_goto)

    async def _close() -> None:
        if order is not None:
            order.append("close_context")

    ctx.close = AsyncMock(side_effect=_close)

    pw = MagicMock(name="pw")
    pw.chromium.launch_persistent_context = AsyncMock(
        return_value=ctx,
        side_effect=launch_error,
    )

    async def _aenter() -> MagicMock:
        if order is not None:
            order.append("start_driver")
        return pw

    async def _aexit(*_args: object) -> bool:
        if order is not None:
            order.append("stop_driver")
        return False

    cm = MagicMock(name="cm")
    cm.__aenter__ = AsyncMock(side_effect=_aenter)
    cm.__aexit__ = AsyncMock(side_effect=_aexit)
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
            "not-a-url",
            "",
        ],
    )
    def test_rejects_non_https_or_empty_host(self, bad_url: str) -> None:
        with pytest.raises(ConfigurationError, match="https://"):
            _validate_open_url(bad_url)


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

    def test_auto_mode_without_chrome_marker_returns_none(self, tmp_path: Path) -> None:
        _, pdir = _make_profile(tmp_path, strategy=None)
        assert _resolve_open_channel(pdir, "auto") is None


class TestWaitUntilContextClosed:
    @pytest.mark.asyncio
    async def test_returns_when_pages_become_empty(self) -> None:
        ctx = MagicMock(name="ctx")
        ctx.pages = []
        ctx.on = MagicMock()
        await _wait_until_context_closed(ctx)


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
            with pytest.raises(AuthMissingError, match="does not exist"):
                await open_profile_browser(missing)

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

        monkeypatch.setattr(ProfileLease, "acquire", tracked_acquire)
        monkeypatch.setattr(ProfileLease, "release", tracked_release)
        monkeypatch.setenv("GFLOW_CLI_HOME", str(home))

        with (
            patch("gflow_cli.auth.open_profile.get_settings") as mock_settings,
            patch(
                "gflow_cli.auth.open_profile.is_playwright_chrome_channel_available",
                return_value=True,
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

        assert returned == pdir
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
        assert order == [
            "acquire_lease",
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
        guard_calls: list[tuple[Path, str | None]] = []

        with (
            patch("gflow_cli.auth.open_profile.get_settings", **NO_PROXY) as mock_settings,
            patch(
                "gflow_cli.auth.open_profile.ensure_profile_engine_compatible",
                side_effect=lambda p, c: guard_calls.append((p, c)),
            ),
            patch("gflow_cli.auth.strategies.async_playwright", ap),
        ):
            mock_settings.return_value.home = home
            mock_settings.return_value.lease_wait_seconds = 0.0
            await open_profile_browser(pdir, browser="auto")

        assert guard_calls == [(pdir, None)]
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
        ap, _pw, _ctx, _page = _build_fake_playwright(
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
