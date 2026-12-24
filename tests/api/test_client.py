"""FlowApiClient — construction + lifecycle smoke tests (no live network).

End-to-end live tests against the real Flow API live in
`tests/api/test_client_live.py` (planned) and are gated by `GFLOW_LIVE=1`.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from gflow_cli.api.client import (
    MAX_IMAGE_BYTES,
    FlowApiClient,
    FlowApiError,
    _default_project_title,
    _is_supported_image_header,
    _is_target_closed,
)
from gflow_cli.api.dto import GeneratedImage
from gflow_cli.api.image import AgentInstruction, Aspect, GenerateImageRequest, Model
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports.base import SupportsTransportSetup, TransportSetup
from gflow_cli.api.transports.ui_automation import UiAutomationTransport
from gflow_cli.config import Settings
from gflow_cli.errors import BrowserSessionClosedError, ConfigurationError
from gflow_cli.profile_lease import ProfileLease


class TestConstruction:
    def test_holds_profile_dir_and_headless_flag(self, tmp_path: Path) -> None:
        c = FlowApiClient(profile_dir=tmp_path / "prof", visibility=BrowserVisibility.HEADED)
        assert c.profile_dir == tmp_path / "prof"
        assert c.headless is False

    def test_default_headless_false(self, tmp_path: Path) -> None:
        # ui_automation transport requires headed Chrome — reCAPTCHA rejects headless
        c = FlowApiClient(profile_dir=tmp_path / "prof")
        assert c.headless is False

    def test_page_property_raises_before_enter(self, tmp_path: Path) -> None:
        c = FlowApiClient(profile_dir=tmp_path / "prof")
        with pytest.raises(RuntimeError, match="not entered"):
            _ = c.page

    def test_storage_uri_applies_to_ui_automation_transport(self, tmp_path: Path) -> None:
        # UiAutomationTransport opts into the typed seam and derives its own
        # private slots from the immutable TransportSetup — the client no longer
        # reaches into transport.__dict__.
        transport = UiAutomationTransport()
        assert isinstance(transport, SupportsTransportSetup)

        transport.apply_setup(
            TransportSetup(storage_uri="s3://bucket/prefix/", output_dir=tmp_path / "out")
        )

        assert transport.setup_config is not None
        assert transport.setup_config.storage_uri == "s3://bucket/prefix/"
        assert transport._storage_uri == "s3://bucket/prefix/"
        assert transport._output_dir == tmp_path / "out"


class TestApiError:
    def test_includes_status_route_and_body_excerpt(self) -> None:
        e = FlowApiError(401, "unauthorized — fake body", route="https://example/foo")
        assert e.status == 401
        assert e.route == "https://example/foo"
        assert "401" in str(e)
        assert "unauthorized" in str(e)


class TestDefaultProjectTitle:
    def test_starts_with_flow_cli_prefix(self) -> None:
        title = _default_project_title()
        assert title.startswith("gflow-cli ")


class TestSupportedImageHeader:
    """Magic-byte sniffing — defense-in-depth against symlink exfiltration."""

    def test_accepts_png(self) -> None:
        # 8-byte PNG signature + 4 filler bytes to reach the 12-byte read.
        assert _is_supported_image_header(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x00")

    def test_accepts_jpeg(self) -> None:
        assert _is_supported_image_header(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01")

    def test_accepts_webp(self) -> None:
        assert _is_supported_image_header(b"RIFF\x00\x00\x00\x00WEBP")

    def test_accepts_gif87a(self) -> None:
        assert _is_supported_image_header(b"GIF87a\x00\x00\x00\x00\x00\x00")

    def test_accepts_gif89a(self) -> None:
        assert _is_supported_image_header(b"GIF89a\x00\x00\x00\x00\x00\x00")

    def test_rejects_text_blob(self) -> None:
        assert not _is_supported_image_header(b"#!/bin/bash\n")

    def test_rejects_short_buffer(self) -> None:
        # < 12 bytes is unsafe to sniff because WEBP needs bytes 8..11.
        assert not _is_supported_image_header(b"\x89PNG")

    def test_rejects_riff_without_webp(self) -> None:
        # RIFF .WAV / .AVI must NOT be accepted as image.
        assert not _is_supported_image_header(b"RIFF\x00\x00\x00\x00WAVE")


class TestUploadImageValidation:
    """Pre-flight validation in `upload_image` BEFORE any bytes hit the wire.

    Covers the three findings closed by this commit:
    * size cap (cheap stat() check first),
    * magic-byte sniff (rejects non-image blobs and symlink exfil attempts),
    * happy path still succeeds with a real PNG header.

    `_post_json` is monkey-patched so no Playwright context is needed.
    """

    @staticmethod
    def _client_with_mocked_post(tmp_path: Path) -> FlowApiClient:
        c = FlowApiClient(profile_dir=tmp_path / "prof")
        # Default upload response shape — only used by the happy-path test.
        c._post_json = AsyncMock(  # type: ignore[method-assign]
            return_value={
                "media": {
                    "name": "asset-uuid-xyz",
                    "projectId": "proj-1",
                    "workflowId": "wf-1",
                    "image": {"dimensions": {"width": 4, "height": 4}},
                },
                "workflow": {"metadata": {"displayName": "ok.png"}},
            }
        )
        return c

    @pytest.mark.asyncio
    async def test_upload_image_accepts_png_header(self, tmp_path: Path) -> None:
        png = tmp_path / "ok.png"
        # Real PNG: 8-byte sig + 4 filler bytes so the 12-byte header read is full.
        png.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x00")
        c = self._client_with_mocked_post(tmp_path)

        asset = await c.upload_image("proj-1", png)

        assert asset.name == "asset-uuid-xyz"
        # Wire call DID happen exactly once — validation didn't short-circuit.
        c._post_json.assert_awaited_once()  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_upload_image_rejects_non_image(self, tmp_path: Path) -> None:
        bogus = tmp_path / "shell.sh"
        bogus.write_bytes(b"#!/bin/bash\necho pwn\n")
        c = self._client_with_mocked_post(tmp_path)

        with pytest.raises(ValueError, match="Not a supported image format"):
            await c.upload_image("proj-1", bogus)

        # No network call must occur on a rejected file.
        c._post_json.assert_not_awaited()  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_upload_image_rejects_empty_file(self, tmp_path: Path) -> None:
        empty = tmp_path / "blank.png"
        empty.write_bytes(b"")
        c = self._client_with_mocked_post(tmp_path)

        # Zero-byte file fails magic-byte sniffing (header < 12 bytes).
        with pytest.raises(ValueError, match="Not a supported image format"):
            await c.upload_image("proj-1", empty)
        c._post_json.assert_not_awaited()  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_upload_image_rejects_oversized_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        big = tmp_path / "big.png"
        big.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x00")  # valid header
        c = self._client_with_mocked_post(tmp_path)

        # Patch Path.stat globally to fake a 21 MB file without writing one.
        # Must run BEFORE magic-byte read so size check fails first (cheap-first).
        real_stat = Path.stat
        oversize = MAX_IMAGE_BYTES + 1024 * 1024  # 21 MB

        def fake_stat(self: Path, *args: object, **kwargs: object) -> object:
            result = real_stat(self, *args, **kwargs)  # type: ignore[arg-type]
            if self == big:
                # os.stat_result is immutable — return a lightweight stand-in
                # exposing only the attribute upload_image touches.
                class _Stat:
                    st_size = oversize

                return _Stat()
            return result

        monkeypatch.setattr(Path, "stat", fake_stat)

        with pytest.raises(ValueError, match="Image too large"):
            await c.upload_image("proj-1", big)
        c._post_json.assert_not_awaited()  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Transport lifecycle ownership tests (Task A.5)
# ---------------------------------------------------------------------------


class _FakeTransport:
    name = "fake"

    def __init__(self) -> None:
        self.setup_called = 0
        self.teardown_called = 0

    async def setup(self, profile_dir: Path, *, page: object | None = None) -> None:
        # page kwarg accepted (Protocol-compliance for S1 shared-page fix); not used by the fake.
        _ = page
        self.setup_called += 1

    async def refresh_auth(self) -> None:
        pass

    async def generate_images(self, *, project_id: str | None, request: object) -> list[object]:
        return []

    async def teardown(self) -> None:
        self.teardown_called += 1


def _patch_playwright(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub out the Playwright stack so lifecycle tests run without a real browser."""
    from unittest.mock import AsyncMock, MagicMock

    fake_page = MagicMock()
    # Stub out page.goto so __aenter__ bootstrap navigation doesn't fail.
    fake_page.goto = AsyncMock()

    fake_context = MagicMock()
    fake_context.pages = [fake_page]
    fake_context.close = AsyncMock()
    fake_context.new_page = AsyncMock(return_value=fake_page)
    fake_context.add_init_script = AsyncMock()

    fake_pw = MagicMock()
    fake_pw.stop = AsyncMock()
    fake_pw.chromium.launch_persistent_context = AsyncMock(return_value=fake_context)

    # async_playwright() returns an object whose .start() coroutine resolves to `fake_pw`.
    fake_pw_starter = MagicMock()
    fake_pw_starter.start = AsyncMock(return_value=fake_pw)

    monkeypatch.setattr("gflow_cli.api.client.async_playwright", lambda: fake_pw_starter)


@pytest.mark.asyncio
async def test_client_with_preinitialized_transport_does_not_own_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pre-initialized transport: client must NOT call setup() or teardown()."""
    monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    _patch_playwright(monkeypatch)
    fake = _FakeTransport()
    async with FlowApiClient(profile_dir=tmp_path, transport=fake) as client:
        assert client.transport is fake
        assert fake.setup_called == 0
    assert fake.teardown_called == 0


@pytest.mark.asyncio
async def test_enter_setup_routes_launch_through_kwargs_seam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """__aenter__ must launch the persistent context via the
    _persistent_context_kwargs() seam, not a stale inline dict, so a dev-scoped
    recording subclass override actually takes effect. The pin test alone cannot
    catch a re-inlined call site; this can."""
    monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    _patch_playwright(monkeypatch)
    fake = _FakeTransport()
    seam_calls: list[object] = []
    original = FlowApiClient._persistent_context_kwargs

    def spy(self: FlowApiClient) -> dict[str, object]:
        kwargs = original(self)
        seam_calls.append(kwargs)
        return kwargs

    monkeypatch.setattr(FlowApiClient, "_persistent_context_kwargs", spy)
    launch_mock = None
    async with FlowApiClient(profile_dir=tmp_path, transport=fake) as client:
        launch_mock = client._pw.chromium.launch_persistent_context
    # The seam was consulted exactly once AND the launch was invoked with its
    # exact output. A re-inlined / stale dict at the call site fails the kwargs
    # equality here, not merely the consult count.
    assert len(seam_calls) == 1
    assert launch_mock is not None
    assert launch_mock.call_args.kwargs == seam_calls[0]


@pytest.mark.asyncio
async def test_client_with_string_transport_owns_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """String/None transport: client resolves via make_transport, owns lifecycle."""
    monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    _patch_playwright(monkeypatch)
    fake = _FakeTransport()
    monkeypatch.setattr(
        "gflow_cli.api.client.make_transport",
        lambda name=None: fake,
    )
    async with FlowApiClient(profile_dir=tmp_path, transport=None) as client:
        assert client.transport is fake
        assert fake.setup_called == 1
    assert fake.teardown_called == 1


@pytest.mark.parametrize(
    "dirname",
    ["profile_gemini.api", "profile_Gemini.API. ", "profile_gemini.api/sub"],
)
@pytest.mark.asyncio
async def test_client_refuses_the_reserved_gemini_profile_dir(
    dirname: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No caller may open (and so create) the profile Gemini API history is kept under."""
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    _patch_playwright(monkeypatch)
    monkeypatch.setattr(FlowApiClient, "_preread_flow_session_cookies", AsyncMock())

    with pytest.raises(ConfigurationError):
        async with FlowApiClient(profile_dir=tmp_path / dirname, transport=_FakeTransport()):
            pass

    assert not list(tmp_path.glob("profile_*"))


# ---------------------------------------------------------------------------
# Profile-lease ownership tests (Task D3)
# ---------------------------------------------------------------------------


def _held_lease(profile_dir: Path) -> ProfileLease:
    """A ProfileLease standing in for the one the live client holds. The constructor
    does not acquire (no kernel/registry lock), and the standalone-only guard only
    checks ``self._lease is not None`` — so an unacquired lease is a faithful,
    side-effect-free stand-in for 'the client owns this profile'."""
    return ProfileLease(profile_dir)


def _record_lease_events(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Patch ProfileLease.acquire/release to record ordering without real locks."""
    from gflow_cli.profile_lease import ProfileLease

    events: list[str] = []

    def rec_acquire(self: ProfileLease) -> ProfileLease:
        events.append("acquire")
        return self

    def rec_release(self: ProfileLease) -> None:
        events.append("release")

    monkeypatch.setattr(ProfileLease, "acquire", rec_acquire)
    monkeypatch.setattr(ProfileLease, "release", rec_release)
    return events


@pytest.mark.asyncio
async def test_client_lease_wraps_persistent_context_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The client-owned context launch acquires exactly one lease on enter and
    releases it on exit — proving the profile is owned across the whole
    persistent-context lifetime (D3)."""
    monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    _patch_playwright(monkeypatch)
    events = _record_lease_events(monkeypatch)
    fake = _FakeTransport()
    async with FlowApiClient(profile_dir=tmp_path, transport=fake):
        # Acquired before/at launch, still held while the client is open.
        assert events == ["acquire"]
    assert events == ["acquire", "release"]


@pytest.mark.asyncio
async def test_preinitialized_transport_does_not_acquire_a_second_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pre-initialized (caller-owned) transport must NOT take its own lease:
    the client owns the one-and-only context, so exactly one acquire/release
    pair happens — the client's — with none added by the transport path.

    (The brief sketch asserts ``== []`` by mocking the client launch away; here
    the launch is faked realistically, so the client's single lease is present
    and the assertion proves the transport added no *second* acquire.)"""
    monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    _patch_playwright(monkeypatch)
    events = _record_lease_events(monkeypatch)
    fake = _FakeTransport()
    async with FlowApiClient(profile_dir=tmp_path, transport=fake) as client:
        assert client.transport is fake
        assert fake.setup_called == 0  # caller-owned: setup never invoked
    assert events == ["acquire", "release"]  # exactly one pair — the client's


@pytest.mark.asyncio
async def test_client_lease_contention_raises_before_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the profile is already held, entering the client raises
    ProfileLockedError BEFORE Chrome launches — no persistent context is opened."""
    from gflow_cli.errors import ProfileLockedError
    from gflow_cli.profile_lease import ProfileLease

    monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    _patch_playwright(monkeypatch)

    def raise_locked(self: ProfileLease) -> ProfileLease:
        raise ProfileLockedError(detail="held", remediation_hint="wait")

    monkeypatch.setattr(ProfileLease, "acquire", raise_locked)

    launch_calls: list[object] = []
    original_launch = FlowApiClient._launch_persistent_context

    async def spy_launch(self: FlowApiClient, kwargs: dict[str, object]) -> object:
        launch_calls.append(kwargs)
        return await original_launch(self, kwargs)

    monkeypatch.setattr(FlowApiClient, "_launch_persistent_context", spy_launch)

    client = FlowApiClient(profile_dir=tmp_path, transport=_FakeTransport())
    with pytest.raises(ProfileLockedError):
        await client.__aenter__()
    assert launch_calls == []  # acquire failed BEFORE the launch was attempted
    assert client._context is None


@pytest.mark.asyncio
@pytest.mark.parametrize("transport_name", ["bearer", "sapisidhash"])
async def test_client_owned_standalone_transport_refused_before_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, transport_name: str
) -> None:
    """A client that already holds the profile lease must REFUSE a standalone-only
    experimental transport (bearer/sapisidhash) with a clear ConfigurationError,
    rather than let the transport's own ``ProfileLease.acquire()`` self-lock with an
    opaque ProfileLockedError. The refusal fires before the transport is built."""
    monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    made: list[str | None] = []

    def spy_make(name: str | None = None) -> _FakeTransport:
        made.append(name)
        return _FakeTransport()

    monkeypatch.setattr("gflow_cli.api.client.make_transport", spy_make)

    client = FlowApiClient(profile_dir=tmp_path, transport=transport_name)
    client._lease = _held_lease(tmp_path)  # simulate the client holding the lease
    with pytest.raises(ConfigurationError) as exc:
        await client._setup_transport()
    assert transport_name in str(exc.value)
    assert made == []  # refused BEFORE the transport was constructed


@pytest.mark.asyncio
async def test_client_owned_standalone_transport_via_env_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard resolves GFLOW_CLI_TRANSPORT the same way make_transport does, so a
    standalone-only transport chosen via env (transport=None on the client) is also
    refused."""
    monkeypatch.setenv("GFLOW_CLI_TRANSPORT", "bearer")
    monkeypatch.setattr("gflow_cli.api.client.make_transport", lambda name=None: _FakeTransport())
    client = FlowApiClient(profile_dir=tmp_path, transport=None)
    client._lease = _held_lease(tmp_path)
    with pytest.raises(ConfigurationError):
        await client._setup_transport()


@pytest.mark.asyncio
async def test_client_owned_evaluate_fetch_is_not_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """evaluate_fetch shares the client's page (no second lease) so it is NOT
    standalone-only — the guard must let it through even while the lease is held."""
    monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    fake = _FakeTransport()
    monkeypatch.setattr("gflow_cli.api.client.make_transport", lambda name=None: fake)
    client = FlowApiClient(profile_dir=tmp_path, transport="evaluate_fetch")
    client._lease = _held_lease(tmp_path)
    await client._setup_transport()
    assert client.transport is fake
    assert fake.setup_called == 1


# ---------------------------------------------------------------------------
# Image-gen transport delegation test (Task A.7)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_client_delegates_image_gen_to_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A.7 — client.generate_image MUST delegate to self.transport.generate_images,
    not POST directly. This is the contract introduced by Phase A and consumed by
    Phase B strategy implementations."""
    monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    _patch_playwright(monkeypatch)
    fake = _FakeTransport()

    sentinel = GeneratedImage(
        media_name="sentinel-uuid",
        workflow_id="wf-sentinel",
        seed=42,
        prompt="delegated",
        model_name_type="NARWHAL",
        aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
        fife_url="https://example.com/img.png",
        dimensions=(512, 512),
    )

    async def fake_gen(*, project_id: str | None, request: object) -> list[GeneratedImage]:
        assert project_id == "test-proj-xyz"
        assert isinstance(request, GenerateImageRequest)
        assert request.prompt == "delegated"
        return [sentinel]

    fake.generate_images = fake_gen  # type: ignore[method-assign]

    async with FlowApiClient(profile_dir=tmp_path, transport=fake) as client:
        # Stub the reCAPTCHA mint — real mint needs a Page with reCAPTCHA Enterprise JS loaded.
        client._mint_recaptcha_token = AsyncMock(return_value="test_recaptcha_token")  # type: ignore[method-assign]
        result = await client.generate_image(
            project_id="test-proj-xyz",
            req=GenerateImageRequest(
                prompt="delegated",
                model=Model.NARWHAL,
                aspect=Aspect.PORTRAIT,
            ),
        )
    # The client stamps the launch visibility; everything else is the transport's image.
    assert result == dataclasses.replace(sentinel, visibility="headed")


# ---------------------------------------------------------------------------
# Issue #18 — out_dir plumbing + TargetClosedError translation
# ---------------------------------------------------------------------------


class _ConfigAwareTransport(_FakeTransport):
    """Fake that opts into the typed SupportsTransportSetup seam and records the
    immutable config it was handed — no private-attribute writes involved."""

    def __init__(self) -> None:
        super().__init__()
        self.setup_config: TransportSetup | None = None

    def apply_setup(self, config: TransportSetup) -> None:
        self.setup_config = config


@pytest.mark.asyncio
async def test_client_passes_typed_output_configuration_to_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#18 — the client hands a transport an immutable TransportSetup through the
    public seam (out_dir + storage_uri + output_dir), not private-field writes.

    Driven through the real constructor/context-manager lifecycle rather than a
    synthetic call, and against a PRE-INITIALIZED transport, so it also proves
    the caller-owned path still receives configuration."""
    monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    _patch_playwright(monkeypatch)
    fake = _ConfigAwareTransport()
    settings = Settings(storage_uri="s3://bucket/prefix/", output_dir=tmp_path / "out")
    out = tmp_path / "shots"
    async with FlowApiClient(profile_dir=tmp_path, transport=fake, settings=settings, out_dir=out):
        assert fake.setup_config is not None
        assert fake.setup_config.out_dir == out
        assert fake.setup_config.output_dir == tmp_path / "out"
        assert fake.setup_config.storage_uri == "s3://bucket/prefix/"


@pytest.mark.asyncio
async def test_client_does_not_write_transport_private_attributes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transport that does not implement the seam is left untouched — the
    client never injects `_out_dir` into its __dict__ (replaces the old
    hasattr-guarded private write)."""
    monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    _patch_playwright(monkeypatch)
    fake = _FakeTransport()  # does NOT implement apply_setup
    assert not isinstance(fake, SupportsTransportSetup)
    async with FlowApiClient(profile_dir=tmp_path, transport=fake, out_dir=tmp_path / "shots"):
        assert "_out_dir" not in fake.__dict__


def test_is_target_closed_recognises_marker() -> None:
    err = RuntimeError("Target page, context or browser has been closed")
    assert _is_target_closed(err) is True


def test_is_target_closed_recognises_class_name() -> None:
    class TargetClosedError(Exception):  # noqa: N818 — mimic Playwright class name
        pass

    assert _is_target_closed(TargetClosedError("anything")) is True


def test_is_target_closed_returns_false_for_other_errors() -> None:
    assert _is_target_closed(ValueError("nope")) is False


@pytest.mark.asyncio
async def test_generate_image_translates_target_closed_to_browser_session_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Playwright TargetClosedError raised by the transport must surface as
    gflow_cli.errors.BrowserSessionClosedError so long-lived workers can catch
    a stable library-owned class without importing playwright._impl._errors."""
    monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    _patch_playwright(monkeypatch)
    fake = _FakeTransport()

    async def boom(*, project_id: str | None, request: object) -> list[GeneratedImage]:
        _ = project_id
        _ = request
        raise RuntimeError("Target page, context or browser has been closed")

    fake.generate_images = boom  # type: ignore[method-assign]

    async with FlowApiClient(profile_dir=tmp_path, transport=fake) as client:
        client._mint_recaptcha_token = AsyncMock(return_value="tok")  # type: ignore[method-assign]
        with pytest.raises(BrowserSessionClosedError):
            await client.generate_image(
                project_id="p",
                req=GenerateImageRequest(prompt="x", model=Model.NARWHAL, aspect=Aspect.PORTRAIT),
            )


# ---------------------------------------------------------------------------
# generate_video client-boundary tests (Task 7)
# ---------------------------------------------------------------------------


class _VideoCapableFakeTransport(_FakeTransport):
    """FakeTransport that also implements generate_video."""

    async def generate_video(
        self,
        *,
        request: object,
        project_id: object = None,
        out_dir: object,
        poll_timeout_s: float,
        download: bool,
        on_started: object = None,
    ) -> object:
        from gflow_cli.api.video import VideoResult, VideoStatus

        status = VideoStatus(media_id="media-1", status="MEDIA_GENERATION_STATUS_SUCCESSFUL")
        return VideoResult(status=status, local_path=None)


@pytest.mark.asyncio
async def test_generate_video_delegates_to_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FlowApiClient.generate_video must delegate to the transport's generate_video."""
    monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    _patch_playwright(monkeypatch)
    fake = _VideoCapableFakeTransport()

    from gflow_cli.api.video import GenerateVideoRequest, Mode

    request = GenerateVideoRequest(prompt="sunset over mountains", mode=Mode.T2V)

    async with FlowApiClient(profile_dir=tmp_path, transport=fake) as client:
        result = await client.generate_video(
            req=request, project_id="p1", out_dir=tmp_path, download=True
        )

    assert result.status.media_id == "media-1"


@pytest.mark.asyncio
async def test_ui_automation_result_reports_launch_visibility(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A result that skips the retry loop still says the visibility it launched at."""
    monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    _patch_playwright(monkeypatch)
    image = GeneratedImage(
        media_name="m",
        workflow_id="w",
        seed=1,
        prompt="x",
        model_name_type="NARWHAL",
        aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
        fife_url="https://flow-content.google/image/m",
        dimensions=(1, 1),
    )

    class _UiTransport(_VideoCapableFakeTransport):
        async def generate_images(  # type: ignore[override]
            self, *, project_id: str | None, request: object
        ) -> list[object]:
            return [image]

    from gflow_cli.api.video import GenerateVideoRequest, Mode

    settings = Settings(browser_visibility="auto")
    async with FlowApiClient(
        profile_dir=tmp_path, transport=_UiTransport(), settings=settings
    ) as c:
        c._mint_recaptcha_token = AsyncMock(return_value="tok")  # type: ignore[method-assign]
        img = await c.generate_image(
            project_id="p", req=GenerateImageRequest(prompt="x", aspect=Aspect.PORTRAIT)
        )
        vid = await c.generate_video(
            req=GenerateVideoRequest(prompt="x", mode=Mode.T2V), project_id="p", out_dir=tmp_path
        )

    for result in (img, vid):
        assert (result.route, result.visibility, result.retried) == ("ui", "headed", False)


@pytest.mark.asyncio
async def test_generate_video_raises_for_non_video_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """generate_video must raise RuntimeError if the transport lacks generate_video."""
    monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    _patch_playwright(monkeypatch)
    fake = _FakeTransport()  # does NOT implement generate_video

    from gflow_cli.api.video import GenerateVideoRequest, Mode

    request = GenerateVideoRequest(prompt="x", mode=Mode.T2V)

    async with FlowApiClient(profile_dir=tmp_path, transport=fake) as client:
        with pytest.raises(RuntimeError, match="does not support video"):
            await client.generate_video(req=request, out_dir=tmp_path, download=True)


@pytest.mark.asyncio
async def test_download_video_delegates_to_download(tmp_path: Path) -> None:
    """download_video(media_id, out_path) delegates to self.download()."""
    from unittest.mock import patch

    out_path = tmp_path / "my_video.mp4"

    with patch.object(FlowApiClient, "download", new_callable=AsyncMock) as mock_dl:
        mock_dl.return_value = out_path
        client = object.__new__(FlowApiClient)  # bypass __init__
        result = await client.download_video("media-uuid-abc", out_path)

    mock_dl.assert_awaited_once_with("media-uuid-abc", out_path, asset="clip")
    assert result == out_path


# ---------------------------------------------------------------------------
# patch_agent_info — agentInfo PATCH + echoed brief (no live network)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_patch_agent_info_returns_echoed_brief(tmp_path: Path) -> None:
    """A successful PATCH returns the projectBrief echoed in the response and
    sends both the enabled + cards update masks."""
    c = FlowApiClient(profile_dir=tmp_path / "prof")
    echoed = {"enabled": True, "cards": [{"title": "Crayon", "description": "a", "enabled": True}]}
    c._patch_json = AsyncMock(return_value={"agentInfo": {"projectBrief": echoed}})  # type: ignore[method-assign]

    brief = await c.patch_agent_info(
        "proj-1", enabled=True, cards=(AgentInstruction(text="a", title="Crayon"),)
    )

    assert brief == echoed
    c._patch_json.assert_awaited_once()  # type: ignore[attr-defined]
    url = c._patch_json.await_args.args[0]  # type: ignore[attr-defined]
    body = c._patch_json.await_args.args[1]  # type: ignore[attr-defined]
    assert "project_brief.enabled" in url
    assert "project_brief.cards" in url
    assert body["projectBrief"]["enabled"] is True
    assert body["projectBrief"]["cards"][0]["title"] == "Crayon"


@pytest.mark.asyncio
async def test_patch_agent_info_noop_when_nothing_to_patch(tmp_path: Path) -> None:
    """No enabled flag and no cards → returns {} without any HTTP call."""
    c = FlowApiClient(profile_dir=tmp_path / "prof")
    c._patch_json = AsyncMock()  # type: ignore[method-assign]

    result = await c.patch_agent_info("proj-1")

    assert result == {}
    c._patch_json.assert_not_awaited()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_patch_agent_info_enabled_only_mask(tmp_path: Path) -> None:
    """enabled=True with no cards patches only the enabled mask."""
    c = FlowApiClient(profile_dir=tmp_path / "prof")
    c._patch_json = AsyncMock(return_value={})  # type: ignore[method-assign]

    result = await c.patch_agent_info("proj-1", enabled=True)

    assert result == {}  # empty/absent echo degrades to {}
    url = c._patch_json.await_args.args[0]  # type: ignore[attr-defined]
    assert "project_brief.enabled" in url
    assert "project_brief.cards" not in url


# ---------------------------------------------------------------------------
# get_agent_info — reads the brief from projectInitialData (no GET /agentInfo)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_agent_info_reads_brief_from_project_initial_data(tmp_path: Path) -> None:
    """get_agent_info unwraps the projectInitialData tRPC envelope and returns
    the ProjectBrief — there is no GET /agentInfo route."""
    c = FlowApiClient(profile_dir=tmp_path / "prof")
    c._get_json = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "result": {
                "data": {
                    "json": {
                        "agentInfo": {
                            "projectBrief": {
                                "enabled": True,
                                "cards": [
                                    {
                                        "id": "c1",
                                        "title": "Crayon",
                                        "description": "crayon",
                                        "enabled": True,
                                        "imageReferenceMediaIds": ["m1"],
                                    }
                                ],
                            },
                            "agentToggleState": "AGENT_TOGGLE_STATE_ENABLED",
                        }
                    }
                }
            }
        }
    )

    brief = await c.get_agent_info("proj-1")

    assert brief.enabled is True
    assert brief.agent_toggle_state == "AGENT_TOGGLE_STATE_ENABLED"
    assert len(brief.cards) == 1
    assert brief.cards[0].id == "c1"
    assert brief.cards[0].image_media_ids == ("m1",)
    # URL carried the projectId as a tRPC input query.
    url = c._get_json.await_args.args[0]  # type: ignore[attr-defined]
    assert "projectInitialData" in url and "proj-1" in url


@pytest.mark.asyncio
async def test_get_agent_info_absent_brief_is_empty(tmp_path: Path) -> None:
    c = FlowApiClient(profile_dir=tmp_path / "prof")
    c._get_json = AsyncMock(return_value={"result": {"data": {"json": {}}}})  # type: ignore[method-assign]

    brief = await c.get_agent_info("proj-1")

    assert brief.enabled is False
    assert brief.cards == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("flow_host", ["auto", "labs.google"])
async def test_agent_info_methods_refuse_migrated_host_before_io(
    tmp_path: Path, flow_host: str
) -> None:
    """#1812: served flow.google.com exits 36 (charged='no', next_action='none') before I/O."""
    from types import SimpleNamespace

    from gflow_cli.config import Settings
    from gflow_cli.errors import FlowHostMigratedError

    c = FlowApiClient(
        profile_dir=tmp_path / "prof", settings=Settings(home=tmp_path, flow_host=flow_host)
    )
    c._page = SimpleNamespace(url="https://flow.google.com/project/proj-1")  # type: ignore[assignment]
    c._get_json = AsyncMock()  # type: ignore[method-assign]
    c._patch_json = AsyncMock()  # type: ignore[method-assign]

    with pytest.raises(FlowHostMigratedError) as exc_get:
        await c.get_agent_info("proj-1")
    assert exc_get.value.charged == "no"
    assert exc_get.value.resolved_next_action() == "none"
    c._get_json.assert_not_awaited()  # type: ignore[attr-defined]

    with pytest.raises(FlowHostMigratedError) as exc_patch:
        await c.patch_agent_info("proj-1", enabled=True)
    assert exc_patch.value.charged == "no"
    assert exc_patch.value.resolved_next_action() == "none"
    c._patch_json.assert_not_awaited()  # type: ignore[attr-defined]
    # Measured: the agentInfo write needs a labs.google session token, which an account
    # served flow.google.com does not have (exit 3 on develop, 2026-12-07).
    detail = exc_patch.value.detail
    assert "cannot drive instruction cards on an account served flow.google.com yet" in detail
    assert "labs.google session" in detail
    assert "only through" not in detail


# ---------------------------------------------------------------------------
# Cancellation-complete teardown (Task D4)
# ---------------------------------------------------------------------------


def _recording_playwright(
    monkeypatch: pytest.MonkeyPatch,
    order: list[str],
    *,
    context_close: object = None,
) -> tuple[object, object]:
    """Fake the Playwright stack, recording context.close / pw.stop into ``order``.

    ``context_close`` overrides the context-close coroutine (e.g. one that
    blocks so a cancellation can land mid-close). Returns (fake_context, fake_pw).
    """
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    fake_page = MagicMock()
    fake_page.goto = AsyncMock()

    fake_context = MagicMock()
    fake_context.pages = [fake_page]
    fake_context.new_page = AsyncMock(return_value=fake_page)
    fake_context.add_init_script = AsyncMock()
    # No real browser so close_context_bounded's force-close path is a no-op.
    fake_context.browser = None

    async def _default_close() -> None:
        order.append("context_close")

    fake_context.close = context_close or _default_close

    fake_pw = MagicMock()

    async def _stop() -> None:
        order.append("driver_stop")

    fake_pw.stop = _stop
    fake_pw.chromium.launch_persistent_context = AsyncMock(return_value=fake_context)

    starter = MagicMock()
    starter.start = AsyncMock(return_value=fake_pw)
    monkeypatch.setattr("gflow_cli.api.client.async_playwright", lambda: starter)
    _ = asyncio  # keep the import referenced for symmetry with callers
    return fake_context, fake_pw


@pytest.mark.asyncio
async def test_teardown_order_browser_before_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D4 teardown order: the context closes and the driver stops (step 4)
    BEFORE the profile lease is released (step 6) — proven with recording fakes."""
    monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    from gflow_cli.profile_lease import ProfileLease

    order: list[str] = []

    def acq(self: ProfileLease) -> ProfileLease:
        order.append("lease_acquire")
        return self

    def rel(self: ProfileLease) -> None:
        order.append("lease_release")

    monkeypatch.setattr(ProfileLease, "acquire", acq)
    monkeypatch.setattr(ProfileLease, "release", rel)
    _recording_playwright(monkeypatch, order)

    async with FlowApiClient(profile_dir=tmp_path, transport=_FakeTransport()):
        pass

    assert order == ["lease_acquire", "context_close", "driver_stop", "lease_release"]


@pytest.mark.asyncio
async def test_cancel_during_context_close_still_stops_playwright(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D4: a CancelledError landing while the BrowserContext is still closing
    must NOT skip the driver stop or the lease release, and must propagate."""
    import asyncio

    monkeypatch.delenv("GFLOW_CLI_TRANSPORT", raising=False)
    from gflow_cli.profile_lease import ProfileLease

    order: list[str] = []
    released: list[bool] = []
    monkeypatch.setattr(ProfileLease, "acquire", lambda self: self)
    monkeypatch.setattr(ProfileLease, "release", lambda self: released.append(True))

    close_started = asyncio.Event()

    async def _blocking_close() -> None:
        # Signal that we are inside context.close, then block until cancelled so
        # the cancellation is guaranteed to land mid-close.
        order.append("context_close_started")
        close_started.set()
        await asyncio.Event().wait()

    _recording_playwright(monkeypatch, order, context_close=_blocking_close)

    client = FlowApiClient(profile_dir=tmp_path, transport=_FakeTransport())
    await client.__aenter__()

    close_task = asyncio.create_task(client._close_browser_resources())
    await asyncio.wait_for(close_started.wait(), timeout=1)
    close_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await close_task

    # Driver was still stopped despite the cancel landing mid-context-close, and
    # the lease was released last.
    assert "driver_stop" in order
    assert released == [True]
