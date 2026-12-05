"""Draft a GitHub issue from an incident manifest (#1803). Pure: no I/O.

The draft is built from an allow-list that checks content, not only shape: each rendered
value must be one gflow itself writes (a closed enum, a class gflow defines, the grammar
of ``telemetry.crash_key``, the incident id ``IncidentRecorder`` mints), and anything else
renders ``unknown``. A tampered manifest therefore cannot carry a prompt, a local path, a
project or media id, a token or a character name into the draft.
"""

from __future__ import annotations

import builtins
import functools
import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import cast
from urllib.parse import urlencode

from gflow_cli.config import Provider

ISSUES_NEW_URL = "https://github.com/ffroliva/gflow-cli/issues/new"
FORM_TEMPLATE = "bug_report.yml"  # an issue form: prefilled by field id, not by ``body``
UNKNOWN = "unknown"

_OS_FAMILIES = frozenset({"Windows", "Linux", "Darwin"})
# telemetry.note_host's closed enum, mapped to the form's ``host`` dropdown options.
_HOST_OPTIONS = {"flow": "flow.google.com", "labs": "labs.google"}
_PROVIDERS = frozenset(p.value for p in Provider)
# The transports' ``name``s, which ``FlowApiClient`` records on the recorder.
_TRANSPORTS = frozenset({"direct_http", "ui_automation", "evaluate_fetch", "bearer", "sapisidhash"})
# Every ``phase`` a capture call passes (client.py, _flow_session.py, _flow_workspace.py).
_PHASES = frozenset(
    {
        "profile_lease",
        "browser_launch",
        "project.create",
        "project.rename",
        "image_generation",
        "image_batch",
        "image_upscale",
        "character_generation",
        "video_generation",
        "video_extend",
        "video_edit",
        "video_upscale",
    }
)
_MAX_FLAGS = 30
_CRASH_KEY_CAP = 200  # telemetry.crash_key cuts its key at this length

_UUID4 = r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
# ``<correlation id>-<10 hex fingerprint>``: the CLI's uuid4, resolve_correlation_id's
# 12-hex fallback, or the worker's ``wk-<task id>``.
_INCIDENT_ID_RE = re.compile(rf"(?:{_UUID4}|[0-9a-f]{{12}}|wk-{_UUID4})-[0-9a-f]{{10}}")
# PEP 440 public version, optional local segment; no ``-``, so no UUID matches.
_VERSION_RE = re.compile(
    r"\d{1,4}(?:\.\d{1,6}){0,3}(?:(?:a|b|rc)\d{1,4})?(?:\.post\d{1,4})?(?:\.dev\d{1,6})?"
    r"(?:\+(?:[a-z0-9]{1,30}(?:\.[a-z0-9]{1,30}){0,3})?)?"
)
_COMMAND_RE = re.compile(r"[a-z][a-z0-9-]{0,24}(?: [a-z][a-z0-9-]{0,24}){0,3}")
_FLAG_RE = re.compile(r"--?[a-z0-9][a-z0-9-]{0,40}")
_UTC_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{6})?\+00:00")
_CLASS = r"[A-Za-z_][A-Za-z0-9_]{0,63}"
# crash_key's frame tokens: ``<third-party package>`` or ``<module>:<qualname>``.
_FRAME = (
    r"(?:<[A-Za-z_][A-Za-z0-9_]{0,40}>|[a-z_][a-z0-9_.]{0,80}:[A-Za-z_<][A-Za-z0-9_.<>]{0,120})"
)
_HEAD = rf"(?P<cls>{_CLASS})(?: from (?P<cause>{_CLASS}))?"
_FINGERPRINT_RE = re.compile(rf"{_HEAD}(?: at other| <- {_FRAME}(?: <- {_FRAME}){{0,6}})")
_CUT_FINGERPRINT_RE = re.compile(rf"{_HEAD}(?: <- {_FRAME}){{0,6}}")


@dataclass(frozen=True, slots=True)
class FeedbackDraft:
    """A prefilled issue. ``url`` opens GitHub's form; nothing is filed until the user submits."""

    title: str
    body: str
    url: str

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def build_draft(manifest: Mapping[str, object]) -> FeedbackDraft:
    """The issue title, body and prefilled Bug report form URL for one incident manifest."""
    error = _mapping(manifest.get("error"))
    environment = _mapping(manifest.get("environment"))
    command = _match(_COMMAND_RE, manifest.get("command"))
    flags = manifest.get("flags")
    error_class = _known_class(error.get("class"))
    exit_code = _exit_code(error.get("exit_code"))
    version = _match(_VERSION_RE, manifest.get("cli_version"))
    python = _match(_VERSION_RE, manifest.get("python_version"))
    os_family = _enum(_OS_FAMILIES, manifest.get("os_family"))
    browser = _browser_mode(environment.get("headless"))
    provider = _enum(_PROVIDERS, environment.get("provider"))
    host = _enum(frozenset(_HOST_OPTIONS), manifest.get("host"))
    transport = _enum(_TRANSPORTS, manifest.get("transport"))
    problem_type = _enum(_problem_types(), error.get("problem_type"))
    retryable = _yes_no(error.get("retryable"))
    phase = _enum(_PHASES, error.get("phase"))
    fingerprint = _fingerprint(manifest.get("fingerprint"))
    incident = _match(_INCIDENT_ID_RE, manifest.get("incident_id"))
    created = _utc(manifest.get("created_utc"))

    title = f"{command}: {error_class} (exit {exit_code})"
    body = "\n".join(
        [
            "<!-- Drafted by `gflow feedback` from local incident metadata. It holds no",
            "     prompt, path, project or media id, token or error text; the incident id",
            "     is a local correlation id. Review it before you submit. -->",
            "",
            "## What happened",
            "",
            "<!-- What you ran, what you expected and what happened instead. Leave out",
            "     prompts, file paths, project or media ids and anything private. -->",
            "",
            "## Environment",
            "",
            f"- gflow-cli: {version}",
            f"- Python: {python}",
            f"- OS: {os_family}",
            f"- Browser: {browser}, provider {provider}",
            f"- Flow host: {host}",
            "",
            "## Failure",
            "",
            f"- Command: `{command}` with {_flags_text(flags)}",
            f"- Transport: {transport}",
            f"- Error: `{error_class}` ({problem_type})",
            f"- Outcome: exit code {exit_code}, retryable: {retryable}",
            f"- Phase / route: {phase} / -",  # every capture call leaves the route empty
            f"- Fingerprint: `{fingerprint}`",
            f"- Incident: `{incident}` at {created} (the bundle stays on this machine)",
            "",
        ]
    )
    valid_flags = _valid_flags(flags)
    command_line = " ".join(["gflow", command, *(valid_flags or [])])
    problem = {
        "exit_code": int(exit_code) if exit_code != UNKNOWN else UNKNOWN,
        "type": problem_type,
        "class": error_class,
        "retryable": retryable,
        "phase": phase,
        "transport": transport,
        "browser": browser,
        "provider": provider,
        "fingerprint": fingerprint,
        "incident": incident,
        "created_utc": created,
    }
    fields = {
        "template": FORM_TEMPLATE,
        "title": title,
        "version": f"gflow-cli {version}",
        "os": f"{os_family} (Python {python})",
        "command": f"{command_line}\n# flag names only; their values are left out",
        "expected_actual": (
            f"Expected: \nActual: `gflow {command}` failed with {error_class} (exit {exit_code})."
        ),
        "problem": json.dumps(problem, indent=2),
    }
    if host in _HOST_OPTIONS:
        fields["host"] = _HOST_OPTIONS[host]
    return FeedbackDraft(title=title, body=body, url=f"{ISSUES_NEW_URL}?{urlencode(fields)}")


@functools.cache
def _gflow_errors() -> tuple[type[BaseException], ...]:
    from gflow_cli.errors import EXIT_CODE_MAP, GFlowError

    seen: set[type[BaseException]] = {GFlowError}
    stack: list[type[BaseException]] = [GFlowError]
    while stack:
        for sub in stack.pop().__subclasses__():
            if sub not in seen:
                seen.add(sub)
                stack.append(sub)
    return tuple(seen | set(EXIT_CODE_MAP))


@functools.cache
def _known_classes() -> frozenset[str]:
    # The recorder captures gflow's own errors and any unexpected Exception, so a
    # builtin exception class can reach it; third-party classes render ``unknown``.
    builtin = {
        name
        for name, value in vars(builtins).items()
        if isinstance(value, type) and issubclass(value, Exception)
    }
    return frozenset({cls.__name__ for cls in _gflow_errors()} | builtin)


@functools.cache
def _problem_types() -> frozenset[str]:
    types = {getattr(cls, "problem_type", None) for cls in _gflow_errors()}
    return frozenset({t for t in types if isinstance(t, str)} | {"unexpected"})


def _known_class(value: object) -> str:
    return value if isinstance(value, str) and value in _known_classes() else UNKNOWN


def _fingerprint(value: object) -> str:
    if not isinstance(value, str):
        return UNKNOWN
    if _classes_known(_FINGERPRINT_RE.fullmatch(value)):
        return value
    if len(value) == _CRASH_KEY_CAP and " <- " in value:
        # crash_key cut the key mid-frame: keep the frames before the cut.
        kept = value.rsplit(" <- ", 1)[0]
        if _classes_known(_CUT_FINGERPRINT_RE.fullmatch(kept)):
            return f"{kept} <- ..."
    return UNKNOWN


def _classes_known(match: re.Match[str] | None) -> bool:
    if match is None:
        return False
    return all(c is None or c in _known_classes() for c in (match["cls"], match["cause"]))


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


def _utc(value: object) -> str:
    stamp = _match(_UTC_RE, value)
    return stamp if stamp == UNKNOWN else stamp[:19] + "Z"


def _valid_flags(value: object) -> list[str] | None:
    if not isinstance(value, list):
        return None
    flags = cast("list[object]", value)
    if len(flags) > _MAX_FLAGS or not all(_match(_FLAG_RE, f) != UNKNOWN for f in flags):
        return None
    return cast("list[str]", flags)


def _flags_text(value: object) -> str:
    if value is None:
        return "no flags recorded"
    flags = _valid_flags(value)
    if flags is None:
        return f"flags {UNKNOWN}"
    if not flags:
        return "no flags"
    return "flags " + ", ".join(f"`{f}`" for f in flags)
