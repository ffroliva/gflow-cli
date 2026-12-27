"""The `gflow config` service: origins, masking, isolated validation and writes (#1726)."""

from __future__ import annotations

import dataclasses
import json
import os
from enum import Enum
from pathlib import Path

import pytest
from pydantic import SecretStr

from gflow_cli import profile_store, telemetry
from gflow_cli.config import Settings, reset_settings
from gflow_cli.errors import ConfigurationError
from gflow_cli.services import config_store
from gflow_cli.services.config_keys import REGISTRY, is_gflow_key, lookup
from gflow_cli.services.config_store import ConfigUsageError

DOTS = "•" * 4
WRITABLE = sorted(
    spec.name
    for spec in set(REGISTRY.values())
    if spec.delegation is None and spec.deprecated_by is None and spec.file_effective
)
PATH_KEYS = {"GFLOW_CLI_HOME", "GFLOW_CLI_OUTPUT_DIR", "GFLOW_CLI_DB_PATH", "GFLOW_CLI_HAR_PATH"}
# A valid value per writable key, different from its default; path keys get a native tmp path.
SAMPLES = {
    "GFLOW_CLI_EXIT_CODES": "2",
    "GFLOW_CLI_MAX_CREDITS": "7",
    "GFLOW_CLI_STORAGE_URI": "memory://bucket/x",
    "GFLOW_CLI_HISTORY_PROMPTS": "redacted",
    "GFLOW_CLI_PROVIDER": "official",
    "GFLOW_CLI_LLM_BASE_URL": "https://llm.example.invalid/v1",
    "GFLOW_CLI_LLM_TIMEOUT": "45.0",
    "GFLOW_CLI_LLM_MAX_TOTAL_SECONDS": "90.0",
    "GFLOW_CLI_LLM_API_KEY": "sk-test 'q' #1 \\ end",
    "GFLOW_CLI_GEMINI_TTS_API_KEY": "AIza-test-1234567890",
    "GFLOW_CLI_GEMINI_MEDIA_API_KEY": "AIza-media-1234567890",
    "GFLOW_CLI_GEMINI_STORE": "false",
    "ELEVENLABS_API_KEY": "sk-test-elevenlabs-1234",
    "GFLOW_CLI_LLM_MODEL": "vendor/model name",
    "GFLOW_CLI_TRANSCRIBE_MODEL": "whisper-2",
    "GFLOW_CLI_TRANSPORT": "ui",
    "GFLOW_CLI_AUTH_LOGIN_TIMEOUT": "30",
    "GFLOW_CLI_CONCURRENCY": "3",
    "GFLOW_CLI_UPDATE_CHECK": "false",
    "GFLOW_CLI_LEASE_WAIT_SECONDS": "7.5",
    "GFLOW_CLI_BROWSER_VISIBILITY": "headed",
    "GFLOW_CLI_BROWSER_WINDOW_POSITION": "10,20",
    "GFLOW_CLI_LOCALE": "pt-BR",
    "GFLOW_CLI_BROWSER_PROXY": "http://127.0.0.1:9",
    "GFLOW_CLI_PROJECT": "abc-123",
    "GFLOW_CLI_BROWSER_ENGINE": "patchright",
    "GFLOW_CLI_FLOW_HOST": "labs.google",
    "GFLOW_CLI_WIRE_READS": "false",
    "GFLOW_CLI_WIRE_WRITES": "true",
    "GFLOW_CLI_AGENT_CENTRIC_COMPOSER": "true",
    "GFLOW_CLI_AGENT_CONFIRM": "never",
    "GFLOW_CLI_UI_MODE": "classic",
    "GFLOW_CLI_JITTER_RANGE": "1-2",
    "GFLOW_CLI_MCP_INPUT_DIRS": str(Path(__file__).parent),
    "GFLOW_CLI_INCIDENT_CAPTURE": "false",
    "GFLOW_CLI_DEBUG_TRACEBACK": "true",
    "GFLOW_CLI_LOG_LEVEL": "DEBUG",
    "GFLOW_CLI_LOG_FORMAT": "json",
    "GFLOW_CLI_DAEMON_TOKEN": "tok 'x' 1234567890",
    "GFLOW_CLI_DAEMON_PORT": "8123",
    "GFLOW_MCP_NO_SPEND": "1",
}
INVALID = {
    "GFLOW_CLI_MAX_CREDITS": "-1",
    "GFLOW_CLI_STORAGE_URI": "ftp://bucket",
    "GFLOW_CLI_HISTORY_PROMPTS": "sometimes",
    "GFLOW_CLI_PROVIDER": "nope",
    "GFLOW_CLI_LLM_BASE_URL": "not-a-url",
    "GFLOW_CLI_LLM_TIMEOUT": "0",
    "GFLOW_CLI_LLM_MAX_TOTAL_SECONDS": "soon",
    "GFLOW_CLI_AUTH_LOGIN_TIMEOUT": "soon",
    "GFLOW_CLI_CONCURRENCY": "many",
    "GFLOW_CLI_GEMINI_STORE": "maybe",
    "GFLOW_CLI_UPDATE_CHECK": "maybe",
    "GFLOW_CLI_LEASE_WAIT_SECONDS": "long",
    "GFLOW_CLI_BROWSER_VISIBILITY": "invisible",
    "GFLOW_CLI_BROWSER_PROXY": "http://user:hunter2secret@127.0.0.1:9",
    "GFLOW_CLI_PROJECT": "not a project id",
    "GFLOW_CLI_BROWSER_ENGINE": "netscape",
    "GFLOW_CLI_FLOW_HOST": "example.com",
    "GFLOW_CLI_WIRE_READS": "maybe",
    "GFLOW_CLI_WIRE_WRITES": "maybe",
    "GFLOW_CLI_AGENT_CENTRIC_COMPOSER": "maybe",
    "GFLOW_CLI_AGENT_CONFIRM": "sometimes",
    "GFLOW_CLI_UI_MODE": "retro",
    "GFLOW_CLI_JITTER_RANGE": "5-1",
    "GFLOW_CLI_MCP_INPUT_DIRS": "relative",
    "GFLOW_CLI_INCIDENT_CAPTURE": "maybe",
    "GFLOW_CLI_DEBUG_TRACEBACK": "maybe",
    "GFLOW_CLI_LOG_LEVEL": "LOUD",
    "GFLOW_CLI_LOG_FORMAT": "xml",
    "GFLOW_CLI_DAEMON_PORT": "http",
}
# Writable keys whose type accepts any single-line string, so no invalid value exists.
ALWAYS_VALID = {
    *PATH_KEYS,
    "GFLOW_CLI_EXIT_CODES",
    "GFLOW_CLI_LLM_API_KEY",
    "GFLOW_CLI_GEMINI_TTS_API_KEY",
    "GFLOW_CLI_GEMINI_MEDIA_API_KEY",
    "ELEVENLABS_API_KEY",
    "GFLOW_CLI_LLM_MODEL",
    "GFLOW_CLI_TRANSCRIBE_MODEL",
    "GFLOW_CLI_TRANSPORT",
    "GFLOW_CLI_BROWSER_WINDOW_POSITION",
    "GFLOW_CLI_LOCALE",
    "GFLOW_CLI_DAEMON_TOKEN",
    "GFLOW_MCP_NO_SPEND",
}
CRLF_HOME = b"# machine settings\r\nGFLOW_CLI_CONCURRENCY=2\r\n"


@pytest.fixture(autouse=True)
def files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """``(<home>/.env, ./.env)`` in an empty home and working directory, environment scrubbed."""
    for name in list(os.environ):
        if is_gflow_key(name) or name.upper() in {*REGISTRY, "DO_NOT_TRACK"}:
            monkeypatch.delenv(name)
    home, work = tmp_path / "home", tmp_path / "work"
    home.mkdir()
    work.mkdir()
    monkeypatch.setenv("GFLOW_CLI_HOME", str(home))
    monkeypatch.chdir(work)
    reset_settings()
    return home / ".env", work / ".env"


def _render(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Enum):
        return str(value.value)
    return str(value)


def _sample(name: str, tmp_path: Path) -> str:
    if name in PATH_KEYS:
        return str(tmp_path / "samples" / name.lower())
    return SAMPLES[name]


# --- registry coverage of the tables above -----------------------------------------------


def test_every_writable_key_has_a_sample_and_an_invalid_value_or_a_reason() -> None:
    assert set(SAMPLES) | PATH_KEYS == set(WRITABLE)
    assert set(INVALID) | ALWAYS_VALID == set(WRITABLE)
    assert not set(INVALID) & ALWAYS_VALID


# --- S30: every writable key takes effect from the file it is written to ----------------


@pytest.mark.parametrize("name", WRITABLE)
def test_written_value_reads_back_through_settings(
    name: str, files: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home_env, local_env = files
    value = _sample(name, tmp_path)
    local = name == "GFLOW_CLI_HOME"
    if local:
        # <home>/.env cannot move home: the key is written to ./.env, which replaces this line.
        monkeypatch.delenv("GFLOW_CLI_HOME")
        local_env.write_text(f"GFLOW_CLI_HOME={tmp_path / 'first'}\n", encoding="utf-8")

    assert config_store.set_value(name, value, local=local) == []

    spec = lookup(name)
    assert spec is not None and spec.field is not None
    assert _render(getattr(Settings(), spec.field)) == value
    entry = config_store.get(name)
    assert entry.origin == ("./.env" if local else "<home>/.env")
    assert entry.path == str(local_env if local else home_env)
    shown = config_store.mask(spec, value) if spec.sensitive else value
    assert entry.value == shown


# --- S9: an invalid value is refused and the file is left byte-identical ----------------


@pytest.mark.parametrize("name", sorted(INVALID))
def test_invalid_value_is_refused_and_file_untouched(name: str, files: tuple[Path, Path]) -> None:
    home_env, _ = files
    home_env.write_bytes(CRLF_HOME)
    bad = INVALID[name]

    with pytest.raises(ConfigUsageError) as info:
        config_store.set_value(name, bad, local=False)

    assert home_env.read_bytes() == CRLF_HOME
    assert name in str(info.value)
    spec = lookup(name)
    assert spec is not None
    if spec.sensitive:
        assert bad not in str(info.value)
        assert "hunter2secret" not in str(info.value)


@pytest.mark.parametrize("raw", ["ftp://s3cr3t-bucket", "ftp://s3cr3t\\bucket"])
def test_validate_hides_a_sensitive_value_the_validator_echoes(raw: str) -> None:
    plain = lookup("GFLOW_CLI_STORAGE_URI")
    assert plain is not None
    with pytest.raises(ConfigUsageError) as echoed:
        config_store.validate(plain, raw)
    assert "s3cr3t" in str(echoed.value)
    assert not str(echoed.value).startswith("Value error")

    secret = dataclasses.replace(plain, sensitive=True)
    with pytest.raises(ConfigUsageError) as hidden:
        config_store.validate(secret, raw)
    assert "s3cr3t" not in str(hidden.value)
    assert "invalid value" in str(hidden.value)


@pytest.mark.parametrize("value", ["two\nlines", "carriage\rreturn", "nul\0byte", "${HOME}/x"])
def test_value_a_dotenv_line_cannot_carry_is_refused_without_echo(
    value: str, files: tuple[Path, Path]
) -> None:
    home_env, _ = files
    home_env.write_bytes(CRLF_HOME)
    with pytest.raises(ConfigUsageError) as info:
        config_store.set_value("GFLOW_CLI_LLM_API_KEY", value, local=False)
    assert home_env.read_bytes() == CRLF_HOME
    assert value not in str(info.value)


# --- S10: one field is validated alone ---------------------------------------------------


def test_candidate_is_validated_alone(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, local_env = files
    monkeypatch.setenv("GFLOW_CLI_CONCURRENCY", "many")
    local_env.write_text("GFLOW_CLI_UI_MODE=retro\n", encoding="utf-8")

    config_store.set_value("GFLOW_CLI_MAX_CREDITS", "5", local=False)
    with pytest.raises(ConfigUsageError) as info:
        config_store.set_value("GFLOW_CLI_MAX_CREDITS", "-1", local=False)
    assert "greater than or equal to 0" in str(info.value)


# --- S7, S8: masking ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "value", "shown"),
    [
        ("GFLOW_CLI_LLM_API_KEY", "sk-abcdefgh1234", DOTS + "1234"),
        ("GFLOW_CLI_LLM_API_KEY", "sk-abcd1234", DOTS),
        ("GFLOW_CLI_DAEMON_TOKEN", "token-abcdefgh9876", DOTS + "9876"),
        ("GFLOW_CLI_BROWSER_PROXY", "http://127.0.0.1:7897", DOTS),
    ],
)
def test_sensitive_values_are_masked_in_get_and_json(
    name: str, value: str, shown: str, files: tuple[Path, Path]
) -> None:
    home_env, _ = files
    home_env.write_text(f"{name}={value}\n", encoding="utf-8")

    assert config_store.get(name).value == shown
    assert config_store.get(name).sensitive is True
    dumped = json.dumps(
        config_store.as_json(show_origin=True, include_unset=True), ensure_ascii=False
    )
    assert value not in dumped
    assert shown in dumped


def test_unknown_key_with_a_secret_is_reported_by_name_only(files: tuple[Path, Path]) -> None:
    home_env, local_env = files
    home_env.write_text("GFLOW_CLI_LLM_API_KY=sk-leaked-0000\nOTHER=1\n", encoding="utf-8")
    local_env.write_text("flow_cli_thing=sk-leaked-1111\nGFLOW_CLI_MAX_CREDITS=3\n", "utf-8")

    unknown = config_store.unknown_keys()

    assert unknown == [
        ("flow_cli_thing", str(local_env)),
        ("GFLOW_CLI_LLM_API_KY", str(home_env)),
    ]
    document = config_store.as_json(show_origin=True, include_unset=True)
    assert document["unknown"] == [{"key": k, "path": p} for k, p in unknown]
    assert "sk-leaked" not in json.dumps(document)


# --- S25, S35: origins -------------------------------------------------------------------


def test_origin_env_local_home_default(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    home_env, local_env = files
    assert config_store.get("GFLOW_CLI_MAX_CREDITS") == config_store.Entry(
        "GFLOW_CLI_MAX_CREDITS", None, "default", None, False
    )
    concurrency = config_store.get("GFLOW_CLI_CONCURRENCY")
    assert (concurrency.value, concurrency.effective, concurrency.state) == (None, "1", "unset")

    home_env.write_text("GFLOW_CLI_MAX_CREDITS=3\n", encoding="utf-8")
    entry = config_store.get("gflow_cli_max_credits")
    assert (entry.value, entry.origin, entry.path) == ("3", "<home>/.env", str(home_env))

    local_env.write_text("gflow_cli_max_credits=2\n", encoding="utf-8")
    entry = config_store.get("GFLOW_CLI_MAX_CREDITS")
    assert (entry.key, entry.value, entry.origin) == ("gflow_cli_max_credits", "2", "./.env")
    assert entry.path == str(local_env)
    assert Path(entry.path).is_absolute()

    monkeypatch.setenv("GFLOW_CLI_MAX_CREDITS", "1")
    entry = config_store.get("GFLOW_CLI_MAX_CREDITS")
    assert (entry.value, entry.origin, entry.path) == ("1", "env", None)


def test_defaults_are_rendered_as_dotenv_text() -> None:
    assert config_store.get("GFLOW_CLI_UPDATE_CHECK").effective == "true"
    assert config_store.get("GFLOW_CLI_LOG_LEVEL").effective == "WARNING"
    assert config_store.get("GFLOW_CLI_LEASE_WAIT_SECONDS").effective == "0.0"
    assert config_store.get("GFLOW_CLI_OUTPUT_DIR").effective == str(
        Settings.model_fields["output_dir"].get_default(call_default_factory=True)
    )
    assert config_store.get("GFLOW_CLI_PROJECT_NAME").effective is None


def test_alias_precedence_follows_settings_across_files(files: tuple[Path, Path]) -> None:
    home_env, local_env = files
    home_env.write_text("GFLOW_CLI_DAEMON_PORT=1111\n", encoding="utf-8")
    local_env.write_text("GFLOW_DAEMON_PORT=2222\n", encoding="utf-8")

    entry = config_store.get("GFLOW_DAEMON_PORT")

    assert str(Settings().daemon_port) == entry.value == "1111"
    assert (entry.key, entry.origin) == ("GFLOW_CLI_DAEMON_PORT", "<home>/.env")


def test_profile_origin_is_environment_or_config_toml(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    home_env, _ = files
    assert config_store.get("GFLOW_CLI_PROFILE").origin == "default"

    profile_store.profile_dir("work").mkdir(parents=True)
    profile_store.profile_dir("play").mkdir(parents=True)
    profile_store.set_default_profile("work")
    entry = config_store.get("GFLOW_CLI_PROFILE")
    assert (entry.value, entry.origin) == ("work", "config.toml")
    assert entry.path == str(profile_store.config_path())
    assert entry.note is None

    home_env.write_text("GFLOW_CLI_PROFILE=stale\n", encoding="utf-8")
    monkeypatch.setenv("GFLOW_CLI_PROFILE", "play")
    entry = config_store.get("GFLOW_CLI_PROFILE")
    assert (entry.value, entry.origin) == ("play", "env")
    assert entry.note is not None and "no effect" in entry.note


def test_environment_only_key_found_in_a_file_has_a_note(files: tuple[Path, Path]) -> None:
    _, local_env = files
    local_env.write_text("GFLOW_CLI_PROJECT_NAME=demo\n", encoding="utf-8")
    entry = config_store.get("GFLOW_CLI_PROJECT_NAME")
    assert (entry.value, entry.origin, entry.path) == (None, "default", None)
    assert entry.note == "no effect from a file: environment-only"


def test_home_found_only_in_the_home_file_has_a_note(
    files: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home_env, local_env = files
    home_env.write_text(f"GFLOW_CLI_HOME={tmp_path / 'moved'}\n", encoding="utf-8")
    note = "no effect from <home>/.env: the home is resolved before that file is read"

    entry = config_store.get("GFLOW_CLI_HOME")
    assert (entry.value, entry.origin, entry.note) == (str(home_env.parent), "env", note)

    monkeypatch.delenv("GFLOW_CLI_HOME")
    local_env.write_text(f"GFLOW_CLI_HOME={home_env.parent}\n", encoding="utf-8")
    entry = config_store.get("GFLOW_CLI_HOME")
    assert (entry.value, entry.origin, entry.note) == (str(home_env.parent), "./.env", note)
    assert entry.path == str(local_env)


def test_empty_profile_in_the_environment_counts_as_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile_store.profile_dir("work").mkdir(parents=True)
    profile_store.set_default_profile("work")
    monkeypatch.setenv("GFLOW_CLI_PROFILE", "")
    entry = config_store.get("GFLOW_CLI_PROFILE")
    assert (entry.value, entry.origin) == ("work", "config.toml")


def test_single_auto_picked_profile_reports_default() -> None:
    profile_store.profile_dir("solo").mkdir(parents=True)
    profile_store.config_path().write_text("", encoding="utf-8")
    entry = config_store.get("GFLOW_CLI_PROFILE")
    assert (entry.value, entry.effective) == (None, "solo")
    assert (entry.origin, entry.path) == ("default", None)


@pytest.mark.parametrize(
    ("where", "line", "origin", "note"),
    [
        ("env", ("GFLOW_CLI_TELEMETRY", "0"), "env", None),
        ("local", ("GFLOW_CLI_TELEMETRY", "off"), "./.env", None),
        ("home", ("DO_NOT_TRACK", "1"), "<home>/.env", "DO_NOT_TRACK"),
        ("home", ("GFLOW_CLI_TELEMETRY", "1"), "default", None),
    ],
)
def test_telemetry_origin_names_the_source_that_switches_it_off(
    where: str,
    line: tuple[str, str],
    origin: str,
    note: str | None,
    files: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home_env, local_env = files
    if where == "env":
        monkeypatch.setenv(*line)
    else:
        target = local_env if where == "local" else home_env
        target.write_text(f"{line[0]}={line[1]}\n", encoding="utf-8")

    entry = config_store.get("GFLOW_CLI_TELEMETRY")

    assert entry.origin == origin
    assert entry.effective == ("on" if origin == "default" else "off")
    assert entry.value == (None if origin == "default" else "off")
    if origin in ("./.env", "<home>/.env"):
        assert entry.path == str(local_env if where == "local" else home_env)
    assert (entry.note is None) if note is None else (note in (entry.note or ""))


def test_telemetry_checks_every_case_variant_in_a_file(files: tuple[Path, Path]) -> None:
    _, local_env = files
    local_env.write_text(
        "GFLOW_CLI_TELEMETRY=1\ngflow_cli_telemetry=off\nGflow_Cli_Telemetry=1\n", encoding="utf-8"
    )
    entry = config_store.get("GFLOW_CLI_TELEMETRY")
    assert (entry.value, entry.origin) == ("off", "./.env")


def test_the_last_case_variant_in_a_file_wins_as_in_settings(files: tuple[Path, Path]) -> None:
    home_env, _ = files
    home_env.write_text("GFLOW_CLI_MAX_CREDITS=3\ngflow_cli_max_credits=5\n", encoding="utf-8")
    entry = config_store.get("GFLOW_CLI_MAX_CREDITS")
    assert str(Settings().max_credits) == entry.value == "5"
    assert entry.key == "gflow_cli_max_credits"


def test_telemetry_origin_is_the_state_file_when_opted_out(files: tuple[Path, Path]) -> None:
    home_env, _ = files
    (home_env.parent / telemetry.OFF_FILE).write_text("", encoding="utf-8")
    entry = config_store.get("GFLOW_CLI_TELEMETRY")
    assert (entry.value, entry.origin) == ("off", "telemetry")
    assert entry.path == str(home_env.parent / telemetry.OFF_FILE)


def test_entries_lists_explicit_values_unless_unset_included(files: tuple[Path, Path]) -> None:
    home_env, _ = files
    home_env.write_text("GFLOW_CLI_MAX_CREDITS=3\n", encoding="utf-8")

    explicit = {e.key: e for e in config_store.entries(include_unset=False)}
    everything = config_store.entries(include_unset=True)

    assert set(explicit) == {"GFLOW_CLI_MAX_CREDITS", "GFLOW_CLI_HOME"}
    assert len(everything) == len(set(REGISTRY.values()))
    assert {e.key for e in everything} >= {"GFLOW_CLI_LLM_API_KEY", "GFLOW_CLI_TELEMETRY"}


def test_as_json_shape(files: tuple[Path, Path]) -> None:
    home_env, local_env = files
    home_env.write_text("GFLOW_CLI_MAX_CREDITS=3\n", encoding="utf-8")

    plain = config_store.as_json(show_origin=False, include_unset=False)
    with_origin = config_store.as_json(show_origin=True, include_unset=False)

    assert plain["schema"] == 1
    assert plain["paths"] == {"home": str(home_env), "local": str(local_env)}
    row = {"key": "GFLOW_CLI_MAX_CREDITS", "state": "set", "value": "3", "effective": "3"}
    assert {**row, "sensitive": False, "via": None} in plain["settings"]
    assert {
        **row,
        "sensitive": False,
        "via": None,
        "origin": "<home>/.env",
        "path": str(home_env),
        "note": None,
    } in with_origin["settings"]
    assert plain["unknown"] == []


def test_an_invalid_file_value_does_not_stop_reading(files: tuple[Path, Path]) -> None:
    _, local_env = files
    local_env.write_text("GFLOW_CLI_MAX_CREDITS=-1\n", encoding="utf-8")

    entries = {e.key: e for e in config_store.entries(include_unset=True)}

    assert entries["GFLOW_CLI_MAX_CREDITS"].value == "-1"
    assert entries["GFLOW_CLI_PROFILE"].value is None
    assert config_store.unset_value("GFLOW_CLI_MAX_CREDITS", local=True) == []
    assert local_env.read_text(encoding="utf-8") == ""


@pytest.mark.parametrize("explicit", [True, False])
def test_profile_keeps_its_value_and_origin_while_a_file_value_is_invalid(
    files: tuple[Path, Path], explicit: bool
) -> None:
    _, local_env = files
    profile_store.profile_dir("work").mkdir(parents=True)
    config = profile_store.config_path()
    if explicit:
        profile_store.set_default_profile("work")
    local_env.write_text("GFLOW_CLI_MAX_CREDITS=-1\n", encoding="utf-8")
    reset_settings()  # a cached valid Settings would hide the invalid value

    entry = config_store.get("GFLOW_CLI_PROFILE")

    if explicit:
        assert (entry.value, entry.origin, entry.path) == ("work", "config.toml", str(config))
    else:
        assert (entry.value, entry.effective, entry.origin) == (None, "work", "default")


def test_unreadable_file_is_a_configuration_error(files: tuple[Path, Path]) -> None:
    home_env, _ = files
    home_env.write_bytes(b"GFLOW_CLI_MAX_CREDITS=\xff\n")
    with pytest.raises(ConfigurationError) as info:
        config_store.get("GFLOW_CLI_MAX_CREDITS")
    assert str(home_env) in str(info.value.detail)


def test_as_json_reports_a_non_utf8_local_file_as_a_configuration_error(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, local_env = files
    monkeypatch.delenv("GFLOW_CLI_HOME")
    local_env.write_bytes(b"GFLOW_CLI_MAX_CREDITS=\xff\n")
    with pytest.raises(ConfigurationError):
        config_store.as_json(show_origin=True, include_unset=True)


def test_as_json_reads_the_files_once(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Paths, settings and unknown keys come from one read, so a concurrent write cannot split
    them."""
    files[1].write_text("GFLOW_CLI_MAX_CREDITS=5\nGFLOW_CLI_TYPO=1\n", encoding="utf-8")
    reads: list[object] = []
    real = config_store._sources  # pyright: ignore[reportPrivateUsage]

    def counted() -> object:
        reads.append(None)
        return real()

    monkeypatch.setattr(config_store, "_sources", counted)

    document = config_store.as_json(show_origin=True, include_unset=False)

    assert len(reads) == 1
    assert "GFLOW_CLI_MAX_CREDITS" in [row["key"] for row in document["settings"]]  # type: ignore[index,union-attr]
    assert document["unknown"] == [{"key": "GFLOW_CLI_TYPO", "path": str(files[1])}]


def test_home_as_working_directory_lists_its_file_once(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    home_env, _ = files
    home_env.write_text("GFLOW_CLI_BOGUS=1\n", encoding="utf-8")
    monkeypatch.chdir(home_env.parent)
    assert [key for key, _ in config_store.unknown_keys()] == ["GFLOW_CLI_BOGUS"]


# --- S39: unknown keys ------------------------------------------------------------------


def test_unknown_key_is_refused_with_a_suggestion() -> None:
    for call in (
        lambda: config_store.get("GFLOW_CLI_MAX_CREDIT"),
        lambda: config_store.set_value("GFLOW_CLI_MAX_CREDIT", "3", local=False),
        lambda: config_store.unset_value("GFLOW_CLI_MAX_CREDIT", local=False),
    ):
        with pytest.raises(ConfigUsageError, match="did you mean GFLOW_CLI_MAX_CREDITS"):
            call()
    with pytest.raises(ConfigUsageError) as info:
        config_store.get("NOPE")
    assert "did you mean" not in str(info.value)


# --- S22, S23, S24: shadowing and alias spellings ----------------------------------------


def test_set_warns_when_the_environment_wins(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    home_env, _ = files
    monkeypatch.setenv("GFLOW_CLI_MAX_CREDITS", "1")
    warnings = config_store.set_value("GFLOW_CLI_MAX_CREDITS", "3", local=False)
    assert home_env.read_text(encoding="utf-8") == "GFLOW_CLI_MAX_CREDITS=3\n"
    assert len(warnings) == 1
    assert "environment" in warnings[0]


def test_set_home_warns_when_local_file_wins(files: tuple[Path, Path]) -> None:
    home_env, local_env = files
    local_env.write_text("GFLOW_CLI_MAX_CREDITS=2\n", encoding="utf-8")

    warnings = config_store.set_value("GFLOW_CLI_MAX_CREDITS", "3", local=False)

    assert home_env.read_text(encoding="utf-8") == "GFLOW_CLI_MAX_CREDITS=3\n"
    assert Settings().max_credits == 2
    assert len(warnings) == 1
    assert str(local_env) in warnings[0]
    assert config_store.set_value("GFLOW_CLI_MAX_CREDITS", "4", local=True) == []
    assert Settings().max_credits == 4


def test_set_local_alias_warns_when_the_home_canonical_spelling_wins(
    files: tuple[Path, Path],
) -> None:
    home_env, _ = files
    home_env.write_text("GFLOW_CLI_DAEMON_PORT=1111\n", encoding="utf-8")

    warnings = config_store.set_value("GFLOW_DAEMON_PORT", "2222", local=True)

    assert Settings().daemon_port == 1111
    assert len(warnings) == 1
    assert str(home_env) in warnings[0]
    assert "GFLOW_CLI_DAEMON_PORT" in warnings[0]


def test_set_home_canonical_does_not_warn_about_a_local_alias_it_beats(
    files: tuple[Path, Path],
) -> None:
    _, local_env = files
    local_env.write_text("GFLOW_DAEMON_PORT=2222\n", encoding="utf-8")

    warnings = config_store.set_value("GFLOW_CLI_DAEMON_PORT", "1111", local=False)

    assert Settings().daemon_port == 1111
    assert warnings == []


def test_alias_in_the_environment_beats_canonical_in_a_file(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    home_env, _ = files
    home_env.write_text("GFLOW_CLI_DAEMON_PORT=1111\n", encoding="utf-8")
    monkeypatch.setenv("GFLOW_DAEMON_PORT", "2222")

    entry = config_store.get("GFLOW_CLI_DAEMON_PORT")

    assert str(Settings().daemon_port) == entry.value == "2222"
    assert (entry.key, entry.origin) == ("GFLOW_DAEMON_PORT", "env")


def test_unset_warns_when_another_source_still_sets_it(files: tuple[Path, Path]) -> None:
    home_env, local_env = files
    home_env.write_text("GFLOW_CLI_MAX_CREDITS=3\n", encoding="utf-8")
    local_env.write_text("GFLOW_CLI_MAX_CREDITS=2\n", encoding="utf-8")

    warnings = config_store.unset_value("GFLOW_CLI_MAX_CREDITS", local=True)

    assert local_env.read_text(encoding="utf-8") == ""
    assert len(warnings) == 1
    assert str(home_env) in warnings[0]


def test_set_replaces_every_spelling_with_the_name_typed(files: tuple[Path, Path]) -> None:
    home_env, _ = files
    home_env.write_text("# t\nGFLOW_CLI_DAEMON_TOKEN=old\ngflow_daemon_token=older\n", "utf-8")

    config_store.set_value("gflow_daemon_token", "fresh-token-value", local=False)

    assert home_env.read_text(encoding="utf-8") == "# t\nGFLOW_DAEMON_TOKEN=fresh-token-value\n"


def test_unset_absent_key_creates_no_file(files: tuple[Path, Path]) -> None:
    home_env, local_env = files
    assert config_store.unset_value("GFLOW_CLI_MAX_CREDITS", local=False) == []
    assert config_store.unset_value("GFLOW_CLI_MAX_CREDITS", local=True) == []
    assert not home_env.exists()
    assert not local_env.exists()


# --- S26, S27, S28 and delegated keys: refusals -------------------------------------------


def test_home_is_written_only_to_the_local_file(files: tuple[Path, Path], tmp_path: Path) -> None:
    home_env, local_env = files
    with pytest.raises(ConfigUsageError, match="GFLOW_CLI_HOME"):
        config_store.set_value("GFLOW_CLI_HOME", str(tmp_path / "elsewhere"), local=False)
    assert not home_env.exists()

    config_store.set_value("GFLOW_CLI_HOME", str(tmp_path / "elsewhere"), local=True)
    assert local_env.exists()


@pytest.mark.parametrize(
    ("name", "replacement"),
    [
        ("GFLOW_CLI_HEADLESS", "GFLOW_CLI_BROWSER_VISIBILITY"),
        ("GFLOW_CLI_PREFER_CLASSIC", "GFLOW_CLI_UI_MODE"),
        ("GFLOW_CLI_FORCE_AGENT_UI", "GFLOW_CLI_UI_MODE"),
    ],
)
def test_deprecated_key_is_refused_naming_its_replacement(
    name: str, replacement: str, files: tuple[Path, Path]
) -> None:
    home_env, _ = files
    with pytest.raises(ConfigUsageError, match=replacement):
        config_store.set_value(name, "true", local=False)
    assert not home_env.exists()

    home_env.write_text(f"{name}=true\n", encoding="utf-8")
    assert config_store.get(name).value == "true"


@pytest.mark.parametrize(
    "name",
    [
        "GFLOW_CLI_PROJECT_NAME",
        "GFLOW_CLI_AUTH_BROWSER",
        "GFLOW_CLI_LOG_REQUEST_HEADERS",
        "GFLOW_CLI_EXPERIMENTAL_TRANSPORTS",
    ],
)
def test_environment_only_key_is_refused(name: str, files: tuple[Path, Path]) -> None:
    home_env, local_env = files
    for local in (False, True):
        with pytest.raises(ConfigUsageError, match="environment"):
            config_store.set_value(name, "1", local=local)
    assert not home_env.exists()
    assert not local_env.exists()


@pytest.mark.parametrize("name", ["GFLOW_CLI_PROFILE", "GFLOW_CLI_TELEMETRY"])
def test_delegated_key_is_refused_by_the_service(name: str, files: tuple[Path, Path]) -> None:
    home_env, _ = files
    with pytest.raises(ConfigUsageError, match="gflow "):
        config_store.set_value(name, "x", local=False)
    with pytest.raises(ConfigUsageError, match="gflow "):
        config_store.unset_value(name, local=False)
    assert not home_env.exists()


def test_env_paths_are_absolute(files: tuple[Path, Path]) -> None:
    assert config_store.env_paths() == files


# --- #1735: what applies, computed from the files, matches Settings ---------------------------

_UNRELATED_INVALID = "GFLOW_CLI_MAX_CREDITS=-1"
_DRIVEN_CASES = [
    "GFLOW_CLI_HEADLESS=true",
    "GFLOW_CLI_HEADLESS=false",
    "GFLOW_CLI_PREFER_CLASSIC=true",
    "GFLOW_CLI_PREFER_CLASSIC=false",
    "GFLOW_CLI_FORCE_AGENT_UI=true",
    "GFLOW_CLI_PREFER_CLASSIC=true\nGFLOW_CLI_FORCE_AGENT_UI=true",
    "GFLOW_CLI_HEADLESS=true\nGFLOW_CLI_BROWSER_VISIBILITY=headed",
]
_PARITY_KEYS = sorted(k for k in WRITABLE if k != "GFLOW_CLI_MAX_CREDITS")


def _applied(spec_name: str) -> str | None:
    """What gflow applies for *spec_name*: Settings, or the runtime resolver that reads it."""
    from gflow_cli.api.transports import resolve_transport_name
    from gflow_cli.config import get_settings, resolve_ui_mode
    from gflow_cli.services.catalog_sync import (
        _DEFAULT_JITTER_RANGE,  # pyright: ignore[reportPrivateUsage]
    )

    if spec_name == "GFLOW_CLI_UI_MODE":
        return resolve_ui_mode().value
    if spec_name == "GFLOW_CLI_TRANSPORT":
        return resolve_transport_name()
    if spec_name == "GFLOW_CLI_DB_PATH":
        return str(get_settings().resolved_db_path())
    if spec_name == "GFLOW_CLI_JITTER_RANGE":
        jitter = get_settings().jitter_range
        low, high = _DEFAULT_JITTER_RANGE
        return jitter if jitter and jitter.strip() else f"{low}-{high}"
    spec = lookup(spec_name)
    assert spec is not None and spec.field is not None
    value = _render(getattr(get_settings(), spec.field))
    return config_store.mask(spec, value) if spec.sensitive and value else value


def _effective_beside_an_invalid_value(local_env: Path, lines: str, key: str) -> str | None:
    """``effective`` read while another file value stops Settings, then Settings without it."""
    local_env.write_text(f"{lines}\n{_UNRELATED_INVALID}\n", encoding="utf-8")
    reset_settings()
    with pytest.raises(ValueError):  # pydantic's ValidationError is a ValueError
        Settings()
    effective = config_store.get(key).effective
    local_env.write_text(f"{lines}\n", encoding="utf-8")
    reset_settings()
    return effective


@pytest.mark.parametrize("key", _PARITY_KEYS)
def test_effective_of_an_unset_key_matches_settings(files: tuple[Path, Path], key: str) -> None:
    if key == "GFLOW_CLI_HOME":
        pytest.skip("the fixture sets the home in the environment")
    effective = _effective_beside_an_invalid_value(files[1], "", key)
    assert effective == _applied(key)


@pytest.mark.parametrize("key", _PARITY_KEYS)
def test_effective_of_an_empty_value_matches_settings(files: tuple[Path, Path], key: str) -> None:
    if key == "GFLOW_CLI_HOME":
        pytest.skip("the fixture sets the home in the environment")
    effective = _effective_beside_an_invalid_value(files[1], f"{key}=", key)
    try:
        applied = _applied(key)
    except ValueError:  # Settings refuses an empty value for this field: nothing applies
        assert effective is None
        return
    assert effective == applied


@pytest.mark.parametrize("lines", _DRIVEN_CASES)
@pytest.mark.parametrize("key", ["GFLOW_CLI_BROWSER_VISIBILITY", "GFLOW_CLI_UI_MODE"])
def test_effective_of_an_alias_driven_key_matches_settings(
    files: tuple[Path, Path], lines: str, key: str
) -> None:
    effective = _effective_beside_an_invalid_value(files[1], lines, key)
    assert effective == _applied(key)


def test_unset_unknown_removes_only_that_line(files: tuple[Path, Path]) -> None:
    files[1].write_text("A=1\ngflow_cli_old_thing=2\nGFLOW_CLI_LOG_LEVEL=DEBUG\n", encoding="utf-8")

    key, path = config_store.unset_unknown("GFLOW_CLI_OLD_THING", local=True)

    assert (key, path) == ("gflow_cli_old_thing", files[1])
    assert files[1].read_text(encoding="utf-8") == "A=1\nGFLOW_CLI_LOG_LEVEL=DEBUG\n"


@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("GFLOW_CLI_OLD_THINGG", "did you mean GFLOW_CLI_OLD_THING?"),
        ("OTHER_TOOL_KEY", "unknown key OTHER_TOOL_KEY"),
    ],
)
def test_unset_unknown_refuses_without_touching_the_file(
    files: tuple[Path, Path], name: str, message: str
) -> None:
    before = b"OTHER_TOOL_KEY=1\r\nGFLOW_CLI_OLD_THING=2\r\n"
    files[1].write_bytes(before)

    with pytest.raises(ConfigUsageError, match=message):
        config_store.unset_unknown(name, local=True)

    assert files[1].read_bytes() == before


def test_unset_unknown_reads_only_the_target_file(files: tuple[Path, Path]) -> None:
    files[1].write_text("GFLOW_CLI_OLD_THING=2\n", encoding="utf-8")

    with pytest.raises(ConfigUsageError):
        config_store.unset_unknown("GFLOW_CLI_OLD_THING", local=False)

    files[0].write_text("GFLOW_CLI_OLD_THING=2\n", encoding="utf-8")
    assert config_store.unset_unknown("GFLOW_CLI_OLD_THING", local=False)[1] == files[0]
    assert files[1].read_text(encoding="utf-8") == "GFLOW_CLI_OLD_THING=2\n"


# --- code-review xhigh follow-ups (#1735) -------------------------------------------------


def test_a_refused_alias_makes_nothing_apply_to_the_key_it_drives(
    files: tuple[Path, Path],
) -> None:
    """GFLOW_CLI_FORCE_AGENT_UI=sure stops every command, so GFLOW_CLI_UI_MODE applies nothing."""
    files[1].write_text("GFLOW_CLI_FORCE_AGENT_UI=sure\n", encoding="utf-8")

    entry = config_store.get("GFLOW_CLI_UI_MODE")

    assert entry.effective is None
    assert entry.note is not None
    assert entry.note.startswith("GFLOW_CLI_FORCE_AGENT_UI='sure' is invalid")


def test_home_env_file_cannot_move_home_for_settings_profile_or_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1746: `<home>/.env` never relocates home — Settings, profiles, DB and config agree."""
    from gflow_cli import paths

    default, moved = tmp_path / "default", tmp_path / "moved"
    for root, name in ((default, "bob"), (moved, "alice")):
        paths.profile_subdir(root, name).mkdir(parents=True)
    (default / ".env").write_text(f"GFLOW_CLI_HOME={moved}\n", encoding="utf-8")
    monkeypatch.delenv("GFLOW_CLI_HOME")
    monkeypatch.setattr(paths, "default_home", lambda: default)
    reset_settings()

    assert Settings().home == default
    assert profile_store.get_default_profile() == "bob"
    assert config_store.get("GFLOW_CLI_PROFILE").effective == "bob"
    assert config_store.get("GFLOW_CLI_DB_PATH").effective == str(default / "gflow.db")
    home_entry = config_store.get("GFLOW_CLI_HOME")
    assert (home_entry.effective, home_entry.origin) == (str(default), "default")
    assert (
        home_entry.note
        == "no effect from <home>/.env: the home is resolved before that file is read"
    )


@pytest.mark.parametrize("stored", [None, ""])
def test_a_runtime_default_is_what_applies(files: tuple[Path, Path], stored: str | None) -> None:
    """Defaults gflow applies outside Settings, also behind an empty value."""
    from gflow_cli.api.transports import _DEFAULT_TRANSPORT  # pyright: ignore[reportPrivateUsage]
    from gflow_cli.services.catalog_sync import (
        _DEFAULT_JITTER_RANGE,  # pyright: ignore[reportPrivateUsage]
    )

    if stored is not None:
        files[1].write_text(
            f"GFLOW_CLI_TRANSPORT={stored}\nGFLOW_CLI_JITTER_RANGE={stored}\n"
            f"GFLOW_CLI_DB_PATH={stored}\n",
            encoding="utf-8",
        )
    low, high = _DEFAULT_JITTER_RANGE

    applied = {
        k: config_store.get(k).effective
        for k in ("GFLOW_CLI_TRANSPORT", "GFLOW_CLI_JITTER_RANGE", "GFLOW_CLI_DB_PATH")
    }

    assert applied == {
        "GFLOW_CLI_TRANSPORT": _DEFAULT_TRANSPORT,
        "GFLOW_CLI_JITTER_RANGE": f"{low}-{high}",
        "GFLOW_CLI_DB_PATH": str(files[0].parent / "gflow.db"),
    }
    assert applied["GFLOW_CLI_DB_PATH"] == str(Settings().resolved_db_path())


def test_a_promoted_legacy_variable_is_named_as_the_shell_holds_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli import config

    monkeypatch.setenv("FLOW_CLI_MAX_CREDITS", "7")
    monkeypatch.setenv("GFLOW_CLI_MAX_CREDITS", "7")  # as config._migrate_legacy_env copies it
    monkeypatch.setattr(
        config, "PROMOTED_LEGACY", {"GFLOW_CLI_MAX_CREDITS": "FLOW_CLI_MAX_CREDITS"}
    )

    entry = config_store.get("GFLOW_CLI_MAX_CREDITS")

    assert (entry.key, entry.origin, entry.effective) == ("FLOW_CLI_MAX_CREDITS", "env", "7")


def test_the_legacy_shim_records_what_it_promotes(monkeypatch: pytest.MonkeyPatch) -> None:
    import os
    import warnings
    from unittest import mock

    from gflow_cli import config

    monkeypatch.setattr(config, "PROMOTED_LEGACY", {})
    monkeypatch.setenv("FLOW_CLI_MAX_CREDITS", "7")
    monkeypatch.delenv("GFLOW_CLI_MAX_CREDITS", raising=False)
    # The shim writes os.environ itself, which monkeypatch would not undo.
    with mock.patch.dict(os.environ), warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        config._migrate_legacy_env()  # pyright: ignore[reportPrivateUsage]

    assert config.PROMOTED_LEGACY == {"GFLOW_CLI_MAX_CREDITS": "FLOW_CLI_MAX_CREDITS"}


def test_a_short_url_user_keeps_the_validator_reason(files: tuple[Path, Path]) -> None:
    """Fail closed only where the user part would leak (before '@'), not on any substring."""
    with pytest.raises(ConfigUsageError) as info:
        config_store.set_value("GFLOW_CLI_STORAGE_URI", "ftp://u@host", local=True)

    assert "scheme not supported" in str(info.value)
    assert "u@" not in str(info.value)


def test_the_rejected_url_is_redacted_even_when_the_file_changes_afterwards(
    files: tuple[Path, Path],
) -> None:
    """Redact the input Settings refused, not whatever the file holds when the error is shown."""
    from pydantic import ValidationError

    files[1].write_text("GFLOW_CLI_STORAGE_URI=ftp://u:hunter2@host\n", encoding="utf-8")
    with pytest.raises(ValidationError) as info:
        Settings()
    files[1].write_text("GFLOW_CLI_STORAGE_URI=ftp://host\n", encoding="utf-8")

    assert "hunter2" not in config_store.describe_invalid(info.value).reason


def test_json_rows_name_the_deprecated_key_that_sets_them(files: tuple[Path, Path]) -> None:
    files[1].write_text("GFLOW_CLI_HEADLESS=true\n", encoding="utf-8")

    for show_origin in (False, True):
        doc = config_store.as_json(show_origin=show_origin, include_unset=False)
        rows = {r["key"]: r for r in doc["settings"]}  # type: ignore[union-attr]
        assert rows["GFLOW_CLI_BROWSER_VISIBILITY"]["via"] == "GFLOW_CLI_HEADLESS"


def test_a_model_level_error_keeps_its_message() -> None:
    from pydantic import ValidationError

    exc = ValidationError.from_exception_data(
        "Settings",
        [{"type": "value_error", "loc": (), "input": {}, "ctx": {"error": ValueError("X vs Y")}}],
    )

    assert "X vs Y" in config_store.describe_invalid(exc).reason


def test_a_valid_deprecated_value_beside_an_unrelated_invalid_one_is_not_refused(
    files: tuple[Path, Path],
) -> None:
    """The check reads that one key: whole-model validation reported MAX_CREDITS's reason here."""
    files[1].write_text(f"GFLOW_CLI_FORCE_AGENT_UI=true\n{_UNRELATED_INVALID}\n", encoding="utf-8")

    entry = config_store.get("GFLOW_CLI_FORCE_AGENT_UI")

    assert entry.effective == "true"
    assert "invalid" not in (entry.note or "")


def test_an_empty_home_in_the_environment_beats_the_local_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The environment wins even when empty, which Settings reads as the default home."""
    from gflow_cli import paths

    default, moved, work = tmp_path / "default", tmp_path / "moved", tmp_path / "work"
    for root, name in ((default, "bob"), (moved, "alice")):
        paths.profile_subdir(root, name).mkdir(parents=True)
    work.mkdir(exist_ok=True)
    (work / ".env").write_text(f"GFLOW_CLI_HOME={moved}\n", encoding="utf-8")
    monkeypatch.chdir(work)
    monkeypatch.setenv("GFLOW_CLI_HOME", "")
    monkeypatch.setattr(paths, "default_home", lambda: default)
    reset_settings()

    assert profile_store.get_default_profile() == "bob"
    assert config_store.get("GFLOW_CLI_PROFILE").effective == "bob"
    assert config_store.get("GFLOW_CLI_DB_PATH").effective == str(default / "gflow.db")


def test_a_home_that_is_a_regular_file_still_lists_every_setting(
    tmp_path: Path, files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A regular file at GFLOW_CLI_HOME must not stop `config list`."""
    from gflow_cli import paths

    home_env, local_env = files
    not_a_dir = tmp_path / "not-a-dir"
    not_a_dir.write_text("", encoding="utf-8")
    local_env.write_text(f"GFLOW_CLI_HOME={not_a_dir}\n", encoding="utf-8")
    monkeypatch.delenv("GFLOW_CLI_HOME")
    monkeypatch.setattr(paths, "default_home", lambda: home_env.parent)

    rows = {e.key: e for e in config_store.entries(include_unset=True)}

    assert rows["GFLOW_CLI_PROFILE"].effective is None


def test_empty_path_settings_report_defaults_or_unset_never_cwd(
    files: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1746: empty path keys in a .env file resolve to their default / None, never '.'."""
    from gflow_cli import paths

    default_out = tmp_path / "default-output"
    monkeypatch.setattr(paths, "default_output_dir", lambda: default_out)
    files[1].write_text(
        "GFLOW_CLI_DB_PATH=\nGFLOW_CLI_OUTPUT_DIR=\nGFLOW_CLI_HAR_PATH=\n",
        encoding="utf-8",
    )

    db = config_store.get("GFLOW_CLI_DB_PATH")
    out = config_store.get("GFLOW_CLI_OUTPUT_DIR")
    har = config_store.get("GFLOW_CLI_HAR_PATH")

    assert (db.effective, db.note) == (
        str(files[0].parent / "gflow.db"),
        "empty; the default applies",
    )
    assert (out.effective, out.note) == (str(default_out), "empty; the default applies")
    assert (har.effective, har.note) == (None, "empty; no value applies")


def test_a_promoted_name_is_dropped_once_the_shell_no_longer_holds_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A long-lived process: the legacy variable is gone and the value changed since import."""
    from gflow_cli import config

    monkeypatch.delenv("FLOW_CLI_MAX_CREDITS", raising=False)
    monkeypatch.setenv("GFLOW_CLI_MAX_CREDITS", "9")
    monkeypatch.setattr(
        config, "PROMOTED_LEGACY", {"GFLOW_CLI_MAX_CREDITS": "FLOW_CLI_MAX_CREDITS"}
    )

    assert config_store.get("GFLOW_CLI_MAX_CREDITS").key == "GFLOW_CLI_MAX_CREDITS"
