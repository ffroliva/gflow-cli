"""FlowApiClient browser-lifecycle behaviour pinned against surviving mutants (#1249).

Each test fakes Playwright at the seam the client calls and asserts what a user or
an operator observes: the raised error's text, the incident ref it carries, the
script the browser receives, or the diagnostic event's fields.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import structlog

import gflow_cli.api.client as client_module
from gflow_cli.api.client import FlowApiClient
from gflow_cli.auth.cookies import ChromeCookieSnapshot
from gflow_cli.config import BrowserEngine, Settings
from gflow_cli.diagnostics import IncidentRecorder, IncidentRef
from gflow_cli.errors import ProfileLockedError

_WEBDRIVER_SCRIPT = "Object.defineProperty(navigator,'webdriver',{get:()=>undefined})"


class TargetClosedError(Exception):  # noqa: N818 — mimics Playwright's class name
    pass


class _Stop(Exception):  # noqa: N818 — a control-flow sentinel, not an error
    """Ends a lifecycle run at the point under test."""


def _client(tmp_path: Path, *, capture: bool = False) -> FlowApiClient:
    return FlowApiClient(
        tmp_path / "profile", settings=Settings(home=tmp_path, incident_capture=capture)
    )


def _failing_pw(exc: Exception) -> Any:
    class _Chromium:
        async def launch_persistent_context(self, **_kw: Any) -> None:
            raise exc

    class _Pw:
        chromium = _Chromium()

    return _Pw()


class _PresettingRecorder:
    """A recorder whose capture already attached ref ``kept`` and returns ``other``."""

    def __init__(self, kept: IncidentRef, other: IncidentRef) -> None:
        self.kept = kept
        self.other = other

    def note_har_pre_launch(self, _har_path: object) -> None: ...

    async def capture_metadata_only(self, exc: Any, *, phase: str) -> IncidentRef:
        exc.incident_ref = self.kept
        return self.other


def _refs() -> tuple[IncidentRef, IncidentRef]:
    return (
        IncidentRef(id="kept", capture_status="complete", path=None, artifacts=()),
        IncidentRef(id="other", capture_status="complete", path=None, artifacts=()),
    )


@pytest.fixture
def log_cap() -> Iterator[structlog.testing.LogCapture]:
    cap = structlog.testing.LogCapture()
    with patch("gflow_cli.api.client.logger", structlog.wrap_logger(None, processors=[cap])):
        yield cap


def _event(cap: structlog.testing.LogCapture, name: str) -> dict[str, Any]:
    return next(e for e in cap.entries if e["event"] == name)


# --- _launch_persistent_context ---------------------------------------------------


@pytest.mark.asyncio
class TestLaunchErrors:
    async def test_multi_line_launch_crash_quotes_only_its_first_line(self, tmp_path: Path) -> None:
        client = _client(tmp_path)
        client._pw = _failing_pw(TargetClosedError("browser has been closed\nCall log: ..."))  # noqa: SLF001
        with pytest.raises(ProfileLockedError) as excinfo:
            await client._launch_persistent_context({})  # noqa: SLF001
        assert "(original error: browser has been closed)" in excinfo.value.detail

    async def test_empty_launch_crash_quotes_the_exception_type(self, tmp_path: Path) -> None:
        client = _client(tmp_path)
        client._pw = _failing_pw(TargetClosedError())  # noqa: SLF001
        with pytest.raises(ProfileLockedError) as excinfo:
            await client._launch_persistent_context({})  # noqa: SLF001
        assert "(original error: TargetClosedError)" in excinfo.value.detail

    async def test_launch_crash_keeps_an_incident_ref_already_attached(
        self, tmp_path: Path
    ) -> None:
        client = _client(tmp_path)
        kept, other = _refs()
        client._recorder = _PresettingRecorder(kept, other)  # type: ignore[assignment]  # noqa: SLF001
        client._pw = _failing_pw(TargetClosedError("closed"))  # noqa: SLF001
        with pytest.raises(ProfileLockedError) as excinfo:
            await client._launch_persistent_context({})  # noqa: SLF001
        assert excinfo.value.incident_ref is kept

    async def test_profile_in_use_error_names_the_real_profile_dir(self, tmp_path: Path) -> None:
        client = _client(tmp_path)
        client._pw = _failing_pw(  # noqa: SLF001
            RuntimeError("the profile is already in use by another instance of Chromium")
        )
        with pytest.raises(ProfileLockedError) as excinfo:
            await client._launch_persistent_context({})  # noqa: SLF001
        assert f"profile dir {tmp_path / 'profile'} is already in use" in excinfo.value.detail


# --- _enter_setup ---------------------------------------------------------------


class _ContendedLease:
    def __init__(self, _profile_dir: object, exc: ProfileLockedError) -> None:
        self._exc = exc

    async def aacquire(self) -> None:
        raise self._exc


class _FreeLease:
    def __init__(self, _profile_dir: object) -> None: ...

    async def aacquire(self) -> _FreeLease:
        return self

    def release(self) -> None: ...


def _stub_pre_launch(client: FlowApiClient) -> None:
    async def _no_preread() -> None:
        return None

    client._pw = object()  # type: ignore[assignment]  # noqa: SLF001
    client._preread_flow_session_cookies = _no_preread  # type: ignore[method-assign]  # noqa: SLF001
    client._persistent_context_kwargs = lambda: {}  # type: ignore[method-assign]  # noqa: SLF001
    client._log_and_guard_launch = lambda kwargs: None  # type: ignore[method-assign]  # noqa: SLF001


@pytest.mark.asyncio
class TestEnterSetup:
    async def test_lease_contention_without_a_recorder_raises_the_lock_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = _client(tmp_path)
        _stub_pre_launch(client)
        locked = ProfileLockedError("held elsewhere")
        monkeypatch.setattr(client_module, "ProfileLease", lambda d: _ContendedLease(d, locked))
        with pytest.raises(ProfileLockedError) as excinfo:
            await client._enter_setup()  # noqa: SLF001
        assert excinfo.value is locked

    async def test_lease_contention_keeps_an_incident_ref_already_attached(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = _client(tmp_path)
        _stub_pre_launch(client)
        kept, other = _refs()
        client._recorder = _PresettingRecorder(kept, other)  # type: ignore[assignment]  # noqa: SLF001
        locked = ProfileLockedError("held elsewhere")
        monkeypatch.setattr(client_module, "ProfileLease", lambda d: _ContendedLease(d, locked))
        with pytest.raises(ProfileLockedError) as excinfo:
            await client._enter_setup()  # noqa: SLF001
        assert excinfo.value.incident_ref is kept

    async def test_launched_context_gets_the_webdriver_hiding_script(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = _client(tmp_path)
        _stub_pre_launch(client)
        monkeypatch.setattr(client_module, "ProfileLease", _FreeLease)
        monkeypatch.setattr(client_module, "ensure_profile_hardened", lambda _d: None)
        scripts: list[str] = []

        class _Context:
            async def add_init_script(self, script: str) -> None:
                scripts.append(script)
                raise _Stop

        async def _launch(_kwargs: object) -> _Context:
            return _Context()

        client._launch_persistent_context = _launch  # type: ignore[method-assign, assignment]  # noqa: SLF001
        with pytest.raises(_Stop):
            await client._enter_setup()  # noqa: SLF001
        assert scripts == [_WEBDRIVER_SCRIPT]

    async def test_translate_offer_is_turned_off_with_the_lease_held_before_launch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#1695: the pref must be on disk before Chrome starts, or this launch still
        shows the bubble; and only with the lease held, or another run's Chrome can
        rewrite it."""
        client = _client(tmp_path)
        _stub_pre_launch(client)
        calls: list[str] = []

        class _Lease(_FreeLease):
            async def aacquire(self) -> _FreeLease:
                calls.append("lease")
                return self

        monkeypatch.setattr(client_module, "ProfileLease", _Lease)
        monkeypatch.setattr(client_module, "ensure_profile_hardened", lambda _d: None)
        monkeypatch.setattr(
            client_module, "disable_translate_offer", lambda d: calls.append(f"pref:{d}")
        )

        async def _launch(_kwargs: object) -> object:
            calls.append("launch")
            raise _Stop

        client._launch_persistent_context = _launch  # type: ignore[method-assign, assignment]  # noqa: SLF001
        with pytest.raises(_Stop):
            await client._enter_setup()  # noqa: SLF001
        assert calls == ["lease", f"pref:{client.profile_dir}", "launch"]


# --- _build_transport_setup -------------------------------------------------------


def test_transport_records_generation_requests_when_capture_is_on(tmp_path: Path) -> None:
    client = _client(tmp_path, capture=True)
    recorder = IncidentRecorder(client.settings)
    client._recorder = recorder  # noqa: SLF001
    setup = client._build_transport_setup()  # noqa: SLF001
    assert setup.record_generation_request == recorder.record_generation_request


def test_transport_records_nothing_when_capture_is_off(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client._recorder = IncidentRecorder(client.settings)  # noqa: SLF001
    assert client._build_transport_setup().record_generation_request is None  # noqa: SLF001


# --- __aenter__ incident retention ---------------------------------------------------


@pytest.fixture
def retention(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Records retention sweeps; the Playwright start that follows raises _Stop."""
    swept: list[Path] = []

    class _NoPlaywright:
        def start(self) -> None:
            raise _Stop

    monkeypatch.setattr(client_module, "run_retention", swept.append)
    monkeypatch.setattr(client_module, "active_engine", lambda: BrowserEngine.PLAYWRIGHT)
    monkeypatch.setattr(client_module, "async_playwright", _NoPlaywright)
    return swept


async def _enter_until_playwright(client: FlowApiClient) -> None:
    with pytest.raises(_Stop):
        await client.__aenter__()


@pytest.mark.asyncio
class TestRetention:
    async def test_runs_with_capture_off_when_an_incidents_dir_exists(
        self, tmp_path: Path, retention: list[Path]
    ) -> None:
        (tmp_path / "incidents").mkdir()
        await _enter_until_playwright(_client(tmp_path))
        assert retention == [client_module.validated_incidents_root(tmp_path)]

    async def test_skipped_with_capture_off_and_no_incidents_dir(
        self, tmp_path: Path, retention: list[Path]
    ) -> None:
        await _enter_until_playwright(_client(tmp_path))
        assert retention == []

    async def test_skipped_when_the_incidents_root_does_not_validate(
        self, tmp_path: Path, retention: list[Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(client_module, "validated_incidents_root", lambda _home: None)
        await _enter_until_playwright(_client(tmp_path, capture=True))
        assert retention == []


# --- health_check -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_health_check_reads_the_document_hostname(tmp_path: Path) -> None:
    import asyncio

    class _Page:
        async def evaluate(self, script: str) -> str:
            return "labs.google" if script == "() => document.location.hostname" else ""

    client = _client(tmp_path)
    client._page_queue = asyncio.Queue(maxsize=1)  # noqa: SLF001
    client._page_queue.put_nowait(_Page())  # type: ignore[arg-type]  # noqa: SLF001
    assert await client.health_check() is True


# --- diagnostic events ---------------------------------------------------------------


def test_launch_event_names_the_proxy_and_cookie_db(
    tmp_path: Path, log_cap: structlog.testing.LogCapture
) -> None:
    profile = tmp_path / "profile"
    cookies = profile / "Default" / "Network" / "Cookies"
    cookies.parent.mkdir(parents=True)
    cookies.write_bytes(b"")
    client = FlowApiClient(profile, settings=Settings(home=tmp_path))
    client._log_and_guard_launch(  # noqa: SLF001
        {"channel": "chrome", "proxy": {"server": "http://proxy.example:8080"}}
    )
    ev = _event(log_cap, "client.persistent_context_launch")
    assert ev["proxy"] == "http://proxy.example:8080"
    assert ev["cookies_db_path"] == str(cookies)


def test_preread_event_reports_the_session_cookie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, log_cap: structlog.testing.LogCapture
) -> None:
    import asyncio

    snap = ChromeCookieSnapshot(
        httpx_cookies={"__Secure-next-auth.session-token": "tok"}, google_session=True
    )

    async def _fake_snapshot(_profile_dir: Path) -> ChromeCookieSnapshot:
        return snap

    monkeypatch.setattr("gflow_cli.auth.cookies.get_chrome_cookie_snapshot", _fake_snapshot)
    asyncio.run(_client(tmp_path)._preread_flow_session_cookies())  # noqa: SLF001
    assert _event(log_cap, "client.preread_flow_cookies")["preread_session"] is True


# --- diagnostic event contract (#1266) -------------------------------------------------
#
# No code parses these events: incident bundles do not embed structlog output and
# `gflow doctor` does not read it. Their readers are operators: the canary keeps the run's
# structlog lines in its JUnit (docs/E2E_TESTING.md names `client.context_cookie_state`
# as the deciding line for an auth 401), and #222 triage reads the launch fields. These
# tests pin the event names and the field keys and values triage reads, never the wording
# of a hint.


def test_launch_event_reports_every_triage_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, log_cap: structlog.testing.LogCapture
) -> None:
    import gflow_cli.browser_manager as bm

    monkeypatch.setattr(bm, "resolved_chrome_binary", lambda: "/opt/google/chrome")
    client = _client(tmp_path)  # the profile has no cookie database
    kwargs = {
        "channel": "chrome",
        "args": ["--disable-dev-shm-usage"],
        "ignore_default_args": ["--enable-automation"],
    }
    client._log_and_guard_launch(kwargs)  # noqa: SLF001
    ev = _event(log_cap, "client.persistent_context_launch")
    assert ev["channel"] == "chrome"
    assert ev["chrome_executable"] == "/opt/google/chrome"
    assert ev["user_data_dir"] == str(tmp_path / "profile")
    assert ev["cookies_db_present"] is False
    assert ev["cookies_db_path"] is None
    assert ev["launch_args"] == ["--disable-dev-shm-usage"]
    assert ev["ignore_default_args"] == ["--enable-automation"]
    assert ev["password_store_basic"] is False
    assert ev["proxy"] is None


def test_launch_event_reports_a_present_cookie_db(
    tmp_path: Path, log_cap: structlog.testing.LogCapture
) -> None:
    cookies = tmp_path / "profile" / "Default" / "Network" / "Cookies"
    cookies.parent.mkdir(parents=True)
    cookies.write_bytes(b"")
    _client(tmp_path)._log_and_guard_launch({"channel": "chrome"})  # noqa: SLF001
    assert _event(log_cap, "client.persistent_context_launch")["cookies_db_present"] is True


def test_chrome_downgrade_warning_carries_its_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, log_cap: structlog.testing.LogCapture
) -> None:
    import gflow_cli.browser_manager as bm

    monkeypatch.setattr(bm, "chrome_strategy_requested", lambda _d: True)
    monkeypatch.setattr(bm, "ensure_profile_engine_compatible", lambda _d, _c, **_kw: None)
    monkeypatch.setattr(client_module.sys, "platform", "linux")
    _client(tmp_path)._log_and_guard_launch({"channel": None})  # noqa: SLF001
    ev = _event(log_cap, "client.chrome_strategy_downgraded")
    assert ev["log_level"] == "warning"
    assert "gflow auth login" in ev["detail"]


def test_har_capture_warns_with_the_har_path(
    tmp_path: Path, log_cap: structlog.testing.LogCapture
) -> None:
    har = tmp_path / "har" / "run.har"
    client = FlowApiClient(tmp_path / "profile", settings=Settings(home=tmp_path, har_path=har))
    kwargs = client._persistent_context_kwargs()  # noqa: SLF001
    assert kwargs["record_har_path"] == str(har)
    assert har.parent.is_dir()
    ev = _event(log_cap, "client.har_capture_enabled")
    assert ev["log_level"] == "warning"
    assert ev["har_path"] == str(har)
    assert "cookies" in ev["hint"].lower()


def _snapshot_returning(monkeypatch: pytest.MonkeyPatch, cookies: dict[str, str]) -> None:
    snap = ChromeCookieSnapshot(httpx_cookies=cookies, google_session=True)

    async def _fake_snapshot(_profile_dir: Path) -> ChromeCookieSnapshot:
        return snap

    monkeypatch.setattr("gflow_cli.auth.cookies.get_chrome_cookie_snapshot", _fake_snapshot)


def test_preread_event_counts_cookies_without_a_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, log_cap: structlog.testing.LogCapture
) -> None:
    import asyncio

    _snapshot_returning(monkeypatch, {"SID": "a", "HSID": "b"})
    asyncio.run(_client(tmp_path)._preread_flow_session_cookies())  # noqa: SLF001
    ev = _event(log_cap, "client.preread_flow_cookies")
    assert ev["preread_count"] == 2
    assert ev["preread_session"] is False


def test_preread_failure_names_the_exception_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, log_cap: structlog.testing.LogCapture
) -> None:
    import asyncio

    async def _boom(_profile_dir: Path) -> ChromeCookieSnapshot:
        raise PermissionError("cannot decrypt")

    monkeypatch.setattr("gflow_cli.auth.cookies.get_chrome_cookie_snapshot", _boom)
    asyncio.run(_client(tmp_path)._preread_flow_session_cookies())  # noqa: SLF001
    assert _event(log_cap, "client.preread_flow_cookies_failed")["error"] == "PermissionError"


class _Jar:
    """A launched context's cookie jar: reading raises ``probe_error``, adding ``seed_error``."""

    def __init__(
        self,
        cookies: list[dict[str, Any]],
        *,
        probe_error: Exception | None = None,
        seed_error: Exception | None = None,
    ) -> None:
        self._cookies = cookies
        self._probe_error = probe_error
        self._seed_error = seed_error

    async def cookies(self) -> list[dict[str, Any]]:
        if self._probe_error is not None:
            raise self._probe_error
        return self._cookies

    async def add_cookies(self, _cookies: list[dict[str, str]]) -> None:
        if self._seed_error is not None:
            raise self._seed_error


def _ensure_cookie(tmp_path: Path, jar: _Jar, preread: dict[str, str] | None = None) -> None:
    import asyncio

    client = _client(tmp_path)
    client._context = jar  # type: ignore[assignment]  # noqa: SLF001
    client._preread_flow_cookies = preread or {}  # noqa: SLF001
    asyncio.run(client._ensure_context_session_cookie())  # noqa: SLF001


@pytest.mark.parametrize("expires", [-1, None])
def test_cookie_state_counts_a_cookie_without_expiry_as_live(
    tmp_path: Path, log_cap: structlog.testing.LogCapture, expires: float | None
) -> None:
    cookie: dict[str, Any] = {"name": "__Secure-next-auth.session-token"}
    if expires is not None:
        cookie["expires"] = expires
    _ensure_cookie(tmp_path, _Jar([cookie]))
    ev = _event(log_cap, "client.context_cookie_state")
    assert ev["flow_session_cookie_present"] is True
    assert ev["flow_session_cookie_expired"] is False
    assert ev["google_sapisid_present"] is False
    assert ev["context_cookie_count"] == 1


def test_seeded_event_counts_the_seeded_cookies(
    tmp_path: Path, log_cap: structlog.testing.LogCapture
) -> None:
    _ensure_cookie(tmp_path, _Jar([]), {"__Secure-next-auth.session-token": "t", "x": "y"})
    ev = _event(log_cap, "client.context_cookies_seeded")
    assert ev["seeded_count"] == 2
    assert ev["seeded_session"] is True


def test_seeded_event_reports_a_seed_without_the_session(
    tmp_path: Path, log_cap: structlog.testing.LogCapture
) -> None:
    _ensure_cookie(tmp_path, _Jar([]), {"__Host-next-auth.csrf-token": "c"})
    assert _event(log_cap, "client.context_cookies_seeded")["seeded_session"] is False


def test_probe_and_seed_failures_name_the_exception_type(
    tmp_path: Path, log_cap: structlog.testing.LogCapture
) -> None:
    _ensure_cookie(tmp_path, _Jar([], probe_error=PermissionError("locked")))
    _ensure_cookie(tmp_path, _Jar([], seed_error=RuntimeError("closed")), {"x": "y"})
    assert _event(log_cap, "client.context_cookie_probe_error")["error"] == "PermissionError"
    assert _event(log_cap, "client.context_cookie_seed_error")["error"] == "RuntimeError"


@pytest.mark.asyncio
async def test_relaunch_skip_names_the_current_generation(
    tmp_path: Path, log_cap: structlog.testing.LogCapture
) -> None:
    from gflow_cli.api.submit_policy import BrowserVisibility

    client = _client(tmp_path)
    client.relaunch_generation = 3
    await client.relaunch(BrowserVisibility.HEADLESS, unless_since=2)
    assert _event(log_cap, "client.relaunch_skipped")["generation"] == 3
