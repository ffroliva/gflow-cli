"""Gemini API image adapter (``POST /v1beta/interactions``).

Measured on 2026-12-12 with ``Api-Revision: 2026-05-20``: the image arrives as base64 in a
``model_output`` step; an error body is ``{error: {code: "snake"}}``,
``{error: {code: 400, status, details}}``, or that second shape inside an array. 402 and 429
share the same ``status`` text, so an error is classified by HTTP status, ``details[].reason``
and a string ``code``. Blocked and no-image replies are documented, not measured.

Google's billing page says a 4xx or 5xx is not billed. An error here says ``charged="no"``
only for the statuses listed below; any reply not listed is ``maybe``.
"""

from __future__ import annotations

import asyncio
import base64
import re
from typing import TYPE_CHECKING, Any, cast

import httpx

from gflow_cli import __version__
from gflow_cli.api._retry import parse_retry_after
from gflow_cli.errors import (
    RETRY_ACTIONS,
    Charged,
    ConfigurationError,
    ContentPolicyError,
    GFlowError,
    NetworkError,
    NextAction,
    ProviderCreditsError,
    RateLimitError,
    TransportTimeoutError,
    WireFormatError,
)
from gflow_cli.paths import extension_from_magic
from gflow_cli.redaction import redact_prompt, redact_sensitive_text
from gflow_cli.services.image_ports import ImageCall, ImageProvider, ImageResult, image_decode_error

if TYPE_CHECKING:
    from pydantic import SecretStr

    from gflow_cli.config import Settings

_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
_API_REVISION = "2026-05-20"
_ROUTE = "gemini:interactions"
# One write carries the whole body, up to 20 MB of references.
_HTTP_TIMEOUT = httpx.Timeout(connect=10.0, read=300.0, write=300.0, pool=10.0)
_MODELS = {
    "nano2": "gemini-nano-banana-2.1",
    "nano3": "gemini-nano-banana-3",
    "nano-pro": "gemini-3-pro-image",
    "nano2-lite": "gemini-3.1-flash-lite-image",
}
#: Raised before any byte of the request left: httpcore raises ProxyError only while it
#: opens the tunnel.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.ProxyError)
_BLOCKED_CODE = re.compile(
    r"safety|recitation|blocklist|prohibited_content|spii|no_image|image_\w+", re.IGNORECASE
)

_KEY_NAME = "GFLOW_CLI_GEMINI_MEDIA_API_KEY"
_KEY_HINT = f"Set {_KEY_NAME} to a Google AI Studio API key that may use the Gemini API."
_RETRY_HINT = "Nothing was generated. Check the network connection, then run the command again."
_RECONCILE_HINT = (
    "The image may have been generated and charged. Check the usage of this API key in "
    "Google AI Studio before running the command again."
)


class GeminiImageProvider:
    """Makes one image per call and never sends a request twice."""

    def __init__(
        self,
        api_key: SecretStr,
        *,
        store: bool,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        # A key httpx cannot send would surface in the text of its own error.
        if not re.fullmatch(r"[!-~]+", api_key.get_secret_value()):
            raise _error(
                ConfigurationError,
                "Gemini API key unusable",
                f"{_KEY_NAME} is empty or has a space, a line break or a non-ASCII character.",
                charged="no",
                next_action="fix_input",
                hint=_KEY_HINT,
            )
        self._api_key = api_key
        self._store = store
        self._transport = transport

    async def generate(self, call: ImageCall) -> ImageResult:
        payload = self._payload(call)
        dropped: httpx.HTTPError | None = None
        response: httpx.Response | None = None
        try:
            async with httpx.AsyncClient(
                follow_redirects=False, timeout=_HTTP_TIMEOUT, transport=self._transport
            ) as client:
                response = await client.post(
                    _URL,
                    json=payload,
                    headers={
                        "x-goog-api-key": self._api_key.get_secret_value(),
                        "Api-Revision": _API_REVISION,
                        "x-goog-api-client": f"gflow-cli/{__version__}",
                    },
                )
        except httpx.HTTPError as exc:
            dropped = exc
        # Raised outside the handler: a chained httpx error holds the request, and so the key.
        if response is None:
            raise _transport_error(dropped)
        body = _body(response)
        image = await asyncio.to_thread(_image, body) if response.is_success else None
        if image is None:
            raise self._reply_error(response, body, call)
        data, mime_type = image
        return ImageResult(data, mime_type, _text(body.get("id")) or None, _usage(body))

    def _payload(self, call: ImageCall) -> dict[str, Any]:
        model = _MODELS.get(call.model)
        if model is None:
            raise _error(
                ConfigurationError,
                "Model not available through the Gemini API",
                f"The Gemini API provider has no model {call.model!r}.",
                charged="no",
                next_action="fix_input",
                hint=f"Use one of: {', '.join(_MODELS)}.",
            )
        payload: dict[str, Any] = {
            "model": model,
            "input": [
                {"type": "text", "text": call.prompt},
                *(
                    {
                        "type": "image",
                        "data": base64.b64encode(reference.data).decode("ascii"),
                        "mime_type": reference.mime_type,
                    }
                    for reference in call.references
                ),
            ],
            "response_format": {
                "type": "image",
                "image_size": "1K",
                "aspect_ratio": call.aspect,
            },
            "store": self._store,
        }
        if call.previous_interaction_id is not None:
            payload["previous_interaction_id"] = call.previous_interaction_id
        return payload

    def _reply_error(
        self, response: httpx.Response, body: dict[str, Any], call: ImageCall
    ) -> GFlowError:
        """The error for a reply that carries no image."""
        error = _dict(body.get("error"))
        code = _text(error.get("code"))
        facts = [f"HTTP {response.status_code}", code]
        if response.is_success:
            facts += [
                f"status {_text(body.get('status')) or 'unknown'}",
                f"interaction {_text(body.get('id')) or 'unknown'}",
            ]
        said = f"({', '.join(filter(None, facts))}). {_text(error.get('message'))}".strip()
        # The key is removed before the length cap, which could otherwise cut it in two.
        said = said.replace(self._api_key.get_secret_value(), "<redacted:secret>")
        said = redact_prompt(said, call.prompt)
        said = redact_sensitive_text(said)
        if _BLOCKED_CODE.fullmatch(code):
            return _error(
                ContentPolicyError,
                "Gemini API returned no image for this request",
                f"The request was blocked or produced no image {said}",
                charged="maybe",
                next_action="fix_input",
                hint="Change the prompt or the reference images. The request may be charged.",
            )
        continued = call.previous_interaction_id is not None
        return _status_error(response, _reasons(error), said, continued=continued)


def gemini_image_provider(settings: Settings) -> ImageProvider:
    key = settings.gemini_media_api_key
    if key is None or not key.get_secret_value():
        raise _error(
            ConfigurationError,
            "Gemini API key missing",
            f"Image generation through the Gemini API requires {_KEY_NAME}.",
            charged="no",
            next_action="fix_input",
            hint=_KEY_HINT,
        )
    return GeminiImageProvider(key, store=settings.gemini_store)


def _error(
    cls: type[GFlowError],
    title: str,
    detail: str,
    *,
    charged: Charged,
    next_action: NextAction,
    hint: str,
    status: int | None = None,
) -> GFlowError:
    """Every error of this module: the outcome is always stated, never a class default."""
    error = cls(detail, status=status, route=_ROUTE, remediation_hint=hint)
    error.title = title  # the class titles speak of Flow or of retries
    error.args = (f"{title}: {detail}",)
    error.charged = charged
    error.next_action = next_action
    error.retryable = next_action in RETRY_ACTIONS
    return error


def _transport_error(cause: httpx.HTTPError | None) -> GFlowError:
    # The type only: the text of an httpx error can quote a header.
    name = type(cause).__name__
    if isinstance(cause, _NOT_SENT):
        return _error(
            NetworkError,
            "Gemini API could not be reached",
            f"The connection failed before the request was sent ({name}).",
            charged="no",
            next_action="retry",
            hint=_RETRY_HINT,
        )
    return _error(
        TransportTimeoutError,
        "Gemini API did not answer",
        f"The connection ended after the request was sent ({name}).",
        charged="maybe",
        next_action="reconcile",
        hint=_RECONCILE_HINT,
    )


def _status_error(
    response: httpx.Response, reasons: set[str], said: str, *, continued: bool
) -> GFlowError:
    status = response.status_code
    # A continuation can be refused because the earlier image is not this key's to reuse.
    unavailable = (
        ", or the referenced earlier image is not available to this key"
        if status == 403 and continued
        else ""
    )
    if status in (401, 403) or (status == 400 and "API_KEY_INVALID" in reasons):
        return _error(
            ConfigurationError,
            "Gemini API key rejected",
            f"The Gemini API refused the key{unavailable} {said}",
            charged="no",
            next_action="fix_input",
            hint=_KEY_HINT,
            status=status,
        )
    if status == 402:
        return _error(
            ProviderCreditsError,
            "Insufficient Gemini API credits",
            f"The Gemini API refused the request over billing {said}",
            charged="no",
            next_action="fix_input",
            hint="Add credits to the Google AI Studio project of this API key.",
            status=status,
        )
    if status == 429:
        error = _error(
            RateLimitError,
            "Gemini API rate limit reached",
            f"The Gemini API refused the request {said}",
            charged="no",
            next_action="retry_after",
            hint="Wait, then run the command again, or raise the quota of this API key.",
            status=status,
        )
        cast(RateLimitError, error).retry_after = parse_retry_after(response)
        return error
    if status in (400, 404):
        return _error(
            ConfigurationError,
            "Gemini API refused the request",
            f"The request was not accepted {said}",
            charged="no",
            next_action="fix_input",
            hint="Change what the message names, then run the command again.",
            status=status,
        )
    if status in (500, 501, 502, 503):
        return _error(
            NetworkError,
            "Gemini API unavailable",
            f"The Gemini API failed {said}",
            charged="no",
            next_action="retry",
            hint="Nothing was charged. Wait a moment, then run the command again.",
            status=status,
        )
    if status in (499, 504):
        return _error(
            TransportTimeoutError,
            "Gemini API timed out",
            f"The Gemini API gave up on the request {said}",
            charged="maybe",
            next_action="reconcile",
            hint=_RECONCILE_HINT,
            status=status,
        )
    return _error(
        WireFormatError,
        "Unexpected reply from the Gemini API",
        f"The reply has no readable image {said}",
        charged="maybe",
        next_action="reconcile",
        hint=_RECONCILE_HINT,
        status=None if response.is_success else status,
    )


def _body(response: httpx.Response) -> dict[str, Any]:
    """The reply object, unwrapped from the array some errors come in; empty if unreadable."""
    try:
        data: Any = response.json()
    except (ValueError, RecursionError):  # 3.11 raises the latter on deep nesting
        return {}
    items = _list(data)
    return _dict(items[0] if items else data)


def _image(body: dict[str, Any]) -> tuple[bytes, str] | None:
    """The first image of the model's output; a ``user_input`` step holds the references.

    A block whose bytes decode as a known image format wins. Otherwise the first non-empty
    one is returned: the call is billed, so an unrecognised or undecodable payload is saved
    rather than dropped.
    """
    unrecognised: tuple[bytes, str] | None = None
    for step in map(_dict, _list(body.get("steps"))):
        if step.get("type") != "model_output":
            continue
        for block in map(_dict, _list(step.get("content"))):
            if block.get("type") != "image":
                continue
            try:
                data = base64.b64decode(_text(block.get("data")), validate=True)
            except ValueError:
                continue
            if not data:
                continue
            found = data, _text(block.get("mime_type")) or "image/jpeg"
            if extension_from_magic(data[:12]) and image_decode_error(data) is None:
                return found
            unrecognised = unrecognised or found
    return unrecognised


def _usage(body: dict[str, Any]) -> dict[str, int]:
    return {k: v for k, v in _dict(body.get("usage")).items() if type(v) is int}


def _reasons(error: dict[str, Any]) -> set[str]:
    return {_text(_dict(item).get("reason")) for item in _list(error.get("details"))}


def _dict(value: Any) -> dict[str, Any]:
    return cast("dict[str, Any]", value) if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return cast("list[Any]", value) if isinstance(value, list) else []


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""
