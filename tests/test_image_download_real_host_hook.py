"""Offline tests for the real-host download failure e2e hook (#2275, #2276)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from tests.e2e import _download_failure_hook as hook


@pytest.mark.parametrize(
    ("url", "want"),
    [
        ("https://flow-content.google/image/a?Signature=AbCdEfGhIjKl", "AbCdEfGhIjKl"),
        ("https://flow-content.google/video/w?Signature=0123456789ab", "0123456789ab"),
        ("https://storage.googleapis.com/b/v.mp4?X-Goog-Signature=AAAAAAAA", "AAAAAAAA"),
        ("https://lh3.googleusercontent.com/asb/AG84x9QkLmNo=s0", "AG84x9QkLmNo"),
    ],
)
def test_signed_url_is_corrupted(url: str, want: str) -> None:
    found = hook.corrupt_signed_media_url(url)
    assert found is not None
    corrupted, secret = found
    assert secret == want and corrupted != url and secret not in corrupted


@pytest.mark.parametrize(
    "url",
    [
        "https://labs.google/fx/api/auth/session",
        "https://flow.google.com/_/LabsAppUi/data/batchexecute",
        "https://lh3.googleusercontent.com/a/avatar-photo",
        "https://evil.com/image/a?Signature=XYZ12345",
        "http://flow-content.google/image/a?Signature=XYZ12345",
        "https://evil.com\\@flow-content.google/image/a?Signature=XYZ12345",
    ],
)
def test_unsigned_or_foreign_url_passes_untouched(url: str) -> None:
    assert hook.corrupt_signed_media_url(url) is None


def test_hook_records_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    side = tmp_path / "side.json"
    url = "https://flow-content.google/image/a?Signature=SECRET_TOKEN_987654"
    monkeypatch.setenv("GFLOW_E2E_DOWNLOAD_HOOK_MODE", "refusal")
    monkeypatch.setenv("GFLOW_E2E_DOWNLOAD_HOOK_SIDE", str(side))
    monkeypatch.delenv("GFLOW_E2E_DOWNLOAD_HOOK_PORT", raising=False)

    async def fake_get(_self: Any, target: str, *_a: Any, **_kw: Any) -> Any:
        assert target != url
        return type("Resp", (), {"status": 403})()

    resp = asyncio.run(hook.make_wrapped_get(fake_get)(None, url))
    raw = side.read_text(encoding="utf-8")
    assert resp.status == 403 and "SECRET_TOKEN_987654" not in raw
    assert json.loads(raw) == {"fired": True, "status": 403}
