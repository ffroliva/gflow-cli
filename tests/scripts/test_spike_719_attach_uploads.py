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
