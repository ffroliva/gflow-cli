"""Tests for ``scripts/dev/spike_1985_image_resolution.py`` capture decoding and redaction."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode

_DEV = Path(__file__).resolve().parents[2] / "scripts" / "dev"
if str(_DEV) not in sys.path:
    sys.path.insert(0, str(_DEV))

import spike_1985_image_resolution as spike  # noqa: E402

_URL = "https://flow.google.com/_/x/data/batchexecute?rpcids=abcDef"


def _request(*payload: Any) -> SimpleNamespace:
    freq = json.dumps([[["abcDef", json.dumps(list(payload)), None, "generic"]]])
    return SimpleNamespace(url=_URL, post_data=urlencode({"f.req": freq, "at": "tok"}))


def test_capture_keeps_plus_and_ampersand_in_payload_strings() -> None:
    entry = spike.capture_request(_request("key a+b & c=d", 2), prompt=None)

    assert entry is not None
    assert entry["url_rpcs"] == ["abcDef"]
    assert entry["decoded"]["has_at"] is True
    assert entry["decoded"]["calls"] == [{"rpc": "abcDef", "payload": ["key a+b & c=d", 2]}]


def test_capture_redacts_a_short_prompt() -> None:
    prompt = "red cube"
    entry = spike.capture_request(_request([prompt, "nano3"], {"text": f"x {prompt} y"}), prompt)

    assert entry is not None
    dumped = json.dumps(entry)
    assert prompt not in dumped
    assert entry["decoded"]["calls"][0]["payload"] == [
        ["<prompt>", "nano3"],
        {"text": "x <prompt> y"},
    ]


def test_capture_redacts_the_prompt_from_an_undecodable_f_req() -> None:
    prompt = "red cube"
    req = SimpleNamespace(url=_URL, post_data=urlencode({"f.req": f'[["{prompt}"'}))

    entry = spike.capture_request(req, prompt)

    assert entry is not None
    assert prompt not in json.dumps(entry)


def test_capture_ignores_other_requests() -> None:
    req = SimpleNamespace(url="https://flow.google.com/other", post_data="")
    assert spike.capture_request(req, None) is None


def test_redact_prompt_text_covers_json_escaped_forms() -> None:
    prompt = 'say "hi"'
    text = json.dumps(json.dumps([prompt]))

    assert "hi" not in spike.redact_prompt_text(text, prompt)
