"""Flow Music session storage, cookie decoding, browserless renewal and CLI login (#1539)."""

from __future__ import annotations

import asyncio
import base64
import json
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from click.testing import CliRunner

from gflow_cli import config
from gflow_cli.auth import flow_music
from gflow_cli.cli import main
from gflow_cli.errors import ConfigurationError, NetworkError, SecurityError


@pytest.fixture
def music_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    config.reset_settings()
    yield home
    config.reset_settings()


def _b64_cookie(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return "base64-" + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def test_save_and_load_music_session_omits_tokens_from_repr(music_home: Path) -> None:
    pdir = music_home / "profile_demo"
    session = flow_music.FlowMusicSession(
        access_token="secret-access-123",
        refresh_token="secret-refresh-456",
        apikey="public-anon-789",
        expires_at=int(time.time()) + 3600,
    )
    assert "secret-access-123" not in repr(session)
    assert "secret-refresh-456" not in repr(session)
    assert "public-anon-789" not in repr(session)

    saved = flow_music.save_music_session(pdir, session)
    assert saved == pdir / flow_music.SESSION_FILENAME
    loaded = flow_music.load_music_session(pdir)
    assert loaded == session
    if sys.platform != "win32":
        assert (saved.stat().st_mode & 0o777) == 0o600


def test_session_storage_rejects_paths_outside_home(music_home: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    session = flow_music.FlowMusicSession("a", "r", "k", expires_at=9999999999)
    with pytest.raises(SecurityError):
        flow_music.save_music_session(outside, session)
    with pytest.raises(SecurityError):
        flow_music.load_music_session(outside)


def test_decode_supabase_cookie_session_reassembles_chunked_cookies() -> None:
    encoded = _b64_cookie(
        {
            "access_token": "tok-access",
            "refresh_token": "tok-refresh",
            "provider_token": "google-provider-secret",
            "expires_at": 2_000_000_000,
        }
    )
    mid = len(encoded) // 2
    cookies = [
        {"domain": "www.flowmusic.app", "name": "sb-sb-auth-token.1", "value": encoded[mid:]},
        {"domain": "www.flowmusic.app", "name": "sb-sb-auth-token.0", "value": encoded[:mid]},
        {"domain": "other.example", "name": "sb-sb-auth-token.0", "value": "ignored"},
    ]
    decoded = flow_music.decode_supabase_cookie_session(cookies)
    assert decoded is not None
    assert decoded["access_token"] == "tok-access"
    assert decoded["refresh_token"] == "tok-refresh"


def test_ensure_valid_music_session_refreshes_and_persists_rotated_token(
    music_home: Path,
) -> None:
    pdir = music_home / "profile_demo"
    expired = flow_music.FlowMusicSession(
        access_token="old-access",
        refresh_token="old-refresh",
        apikey="public-anon-key",
        expires_at=int(time.time()) - 10,
    )
    flow_music.save_music_session(pdir, expired)

    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.url.path == "/auth/v1/token"
        assert request.url.params["grant_type"] == "refresh_token"
        assert request.headers["apikey"] == "public-anon-key"
        assert json.loads(request.content) == {"refresh_token": "old-refresh"}
        return httpx.Response(
            200,
            json={
                "access_token": "new-access",
                "refresh_token": "rotated-refresh",
                "expires_in": 3600,
                "token_type": "bearer",
            },
        )

    fresh = flow_music.ensure_valid_music_session(pdir, transport=httpx.MockTransport(handler))
    assert len(calls) == 1
    assert fresh.access_token == "new-access"
    assert fresh.refresh_token == "rotated-refresh"
    assert not fresh.is_expired()

    reread = flow_music.load_music_session(pdir)
    assert reread == fresh


def test_ensure_valid_music_session_raises_on_missing_or_rejected_refresh(
    music_home: Path,
) -> None:
    pdir = music_home / "profile_empty"
    pdir.mkdir()
    with pytest.raises(ConfigurationError, match="No Flow Music session"):
        flow_music.ensure_valid_music_session(pdir)

    expired = flow_music.FlowMusicSession("old", "bad-refresh", "key", expires_at=1)
    flow_music.save_music_session(pdir, expired)
    with pytest.raises(ConfigurationError, match="expired or was rejected") as caught:
        flow_music.ensure_valid_music_session(
            pdir, transport=httpx.MockTransport(lambda _r: httpx.Response(400, json={"err": "bad"}))
        )
    assert "bad-refresh" not in str(caught.value)
    assert "gflow auth login --music" in (caught.value.remediation_hint or "")

    with pytest.raises(NetworkError):
        flow_music.ensure_valid_music_session(
            pdir, transport=httpx.MockTransport(lambda _r: httpx.Response(503))
        )


def test_extract_public_apikey_from_bundle() -> None:
    jwt = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJyb2xlIjoiYW5vbiIsImlzcyI6InN1cGFiYXNlIn0."
        "sig12345678901234567890"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, text='<script src="/_next/static/chunks/app.js"></script>')
        return httpx.Response(200, text=f'const u="https://sb.flowmusic.app",k="{jwt}";')

    assert flow_music.extract_public_apikey_from_bundle(httpx.MockTransport(handler)) == jwt


def test_cli_auth_login_music_dispatches_and_rejects_account(
    music_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdir = music_home / "profile_demo"
    mocked = AsyncMock(return_value=pdir)
    monkeypatch.setattr("gflow_cli.auth.login_flow_music", mocked)

    bad = CliRunner().invoke(
        main, ["auth", "login", "--profile", "demo", "--music", "--account", "a@example.com"]
    )
    assert bad.exit_code == 2
    assert "--account cannot be combined with --music" in bad.output

    ok = CliRunner().invoke(main, ["auth", "login", "--profile", "demo", "--music"])
    assert ok.exit_code == 0, ok.output
    assert "Flow Music session saved" in ok.output
    mocked.assert_awaited_once_with("demo", browser="auto")


def test_decode_supabase_value_variants_and_corrupt_files(music_home: Path) -> None:
    assert flow_music.decode_supabase_value("base64-!!!not-valid!!!") is None
    assert flow_music.decode_supabase_value("not-json") is None
    assert flow_music.decode_supabase_value(json.dumps(["a1", "r1"])) == {
        "access_token": "a1",
        "refresh_token": "r1",
    }
    assert flow_music.decode_supabase_cookie_session(
        [], {"sb-auth": json.dumps({"access_token": "ls-a", "refresh_token": "ls-r"})}
    ) == {"access_token": "ls-a", "refresh_token": "ls-r"}
    assert flow_music._resolve_expires_at({"expires_at": 12345}) == 12345  # noqa: SLF001
    assert flow_music._resolve_expires_at({}) is None  # noqa: SLF001

    pdir = music_home / "profile_bad"
    pdir.mkdir()
    target = pdir / flow_music.SESSION_FILENAME
    target.write_text("{bad json", encoding="utf-8")
    assert flow_music.load_music_session(pdir) is None
    target.write_text(json.dumps({"access_token": ""}), encoding="utf-8")
    assert flow_music.load_music_session(pdir) is None
    target.write_text("x" * (65 * 1024), encoding="utf-8")
    assert flow_music.load_music_session(pdir) is None


def test_refresh_handles_timeout_network_and_bad_payloads(music_home: Path) -> None:
    pdir = music_home / "profile_err"
    expired = flow_music.FlowMusicSession("old", "r", "k", expires_at=1)
    flow_music.save_music_session(pdir, expired)

    def raise_timeout(_r: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    def raise_net(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(flow_music.TransportTimeoutError):
        flow_music.ensure_valid_music_session(pdir, transport=httpx.MockTransport(raise_timeout))
    with pytest.raises(NetworkError):
        flow_music.ensure_valid_music_session(pdir, transport=httpx.MockTransport(raise_net))
    with pytest.raises(ConfigurationError, match="non-JSON"):
        flow_music.ensure_valid_music_session(
            pdir, transport=httpx.MockTransport(lambda _r: httpx.Response(200, text="<html>"))
        )
    with pytest.raises(ConfigurationError, match="no access token"):
        flow_music.ensure_valid_music_session(
            pdir, transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={}))
        )


@pytest.mark.asyncio
async def test_login_flow_music_captures_apikey_and_persists_session(
    music_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    encoded = _b64_cookie(
        {
            "access_token": "tok-a",
            "refresh_token": "tok-r",
            "expires_at": 2_000_000_000,
            "provider_token": "must-be-dropped",
        }
    )

    class _FakePage:
        async def goto(self, _url: str, **_kw: Any) -> None:
            return None

        async def evaluate(self, _js: str) -> dict[str, str]:
            return {}

    class _FakeContext:
        def __init__(self, *, with_session: bool, with_apikey: bool) -> None:
            self.pages = [_FakePage()]
            self._with_session = with_session
            self._with_apikey = with_apikey

        def on(self, event: str, fn: Any) -> None:
            if event == "request" and self._with_apikey:
                fn(
                    type(
                        "Req",
                        (),
                        {
                            "url": "https://sb.flowmusic.app/auth/v1/user",
                            "headers": {"apikey": "anon-jwt-1"},
                        },
                    )()
                )

        async def cookies(self) -> list[dict[str, str]]:
            if not self._with_session:
                self.pages = []
                return []
            return [{"domain": "www.flowmusic.app", "name": "sb-sb-auth-token.0", "value": encoded}]

        async def close(self) -> None:
            return None

    def _patch_pw(*, with_session: bool, with_apikey: bool) -> None:
        class _FakeChromium:
            async def launch_persistent_context(self, **_kw: Any) -> _FakeContext:
                return _FakeContext(with_session=with_session, with_apikey=with_apikey)

        class _FakePw:
            chromium = _FakeChromium()

            async def __aenter__(self) -> _FakePw:
                return self

            async def __aexit__(self, *_args: object) -> None:
                return None

        monkeypatch.setattr("gflow_cli.engine_guard.async_playwright", lambda: _FakePw())

    _patch_pw(with_session=True, with_apikey=True)
    pdir = await flow_music.login_flow_music("demo", browser="internal", timeout_s=5.0)
    saved = flow_music.load_music_session(pdir)
    assert saved is not None
    assert saved.access_token == "tok-a"
    assert saved.apikey == "anon-jwt-1"
    raw = json.loads((pdir / flow_music.SESSION_FILENAME).read_text(encoding="utf-8"))
    assert "provider_token" not in raw

    _patch_pw(with_session=False, with_apikey=False)
    with pytest.raises(ConfigurationError, match="did not complete"):
        await flow_music.login_flow_music("demo", browser="internal", timeout_s=0.1)

    _patch_pw(with_session=True, with_apikey=False)
    monkeypatch.setattr(flow_music, "extract_public_apikey_from_bundle", lambda: None)
    with pytest.raises(ConfigurationError, match="public client apikey"):
        await flow_music.login_flow_music("demo", browser="internal", timeout_s=5.0)


def test_a_non_finite_expiry_is_not_a_crash() -> None:
    record = {"access_token": "a", "refresh_token": "r", "apikey": "k", "expires_at": 1e309}
    parsed = flow_music._parse_stored_session(record)
    assert parsed is not None and parsed.expires_at is None


def test_a_refresh_reply_that_is_not_an_object_is_a_typed_error() -> None:
    previous = flow_music._parse_stored_session(
        {"access_token": "a", "refresh_token": "r", "apikey": "k"}
    )
    assert previous is not None
    with pytest.raises(ConfigurationError, match="no access token"):
        flow_music._parse_refresh_reply(httpx.Response(200, json=[]), previous)


@pytest.mark.asyncio
async def test_a_hung_browser_call_cannot_outlast_the_login_timeout() -> None:
    class _Page:
        async def evaluate(self, _script: str) -> dict[str, str]:
            await asyncio.sleep(3600)
            return {}

    class _Context:
        pages = [object()]

        async def cookies(self) -> list[dict[str, str]]:
            return []

    found = await asyncio.wait_for(
        flow_music._poll_browser_session(_Context(), _Page(), timeout_s=0.1), 5
    )
    assert found is None


def test_a_huge_integer_expiry_is_not_a_crash() -> None:
    record = {"access_token": "a", "refresh_token": "r", "apikey": "k", "expires_at": 10**400}
    parsed = flow_music._parse_stored_session(record)
    assert parsed is not None and parsed.expires_at == 10**400


def test_music_login_without_a_browser_names_the_install_command(
    music_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = AsyncMock()
    engine.__aenter__.return_value = engine
    engine.__aexit__.return_value = False
    engine.chromium.launch_persistent_context.side_effect = RuntimeError(
        "BrowserType.launch_persistent_context: Executable doesn't exist at C:/x/chrome.exe"
    )
    monkeypatch.setattr("gflow_cli.engine_guard.async_playwright", lambda: engine)
    result = CliRunner().invoke(main, ["auth", "login", "--music", "--browser", "internal"])
    assert result.exit_code == 11, result.output
    assert "playwright install chromium" in " ".join(result.output.split())
