"""Draft a GitHub issue from an incident manifest (#1803). Pure: no I/O.

The draft is built from an allow-list. Each rendered value is checked by type,
enum or pattern, and anything else renders ``unknown``. No free text from the
failure reaches it: the exception message, the redacted or not, can hold a
prompt, a local path, a project or media id or a character name.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast
from urllib.parse import urlencode

from gflow_cli.config import Provider

ISSUES_NEW_URL = "https://github.com/ffroliva/gflow-cli/issues/new"
MAX_URL_LENGTH = 8000  # GitHub and browsers accept longer, but proxies and shells may not
TRUNCATION_MARKER = "\n\n(truncated: run `gflow feedback` for the full draft)"
UNKNOWN = "unknown"

_OS_FAMILIES = frozenset({"Windows", "Linux", "Darwin"})
_HOSTS = frozenset({"labs", "flow"})  # telemetry.note_host's closed enum
_PROVIDERS = frozenset(p.value for p in Provider)
_MAX_FLAGS = 30

_INCIDENT_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,80}")
_VERSION_RE = re.compile(r"[0-9][0-9A-Za-z.+-]{0,39}")
_COMMAND_RE = re.compile(r"[a-z][a-z0-9-]{0,24}(?: [a-z][a-z0-9-]{0,24}){0,3}")
_FLAG_RE = re.compile(r"--?[a-z0-9][a-z0-9-]{0,40}")
_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_PROBLEM_TYPE_RE = re.compile(
    r"https://gflow-cli\.dev/errors/[a-z0-9-]{1,64}|unexpected|about:blank"
)
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
_FINGERPRINT_RE = re.compile(r"[A-Za-z0-9_ .:<>-]{1,200}")


@dataclass(frozen=True, slots=True)
class FeedbackDraft:
    """A prefilled issue. ``url`` opens GitHub's form; nothing is filed until the user submits."""

    title: str
    body: str
    url: str
    url_truncated: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "title": self.title,
            "body": self.body,
            "url": self.url,
            "url_truncated": self.url_truncated,
        }


def build_draft(
    manifest: Mapping[str, object], *, max_url_length: int = MAX_URL_LENGTH
) -> FeedbackDraft:
    """The issue title, body and prefilled ``issues/new`` URL for one incident manifest."""
    error = _mapping(manifest.get("error"))
    environment = _mapping(manifest.get("environment"))
    command = _match(_COMMAND_RE, manifest.get("command"))
    error_class = _match(_IDENTIFIER_RE, error.get("class"))
    exit_code = _exit_code(error.get("exit_code"))
    title = f"{command}: {error_class} (exit {exit_code})"
    body = "\n".join(
        [
            "<!-- Drafted by `gflow feedback` from local incident metadata. It holds no",
            "     prompt, path, id, token or error text. Review it before you submit. -->",
            "",
            "## What happened",
            "",
            "<!-- What you ran, what you expected and what happened instead. Leave out",
            "     prompts, file paths, project or media ids and anything private. -->",
            "",
            "## Environment",
            "",
            f"- gflow-cli: {_match(_VERSION_RE, manifest.get('cli_version'))}",
            f"- Python: {_match(_VERSION_RE, manifest.get('python_version'))}",
            f"- OS: {_enum(_OS_FAMILIES, manifest.get('os_family'))}",
            f"- Browser: {_browser_mode(environment.get('headless'))}, "
            f"provider {_enum(_PROVIDERS, environment.get('provider'))}",
            f"- Flow host: {_enum(_HOSTS, manifest.get('host'))}",
            "",
            "## Failure",
            "",
            f"- Command: `{command}` with {_flags(manifest.get('flags'))}",
            f"- Transport: {_match(_IDENTIFIER_RE, manifest.get('transport'))}",
            f"- Error: `{error_class}` ({_match(_PROBLEM_TYPE_RE, error.get('problem_type'))})",
            f"- Outcome: exit code {exit_code}, retryable: {_yes_no(error.get('retryable'))}",
            f"- Phase / route: {_match(_TOKEN_RE, error.get('phase'))} / "
            f"{_route(error.get('route'))}",
            f"- Fingerprint: `{_match(_FINGERPRINT_RE, manifest.get('fingerprint'))}`",
            f"- Incident: `{_match(_INCIDENT_ID_RE, manifest.get('incident_id'))}` at "
            f"{_utc(manifest.get('created_utc'))} (the bundle stays on this machine)",
            "",
        ]
    )
    url, truncated = _issue_url(title, body, max_url_length)
    return FeedbackDraft(title=title, body=body, url=url, url_truncated=truncated)


def _issue_url(title: str, body: str, max_length: int) -> tuple[str, bool]:
    cut = len(body)
    while True:
        shown = body if cut == len(body) else body[:cut] + TRUNCATION_MARKER
        url = f"{ISSUES_NEW_URL}?{urlencode({'title': title, 'body': shown})}"
        if len(url) <= max_length or cut == 0:
            return url, cut < len(body)
        cut = max(0, cut - (len(url) - max_length))


def _mapping(value: object) -> Mapping[str, object]:
    return cast("Mapping[str, object]", value) if isinstance(value, dict) else {}


def _match(pattern: re.Pattern[str], value: object) -> str:
    return value if isinstance(value, str) and pattern.fullmatch(value) else UNKNOWN


def _enum(allowed: frozenset[str], value: object) -> str:
    return value if isinstance(value, str) and value in allowed else UNKNOWN


def _exit_code(value: object) -> str:
    valid = isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 255
    return str(value) if valid else UNKNOWN


def _yes_no(value: object) -> str:
    if not isinstance(value, bool):
        return UNKNOWN
    return "yes" if value else "no"


def _browser_mode(headless: object) -> str:
    if not isinstance(headless, bool):
        return UNKNOWN
    return "headless" if headless else "headed"


def _route(value: object) -> str:
    return "-" if value in ("", None) else _match(_TOKEN_RE, value)


def _flags(value: object) -> str:
    if value is None:
        return "no flags recorded"
    if not isinstance(value, list):
        return f"flags {UNKNOWN}"
    flags = cast("list[object]", value)
    if len(flags) > _MAX_FLAGS or not all(_match(_FLAG_RE, f) != UNKNOWN for f in flags):
        return f"flags {UNKNOWN}"
    if not flags:
        return "no flags"
    return "flags " + ", ".join(f"`{f}`" for f in flags)


def _utc(value: object) -> str:
    if not isinstance(value, str) or len(value) > 40:
        return UNKNOWN
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return UNKNOWN
    if stamp.tzinfo is None:
        return UNKNOWN
    return stamp.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
