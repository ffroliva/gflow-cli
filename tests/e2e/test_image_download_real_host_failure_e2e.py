"""Live e2e: real-host image download refusal (#2275) and lost connection (#2276).

Measures both fixes against Google Flow's real image host for zero Veo credits (image
generation uses daily quota only), across both the CLI (``gflow image t2i --json``) and
MCP stdio (``gflow_generate_image``) doors:

* **Refusal (#2275):** a ``sitecustomize`` hook on the child's ``PYTHONPATH`` wraps
  Playwright's ``APIRequestContext.get`` for signed image URLs on trusted Flow hosts
  (matching ``gflow_cli.api._flow_generation._validate_fife_url``), corrupts the
  signature or ``/asb/`` token, and passes the mutated URL to the real ``get`` so
  Google's real host answers its own 4xx. The hook writes the answered HTTP status
  (never the URL or signature) to a side file; the test asserts the host answered
  ``>= 400`` and that gflow reports the matching exit code and error type with
  ``retryable: false``, ``charged: maybe``, ``next_action: reconcile``, and advice to
  save the image from the Flow project.
* **Lost connection (#2276):** the hook calls the real ``get`` with ``timeout=1`` (1 ms)
  so Playwright's real engine raises its own timeout error whose message quotes the
  signed link. The hook records only a boolean in the side file proving the engine text
  contained the link's signature, and hands the signature to the parent solely in memory
  over loopback TCP (never written to disk). The test asserts a typed ``NetworkError``
  (exit 6, ``retryable: false``, ``charged: maybe``, ``next_action: reconcile``) and
  that neither stdout, stderr, the MCP reply, nor any file written under
  ``GFLOW_CLI_HOME`` ``logs/`` or ``incidents/`` (nor the side file or test DB) contains
  the signature.

Opt in with::

    GFLOW_CLI_E2E_PROFILE=<profile-name> uv run --no-sync pytest -m "e2e and e2e_image" -v \\
        tests/e2e/test_image_download_real_host_failure_e2e.py

Optionally set ``GFLOW_CLI_E2E_PROJECT=<project-id>`` to generate into an existing Flow
project instead of creating a scratch project.
"""

from __future__ import annotations

import contextlib
import json
import os
import socket
import subprocess
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from gflow_cli import paths
from tests.e2e._redacted_env import RedactedEnv
from tests.e2e.conftest import skip_if_model_access_denied

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_image]

_MODEL = "nano2"
_ASPECT = "1:1"
_PROMPT = "a ceramic teacup on a plain wooden table, soft daylight"
_TIMEOUT_S = 300.0

_HOOK_SCRIPT = '''"""Child-process Playwright hook for real-host image download failure e2e."""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

_LH3_HOST = "lh3.googleusercontent.com"
_MIGRATED_FLOW_HOST = "flow.google.com"
_SIGNATURE_KEYS = frozenset({"signature", "x-goog-signature"})
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def _is_trusted_fife_host(url: str) -> bool:
    if not isinstance(url, str) or "\\\\" in url:
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme != "https":
        return False
    host = (parts.hostname or "").lower()
    lh3_asb = host == _LH3_HOST and parts.path.startswith("/asb/")
    return (
        host == "flow-content.google"
        or host.endswith(".google")
        or host == _MIGRATED_FLOW_HOST
        or lh3_asb
    )


def _corrupt_token(token: str) -> str:
    chars = list(token)
    alnum_positions: list[int] = []
    other_positions: list[int] = []
    i = 0
    while i < len(chars):
        if (
            chars[i] == "%"
            and i + 2 < len(chars)
            and chars[i + 1] in _HEX_DIGITS
            and chars[i + 2] in _HEX_DIGITS
        ):
            i += 3
            continue
        if chars[i].isascii() and chars[i].isalnum():
            alnum_positions.append(i)
        else:
            other_positions.append(i)
        i += 1

    if alnum_positions:
        targets = list(dict.fromkeys([*alnum_positions[:4], *alnum_positions[-4:]]))
        for idx in targets:
            chars[idx] = "b" if chars[idx] == "a" else "a"
        return "".join(chars)

    if other_positions:
        idx = other_positions[0]
        chars[idx] = "b" if chars[idx] == "a" else "a"
        return "".join(chars)

    if len(chars) >= 3 and chars[-3] == "%":
        chars[-1] = "1" if chars[-1] == "0" else "0"
        return "".join(chars)

    return "b" if token == "a" else "a"


def corrupt_signed_image_url(url: str) -> tuple[str, str] | None:
    """Return ``(corrupted_url, secret)`` for a trusted signed image URL, else ``None``.

    Matches the trusted hosts of ``gflow_cli.api._flow_generation._validate_fife_url`` and
    restricts interception to signed image URLs (``Signature=``/``X-Goog-Signature=`` query
    parameters or ``/asb/<token>`` paths) so auth, session, and tRPC GETs pass untouched.
    """
    if not _is_trusted_fife_host(url):
        return None
    parts = urlsplit(url)

    if parts.query:
        segments = parts.query.split("&")
        for idx, segment in enumerate(segments):
            if "=" not in segment:
                continue
            key, value = segment.split("=", 1)
            if key.lower() in _SIGNATURE_KEYS and value:
                corrupted = _corrupt_token(value)
                segments[idx] = f"{key}={corrupted}"
                new_url = urlunsplit(
                    (parts.scheme, parts.netloc, parts.path, "&".join(segments), parts.fragment)
                )
                return (new_url, value)

    if parts.path.startswith("/asb/"):
        rest = parts.path[len("/asb/") :]
        head, slash, tail_path = rest.partition("/")
        token, eq, spec = head.partition("=")
        if token:
            corrupted_token = _corrupt_token(token)
            new_path = f"/asb/{corrupted_token}{eq}{spec}{slash}{tail_path}"
            new_url = urlunsplit(
                (parts.scheme, parts.netloc, new_path, parts.query, parts.fragment)
            )
            return (new_url, token)

    return None


def extract_signed_image_secret(url: str) -> str | None:
    """Return the signed signature or ``/asb/`` token for a trusted image URL, else ``None``."""
    found = corrupt_signed_image_url(url)
    return found[1] if found is not None else None


def make_wrapped_get(real_get: Any) -> Any:
    """Wrap ``APIRequestContext.get`` according to ``GFLOW_E2E_DOWNLOAD_HOOK_MODE``."""
    mode = os.environ.get("GFLOW_E2E_DOWNLOAD_HOOK_MODE", "").strip()
    side_path_raw = os.environ.get("GFLOW_E2E_DOWNLOAD_HOOK_SIDE", "").strip()
    port = int(os.environ.get("GFLOW_E2E_DOWNLOAD_HOOK_PORT", "0") or "0")
    state: dict[str, Any] = {"attempts": 0, "quoted": False, "sent": False}

    def _send_secret(secret: str) -> None:
        if state["sent"] or port <= 0:
            return
        state["sent"] = True
        with socket.create_connection(("127.0.0.1", port), timeout=5.0) as sock:
            sock.sendall(secret.encode("utf-8"))

    def _record_side(payload: dict[str, Any]) -> None:
        if not side_path_raw:
            return
        Path(side_path_raw).write_text(json.dumps(payload), encoding="utf-8")

    async def _wrapped_get(self: Any, url: Any, *args: Any, **kwargs: Any) -> Any:
        raw_url = str(url)
        if mode == "refusal":
            corrupted = corrupt_signed_image_url(raw_url)
            if corrupted is None:
                return await real_get(self, url, *args, **kwargs)
            corrupted_url, secret = corrupted
            _send_secret(secret)
            resp = await real_get(self, corrupted_url, *args, **kwargs)
            state["attempts"] += 1
            _record_side(
                {
                    "fired": True,
                    "mode": "refusal",
                    "status": int(resp.status),
                    "attempts": state["attempts"],
                }
            )
            return resp

        if mode == "lost_connection":
            secret = extract_signed_image_secret(raw_url)
            if secret is None:
                return await real_get(self, url, *args, **kwargs)
            _send_secret(secret)
            timed_kwargs = dict(kwargs)
            timed_kwargs["timeout"] = 1
            state["attempts"] += 1
            try:
                resp = await real_get(self, url, *args, **timed_kwargs)
            except Exception as exc:
                state["quoted"] = bool(state["quoted"] or (secret in str(exc)))
                _record_side(
                    {
                        "fired": True,
                        "mode": "lost_connection",
                        "attempts": state["attempts"],
                        "engine_quoted_signature": state["quoted"],
                        "engine_error_class": type(exc).__name__,
                    }
                )
                raise
            _record_side(
                {
                    "fired": True,
                    "mode": "lost_connection",
                    "attempts": state["attempts"],
                    "engine_quoted_signature": False,
                    "unexpected_status": int(resp.status),
                }
            )
            return resp

        return await real_get(self, url, *args, **kwargs)

    _wrapped_get.__gflow_e2e_hook__ = True  # type: ignore[attr-defined]
    return _wrapped_get


def _install() -> None:
    if os.environ.get("GFLOW_E2E_DOWNLOAD_HOOK_MODE", "").strip() not in {
        "refusal",
        "lost_connection",
    }:
        return
    for mod_name in ("playwright.async_api._generated", "patchright.async_api._generated"):
        try:
            mod = __import__(mod_name, fromlist=["APIRequestContext"])
        except ImportError:
            continue
        ctx_cls = getattr(mod, "APIRequestContext", None)
        if ctx_cls is None:
            continue
        real_get = ctx_cls.get
        if not getattr(real_get, "__gflow_e2e_hook__", False):
            ctx_cls.get = make_wrapped_get(real_get)


_install()
'''


def write_hook(hook_dir: Path) -> Path:
    """Write ``sitecustomize.py`` into ``hook_dir`` and return its path."""
    hook_dir.mkdir(parents=True, exist_ok=True)
    path = hook_dir / "sitecustomize.py"
    path.write_text(_HOOK_SCRIPT, encoding="utf-8")
    return path


def expected_error_for_status(status: int) -> tuple[str, str, int]:
    """Expected ``(class_name, problem_type, legacy_exit_code)`` from ``download_image``."""
    if status == 401:
        return ("AuthExpiredError", "https://gflow-cli.dev/errors/auth-expired", 3)
    if status == 403:
        return ("WafRejectionError", "https://gflow-cli.dev/errors/waf-rejection", 10)
    if status == 429:
        return ("RateLimitError", "https://gflow-cli.dev/errors/rate-limit", 4)
    if 400 <= status < 500:
        return ("WireFormatError", "https://gflow-cli.dev/errors/wire-format", 7)
    return ("NetworkError", "https://gflow-cli.dev/errors/network", 6)


class _SecretReceiver:
    """In-memory loopback receiver so the child hands back the signature without touching disk."""

    def __init__(self) -> None:
        self._server = socket.create_server(("127.0.0.1", 0))
        self._server.settimeout(0.2)
        self.port: int = int(self._server.getsockname()[1])
        self._stop = threading.Event()
        self._secret: str = ""
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self) -> _SecretReceiver:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        with contextlib.suppress(OSError):
            self._server.close()
        self._thread.join(timeout=2.0)

    def __repr__(self) -> str:
        # Never expose the secret in pytest failure/local dumps.
        return f"_SecretReceiver(port={self.port}, received={bool(self._secret)})"

    @property
    def has_secret(self) -> bool:
        return bool(self._secret)

    def _needles(self) -> tuple[str, ...]:
        if not self._secret:
            return ()
        decoded = unquote(self._secret)
        if decoded != self._secret and len(decoded) >= 8:
            return (self._secret, decoded)
        return (self._secret,)

    def appears_in_text(self, text: str) -> bool:
        return any(needle in text for needle in self._needles())

    def appears_in_bytes(self, data: bytes) -> bool:
        return any(needle.encode("utf-8") in data for needle in self._needles())

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with conn:
                chunks: list[bytes] = []
                while chunk := conn.recv(4096):
                    chunks.append(chunk)
                if chunks and not self._secret:
                    self._secret = b"".join(chunks).decode("utf-8", errors="replace").strip()


def _home_dir(env: RedactedEnv) -> Path:
    raw = env.get("GFLOW_CLI_HOME", "").strip()
    return Path(raw) if raw else paths.default_home()


def _snapshot_files(roots: Sequence[Path]) -> dict[Path, tuple[int, int]]:
    snap: dict[Path, tuple[int, int]] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            with contextlib.suppress(OSError):
                st = path.stat()
                snap[path] = (st.st_mtime_ns, st.st_size)
    return snap


def _written_files(roots: Sequence[Path], before: dict[Path, tuple[int, int]]) -> list[Path]:
    after = _snapshot_files(roots)
    return sorted(path for path, meta in after.items() if before.get(path) != meta)


def _assert_secret_absent(
    receiver: _SecretReceiver,
    *,
    stdout: str = "",
    stderr: str = "",
    mcp_reply: str = "",
    files: Sequence[Path] = (),
) -> None:
    """Assert the in-memory signature is absent everywhere, without ever printing it."""
    if not receiver.has_secret:
        return
    if receiver.appears_in_text(stdout):
        pytest.fail("signed link signature appeared in stdout", pytrace=False)
    if receiver.appears_in_text(stderr):
        pytest.fail("signed link signature appeared in stderr", pytrace=False)
    if receiver.appears_in_text(mcp_reply):
        pytest.fail("signed link signature appeared in MCP reply", pytrace=False)
    leaked: list[str] = []
    for path in files:
        if not path.is_file():
            continue
        with contextlib.suppress(OSError):
            if receiver.appears_in_bytes(path.read_bytes()):
                leaked.append(path.name)
    if leaked:
        pytest.fail(
            f"signed link signature appeared in written file(s): {', '.join(leaked)}",
            pytrace=False,
        )


def _hooked_env(
    e2e_env: RedactedEnv,
    tmp_path: Path,
    *,
    mode: str,
    side_file: Path,
    receiver: _SecretReceiver,
) -> RedactedEnv:
    hook_dir = tmp_path / "hook"
    write_hook(hook_dir)
    existing = e2e_env.get("PYTHONPATH", "")
    pythonpath = os.pathsep.join([str(hook_dir), *([existing] if existing else [])])
    return e2e_env | {
        "PYTHONPATH": pythonpath,
        "GFLOW_E2E_DOWNLOAD_HOOK_MODE": mode,
        "GFLOW_E2E_DOWNLOAD_HOOK_SIDE": str(side_file),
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


def _read_side(side_file: Path) -> dict[str, Any]:
    assert side_file.is_file(), "download hook never fired (side file missing)"
    data = dict(json.loads(side_file.read_text(encoding="utf-8")))
    assert data.get("fired") is True, f"download hook did not fire: {data}"
    return data


def _db_files(env: RedactedEnv) -> list[Path]:
    db = Path(env["GFLOW_CLI_DB_PATH"])
    return [p for p in db.parent.glob(f"{db.name}*") if p.is_file()]


def _assert_download_error_contract(
    *,
    mode: str,
    side: dict[str, Any],
    error: dict[str, Any],
    cli_exit_code: int | None,
) -> None:
    if mode == "refusal":
        status = side.get("status")
        assert isinstance(status, int) and status >= 400, f"real host did not refuse: {side}"
        expected_class, expected_type, expected_legacy_exit = expected_error_for_status(status)
    else:
        assert side.get("engine_quoted_signature") is True, (
            f"control failed: real engine error did not quote the link signature: {side}"
        )
        expected_class, expected_type, expected_legacy_exit = (
            "NetworkError",
            "https://gflow-cli.dev/errors/network",
            6,
        )

    assert error.get("type") == expected_type, error.get("type")
    assert error.get("exit_code_legacy") == expected_legacy_exit, error.get("exit_code_legacy")
    if cli_exit_code is not None:
        assert cli_exit_code == error.get("exit_code"), (cli_exit_code, error.get("exit_code"))
        assert error.get("class") == expected_class, error.get("class")
    assert error.get("retryable") is False, error.get("retryable")
    assert error.get("charged") == "maybe", error.get("charged")
    assert error.get("next_action") == "reconcile", error.get("next_action")
    remediation = str(error.get("remediation") or "")
    assert "save it from there" in remediation, remediation
    assert "again makes a new one" in remediation, remediation


@pytest.mark.parametrize("mode", ["refusal", "lost_connection"])
def test_cli_image_download_real_host_failure(
    mode: str, e2e_env: RedactedEnv, tmp_path: Path
) -> None:
    """CLI ``image t2i --json`` against Google's real image host (#2275, #2276)."""
    side_file = tmp_path / f"side_{mode}.json"
    home = _home_dir(e2e_env)
    watch_roots = (home / "logs", home / "incidents")
    before = _snapshot_files(watch_roots)
    project = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip()

    cmd = [
        sys.executable,
        "-m",
        "gflow_cli",
        "image",
        "t2i",
        _PROMPT,
        "--model",
        _MODEL,
        "--aspect",
        _ASPECT,
        "--count",
        "1",
        "--json",
    ]
    if project:
        cmd.extend(["--project", project])

    stdout = ""
    stderr = ""
    returncode = -1
    with _SecretReceiver() as receiver:
        hooked = _hooked_env(e2e_env, tmp_path, mode=mode, side_file=side_file, receiver=receiver)
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=False,
                env=hooked,
                timeout=int(_TIMEOUT_S),
            )
            stdout = proc.stdout or ""
            stderr = proc.stderr or ""
            returncode = proc.returncode
        finally:
            written = [*_written_files(watch_roots, before), side_file, *_db_files(e2e_env)]
            _assert_secret_absent(receiver, stdout=stdout, stderr=stderr, files=written)

        if not side_file.is_file():
            skip_if_model_access_denied(stdout + stderr, _MODEL)

        side = _read_side(side_file)
        assert receiver.has_secret is True, "hook did not capture a link signature in memory"

    payload = _parse_cli_json(stdout)
    assert payload.get("status") == "fail", payload.get("status")
    error = dict(payload["error"])
    _assert_download_error_contract(mode=mode, side=side, error=error, cli_exit_code=returncode)
    out_dir = Path(e2e_env["GFLOW_CLI_OUTPUT_DIR"])
    assert not list(out_dir.rglob("*.png")) and not list(out_dir.rglob("*.jpg"))


@pytest.mark.parametrize("mode", ["refusal", "lost_connection"])
async def test_mcp_image_download_real_host_failure(
    mode: str, e2e_env: RedactedEnv, tmp_path: Path
) -> None:
    """MCP ``gflow_generate_image`` stdio twin against Google's real image host (#2275, #2276)."""
    side_file = tmp_path / f"side_mcp_{mode}.json"
    errlog = tmp_path / f"mcp_{mode}.stderr"
    home = _home_dir(e2e_env)
    watch_roots = (home / "logs", home / "incidents")
    before = _snapshot_files(watch_roots)
    project = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip()

    tool_args: dict[str, Any] = {
        "prompt": _PROMPT,
        "model": _MODEL,
        "aspect": _ASPECT,
        "count": 1,
        "profile": e2e_env["GFLOW_CLI_PROFILE"],
        "wait": True,
    }
    if project:
        tool_args["project"] = project

    raw_reply = ""
    payload: dict[str, Any] = {}
    with _SecretReceiver() as receiver:
        hooked = _hooked_env(e2e_env, tmp_path, mode=mode, side_file=side_file, receiver=receiver)
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "gflow_cli", "mcp", "run"],
            cwd=tmp_path,
            env=hooked,
        )
        try:
            with errlog.open("w", encoding="utf-8") as stderr_fh:
                async with (
                    stdio_client(params, errlog=stderr_fh) as (reader, writer),
                    ClientSession(reader, writer) as session,
                ):
                    await session.initialize()
                    result = await session.call_tool(
                        "gflow_generate_image",
                        tool_args,
                        read_timeout_seconds=_TIMEOUT_S,
                    )
                    structured = getattr(result, "structured_content", None)
                    content_text = "\n".join(
                        str(getattr(item, "text", "")) for item in getattr(result, "content", ())
                    )
                    if structured is not None:
                        payload = dict(structured)
                        raw_reply = json.dumps(payload) + "\n" + content_text
                    else:
                        raw_reply = content_text
                        payload = dict(json.loads(content_text))
        finally:
            stderr_text = (
                errlog.read_text(encoding="utf-8", errors="replace") if errlog.is_file() else ""
            )
            written = [*_written_files(watch_roots, before), side_file, *_db_files(e2e_env)]
            _assert_secret_absent(receiver, stderr=stderr_text, mcp_reply=raw_reply, files=written)

        if not side_file.is_file():
            skip_if_model_access_denied(raw_reply + stderr_text, _MODEL)

        side = _read_side(side_file)
        assert receiver.has_secret is True, "hook did not capture a link signature in memory"

    assert payload.get("status") == "failed", payload.get("status")
    assert payload.get("flow_media_id"), "MCP failure must carry flow_media_id"
    error = dict(payload["error"])
    _assert_download_error_contract(mode=mode, side=side, error=error, cli_exit_code=None)
    out_dir = Path(e2e_env["GFLOW_CLI_OUTPUT_DIR"])
    assert not list(out_dir.rglob("*.png")) and not list(out_dir.rglob("*.jpg"))
