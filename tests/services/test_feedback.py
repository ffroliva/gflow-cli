"""The feedback draft builder renders allow-listed manifest fields only (#1803)."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from gflow_cli.services.feedback import ISSUES_NEW_URL, build_draft


def _manifest(**overrides: Any) -> dict[str, Any]:
    manifest: dict[str, Any] = {
        "schema": "gflow-incident-v1",
        "incident_id": "a1b2c3d4-5e6f7a8b9c",
        "created_utc": "2026-12-05T10:11:12.123456+00:00",
        "cli_version": "0.112.0",
        "python_version": "3.13.1",
        "os_family": "Windows",
        "environment": {"headless": True, "provider": "flow"},
        "command": "video t2v",
        "flags": ["--model", "--json"],
        "host": "flow",
        "transport": "browser",
        "error": {
            "class": "UiSelectorDriftError",
            "problem_type": "https://gflow-cli.dev/errors/ui-selector-drift",
            "exit_code": 23,
            "retryable": False,
            "route": "",
            "phase": "video_generation",
        },
        "fingerprint": "UiSelectorDriftError <- _submit <- generate_video",
    }
    manifest.update(overrides)
    return manifest


def _error(**overrides: Any) -> dict[str, Any]:
    error = dict(_manifest()["error"])
    error.update(overrides)
    return error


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
        "browser",
        "a1b2c3d4-5e6f7a8b9c",
        "2026-12-05T10:11:12Z",
        "UiSelectorDriftError <- _submit <- generate_video",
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
        assert leaked not in draft.url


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
    assert leaked not in draft.url
    assert "unknown" in draft.body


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


def test_the_url_prefills_github_new_issue_with_title_and_body() -> None:
    draft = build_draft(_manifest())

    parts = urlsplit(draft.url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == ISSUES_NEW_URL
    assert ISSUES_NEW_URL == "https://github.com/ffroliva/gflow-cli/issues/new"
    query = parse_qs(parts.query)
    assert query["title"] == [draft.title]
    assert query["body"] == [draft.body]
    assert draft.url_truncated is False


def test_a_url_over_the_cap_truncates_the_body_with_a_marker() -> None:
    draft = build_draft(_manifest(), max_url_length=900)

    assert len(draft.url) <= 900
    assert draft.url_truncated is True
    url_body = parse_qs(urlsplit(draft.url).query)["body"][0]
    assert url_body.endswith("(truncated: run `gflow feedback` for the full draft)")
    assert draft.body not in url_body  # the full body is still returned on its own


def test_the_draft_is_ascii_for_a_cp1252_console() -> None:
    draft = build_draft(_manifest(os_family="Windows\u2014x"))

    assert draft.body.isascii()
    assert draft.title.isascii()
    assert draft.url.isascii()


def test_as_dict_carries_the_draft_and_no_path() -> None:
    assert set(build_draft(_manifest()).as_dict()) == {"title", "body", "url", "url_truncated"}
