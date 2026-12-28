"""Direct wire communication with flow.google.com without a browser (#1229, #1363).

The profile's saved cookies (``auth/cookies.read_cookies_for``) go on one GET of the app
shell, which carries the page's ``at`` token (``SNlM0e``), session id (``FdrFJe``) and
build label (``cfb2h``); batchexecute POSTs then execute RPC ``nzlxg`` (credit balance read,
decoded by ``CreditsInfo.from_nzlxg``), ``HTrJv`` (the model catalog, #1550), ``UpteDb`` (one
page of the project listing, #1799), ``Zzl0ze`` (one project's contents, #1815), ``pGCYOe``
(media trash/restore mutations, #1363) or
``jHPbke`` (project creation, #1798, behind ``GFLOW_CLI_WIRE_WRITES``, off by default).
Spikes: 2026-11-10 cookie jar (#1234), #1192, #1221, 2026-12-05 direct create (#1798).

A failure raises :class:`WireReadUnavailable` carrying only an enum reason, and the caller
(``services/credits.py`` or ``services/media_trash.py``; ``services/doctor.py`` skips its catalog
check) falls back to the browser instead.
Back-pressure is the exception: HTTP 429 and 503 raise the page path's own ``RateLimitError``
/ ``NetworkError`` and, for credits reads, open a per-profile window (Retry-After, else 60 s) in
which every read of that profile re-raises with nothing sent, because a page load would send the
same RPCs to a throttled account. Media mutations via ``pGCYOe`` carry their own route and
remediation hint without entering the credits throttle window. An RPC rejection from Flow on
``pGCYOe`` raises a typed ``FlowApiError`` rather than falling back.

``pGCYOe`` is idempotent (it sets an archived flag), so its fallback after a lost reply is safe.
``jHPbke`` is a write that is not safe to send twice: once its POST has left, a lost, timed-out
or unreadable reply (:attr:`WireFallbackReason.REPLY_LOST`: a 5xx, a status other than 200 that
is not a 4xx, no frame, an RPC code outside the definite refusals) raises
``RpcResponseUnavailableError`` (``charged: no``, ``next_action: reconcile``), never a fallback
that could create a second project. A stop before the send (including any shell failure but a
429), a 4xx on the POST and an RPC error whose codes are all 3, 7 or 16 created nothing and raise
:class:`WireReadUnavailable`, so ``gflow project create`` creates through the browser instead.
Its throttle (HTTP 429 on either request, in-band code 8) names project creation; the reads'
throttle window neither opens on it nor holds it back.

Nothing here retries a 4xx, follows a redirect, keeps a cookie Flow sets, or executes
unallowed RPCs outside the reads ``nzlxg``, ``HTrJv``, ``UpteDb``, ``Zzl0ze`` and the writes
``pGCYOe`` (media trash/restore and collection move), ``jHPbke`` (project create), and
``Uxbujd`` / ``O2COMe`` / ``cz8Z4b`` (collection create/rename/delete). All state is per
profile: one account's failure never affects another.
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
from gflow_cli.api.dto import CreditsInfo, ProjectInfo
from gflow_cli.api.transports.batchexecute import parse_frames, rpc_errors
from gflow_cli.api.video import is_media_uuid
from gflow_cli.auth.cookies import CookieStoreUnreadable, read_cookies_for, require_in_home
from gflow_cli.browser_manager import profile_last_version
from gflow_cli.config import Settings, get_settings
from gflow_cli.display_names import check_name
from gflow_cli.errors import (
    FlowApiError,
    NetworkError,
    RateLimitError,
    RpcResponseUnavailableError,
    SecurityError,
    WireFormatError,
)
from gflow_cli.profile_store import ACCOUNT_MISMATCH_FILE, write_observed_host

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

log = structlog.get_logger(__name__)

_ORIGIN = "https://flow.google.com"
_BATCHEXECUTE = f"{_ORIGIN}/_/AiSandboxAngularFrontend/data/batchexecute"
# The video upscale's token-free reads, sent with no browser (#1554, spike 2026-12-08).
_UPSCALE_RPCIDS = frozenset({"as29s", "QZasKb", "jwpduf", "Zzl0ze"})
# Zzl0ze is also the data sync's project contents read (#1815).
_READ_RPCIDS = frozenset({"nzlxg", "HTrJv", "UpteDb"}) | _UPSCALE_RPCIDS
# Never on _gateway.WRITE_RPCIDS: the gateway's sender has no reconcile rule for a lost reply.
_WRITE_RPCIDS = frozenset({"pGCYOe", "jHPbke", "Uxbujd", "O2COMe", "cz8Z4b"})
_ALLOWED_RPCIDS = _READ_RPCIDS | _WRITE_RPCIDS
# The write's throttle names what was throttled: (route, remediation hint), per RPC.
_WRITE_THROTTLE = {
    "pGCYOe": (
        "media_trash_wire",
        "Flow rate-limited media trash/restore operations. Wait before retrying.",
    ),
    "jHPbke": (
        "project_create_wire",
        "Flow is throttling project creation on this account; wait a minute, then create "
        "the project again.",
    ),
    "Uxbujd": (
        "collections_wire",
        "Flow rate-limited collection creation. Wait before retrying.",
    ),
    "O2COMe": (
        "collections_wire",
        "Flow rate-limited collection updates. Wait before retrying.",
    ),
    "cz8Z4b": (
        "collections_wire",
        "Flow rate-limited collection deletion. Wait before retrying.",
    ),
}
# The largest page UpteDb accepts: 200, 500 and 1000 are refused (code 3), #1799 spike.
PROJECT_PAGE_SIZE = 100
_ROUTE = "credits_wire"
_THROTTLED_HINT = "Flow is throttling this account; wait a minute, then read the balance again."
_THROTTLE_DEFAULT_S = 60.0
# The upscale reads hold their own window, so a throttled upscale never blocks the balance.
_UPSCALE_ROUTE = "upscale_wire"
_UPSCALE_THROTTLED_HINT = (
    "Flow is throttling this account's upscale reads; wait a minute, then upscale again."
)
_SIGNED_OUT_TTL_S = 300.0
_BUILD = re.compile(r"boq_[A-Za-z0-9._-]{1,80}")  # cfb2h is scraped from remote HTML
_CONNECT_S = 3.0
_TOTAL_S = 5.0
# Flow answers a 100-row UpteDb page in ~3 s (#1799); with no browser fallback to hurry to,
# the title sync gets more room than the credits read.
_PROJECT_PAGE_TOTAL_S = 15.0
# A write whose deadline passes after the send has an unknown outcome, so it gets more room
# than a read; the spike measured 0.32 s for the shell GET and the POST together (#1798).
_WRITE_TOTAL_S = 15.0
# A QZasKb reply is the whole GIF in base64: 7.6 MB in 4.5 s measured for a 5 s clip.
_UPSCALE_GIF_TOTAL_S = 120.0
# The other upscale reads are small: a 1.2 MB Zzl0ze listing was the largest measured.
_UPSCALE_READ_TOTAL_S = 30.0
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
    #: A write was sent and no reply was read (a timeout or a dropped connection after the
    #: send): its outcome is unknown, unlike ``NETWORK``, where nothing reached Flow.
    REPLY_LOST = "reply_lost"
    REDIRECT = "redirect"
    #: A failed ``gflow auth login --account`` marked the profile (#773); the client refuses it.
    ACCOUNT_MISMATCH = "account_mismatch"
    DISABLED = "disabled"
    UNEXPECTED = "unexpected"


_PRE_RESPONSE_REASONS = frozenset(
    {
        WireFallbackReason.STORE_UNREADABLE,
        WireFallbackReason.NO_CHROME_VERSION,
        WireFallbackReason.PROXY_CONFIGURED,
        WireFallbackReason.NETWORK,
        WireFallbackReason.ACCOUNT_MISMATCH,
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
# gRPC INVALID_ARGUMENT, PERMISSION_DENIED, UNAUTHENTICATED: refused before the write ran.
# Any other code (DEADLINE_EXCEEDED, ABORTED, INTERNAL, ...) can follow a committed write (#723).
_RPC_REFUSED = frozenset({3, 7, 16})


# Named for what it signals (fall back to the browser), not as an error: hence N818.
class WireReadUnavailable(Exception):  # noqa: N818
    """The direct read cannot answer; the reason is all it carries (no body, no str(exc)),
    plus, for ``RPC_ERROR``, Flow's numeric status codes."""

    def __init__(self, reason: WireFallbackReason, codes: tuple[int, ...] = ()) -> None:
        super().__init__(reason.value)
        self.reason = reason
        self.codes = codes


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
_upscale_throttled: dict[Path, tuple[float, int]] = {}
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
    _upscale_throttled.clear()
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


def _read_window(rpcid: str) -> tuple[dict[Path, tuple[float, int]], str, str]:
    """The throttle window a read is held by, with the route and hint its error names."""
    if rpcid in _UPSCALE_RPCIDS:
        return _upscale_throttled, _UPSCALE_ROUTE, _UPSCALE_THROTTLED_HINT
    return _throttled, _ROUTE, _THROTTLED_HINT


def _throttled_error(
    status: int, retry_after: float, rpcid: str = "nzlxg", detail: str | None = None
) -> RateLimitError | NetworkError:
    _, route, hint = _read_window(rpcid)
    if status == 429:
        return RateLimitError(
            detail or f"HTTP {status}",
            status=None if detail else status,
            route=route,
            retry_after=retry_after,
            remediation_hint=hint,
        )
    return NetworkError(f"HTTP {status}", status=status, route=route)


def _gate(profile_dir: Path, rpcid: str = "nzlxg") -> None:
    """Refuse a read this profile must not make: signed out, or inside a throttle window.

    The window is the reads' own (its error names the balance): a write is never held by it."""
    if (marked := _signed_out.get(profile_dir)) is not None:
        deadline, reason = marked
        if deadline - _clock() > 0:
            raise WireReadUnavailable(reason)  # never DISABLED: that one names the kill switch
        del _signed_out[profile_dir]
    windows = _read_window(rpcid)[0]
    if rpcid in _READ_RPCIDS and (window := windows.get(profile_dir)) is not None:
        deadline, status = window
        if (remaining := deadline - _clock()) > 0:
            raise _throttled_error(status, remaining, rpcid)
        del windows[profile_dir]


def _check(
    response: httpx.Response, profile_dir: Path, *, rpcid: str = "nzlxg", posted: bool = True
) -> None:
    """Raise unless ``response`` is a 200. ``posted`` is False for the shell GET: nothing sent."""
    if names := sorted(
        {h.split("=", 1)[0].strip() for h in response.headers.get_list("set-cookie")}
    ):
        log.debug("credits.wire_set_cookie_dropped", names=names)
    status = response.status_code
    if status == 200:
        return
    _tokens.pop(profile_dir, None)  # a stale `at` must not stick in a long-lived process
    if rpcid in ("jHPbke", "Uxbujd") and status != 401:  # neither create is idempotent
        raise _create_status_error(response, posted=posted, rpcid=rpcid)
    if 300 <= status < 400:
        raise WireReadUnavailable(WireFallbackReason.REDIRECT)
    if status == 401:
        _mark_signed_out(profile_dir, WireFallbackReason.HTTP_401)
        raise WireReadUnavailable(WireFallbackReason.HTTP_401)
    if status in (429, 503):
        window = parse_retry_after(response) or _THROTTLE_DEFAULT_S
        if rpcid in _WRITE_THROTTLE:
            raise _write_throttled(rpcid, f"HTTP {status}", window, status=status)
        _read_window(rpcid)[0][profile_dir] = (_clock() + window, status)
        raise _throttled_error(status, window, rpcid)
    if status == 400:
        raise WireReadUnavailable(WireFallbackReason.HTTP_400)
    if posted and rpcid in _WRITE_RPCIDS and status >= 500:  # reached Flow; outcome unknown
        raise WireReadUnavailable(WireFallbackReason.REPLY_LOST)
    raise WireReadUnavailable(WireFallbackReason.HTTP_ERROR)


def _create_status_error(
    response: httpx.Response, *, posted: bool, rpcid: str
) -> RateLimitError | WireReadUnavailable:
    """A create's non-200, non-401 status: a 429 throttles (nothing was processed); before the
    send anything else falls back; after it, a 4xx is a refusal and the rest outcome unknown."""
    status = response.status_code
    if status == 429:
        window = parse_retry_after(response) or _THROTTLE_DEFAULT_S
        return _write_throttled(rpcid, f"HTTP {status}", window, status=status)
    if posted and not 400 <= status < 500:  # a 5xx, a 202/204, a 3xx: the write may have run
        return WireReadUnavailable(WireFallbackReason.REPLY_LOST)
    if 300 <= status < 400:
        return WireReadUnavailable(WireFallbackReason.REDIRECT)
    if status == 400:
        return WireReadUnavailable(WireFallbackReason.HTTP_400)
    return WireReadUnavailable(WireFallbackReason.HTTP_ERROR)


def _write_throttled(
    rpcid: str, detail: str, window: float, *, status: int | None = None
) -> RateLimitError:
    route, hint = _WRITE_THROTTLE[rpcid]
    return RateLimitError(
        detail,
        status=status,
        route=route,
        retry_after=window,
        remediation_hint=hint,
        charged="no",
    )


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
    client: httpx.AsyncClient, profile_dir: Path, headers: dict[str, str], rpcid: str = "nzlxg"
) -> _Tokens:
    async with _locks.setdefault(profile_dir, asyncio.Lock()):  # single flight per profile
        _gate(profile_dir, rpcid)  # a read that held the lock may just have closed the door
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
        _check(response, profile_dir, rpcid=rpcid, posted=False)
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
    if (profile_dir / ACCOUNT_MISMATCH_FILE).is_file():
        raise WireReadUnavailable(WireFallbackReason.ACCOUNT_MISMATCH)
    _gate(profile_dir, rpcid)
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
    sent = False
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
            tokens = await _shell_tokens(client, profile_dir, headers, rpcid)
            _gate(profile_dir, rpcid)  # another read's POST may have been throttled meanwhile
            request = _rpc_request(rpcid, tokens, headers, payload=payload)
            sent = rpcid in _WRITE_RPCIDS
            response = await _send(client, request)
            _check(response, profile_dir, rpcid=rpcid)
    except (httpx.ConnectError, httpx.ConnectTimeout):  # nothing reached Flow
        raise WireReadUnavailable(WireFallbackReason.NETWORK) from None
    except (TimeoutError, httpx.RequestError):  # incl. DecodingError, a reply read badly
        # A write cut off after its POST left may have committed: never "nothing happened".
        reason = WireFallbackReason.REPLY_LOST if sent else WireFallbackReason.NETWORK
        raise WireReadUnavailable(reason) from None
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
    frame = _frame(response.text, profile_dir, rpcid, event)
    if frame is None:
        _tokens.pop(profile_dir, None)
        raise WireReadUnavailable(WireFallbackReason.UNPARSEABLE)
    _record_wire_host(profile_dir, settings)
    log.info(f"{event}.wire_read", ms=round(elapsed * 1000))
    return frame


def _frame(text: str, profile_dir: Path, rpcid: str, event: str) -> object:
    """The first ``rpcid`` frame in ``text``, or ``None`` when Flow sent none and no error.

    An error frame for ``rpcid`` raises: the in-band throttle code :class:`RateLimitError`
    (held like an HTTP 429, so the next read in the window sends nothing), any other code
    ``RPC_ERROR``. An error frame for another RPC is not this read's failure."""
    frames = [p for rid, p in parse_frames(text) if rid == rpcid]
    if frames and frames[0] is not None:
        return frames[0]
    codes = [e.code for e in rpc_errors(text) if e.rpcid == rpcid and e.code]
    if not codes:
        return None
    _tokens.pop(profile_dir, None)
    log.info(f"{event}.wire_rpc_error", codes=codes)  # only the numeric status
    if _RPC_THROTTLED in codes:
        _read_window(rpcid)[0][profile_dir] = (_clock() + _THROTTLE_DEFAULT_S, 429)
        detail = f"RPC status {_RPC_THROTTLED}"
        raise _throttled_error(429, _THROTTLE_DEFAULT_S, rpcid, detail)
    raise WireReadUnavailable(WireFallbackReason.RPC_ERROR, codes=tuple(codes))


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


async def read_project_contents(
    profile_dir: Path, project_id: str, *, settings: Settings | None = None
) -> object:
    """One project's contents (``Zzl0ze``, #1815), sent as the project page sends it.

    The raw frame, for ``services.catalog_sync.parse_project_contents``: slot 1 holds the
    project's items with their captions, slot 2 its media. A 377-item project came back in
    one reply (2026-12-08 spike). Same rules and failures as :func:`read_project_page`.
    """
    if not is_media_uuid(project_id):  # interpolated into the request: a UUID or nothing
        msg = "project id must be a UUID"
        raise ValueError(msg)
    return await _read_raw_frame(
        profile_dir,
        "Zzl0ze",
        [f"projects/{project_id}", None, None, None, [1]],
        event="project_contents",
        settings=settings,
        total_s=_PROJECT_PAGE_TOTAL_S,
    )


async def read_text(profile_dir: Path, rpcid: str, payload: list[Any]) -> str:
    """One token-free upscale read with no browser (``as29s``, ``QZasKb``, ``jwpduf``,
    ``Zzl0ze``): the whole reply text, its frames left to the caller. Same rules and failures
    as :func:`read_credits`, an error frame for ``rpcid`` included (see :func:`_frame`), with
    the upscale reads' own throttle window and a budget sized for a GIF reply."""
    if rpcid not in _UPSCALE_RPCIDS:
        msg = f"rpcid {rpcid!r} is not on the upscale read allow-list"
        raise ValueError(msg)
    budget = _UPSCALE_GIF_TOTAL_S if rpcid == "QZasKb" else _UPSCALE_READ_TOTAL_S
    response, elapsed = await _execute_direct_rpc(profile_dir, rpcid, payload, total_s=budget)
    _frame(response.text, profile_dir, rpcid, "upscale")
    log.info("upscale.wire_read", rpcid=rpcid, ms=round(elapsed * 1000))
    return response.text


def _collection_outcome_unknown(action: str = "create") -> RpcResponseUnavailableError:
    from gflow_cli.api.transports import _collections_wire as wire

    return wire.delete_outcome_unknown() if action == "delete" else wire.create_outcome_unknown()


def _extract_write_frame(
    response: httpx.Response,
    profile_dir: Path,
    rpcid: str,
    *,
    action: str,
    log_prefix: str,
    non_idempotent: bool = False,
) -> object:
    """Extract the first frame for a write RPC or raise a typed error / fallback signal."""
    frames = [p for rid, p in parse_frames(response.text) if rid == rpcid]
    if frames:
        return frames[0]
    _tokens.pop(profile_dir, None)
    errors = rpc_errors(response.text)
    codes = [e.code for e in errors if e.code is not None]
    if codes:
        log.info(f"{log_prefix}.{action}_wire_rpc_error", codes=codes)
        if _RPC_THROTTLED in codes:
            raise _write_throttled(rpcid, f"RPC status {_RPC_THROTTLED}", _THROTTLE_DEFAULT_S)
        raise FlowApiError(
            f"{rpcid} {action} rejected by Flow (code={codes[0]})",
            status=response.status_code,
            code=codes[0],
            route=rpcid,
            charged="no",
        )
    if non_idempotent:
        raise _collection_outcome_unknown(action)
    raise WireReadUnavailable(WireFallbackReason.UNPARSEABLE)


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
    action = "trash" if archived else "restore"
    frame = _extract_write_frame(response, profile_dir, "pGCYOe", action=action, log_prefix="media")
    result = parse_mutation_response(frame, expected_media_id=media_id, archived=archived)
    _record_wire_host(profile_dir)
    log.info(f"media.{action}_wire", ms=round(elapsed * 1000), media_id=media_id)
    return result


async def direct_trash_media(profile_dir: Path, media_id: str, project_id: str) -> dict[str, Any]:
    """Trash a media item over the wire without a browser."""
    return await direct_set_archived_media(profile_dir, media_id, project_id, archived=True)


async def direct_restore_media(profile_dir: Path, media_id: str, project_id: str) -> dict[str, Any]:
    """Restore a media item over the wire without a browser."""
    return await direct_set_archived_media(profile_dir, media_id, project_id, archived=False)


async def _direct_collection_rpc(
    profile_dir: Path,
    rpcid: str,
    payload: list[Any],
    *,
    action: str,
    non_idempotent: bool = False,
) -> object:
    try:
        response, elapsed = await _execute_direct_rpc(
            profile_dir, rpcid, payload=payload, total_s=_WRITE_TOTAL_S
        )
    except WireReadUnavailable as exc:
        if non_idempotent and exc.reason is WireFallbackReason.REPLY_LOST:
            raise _collection_outcome_unknown(action) from None
        raise
    frame = _extract_write_frame(
        response,
        profile_dir,
        rpcid,
        action=action,
        log_prefix="collections",
        non_idempotent=non_idempotent,
    )
    _record_wire_host(profile_dir)
    log.info(f"collections.{action}_wire", ms=round(elapsed * 1000))
    return frame


async def direct_create_collection(
    profile_dir: Path,
    project_id: str,
    title: str,
    *,
    parent_collection_id: str | None = None,
) -> Any:
    """Create a Flow collection over the wire (``Uxbujd``) without a browser."""
    from gflow_cli.api.transports._collections_wire import (
        build_create_collection_payload,
        parse_collection_record,
    )

    payload = build_create_collection_payload(
        project_id, title, parent_collection_id=parent_collection_id
    )
    frame = await _direct_collection_rpc(
        profile_dir, "Uxbujd", payload, action="create", non_idempotent=True
    )
    try:
        return parse_collection_record(frame, project_id)
    except WireFormatError:
        raise _collection_outcome_unknown() from None


async def direct_rename_collection(
    profile_dir: Path, collection_id: str, project_id: str, title: str
) -> Any:
    """Rename a Flow collection over the wire (``O2COMe``) without a browser."""
    from gflow_cli.api.transports._collections_wire import (
        build_rename_collection_payload,
        parse_collection_record,
    )

    payload = build_rename_collection_payload(collection_id, project_id, title)
    frame = await _direct_collection_rpc(profile_dir, "O2COMe", payload, action="rename")
    return parse_collection_record(frame, project_id)


async def direct_delete_collection(profile_dir: Path, collection_id: str, project_id: str) -> None:
    """Delete a Flow collection over the wire (``cz8Z4b``) without a browser."""
    from gflow_cli.api.transports._collections_wire import (
        build_delete_collection_payload,
        require_delete_ack,
    )

    payload = build_delete_collection_payload(collection_id, project_id)
    frame = await _direct_collection_rpc(
        profile_dir, "cz8Z4b", payload, action="delete", non_idempotent=True
    )
    require_delete_ack(frame)


async def direct_move_to_collection(
    profile_dir: Path,
    item_ids: list[str],
    project_id: str,
    collection_id: str | None,
) -> list[dict[str, Any]]:
    """Assign media items to ``collection_id`` (or root) over the wire (``pGCYOe``)."""
    from gflow_cli.api.transports._collections_wire import (
        build_move_to_collection_payload,
        parse_move_to_collection_response,
    )

    payload = build_move_to_collection_payload(item_ids, project_id, collection_id)
    frame = await _direct_collection_rpc(profile_dir, "pGCYOe", payload, action="move")
    return parse_move_to_collection_response(frame)


_OUTCOME_UNKNOWN = (
    "The project create reached Flow but its reply was lost or unreadable, so the project "
    "may exist. Look for its title on Flow's projects page before creating it again."
)


def _create_outcome_unknown(project_id: str | None = None) -> RpcResponseUnavailableError:
    # charged is set explicitly: the class default is "maybe", and a project costs no credits.
    hint = _OUTCOME_UNKNOWN
    if project_id is not None:
        hint = (
            f"Flow created project {project_id} but its reply named no title. Check the title "
            f"on Flow's projects page and reuse the project with --project {project_id}."
        )
    return RpcResponseUnavailableError(
        "jHPbke reply unavailable",
        route="project_create_wire",
        remediation_hint=hint,
        charged="no",
        next_action="reconcile",
    )


def _created_project(frame: object, title: str) -> ProjectInfo:
    """``[project_id, [title]]``, Flow's reply to ``jHPbke`` (#1798 spikes)."""
    row = cast("list[object]", frame) if isinstance(frame, list) else []
    project_id = row[0] if row else None
    if not isinstance(project_id, str) or not project_id.strip():  # a blank id is unusable
        raise _create_outcome_unknown()
    titles = cast("list[object]", row[1]) if len(row) > 1 and isinstance(row[1], list) else []
    saved = titles[0] if titles and isinstance(titles[0], str) else ""
    if not saved.strip():  # as the browser path: a blank title is never the saved one (#1804)
        raise _create_outcome_unknown(project_id)
    return ProjectInfo(project_id, saved, title_unconfirmed=saved != title)


async def direct_create_project(
    profile_dir: Path, title: str, *, settings: Settings | None = None
) -> ProjectInfo:
    """Create a titled project on flow.google.com over the wire (``jHPbke``, #1798).

    :class:`WireReadUnavailable` means nothing was created (stopped before the send, a 4xx,
    RPC codes all 3, 7 or 16): the caller may create through the browser. A reply lost or
    unreadable after the send raises ``RpcResponseUnavailableError``; a throttle raises
    ``RateLimitError``. Neither may be retried through the browser.
    """
    title = check_name(title, field="title")
    payload: list[Any] = ["projects/*", [None, [title]], [None, 22]]
    try:
        response, elapsed = await _execute_direct_rpc(
            profile_dir, "jHPbke", payload, settings=settings, total_s=_WRITE_TOTAL_S
        )
    except WireReadUnavailable as exc:
        if exc.reason is WireFallbackReason.REPLY_LOST:
            raise _create_outcome_unknown() from None
        raise
    frames = [p for rid, p in parse_frames(response.text) if rid == "jHPbke"]
    if not frames or frames[0] is None:
        _tokens.pop(profile_dir, None)
        codes = [e.code for e in rpc_errors(response.text) if e.rpcid == "jHPbke" and e.code]
        if codes:
            log.info("project.create_wire_rpc_error", codes=codes)  # only the numeric status
        if _RPC_THROTTLED in codes:
            raise _write_throttled("jHPbke", f"RPC status {_RPC_THROTTLED}", _THROTTLE_DEFAULT_S)
        if codes and set(codes) <= _RPC_REFUSED:
            raise WireReadUnavailable(WireFallbackReason.RPC_ERROR)
        raise _create_outcome_unknown()
    info = _created_project(frames[0], title)
    _record_wire_host(profile_dir, settings)
    log.info("project.create_wire", ms=round(elapsed * 1000))
    return info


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
    if (profile_dir / ACCOUNT_MISMATCH_FILE).is_file():  # #773: reported whatever else holds
        return {"status": WireFallbackReason.ACCOUNT_MISMATCH.value, "build": None}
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
