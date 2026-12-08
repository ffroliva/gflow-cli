"""The #719 attach spike's submit guard: a generation submit is blocked, the upload is not."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from urllib.parse import quote

_DEV = Path(__file__).resolve().parents[2] / "scripts" / "dev"
sys.path.insert(0, str(_DEV))
_spec = importlib.util.spec_from_file_location("spike_719", _DEV / "spike_719_attach_uploads.py")
assert _spec and _spec.loader
spike = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(spike)

_BE = "https://flow.google.com/_/FlowWebUi/data/batchexecute?rpcids="


def _freq(rpc: str) -> str:
    return "f.req=" + quote(f'[[["{rpc}","[]",null,"generic"]]]')


def test_every_video_and_image_submit_rpc_is_blocked_by_url() -> None:
    for rpc in ("YhhmEf", "eb1hJf", "MZZa6b", "nprQif", "ogiZ0b"):
        assert spike.is_submit_request(_BE + rpc, "")


def test_a_submit_named_only_in_the_body_is_blocked() -> None:
    # nprQif travels with no rpcids query param (#639)
    assert spike.is_submit_request(_BE.split("?")[0], _freq("nprQif"))


def test_a_submit_batched_behind_another_rpc_is_blocked() -> None:
    assert spike.is_submit_request(_BE + "jwpduf,MZZa6b", "")


def test_upload_and_reads_pass() -> None:
    assert not spike.is_submit_request(_BE + "maseQ", "")
    assert not spike.is_submit_request(_BE + "as29s", _freq("as29s"))


def test_labs_rest_generate_is_blocked() -> None:
    url = "https://aisandbox-pa.googleapis.com/v1/video:batchAsyncGenerateVideoText"
    assert spike.is_submit_request(url, "")


def test_the_upload_is_never_intercepted() -> None:
    assert not spike.routed(_BE + "maseQ")
    assert spike.routed(_BE + "MZZa6b")
    assert spike.routed(_BE.split("?")[0])


# --- PR #1913 review round ---------------------------------------------------------------


def test_a_submit_batched_behind_the_upload_is_routed_and_blocked() -> None:
    # item 1: rpcids=maseQ,MZZa6b must not slip past the route as "the upload"
    for url in (_BE + "maseQ,MZZa6b", _BE + "maseQ%2CMZZa6b"):
        assert spike.routed(url)
        assert spike.is_submit_request(url, "")


class _Req:
    def __init__(self, url: str, body: object) -> None:
        self.url = url
        self._body = body

    @property
    def post_data(self) -> str:
        if isinstance(self._body, BaseException):
            raise self._body
        return str(self._body)


def test_the_guard_fails_closed_on_an_undecodable_body() -> None:
    # item 3
    bad = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
    assert spike.should_abort(_Req(_BE + "as29s", bad))
    assert spike.should_abort(_Req(_BE + "as29s", RuntimeError("boom")))
    assert not spike.should_abort(_Req(_BE + "as29s", _freq("as29s")))
    assert spike.should_abort(_Req(_BE.split("?")[0], _freq("nprQif")))


def test_an_agent_only_composer_is_refused_before_attaching() -> None:
    # item 4
    import pytest

    with pytest.raises(spike.AgentOnlyComposerError):
        spike.refuse_agent_only("agent_only")
    spike.refuse_agent_only("classic")


def test_an_unrunnable_credit_read_is_unreadable_not_a_crash(monkeypatch: object) -> None:
    # item 5
    import subprocess

    import pytest

    mp = monkeypatch
    assert isinstance(mp, pytest.MonkeyPatch)
    for exc in (subprocess.TimeoutExpired("uv", 180), FileNotFoundError("uv")):

        def boom(*_a: object, _e: BaseException = exc, **_k: object) -> None:
            raise _e

        mp.setattr(spike.subprocess, "run", boom)
        assert spike.read_credits("p") is None


def test_the_after_run_balance_is_read_even_when_the_session_raises(
    monkeypatch: object, tmp_path: Path
) -> None:
    # item 6
    import pytest

    mp = monkeypatch
    assert isinstance(mp, pytest.MonkeyPatch)
    reads: list[str] = []
    mp.setattr(spike, "read_credits", lambda p: reads.append(p) or 46)
    mp.setattr(spike, "make_images", lambda *a: [])
    mp.setattr(spike, "default_out_path", lambda *a: tmp_path / "out.jsonl")

    async def broken(*_a: object) -> int:
        raise KeyboardInterrupt

    mp.setattr(spike, "_session", broken)
    mp.setattr(sys, "argv", ["x", "--profile", "p", "--project", "q", "--surface", "i2v"])
    with pytest.raises(KeyboardInterrupt):
        spike.main()
    assert reads == ["p", "p"]
    assert '"credits_after": 46' in (tmp_path / "out.jsonl").read_text()
