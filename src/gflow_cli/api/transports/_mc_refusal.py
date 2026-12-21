"""The typed refusal a flow.google.com submit reply states, shared by every submit path."""

from __future__ import annotations

import structlog

from gflow_cli.api.refusal import unusual_activity_refusal
from gflow_cli.api.submit_policy import (
    RefusedNotBilled,
    classify_reply,
    has_generation_record,
    model_access_refusal,
)
from gflow_cli.api.transports._mc_common import DIRECT_COMMAND_SUBMIT_RPC
from gflow_cli.api.transports.batchexecute import UNUSUAL_ACTIVITY_REASON, rpc_errors
from gflow_cli.errors import (
    CONTENT_SAFETY_REASONS,
    ContentPolicyError,
    ModelAccessDeniedError,
    ModelQuotaReachedError,
    WafRejectionError,
    content_safety_remediation,
    model_quota_reason,
)

log = structlog.get_logger(__name__)


def _unusual_activity_submit(
    text: str, rpcid: str, code: int | None, route: str
) -> WafRejectionError | ContentPolicyError | ModelQuotaReachedError | ModelAccessDeniedError:
    """The direct path's rule: one refusal frame and no generation record is not billed
    (spike 2026-09-27, #1548); anything else may have been."""
    try:
        outcome = classify_reply(rpcid, 200, text)
    except (ContentPolicyError, ModelQuotaReachedError, ModelAccessDeniedError) as exc:
        # A typed refusal beside the unusual-activity reason is more specific.
        return exc
    billed = rpcid == DIRECT_COMMAND_SUBMIT_RPC or not isinstance(outcome, RefusedNotBilled)
    return unusual_activity_refusal(
        f"Flow refused the submit: {UNUSUAL_ACTIVITY_REASON} (gRPC {code})",
        route=route,
        charged="maybe" if billed else "no",
        next_action="reconcile" if billed else "wait",
    )


def _submit_refusal(  # pyright: ignore[reportUnusedFunction] - the submit paths import it
    text: str, rpcids: tuple[str, ...], *, generation_record_exempts: bool = True
) -> (
    WafRejectionError | ContentPolicyError | ModelQuotaReachedError | ModelAccessDeniedError | None
):
    """The typed refusal a submit reply states on the wire, or ``None``.

    flow.google.com refuses a submit with HTTP 200 and an error envelope whose payload
    is null, so ``parse_frames`` sees nothing and the run used to end as a video
    timeout or an image "no frame" wire fault, while the grid showed "We noticed some
    unusual activity". Measured 2026-09-27 (spike
    2026-09-27-migrated-refusal-is-on-the-wire). Only REASONS decide: a bare status
    is not a refusal, since the #723 entity submit Flow queued and ran replies ``[5]``.
    """
    for err in rpc_errors(text):
        if err.rpcid not in rpcids:
            continue
        route = f"batchexecute:{err.rpcid}"
        if err.reasons:
            log.info("migrated.submit_refused", rpc=err.rpcid, code=err.code, reasons=err.reasons)
        if UNUSUAL_ACTIVITY_REASON in err.reasons:
            return _unusual_activity_submit(text, err.rpcid, err.code, route)
        quota = model_quota_reason(err.reasons)
        # #1999: only a submit record can suppress these; status refusals always apply.
        exempt = generation_record_exempts and has_generation_record(text, err.rpcid)
        if quota is not None and not exempt:
            return ModelQuotaReachedError(
                detail=f"Flow refused the submit: {quota} (gRPC {err.code})", route=route
            )
        denied = model_access_refusal([err])
        if denied is not None and not exempt:
            return denied
        # Same reason set the REST path maps to ContentPolicyError. Not yet observed on
        # this host; the class default (exit 5, not retryable) is the REST path's answer.
        safety = next((r for r in err.reasons if r in CONTENT_SAFETY_REASONS), None)
        if safety is not None:
            return ContentPolicyError(
                detail=f"Flow refused the submit: {safety} (gRPC {err.code})",
                route=route,
                remediation_hint=content_safety_remediation(safety),
            )
    return None
