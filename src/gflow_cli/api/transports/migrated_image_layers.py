# pyright: reportPrivateUsage=false
"""Browser-context fallback for ``b7qELb`` / ``NY6MHc`` when proxy or ``ui_automation`` is set."""

from __future__ import annotations

import asyncio
import secrets
import uuid
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlencode

import structlog
from playwright.async_api import Error as PlaywrightError

from gflow_cli.api.submit_policy import DirectAttemptEnded, NotSent
from gflow_cli.api.transports.direct_http._image_layers import (
    LAYERS_RPCID,
    MEDIA_READ_RPCID,
    SVG_LAYERS_RPCID,
    _validate_cdn_url,
    parse_as29s_image_url,
    parse_b7qelb_reply,
    parse_ny6mhc_reply,
    save_decomposed_layers,
    save_svg_layers,
)
from gflow_cli.api.transports.direct_http._mint import _arm_page, _mint
from gflow_cli.api.transports.frame_builder import (
    build_b7qelb_body,
    build_ny6mhc_body,
    build_rpc_body,
)
from gflow_cli.errors import FlowHostMigratedError, RecaptchaError, WireFormatError

if TYPE_CHECKING:
    from pathlib import Path

    from playwright.async_api import Page

    from gflow_cli.api.image import Aspect
    from gflow_cli.api.image_layers import (
        DecomposedLayer,
        DecomposeLayersResult,
        LayeredSvgResult,
        SvgLayerAsset,
    )

log = structlog.get_logger(__name__)

_WIZ_JS = """() => {
  const g = window.WIZ_global_data || {};
  return { at: g.SNlM0e || null, bl: g.cfb2h || null, fsid: g.FdrFJe || null };
}"""

_FETCH_RPC_JS = """async ([url, body]) => {
  const res = await fetch(url, {
    method: 'POST',
    credentials: 'include',
    headers: {
      'content-type': 'application/x-www-form-urlencoded;charset=UTF-8',
      'x-same-domain': '1'
    },
    body
  });
  return { status: res.status, text: await res.text() };
}"""


async def _wiz_tokens(page: Page) -> dict[str, str]:
    deadline = asyncio.get_running_loop().time() + 10.0
    while True:
        raw: Any = await page.evaluate(_WIZ_JS)
        data = cast("dict[str, Any]", raw) if isinstance(raw, dict) else {}
        if isinstance(data.get("at"), str) and data["at"]:
            return {
                "at": str(data["at"]),
                "bl": str(data.get("bl") or ""),
                "fsid": str(data.get("fsid") or ""),
            }
        if asyncio.get_running_loop().time() >= deadline:
            raise WireFormatError(
                detail="flow.google.com page carried no WIZ_global_data session token",
                route="batchexecute:session",
                charged="no",
            )
        await asyncio.sleep(0.3)


async def _post_rpc_in_page(
    page: Page, *, rpcid: str, project_id: str, tokens: dict[str, str], body: str
) -> str:
    params = {
        "rpcids": rpcid,
        "source-path": f"/project/{project_id}",
        **({"bl": tokens["bl"]} if tokens["bl"] else {}),
        **({"f.sid": tokens["fsid"]} if tokens["fsid"] else {}),
        "hl": "en",
        "_reqid": str(1000 + secrets.randbelow(9000)),
        "rt": "c",
    }
    url = f"/_/AiSandboxAngularFrontend/data/batchexecute?{urlencode(params)}"
    try:
        raw: Any = await page.evaluate(_FETCH_RPC_JS, [url, body])
    except PlaywrightError as exc:
        # The fetch may already have reached Flow: never let this read as a safe retry.
        raise WireFormatError(
            detail=f"batchexecute {rpcid} did not complete in the page: {exc}",
            route=f"batchexecute:{rpcid}",
        ) from exc
    res = cast("dict[str, Any]", raw) if isinstance(raw, dict) else {}
    status = res.get("status")
    text = res.get("text")
    if status != 200 or not isinstance(text, str):
        raise WireFormatError(
            detail=f"batchexecute {rpcid} answered HTTP {status}",
            route=f"batchexecute:{rpcid}",
        )  # class default charged="maybe": the request may have reached Flow
    return text


async def _download_via_page(page: Page, url: str) -> bytes:
    _validate_cdn_url(url)
    resp = await page.request.get(url, max_redirects=5)
    _validate_cdn_url(resp.url)
    if resp.status != 200:
        raise WireFormatError(
            detail=f"layer download failed with HTTP {resp.status}",
            route="flow-content.google",
        )  # after the billed call: charged stays "maybe"
    return await resp.body()


async def _arm_and_mint(page: Page, project_id: str) -> tuple[str, dict[str, str]]:
    try:
        await _arm_page(page, project_id)
        recaptcha = await _mint(page, project_id, "IMAGE_GENERATION")
    except DirectAttemptEnded as ended:
        reason = ended.outcome.reason if isinstance(ended.outcome, NotSent) else ""
        if reason in {"served_labs", "flow_host_labs"}:
            raise FlowHostMigratedError(
                detail=f"gflow cannot drive image layers or SVG yet when Flow serves labs.google "
                f"({reason}).",
                remediation_hint="Use an account Flow serves on flow.google.com.",
                charged="no",
            ) from ended
        if "mint_failure" in reason:
            cause = ended.__cause__
            if isinstance(cause, RecaptchaError):
                raise cause from ended
            raise RecaptchaError(
                detail=f"Could not mint IMAGE_GENERATION reCAPTCHA token ({reason}).",
                retryable=False,
            ) from ended
        raise WireFormatError(
            detail=f"Could not initialize flow.google.com page session ({reason or ended.outcome})",
            route="batchexecute:session",
            charged="no",
        ) from ended
    wiz = await _wiz_tokens(page)
    return recaptcha, wiz


async def decompose_image_layers_in_page(
    page: Page,
    *,
    project_id: str,
    source_media_id: str,
    prompt: str | None,
    out_dir: Path,
) -> DecomposeLayersResult:
    """Execute ``b7qELb`` + ``as29s`` downloads inside Playwright's browser context."""
    recaptcha, wiz = await _arm_and_mint(page, project_id)
    body = build_b7qelb_body(
        media_id=source_media_id,
        project_id=project_id,
        recaptcha_token=recaptcha,
        at_token=wiz["at"],
        batch_id=str(uuid.uuid4()).upper(),
        prompt=prompt,
    )
    reply_text = await _post_rpc_in_page(
        page, rpcid=LAYERS_RPCID, project_id=project_id, tokens=wiz, body=body
    )
    parsed = parse_b7qelb_reply(reply_text, source_media_id=source_media_id, project_id=project_id)

    async def _get_one(layer: DecomposedLayer) -> tuple[DecomposedLayer, bytes]:
        as_body = build_rpc_body(MEDIA_READ_RPCID, [layer.media_id], wiz["at"])
        as_text = await _post_rpc_in_page(
            page, rpcid=MEDIA_READ_RPCID, project_id=project_id, tokens=wiz, body=as_body
        )
        url = parse_as29s_image_url(as_text, layer.media_id)
        if url is None:
            raise WireFormatError(
                detail=f"as29s returned no download URL for decomposed layer {layer.media_id}",
                route=f"batchexecute:{MEDIA_READ_RPCID}",
            )
        return layer, await _download_via_page(page, url)

    fetched = await asyncio.gather(*(_get_one(layer) for layer in parsed.layers))
    result = await save_decomposed_layers(parsed, list(fetched), out_dir)
    log.info("migrated.image_layers", layer_count=len(result.layers))
    return result


async def generate_svg_layers_in_page(  # noqa: PLR0913
    page: Page,
    *,
    project_id: str,
    prompt: str,
    aspect: Aspect,
    base_media_id: str | None,
    reference_media_ids: tuple[str, ...],
    out_dir: Path,
    embed: bool = False,
) -> LayeredSvgResult:
    """Execute ``NY6MHc`` + CDN downloads inside Playwright's browser context."""
    recaptcha, wiz = await _arm_and_mint(page, project_id)
    body = build_ny6mhc_body(
        prompt=prompt,
        aspect=aspect,
        project_id=project_id,
        recaptcha_token=recaptcha,
        at_token=wiz["at"],
        base_media_id=base_media_id,
        reference_media_ids=reference_media_ids,
    )
    reply_text = await _post_rpc_in_page(
        page, rpcid=SVG_LAYERS_RPCID, project_id=project_id, tokens=wiz, body=body
    )
    parsed = parse_ny6mhc_reply(reply_text, project_id=project_id)

    async def _get_asset(asset: SvgLayerAsset) -> tuple[SvgLayerAsset, bytes]:
        return asset, await _download_via_page(page, asset.image_url)

    downloaded = await asyncio.gather(*(_get_asset(asset) for asset in parsed.layers))
    result = await save_svg_layers(parsed, list(downloaded), out_dir, embed=embed)
    log.info("migrated.svg_layers", layer_count=len(result.layers), embedded=embed)
    return result
