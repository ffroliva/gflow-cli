"""Draft a GitHub issue from an incident manifest (#1803). Pure: no I/O.

The draft is built from an allow-list that checks content, not only shape: each rendered
value must be one gflow itself writes (a closed enum, a class gflow defines, a command and
its flags from the CLI tree, a ``telemetry.crash_key`` fingerprint whose frames name real
modules and functions, the incident id ``IncidentRecorder`` mints), and anything else
renders ``unknown``. A tampered manifest therefore cannot carry a prompt, a local path, a
project or media id, a token or a character name into the draft. The adapters read the CLI
tree and the source into a ``CliCatalog``, so this module stays free of Click and I/O.
"""

from __future__ import annotations

import builtins
import functools
import json
import re
from collections.abc import Container, Mapping
from dataclasses import asdict, dataclass
from typing import cast
from urllib.parse import urlencode

from gflow_cli.config import Provider

ISSUES_NEW_URL = "https://github.com/ffroliva/gflow-cli/issues/new"
FORM_TEMPLATE = "bug_report.yml"  # an issue form: prefilled by field id, not by ``body``
UNKNOWN = "unknown"

_OS_FAMILIES = frozenset({"Windows", "Linux", "Darwin"})
# telemetry.note_host's closed enum, shown as the host names the form's ``host`` field lists.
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
        "image_layers",
        "image_svg",
        "image_upscale",
        "character_generation",
        "video_generation",
        "video_extend",
        "video_edit",
        "video_upscale",
    }
)
_CRASH_KEY_CAP = 200  # telemetry.crash_key cuts its key at this length

_UUID4 = r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
# ``<correlation id>-<10 hex fingerprint>``: the CLI's uuid4, resolve_correlation_id's
# 12-hex fallback, or the worker's ``wk-<task id>``.
_INCIDENT_ID_RE = re.compile(rf"(?:{_UUID4}|[0-9a-f]{{12}}|wk-{_UUID4})-[0-9a-f]{{10}}")
# PEP 440 public version; no ``-``, so no UUID matches, and no ``+`` local label, which is
# free text (``0.112.0+maria``) that gflow's static version never carries.
_VERSION_RE = re.compile(
    r"\d{1,4}(?:\.\d{1,6}){0,3}(?:(?:a|b|rc)\d{1,4})?(?:\.post\d{1,4})?(?:\.dev\d{1,6})?"
)
_UTC_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{6})?\+00:00")
_CLASS = r"[A-Za-z_][A-Za-z0-9_]{0,63}"
# crash_key's frame tokens: ``<third-party package>`` or ``<module>:<qualname>``.
_FRAME = (
    r"(?:<[A-Za-z_][A-Za-z0-9_]{0,40}>|[a-z_][a-z0-9_.]{0,80}:[A-Za-z_<][A-Za-z0-9_.<>]{0,120})"
)
_HEAD = rf"(?P<cls>{_CLASS})(?: from (?P<cause>{_CLASS}))?"
_FINGERPRINT_RE = re.compile(rf"{_HEAD}(?: at other| <- {_FRAME}(?: <- {_FRAME}){{0,6}})")
_CUT_FINGERPRINT_RE = re.compile(rf"{_HEAD}(?: <- {_FRAME}){{0,6}}")
# The qualname's last part names the function; the code-object names CPython gives a
# lambda, a comprehension or a module body are the only non-identifiers it can hold.
_FUNCTION_RE = re.compile(r"[a-z_][a-z0-9_]*|<(?:lambda|genexpr|listcomp|dictcomp|setcomp|module)>")
_QUALNAME_MARKERS = frozenset(
    {"<locals>", "<lambda>", "<genexpr>", "<listcomp>", "<dictcomp>", "<setcomp>", "<module>"}
)


@dataclass(frozen=True, slots=True)
class CliCatalog:
    """The names gflow itself defines, which the adapters read from its CLI tree and source.

    ``commands`` maps each command path telemetry records to the flag names it can record;
    ``frames`` maps each module name ``crash_key`` writes to the functions and classes the
    module defines; ``packages`` holds the installed top-level packages a ``<package>``
    frame token can name.
    """

    commands: Mapping[str, frozenset[str]]
    frames: Mapping[str, frozenset[str]]
    packages: frozenset[str]


@dataclass(frozen=True, slots=True)
class FeedbackDraft:
    """A prefilled issue. ``url`` opens GitHub's form; nothing is filed until the user submits."""

    title: str
    body: str
    url: str

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def build_draft(manifest: Mapping[str, object], catalog: CliCatalog) -> FeedbackDraft:
    """The issue title, body and prefilled Bug report form URL for one incident manifest."""
    error = _mapping(manifest.get("error"))
    environment = _mapping(manifest.get("environment"))
    command = _enum(catalog.commands, manifest.get("command"))
    flags = manifest.get("flags")
    valid_flags = _valid_flags(flags, catalog.commands.get(command, frozenset()))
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
    fingerprint = _fingerprint(manifest.get("fingerprint"), catalog)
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
            f"- Command: `{command}` with {_flags_text(flags, valid_flags)}",
            f"- Transport: {transport}",
            f"- Error: `{error_class}` ({problem_type})",
            f"- Outcome: exit code {exit_code}, retryable: {retryable}",
            f"- Phase / route: {phase} / -",  # every capture call leaves the route empty
            f"- Fingerprint: `{fingerprint}`",
            f"- Incident: `{incident}` at {created} (the bundle stays on this machine)",
            "",
        ]
    )
    command_line = " ".join(["gflow", command, *valid_flags])
    problem = {
        "exit_code": int(exit_code) if exit_code != UNKNOWN else UNKNOWN,
        "type": problem_type,
        "class": error_class,
        "retryable": retryable,
        "phase": phase,
        "transport": transport,
        "browser": browser,
        "provider": provider,
        "host": _HOST_OPTIONS.get(host, UNKNOWN),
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
    # No ``host`` key: GitHub fills input and textarea fields from the URL, never a dropdown
    # (observed on the live Bug report form, 2026-12-05), so the host rides in ``problem``.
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


def _fingerprint(value: object, catalog: CliCatalog) -> str:
    if not isinstance(value, str) or len(value) > _CRASH_KEY_CAP:
        return UNKNOWN
    if _names_known(_FINGERPRINT_RE.fullmatch(value), catalog):
        return value
    if len(value) == _CRASH_KEY_CAP and " <- " in value:
        # crash_key cut the key mid-frame: keep the frames before the cut.
        kept = value.rsplit(" <- ", 1)[0]
        if _names_known(_CUT_FINGERPRINT_RE.fullmatch(kept), catalog):
            return f"{kept} <- ..."
    return UNKNOWN


def _names_known(match: re.Match[str] | None, catalog: CliCatalog) -> bool:
    if match is None:
        return False
    classes = (match["cls"], match["cause"])
    frames = match.string.split(" <- ")[1:]
    return all(c is None or c in _known_classes() for c in classes) and all(
        _frame_known(frame, catalog) for frame in frames
    )


def _frame_known(frame: str, catalog: CliCatalog) -> bool:
    if frame.startswith("<"):
        return frame[1:-1] in catalog.packages
    module, _, qualname = frame.partition(":")
    if module not in catalog.frames:  # a marker-only qualname must not vouch for its module
        return False
    defined = catalog.frames[module]
    parts = qualname.split(".")
    return bool(_FUNCTION_RE.fullmatch(parts[-1])) and all(
        part in defined or part in _QUALNAME_MARKERS for part in parts
    )


def _mapping(value: object) -> Mapping[str, object]:
    return cast("Mapping[str, object]", value) if isinstance(value, dict) else {}


def _match(pattern: re.Pattern[str], value: object) -> str:
    return value if isinstance(value, str) and pattern.fullmatch(value) else UNKNOWN


def _enum(allowed: Container[str], value: object) -> str:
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


def _valid_flags(value: object, allowed: frozenset[str]) -> list[str]:
    """The recorded flags that are options of the command; any other entry is dropped."""
    if not isinstance(value, list):
        return []
    flags = cast("list[object]", value)
    return list(dict.fromkeys(f for f in flags if isinstance(f, str) and f in allowed))


def _flags_text(value: object, flags: list[str]) -> str:
    if flags:
        return "flags " + ", ".join(f"`{f}`" for f in flags)
    return "no flags" if value == [] else "no flags recorded"
