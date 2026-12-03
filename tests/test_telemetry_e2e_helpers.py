"""Offline unit tests for telemetry e2e helper logic (#1740, #1743)."""

from __future__ import annotations

from pathlib import Path

from tests.e2e import test_telemetry_upload_e2e as telemetry_e2e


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


def test_410_test_carries_skipif_marker() -> None:
    marks = getattr(telemetry_e2e.test_410_stops_the_client_for_good, "pytestmark", ())
    assert any(m.name == "skipif" for m in marks)
