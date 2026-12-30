"""Errors from Flow's app and UI surfaces, credits, cancellation and the job queue."""

from __future__ import annotations

from typing import Any

from gflow_cli._errors.base import Charged, GFlowError, NextAction, ProblemDetails


class UpscaleUnavailableError(GFlowError):
    """Raised when an upscale target resolution is unavailable for the account
    (issue #171; shared by the image and video upscale paths, #966).

    The canonical case: a non-Ultra (e.g. Pro) account requests ``--scale 4k``.
    Flow's ``upsampleImage`` endpoint returns HTTP 403 for the tier gate, which is
    indistinguishable on the wire from a WAF/fingerprint 403. The transport
    disambiguates by context (the request was a 4K upscale, the session is valid,
    reCAPTCHA was accepted) and raises THIS error rather than ``WafRejectionError``.

    Exit code 22 (not WAF's 10) so scripted callers can branch on "upgrade your
    subscription" versus "the request was blocked / rotate profile". 22 is shared with
    :class:`ServerCancelUnavailableError` (#1198); branch on the ``type`` URI to tell
    them apart.
    The caller MUST NOT auto-retry a tier 403 — retrying only inflates per-profile
    WAF heat without ever succeeding.
    """

    problem_type = "https://gflow-cli.dev/errors/upscale-unavailable"
    charged = "no"
    next_action = "none"
    title = "Upscale unavailable for this account"
    _default_remediation = (
        "This upscale resolution is not available on your account. 4K and 8K upscaling "
        "require a Flow Ultra subscription — use --scale 2k, or upgrade your plan. "
        "If you just upgraded, re-run `gflow auth login --profile <name>` to refresh "
        "the session."
    )


class ExtendUnavailableError(GFlowError):
    """Raised when no Veo *extend* model is orderable for this account/aspect.

    Flow's extend family is tier-gated: `veo_3_1_extend_*_ultra` is
    ``SERVICE_TIER_ADVANCED``-only, the un-suffixed variants serve
    INTERMEDIATE/ENTRY, and every entry carries a per-tier ``creditMapping`` whose
    cost reads ``"UNAVAILABLE"`` where the account cannot order it. There is also
    no SQUARE key in either family. So "which model?" has no static answer — it is
    resolved per run from ``flow.projectInitialData``.

    This error means that resolution found nothing: an unsupported aspect, a
    cohort without the extend capability, or a tier whose every candidate reads
    ``UNAVAILABLE``. Raising beats falling back to a hardcoded key — a pinned key
    that the account cannot order produces a 403 on every attempt, which is the
    exact failure mode of the third-party CLI that prompted this feature.

    Distinct exit code 35 (not WAF's 10) for the same reason
    :class:`UpscaleUnavailableError` has 22: both are tier gates that look like a
    WAF 403 on the wire, and a caller told "you were blocked, cool down 30 minutes"
    would wait for a condition that never changes. The caller MUST NOT auto-retry.

    On flow.google.com it is also raised when Flow shows the clip editor's Extend menu
    item disabled (#1334): measured beside a Google AI plan-upgrade link on an account
    holding 12 credits. That raise site carries its own remediation, since the page does
    not say whether the plan or the balance gates the item.
    """

    problem_type = "https://gflow-cli.dev/errors/extend-unavailable"
    charged = "no"
    next_action = "none"
    title = "Video extend unavailable for this account"
    _default_remediation = (
        "No extend model is available for this account and aspect ratio. Extend "
        "supports 16:9 and 9:16 only (there is no square variant). If you are on a "
        "lower tier, the faster extend models may be gated — check `gflow models`. "
        "If you just upgraded, re-run `gflow auth login --profile <name>` to refresh "
        "the session."
    )


class UiSelectorDriftError(GFlowError):
    """Raised when a UI-automation selector cascade cannot reach the control it needs.

    Two shapes, and the second is easy to forget: the selector **finds nothing**, or it
    finds the element and the element **will not take the interaction** — occluded,
    disabled, or never holding still (#593's blocked overlay, #776's click that expired
    while the control read visible and enabled). Both mean the same thing to a caller —
    gflow cannot drive this control — which is why they share an exit code, and why the
    ``detail`` has to say which one happened.

    Indicates that Flow's frontend has changed in a way that invalidates one
    of the selector probes (mode-switch trigger, mode tab, sub-mode tab, etc.),
    or that something on the page is in the way.
    The ``detail`` names the probe label and includes the debug screenshot or
    diagnostics JSON path when one was captured.

    This is a hard failure — gflow cannot safely proceed without the control —
    but it is *diagnosed*, not opaque: the user gets the probe name and the
    captured artifact for inspection.  Exit code 23 lets scripted callers branch on
    "the UI changed and needs a selector update" versus generic error (1).
    """

    problem_type = "https://gflow-cli.dev/errors/ui-selector-drift"
    charged = "maybe"
    next_action = "none"
    title = "Flow UI selector drift"
    _default_remediation = (
        "A Flow editor UI element could not be located — Google may have updated "
        "their frontend. Check for a newer gflow-cli release, then file a bug at "
        "https://github.com/ffroliva/gflow-cli/issues referencing the probe name "
        "and attaching the diagnostics JSON and/or debug screenshot referenced in "
        "this message, plus the incident bundle's report.md when one was written "
        "(review artifacts before sharing — screenshots may show your account "
        "name/avatar; do NOT include tokens or signed URLs)."
    )


class CreditCapExceededError(GFlowError):
    """Flow's quoted generation cost is over the caller's per-command cap."""

    problem_type = "https://gflow-cli.dev/errors/credit-cap-exceeded"
    title = "Credit cap exceeded"
    _default_remediation = "Raise --max-credits or choose a cheaper generation setting."
    charged: Charged = "no"
    next_action: NextAction = "fix_input"
    quoted: int | None = None
    max_credits: int = 0

    def __init__(
        self,
        detail: str = "",
        *,
        quoted: int | None = None,
        max_credits: int = 0,
        route: str = "",
        completed_media_ids: list[str] | None = None,
    ) -> None:
        detail = detail or (
            f"Flow quoted {quoted} credits, exceeding the maximum of {max_credits}."
            if quoted is not None
            else f"Flow's credit quote was unavailable; the maximum is {max_credits}."
        )
        super().__init__(
            detail,
            status=422,
            route=route,
            remediation_hint=(
                "This surface shows no price before submit; run without a credit cap."
                if quoted is None
                else None
            ),
            charged="no",
            next_action="fix_input",
        )
        self.quoted = quoted
        self.max_credits = max_credits
        self.completed_media_ids = completed_media_ids or []

    def to_problem_details(self) -> ProblemDetails:
        out = super().to_problem_details()
        out["quoted"] = self.quoted
        out["max_credits"] = self.max_credits
        return out


class InsufficientCreditsError(GFlowError):
    """Raised when Flow refuses a generation because the account is short of credits.

    **Short of, not necessarily out of.** Veo tiers cost different amounts, so the
    threshold is per-model: measured 2026-09-07, `ci-probe` held **50** credits and
    still rendered the warning. An empty balance is one way to reach this; an
    expensive model on a partial balance is another, and the error must not tell a
    user with credits that they have none.

    Flow does not disable the submit control when the balance falls short — it
    **replaces** it. The ``arrow_forward`` anchor disappears and a
    ``prompt-warning-button`` carrying ``aria-label='Insufficient credits warning'``
    takes its place (note Flow's own word: *insufficient*, not *none*). Measured by
    A/B on 2026-09-07 on the migrated host: same probe, same code, ~60 s apart, a
    short account and a funded one rendering the mirror image of each other.

    Finding: ``docs/superpowers/spikes/2026-09-07-credit-shortfall-looks-like-selector-drift.md``.

    That is why this class exists rather than reusing
    :class:`UiSelectorDriftError`. A missing anchor was being reported as "Google may
    have updated their frontend — file a bug", over a credit shortfall: a wrong diagnosis
    pointed at a wrong culprit, which also manufactures frontend-drift reports that no
    code change can ever fix. Exit code 37 lets a scripted caller branch on "top up the
    account" versus "the UI moved" (23), which is the whole point of separating them.

    Nothing is submitted when this is raised, so no credit is spent — there were none
    to spend.
    """

    problem_type = "https://gflow-cli.dev/errors/insufficient-credits"
    charged = "no"
    next_action = "wait"
    title = "Insufficient Flow credits"
    _default_remediation = (
        "Your Google account does not have enough Flow credits for this model, so Flow "
        "replaced the submit control with its 'Insufficient credits' warning. This is a "
        "shortfall, not necessarily an empty balance: Veo tiers cost different amounts "
        "(measured 2026-09-07: an account holding 50 credits still saw the warning), so "
        "a cheaper model may go through. Check the balance with `gflow credits user`, "
        "then try a cheaper `--model`, top up, or wait for your allowance to reset. "
        "Image generation (`gflow image`) draws on a separate daily quota and may still "
        "work. This is not a gflow-cli bug and does not need a report."
    )


#: Prefix of Flow's ErrorInfo reasons for a spent per-model daily limit, e.g.
#: ``PUBLIC_ERROR_PER_MODEL_DAILY_QUOTA_REACHED_UPGRADEABLE`` (#1999).
MODEL_QUOTA_REASON_PREFIX = "PUBLIC_ERROR_PER_MODEL_DAILY_QUOTA_REACHED"


def model_quota_reason(reasons: tuple[str, ...] | list[str]) -> str | None:
    """Return Flow's per-model quota reason, if the error frame carries one."""
    return next(
        (reason for reason in reasons if reason.startswith(MODEL_QUOTA_REASON_PREFIX)), None
    )


class ModelQuotaReachedError(GFlowError):
    """Flow refused a generation because its model quota pool is used up (#1999).

    A definite answer, not a lost reply: no generation is made and Flow does not count a failed
    generation against the limit (https://support.google.com/flow/answer/16729550), so
    nothing was charged and a re-run before the reset only meets the same refusal. It used
    to surface as a maybe-charged network error (exit 6, ``reconcile``), which sent users
    to look in the project for an image that does not exist.

    Raised bare, like :class:`ContentPolicyError`: wrapped as an ambiguous send outcome, the
    retry loop would mark it maybe-charged.
    """

    problem_type = "https://gflow-cli.dev/errors/model-quota-reached"
    charged = "no"
    next_action = "wait"
    title = "Flow's daily limit for this model is reached"
    model: str | None = None
    resets_at: str | None = None  # estimate from gflow's own catalog (#2000)

    def __init__(self, detail: str = "", **kwargs: Any) -> None:
        super().__init__(detail, **kwargs)
        self._quota_hint_default = "remediation_hint" not in kwargs and "remediation" not in kwargs

    @property
    def remediation(self) -> str:
        if getattr(self, "_quota_hint_default", False):
            return self._hint(self.model, self.charged, self.resets_at)
        return self._remediation_hint

    @remediation.setter
    def remediation(self, value: str) -> None:
        self._quota_hint_default = False  # a caller's recovery text replaces the default
        self._remediation_hint = value

    @staticmethod
    def _hint(model: str | None, charged: Charged, resets_at: str | None) -> str:
        which = f"the {model} model" if model else "this model"
        estimate = (
            f" Estimated reset: {resets_at}, from gflow's own catalog; generations made "
            "outside gflow can move it."
            if resets_at
            else ""
        )
        if charged == "no":
            return (
                f"Flow's daily limit for {which} is used up, so nothing was generated and "
                "nothing was charged. Flow resets each model's limit 24 hours after the first "
                "generation in that limit, and a refused request does not count against it. "
                "Nano Banana 2.1 and Nano Banana 2 Lite share one limit; Nano Banana 3 has "
                "separate 1K and 2K limits. The same refusal can occur on video submits, "
                "image layers, image svg, and character creation. Wait for the relevant "
                f"limit to reset.{estimate}"
            )
        return (
            f"Flow's daily limit for {which} is used up, but this reply does not establish "
            "whether a generation was made or charged. Check the project before retrying."
            f"{estimate}"
        )

    def to_problem_details(self) -> ProblemDetails:
        out = super().to_problem_details()
        if self.resets_at:
            out["resets_at"] = self.resets_at
        return out

    def with_model(self, model: str) -> ModelQuotaReachedError:
        """Name the refused model in the hint, once the caller that knows it catches this."""
        self.model = model
        return self


class ProviderCreditsError(InsufficientCreditsError):
    """A third-party provider (audio, Gemini API images) refused a request because the
    account's quota is spent.

    Shares exit 37 with its parent: the caller's branch is the same, top up or wait. Only
    the title and remediation differ, because no Flow credit is involved (#1797).
    """

    problem_type = "https://gflow-cli.dev/errors/provider-credits"
    title = "Insufficient provider credits"
    charged = "no"
    next_action = "wait"
    _default_remediation = (
        "The provider's account has no quota left for this request. Top up the provider "
        "account or wait for its allowance to reset; sounds already made are kept."
    )


class FlowAgentUiError(GFlowError):
    """Raised when a Flow composer replaces the classic generation controls with a
    chat interface gflow-cli cannot drive. Exit 25 instead of a timeout or a drift
    error.

    **Two producers, and they differ on retry.** On labs.google this is the Agentic
    UI A/B cohort, which is server-assigned per page load and flaps — hence class
    membership in ``RETRYABLE_ERRORS``, and hence the default remediation's advice to
    try another profile. On the migrated ``flow.google.com`` host an account whose
    composer is **agent-only** (#799) is driven by ``agent_only_composer``; there this
    error means the agent did something other than what was asked — a credit
    confirmation quoting more than requested (rejected) or one whose count cannot be read,
    a second confirmation, more results than requested, or a turn that produced nothing — and
    those raise sites pass ``retryable=False``, because a blind re-run repeats the ask.
    """

    problem_type = "https://gflow-cli.dev/errors/flow-agent-ui"
    # The agent-only composer raises it after an approved credit gate too (#988).
    charged = "maybe"
    next_action = "retry"
    title = "Google Flow Agentic UI detected"
    _default_remediation = (
        "Your account has been placed in Google Flow's new 'Agentic UI' A/B cohort, "
        "which removes the classic media generation controls. gflow-cli does not "
        "currently support driving this interface. Try using a different Chrome profile, "
        "or wait for a future update. If you need to share a bug report, review the "
        "screenshot referenced in this message (if any) and any screenshot in the "
        "incident bundle first — the viewport may show personal info "
        "(do NOT include tokens or credentials)."
    )


class FlowAppError(GFlowError):
    """Raised when Google Flow's own app did not give us the page we asked for —
    not a gflow-cli issue. Either way the editor never rendered, so no generation
    control exists to drive (exit code 31). **Two measured shapes:**

    1. **Its React error boundary** — the app crashed client-side. Transient;
       retry works. Detected at the mode-switch raise site via the error-page title.
    2. **A redirect to Flow's public landing page** (``/about``, #756) — the app
       declined to open the project for this session. ``gflow auth status`` reports
       the session verified while it happens. One cause is measured (2026-09-23): a
       pending Google "Confirm it's you" with healthy cookies; the raise site's hint
       names it as one cause, not the only one. Whether a
       retry helps **is** now measured, on a live occurrence caught 2026-09-11: 5/5
       consecutive attempts landed on ``/about``, over ~3 minutes, on the account's
       own project with a healthy session — so ``retryable=False`` at that raise site
       is the measured answer, not the preserved one it was through 2026-09-10.
       Excluded by that run, narrowly: not an expired session, not a missing project,
       not transience. Still open: whether other occurrences share that cause.

    Both otherwise surface as a misleading ``UiSelectorDriftError`` "file a bug" —
    which is the whole reason this class exists. See
    ``api/transports/_common.py::raise_if_known_landing``.
    """

    problem_type = "https://gflow-cli.dev/errors/flow-app"
    charged = "maybe"
    next_action = "retry"
    title = "Google Flow web app error"

    _default_remediation = (
        "Google Flow did not serve the page gflow asked for — a Flow-side condition, "
        "not a gflow-cli bug. If it crashed (client-side exception), retry in a moment. "
        "If it redirected to flow.google.com/about, open the project in a browser on "
        "that host and confirm this account can reach it."
    )


class ServerCancelUnavailableError(GFlowError):
    """``gflow cancel`` on a job a gflow worker had already submitted to Flow (#1198).

    The row reads ``abandoned``, but gflow has no way to make Flow cancel a generation it
    has: the generation may keep running and may still be charged. A worker in another
    process is not stopped either; it keeps polling so the result is recorded for
    reconcile (#1199).
    A job the worker had claimed but not yet submitted is not this error: the worker stops
    before submitting, and the row reads ``cancelled``.

    Shares exit 22 with :class:`UpscaleUnavailableError`: the existing code for "this
    capability is not available, do not retry". The #1202 stable core
    (``GFLOW_CLI_EXIT_CODES=2``) leaves 22 unchanged; the ``type`` URI tells the two apart.
    """

    problem_type = "https://gflow-cli.dev/errors/server-cancel-unavailable"
    charged = "maybe"
    next_action = "reconcile"
    title = "Flow cannot cancel a submitted generation"
    _default_remediation = (
        "A gflow worker had already submitted this job to Flow, and Flow cannot be told to "
        "cancel it: it may still run and be charged. The row is marked abandoned; a worker "
        "still running it keeps polling to record the result. Check the "
        "Flow project."
    )


class TaskCancelledError(GFlowError):
    """A queued job aborted locally before anything was submitted to Flow (#1198).

    The record ``gflow cancel`` and MCP ``tasks/cancel`` store on a row they cancel, and
    what a worker raises when it finds its row cancelled at the submit gate, so it stops
    without making the credit-spending gesture. Nothing was charged.
    """

    problem_type = "https://gflow-cli.dev/errors/task-cancelled"
    charged = "no"
    next_action = "none"
    title = "Cancelled before it was submitted"
    _default_remediation = "Nothing was sent to Flow and nothing was charged."


class TaskNotFoundError(GFlowError):
    """``gflow cancel`` was given an id no queued job has (#1198)."""

    problem_type = "https://gflow-cli.dev/errors/task-not-found"
    charged = "no"
    next_action = "fix_input"
    title = "Task not found"
    _default_remediation = (
        "Use the task_id a generation returned with wait=false. Ids are local to this "
        "machine's queue (GFLOW_CLI_HOME)."
    )


class FlowHostMigratedError(GFlowError):
    """Raised when Flow served the project from ``flow.google.com`` — the origin
    Google is migrating the app onto (issue #639) — instead of ``labs.google``.

    The migrated frontend is a different build (Angular Material over
    ``batchexecute``): the labs drivers' ligature selectors miss there at once. The
    migrated composer drives it for text-to-video, image-to-video and
    reference-to-video from local files, text-to-image, and image-to-image from
    local files; every other request still lands here. That is NOT selector rot,
    and reporting it as
    :class:`UiSelectorDriftError` (exit 23, "file a bug about the selector") sent
    operators hunting for the wrong cause.

    **Not retryable** (exit code 36). The handoff is a server-assigned
    per-account boolean that the labs.google app acts on client-side after a fully
    authenticated load -- measured 5/5 and 7/7 on a flagged account with no flap
    (spike 2026-09-04-migrated-host-handoff-mechanism). Earlier text said the
    migration "flaps per page load" and invited a retry; that was an observation
    straddling the account's one-time rollout, and a retry into a flagged account
    cannot succeed. This error does NOT mean gflow supports the migrated
    frontend; it names the situation so nobody hunts for selector drift.
    """

    problem_type = "https://gflow-cli.dev/errors/flow-host-migrated"
    charged = "no"
    next_action = "none"
    title = "Flow served the migrated flow.google.com frontend"
    _default_remediation = (
        "Google has moved this account's Flow from labs.google to flow.google.com. "
        "gflow drives that frontend for text-to-video, image-to-video from local "
        "start/end frames or catalogued image UUIDs in the same --project, "
        "reference-to-video from local --ref files, text-to-image, and image-to-image "
        "from local files or images catalogued in the same --project. With count 1, nano3 "
        "can send text alone or one or two distinct captioned images from this project "
        "directly at any classic aspect. For UUIDs from another project use direct HTTP. "
        "With nano3, use one image at 9:16 or 2 to 5 distinct captioned images at 3:4. "
        "With nano2-lite use one at 9:16. With nano2 use one at any classic aspect or "
        "2 to 4 distinct captioned images at 9:16. Use count 1 for multiple references. "
        "Omit character mentions, thinking level, resolution, agentic mode and proxies for "
        "these direct requests. A video frame must belong to this project. For characters "
        "use @Name on images and id+name on r2v, with --project and "
        "GFLOW_CLI_FLOW_HOST=auto or flow.google.com. "
        "You see this error because GFLOW_CLI_FLOW_HOST=labs.google switched the migrated "
        "composer off, or this request form is not ported yet. This is per-account on "
        "every load, so retrying will not land the old frontend. The REST surface "
        "(gflow project list, gflow data ...) still works. Follow "
        "https://github.com/ffroliva/gflow-cli/issues/639 for the feature matrix."
    )


class FlowAccountChooserError(GFlowError):
    """Raised when Google Flow lands on an account chooser or sign-in hop
    and the profile's recorded Google account cannot be selected automatically.

    **Not retryable** (exit code 38). Retrying with the same profile and recorded
    account into a signed-out or missing chooser row cannot succeed without
    manual operator interaction via gflow auth login.
    """

    problem_type = "https://gflow-cli.dev/errors/flow-account-chooser"
    charged = "no"
    next_action = "reauth"
    title = "Recorded Google account not selectable"
    _default_remediation = (
        "Run `gflow auth login --profile <name>` and complete the account chooser "
        "manually while signed in as the recorded account."
    )


class RecaptchaError(GFlowError):
    """A reCAPTCHA Enterprise token could not be minted, so no request was sent (#915).

    Raised by ``api.recaptcha.TokenMinter``, which only the client's own mint reaches:
    ``gflow image upscale``, ``gflow video extend`` and image generation on a transport
    that does not drive Flow's page (the default UI transport lets the page mint, #891).

    **No exit code of its own** (exits 1, like ``FlowApiError``): callers branch on the
    ``type``. Retryability is set per raise site from a live measurement
    (``docs/superpowers/spikes/2026-10-01-recaptcha-error-shape.md``): a mint that lost a
    race with a navigation succeeds on the settled page (retryable); a page with no
    reCAPTCHA script fails the same way every time (not retryable). The class default is
    not retryable.
    """

    problem_type = "https://gflow-cli.dev/errors/recaptcha-mint"
    charged = "no"
    next_action = "none"
    title = "reCAPTCHA token mint failed"
    _default_remediation = (
        "No request was sent and no credit was spent. When `retryable` is true, run the "
        "command again; otherwise the page it ran on cannot mint, and a repeat run that "
        "fails the same way is worth reporting with the incident ID."
    )


class FlowAccessUnavailableError(GFlowError):
    """Raised when Flow renders its own "you don't have access" screen for this account.

    **Not retryable, and that is the point.** Before this existed the state had no route,
    so the editor sweep reported the only thing it could see and told the user Google had
    changed its frontend — measured as an A/B on 2026-09-15, exit 23 before, 39 after.
    Not 3 or 8 (nothing expired; a re-login cannot buy a subscription) and not 23
    (nothing drifted; the app loaded and routed to a component built for this state).

    Detected by component, not by URL or status: there is no entitlement field on the
    wire, ``flow.google.com/`` answers 200 with a client-side hop, and the path varies.
    The evidence, the four refuted alternatives, and the surfaces this does **not**
    cover are in ``docs/superpowers/spikes/2026-09-15-unentitled-account-signal.md``.

    The remediation cites Google's eligibility page rather than paraphrasing all of it:
    Flow wants an age-verified account in a supported country, and a Google AI plan
    only for some features (#1702), and only a missing plan was measured here.
    Asserting which one failed would be the confident guess this class exists to stop.
    """

    problem_type = "https://gflow-cli.dev/errors/flow-access-unavailable"
    charged = "no"
    next_action = "none"
    title = "This Google account cannot reach Flow"
    _default_remediation = (
        "Google Flow served its unavailable screen for this account. Flow needs an "
        "age-verified Google account (18 or older) in a supported country; a Google "
        "AI or qualifying Workspace plan is needed only for some features. Check "
        "which applies at https://support.google.com/flow/answer/16353333 and open "
        "https://flow.google.com in a browser on this account to confirm. Signing in "
        "again cannot change it."
    )


class UiModeUnavailableError(GFlowError):
    """Raised when the Flow UI arm a command REQUIRES (``--ui-mode`` /
    ``GFLOW_CLI_UI_MODE``, or inferred — e.g. ``-i`` instructions force agentic)
    could not be reached, after a best-effort switch + re-probe (issue #299).

    Distinct from ``FlowAgentUiError`` (exit 25 = "gflow cannot drive the
    agentic UI at all"): here gflow *can* drive both arms (for images — the
    video pipeline only has a classic driver, #299), but the caller needs
    a specific one and the server would not switch to it, so we abort **before**
    submitting — zero credits spent. The cohort is server-assigned per page load
    and flaps, so this failure is **retryable**: a re-run often lands the wanted
    arm. Exit code 28 lets scripts branch on "retry / switch profile / relax
    --ui-mode" vs a generic error.

    ``requested`` carries the ``UiMode`` that could not be reached.
    """

    problem_type = "https://gflow-cli.dev/errors/ui-mode-unavailable"
    charged = "no"
    next_action = "retry"
    title = "Requested Flow UI mode unavailable"

    def __init__(self, requested: object, *, remediation_hint: str | None = None) -> None:
        self.requested = requested
        arm = getattr(requested, "value", str(requested))
        other = "agentic" if arm == "classic" else "classic"
        self._default_remediation = (
            f"This command required the '{arm}' Flow UI but the arm could not be "
            f"reached on this profile. Aborted before submitting — no credits were "
            f"spent. The cohort flaps per page load, so RETRY (a re-run often lands "
            f"'{arm}'); or try a different --profile; or relax to --ui-mode "
            f"{other}/auto if the command allows it. Note: a server-side experiment "
            f"can pin the arm, in which case '{arm}' cannot be reached from the client."
        )
        super().__init__(
            f"Required Flow UI mode '{arm}' is unavailable on this profile.",
            remediation_hint=remediation_hint,
        )


class MediaAttributionError(GFlowError):
    """Raised when generated media cannot be reliably attributed to the request
    that produced it (issue #281).

    Canonical case: the agentic driver's ``await_images`` polls the DOM for
    new ``<img name=<uuid>>`` tiles. A lazily-rendered pre-existing project
    asset can appear in the DOM after generation starts and be mistaken for
    "new" media, or more new UUIDs can appear than were requested — either
    way there is no reliable signal for WHICH uuid(s) belong to this
    generation. Rather than guess by slicing an unordered UUID set (the
    2026-07-10 production incident: a pre-existing logo was silently
    downloaded and reported as a fresh generation), the driver raises this
    error and lets the caller re-run.

    Fail-fast over silent-wrong: an error the user sees beats a wrong
    artifact reported as success (precedent: the ``--model`` silent no-op,
    PR #48).
    """

    problem_type = "https://gflow-cli.dev/errors/media-attribution"
    # Raised on image paths (free) as well as video ones; a site that proves a
    # billed clip overrides it.
    charged = "maybe"
    next_action = "reconcile"
    title = "Generated media could not be attributed"
    _default_remediation = (
        "gflow could not reliably attribute the generated media to this request. "
        "Re-run the generation; a dedicated project with fewer pre-existing "
        "assets avoids lazy-render ambiguity (issue #281)."
    )


class ReferenceNotFoundError(GFlowError):
    """Raised when a reference is absent from the project catalog or picker.

    Canonical case (#493 recon, 2026-08-14): a remote reference NAME
    (``ref_names`` — a DTO/MCP field, not a CLI flag) searches Flow's
    media picker, which indexes Flow's own **short auto-caption** — not the
    generation prompt. Passing a prompt therefore never matches, and the miss
    used to surface as a bare Playwright ``TimeoutError`` after 8 s: no typed
    error, no exit code to branch on, and no indication that the *name* was the
    problem rather than the UI. The raw picker/catalog comparison is recorded in
    ``docs/superpowers/spikes/2026-08-15-picker-tile-alt-text.md``.
    """

    problem_type = "https://gflow-cli.dev/errors/reference-not-found"
    charged = "no"
    next_action = "fix_input"
    title = "Referenced media was not found"
    _default_remediation = (
        "The named asset is not in this project's media picker. Flow indexes a short "
        "auto-caption, not the generation prompt, so a prompt used as a reference NAME "
        "will not match. Reference the asset by its media UUID, pass a local file with "
        "--ref, or check what exists with `gflow data list images`."
    )


class MediaUploadRejectedError(GFlowError):
    """Raised when Flow's upload endpoint refuses a media file (issue #287).

    Canonical case: the ``uploadImage`` XHR for an i2v frame returns a 4xx —
    some byte-identical-format siblings upload fine while one file's metadata
    segment upsets the endpoint. Previously this surfaced as a bare
    ``RuntimeError`` → generic "Unexpected error." (exit 1) with no hint that
    the *input image* was refused, costing a diagnosis round-trip.
    """

    problem_type = "https://gflow-cli.dev/errors/media-upload-rejected"
    charged = "no"
    next_action = "fix_input"
    title = "Flow rejected a media upload"
    _default_remediation = (
        "Flow's upload endpoint refused the file, so the generation was aborted "
        "before spending credits. Try re-encoding the image to strip metadata "
        "(e.g. `ffmpeg -i in.jpg -q:v 2 -map_metadata -1 out.jpg`), or reference "
        "the asset by its media UUID if it already exists in the project."
    )


class UploadConsentRequiredError(MediaUploadRejectedError):
    """Raised when an upload meets Flow's one-time upload-rights confirmation (#1496).

    Raised only when ``<flow-upload-consent-dialog>`` was positively detected and no
    upload request left the page. The file is fine: the account owner has to accept
    the terms, which an agent must never do on the owner's behalf (#719). The raise
    sites pass the remediation for the media kind (video or image).
    """

    problem_type = "https://gflow-cli.dev/errors/upload-consent-required"
    charged = "no"
    next_action = "consent"
    title = "Flow asks the account owner to accept its upload terms"
    _default_remediation = (
        "Flow showed its one-time upload-rights confirmation, so nothing was uploaded "
        "and no credits were spent. Ask the account owner to accept it; do not retry."
    )


class MentionIndexUnavailableError(GFlowError):
    """Raised when a prompt contains an ``@mention`` but a catalog source
    needed to resolve it (character entities or media assets) is unavailable.

    Distinct from an empty source: a source that loads successfully with zero
    rows is NOT an outage -- resolution proceeds and reports the mention as
    unknown via the normal ``resolve_mentions()`` path. This error is raised
    only when the source loader itself failed (a Flow API error for
    characters, a data-store error for media), so an outage is never silently
    indistinguishable from "no matching asset" (fail closed instead of
    degrading to an empty index).

    ``detail`` names WHICH source failed ("character" or "media") but never
    includes prompt text or catalog content. The original failure is
    preserved as ``__cause__`` for diagnostics.
    """

    problem_type = "https://gflow-cli.dev/errors/mention-index-unavailable"
    charged = "no"
    next_action = "fix_input"
    title = "Mention index unavailable"
    _default_remediation = (
        "gflow could not load the asset catalog needed to resolve an @mention. "
        "Check network connectivity (character source) or GFLOW_CLI_DB_PATH / "
        "filesystem permissions (media source), then retry."
    )


class QueueSchemaError(GFlowError):
    """Raised when a worker-queue task payload's schema is invalid or unknown
    (Task C2 — versioned queue codec, design spec §3).

    Covers: an unrecognized ``schema_version`` (anything other than the
    implicit legacy 0 or the current 1), an unknown ``task_type``
    discriminator, or a payload that fails structural validation (missing
    required field, invalid enum, out-of-range count, malformed path) when
    mapped onto the existing typed ``GenerateImageRequest`` /
    ``GenerateVideoRequest`` DTOs.

    Raised by ``worker/codec.py`` BEFORE Playwright starts — no browser
    launch, no credit spend. An unknown version is a stable, typed failure;
    it is never interpreted optimistically. ``detail`` is redacted and never
    echoes prompt text.
    """

    problem_type = "https://gflow-cli.dev/errors/queue-schema"
    charged = "no"
    next_action = "fix_input"
    title = "Worker queue payload schema is invalid"
    _default_remediation = (
        "The queued task's payload could not be decoded. This usually means "
        "gflow-cli was downgraded after a newer version enqueued the task, or "
        "the payload was hand-edited. Re-enqueue the task with a compatible "
        "gflow-cli version."
    )
