# pyright: reportUnusedFunction=false, reportPrivateUsage=false
"""The read path: the live browser's session headers and the shell tokens."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, cast

import httpx
import structlog

from gflow_cli.api import flow_wire
from gflow_cli.api.submit_policy import not_sent
from gflow_cli.api.transports._common import MISSING_PROJECT_HINT
from gflow_cli.api.transports.batchexecute import parse_frames, rpc_errors
from gflow_cli.api.transports.direct_http._gateway import _post_request
from gflow_cli.api.transports.frame_builder import build_rpc_body
from gflow_cli.auth.cookies import sent_to_flow_host
from gflow_cli.errors import ConfigurationError

if TYPE_CHECKING:
    from playwright.async_api import Page

log = structlog.get_logger(__name__)

#: The composer's saved picker state on flow.google.com (spike 2026-11-27-selected-video-model).
PROMPT_BOX_SETTINGS_KEY = "flow-prompt-box-settings"


async def _session_headers(page: Page, profile_dir: Path) -> dict[str, str]:
    """Read path: the live browser's cookies (the on-disk store is locked while Chrome
    holds the profile) and the profile's own user agent. Read without a URL filter and
    matched by domain: a URL filter also drops path-scoped cookies (#222). Called before
    every request, never cached: cookies rotate in a long-lived process."""
    try:
        cookies = await page.context.cookies()
    except Exception as exc:
        raise not_sent(f"cookie_error:{type(exc).__name__}") from exc
    cookie_header = "; ".join(
        f"{name}={value}"
        for c in cookies
        if (name := c.get("name"))
        and (value := c.get("value"))
        and sent_to_flow_host(c.get("domain", ""))
    )
    if not cookie_header:
        raise not_sent("cookies_empty")
    headers = {"accept-language": "en-US,en;q=0.9", "cookie": cookie_header}
    if ua := flow_wire.user_agent(profile_dir):
        headers["user-agent"] = ua
    return headers


async def _shell(client: httpx.AsyncClient, page: Page, profile_dir: Path) -> flow_wire.Tokens:
    """Read path: ``at`` / ``f.sid`` / ``bl`` from flow_wire's shell GET.

    Called before the mint, never after a send. Each fetch first drops the cached ``at`` and
    the signed-out mark: either may come from a read of the on-disk cookies, and this path
    sends the live browser's. A 401 fetches once more with freshly read cookies; a second
    401, a shell with no ``at`` or a redirect (to sign-in) is a signed-out session.
    """
    for refetch in (False, True):
        headers = await _session_headers(page, profile_dir)
        flow_wire.session_recovered(profile_dir)
        try:
            return await flow_wire.shell_tokens(client, profile_dir, headers)
        except flow_wire.WireReadUnavailable as exc:
            reason = exc.reason
            if reason is not flow_wire.WireFallbackReason.HTTP_401 or refetch:
                raise not_sent(reason.value, auth=reason in flow_wire.AUTH_REASONS) from exc
        except Exception as exc:
            raise not_sent(f"shell_tokens:{type(exc).__name__}") from exc
    raise AssertionError("unreachable")  # pragma: no cover - the loop returns or raises


#: ``ngNC2``, the project read Flow's own project page sends. Its in-band status for a project
#: id the account cannot open: 5 (NOT_FOUND), for the all-zero id and a random UUID alike,
#: while an owned project answers a frame naming its id (#1864,
#: ``scripts/dev/spike_missing_project_read.py``).
PROJECT_READ_RPC = "ngNC2"
_NOT_FOUND = 5
_PROJECT_READ_S = 3.0  # measured 0.1-0.2 s; a hung read fails open after 3 s
#: Projects this process has read as found or created, per profile: ``ngNC2`` is paid
#: once per project (#1931).
_found_projects: set[tuple[Path, str]] = set()


def _project_key(profile_dir: Path, project_id: str) -> tuple[Path, str]:
    """Canonical ``_found_projects`` key across relative and resolved ``Path`` aliases."""
    return (profile_dir.resolve(), project_id)


def is_found_project(profile_dir: Path, project_id: str) -> bool:
    """Whether ``(profile_dir, project_id)`` was already confirmed or created in-process."""
    return _project_key(profile_dir, project_id) in _found_projects


def record_found_project(profile_dir: Path, project_id: object) -> None:
    """Seed ``_found_projects`` once this process creates ``project_id``; the entry lasts for
    the rest of the process, as a read's does (#1931)."""
    if isinstance(project_id, str) and project_id.strip():
        _found_projects.add(_project_key(profile_dir, project_id))


async def _project_shell(
    client: httpx.AsyncClient, page: Page, profile_dir: Path, project_id: str
) -> flow_wire.Tokens:
    """:func:`_shell`, then refuse a ``project_id`` Flow reads as not found, before any mint.

    The page-side check (#974) needs ``/project/<id>`` to load, which the direct route never
    waits for, and Flow accepts a direct write into a missing project (#1864). Only a
    positive NOT_FOUND refuses: a read that fails, times out or answers anything else
    leaves the request to Flow, as before this check existed.
    """
    shell = await _shell(client, page, profile_dir)
    # shortcut: a found or created project is not re-read, so one deleted later in a
    # long-lived process goes to Flow unchecked (the pre-#1864 behaviour); re-read per call
    # if that matters.
    if is_found_project(profile_dir, project_id):
        return shell
    headers = await _session_headers(page, profile_dir)  # a cookie failure is NotSent, as below
    body = build_rpc_body(PROJECT_READ_RPC, [f"tools/PINHOLE/projects/{project_id}"], shell.at)
    request = _post_request(PROJECT_READ_RPC, "/", shell, headers, body)
    request.extensions["timeout"] = httpx.Timeout(_PROJECT_READ_S).as_dict()
    try:
        reply = await client.send(request)
        text = reply.text if reply.status_code == 200 else ""
    except Exception as exc:  # noqa: BLE001 - an unreadable project never blocks a request
        log.info("direct.project_unread", cause=type(exc).__name__)
        return shell
    if any(rpcid == PROJECT_READ_RPC and frame for rpcid, frame in parse_frames(text)):
        _found_projects.add(_project_key(profile_dir, project_id))
    elif any(e.rpcid == PROJECT_READ_RPC and e.code == _NOT_FOUND for e in rpc_errors(text)):
        raise ConfigurationError(
            detail=(
                f"Flow's project read answered project {project_id} with NOT_FOUND: that "
                f"project id is not found, or not accessible to this account. Nothing was sent."
            ),
            remediation_hint=MISSING_PROJECT_HINT,
            retryable=False,
        )
    else:
        log.info("direct.project_unread", status=reply.status_code)
    return shell


async def _prompt_box_settings(page: Page) -> dict[str, object] | None:
    """The account's selected composer settings, or ``None`` when they cannot be read.

    One ``localStorage`` read on a page already on flow.google.com (the armed mint page): no
    navigation, no click. ``localStorage`` belongs to the browser profile, which is the gflow
    profile, so this is the selection Flow's own UI would send.
    """
    try:
        raw = await page.evaluate("k => localStorage.getItem(k)", PROMPT_BOX_SETTINGS_KEY)
        parsed: object = json.loads(raw) if isinstance(raw, str) else None
    except Exception as exc:  # noqa: BLE001 - an unread selection routes to the UI path
        log.info("direct.selection_unread", cause=type(exc).__name__)
        return None
    return cast("dict[str, object]", parsed) if isinstance(parsed, dict) else None
