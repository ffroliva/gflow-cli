"""Focused offline tests for loopback `--cdp-url` / `GFLOW_CLI_CDP_URL` attachment."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from click.testing import CliRunner

from gflow_cli import profile_store
from gflow_cli.api import client as client_mod
from gflow_cli.cli import main
from gflow_cli.config import GFLOW_CDP_URL_ENV, active_cdp_url, reset_settings
from gflow_cli.errors import ConfigurationError
from gflow_cli.profile_store import NoProfilesError


def test_active_cdp_url_accepts_loopback_and_ignores_blank() -> None:
    assert active_cdp_url({}) is None
    assert active_cdp_url({GFLOW_CDP_URL_ENV: "   "}) is None
    for valid in (
        "http://localhost:9222",
        "ws://127.0.0.1:19230/devtools/browser/abc",
        "http://[::1]:9222",
    ):
        assert active_cdp_url({GFLOW_CDP_URL_ENV: f"  {valid}  "}) == valid


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://192.168.1.10:9222",
        "ws://remote.example.com:9222",
        "ftp://localhost:9222",
        "http://user:secret@localhost:9222",
        "not-a-url",
    ],
)
def test_active_cdp_url_rejects_non_loopback_bad_scheme_or_credentials(bad_url: str) -> None:
    with pytest.raises(ConfigurationError):
        active_cdp_url({GFLOW_CDP_URL_ENV: bad_url})


def test_cdp_url_is_ignored_in_project_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        f"{GFLOW_CDP_URL_ENV}=http://localhost:9222\n",
        encoding="utf-8",
    )
    monkeypatch.delenv(GFLOW_CDP_URL_ENV, raising=False)
    reset_settings()

    assert active_cdp_url() is None


def test_resolve_profile_preserves_existing_default_and_falls_back_to_cdp_when_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "gflow_home"
    home.mkdir()
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.delenv("GFLOW_CLI_PROFILE", raising=False)
    monkeypatch.delenv(GFLOW_CDP_URL_ENV, raising=False)
    reset_settings()

    with pytest.raises(NoProfilesError):
        profile_store.resolve_profile(None)

    monkeypatch.setenv(GFLOW_CDP_URL_ENV, "http://localhost:19230")
    assert profile_store.resolve_profile(None) == "cdp"

    work_dir = home / "profile_work"
    work_dir.mkdir()
    profile_store.set_default_profile("work")
    assert profile_store.resolve_profile(None) == "work"


def test_cli_cdp_url_flag_restores_process_env_after_invocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path / "home"))
    monkeypatch.delenv(GFLOW_CDP_URL_ENV, raising=False)
    reset_settings()

    runner = CliRunner()
    help_res = runner.invoke(main, ["--help"])
    assert help_res.exit_code == 0
    assert "--cdp-url" in help_res.output

    res = runner.invoke(main, ["--cdp-url", "http://localhost:19230", "--version"])
    assert res.exit_code == 0
    assert GFLOW_CDP_URL_ENV not in os.environ

    monkeypatch.setenv(GFLOW_CDP_URL_ENV, "http://localhost:9222")
    res2 = runner.invoke(main, ["--cdp-url", "http://localhost:19230", "--version"])
    assert res2.exit_code == 0
    assert os.environ.get(GFLOW_CDP_URL_ENV) == "http://localhost:9222"


@pytest.mark.asyncio
async def test_flow_api_client_cdp_mode_opens_isolated_tabs_and_preserves_shared_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    pdir = home / "profile_cdp"
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.setenv(GFLOW_CDP_URL_ENV, "http://localhost:19230")
    reset_settings()

    sibling_tab = MagicMock(name="sibling_tab")
    sibling_tab.close = AsyncMock()

    owned_tab = MagicMock(name="owned_tab")
    owned_tab.is_closed.return_value = False
    owned_tab.close = AsyncMock()
    owned_tab.add_init_script = AsyncMock()
    owned_tab.on = MagicMock()
    owned_tab.remove_listener = MagicMock()

    shared_ctx = MagicMock(name="shared_context")
    shared_ctx.pages = [sibling_tab]
    shared_ctx.new_page = AsyncMock(return_value=owned_tab)
    shared_ctx.close = AsyncMock()
    shared_ctx.add_init_script = AsyncMock()

    fake_browser = MagicMock(name="cdp_browser")
    fake_browser.contexts = [shared_ctx]
    fake_browser.close = AsyncMock()

    fake_pw = MagicMock(name="playwright")
    fake_pw.chromium.connect_over_cdp = AsyncMock(return_value=fake_browser)
    fake_pw.chromium.launch_persistent_context = AsyncMock()
    fake_pw.stop = AsyncMock()

    fake_pw_cm = MagicMock()
    fake_pw_cm.start = AsyncMock(return_value=fake_pw)
    monkeypatch.setattr(client_mod, "async_playwright", lambda: fake_pw_cm)

    fake_transport = MagicMock()
    fake_transport.teardown = AsyncMock()

    lease_called = False

    def _forbid_lease(*_a: Any, **_kw: Any) -> Any:
        nonlocal lease_called
        lease_called = True
        raise AssertionError("ProfileLease must not be acquired in CDP attach mode")

    monkeypatch.setattr(client_mod, "ProfileLease", _forbid_lease)
    monkeypatch.setattr(
        client_mod.FlowApiClient,
        "_bootstrap_and_resolve_locale",
        AsyncMock(return_value=None),
    )

    async with client_mod.FlowApiClient(pdir, transport=fake_transport) as api_client:
        assert api_client._page is owned_tab
        assert api_client.measured_ui_surface is True
        with pytest.raises(ConfigurationError):
            await api_client.relaunch(api_client.visibility)

    assert lease_called is False
    fake_pw.chromium.connect_over_cdp.assert_awaited_once_with("http://localhost:19230")
    fake_pw.chromium.launch_persistent_context.assert_not_called()
    shared_ctx.add_init_script.assert_not_called()
    owned_tab.add_init_script.assert_awaited_once()
    owned_tab.close.assert_awaited_once()
    sibling_tab.close.assert_not_called()
    shared_ctx.close.assert_not_called()
    fake_browser.close.assert_not_called()
    fake_pw.stop.assert_awaited_once()
