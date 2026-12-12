# pyright: reportPrivateUsage=false
"""Direct image generation (``ogiZ0b``) and image upload (``maseQ``) on flow.google.com."""

from __future__ import annotations

import asyncio
import secrets
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote_plus

import httpx
import structlog

from gflow_cli.api.generation_route import IMAGE_WIRE_MODELS
from gflow_cli.api.image import ImageRef, Model
from gflow_cli.api.submit_policy import DirectAttemptEnded, Indeterminate, not_sent
from gflow_cli.api.transports._mc_common import _first_uuid, _image_body_references
from gflow_cli.api.transports._mc_submit_observe import ogiz0b_reply_images
from gflow_cli.api.transports.direct_http import _session
from gflow_cli.api.transports.direct_http._gateway import (
    SubmitAttempt,
    _client,
    _post_request,
)
from gflow_cli.api.transports.direct_http._session import _project_shell, _session_headers
from gflow_cli.api.transports.frame_builder import build_maseq_body, build_ogiz0b_body
from gflow_cli.api.transports.migrated_character import read_project
from gflow_cli.errors import MediaUploadRejectedError, ReferenceNotFoundError, WireFormatError
from gflow_cli.paths import extension_from_magic

if TYPE_CHECKING:
    from collections.abc import Callable

    from playwright.async_api import Page

    from gflow_cli.api.dto import GeneratedImage
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.submit_policy import RecaptchaTokenSource

log = structlog.get_logger(__name__)

# The model name an ogiZ0b body carries on flow.google.com. BELUGA is what the page sends
# for "Nano Banana 2.1", which replaced NARWHAL in Flow's catalogue (#958); HARBOR_SEAL and
# GEM_PIX_2 (#1549) and BELUGA_THINKING_MED (#1922) were generated live on direct ogiZ0b.
# Every other model routes to the UI transport until its wire name is measured. One table,
# shared with the route predicate.
_WIRE_MODEL: dict[Model, str] = IMAGE_WIRE_MODELS

_CHARACTER_READ_S = 15.0  # a bare @Name's project read; past it, the UI picker decides
_RECONCILE_HINT = (
    "Flow may have accepted this image request before the error, so gflow did not resend "
    "it. Check the project in Flow for the new image before running the command again."
)
_UPLOAD_RECONCILE_HINT = (
    "Flow may have stored this upload before the error, so gflow did not resend it. Check "
    "the project in Flow for the uploaded image before running the command again."
)
_SUBMIT = ("ogiZ0b", "IMAGE_GENERATION", "image submit", _RECONCILE_HINT)
_UPLOAD = ("maseQ", "UPLOAD_IMAGE", "image upload", _UPLOAD_RECONCILE_HINT)
# The MIME type sent with an upload comes from the bytes, not the file name: a JPEG named
# without an extension must not go out as image/png. The caller's validator already refused
# anything that is not one of these.
_UPLOAD_MIME = {
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


async def _resolve_character(
    page: Page, project_id: str, request: GenerateImageRequest
) -> tuple[str, str]:
    """Read path: the ``(entity_id, name)`` pair the frame carries, as the project holds it.

    Both forms are checked against Flow's own project reply (``read_project``), as the UI
    does when it attaches one:
    - an id (``--reference-entity``) must be one the project holds; the chip uses Flow's
      name for it. A stale or foreign id falls back before any POST.
    - a bare mention carries only the name: exactly one character must match it by the
      picker's rule (trimmed, case-insensitive). None is a refusal (exit 32), as the
      catalog's own miss is (``services/mentions.py``): the picker could only commit a
      same-named media asset, which it refuses too (#1682). Several: the UI picker decides.
    The project read also measured the difference live: with it the request was accepted,
    without it Flow refused an id-carrying request twice (exit 10, 2026-11-23).
    """
    names = request.reference_entity_names
    try:
        # Bounded: a slow read must fall back, not hold the generate lock for minutes.
        # One outer deadline: read_project's own budget is per attempt, and it retries.
        project = await asyncio.wait_for(
            read_project(page, project_id, timeout_s=_CHARACTER_READ_S), _CHARACTER_READ_S
        )
    except Exception as exc:
        raise not_sent(f"character_read:{type(exc).__name__}") from exc
    if request.reference_entities:
        wanted_id = request.reference_entities[0]
        matches = [c for c in project.characters if c.entity_id == wanted_id]
    else:  # the picker's own rule (_mc_mention.py): trimmed, case-insensitive, unique
        wanted = names[0].strip().casefold()
        matches = [c for c in project.characters if c.display_name.strip().casefold() == wanted]
    if not matches and not request.reference_entities:
        raise ReferenceNotFoundError(
            detail=f"Character mention '@{names[0]}' was not found in this project's catalog.",
            remediation_hint=(
                "Nothing was submitted. Run `gflow character list --project <id>` to check "
                "this project's character names."
            ),
        )
    if len(matches) != 1:
        raise not_sent(f"character_matches:{len(matches)}")
    log.info("direct.character_resolved", source="project_read")
    return (matches[0].entity_id, matches[0].display_name)


async def run_direct_images(
    *,
    tokens: RecaptchaTokenSource,
    page: Page,
    profile_dir: Path,
    project_id: str,
    request: GenerateImageRequest,
    page_lock: asyncio.Lock,
    armed_page: Callable[[], Page],
    http_transport: httpx.AsyncBaseTransport | None = None,
    on_before_submit: Callable[[], None] | None = None,
) -> list[GeneratedImage]:
    """One direct image generation: read the session, mint, build, send once, parse.

    ``page`` serves the cookie reads. A character's project read navigates a page, so it
    runs on ``armed_page()`` (the page the mint uses) under ``page_lock``; the token comes
    from ``tokens``. The reply is parsed inside the attempt: a failure after the send is
    indeterminate. ``on_before_submit`` runs immediately before the billed POST.
    """
    started = time.perf_counter()
    attempt = SubmitAttempt(_SUBMIT, profile_dir, tokens, on_before_submit=on_before_submit)
    async with _client(http_transport) as client, attempt:
        shell = await _project_shell(client, page, profile_dir, project_id)
        characters: tuple[tuple[str, str], ...] = ()
        if request.reference_entity_names:
            async with page_lock:  # a re-arm also holds it, so armed_page() stays open
                characters = (await _resolve_character(armed_page(), project_id, request),)
        mint_started = time.perf_counter()
        token = await attempt.mint()
        mint_ms = int((time.perf_counter() - mint_started) * 1000)
        body = build_ogiz0b_body(
            prompt=request.prompt,
            model=_WIRE_MODEL[request.model],
            project_id=project_id,
            recaptcha_token=token,
            at_token=shell.at,
            batch_id=str(uuid.uuid4()).upper(),
            entry_seeds=tuple(1 + secrets.randbelow(2**31 - 1) for _ in range(request.count)),
            aspect=request.aspect,
            # Flow shows the media's own caption whatever the chip says (#933, measured), so
            # an uncaptioned ref gets a stand-in (in the project too, #1906, measured).
            references=tuple((ref.name, ref.display_name or "image") for ref in request.refs),
            characters=characters,
        )
        # Read back from the body that is sent, as the UI submit guard does (#723, #1682).
        media, entities = _image_body_references(unquote_plus(body)) or (set[str](), set[str]())
        log.info(
            "direct.frame_built",
            model=request.model.value,
            prompt_length=len(request.prompt),
            count=request.count,
            body_media=len(media),
            body_characters=len(entities),
            entity_ids=sorted(entities),
        )
        headers = await _session_headers(page, profile_dir)
        post_started = time.perf_counter()
        try:
            response = await attempt.send(
                client, _post_request("ogiZ0b", f"/project/{project_id}", shell, headers, body)
            )
        except DirectAttemptEnded as ended:
            missing = _reference_missing(ended, request, (profile_dir, project_id))
            if missing is None:
                raise
            raise missing from ended
        log.info(
            "direct.image_post",
            status=response.status_code,
            mint_ms=mint_ms,
            post_ms=int((time.perf_counter() - post_started) * 1000),
            total_ms=int((time.perf_counter() - started) * 1000),
        )
        images = ogiz0b_reply_images(response.text, request)
    return [replace(img, transport="direct_http") for img in images]


async def run_direct_upload(
    *,
    tokens: RecaptchaTokenSource,
    page: Page,
    profile_dir: Path,
    project_id: str,
    path: Path,
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> ImageRef:
    """One direct ``maseQ`` upload: read the session, mint ``UPLOAD_IMAGE``, send once.

    The caller has validated the file (size, image header). The display name gets a run-
    unique suffix, as the UI's own upload does, so a later chip names this image only.
    """
    started = time.perf_counter()
    attempt = SubmitAttempt(_UPLOAD, profile_dir, tokens)
    async with _client(http_transport) as client, attempt:
        shell = await _project_shell(client, page, profile_dir, project_id)
        token = await attempt.mint()
        image = await asyncio.to_thread(path.read_bytes)
        display_name = f"{path.stem}-{secrets.token_hex(4)}{path.suffix}"
        body = build_maseq_body(
            project_id=project_id,
            recaptcha_token=token,
            at_token=shell.at,
            image_bytes=image,
            mime=_UPLOAD_MIME[extension_from_magic(image[:12]) or ".png"],
            display_name=display_name,
            request_ids=(str(uuid.uuid4()).upper(), str(uuid.uuid4()).upper()),
        )
        headers = await _session_headers(page, profile_dir)
        try:
            response = await attempt.send(
                client, _post_request("maseQ", f"/project/{project_id}", shell, headers, body)
            )
        except DirectAttemptEnded as ended:
            refused = _upload_refused(ended)
            if refused is None:
                raise
            raise refused from ended
        media_id = _first_uuid(response.text)
        if media_id is None:  # past the send: indeterminate, the upload may be stored
            raise WireFormatError(
                detail="direct maseQ upload returned no media id", route="batchexecute:maseQ"
            )
    log.info("direct.upload", total_ms=int((time.perf_counter() - started) * 1000))
    return ImageRef(name=media_id, display_name=display_name, in_project=True)


_INVALID_ARGUMENT = 3  # gRPC: Flow refused the request's content, so nothing was stored
_NOT_FOUND = 5  # gRPC: a media id the request names does not exist for this account


def _reference_missing(
    ended: DirectAttemptEnded, request: GenerateImageRequest, project: tuple[Path, str]
) -> ReferenceNotFoundError | None:
    """Flow answered an image submit that names references with NOT_FOUND, in a project its
    own read found or creation seeded (#1864, #1931): an id is unknown to the account and
    nothing was generated (#933, measured: the project gained no image). With the project
    unconfirmed the NOT_FOUND may be the project's (Flow's frame names no id), so any other
    outcome stays as it was."""
    outcome = ended.outcome
    if not request.refs or not isinstance(outcome, Indeterminate) or outcome.code != _NOT_FOUND:
        return None
    if not _session.is_found_project(*project):
        return None
    names = ", ".join(ref.name for ref in request.refs)
    # Flow's frame names no id, so with several the unknown one cannot be told apart.
    several = len(request.refs) > 1
    which = "one or more of the reference images" if several else "the reference image"
    ids = "one of those media ids" if several else "that media id"
    return ReferenceNotFoundError(
        detail=f"Flow does not find {which} {names} ({outcome.cause})",
        route="batchexecute:ogiZ0b",
        remediation_hint=(
            f"Flow found no image with {ids} on this account, so nothing was "
            "generated. Check the ids (`gflow data list images`) and the --profile."
        ),
    )


_UPLOAD_REFUSED_HINT = (
    "Flow refused this image, so nothing was uploaded and no credits were spent. Check that "
    "the file opens as a normal PNG, JPEG, WebP or GIF; re-encoding it without metadata "
    "(for example `ffmpeg -i in.jpg -q:v 2 -map_metadata -1 out.jpg`) often helps."
)


def _upload_refused(ended: DirectAttemptEnded) -> MediaUploadRejectedError | None:
    """Flow answered the upload with an INVALID_ARGUMENT error frame: the input was refused
    and nothing was stored, exit 27 (#1200). Any other code, a bare HTTP status, a timeout or
    an unreadable reply stays indeterminate: the upload may be stored."""
    outcome = ended.outcome
    if not isinstance(outcome, Indeterminate) or outcome.code != _INVALID_ARGUMENT:
        return None
    return MediaUploadRejectedError(
        detail=f"Flow refused the upload ({outcome.cause})",
        status=outcome.status,
        route="batchexecute:maseQ",
        remediation_hint=_UPLOAD_REFUSED_HINT,
    )
