"""Offline unit tests for telemetry e2e helper logic (#1740, #1743)."""

from __future__ import annotations

import importlib
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.e2e import test_telemetry_upload_e2e as telemetry_e2e
from tests.e2e._redacted_env import RedactedEnv
from tests.e2e.conftest import InstalledGFlow


def test_resolve_wrangler_dir_uses_env_var_and_defaults() -> None:
    assert telemetry_e2e.resolve_wrangler_dir(
        {"GFLOW_CLI_E2E_TELEMETRY_ENDPOINT_DIR": "  /tmp/custom-endpoint  "}
    ) == Path("/tmp/custom-endpoint")
    assert telemetry_e2e.resolve_wrangler_dir({}) == telemetry_e2e.DEFAULT_WRANGLER_DIR
    assert (
        telemetry_e2e.resolve_wrangler_dir({"GFLOW_CLI_E2E_TELEMETRY_ENDPOINT_DIR": "   "})
        == telemetry_e2e.DEFAULT_WRANGLER_DIR
    )


def test_local_worker_skip_reason_when_checkout_missing(tmp_path: Path) -> None:
    missing = tmp_path / "no-such-endpoint"
    probed = False

    def _check(_cwd: Path) -> bool:
        nonlocal probed
        probed = True
        return True

    reason = telemetry_e2e.local_worker_skip_reason(missing, wrangler_check=_check)
    assert reason is not None
    assert "GFLOW_CLI_E2E_TELEMETRY_ENDPOINT_DIR" in reason
    assert str(missing) in reason
    assert not probed, "must not probe npx wrangler when the endpoint directory is absent"


def test_local_worker_skip_reason_when_wrangler_missing(tmp_path: Path) -> None:
    reason = telemetry_e2e.local_worker_skip_reason(tmp_path, wrangler_check=lambda _p: False)
    assert reason is not None
    assert "GFLOW_CLI_E2E_TELEMETRY_ENDPOINT_DIR" in reason
    assert "wrangler" in reason.lower()


def test_local_worker_skip_reason_when_checkout_and_wrangler_present(tmp_path: Path) -> None:
    seen: list[Path] = []

    def _check(cwd: Path) -> bool:
        seen.append(cwd)
        return True

    assert telemetry_e2e.local_worker_skip_reason(tmp_path, wrangler_check=_check) is None
    assert seen == [tmp_path]


def test_importing_telemetry_e2e_spawns_no_subprocess(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("GFLOW_CLI_E2E_RUN_TELEMETRY_UPLOAD", raising=False)
    monkeypatch.setenv("GFLOW_CLI_E2E_TELEMETRY_ENDPOINT_DIR", str(tmp_path))
    calls: list[Any] = []

    def _forbid_run(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        raise AssertionError(f"import must not spawn a subprocess: {args!r}")

    monkeypatch.setattr(subprocess, "run", _forbid_run)
    original_wrangler_dir = telemetry_e2e.WRANGLER_DIR
    original_live_enabled = telemetry_e2e.LIVE_ENABLED
    try:
        importlib.reload(telemetry_e2e)
    finally:
        telemetry_e2e.WRANGLER_DIR = original_wrangler_dir
        telemetry_e2e.LIVE_ENABLED = original_live_enabled

    assert calls == [], f"importing telemetry e2e spawned subprocess(es): {calls!r}"


def test_410_test_skips_with_endpoint_dir_reason_when_checkout_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    missing = tmp_path / "no-such-endpoint"
    monkeypatch.setattr(telemetry_e2e, "WRANGLER_DIR", missing)

    def _fail_seed(*_args: Any, **_kwargs: Any) -> tuple[str, str]:
        raise AssertionError("410 test must skip before seeding telemetry DB")

    monkeypatch.setattr(telemetry_e2e, "seed_telemetry_db", _fail_seed)
    installed = InstalledGFlow(
        gflow=tmp_path / "gflow.exe",
        python=tmp_path / "python.exe",
        venv_dir=tmp_path,
    )
    with pytest.raises(pytest.skip.Exception) as exc_info:
        telemetry_e2e.test_410_stops_the_client_for_good(installed, (tmp_path, {}), tmp_path)

    reason = str(exc_info.value)
    assert "GFLOW_CLI_E2E_TELEMETRY_ENDPOINT_DIR" in reason
    assert str(missing) in reason


def test_build_clean_env_drops_secrets_and_returns_redacted_env(tmp_path: Path) -> None:
    base = {
        "PATH": "/usr/bin",
        "SystemRoot": r"C:\Windows",
        "GH_TOKEN": "ghp_secret_value_123",
        "CLOUDFLARE_API_TOKEN": "cf_secret_value_456",
        "OPENAI_API_KEY": "sk-secret-value-789",
        "GFLOW_CLI_PROFILE": "real-profile",
        "DO_NOT_TRACK": "1",
        "CI": "true",
    }
    env = telemetry_e2e.build_clean_env(tmp_path, base)
    assert isinstance(env, RedactedEnv)
    assert env["PATH"] == "/usr/bin"
    assert env["SystemRoot"] == r"C:\Windows"
    assert env["GFLOW_CLI_HOME"] == str(tmp_path)
    assert env["GFLOW_CLI_UPDATE_CHECK"] == "0"
    assert env["PYTHONUTF8"] == "1"
    assert env["TZ"] == "America/New_York"
    for forbidden in (
        "GH_TOKEN",
        "CLOUDFLARE_API_TOKEN",
        "OPENAI_API_KEY",
        "GFLOW_CLI_PROFILE",
        "DO_NOT_TRACK",
        "CI",
    ):
        assert forbidden not in env
    assert str(tmp_path) not in repr(env)


def test_run_in_pty_windows_passes_env_via_subprocess_not_command_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, Any] = {}

    def _fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured["args"] = args
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="pty-ok", stderr="")

    monkeypatch.setattr(telemetry_e2e.sys, "platform", "win32")
    monkeypatch.setattr(telemetry_e2e.subprocess, "run", _fake_run)

    installed = InstalledGFlow(
        gflow=tmp_path / "gflow.exe",
        python=tmp_path / "python.exe",
        venv_dir=tmp_path,
    )
    secret = "super-secret-token-value-999"
    out = telemetry_e2e.run_in_pty(
        installed,
        [str(installed.gflow), "data", "list"],
        {"PATH": "/bin", "GH_TOKEN": secret},
        tmp_path,
    )

    assert out == "pty-ok"
    cmdline = " ".join(captured["args"])
    assert secret not in cmdline
    assert "GH_TOKEN" not in cmdline
    passed_env = captured["kwargs"].get("env")
    assert isinstance(passed_env, RedactedEnv)
    assert passed_env["GH_TOKEN"] == secret
    assert secret not in repr(passed_env)


def test_exact_d1_cleanup_uses_cached_live_flag_and_runs_in_finally(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(telemetry_e2e, "LIVE_ENABLED", True)

    def _fail_reprobe() -> bool:
        raise AssertionError("exact_d1_cleanup must not re-probe is_live_enabled()")

    monkeypatch.setattr(telemetry_e2e, "is_live_enabled", _fail_reprobe)

    sql_calls: list[str] = []
    select_count = 0

    def _fake_d1(sql: str) -> list[dict[str, Any]]:
        nonlocal select_count
        sql_calls.append(sql)
        if sql.startswith("SELECT field, key, n FROM totals"):
            select_count += 1
            n = 1 if select_count == 1 else 2
            return [{"field": "reports", "key": "all", "n": n}]
        return []

    monkeypatch.setattr(telemetry_e2e, "run_d1_sql", _fake_d1)

    with pytest.raises(RuntimeError, match="boom"):
        with telemetry_e2e.exact_d1_cleanup("2025-W10", tmp_path):
            raise RuntimeError("boom")

    assert any("UPDATE totals SET n = n - 1" in q for q in sql_calls)
