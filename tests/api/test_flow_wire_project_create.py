"""Direct project creation over the wire (``jHPbke``, #1798).

A write, unlike the reads in ``test_flow_wire.py``: once the POST has left, a missing or
unreadable reply means the project may exist, so it is ``RpcResponseUnavailableError``
(``charged: no``, ``next_action: reconcile``) and never a fallback. A stop before the send and
a definite refusal (HTTP 401, an RPC error frame) are :class:`WireReadUnavailable`: nothing was
created, the caller may create through the browser.
"""

from __future__ import annotations

import functools
import json
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from gflow_cli.api import flow_wire
from gflow_cli.api.flow_wire import WireFallbackReason, WireReadUnavailable
from gflow_cli.api.transports.direct_http import _gateway
from gflow_cli.errors import RateLimitError, RpcResponseUnavailableError
from tests.api.test_flow_wire import (
    _FAKE_COOKIES,
    _REPLY,
    _SIGNED_OUT_SHELL,
    _Flow,
    _home,
)

PID = "0f3c2a1e-7d4b-4c55-9a8e-1b2c3d4e5f60"


def _create_reply(frame: object) -> str:
    inner = json.dumps(json.dumps(frame))
    return f')]}}\'\n\n99\n[["wrb.fr","jHPbke",{inner},null,null,null,"generic"]]\n'


def _error_reply(code: int) -> str:
    return f')]}}\'\n\n99\n[["wrb.fr","jHPbke",null,null,null,[{code}],"generic"]]\n'


@pytest.fixture(autouse=True)
def _fresh(fresh_wire: None) -> None:
    """Module state must never leak between tests (tests/conftest.py::fresh_wire)."""


@pytest.fixture
def profile(monkeypatch: pytest.MonkeyPatch) -> Path:
    path = _home() / "profile_x"
    path.mkdir(parents=True)
    monkeypatch.setattr(flow_wire, "read_cookies_for", lambda _p: list(_FAKE_COOKIES))
    monkeypatch.setattr(flow_wire, "profile_last_version", lambda _p: "150.0.7311.42")
    return path


@pytest.fixture
def flow(monkeypatch: pytest.MonkeyPatch) -> _Flow:
    fake = _Flow()
    fake.rpc = lambda _r: httpx.Response(200, text=_create_reply([PID, ["My film"]]))
    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", functools.partial(real, transport=httpx.MockTransport(fake))
    )
    return fake


def _raise(exc: Exception) -> object:
    def handler(_r: httpx.Request) -> httpx.Response:
        raise exc

    return handler


# --- the accepted create ------------------------------------------------------------------


async def test_a_create_is_one_get_and_one_jhpbke_post_with_the_title(
    profile: Path, flow: _Flow
) -> None:
    info = await flow_wire.direct_create_project(profile, "My film")
    assert (info.project_id, info.title, info.title_unconfirmed) == (PID, "My film", False)
    assert (len(flow.gets), len(flow.posts)) == (1, 1)
    post = flow.posts[0]
    assert post.url.params["rpcids"] == "jHPbke"
    freq = json.loads(parse_qs(post.content.decode())["f.req"][0])
    assert json.loads(freq[0][0][1]) == ["projects/*", [None, ["My film"]], [None, 22]]


async def test_a_reply_title_other_than_the_requested_one_is_unconfirmed(
    profile: Path, flow: _Flow
) -> None:
    flow.rpc = lambda _r: httpx.Response(200, text=_create_reply([PID, ["My fil"]]))
    info = await flow_wire.direct_create_project(profile, "My film")
    assert (info.title, info.title_unconfirmed) == ("My fil", True)


@pytest.mark.parametrize(
    "frame", [[PID, None], [PID], [PID, [""]], [PID, ["  "]]], ids=["null", "absent", "", "blank"]
)
async def test_a_reply_with_a_blank_or_missing_title_is_reconciled_by_its_id(
    profile: Path, flow: _Flow, frame: object
) -> None:
    # The browser path never takes a blank title as saved (#1804): the project exists, its
    # title is unproven, so the caller reuses the id rather than cataloguing a title.
    flow.rpc = lambda _r: httpx.Response(200, text=_create_reply(frame))
    with pytest.raises(RpcResponseUnavailableError) as exc:
        await flow_wire.direct_create_project(profile, "My film")
    assert (exc.value.charged, exc.value.next_action) == ("no", "reconcile")
    assert PID in (exc.value.remediation_hint or "")


@pytest.mark.parametrize("pid", ["", "   ", None, 7], ids=["empty", "blank", "null", "number"])
async def test_a_reply_with_no_usable_project_id_is_reconciled(
    profile: Path, flow: _Flow, pid: object
) -> None:
    # Flow may have created a project, but this id cannot be catalogued or reused.
    flow.rpc = lambda _r: httpx.Response(200, text=_create_reply([pid, ["My film"]]))
    with pytest.raises(RpcResponseUnavailableError) as exc:
        await flow_wire.direct_create_project(profile, "My film")
    assert (exc.value.charged, exc.value.next_action) == ("no", "reconcile")


async def test_a_title_the_name_rule_refuses_sends_nothing(profile: Path, flow: _Flow) -> None:
    with pytest.raises(ValueError, match="title"):
        await flow_wire.direct_create_project(profile, "bad\x00title")
    assert flow.gets == flow.posts == []


async def test_the_write_has_its_own_longer_deadline(
    profile: Path, flow: _Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    budgets: list[float | None] = []
    real = flow_wire._execute_direct_rpc  # pyright: ignore[reportPrivateUsage]

    async def spy(*args: object, **kwargs: object) -> object:
        budgets.append(kwargs.get("total_s"))  # type: ignore[arg-type]
        return await real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(flow_wire, "_execute_direct_rpc", spy)
    await flow_wire.direct_create_project(profile, "My film")
    assert budgets == [flow_wire._WRITE_TOTAL_S]  # pyright: ignore[reportPrivateUsage]
    assert flow_wire._WRITE_TOTAL_S > flow_wire._TOTAL_S  # pyright: ignore[reportPrivateUsage]


# --- after the send: outcome unknown, never a fallback -------------------------------------


@pytest.mark.parametrize(
    "rpc",
    [
        _raise(httpx.ReadTimeout("slow")),
        _raise(httpx.ReadError("reset")),
        _raise(httpx.RemoteProtocolError("closed")),
        _raise(TimeoutError()),
        lambda _r: httpx.Response(200, text=")]}'\n\n"),
        lambda _r: httpx.Response(200, text=_create_reply("not-a-project")),
        lambda _r: httpx.Response(200, text=_create_reply([None, ["My film"]])),
        lambda _r: httpx.Response(500, text="oops"),
        lambda _r: httpx.Response(502, text=""),
        lambda _r: httpx.Response(503, text=""),
        lambda _r: httpx.Response(202, text=""),
        lambda _r: httpx.Response(204),
        lambda _r: httpx.Response(302, headers={"location": "https://accounts.google.com/"}),
        _raise(httpx.DecodingError("bad gzip")),
        lambda _r: httpx.Response(200, text=_error_reply(4)),
    ],
    ids=[
        "read-timeout",
        "read-error",
        "protocol",
        "deadline",
        "no-frame",
        "bad-frame",
        "no-id",
        "http-500",
        "http-502",
        "http-503",
        "http-202",
        "http-204",
        "http-302",
        "decoding",
        "rpc-4",
    ],
)
async def test_a_lost_or_unreadable_reply_is_outcome_unknown_not_charged(
    profile: Path, flow: _Flow, rpc: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.api.transports.direct_http import _session

    found: set[tuple[Path, str]] = set()
    monkeypatch.setattr(_session, "_found_projects", found)
    flow.rpc = rpc  # type: ignore[assignment]
    with pytest.raises(RpcResponseUnavailableError) as exc:
        await flow_wire.direct_create_project(profile, "My film")
    assert exc.value.charged == "no"
    assert exc.value.next_action == "reconcile"
    assert "My film" not in str(exc.value)
    assert found == set()


async def test_a_post_send_timeout_is_its_own_reason(profile: Path, flow: _Flow) -> None:
    flow.rpc = _raise(httpx.ReadTimeout("slow"))  # type: ignore[assignment]
    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire._execute_direct_rpc(profile, "jHPbke", [])  # pyright: ignore[reportPrivateUsage]
    assert exc.value.reason is WireFallbackReason.REPLY_LOST
    assert WireFallbackReason.REPLY_LOST is not WireFallbackReason.NETWORK


async def test_a_read_timeout_on_a_read_stays_network(profile: Path, flow: _Flow) -> None:
    flow.rpc = _raise(httpx.ReadTimeout("slow"))  # type: ignore[assignment]
    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.read_credits(profile)
    assert exc.value.reason is WireFallbackReason.NETWORK


# --- before the send, or a definite refusal: nothing created, the browser may create --------


async def test_a_signed_out_shell_stops_before_the_post(profile: Path, flow: _Flow) -> None:
    flow.shell = lambda _r: httpx.Response(200, text=_SIGNED_OUT_SHELL)
    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.direct_create_project(profile, "My film")
    assert exc.value.reason is WireFallbackReason.SIGNED_OUT_SHELL
    assert flow.posts == []


async def test_a_server_error_on_the_shell_is_pre_send(profile: Path, flow: _Flow) -> None:
    flow.shell = lambda _r: httpx.Response(500, text="oops")
    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.direct_create_project(profile, "My film")
    assert exc.value.reason is WireFallbackReason.HTTP_ERROR
    assert flow.posts == []


async def test_http_401_on_the_post_is_a_definite_refusal(profile: Path, flow: _Flow) -> None:
    flow.rpc = lambda _r: httpx.Response(401, text="")
    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.direct_create_project(profile, "My film")
    assert exc.value.reason is WireFallbackReason.HTTP_401


# gRPC INVALID_ARGUMENT, PERMISSION_DENIED, UNAUTHENTICATED: refused before anything ran.
@pytest.mark.parametrize("code", [3, 7, 16])
async def test_a_refusal_code_is_a_definite_refusal(profile: Path, flow: _Flow, code: int) -> None:
    flow.rpc = lambda _r: httpx.Response(200, text=_error_reply(code))
    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.direct_create_project(profile, "My film")
    assert exc.value.reason is WireFallbackReason.RPC_ERROR


# DEADLINE_EXCEEDED, NOT_FOUND, ABORTED, INTERNAL, UNAVAILABLE can follow a committed write;
# Flow once answered [5] after running a submit (#723).
@pytest.mark.parametrize("code", [4, 5, 10, 13, 14])
async def test_any_other_rpc_code_is_outcome_unknown(profile: Path, flow: _Flow, code: int) -> None:
    flow.rpc = lambda _r: httpx.Response(200, text=_error_reply(code))
    with pytest.raises(RpcResponseUnavailableError) as exc:
        await flow_wire.direct_create_project(profile, "My film")
    assert (exc.value.charged, exc.value.next_action) == ("no", "reconcile")


@pytest.mark.parametrize("status", [400, 403, 404])
async def test_another_4xx_on_the_post_is_a_definite_refusal(
    profile: Path, flow: _Flow, status: int
) -> None:
    flow.rpc = lambda _r: httpx.Response(status, text="")
    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.direct_create_project(profile, "My film")
    assert exc.value.reason in (WireFallbackReason.HTTP_400, WireFallbackReason.HTTP_ERROR)


@pytest.mark.parametrize("status", [500, 502, 503])
async def test_a_server_error_on_the_shell_falls_back_before_the_send(
    profile: Path, flow: _Flow, status: int
) -> None:
    flow.shell = lambda _r: httpx.Response(status, text="")
    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.direct_create_project(profile, "My film")
    assert exc.value.reason is WireFallbackReason.HTTP_ERROR
    assert flow.posts == []


async def test_a_connect_error_is_pre_send(profile: Path, flow: _Flow) -> None:
    flow.rpc = _raise(httpx.ConnectError("refused"))  # type: ignore[assignment]
    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.direct_create_project(profile, "My film")
    assert exc.value.reason is WireFallbackReason.NETWORK


async def test_a_configured_proxy_stops_before_any_request(
    profile: Path, flow: _Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(flow_wire, "getproxies", lambda: {"https": "http://127.0.0.1:9"})
    with pytest.raises(WireReadUnavailable) as exc:
        await flow_wire.direct_create_project(profile, "My film")
    assert exc.value.reason is WireFallbackReason.PROXY_CONFIGURED
    assert flow.gets == flow.posts == []


# --- throttling names project creation, not the balance --------------------------------------


@pytest.mark.parametrize(
    "rpc",
    [
        lambda _r: httpx.Response(429, text=""),
        lambda _r: httpx.Response(200, text=_error_reply(8)),
    ],
    ids=["http-429", "rpc-8"],
)
async def test_a_throttle_on_jhpbke_names_project_creation(
    profile: Path, flow: _Flow, rpc: object
) -> None:
    flow.rpc = rpc  # type: ignore[assignment]
    with pytest.raises(RateLimitError) as exc:
        await flow_wire.direct_create_project(profile, "My film")
    hint = exc.value.remediation_hint or ""
    assert "project" in hint.lower()
    assert "balance" not in hint.lower()
    assert exc.value.charged == "no"
    # The credits read is not held back by a create's throttle.
    flow.rpc = lambda _r: httpx.Response(200, text=_REPLY)
    assert (await flow_wire.read_credits(profile)).credits == 42


# --- the allow-list ------------------------------------------------------------------------


def test_jhpbke_is_a_wire_write_and_never_a_gateway_write() -> None:
    reads = flow_wire._READ_RPCIDS  # pyright: ignore[reportPrivateUsage]
    writes = flow_wire._WRITE_RPCIDS  # pyright: ignore[reportPrivateUsage]
    assert "jHPbke" in writes
    assert not reads & writes
    assert reads | writes == flow_wire._ALLOWED_RPCIDS  # pyright: ignore[reportPrivateUsage]
    assert "jHPbke" not in _gateway.WRITE_RPCIDS


async def test_a_throttled_shell_names_project_creation_and_opens_no_window(
    profile: Path, flow: _Flow
) -> None:
    healthy, flow.shell = flow.shell, lambda _r: httpx.Response(429, text="")
    with pytest.raises(RateLimitError) as exc:
        await flow_wire.direct_create_project(profile, "My film")
    hint = exc.value.remediation_hint or ""
    assert "project" in hint.lower()
    assert "balance" not in hint.lower()
    assert exc.value.route == "project_create_wire"
    assert flow.posts == []
    flow.shell = healthy
    flow.rpc = lambda _r: httpx.Response(200, text=_REPLY)
    assert (await flow_wire.read_credits(profile)).credits == 42


async def test_an_open_credits_window_does_not_block_a_create(profile: Path, flow: _Flow) -> None:
    flow.rpc = lambda _r: httpx.Response(429, text="")
    with pytest.raises(RateLimitError):
        await flow_wire.read_credits(profile)
    with pytest.raises(RateLimitError):  # the window holds the next read, nothing sent
        await flow_wire.read_credits(profile)
    flow.rpc = lambda _r: httpx.Response(200, text=_create_reply([PID, ["My film"]]))
    info = await flow_wire.direct_create_project(profile, "My film")
    assert info.project_id == PID


async def test_direct_create_project_seeds_found_projects(
    profile: Path, flow: _Flow, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.api.transports.direct_http import _session

    found: set[tuple[Path, str]] = set()
    monkeypatch.setattr(_session, "_found_projects", found)
    info = await flow_wire.direct_create_project(profile, "My film")
    assert (profile, info.project_id) in found
