"""Typed errors for Flow's ``PUBLIC_ERROR_UNUSUAL_ACTIVITY`` refusal (#1545, #1563).

Every raise site for this refusal builds its error here, so exit code (10), ``charged`` and
``next_action`` agree across the submit, retry and upscale paths, and every hint names the
same cooldown. The final retry refusal adds its own note about the two attempts.
``retry_after`` is never set: no cooldown has been measured, so none is promised.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, TypedDict

import structlog

from gflow_cli.api.transports.batchexecute import UNUSUAL_ACTIVITY_REASON
from gflow_cli.errors import WafRejectionError

if TYPE_CHECKING:
    from gflow_cli.errors import Charged, GFlowError, NextAction

__all__ = [
    "UpscaleFailureOutcome",
    "unusual_activity_refusal",
    "upscale_cost_note",
    "upscale_failure_outcome",
    "upscale_refusal",
    "waf_refusal_final",
]

log = structlog.get_logger(__name__)

_COOLDOWN = "the 30-60 minute cooldown described in docs/ACCOUNT_SAFETY.md"
#: Upscales whose export was measured to spend no credits: 1080p video (2026-10-07,
#: 2026-11-27), 720p video and the 270p GIF (2026-11-29, #1574), 2K image (e2e suite). Any
#: other scale is ``maybe`` until measured.
_FREE_UPSCALES = frozenset({"1080p", "720p", "270p", "2k"})
#: Scales that may bill on click: 4K (video and image) and 8K (image); never auto-rerun.
_BILLED_UPSCALES = frozenset({"4k", "8k"})
#: The status poll runs only after Flow accepted the export, so a refusal there may follow
#: a billed request.
_AFTER_ACCEPT_RPCS = frozenset({"jwpduf"})


def _hint(charged: Charged, next_action: NextAction) -> str:
    if next_action == "reconcile":
        return (
            "Flow refused this request as unusual activity, but it may already have accepted "
            "and billed it. Check your Flow project and credit balance before running it "
            f"again, and wait for {_COOLDOWN}."
        )
    if charged == "no":
        return (
            "Flow's bot check refused this request as unusual activity; the input is not the "
            f"cause and nothing was charged. Wait for {_COOLDOWN} before running it again."
        )
    return (
        "Flow's bot check refused this request as unusual activity; whether this request "
        f"spends credits has not been measured. Wait for {_COOLDOWN} before running it again."
    )


def restate_hint(error: GFlowError) -> None:
    """Replace an unusual-activity "nothing was charged" hint once the charge is unknown."""
    if error.charged != "no" and error.remediation_hint == _hint("no", "wait"):
        error.remediation_hint = _hint(error.charged, "reconcile")


def quota_restate_hint(error: GFlowError) -> None:
    """Replace the possibly-billed unusual-activity hint (see ``restate_hint``) when the
    attempt spends image quota only."""
    if error.remediation_hint == _hint("maybe", "reconcile"):
        error.remediation_hint = (
            "Flow's bot check refused a step as unusual activity, so this attempt may have "
            f"spent image quota (no credits). Wait for {_COOLDOWN} before running again."
        )


def unusual_activity_refusal(
    detail: str,
    *,
    route: str,
    charged: Charged,
    next_action: NextAction,
) -> WafRejectionError:
    """A not-retryable refusal whose hint states what ``charged`` and ``next_action`` say."""
    return WafRejectionError(
        detail=detail,
        route=route,
        remediation_hint=_hint(charged, next_action),
        charged=charged,
        next_action=next_action,
    )


def upscale_refusal(*, rpcid: str, code: int | None, scale: str) -> WafRejectionError:
    """The refusal of an upscale or export RPC at ``scale`` (``1080p``, ``4k``, ``2k``, ...).

    A free scale (1080p, 720p, 270p, 2K) reads ``no`` / ``wait``; an unmeasured one ``maybe`` /
    ``wait``; 4K and 8K (a 4K video bills on click; 4K and 8K image billing was measured once at 0
    credits and is still treated the same) and the post-accept status poll read ``maybe`` /
    ``reconcile``.
    """
    scale = scale.strip().lower()
    charged: Charged
    next_action: NextAction
    if scale in _BILLED_UPSCALES or rpcid in _AFTER_ACCEPT_RPCS:
        charged, next_action = "maybe", "reconcile"
    elif scale in _FREE_UPSCALES:
        charged, next_action = "no", "wait"
    else:
        charged, next_action = "maybe", "wait"
    log.warning("upscale.refused", rpc=rpcid, scale=scale, charged=charged)
    return unusual_activity_refusal(
        f"Flow refused the {scale} upscale RPC {rpcid}: {UNUSUAL_ACTIVITY_REASON} (gRPC {code})",
        route=f"batchexecute:{rpcid}",
        charged=charged,
        next_action=next_action,
    )


class UpscaleFailureOutcome(TypedDict, total=False):
    """The ``charged`` / ``next_action`` overrides for an upscale failure; ``retryable``
    follows ``next_action``."""

    charged: Charged
    next_action: NextAction


def upscale_failure_outcome(scale: str) -> UpscaleFailureOutcome:
    """The outcome of an upscale that timed out or returned the wrong bytes after its click.

    A free scale (1080p, 720p and 270p video, 2K image) is a free retry: ``no`` / ``retry``.
    4K and 8K may have billed (a 4K video bills on click; 4K and 8K image billing was measured
    once at 0 credits and is still treated the same): ``maybe`` / ``reconcile``, never retried.
    Any other scale keeps its error class's own outcome (#1571).
    """
    scale = scale.strip().lower()
    if scale in _FREE_UPSCALES:
        return {"charged": "no", "next_action": "retry"}
    if scale in _BILLED_UPSCALES:
        return {"charged": "maybe", "next_action": "reconcile"}
    return {}


def upscale_cost_note(scale: str) -> str:
    """What re-running an upscale at ``scale`` costs, for a remediation hint."""
    scale = scale.strip().lower()
    if scale in _FREE_UPSCALES:
        return "it spends no credits"
    if scale in _BILLED_UPSCALES:
        return (
            "check your Flow project and credit balance first "
            f"(a {scale.upper()} upscale may spend credits)"
        )
    return f"whether a {scale} export spends credits has not been measured"


def waf_refusal_final(*, reason: str = "UNUSUAL_ACTIVITY") -> WafRejectionError:
    """Terminal refusal error when both submit attempts are refused by Flow (#1545 / Task 8).

    Tells callers and agents not to retry into a refusal window (charged="no",
    retryable=False, next_action="wait"). The remediation notes that both attempts
    were refused and nothing was charged, names `--browser-visibility headed`, and
    points to the 30-60 minute cooldown in docs/ACCOUNT_SAFETY.md. A relaunch that fails
    between the attempts is ``RelaunchFailed``, not this error.
    """
    remediation = (
        "Both attempts were refused and nothing was charged. "
        "Wait for the 30-60 minute cooldown described in docs/ACCOUNT_SAFETY.md "
        "before trying again, or retry with --browser-visibility headed."
    )
    detail = "Flow refused 2 submit attempts" + (f": {reason}" if reason else "")
    return WafRejectionError(
        detail,
        remediation_hint=remediation,
        retryable=False,
        charged="no",
        next_action="wait",
    )
