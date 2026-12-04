"""E2E for #1555: the credit costs in Flow's live model catalog, and doctor's price drift.

Opt-in: ``-m e2e_auth`` with ``GFLOW_CLI_E2E_PROFILE`` set. **Cost: zero.** Two ``HTrJv``
catalog reads (one here, one by ``gflow doctor --json``) and doctor's own balance read; no
browser, nothing generated.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pytest_bdd import given, scenarios, then, when

from gflow_cli.api import flow_wire
from gflow_cli.api.model_catalog import CREDIT_COSTS, Drift, classify_catalog
from gflow_cli.api.model_catalog import parse_htrjv_families as parse
from tests.e2e._redacted_env import RedactedEnv

scenarios("../features/credit_price_drift_e2e.feature")


@pytest.fixture
def run() -> dict[str, Any]:
    return {}


@given("a signed-in profile with the direct read on")
def _direct_read(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch, run: dict[str, Any]
) -> None:
    monkeypatch.setenv("GFLOW_CLI_WIRE_READS", "1")
    monkeypatch.setenv("GFLOW_CLI_PROFILE", os.environ["GFLOW_CLI_E2E_PROFILE"].strip())
    run["profile_dir"] = e2e_profile_dir


@when("Flow's model catalog is read the way gflow doctor reads it")
def _read(run: dict[str, Any]) -> None:
    run["families"] = parse(asyncio.run(flow_wire.read_model_catalog(run["profile_dir"])))


@then("every tracked usage key on at least two models carries a readable cost per tier")
def _costs_readable(run: dict[str, Any]) -> None:
    live = {(k, t) for f in run["families"] for k, t, _ in f.costs}
    listed = {u for f in run["families"] for u in f.usages}
    tracked = [key for key in CREDIT_COSTS if key in listed]
    assert len({key.split("_t2v")[0] for key in tracked}) >= 2, tracked
    missing = [(k, t) for k in tracked for t in CREDIT_COSTS[k] if (k, t) not in live]
    assert not missing, missing


@then("gflow doctor names exactly the tracked costs that differ, as information")
def _doctor_names_price_drift(run: dict[str, Any]) -> None:
    diffs = classify_catalog(run["families"], today=date.today())
    expected = [d.line for d in diffs if d.kind is Drift.PRICE]
    proc = subprocess.run(  # noqa: S603 - our own CLI, fixed arguments
        [sys.executable, "-m", "gflow_cli", "doctor", "--json"],
        capture_output=True,
        text=True,
        timeout=120,
        env=RedactedEnv(os.environ),
        check=False,
    )
    assert proc.returncode in (0, 33), proc.stderr[-2000:]
    [check] = [c for c in json.loads(proc.stdout)["checks"] if c["check"] == "models.catalog_drift"]
    assert not check["summary"].startswith("skipped"), check
    for line in expected:
        assert line in check["summary"], (line, check)
    assert check["summary"].count("credit cost of ") == len(expected), check
    if expected and len(expected) == len(diffs):  # price-only: information, never a warning
        assert check["severity"] == "info", check
