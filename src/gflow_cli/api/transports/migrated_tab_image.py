# pyright: reportPrivateUsage=false
"""One ``ogiZ0b`` image request sent from inside an already-open, signed-in Flow tab.

Everything that reaches Google -- the reCAPTCHA mint, the submit and the image download --
leaves from that browser, so it carries the profile's own session, proxy and fingerprint
(an anti-detect browser such as AdsPower keeps its isolation). No UI label is read or
clicked. The submit is sent at most once; a failure after it is never retried.
"""

from __future__ import annotations

import secrets
import uuid
from typing import TYPE_CHECKING

from gflow_cli.api._flow_generation import _validate_fife_final_url, _validate_fife_url
from gflow_cli.api.generation_route import IMAGE_WIRE_MODELS
from gflow_cli.api.image import Aspect, GenerateImageRequest
from gflow_cli.api.submit_policy import DirectAttemptEnded
from gflow_cli.api.transports._mc_submit_observe import ogiz0b_reply_images
from gflow_cli.api.transports.direct_http._mint import _mint
from gflow_cli.api.transports.frame_builder import build_ogiz0b_body
from gflow_cli.api.transports.migrated_image_layers import _post_rpc_in_page, _wiz_tokens

if TYPE_CHECKING:
    from playwright.async_api import Page

_IMAGE_MAGIC = (b"\x89PNG", b"\xff\xd8", b"RIFF")
_DOWNLOAD_MS = 60_000
AFTER_SEND = "Flow may have used image quota; check the project before running again."


async def download_in_browser(page: Page, url: str) -> bytes:
    """Fetch a generated image through the browser itself, in a short-lived tab.

    A page-context ``fetch`` to the image CDN is cross-origin and may be refused by CORS, and
    Playwright's own request API is sent by Playwright rather than the browser, off the
    profile's proxy. A navigation in a new tab of the same context uses the browser's network.
    """
    _validate_fife_url(url)
    tab = await page.context.new_page()
    try:
        response = await tab.goto(url, wait_until="load", timeout=_DOWNLOAD_MS)
        if response is None or response.status != 200:
            status = None if response is None else response.status
            raise ValueError(f"Image download answered HTTP {status}. {AFTER_SEND}")
        _validate_fife_final_url(response.url)
        data = await response.body()
    finally:
        await tab.close()
    if not data.startswith(_IMAGE_MAGIC):
        raise ValueError(f"Downloaded file is not a PNG, JPEG or WebP image. {AFTER_SEND}")
    return data


async def submit_image(page: Page, project_id: str, prompt: str, aspect: Aspect) -> bytes:
    """Mint, build and send ``ogiZ0b`` once from the tab; return the image bytes."""
    request = GenerateImageRequest(prompt=prompt, aspect=aspect)
    try:
        token = await _mint(page, project_id, "IMAGE_GENERATION")
        tokens = await _wiz_tokens(page)
    except DirectAttemptEnded as exc:
        reason = getattr(exc.outcome, "reason", "") or type(exc.outcome).__name__
        raise ValueError(
            f"Could not prepare the request in the tab ({reason}); nothing was sent."
        ) from exc
    body = build_ogiz0b_body(
        prompt=request.prompt,
        model=IMAGE_WIRE_MODELS[request.model],
        project_id=project_id,
        recaptcha_token=token,
        at_token=tokens["at"],
        batch_id=str(uuid.uuid4()).upper(),
        entry_seeds=(1 + secrets.randbelow(2**31 - 1),),
        aspect=request.aspect,
    )
    # From here on the request may have reached Flow: every failure -- the reply, the parse or
    # the download -- says quota may be used, and none is retried.
    try:
        text = await _post_rpc_in_page(
            page, rpcid="ogiZ0b", project_id=project_id, tokens=tokens, body=body
        )
        images = ogiz0b_reply_images(text, request)
        if not images:
            raise ValueError("Flow answered without an image.")
        return await download_in_browser(page, images[0].fife_url)
    except Exception as exc:
        message = str(exc)
        raise ValueError(message if AFTER_SEND in message else f"{message} {AFTER_SEND}") from exc
