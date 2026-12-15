"""Configuration, profile and model-selection errors."""

from __future__ import annotations

from dataclasses import dataclass

from gflow_cli._errors.base import GFlowError


class ConfigurationError(GFlowError):
    """Raised when configuration is invalid (e.g. unknown transport name)."""

    problem_type = "https://gflow-cli.dev/errors/configuration"
    charged = "no"
    next_action = "fix_input"
    title = "Configuration error"
    _default_remediation = (
        "Check the setting named in the detail. "
        "`gflow config list --show-origin` shows each setting's value and where it comes from."
    )


class ProfileAccessError(ConfigurationError):
    """Raised when Chrome cannot write its persistent profile directory."""

    problem_type = "https://gflow-cli.dev/errors/profile-access"
    charged = "no"
    next_action = "fix_input"
    title = "Profile directory not writable"
    _default_remediation = (
        "Check filesystem permissions or sandbox policy for the full profile "
        "directory. Grant this process write access, or authenticate a profile "
        "inside a writable GFLOW_CLI_HOME. Relocating only application-level lock "
        "files is not enough; Chrome still writes its ProcessSingleton, cookie, and "
        "crash-report files inside the profile."
    )


class BrowserSandboxUnavailableError(ConfigurationError):
    """Raised when Chromium cannot start its sandbox on this host."""

    problem_type = "https://gflow-cli.dev/errors/browser-sandbox-unavailable"
    charged = "no"
    next_action = "fix_input"
    title = "Browser sandbox unavailable"
    _default_remediation = (
        "Chromium cannot start its sandbox because this binary has no usable AppArmor "
        "profile under the host's unprivileged user namespace restriction. Use a browser "
        "that ships an AppArmor profile (Google Chrome, or the distribution's Chromium); "
        "add an AppArmor profile for that binary; or, as an administrator, set "
        "kernel.apparmor_restrict_unprivileged_userns=0."
    )


@dataclass(frozen=True, slots=True)
class OwnerEvidence:
    """Private diagnostic evidence about the recorded lease owner (§6.4 of the
    incident-diagnostics design). Identities are per-command HMACs — never the
    raw profile name or owner token. The kernel lock is authoritative; this
    metadata can be stale and never authorizes reclaim, unlink, or PID kill."""

    pid: int
    process_start_time: float
    profile_identity: str
    owner_token_identity: str


class ProfileLockedError(ConfigurationError):
    """Raised when the profile directory is held by another process.

    Two known causes, each raise site supplying its own remediation: a running
    ``gflow serve`` daemon (browser_manager), or another Chrome — typically a
    stale browser leaked by a crashed prior run — holding the dir at
    persistent-context launch (issue #293).

    ``owner_evidence`` is a PRIVATE typed attribute set by ``ProfileLease``
    contention paths for the incident recorder and local human formatter only.
    It is deliberately excluded from ``to_problem_details()`` and therefore
    from every MCP/HTTP/worker/structured-log surface.
    """

    problem_type = "https://gflow-cli.dev/errors/profile-locked"
    charged = "no"
    next_action = "wait"
    title = "Profile locked"
    owner_evidence: OwnerEvidence | None = None
    _default_remediation = (
        "A live process holds this profile: a gflow command, a `gflow serve` "
        "daemon, or a Chrome/python process using the profile dir. Close it and "
        "retry, or use a different profile name. If nothing is running, the "
        "kernel lock is already released — a leftover lock file never blocks "
        "acquisition, so just retry."
    )


class ProfileEngineDowngradeError(ConfigurationError):
    """Raised when a persisted profile was last written by a newer Chromium
    than the engine about to open it (#477).

    Chromium's downgrade cleanup on open can leave the newer store — session
    cookies included — unreadable, surfacing later as a mystery logout. Like
    :class:`ProfileLockedError`, this is a profile-state precondition that
    fails closed before any browser starts; it inherits ConfigurationError's
    exit code 11 (no own EXIT_CODE_MAP entry). The raise site supplies the
    message naming both versions; login is deliberately unguarded — it re-mints
    the session and rewrites the profile, so it is the recovery path.
    """

    problem_type = "https://gflow-cli.dev/errors/profile-engine-downgrade"
    charged = "no"
    next_action = "fix_input"
    title = "Profile was written by a newer Chromium"
    _default_remediation = (
        "Upgrade so the bundled Chromium is at least the profile's major version "
        "(e.g. `uv tool upgrade gflow-cli`, then `playwright install chromium`). "
        "If the profile was captured with `--browser chrome`, reinstall Google "
        "Chrome in its default location instead — the chrome channel then opens "
        "the profile and this check does not apply. Or re-create the profile "
        "with `gflow auth login`."
    )


class BrowserEngineUnavailableError(ConfigurationError):
    """Raised when GFLOW_CLI_BROWSER_ENGINE selects an engine that is unavailable.

    Two causes: the optional ``patchright`` package is not installed, or its
    browser driver is missing. Caught at the engine-resolver seam and re-raised
    here (never a raw ``ImportError``, which would be SHA-hashed to a generic
    exit 1). Distinct exit code 24 (not ConfigurationError's 11) so scripted
    callers can branch on "install the engine" versus a generic config mistake.
    The remediation hint differs per cause and is supplied at the raise site.
    """

    problem_type = "https://gflow-cli.dev/errors/browser-engine-unavailable"
    charged = "no"
    next_action = "fix_input"
    title = "Selected browser engine is unavailable"
    _default_remediation = (
        "The selected browser engine is unavailable. Install it with "
        "`pip install 'gflow-cli[patchright]'`, or unset GFLOW_CLI_BROWSER_ENGINE to use the "
        "default playwright engine."
    )


class ModelModeIncompatibilityError(ConfigurationError):
    """Raised when the chosen video model is incompatible with the requested
    generation mode (issue #125).

    One case remains: ``omni-flash`` for **chains**. Single-clip start-frame
    i2v was wire-verified 2026-08-03 and the end frame on 2026-09-02, but N
    seeded links back-to-back has not been, so chains stay on the Veo 3.1
    family.

    History: omni-flash was excluded from i2v entirely after a 2026-05-30
    capture showed Flow silently dropping the frame refs at submit and billing
    the run as text-to-video. The start-frame path was re-verified on the wire
    and re-enabled (#125); the END frame followed once Flow shipped first+last
    for Omni 1.1 Flash and two accounts reproduced the
    ``StartAndEndImage`` route at zero credits (#626). What guards the i2v path
    now is a post-submit route check in the transport, not this error — it
    validates the route Flow actually used rather than a static capability
    table that can go stale in either direction.

    Raised pre-submit at the CLI boundary, so it never spends a credit.

    Distinct exit code 17 (not Click's exit 2, not generic exit 1) so
    scripted callers can branch on "I picked an incompatible
    model/mode" without parsing stderr.
    """

    problem_type = "https://gflow-cli.dev/errors/model-mode-incompatibility"
    charged = "no"
    next_action = "fix_input"
    title = "Model is incompatible with the requested generation mode"
    _default_remediation = (
        "The selected video model does not support this generation mode. "
        "omni-flash is not accepted for `gflow video chain`: chains stay on a "
        "Veo 3.1 model (veo-lite / veo-fast / veo-quality / veo-lite-lp). "
        "Single-clip i2v — including --end-frame — is unaffected. "
        "See issues #125 and #626."
    )


class ModelAccessDeniedError(ConfigurationError):
    """Flow refused a submit because the account may not use the model (#2055).

    A named refusal (``PUBLIC_ERROR_MODEL_ACCESS_DENIED``) with nothing generated. Raised
    bare, like ``ModelQuotaReachedError``: wrapped as an ambiguous send outcome, the caller
    would be told to reconcile a request Flow refused.
    """

    problem_type = "https://gflow-cli.dev/errors/model-access-denied"
    charged = "no"
    next_action = "fix_input"
    title = "Flow does not let this account use the model"
    _default_remediation = (
        "Choose another image model (`--model`, or the MCP `model` argument), "
        "for example `nano2`. `gflow models list` shows the models."
    )


class VideoModelSelectionError(ConfigurationError):
    """Raised when the requested video model could not be selected in Flow's UI
    for an i2v generation (issue #125).

    The model picker option was not found (e.g. a selector drift / render race).
    For i2v this is FATAL rather than a silent fallback: leaving Flow on its
    default model (``omni-flash``) would drop the start/end frames and route to
    T2V, charging a credit for a text-only video. Raised pre-submit by the
    transport, so no credit is spent.

    Exit 18 ("the model UI could not select it") versus exit 17 ("I picked an
    incompatible model"). The picker was clicked twice already; the detail lists what
    Flow offered, and the fix is one of those models (``fix_input``, #1702).
    """

    problem_type = "https://gflow-cli.dev/errors/video-model-selection"
    charged = "no"
    next_action = "fix_input"
    title = "Could not select the requested video model"
    _default_remediation = (
        "gflow could not select the requested model in Flow's editor, so nothing "
        "was submitted. The detail lists the models Flow offered: pass the --model "
        "value of one of them (`gflow models list`). If that list is empty, the "
        "menu did not open; run the command again. If the picker itself was not "
        "found, or the model you asked for is listed, Flow's model-picker UI may "
        "have changed; please report it referencing issue #125."
    )
