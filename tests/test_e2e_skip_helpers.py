"""The e2e skip helpers skip only on the signals of a missing precondition, never a bug."""

from __future__ import annotations

import subprocess

import pytest

from gflow_cli.errors import FlowHostMigratedError, WireFormatError
from tests.e2e.conftest import (
    MODEL_ACCESS_DENIED,
    skip_if_run_refused_model,
    skip_on_migrated_host,
)


def _raising(exc: Exception):  # noqa: ANN202 - a throwaway coroutine factory
    @skip_on_migrated_host
    async def body() -> None:
        raise exc

    return body


async def test_the_migrated_host_error_skips() -> None:
    with pytest.raises(pytest.skip.Exception):
        await _raising(FlowHostMigratedError(detail="moved"))()


async def test_a_retired_labs_rpc_skips() -> None:
    exc = WireFormatError(detail="Flow RPCs have been deprecated and disabled. Flow has migrated.")
    with pytest.raises(pytest.skip.Exception):
        await _raising(exc)()


async def test_any_other_wire_error_still_fails() -> None:
    with pytest.raises(WireFormatError):
        try:
            await _raising(WireFormatError(detail="missing key 'workflows'"))()
        except pytest.skip.Exception:
            pytest.fail("a wire error that is not a retired RPC was skipped")


def _proc(returncode: int, stderr: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout="", stderr=stderr)


def test_a_model_access_refusal_skips_a_failed_run() -> None:
    with pytest.raises(pytest.skip.Exception, match=MODEL_ACCESS_DENIED):
        skip_if_run_refused_model(_proc(1, f"reason={MODEL_ACCESS_DENIED}"), "nano-pro")


def test_a_successful_run_is_never_skipped() -> None:
    try:
        skip_if_run_refused_model(_proc(0, MODEL_ACCESS_DENIED), "nano-pro")
    except pytest.skip.Exception:
        pytest.fail("a successful run was skipped")


def test_any_other_failure_is_not_skipped() -> None:
    try:
        skip_if_run_refused_model(_proc(1, "PUBLIC_ERROR_UNSAFE_GENERATION"), "nano-pro")
    except pytest.skip.Exception:
        pytest.fail("a failure that is not a model-access refusal was skipped")
