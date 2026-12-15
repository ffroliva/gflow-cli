"""The direct ("wire") credits read: one shell GET, one ``nzlxg`` POST, no browser (#1229).

SCENARIO rows 1-8, 13, 14, 16, 21 (logs), 23 and 26 of
``docs/superpowers/plans/2026-11-10-flow-reader/SCENARIO.md``. Everything runs against
``httpx.MockTransport`` and fake cookie values; nothing here touches a real jar or the network.
"""

from __future__ import annotations

import asyncio
import functools
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import structlog

from gflow_cli.api import flow_wire
from gflow_cli.api.flow_wire import WireFallbackReason, WireReadUnavailable
from gflow_cli.auth.cookies import CookieStoreUnreadable
from gflow_cli.errors import NetworkError, RateLimitError

_REAL_NATIVE_OS_PROXIES = flow_wire._native_os_proxies  # pyright: ignore[reportPrivateUsage]

_FAKE_COOKIES = [("SID", "fake-sid-value"), ("__Secure-3PSID", "fake-3psid"), ("OSID", "fake-osid")]
_FAKE_AT = "AFAKEATTOKEN:1700000000000"
_SHELL = (
    '<html><script>window.WIZ_global_data = {"SNlM0e":"' + _FAKE_AT + '",'
    '"FdrFJe":"-1234567890","cfb2h":"boq_labs-flow-frontend_20261110.00_p0"};</script></html>'
)
_SIGNED_OUT_SHELL = '<html><script>window.WIZ_global_data = {"cfb2h":"boq_x"};</script></html>'
_REPLY = (
    ')]}\'\n\n58\n[["wrb.fr","nzlxg","[42,null,null,null,null,42]",null,null,null,"generic"]]\n'
)


class _Flow:
    """A scripted flow.google.com: counts requests, records what each one carried."""

    def __init__(self) -> None:
        self.gets: list[httpx.Request] = []
        self.posts: list[httpx.Request] = []
        self.shell: Callable[[httpx.Request], httpx.Response] = lambda _r: httpx.Response(
            200,
            text=_SHELL,
            headers={"set-cookie": "SIDCC=fake-reminted; Path=/; Domain=.google.com"},
        )
        self.rpc: Callable[[httpx.Request], httpx.Response] = lambda _r: httpx.Response(
            200, text=_REPLY, headers={"set-cookie": "__Secure-1PSIDCC=fake-reminted2; Path=/"}
        )

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            self.gets.append(request)
            return self.shell(request)
        self.posts.append(request)
        return self.rpc(request)


@pytest.fixture(autouse=True)
def _fresh(fresh_wire: None) -> None:
    """Module state must never leak between tests (tests/conftest.py::fresh_wire)."""


@pytest.fixture
def profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = _home() / "profile_x"
    path.mkdir(parents=True)
    monkeypatch.setattr(flow_wire, "read_cookies_for", lambda _p: list(_FAKE_COOKIES))
    monkeypatch.setattr(flow_wire, "profile_last_version", lambda _p: "150.0.7311.42")
    return path


@pytest.fixture
def flow(monkeypatch: pytest.MonkeyPatch) -> _Flow:
    """Route every ``httpx.AsyncClient`` flow_wire builds through the scripted Flow.

    The real client class is kept (follow_redirects, the cookie jar, the timeouts are
    the code under test); only its transport is swapped.
    """
    fake = _Flow()
    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", functools.partial(real, transport=httpx.MockTransport(fake))
    )
    return fake


def _home() -> Path:
    """Profiles must live under GFLOW_CLI_HOME: the wire checks that before anything else."""
    from gflow_cli.config import get_settings

    return get_settings().home / "profiles"


def _reason(exc: pytest.ExceptionInfo[WireReadUnavailable]) -> WireFallbackReason:
    return exc.value.reason


# --- the healthy read and its request budget (rows 16, 26) -------------------------------


async def test_healthy_read_is_one_get_and_one_post(profile: Path, flow: _Flow) -> None:
    info = await flow_wire.read_credits(profile)

    assert info.credits == 42
    assert len(flow.gets) == 1
    assert len(flow.posts) == 1


async def test_the_post_carries_the_shell_tokens_and_browser_headers(
    profile: Path, flow: _Flow
) -> None:
    await flow_wire.read_credits(profile)

    post = flow.posts[0]
    assert post.url.params["rpcids"] == "nzlxg"
    assert post.url.params["f.sid"] == "-1234567890"
    assert post.url.params["bl"] == "boq_labs-flow-frontend_20261110.00_p0"
    assert b"at=AFAKEATTOKEN" in post.content
    assert post.headers["x-same-domain"] == "1"
    assert post.headers["origin"] == "https://flow.google.com"
    assert post.headers["referer"] == "https://flow.google.com/"
    for request in (flow.gets[0], post):
        assert "Chrome/150.0.0.0" in request.headers["user-agent"]
        assert "python-httpx" not in request.headers["user-agent"]


async def test_a_second_read_in_the_process_reuses_at(profile: Path, flow: _Flow) -> None:
    await flow_wire.read_credits(profile)
    await flow_wire.read_credits(profile)

    assert len(flow.gets) == 1
    assert len(flow.posts) == 2


_ZERO_REPLY = (
    ")]}'\n\n10\n"
    '[["wrb.fr","nzlxg","[null,1,2,2,null,null,[1797690472,788000000]]",'
    'null,null,null,"generic"]]\n'
)


async def test_a_zero_balance_reads_as_zero_and_keeps_the_token(profile: Path, flow: _Flow) -> None:
    """#1632: the measured zero-balance frame is a reading, not an unparseable reply."""
    flow.rpc = lambda _r: httpx.Response(200, text=_ZERO_REPLY)

    assert (await flow_wire.read_credits(profile)).credits == 0
    assert (await flow_wire.read_credits(profile)).credits == 0
    assert len(flow.gets) == 1  # `at` was not dropped as after a bad reply
    assert len(flow.posts) == 2


async def test_a_zero_balance_refuses_a_direct_submit_with_exit_37(
    profile: Path, flow: _Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1632: the pre-submit gate sees the measured zero frame as 0 credits and raises exit 37;
    the balance read is the only request sent."""
    from gflow_cli.api.transports.direct_http._transport import refuse_empty_balance
    from gflow_cli.config import reset_settings
    from gflow_cli.errors import InsufficientCreditsError, exit_code_for

    flow.rpc = lambda _r: httpx.Response(200, text=_ZERO_REPLY)
    monkeypatch.setenv("GFLOW_CLI_WIRE_READS", "1")
    reset_settings()

    with pytest.raises(InsufficientCreditsError) as refused:
        await refuse_empty_balance(profile)

    assert exit_code_for(refused.value) == 37
    assert [p.url.params["rpcids"] for p in flow.posts] == ["nzlxg"]
    hint = refused.value.remediation_hint
    # Not the class default: no submit control was replaced and no cheaper model is implied.
    assert "replaced the submit control" not in hint and "cheaper" not in hint, hint
    assert "0 credits" in hint and "nothing was sent" in hint, hint
    # Nothing measured a monthly grant; an explicit --model leaves the direct route.
    assert "monthly" not in hint and "--model" in hint, hint


async def test_five_concurrent_reads_share_one_shell_get(profile: Path, flow: _Flow) -> None:
    """Row 14: the `at` fetch is single-flight under the lock."""
    results = await asyncio.gather(*(flow_wire.read_credits(profile) for _ in range(5)))

    assert [r.credits for r in results] == [42] * 5
    assert len(flow.gets) == 1
    assert len(flow.posts) == 5


async def test_the_token_cache_is_per_profile(tmp_path: Path, profile: Path, flow: _Flow) -> None:
    other = _home() / "profile_y"
    other.mkdir(parents=True)
    await flow_wire.read_credits(profile)
    await flow_wire.read_credits(other)

    assert len(flow.gets) == 2


def test_the_rpcid_allow_list_refuses_anything_but_nzlxg() -> None:
    tokens = flow_wire._Tokens(at="x", fsid="1", bl="b")  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(ValueError, match="allow-list"):
        flow_wire._rpc_request("YhhmEf", tokens, {})  # pyright: ignore[reportPrivateUsage]


# --- Set-Cookie is dropped, never fed back (row 13) --------------------------------------


async def test_set_cookie_is_never_sent_back(profile: Path, flow: _Flow) -> None:
    await flow_wire.read_credits(profile)

    built = "; ".join(f"{n}={v}" for n, v in _FAKE_COOKIES)
    assert flow.gets[0].headers["cookie"] == built
    assert flow.posts[0].headers["cookie"] == built
    assert "reminted" not in flow.posts[0].headers["cookie"]


# --- every G3 failure class (rows 1-8) ----------------------------------------------------


async def test_signed_out_shell_falls_back_and_disables_the_wire(
    profile: Path, flow: _Flow
) -> None:
    flow.shell = lambda _r: httpx.Response(200, text=_SIGNED_OUT_SHELL)

    with pytest.raises(WireReadUnavailable) as first:
        await flow_wire.read_credits(profile)
    assert _reason(first) is WireFallbackReason.SIGNED_OUT_SHELL
    assert flow.posts == []

    with pytest.raises(WireReadUnavailable) as second:
        await flow_wire.read_credits(profile)
    # The stored reason, never DISABLED: that one means the kill switch (review round, #1238).
    assert _reason(second) is WireFallbackReason.SIGNED_OUT_SHELL
    assert len(flow.gets) == 1  # the signed-out wire sends nothing


async def test_http_401_falls_back_without_retry_and_disables_the_wire(
    profile: Path, flow: _Flow
) -> None:
    flow.rpc = lambda _r: httpx.Response(401, text="")

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.HTTP_401
    assert len(flow.posts) == 1

    with pytest.raises(WireReadUnavailable) as again:
        await flow_wire.read_credits(profile)
    assert _reason(again) is WireFallbackReason.HTTP_401  # not relabelled signed_out_shell
    assert len(flow.posts) == 1


async def test_http_400_falls_back_without_retry_and_drops_the_cached_at(
    profile: Path, flow: _Flow
) -> None:
    flow.rpc = lambda _r: httpx.Response(400, text="")

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.HTTP_400
    assert len(flow.posts) == 1

    flow.rpc = lambda _r: httpx.Response(200, text=_REPLY)
    assert (await flow_wire.read_credits(profile)).credits == 42
    assert len(flow.gets) == 2  # a stale `at` is fetched again, not reused


@pytest.mark.parametrize("status", [403, 404, 418, 500, 502, 504])
async def test_any_other_status_falls_back_without_disabling(
    profile: Path, flow: _Flow, status: int
) -> None:
    """500/502/504 are not back-pressure (only 429/503 are): fall back, stay enabled, and
    drop the cached `at` so a stale token cannot stick in a long-lived process."""
    flow.rpc = lambda _r: httpx.Response(status, text="")

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.HTTP_ERROR
    assert len(flow.posts) == 1

    flow.rpc = lambda _r: httpx.Response(200, text=_REPLY)
    assert (await flow_wire.read_credits(profile)).credits == 42
    assert len(flow.gets) == 2


@pytest.mark.parametrize(
    "body",
    [
        "",
        ")]}'\n\n",
        ')]}\'\n[["wrb.fr","nzlxg",null,null,null,[3],"generic"]]\n',  # an `er`-style null frame
        ')]}\'\n[["wrb.fr","nzlxg","[\\"moved\\",42]",null,null,null,"generic"]]\n',
        ')]}\'\n[["wrb.fr","nzlxg","[-1]",null,null,null,"generic"]]\n',
        ')]}\'\n[["wrb.fr","other","[42]",null,null,null,"generic"]]\n',
        "<html>sign in</html>",
    ],
)
async def test_an_unparseable_reply_falls_back_and_never_reads_zero(
    profile: Path, flow: _Flow, body: str
) -> None:
    flow.rpc = lambda _r: httpx.Response(200, text=body)

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.UNPARSEABLE

    flow.rpc = lambda _r: httpx.Response(200, text=_REPLY)
    assert (await flow_wire.read_credits(profile)).credits == 42
    assert len(flow.gets) == 2  # the cached `at` was dropped with the bad reply


async def test_an_unreadable_cookie_store_falls_back_before_any_request(
    profile: Path, flow: _Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(_p: Path) -> list[tuple[str, str]]:
        raise CookieStoreUnreadable("PermissionError")

    monkeypatch.setattr(flow_wire, "read_cookies_for", locked)

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.STORE_UNREADABLE
    assert flow.gets == [] and flow.posts == []


async def test_a_profile_with_no_chrome_version_falls_back_before_the_cookie_read(
    profile: Path, flow: _Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Checked before the decrypt, and not reported as an unreadable store."""
    reads: list[Path] = []
    monkeypatch.setattr(flow_wire, "profile_last_version", lambda _p: None)
    monkeypatch.setattr(flow_wire, "read_cookies_for", lambda p: reads.append(p) or [])

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.NO_CHROME_VERSION
    assert reads == []
    assert flow.gets == []


@pytest.mark.parametrize(
    "error", [httpx.ConnectTimeout("t"), httpx.ReadTimeout("t"), httpx.RemoteProtocolError("p")]
)
async def test_a_network_error_falls_back_without_retry(
    profile: Path, flow: _Flow, error: Exception
) -> None:
    def fail(_r: httpx.Request) -> httpx.Response:
        raise error

    flow.shell = fail
    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.NETWORK
    assert len(flow.gets) == 1


async def test_a_connect_error_is_retried_once_then_falls_back(profile: Path, flow: _Flow) -> None:
    def refuse(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    flow.shell = refuse
    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.NETWORK
    assert len(flow.gets) == 2


async def test_one_connect_error_then_success_reads_the_balance(profile: Path, flow: _Flow) -> None:
    calls = {"n": 0}

    def flaky(_r: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, text=_SHELL)

    flow.shell = flaky
    assert (await flow_wire.read_credits(profile)).credits == 42
    assert len(flow.gets) == 2


async def test_the_whole_read_is_bounded_by_a_total_deadline(
    profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [1000.0]
    stages: list[str] = []
    monkeypatch.setattr(time, "monotonic", lambda: now[0])

    def read_cookies(_p: Path) -> list[tuple[str, str]]:
        stages.append("cookies")
        now[0] += 2.0
        return list(_FAKE_COOKIES)

    async def slow_http(request: httpx.Request) -> httpx.Response:
        stages.append(request.method)
        now[0] += 2.0
        # Yield a few loop ticks so the scheduled timeout fires and cancels this stall
        # (Python 3.11's wait_for runs the awaitable in its own task and needs more ticks).
        for _ in range(5):
            await asyncio.sleep(0)
        return httpx.Response(200, text=_SHELL if request.method == "GET" else _REPLY)

    real = httpx.AsyncClient
    monkeypatch.setattr(flow_wire, "read_cookies_for", read_cookies)
    monkeypatch.setattr(
        httpx, "AsyncClient", functools.partial(real, transport=httpx.MockTransport(slow_http))
    )

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.NETWORK
    assert stages == ["cookies", "GET", "POST"]


def test_the_client_timeouts_are_connect_3s_total_5s() -> None:
    assert flow_wire._CONNECT_S == 3.0  # pyright: ignore[reportPrivateUsage]
    assert flow_wire._TOTAL_S == 5.0  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_a_redirect_is_not_followed(profile: Path, flow: _Flow, status: int) -> None:
    flow.shell = lambda _r: httpx.Response(
        status, headers={"location": "https://accounts.google.com/ServiceLogin"}
    )

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.REDIRECT
    assert len(flow.gets) == 1
    assert all(r.url.host == "flow.google.com" for r in flow.gets)


async def test_a_redirect_on_the_post_is_not_followed(profile: Path, flow: _Flow) -> None:
    flow.rpc = lambda _r: httpx.Response(302, headers={"location": "https://accounts.google.com/"})

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.REDIRECT
    assert len(flow.posts) == 1


# --- the cookie read runs off the event loop (row 23) -------------------------------------


async def test_the_cookie_read_runs_in_a_worker_thread(
    profile: Path, flow: _Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[int] = []

    def read(_p: Path) -> list[tuple[str, str]]:
        seen.append(threading.get_ident())
        return list(_FAKE_COOKIES)

    monkeypatch.setattr(flow_wire, "read_cookies_for", read)
    await flow_wire.read_credits(profile)

    assert seen and seen[0] != threading.get_ident()


# --- no secret reaches a log line (row 21) ------------------------------------------------


async def test_failure_logs_carry_no_secret(profile: Path, flow: _Flow) -> None:
    flow.rpc = lambda _r: httpx.Response(
        200, text=f"<html>{_FAKE_AT} SID=fake-sid-value https://x/y?Signature=fake</html>"
    )
    with structlog.testing.capture_logs() as logs, pytest.raises(WireReadUnavailable):
        await flow_wire.read_credits(profile)

    rendered = repr(logs)
    for secret in ("AFAKEATTOKEN", "fake-sid-value", "fake-3psid", "fake-osid", "reminted"):
        assert secret not in rendered


def test_the_reason_never_carries_detail() -> None:
    exc = WireReadUnavailable(WireFallbackReason.NETWORK)
    assert str(exc) == "network"
    assert exc.args == ("network",)


# --- back-pressure is not a fallback (row 29) ----------------------------------------------
# A page load sends the same RPCs to a throttled account. 429 and 503 raise the page path's
# own typed errors and open a per-profile window (Retry-After, else 60 s) inside which every
# read re-raises with no request and no page; after it, the wire is tried again.


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [1000.0]
    monkeypatch.setattr(flow_wire, "_clock", lambda: now[0])
    return now


@pytest.mark.parametrize("on", ["get", "post"])
@pytest.mark.parametrize(
    ("headers", "window"),
    [({"retry-after": "7"}, 7.0), ({}, 60.0), ({"retry-after": "900"}, 60.0)],
)
async def test_429_throttles_that_profile_for_its_window(
    profile: Path, flow: _Flow, clock: list[float], on: str, headers: dict[str, str], window: float
) -> None:
    reply = lambda _r: httpx.Response(429, headers=headers)  # noqa: E731
    if on == "get":
        flow.shell = reply
    else:
        flow.rpc = reply

    with pytest.raises(RateLimitError) as first:
        await flow_wire.read_credits(profile)
    assert first.value.status == 429
    assert first.value.retry_after == window
    sent = len(flow.gets) + len(flow.posts)
    assert sent == (1 if on == "get" else 2)  # no retry

    clock[0] += 2.0  # a SECOND read inside the window: typed error, nothing sent
    with pytest.raises(RateLimitError) as second:
        await flow_wire.read_credits(profile)
    assert second.value.retry_after == pytest.approx(window - 2.0)
    assert len(flow.gets) + len(flow.posts) == sent

    clock[0] += window  # after the window the wire is tried again
    flow.shell = lambda _r: httpx.Response(200, text=_SHELL)
    flow.rpc = lambda _r: httpx.Response(200, text=_REPLY)
    assert (await flow_wire.read_credits(profile)).credits == 42


async def test_503_throttles_that_profile_with_a_network_error(
    profile: Path, flow: _Flow, clock: list[float]
) -> None:
    flow.rpc = lambda _r: httpx.Response(503)

    with pytest.raises(NetworkError) as first:
        await flow_wire.read_credits(profile)
    assert first.value.status == 503
    with pytest.raises(NetworkError):
        await flow_wire.read_credits(profile)
    assert len(flow.posts) == 1


async def test_503_on_the_shell_get_raises_network_error(profile: Path, flow: _Flow) -> None:
    flow.shell = lambda _r: httpx.Response(503)

    with pytest.raises(NetworkError):
        await flow_wire.read_credits(profile)
    assert flow.posts == []


async def test_a_throttle_on_one_profile_leaves_the_others_alone(
    tmp_path: Path, profile: Path, flow: _Flow, clock: list[float]
) -> None:
    flow.rpc = lambda _r: httpx.Response(429)
    with pytest.raises(RateLimitError):
        await flow_wire.read_credits(profile)

    flow.rpc = lambda _r: httpx.Response(200, text=_REPLY)
    other = _home() / "profile_b"
    other.mkdir(parents=True)
    assert (await flow_wire.read_credits(other)).credits == 42


# --- an RPC error envelope is unparseable, and only its numeric code is logged (row 30) ----
# An in-body RESOURCE_EXHAUSTED stays `unparseable` until a real capture shows its shape.

_NULL_FRAME = ')]}\'\n[["wrb.fr","nzlxg",null,null,null,[8],"generic"]]\n'


async def test_an_rpc_error_envelope_logs_only_its_status_code(profile: Path, flow: _Flow) -> None:
    flow.rpc = lambda _r: httpx.Response(200, text=_NULL_FRAME)

    with structlog.testing.capture_logs() as logs, pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)

    assert _reason(exc) is WireFallbackReason.UNPARSEABLE
    (event,) = [e for e in logs if e["event"] == "credits.wire_rpc_error"]
    assert event["codes"] == [8]
    assert set(event) <= {"event", "log_level", "codes"}


async def test_signed_out_is_judged_by_the_token_never_by_size(profile: Path, flow: _Flow) -> None:
    """The spike's signed-out shell was ~161 KB: only a missing SNlM0e means signed out."""
    big = "<html>" + "x" * 170_000 + _SHELL + "</html>"
    flow.shell = lambda _r: httpx.Response(200, text=big)

    assert (await flow_wire.read_credits(profile)).credits == 42


# --- per-profile state (single flight, disable, lock) ---------------------------------------


async def test_concurrent_reads_stop_after_a_signed_out_shell(profile: Path, flow: _Flow) -> None:
    """Five reads queued on the profile's lock must not each send their own GET."""
    flow.shell = lambda _r: httpx.Response(200, text=_SIGNED_OUT_SHELL)

    results = await asyncio.gather(
        *(flow_wire.read_credits(profile) for _ in range(5)), return_exceptions=True
    )

    assert len(flow.gets) == 1
    later = [r for r in results[1:] if isinstance(r, WireReadUnavailable)]
    assert [r.reason for r in later] == [WireFallbackReason.SIGNED_OUT_SHELL] * 4


async def test_concurrent_reads_during_a_429_all_raise_the_typed_error(
    profile: Path, flow: _Flow, clock: list[float]
) -> None:
    """None of them may become a page load: the caller builds no browser for these."""
    flow.shell = lambda _r: httpx.Response(429, headers={"retry-after": "5"})

    results = await asyncio.gather(
        *(flow_wire.read_credits(profile) for _ in range(5)), return_exceptions=True
    )

    assert len(flow.gets) == 1
    assert all(isinstance(r, RateLimitError) for r in results), results


async def test_a_signed_out_profile_does_not_turn_the_wire_off_for_another(
    tmp_path: Path, profile: Path, flow: _Flow
) -> None:
    flow.shell = lambda _r: httpx.Response(200, text=_SIGNED_OUT_SHELL)
    with pytest.raises(WireReadUnavailable):
        await flow_wire.read_credits(profile)

    flow.shell = lambda _r: httpx.Response(200, text=_SHELL)
    other = _home() / "profile_b"
    other.mkdir(parents=True)
    assert (await flow_wire.read_credits(other)).credits == 42

    with pytest.raises(WireReadUnavailable) as again:  # the signed-out one stays off
        await flow_wire.read_credits(profile)
    assert _reason(again) is WireFallbackReason.SIGNED_OUT_SHELL


async def test_five_profiles_read_concurrently_each_on_its_own_lock(
    tmp_path: Path, profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow shell GET on one profile must not hold the others past the read's budget."""

    async def slow(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            await asyncio.sleep(0.2)
            return httpx.Response(200, text=_SHELL)
        return httpx.Response(200, text=_REPLY)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", functools.partial(real, transport=httpx.MockTransport(slow))
    )
    monkeypatch.setattr(flow_wire, "_TOTAL_S", 0.5)
    profiles: list[Path] = []
    for name in "abcde":
        (_home() / name).mkdir(parents=True)
        profiles.append(_home() / name)

    results = await asyncio.gather(*(flow_wire.read_credits(p) for p in profiles))

    assert [r.credits for r in results] == [42] * 5


# --- request shape --------------------------------------------------------------------------


async def test_a_cookie_flow_sets_never_reaches_the_client_jar(
    profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Row 13, on the client itself: Flow's Set-Cookie must not be stored for a later send."""
    fake = _Flow()
    jars: list[httpx.Cookies] = []
    real = httpx.AsyncClient

    def build(**kwargs: object) -> httpx.AsyncClient:
        client = real(transport=httpx.MockTransport(fake), **kwargs)  # type: ignore[arg-type]
        jars.append(client.cookies)
        return client

    monkeypatch.setattr(httpx, "AsyncClient", build)
    await flow_wire.read_credits(profile)

    assert [len(jar) for jar in jars] == [0]


async def test_an_empty_jar_is_unreadable_before_any_request(
    profile: Path, flow: _Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(flow_wire, "read_cookies_for", lambda _p: [])

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.STORE_UNREADABLE
    assert flow.gets == []


async def test_both_requests_carry_chrome_fetch_metadata(profile: Path, flow: _Flow) -> None:
    await flow_wire.read_credits(profile)

    get, post = flow.gets[0].headers, flow.posts[0].headers
    assert (get["sec-fetch-site"], get["sec-fetch-mode"], get["sec-fetch-dest"]) == (
        "none",
        "navigate",
        "document",
    )
    assert (post["sec-fetch-site"], post["sec-fetch-mode"], post["sec-fetch-dest"]) == (
        "same-origin",
        "cors",
        "empty",
    )
    assert "sec-ch-ua" not in get and "sec-ch-ua" not in post  # deferred: GREASE unknown


@pytest.mark.parametrize("var", ["HTTPS_PROXY", "ALL_PROXY", "https_proxy"])
async def test_an_environment_proxy_skips_the_wire(
    profile: Path, flow: _Flow, monkeypatch: pytest.MonkeyPatch, var: str
) -> None:
    """CodeRabbit 4526220434: the browser ignores these, httpx would honour them. The real
    `getproxies` (environment, and on Windows the system proxy) decides."""
    import urllib.request

    for name in [k for k in os.environ if k.lower().endswith("_proxy")]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(var, "http://127.0.0.1:3128")
    monkeypatch.setattr(flow_wire, "getproxies", urllib.request.getproxies)
    reads: list[Path] = []
    monkeypatch.setattr(flow_wire, "read_cookies_for", lambda p: reads.append(p) or [])

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.PROXY_CONFIGURED
    assert reads == [] and flow.gets == []


async def test_the_client_ignores_the_environment(
    profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: list[dict[str, object]] = []
    real = httpx.AsyncClient

    def build(**kwargs: object) -> httpx.AsyncClient:
        built.append(kwargs)
        return real(transport=httpx.MockTransport(_Flow()), **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "AsyncClient", build)
    await flow_wire.read_credits(profile)

    assert [b.get("trust_env") for b in built] == [False]


async def test_a_configured_browser_proxy_skips_the_wire(
    profile: Path, flow: _Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Session cookies must never leave from a different IP than the browser's."""
    from gflow_cli.config import reset_settings

    reads: list[Path] = []
    monkeypatch.setattr(flow_wire, "read_cookies_for", lambda p: reads.append(p) or [])
    monkeypatch.setenv("GFLOW_CLI_BROWSER_PROXY", "http://127.0.0.1:3128")
    reset_settings()

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.PROXY_CONFIGURED
    assert reads == [] and flow.gets == []


async def test_a_blocking_cookie_read_is_bounded_by_the_deadline(
    profile: Path, flow: _Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Linux keyring that never answers must not hang the read."""

    def stuck(_p: Path) -> list[tuple[str, str]]:
        time.sleep(1.0)
        return []

    monkeypatch.setattr(flow_wire, "read_cookies_for", stuck)
    monkeypatch.setattr(flow_wire, "_TOTAL_S", 0.05)

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.STORE_UNREADABLE


# --- wire health for `gflow doctor` and `gflow_auth_status` (G6, SCENARIO row 25) ------------


@pytest.fixture
def wire_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """tests/conftest.py turns the wire off for the suite; the health probe honours that."""
    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_WIRE_READS", "1")
    reset_settings()


async def test_health_of_an_accepted_session_is_one_read_and_names_the_build(
    profile: Path, flow: _Flow, wire_on: None
) -> None:
    assert await flow_wire.health(profile) == {
        "status": "accepted",
        "build": "boq_labs-flow-frontend_20261110.00_p0",
    }
    assert (len(flow.gets), len(flow.posts)) == (1, 1)


async def test_health_asks_flow_again_for_a_profile_marked_signed_out(
    profile: Path, flow: _Flow, wire_on: None
) -> None:
    """An explicit question: the in-process mark is re-checked with one GET, never echoed."""
    flow.shell = lambda _r: httpx.Response(200, text=_SIGNED_OUT_SHELL)
    with pytest.raises(WireReadUnavailable):
        await flow_wire.read_credits(profile)  # marks it

    assert await flow_wire.health(profile) == {"status": "signed_out_shell", "build": None}
    assert (len(flow.gets), len(flow.posts)) == (2, 0)

    flow.shell = lambda _r: httpx.Response(200, text=_SHELL)  # signed back in elsewhere
    assert (await flow_wire.health(profile))["status"] == "accepted"


async def test_health_reports_a_401_as_http_401_on_every_ask(
    profile: Path, flow: _Flow, wire_on: None
) -> None:
    flow.rpc = lambda _r: httpx.Response(401, text="")

    first = await flow_wire.health(profile)
    second = await flow_wire.health(profile)

    assert first == second == {"status": "http_401", "build": None}


async def test_health_always_reads_a_fresh_shell_so_the_build_is_current(
    profile: Path, flow: _Flow, wire_on: None
) -> None:
    await flow_wire.read_credits(profile)  # caches `at` and the old build
    flow.shell = lambda _r: httpx.Response(
        200, text=_SHELL.replace("20261110.00_p0", "20261111.00_p0")
    )

    result = await flow_wire.health(profile)

    assert result == {"status": "accepted", "build": "boq_labs-flow-frontend_20261111.00_p0"}
    assert len(flow.gets) == 2


async def test_health_honours_the_settings_it_is_given(
    profile: Path, flow: _Flow, wire_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """doctor passes its own Settings; the global ones say the wire is on."""
    from gflow_cli.config import get_settings

    reads: list[Path] = []
    monkeypatch.setattr(flow_wire, "read_cookies_for", lambda p: reads.append(p) or [])
    off = get_settings().model_copy(update={"wire_reads": False})
    proxied = get_settings().model_copy(update={"browser_proxy": "http://127.0.0.1:3128"})

    assert (await flow_wire.health(profile, off))["status"] == "disabled"
    assert (await flow_wire.health(profile, proxied))["status"] == "proxy_configured"
    assert reads == [] and flow.gets == []


async def test_health_reports_a_system_or_env_proxy_like_the_read_path(
    profile: Path, flow: _Flow, wire_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1236 skips the read for ANY configured proxy; health must say so, sending nothing."""
    reads: list[Path] = []
    monkeypatch.setattr(flow_wire, "read_cookies_for", lambda p: reads.append(p) or [])
    monkeypatch.setattr(flow_wire, "getproxies", lambda: {"https": "http://127.0.0.1:3128"})

    assert await flow_wire.health(profile) == {"status": "proxy_configured", "build": None}
    assert reads == [] and flow.gets == []


def test_no_proxy_alone_is_not_a_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    """One rule for the wire reads and the direct route: ``NO_PROXY`` alone (the ``no`` key)
    configures no proxy, so a planned direct video still gets its pre-launch balance read."""
    monkeypatch.setattr(flow_wire, "getproxies", lambda: {"no": "localhost"})
    assert flow_wire.proxy_configured() is False
    monkeypatch.setattr(flow_wire, "getproxies", lambda: {"no": "x", "https": "http://p:1"})
    assert flow_wire.proxy_configured() is True


async def test_health_raises_the_security_refusal_for_a_profile_outside_home(
    tmp_path: Path, flow: _Flow, wire_on: None
) -> None:
    """Like the credits path: a refusal, not an `unexpected` status with a warning."""
    from gflow_cli.errors import SecurityError

    outside = tmp_path / "elsewhere"
    outside.mkdir()

    with pytest.raises(SecurityError):
        await flow_wire.health(outside)
    assert flow.gets == []


async def test_health_reports_an_unreadable_jar(
    profile: Path, flow: _Flow, wire_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(_p: Path) -> list[tuple[str, str]]:
        raise CookieStoreUnreadable("locked")

    monkeypatch.setattr(flow_wire, "read_cookies_for", locked)

    assert await flow_wire.health(profile) == {"status": "store_unreadable", "build": None}
    assert flow.gets == []


async def test_health_reports_throttling_and_then_sends_nothing(
    profile: Path, flow: _Flow, wire_on: None
) -> None:
    flow.rpc = lambda _r: httpx.Response(429, headers={"retry-after": "120"})

    assert await flow_wire.health(profile) == {
        "status": "throttled",
        "build": None,
        "retry_after": 60,  # Retry-After: 120, capped by _retry.parse_retry_after
    }
    sent = (len(flow.gets), len(flow.posts))
    assert (await flow_wire.health(profile))["status"] == "throttled"
    assert (len(flow.gets), len(flow.posts)) == sent


@pytest.mark.parametrize("reason", list(WireFallbackReason))
async def test_health_passes_every_fallback_reason_through(
    profile: Path, wire_on: None, monkeypatch: pytest.MonkeyPatch, reason: WireFallbackReason
) -> None:
    async def fails(_p: Path, **_kw: object) -> object:
        raise WireReadUnavailable(reason)

    monkeypatch.setattr(flow_wire, "read_credits", fails)

    assert await flow_wire.health(profile) == {"status": reason.value, "build": None}


async def test_health_turns_a_wire_bug_into_unexpected(
    profile: Path, wire_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def boom(_p: Path, **_kw: object) -> object:
        raise RuntimeError("SID=fake-sid-value")

    monkeypatch.setattr(flow_wire, "read_credits", boom)

    assert await flow_wire.health(profile) == {"status": "unexpected", "build": None}


@pytest.mark.parametrize(
    ("env", "platform", "status"),
    [
        ({"GFLOW_CLI_WIRE_READS": "0"}, "win32", "disabled"),
        ({}, "darwin", "disabled"),
        (
            {"GFLOW_CLI_WIRE_READS": "1", "GFLOW_CLI_BROWSER_PROXY": "http://127.0.0.1:3128"},
            "win32",
            "proxy_configured",
        ),
    ],
)
async def test_health_sends_nothing_when_the_wire_must_not_run(
    profile: Path,
    flow: _Flow,
    monkeypatch: pytest.MonkeyPatch,
    env: dict[str, str],
    platform: str,
    status: str,
) -> None:
    import sys

    from gflow_cli.config import reset_settings

    reads: list[Path] = []
    monkeypatch.setattr(flow_wire, "read_cookies_for", lambda p: reads.append(p) or [])
    monkeypatch.delenv("GFLOW_CLI_WIRE_READS", raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "platform", platform)
    reset_settings()

    assert await flow_wire.health(profile) == {"status": status, "build": None}
    assert reads == [] and flow.gets == [] and flow.posts == []


@pytest.mark.parametrize("label", ["boq_x<script>", "boq_" + "x" * 200, "SID=fake-sid-value", ""])
async def test_health_drops_a_build_label_that_is_not_one(
    profile: Path, flow: _Flow, wire_on: None, label: str
) -> None:
    flow.shell = lambda _r: httpx.Response(
        200, text=_SHELL.replace("boq_labs-flow-frontend_20261110.00_p0", label)
    )

    assert await flow_wire.health(profile) == {"status": "accepted", "build": None}


_SECRETS = ("fake-sid-value", "fake-3psid", "fake-osid", "AFAKEATTOKEN", "-1234567890", "reminted")


async def test_no_surface_of_the_health_probe_carries_a_secret(
    profile: Path, flow: _Flow, wire_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Names, counts and enum values only: doctor's finding, its JSON, and the MCP field."""
    import json

    from gflow_cli import auth as auth_mod
    from gflow_cli import json_output, profile_store
    from gflow_cli.auth.verification import FlowSessionOutcome, FlowSessionStatus
    from gflow_cli.config import get_settings
    from gflow_cli.mcp import tools
    from gflow_cli.services import doctor

    # The real seam: doctor resolves through settings.profile_subdir, MCP through
    # auth.profile_dir. Cookies exist only there, so probing another dir fails the test.
    real = get_settings().profile_subdir("x")
    real.mkdir(parents=True, exist_ok=True)
    assert auth_mod.profile_dir("x") == real

    def cookies(p: Path) -> list[tuple[str, str]]:
        if p != real:
            raise CookieStoreUnreadable("wrong profile probed")
        return list(_FAKE_COOKIES)

    monkeypatch.setattr(flow_wire, "read_cookies_for", cookies)
    monkeypatch.setattr(profile_store, "resolve_profile", lambda _f: "x")
    monkeypatch.setattr(tools, "_resolve_and_validate_profile", lambda _p: "x")

    async def verified(_d: Path, *, source: str = "chrome") -> FlowSessionStatus:
        return FlowSessionStatus(FlowSessionOutcome.AUTHENTICATED, user_email=None, source=source)

    monkeypatch.setattr(tools.verification, "verify_flow_profile", verified)

    findings = await asyncio.to_thread(doctor._check_wire_read, get_settings())  # pyright: ignore[reportPrivateUsage]
    report = doctor.DoctorReport(findings=tuple(findings))
    mcp = await tools.gflow_auth_status(profile="x")

    assert findings[0].summary.startswith("status=accepted ")
    assert mcp["wire"] == {"status": "accepted", "build": "boq_labs-flow-frontend_20261110.00_p0"}
    rendered = json.dumps(json_output.doctor_payload(report)) + repr(findings) + json.dumps(mcp)
    for secret in _SECRETS:
        assert secret not in rendered


def test_doctor_returns_within_the_budget_when_the_cookie_read_blocks(
    profile: Path, wire_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """asyncio.run must not wait for a stuck cookie-read thread at shutdown (review round)."""
    from gflow_cli import profile_store
    from gflow_cli.config import get_settings
    from gflow_cli.services import doctor

    release = threading.Event()

    def stuck(_p: Path) -> list[tuple[str, str]]:
        release.wait(5.0)
        return []

    monkeypatch.setattr(flow_wire, "read_cookies_for", stuck)
    monkeypatch.setattr(flow_wire, "_TOTAL_S", 0.1)
    monkeypatch.setattr(profile_store, "resolve_profile", lambda _f: "x")

    started = time.monotonic()
    [finding] = doctor._check_wire_read(get_settings())  # pyright: ignore[reportPrivateUsage]
    elapsed = time.monotonic() - started
    release.set()

    assert finding.summary.startswith("status=store_unreadable")
    assert elapsed < 2.0, elapsed


# --- the model catalog read (#1550): the same shell and rules, rpcid HTrJv ---------------


def _htrjv_reply(payload: object) -> str:
    import json

    inner = json.dumps(payload)
    return ")]}'\n" + json.dumps([["wrb.fr", "HTrJv", inner, None, None, None, "generic"]]) + "\n"


async def test_the_catalog_read_posts_htrjv_and_returns_its_payload(
    profile: Path, flow: _Flow
) -> None:
    families = [["Veo 3.1 - Lite", [["veo_3_1_t2v_lite"]], True, "veo_3_1_lite"]]
    flow.rpc = lambda _r: httpx.Response(200, text=_htrjv_reply([families]))

    assert await flow_wire.read_model_catalog(profile) == [families]
    assert flow.posts[0].url.params["rpcids"] == "HTrJv"
    assert len(flow.gets) == 1


async def test_a_catalog_reply_without_htrjv_is_unparseable(profile: Path, flow: _Flow) -> None:
    flow.rpc = lambda _r: httpx.Response(200, text=_REPLY)  # an nzlxg frame, not HTrJv

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_model_catalog(profile)
    assert _reason(exc) is WireFallbackReason.UNPARSEABLE


async def test_an_undecodable_catalog_frame_is_unparseable(profile: Path, flow: _Flow) -> None:
    import json

    frame = [["wrb.fr", "HTrJv", "{not json", None, None, None, "generic"]]
    reply = ")]}'\n" + json.dumps(frame) + "\n"
    flow.rpc = lambda _r: httpx.Response(200, text=reply)

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_model_catalog(profile)
    assert _reason(exc) is WireFallbackReason.UNPARSEABLE


# --- #1242: signed-out mark TTL, health() preservation, passed settings, session_recovered ---


async def test_signed_out_mark_expires_after_ttl_and_recovers(
    profile: Path, flow: _Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1242(1): a signed-out mark suppresses rapid repeats, then lifts after its TTL."""
    now = [1000.0]
    monkeypatch.setattr(flow_wire, "_clock", lambda: now[0])

    flow.shell = lambda _r: httpx.Response(200, text=_SIGNED_OUT_SHELL)
    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.SIGNED_OUT_SHELL

    # Before TTL expiry, repeats do not touch Flow again.
    now[0] += flow_wire._SIGNED_OUT_TTL_S - 1.0  # pyright: ignore[reportPrivateUsage]
    flow.shell = lambda _r: httpx.Response(200, text=_SHELL)
    with pytest.raises(WireReadUnavailable):
        await flow_wire.read_credits(profile)
    assert (len(flow.gets), len(flow.posts)) == (1, 0)

    # Past TTL expiry and still signed out -> re-probes once and re-marks.
    now[0] += 2.0
    flow.shell = lambda _r: httpx.Response(200, text=_SIGNED_OUT_SHELL)
    with pytest.raises(WireReadUnavailable) as exc2:
        await flow_wire.read_credits(profile)
    assert _reason(exc2) is WireFallbackReason.SIGNED_OUT_SHELL
    assert len(flow.gets) == 2

    # Past the second TTL expiry and signed back in -> recovers cleanly.
    now[0] += flow_wire._SIGNED_OUT_TTL_S + 1.0  # pyright: ignore[reportPrivateUsage]
    flow.shell = lambda _r: httpx.Response(200, text=_SHELL)
    info = await flow_wire.read_credits(profile)
    assert info.credits == 42
    assert (len(flow.gets), len(flow.posts)) == (3, 1)
    assert profile not in flow_wire._signed_out  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    "failure_mode",
    ["store_unreadable", "network", "proxy_configured", "throttled", "unexpected"],
)
async def test_health_preserves_signed_out_mark_when_flow_never_answers(
    profile: Path,
    flow: _Flow,
    wire_on: None,
    monkeypatch: pytest.MonkeyPatch,
    failure_mode: str,
) -> None:
    """#1242(2): health() only drops an existing signed-out mark when Flow actually answers."""
    flow.shell = lambda _r: httpx.Response(200, text=_SIGNED_OUT_SHELL)
    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.SIGNED_OUT_SHELL

    with monkeypatch.context() as m:
        if failure_mode == "store_unreadable":

            def unreadable(_p: Path) -> list[tuple[str, str]]:
                raise CookieStoreUnreadable("locked")

            m.setattr(flow_wire, "read_cookies_for", unreadable)
        elif failure_mode == "network":

            def down(_r: httpx.Request) -> httpx.Response:
                raise httpx.ConnectError("offline")

            m.setattr(flow, "shell", down)
        elif failure_mode == "proxy_configured":
            m.setattr(flow_wire, "getproxies", lambda: {"https": "http://127.0.0.1:3128"})
        elif failure_mode == "throttled":
            flow_wire._throttled[profile] = (flow_wire._clock() + 30.0, 429)  # pyright: ignore[reportPrivateUsage]
        elif failure_mode == "unexpected":

            async def boom(_p: Path, **_kw: object) -> object:
                raise RuntimeError("boom")

            m.setattr(flow_wire, "read_credits", boom)

        probe = await flow_wire.health(profile)
        assert probe["status"] == failure_mode

    flow_wire._throttled.pop(profile, None)  # pyright: ignore[reportPrivateUsage]
    flow.gets.clear()
    flow.shell = lambda _r: httpx.Response(200, text=_SHELL)
    with pytest.raises(WireReadUnavailable) as after:
        await flow_wire.read_credits(profile)
    assert _reason(after) is WireFallbackReason.SIGNED_OUT_SHELL
    assert flow.gets == []

    # When health() does reach Flow and Flow returns 401, the mark updates to HTTP_401.
    flow.rpc = lambda _r: httpx.Response(401, text="")
    assert await flow_wire.health(profile) == {"status": "http_401", "build": None}
    with pytest.raises(WireReadUnavailable) as after_401:
        await flow_wire.read_credits(profile)
    assert _reason(after_401) is WireFallbackReason.HTTP_401


async def test_health_honours_unproxied_settings_when_global_settings_has_proxy(
    profile: Path,
    flow: _Flow,
    wire_on: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1242(4): read_credits and health() use the passed Settings, not global settings."""
    from gflow_cli.config import get_settings, reset_settings

    monkeypatch.setenv("GFLOW_CLI_BROWSER_PROXY", "http://127.0.0.1:3128")
    reset_settings()
    unproxied = get_settings().model_copy(update={"browser_proxy": None, "wire_reads": True})

    # `NO_PROXY` alone emits key "no" from urllib.request.getproxies() and is not a proxy.
    monkeypatch.setattr(flow_wire, "getproxies", lambda: {"no": "localhost"})

    result = await flow_wire.health(profile, unproxied)
    assert result["status"] == "accepted"

    flow_wire.reset_state()
    info = await flow_wire.read_credits(profile, settings=unproxied)
    assert info.credits == 42


async def test_health_calls_session_recovered_before_probing(
    profile: Path, flow: _Flow, wire_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1242(5): health() delegates mark/token reset to session_recovered."""
    from gflow_cli.config import get_settings

    calls: list[Path] = []
    real = flow_wire.session_recovered

    def spy(p: Path) -> None:
        calls.append(p)
        real(p)

    monkeypatch.setattr(flow_wire, "session_recovered", spy)
    off = get_settings().model_copy(update={"wire_reads": False})
    assert (await flow_wire.health(profile, off))["status"] == "disabled"
    assert calls == []

    proxied = get_settings().model_copy(update={"browser_proxy": "http://127.0.0.1:3128"})
    assert (await flow_wire.health(profile, proxied))["status"] == "proxy_configured"
    assert calls == []

    assert (await flow_wire.health(profile))["status"] == "accepted"
    assert calls == [profile]


async def test_no_proxy_env_does_not_hide_native_os_proxy(
    profile: Path, flow: _Flow, wire_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1242 review: NO_PROXY alone must not bypass an active native OS proxy."""
    import sys
    import urllib.request

    for name in [k for k in os.environ if k.lower().endswith("_proxy")]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "localhost")
    monkeypatch.setattr(flow_wire, "getproxies", urllib.request.getproxies)
    monkeypatch.setattr(flow_wire, "_native_os_proxies", _REAL_NATIVE_OS_PROXIES)
    monkeypatch.setattr(sys, "platform", "win32")

    os_proxies: dict[str, str] = {"https": "http://127.0.0.1:8888"}
    monkeypatch.setattr(urllib.request, "getproxies_registry", lambda: os_proxies, raising=False)

    assert await flow_wire.health(profile) == {"status": "proxy_configured", "build": None}
    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.PROXY_CONFIGURED

    os_proxies.clear()
    assert (await flow_wire.health(profile))["status"] == "accepted"


async def test_overlapping_failed_health_probe_does_not_undo_newer_recovery(
    profile: Path, flow: _Flow, wire_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1242 review: an older failing health() probe must not restore a recovered mark."""
    flow.shell = lambda _r: httpx.Response(200, text=_SIGNED_OUT_SHELL)
    with pytest.raises(WireReadUnavailable):
        await flow_wire.read_credits(profile)

    probe_a_waiting = asyncio.Event()
    release_probe_a = asyncio.Event()
    calls = 0

    async def fake_read_cookies(_p: Path) -> list[tuple[str, str]]:
        nonlocal calls
        calls += 1
        if calls == 1:
            probe_a_waiting.set()
            await release_probe_a.wait()
            raise CookieStoreUnreadable("locked")
        return list(_FAKE_COOKIES)

    monkeypatch.setattr(flow_wire, "_read_cookies", fake_read_cookies)
    flow.shell = lambda _r: httpx.Response(200, text=_SHELL)

    probe_a = asyncio.create_task(flow_wire.health(profile))
    await probe_a_waiting.wait()

    # Newer probe B succeeds while probe A is stuck reading cookies.
    assert (await flow_wire.health(profile))["status"] == "accepted"

    release_probe_a.set()
    assert (await probe_a)["status"] == "store_unreadable"

    # Recovery from probe B must remain active for subsequent credit reads.
    assert profile not in flow_wire._signed_out  # pyright: ignore[reportPrivateUsage]
    assert (await flow_wire.read_credits(profile)).credits == 42

    # External session_recovered() while probe_c is stuck must NOT have probe_c restore stale mark.
    flow_wire._mark_signed_out(profile, WireFallbackReason.SIGNED_OUT_SHELL)  # pyright: ignore[reportPrivateUsage]
    probe_c_waiting = asyncio.Event()
    release_probe_c = asyncio.Event()

    async def stuck_then_fail(_p: Path) -> list[tuple[str, str]]:
        probe_c_waiting.set()
        await release_probe_c.wait()
        raise CookieStoreUnreadable("locked")

    monkeypatch.setattr(flow_wire, "_read_cookies", stuck_then_fail)
    probe_c = asyncio.create_task(flow_wire.health(profile))
    await probe_c_waiting.wait()
    flow_wire.session_recovered(profile)
    release_probe_c.set()
    assert (await probe_c)["status"] == "store_unreadable"
    assert flow_wire._active_signed_out(profile) is None  # pyright: ignore[reportPrivateUsage]

    # Reverse interleaving: failed probe restores BEFORE in-flight accepted POST returns.
    post_waiting = asyncio.Event()
    release_post = asyncio.Event()
    fail_cookie = asyncio.Event()
    cookie_started = asyncio.Event()
    call_idx = 0

    async def staggered_cookies(_p: Path) -> list[tuple[str, str]]:
        nonlocal call_idx
        call_idx += 1
        if call_idx == 1:
            cookie_started.set()
            await fail_cookie.wait()
            raise CookieStoreUnreadable("locked")
        return list(_FAKE_COOKIES)

    real_send = flow_wire._send  # pyright: ignore[reportPrivateUsage]

    async def paused_send(client: httpx.AsyncClient, request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            post_waiting.set()
            await release_post.wait()
        return await real_send(client, request)

    flow_wire._mark_signed_out(profile, WireFallbackReason.SIGNED_OUT_SHELL)  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(flow_wire, "_read_cookies", staggered_cookies)
    monkeypatch.setattr(flow_wire, "_send", paused_send)
    probe_d = asyncio.create_task(flow_wire.health(profile))
    await cookie_started.wait()
    reader_e = asyncio.create_task(flow_wire.read_credits(profile))
    await post_waiting.wait()

    # Probe D fails cookie read and restores _signed_out while reader_e's POST is in flight.
    fail_cookie.set()
    assert (await probe_d)["status"] == "store_unreadable"
    assert flow_wire._active_signed_out(profile) is not None  # pyright: ignore[reportPrivateUsage]

    # reader_e's accepted POST finishes and must clear the restored mark.
    release_post.set()
    assert (await reader_e).credits == 42
    assert profile not in flow_wire._signed_out  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(flow_wire, "_send", real_send)
    assert (await flow_wire.read_credits(profile)).credits == 42


@pytest.mark.parametrize(
    ("expected_status", "setup_kind"),
    [
        ("http_400", "status_400"),
        ("http_error", "status_500"),
        ("redirect", "status_302"),
        ("unparseable", "bad_rpc_body"),
    ],
)
async def test_health_does_not_restore_signed_out_on_flow_response_errors(
    profile: Path,
    flow: _Flow,
    wire_on: None,
    expected_status: str,
    setup_kind: str,
) -> None:
    """Flow-answered failures (http_400/http_error/redirect/unparseable) never restore a mark."""
    flow_wire._mark_signed_out(profile, WireFallbackReason.SIGNED_OUT_SHELL)  # pyright: ignore[reportPrivateUsage]
    if setup_kind == "status_400":
        flow.shell = lambda _r: httpx.Response(400)
    elif setup_kind == "status_500":
        flow.shell = lambda _r: httpx.Response(500)
    elif setup_kind == "status_302":
        flow.shell = lambda _r: httpx.Response(
            302, headers={"location": "https://accounts.google.com/"}
        )
    elif setup_kind == "bad_rpc_body":
        flow.rpc = lambda _r: httpx.Response(200, text="not-batchexecute")

    result = await flow_wire.health(profile)
    assert result["status"] == expected_status
    assert flow_wire._active_signed_out(profile) is None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    ("expected_status", "failure_kind"),
    [
        ("store_unreadable", "store_unreadable"),
        ("no_chrome_version", "no_chrome_version"),
        ("proxy_configured", "proxy_configured"),
        ("network", "network"),
        ("disabled", "disabled"),
        ("unexpected", "unexpected"),
    ],
)
async def test_health_preserves_signed_out_across_all_pre_response_reasons(
    profile: Path,
    flow: _Flow,
    wire_on: None,
    monkeypatch: pytest.MonkeyPatch,
    expected_status: str,
    failure_kind: str,
) -> None:
    """All pre-response failure reasons preserve an existing active signed-out mark."""
    from gflow_cli.config import get_settings

    flow_wire._mark_signed_out(profile, WireFallbackReason.HTTP_401)  # pyright: ignore[reportPrivateUsage]
    settings = get_settings()

    if failure_kind == "store_unreadable":

        async def _unreadable(_p: Path) -> list[tuple[str, str]]:
            raise CookieStoreUnreadable("locked")

        monkeypatch.setattr(flow_wire, "_read_cookies", _unreadable)
    elif failure_kind == "no_chrome_version":
        monkeypatch.setattr(flow_wire, "profile_last_version", lambda _p: None)
    elif failure_kind == "proxy_configured":
        settings = settings.model_copy(update={"browser_proxy": "http://127.0.0.1:3128"})
    elif failure_kind == "network":

        async def _boom(_c: httpx.AsyncClient, _r: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("timed out")

        monkeypatch.setattr(flow_wire, "_send", _boom)
    elif failure_kind == "disabled":
        settings = settings.model_copy(update={"wire_reads": False})
    elif failure_kind == "unexpected":

        async def _unexpected(*_a: object, **_k: object) -> object:
            raise RuntimeError("boom")

        monkeypatch.setattr(flow_wire, "read_credits", _unexpected)

    result = await flow_wire.health(profile, settings=settings)
    assert result["status"] == expected_status
    active = flow_wire._active_signed_out(profile)  # pyright: ignore[reportPrivateUsage]
    assert active is not None and active[1] is WireFallbackReason.HTTP_401


# --- the project listing page (#1799): UpteDb, 100 rows a page, the token in slot 2 -------


def _uptedb_reply(payload: object) -> str:
    import json

    inner = json.dumps(payload)
    return ")]}'\n" + json.dumps([["wrb.fr", "UpteDb", inner, None, None, None, "generic"]]) + "\n"


async def test_the_project_page_read_posts_uptedb_with_the_page_size_and_token(
    profile: Path, flow: _Flow
) -> None:
    import json

    page = [[["p1", ["Title one", None, [1]]]], "next-token"]
    flow.rpc = lambda _r: httpx.Response(200, text=_uptedb_reply(page))

    assert await flow_wire.read_project_page(profile, "tok") == page
    post = flow.posts[0]
    assert post.url.params["rpcids"] == "UpteDb"
    from urllib.parse import parse_qs

    f_req = json.loads(parse_qs(post.content.decode())["f.req"][0])
    assert json.loads(f_req[0][0][1]) == ["projects/*", 100, "tok", None, None, None, [1]]


async def test_a_project_page_reply_without_uptedb_is_unparseable(
    profile: Path, flow: _Flow
) -> None:
    flow.rpc = lambda _r: httpx.Response(200, text=_REPLY)  # an nzlxg frame, not UpteDb

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_project_page(profile, None)
    assert _reason(exc) is WireFallbackReason.UNPARSEABLE


async def test_a_project_page_gets_a_longer_budget_than_a_credits_read(
    profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Flow answers a 100-row page in ~3 s, near the 5 s credits budget (#1799)."""
    monkeypatch.setattr(flow_wire, "_TOTAL_S", 0.05)
    monkeypatch.setattr(flow_wire, "_PROJECT_PAGE_TOTAL_S", 5.0)

    async def _slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.2)
        if request.method == "GET":
            return httpx.Response(200, text=_SHELL)
        rpcid = request.url.params["rpcids"]
        text = _uptedb_reply([[], None]) if rpcid == "UpteDb" else _REPLY
        return httpx.Response(200, text=text)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", functools.partial(real, transport=httpx.MockTransport(_slow))
    )

    assert await flow_wire.read_project_page(profile, None) == [[], None]
    flow_wire.reset_state()
    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert _reason(exc) is WireFallbackReason.NETWORK


def _slow_page_flow(monkeypatch: pytest.MonkeyPatch, cookie_s: float, http_s: float) -> None:
    async def _slow_cookies(_p: Path) -> list[tuple[str, str]]:
        await asyncio.sleep(cookie_s)
        return list(_FAKE_COOKIES)

    async def _slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(http_s)
        if request.method == "GET":
            return httpx.Response(200, text=_SHELL)
        return httpx.Response(200, text=_uptedb_reply([[], None]))

    real = httpx.AsyncClient
    monkeypatch.setattr(flow_wire, "_read_cookies", _slow_cookies)
    monkeypatch.setattr(
        httpx, "AsyncClient", functools.partial(real, transport=httpx.MockTransport(_slow))
    )


async def test_a_project_page_budget_covers_the_cookie_read_and_the_http_work(
    profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1821 review: a slow cookie read leaves the HTTP work only what remains of the budget."""
    monkeypatch.setattr(flow_wire, "_PROJECT_PAGE_TOTAL_S", 0.6)
    _slow_page_flow(monkeypatch, cookie_s=0.4, http_s=0.2)  # 0.4 + GET 0.2 + POST 0.2 > 0.6

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_project_page(profile, None)
    assert _reason(exc) is WireFallbackReason.NETWORK


async def test_a_cookie_read_past_the_page_budget_is_store_unreadable(
    profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(flow_wire, "_PROJECT_PAGE_TOTAL_S", 0.1)
    _slow_page_flow(monkeypatch, cookie_s=1.0, http_s=0.0)

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_project_page(profile, None)
    assert _reason(exc) is WireFallbackReason.STORE_UNREADABLE


def _uptedb_error(code: int) -> str:
    import json

    envelope = [["wrb.fr", "UpteDb", None, None, None, [code], "generic"]]
    return ")]}'\n" + json.dumps(envelope) + "\n"


async def test_an_in_band_rpc_error_on_a_project_page_is_a_refusal_not_unparseable(
    profile: Path, flow: _Flow
) -> None:
    """Flow answered with a status code (3 is what an oversized page gets, #1799 spike)."""
    flow.rpc = lambda _r: httpx.Response(200, text=_uptedb_error(3))

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_project_page(profile, None)
    assert _reason(exc) is WireFallbackReason.RPC_ERROR


async def test_an_in_band_throttle_code_on_a_project_page_is_a_rate_limit(
    profile: Path, flow: _Flow
) -> None:
    """RESOURCE_EXHAUSTED (8) in-band is the same throttle an HTTP 429 is."""
    flow.rpc = lambda _r: httpx.Response(200, text=_uptedb_error(8))

    with pytest.raises(RateLimitError) as exc:
        await flow_wire.read_project_page(profile, None)
    assert exc.value.retry_after is not None


async def test_an_in_band_throttle_holds_the_next_read_for_its_window(
    profile: Path, flow: _Flow, clock: list[float]
) -> None:
    flow.rpc = lambda _r: httpx.Response(200, text=_uptedb_error(8))
    with pytest.raises(RateLimitError):
        await flow_wire.read_project_page(profile, None)
    sent = len(flow.posts)

    clock[0] += 2.0  # a second read inside the window: typed error, nothing sent
    with pytest.raises(RateLimitError):
        await flow_wire.read_project_page(profile, None)
    assert len(flow.posts) == sent


# --- one project's contents (#1815): Zzl0ze, the project page's own listing --------------

_PROJECT = "515c6647-ffa3-4948-a26d-dbc7f124ebf1"


def _zzl0ze_reply(payload: object) -> str:
    import json

    inner = json.dumps(payload)
    return ")]}'\n" + json.dumps([["wrb.fr", "Zzl0ze", inner, None, None, None, "generic"]]) + "\n"


async def test_the_project_contents_read_posts_zzl0ze_as_the_project_page_does(
    profile: Path, flow: _Flow
) -> None:
    import json
    from urllib.parse import parse_qs

    contents = [None, [], [], None, None, None, None, [None, None, None, None, 1]]
    flow.rpc = lambda _r: httpx.Response(200, text=_zzl0ze_reply(contents))

    assert await flow_wire.read_project_contents(profile, _PROJECT) == contents
    post = flow.posts[0]
    assert post.url.params["rpcids"] == "Zzl0ze"
    f_req = json.loads(parse_qs(post.content.decode())["f.req"][0])
    assert json.loads(f_req[0][0][1]) == [f"projects/{_PROJECT}", None, None, None, [1]]


async def test_a_not_found_contents_reply_carries_its_status_code(
    profile: Path, flow: _Flow
) -> None:
    import json

    error = json.dumps([["wrb.fr", "Zzl0ze", None, None, None, [5], "generic"]])
    flow.rpc = lambda _r: httpx.Response(200, text=")]}'\n" + error + "\n")

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_project_contents(profile, _PROJECT)
    assert _reason(exc) is WireFallbackReason.RPC_ERROR
    assert exc.value.codes == (5,)


async def test_a_project_id_that_is_not_a_uuid_is_never_sent(profile: Path, flow: _Flow) -> None:
    with pytest.raises(ValueError, match="project id"):
        await flow_wire.read_project_contents(profile, "p1/../x")
    assert flow.posts == []


# --- the video upscale's token-free reads (#1554): reply text, a budget sized for a GIF ------


@pytest.mark.parametrize("rpcid", ["as29s", "QZasKb", "jwpduf", "Zzl0ze"])
async def test_an_upscale_read_returns_the_whole_reply_text(
    profile: Path, flow: _Flow, rpcid: str
) -> None:
    flow.rpc = lambda _r: httpx.Response(200, text="reply-body")

    assert await flow_wire.read_text(profile, rpcid, ["wf"]) == "reply-body"
    assert flow.posts[0].url.params["rpcids"] == rpcid


async def test_an_upscale_read_outside_the_allow_list_is_refused(profile: Path) -> None:
    with pytest.raises(ValueError, match="allow-list"):
        await flow_wire.read_text(profile, "p0UkFb", [])


@pytest.mark.parametrize(
    ("rpcid", "budget"),
    [
        ("QZasKb", "_UPSCALE_GIF_TOTAL_S"),
        ("as29s", "_UPSCALE_READ_TOTAL_S"),
        ("jwpduf", "_UPSCALE_READ_TOTAL_S"),
        ("Zzl0ze", "_UPSCALE_READ_TOTAL_S"),
    ],
)
async def test_only_the_gif_read_gets_the_long_budget(
    profile: Path, monkeypatch: pytest.MonkeyPatch, rpcid: str, budget: str
) -> None:
    """A ``QZasKb`` reply is the whole GIF (7.6 MB in 4.5 s measured); the others are small."""
    seen: dict[str, object] = {}

    async def _spy(_p: Path, rpcid: str, payload: object = None, **kw: object) -> object:
        seen.update(kw)
        return httpx.Response(200, text="x"), 0.0

    monkeypatch.setattr(flow_wire, "_execute_direct_rpc", _spy)
    await flow_wire.read_text(profile, rpcid, [None, "wf"])
    assert seen["total_s"] == getattr(flow_wire, budget)
    assert flow_wire._UPSCALE_READ_TOTAL_S < flow_wire._UPSCALE_GIF_TOTAL_S  # pyright: ignore[reportPrivateUsage]


def _rpc_error(rpcid: str, code: int) -> str:
    import json

    envelope = [["wrb.fr", rpcid, None, None, None, [code], "generic"]]
    return ")]}'\n" + json.dumps(envelope) + "\n"


async def test_an_in_band_throttle_on_an_upscale_read_is_a_rate_limit(
    profile: Path, flow: _Flow, clock: list[float]
) -> None:
    flow.rpc = lambda _r: httpx.Response(200, text=_rpc_error("jwpduf", 8))

    with pytest.raises(RateLimitError) as exc:
        await flow_wire.read_text(profile, "jwpduf", [None, None, [["wf"]]])
    assert exc.value.route == "upscale_wire"
    sent = len(flow.posts)
    clock[0] += 2.0  # the next upscale read inside the window sends nothing
    with pytest.raises(RateLimitError):
        await flow_wire.read_text(profile, "as29s", ["wf"])
    assert len(flow.posts) == sent


async def test_an_error_frame_for_the_upscale_rpc_falls_back(profile: Path, flow: _Flow) -> None:
    flow.rpc = lambda _r: httpx.Response(200, text=_rpc_error("as29s", 5))

    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_text(profile, "as29s", ["wf"])
    assert _reason(exc) is WireFallbackReason.RPC_ERROR


async def test_an_error_frame_for_another_rpc_is_not_this_reads_failure(
    profile: Path, flow: _Flow
) -> None:
    flow.rpc = lambda _r: httpx.Response(200, text=_rpc_error("nzlxg", 8))

    assert "nzlxg" in await flow_wire.read_text(profile, "as29s", ["wf"])


@pytest.mark.parametrize("throttled_first", ["as29s", "nzlxg"])
async def test_upscale_and_credits_reads_keep_separate_throttle_windows(
    profile: Path, flow: _Flow, throttled_first: str
) -> None:
    """A credits 429 does not hold an upscale read, nor an upscale 429 the credits read."""

    def rpc(request: httpx.Request) -> httpx.Response:
        if request.url.params["rpcids"] == throttled_first:
            return httpx.Response(429)
        return httpx.Response(200, text=_REPLY)

    flow.rpc = rpc
    with pytest.raises(RateLimitError) as exc:
        if throttled_first == "as29s":
            await flow_wire.read_text(profile, "as29s", ["wf"])
        else:
            await flow_wire.read_credits(profile)
    assert exc.value.route == ("upscale_wire" if throttled_first == "as29s" else "credits_wire")

    if throttled_first == "as29s":
        await flow_wire.read_credits(profile)  # not held by the upscale window
    else:
        await flow_wire.read_text(profile, "as29s", ["wf"])
