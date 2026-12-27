"""Child-process Playwright hook and in-memory secret receiver (#2275, #2276).

Copied into a temp dir as ``sitecustomize.py`` on the child's ``PYTHONPATH`` (stdlib only).
Intercepts ``APIRequestContext.get`` only for signed Google image/clip URLs and never
writes a URL or signature to disk.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
import threading
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit, urlunsplit

_SIGNATURE_KEYS = frozenset({"signature", "x-goog-signature"})


def _corrupt_token(token: str) -> str:
    n = min(len(token), 8)
    alt = "BBBBBBBB"[:n] if token[-n:] == "AAAAAAAA"[:n] else "AAAAAAAA"[:n]
    return token[:-n] + alt


def corrupt_signed_media_url(url: str) -> tuple[str, str] | None:
    """Return ``(corrupted_url, secret)`` for a signed Google image/clip URL, else ``None``."""
    if not isinstance(url, str) or "\\" in url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not (
        host in {"flow-content.google", "flow.google.com"}
        or host.endswith((".google", ".googleapis.com", ".googleusercontent.com"))
    ):
        return None

    if parts.query:
        segments = parts.query.split("&")
        for idx, segment in enumerate(segments):
            key, sep, value = segment.partition("=")
            if sep and key.lower() in _SIGNATURE_KEYS and value:
                segments[idx] = f"{key}={_corrupt_token(value)}"
                mutated = urlunsplit(
                    (parts.scheme, parts.netloc, parts.path, "&".join(segments), parts.fragment)
                )
                return (mutated, value)

    if parts.path.startswith("/asb/") and (
        host in {"lh3.googleusercontent.com", "flow.google.com", "flow-content.google"}
        or host.endswith(".google")
    ):
        head, slash, tail = parts.path[len("/asb/") :].partition("/")
        token, eq, spec = head.partition("=")
        if token:
            new_path = f"/asb/{_corrupt_token(token)}{eq}{spec}{slash}{tail}"
            mutated = urlunsplit(
                (parts.scheme, parts.netloc, new_path, parts.query, parts.fragment)
            )
            return (mutated, token)

    return None


class SecretReceiver:
    """In-memory loopback receiver so the signature never touches disk or failure dumps."""

    def __init__(self) -> None:
        self._server = socket.create_server(("127.0.0.1", 0))
        self._server.settimeout(0.2)
        self.port: int = int(self._server.getsockname()[1])
        self._stop = threading.Event()
        self._secret = ""
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self) -> SecretReceiver:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        with contextlib.suppress(OSError):
            self._server.close()
        self._thread.join(timeout=2.0)

    def __repr__(self) -> str:
        return f"SecretReceiver(port={self.port}, received={bool(self._secret)})"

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

    def in_text(self, text: str) -> bool:
        return any(n in text for n in self._needles())

    def in_bytes(self, data: bytes) -> bool:
        return any(n.encode("utf-8") in data for n in self._needles())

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


def install_sitecustomize(hook_dir: Path) -> Path:
    """Copy this module to ``hook_dir / 'sitecustomize.py'`` for child ``PYTHONPATH``."""
    hook_dir.mkdir(parents=True, exist_ok=True)
    target = hook_dir / "sitecustomize.py"
    shutil.copyfile(Path(__file__), target)
    return target


def make_wrapped_get(real_get: Any) -> Any:
    """Wrap ``APIRequestContext.get`` according to ``GFLOW_E2E_DOWNLOAD_HOOK_MODE``."""
    mode = os.environ.get("GFLOW_E2E_DOWNLOAD_HOOK_MODE", "").strip()
    side_raw = os.environ.get("GFLOW_E2E_DOWNLOAD_HOOK_SIDE", "").strip()
    port = int(os.environ.get("GFLOW_E2E_DOWNLOAD_HOOK_PORT", "0") or "0")
    sent = False

    def _send_secret(secret: str) -> None:
        nonlocal sent
        if sent or port <= 0:
            return
        sent = True
        with socket.create_connection(("127.0.0.1", port), timeout=5.0) as sock:
            sock.sendall(secret.encode("utf-8"))

    def _write_side(payload: dict[str, Any]) -> None:
        if side_raw:
            Path(side_raw).write_text(json.dumps(payload), encoding="utf-8")

    async def _wrapped_get(self: Any, url: Any, *args: Any, **kwargs: Any) -> Any:
        found = corrupt_signed_media_url(str(url))
        if found is None or mode not in {"refusal", "lost_connection"}:
            return await real_get(self, url, *args, **kwargs)
        corrupted_url, secret = found
        _send_secret(secret[:-8])  # the part a refused request still carries unchanged

        if mode == "refusal":
            resp = await real_get(self, corrupted_url, *args, **kwargs)
            _write_side({"fired": True, "status": int(resp.status)})
            return resp

        # gflow's engine guard drops the link from the message. Without it the engine's own text
        # reaches the code under test, which must not pass it on either.
        import inspect

        from playwright._impl import connection

        connection.format_call_log = inspect.unwrap(connection.format_call_log)

        # Too short a timeout expires before the engine names the link; too long gets an answer.
        for timeout_ms in (1, 2, 4, 8, 12, 16, 24, 32):
            try:
                await real_get(self, url, *args, **{**kwargs, "timeout": timeout_ms})
            except Exception as exc:
                if secret in str(exc):
                    _write_side({"fired": True, "engine_quoted_signature": True})
                    raise
        _write_side({"fired": True, "engine_quoted_signature": False})
        raise AssertionError("the engine never quoted the link")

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
        if ctx_cls is not None and not getattr(ctx_cls.get, "__gflow_e2e_hook__", False):
            ctx_cls.get = make_wrapped_get(ctx_cls.get)


_install()
