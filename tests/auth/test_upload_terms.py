"""`accept_video_upload_terms`: record the owner's video upload acceptance (#1496).

A fake client and page stand in for Chrome. The page keeps an in-memory
``localStorage`` and a URL that ``goto`` / ``reload`` may move to a landing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports._mc_upload_consent import VIDEO_CONSENT_KEY
from gflow_cli.auth import upload_terms
from gflow_cli.errors import (
    AuthExpiredError,
    ConfigurationError,
    ProfileLockedError,
    UiSelectorDriftError,
)

HOME = "https://flow.google.com/"


class _Page:
    def __init__(
        self,
        store: dict[str, str] | None = None,
        *,
        lands: str = HOME,
        reload_lands: str | None = None,
        reload_clears: bool = False,
        destroy_on: str | None = None,
    ) -> None:
        self.store = dict(store or {})
        self.url = "about:blank"
        self.lands, self.reload_lands = lands, reload_lands
        self.reload_clears, self.destroy_on = reload_clears, destroy_on
        self.writes = 0
        self.reloads = 0

    async def goto(self, url: str, **_kw: Any) -> None:
        assert url == HOME
        self.url = self.lands

    async def reload(self, **_kw: Any) -> None:
        self.reloads += 1
        self.url = self.reload_lands or self.url
        if self.reload_clears:
            self.store.pop(VIDEO_CONSENT_KEY, None)

    async def wait_for_load_state(self, *_a: Any, **_kw: Any) -> None:
        raise TimeoutError  # a settle that never comes is not an error

    def locator(self, _selector: str) -> Any:
        class _None:
            async def count(self) -> int:
                return 0

        return _None()

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        op = "write" if "setItem" in script else "read"
        if self.destroy_on == op:
            self.destroy_on = None
            if op == "write":  # the write landed, then the page navigated
                self.store[arg[0]] = arg[1]
            raise RuntimeError(
                "Execution context was destroyed, most likely because of a navigation"
            )
        if op == "write":
            self.writes += 1
            self.store[arg[0]] = arg[1]
            return None
        return self.store.get(arg)


class _Client:
    opened: list[dict[str, Any]] = []

    def __init__(self, page: _Page, enter_error: Exception | None = None) -> None:
        self.page, self.enter_error = page, enter_error

    def __call__(self, **kwargs: Any) -> _Client:
        _Client.opened.append(kwargs)
        return self

    async def __aenter__(self) -> _Client:
        if self.enter_error is not None:
            raise self.enter_error
        return self

    async def __aexit__(self, *_a: object) -> None:
        return None


def _accept(monkeypatch: pytest.MonkeyPatch, page: _Page, **kw: Any) -> Any:
    _Client.opened = []
    monkeypatch.setattr(upload_terms, "FlowApiClient", _Client(page, **kw))
    return upload_terms.accept_video_upload_terms(Path("profile_dir"), profile="probe")


@pytest.mark.asyncio
async def test_it_writes_true_reloads_and_reads_it_back(monkeypatch: pytest.MonkeyPatch) -> None:
    page = _Page({VIDEO_CONSENT_KEY: "false"})
    with capture_logs() as logs:
        assert await _accept(monkeypatch, page) is True
    assert page.store[VIDEO_CONSENT_KEY] == "true"
    assert page.reloads == 1
    # Scenario 15: one event, the profile name only.
    events = [e for e in logs if e["event"] == "upload_consent.recorded"]
    assert events == [{"event": "upload_consent.recorded", "profile": "probe", "log_level": "info"}]


@pytest.mark.asyncio
async def test_it_opens_the_profile_headed_whatever_the_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 14: headless persistence is unmeasured, so the visibility is explicit."""
    monkeypatch.setenv("GFLOW_CLI_BROWSER_VISIBILITY", "headless")
    await _accept(monkeypatch, _Page())
    assert _Client.opened == [
        {"profile_dir": Path("profile_dir"), "visibility": BrowserVisibility.HEADED}
    ]


@pytest.mark.asyncio
async def test_an_existing_acceptance_is_reported_and_not_rewritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 13."""
    page = _Page({VIDEO_CONSENT_KEY: "true"})
    assert await _accept(monkeypatch, page) is False
    assert (page.writes, page.reloads) == (0, 0)


@pytest.mark.asyncio
async def test_flow_resetting_the_value_on_reload_is_drift_naming_the_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 10: nothing is reported as recorded."""
    with (
        pytest.raises(UiSelectorDriftError, match=VIDEO_CONSENT_KEY) as caught,
        capture_logs() as logs,
    ):
        await _accept(monkeypatch, _Page(reload_clears=True))
    assert "None" in (caught.value.detail or "")
    assert not [e for e in logs if e["event"] == "upload_consent.recorded"]


@pytest.mark.asyncio
async def test_a_held_profile_fails_before_any_page_work(monkeypatch: pytest.MonkeyPatch) -> None:
    """Scenario 11: the client takes the lease before Chrome; its error stands."""
    page = _Page()
    with pytest.raises(ProfileLockedError):
        await _accept(monkeypatch, page, enter_error=ProfileLockedError("held"))
    assert page.url == "about:blank"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("landing", "error"),
    [
        ("https://accounts.google.com/v3/signin/identifier", AuthExpiredError),
        ("https://labs.google/fx/tools/flow", ConfigurationError),
        ("https://example.com/", ConfigurationError),
    ],
)
async def test_a_landing_off_flow_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, landing: str, error: type[Exception]
) -> None:
    """Scenario 12: a known landing gets its usual exit, any other origin exit 11."""
    page = _Page(lands=landing)
    with pytest.raises(error):
        await _accept(monkeypatch, page)
    assert page.writes == 0


@pytest.mark.asyncio
async def test_a_redirect_after_the_write_is_not_reported_as_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The post-reload check is the guarantee: a late sign-in hop raises its own exit."""
    page = _Page(reload_lands="https://accounts.google.com/v3/signin/identifier")
    with pytest.raises(AuthExpiredError):
        await _accept(monkeypatch, page)


@pytest.mark.asyncio
async def test_a_navigation_during_the_write_goes_on_to_the_read_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A destroyed context is never surfaced raw: the origin check runs, then the reload
    and the read-back decide."""
    page = _Page(destroy_on="write")
    assert await _accept(monkeypatch, page) is True
    assert page.reloads == 1


@pytest.mark.asyncio
async def test_a_navigation_during_the_read_back_is_drift_not_a_raw_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _Page(destroy_on=None)

    async def reload(**_kw: Any) -> None:
        page.reloads += 1
        page.destroy_on = "read"

    page.reload = reload  # type: ignore[method-assign]
    with pytest.raises(UiSelectorDriftError, match=VIDEO_CONSENT_KEY):
        await _accept(monkeypatch, page)
