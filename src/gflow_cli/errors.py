from __future__ import annotations

import os
from types import FunctionType

from gflow_cli._errors.auth import (
    AuthBrowserRejectedError as AuthBrowserRejectedError,
)
from gflow_cli._errors.auth import (
    AuthLoginTimeoutError,
    AuthMissingError,
    IdentityRecheckPendingError,
    SecurityError,
)
from gflow_cli._errors.auth import (
    BrowserSessionClosedError as BrowserSessionClosedError,
)
from gflow_cli._errors.base import (
    CHARGED_VALUES,
    NEXT_ACTION_VALUES,
    RETRY_ACTIONS,
    Charged,
    DownloadRefusal,
    GFlowError,
    NextAction,
    ProblemDetails,
    clear_uncharged,
    free_read,
    is_marked_uncharged,
    mark_uncharged,
    nothing_submitted,
    outcome_members,
)
from gflow_cli._errors.config import (
    BrowserEngineUnavailableError,
    BrowserSandboxUnavailableError,
    ConfigurationError,
    ModelAccessDeniedError,
    ModelModeIncompatibilityError,
    OwnerEvidence,
    ProfileAccessError,
    VideoModelSelectionError,
)
from gflow_cli._errors.config import (
    ProfileEngineDowngradeError as ProfileEngineDowngradeError,
)
from gflow_cli._errors.config import (
    ProfileLockedError as ProfileLockedError,
)
from gflow_cli._errors.flow import (
    MODEL_QUOTA_REASON_PREFIX,
    CreditCapExceededError,
    ExtendUnavailableError,
    FlowAccessUnavailableError,
    FlowAccountChooserError,
    FlowAgentUiError,
    FlowAppError,
    FlowHostMigratedError,
    MediaAttributionError,
    MediaUploadRejectedError,
    MentionIndexUnavailableError,
    ModelQuotaReachedError,
    QueueSchemaError,
    RecaptchaError,
    ReferenceNotFoundError,
    ServerCancelUnavailableError,
    TaskCancelledError,
    TaskNotFoundError,
    UiModeUnavailableError,
    UiSelectorDriftError,
    UploadConsentRequiredError,
    UpscaleUnavailableError,
    model_quota_reason,
)
from gflow_cli._errors.flow import (
    InsufficientCreditsError as InsufficientCreditsError,
)
from gflow_cli._errors.flow import (
    ProviderCreditsError as ProviderCreditsError,
)
from gflow_cli._errors.flow_api import (
    CONTENT_SAFETY_REASONS,
    IMAGE_OUTPUT_IP_FILTER_REASON,
    AisandboxAuthError,
    AuthExpiredError,
    ContentPolicyError,
    FlowApiError,
    MediaDownloadError,
    NetworkError,
    RateLimitError,
    RpcResponseUnavailableError,
    SceneConcatError,
    TransportTimeoutError,
    WafRejectionError,
    WireFormatError,
    classify_content_safety,
    content_safety_remediation,
)
from gflow_cli._errors.local import (
    BatchIntegrityError,
    BatchPartialError,
    ChainManifestError,
    ChainPartialError,
    DataIntegrityError,
    DataMigrationError,
    DataStoreError,
    FrameExtractionError,
    SvgConversionError,
    SyncPartialError,
    VideoAssemblyError,
)
from gflow_cli._errors.local import (
    VideoProcessingError as VideoProcessingError,
)


# The classes and functions live in gflow_cli._errors but keep gflow_cli.errors as their
# public identity: reprs, tracebacks, pickling and the client facade contract name it
# (#1715). Limit: inspect.getsource() on a moved class looks in this file, so it raises
# OSError or returns unrelated lines; functions are unaffected (their code names the file).
def _keep_public_identity() -> None:
    for obj in list(globals().values()):
        if isinstance(obj, type | FunctionType) and obj.__module__.startswith("gflow_cli._errors."):
            obj.__module__ = __name__


_keep_public_identity()

__all__ = [
    "BrowserSandboxUnavailableError",
    "CHARGED_VALUES",
    "CONTENT_SAFETY_REASONS",
    "EXIT_CODE_MAP",
    "IMAGE_OUTPUT_IP_FILTER_REASON",
    "MODEL_QUOTA_REASON_PREFIX",
    "model_quota_reason",
    "NEXT_ACTION_VALUES",
    "RETRYABLE_ERRORS",
    "RETRY_ACTIONS",
    "Charged",
    "DownloadRefusal",
    "NextAction",
    "AisandboxAuthError",
    "AuthExpiredError",
    "AuthLoginTimeoutError",
    "AuthMissingError",
    "BatchIntegrityError",
    "BatchPartialError",
    "BrowserEngineUnavailableError",
    "ChainManifestError",
    "ChainPartialError",
    "ConfigurationError",
    "ContentPolicyError",
    "CreditCapExceededError",
    "DataIntegrityError",
    "DataMigrationError",
    "DataStoreError",
    "ExtendUnavailableError",
    "FlowAgentUiError",
    "FlowApiError",
    "FlowAppError",
    "FlowAccessUnavailableError",
    "FlowAccountChooserError",
    "FlowHostMigratedError",
    "FrameExtractionError",
    "GFlowError",
    "IdentityRecheckPendingError",
    "MediaAttributionError",
    "MediaUploadRejectedError",
    "ReferenceNotFoundError",
    "MentionIndexUnavailableError",
    "ModelAccessDeniedError",
    "ModelModeIncompatibilityError",
    "ModelQuotaReachedError",
    "MediaDownloadError",
    "NetworkError",
    "OwnerEvidence",
    "ProblemDetails",
    "ProfileAccessError",
    "QueueSchemaError",
    "RateLimitError",
    "RecaptchaError",
    "RpcResponseUnavailableError",
    "SceneConcatError",
    "SecurityError",
    "ServerCancelUnavailableError",
    "SvgConversionError",
    "SyncPartialError",
    "TaskCancelledError",
    "TaskNotFoundError",
    "TransportTimeoutError",
    "UiModeUnavailableError",
    "UiSelectorDriftError",
    "UploadConsentRequiredError",
    "UpscaleUnavailableError",
    "VideoModelSelectionError",
    "VideoAssemblyError",
    "WafRejectionError",
    "WireFormatError",
    "active_exit_code",
    "active_exit_code_mode",
    "classify_content_safety",
    "content_safety_remediation",
    "clear_uncharged",
    "exit_code_for",
    "is_marked_uncharged",
    "is_retryable",
    "legacy_exit_code_for",
    "mark_uncharged",
    "outcome_members",
    "nothing_submitted",
    "free_read",
]


# EXIT_CODE_MAP — most-specific class FIRST per isinstance walk semantics.
# Subclasses inherit their parent's exit code if they don't have their own
# entry. New entries MUST go BEFORE their parent class in this dict.
EXIT_CODE_MAP: dict[type[GFlowError], int] = {
    ChainPartialError: 21,
    FrameExtractionError: 20,
    DataMigrationError: 16,
    DataIntegrityError: 16,
    DataStoreError: 16,
    BrowserSessionClosedError: 15,
    AuthBrowserRejectedError: 14,
    AuthLoginTimeoutError: 12,
    SecurityError: 13,
    AuthMissingError: 8,
    TransportTimeoutError: 9,
    WafRejectionError: 10,
    # UpscaleUnavailableError (issue #171): tier-gated 4K upscale 403, DISTINCT
    # from WafRejectionError's 10 even though both are HTTP 403. Direct GFlowError
    # subclass, so unconstrained by the ordering invariant.
    UpscaleUnavailableError: 22,
    # ServerCancelUnavailableError (#1198): shares 22, "capability unavailable, do not
    # retry"; the #1202 stable core keeps 22 as is. Direct GFlowError subclass.
    ServerCancelUnavailableError: 22,
    ExtendUnavailableError: 35,
    # UiSelectorDriftError (issue #183): Flow UI changed, selector probe failed.
    # Direct GFlowError subclass; exit 23 lets scripts distinguish "UI drifted"
    # from generic error (1) without parsing stderr.
    UiSelectorDriftError: 23,
    InsufficientCreditsError: 37,
    CreditCapExceededError: 45,
    # ModelModeIncompatibilityError + VideoModelSelectionError BEFORE
    # ConfigurationError (their parent) so the isinstance walk lands on 17/18,
    # not 11. Per [[exit-code-map-ordering-invariant-test-pitfall]].
    ModelModeIncompatibilityError: 17,
    VideoModelSelectionError: 18,
    # BrowserEngineUnavailableError (Patchright engine opt-in): BEFORE
    # ConfigurationError (its parent) so the isinstance walk lands on 24, not 11.
    BrowserEngineUnavailableError: 24,
    FlowAgentUiError: 25,
    FlowAppError: 31,
    # FlowHostMigratedError (#639): Flow served the migrated
    # flow.google.com frontend for a request not ported to it yet. Direct
    # GFlowError subclass; exit 36 lets scripts distinguish "wrong Flow
    # frontend" (per-account, not retryable) from genuine selector drift
    # (23), which it used to masquerade as.
    FlowHostMigratedError: 36,
    # FlowAccountChooserError: Google Flow landed on account chooser
    # and the recorded account row could not be selected automatically.
    # Direct GFlowError subclass; exit 38 distinguishes account chooser stall
    # from generic errors (1) without parsing stderr.
    FlowAccountChooserError: 38,
    # FlowAccessUnavailableError: Flow rendered its unavailable screen — this
    # account has no Flow entitlement. Exit 39 rather than 3/8 (auth) because a
    # re-login cannot fix it, and rather than 23 because nothing drifted: the
    # app loaded and routed to a component built for exactly this state.
    FlowAccessUnavailableError: 39,
    # UiModeUnavailableError (issue #299): a command's required arm (--ui-mode /
    # inferred) couldn't be reached after a best-effort switch. Direct GFlowError
    # subclass — retryable policy abort, distinct from FlowAgentUiError (25).
    UiModeUnavailableError: 28,
    # MediaAttributionError (issue #281): generated media could not be
    # reliably attributed (agentic DOM-scrape ambiguity, or a downstream
    # already-recorded check). Direct GFlowError subclass; exit 26 lets
    # scripts distinguish "wrong/ambiguous media" from a generic error (1).
    MediaAttributionError: 26,
    # MediaUploadRejectedError (issue #287): Flow's upload endpoint refused the
    # input file (uploadImage 4xx). Direct GFlowError subclass; exit 27 lets
    # scripts branch on "re-encode the input image" vs generic error (1).
    # UploadConsentRequiredError (#1496): the upload met Flow's one-time rights
    # confirmation. A MediaUploadRejectedError subclass, so it must stay above the
    # parent's row: exit 46 tells "ask the account owner" from "fix your file" (27).
    UploadConsentRequiredError: 46,
    # ModelQuotaReachedError (#1999): Flow's per-model daily limit is used up. Direct
    # GFlowError subclass; exit 47 tells "wait for the reset, nothing was charged" from a
    # network failure (6) that may have billed.
    ModelQuotaReachedError: 47,
    MediaUploadRejectedError: 27,
    # ReferenceNotFoundError (#493 recon): a reference name identified an asset the
    # project picker does not offer. Direct GFlowError subclass; exit 32 lets scripts
    # distinguish "that name is not in the picker" from a UI drift error (23),
    # which is what this previously masqueraded as via a raw TimeoutError.
    ReferenceNotFoundError: 32,
    # MentionIndexUnavailableError: an @mention was present but the catalog
    # source needed to resolve it (character or media) failed to load.
    # Direct GFlowError subclass; exit 29 lets scripts distinguish "the
    # catalog is unreachable" from an unknown-mention ConfigurationError (11).
    MentionIndexUnavailableError: 29,
    # QueueSchemaError (Task C2): a worker-queue payload's schema_version is
    # unknown, or its fields fail validation against the typed request DTOs.
    # Direct GFlowError subclass; exit 30 lets scripts distinguish "the queue
    # row is malformed/from an incompatible version" from generic error (1).
    QueueSchemaError: 30,
    # SyncPartialError (#543): `gflow data sync --names` wrote some projects
    # but not all. Direct GFlowError subclass; exit 34 lets scripts distinguish
    # "partially synced, just re-run" from generic error (1).
    SyncPartialError: 34,
    ConfigurationError: 11,
    AuthExpiredError: 3,
    RateLimitError: 4,
    ContentPolicyError: 5,
    NetworkError: 6,
    WireFormatError: 7,
    SceneConcatError: 19,
    # FlowApiError omitted — falls through to default 1
}

#: Mapping from legacy exit codes (4-9) to the stable exit-code core (mode 2, #1202).
#: Codes 0, 1, 2, 3, 130 and 10-39 are unchanged.
#: Code 4 is reserved for "accepted, still running" (emitted by nothing in release N).
#: Codes 5-9 are reserved. Codes 40-63 are the range for specific causes.
_CORE_V2_EXIT_CODES: dict[int, int] = {
    4: 40,  # RateLimitError
    5: 41,  # ContentPolicyError
    6: 42,  # NetworkError
    7: 43,  # WireFormatError
    8: 3,  # AuthMissingError (AuthExpiredError is already 3)
    9: 44,  # TransportTimeoutError
}


def active_exit_code_mode() -> int:
    """2 when ``GFLOW_CLI_EXIT_CODES=2`` (environment or ``.env``), else 1 (#1202)."""
    try:
        from gflow_cli.config import get_settings  # lazy: config must not import errors early

        value = get_settings().exit_codes
    except Exception:  # noqa: BLE001 - a broken config must never break the error path
        value = os.environ.get("GFLOW_CLI_EXIT_CODES")
    return 2 if (value or "").strip() == "2" else 1


def active_exit_code(legacy: int) -> int:
    """The legacy code *legacy* translated to the active mode (#1202)."""
    return _CORE_V2_EXIT_CODES.get(legacy, legacy) if active_exit_code_mode() == 2 else legacy


def legacy_exit_code_for(exc: GFlowError) -> int:
    """Return the legacy exit code for *exc* via isinstance-walk on ``EXIT_CODE_MAP``.

    Iteration order matters: subclasses inherit the parent class's code only
    if they don't have their own entry, and the dict is ordered
    most-specific-first.
    """
    for cls, code in EXIT_CODE_MAP.items():
        if isinstance(exc, cls):
            return code
    return 1


def exit_code_for(exc: GFlowError) -> int:
    """Return the process exit code for *exc* in the active mode (#1202)."""
    return active_exit_code(legacy_exit_code_for(exc))


# Transient failures the caller can retry without operator intervention — WAF
# bounce, rate-limit/quota, transport timeout, network blip, a dropped browser
# session, a Flow web-app crash (31), or an agentic-cohort flap (25). Everything
# else (auth/content-policy/config/security) is terminal: retrying the identical
# request will fail the same way. Single source of truth for the CLI --json, MCP,
# and worker error envelopes — never fork a private copy of this list.
RETRYABLE_ERRORS: tuple[type[GFlowError], ...] = (
    WafRejectionError,
    RateLimitError,
    TransportTimeoutError,
    NetworkError,
    BrowserSessionClosedError,
    FlowAppError,
    FlowAgentUiError,
    # #639 is deliberately NOT here. FlowHostMigratedError used to be listed on
    # the belief that the migration "flaps per page load"; it is a server-assigned
    # per-account boolean (5/5, 7/7 measured 2026-09-04), so a retry into it is
    # a doomed attempt. Exit 36 stays; the machine flag no longer invites the loop.
    # #299: the cohort is server-assigned per page load and flaps — the
    # documented remediation for exit 28 IS "retry"; the machine flag must
    # agree with the docs.
    UiModeUnavailableError,
    # #543: sync is idempotent — the documented remediation for exit 34 IS
    # "re-run"; the machine flag must agree with the docs.
    SyncPartialError,
)


def is_retryable(exc: GFlowError) -> bool:
    """Shared retry classification consumed by every machine-readable error surface.

    The class answer (``RETRYABLE_ERRORS``) unless the raise site overrode it — see
    ``GFlowError.retryable``.

    ``isinstance(..., bool)`` rather than a truthiness test, deliberately: a
    ``MagicMock`` answers every ``getattr`` with a truthy child mock, so
    ``if override is not None`` would silently report **every** mocked error as
    retryable and no assertion in the suite would notice
    (memory ``magicmock-truthy-getattr-silences-guards``).
    """
    override = getattr(exc, "retryable", None)
    if isinstance(override, bool):
        return override
    return isinstance(exc, RETRYABLE_ERRORS)
