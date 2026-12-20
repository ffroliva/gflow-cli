"""The RFC 9457 base error, its outcome vocabulary and Problem Details shape."""

from __future__ import annotations

import warnings
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast, get_args

from gflow_cli.error_docs import cli_docs_pointer

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from gflow_cli.diagnostics import IncidentRef

#: Whether Flow may have billed the failed operation (#1201).
Charged = Literal["no", "maybe", "yes"]
#: What a caller should do next (#1201). See docs/ERRORS.md for each value's meaning.
NextAction = Literal[
    "retry", "retry_after", "wait", "reauth", "fix_input", "reconcile", "consent", "none"
]
CHARGED_VALUES: frozenset[str] = frozenset(get_args(Charged))
NEXT_ACTION_VALUES: frozenset[str] = frozenset(get_args(NextAction))
#: The actions that mean "run it again": ``retryable`` is true exactly for these.
RETRY_ACTIONS: frozenset[str] = frozenset({"retry", "retry_after"})


def outcome_members(charged: Charged, next_action: NextAction) -> dict[str, Any]:
    """``charged`` / ``next_action`` / ``retryable`` for an envelope built by hand (#1201)."""
    return {
        "charged": charged,
        "next_action": next_action,
        "retryable": next_action in RETRY_ACTIONS,
    }


def stored_remediation(problem: Mapping[str, Any] | None) -> str:
    """The next-action text of a problem envelope, new or stored before #2140.

    Rows in ``generation_queue.error_json`` written earlier carry only ``remediation_hint``.
    """
    if not problem:
        return ""
    return str(problem.get("remediation") or problem.get("remediation_hint") or "")


def with_remediation_members(problem: Mapping[str, Any]) -> dict[str, Any]:
    """A copy of a stored problem envelope that carries both remediation members (#2140).

    A task row written before the rename holds only ``remediation_hint``; the copy gains
    ``remediation`` with the same value. A row with neither member is returned unchanged.
    """
    out = dict(problem)
    text = stored_remediation(problem)
    if text:
        out["remediation"] = text
        out["remediation_hint"] = text
    return out


class ProblemDetails(TypedDict, total=False):
    """RFC 9457 Problem Details JSON shape (https://datatracker.ietf.org/doc/html/rfc9457).
    gflow extensions: `remediation_hint`, `route`, `incident`, and (#1201) `charged`,
    `next_action`, `operation_id`."""

    type: str  # required
    title: str  # required
    status: int  # optional — only the literal HTTP status of the failed call
    detail: str  # optional
    instance: str  # optional — `gflow:error:<correlation_id>`
    remediation: str  # gflow extension (#2140) — canonical name, what to do next
    remediation_hint: str  # gflow extension — deprecated alias of `remediation`, same value
    route: str  # gflow extension — sanitized route name, NOT full URL
    incident: dict[str, str]  # gflow extension — remote-safe {id, capture_status} ONLY
    charged: Charged  # gflow extension (#1201) — always present
    next_action: NextAction  # gflow extension (#1201) — always present, agrees with retryable
    operation_id: str  # gflow extension (#1201) — local job / media id, when one exists
    resets_at: str  # gflow extension (#2000) — estimated quota reset, ISO 8601
    retry_after: float  # gflow extension (#1201) — seconds, with next_action retry_after
    completed_media_ids: list[str]  # Media Flow completed or accepted before failure (#1201).
    quoted: int | None  # gflow extension — Flow's pre-submit credit quote
    max_credits: int  # gflow extension — caller's credit ceiling
    docs: str  # gflow extension (#1604) — CLI/MCP documentation pointer
    sync_report: dict[str, Any]  # gflow extension (#1815) — what a failed data sync wrote


class GFlowError(Exception):
    """Base class for all gflow domain errors. Library-wide root.

    Field shape: RFC 9457 Problem Details. Class-level (`problem_type`,
    `title`, `_default_remediation`) define stable identity per class.
    Instance-level (`detail`, `status`, `instance`, `remediation_hint`,
    `route`) populated per raise.

    `instance` is `gflow:error:<correlation_id>` (per-occurrence ID), NOT
    the failed route URL — RFC 9457 §3.5 says `instance` identifies the
    occurrence, not the endpoint. Route name lives in the `route` extension.
    """

    problem_type: str = "about:blank"
    title: str = "Error"
    _default_remediation: str = ""
    completed_media_ids: list[str]  # Set by raise sites with evidence of accepted media.
    clip_on_disk: bool  # Set when delivery failed after the download: the clip is done (#1948).
    #: Set post-raise by the incident capture boundary (diagnostics design).
    #: ``to_problem_details()`` exposes only the remote-safe {id, capture_status}
    #: projection; the local path/artifacts stay CLI-local (S21).
    incident_ref: IncidentRef | None = None
    #: #1804: result warnings a command earned before it failed (a project Flow saved under
    #: another title). Set post-raise by the command; the CLI error output carries them.
    result_warnings: list[dict[str, str]] | None = None

    #: Per-instance override of this class's ``RETRYABLE_ERRORS`` membership; ``None``
    #: keeps it. It lived on ``FlowAppError`` while that was the only producer, whose
    #: comment set the condition for promoting it: "move it up if, and only if, a second
    #: class needs it." #799 is the second — a migrated account whose composer is
    #: agent-only raises ``FlowAgentUiError``, which is in ``RETRYABLE_ERRORS`` for the
    #: labs A/B cohort that flaps, while which composer an account gets does not.
    #: ``is_retryable`` reads it by ``getattr``.
    #:
    #: **Not every subclass accepts it.** Those declaring their own ``__init__``
    #: (``RateLimitError``, ``WireFormatError``, ``BatchPartialError``,
    #: ``BatchIntegrityError``, ``ChainPartialError``, ``SyncPartialError``) do not
    #: forward it and raise ``TypeError`` — deliberately left that way rather than
    #: threaded through six constructors no raise site passes it to. The failure is
    #: LOUD, which is the property that matters: a silently dropped ``retryable=False``
    #: would hand a caller a doomed retry nobody could explain. Add it to a subclass
    #: when a raise site there actually needs it; ``test_errors_classification.py`` pins
    #: the current split so this note cannot quietly go stale.
    retryable: bool | None = None

    #: #1201 defaults. Every class in ``EXIT_CODE_MAP`` declares its own (a test
    #: enforces it); a raise site overrides them through ``__init__``. ``charged`` is
    #: ``no`` only where the class proves nothing was submitted.
    charged: Charged = "maybe"
    next_action: NextAction = "none"
    operation_id: str = ""

    #: Set on a failed page navigation before any submit, so a video chain can still
    #: report the links it already billed (#1928).
    pre_submit_navigation: bool = False

    def __init__(
        self,
        detail: str = "",
        *,
        status: int | None = None,
        instance: str | None = None,
        route: str = "",
        remediation_hint: str | None = None,
        retryable: bool | None = None,
        charged: Charged | None = None,
        next_action: NextAction | None = None,
        operation_id: str | None = None,
    ) -> None:
        message = self.title if not detail else f"{self.title}: {detail}"
        super().__init__(message)
        self.detail = detail
        self.status = status
        self.instance = instance or ""
        self.route = route
        self.retryable = retryable
        self.remediation = (
            remediation_hint if remediation_hint is not None else self._default_remediation
        )
        if charged is not None:
            self.charged = charged
        if operation_id is not None:
            self.operation_id = operation_id
        if next_action is not None:
            self.next_action = next_action
            # The explicit action decides retryability unless the site also set it.
            if retryable is None:
                self.retryable = next_action in RETRY_ACTIONS

    @property
    def remediation_hint(self) -> str:
        """Deprecated alias of :attr:`remediation` (#2140); removed in the next major release."""
        warnings.warn(
            "GFlowError.remediation_hint is deprecated; use .remediation",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.remediation

    @remediation_hint.setter
    def remediation_hint(self, value: str) -> None:
        warnings.warn(
            "GFlowError.remediation_hint is deprecated; use .remediation",
            DeprecationWarning,
            stacklevel=2,
        )
        self.remediation = value

    def resolved_next_action(self) -> NextAction:
        """``next_action``, reconciled with ``is_retryable`` at emit time.

        A raise site (or ``client.py``, after construction) may flip ``retryable``
        without naming an action; the class default then contradicts the flag. A flip
        to retryable reads ``retry``; a flip away reads ``reconcile`` when Flow may
        have billed (a post-submit timeout), else ``none``.
        """
        from gflow_cli.errors import is_retryable  # call time: gflow_cli.errors imports this module

        retryable = is_retryable(self)
        if (self.next_action in RETRY_ACTIONS) == retryable:
            return self.next_action
        if retryable:
            return "retry"
        return "none" if self.charged == "no" else "reconcile"

    def to_problem_details(self) -> ProblemDetails:
        out: ProblemDetails = {"type": self.problem_type, "title": self.title}
        if self.status is not None:
            out["status"] = self.status
        if self.detail:
            out["detail"] = self.detail
        if self.instance:
            out["instance"] = self.instance
        if self.remediation:
            # #2140: `remediation` is the canonical member (musectl's name); the old
            # `remediation_hint` stays, with the same value, until the next major release.
            out["remediation"] = self.remediation
            out["remediation_hint"] = self.remediation
        if self.route:
            out["route"] = self.route
        if (ref := self.incident_ref) is not None:
            out["incident"] = {"id": ref.id, "capture_status": ref.capture_status}
        out["charged"] = self.charged
        out["next_action"] = self.resolved_next_action()
        if self.operation_id:
            out["operation_id"] = self.operation_id
        # The media a failed run already made, set on the instance by the raise site
        # (a partial chain, a cap refusal, or Flow accepting the submit before the error).
        # isinstance, not truthiness: a MagicMock answers every getattr with a truthy mock.
        ids: object = getattr(self, "completed_media_ids", None)
        if isinstance(ids, (list, tuple)) and ids:
            out["completed_media_ids"] = [str(media_id) for media_id in cast("list[object]", ids)]
        report: object = getattr(self, "sync_report", None)
        if isinstance(report, dict) and report:  # set by `data sync` on a failed sweep
            out["sync_report"] = cast("dict[str, Any]", report)
        out["docs"] = cli_docs_pointer(self.problem_type)
        return out


_UNCHARGED_ATTR = "_gflow_uncharged"


def mark_uncharged(exc: BaseException) -> None:
    """Stamp a non-:class:`GFlowError` ``Exception`` as raised before any submit (#1968).

    Attached to the exception instance (never a contextvar), so it does not leak across async
    tasks. A library may raise one instance again (Playwright does for a closed connection),
    and the mark goes with it. Non-``Exception`` base
    exceptions (``KeyboardInterrupt``, ``SystemExit``, ``asyncio.CancelledError``) and types
    that refuse attribute writes are left untouched.
    """
    if not isinstance(exc, Exception) or isinstance(exc, GFlowError):
        return
    try:
        setattr(exc, _UNCHARGED_ATTR, True)
    except (AttributeError, TypeError):  # a type that refuses attribute writes
        pass


def clear_uncharged(exc: BaseException) -> None:
    """Remove an uncharged stamp when earlier work in the same command already billed (#1968)."""
    vars(exc).pop(_UNCHARGED_ATTR, None)


def is_marked_uncharged(exc: BaseException) -> bool:
    """True when a non-:class:`GFlowError` escaped a pre-submit or free-read region (#1968).

    Uses ``is True`` rather than truthiness so a ``MagicMock``'s child mock never tests True.
    """
    return getattr(exc, _UNCHARGED_ATTR, None) is True


class nothing_submitted:  # noqa: N801 - used as a lowercase `with` statement
    """Mark every error raised inside as ``charged="no"``: no request has left yet.

    Wrap only code that runs before the generation submit. A class default of ``maybe``
    would otherwise answer for every pre-submit raise site, telling the caller to
    reconcile a charge that cannot exist (#1320). Non-:class:`GFlowError` exceptions
    (such as a raw Playwright timeout) are stamped via :func:`mark_uncharged` so CLI,
    MCP, worker, and OpenAI HTTP boundaries report ``charged="no"`` while keeping
    ``next_action="none"`` and ``retryable=False`` (#1968). The worker's
    ``submit_attempted`` checkpoint still overrides it for a generation driven through
    Flow's UI. The exception always propagates.

    ``sent``, when given, reports whether a submit request was seen inside the region
    (a stray keystroke can submit); the override is then withheld."""

    def __init__(self, sent: Callable[[], bool] | None = None) -> None:
        self._sent = sent

    def __enter__(self) -> None:
        return None

    def __exit__(self, _type: object, exc: BaseException | None, _tb: object) -> None:
        if exc is None or (self._sent is not None and self._sent()):
            return
        if isinstance(exc, GFlowError):
            exc.charged = "no"
        elif isinstance(exc, Exception):
            mark_uncharged(exc)


class free_read:  # noqa: N801 - used as a lowercase `with` statement
    """Mark every error raised inside as a failed free read: ``charged="no"``, and
    ``retry`` where a gflow class would say ``reconcile`` (#1810).

    Wrap only a read that writes nothing, bills nothing and runs before any write or
    billed step of its command. The read helpers themselves keep the class outcome,
    because the same helpers also read back after writes and billed steps, where
    ``maybe`` / ``reconcile`` is the truth. Other actions (``reauth``, ``fix_input``,
    ``retry_after``) are kept. Non-:class:`GFlowError` exceptions are stamped via
    :func:`mark_uncharged` so boundaries report ``charged="no"`` while keeping
    ``next_action="none"`` and ``retryable=False`` (#1968). The exception always
    propagates."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, _type: object, exc: BaseException | None, _tb: object) -> None:
        if not isinstance(exc, GFlowError):
            if isinstance(exc, Exception):
                mark_uncharged(exc)
            return
        # Resolve first: with charged "no", a site's retryable=False would resolve to "none".
        reconcile = exc.resolved_next_action() == "reconcile"
        exc.charged = "no"
        if reconcile:
            exc.next_action = "retry"
            exc.retryable = True
            default = exc._default_remediation  # noqa: SLF001  # pyright: ignore[reportPrivateUsage]
            if exc.remediation == default:
                exc.remediation = _FREE_READ_RETRY_HINT


#: The class defaults speak of payloads, prompts and reconciling a charge; a failed free
#: read has none of them.
_FREE_READ_RETRY_HINT = (
    "This read writes nothing and spends no credits. Re-run the command; if it keeps "
    "failing, file a bug at https://github.com/ffroliva/gflow-cli/issues."
)
