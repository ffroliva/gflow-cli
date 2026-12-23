"""OpenAI-compatible ``/v1/images/generations``, ``/v1/images/edits`` and ``GET /v1/models``.

An adapter, not a second generation path: the route validates the OpenAI request, calls
``image_tools.gflow_generate_image(..., wait=True)`` and maps the reply. The tool keeps owning
profile resolution, the rate limiter, the ``_guarded`` funnel and the queue, so this door
spends exactly what the MCP door spends. ``build_app`` mounts it inside the daemon-token
middleware; failures are translated by :mod:`gflow_cli.mcp.openai_errors`.

Deliberate deviations from OpenAI's schema: ``model`` takes Flow's image models only (the
endpoint is a facade over Google Flow), ``b64_json`` is the default and the only
``response_format`` (gflow produces local files, and serving them is out of scope),
``size`` picks the nearest of Flow's five classic image aspects for pixel dimensions; explicit
Flow aspect strings also pass through. ``stream`` is refused.
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
import re
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

import structlog
from mcp.server.transport_security import DEFAULT_MAX_REQUEST_BODY_SIZE
from starlette.datastructures import FormData, UploadFile
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import Message

from gflow_cli.api import model_catalog
from gflow_cli.api.image import MAX_IMAGE_REFERENCES, Model, aspect_choices, reference_cap_for
from gflow_cli.mcp import openai_errors
from gflow_cli.mcp.out_file import server_files
from gflow_cli.paths import extension_from_magic, image_dimensions

log = structlog.get_logger()

PATH = "/v1/images/generations"
MODELS_PATH = "/v1/models"
EDITS_PATH = "/v1/images/edits"
#: Whole multipart body of an edit; OpenAI's own per-image cap for its gpt-image models.
MAX_EDIT_BODY = 50 * 1024 * 1024
#: ``image`` for one file; the OpenAI SDK names each file of a list ``image[]``.
_IMAGE_FIELDS = ("image", "image[]")
#: One documented ``model`` name per image model Flow offers, in the order the docs list them.
MODEL_IDS = ("nano2", "nano2-lite", "nano3")

#: Flow's image aspects (``api.image.Aspect``) as width / height.
_ASPECTS: dict[str, float] = {
    ratio: int(w) / int(h) for ratio in aspect_choices() for w, h in (ratio.split(":"),)
}
_CLASSIC_ASPECTS = ("1:1", "9:16", "16:9", "4:3", "3:4")
_SIZE_RE = re.compile(r"^([1-9]\d*)x([1-9]\d*)$")
_LOOPBACK_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})
_MAX_COUNT = 4
_ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
_BAD_PARAMETER = "https://gflow-cli.dev/errors/bad-parameter"
#: The telemetry client name these requests are counted under (they carry no MCP session).
TELEMETRY_CLIENT = "openai-http"
#: Warning types and keys from ``gflow_generate_image`` safe to expose over HTTP (no local
#: paths, profile names, or daemon-only internals); anything else is dropped.
_SAFE_WARNING_KEYS: dict[str, frozenset[str]] = {
    "model_retiring": frozenset({"type", "model", "retires_on"}),
    "images_missing": frozenset({"type", "requested", "returned"}),
    "aspect_mismatch": frozenset({"type", "requested", "width", "height", "media_name"}),
    "echoed_reference": frozenset({"type", "media_name"}),
    "tiny_file": frozenset({"type", "bytes", "min_bytes", "media_name"}),
}


@dataclass(frozen=True)
class ImageRequest:
    prompt: str
    model: str
    aspect: str
    count: int


class _RequestError(Exception):
    """A request refused before the tool runs; becomes OpenAI's error object."""

    def __init__(
        self,
        message: str,
        *,
        param: str | None = None,
        status: int = 400,
        code: str = "invalid_value",
        type_: str = "invalid_request_error",
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.param = param
        self.status = status
        self.code = code
        self.type_ = type_
        self.headers = headers

    def response(self) -> JSONResponse:
        # Refused before the tool ran, so nothing was spent; 400s are gflow's bad-parameter.
        extra = {"charged": "no"}
        if self.status == 400:  # noqa: PLR2004
            extra["gflow_type"] = _BAD_PARAMETER
        return openai_errors.error_response(
            self.status,
            self.message,
            type_=self.type_,
            code=self.code,
            param=self.param,
            extra=extra,
            headers=self.headers,
        )


def aspect_for_size(size: object) -> str:
    """Map an OpenAI ``size`` to a classic Flow aspect; raise ``ValueError`` if unusable.

    ``None``/``"auto"`` is square, an aspect string passes through, and ``WxH`` picks the nearest
    of Flow's five classic aspects on a log scale (so 2:1 and 1:2 are equally far from 1:1).
    """
    if size is None or size == "auto":
        return "1:1"
    if not isinstance(size, str):
        raise ValueError(f"size must be a string, got {type(size).__name__}")
    if size in _ASPECTS:
        return size
    match = _SIZE_RE.match(size)
    if match is None:
        raise ValueError(f"size must be 'WIDTHxHEIGHT', 'auto' or one of {sorted(_ASPECTS)}")
    # log of each side, not of their quotient: a huge width overflows a float division.
    ratio = math.log(int(match[1])) - math.log(int(match[2]))
    return min(_CLASSIC_ASPECTS, key=lambda a: abs(math.log(_ASPECTS[a]) - ratio))


def _field(fields: dict[str, Any], name: str, default: object) -> object:
    """``fields[name]``, with an explicit JSON ``null`` read as absent."""
    value = fields.get(name)
    return default if value is None else value


def _parse_model(fields: dict[str, Any]) -> str:
    model = _field(fields, "model", "nano2")
    try:
        if not isinstance(model, str):
            raise ValueError(f"model must be a string, got {type(model).__name__}")
        wire = Model.from_cli(model)
    except ValueError as exc:
        raise _RequestError(
            f"{exc}. This endpoint is a facade over Google Flow and accepts Google Flow "
            "image models only.",
            param="model",
        ) from exc
    if wire in model_catalog.RETIRED:
        raise _RequestError(
            f"Flow has retired the model '{model}'. Use {model_catalog.REPLACEMENT[wire]} instead.",
            param="model",
        )
    return model


def _parse_count(fields: dict[str, Any]) -> int:
    count = _field(fields, "n", 1)
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= _MAX_COUNT:
        raise _RequestError(f"n must be an integer from 1 to {_MAX_COUNT}.", param="n")
    return count


def parse_request(body: object) -> ImageRequest:
    """Validate an OpenAI image request; raise ``_RequestError`` naming the offending param.

    Fields OpenAI has and Flow does not (``quality``, ``style``, ``user``, ``background``,
    ``output_format`` …) are ignored rather than refused, so stock SDK calls keep working.
    """
    if not isinstance(body, dict):
        raise _RequestError("Request body must be a JSON object.")
    fields = cast("dict[str, Any]", body)
    prompt = fields.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise _RequestError("prompt is required and must be a non-empty string.", param="prompt")
    stream = fields.get("stream")
    if stream is True:
        raise _RequestError("Streaming is not supported; omit stream.", param="stream")
    if stream not in (None, False):  # 0 == False passes, as OpenAI's own server takes it
        raise _RequestError(
            f"stream must be a boolean, got {type(stream).__name__}.", param="stream"
        )
    if _field(fields, "response_format", "b64_json") != "b64_json":
        raise _RequestError(
            "Only response_format 'b64_json' is supported: gflow returns the image bytes "
            "and does not host files.",
            param="response_format",
        )
    count = _parse_count(fields)
    model = _parse_model(fields)
    try:
        aspect = aspect_for_size(_field(fields, "size", None))
    except ValueError as exc:
        raise _RequestError(str(exc), param="size") from exc
    return ImageRequest(prompt=prompt, model=model, aspect=aspect, count=count)


def _is_loopback(netloc: str) -> bool:
    try:
        return urlsplit(netloc if "//" in netloc else f"//{netloc}").hostname in _LOOPBACK_NAMES
    except ValueError:
        return False


def _check_headers(
    request: Request, *, check_origin: bool, content_type: str = "application/json"
) -> None:
    """Refuse what a hostile web page or a rebinding DNS name could send to the daemon.

    Without a token, a page in the user's browser can POST here: a ``text/plain`` body or a
    multipart form needs no CORS preflight, so Content-Type and Origin are checked, and Host
    guards against DNS rebinding. With a token, the browser cannot attach ``Authorization``.
    """
    if request.method != "POST":
        raise _RequestError(
            "Only POST is supported.",
            status=405,
            code="method_not_allowed",
            headers={"Allow": "POST"},
        )
    if check_origin and not _is_loopback(request.headers.get("host", "")):
        raise _RequestError("Invalid Host header.", status=421, code="invalid_host")
    if not request.headers.get("content-type", "").lower().startswith(content_type):
        raise _RequestError(
            f"Content-Type must be {content_type}.", status=415, code="unsupported_media_type"
        )
    origin = request.headers.get("origin")
    if check_origin and origin is not None and not _is_loopback(origin):
        raise _RequestError(
            "Cross-origin requests are refused when no daemon token is set.",
            status=403,
            code="invalid_origin",
            type_="permission_error",
        )


async def _read_json(request: Request) -> object:
    raw = bytearray()
    async for chunk in request.stream():  # caps declared and chunked bodies alike
        raw += chunk
        if len(raw) > DEFAULT_MAX_REQUEST_BODY_SIZE:
            raise _RequestError(
                f"Request body exceeds {DEFAULT_MAX_REQUEST_BODY_SIZE} bytes.",
                status=413,
                code="request_too_large",
            )
    try:
        return json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise _RequestError("Request body is not valid JSON.", code="invalid_json") from exc


def _check_daemon(prompt: str) -> None:
    """Refuse what the daemon's own settings would turn into a failure after billing."""
    from gflow_cli.config import get_settings
    from gflow_cli.services.mentions import parse_mentions

    settings = get_settings()
    if (settings.storage_uri or "").startswith(("s3://", "gs://")):
        # Cloud outputs have no local path to read back, so a paid image could not be returned.
        raise _RequestError(
            "The gflow serve daemon is misconfigured: GFLOW_CLI_STORAGE_URI points at cloud "
            "storage, and this route returns image bytes read from local files. Unset it on "
            "the daemon.",
            status=500,
            code="server_misconfigured",
            type_="server_error",
        )
    if settings.project is None and (mentions := parse_mentions(prompt)):
        raise _RequestError(
            f"The prompt contains '@{mentions[0].candidate_text.strip()}', which gflow reads as "
            "a Flow character name, and this daemon has no project (GFLOW_CLI_PROJECT) to look "
            "it up in. Remove the '@', or ask the operator to pin a project.",
            param="prompt",
        )


def _refuse_if_no_spend() -> None:
    from gflow_cli.mcp.server import no_spend_active

    if no_spend_active():
        raise _RequestError(
            "Image generation is disabled: GFLOW_MCP_NO_SPEND is set.",
            status=403,
            code="no_spend",
            type_="permission_error",
        )


async def _read_form(request: Request) -> FormData:
    """Parse the multipart body, refusing more than :data:`MAX_EDIT_BODY` bytes in total.

    Starlette caps text fields only, so the byte count is taken on the raw stream; that
    covers declared and chunked bodies alike.
    """
    received = 0

    async def receive() -> Message:
        nonlocal received
        message = await request.receive()
        received += len(message.get("body", b""))
        if received > MAX_EDIT_BODY:
            raise _RequestError(
                f"Request body exceeds {MAX_EDIT_BODY} bytes.", status=413, code="request_too_large"
            )
        return message

    try:
        return await Request(request.scope, receive).form(
            max_files=MAX_IMAGE_REFERENCES + 1, max_fields=32
        )
    except (HTTPException, MultiPartException) as exc:
        detail = getattr(exc, "detail", None) or getattr(exc, "message", None) or str(exc)
        raise _RequestError(f"Request body is not a usable multipart form: {detail}") from exc


def _form_fields(form: FormData) -> dict[str, Any]:
    """The text fields, typed as :func:`parse_request` expects; multipart sends only strings."""
    fields: dict[str, Any] = {k: v for k, v in form.multi_items() if isinstance(v, str)}
    n = fields.get("n")
    # A longer digit string stays a string: parse_request refuses it (400); ``int`` would raise.
    if isinstance(n, str) and n.isascii() and n.isdigit() and len(n) <= 9:
        fields["n"] = int(n)
    if fields.get("stream") in ("true", "false", "0"):  # "0": JSON's 0 is accepted as false
        fields["stream"] = fields["stream"] == "true"
    return fields


async def _read_images(form: FormData) -> list[bytes]:
    uploads = [v for k, v in form.multi_items() if k in _IMAGE_FIELDS and isinstance(v, UploadFile)]
    if not uploads:
        raise _RequestError("image is required: one or more image files.", param="image")
    images = [await u.read() for u in uploads]
    if any(extension_from_magic(data[:12]) is None for data in images):
        raise _RequestError("Each image must be a PNG, JPEG, WebP or GIF file.", param="image")
    return images


async def _parse_edit(request: Request) -> tuple[ImageRequest, list[bytes]]:
    form = await _read_form(request)
    try:
        fields = _form_fields(form)
        if "mask" in form:
            raise _RequestError(
                "mask is not supported: Google Flow redraws the whole image from the prompt "
                "and has no inpainting.",
                param="mask",
            )
        images = await _read_images(form)
    finally:
        await form.close()
    # OpenAI's "auto" keeps the input's shape; Flow needs an aspect, so take the first image's.
    if _field(fields, "size", "auto") == "auto" and (dims := image_dimensions(images[0])):
        fields["size"] = f"{dims[0]}x{dims[1]}"
    req = parse_request(fields)
    if len(images) > (cap := reference_cap_for(Model.from_cli(req.model))):
        raise _RequestError(f"{req.model} takes at most {cap} image(s).", param="image")
    return req, images


def _write_references(folder: Path, images: list[bytes]) -> list[str]:
    paths: list[str] = []
    for i, data in enumerate(images):
        # The suffix matters downstream: the upload's MIME type is read from it.
        path = folder / f"image{i}{extension_from_magic(data[:12])}"
        path.write_bytes(data)
        paths.append(str(path))
    return paths


def _encode(files: list[Path]) -> list[dict[str, str]]:
    return [{"b64_json": base64.b64encode(f.read_bytes()).decode("ascii")} for f in files]


def _safe_warnings(result: dict[str, Any]) -> list[dict[str, Any]]:
    raw = result.get("warnings")
    if not isinstance(raw, list):
        return []
    safe: list[dict[str, Any]] = []
    for item in cast("list[object]", raw):
        if not isinstance(item, dict):
            continue
        warning = cast("dict[str, Any]", item)
        kind = warning.get("type")
        allowed = _SAFE_WARNING_KEYS.get(kind) if isinstance(kind, str) else None
        if allowed is None:
            continue
        safe.append({k: v for k, v in warning.items() if k in allowed})
    return safe


async def _images_response(result: dict[str, Any]) -> JSONResponse:
    files = [Path(str(f)) for f in cast("list[object]", result.get("files") or [])]
    extra = {"charged": "yes", "task_id": result.get("task_id")}
    if not files:
        return openai_errors.error_response(
            502,
            "Flow reported success but no image file was saved.",
            type_="server_error",
            code="no_output",
            extra=extra,
        )
    try:
        data = await asyncio.to_thread(_encode, files)
    except OSError as exc:
        log.warning("openai_api.images.unreadable", task_id=result.get("task_id"), error=str(exc))
        return openai_errors.error_response(
            500,
            "The image was generated but its file could not be read on the server.",
            type_="server_error",
            code="output_unreadable",
            extra=extra,
        )
    log.info("openai_api.images.completed", count=len(data))
    body: dict[str, Any] = {"created": int(time.time()), "data": data}
    if warnings := _safe_warnings(result):
        body["warnings"] = warnings
    # Flow can return fewer images than ``n``; the count rides in a header, not the body.
    return JSONResponse(
        body,
        headers={"x-gflow-images-returned": str(len(data))},
    )


async def _generate(req: ImageRequest, **references: list[str]) -> JSONResponse:
    from gflow_cli.mcp import image_tools, tools

    token = tools.telemetry_client.set(TELEMETRY_CLIENT)
    try:
        result = await image_tools.gflow_generate_image(
            prompt=req.prompt,
            model=req.model,
            aspect=req.aspect,
            count=req.count,
            wait=True,
            **references,
        )
    finally:
        tools.telemetry_client.reset(token)
    if result.get("status") != "completed":
        log.warning("openai_api.images.failed", status=result.get("status"))
        return openai_errors.tool_failure(result)
    return await _images_response(result)


def _image_route(*, check_origin: bool) -> Route:
    async def images_generations(request: Request) -> JSONResponse:
        try:
            _check_headers(request, check_origin=check_origin)
            _refuse_if_no_spend()
            req = parse_request(await _read_json(request))
            _check_daemon(req.prompt)
        except _RequestError as exc:
            return exc.response()
        return await _generate(req)

    # Every verb reaches the handler, so a GET gets OpenAI's 405 body, not Starlette's.
    return Route(PATH, images_generations, methods=_ALL_METHODS)


def _edits_route(*, check_origin: bool) -> Route:
    async def images_edits(request: Request) -> JSONResponse:
        try:
            _check_headers(request, check_origin=check_origin, content_type="multipart/form-data")
            _refuse_if_no_spend()
            req, images = await _parse_edit(request)
            _check_daemon(req.prompt)
        except _RequestError as exc:
            return exc.response()
        folder = Path(tempfile.mkdtemp(prefix="gflow-openai-edit-"))
        own = server_files.set(folder)
        try:
            paths = await asyncio.to_thread(_write_references, folder, images)
            # shortcut: an edit still queued when wait=True gives up (504) finds its files gone
            # and fails unbilled; keep the folder until the job ends if that shows up in use.
            return await _generate(req, reference_images=paths)
        finally:
            server_files.reset(own)
            shutil.rmtree(folder, ignore_errors=True)

    return Route(EDITS_PATH, images_edits, methods=_ALL_METHODS)


def _models_route() -> Route:
    # A static list of public names: no Host/Origin check, nothing to leak or spend.
    async def models(request: Request) -> JSONResponse:
        if request.method != "GET":
            return _RequestError(
                "Only GET is supported.",
                status=405,
                code="method_not_allowed",
                headers={"Allow": "GET"},
            ).response()
        data = [
            {"id": i, "object": "model", "created": 0, "owned_by": "google-flow"} for i in MODEL_IDS
        ]
        return JSONResponse({"object": "list", "data": data})

    return Route(MODELS_PATH, models, methods=_ALL_METHODS)


def routes(*, token: str | None) -> list[Route]:
    """The OpenAI-compatible routes for ``build_app``; Host/Origin checked when no token."""
    return [
        _image_route(check_origin=token is None),
        _edits_route(check_origin=token is None),
        _models_route(),
    ]
