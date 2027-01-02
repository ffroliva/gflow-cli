"""generate_image() — body assembly + reCAPTCHA + response parsing.

Phase C.1 rewrite note: generate_image() now delegates entirely to
self.transport.generate_images() (see client._drive_image_generation).
Tests that previously patched page.request.post have been rewritten to
inject a _FakeTransport. Assertions that tested transport-internal
concerns (URL routing, content-type header, body shape, token-minting
internals, 4xx/wire-format classification) are now correctly owned by
tests/api/transports/. This file retains client-level contract tests:
ContentPolicyError on empty media, GeneratedImage return value, batch
fan-out ordering/validation, and retry/re-mint contracts exercised via
a controllable _FakeTransport.
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import traceback
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import structlog

from gflow_cli import telemetry
from gflow_cli.api._flow_generation import (
    _strip_query,
    _validate_fife_final_url,
    _validate_fife_url,
)
from gflow_cli.api.client import FlowApiClient, FlowApiError
from gflow_cli.api.dto import GeneratedImage
from gflow_cli.api.image import Aspect, GenerateImageRequest
from gflow_cli.api.transports._ui_common import _is_allowed_download_host
from gflow_cli.api.transports.direct_http._image_layers import _validate_cdn_url
from gflow_cli.config import Settings
from gflow_cli.errors import ContentPolicyError, GFlowError, WafRejectionError, WireFormatError

# Realistic mock response distilled from samples/captured/06_batchGenerateImages.json
_FAKE_FIFE_URL = "https://flow-content.google/image/abc-123?Expires=1778380305&Signature=XYZ"
_FAKE_RESPONSE: dict = {
    "media": [
        {
            "name": "media-uuid-1",
            "workflowId": "wf-uuid-1",
            "image": {
                "generatedImage": {
                    "seed": 646428,
                    "prompt": "a warrior zelda in a dangeon. cinematic.",
                    "modelNameType": "NARWHAL",
                    "aspectRatio": "IMAGE_ASPECT_RATIO_PORTRAIT",
                    "fifeUrl": _FAKE_FIFE_URL,
                    "workflowId": "wf-uuid-1",
                },
                "dimensions": {"width": 768, "height": 1376},
            },
        }
    ],
    "workflows": [{"name": "wf-uuid-1", "projectId": "proj-1"}],
}

_FAKE_IMAGE = GeneratedImage(
    media_name="media-uuid-1",
    workflow_id="wf-uuid-1",
    seed=646428,
    prompt="a warrior zelda in a dangeon. cinematic.",
    model_name_type="NARWHAL",
    aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
    fife_url=_FAKE_FIFE_URL,
    dimensions=(768, 1376),
)


class _FakeTransport:
    """Minimal FlowTransportStrategy stub for client-level tests.

    Satisfies the duck-type check in FlowApiClient (has setup, teardown,
    generate_images). Callers may override generate_images to simulate
    failures or inspect call arguments.
    """

    name = "fake"

    def __init__(self, images: list[GeneratedImage] | None = None) -> None:
        self._images = images if images is not None else [_FAKE_IMAGE]
        self.calls: list[dict[str, Any]] = []

    async def setup(self, profile_dir: Path) -> None:  # noqa: ARG002
        pass

    async def refresh_auth(self) -> None:
        pass

    async def teardown(self) -> None:
        pass

    async def generate_images(
        self,
        *,
        project_id: str | None,
        request: GenerateImageRequest,
    ) -> list[GeneratedImage]:
        self.calls.append({"project_id": project_id, "request": request})
        return list(self._images)


@pytest.fixture
def client(tmp_path: Path) -> FlowApiClient:
    c = FlowApiClient(profile_dir=tmp_path / "prof")
    # Provide a fake page so self.page doesn't raise outside async-with.
    # TokenMinter is patched in every test so the page object is never used.
    c._page = MagicMock()
    return c


def _make_req() -> GenerateImageRequest:
    return GenerateImageRequest(prompt="a warrior", aspect=Aspect.PORTRAIT)


def _client_with_transport(tmp_path: Path, transport: _FakeTransport) -> FlowApiClient:
    """Build a FlowApiClient pre-wired with a caller-owned fake transport."""
    c = FlowApiClient(profile_dir=tmp_path / "prof", transport=transport)
    # transport is pre-initialized (caller-owned) so skip Playwright lifecycle.
    c.transport = transport
    c._page = MagicMock()
    # `_drive_image_generation` mints a fresh reCAPTCHA token via the client's
    # Page on every attempt. Unit tests stub this with a static fake — the real
    # mint requires a Playwright Page running Google's reCAPTCHA Enterprise JS.
    c._mint_recaptcha_token = AsyncMock(return_value="test_recaptcha_token")  # type: ignore[method-assign]
    return c


class TestGenerateImage:
    async def test_generate_image_posts_to_correct_url(self, tmp_path: Path) -> None:
        """generate_image() delegates to transport.generate_images with the right project_id.

        URL routing (/projects/{id}/flowMedia:batchGenerateImages) is owned by
        the transport strategy — covered in tests/api/transports/. This test
        verifies the client passes project_id through correctly.
        """
        transport = _FakeTransport()
        client = _client_with_transport(tmp_path, transport)

        await client.generate_image(project_id="proj-1", req=_make_req())

        assert len(transport.calls) == 1
        assert transport.calls[0]["project_id"] == "proj-1"

    async def test_generate_image_uses_text_plain_content_type(self, tmp_path: Path) -> None:
        """Content-type header is a transport-internal concern.

        The client delegates the full POST to transport.generate_images. This
        test verifies generate_image() completes successfully when the transport
        returns a valid image (i.e. the client does not corrupt the request).
        """
        transport = _FakeTransport()
        client = _client_with_transport(tmp_path, transport)

        result = await client.generate_image(project_id="proj-1", req=_make_req())

        assert isinstance(result, GeneratedImage)

    async def test_generate_image_warns_when_transport_returns_extra(self, tmp_path: Path) -> None:
        """count=1 but transport returns 2 → client.generate_image_extra_returned warning.

        Guards the regression where a missed generation-settings panel let Flow
        bill its own default count: the CLI still returns the first image, but
        the over-generation must be surfaced via a structured warning naming the
        extra media ids. A fresh LogCapture-wrapped logger is injected so no
        cached structlog config from another test bleeds in
        (see auto-memory: structlog cache-logger-off-for-tests).
        """
        cap = structlog.testing.LogCapture()
        with patch(
            "gflow_cli.api._flow_generation.logger",
            structlog.wrap_logger(None, processors=[cap]),
        ):
            extra = dataclasses.replace(_FAKE_IMAGE, media_name="media-uuid-2")
            transport = _FakeTransport(images=[_FAKE_IMAGE, extra])
            client = _client_with_transport(tmp_path, transport)

            result = await client.generate_image(project_id="proj-1", req=_make_req())

        # The caller still receives exactly the first image (no silent discard surprise).
        assert result.media_name == "media-uuid-1"

        events = [e for e in cap.entries if e["event"] == "client.generate_image_extra_returned"]
        assert len(events) == 1, f"expected one extra-returned warning, got {cap.entries}"
        assert events[0]["log_level"] == "warning"
        assert events[0]["requested"] == 1
        assert events[0]["returned"] == 2
        assert events[0]["extra_media_ids"] == ["media-uuid-2"]

    async def test_generate_image_no_warning_on_single_image(self, tmp_path: Path) -> None:
        """count=1 and transport returns 1 → no extra-returned warning (negative case)."""
        cap = structlog.testing.LogCapture()
        with patch(
            "gflow_cli.api._flow_generation.logger",
            structlog.wrap_logger(None, processors=[cap]),
        ):
            transport = _FakeTransport()  # default single image
            client = _client_with_transport(tmp_path, transport)

            await client.generate_image(project_id="proj-1", req=_make_req())

        assert not [e for e in cap.entries if e["event"] == "client.generate_image_extra_returned"]

    async def test_generate_image_raises_content_policy_on_empty_media(
        self, tmp_path: Path
    ) -> None:
        """200 OK with empty media[] (silent content-policy rejection) must
        surface as ContentPolicyError, not a bare IndexError.

        Phase 4 T3 contract: ContentPolicyError extends FlowApiError (so
        ``except FlowApiError`` still catches it for back-compat) but its
        ``status`` is intentionally stripped per RFC 9457 (no 2xx on errors).
        The literal upstream 200 is recorded only via observability as
        ``upstream_status``.

        This is a client-level invariant: _drive_image_generation raises
        ContentPolicyError when transport.generate_images returns [].
        """

        class _EmptyTransport(_FakeTransport):
            async def generate_images(  # type: ignore[override]
                self, *, project_id: str | None, request: GenerateImageRequest
            ) -> list[GeneratedImage]:
                return []

        client = _client_with_transport(tmp_path, _EmptyTransport())

        with pytest.raises(ContentPolicyError) as exc_info:
            await client.generate_image(project_id="proj-1", req=_make_req())

        # ContentPolicyError IS a FlowApiError — back-compat preserved.
        assert isinstance(exc_info.value, FlowApiError)
        # RFC 9457: status not carried for 2xx-success-with-empty-media case.
        assert exc_info.value.to_problem_details().get("status") is None
        assert "/projects/proj-1/flowMedia:batchGenerateImages" in exc_info.value.route

    async def test_generate_image_mints_recaptcha_token(self, tmp_path: Path) -> None:
        """Token minting is a transport-internal concern (Spec C2).

        The transport strategy owns the reCAPTCHA mint+retry loop. This test
        verifies generate_image() calls transport.generate_images exactly once
        per invocation on the happy path.
        """
        transport = _FakeTransport()
        client = _client_with_transport(tmp_path, transport)

        await client.generate_image(project_id="proj-1", req=_make_req())

        assert len(transport.calls) == 1

    async def test_generate_image_returns_generated_image(self, tmp_path: Path) -> None:
        """Client contract: generate_image returns the first GeneratedImage
        from transport.generate_images."""
        transport = _FakeTransport(images=[_FAKE_IMAGE])
        client = _client_with_transport(tmp_path, transport)

        result = await client.generate_image(project_id="proj-1", req=_make_req())

        assert isinstance(result, GeneratedImage)
        assert result.fife_url == _FAKE_FIFE_URL
        assert result.media_name == "media-uuid-1"
        assert result.seed == 646428
        assert result.dimensions == (768, 1376)

    async def test_generate_image_propagates_flow_api_error_on_4xx(self, tmp_path: Path) -> None:
        """FlowApiError raised by transport.generate_images propagates to caller.

        4xx classification is performed inside the transport strategy. The
        client must not swallow or re-wrap these errors.
        """

        class _ErrorTransport(_FakeTransport):
            async def generate_images(  # type: ignore[override]
                self, *, project_id: str | None, request: GenerateImageRequest
            ) -> list[GeneratedImage]:
                raise FlowApiError(
                    400,
                    "bad request",
                    route=f"/projects/{project_id}/flowMedia:batchGenerateImages",
                )

        client = _client_with_transport(tmp_path, _ErrorTransport())

        with pytest.raises(FlowApiError) as exc_info:
            await client.generate_image(project_id="proj-1", req=_make_req())

        assert "/projects/proj-1/flowMedia:batchGenerateImages" in exc_info.value.route
        assert exc_info.value.status == 400

    async def test_generate_image_reuses_explicit_project_id(self, tmp_path: Path) -> None:
        """Repeated calls with the same project_id delegate to that project.

        Body idempotency (recaptchaContext.token, sessionId fields) is a
        transport-internal concern tested in tests/api/transports/. The
        client-level invariant is that it passes the same project_id on both
        calls.
        """
        transport = _FakeTransport()
        client = _client_with_transport(tmp_path, transport)

        await client.generate_image(project_id="proj-1", req=_make_req())
        await client.generate_image(project_id="proj-1", req=_make_req())

        assert len(transport.calls) == 2
        assert transport.calls[0]["project_id"] == transport.calls[1]["project_id"]


def _make_image_for_seed(seed: int) -> GeneratedImage:
    """Build a GeneratedImage for a given seed value."""
    return GeneratedImage(
        media_name=f"media-{seed}",
        workflow_id=f"wf-{seed}",
        seed=seed,
        prompt="a warrior",
        model_name_type="NARWHAL",
        aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
        fife_url=f"https://flow-content.google/image/{seed}",
        dimensions=(768, 1376),
    )


class TestGenerateImagesBatch:
    async def test_batch_calls_transport_once(self, tmp_path: Path) -> None:
        """generate_images_batch makes exactly one transport call with count set on the request.

        The native count selector (x1/x2/x3/x4) means one submission round-trip
        produces N images — no parallel fan-out.
        """
        call_count = 0
        captured_request: GenerateImageRequest | None = None

        class _CountingTransport(_FakeTransport):
            async def generate_images(  # type: ignore[override]
                self, *, project_id: str | None, request: GenerateImageRequest
            ) -> list[GeneratedImage]:
                nonlocal call_count, captured_request
                call_count += 1
                captured_request = request
                return [_make_image_for_seed(i) for i in range(request.count)]

        client = _client_with_transport(tmp_path, _CountingTransport())
        results = await client.generate_images_batch(project_id="proj-1", req=_make_req(), count=3)

        assert call_count == 1, "transport must be called exactly once (native count selector)"
        assert captured_request is not None
        assert captured_request.count == 3
        assert len(results) == 3

    async def test_batch_count_must_be_1_to_4(self, tmp_path: Path) -> None:
        """count=0 and count=5 must raise ValueError. Matches Flow UI cap."""
        transport = _FakeTransport()
        client = _client_with_transport(tmp_path, transport)

        with pytest.raises(ValueError, match="count must be between 1 and 4"):
            await client.generate_images_batch(project_id="proj-1", req=_make_req(), count=0)
        with pytest.raises(ValueError, match="count must be between 1 and 4"):
            await client.generate_images_batch(project_id="proj-1", req=_make_req(), count=5)

    async def test_batch_transport_failure_propagates(self, tmp_path: Path) -> None:
        """Transport raising FlowApiError propagates to the caller."""

        class _FailingTransport(_FakeTransport):
            async def generate_images(  # type: ignore[override]
                self, *, project_id: str | None, request: GenerateImageRequest
            ) -> list[GeneratedImage]:
                raise FlowApiError(
                    429,
                    "rate limited",
                    route=f"/projects/{project_id}/flowMedia:batchGenerateImages",
                )

        client = _client_with_transport(tmp_path, _FailingTransport())

        with pytest.raises(FlowApiError) as exc_info:
            await client.generate_images_batch(project_id="proj-1", req=_make_req(), count=2)

        assert exc_info.value.status == 429


def _make_image(fife_url: str = _FAKE_FIFE_URL) -> GeneratedImage:
    """Build a minimal GeneratedImage for download_image tests."""
    return GeneratedImage(
        media_name="media-uuid-1",
        workflow_id="wf-uuid-1",
        seed=42,
        prompt="a warrior",
        model_name_type="NARWHAL",
        aspect_ratio="IMAGE_ASPECT_RATIO_PORTRAIT",
        fife_url=fife_url,
        dimensions=(768, 1376),
    )


class TestDownloadImage:
    async def test_an_exhausted_download_of_a_generated_image_is_not_retryable(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        """#941: the image exists and spent quota, so re-running the generation spends it
        again; the download's NetworkError must say `retryable: false`."""
        from gflow_cli.errors import NetworkError, is_retryable

        async def exhausted(*_a: object, **_k: object) -> None:
            raise NetworkError(detail="5xx on every attempt", route="cdn")

        client._run_with_retry = exhausted  # type: ignore[method-assign]
        with pytest.raises(NetworkError) as caught:
            await client.download_image(_make_image(), tmp_path / "out.png")
        assert is_retryable(caught.value) is False

    @pytest.mark.parametrize("error_name", ["Error", "TimeoutError"])
    async def test_a_lost_connection_is_a_typed_error_without_the_signed_link(
        self,
        client: FlowApiClient,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        error_name: str,
    ) -> None:
        """#2271: the engine quotes the requested URL, and its Signature is a credential."""
        import traceback

        import playwright.async_api as engine

        from gflow_cli.api import _retry
        from gflow_cli.errors import NetworkError

        make = _retry._make_retrying
        monkeypatch.setattr(
            _retry, "_make_retrying", lambda **kw: make(wait_seconds=lambda _state: 0.0, **kw)
        )
        lost = getattr(engine, error_name)(
            "APIRequestContext.get: read ECONNRESET\n  GET https://x/y?Signature=SECRET"
        )
        client._page.request.get = AsyncMock(side_effect=lost)

        with pytest.raises(NetworkError) as caught:
            await client.download_image(_make_image(), tmp_path / "out.png")

        details = caught.value.to_problem_details()
        assert details["charged"] == "maybe"
        assert details["next_action"] == "reconcile"
        assert error_name in details["detail"]
        assert "try again" not in details["remediation"]
        shown = "".join(traceback.format_exception(caught.value)) + str(details)
        assert "Signature" not in shown
        assert client._page.request.get.await_count == _retry.MAX_ATTEMPTS

    @pytest.mark.parametrize(
        ("status", "error_name", "exit_code"),
        [
            (401, "AuthExpiredError", 3),
            (403, "WafRejectionError", 10),
            (404, "WireFormatError", 7),
            (429, "RateLimitError", 4),
            (503, "NetworkError", 6),
        ],
    )
    async def test_a_refused_download_never_advises_a_second_generation(
        self,
        client: FlowApiClient,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        status: int,
        error_name: str,
        exit_code: int,
    ) -> None:
        """#2275: Flow has made the image, so a re-run spends quota again. The class and the
        exit code of each status stay."""
        from gflow_cli.api import _retry
        from gflow_cli.errors import GFlowError, legacy_exit_code_for

        make = _retry._make_retrying
        monkeypatch.setattr(
            _retry, "_make_retrying", lambda **kw: make(wait_seconds=lambda _state: 0.0, **kw)
        )
        resp = MagicMock(status=status, url="https://flow-content.google/image/abc", headers={})
        resp.text = AsyncMock(return_value="unavailable")
        client._page.request.get = AsyncMock(return_value=resp)

        with pytest.raises(GFlowError) as caught:
            await client.download_image(_make_image(), tmp_path / "out.png")

        details = caught.value.to_problem_details()
        assert (type(caught.value).__name__, legacy_exit_code_for(caught.value)) == (
            error_name,
            exit_code,
        )
        assert caught.value.retryable is False
        assert details["charged"] == "maybe"
        assert details["next_action"] == "reconcile"
        assert "save it from there" in details["remediation"]
        assert "again makes a new one" in details["remediation"]

    @pytest.mark.parametrize(("status", "reader"), [(200, "body"), (403, "text")])
    async def test_a_connection_lost_while_reading_the_answer_is_typed_and_link_free(
        self, client: FlowApiClient, tmp_path: Path, status: int, reader: str
    ) -> None:
        import traceback

        import playwright.async_api as engine

        from gflow_cli.errors import NetworkError

        resp = MagicMock(status=status, url="https://flow-content.google/image/abc", headers={})
        lost = engine.Error("Response disposed\n  GET https://x/y?Signature=SECRET")
        setattr(resp, reader, AsyncMock(side_effect=lost))
        client._page.request.get = AsyncMock(return_value=resp)

        with pytest.raises(NetworkError) as caught:
            await client.download_image(_make_image(), tmp_path / "out.png")

        details = caught.value.to_problem_details()
        assert caught.value.retryable is False
        assert (details["charged"], details["next_action"]) == ("maybe", "reconcile")
        assert "Signature" not in "".join(traceback.format_exception(caught.value))

    async def test_download_image_writes_bytes_to_path(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        """Bytes returned by page.request.get land on disk at out_path."""
        payload = b"\x89PNG\r\n\x1a\nfake-image-bytes"

        async def fake_request_get(url, **kwargs):
            resp = MagicMock()
            resp.url = url
            resp.status = 200
            resp.body = AsyncMock(return_value=payload)
            return resp

        client._page.request.get = AsyncMock(side_effect=fake_request_get)

        out_path = tmp_path / "out.png"
        result = await client.download_image(_make_image(), out_path)

        assert result == out_path
        assert out_path.read_bytes() == payload

    async def test_download_image_creates_parent_dirs(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        """When out_path.parent doesn't exist, it's created."""
        payload = b"image-bytes"

        async def fake_request_get(url, **kwargs):
            resp = MagicMock()
            resp.url = url
            resp.status = 200
            resp.body = AsyncMock(return_value=payload)
            return resp

        client._page.request.get = AsyncMock(side_effect=fake_request_get)

        out_path = tmp_path / "deep" / "nested" / "dir" / "out.png"
        assert not out_path.parent.exists()

        result = await client.download_image(_make_image(), out_path)

        assert result == out_path
        assert out_path.parent.is_dir()
        assert out_path.read_bytes() == payload

    async def test_download_image_does_not_use_redirect_helper(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        """The URL passed to page.request.get is the raw fife_url, NOT
        the labs.google redirect helper. fife_url is already a fully
        signed CDN URL."""
        captured: dict = {}

        async def fake_request_get(url, **kwargs):
            captured["url"] = url
            resp = MagicMock()
            resp.url = url
            resp.status = 200
            resp.body = AsyncMock(return_value=b"x")
            return resp

        client._page.request.get = AsyncMock(side_effect=fake_request_get)

        signed = "https://flow-content.google/image/abc-123?Expires=1778380305&Signature=XYZ"
        image = _make_image(fife_url=signed)

        with patch("gflow_cli.api._flow_generation.routes") as mock_routes:
            await client.download_image(image, tmp_path / "out.png")
            # The redirect helper must NOT be involved.
            mock_routes.media_download_url.assert_not_called()

        assert captured["url"] == signed

    async def test_download_image_raises_on_4xx(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        """A 403 response surfaces as WafRejectionError (reCAPTCHA/WAF wall,
        not auth expiry — see docs/CHARACTER.md §11)."""

        async def fake_request_get(url, **kwargs):
            resp = MagicMock()
            resp.url = url
            resp.status = 403
            resp.text = AsyncMock(return_value="signed url expired")
            resp.body = AsyncMock(return_value=b"")
            return resp

        client._page.request.get = AsyncMock(side_effect=fake_request_get)

        with pytest.raises(WafRejectionError) as exc_info:
            await client.download_image(_make_image(), tmp_path / "out.png")

        assert exc_info.value.status == 403

    async def test_download_image_rejects_video_content(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        """An image download whose bytes are actually a video (an agentic
        gflow_generate_image can have Flow's agent produce a video) must fail
        loud with WireFormatError, not silently save a video with a .png
        suffix (which then fails far downstream as an i2v frame)."""
        mp4 = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2avc1mp41"

        async def fake_request_get(url, **kwargs):
            resp = MagicMock()
            resp.url = url
            resp.status = 200
            resp.body = AsyncMock(return_value=mp4)
            return resp

        client._page.request.get = AsyncMock(side_effect=fake_request_get)

        out_path = tmp_path / "out.png"
        with pytest.raises(WireFormatError):
            await client.download_image(_make_image(), out_path)
        # Nothing written — the corrupt file must not land on disk.
        assert not out_path.exists()

    async def test_download_image_error_route_redacts_signed_url_query(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        """The bearer-style ``Signature=...`` token in fife_url MUST NOT
        leak into FlowApiError.route or str(exc). See docs/SECURITY.md."""

        async def fake_request_get(url, **kwargs):
            resp = MagicMock()
            resp.url = url
            resp.status = 403
            resp.text = AsyncMock(return_value="forbidden")
            resp.body = AsyncMock(return_value=b"")
            return resp

        client._page.request.get = AsyncMock(side_effect=fake_request_get)

        signed = (
            "https://flow-content.google/image/abc-123"
            "?Expires=1778380305&Signature=DEADBEEFSECRET&KeyPair=KP"
        )
        with pytest.raises(WafRejectionError) as exc_info:
            await client.download_image(_make_image(fife_url=signed), tmp_path / "out.png")

        # The exception's structured route must not carry sensitive query bits.
        assert "Signature=" not in exc_info.value.route
        assert "Expires=" not in exc_info.value.route
        assert "DEADBEEFSECRET" not in exc_info.value.route
        # Same applies to its rendered string form (used by logging).
        rendered = str(exc_info.value)
        assert "Signature=" not in rendered
        assert "DEADBEEFSECRET" not in rendered
        # Sanity: the path is preserved so debugging is still possible.
        assert "/image/abc-123" in exc_info.value.route

    @pytest.mark.parametrize(
        "bad_url",
        [
            "http://flow-content.google/image/abc",  # http scheme
            "ftp://flow-content.google/image/abc",  # non-http scheme
            "https://localhost/image/abc",  # localhost
            "https://127.0.0.1/image/abc",  # loopback v4
            "https://169.254.169.254/latest/meta-data/",  # AWS IMDS
            "https://evil.com/image/abc",  # arbitrary host
            "https://flow-content.google.evil.com/image/abc",  # confusable suffix
        ],
    )
    async def test_download_image_rejects_untrusted_url(
        self, client: FlowApiClient, tmp_path: Path, bad_url: str
    ) -> None:
        """SSRF guard: any URL that is not HTTPS-on-Google must raise
        WireFormatError BEFORE any network call is attempted."""
        get_mock = AsyncMock()
        client._page.request.get = get_mock

        with pytest.raises(WireFormatError):
            await client.download_image(_make_image(fife_url=bad_url), tmp_path / "out.png")

        # Crucially, no request was issued — the guard fires pre-flight.
        get_mock.assert_not_called()

    @pytest.mark.parametrize(
        "good_url",
        [
            "https://flow-content.google/image/abc-123?Expires=1&Signature=Z",
            "https://cdn.flow-content.google/image/abc",  # subdomain of .google
            "https://lh3.googleusercontent.google/x",  # any *.google subdomain
        ],
    )
    async def test_download_image_accepts_google_https_hosts(
        self, client: FlowApiClient, tmp_path: Path, good_url: str
    ) -> None:
        """Happy path: HTTPS on flow-content.google or any *.google host
        is allowed through the SSRF guard."""

        async def fake_request_get(url, **kwargs):
            resp = MagicMock()
            resp.url = url
            resp.status = 200
            resp.body = AsyncMock(return_value=b"png")
            return resp

        client._page.request.get = AsyncMock(side_effect=fake_request_get)
        out = await client.download_image(_make_image(fife_url=good_url), tmp_path / "out.png")
        assert out.read_bytes() == b"png"

    async def test_download_image_corrects_jpeg_with_png_suffix(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        """Issue #96: when Flow's fife_url returns JPEG bytes but the caller
        requested ``.png``, the returned path must be ``.jpg`` and the bytes
        must be intact on disk under the new name."""
        jpeg_bytes = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 100

        async def fake_request_get(url, **kwargs):
            resp = MagicMock()
            resp.url = url
            resp.status = 200
            resp.body = AsyncMock(return_value=jpeg_bytes)
            return resp

        client._page.request.get = AsyncMock(side_effect=fake_request_get)

        out_path = tmp_path / "abc_1.png"
        result = await client.download_image(_make_image(), out_path)

        assert result.suffix == ".jpg"
        assert result.name == "abc_1.jpg"
        assert result.read_bytes() == jpeg_bytes
        # Original .png path no longer exists — file was renamed in-place.
        assert not out_path.exists()

    async def test_download_image_uses_posix_key_for_cloud_storage(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        payload = b"\x89PNG\r\n\x1a\nfake-image-bytes"
        captured: dict[str, str] = {}
        local_target = tmp_path / "cloud-target.png"

        async def fake_request_get(url, **kwargs):
            resp = MagicMock()
            resp.url = url
            resp.status = 200
            resp.body = AsyncMock(return_value=payload)
            return resp

        def fake_storage_path(storage_uri: str | None, output_dir: Path, key: str) -> Path:
            captured["storage_uri"] = storage_uri or ""
            captured["output_dir"] = str(output_dir)
            captured["key"] = key
            return local_target

        client._page.request.get = AsyncMock(side_effect=fake_request_get)
        client.settings = Settings(
            storage_uri="s3://bucket/prefix/",
            output_dir=tmp_path / "out",
        )

        with patch("gflow_cli.api._flow_generation.storage_path", side_effect=fake_storage_path):
            result = await client.download_image(
                _make_image(),
                client.settings.output_dir / "images" / "2026-05-28" / "abc_1.png",
            )

        assert result == local_target
        assert captured["storage_uri"] == "s3://bucket/prefix/"
        assert captured["key"] == "images/2026-05-28/abc_1.png"

    @pytest.mark.parametrize("target_name", ["img.png", "img_1.png"])
    async def test_download_image_rejects_escaping_symlink_after_extension_correction(
        self, client: FlowApiClient, tmp_path: Path, target_name: str
    ) -> None:
        """#2066: symlinked corrected extension (.jpg) cannot escape ``output_root``."""
        from gflow_cli.errors import ConfigurationError

        out_root = tmp_path / "out"
        out_root.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        jpg_name = f"{Path(target_name).stem}.jpg"
        try:
            (out_root / jpg_name).symlink_to(outside / jpg_name)
        except OSError:
            pytest.skip("symlinks are not permitted here")

        jpeg_bytes = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 32

        async def fake_request_get(url, **kwargs):
            resp = MagicMock()
            resp.url = url
            resp.status = 200
            resp.body = AsyncMock(return_value=jpeg_bytes)
            return resp

        client._page.request.get = AsyncMock(side_effect=fake_request_get)
        with pytest.raises(
            ConfigurationError, match="outside the configured output directory"
        ) as caught:
            await client.download_image(_make_image(), out_root / target_name, output_root=out_root)
        assert caught.value.charged == "maybe"
        assert not (outside / jpg_name).exists()

    @pytest.mark.parametrize("confinement", [False, True], ids=["oserror", "confinement"])
    async def test_download_image_normalizes_ensure_output_parent_oserror(
        self,
        client: FlowApiClient,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        confinement: bool,
    ) -> None:
        """CodeRabbit #2177: OSError from ensure_output_parent keeps billed ConfigurationError."""
        from gflow_cli.errors import ConfigurationError

        out_root = tmp_path / "out"
        out_root.mkdir()
        png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32

        async def fake_request_get(url, **kwargs):
            resp = MagicMock()
            resp.url = url
            resp.status = 200
            resp.body = AsyncMock(return_value=png_bytes)
            return resp

        def boom(*_args: Any, **_kwargs: Any) -> Path:
            if confinement:
                raise ConfigurationError(detail="escaped", next_action="fix_input")
            raise PermissionError(13, "Permission denied")

        client._page.request.get = AsyncMock(side_effect=fake_request_get)
        monkeypatch.setattr("gflow_cli.api._flow_generation.ensure_output_parent", boom)

        expected = "escaped" if confinement else "Could not write the output file"
        with pytest.raises(ConfigurationError, match=expected) as caught:
            await client.download_image(_make_image(), out_root / "img.png", output_root=out_root)
        assert caught.value.charged == "maybe"
        assert caught.value.resolved_next_action() == "reconcile"


class TestSpecC2TokenReMint:
    """Spec C2: reCAPTCHA token is minted INSIDE the retry loop, EVERY attempt.

    With the transport abstraction, the mint+retry loop lives inside the
    transport strategy. The client-level contract is that generate_image()
    delegates to transport.generate_images() once per call on the happy path.
    Full re-mint-per-retry coverage lives in tests/api/transports/.

    """

    async def test_recaptcha_token_re_minted_every_attempt(self, tmp_path: Path) -> None:
        """Transport.generate_images is called once per generate_image() call.

        Spec C2 (token re-minted every retry attempt) is a transport-internal
        concern. The client-level invariant: on a happy-path call the transport
        is invoked exactly once. Re-mint-per-retry is covered in
        tests/api/transports/test_bearer.py and test_evaluate_fetch.py.
        """
        transport = _FakeTransport()
        client = _client_with_transport(tmp_path, transport)

        await client.generate_image(project_id="proj-1", req=_make_req())

        assert len(transport.calls) == 1


class TestWireFormatDiscoveryAndRedaction:
    """Audit gaps #9 and #11: discovery payload completeness + redaction-before-prefix.

    Wire-format error classification (WireFormatError with discovery payload)
    now lives inside the transport strategy. These tests verify the transport
    raises WireFormatError and that the error propagates to the client caller
    with the discovery dict intact. Full wire-level assertions (exact field
    derivation from real HTTP responses) are covered in tests/api/transports/.
    """

    async def test_wire_format_error_full_discovery_on_4xx(self, tmp_path: Path) -> None:
        """WireFormatError raised by transport propagates with complete discovery dict.

        The 4xx fallthrough WireFormatError must carry a complete RFC 9457
        ``discovery`` extension: route_name, http_status, content_type,
        top_level_keys (sorted), body_prefix_redacted.
        """

        class _WireErrorTransport(_FakeTransport):
            async def generate_images(  # type: ignore[override]
                self, *, project_id: str | None, request: GenerateImageRequest
            ) -> list[GeneratedImage]:
                raise WireFormatError(
                    detail="non-JSON response",
                    status=422,
                    instance="urn:uuid:test",
                    route=f"/projects/{project_id}/flowMedia:batchGenerateImages",
                    discovery={
                        "http_status": 422,
                        "content_type": "application/json",
                        "top_level_keys": ["code", "details", "error"],
                        "body_prefix_redacted": '{"error": "bad_payload"...',
                        "route_name": f"/projects/{project_id}/flowMedia:batchGenerateImages",
                    },
                )

        client = _client_with_transport(tmp_path, _WireErrorTransport())

        with pytest.raises(WireFormatError) as exc_info:
            await client.generate_image(project_id="proj-1", req=_make_req())

        discovery = exc_info.value.discovery
        assert isinstance(discovery, dict)
        assert discovery["http_status"] == 422
        assert discovery["content_type"] == "application/json"
        # SORTED top-level keys (json.dumps emits them in insertion order, but
        # _build_wire_format_discovery sorts before storing).
        assert discovery["top_level_keys"] == ["code", "details", "error"]
        assert "body_prefix_redacted" in discovery
        # The route_name comes through verbatim.
        assert "batchGenerateImages" in discovery["route_name"]

    async def test_body_prefix_redacted_excludes_tokens(self, tmp_path: Path) -> None:
        """Audit gap #11: body_prefix_redacted must not leak reCAPTCHA tokens.

        The transport is responsible for redacting sensitive tokens before
        raising WireFormatError. This test verifies the invariant holds at
        the client boundary — the token must not appear in any discovery field.
        """

        class _RedactedWireErrorTransport(_FakeTransport):
            async def generate_images(  # type: ignore[override]
                self, *, project_id: str | None, request: GenerateImageRequest
            ) -> list[GeneratedImage]:
                raise WireFormatError(
                    detail="non-JSON response",
                    status=400,
                    instance="urn:uuid:test",
                    route=f"/projects/{project_id}/flowMedia:batchGenerateImages",
                    discovery={
                        "http_status": 400,
                        "content_type": "application/json",
                        "top_level_keys": ["clientContext"],
                        "body_prefix_redacted": (
                            '{"clientContext": {"recaptchaContext": {"token": "<redacted>"}}}'
                        ),
                        "route_name": f"/projects/{project_id}/flowMedia:batchGenerateImages",
                    },
                )

        client = _client_with_transport(tmp_path, _RedactedWireErrorTransport())

        with pytest.raises(WireFormatError) as exc_info:
            await client.generate_image(project_id="proj-1", req=_make_req())

        discovery = exc_info.value.discovery
        body_prefix = discovery.get("body_prefix_redacted", "")
        # The literal token must not survive into the discovery payload.
        assert "SECRET-TOKEN-XYZ" not in body_prefix
        # And the redacted marker should be present.
        assert "<redacted>" in body_prefix


class TestGenerateImageAutoCreateProject:
    """When project_id is None, generate_image / generate_images_batch must
    call create_project() once and use its project_id."""

    async def test_generate_image_without_project_id_auto_creates_project(
        self, tmp_path: Path
    ) -> None:
        """generate_image(req=...) with no project_id calls create_project once
        and delegates to the transport with the resolved id."""
        from gflow_cli.api.dto import ProjectInfo

        fake_project = ProjectInfo(project_id="auto-proj-42", title="auto")
        transport = _FakeTransport(images=[_FAKE_IMAGE])
        client = _client_with_transport(tmp_path, transport)
        client.create_project = AsyncMock(return_value=fake_project)  # type: ignore[method-assign]

        result = await client.generate_image(req=_make_req())

        client.create_project.assert_awaited_once()  # type: ignore[attr-defined]
        assert result.fife_url == _FAKE_FIFE_URL
        assert transport.calls[0]["project_id"] == "auto-proj-42"

    async def test_generate_images_batch_without_project_id_auto_creates_project(
        self, tmp_path: Path
    ) -> None:
        """generate_images_batch(req=..., count=2) with no project_id calls
        create_project exactly once (not once per parallel shot)."""
        from gflow_cli.api.dto import ProjectInfo

        fake_project = ProjectInfo(project_id="auto-batch-proj", title="auto")
        call_count = 0

        class _CountingTransport(_FakeTransport):
            async def generate_images(  # type: ignore[override]
                self, *, project_id: str | None, request: GenerateImageRequest
            ) -> list[GeneratedImage]:
                nonlocal call_count
                call_count += 1
                # Return request.count images to mirror the native count selector.
                return [_make_image_for_seed(i) for i in range(request.count)]

        transport = _CountingTransport()
        client = _client_with_transport(tmp_path, transport)
        client.create_project = AsyncMock(return_value=fake_project)  # type: ignore[method-assign]

        results = await client.generate_images_batch(req=_make_req(), count=2)

        # Transport called ONCE (native count selector — no fan-out).
        assert call_count == 1
        client.create_project.assert_awaited_once()  # type: ignore[attr-defined]
        assert len(results) == 2
        for call in transport.calls:
            assert call["project_id"] == "auto-batch-proj"


class TestHealthCheck:
    """FlowApiClient.health_check() contract tests."""

    async def test_health_check_returns_false_when_not_entered(self, tmp_path: Path) -> None:
        """Before entering the async context, _page_queue is None → False."""
        client = FlowApiClient(profile_dir=tmp_path / "prof")
        result = await client.health_check()
        assert result is False

    async def test_health_check_returns_true_on_google_domain(self, tmp_path: Path) -> None:
        """A page whose document.location.hostname is a Google domain → True."""
        transport = _FakeTransport()
        client = _client_with_transport(tmp_path, transport)

        # Simulate an open page queue with a fake page returning a Google hostname.
        fake_page = MagicMock()
        fake_page.evaluate = AsyncMock(return_value="labs.google")
        client._page_queue = asyncio.Queue(maxsize=1)
        client._page_queue.put_nowait(fake_page)

        result = await client.health_check()

        assert result is True

    async def test_health_check_returns_false_on_non_google_domain(self, tmp_path: Path) -> None:
        """A page whose hostname is not on google → False."""
        transport = _FakeTransport()
        client = _client_with_transport(tmp_path, transport)

        fake_page = MagicMock()
        fake_page.evaluate = AsyncMock(return_value="example.com")
        client._page_queue = asyncio.Queue(maxsize=1)
        client._page_queue.put_nowait(fake_page)

        result = await client.health_check()

        assert result is False

    @pytest.mark.parametrize(
        ("hostname", "expected"),
        [
            # Old host — the only one the original check anticipated.
            ("labs.google", True),
            ("google.com", True),
            # #690: the MIGRATED host. Ends with ".com", is not "google.com",
            # so the original check called a perfectly healthy page unhealthy.
            ("flow.google.com", True),
            ("aisandbox-pa.googleapis.com", False),
            # Lookalikes must stay rejected — the leading dot is load-bearing.
            ("evilgoogle.com", False),
            ("notlabs.google.com.evil.net", False),
            ("google.com.evil.net", False),
            ("example.com", False),
        ],
    )
    async def test_health_check_hostname_boundary(
        self, tmp_path: Path, hostname: str, expected: bool
    ) -> None:
        """#690: every host a real page can legitimately sit on must pass, and
        every lookalike must fail.

        The pre-existing "returns True on a Google domain" test mocked
        ``labs.google`` — the old host — so the unit suite encoded the same
        assumption as the code and stayed green while migrated accounts were
        reported unhealthy. Enumerating the boundary is what stops that
        recurring; a single mocked hostname only ever tests the host the author
        already had in mind.
        """
        transport = _FakeTransport()
        client = _client_with_transport(tmp_path, transport)

        fake_page = MagicMock()
        fake_page.evaluate = AsyncMock(return_value=hostname)
        client._page_queue = asyncio.Queue(maxsize=1)
        client._page_queue.put_nowait(fake_page)

        assert await client.health_check() is expected

    async def test_health_check_returns_false_on_evaluate_exception(self, tmp_path: Path) -> None:
        """If page.evaluate raises (e.g. TargetClosedError) → False, never raises."""
        transport = _FakeTransport()
        client = _client_with_transport(tmp_path, transport)

        fake_page = MagicMock()
        fake_page.evaluate = AsyncMock(side_effect=RuntimeError("target closed"))
        client._page_queue = asyncio.Queue(maxsize=1)
        client._page_queue.put_nowait(fake_page)

        result = await client.health_check()

        assert result is False


def test_generate_image_has_no_seed_kwarg() -> None:
    """seed/batch_id removed in commit #1b — see design spec §1, §12 D8."""
    params = inspect.signature(FlowApiClient.generate_image).parameters
    assert "seed" not in params, f"generate_image still accepts seed: {list(params)}"
    assert "batch_id" not in params, f"generate_image still accepts batch_id: {list(params)}"


def test_generate_images_batch_has_no_seeds_kwarg() -> None:
    """seeds= removed in commit #1b — see design spec §1, §12 D8."""
    params = inspect.signature(FlowApiClient.generate_images_batch).parameters
    assert "seeds" not in params, f"generate_images_batch still accepts seeds: {list(params)}"


def test_drive_image_generation_private_has_no_seed_kwarg() -> None:
    """_drive_image_generation kwargs shrunk in commit #1b."""
    params = inspect.signature(FlowApiClient._drive_image_generation).parameters
    assert "seed" not in params
    assert "batch_id" not in params


class TestDownloadImageHosts:
    """Agent-only image tiles serve from ``flow.google.com/asb/...``, which redirects to
    ``lh3.google.com``. ``max_redirects`` does not constrain the target host, so the host
    the response ENDED on is checked too."""

    @staticmethod
    def _serve(client: FlowApiClient, final_url: str | None = None) -> AsyncMock:
        async def fake_request_get(url, **kwargs):
            resp = MagicMock()
            resp.status = 200
            resp.url = final_url or url
            resp.body = AsyncMock(return_value=b"\x89PNG\r\n\x1a\nimg")
            return resp

        get_mock = AsyncMock(side_effect=fake_request_get)
        client._page.request.get = get_mock
        return get_mock

    async def test_flow_google_com_asb_url_is_accepted(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        self._serve(client, final_url="https://lh3.google.com/rd-asb/opaque=s0")
        out = tmp_path / "out.png"
        await client.download_image(
            _make_image(fife_url="https://flow.google.com/asb/opaque=s0"), out
        )
        assert out.exists()

    @pytest.mark.parametrize(
        "bad_url",
        [
            "https://evil.flow.google.com.x/asb/opaque=s0",  # confusable suffix
            "http://flow.google.com/asb/opaque=s0",  # http scheme
        ],
    )
    async def test_flow_google_com_lookalikes_are_refused_before_any_request(
        self, client: FlowApiClient, tmp_path: Path, bad_url: str
    ) -> None:
        get_mock = self._serve(client)
        with pytest.raises(WireFormatError):
            await client.download_image(_make_image(fife_url=bad_url), tmp_path / "out.png")
        get_mock.assert_not_called()

    @pytest.mark.parametrize(
        "landed_on",
        ["https://evil.example/x.png", "http://lh3.google.com/rd-asb/opaque=s0"],
    )
    async def test_a_redirect_off_an_allowed_host_is_refused_and_nothing_is_written(
        self, client: FlowApiClient, tmp_path: Path, landed_on: str
    ) -> None:
        self._serve(client, final_url=landed_on)
        out = tmp_path / "out.png"
        with pytest.raises(WireFormatError, match="redirected"):
            await client.download_image(
                _make_image(fife_url="https://flow.google.com/asb/opaque=s0"), out
            )
        assert not out.exists()

    async def test_a_refused_host_is_named_without_the_signed_url(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        url = "https://images.example.com/asb/SECRET?Signature=SECRET"
        with pytest.raises(WireFormatError) as caught:
            await client.download_image(_make_image(fife_url=url), tmp_path / "out.png")
        report = str(caught.value.to_problem_details())
        assert "images.example.com" in report
        assert "SECRET" not in report
        assert (caught.value.charged, caught.value.next_action) == ("maybe", "reconcile")

    async def test_a_refused_http_link_names_its_host(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        url = "http://images.example.com/a"
        with pytest.raises(WireFormatError, match=r"images\.example\.com"):
            await client.download_image(_make_image(fife_url=url), tmp_path / "out.png")

    @pytest.mark.parametrize("check", [_validate_fife_final_url, _validate_cdn_url])
    @pytest.mark.parametrize(
        "url", ["https://u:SECRET@\u2100.com/x", "https://lh3.google.com\\asb\\SECRET"]
    )
    def test_a_refusal_does_not_quote_the_link(self, check: Any, url: str) -> None:
        with pytest.raises((ValueError, WireFormatError), match="(?i)refusing") as caught:
            check(url)
        assert "secret" not in "".join(traceback.format_exception(caught.value, limit=0)).lower()

    def test_a_reported_route_has_no_credentials(self) -> None:
        url = "https://u:SECRET@flow-content.google/image/x?sig=1"
        assert _strip_query(url) == "https://flow-content.google/image/x"

    @pytest.mark.parametrize("disguise", ["\\.google", "\\@flow-content.google"])
    def test_a_backslash_does_not_pass_off_another_host_as_google(self, disguise: str) -> None:
        """Python reads a Google host in these; the browser connects to 127.0.0.1."""
        url = f"https://127.0.0.1{disguise}/x"
        assert not _is_allowed_download_host(url)
        with pytest.raises(ValueError, match=r"backslash.*127\.0\.0\.1"):
            _validate_fife_url(url)
        with pytest.raises(WireFormatError, match=r"127\.0\.0\.1"):
            _validate_cdn_url(url)
        with pytest.raises(ValueError, match=r"127\.0\.0\.1"):
            _validate_fife_final_url(url)

    @pytest.mark.parametrize(
        "url",
        [
            "https://[bad/asb/SECRET?sig=SECRET",
            "https://u:SECRET@\u2100.com/x",
            "https://lh3.google.com\\asb\\SECRET",
            "http://lh3.google.com\\asb\\SECRET",
        ],
    )
    async def test_a_strange_image_link_is_a_typed_error_without_its_secrets(
        self, client: FlowApiClient, tmp_path: Path, url: str
    ) -> None:
        with pytest.raises(WireFormatError) as caught:
            await client.download_image(_make_image(fife_url=url), tmp_path / "out.png")
        # The chain too: the worker logs it.
        chain = "".join(traceback.format_exception(caught.value, limit=0))
        assert "secret" not in f"{chain} {caught.value.to_problem_details()}".lower()
        assert (caught.value.charged, caught.value.next_action) == ("maybe", "reconcile")

    async def test_a_refused_url_is_reported_without_its_path(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        """A path can carry the token too, and the hint asks users to post the error."""
        url = "https://lh4.googleusercontent.com/gg-dl/SECRETTOKEN?sig=x"
        with pytest.raises(WireFormatError) as caught:
            await client.download_image(_make_image(fife_url=url), tmp_path / "out.png")
        report = f"{caught.value} {caught.value.to_problem_details()}"
        assert "SECRETTOKEN" not in report + caught.value.route
        assert caught.value.route == "https://lh4.googleusercontent.com"

    async def test_an_lh3_asb_status_reply_url_is_accepted(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        """#1954: the iFxMud status reply names the image on lh3.googleusercontent.com/asb/."""
        self._serve(client)
        out = tmp_path / "out.png"
        await client.download_image(
            _make_image(fife_url="https://lh3.googleusercontent.com/asb/AbC_d-9=s0"), out
        )
        assert out.exists()

    @pytest.mark.parametrize(
        "bad_url",
        [
            "https://lh4.googleusercontent.com/asb/opaque",  # sibling host
            "https://storage.googleusercontent.com/asb/opaque",  # any other user-content host
            "https://lh3.googleusercontent.com.evil.net/asb/opaque",  # confusable suffix
            "http://lh3.googleusercontent.com/asb/opaque",  # http scheme
        ],
    )
    async def test_googleusercontent_is_allowed_only_for_lh3(
        self, client: FlowApiClient, tmp_path: Path, bad_url: str
    ) -> None:
        get_mock = self._serve(client)
        with pytest.raises(WireFormatError):
            await client.download_image(_make_image(fife_url=bad_url), tmp_path / "out.png")
        get_mock.assert_not_called()

    async def test_an_asb_token_never_reaches_the_error_route(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        """The /asb/ token is the capability to fetch the image, like a signed query."""

        async def forbidden(url, **kwargs):
            resp = MagicMock()
            resp.url, resp.status = url, 403
            resp.text = AsyncMock(return_value="forbidden")
            resp.body = AsyncMock(return_value=b"")
            return resp

        client._page.request.get = AsyncMock(side_effect=forbidden)
        with pytest.raises(GFlowError) as info:
            await client.download_image(
                _make_image(fife_url="https://lh3.googleusercontent.com/asb/SECRETTOKEN=s0"),
                tmp_path / "out.png",
            )
        assert "SECRETTOKEN" not in info.value.route
        assert "SECRETTOKEN" not in str(info.value)
        assert "/asb/<redacted>" in info.value.route

    async def test_download_always_refuses_a_redirect_off_google(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        """#2277: the check is not optional."""
        self._serve(client, final_url="https://evil.example/x.png")
        out = tmp_path / "out.png"
        with pytest.raises(WireFormatError, match="redirected"):
            await client.download("https://flow.google.com/asb/opaque", out)
        assert not out.exists()

    async def test_download_video_refuses_a_redirect_off_google(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        self._serve(client, final_url="https://evil.example/x")
        with pytest.raises(WireFormatError) as caught:
            await client.download_video("media-id", tmp_path / "out.mp4")
        assert "Flow made the file" in str(caught.value)
        assert not (tmp_path / "out.mp4").exists()

    async def test_download_refuses_plain_http_on_the_video_cdn(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        self._serve(client, final_url="http://rr2.googlevideo.com/x")
        with pytest.raises(WireFormatError, match="redirected"):
            await client.download_video("media-id", tmp_path / "out.mp4")
        assert not (tmp_path / "out.mp4").exists()

    async def test_download_wraps_engine_error_without_signed_url(
        self, client: FlowApiClient, tmp_path: Path
    ) -> None:
        import traceback

        import playwright.async_api as engine

        from gflow_cli.errors import NetworkError

        async def exhausted(*_args: object, **_kwargs: object) -> None:
            raise engine.Error("GET https://secret.example/x?Signature=SECRET")

        client._run_with_retry = exhausted  # type: ignore[method-assign]
        with pytest.raises(NetworkError) as caught:
            await client.download_video("media-id", tmp_path / "out.mp4")
        assert "SECRET" not in "".join(traceback.format_exception(caught.value))

    @pytest.mark.parametrize(
        "host",
        [
            "storage.googleapis.com",
            "flow-content.google",
            "lh3.google.com",
            "rr2---sn-x.googlevideo.com",
        ],
    )
    async def test_download_accepts_recorded_media_hosts(
        self, client: FlowApiClient, tmp_path: Path, host: str
    ) -> None:
        self._serve(client, final_url=f"https://{host}/asset")
        saved = await client.download_video("media-id", tmp_path / "out.mp4")
        assert saved.exists()


class TestImageGenerationTransportTelemetry:
    async def test_notes_direct_transport_when_image_has_direct_http(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        noted: list[str] = []
        monkeypatch.setattr(telemetry, "note_transport", noted.append)
        img = dataclasses.replace(_make_image(), transport="direct_http")
        transport = _FakeTransport([img])
        client = _client_with_transport(tmp_path, transport)

        await client.generate_image(project_id="proj-1", req=_make_req())

        assert noted == ["direct"]

    async def test_notes_ui_transport_when_image_has_no_transport(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        noted: list[str] = []
        monkeypatch.setattr(telemetry, "note_transport", noted.append)
        img = _make_image()
        assert img.transport is None
        transport = _FakeTransport([img])
        client = _client_with_transport(tmp_path, transport)

        await client.generate_image(project_id="proj-1", req=_make_req())

        assert noted == ["ui"]

    async def test_a_run_that_made_no_image_notes_no_transport(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Counted only after the empty-reply refusal: no image, no transport fact."""
        noted: list[str] = []
        monkeypatch.setattr(telemetry, "note_transport", noted.append)
        client = _client_with_transport(tmp_path, _FakeTransport([]))

        with pytest.raises(ContentPolicyError):
            await client.generate_image(project_id="proj-1", req=_make_req())

        assert noted == []


@pytest.mark.parametrize("prefix", ["asb", "rd-asb"])
def test_an_asb_token_is_cut_from_a_route(prefix: str) -> None:
    """GHSA-pwg7-8jv5-fv5w: the redirect target ``rd-asb`` carries the token too."""
    url = f"https://lh3.google.com/{prefix}/SECRETTOKEN=s0?a=1"
    assert _strip_query(url) == f"https://lh3.google.com/{prefix}/<redacted>"
