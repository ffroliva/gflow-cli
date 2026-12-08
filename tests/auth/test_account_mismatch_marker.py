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


def _mark(tmp_path: Path, required: str = "expected@example.com") -> Path:
    marker = tmp_path / "profile_test" / ACCOUNT_MISMATCH_FILE
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(f"{required}\n", encoding="utf-8")
    return marker


@pytest.mark.parametrize(
    "args", [("--account", "Actual@Example.com"), ()], ids=["asserted", "bare-as-required"]
)
def test_a_login_as_the_required_account_clears_the_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: tuple[str, ...]
) -> None:
    marker = _mark(tmp_path, "actual@example.com")
    _login_as(tmp_path, monkeypatch, "Actual@example.com")
    assert _invoke(*args) == 0
    assert not marker.exists()


def test_a_bare_login_as_another_account_keeps_the_marker_and_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of #1886: a plain login must not clear the mark without checking who signed in."""
    marker = _mark(tmp_path)
    _login_as(tmp_path, monkeypatch, "actual@example.com")
    assert _invoke() == 38
    assert marker.read_text(encoding="utf-8").strip() == "expected@example.com"


def test_a_marker_that_cannot_be_written_still_exits_38(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fail(*_a: object) -> None:
        raise PermissionError("read-only profile")

    monkeypatch.setattr("gflow_cli.profile_store.mark_account_mismatch", _fail)
    _login_as(tmp_path, monkeypatch, "actual@example.com")
    assert _invoke("--account", "expected@example.com") == 38


def _with_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    monkeypatch.setattr(
        "gflow_cli.auth.status", lambda name: {"exists": True, "cookies_present": True}
    )


def test_auth_status_reports_a_marked_profile_with_exit_38(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.cli import main as cli

    _mark(tmp_path)
    _with_session(tmp_path, monkeypatch)

    async def _never(*_a: object, **_k: object) -> object:
        raise AssertionError("a marked profile needs no session probe")

    monkeypatch.setattr("gflow_cli.auth.verification.verify_flow_profile", _never)
    result = CliRunner().invoke(cli, ["auth", "status", "--profile", "test"])
    assert result.exit_code == 38, result.output
    assert "expected@example.com" in result.output


def test_auth_renew_refuses_a_marked_profile_with_exit_38(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.cli import main as cli

    _mark(tmp_path)
    _with_session(tmp_path, monkeypatch)

    async def _never(*_a: object, **_k: object) -> object:
        raise AssertionError("a marked profile must not be renewed")

    monkeypatch.setattr("gflow_cli.auth.renew.renew_profile", _never)
    result = CliRunner().invoke(cli, ["auth", "renew", "--profile", "test"])
    assert result.exit_code == 38, result.output
    flat = " ".join(result.output.split())  # Rich wraps the hint
    assert "gflow auth login --profile test --account expected@example.com" in flat


async def test_mcp_auth_status_reports_a_marked_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.config import reset_settings
    from gflow_cli.mcp import tools

    _mark(tmp_path)
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    reset_settings()
    monkeypatch.setattr(tools, "_resolve_and_validate_profile", lambda p: "test")

    async def _never(*_a: object, **_k: object) -> object:
        raise AssertionError("a marked profile needs no session probe")

    monkeypatch.setattr(tools.verification, "verify_flow_profile", _never)
    result = await tools.gflow_auth_status()
    assert result["status"] == "error"
    assert result["error"]["type"].endswith("/flow-account-chooser")
    assert "expected@example.com" in result["error"]["remediation_hint"]


def test_doctor_warns_on_a_marked_default_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.config import get_settings, reset_settings
    from gflow_cli.services import doctor

    _mark(tmp_path)
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    monkeypatch.setenv("GFLOW_CLI_PROFILE", "test")
    reset_settings()
    [finding] = doctor._check_wire_read(get_settings())
    assert finding.severity == "warn"
    assert "exit 38" in finding.remediation


async def test_title_sync_names_the_account_to_sign_in_as(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.services import project_title_sync as sync

    marker = _mark(tmp_path)

    async def _refuse(*_a: object, **_k: object) -> object:
        from gflow_cli.api.flow_wire import WireFallbackReason, WireReadUnavailable

        raise WireReadUnavailable(WireFallbackReason.ACCOUNT_MISMATCH)

    monkeypatch.setattr(sync.flow_wire, "read_project_page", _refuse)
    with pytest.raises(FlowAccountChooserError) as info:
        await sync.sync_titles_from_flow(marker.parent, object(), "test", wire_reads=True)  # type: ignore[arg-type]
    assert "--account expected@example.com" in (info.value.remediation_hint or "")


def test_openai_route_maps_the_refusal_to_a_4xx() -> None:
    from gflow_cli.mcp.openai_errors import classify

    envelope = {
        "status": "error",
        "error": {"type": "https://gflow-cli.dev/errors/flow-account-chooser"},
    }
    assert 400 <= classify(envelope).status < 500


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
