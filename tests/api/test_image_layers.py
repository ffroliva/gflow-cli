"""Unit tests for Nano Banana 3 image layer decomposition (b7qELb) and layered SVG (NY6MHc)."""

from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from playwright.async_api import Error as PlaywrightError

from gflow_cli.api import flow_wire
from gflow_cli.api._flow_media_edit import MediaEditSurface
from gflow_cli.api._flow_workspace import WorkspaceSurface
from gflow_cli.api.image import Aspect
from gflow_cli.api.image_layers import (
    MAX_SVG_IMAGE_INPUTS,
    SVG_EDITOR_APPLET_ID,
    SVG_EDITOR_APPLET_VERSION,
    LayeredSvgResult,
    SvgLayerAsset,
    embed_svg_layers,
    infer_aspect_for_image,
    rewrite_svg_hrefs,
    sanitize_layer_filename,
    validate_svg_image_count,
)
from gflow_cli.api.submit_policy import (
    DirectAttemptEnded,
    NotSent,
    RefusedNotBilled,
    VisibilitySetting,
)
from gflow_cli.api.transports.direct_http._image_layers import (
    LAYERS_RPCID,
    MEDIA_READ_RPCID,
    SVG_LAYERS_RPCID,
    parse_as29s_image_url,
    parse_b7qelb_reply,
    parse_ny6mhc_reply,
    run_direct_image_layers,
    run_direct_svg_layers,
    save_svg_layers,
)
from gflow_cli.api.transports.frame_builder import (
    build_b7qelb_body,
    build_ny6mhc_body,
    build_rpc_body,
)
from gflow_cli.api.transports.migrated_image_layers import (
    _arm_and_mint,
    decompose_image_layers_in_page,
    generate_svg_layers_in_page,
)
from gflow_cli.errors import (
    ConfigurationError,
    FlowHostMigratedError,
    InsufficientCreditsError,
    RecaptchaError,
    WafRejectionError,
    WireFormatError,
)


def _make_png(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw_scanline = b"\x00" + b"\xff\x00\x00\xff" * width
    idat = zlib.compress(raw_scanline * height)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def _wrb_envelope(rpcid: str, payload: Any) -> str:
    frame = json.dumps([["wrb.fr", rpcid, json.dumps(payload), None, None, None, "generic"]])
    return ")]}'\n\n" + f"{len(frame)}\n{frame}\n"


def _err_envelope(rpcid: str, code: int) -> str:
    frame = json.dumps([["wrb.fr", rpcid, None, None, None, [code], "generic"]])
    return ")]}'\n\n" + f"{len(frame)}\n{frame}\n"


def test_build_b7qelb_body_shape() -> None:
    body = build_b7qelb_body(
        media_id="src-uuid-1",
        project_id="proj-1",
        recaptcha_token="tok-123",
        at_token="at-xyz",
        batch_id="BATCH-1",
        prompt="Separate iris",
    )
    outer = json.loads(parse_qs(body)["f.req"][0])[0][0]
    assert outer[0] == "b7qELb"
    inner = json.loads(outer[1])
    assert inner[0] == "src-uuid-1"
    assert inner[1] == "Separate iris"
    assert inner[2] == [
        None,
        22,
        None,
        None,
        None,
        "proj-1",
        None,
        None,
        None,
        None,
        ["tok-123", 1],
    ]
    assert inner[3] is None
    assert inner[4] == "BATCH-1"


def test_build_ny6mhc_body_includes_svg_applet_and_media_roles() -> None:
    body = build_ny6mhc_body(
        prompt="Layered poster",
        aspect=Aspect.PORTRAIT_THREE_FOUR,
        project_id="proj-1",
        recaptcha_token="tok-abc",
        at_token="at-xyz",
        base_media_id="base-1",
        reference_media_ids=("ref-1", "ref-2"),
    )
    outer = json.loads(parse_qs(body)["f.req"][0])[0][0]
    assert outer[0] == "NY6MHc"
    inner = json.loads(outer[1])
    assert inner[0] == "Layered poster"
    assert inner[1] == 4  # Aspect.PORTRAIT_THREE_FOUR
    assert inner[5] == [
        None,
        22,
        None,
        None,
        None,
        "proj-1",
        None,
        None,
        None,
        None,
        ["tok-abc", 1],
    ]
    assert inner[6] == [None, None, [SVG_EDITOR_APPLET_ID, None, SVG_EDITOR_APPLET_VERSION]]
    assert inner[10] == [
        ["base-1", None, None, None, 2],
        ["ref-1", None, None, None, 1],
        ["ref-2", None, None, None, 1],
    ]


def test_svg_helpers_and_filename_sanitization(tmp_path: Path) -> None:
    assert sanitize_layer_filename("../evil/../../layer 1?.png", "fallback.png") == "layer_1_.png"
    assert sanitize_layer_filename("...", "fallback.png") == "fallback.png"

    svg = '<svg><image href="../evil/bg.png"/><image xlink:href="fg.png"/></svg>'
    rewritten = rewrite_svg_hrefs(svg, {"../evil/bg.png": "bg.png"})
    assert 'href="bg.png"' in rewritten
    assert 'xlink:href="fg.png"' in rewritten

    embedded = embed_svg_layers(
        rewritten,
        {"bg.png": ("image/jpeg", b"JPEG"), "fg.png": ("image/png", b"PNG")},
    )
    assert "data:image/jpeg;base64,SlBFRw==" in embedded
    assert "data:image/png;base64,UE5H" in embedded

    validate_svg_image_count("base", ["r"] * (MAX_SVG_IMAGE_INPUTS - 1))
    with pytest.raises(ConfigurationError):
        validate_svg_image_count("base", ["r"] * MAX_SVG_IMAGE_INPUTS)

    portrait = tmp_path / "p.png"
    portrait.write_bytes(_make_png(300, 400))
    assert infer_aspect_for_image(portrait) is Aspect.PORTRAIT_THREE_FOUR
    square = tmp_path / "s.png"
    square.write_bytes(_make_png(512, 512))
    assert infer_aspect_for_image(square) is Aspect.SQUARE

    rotated_jpg = tmp_path / "rotated.jpg"
    rotated_jpg.write_bytes(b"\xff\xd8\xff\xe1EXIF_PLACEHOLDER")
    from unittest.mock import patch

    with (
        patch("gflow_cli.api.image_layers.image_dimensions", return_value=(1600, 1200)),
        patch("gflow_cli.api.image_layers.jpeg_exif_orientation", return_value=6),
    ):
        assert infer_aspect_for_image(rotated_jpg) is Aspect.PORTRAIT_THREE_FOUR


def test_parse_b7qelb_and_as29s_replies() -> None:
    reply = _wrb_envelope(
        LAYERS_RPCID,
        [
            [
                ["layer-0", None, "wf-0", None, None, None, [None, None, [1080, 810]]],
                [
                    "layer-1",
                    None,
                    "wf-1",
                    None,
                    None,
                    None,
                    [[None] * 18 + ["image/png"], None, [1080, 810]],
                ],
            ],
            "wf-root",
            "col-root",
        ],
    )
    parsed = parse_b7qelb_reply(reply, source_media_id="src-0", project_id="proj-1")
    assert parsed.workflow_id == "wf-root"
    assert parsed.collection_id == "col-root"
    assert [layer.media_id for layer in parsed.layers] == ["layer-0", "layer-1"]
    assert parsed.layers[0].mime_type == "image/jpeg"
    assert parsed.layers[1].mime_type == "image/png"
    assert parsed.layers[1].dimensions == (1080, 810)

    as_reply = _wrb_envelope(
        MEDIA_READ_RPCID,
        [
            "layer-1",
            None,
            None,
            None,
            None,
            None,
            [[None] * 13 + ["https://flow-content.google/x"]],
        ],
    )
    assert parse_as29s_image_url(as_reply, "layer-1") == "https://flow-content.google/x"


def test_parse_ny6mhc_and_refusal_errors() -> None:
    svg_reply = _wrb_envelope(
        SVG_LAYERS_RPCID,
        [
            '<svg xmlns="http://www.w3.org/2000/svg"><image href="bg.png"/></svg>',
            [["bg.png", "image/png", "https://flow-content.google/bg", "mid-bg"]],
            "https://flow-content.google/preview",
            "mid-svg",
            None,
            None,
            None,
            "wf-svg",
            "col-svg",
        ],
    )
    parsed = parse_ny6mhc_reply(svg_reply, project_id="proj-1")
    assert parsed.media_id == "mid-svg"
    assert parsed.workflow_id == "wf-svg"
    assert parsed.collection_id == "col-svg"
    assert len(parsed.layers) == 1
    assert parsed.layers[0].filename == "bg.png"

    with pytest.raises(ConfigurationError, match="gRPC code 7") as exc_info:
        parse_b7qelb_reply(_err_envelope(LAYERS_RPCID, 7), source_media_id="s", project_id="p")
    assert "paid Google AI plan" in (exc_info.value.remediation_hint or "")

    with pytest.raises(WireFormatError, match="non-Google"):
        parse_as29s_image_url(
            _wrb_envelope(
                MEDIA_READ_RPCID,
                [
                    "layer-1",
                    None,
                    None,
                    None,
                    None,
                    None,
                    [[None] * 13 + ["https://evil.example/payload"]],
                ],
            ),
            "layer-1",
        )


def test_parse_b7qelb_unusual_activity_and_insufficient_credits() -> None:
    waf = json.dumps(
        [
            [
                "wrb.fr",
                LAYERS_RPCID,
                None,
                None,
                None,
                [7, None, [[None, ["PUBLIC_ERROR_UNUSUAL_ACTIVITY"]]]],
                "generic",
            ]
        ]
    )
    with pytest.raises(WafRejectionError) as waf_exc:
        parse_b7qelb_reply(")]}'\n\n" + waf, source_media_id="s", project_id="p")
    assert waf_exc.value.charged == "no"

    credits_err = json.dumps(
        [
            [
                "wrb.fr",
                SVG_LAYERS_RPCID,
                None,
                None,
                None,
                [8, None, [[None, ["PUBLIC_ERROR_INSUFFICIENT_CREDITS"]]]],
                "generic",
            ]
        ]
    )
    with pytest.raises(InsufficientCreditsError):
        parse_ny6mhc_reply(")]}'\n\n" + credits_err, project_id="p")


@pytest.mark.asyncio
async def test_run_direct_image_layers_and_svg_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = flow_wire.Tokens(at="at-token", fsid="123", bl="bl-token")
    monkeypatch.setattr(
        "gflow_cli.api.transports.direct_http._image_layers._project_shell",
        lambda *_a, **_kw: _async_return(shell),
    )
    monkeypatch.setattr(
        "gflow_cli.api.transports.direct_http._image_layers._session_headers",
        lambda *_a, **_kw: _async_return({"cookie": "SID=1"}),
    )

    png_bytes = _make_png(4, 4)

    class _DummyTokens:
        async def mint(self, *_a: Any, **_kw: Any) -> str:
            return "recaptcha-tok"

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "flow-content.google":
            return httpx.Response(200, content=png_bytes)
        rpcids = request.url.params.get("rpcids", "")
        if rpcids == LAYERS_RPCID:
            return httpx.Response(
                200,
                text=_wrb_envelope(
                    LAYERS_RPCID,
                    [
                        [
                            [
                                "l0",
                                None,
                                "w0",
                                None,
                                None,
                                None,
                                [[None] * 18 + ["image/png"], None, [4, 4]],
                            ]
                        ],
                        "wf-root",
                        "col-root",
                    ],
                ),
            )
        if rpcids == MEDIA_READ_RPCID:
            return httpx.Response(
                200,
                text=_wrb_envelope(
                    MEDIA_READ_RPCID,
                    [
                        "l0",
                        None,
                        None,
                        None,
                        None,
                        None,
                        [[None] * 13 + ["https://flow-content.google/l0"]],
                    ],
                ),
            )
        if rpcids == SVG_LAYERS_RPCID:
            return httpx.Response(
                200,
                text=_wrb_envelope(
                    SVG_LAYERS_RPCID,
                    [
                        '<svg><image href="../sneaky/bg.png"/></svg>',
                        [
                            [
                                "../sneaky/bg.png",
                                "image/png",
                                "https://flow-content.google/svg0",
                                "m0",
                            ]
                        ],
                        None,
                        "mid-svg",
                        None,
                        None,
                        None,
                        "wf-svg",
                        "col-svg",
                    ],
                ),
            )
        raise AssertionError(f"Unexpected request: {request.url}")

    transport = httpx.MockTransport(_handler)
    layers_dir = tmp_path / "layers"
    res = await run_direct_image_layers(
        tokens=_DummyTokens(),  # type: ignore[arg-type]
        page=object(),  # type: ignore[arg-type]
        profile_dir=tmp_path,
        project_id="proj-1",
        source_media_id="src-1",
        prompt=None,
        out_dir=layers_dir,
        http_transport=transport,
    )
    assert len(res.layers) == 1
    assert res.layers[0].path is not None and res.layers[0].path.exists()

    svg_dir = tmp_path / "svg"
    svg_res = await run_direct_svg_layers(
        tokens=_DummyTokens(),  # type: ignore[arg-type]
        page=object(),  # type: ignore[arg-type]
        profile_dir=tmp_path,
        project_id="proj-1",
        prompt="Test SVG",
        aspect=Aspect.SQUARE,
        base_media_id="src-1",
        reference_media_ids=(),
        out_dir=svg_dir,
        embed=True,
        http_transport=transport,
    )
    assert svg_res.svg_path is not None and svg_res.svg_path.exists()
    assert svg_res.embedded is True
    assert "data:image/png;base64," in svg_res.svg_path.read_text(encoding="utf-8")
    assert build_rpc_body(MEDIA_READ_RPCID, ["l0"], "at")

    short_dims = _wrb_envelope(
        LAYERS_RPCID,
        [[["l-short", None, "wf-short", None, None, None, [None, None, [1080]]]]],
    )
    short_parsed = parse_b7qelb_reply(short_dims, source_media_id="s", project_id="p")
    assert short_parsed.layers[0].dimensions is None


@pytest.mark.asyncio
async def test_run_direct_preserves_waf_and_maps_entitlement_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = flow_wire.Tokens(at="at-token", fsid="123", bl="bl-token")
    monkeypatch.setattr(
        "gflow_cli.api.transports.direct_http._image_layers._project_shell",
        lambda *_a, **_kw: _async_return(shell),
    )
    monkeypatch.setattr(
        "gflow_cli.api.transports.direct_http._image_layers._session_headers",
        lambda *_a, **_kw: _async_return({"cookie": "SID=1"}),
    )

    class _DummyTokens:
        async def mint(self, *_a: Any, **_kw: Any) -> str:
            return "recaptcha-tok"

    def _error_transport(rpcid: str, status_cell: list[Any]) -> httpx.MockTransport:
        body = ")]}'\n\n" + json.dumps(
            [["wrb.fr", rpcid, None, None, None, status_cell, "generic"]]
        )
        return httpx.MockTransport(lambda _req: httpx.Response(200, text=body))

    with pytest.raises(DirectAttemptEnded) as waf_ended:
        await run_direct_image_layers(
            tokens=_DummyTokens(),  # type: ignore[arg-type]
            page=object(),  # type: ignore[arg-type]
            profile_dir=tmp_path,
            project_id="proj-1",
            source_media_id="src-1",
            prompt=None,
            out_dir=tmp_path / "l1",
            http_transport=_error_transport(
                LAYERS_RPCID, [7, None, [[None, ["PUBLIC_ERROR_UNUSUAL_ACTIVITY"]]]]
            ),
        )
    assert isinstance(waf_ended.value.outcome, RefusedNotBilled)

    with pytest.raises(ConfigurationError) as cfg_exc:
        await run_direct_svg_layers(
            tokens=_DummyTokens(),  # type: ignore[arg-type]
            page=object(),  # type: ignore[arg-type]
            profile_dir=tmp_path,
            project_id="proj-1",
            prompt="Test",
            aspect=Aspect.SQUARE,
            base_media_id=None,
            reference_media_ids=(),
            out_dir=tmp_path / "s1",
            http_transport=_error_transport(
                SVG_LAYERS_RPCID, [7, None, [[None, ["FLOW_SDK_REQUIRED"]]]]
            ),
        )
    assert "paid Google AI plan" in (cfg_exc.value.remediation_hint or "")

    with pytest.raises(InsufficientCreditsError):
        await run_direct_svg_layers(
            tokens=_DummyTokens(),  # type: ignore[arg-type]
            page=object(),  # type: ignore[arg-type]
            profile_dir=tmp_path,
            project_id="proj-1",
            prompt="Test",
            aspect=Aspect.SQUARE,
            base_media_id=None,
            reference_media_ids=(),
            out_dir=tmp_path / "s2",
            http_transport=_error_transport(
                SVG_LAYERS_RPCID, [8, None, [[None, ["PUBLIC_ERROR_INSUFFICIENT_CREDITS"]]]]
            ),
        )


@pytest.mark.asyncio
async def test_migrated_arm_and_mint_classifies_host_vs_recaptcha(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "gflow_cli.api.transports.migrated_image_layers._arm_page",
        lambda *_a, **_kw: _async_return(None),
    )

    async def _raise_labs(*_a: Any, **_kw: Any) -> str:
        raise DirectAttemptEnded(NotSent("served_labs"))

    monkeypatch.setattr("gflow_cli.api.transports.migrated_image_layers._mint", _raise_labs)
    with pytest.raises(FlowHostMigratedError):
        await _arm_and_mint(object(), "proj-1")  # type: ignore[arg-type]

    async def _raise_mint_nonretryable(*_a: Any, **_kw: Any) -> str:
        orig = RecaptchaError(detail="empty token", retryable=False)
        raise DirectAttemptEnded(NotSent("mint_failure:RecaptchaError")) from orig

    monkeypatch.setattr(
        "gflow_cli.api.transports.migrated_image_layers._mint", _raise_mint_nonretryable
    )
    with pytest.raises(RecaptchaError) as rc_exc:
        await _arm_and_mint(object(), "proj-1")  # type: ignore[arg-type]
    assert rc_exc.value.charged == "no"
    assert rc_exc.value.retryable is False

    async def _raise_mint_retryable(*_a: Any, **_kw: Any) -> str:
        orig = RecaptchaError(detail="navigation race", retryable=True)
        raise DirectAttemptEnded(NotSent("mint_failure:RecaptchaError")) from orig

    monkeypatch.setattr(
        "gflow_cli.api.transports.migrated_image_layers._mint", _raise_mint_retryable
    )
    with pytest.raises(RecaptchaError) as rc_exc2:
        await _arm_and_mint(object(), "proj-1")  # type: ignore[arg-type]
    assert rc_exc2.value.charged == "no"
    assert rc_exc2.value.retryable is True


@pytest.mark.asyncio
async def test_upload_through_retry_respects_headless_auto(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_settings: list[VisibilitySetting] = []

    async def _fake_workspace_retry(_host: Any, **kwargs: Any) -> None:
        seen_settings.append(kwargs["setting"])
        return None

    monkeypatch.setattr("gflow_cli.api._flow_workspace.run_with_retry", _fake_workspace_retry)

    class _DummyUploadHost(WorkspaceSurface):
        def __init__(self, vis: str) -> None:
            self.settings = type("_S", (), {"browser_visibility": vis})()
            self.transport = type("_T", (), {"upload_reference_ui": lambda *_a, **_kw: None})()

    p = tmp_path / "x.png"
    await _DummyUploadHost("auto")._upload_through_retry(  # pyright: ignore[reportPrivateUsage]
        "proj-1", p, headless_auto=True
    )
    await _DummyUploadHost("headed")._upload_through_retry(  # pyright: ignore[reportPrivateUsage]
        "proj-1", p, headless_auto=True
    )
    await _DummyUploadHost("auto")._upload_through_retry(  # pyright: ignore[reportPrivateUsage]
        "proj-1", p, headless_auto=False
    )
    assert seen_settings == [
        VisibilitySetting.HEADLESS,
        VisibilitySetting.HEADED,
        VisibilitySetting.AUTO,
    ]


@pytest.mark.asyncio
async def test_run_layer_op_maps_auto_to_headless_and_keeps_headed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_settings: list[VisibilitySetting] = []

    async def _fake_run_with_retry(_host: Any, **kwargs: Any) -> str:
        seen_settings.append(kwargs["setting"])
        return "ok"

    monkeypatch.setattr("gflow_cli.api._flow_media_edit.run_with_retry", _fake_run_with_retry)

    class _DummyHost(MediaEditSurface):
        def __init__(self, vis: str) -> None:
            self.settings = type("_S", (), {"browser_visibility": vis})()
            self.transport = type("_T", (), {"decompose_image_layers_direct": lambda *_a: None})()

    await _DummyHost("auto")._run_layer_op(  # pyright: ignore[reportPrivateUsage]
        direct_attr="decompose_image_layers_direct",
        feature="test",
        direct_fn=lambda _b: _async_return("ok"),
        page_fn=lambda _p: _async_return("ok"),
    )
    await _DummyHost("headed")._run_layer_op(  # pyright: ignore[reportPrivateUsage]
        direct_attr="decompose_image_layers_direct",
        feature="test",
        direct_fn=lambda _b: _async_return("ok"),
        page_fn=lambda _p: _async_return("ok"),
    )
    assert seen_settings == [VisibilitySetting.HEADLESS, VisibilitySetting.HEADED]


@pytest.mark.asyncio
async def test_save_svg_layers_deduplicates_colliding_names_and_sanitizes_stem(
    tmp_path: Path,
) -> None:
    parsed = LayeredSvgResult(
        project_id="proj-1",
        media_id="../../bad/stem!",
        workflow_id="wf-1",
        collection_id=None,
        svg_code='<svg><image href="层.png"/><image href="图.png"/></svg>',
        svg_path=None,
        embedded=False,
        preview_url=None,
        layers=(
            SvgLayerAsset(
                filename="层.png",
                mime_type="image/png",
                image_url="https://flow-content.google/a.png",
                media_id="m1",
            ),
            SvgLayerAsset(
                filename="图.png",
                mime_type="image/png",
                image_url="https://flow-content.google/b.png",
                media_id="m2",
            ),
        ),
    )
    png_a = _make_png(2, 2)
    png_b = _make_png(3, 3)
    res = await save_svg_layers(
        parsed,
        [(parsed.layers[0], png_a), (parsed.layers[1], png_b)],
        tmp_path / "svg_collide",
        embed=False,
    )
    assert res.svg_path is not None and res.svg_path.parent == (tmp_path / "svg_collide")
    assert res.svg_path.name == "stem_layered.svg"
    names = [layer.filename for layer in res.layers]
    assert len(set(names)) == 2
    assert all(layer.path is not None and layer.path.is_file() for layer in res.layers)
    assert res.layers[0].path is not None and res.layers[0].path.read_bytes() == png_a
    assert res.layers[1].path is not None and res.layers[1].path.read_bytes() == png_b
    svg_text = res.svg_path.read_text(encoding="utf-8")
    for name in names:
        assert f'href="{name}"' in svg_text


@pytest.mark.asyncio
async def test_migrated_in_page_layers_and_svg_roundtrip_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    png_bytes = _make_png(4, 4)

    class _FakeResp:
        def __init__(self, status: int, url: str, body: bytes) -> None:
            self.status = status
            self.url = url
            self._body = body

        async def body(self) -> bytes:
            return self._body

    class _FakeRequest:
        def __init__(self, status: int = 200) -> None:
            self.status = status

        async def get(self, url: str, **_kw: Any) -> _FakeResp:
            return _FakeResp(self.status, url, png_bytes)

    class _FakePage:
        def __init__(self, *, dl_status: int = 200) -> None:
            self.request = _FakeRequest(status=dl_status)

        async def evaluate(self, script: str, arg: Any = None) -> Any:
            if not arg:
                return {"at": "at-page", "bl": "bl-page", "fsid": "999"}
            url = str(arg[0])
            if f"rpcids={LAYERS_RPCID}" in url:
                return {
                    "status": 200,
                    "text": _wrb_envelope(
                        LAYERS_RPCID,
                        [
                            [
                                [
                                    "l0",
                                    None,
                                    "w0",
                                    None,
                                    None,
                                    None,
                                    [[None] * 18 + ["image/png"], None, [4, 4]],
                                ]
                            ],
                            "wf-root",
                            "col-root",
                        ],
                    ),
                }
            if f"rpcids={MEDIA_READ_RPCID}" in url:
                return {
                    "status": 200,
                    "text": _wrb_envelope(
                        MEDIA_READ_RPCID,
                        [
                            "l0",
                            None,
                            None,
                            None,
                            None,
                            None,
                            [[None] * 13 + ["https://flow-content.google/l0"]],
                        ],
                    ),
                }
            if f"rpcids={SVG_LAYERS_RPCID}" in url:
                return {
                    "status": 200,
                    "text": _wrb_envelope(
                        SVG_LAYERS_RPCID,
                        [
                            '<svg><image href="bg.png"/></svg>',
                            [["bg.png", "image/png", "https://flow-content.google/bg", "m0"]],
                            None,
                            "mid-page-svg",
                            None,
                            None,
                            None,
                            "wf-page-svg",
                            "col-page-svg",
                        ],
                    ),
                }
            return {"status": 500, "text": ""}

    monkeypatch.setattr(
        "gflow_cli.api.transports.migrated_image_layers._arm_page",
        lambda *_a, **_kw: _async_return(None),
    )
    monkeypatch.setattr(
        "gflow_cli.api.transports.migrated_image_layers._mint",
        lambda *_a, **_kw: _async_return("page-tok"),
    )

    page = _FakePage()
    res_layers = await decompose_image_layers_in_page(
        page,  # type: ignore[arg-type]
        project_id="proj-1",
        source_media_id="src-1",
        prompt="Split objects",
        out_dir=tmp_path / "page_layers",
    )
    assert len(res_layers.layers) == 1
    assert res_layers.layers[0].path is not None and res_layers.layers[0].path.exists()

    res_svg = await generate_svg_layers_in_page(
        page,  # type: ignore[arg-type]
        project_id="proj-1",
        prompt="Poster",
        aspect=Aspect.PORTRAIT,
        base_media_id=None,
        reference_media_ids=(),
        out_dir=tmp_path / "page_svg",
        embed=True,
    )
    assert res_svg.svg_path is not None and res_svg.svg_path.exists()
    assert "data:image/png;base64," in res_svg.svg_path.read_text(encoding="utf-8")

    bad_page = _FakePage(dl_status=404)
    with pytest.raises(WireFormatError, match="HTTP 404"):
        await generate_svg_layers_in_page(
            bad_page,  # type: ignore[arg-type]
            project_id="proj-1",
            prompt="Poster",
            aspect=Aspect.SQUARE,
            base_media_id=None,
            reference_media_ids=(),
            out_dir=tmp_path / "page_svg_err",
        )


class _PostSendFailurePage:
    """A page whose billed call or follow-up read fails after Flow received the request."""

    def __init__(  # noqa: PLR0913
        self,
        *,
        rpc_status: int = 200,
        as29s_url: bool = True,
        dl: int = 200,
        landed_on: str = "https://flow-content.google/l0",
        rpc_error_code: int | None = None,
        crash: bool = False,
    ) -> None:
        self.rpc_status = rpc_status
        self.as29s_url = as29s_url
        self.rpc_error_code = rpc_error_code
        self.crash = crash
        outer = self

        class _Resp:
            status = dl
            url = landed_on

            async def body(self) -> bytes:
                return b""

        class _Request:
            async def get(self, url: str, **_kw: Any) -> _Resp:
                return _Resp()

        self.request = _Request()
        self._outer = outer

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        if not arg:
            return {"at": "at-page", "bl": "", "fsid": ""}
        url = str(arg[0])
        if f"rpcids={LAYERS_RPCID}" in url:
            if self.crash:
                raise PlaywrightError("Target page, context or browser has been closed")
            if self.rpc_status != 200:
                return {"status": self.rpc_status, "text": ""}
            if self.rpc_error_code is not None:
                return {"status": 200, "text": _err_envelope(LAYERS_RPCID, self.rpc_error_code)}
            layer = [
                "l0",
                None,
                "w0",
                None,
                None,
                None,
                [[None] * 18 + ["image/png"], None, [4, 4]],
            ]
            return {
                "status": 200,
                "text": _wrb_envelope(LAYERS_RPCID, [[layer], "wf-root", "col-root"]),
            }
        cdn = [[None] * 13 + ["https://flow-content.google/l0"]] if self.as29s_url else []
        return {
            "status": 200,
            "text": _wrb_envelope(MEDIA_READ_RPCID, ["l0", None, None, None, None, None, cdn]),
        }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "page_kwargs",
    [
        {"rpc_status": 502},
        {"as29s_url": False},
        {"dl": 403},
        {"landed_on": "https://evil.example/l0"},
        {"rpc_error_code": 13},
        {"crash": True},
    ],
    ids=[
        "billed-call-non-200",
        "as29s-no-url",
        "download-403",
        "download-redirected-off-google",
        "unknown-grpc-error-frame",
        "browser-closed-during-billed-call",
    ],
)
async def test_in_page_failure_after_the_billed_send_is_not_reported_as_uncharged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, page_kwargs: dict[str, Any]
) -> None:
    monkeypatch.setattr(
        "gflow_cli.api.transports.migrated_image_layers._arm_page",
        lambda *_a, **_kw: _async_return(None),
    )
    monkeypatch.setattr(
        "gflow_cli.api.transports.migrated_image_layers._mint",
        lambda *_a, **_kw: _async_return("page-tok"),
    )
    with pytest.raises(WireFormatError) as caught:
        await decompose_image_layers_in_page(
            _PostSendFailurePage(**page_kwargs),  # type: ignore[arg-type]
            project_id="proj-1",
            source_media_id="src-1",
            prompt=None,
            out_dir=tmp_path / "out",
        )
    assert caught.value.charged == "maybe"
    assert caught.value.resolved_next_action() == "reconcile"


async def _async_return(value: Any) -> Any:
    return value


@pytest.mark.asyncio
async def test_save_svg_layers_keeps_names_that_differ_only_in_case_apart(tmp_path: Path) -> None:
    # Windows and macOS treat A.png and a.png as one file; the second would overwrite the first.
    assets = tuple(
        SvgLayerAsset(
            filename=name,
            mime_type="image/png",
            image_url=f"https://flow-content.google/{i}.png",
            media_id=f"m{i}",
        )
        for i, name in enumerate(("A.png", "a.png"))
    )
    parsed = LayeredSvgResult(
        project_id="proj-1",
        media_id="mid",
        workflow_id=None,
        collection_id=None,
        svg_code='<svg><image href="A.png"/><image href="a.png"/></svg>',
        svg_path=None,
        embedded=False,
        preview_url=None,
        layers=assets,
    )
    res = await save_svg_layers(
        parsed, [(assets[0], b"one"), (assets[1], b"two")], tmp_path / "o", embed=False
    )
    names = [layer.filename.casefold() for layer in res.layers]
    assert len(set(names)) == 2
    assert [layer.path.read_bytes() for layer in res.layers if layer.path] == [b"one", b"two"]


class _LayerSurfaceHost(MediaEditSurface):
    """MediaEditSurface with the session, upload and page plumbing stubbed out."""

    def __init__(
        self, *, route: str = "migrated", upload_name: str | None = "up-1", direct: bool = False
    ) -> None:
        self.route = route
        self.upload_name = upload_name
        self.uploads: list[tuple[str, Path, bool]] = []
        self.checked_in: list[object] = []
        self.direct_calls: list[dict[str, Any]] = []
        self.settings = type("_S", (), {"browser_visibility": "auto"})()
        outer = self

        class _Transport:
            pass

        if direct:

            async def _direct(_self: Any, **kwargs: Any) -> str:
                outer.direct_calls.append(kwargs)
                return "direct-result"

            _Transport.decompose_image_layers_direct = _direct  # type: ignore[attr-defined]
            _Transport.generate_svg_layers_direct = _direct  # type: ignore[attr-defined]
        self.transport = _Transport()

    def served_route(self, *, prefer_migrated: bool) -> str:
        return self.route

    async def _upload_reference_in_place(
        self, project_id: str, path: Path, *, headless_auto: bool = False
    ) -> Any:
        self.uploads.append((project_id, path, headless_auto))
        if self.upload_name is None:
            return None
        return type("_Ref", (), {"name": f"{self.upload_name}-{path.stem}"})()

    async def _checkout_page(self) -> Any:
        return "page"

    def _checkin_page(self, page: Any) -> None:
        self.checked_in.append(page)

    async def _raise_with_incident(self, e: Exception, *, phase: str) -> Any:
        raise e


@pytest.fixture
def _in_page_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    async def _record(page: Any, **kwargs: Any) -> str:
        calls.append({"page": page, **kwargs})
        return "page-result"

    for name in ("decompose_image_layers_in_page", "generate_svg_layers_in_page"):
        monkeypatch.setattr(f"gflow_cli.api.transports.migrated_image_layers.{name}", _record)
    return calls


@pytest.mark.asyncio
async def test_decompose_uploads_a_local_source_headless_and_runs_in_page(
    tmp_path: Path, _in_page_calls: list[dict[str, Any]]
) -> None:
    host = _LayerSurfaceHost()
    src = tmp_path / "subject.png"
    src.write_bytes(_make_png(4, 4))

    result = await host.decompose_image_layers(
        src, project_id="proj-1", prompt="split", out_dir=tmp_path / "o"
    )

    assert result == "page-result"
    assert host.uploads == [("proj-1", src, True)]
    assert _in_page_calls[0]["source_media_id"] == "up-1-subject"
    assert _in_page_calls[0]["prompt"] == "split"
    assert host.checked_in == ["page"]


@pytest.mark.asyncio
async def test_svg_infers_aspect_from_a_portrait_base_and_resolves_every_input(
    tmp_path: Path, _in_page_calls: list[dict[str, Any]]
) -> None:
    host = _LayerSurfaceHost()
    base = tmp_path / "base.png"
    base.write_bytes(_make_png(9, 16))

    await host.generate_svg_layers(
        "poster",
        project_id="proj-1",
        base_image=base,
        references=("11111111-2222-3333-4444-555555555555",),
        out_dir=tmp_path / "o",
        embed=True,
    )

    call = _in_page_calls[0]
    assert call["aspect"] is Aspect.PORTRAIT
    assert call["base_media_id"] == "up-1-base"
    assert call["reference_media_ids"] == ("11111111-2222-3333-4444-555555555555",)
    assert call["embed"] is True


@pytest.mark.asyncio
async def test_svg_without_a_base_defaults_to_landscape(
    tmp_path: Path, _in_page_calls: list[dict[str, Any]]
) -> None:
    await _LayerSurfaceHost().generate_svg_layers("poster", project_id="p", out_dir=tmp_path)
    assert _in_page_calls[0]["aspect"] is Aspect.LANDSCAPE
    assert _in_page_calls[0]["base_media_id"] is None


@pytest.mark.asyncio
async def test_layer_ops_go_direct_when_the_transport_offers_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _in_page_calls: list[dict[str, Any]]
) -> None:
    async def _direct_only(_host: Any, **kwargs: Any) -> Any:
        return await kwargs["direct"](None)

    monkeypatch.setattr("gflow_cli.api._flow_media_edit.run_with_retry", _direct_only)
    host = _LayerSurfaceHost(direct=True)

    assert await host.decompose_image_layers("m-1", project_id="p", out_dir=tmp_path) == (
        "direct-result"
    )
    assert await host.generate_svg_layers("poster", project_id="p", out_dir=tmp_path) == (
        "direct-result"
    )
    assert host.direct_calls[0]["source_media_id"] == "m-1"
    assert host.direct_calls[1]["prompt"] == "poster"
    assert _in_page_calls == []


@pytest.mark.asyncio
async def test_layer_ops_refuse_when_flow_host_is_switched_to_labs(tmp_path: Path) -> None:
    host = _LayerSurfaceHost(route="labs")
    with pytest.raises(FlowHostMigratedError, match="GFLOW_CLI_FLOW_HOST"):
        await host.decompose_image_layers("m-1", project_id="p", out_dir=tmp_path)
    with pytest.raises(FlowHostMigratedError) as caught:
        await host.generate_svg_layers("poster", project_id="p", out_dir=tmp_path)
    assert caught.value.charged == "no"


@pytest.mark.asyncio
async def test_layer_upload_unavailable_is_refused_before_anything_is_sent(tmp_path: Path) -> None:
    src = tmp_path / "subject.png"
    src.write_bytes(_make_png(4, 4))
    with pytest.raises(FlowHostMigratedError, match="upload an image in place") as caught:
        await _LayerSurfaceHost(upload_name=None).decompose_image_layers(
            src, project_id="p", out_dir=tmp_path
        )
    assert caught.value.charged == "no"


def test_labs_only_refusal_names_only_a_labs_reason() -> None:
    check = MediaEditSurface._labs_only_refusal("layers")  # pyright: ignore[reportPrivateUsage]
    assert check("mint_failure") is None
    refusal = check("served_labs")
    assert isinstance(refusal, FlowHostMigratedError)
    assert refusal.charged == "no"


@pytest.mark.asyncio
async def test_an_unwritable_out_dir_fails_before_the_billed_call(
    tmp_path: Path, _in_page_calls: list[dict[str, Any]]
) -> None:
    blocked = tmp_path / "taken"
    blocked.write_text("a file where the output folder should go")
    host = _LayerSurfaceHost()
    with pytest.raises(OSError):
        await host.decompose_image_layers("m-1", project_id="p", out_dir=blocked / "layers")
    with pytest.raises(OSError):
        await host.generate_svg_layers("poster", project_id="p", out_dir=blocked / "svg")
    assert _in_page_calls == []


@pytest.mark.asyncio
async def test_generate_svg_layers_refuses_unmeasured_aspect_pre_submit(
    tmp_path: Path, _in_page_calls: list[dict[str, Any]]
) -> None:
    host = _LayerSurfaceHost()
    with pytest.raises(ConfigurationError, match="4:5") as caught:
        await host.generate_svg_layers(
            "poster", project_id="p", aspect=Aspect.PORTRAIT_FOUR_FIVE, out_dir=tmp_path
        )
    assert caught.value.charged == "no"
    assert caught.value.retryable is False
    assert _in_page_calls == []
