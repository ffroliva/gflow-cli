"""The #1602 spike's guard: submits always blocked; in strict mode, anything but a read too."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

_DEV = Path(__file__).resolve().parents[2] / "scripts" / "dev"
sys.path.insert(0, str(_DEV))
_spec = importlib.util.spec_from_file_location(
    "spike_1602", _DEV / "spike_1602_cross_project_frames.py"
)
assert _spec and _spec.loader
spike: Any = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(spike)

_BE = "https://flow.google.com/_/FlowWebUi/data/batchexecute?rpcids="
_NONE: frozenset[str] = frozenset()


def _freq(rpc: str) -> str:
    return "f.req=" + quote(f'[[["{rpc}","[]",null,"generic"]]]')


def test_a_submit_is_blocked_in_both_modes() -> None:
    for strict in (False, True):
        assert spike.should_abort(_BE + "eb1hJf", "", strict=strict, allow=_NONE)
        # nprQif names itself only in the body (#639)
        assert spike.should_abort(_BE.split("?")[0], _freq("nprQif"), strict=strict, allow=_NONE)


def test_an_allowed_rpc_never_lets_a_submit_through() -> None:
    assert spike.should_abort(_BE + "eb1hJf", "", strict=True, allow=frozenset({"eb1hJf"}))


def test_non_strict_lets_an_unknown_rpc_through() -> None:
    assert not spike.should_abort(_BE + "AbCdEf", "", strict=False, allow=_NONE)


def test_strict_blocks_an_unknown_rpc_but_not_a_read() -> None:
    assert spike.should_abort(_BE + "AbCdEf", "", strict=True, allow=_NONE)
    assert spike.should_abort(_BE + "UpteDb,AbCdEf", "", strict=True, allow=_NONE)
    assert not spike.should_abort(_BE + "UpteDb", "", strict=True, allow=_NONE)


def test_strict_lets_a_named_rpc_through() -> None:
    assert not spike.should_abort(_BE + "AbCdEf", "", strict=True, allow=frozenset({"AbCdEf"}))


def test_strict_blocks_a_batchexecute_naming_no_rpc() -> None:
    assert spike.should_abort(_BE.split("?")[0], "", strict=True, allow=_NONE)


def test_a_guard_error_fails_closed() -> None:
    assert spike.should_abort(None, "", strict=False, allow=_NONE)  # type: ignore[arg-type]


def test_redact_names_roles_and_hides_other_uuids() -> None:
    target = "2139727f-f1c4-49db-9f37-f75be8258947"
    other = "6950b092-10f6-46bc-8294-b1dd32069d1e"
    assert spike.redact(f"{target} {other}", {target: "target"}) == "<target> <uuid>"
