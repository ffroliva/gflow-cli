"""The feedback draft builder renders allow-listed manifest fields only (#1803)."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote_plus, urlsplit

import pytest
import yaml

from gflow_cli.services import feedback
from gflow_cli.services.feedback import ISSUES_NEW_URL, build_draft

_FORM = Path(__file__).resolve().parents[2] / ".github" / "ISSUE_TEMPLATE" / "bug_report.yml"
_FINGERPRINT = (
    "UiSelectorDriftError from RuntimeError <- <playwright> <- "
    "api._flow_session:FlowSession._raise_with_incident <- cli_video:t2v.<locals>._run"
)
_INCIDENT_ID = "0f1e2d3c-4b5a-4968-8776-655443322110-a1b2c3d4e5"


def _manifest(**overrides: Any) -> dict[str, Any]:
    manifest: dict[str, Any] = {
        "schema": "gflow-incident-v1",
        "incident_id": _INCIDENT_ID,
        "created_utc": "2026-12-05T10:11:12.123456+00:00",
        "cli_version": "0.112.0",
        "python_version": "3.13.1",
        "os_family": "Windows",
        "environment": {"headless": True, "provider": "flow"},
        "command": "video t2v",
        "flags": ["--model", "--json"],
        "host": "flow",
        "transport": "ui_automation",
        "error": {
            "class": "UiSelectorDriftError",
            "problem_type": "https://gflow-cli.dev/errors/ui-selector-drift",
            "exit_code": 23,
            "retryable": False,
            "route": "",
            "phase": "video_generation",
        },
        "fingerprint": _FINGERPRINT,
    }
    manifest.update(overrides)
    return manifest


def _error(**overrides: Any) -> dict[str, Any]:
    error = dict(_manifest()["error"])
    error.update(overrides)
    return error


def _query(url: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(url).query)


def test_a_complete_manifest_renders_every_allow_listed_field() -> None:
    draft = build_draft(_manifest())

    for expected in (
        "0.112.0",
        "3.13.1",
        "Windows",
        "`video t2v`",
        "`--model`",
        "`--json`",
        "UiSelectorDriftError",
        "https://gflow-cli.dev/errors/ui-selector-drift",
        "exit code 23",
        "retryable: no",
        "video_generation",
        "Flow host: flow",
        "headless",
        "ui_automation",
        _INCIDENT_ID,
        "2026-12-05T10:11:12Z",
        _FINGERPRINT,
    ):
        assert expected in draft.body, expected
    assert draft.title == "video t2v: UiSelectorDriftError (exit 23)"


def test_keys_outside_the_allow_list_never_render() -> None:
    draft = build_draft(
        _manifest(
            prompt="a secret prompt",
            artifacts={"sensitive/screenshot.png": "sensitive"},
            notice="notice-canary",
            error=_error(detail="token ya29.secret"),
        )
    )

    for leaked in ("secret", "screenshot", "notice-canary", "ya29"):
        assert leaked not in draft.body
        assert leaked not in unquote_plus(draft.url)


@pytest.mark.parametrize(
    ("overrides", "leaked"),
    [
        ({"command": "t2v --prompt secret"}, "secret"),
        ({"command": "video t2v C:\\Users\\alice\\clip.png"}, "alice"),
        ({"flags": ["--model", "--prompt=secret"]}, "secret"),
        ({"flags": "--prompt secret"}, "secret"),
        ({"cli_version": "0.1 alice@example.com"}, "alice"),
        ({"python_version": "/home/bob/python"}, "bob"),
        ({"os_family": "Windows alice"}, "alice"),
        ({"host": "flow.google.com/project/9f0c"}, "9f0c"),
        ({"transport": "browser secret"}, "secret"),
        ({"incident_id": "../../.ssh/secret"}, "secret"),
        ({"created_utc": "yesterday secret"}, "secret"),
        ({"fingerprint": "Error: SAPISID=secret"}, "secret"),
        ({"environment": {"headless": "secret", "provider": "secret"}}, "secret"),
        ({"error": _error(**{"class": "Bad Class secret"})}, "secret"),
        ({"error": _error(problem_type="https://evil.example/secret")}, "secret"),
        ({"error": _error(phase="phase with secret")}, "secret"),
        ({"error": _error(route="https://flow.google.com/project/secret")}, "secret"),
        ({"error": "secret"}, "secret"),
    ],
)
def test_a_value_failing_its_pattern_renders_unknown(
    overrides: dict[str, Any], leaked: str
) -> None:
    draft = build_draft(_manifest(**overrides))

    assert leaked not in draft.body
    assert leaked not in unquote_plus(draft.url)
    assert "unknown" in draft.body or "-" in draft.body


# Values a tampered manifest could carry. Each is written into every allow-listed field in
# turn; none may reach the title, the body or the prefilled URL.
_SECRETS = (
    "ya29.AbC123secretToken",
    "SID=abc",
    "alice@example.com",
    "C:\\Users\\alice\\clip.png",
    "/home/bob/clip.png",
    "a red fox in snow",
    "9f0c1d2e-3b4a-4c5d-8e7f-001122334455",
    "CAMaJDk5ZmMtbWVkaWEtaWQ",
    "Maria",
)
_TOP_FIELDS = (
    "incident_id",
    "created_utc",
    "cli_version",
    "python_version",
    "os_family",
    "command",
    "host",
    "transport",
    "fingerprint",
)
_ERROR_FIELDS = ("class", "problem_type", "phase", "route")
_ENV_FIELDS = ("provider",)


def _with(path: tuple[str, ...], value: object) -> dict[str, Any]:
    manifest = copy.deepcopy(_manifest())
    target = manifest
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return manifest


_FIELD_PATHS = [
    *((field,) for field in _TOP_FIELDS),
    *(("error", field) for field in _ERROR_FIELDS),
    *(("environment", field) for field in _ENV_FIELDS),
    ("flags",),
]


@pytest.mark.parametrize("secret", _SECRETS)
@pytest.mark.parametrize("path", _FIELD_PATHS, ids="/".join)
def test_no_secret_reaches_the_draft_through_any_allow_listed_field(
    path: tuple[str, ...], secret: str
) -> None:
    draft = build_draft(_with(path, [secret] if path == ("flags",) else secret))

    for shown in (draft.title, draft.body, unquote_plus(draft.url)):
        assert secret not in shown


@pytest.mark.parametrize(
    "value",
    [
        "browser",  # the right shape but no transport records it
        "UiAutomationTransport",
    ],
)
def test_a_transport_outside_the_closed_enum_renders_unknown(value: str) -> None:
    assert "Transport: unknown" in build_draft(_manifest(transport=value)).body


@pytest.mark.parametrize("value", ["NotARealError", "Maria"])
def test_an_error_class_gflow_does_not_define_renders_unknown(value: str) -> None:
    draft = build_draft(_manifest(error=_error(**{"class": value})))

    assert draft.title == "video t2v: unknown (exit 23)"


@pytest.mark.parametrize("value", ["KeyError", "TimeoutError", "ProfileLockedError"])
def test_a_builtin_or_gflow_error_class_renders(value: str) -> None:
    assert value in build_draft(_manifest(error=_error(**{"class": value}))).title


@pytest.mark.parametrize(
    "value",
    [
        "KeyError at other",
        "ProfileLockedError <- api.client:FlowApiClient._acquire_lease",
        "TimeoutError <- <playwright> <- api.client:FlowApiClient.__aenter__ <- <anyio>",
    ],
)
def test_a_fingerprint_crash_key_produces_renders(value: str) -> None:
    assert f"`{value}`" in build_draft(_manifest(fingerprint=value)).body


@pytest.mark.parametrize(
    "value",
    [
        "Maria at other",
        "KeyError from Maria at other",
        "KeyError <- a red fox in snow",
        "KeyError at other and more",
    ],
)
def test_a_fingerprint_outside_the_crash_key_grammar_renders_unknown(value: str) -> None:
    assert "Fingerprint: `unknown`" in build_draft(_manifest(fingerprint=value)).body


def test_a_fingerprint_crash_key_cut_at_200_keeps_its_complete_frames() -> None:
    frame = "api.transports.ui_automation:UiAutomationTransport.generate_video"
    kept = f"UiSelectorDriftError <- {frame} <- {frame}"
    value = (kept + " <- api.transports." + "x" * 200)[:200]  # cut before the frame's ':'

    body = build_draft(_manifest(fingerprint=value)).body

    assert f"`{kept} <- ...`" in body


@pytest.mark.parametrize(
    "value",
    [
        "0f1e2d3c4b5a-a1b2c3d4e5",
        "wk-0f1e2d3c-4b5a-4968-8776-655443322110-a1b2c3d4e5",
        _INCIDENT_ID,
    ],
)
def test_an_incident_id_the_recorder_mints_renders(value: str) -> None:
    assert f"`{value}`" in build_draft(_manifest(incident_id=value)).body


def test_the_route_is_never_read() -> None:
    body = build_draft(_manifest(error=_error(route="images:batchGenerate"))).body

    assert "images:batchGenerate" not in body
    assert "Phase / route: video_generation / -" in body


@pytest.mark.parametrize("value", ["23", True, 23.0, -1, 256, None])
def test_an_exit_code_that_is_not_a_small_int_renders_unknown(value: object) -> None:
    draft = build_draft(_manifest(error=_error(exit_code=value)))

    assert "exit code unknown" in draft.body


def test_a_retryable_that_is_not_a_bool_renders_unknown() -> None:
    assert "retryable: unknown" in build_draft(_manifest(error=_error(retryable="yes"))).body


def test_a_bundle_from_before_the_host_field_renders_unknown() -> None:
    manifest = _manifest()
    del manifest["host"], manifest["flags"]

    draft = build_draft(manifest)

    assert "Flow host: unknown" in draft.body
    assert "no flags recorded" in draft.body
    assert "host" not in _query(draft.url)


def _form_field_ids() -> set[str]:
    form = yaml.safe_load(_FORM.read_text(encoding="utf-8"))
    return {item["id"] for item in form["body"] if "id" in item}


def test_the_url_prefills_the_bug_report_form_by_its_field_ids() -> None:
    draft = build_draft(_manifest())

    parts = urlsplit(draft.url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == ISSUES_NEW_URL
    assert ISSUES_NEW_URL == "https://github.com/ffroliva/gflow-cli/issues/new"
    query = _query(draft.url)
    assert query["template"] == ["bug_report.yml"]
    assert query["title"] == [draft.title]
    assert set(query) - {"template", "title"} <= _form_field_ids()
    assert "body" not in query


def test_the_form_fields_carry_the_draft() -> None:
    query = {key: values[0] for key, values in _query(build_draft(_manifest()).url).items()}

    assert query["version"] == "gflow-cli 0.112.0"
    assert query["os"] == "Windows (Python 3.13.1)"
    assert query["host"] == "flow.google.com"
    assert query["command"].startswith("gflow video t2v --model --json\n")
    assert "UiSelectorDriftError" in query["expected_actual"]
    problem = json.loads(query["problem"])
    assert problem["exit_code"] == 23
    assert problem["type"] == "https://gflow-cli.dev/errors/ui-selector-drift"
    assert problem["fingerprint"] == _FINGERPRINT
    assert problem["incident"] == _INCIDENT_ID


def test_the_host_option_is_one_the_form_offers() -> None:
    form = yaml.safe_load(_FORM.read_text(encoding="utf-8"))
    (host,) = (item for item in form["body"] if item.get("id") == "host")

    for kind in ("flow", "labs"):
        (chosen,) = _query(build_draft(_manifest(host=kind)).url)["host"]
        assert chosen in host["attributes"]["options"]


def test_the_worst_case_manifest_stays_well_under_a_safe_url_length() -> None:
    word = "a" + "b" * 24
    flag = "--" + "f" * 41
    frame = "a" * 80 + ":" + "B" * 100
    version = "9999.999999.999999.999999rc9999.post9999.dev999999+" + ".".join(["z" * 30] * 4)
    manifest = _manifest(
        cli_version=version,
        python_version=version,
        command=" ".join([word] * 4),
        flags=[flag] * 30,
        fingerprint=("IdentityRecheckPendingError from ProfileEngineDowngradeError <- " + frame)[
            :200
        ],
        incident_id="wk-0f1e2d3c-4b5a-4968-8776-655443322110-a1b2c3d4e5",
        error=_error(**{"class": "IdentityRecheckPendingError"}),
    )

    draft = build_draft(manifest)

    assert version in draft.body and flag in draft.body  # the worst case really renders
    assert len(draft.url) < 8000, len(draft.url)


def test_the_draft_is_ascii_for_a_cp1252_console() -> None:
    draft = build_draft(_manifest(os_family="Windows\u2014x"))

    assert draft.body.isascii()
    assert draft.title.isascii()
    assert draft.url.isascii()


def test_the_draft_is_title_body_and_url() -> None:
    assert set(build_draft(_manifest()).as_dict()) == {"title", "body", "url"}


_SRC = Path(__file__).resolve().parents[2] / "src" / "gflow_cli"


def test_the_phase_enum_is_every_phase_a_capture_call_passes() -> None:
    text = "\n".join(path.read_text(encoding="utf-8") for path in _SRC.rglob("*.py"))
    call = r"(?:_raise_with_incident|_capture_incident|capture_metadata_only)\([^)]*?"
    written = set(re.findall(call + r'phase="([^"]+)"', text))

    assert written == feedback._PHASES  # pyright: ignore[reportPrivateUsage]


def test_the_transport_enum_is_every_transport_name() -> None:
    transports = _SRC / "api" / "transports"
    names = {
        name
        for path in transports.rglob("*.py")
        if "drivers" not in path.parts  # UI drivers are not transports
        for name in re.findall(r'^\s+name = "([a-z_]+)"', path.read_text(encoding="utf-8"), re.M)
    }

    assert names == feedback._TRANSPORTS  # pyright: ignore[reportPrivateUsage]
