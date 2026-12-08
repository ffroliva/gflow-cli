"""A failed ``gflow auth login --account`` marks the profile, and the next run refuses (#773).

Before #773 the mismatch raised exit 38 once and left nothing behind, so the next
command re-used a profile signed in as someone else, and on a billed product that
is the wrong account paying.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from gflow_cli.errors import FlowAccountChooserError, exit_code_for
from gflow_cli.profile_store import (
    ACCOUNT_MISMATCH_FILE,
    refuse_if_account_mismatch,
)


def _login_as(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: str) -> None:
    async def _mock_login(name: str, browser: str = "auto", headless: bool = False) -> Path:
        pdir = tmp_path / f"profile_{name}"
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / ".gflow_account").write_text(held, encoding="utf-8")
        return pdir

    monkeypatch.setattr("gflow_cli.auth.login", _mock_login)
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))


def _invoke(*args: str) -> int:
    from gflow_cli.cli import main as cli

    return CliRunner().invoke(cli, ["auth", "login", "--profile", "test", *args]).exit_code


def test_a_mismatched_login_marks_the_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _login_as(tmp_path, monkeypatch, "actual@example.com")
    assert _invoke("--account", "expected@example.com") == 38
    marker = tmp_path / "profile_test" / ACCOUNT_MISMATCH_FILE
    assert marker.read_text(encoding="utf-8").strip() == "expected@example.com"


@pytest.mark.parametrize("args", [("--account", "Actual@Example.com"), ()], ids=["match", "bare"])
def test_a_successful_login_clears_the_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: tuple[str, ...]
) -> None:
    marker = tmp_path / "profile_test" / ACCOUNT_MISMATCH_FILE
    marker.parent.mkdir(parents=True)
    marker.write_text("expected@example.com\n", encoding="utf-8")
    _login_as(tmp_path, monkeypatch, "actual@example.com")
    assert _invoke(*args) == 0
    assert not marker.exists()


def test_the_refusal_is_exit_38_and_names_the_repair(tmp_path: Path) -> None:
    pdir = tmp_path / "profile_work"
    pdir.mkdir()
    (pdir / ACCOUNT_MISMATCH_FILE).write_text("expected@example.com\n", encoding="utf-8")
    with pytest.raises(FlowAccountChooserError) as info:
        refuse_if_account_mismatch(pdir)
    assert exit_code_for(info.value) == 38
    assert "gflow auth login --profile work --account expected@example.com" in (
        info.value.remediation_hint or ""
    )


def test_an_unmarked_profile_passes(tmp_path: Path) -> None:
    refuse_if_account_mismatch(tmp_path)  # no raise


async def test_the_client_refuses_before_any_browser_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.api import client as client_module
    from gflow_cli.api.client import FlowApiClient

    def _no_browser() -> object:
        raise AssertionError("a browser started on a mismatched profile")

    monkeypatch.setattr(client_module, "async_playwright", _no_browser)
    (tmp_path / ACCOUNT_MISMATCH_FILE).write_text("expected@example.com\n", encoding="utf-8")
    with pytest.raises(FlowAccountChooserError):
        async with FlowApiClient(profile_dir=tmp_path):
            pass


async def test_the_direct_wire_declines_a_mismatched_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wire declines so its callers fall back to the client, which refuses with exit 38."""
    from gflow_cli.api import flow_wire

    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    from gflow_cli.config import reset_settings

    reset_settings()
    pdir = tmp_path / "profile_x"
    pdir.mkdir()
    (pdir / ACCOUNT_MISMATCH_FILE).write_text("expected@example.com\n", encoding="utf-8")
    with pytest.raises(flow_wire.WireReadUnavailable) as info:
        await flow_wire.read_credits(pdir)
    assert info.value.reason is flow_wire.WireFallbackReason.ACCOUNT_MISMATCH


async def test_wire_health_reports_the_mark_for_doctor_and_auth_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.api import flow_wire
    from gflow_cli.config import reset_settings
    from gflow_cli.services.doctor import _WIRE_HINTS

    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    monkeypatch.setenv("GFLOW_CLI_WIRE_READS", "1")
    reset_settings()
    monkeypatch.setattr(flow_wire, "_proxy_configured", lambda _settings: False)  # host proxy
    pdir = tmp_path / "profile_x"
    pdir.mkdir()
    (pdir / ACCOUNT_MISMATCH_FILE).write_text("expected@example.com\n", encoding="utf-8")
    assert (await flow_wire.health(pdir))["status"] == "account_mismatch"
    assert "exit 38" in _WIRE_HINTS["account_mismatch"]
