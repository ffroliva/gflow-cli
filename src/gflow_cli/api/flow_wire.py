"""Direct wire communication with flow.google.com without a browser (#1229, #1363).

The profile's saved cookies (``auth/cookies.read_cookies_for``) go on one GET of the app
shell, which carries the page's ``at`` token (``SNlM0e``), session id (``FdrFJe``) and
build label (``cfb2h``); batchexecute POSTs then execute RPC ``nzlxg`` (credit balance read,
decoded by ``CreditsInfo.from_nzlxg``), ``HTrJv`` (the model catalog, #1550), ``UpteDb`` (one
page of the project listing, #1799) or ``pGCYOe`` (media trash/restore mutations, #1363).
Spikes: 2026-11-10 cookie jar (#1234), #1192, #1221.

A failure raises :class:`WireReadUnavailable` carrying only an enum reason, and the caller
(``services/credits.py`` or ``services/media_trash.py``; ``services/doctor.py`` skips its catalog
check) falls back to the browser instead.
Back-pressure is the exception: HTTP 429 and 503 raise the page path's own ``RateLimitError``
/ ``NetworkError`` and, for credits reads, open a per-profile window (Retry-After, else 60 s) in
which every read of that profile re-raises with nothing sent, because a page load would send the
same RPCs to a throttled account. Media mutations via ``pGCYOe`` carry their own route and
remediation hint without entering the credits throttle window. An RPC rejection from Flow on
``pGCYOe`` raises a typed ``FlowApiError`` rather than falling back.

Nothing here retries a 4xx, follows a redirect, keeps a cookie Flow sets, or executes
unallowed RPCs outside ``nzlxg``, ``HTrJv``, ``UpteDb`` and ``pGCYOe``. All state is per profile:
one account's failure never affects another.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from enum import StrEnum
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlencode
from urllib.request import getproxies

import httpx
import structlog

from gflow_cli.api._retry import parse_retry_after
from gflow_cli.api.dto import CreditsInfo
from gflow_cli.api.transports.batchexecute import parse_frames, rpc_errors
from gflow_cli.auth.cookies import CookieStoreUnreadable, read_cookies_for, require_in_home
from gflow_cli.browser_manager import profile_last_version
from gflow_cli.config import Settings, get_settings
from gflow_cli.errors import FlowApiError, NetworkError, RateLimitError, SecurityError
from gflow_cli.profile_store import write_observed_host

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

log = structlog.get_logger(__name__)

_ORIGIN = "https://flow.google.com"
_BATCHEXECUTE = f"{_ORIGIN}/_/AiSandboxAngularFrontend/data/batchexecute"
_ALLOWED_RPCIDS = frozenset({"nzlxg", "HTrJv", "UpteDb", "pGCYOe"})
# The largest page UpteDb accepts: 200, 500 and 1000 are refused (code 3), #1799 spike.
PROJECT_PAGE_SIZE = 100
_ROUTE = "credits_wire"
_THROTTLED_HINT = "Flow is throttling this account; wait a minute, then read the balance again."
_THROTTLE_DEFAULT_S = 60.0
_SIGNED_OUT_TTL_S = 300.0
_BUILD = re.compile(r"boq_[A-Za-z0-9._-]{1,80}")  # cfb2h is scraped from remote HTML
_CONNECT_S = 3.0
_TOTAL_S = 5.0
# Flow answers a 100-row UpteDb page in ~3 s (#1799); with no browser fallback to hurry to,
# the title sync gets more room than the credits read.
_PROJECT_PAGE_TOTAL_S = 15.0
_UA_PLATFORM = {
    "win32": "Windows NT 10.0; Win64; x64",
    "darwin": "Macintosh; Intel Mac OS X 10_15_7",
}


class WireFallbackReason(StrEnum):
    """Why the direct read gave way to the browser. Logged as-is; never carries detail."""

    SIGNED_OUT_SHELL = "signed_out_shell"
    HTTP_401 = "http_401"
    HTTP_400 = "http_400"
    HTTP_ERROR = "http_error"
    UNPARSEABLE = "unparseable"
    #: Flow answered with an in-band status code instead of a frame.
    RPC_ERROR = "rpc_error"
    STORE_UNREADABLE = "store_unreadable"
    NO_CHROME_VERSION = "no_chrome_version"
    PROXY_CONFIGURED = "proxy_configured"
    NETWORK = "network"
    REDIRECT = "redirect"
    DISABLED = "disabled"
    UNEXPECTED = "unexpected"


_PRE_RESPONSE_REASONS = frozenset(
    {
        WireFallbackReason.STORE_UNREADABLE,
        WireFallbackReason.NO_CHROME_VERSION,
        WireFallbackReason.PROXY_CONFIGURED,
        WireFallbackReason.NETWORK,
        WireFallbackReason.DISABLED,
        WireFallbackReason.UNEXPECTED,
    }
)


# The reasons that mean the profile's session is signed out: one copy, for every caller.
AUTH_REASONS = frozenset(
    {
        WireFallbackReason.SIGNED_OUT_SHELL,
        WireFallbackReason.HTTP_401,
        WireFallbackReason.REDIRECT,
    }
)
# gRPC RESOURCE_EXHAUSTED: an in-band throttle, the same window an HTTP 429 opens.
_RPC_THROTTLED = 8


# Named for what it signals (fall back to the browser), not as an error: hence N818.
class WireReadUnavailable(Exception):  # noqa: N818
    """The direct read cannot answer; the reason is all it carries (no body, no str(exc))."""

    def __init__(self, reason: WireFallbackReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True)
class _Tokens:
    at: str
    fsid: str | None
    bl: str | None


Tokens = _Tokens


# Per process, per profile: the shell's tokens, profiles Flow said are signed out (monotonic
# deadline, the reason it gave), throttle windows (monotonic deadline, the status that opened
# it), and one lock each.
_tokens: dict[Path, _Tokens] = {}
_signed_out: dict[Path, tuple[float, WireFallbackReason]] = {}
_throttled: dict[Path, tuple[float, int]] = {}
_locks: dict[Path, asyncio.Lock] = {}
_accepted_seq: dict[Path, int] = {}
_clock = time.monotonic
_reqid = 1000 + secrets.randbelow(9000)  # the app's own counter starts at a random 4 digits


def _mark_signed_out(profile_dir: Path, reason: WireFallbackReason) -> None:
    _signed_out[profile_dir] = (_clock() + _SIGNED_OUT_TTL_S, reason)


def _active_signed_out(profile_dir: Path) -> tuple[float, WireFallbackReason] | None:
    marked = _signed_out.get(profile_dir)
    if marked is None or marked[0] - _clock() <= 0:
        return None
    return marked


def _restore_signed_out(
    profile_dir: Path, previous: tuple[float, WireFallbackReason] | None
) -> None:
    if previous is not None and profile_dir not in _signed_out:
        _signed_out[profile_dir] = previous


def _has_proxy_entry(proxies: Mapping[str, str]) -> bool:
    return any(k != "no" and bool(v) for k, v in proxies.items())


def _native_os_proxies() -> Mapping[str, str]:
    if sys.platform == "win32":
        getter = getattr(urllib.request, "getproxies_registry", None)
    elif sys.platform == "darwin":
        getter = getattr(urllib.request, "getproxies_macosx_sysconf", None)
    else:
        return {}
    return cast("Mapping[str, str]", getter()) if callable(getter) else {}


def _proxy_configured(settings: Settings) -> bool:
    # A proxy anywhere (gflow's, the environment's, the OS's) means the browser and a
    # direct request may leave by different routes; the session cookies must not.
    if settings.browser_proxy:
        return True
    proxies = getproxies()
    if _has_proxy_entry(proxies):
        return True
    # CPython's getproxies() skips the OS proxy lookup whenever env contains NO_PROXY alone.
    return bool("no" in proxies and _has_proxy_entry(_native_os_proxies()))


def reset_state() -> None:
    """Forget every profile's tokens, sign-out, throttle window and lock (tests, a new loop)."""
    _tokens.clear()
    _signed_out.clear()
    _throttled.clear()
    _locks.clear()
    _accepted_seq.clear()


def _user_agent(profile_dir: Path) -> str | None:
    """The UA the profile's own Chrome sends (reduced form: major version only)."""
    version = profile_last_version(profile_dir)
    major = version.split(".", 1)[0] if version else ""
    if not major.isdigit():
        return None
    platform = _UA_PLATFORM.get(sys.platform, "X11; Linux x86_64")
    return (
        f"Mozilla/5.0 ({platform}) AppleWebKit/537.36 (KHTML, like Gecko) "
        f"Chrome/{major}.0.0.0 Safari/537.36"
    )


def _wiz(text: str, key: str) -> str | None:
    match = re.search(rf'"{key}":"([^"]*)"', text)
    return match.group(1) if match else None


extract_wiz_token = _wiz


def _throttled_error(status: int, retry_after: float) -> RateLimitError | NetworkError:
    if status == 429:
        return RateLimitError(
            f"HTTP {status}",
            status=status,
            route=_ROUTE,
            retry_after=retry_after,
            remediation_hint=_THROTTLED_HINT,
        )
    return NetworkError(f"HTTP {status}", status=status, route=_ROUTE)


def _gate(profile_dir: Path) -> None:
    """Refuse a read this profile must not make: signed out, or inside a throttle window."""
    if (marked := _signed_out.get(profile_dir)) is not None:
        deadline, reason = marked
        if deadline - _clock() > 0:
            raise WireReadUnavailable(reason)  # never DISABLED: that one names the kill switch
        del _signed_out[profile_dir]
    if (window := _throttled.get(profile_dir)) is not None:
        deadline, status = window
        if (remaining := deadline - _clock()) > 0:
            raise _throttled_error(status, remaining)
        del _throttled[profile_dir]


def _check(response: httpx.Response, profile_dir: Path, *, rpcid: str = "nzlxg") -> None:
    if names := sorted(
        {h.split("=", 1)[0].strip() for h in response.headers.get_list("set-cookie")}
    ):
        log.debug("credits.wire_set_cookie_dropped", names=names)
    status = response.status_code
    if status == 200:
        return
    _tokens.pop(profile_dir, None)  # a stale `at` must not stick in a long-lived process
    if 300 <= status < 400:
        raise WireReadUnavailable(WireFallbackReason.REDIRECT)
    if status == 401:
        _mark_signed_out(profile_dir, WireFallbackReason.HTTP_401)
        raise WireReadUnavailable(WireFallbackReason.HTTP_401)
    if status in (429, 503):
        window = parse_retry_after(response) or _THROTTLE_DEFAULT_S
        if rpcid == "pGCYOe":
            raise RateLimitError(
                f"HTTP {status}",
                status=status,
                route="media_trash_wire",
                retry_after=window,
                remediation_hint=(
                    "Flow rate-limited media trash/restore operations. Wait before retrying."
                ),
                charged="no",
            )
        _throttled[profile_dir] = (_clock() + window, status)
        raise _throttled_error(status, window)
    if status == 400:
        raise WireReadUnavailable(WireFallbackReason.HTTP_400)
    raise WireReadUnavailable(WireFallbackReason.HTTP_ERROR)


async def _send(client: httpx.AsyncClient, request: httpx.Request) -> httpx.Response:
    try:
        return await client.send(request)
    except httpx.ConnectError:  # one retry, connect errors only (nothing reached Flow)
        return await client.send(request)


def _rpc_request(
    rpcid: str,
    tokens: _Tokens,
    headers: dict[str, str],
    payload: list[Any] | None = None,
) -> httpx.Request:
    if rpcid not in _ALLOWED_RPCIDS:
        msg = f"rpcid {rpcid!r} is not on the wire allow-list"
        raise ValueError(msg)
    global _reqid
    _reqid += 100_000
    query = {"rpcids": rpcid, "source-path": "/", "bl": tokens.bl, "f.sid": tokens.fsid}
    query |= {"hl": "en", "_reqid": str(_reqid), "rt": "c"}
    inner_json = json.dumps(payload, separators=(",", ":")) if payload is not None else "[]"
    body = urlencode(
        {"f.req": json.dumps([[[rpcid, inner_json, None, "generic"]]]), "at": tokens.at}
    )
    return httpx.Request(
        "POST",
        f"{_BATCHEXECUTE}?{urlencode({k: v for k, v in query.items() if v is not None})}",
        content=body,
        headers={
            **headers,
            "content-type": "application/x-www-form-urlencoded;charset=UTF-8",
            "x-same-domain": "1",
            "origin": _ORIGIN,
            "referer": f"{_ORIGIN}/",
            "sec-fetch-site": "same-origin",
            "sec-fetch-mode": "cors",
            "sec-fetch-dest": "empty",
        },
    )


build_rpc_request = _rpc_request
user_agent = _user_agent


async def _shell_tokens(
    client: httpx.AsyncClient, profile_dir: Path, headers: dict[str, str]
) -> _Tokens:
    async with _locks.setdefault(profile_dir, asyncio.Lock()):  # single flight per profile
        _gate(profile_dir)  # a read that held the lock may just have closed the door
        if (cached := _tokens.get(profile_dir)) is not None:
            return cached
        nav = {
            **headers,
            "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "upgrade-insecure-requests": "1",
            "sec-fetch-dest": "document",
            "sec-fetch-mode": "navigate",
            "sec-fetch-site": "none",
            "sec-fetch-user": "?1",
        }
        response = await _send(client, client.build_request("GET", f"{_ORIGIN}/", headers=nav))
        _check(response, profile_dir)
        if not (at := _wiz(response.text, "SNlM0e")):
            _mark_signed_out(profile_dir, WireFallbackReason.SIGNED_OUT_SHELL)
            raise WireReadUnavailable(WireFallbackReason.SIGNED_OUT_SHELL)
        tokens = _Tokens(at, _wiz(response.text, "FdrFJe"), _wiz(response.text, "cfb2h"))
        _tokens[profile_dir] = tokens
        return tokens


shell_tokens = _shell_tokens


def forget_tokens(profile_dir: Path) -> None:
    """Drop this profile's cached shell tokens: a rejected POST may mean a stale ``at``."""
    _tokens.pop(profile_dir, None)


async def _read_cookies(profile_dir: Path) -> list[tuple[str, str]]:
    """``read_cookies_for`` on a daemon thread, bounded by ``_TOTAL_S``.

    Not ``asyncio.to_thread``: ``asyncio.run`` (``gflow doctor``) joins the default
    executor at shutdown, so a cookie store that never answers (a Linux keyring) would hold
    the process open long after the read gave up. A daemon thread is abandoned instead.
    """
    loop = asyncio.get_running_loop()
    future: asyncio.Future[list[tuple[str, str]]] = loop.create_future()

    def settle(result: list[tuple[str, str]] | None, error: Exception | None) -> None:
        if future.done():  # the wait already gave up
            return
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(result or [])

    def run() -> None:
        try:
            result, error = read_cookies_for(profile_dir), None
        except Exception as exc:  # noqa: BLE001 - handed to the waiting coroutine
            result, error = None, exc
        try:
            loop.call_soon_threadsafe(settle, result, error)
        except RuntimeError:  # the loop closed while the read was stuck
            pass

    threading.Thread(target=run, name="gflow-cookie-read", daemon=True).start()
    return await asyncio.wait_for(future, _TOTAL_S)


def proxy_configured() -> bool:
    """Whether gflow's, the environment's or the OS's proxy is set: the one proxy rule for
    the wire reads and the direct route (``_proxy_configured``, which also sees an OS proxy
    that ``getproxies()`` skips when the environment holds ``NO_PROXY`` alone)."""
    return _proxy_configured(get_settings())


async def _execute_direct_rpc(
    profile_dir: Path,
    rpcid: str,
    payload: list[Any] | None = None,
    *,
    settings: Settings | None = None,
    total_s: float | None = None,
) -> tuple[httpx.Response, float]:
    require_in_home(profile_dir)  # before anything reads the profile (row 19)
    _gate(profile_dir)
    if _proxy_configured(settings or get_settings()):
        raise WireReadUnavailable(WireFallbackReason.PROXY_CONFIGURED)
    if (ua := _user_agent(profile_dir)) is None:
        raise WireReadUnavailable(WireFallbackReason.NO_CHROME_VERSION)
    started = time.perf_counter()
    budget = _TOTAL_S if total_s is None else total_s  # read late: tests shorten _TOTAL_S
    # One deadline for the cookie read and the HTTP work together (#1821 review).
    deadline = asyncio.get_running_loop().time() + budget
    try:
        async with asyncio.timeout_at(deadline):
            cookies = await _read_cookies(profile_dir)
    except (CookieStoreUnreadable, TimeoutError):
        raise WireReadUnavailable(WireFallbackReason.STORE_UNREADABLE) from None
    if not cookies:
        raise WireReadUnavailable(WireFallbackReason.STORE_UNREADABLE)
    headers = {
        "user-agent": ua,
        "accept-language": "en-US,en;q=0.9",
        "cookie": "; ".join(f"{name}={value}" for name, value in cookies),
    }
    try:
        async with (
            asyncio.timeout_at(deadline),
            httpx.AsyncClient(
                follow_redirects=False,
                trust_env=False,  # nothing env-derived (proxies, netrc) reaches this client
                timeout=httpx.Timeout(budget, connect=_CONNECT_S),
                # Reject-all jar: a cookie Flow sets is dropped, never sent back or stored.
                cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
            ) as client,
        ):
            tokens = await _shell_tokens(client, profile_dir, headers)
            _gate(profile_dir)  # another read's POST may have been throttled meanwhile
            response = await _send(client, _rpc_request(rpcid, tokens, headers, payload=payload))
            _check(response, profile_dir, rpcid=rpcid)
    except (TimeoutError, httpx.TransportError):
        raise WireReadUnavailable(WireFallbackReason.NETWORK) from None
    return response, time.perf_counter() - started


def _record_wire_host(profile_dir: Path, settings: Settings | None = None) -> None:
    """Record flow.google.com as the host Flow served, after a wire read it accepted (#1212).

    The wire always requests flow.google.com and follows no redirect, so it observes that
    host whatever ``GFLOW_CLI_FLOW_HOST`` says, but under ``labs.google`` the setting
    declares the browser's observation the one that counts: the wire must not overwrite it.
    """
    if (settings or get_settings()).flow_host != "labs.google":
        write_observed_host(profile_dir, "flow.google.com")


async def read_credits(profile_dir: Path, *, settings: Settings | None = None) -> CreditsInfo:
    """The balance over the wire, or :class:`WireReadUnavailable`. Never starts a browser."""
    response, elapsed = await _execute_direct_rpc(profile_dir, "nzlxg", settings=settings)
    frames = [payload for rpcid, payload in parse_frames(response.text) if rpcid == "nzlxg"]
    try:
        info = CreditsInfo.from_nzlxg(frames[0] if frames else None)
    except ValueError:
        _tokens.pop(profile_dir, None)
        if codes := [e.code for e in rpc_errors(response.text) if e.code is not None]:
            # Only the numeric status: a real rate-limit code shows up here before we act on it.
            log.info("credits.wire_rpc_error", codes=codes)
        raise WireReadUnavailable(WireFallbackReason.UNPARSEABLE) from None
    _signed_out.pop(profile_dir, None)
    _accepted_seq[profile_dir] = _accepted_seq.get(profile_dir, 0) + 1
    _record_wire_host(profile_dir, settings)
    log.info("credits.wire_read", ms=round(elapsed * 1000))
    return info


async def _read_raw_frame(
    profile_dir: Path,
    rpcid: str,
    payload: list[Any] | None,
    *,
    event: str,
    settings: Settings | None = None,
    total_s: float | None = None,
) -> object:
    """The first ``rpcid`` frame Flow sends, raw. An in-band throttle code raises
    :class:`RateLimitError`, any other status code ``RPC_ERROR``, and no frame (or
    undecodable inner JSON) ``UNPARSEABLE``."""
    response, elapsed = await _execute_direct_rpc(
        profile_dir, rpcid, payload=payload, settings=settings, total_s=total_s
    )
    frames = [p for rid, p in parse_frames(response.text) if rid == rpcid]
    if not frames or frames[0] is None:
        _tokens.pop(profile_dir, None)
        codes = [e.code for e in rpc_errors(response.text) if e.rpcid == rpcid and e.code]
        if codes:
            log.info(f"{event}.wire_rpc_error", codes=codes)  # only the numeric status
        if _RPC_THROTTLED in codes:
            # Held like an HTTP 429, so the next read in the window sends nothing.
            _throttled[profile_dir] = (_clock() + _THROTTLE_DEFAULT_S, 429)
            raise RateLimitError(
                f"RPC status {_RPC_THROTTLED}",
                route=_ROUTE,
                retry_after=_THROTTLE_DEFAULT_S,
                remediation_hint=_THROTTLED_HINT,
            )
        reason = WireFallbackReason.RPC_ERROR if codes else WireFallbackReason.UNPARSEABLE
        raise WireReadUnavailable(reason)
    _record_wire_host(profile_dir, settings)
    log.info(f"{event}.wire_read", ms=round(elapsed * 1000))
    return frames[0]


async def read_model_catalog(profile_dir: Path, *, settings: Settings | None = None) -> object:
    """Flow's model catalog (``HTrJv``, sent with empty arguments as each project load does).

    The raw payload, for ``api.model_catalog.parse_htrjv_families``; it holds model names,
    usage keys and limits, no account data. Same rules and failures as :func:`read_credits`.
    """
    return await _read_raw_frame(
        profile_dir, "HTrJv", None, event="model_catalog", settings=settings
    )


async def read_project_page(
    profile_dir: Path, page_token: str | None, *, settings: Settings | None = None
) -> object:
    """One page of the account's project listing (``UpteDb``, #1799), as Flow sends it.

    The raw frame, ``[rows, next_token, …]``, for ``services.project_title_sync``; rows are
    ``[project_id, [title, …]]``. ``page_token`` is the previous page's token, or ``None`` for
    the first page. Same rules and failures as :func:`read_credits`.
    """
    payload: list[Any] = ["projects/*", PROJECT_PAGE_SIZE, page_token, None, None, None, [1]]
    return await _read_raw_frame(
        profile_dir,
        "UpteDb",
        payload,
        event="project_listing",
        settings=settings,
        total_s=_PROJECT_PAGE_TOTAL_S,
    )


async def direct_set_archived_media(
    profile_dir: Path, media_id: str, project_id: str, *, archived: bool
) -> dict[str, Any]:
    """Trash or restore a media item over the wire without a browser."""
    from gflow_cli.api.transports._media_trash_wire import (
        build_mutation_payload,
        parse_mutation_response,
    )

    payload = build_mutation_payload(media_id, project_id, archived=archived)
    response, elapsed = await _execute_direct_rpc(profile_dir, "pGCYOe", payload=payload)
    frames = [p for rpcid, p in parse_frames(response.text) if rpcid == "pGCYOe"]
    action = "trash" if archived else "restore"
    if not frames:
        _tokens.pop(profile_dir, None)
        errors = rpc_errors(response.text)
        if errors and any(e.code is not None for e in errors):
            code = next(e.code for e in errors if e.code is not None)
            log.info(f"media.{action}_wire_rpc_error", codes=[e.code for e in errors])
            raise FlowApiError(
                f"pGCYOe mutation rejected by Flow (code={code})",
                status=response.status_code,
                code=code,
                route="pGCYOe",
                charged="no",
            )
        raise WireReadUnavailable(WireFallbackReason.UNPARSEABLE)
    result = parse_mutation_response(frames[0], expected_media_id=media_id, archived=archived)
    _record_wire_host(profile_dir)
    log.info(f"media.{action}_wire", ms=round(elapsed * 1000), media_id=media_id)
    return result


async def direct_trash_media(profile_dir: Path, media_id: str, project_id: str) -> dict[str, Any]:
    """Trash a media item over the wire without a browser."""
    return await direct_set_archived_media(profile_dir, media_id, project_id, archived=True)


async def direct_restore_media(profile_dir: Path, media_id: str, project_id: str) -> dict[str, Any]:
    """Restore a media item over the wire without a browser."""
    return await direct_set_archived_media(profile_dir, media_id, project_id, archived=False)


def session_recovered(profile_dir: Path) -> None:
    """A renewal Flow authenticated (including ``labs_unverified`` / ``labs_stale``): lift
    the signed-out mark and cached ``at`` so the next read tries the wire once more. If the
    cookies did not change, that read marks the profile again for the TTL window. A page
    read does not lift it immediately (the wire would send the same cookies), and a throttle
    window is time-based."""
    _signed_out.pop(profile_dir, None)
    _tokens.pop(profile_dir, None)
    _accepted_seq[profile_dir] = _accepted_seq.get(profile_dir, 0) + 1


async def health(profile_dir: Path, settings: Settings | None = None) -> dict[str, Any]:
    """The direct read's health for ``gflow doctor`` and ``gflow_auth_status`` (G6).

    An explicit question, so it asks Flow afresh: one shell GET and one ``nzlxg`` POST, under
    every rule ``read_credits`` keeps, plus the kill switch / macOS default and the proxy rule
    from ``settings`` (the caller's, else the global ones). A profile already marked signed out
    is asked again, while pre-response failures (cookie store, Chrome version, proxy, network,
    throttle, unexpected) preserve any prior mark unless lifted concurrently. Returns only
    ``status`` (``accepted``, ``throttled``, or a :class:`WireFallbackReason` value), ``build``
    (Flow's build label, when read) and, when throttled, ``retry_after`` in seconds; never a
    cookie, token, id or URL. Raises only ``SecurityError`` (a profile outside GFLOW_CLI_HOME).
    """
    settings = settings or get_settings()
    if not settings.wire_reads:
        return {"status": WireFallbackReason.DISABLED.value, "build": None}
    if _proxy_configured(settings):
        return {"status": WireFallbackReason.PROXY_CONFIGURED.value, "build": None}
    require_in_home(profile_dir)
    previous = _active_signed_out(profile_dir)
    session_recovered(profile_dir)  # re-ask with fresh tokens; pre-response failures restore below
    accepted_before = _accepted_seq.get(profile_dir, 0)
    should_restore = False
    try:
        await read_credits(profile_dir, settings=settings)
    except WireReadUnavailable as exc:
        should_restore = exc.reason in _PRE_RESPONSE_REASONS
        return {"status": exc.reason.value, "build": None}
    except (RateLimitError, NetworkError):  # only ever the throttle window here
        should_restore = True
        window = _throttled.get(profile_dir)
        retry = max(0, round(window[0] - _clock())) if window else None
        return {"status": "throttled", "build": None, "retry_after": retry}
    except SecurityError:
        should_restore = True
        raise
    except Exception as exc:  # noqa: BLE001 - a health probe reports and never fails a caller
        should_restore = True
        log.warning("wire.health_unexpected", error_type=type(exc).__name__)
        return {"status": WireFallbackReason.UNEXPECTED.value, "build": None}
    finally:
        if should_restore and _accepted_seq.get(profile_dir, 0) == accepted_before:
            _restore_signed_out(profile_dir, previous)
    tokens = _tokens.get(profile_dir)
    bl = tokens.bl if tokens else None
    return {"status": "accepted", "build": bl if bl and _BUILD.fullmatch(bl) else None}
