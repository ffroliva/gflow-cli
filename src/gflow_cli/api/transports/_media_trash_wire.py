"""Payload encoding, response parsing and page evaluation for media trash/restore (#1363).

Flow mutations for media items use batchexecute RPC ``pGCYOe``. Moving to Trash sets the
field mask ``metadata.archived`` with flag ``[null, null, 1]``. Restoring clears
that field only. Both operations echo the media record in
slot ``[0][0]``, with slot ``[0][0][3][2]`` indicating the archived state (``true`` for
trashed, ``null`` for restored).
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit

import structlog
from playwright.async_api import Error as PlaywrightError

from gflow_cli.api.flow_wire import Tokens, build_rpc_request, extract_wiz_token
from gflow_cli.api.transports._common import raise_if_known_landing
from gflow_cli.api.transports.batchexecute import parse_frames, rpc_errors
from gflow_cli.errors import AuthExpiredError, FlowApiError, WireFormatError
from gflow_cli.redaction import redact_sensitive_text

if TYPE_CHECKING:
    from playwright.async_api import Page

log = structlog.get_logger(__name__)

TRASH_RPC = "pGCYOe"
TRASH_FIELD_MASK = "metadata.archived"
#: Flow's own page also clears ``collection_id``; Flow refuses that (code 3) for a character's
#: image (measured 2026-12-25, #2201). Trashing sets ``metadata.archived`` only.
RESTORE_FIELD_MASKS = ("metadata.archived",)

SCRAPE_WIZ_JS = """
() => {
    return {
        at: window.WIZ_global_data?.SNlM0e || '',
        fsid: window.WIZ_global_data?.FdrFJe || '',
        bl: window.WIZ_global_data?.cfb2h || '',
    };
}
"""

#: ``page.evaluate`` has no timeout of its own; a stalled reply must not hold the command.
_PAGE_RPC_SECONDS = 60.0

EVAL_FETCH_JS = """
async ({ url, body }) => {
    const resp = await fetch(url, {
        method: 'POST',
        headers: {
            'content-type': 'application/x-www-form-urlencoded;charset=UTF-8',
            'x-same-domain': '1',
        },
        body: body,
    });
    return { status: resp.status, text: await resp.text() };
}
"""


def _as_list(val: object) -> list[object] | None:
    return cast("list[object]", val) if isinstance(val, list) else None


def build_mutation_payload(media_id: str, project_id: str, *, archived: bool) -> list[Any]:
    """Return inner batchexecute JSON payload for pGCYOe trash/restore mutation."""
    if archived:
        return [
            [[media_id, None, None, [None, None, 1], project_id]],
            [[TRASH_FIELD_MASK]],
        ]
    return [
        [[media_id, "", None, [], project_id]],
        [list(RESTORE_FIELD_MASKS)],
    ]


def build_trash_payload(media_id: str, project_id: str) -> list[Any]:
    """Return inner batchexecute JSON payload for pGCYOe trash mutation."""
    return build_mutation_payload(media_id, project_id, archived=True)


def build_restore_payload(media_id: str, project_id: str) -> list[Any]:
    """Return inner batchexecute JSON payload for pGCYOe restore mutation."""
    return build_mutation_payload(media_id, project_id, archived=False)


def _shown(reply: object) -> str:
    return redact_sensitive_text(repr(reply))[:200]


def parse_mutation_response(
    frame: object, expected_media_id: str | None = None, *, archived: bool
) -> dict[str, Any]:
    """Validate and extract trash/restore response from pGCYOe frame."""
    rows = _as_list(frame)
    if not rows or not rows[0]:
        raise WireFormatError(f"Unexpected pGCYOe response frame: {_shown(frame)}", charged="no")
    first_row = _as_list(rows[0])
    if not first_row or not first_row[0]:
        raise WireFormatError(f"Unexpected pGCYOe response frame: {_shown(frame)}", charged="no")
    item = _as_list(first_row[0])
    if not item or len(item) < 1:
        raise WireFormatError(
            f"Unexpected pGCYOe item structure: {_shown(first_row[0])}", charged="no"
        )

    media_id = str(item[0]) if item[0] is not None else ""
    if expected_media_id and media_id != expected_media_id:
        raise WireFormatError(
            f"pGCYOe response media ID mismatch: expected {expected_media_id}, "
            f"got {_shown(media_id)}",
            charged="no",
        )

    metadata: list[object] | None = _as_list(item[3]) if len(item) > 3 else None
    is_archived: object = metadata[2] if (metadata is not None and len(metadata) > 2) else None

    if archived:
        if is_archived not in (True, 1):
            raise WireFormatError(
                f"pGCYOe response did not set archived flag to True: {_shown(is_archived)}",
                charged="no",
            )
    else:
        if is_archived not in (None, False, 0):
            raise WireFormatError(
                f"pGCYOe response did not clear archived flag: {_shown(is_archived)}",
                charged="no",
            )

    project_id = str(item[4]) if len(item) > 4 and item[4] is not None else ""
    workflow_id = (
        str(metadata[4])
        if (metadata is not None and len(metadata) > 4 and metadata[4] is not None)
        else ""
    )
    return {
        "media_id": media_id,
        "project_id": project_id,
        "workflow_id": workflow_id,
        "archived": True if is_archived in (True, 1) else False,
        "status": "trashed" if archived else "restored",
    }


def parse_trash_response(frame: object, expected_media_id: str | None = None) -> dict[str, Any]:
    """Validate and extract trash response from pGCYOe frame.

    Asserts slot [0][0][0] matches expected media ID and slot [0][0][3][2] is True.
    """
    return parse_mutation_response(frame, expected_media_id=expected_media_id, archived=True)


def parse_restore_response(frame: object, expected_media_id: str | None = None) -> dict[str, Any]:
    """Validate and extract restore response from pGCYOe frame.

    Asserts slot [0][0][0] matches expected media ID and slot [0][0][3][2] is None.
    """
    return parse_mutation_response(frame, expected_media_id=expected_media_id, archived=False)


async def page_scrape_wiz_tokens(
    page: Page,
    *,
    at_label: str,
    always_goto: bool = False,
) -> Tokens:
    """Ensure ``page`` is on ``flow.google.com`` and scrape WIZ CSRF tokens."""
    current = page.url or ""
    if always_goto or urlsplit(current).hostname != "flow.google.com":
        await page.goto("https://flow.google.com", wait_until="domcontentloaded", timeout=45_000)
        await raise_if_known_landing(page, requested="https://flow.google.com", at=at_label)

    raw_eval = await page.evaluate(SCRAPE_WIZ_JS)
    tokens_res: dict[str, str] = (
        cast("dict[str, str]", raw_eval) if isinstance(raw_eval, dict) else {}
    )
    at: str = str(tokens_res.get("at", "")).strip()
    fsid: str | None = str(tokens_res.get("fsid", "")).strip() or None
    bl: str | None = str(tokens_res.get("bl", "")).strip() or None

    if not at:
        try:
            content = await page.content()
        except PlaywrightError as exc:
            # The page went away mid-read: no tokens, so the signed-out error below says so.
            log.info("page_rpc.page_content_unavailable", error=type(exc).__name__)
            content = ""
        at = extract_wiz_token(content, "SNlM0e") or ""
        if not fsid:
            fsid = extract_wiz_token(content, "FdrFJe")
        if not bl:
            bl = extract_wiz_token(content, "cfb2h")

    if not at:
        raise AuthExpiredError(
            "Signed out of Flow: missing 'at' token in page",
            charged="no",
        )
    return Tokens(at=at, fsid=fsid, bl=bl)


async def page_exec_batchexecute(
    page: Page,
    rpcid: str,
    payload: list[Any],
    *,
    at_label: str,
    action_label: str | None = None,
    always_goto: bool = False,
) -> object:
    """Execute one batchexecute RPC inside Playwright page context and return its first frame."""
    tokens = await page_scrape_wiz_tokens(page, at_label=at_label, always_goto=always_goto)
    req = build_rpc_request(rpcid, tokens, headers={}, payload=payload)

    try:
        async with asyncio.timeout(_PAGE_RPC_SECONDS):
            raw = await page.evaluate(
                EVAL_FETCH_JS,
                {"url": str(req.url), "body": req.content.decode("utf-8")},
            )
    except (PlaywrightError, TimeoutError) as exc:  # sent, or about to be: no status says which
        raise FlowApiError(
            f"No reply from Flow page evaluation ({rpcid}): {type(exc).__name__}",
            route=rpcid,
            charged="no",
        ) from None
    res = cast("dict[str, Any]", raw)
    status = cast("int", res.get("status", 0))
    text = cast("str", res.get("text", ""))
    if status != 200:
        raise FlowApiError(
            f"HTTP {status} from Flow page evaluation ({rpcid})",
            status=status,
            route=rpcid,
            charged="no",
        )
    frames = [p for r, p in parse_frames(text) if r == rpcid]
    if not frames:
        errors = rpc_errors(text)
        code = errors[0].code if errors and errors[0].code is not None else None
        label = f"{rpcid} {action_label}" if action_label else rpcid
        raise FlowApiError(
            f"{label} rejected by Flow (code={code})",
            status=status,
            code=code,
            route=rpcid,
            charged="no",
        )
    return frames[0]


async def page_set_archived(
    page: Page, media_id: str, project_id: str, *, archived: bool
) -> dict[str, Any]:
    """Execute pGCYOe trash/restore mutation inside Playwright page context."""
    payload = build_mutation_payload(media_id, project_id, archived=archived)
    action = "trash" if archived else "restore"
    frame = await page_exec_batchexecute(
        page,
        TRASH_RPC,
        payload,
        at_label="migrated.media_trash",
        action_label=action,
        always_goto=True,
    )
    return parse_mutation_response(frame, expected_media_id=media_id, archived=archived)


async def page_trash_media(page: Page, media_id: str, project_id: str) -> dict[str, Any]:
    """Execute pGCYOe trash mutation inside Playwright page context."""
    return await page_set_archived(page, media_id, project_id, archived=True)


async def page_restore_media(page: Page, media_id: str, project_id: str) -> dict[str, Any]:
    """Execute pGCYOe restore mutation inside Playwright page context."""
    return await page_set_archived(page, media_id, project_id, archived=False)
