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


_SOURCE = "c55c37ec-4550-4b50-a24b-023730f0f86e"


def _i2v(media_id: str, key: str = "veo_3_1_i2v_lite", prompt: str = "a slow push-in") -> str:
    """A real ``eb1hJf`` body, built the way the direct transport builds it."""
    from gflow_cli.api.transports.frame_builder import build_i2v_body

    return build_i2v_body(
        prompt=prompt,
        wire_key=key,
        aspect_slot=1,
        start_media_id=media_id,
        crop=[None, None, 1, 1],
        project_id="2139727f-f1c4-49db-9f37-f75be8258947",
        recaptcha_token="0cAFcWeA" + "x" * 40,
        at_token="AHw14vZ2osSW1:1796728736632",
        request_ids=("A", "B"),
        batch_id="C",
    )


def test_one_submit_lets_exactly_one_through_and_aborts_the_second() -> None:
    one = spike.OneSubmit(enabled=True, source_media_id=_SOURCE)
    url = _BE + "eb1hJf"
    assert not spike.should_abort(url, _i2v(_SOURCE), strict=True, allow=_NONE, one=one)
    assert spike.should_abort(url, _i2v(_SOURCE), strict=True, allow=_NONE, one=one)


def test_one_submit_refuses_a_body_without_the_source_media_or_a_lite_key() -> None:
    one = spike.OneSubmit(enabled=True, source_media_id=_SOURCE)
    url = _BE + "eb1hJf"
    other = "6950b092-10f6-46bc-8294-b1dd32069d1e"
    assert spike.should_abort(url, _i2v(other), strict=True, allow=_NONE, one=one)
    fast = _i2v(_SOURCE, "veo_3_1_i2v_s_fast")
    # the source id and "_lite" in the PROMPT do not count: only the start slot and the key do
    assert spike.should_abort(
        url,
        _i2v(other, "veo_3_1_i2v_s_fast", f"{_SOURCE} _lite"),
        strict=True,
        allow=_NONE,
        one=one,
    )
    assert spike.should_abort(url, fast, strict=True, allow=_NONE, one=one)
    assert one.left == 1  # a refused submit does not use up the allowance


def test_one_submit_never_allows_another_submit_rpc() -> None:
    one = spike.OneSubmit(enabled=True, source_media_id=_SOURCE)
    for rpc in ("YhhmEf", "nprQif", "MZZa6b", "ogiZ0b"):
        body = _i2v(_SOURCE).replace("eb1hJf", rpc)
        assert spike.should_abort(_BE + rpc, body, strict=True, allow=_NONE, one=one)
    batched = _BE + "jwpduf,eb1hJf"
    assert spike.should_abort(batched, _i2v(_SOURCE), strict=True, allow=_NONE, one=one)


def test_one_submit_disabled_allows_nothing() -> None:
    one = spike.OneSubmit(enabled=False, source_media_id=_SOURCE)
    assert spike.should_abort(_BE + "eb1hJf", _i2v(_SOURCE), strict=False, allow=_NONE, one=one)


def test_an_empty_token_matches_no_option() -> None:
    # an option whose thumbnail has not loaded yields "" and must not match a missing token
    assert spike.option_index(["", "abc"], "") is None
    assert spike.option_index(["", "abc"], None) is None
    assert spike.option_index(["", "abc"], "abc") == 1


async def _raises_after_a_recorded_submit(a: Any, findings: dict[str, Any] | None = None) -> Any:
    f: dict[str, Any] = {} if findings is None else findings
    f["sent_submits"] = [{"ids": ["eb1hJf"]}]
    f["quote_before_send"] = 10
    raise RuntimeError("the page closed after the submit")


def test_a_failure_after_the_submit_keeps_the_evidence_and_the_quote() -> None:
    findings: dict[str, Any] = {}
    spike.collect(None, findings, _raises_after_a_recorded_submit)
    assert findings.get("sent_submits") and findings.get("quote_before_send") == 10
    assert "RuntimeError" in findings["error"]
    assert spike.allowed_drop(findings, allow_one_submit=True) == 10
    # the charged quote is not reported as an overspend; a larger drop still is
    assert spike.verdict(findings, 46, 36, allow_one_submit=True) == 1
    assert spike.verdict(findings, 46, 35, allow_one_submit=True) == 4


def test_redact_hides_the_at_and_recaptcha_tokens() -> None:
    body = "f.req=[0cAFcWeA" + "y" * 40 + "]&at=AHw14vZ2osSW1:1796728736632&"
    red = spike.redact(body, {})
    assert "AHw14v" not in red and "0cAFcWeA" not in red
    assert "at=<at>" in red and "<recaptcha>" in red


def test_strict_aborts_an_aisandbox_request() -> None:
    url = "https://aisandbox-pa.googleapis.com/v1/projects/x:list"
    assert not spike.should_abort(url, "", strict=False, allow=_NONE)
    assert spike.should_abort(url, "", strict=True, allow=_NONE)
