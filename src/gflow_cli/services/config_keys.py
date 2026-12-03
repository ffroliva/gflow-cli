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
    file_effective: bool = True
    deprecated_by: str | None = None
    delegation: Delegation | None = None
    aliases: tuple[str, ...] = ()
    summary: str = ""


def _k(
    field: str | None,
    name: str,
    summary: str,
    *,
    sensitive: bool = False,
    mask_tail: bool = True,
    file_effective: bool = True,
    deprecated_by: str | None = None,
    delegation: Delegation | None = None,
    aliases: tuple[str, ...] = (),
) -> KeySpec:
    return KeySpec(
        name=name,
        field=field,
        sensitive=sensitive,
        mask_tail=mask_tail,
        file_effective=file_effective,
        deprecated_by=deprecated_by,
        delegation=delegation,
        aliases=aliases,
        summary=summary,
    )


def _s(
    field: str,
    summary: str,
    *,
    sensitive: bool = False,
    mask_tail: bool = True,
    deprecated_by: str | None = None,
    delegation: Delegation | None = None,
) -> KeySpec:
    return _k(
        field,
        f"GFLOW_CLI_{field.upper()}",
        summary,
        sensitive=sensitive,
        mask_tail=mask_tail,
        deprecated_by=deprecated_by,
        delegation=delegation,
    )


_SPECS: tuple[KeySpec, ...] = (
    _s("home", "Directory holding profiles, the database and the machine-wide .env"),
    _s("output_dir", "Where generated media is saved"),
    _s("exit_codes", "Exit-code scheme (2 opts in to the stable core)"),
    _s("max_credits", "Default credit cap for billed video commands"),
    _s("storage_uri", "Storage location for generated media"),
    _s("db_path", "Path of the local catalog database"),
    _s("history_prompts", "Store prompts verbatim or redacted in history"),
    _s("profile", "Default profile name", delegation="profile"),
    _s("provider", "Generation provider"),
    _s("llm_base_url", "OpenAI-compatible endpoint for prompt tools"),
    _s("llm_api_key", "API key for the prompt-tool endpoint", sensitive=True),
    _s("gemini_tts_api_key", "API key for Gemini text-to-speech", sensitive=True),
    _s("llm_model", "Model used by prompt tools"),
    _s("transcribe_model", "Model used by video transcribe"),
    _s("transport", "Request transport"),
    _s("auth_login_timeout", "Seconds to wait for an interactive sign-in"),
    _s("concurrency", "Parallel generations"),
    _s("update_check", "Check for a newer release"),
    _s("lease_wait_seconds", "Seconds to wait for a profile lease"),
    _s("browser_visibility", "Browser mode: auto, headless or headed"),
    _s(
        "headless",
        "Deprecated browser visibility switch",
        deprecated_by="GFLOW_CLI_BROWSER_VISIBILITY",
    ),
    _s("browser_window_position", "Position of a headed browser window"),
    _s("locale", "Browser locale"),
    _s("browser_proxy", "Proxy for the browser", sensitive=True, mask_tail=False),
    _s("project", "Default Flow project id"),
    _s("browser_engine", "Browser engine"),
    _s("flow_host", "Which Flow host to use"),
    _s("wire_reads", "Read Flow data directly, without a browser"),
    _s("agent_confirm", "When to confirm agent-mode actions"),
    _s("ui_mode", "Flow UI arm to drive"),
    _s("prefer_classic", "Deprecated UI arm switch", deprecated_by="GFLOW_CLI_UI_MODE"),
    _s("force_agent_ui", "Deprecated UI arm switch", deprecated_by="GFLOW_CLI_UI_MODE"),
    _s("jitter_range", "Pacing jitter range in seconds"),
    _s("incident_capture", "Capture diagnostics on failures"),
    _s("har_path", "Write a HAR capture to this path"),
    _s("debug_traceback", "Show tracebacks on errors"),
    _s("log_level", "Log level"),
    _s("log_format", "Log format"),
    _k(
        "daemon_token",
        "GFLOW_CLI_DAEMON_TOKEN",
        "Bearer token for the HTTP server",
        sensitive=True,
        aliases=("GFLOW_DAEMON_TOKEN",),
    ),
    _k(
        "daemon_port",
        "GFLOW_CLI_DAEMON_PORT",
        "Port for the HTTP server",
        aliases=("GFLOW_DAEMON_PORT",),
    ),
    _k("mcp_no_spend", "GFLOW_MCP_NO_SPEND", "Run the MCP server in no-spend mode"),
    _k(None, "GFLOW_CLI_PROJECT_NAME", "Default name for new projects", file_effective=False),
    _k(None, "GFLOW_CLI_AUTH_BROWSER", "Browser strategy for `auth login`", file_effective=False),
    _k(None, "GFLOW_CLI_LOG_REQUEST_HEADERS", "Log request header names", file_effective=False),
    _k(
        None,
        "GFLOW_CLI_EXPERIMENTAL_TRANSPORTS",
        "Enable experimental transports (environment only)",
        file_effective=False,
    ),
    _k(None, "GFLOW_CLI_TELEMETRY", "Usage telemetry", delegation="telemetry"),
)

REGISTRY: Mapping[str, KeySpec] = {
    spelling.upper(): spec for spec in _SPECS for spelling in (spec.name, *spec.aliases)
}


def lookup(name: str) -> KeySpec | None:
    return REGISTRY.get(name.upper())


def suggest(name: str) -> str | None:
    canonical = [spec.name for spec in _SPECS]
    close = difflib.get_close_matches(name.upper(), canonical, n=1, cutoff=0.75)
    return close[0] if close else None


def spellings(spec: KeySpec) -> tuple[str, ...]:
    return (spec.name, *spec.aliases)


def is_gflow_key(name: str) -> bool:
    return name.upper().startswith(("GFLOW_", "FLOW_CLI_"))
