"""Path security, sign-in and browser-session errors."""

from __future__ import annotations

from gflow_cli._errors.base import GFlowError


class SecurityError(GFlowError):
    """Raised when a security boundary is violated (e.g. profile_dir outside HOME)."""

    problem_type = "https://gflow-cli.dev/errors/security"
    charged = "no"
    next_action = "fix_input"
    title = "Security violation"
    _default_remediation = "Ensure all file paths are within the allowed GFLOW_CLI_HOME directory."


class AuthMissingError(GFlowError):
    """Raised when a profile lacks a usable session for the requested action.

    Covers both a wholly absent session and the issue-#15 case: a profile
    signed in to Google but not to the Flow app (no NextAuth session). The
    raising site supplies a message and `remediation_hint` describing which.
    """

    problem_type = "https://gflow-cli.dev/errors/auth-missing"
    charged = "no"
    next_action = "reauth"
    title = "Authentication credential missing"
    _default_remediation = (
        "No usable Flow session was found in the profile. "
        "Run `gflow auth login --profile <name>` and complete the Flow sign-in."
    )


class AuthLoginTimeoutError(GFlowError):
    """Raised when the interactive login polling loop exceeds its deadline.

    Distinct from TransportTimeoutError (which covers API call timeouts).
    This error means the user/agent did not complete the sign-in flow within
    the allowed window.  Exit code 12 lets agents branch on timeout vs
    config vs security failures without parsing stderr.
    """

    problem_type = "https://gflow-cli.dev/errors/auth-login-timeout"
    charged = "no"
    next_action = "reauth"
    title = "Login timed out"
    _default_remediation = (
        "The sign-in was not completed within the allowed time. "
        "Run `gflow auth login` again and complete sign-in promptly. "
        "Increase GFLOW_CLI_AUTH_LOGIN_TIMEOUT (seconds) if you need more time."
    )


class IdentityRecheckPendingError(AuthLoginTimeoutError):
    """The login ended while Google still wanted this account to "Confirm it's you" (#902).

    The cookies are valid, so every session probe says yes, but Flow keeps routing the
    account to ``flow.google.com/about``, and Flow's own button there leads to Google's
    identity re-check (measured 2026-09-23). Only the person who owns the account can
    pass that check, because it asks for the password. Exit 12 through the isinstance
    walk: it is still a login the user did not finish, so no new exit code.
    """

    title = "Google identity check not completed"
    charged = "no"
    next_action = "reauth"
    _default_remediation = (
        'Google is asking this account to "Confirm it\'s you". Run `gflow auth login` '
        "again, press the main button on the Flow page that opens, and finish Google's "
        "check (it asks for your password) until the Flow app loads. gflow then closes "
        "Chrome for you."
    )


class AuthBrowserRejectedError(GFlowError):
    """Raised when Google rejects the login browser before sign-in can complete."""

    problem_type = "https://gflow-cli.dev/errors/auth-browser-rejected"
    charged = "no"
    next_action = "reauth"
    title = "Login browser rejected"
    _default_remediation = (
        "Google's sign-in rejected this browser for advertising automation "
        "(navigator.webdriver), not for being Chromium. This happens in the internal browser, "
        "used when Google Chrome is not installed or with `--browser internal`, so a plain "
        "re-run repeats it. Install Google Chrome, then run `gflow auth login --browser chrome` "
        "with the same `--profile`: if Google rejects that window too, gflow signs in again in "
        "a Chrome it does not automate."
    )


class BrowserSessionClosedError(GFlowError):
    """Raised when the underlying Playwright page/context/browser is closed.

    Translated from Playwright's TargetClosedError at the FlowApiClient
    boundary so long-lived workers can catch a stable, library-owned class
    and decide to recreate the client (via its async context manager)
    instead of importing from ``playwright._impl._errors``.
    """

    problem_type = "https://gflow-cli.dev/errors/browser-session-closed"
    charged = "maybe"
    next_action = "retry"
    title = "Browser session closed"
    _default_remediation = (
        "The Playwright browser/page used by this FlowApiClient is no longer "
        "alive. Recreate the client via `async with FlowApiClient(...)` and "
        "retry the operation."
    )
