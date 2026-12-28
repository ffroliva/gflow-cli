"""Errors from Flow's wire: HTTP and RPC failures, auth expiry, rate limits, timeouts."""

from __future__ import annotations

import json
from typing import Any, cast

from gflow_cli._errors.base import Charged, GFlowError, NextAction, ProblemDetails


class FlowApiError(GFlowError):
    """Parent of all API-related errors. Retained as a named parent class so
    `except FlowApiError` continues to catch typed subclasses below.

    Constructor accepts BOTH the legacy 3-arg form (Phase 3 callers) AND
    the new GFlowError-style kwargs.

    Legacy form: ``FlowApiError(status: int, body: str, *, route: str = "")``
    The ``body`` argument MUST be pre-redacted via ``_redact_for_log`` before
    construction (mandate per security review). It is truncated to 200
    chars and incorporated into ``detail``.
    """

    problem_type = "https://gflow-cli.dev/errors/api-error"
    charged = "maybe"
    next_action = "none"
    title = "Flow API error"
    _default_remediation = (
        "Check request parameters and network connection, then retry the API call."
    )

    def __init__(self, *args: Any, code: int | None = None, **kwargs: Any) -> None:
        self.code = code
        # `bool` is a subclass of `int`, so `isinstance(True, int)` is True.
        # Exclude bools explicitly so an accidental FlowApiError(True, ...) takes
        # the new-style path (and surfaces as a TypeError downstream) instead of
        # silently being treated as legacy with status=1.
        if args and isinstance(args[0], int) and not isinstance(args[0], bool):
            # Not at module level: gflow_cli.redaction imports the data layer, which imports this.
            from gflow_cli.redaction import redact_sensitive_text

            status = args[0]
            body = args[1] if len(args) > 1 else ""
            route_kw = kwargs.pop("route", "")
            super().__init__(
                f"HTTP {status}: {redact_sensitive_text(body)[:200]}",
                status=status,
                instance=kwargs.pop("instance", None),
                route=route_kw,
                remediation_hint=kwargs.pop("remediation_hint", None),
                remediation=kwargs.pop("remediation", None),
                # Forwarded like its siblings above. This branch pops named kwargs one
                # by one, so an unlisted one is dropped in silence — and since
                # `retryable` moved onto the base it now LOOKS accepted here while
                # doing nothing (council D1). No caller passes it today; the cost of
                # it being wrong later is a doomed retry nobody can explain.
                retryable=kwargs.pop("retryable", None),
                charged=kwargs.pop("charged", None),
                next_action=kwargs.pop("next_action", None),
                operation_id=kwargs.pop("operation_id", None),
            )
            self.body = body
        else:
            super().__init__(*args, **kwargs)
            self.body = ""


class AuthExpiredError(FlowApiError):
    problem_type = "https://gflow-cli.dev/errors/auth-expired"
    charged = "maybe"
    next_action = "reauth"
    title = "Authentication expired"
    _default_remediation = "Run `gflow auth login --profile <name>` to refresh the session."


class AisandboxAuthError(AuthExpiredError):
    """The aisandbox-pa access token could not be obtained, or was refused.

    Distinct from the generic AuthExpiredError so callers (and the scene
    feature) can catch the aisandbox-specific auth failure, while still
    mapping to exit code 3 via the EXIT_CODE_MAP isinstance walk (no own
    entry needed — it inherits AuthExpiredError's code).

    #803: this used to be documented and remediated as a SAPISID failure. No
    route that raises it reads SAPISID — the credential is a Bearer token
    minted by labs' `/fx/api/auth/session`, and SAPISID's only role is getting
    that session to answer at all. So a SAPISID remediation names a credential
    that is, by the time we are here, demonstrably working. Prefer an explicit
    ``remediation_hint`` at each raise site; the default below has to stay true
    on every route that can reach it.
    """

    problem_type = "https://gflow-cli.dev/errors/aisandbox-auth"
    charged = "maybe"
    next_action = "reauth"
    title = "aisandbox-pa authentication failed"
    _default_remediation = (
        "Flow's session did not yield an API token that aisandbox-pa accepted. "
        "If Flow serves this account from flow.google.com, re-authenticating will "
        "not help — that host mints no such token. Otherwise re-run `gflow auth "
        "login --profile <name>` and retry. See issue #803."
    )


IMAGE_OUTPUT_IP_FILTER_REASON = "PUBLIC_ERROR_IMAGE_OUTPUT_IP_FILTER"

CONTENT_SAFETY_REASONS: frozenset[str] = frozenset(
    {
        "PUBLIC_ERROR_UNSAFE_GENERATION",
        "PUBLIC_ERROR_UNSAFE_CONTENT",
        "PUBLIC_ERROR_UNSAFE_FACE",
        "PUBLIC_ERROR_UNSAFE_IDENTITY",
        IMAGE_OUTPUT_IP_FILTER_REASON,
    }
)
"""Flow's content-safety ``details[].reason`` values on an HTTP 400 or RPC error frame.

Lives here, next to :class:`ContentPolicyError` whose docstring documents the
wire shape, because the error modules are leaves: ``api.client``,
``api.transports.*`` and ``diagnostics`` can all import it, and none of them can
import each other (``client`` imports ``transports``; ``diagnostics`` must stay
leaf-level because ``FlowApiClient`` owns the ``IncidentRecorder``). Before #528
this set was maintained in three places and the transports had no copy at all.
"""


def content_safety_remediation(reason: str | None) -> str | None:
    """Return a reason-specific remediation hint when the generic policy hint is misleading."""
    if reason == IMAGE_OUTPUT_IP_FILTER_REASON:
        return (
            "Flow filtered the generated image because its output matched protected "
            f"intellectual property ({IMAGE_OUTPUT_IP_FILTER_REASON}). Describe a different, "
            "non-copyrighted subject and avoid recognizable characters, logos, or trademarks."
        )
    return None


def classify_content_safety(body: object) -> str | None:
    """Return Flow's content-safety ``reason``, or ``None`` if the body has none.

    Accepts either the raw response text (what ``api.client`` holds) or an
    already-parsed dict (what the ``ui_automation`` response listener stores),
    so both callers share one implementation.

    Flow's HTTP 400 error shape::

        {"error": {"code": 400, "message": "...", "status": "INVALID_ARGUMENT",
                   "details": [{"reason": "PUBLIC_ERROR_UNSAFE_GENERATION"}]}}
    """
    parsed: object = body
    if isinstance(parsed, str):
        try:
            parsed = json.loads(parsed)
        except (json.JSONDecodeError, ValueError):
            return None
    if not isinstance(parsed, dict):
        return None
    error_obj = cast("dict[str, Any]", parsed).get("error")
    if not isinstance(error_obj, dict):
        return None
    details = cast("dict[str, Any]", error_obj).get("details")
    if not isinstance(details, list):
        return None
    for item in cast("list[Any]", details):
        if isinstance(item, dict):
            reason = cast("dict[str, Any]", item).get("reason", "")
            if reason in CONTENT_SAFETY_REASONS:
                return cast("str", reason)
    return None


class RateLimitError(FlowApiError):
    problem_type = "https://gflow-cli.dev/errors/rate-limit"
    charged = "no"
    next_action = "retry_after"
    title = "Rate limit or quota hit"
    _default_remediation = (
        "Daily or per-minute model quota reached; retry with a different model or "
        "wait for quota reset"
    )

    retry_after: float | None = None

    def __init__(
        self,
        detail: str = "",
        *,
        status: int | None = None,
        instance: str | None = None,
        route: str = "",
        remediation_hint: str | None = None,
        retry_after: float | None = None,
        charged: Charged | None = None,
    ) -> None:
        super().__init__(
            detail,
            status=status,
            instance=instance,
            route=route,
            remediation_hint=remediation_hint,
            charged=charged,
        )
        self.retry_after = retry_after

    def to_problem_details(self) -> ProblemDetails:
        pd = super().to_problem_details()
        if self.retry_after is not None and self.resolved_next_action() == "retry_after":
            pd["retry_after"] = self.retry_after
        return pd


class ContentPolicyError(FlowApiError):
    """Flow rejected the request under its content policy.

    Two known raise sites:

    1. **HTTP 200 with empty ``media[]``** — the classic content-safety path
       (``_common.py``). ``status`` is omitted from ``to_problem_details()``
       per RFC 9457 — 200 conflates with success. The literal upstream
       status (200) is recorded only via the ``error_raised`` log event as
       an ``upstream_status`` extension (see observability.py).

    2. **HTTP 400 with a content-safety reason** — ``_raise_for_non_retryable``
       in ``client.py``. The body carries ``details[].reason`` =
       ``PUBLIC_ERROR_UNSAFE_GENERATION`` (or ``_CONTENT``,
       ``_FACE``, ``_IDENTITY``, or the image IP filter
       ``PUBLIC_ERROR_IMAGE_OUTPUT_IP_FILTER``). ``status=400`` is set on the exception
       but stripped from ``to_problem_details()`` per the same RFC 9457
       contract.

    Enforcement is at the class level (overrides ``to_problem_details``) —
    relying on callers to omit ``status=`` would silently break the RFC 9457
    contract the first time someone added it for symmetry with other error
    classes.
    """

    problem_type = "https://gflow-cli.dev/errors/content-policy"
    charged = "maybe"
    next_action = "fix_input"
    title = "Content policy rejection"
    _default_remediation = "Reduce prompt text or describe <= 1 person per scene"

    def to_problem_details(self) -> ProblemDetails:
        pd = super().to_problem_details()
        # RFC 9457 contract: an error must not carry a 2xx status.
        pd.pop("status", None)
        return pd


class NetworkError(FlowApiError):
    problem_type = "https://gflow-cli.dev/errors/network"
    charged = "maybe"
    next_action = "retry"
    title = "Network failure persisted across retries"
    _default_remediation = "Check connectivity and try again."


class MediaDownloadError(NetworkError):
    """The signed-media GET failed AFTER Flow reported the generation done (#896).

    Raised by ``get_signed_media`` and by the clip writer when storing the bytes fails
    (#1003), so catching it means the clip exists and was billed — the recorder uses it
    to mark the asset generated instead of leaving it ``pending`` forever. Exits 6 like
    its parent.
    """

    problem_type = "https://gflow-cli.dev/errors/media-download"
    charged = "no"
    next_action = "retry"
    title = "Generated media could not be downloaded"

    def __init__(self, *args: Any, media_id: str = "", **kwargs: Any) -> None:
        if kwargs.get("retryable") is False:
            # #941: every site that turns the retry off is a finished, billed clip, so a
            # re-run bills again; the follow-up is the free recovery by media id (#1201).
            kwargs.setdefault("charged", "yes")
            kwargs.setdefault("next_action", "reconcile")
        kwargs.setdefault("operation_id", media_id)
        super().__init__(*args, **kwargs)
        self.media_id = media_id


class WireFormatError(FlowApiError):
    """Carries discovery fields so ``grep error_class=WireFormatError`` in
    structured logs reveals what was unexpected, enabling new error class
    proposals. Discovery payload set at raise site via the ``discovery=`` kwarg."""

    problem_type = "https://gflow-cli.dev/errors/wire-format"
    charged = "maybe"
    next_action = "reconcile"
    title = "Unexpected response shape from Flow"
    _default_remediation = (
        "Check request payload parameters or retry with a simpler prompt text. "
        "File a bug at https://github.com/ffroliva/gflow-cli/issues with the "
        "discovery payload above."
    )

    def __init__(
        self,
        detail: str = "",
        *,
        status: int | None = None,
        instance: str | None = None,
        route: str = "",
        remediation_hint: str | None = None,
        discovery: dict[str, Any] | None = None,
        charged: Charged | None = None,
        next_action: NextAction | None = None,
    ) -> None:
        super().__init__(
            detail,
            status=status,
            instance=instance,
            route=route,
            remediation_hint=remediation_hint,
            charged=charged,
            next_action=next_action,
        )
        self.discovery = discovery or {}


class RpcResponseUnavailableError(WireFormatError):
    """A write was sent but its outcome was never seen: the reply body was unreadable,
    or no reply arrived before the ceiling (#1037).

    The write may already have committed; callers must recover by readback,
    never infer failure or automatically submit the write again.
    """

    problem_type = "https://gflow-cli.dev/errors/rpc-response-unavailable"
    charged = "maybe"
    next_action = "reconcile"
    title = "Flow write outcome unknown"
    _default_remediation = (
        "The outcome is unknown: Flow may have saved this write. Open the project on "
        "flow.google.com and check its title or the uploaded file before re-running. "
        "Do not resubmit blindly, or you may get a duplicate project or upload."
    )


class SceneConcatError(FlowApiError):
    """Raised when Flow's server-side scene concatenation job FAILS.

    Distinct from a poll timeout (which raises ``TransportTimeoutError``, exit 9):
    this is a terminal ``MEDIA_GENERATION_STATUS_FAILED`` / unexpected status from
    ``runVideoFxCheckConcatenationStatus`` (or an undecodable / non-MP4 payload).
    The error detail is built from the ``status`` ONLY — never the ~20MB inline
    ``encodedVideo``.
    """

    problem_type = "https://gflow-cli.dev/errors/scene-concat"
    charged = "no"
    next_action = "fix_input"
    title = "Scene concatenation failed"
    _default_remediation = "Ensure video clip dimensions and codecs match before concatenation"


class TransportTimeoutError(GFlowError):
    """Raised when a single API call or page wait exceeds its deadline (named in ``detail``)."""

    problem_type = "https://gflow-cli.dev/errors/transport-timeout"
    charged = "maybe"
    next_action = "retry"
    title = "Transport strategy timed out"
    _default_remediation = (
        "A single API call exceeded its deadline (the detail names it). "
        "Check connectivity or reduce request complexity."
    )


class WafRejectionError(GFlowError):
    """Raised on HTTP 403 from Flow API; likely WAF / browser-fingerprint mismatch."""

    problem_type = "https://gflow-cli.dev/errors/waf-rejection"
    charged = "maybe"
    next_action = "retry"
    title = "WAF rejection (HTTP 403)"
    _default_remediation = (
        "Flow returned 403; the request was blocked by a WAF or fingerprint check. "
        "Re-authenticate or rotate the transport profile."
    )
