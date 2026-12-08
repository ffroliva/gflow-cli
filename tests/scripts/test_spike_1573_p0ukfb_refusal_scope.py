"""Tests for scripts/dev/spike_1573_p0ukfb_refusal_scope.py: its credit guards, offline."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

_MOD_PATH = (
    Path(__file__).resolve().parents[2] / "scripts" / "dev" / "spike_1573_p0ukfb_refusal_scope.py"
)
_spec = importlib.util.spec_from_file_location("spike_1573_p0ukfb_refusal_scope", _MOD_PATH)
assert _spec is not None and _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)
sys.modules["spike_1573_p0ukfb_refusal_scope"] = _mod
_spec.loader.exec_module(_mod)


@pytest.mark.parametrize(
    "steps",
    [["send", "send@720p", "bad", "newpage", "wait:10", "wait:0.5", "menu", "menu@270p"]],
)
def test_zero_credit_schedules_are_accepted(steps: list[str]) -> None:
    _mod.check_steps(steps)


@pytest.mark.parametrize("step", ["send@4k", "bad@4k", "menu@4k", "send@270p", "wait:x", "foo"])
def test_a_billed_scale_or_unknown_step_is_refused_before_any_send(step: str) -> None:
    with pytest.raises(SystemExit):
        _mod.check_steps(["send", step])


class _Wire:
    def __init__(self, balance: int | None) -> None:
        self.balance = balance

    async def open(self) -> None:
        return None

    async def credits(self, _project: str) -> int | None:
        return self.balance


@pytest.mark.parametrize(
    ("first", "now", "stops"),
    [(None, 5, False), (5, 5, False), (5, 6, False), (5, 4, True), (5, None, True)],
)
def test_the_balance_guard_compares_with_the_run_first_balance(
    first: int | None, now: int | None, stops: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_mod, "_OUT", None)
    wire: Any = _Wire(now)
    if stops:
        with pytest.raises(_mod.CreditDropError):
            asyncio.run(_mod._balance(wire, "p", "x", first))
    else:
        assert asyncio.run(_mod._balance(wire, "p", "x", first)) == now
