"""Pins the `gflow config` key registry to the keys the code actually reads (#1726)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal, get_origin

import pytest
from pydantic import AliasChoices, SecretStr

from gflow_cli.config import Settings
from gflow_cli.services import config_keys
from gflow_cli.services.config_keys import REGISTRY, is_gflow_key, lookup, spellings, suggest

ROOT = Path(__file__).resolve().parents[2]
_KEY = r"(?:GFLOW|FLOW_CLI)_[A-Z0-9_]+"

# Keys named in .env.template that are not registry keys, with the reason.
TEMPLATE_EXCLUSIONS = {
    "GFLOW_CLI_GEMINI_API_KEY": "removed in v0.46.0; the template only documents the removal",
    "GFLOW_CLI_GEMINI_MODEL": "removed in v0.46.0; the template only documents the removal",
}
# Literals read in src/ that are not configuration keys, with the reason.
SOURCE_EXCLUSIONS: dict[str, str] = {}


def _settings_spellings(field: str) -> tuple[str, ...]:
    alias = Settings.model_fields[field].validation_alias
    if isinstance(alias, AliasChoices):
        return tuple(str(choice) for choice in alias.choices)
    if isinstance(alias, str):
        return (alias,)
    return (f"GFLOW_CLI_{field.upper()}",)


def _specs_by_field() -> dict[str, list[config_keys.KeySpec]]:
    found: dict[str, list[config_keys.KeySpec]] = {}
    for spec in {id(s): s for s in REGISTRY.values()}.values():
        if spec.field is not None:
            found.setdefault(spec.field, []).append(spec)
    return found


def test_every_settings_field_has_exactly_one_entry() -> None:
    by_field = _specs_by_field()
    assert set(by_field) == set(Settings.model_fields)
    assert all(len(specs) == 1 for specs in by_field.values())


def test_spellings_follow_each_fields_alias_choices_in_order() -> None:
    for field, (spec,) in _specs_by_field().items():
        assert spellings(spec) == _settings_spellings(field), field


def test_every_secret_field_is_sensitive() -> None:
    checked = 0
    for field, (spec,) in _specs_by_field().items():
        if Settings.model_fields[field].annotation in (SecretStr | None, SecretStr):
            assert spec.sensitive, field
            checked += 1
    assert checked > 0


def test_environment_only_set_is_exactly_the_documented_one() -> None:
    env_only = {s.name for s in set(REGISTRY.values()) if not s.file_effective}
    assert env_only == {
        "GFLOW_CLI_ENV_FILE",
        "GFLOW_CLI_EXPERIMENTAL_TRANSPORTS",
        "GFLOW_CLI_PROJECT_NAME",
        "GFLOW_CLI_AUTH_BROWSER",
        "GFLOW_CLI_LOG_REQUEST_HEADERS",
    }


def test_delegated_set_is_exactly_the_documented_one() -> None:
    delegated = {s.name: s.delegation for s in set(REGISTRY.values()) if s.delegation}
    assert delegated == {"GFLOW_CLI_PROFILE": "profile", "GFLOW_CLI_TELEMETRY": "telemetry"}


def test_sensitive_set_is_exactly_the_documented_one() -> None:
    sensitive = {s.name for s in REGISTRY.values() if s.sensitive}
    assert sensitive == {
        "GFLOW_CLI_LLM_API_KEY",
        "GFLOW_CLI_GEMINI_TTS_API_KEY",
        "GFLOW_CLI_GEMINI_MEDIA_API_KEY",
        "ELEVENLABS_API_KEY",
        "GFLOW_CLI_DAEMON_TOKEN",
        "GFLOW_CLI_BROWSER_PROXY",
    }
    assert lookup("GFLOW_CLI_BROWSER_PROXY").mask_tail is False  # type: ignore[union-attr]
    assert lookup("GFLOW_DAEMON_TOKEN") is lookup("GFLOW_CLI_DAEMON_TOKEN")


def test_every_key_that_can_hold_a_url_hides_its_credentials() -> None:
    """A URL's user:password@ is a credential: a new URL-valued key must say how it is hidden.

    Matched by name; a key holding a fixed set of choices (a ``Literal``) cannot hold one.
    """
    url_like = re.compile(r"(URL|URI|ENDPOINT|PROXY|HOST|SERVER|DSN|ADDR(ESS)?)$")

    def fixed_choices(field: str | None) -> bool:
        info = Settings.model_fields.get(field or "")
        return info is not None and get_origin(info.annotation) is Literal

    unhidden = {
        s.name
        for s in REGISTRY.values()
        if url_like.search(s.name) and not (s.url or s.sensitive or fixed_choices(s.field))
    }
    assert unhidden == set()
    assert {s.name for s in REGISTRY.values() if s.url} == {
        "GFLOW_CLI_LLM_BASE_URL",
        "GFLOW_CLI_STORAGE_URI",
    }


def test_keys_outside_settings_and_their_flags() -> None:
    outside = {s.name for s in REGISTRY.values() if s.field is None}
    assert outside == {
        "GFLOW_CLI_ENV_FILE",
        "GFLOW_CLI_PROJECT_NAME",
        "GFLOW_CLI_AUTH_BROWSER",
        "GFLOW_CLI_LOG_REQUEST_HEADERS",
        "GFLOW_CLI_EXPERIMENTAL_TRANSPORTS",
        "GFLOW_CLI_TELEMETRY",
    }
    assert lookup("GFLOW_CLI_EXPERIMENTAL_TRANSPORTS").file_effective is False  # type: ignore[union-attr]
    assert lookup("GFLOW_CLI_TELEMETRY").delegation == "telemetry"  # type: ignore[union-attr]
    assert lookup("GFLOW_CLI_PROFILE").delegation == "profile"  # type: ignore[union-attr]
    assert lookup("GFLOW_MCP_NO_SPEND").name == "GFLOW_MCP_NO_SPEND"  # type: ignore[union-attr]


def test_deprecated_keys_name_their_replacement() -> None:
    expected = {
        "GFLOW_CLI_HEADLESS": "GFLOW_CLI_BROWSER_VISIBILITY",
        "GFLOW_CLI_PREFER_CLASSIC": "GFLOW_CLI_UI_MODE",
        "GFLOW_CLI_FORCE_AGENT_UI": "GFLOW_CLI_UI_MODE",
    }
    for name, replacement in expected.items():
        assert lookup(name).deprecated_by == replacement  # type: ignore[union-attr]
    assert {s.name for s in REGISTRY.values() if s.deprecated_by} == set(expected)
    assert all(s.deprecated_by in REGISTRY for s in REGISTRY.values() if s.deprecated_by)


def test_every_template_key_is_in_the_registry() -> None:
    text = (ROOT / ".env.template").read_text(encoding="utf-8")
    keys = set(re.findall(rf"\b{_KEY}", text)) - set(TEMPLATE_EXCLUSIONS)
    assert not {k for k in keys if k not in REGISTRY}


def test_every_key_read_in_src_is_in_the_registry() -> None:
    pattern = re.compile(
        rf"(?:os\.getenv\(|os\.environ\.get\(|os\.environ\[|envvar=)\s*[\"']({_KEY})[\"']"
    )
    read: set[str] = set()
    for path in (ROOT / "src" / "gflow_cli").rglob("*.py"):
        read.update(pattern.findall(path.read_text(encoding="utf-8")))
    assert read, "the source scan found nothing; the pattern is broken"
    assert not {k for k in read - set(SOURCE_EXCLUSIONS) if k not in REGISTRY}


def test_lookup_is_case_insensitive_and_resolves_aliases() -> None:
    spec = lookup("gflow_cli_max_credits")
    assert spec is not None and spec.name == "GFLOW_CLI_MAX_CREDITS"
    assert lookup("gflow_daemon_port") is lookup("GFLOW_CLI_DAEMON_PORT")
    assert lookup("NOPE") is None


def test_suggest_returns_the_closest_canonical_name() -> None:
    assert suggest("GFLOW_CLI_MAX_CREDIT") == "GFLOW_CLI_MAX_CREDITS"
    assert suggest("NOPE") is None


def test_is_gflow_key() -> None:
    assert is_gflow_key("gflow_cli_x") and is_gflow_key("FLOW_CLI_X")
    assert not is_gflow_key("PATH")


@pytest.mark.parametrize("name", ["GFLOW_CLI_LLM_TIMEOUT", "GFLOW_CLI_LLM_MAX_TOTAL_SECONDS"])
def test_prompt_tool_timeout_keys_are_registered(name: str) -> None:
    spec = REGISTRY.get(name)
    assert spec is not None
    assert not spec.sensitive
