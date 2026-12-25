"""Live e2e: real-host image refusal (#2275) and clip lost-connection (#2276).

All four cases spend zero Veo credits:
* #2275: CLI ``image t2i --json`` and MCP ``gflow_generate_image`` with corrupted signed URL.
* #2276: CLI ``data download <clip> --json`` and MCP ``gflow_download_media`` on an existing
  clip (disposable catalog copy, empty output dir) with very short Playwright timeout in
  ``get_signed_media``.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from gflow_cli import paths
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.data.queries import list_videos
from tests.e2e._download_failure_hook import SecretReceiver, install_sitecustomize
from tests.e2e._redacted_env import RedactedEnv
from tests.e2e.conftest import skip_if_model_access_denied

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_image]

_MODEL = "nano2"
_PROMPT = "a ceramic teacup on a plain wooden table, soft daylight"
_TIMEOUT_S = 300.0


def _expected_refusal(status: int) -> tuple[str, str, int]:
    if status == 401:
        return ("AuthExpiredError", "https://gflow-cli.dev/errors/auth-expired", 3)
    if status == 403:
        return ("WafRejectionError", "https://gflow-cli.dev/errors/waf-rejection", 10)
    if status == 429:
        return ("RateLimitError", "https://gflow-cli.dev/errors/rate-limit", 4)
    if 400 <= status < 500:
        return ("WireFormatError", "https://gflow-cli.dev/errors/wire-format", 7)
    return ("NetworkError", "https://gflow-cli.dev/errors/network", 6)


def _home_dir(env: RedactedEnv) -> Path:
    raw = env.get("GFLOW_CLI_HOME", "").strip()
    return Path(raw) if raw else paths.default_home()


def _snapshot(roots: Sequence[Path]) -> dict[Path, tuple[int, int]]:
    snap: dict[Path, tuple[int, int]] = {}
    for root in roots:
        for path in root.rglob("*") if root.is_dir() else ():
            if path.is_file():
                with contextlib.suppress(OSError):
                    st = path.stat()
                    snap[path] = (st.st_mtime_ns, st.st_size)
    return snap


def _db_files(env: RedactedEnv) -> list[Path]:
    db = Path(env["GFLOW_CLI_DB_PATH"])
    return [p for p in db.parent.glob(f"{db.name}*") if p.is_file()]


def _file_has_secret(receiver: SecretReceiver, path: Path) -> bool:
    try:
        return path.is_file() and receiver.in_bytes(path.read_bytes())
    except OSError:
        return False


def _assert_secret_absent(
    receiver: SecretReceiver,
    *,
    stdout: str = "",
    stderr: str = "",
    mcp_reply: str = "",
    files: Sequence[Path] = (),
) -> None:
    if not receiver.has_secret:
        return
    for label, text in (("stdout", stdout), ("stderr", stderr), ("MCP reply", mcp_reply)):
        if receiver.in_text(text):
            pytest.fail(f"signed link signature appeared in {label}", pytrace=False)
    leaked = [p.name for p in files if _file_has_secret(receiver, p)]
    if leaked:
        pytest.fail(
            f"signed link signature appeared in file(s): {', '.join(leaked)}", pytrace=False
        )


def _hooked_env(
    e2e_env: RedactedEnv, tmp_path: Path, *, mode: str, side: Path, receiver: SecretReceiver
) -> RedactedEnv:
    hook_dir = tmp_path / f"hook_{mode}"
    install_sitecustomize(hook_dir)
    existing = e2e_env.get("PYTHONPATH", "")
    return e2e_env | {
        "PYTHONPATH": os.pathsep.join([str(hook_dir), *([existing] if existing else [])]),
        "GFLOW_E2E_DOWNLOAD_HOOK_MODE": mode,
        "GFLOW_E2E_DOWNLOAD_HOOK_SIDE": str(side),
        "GFLOW_E2E_DOWNLOAD_HOOK_PORT": str(receiver.port),
        "GFLOW_CLI_LOG_FORMAT": "json",
        "GFLOW_CLI_LOG_LEVEL": "INFO",
        "GFLOW_CLI_INCIDENT_CAPTURE": "1",
        "GFLOW_CLI_TELEMETRY": "0",
        "GFLOW_CLI_UPDATE_CHECK": "0",
    }


def _parse_cli_json(stdout: str) -> dict[str, Any]:
    lines = stdout.splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith("{")]
    assert starts, f"no JSON object on stdout (len={len(stdout)})"
    return dict(json.loads("\n".join(lines[starts[-1] :])))


def _read_side(side: Path) -> dict[str, Any]:
    assert side.is_file(), "download hook never fired (side file missing)"
    data = dict(json.loads(side.read_text(encoding="utf-8")))
    assert data.get("fired") is True, f"download hook did not fire: {data}"
    return data


def _prepare_clip(
    e2e_env: RedactedEnv, e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> str:
    """Copy the real catalog into ``e2e_env``'s disposable DB and pick one video clip."""
    _ = e2e_profile_dir
    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)
    reset_settings()
    source_db = get_settings().resolved_db_path()
    profile = e2e_env["GFLOW_CLI_PROFILE"]
    if not source_db.is_file():
        pytest.skip(f"no catalog database for profile {profile!r}")
    dest_db = Path(e2e_env["GFLOW_CLI_DB_PATH"])
    with (
        contextlib.closing(sqlite3.connect(source_db)) as src,
        contextlib.closing(sqlite3.connect(dest_db)) as dst,
    ):
        src.backup(dst)
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(dest_db))
    reset_settings()
    rows = list_videos(db_path=dest_db, profile=profile, limit=200, offset=0)
    usable = [r for r in rows if r.project_id and r.status != "MEDIA_GENERATION_STATUS_FAILED"]
    if not usable:
        pytest.skip(f"no catalogued videos for profile {profile!r} to recover")
    out_dir = Path(e2e_env["GFLOW_CLI_OUTPUT_DIR"])
    assert not list(out_dir.iterdir()), "output dir must be empty so download hits network"
    return next((r.media_id for r in usable if r.copy_count == 0), usable[0].media_id)


def _run_cli(
    cmd: list[str],
    e2e_env: RedactedEnv,
    tmp_path: Path,
    *,
    mode: str,
    model_skip: str | None = None,
) -> tuple[int, str, dict[str, Any]]:
    side = tmp_path / f"side_cli_{mode}.json"
    roots = (_home_dir(e2e_env) / "logs", _home_dir(e2e_env) / "incidents")
    before = _snapshot(roots)
    stdout = stderr = ""
    rc = -1
    with SecretReceiver() as receiver:
        env = _hooked_env(e2e_env, tmp_path, mode=mode, side=side, receiver=receiver)
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "gflow_cli", *cmd],
                capture_output=True,
                text=True,
                check=False,
                env=env,
                timeout=int(_TIMEOUT_S),
            )
            stdout, stderr, rc = proc.stdout or "", proc.stderr or "", proc.returncode
        finally:
            written = [p for p, m in _snapshot(roots).items() if before.get(p) != m]
            _assert_secret_absent(
                receiver, stdout=stdout, stderr=stderr, files=[*written, side, *_db_files(e2e_env)]
            )
        if model_skip and not side.is_file():
            skip_if_model_access_denied(stdout + stderr, model_skip)
        data = _read_side(side)
        assert receiver.has_secret is True, "hook did not capture a signature in memory"
    return rc, stdout, data


async def _call_mcp(
    tool: str,
    args: dict[str, Any],
    e2e_env: RedactedEnv,
    tmp_path: Path,
    *,
    mode: str,
    model_skip: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    side = tmp_path / f"side_mcp_{mode}.json"
    errlog = tmp_path / f"mcp_{mode}.stderr"
    roots = (_home_dir(e2e_env) / "logs", _home_dir(e2e_env) / "incidents")
    before = _snapshot(roots)
    raw = ""
    payload: dict[str, Any] = {}
    with SecretReceiver() as receiver:
        env = _hooked_env(e2e_env, tmp_path, mode=mode, side=side, receiver=receiver)
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "gflow_cli", "mcp", "run"], cwd=tmp_path, env=env
        )
        try:
            with errlog.open("w", encoding="utf-8") as fh:
                async with (
                    stdio_client(params, errlog=fh) as (reader, writer),
                    ClientSession(reader, writer) as session,
                ):
                    await session.initialize()
                    res = await session.call_tool(tool, args, read_timeout_seconds=_TIMEOUT_S)
                    txt = "\n".join(
                        str(getattr(i, "text", "")) for i in getattr(res, "content", ())
                    )
                    st = getattr(res, "structured_content", None)
                    payload = dict(st) if st is not None else dict(json.loads(txt))
                    raw = (json.dumps(payload) + "\n" + txt) if st else txt
        finally:
            err = errlog.read_text(encoding="utf-8", errors="replace") if errlog.is_file() else ""
            written = [p for p, m in _snapshot(roots).items() if before.get(p) != m]
            _assert_secret_absent(
                receiver, stderr=err, mcp_reply=raw, files=[*written, side, *_db_files(e2e_env)]
            )
        if model_skip and not side.is_file():
            skip_if_model_access_denied(raw + err, model_skip)
        data = _read_side(side)
        assert receiver.has_secret is True, "hook did not capture a signature in memory"
    return payload, data


def _assert_refusal(side: dict[str, Any], error: dict[str, Any], cli_exit: int | None) -> None:
    status = side.get("status")
    assert isinstance(status, int) and status >= 400, f"real host did not refuse: {side}"
    cls_name, err_type, legacy_exit = _expected_refusal(status)
    assert error.get("type") == err_type and error.get("exit_code_legacy") == legacy_exit
    if cli_exit is not None:
        assert cli_exit == error.get("exit_code") and error.get("class") == cls_name
    assert error.get("retryable") is False
    assert error.get("charged") == "maybe" and error.get("next_action") == "reconcile"
    rem = str(error.get("remediation") or "")
    assert "save it from there" in rem and "again makes a new one" in rem


def _assert_clip_lost(
    side: dict[str, Any], error: dict[str, Any], clip_id: str, cli_exit: int | None
) -> None:
    assert side.get("engine_quoted_signature") is True, f"engine did not quote signature: {side}"
    assert error.get("type") == "https://gflow-cli.dev/errors/media-download"
    assert error.get("retryable") is True and error.get("charged") == "no"
    assert error.get("next_action") == "retry" and error.get("operation_id") == clip_id
    assert "Nothing was lost and nothing was billed" in str(error.get("remediation") or "")
    if cli_exit is not None:
        assert error.get("class") == "MediaDownloadError" and error.get("exit_code_legacy") == 6
        assert cli_exit == error.get("exit_code") and cli_exit in (6, 42)


def test_cli_image_download_refusal(e2e_env: RedactedEnv, tmp_path: Path) -> None:
    """CLI ``image t2i --json`` real-host 4xx refusal (#2275)."""
    cmd = ["image", "t2i", _PROMPT, "--model", _MODEL, "--aspect", "1:1", "--count", "1", "--json"]
    if project := os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip():
        cmd.extend(["--project", project])
    rc, stdout, side = _run_cli(cmd, e2e_env, tmp_path, mode="refusal", model_skip=_MODEL)
    payload = _parse_cli_json(stdout)
    assert payload.get("status") == "fail"
    _assert_refusal(side, dict(payload["error"]), cli_exit=rc)
    out = Path(e2e_env["GFLOW_CLI_OUTPUT_DIR"])
    assert not list(out.rglob("*.png")) and not list(out.rglob("*.jpg"))


async def test_mcp_image_download_refusal(e2e_env: RedactedEnv, tmp_path: Path) -> None:
    """MCP ``gflow_generate_image`` real-host 4xx refusal (#2275)."""
    args: dict[str, Any] = {
        "prompt": _PROMPT,
        "model": _MODEL,
        "aspect": "1:1",
        "count": 1,
        "profile": e2e_env["GFLOW_CLI_PROFILE"],
        "wait": True,
    }
    if project := os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip():
        args["project"] = project
    payload, side = await _call_mcp(
        "gflow_generate_image", args, e2e_env, tmp_path, mode="refusal", model_skip=_MODEL
    )
    assert payload.get("status") == "failed" and payload.get("flow_media_id")
    _assert_refusal(side, dict(payload["error"]), cli_exit=None)
    out = Path(e2e_env["GFLOW_CLI_OUTPUT_DIR"])
    assert not list(out.rglob("*.png")) and not list(out.rglob("*.jpg"))


def test_cli_clip_download_lost_connection(
    e2e_env: RedactedEnv, e2e_profile_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI ``data download <clip> --json`` lost connection in ``get_signed_media`` (#2276)."""
    clip_id = _prepare_clip(e2e_env, e2e_profile_dir, monkeypatch)
    cmd = ["data", "download", clip_id, "--profile", e2e_env["GFLOW_CLI_PROFILE"], "--json"]
    rc, stdout, side = _run_cli(cmd, e2e_env, tmp_path, mode="lost_connection")
    payload = _parse_cli_json(stdout)
    assert payload.get("status") == "fail"
    _assert_clip_lost(side, dict(payload["error"]), clip_id, cli_exit=rc)
    assert not list(Path(e2e_env["GFLOW_CLI_OUTPUT_DIR"]).rglob("*.mp4"))


async def test_mcp_clip_download_lost_connection(
    e2e_env: RedactedEnv, e2e_profile_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MCP ``gflow_download_media`` lost connection in ``get_signed_media`` (#2276)."""
    clip_id = _prepare_clip(e2e_env, e2e_profile_dir, monkeypatch)
    args = {"media_id": clip_id, "profile": e2e_env["GFLOW_CLI_PROFILE"]}
    payload, side = await _call_mcp(
        "gflow_download_media", args, e2e_env, tmp_path, mode="lost_connection"
    )
    assert payload.get("status") == "error"
    _assert_clip_lost(side, dict(payload["error"]), clip_id, cli_exit=None)
    assert not list(Path(e2e_env["GFLOW_CLI_OUTPUT_DIR"]).rglob("*.mp4"))
