"""Registry of every configuration key gflow reads, for `gflow config` (#1726).

Pure data and lookups: no I/O. The pin test in ``tests/services/test_config_keys.py``
keeps it aligned with ``Settings``, ``.env.template`` and the keys read from ``src/``.
"""

from __future__ import annotations

import difflib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

Delegation = Literal["profile", "telemetry"]


@dataclass(frozen=True)
class KeySpec:
    name: str
    field: str | None
    sensitive: bool = False
    mask_tail: bool = True
    # Holds a URL, whose user:password@ is a credential though the key is not a secret.
    url: bool = False
    file_effective: bool = True
    deprecated_by: str | None = None
    delegation: Delegation | None = None
    aliases: tuple[str, ...] = ()


def _s(
    field: str,
    *,
    sensitive: bool = False,
    mask_tail: bool = True,
    url: bool = False,
    deprecated_by: str | None = None,
    delegation: Delegation | None = None,
) -> KeySpec:
    return KeySpec(
        name=f"GFLOW_CLI_{field.upper()}",
        field=field,
        sensitive=sensitive,
        mask_tail=mask_tail,
        url=url,
        deprecated_by=deprecated_by,
        delegation=delegation,
    )


_SPECS: tuple[KeySpec, ...] = (
    _s("home"),
    _s("output_dir"),
    _s("exit_codes"),
    _s("max_credits"),
    _s("storage_uri", url=True),
    _s("db_path"),
    _s("history_prompts"),
    _s("profile", delegation="profile"),
    _s("provider"),
    _s("llm_base_url", url=True),
    _s("llm_api_key", sensitive=True),
    _s("gemini_tts_api_key", sensitive=True),
    _s("gemini_media_api_key", sensitive=True),
    _s("gemini_store"),
    _s("llm_model"),
    _s("llm_timeout"),
    _s("llm_max_total_seconds"),
    _s("transcribe_model"),
    _s("transport"),
    _s("auth_login_timeout"),
    _s("concurrency"),
    _s("update_check"),
    _s("lease_wait_seconds"),
    _s("browser_visibility"),
    _s("headless", deprecated_by="GFLOW_CLI_BROWSER_VISIBILITY"),
    _s("browser_window_position"),
    _s("locale"),
    _s("browser_proxy", sensitive=True, mask_tail=False),
    _s("project"),
    _s("browser_engine"),
    _s("flow_host"),
    _s("wire_reads"),
    _s("wire_writes"),
    _s("agent_centric_composer"),
    _s("agent_confirm"),
    _s("ui_mode"),
    _s("prefer_classic", deprecated_by="GFLOW_CLI_UI_MODE"),
    _s("force_agent_ui", deprecated_by="GFLOW_CLI_UI_MODE"),
    _s("jitter_range"),
    _s("incident_capture"),
    _s("har_path"),
    _s("debug_traceback"),
    _s("log_level"),
    _s("log_format"),
    KeySpec(
        "GFLOW_CLI_DAEMON_TOKEN", "daemon_token", sensitive=True, aliases=("GFLOW_DAEMON_TOKEN",)
    ),
    KeySpec("GFLOW_CLI_DAEMON_PORT", "daemon_port", aliases=("GFLOW_DAEMON_PORT",)),
    KeySpec("GFLOW_MCP_NO_SPEND", "mcp_no_spend"),
    _s("mcp_input_dirs"),
    KeySpec("ELEVENLABS_API_KEY", "elevenlabs_api_key", sensitive=True),
    KeySpec("GFLOW_CLI_PROJECT_NAME", None, file_effective=False),
    KeySpec("GFLOW_CLI_ENV_FILE", None, file_effective=False),
    KeySpec("GFLOW_CLI_AUTH_BROWSER", None, file_effective=False),
    KeySpec("GFLOW_CLI_LOG_REQUEST_HEADERS", None, file_effective=False),
    KeySpec("GFLOW_CLI_EXPERIMENTAL_TRANSPORTS", None, file_effective=False),
    KeySpec("GFLOW_CLI_TELEMETRY", None, delegation="telemetry"),
)

REGISTRY: Mapping[str, KeySpec] = {
    spelling.upper(): spec for spec in _SPECS for spelling in (spec.name, *spec.aliases)
}


def lookup(name: str) -> KeySpec | None:
    return REGISTRY.get(name.upper())


def suggest(name: str, extra: tuple[str, ...] = ()) -> str | None:
    """The closest known key, or one of *extra* (keys found in a file), to a mistyped *name*."""
    candidates = [spec.name for spec in _SPECS] + [key.upper() for key in extra]
    close = difflib.get_close_matches(name.upper(), candidates, n=1, cutoff=0.75)
    return close[0] if close else None


def spellings(spec: KeySpec) -> tuple[str, ...]:
    return (spec.name, *spec.aliases)


def is_gflow_key(name: str) -> bool:
    return name.upper().startswith(("GFLOW_", "FLOW_CLI_"))
