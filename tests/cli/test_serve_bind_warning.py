"""`gflow serve` beyond loopback: refused without a token, and warned about with one."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from click.testing import CliRunner

from gflow_cli.cli import main
from gflow_cli.config import reset_settings


@pytest.fixture(autouse=True)
def _served(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    hosts: list[str] = []
    monkeypatch.setattr(
        "gflow_cli.mcp.server.main_http", lambda *, host, port: hosts.append(f"{host}:{port}")
    )
    monkeypatch.delenv("GFLOW_CLI_DAEMON_TOKEN", raising=False)
    monkeypatch.delenv("GFLOW_DAEMON_TOKEN", raising=False)
    reset_settings()
    yield hosts
    reset_settings()


def test_a_public_bind_without_a_token_is_refused(_served: list[str]) -> None:
    result = CliRunner().invoke(main, ["serve", "--host", "0.0.0.0"])  # noqa: S104
    assert result.exit_code == 11
    assert _served == []


def test_a_public_bind_with_a_token_warns_that_nothing_is_encrypted(
    _served: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GFLOW_DAEMON_TOKEN", "t" * 32)
    reset_settings()
    result = CliRunner().invoke(main, ["serve", "--host", "0.0.0.0"])  # noqa: S104
    assert result.exit_code == 0, result.output
    assert "does not encrypt" in result.output
    assert "t" * 32 not in result.output
    assert _served == ["0.0.0.0:8000"]


def test_a_loopback_bind_does_not_warn(_served: list[str]) -> None:
    result = CliRunner().invoke(main, ["serve"])
    assert result.exit_code == 0, result.output
    assert "does not encrypt" not in result.output
    assert _served == ["127.0.0.1:8000"]
