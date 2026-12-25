"""Offline tests for the real-host image download failure e2e hook (#2275, #2276).

Lives under ``tests/`` (not ``tests/e2e/``) so the default offline pytest run always executes
it: everything under ``tests/e2e/`` is auto-marked ``e2e`` and deselected by default.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from gflow_cli.api._flow_generation import _validate_fife_url  # noqa: PLC2701
from tests.e2e.test_image_download_real_host_failure_e2e import (
    _SecretReceiver,
    expected_error_for_status,
    write_hook,
)


def _load_hook(tmp_path: Path) -> Any:
    """Write and import the exact ``sitecustomize.py`` the live e2e puts on ``PYTHONPATH``."""
    hook_path = write_hook(tmp_path / "hook")
    spec = importlib.util.spec_from_file_location("test_download_hook_sitecustomize", hook_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("url", "expected_secret", "expected_host", "expected_suffix"),
    [
        (
            "https://flow-content.google/image/abc-123"
            "?Expires=1778380305&KeyName=labs-flow-prod-cdn-key&Signature=AbCdEfGhIjKlMnOp",
            "AbCdEfGhIjKlMnOp",
            "flow-content.google",
            "",
        ),
        (
            "https://cdn.flow-content.google/image/abc?X-Goog-Signature=0123456789abcdef",
            "0123456789abcdef",
            "cdn.flow-content.google",
            "",
        ),
        (
            "https://flow-content.google/image/abc?signature=aaaaaaaa",
            "aaaaaaaa",
            "flow-content.google",
            "",
        ),
        (
            "https://flow-content.google/image/abc?Signature=%2F%2BAbCdEf",
            "%2F%2BAbCdEf",
            "flow-content.google",
            "",
        ),
        (
            "https://flow-content.google/image/abc?Signature=---",
            "---",
            "flow-content.google",
            "",
        ),
        (
            "https://lh3.googleusercontent.com/asb/AG84x9QkLmNoPqRsTuVwXyZ012345=s0",
            "AG84x9QkLmNoPqRsTuVwXyZ012345",
            "lh3.googleusercontent.com",
            "=s0",
        ),
        (
            "https://flow.google.com/asb/AG84x9QkLmNoPqRsTuVwXyZ012345=s0",
            "AG84x9QkLmNoPqRsTuVwXyZ012345",
            "flow.google.com",
            "=s0",
        ),
        (
            "https://lh3.googleusercontent.google/asb/AG84x9QkLmNoPqRsTuVwXyZ012345",
            "AG84x9QkLmNoPqRsTuVwXyZ012345",
            "lh3.googleusercontent.google",
            "",
        ),
        (
            "https://flow-content.google/asb/AG84x9QkLmNoPqRsTuVwXyZ012345=s512-rw",
            "AG84x9QkLmNoPqRsTuVwXyZ012345",
            "flow-content.google",
            "=s512-rw",
        ),
    ],
)
def test_corrupt_signed_image_url_mutates_trusted_image_links(
    tmp_path: Path,
    url: str,
    expected_secret: str,
    expected_host: str,
    expected_suffix: str,
) -> None:
    hook = _load_hook(tmp_path)

    result = hook.corrupt_signed_image_url(url)
    assert result is not None
    corrupted_url, secret = result

    assert secret == expected_secret
    assert hook.extract_signed_image_secret(url) == expected_secret
    assert corrupted_url != url
    assert expected_secret not in corrupted_url
    assert urlsplit(corrupted_url).hostname == expected_host
    if expected_suffix:
        assert urlsplit(corrupted_url).path.endswith(expected_suffix)
    # Corrupted URL must still pass FlowApiClient's host allowlist so it reaches the real host.
    _validate_fife_url(corrupted_url)


@pytest.mark.parametrize(
    "url",
    [
        "https://labs.google/fx/api/auth/session",
        "https://labs.google/fx/api/trpc/project.createProject",
        "https://flow.google.com/project/11111111-2222-3333-4444-555555555555",
        "https://flow.google.com/_/LabsAppUi/data/batchexecute",
        "https://lh3.googleusercontent.com/a/avatar-photo",
        "https://lh3.google.com/asb/AG84x9QkLmNoPqRsTuVwXyZ012345",
        "http://flow-content.google/image/abc?Signature=XYZ12345",
        "https://evil.com/image/abc?Signature=XYZ12345",
        "https://flow-content.google.evil.com/image/abc?Signature=XYZ12345",
        "https://evil.com\\@flow-content.google/image/abc?Signature=XYZ12345",
        "https://flow-content.google/image/abc?Signature=",
        "https://lh3.googleusercontent.com/asb/",
        "https://lh3.googleusercontent.com/asb/=s0",
    ],
)
def test_corrupt_signed_image_url_ignores_non_image_or_untrusted_urls(
    tmp_path: Path, url: str
) -> None:
    hook = _load_hook(tmp_path)
    assert hook.corrupt_signed_image_url(url) is None
    assert hook.extract_signed_image_secret(url) is None


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (400, ("WireFormatError", "https://gflow-cli.dev/errors/wire-format", 7)),
        (401, ("AuthExpiredError", "https://gflow-cli.dev/errors/auth-expired", 3)),
        (403, ("WafRejectionError", "https://gflow-cli.dev/errors/waf-rejection", 10)),
        (404, ("WireFormatError", "https://gflow-cli.dev/errors/wire-format", 7)),
        (429, ("RateLimitError", "https://gflow-cli.dev/errors/rate-limit", 4)),
        (503, ("NetworkError", "https://gflow-cli.dev/errors/network", 6)),
    ],
)
def test_expected_error_for_status_matches_download_image_mapping(
    status: int, expected: tuple[str, str, int]
) -> None:
    assert expected_error_for_status(status) == expected


def test_hook_wrapper_refusal_and_lost_connection_keep_secret_off_side_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hook = _load_hook(tmp_path)
    url = "https://flow-content.google/image/abc?Expires=1&Signature=FAKE_LIVE_SIG_987654"
    secret = "FAKE_LIVE_SIG_987654"

    # 1. Refusal mode: passes corrupted URL to real get, records status only.
    side_refusal = tmp_path / "refusal.json"
    seen: list[tuple[str, dict[str, Any]]] = []

    class _FakeResp:
        status = 403

    async def fake_refusal_get(_self: Any, target: str, *args: Any, **kwargs: Any) -> Any:
        seen.append((target, kwargs))
        return _FakeResp()

    with _SecretReceiver() as receiver:
        monkeypatch.setenv("GFLOW_E2E_DOWNLOAD_HOOK_MODE", "refusal")
        monkeypatch.setenv("GFLOW_E2E_DOWNLOAD_HOOK_SIDE", str(side_refusal))
        monkeypatch.setenv("GFLOW_E2E_DOWNLOAD_HOOK_PORT", str(receiver.port))
        wrapped = hook.make_wrapped_get(fake_refusal_get)
        resp = asyncio.run(wrapped(None, url, max_redirects=2, timeout=120_000))

    assert resp.status == 403
    assert len(seen) == 1
    assert seen[0][0] != url
    assert secret not in seen[0][0]
    side_text = side_refusal.read_text(encoding="utf-8")
    assert secret not in side_text
    side_data = json.loads(side_text)
    assert side_data["fired"] is True
    assert side_data["status"] == 403
    assert receiver.has_secret is True

    # 2. Lost-connection mode: passes timeout=1, records boolean only, sends secret in memory.
    side_lost = tmp_path / "lost.json"
    lost_seen: list[tuple[str, dict[str, Any]]] = []

    async def fake_lost_get(_self: Any, target: str, *args: Any, **kwargs: Any) -> Any:
        lost_seen.append((target, kwargs))
        raise TimeoutError(f"APIRequestContext.get: Timeout 1ms exceeded.\n  GET {target}")

    with _SecretReceiver() as receiver:
        monkeypatch.setenv("GFLOW_E2E_DOWNLOAD_HOOK_MODE", "lost_connection")
        monkeypatch.setenv("GFLOW_E2E_DOWNLOAD_HOOK_SIDE", str(side_lost))
        monkeypatch.setenv("GFLOW_E2E_DOWNLOAD_HOOK_PORT", str(receiver.port))
        wrapped = hook.make_wrapped_get(fake_lost_get)
        with pytest.raises(TimeoutError):
            asyncio.run(wrapped(None, url, max_redirects=2, timeout=120_000))

    assert len(lost_seen) == 1
    assert lost_seen[0][0] == url
    assert lost_seen[0][1]["timeout"] == 1
    lost_text = side_lost.read_text(encoding="utf-8")
    assert secret not in lost_text
    lost_data = json.loads(lost_text)
    assert lost_data["fired"] is True
    assert lost_data["engine_quoted_signature"] is True
    assert receiver.has_secret is True


def test_sitecustomize_auto_installs_in_child_subprocess(tmp_path: Path) -> None:
    hook_dir = tmp_path / "hook"
    write_hook(hook_dir)
    existing = os.environ.get("PYTHONPATH", "")
    pythonpath = os.pathsep.join([str(hook_dir), *([existing] if existing else [])])
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONPATH": pythonpath,
        "GFLOW_E2E_DOWNLOAD_HOOK_MODE": "refusal",
        "GFLOW_E2E_DOWNLOAD_HOOK_SIDE": str(tmp_path / "side.json"),
    }
    probe = (
        "from playwright.async_api._generated import APIRequestContext; "
        "print(getattr(APIRequestContext.get, '__gflow_e2e_hook__', False))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        check=True,
        env=env,
        timeout=60,
    )
    assert proc.stdout.strip() == "True"
