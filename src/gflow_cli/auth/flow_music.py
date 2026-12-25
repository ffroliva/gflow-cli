"""Flow Music (www.flowmusic.app) interactive sign-in, storage and renewal (#1539).

Sign-in opens the profile's browser once so the account owner completes Google OAuth on
www.flowmusic.app. The Supabase session (access_token, refresh_token, expires_at) and the
site's public client apikey are saved inside the profile directory with owner-only
permissions (0600 on POSIX, owner-only DACL on Windows), omitting Google OAuth provider
tokens. Subsequent runs renew the session without a browser and atomically persist the
rotated refresh token.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import math
import os
import re
import secrets
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast
from urllib.parse import unquote, urljoin

import httpx
import structlog

from gflow_cli import winsec
from gflow_cli.auth.cookies import require_in_home
from gflow_cli.auth.internal_chromium import login_launch_kwargs
from gflow_cli.browser_manager import (
    channel_for_profile,
    configured_browser_binary,
    ensure_profile_engine_compatible,
    is_playwright_chrome_channel_available,
    raise_if_browser_missing,
    raise_if_sandbox_unavailable,
)
from gflow_cli.config import BrowserEngine, get_settings
from gflow_cli.errors import ConfigurationError, NetworkError, SecurityError, TransportTimeoutError
from gflow_cli.profile_lease import ProfileLease
from gflow_cli.services.run_lock import run_lock

log = structlog.get_logger(__name__)

FLOW_MUSIC_SITE = "https://www.flowmusic.app"
FLOW_MUSIC_SUPABASE = "https://sb.flowmusic.app"
SESSION_FILENAME = "flow_music_session.json"
_MAX_SESSION_BYTES = 64 * 1024
_DEFAULT_REFRESH_SKEW_S = 60
_HTTP_TIMEOUT = httpx.Timeout(connect=10.0, read=30.0, write=15.0, pool=10.0)
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}")
_LOGIN_HINT = "Run `gflow auth login --music` (with `--profile <name>` if needed) to sign in."


@dataclass(frozen=True)
class FlowMusicSession:
    """Supabase bearer session for www.flowmusic.app; tokens stay out of repr and logs."""

    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    apikey: str = field(repr=False)
    expires_at: int | None = None
    token_type: str = "bearer"  # noqa: S105 - OAuth2 token scheme name, not a secret

    def is_expired(
        self, *, now: float | None = None, skew_s: int = _DEFAULT_REFRESH_SKEW_S
    ) -> bool:
        if self.expires_at is None:
            return True
        current = time.time() if now is None else now
        return self.expires_at <= current + skew_s

    def to_record(self) -> dict[str, Any]:
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "apikey": self.apikey,
            "expires_at": self.expires_at,
            "token_type": self.token_type,
        }


def _session_path(profile_dir: Path) -> Path:
    return profile_dir / SESSION_FILENAME


def _open_owner_only(path: Path) -> int | None:
    if sys.platform == "win32":
        winsec.create_owner_only_file(str(path))
        return None
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)


def load_music_session(profile_dir: Path) -> FlowMusicSession | None:
    """Load the profile's stored Flow Music session, or ``None`` if absent/invalid."""
    require_in_home(profile_dir)
    target = _session_path(profile_dir)
    if target.is_symlink():
        raise SecurityError(f"Refusing to read symlinked Flow Music session file: {target}")
    if not target.is_file():
        return None
    try:
        if target.stat().st_size > _MAX_SESSION_BYTES:
            return None
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _parse_stored_session(raw)


def _parse_stored_session(raw: Any) -> FlowMusicSession | None:
    if not isinstance(raw, dict):
        return None
    data = cast(dict[str, Any], raw)
    access = data.get("access_token")
    refresh = data.get("refresh_token")
    apikey = data.get("apikey")
    if not (
        isinstance(access, str)
        and access
        and isinstance(refresh, str)
        and refresh
        and isinstance(apikey, str)
        and apikey
    ):
        return None
    expires_at = _whole(data.get("expires_at"))
    token_type = data.get("token_type")
    return FlowMusicSession(
        access_token=access,
        refresh_token=refresh,
        apikey=apikey,
        expires_at=expires_at,
        token_type=token_type if isinstance(token_type, str) and token_type else "bearer",
    )


def save_music_session(profile_dir: Path, session: FlowMusicSession) -> Path:
    """Persist *session* atomically inside *profile_dir* with owner-only permissions."""
    require_in_home(profile_dir)
    profile_dir.mkdir(parents=True, exist_ok=True)
    winsec.ensure_profile_hardened(profile_dir)
    target = _session_path(profile_dir)
    if target.is_symlink():
        raise SecurityError(f"Refusing to overwrite symlinked Flow Music session file: {target}")
    payload = json.dumps(session.to_record(), indent=2) + "\n"
    staging = profile_dir / f".{SESSION_FILENAME}.{secrets.token_hex(8)}.tmp"
    try:
        fd = _open_owner_only(staging)
        with open(staging if fd is None else fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(payload)
        os.replace(staging, target)
    except OSError as exc:
        raise ConfigurationError(
            f"Could not save Flow Music session to {target}.",
            charged="no",
            remediation_hint="Check directory permissions and free disk space.",
        ) from exc
    finally:
        with contextlib.suppress(OSError):
            staging.unlink(missing_ok=True)
    return target


def decode_supabase_value(raw: str) -> dict[str, Any] | None:
    """Decode one ``@supabase/ssr`` ``base64-`` cookie value or plain JSON session."""
    text = unquote(raw)
    if text.startswith("base64-"):
        body = text[len("base64-") :]
        try:
            text = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None
    try:
        data: Any = json.loads(text)
    except ValueError:
        return None
    if isinstance(data, list):
        items = cast(list[Any], data)
        if items and isinstance(items[0], str):
            refresh = items[1] if len(items) > 1 and isinstance(items[1], str) else None
            return {"access_token": items[0], "refresh_token": refresh}
    if isinstance(data, dict):
        mapping = cast(dict[str, Any], data)
        if isinstance(mapping.get("access_token"), str):
            return mapping
    return None


def decode_supabase_cookie_session(
    cookies: Sequence[Mapping[str, Any]],
    local_storage: Mapping[str, str] | None = None,
) -> dict[str, Any] | None:
    """Extract a Supabase session dict from ``flowmusic.app`` cookies or ``localStorage``."""
    if local_storage:
        for value in local_storage.values():
            session = decode_supabase_value(value)
            if session and session.get("refresh_token"):
                return session
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for cookie in cookies:
        domain = str(cookie.get("domain", ""))
        name = str(cookie.get("name", ""))
        host = domain.lstrip(".")
        ours = host == "flowmusic.app" or host.endswith(".flowmusic.app")
        if ours and "auth-token" in name:
            groups.setdefault(name.split(".")[0], []).append(cookie)
    for chunks in groups.values():
        ordered = sorted(chunks, key=lambda c: _chunk_sort_key(str(c.get("name", ""))))
        joined = "".join(str(c.get("value", "")) for c in ordered)
        session = decode_supabase_value(joined)
        if session and session.get("refresh_token"):
            return session
    return None


def _chunk_sort_key(name: str) -> tuple[int, str]:
    parts = name.rsplit(".", 1)
    if len(parts) == 2 and parts[1].isdigit():
        return (int(parts[1]), name)
    return (0, name)


def extract_public_apikey_from_bundle(
    transport: httpx.BaseTransport | None = None,
) -> str | None:
    """Find the public Supabase anon JWT paired with ``sb.flowmusic.app`` in site JS."""
    try:
        with httpx.Client(
            follow_redirects=True, timeout=_HTTP_TIMEOUT, transport=transport
        ) as client:
            html = client.get(f"{FLOW_MUSIC_SITE}/").text
            scripts = [
                urljoin(f"{FLOW_MUSIC_SITE}/", src)
                for src in re.findall(r'src="([^"]+\.js)"', html)
            ]
            for url in scripts[:40]:
                if "flowmusic" not in url:
                    continue
                text = client.get(url).text
                idx = text.find("sb.flowmusic.app")
                if idx == -1:
                    continue
                window = text[max(0, idx - 1500) : idx + 1500]
                if match := _JWT_RE.search(window):
                    return match.group(0)
    except httpx.HTTPError:
        return None
    return None


def ensure_valid_music_session(
    profile_dir: Path,
    *,
    transport: httpx.BaseTransport | None = None,
    skew_s: int = _DEFAULT_REFRESH_SKEW_S,
    force_refresh: bool = False,
) -> FlowMusicSession:
    """Return a non-expired Flow Music session, renewing without a browser if needed."""
    session = load_music_session(profile_dir)
    if session is None:
        raise ConfigurationError(
            "No Flow Music session is saved for this profile.",
            charged="no",
            remediation_hint=_LOGIN_HINT,
        )
    if not force_refresh and not session.is_expired(skew_s=skew_s):
        return session
    with run_lock(
        _session_path(profile_dir), f"flow-music refresh, pid {os.getpid()}", label="Flow Music"
    ):
        latest = load_music_session(profile_dir)
        if latest is None:
            raise ConfigurationError(
                "No Flow Music session is saved for this profile.",
                charged="no",
                remediation_hint=_LOGIN_HINT,
            )
        if not force_refresh and not latest.is_expired(skew_s=skew_s):
            return latest
        renewed = _refresh_session(latest, transport=transport)
        save_music_session(profile_dir, renewed)
        return renewed


def _refresh_session(
    session: FlowMusicSession, *, transport: httpx.BaseTransport | None = None
) -> FlowMusicSession:
    try:
        with httpx.Client(
            follow_redirects=False, timeout=_HTTP_TIMEOUT, transport=transport
        ) as client:
            reply = client.post(
                f"{FLOW_MUSIC_SUPABASE}/auth/v1/token",
                params={"grant_type": "refresh_token"},
                headers={"apikey": session.apikey},
                json={"refresh_token": session.refresh_token},
            )
    except httpx.TimeoutException as exc:
        raise TransportTimeoutError(
            "Flow Music session renewal timed out.",
            charged="no",
            remediation_hint="Check connectivity to sb.flowmusic.app and try again.",
        ) from exc
    except httpx.HTTPError as exc:
        raise NetworkError(
            "Flow Music session renewal could not reach sb.flowmusic.app.",
            charged="no",
            remediation_hint="Check your network connection and try again.",
        ) from exc
    return _parse_refresh_reply(reply, session)


def _parse_refresh_reply(reply: httpx.Response, previous: FlowMusicSession) -> FlowMusicSession:
    if reply.status_code >= 500:
        raise NetworkError(
            f"Flow Music session renewal failed (HTTP {reply.status_code}).",
            charged="no",
            remediation_hint="Retry in a moment.",
        )
    if reply.status_code >= 300:
        raise ConfigurationError(
            f"Flow Music session expired or was rejected (HTTP {reply.status_code}).",
            charged="no",
            remediation_hint=_LOGIN_HINT,
        )
    try:
        raw: Any = reply.json()
    except ValueError as exc:
        raise ConfigurationError(
            "Flow Music session renewal returned non-JSON data.",
            charged="no",
            remediation_hint=_LOGIN_HINT,
        ) from exc
    body = cast(dict[str, Any], raw) if isinstance(raw, dict) else {}
    access = body.get("access_token")
    if not isinstance(access, str) or not access:
        raise ConfigurationError(
            "Flow Music session renewal returned no access token.",
            charged="no",
            remediation_hint=_LOGIN_HINT,
        )
    refresh = body.get("refresh_token")
    rotated = refresh if isinstance(refresh, str) and refresh else previous.refresh_token
    exp = _resolve_expires_at(body)
    token_type = body.get("token_type")
    return FlowMusicSession(
        access_token=access,
        refresh_token=rotated,
        apikey=previous.apikey,
        expires_at=exp,
        token_type=token_type
        if isinstance(token_type, str) and token_type
        else previous.token_type,
    )


def _whole(value: Any) -> int | None:
    """*value* as an int; None for anything else, including an infinite or NaN number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return int(value)


def _resolve_expires_at(body: Mapping[str, Any]) -> int | None:
    expires_at = _whole(body.get("expires_at"))
    if expires_at is not None:
        return expires_at
    lifetime = _whole(body.get("expires_in"))
    return None if lifetime is None else int(time.time()) + lifetime


def _resolve_music_channel(profile_dir: Path, browser: str) -> str | None:
    if configured_browser_binary() is not None:
        return "chrome"
    if browser == "internal":
        return None
    if browser == "chrome" or channel_for_profile(profile_dir) == "chrome":
        return "chrome"
    return "chrome" if is_playwright_chrome_channel_available() else None


async def _poll_browser_session(
    context: Any, page: Any, *, timeout_s: float
) -> dict[str, Any] | None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not context.pages:
            return None
        try:
            stored: dict[str, str] = await asyncio.wait_for(
                page.evaluate(
                    # Only Flow Music's own origin: the sign-in passes through other sites.
                    "() => !/(^|\\.)flowmusic\\.app$/.test(location.hostname) ? {} :"
                    " Object.fromEntries(Object.entries(localStorage)"
                    ".filter(([k, v]) => /auth-token/.test(k) || /access_token/.test(v)))"
                ),
                timeout=max(0.0, deadline - time.monotonic()),
            )
        except Exception:  # noqa: BLE001 - page may be mid-navigation
            stored = {}
        try:
            cookies = await asyncio.wait_for(
                context.cookies(), timeout=max(0.1, deadline - time.monotonic())
            )
        except Exception:  # noqa: BLE001 - browser closed by user
            return None
        found = decode_supabase_cookie_session(cookies, stored)
        if found is not None:
            return found
        await asyncio.sleep(1.5)
    return None


async def login_flow_music(
    name: str = "default",
    *,
    browser: str = "auto",
    timeout_s: float = 300.0,
) -> Path:
    """Open www.flowmusic.app in the profile's browser and persist the Flow Music session."""
    from gflow_cli.engine_guard import async_playwright

    pdir = get_settings().profile_subdir(name)
    require_in_home(pdir)
    pdir.mkdir(parents=True, exist_ok=True)
    winsec.ensure_profile_hardened(pdir)
    channel = _resolve_music_channel(pdir, browser)
    executable = configured_browser_binary()
    browser_channel = None if executable is not None else channel
    executable_path = str(executable) if executable is not None else None
    seen_apikey: list[str] = []

    def on_request(request: Any) -> None:
        url = str(getattr(request, "url", ""))
        raw_headers: Any = getattr(request, "headers", None)
        headers: dict[str, Any] = (
            cast(dict[str, Any], raw_headers) if isinstance(raw_headers, dict) else {}
        )
        if url.startswith(FLOW_MUSIC_SUPABASE) and "apikey" in headers:
            seen_apikey.append(str(headers["apikey"]))

    async with ProfileLease(pdir), async_playwright() as pw:
        # A profile written by a newer browser engine must not be opened by an older one (#477).
        await asyncio.to_thread(
            ensure_profile_engine_compatible,
            pdir,
            browser_channel,
            engine=BrowserEngine.PLAYWRIGHT,
            executable_path=executable_path,
        )
        try:
            context = await pw.chromium.launch_persistent_context(
                **login_launch_kwargs(
                    pdir,
                    headless=False,
                    channel=browser_channel,
                    executable_path=executable_path,
                    proxy=get_settings().browser_proxy,
                )
            )
        except Exception as exc:
            raise_if_sandbox_unavailable(exc)
            raise_if_browser_missing(exc)
            raise
        try:
            context.on("request", on_request)
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto(FLOW_MUSIC_SITE, wait_until="domcontentloaded", timeout=60_000)
            raw_session = await _poll_browser_session(context, page, timeout_s=timeout_s)
        finally:
            await context.close()

    if raw_session is None:
        raise ConfigurationError(
            "Flow Music sign-in did not complete before the window closed or timed out.",
            charged="no",
            remediation_hint=_LOGIN_HINT,
        )
    apikey = seen_apikey[-1] if seen_apikey else extract_public_apikey_from_bundle()
    if not apikey:
        raise ConfigurationError(
            "Signed in to Flow Music, but its public client apikey could not be captured.",
            charged="no",
            remediation_hint=(
                "Re-run `gflow auth login --music` after refreshing www.flowmusic.app."
            ),
        )
    session = FlowMusicSession(
        access_token=str(raw_session["access_token"]),
        refresh_token=str(raw_session["refresh_token"]),
        apikey=apikey,
        expires_at=_resolve_expires_at(raw_session),
        token_type=str(raw_session.get("token_type") or "bearer"),
    )
    save_music_session(pdir, session)
    log.info("auth.flow_music_saved", profile=name)
    return pdir
