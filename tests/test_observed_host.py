# SPDX-License-Identifier: MIT
"""Per-profile observed Flow host storage and recording on existing paths (#1212).

Host is a recorded observation with a UTC timestamp, never a capability claim
(AGENTS.md, Host-Membership Discipline). Storage mirrors `.gflow_account` and
`.gflow_locale` inside each profile directory.
"""

from __future__ import annotations

import functools
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from playwright.async_api import Error as PlaywrightError

from gflow_cli import profile_store as ps
from gflow_cli.api import flow_wire
from gflow_cli.api._flow_bootstrap import AccountBootstrap
from gflow_cli.api.transports._common import (
    migrated_route,
    observed_flow_host,
    record_observed_host,
)
from gflow_cli.auth import renew, verification
from gflow_cli.auth.verification import FlowSessionOutcome, FlowSessionStatus
from gflow_cli.config import Settings, get_settings

# --- profile_store storage ------------------------------------------------------------


def test_unobserved_profile_reads_as_none(tmp_path: Path) -> None:
    assert ps.read_observed_host(tmp_path) is None


@pytest.mark.parametrize("host", ["flow.google.com", "labs.google"])
def test_write_and_read_observed_host_round_trip(tmp_path: Path, host: str) -> None:
    when = datetime(2026, 12, 3, 20, 30, 15, tzinfo=UTC)
    ps.write_observed_host(tmp_path, host, observed_at=when)

    raw = json.loads((tmp_path / ps.OBSERVED_HOST_FILE).read_text(encoding="utf-8"))
    assert raw == {"host": host, "observed_at": "2026-12-03T20:30:15Z"}

    obs = ps.read_observed_host(tmp_path)
    assert obs == ps.ObservedHost(host=host, observed_at=when)


def test_later_observation_overwrites_earlier(tmp_path: Path) -> None:
    t1 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
    ps.write_observed_host(tmp_path, "labs.google", observed_at=t1)
    ps.write_observed_host(tmp_path, "flow.google.com", observed_at=t2)

    assert ps.read_observed_host(tmp_path) == ps.ObservedHost(
        host="flow.google.com", observed_at=t2
    )


def test_unknown_host_is_ignored_on_write(tmp_path: Path) -> None:
    ps.write_observed_host(tmp_path, "example.com")
    assert not (tmp_path / ps.OBSERVED_HOST_FILE).exists()
    assert ps.read_observed_host(tmp_path) is None


def test_write_never_raises_or_creates_missing_dir(tmp_path: Path) -> None:
    missing = tmp_path / "does" / "not" / "exist"
    ps.write_observed_host(missing, "flow.google.com")
    assert not missing.exists()
    assert ps.read_observed_host(missing) is None


@pytest.mark.parametrize(
    "payload",
    [
        b"not json",
        b"[]",
        b'{"host": "evil.example", "observed_at": "2026-12-03T20:00:00Z"}',
        b'{"host": "flow.google.com", "observed_at": "not-a-date"}',
        b'{"host": "flow.google.com", "observed_at": "2026-12-03T20:00:00"}',  # naive tz
        b'{"host": "flow.google.com"}',
        b"\xff\xfe\x00bad",
    ],
    ids=[
        "not-json",
        "not-dict",
        "unknown-host",
        "bad-date",
        "naive-datetime",
        "missing-timestamp",
        "non-utf8",
    ],
)
def test_corrupt_observed_host_file_degrades_to_none(tmp_path: Path, payload: bytes) -> None:
    (tmp_path / ps.OBSERVED_HOST_FILE).write_bytes(payload)
    assert ps.read_observed_host(tmp_path) is None


def test_observed_host_for_resolves_profile_and_rejects_traversal() -> None:
    pdir = ps.profile_dir("alice")
    pdir.mkdir(parents=True)
    when = datetime(2026, 12, 3, 18, 0, 0, tzinfo=UTC)
    ps.write_observed_host(pdir, "flow.google.com", observed_at=when)

    assert ps.observed_host_for("alice") == ps.ObservedHost(
        host="flow.google.com", observed_at=when
    )
    assert ps.observed_host_for("unknown_profile") is None
    assert ps.observed_host_for("../alice") is None
    assert ps.observed_host_for("a/b") is None
    assert ps.observed_host_for("") is None


# --- URL classification and migrated_route -------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://flow.google.com/", "flow.google.com"),
        ("https://flow.google.com/project/abc-123", "flow.google.com"),
        ("https://labs.google/fx/tools/flow?hl=en", "labs.google"),
        ("https://labs.google/fx/pt/tools/flow/project/abc", "labs.google"),
        ("https://flow.google.com/about", None),
        ("https://flow.google.com/404?reason=project", None),
        ("https://labs.google/fx/api/auth/signin?error=Callback", None),
        ("https://accounts.google.com/v3/signin/identifier", None),
        ("about:blank", None),
        (None, None),
    ],
)
def test_observed_flow_host_filters_non_app_landings(url: object, expected: str | None) -> None:
    assert observed_flow_host(url) == expected


def test_migrated_route_records_observed_host_when_profile_dir_given(tmp_path: Path) -> None:
    migrated_route(
        "https://flow.google.com/project/p1",
        "auto",
        prefer_migrated=True,
        profile_dir=tmp_path,
    )
    obs = ps.read_observed_host(tmp_path)
    assert obs is not None
    assert obs.host == "flow.google.com"


def test_migrated_route_does_not_record_public_about_landing(tmp_path: Path) -> None:
    migrated_route(
        "https://flow.google.com/about",
        "auto",
        prefer_migrated=True,
        profile_dir=tmp_path,
    )
    assert ps.read_observed_host(tmp_path) is None


def test_record_observed_host_is_noop_when_profile_dir_is_none() -> None:
    assert record_observed_host(None, "https://flow.google.com/") is None


# --- observing path: AccountBootstrap ------------------------------------------------


class _StubBootstrap(AccountBootstrap):
    def __init__(self, profile_dir: Path, page: MagicMock) -> None:
        self.profile_dir = profile_dir
        self._page = page
        self._account_locale: str | None = None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("landed_url", "expected_host"),
    [
        ("https://flow.google.com/", "flow.google.com"),
        ("https://labs.google/fx/tools/flow?hl=en", "labs.google"),
        ("https://flow.google.com/about", None),
    ],
)
async def test_bootstrap_records_observed_host(
    tmp_path: Path, landed_url: str, expected_host: str | None
) -> None:
    page = MagicMock(name="page")
    page.url = landed_url
    page.goto = AsyncMock()
    page.evaluate = AsyncMock(return_value="en")
    page.wait_for_function = AsyncMock(side_effect=TimeoutError)
    page.wait_for_url = AsyncMock(side_effect=TimeoutError)
    # Pre-cache NOT_REDIRECTED so bootstrap takes the fast path too (must still record!).
    ps.write_account_locale(tmp_path, ps.NOT_REDIRECTED)

    client = _StubBootstrap(tmp_path, page)
    await client._bootstrap_and_resolve_locale()

    obs = ps.read_observed_host(tmp_path)
    if expected_host is None:
        assert obs is None
    else:
        assert obs is not None
        assert obs.host == expected_host
        assert datetime.now(UTC) - obs.observed_at < timedelta(minutes=1)


# --- observing path: flow_wire (credits / catalog / trash) ---------------------------


_FAKE_COOKIES = [("SID", "fake-sid"), ("OSID", "fake-osid")]
_SHELL = (
    '<html><script>window.WIZ_global_data = {"SNlM0e":"FAKEAT:1",'
    '"FdrFJe":"-1","cfb2h":"boq_labs-flow-frontend_20261201.00_p0"};</script></html>'
)
_SIGNED_OUT_SHELL = '<html><script>window.WIZ_global_data = {"cfb2h":"boq_x"};</script></html>'
_CREDITS_REPLY = (
    ')]}\'\n\n58\n[["wrb.fr","nzlxg","[42,null,null,null,null,42]",null,null,null,"generic"]]\n'
)
_CATALOG_REPLY = ')]}\'\n\n42\n[["wrb.fr","HTrJv","[[[]]]",null,null,null,"generic"]]\n'
_TRASH_REPLY = (
    ')]}\'\n\n58\n[["wrb.fr","pGCYOe","[\\"media-1\\",null,true]",null,null,null,"generic"]]\n'
)


def _wire_profile(monkeypatch: pytest.MonkeyPatch, name: str = "wire_prof") -> Path:
    pdir = get_settings().home / f"profile_{name}"
    pdir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(flow_wire, "read_cookies_for", lambda _p: list(_FAKE_COOKIES))
    monkeypatch.setattr(flow_wire, "profile_last_version", lambda _p: "150.0.0.0")
    return pdir


def _patch_wire_http(
    monkeypatch: pytest.MonkeyPatch,
    *,
    shell_text: str = _SHELL,
    rpc_text: str = _CREDITS_REPLY,
) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, text=shell_text)
        return httpx.Response(200, text=rpc_text)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", functools.partial(real, transport=httpx.MockTransport(_handler))
    )


@pytest.mark.asyncio
async def test_flow_wire_read_credits_records_flow_host(
    fresh_wire: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdir = _wire_profile(monkeypatch)
    _patch_wire_http(monkeypatch, rpc_text=_CREDITS_REPLY)

    info = await flow_wire.read_credits(pdir)
    assert info.credits == 42

    obs = ps.read_observed_host(pdir)
    assert obs is not None
    assert obs.host == "flow.google.com"


@pytest.mark.asyncio
async def test_flow_wire_signed_out_does_not_record_host(
    fresh_wire: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdir = _wire_profile(monkeypatch, "wire_signed_out")
    _patch_wire_http(monkeypatch, shell_text=_SIGNED_OUT_SHELL)

    with pytest.raises(flow_wire.WireReadUnavailable):
        await flow_wire.read_credits(pdir)

    assert ps.read_observed_host(pdir) is None


@pytest.mark.asyncio
async def test_flow_wire_read_model_catalog_records_flow_host(
    fresh_wire: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdir = _wire_profile(monkeypatch, "wire_catalog")
    _patch_wire_http(monkeypatch, rpc_text=_CATALOG_REPLY)

    await flow_wire.read_model_catalog(pdir)
    obs = ps.read_observed_host(pdir)
    assert obs is not None
    assert obs.host == "flow.google.com"


@pytest.mark.asyncio
async def test_flow_wire_trash_media_records_flow_host(
    fresh_wire: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdir = _wire_profile(monkeypatch, "wire_trash")
    _patch_wire_http(monkeypatch, rpc_text=_TRASH_REPLY)
    monkeypatch.setattr(
        "gflow_cli.api.transports._media_trash_wire.parse_mutation_response",
        lambda _frame, *, expected_media_id, archived: {
            "media_id": expected_media_id,
            "archived": archived,
        },
    )

    await flow_wire.direct_trash_media(pdir, "media-1", "proj-1")
    obs = ps.read_observed_host(pdir)
    assert obs is not None
    assert obs.host == "flow.google.com"


@pytest.mark.asyncio
@pytest.mark.parametrize("op", ["credits", "catalog", "trash"])
async def test_flow_wire_never_overwrites_a_browser_observation_under_labs(
    fresh_wire: None, monkeypatch: pytest.MonkeyPatch, op: str
) -> None:
    """The wire requests flow.google.com and follows no redirect; under
    GFLOW_CLI_FLOW_HOST=labs.google the browser's observation stays the record."""
    pdir = _wire_profile(monkeypatch, f"wire_labs_{op}")
    earlier = datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC)
    ps.write_observed_host(pdir, "labs.google", observed_at=earlier)
    labs = Settings(home=get_settings().home, flow_host="labs.google")
    monkeypatch.setattr(flow_wire, "get_settings", lambda: labs)
    replies = {"credits": _CREDITS_REPLY, "catalog": _CATALOG_REPLY, "trash": _TRASH_REPLY}
    _patch_wire_http(monkeypatch, rpc_text=replies[op])
    monkeypatch.setattr(
        "gflow_cli.api.transports._media_trash_wire.parse_mutation_response",
        lambda _frame, *, expected_media_id, archived: {"archived": archived},
    )

    if op == "credits":
        await flow_wire.read_credits(pdir, settings=labs)
    elif op == "catalog":
        await flow_wire.read_model_catalog(pdir)
    else:
        await flow_wire.direct_trash_media(pdir, "media-1", "proj-1")

    assert ps.read_observed_host(pdir) == ps.ObservedHost(host="labs.google", observed_at=earlier)


# --- observing path: auth renew ------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("landed_url", "expected_host"),
    [
        ("https://flow.google.com/", "flow.google.com"),
        ("https://labs.google/fx/tools/flow", "labs.google"),
        ("https://flow.google.com/about", None),
        ("https://accounts.google.com/v3/signin/identifier", None),
    ],
)
async def test_auth_renew_records_observed_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    landed_url: str,
    expected_host: str | None,
) -> None:
    page = MagicMock(name="page")
    page.url = landed_url
    page.goto = AsyncMock()
    page.wait_for_load_state = AsyncMock(side_effect=PlaywrightError("never idle"))
    page.request.get = AsyncMock(
        return_value=MagicMock(
            status=200, text=AsyncMock(return_value='{"access_token":"t","user":{}}')
        )
    )
    ctx = MagicMock(name="ctx")
    ctx.pages = [page]
    ctx.add_init_script = AsyncMock()
    ctx.close = AsyncMock()
    pw = MagicMock(name="pw")
    pw.chromium.launch_persistent_context = AsyncMock(return_value=ctx)
    cm = MagicMock(name="cm")
    cm.__aenter__ = AsyncMock(return_value=pw)
    cm.__aexit__ = AsyncMock(return_value=False)

    monkeypatch.setattr("gflow_cli.auth.strategies.async_playwright", MagicMock(return_value=cm))
    monkeypatch.setattr("gflow_cli.browser_manager.channel_for_profile", lambda _p: None)
    monkeypatch.setattr(
        "gflow_cli.browser_manager.ensure_profile_engine_compatible", lambda _p, _c, **_kw: None
    )
    monkeypatch.setattr(
        renew,
        "verify_flow_profile",
        AsyncMock(
            return_value=FlowSessionStatus(
                outcome=FlowSessionOutcome.AUTHENTICATED,
                user_email="user@example.com",
                source="renew",
            )
        ),
    )

    await renew.renew_profile(tmp_path)

    obs = ps.read_observed_host(tmp_path)
    if expected_host is None:
        assert obs is None
    else:
        assert obs is not None
        assert obs.host == expected_host


# --- observing path: auth verification workspace fallback ----------------------------


@pytest.mark.asyncio
async def test_migrated_workspace_verification_records_flow_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = MagicMock(name="ctx")
    ctx.cookies = AsyncMock(
        return_value=[
            {"name": "SAPISID", "domain": ".google.com"},
            {"name": "__Secure-OSID", "domain": "flow.google.com"},
        ]
    )
    ctx.request.get = AsyncMock(side_effect=RuntimeError("myaccount blocked"))
    ctx.add_init_script = AsyncMock()
    ctx.close = AsyncMock()
    pw = MagicMock(name="pw")
    pw.chromium.launch_persistent_context = AsyncMock(return_value=ctx)
    cm = MagicMock(name="cm")
    cm.__aenter__ = AsyncMock(return_value=pw)
    cm.__aexit__ = AsyncMock(return_value=False)

    monkeypatch.setattr("gflow_cli.auth.strategies.async_playwright", MagicMock(return_value=cm))
    monkeypatch.setattr("gflow_cli.browser_manager.channel_for_profile", lambda _p: None)
    monkeypatch.setattr(
        "gflow_cli.browser_manager.ensure_profile_engine_compatible", lambda _p, _c, **_kw: None
    )
    monkeypatch.setattr(
        verification,
        "_verify_migrated_workspace",
        AsyncMock(
            return_value=FlowSessionStatus(
                outcome=FlowSessionOutcome.AUTHENTICATED,
                user_email="user@example.com",
                source="status",
            )
        ),
    )

    result = await verification._verify_migrated_host_fallback(tmp_path, "status")
    assert result is not None and result.authenticated

    obs = ps.read_observed_host(tmp_path)
    assert obs is not None
    assert obs.host == "flow.google.com"
