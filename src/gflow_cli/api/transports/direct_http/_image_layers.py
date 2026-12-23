# pyright: reportPrivateUsage=false
"""Direct HTTP image layer decomposition (``b7qELb``) and layered SVG generation (``NY6MHc``)."""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import structlog

from gflow_cli.api.image_layers import (
    DecomposedLayer,
    DecomposeLayersResult,
    LayeredSvgResult,
    SvgLayerAsset,
    embed_svg_layers,
    rewrite_svg_hrefs,
    sanitize_layer_filename,
)
from gflow_cli.api.submit_policy import DirectAttemptEnded, Indeterminate
from gflow_cli.api.transports._mc_refusal import _submit_refusal
from gflow_cli.api.transports.batchexecute import (
    _as_list,
    _at,
    _url,
    discovery_head,
    parse_frames,
    rpc_errors,
)
from gflow_cli.api.transports.direct_http._gateway import SubmitAttempt, _client, _post_request
from gflow_cli.api.transports.direct_http._session import _project_shell, _session_headers
from gflow_cli.api.transports.frame_builder import (
    build_b7qelb_body,
    build_ny6mhc_body,
    build_rpc_body,
)
from gflow_cli.errors import (
    ConfigurationError,
    GFlowError,
    InsufficientCreditsError,
    WireFormatError,
)
from gflow_cli.paths import extension_from_magic

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import httpx
    from playwright.async_api import Page

    from gflow_cli.api.image import Aspect
    from gflow_cli.api.submit_policy import RecaptchaTokenSource

log = structlog.get_logger(__name__)

LAYERS_RPCID = "b7qELb"
SVG_LAYERS_RPCID = "NY6MHc"
MEDIA_READ_RPCID = "as29s"

_LAYERS_SPEC = (
    LAYERS_RPCID,
    "IMAGE_GENERATION",
    "image layer decomposition",
    (
        "Flow may have started layer decomposition before the error; "
        "check the project before re-running."
    ),
)
_SVG_SPEC = (
    SVG_LAYERS_RPCID,
    "IMAGE_GENERATION",
    "layered SVG generation",
    (
        "Flow may have generated the layered SVG before the error; "
        "check the project before re-running."
    ),
)
_CDN_HOST = "flow-content.google"
_JPEG_MIME = "image/jpeg"
_ALLOWED_HOSTS = (_CDN_HOST, ".google", "flow.google.com")
_ENTITLEMENT_CODES = frozenset({7, 11})
_PAID_PLAN_HINT = (
    "Flow's Nano Banana 3 layer/SVG tools require a paid Google AI plan (Pro/Ultra) "
    "on flow.google.com."
)


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _validate_cdn_url(url: str) -> str:
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    host = parts.hostname or ""
    # A backslash is "/" to the browser: it would connect to another host than the one read here.
    if (
        parts.scheme != "https"
        or "\\" in url
        or not (
            host == _ALLOWED_HOSTS[0]
            or host.endswith(_ALLOWED_HOSTS[1])
            or host == _ALLOWED_HOSTS[2]
        )
    ):
        raise WireFormatError(
            detail=f"Refusing non-Google layer download URL host: {host!r}",
            route=_CDN_HOST,
        )  # charged stays "maybe": every URL checked here came back from the billed call
    return url


def _check_rpc_refusal(text: str, rpcid: str, action_label: str) -> None:
    refusal = _submit_refusal(text, (rpcid,))
    if refusal is not None:
        raise refusal
    for err in rpc_errors(text):
        if err.rpcid != rpcid:
            continue
        if "PUBLIC_ERROR_INSUFFICIENT_CREDITS" in err.reasons:
            raise InsufficientCreditsError(
                detail=f"{action_label} rejected for insufficient credits or quota.",
                remediation_hint=_PAID_PLAN_HINT,
            )
        if "FLOW_SDK_REQUIRED" in err.reasons or err.code in _ENTITLEMENT_CODES:
            raise ConfigurationError(
                detail=f"{action_label} rejected by Flow (gRPC code {err.code}): {err.reasons}",
                remediation_hint=_PAID_PLAN_HINT,
            )
        raise WireFormatError(
            detail=f"{action_label} failed (gRPC code {err.code}): {err.reasons}",
            route=f"batchexecute:{rpcid}",
            remediation_hint="Flow may have run the request; check the project before re-running.",
        )


def parse_b7qelb_reply(
    text: str, *, source_media_id: str, project_id: str
) -> DecomposeLayersResult:
    """Parse ``b7qELb`` layer items into a :class:`DecomposeLayersResult`."""
    _check_rpc_refusal(text, LAYERS_RPCID, "Image layer decomposition")
    payload = next((p for rid, p in parse_frames(text) if rid == LAYERS_RPCID), None)
    payload_list = _as_list(payload)
    rows = _as_list(_at(payload_list, 0)) if payload_list is not None else None
    if not rows:
        raise WireFormatError(
            detail="batchexecute b7qELb returned no decomposed layers",
            route=f"batchexecute:{LAYERS_RPCID}",
            discovery={"rpcid": LAYERS_RPCID, "payload_head": discovery_head(payload)},
        )
    layers: list[DecomposedLayer] = []
    for idx, raw in enumerate(rows):
        row = _as_list(raw)
        media_id = _str(_at(row, 0))
        wf_id = _str(_at(row, 2))
        if not media_id or not wf_id:
            continue
        mime = _str(_at(row, 6, 0, 18)) or (_JPEG_MIME if idx == 0 else "image/png")
        dims_list = _as_list(_at(row, 6, 2))
        dims = (
            (dims_list[0], dims_list[1])
            if dims_list
            and len(dims_list) >= 2
            and isinstance(dims_list[0], int)
            and not isinstance(dims_list[0], bool)
            and isinstance(dims_list[1], int)
            and not isinstance(dims_list[1], bool)
            else None
        )
        layers.append(
            DecomposedLayer(
                index=idx,
                media_id=media_id,
                workflow_id=wf_id,
                mime_type=mime,
                dimensions=dims,
            )
        )
    if not layers:
        raise WireFormatError(
            detail="batchexecute b7qELb layers carried no valid media_ids",
            route=f"batchexecute:{LAYERS_RPCID}",
        )
    wf_root = _str(_at(payload_list, 1)) if payload_list is not None else None
    col_id = _str(_at(payload_list, 2)) if payload_list is not None else None
    return DecomposeLayersResult(
        source_media_id=source_media_id,
        project_id=project_id,
        workflow_id=wf_root,
        collection_id=col_id,
        layers=tuple(layers),
    )


def parse_as29s_image_url(text: str, media_id: str) -> str | None:
    """Extract the signed CDN URL for an image/layer ``media_id`` from an ``as29s`` reply."""
    for rpcid, payload in parse_frames(text):
        payload_list = _as_list(payload)
        if rpcid != MEDIA_READ_RPCID or payload_list is None:
            continue
        if _str(_at(payload_list, 0)) != media_id:
            continue
        for url in (
            _url(_at(payload_list, 6, 0, 13)),
            _url(_at(payload_list, 5, 10)),
            _url(_at(payload_list, 6, 5, 1)),
        ):
            if url:
                return _validate_cdn_url(url)
    return None


def parse_ny6mhc_reply(text: str, *, project_id: str) -> LayeredSvgResult:
    """Parse an ``NY6MHc`` reply into a :class:`LayeredSvgResult`."""
    _check_rpc_refusal(text, SVG_LAYERS_RPCID, "Layered SVG generation")
    payload = next((p for rid, p in parse_frames(text) if rid == SVG_LAYERS_RPCID), None)
    payload_list = _as_list(payload)
    svg_code = _str(_at(payload_list, 0)) if payload_list is not None else None
    if not svg_code or "<svg" not in svg_code.lower():
        raise WireFormatError(
            detail="batchexecute NY6MHc returned no SVG markup",
            route=f"batchexecute:{SVG_LAYERS_RPCID}",
            discovery={"rpcid": SVG_LAYERS_RPCID, "payload_head": discovery_head(payload)},
        )
    raw_layers = _as_list(_at(payload_list, 1)) or []
    assets: list[SvgLayerAsset] = []
    for idx, item in enumerate(raw_layers):
        row = _as_list(item)
        url = _url(_at(row, 2))
        mid = _str(_at(row, 3))
        if not url or not mid:
            continue
        mime = _str(_at(row, 1)) or "image/png"
        ext = "jpg" if mime == _JPEG_MIME else "png"
        raw_name = _str(_at(row, 0)) or f"layer_{idx:02d}.{ext}"
        assets.append(
            SvgLayerAsset(
                filename=raw_name,
                mime_type=mime,
                image_url=_validate_cdn_url(url),
                media_id=mid,
            )
        )
    return LayeredSvgResult(
        project_id=project_id,
        media_id=_str(_at(payload_list, 3)),
        workflow_id=_str(_at(payload_list, 7)),
        collection_id=_str(_at(payload_list, 8)),
        svg_code=svg_code,
        svg_path=None,
        embedded=False,
        preview_url=_url(_at(payload_list, 2)),
        layers=tuple(assets),
    )


async def _fetch_layer_bytes(
    client: httpx.AsyncClient,
    *,
    shell: Any,
    headers: dict[str, str],
    project_id: str,
    layer: DecomposedLayer,
) -> tuple[DecomposedLayer, bytes]:
    body = build_rpc_body(MEDIA_READ_RPCID, [layer.media_id], shell.at)
    req = _post_request(MEDIA_READ_RPCID, f"/project/{project_id}", shell, headers, body)
    read_reply = await client.send(req)
    url = parse_as29s_image_url(read_reply.text, layer.media_id)
    if url is None:
        raise WireFormatError(
            detail=f"as29s returned no download URL for decomposed layer {layer.media_id}",
            route=f"batchexecute:{MEDIA_READ_RPCID}",
            charged="no",
        )
    img_resp = await client.get(url)
    if img_resp.status_code != 200:
        raise WireFormatError(
            detail=f"layer download failed with HTTP {img_resp.status_code}",
            route=_CDN_HOST,
            charged="no",
        )
    return layer, img_resp.content


async def save_decomposed_layers(
    parsed: DecomposeLayersResult,
    fetched: list[tuple[DecomposedLayer, bytes]],
    out_dir: Path,
) -> DecomposeLayersResult:
    """Write decomposed layer bytes to *out_dir* and return updated result."""
    await asyncio.to_thread(out_dir.mkdir, parents=True, exist_ok=True)
    saved_layers: list[DecomposedLayer] = []
    for layer, raw in fetched:
        ext = extension_from_magic(raw[:16]) or (
            ".jpg" if layer.mime_type == _JPEG_MIME else ".png"
        )
        role = "background" if layer.index == 0 else f"fg{layer.index}"
        dest = out_dir / f"layer_{layer.index:02d}_{role}{ext}"
        await asyncio.to_thread(dest.write_bytes, raw)
        saved_layers.append(replace(layer, path=dest))
    return replace(parsed, layers=tuple(saved_layers))  # NOSONAR(S5886) - replace() keeps the type


def _unique_layer_filename(raw_name: str, idx: int, ext: str, used: set[str]) -> str:
    # *used* holds casefolded names: Windows and macOS file systems ignore case.
    candidate = sanitize_layer_filename(raw_name, f"layer_{idx:02d}.{ext}")
    if candidate.casefold() in used:
        candidate = f"layer_{idx:02d}.{ext}"
        suffix = 1
        while candidate.casefold() in used:
            candidate = f"layer_{idx:02d}_{suffix}.{ext}"
            suffix += 1
    used.add(candidate.casefold())
    return candidate


async def save_svg_layers(
    parsed: LayeredSvgResult,
    downloaded: list[tuple[SvgLayerAsset, bytes]],
    out_dir: Path,
    *,
    embed: bool,
) -> LayeredSvgResult:
    """Write SVG and companion layer rasters (or inline base64 URIs when *embed* is True)."""
    await asyncio.to_thread(out_dir.mkdir, parents=True, exist_ok=True)
    embed_map: dict[str, tuple[str, bytes]] = {}
    renames: dict[str, str] = {}
    used_names: set[str] = set()
    saved_assets: list[SvgLayerAsset] = []
    for idx, (asset, raw) in enumerate(downloaded):
        ext = "jpg" if asset.mime_type == _JPEG_MIME else "png"
        safe_name = _unique_layer_filename(asset.filename, idx, ext, used_names)
        embed_map[asset.filename] = (asset.mime_type, raw)
        embed_map[safe_name] = (asset.mime_type, raw)
        if asset.filename != safe_name:
            renames[asset.filename] = safe_name
        if not embed:
            dest = out_dir / safe_name
            await asyncio.to_thread(dest.write_bytes, raw)
            saved_assets.append(replace(asset, filename=safe_name, path=dest))
        else:
            saved_assets.append(replace(asset, filename=safe_name, path=None))

    svg_text = (
        embed_svg_layers(parsed.svg_code, embed_map)
        if embed
        else rewrite_svg_hrefs(parsed.svg_code, renames)
    )
    raw_stem = parsed.media_id or parsed.workflow_id or "layered"
    stem = sanitize_layer_filename(raw_stem, "layered")[:12]
    svg_path = out_dir / f"{stem}_layered.svg"
    await asyncio.to_thread(svg_path.write_text, svg_text, encoding="utf-8")
    return replace(  # NOSONAR(S5886) - replace() keeps the type
        parsed,
        svg_code=svg_text,
        svg_path=svg_path,
        embedded=embed,
        layers=tuple(saved_assets),
    )


def _direct_ended_error(ended: DirectAttemptEnded, *, action_label: str) -> GFlowError | None:
    """Translate known layer/SVG refusal reasons on direct HTTP; keep others untouched."""
    outcome = ended.outcome
    if not isinstance(outcome, Indeterminate):
        return None
    if "PUBLIC_ERROR_INSUFFICIENT_CREDITS" in outcome.reasons:
        return InsufficientCreditsError(
            detail=f"{action_label} rejected for insufficient credits or quota.",
            remediation_hint=_PAID_PLAN_HINT,
        )
    if "FLOW_SDK_REQUIRED" in outcome.reasons or outcome.code in _ENTITLEMENT_CODES:
        return ConfigurationError(
            detail=f"{action_label} rejected by Flow (gRPC code {outcome.code}): {outcome.reasons}",
            remediation_hint=_PAID_PLAN_HINT,
        )
    return None


async def run_direct_image_layers(
    *,
    tokens: RecaptchaTokenSource,
    page: Page,
    profile_dir: Path,
    project_id: str,
    source_media_id: str,
    prompt: str | None,
    out_dir: Path,
    http_transport: httpx.AsyncBaseTransport | None = None,
    on_before_submit: Callable[[], None] | None = None,
) -> DecomposeLayersResult:
    """Decompose ``source_media_id`` into full-canvas raster layers over ``b7qELb``."""
    started = time.perf_counter()
    attempt = SubmitAttempt(_LAYERS_SPEC, profile_dir, tokens, on_before_submit=on_before_submit)
    try:
        async with _client(http_transport) as client, attempt:
            shell = await _project_shell(client, page, profile_dir, project_id)
            token = await attempt.mint()
            body = build_b7qelb_body(
                media_id=source_media_id,
                project_id=project_id,
                recaptcha_token=token,
                at_token=shell.at,
                batch_id=str(uuid.uuid4()).upper(),
                prompt=prompt,
            )
            headers = await _session_headers(page, profile_dir)
            response = await attempt.send(
                client,
                _post_request(LAYERS_RPCID, f"/project/{project_id}", shell, headers, body),
            )
            parsed = parse_b7qelb_reply(
                response.text, source_media_id=source_media_id, project_id=project_id
            )
            fetched = await asyncio.gather(
                *(
                    _fetch_layer_bytes(
                        client, shell=shell, headers=headers, project_id=project_id, layer=layer
                    )
                    for layer in parsed.layers
                )
            )
    except DirectAttemptEnded as ended:
        mapped = _direct_ended_error(ended, action_label="Image layer decomposition")
        if mapped is not None:
            raise mapped from ended
        raise
    result = await save_decomposed_layers(parsed, list(fetched), out_dir)
    log.info(
        "direct.image_layers",
        layer_count=len(result.layers),
        total_ms=int((time.perf_counter() - started) * 1000),
    )
    return result


async def _download_svg_asset(
    client: httpx.AsyncClient, asset: SvgLayerAsset
) -> tuple[SvgLayerAsset, bytes]:
    resp = await client.get(asset.image_url)
    if resp.status_code != 200:
        raise WireFormatError(
            detail=f"SVG layer download failed with HTTP {resp.status_code}",
            route=_CDN_HOST,
            charged="no",
        )
    return asset, resp.content


async def run_direct_svg_layers(  # noqa: PLR0913
    *,
    tokens: RecaptchaTokenSource,
    page: Page,
    profile_dir: Path,
    project_id: str,
    prompt: str,
    aspect: Aspect,
    base_media_id: str | None,
    reference_media_ids: tuple[str, ...],
    out_dir: Path,
    embed: bool = False,
    http_transport: httpx.AsyncBaseTransport | None = None,
    on_before_submit: Callable[[], None] | None = None,
) -> LayeredSvgResult:
    """Generate a layered SVG over ``NY6MHc`` and save SVG + layer assets to ``out_dir``."""
    started = time.perf_counter()
    attempt = SubmitAttempt(_SVG_SPEC, profile_dir, tokens, on_before_submit=on_before_submit)
    try:
        async with _client(http_transport) as client, attempt:
            shell = await _project_shell(client, page, profile_dir, project_id)
            token = await attempt.mint()
            body = build_ny6mhc_body(
                prompt=prompt,
                aspect=aspect,
                project_id=project_id,
                recaptcha_token=token,
                at_token=shell.at,
                base_media_id=base_media_id,
                reference_media_ids=reference_media_ids,
            )
            headers = await _session_headers(page, profile_dir)
            response = await attempt.send(
                client,
                _post_request(SVG_LAYERS_RPCID, f"/project/{project_id}", shell, headers, body),
            )
            parsed = parse_ny6mhc_reply(response.text, project_id=project_id)
            downloaded = await asyncio.gather(
                *(_download_svg_asset(client, asset) for asset in parsed.layers)
            )
    except DirectAttemptEnded as ended:
        mapped = _direct_ended_error(ended, action_label="Layered SVG generation")
        if mapped is not None:
            raise mapped from ended
        raise

    result = await save_svg_layers(parsed, list(downloaded), out_dir, embed=embed)
    log.info(
        "direct.svg_layers",
        layer_count=len(result.layers),
        embedded=embed,
        total_ms=int((time.perf_counter() - started) * 1000),
    )
    return result
