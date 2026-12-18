"""Map RFC 9457 error ``type`` URIs to bundled documentation topics (#1604).

Leaf module: imports stdlib only so ``errors.py``, ``json_output.py``, ``worker/``, and
``mcp/`` can share one table without circular dependencies or pulling in ``docs_catalog``.
"""

from __future__ import annotations

from typing import Any

#: Fallback topic when an error carries ``about:blank`` or an unmapped URI.
DEFAULT_ERROR_TOPIC = "errors"

_PREFIX = "https://gflow-cli.dev/errors/"

#: Each target explains the error and fits in a single MCP docs resource (64 KB).
ERROR_TYPE_TO_TOPIC: dict[str, str] = {
    # Authentication & profile identity
    f"{_PREFIX}aisandbox-auth": "errors",
    f"{_PREFIX}auth-browser-rejected": "authentication",
    f"{_PREFIX}auth-expired": "authentication",
    f"{_PREFIX}auth-login-timeout": "authentication",
    f"{_PREFIX}auth-missing": "authentication",
    f"{_PREFIX}cookie-store-unreadable": "authentication",
    f"{_PREFIX}flow-access-unavailable": "errors",
    f"{_PREFIX}flow-account-chooser": "authentication",
    f"{_PREFIX}no-default-profile": "authentication",
    f"{_PREFIX}no-profile": "authentication",
    f"{_PREFIX}profile-access": "configuration",
    f"{_PREFIX}browser-sandbox-unavailable": "configuration",
    f"{_PREFIX}profile-engine-downgrade": "authentication",
    f"{_PREFIX}profile-marker-missing": "authentication",
    f"{_PREFIX}profile-unavailable": "authentication",
    f"{_PREFIX}verification-error": "authentication",
    # Rate limits, WAF, content safety & reCAPTCHA
    f"{_PREFIX}content-policy": "user-guide",
    f"{_PREFIX}rate-limit": "account-safety",
    f"{_PREFIX}recaptcha-mint": "errors",
    f"{_PREFIX}waf-rejection": "account-safety",
    # Browser modes & Flow UI surfaces
    f"{_PREFIX}browser-session-closed": "debugging",
    f"{_PREFIX}flow-agent-ui": "debugging",
    f"{_PREFIX}flow-host-migrated": "capabilities",
    f"{_PREFIX}relaunch-failed": "browser-modes",
    f"{_PREFIX}ui-mode-unavailable": "configuration",
    # Account tier / capability gates
    f"{_PREFIX}extend-unavailable": "errors",
    f"{_PREFIX}server-cancel-unavailable": "errors",
    f"{_PREFIX}upscale-unavailable": "errors",
    # Characters
    f"{_PREFIX}character-not-found": "character",
    # Configuration & browser runtime
    f"{_PREFIX}browser-engine-unavailable": "configuration",
    f"{_PREFIX}configuration": "configuration",
    f"{_PREFIX}profile-locked": "configuration",
    # Local SQLite catalog & queue schema
    f"{_PREFIX}data-integrity": "data-layer",
    f"{_PREFIX}data-migration": "data-layer",
    f"{_PREFIX}data-store": "data-layer",
    f"{_PREFIX}queue-schema": "errors",
    f"{_PREFIX}sync-partial": "data-layer",
    # Diagnostics, network, wire & UI drift debugging
    f"{_PREFIX}flow-app": "debugging",
    f"{_PREFIX}media-attribution": "errors",
    f"{_PREFIX}network": "debugging",
    f"{_PREFIX}rpc-response-unavailable": "errors",
    f"{_PREFIX}transport-timeout": "debugging",
    f"{_PREFIX}ui-selector-drift": "debugging",
    f"{_PREFIX}unknown": "debugging",
    f"{_PREFIX}video-model-selection": "errors",
    f"{_PREFIX}wire-format": "debugging",
    # Model / mode rules
    f"{_PREFIX}model-mode-incompatibility": "errors",
    # Asset references & uploads
    f"{_PREFIX}media-upload-rejected": "errors",
    f"{_PREFIX}upload-consent-required": "errors",
    f"{_PREFIX}model-quota-reached": "errors",
    f"{_PREFIX}model-access-denied": "errors",
    f"{_PREFIX}mention-index-unavailable": "errors",
    f"{_PREFIX}reference-not-found": "media-library",
    # Security boundaries
    f"{_PREFIX}security": "overview",
    # Credits, parameters, pipelines & general error reference
    f"{_PREFIX}api-error": "errors",
    f"{_PREFIX}bad-parameter": "errors",
    f"{_PREFIX}batch-integrity": "errors",
    f"{_PREFIX}batch-partial": "errors",
    f"{_PREFIX}cancelled": "errors",
    f"{_PREFIX}chain-manifest": "errors",
    f"{_PREFIX}chain-partial": "errors",
    f"{_PREFIX}confirmation-required": "errors",
    f"{_PREFIX}credit-cap-exceeded": "errors",
    f"{_PREFIX}daemon-recovery": "errors",
    f"{_PREFIX}frame-extraction": "errors",
    f"{_PREFIX}indeterminate-outcome": "errors",
    f"{_PREFIX}insufficient-credits": "errors",
    f"{_PREFIX}provider-credits": "errors",
    f"{_PREFIX}media-download": "errors",
    f"{_PREFIX}scene-concat": "errors",
    f"{_PREFIX}svg-conversion": "errors",
    f"{_PREFIX}task-cancelled": "errors",
    f"{_PREFIX}task-not-found": "errors",
    f"{_PREFIX}video-assembly": "errors",
    f"{_PREFIX}video-processing": "errors",
}


def topic_for_type(problem_type: str | None) -> str:
    """Return the documentation slug explaining *problem_type* (defaults to ``errors``)."""
    if not problem_type:
        return DEFAULT_ERROR_TOPIC
    return ERROR_TYPE_TO_TOPIC.get(problem_type, DEFAULT_ERROR_TOPIC)


def cli_docs_pointer(problem_type: str | None) -> str:
    """CLI command pointer for *problem_type*, e.g. ``gflow docs authentication``."""
    return f"gflow docs {topic_for_type(problem_type)}"


def mcp_docs_pointer(problem_type: str | None) -> str:
    """MCP resource URI pointer for *problem_type*, e.g. ``gflow://docs/authentication``."""
    return f"gflow://docs/{topic_for_type(problem_type)}"


def with_mcp_docs(error: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of *error* with ``docs`` formatted as ``gflow://docs/<topic>``."""
    ptype = error.get("type")
    return {**error, "docs": mcp_docs_pointer(ptype if isinstance(ptype, str) else None)}
