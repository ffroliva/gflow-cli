"""Project title sync from Flow's own project listing (#1799).

``gflow data sync --names`` on flow.google.com: page through ``UpteDb`` directly
(``flow_wire.read_project_page``, 100 projects a page, the largest page Flow accepts) and set
the catalog title of every ``(profile, flow_project_id)`` row Flow lists. Flow wins for the
title; every other column keeps its own rule (#1022), and a project the catalog does not hold
is never inserted.

Every page is read before anything is written, so a read that fails on any page changes
nothing. The read is fresh and uncached (account state, the read-count spike's cache rules
table) and is never on a generation's critical path: only this command sends it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

import structlog

from gflow_cli.api import flow_wire
from gflow_cli.api.flow_wire import WireFallbackReason, WireReadUnavailable
from gflow_cli.errors import AuthExpiredError, ConfigurationError, GFlowError, NetworkError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence
    from pathlib import Path

    from gflow_cli.data.repository import DataRepository

    PageReader = Callable[[str | None], Awaitable[object]]

log = structlog.get_logger(__name__)

# 50 pages of 100 is 5,000 projects; a listing longer than that is reported as truncated.
MAX_TITLE_PAGES = 50
ROUTE = "project_titles_wire"

# Titles are remote bytes later rendered in terminals: strip C0/C1 controls, as
# catalog_sync does for captions.
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SIGNED_OUT = frozenset(
    {
        WireFallbackReason.SIGNED_OUT_SHELL,
        WireFallbackReason.HTTP_401,
        WireFallbackReason.REDIRECT,
    }
)


@dataclass(frozen=True)
class TitleSyncSummary:
    """Outcome of one title sync."""

    projects_listed: int
    pages: int
    titles_written: int
    #: The listing did not end on its own (page cap or a repeated token).
    truncated: bool


def _parse_page(frame: object) -> tuple[dict[str, str], str | None]:
    """``[rows, next_token, …]`` -> ({project_id: title}, next token or None)."""
    if not isinstance(frame, list) or not frame:
        return {}, None
    slots = cast("list[Any]", frame)
    titles: dict[str, str] = {}
    rows = cast("list[Any]", slots[0]) if isinstance(slots[0], list) else []
    for row in rows:
        if not isinstance(row, list) or len(cast("list[Any]", row)) < 2:
            continue
        pid, meta = cast("list[Any]", row)[:2]
        title = cast("list[Any]", meta)[0] if isinstance(meta, list) and meta else None
        if not isinstance(pid, str) or not isinstance(title, str):
            continue
        clean = _CONTROL_CHARS.sub("", title)
        if clean.strip():
            titles[pid] = clean
    token = slots[1] if len(slots) > 1 else None
    return titles, token if isinstance(token, str) and token else None


async def _collect(read_page: PageReader) -> tuple[dict[str, str], int, bool]:
    titles: dict[str, str] = {}
    seen: set[str] = set()
    token: str | None = None
    for page in range(1, MAX_TITLE_PAGES + 1):
        page_titles, token = _parse_page(await read_page(token))
        titles.update(page_titles)
        if token is None:
            return titles, page, False
        if token in seen:
            log.warning("project_titles.repeated_token", page=page)
            return titles, page, True
        seen.add(token)
    log.warning("project_titles.page_cap", pages=MAX_TITLE_PAGES)
    return titles, MAX_TITLE_PAGES, True


async def sync_project_titles(
    read_page: PageReader,
    repo: DataRepository,
    profile_name: str,
    *,
    project_ids: Sequence[str] | None = None,
    dry_run: bool = False,
) -> TitleSyncSummary:
    """Read every listing page through ``read_page``, then write the titles that changed."""
    titles, pages, truncated = await _collect(read_page)
    wanted = set(project_ids) if project_ids else None
    written = 0
    for pid, title in titles.items():
        if wanted is not None and pid not in wanted:
            continue
        record = repo.get_project(profile_name, pid)
        if record is None or record.title == title:
            continue
        if not dry_run:
            repo.update_project_title(profile_name, pid, title)
        written += 1
    summary = TitleSyncSummary(len(titles), pages, written, truncated)
    log.info(
        "project_titles.synced",
        projects_listed=summary.projects_listed,
        pages=pages,
        titles_written=written,
        truncated=truncated,
        dry_run=dry_run,
    )
    return summary


def _unavailable(reason: WireFallbackReason) -> GFlowError:
    detail = f"The direct project listing read is unavailable ({reason.value}); nothing changed."
    if reason in _SIGNED_OUT:
        return AuthExpiredError(
            detail,
            route=ROUTE,
            charged="no",
            remediation_hint=(
                "Run `gflow auth renew` (or `gflow auth login`) for the profile, then sync again."
            ),
        )
    if reason is WireFallbackReason.NETWORK:
        return NetworkError(detail, route=ROUTE, charged="no")
    hint = "`gflow doctor` shows the direct read's health and what blocks it."
    if reason is WireFallbackReason.DISABLED:
        hint = f"Set GFLOW_CLI_WIRE_READS=1 to allow direct reads. {hint}"
    return ConfigurationError(detail, route=ROUTE, remediation_hint=hint)


async def sync_titles_from_flow(
    profile_dir: Path,
    repo: DataRepository,
    profile_name: str,
    *,
    wire_reads: bool,
    project_ids: Sequence[str] | None = None,
    dry_run: bool = False,
) -> TitleSyncSummary:
    """:func:`sync_project_titles` over ``flow_wire``; an unavailable read raises a typed error.

    A throttle window (``RateLimitError`` / ``NetworkError`` from the wire) propagates as is.
    """
    if not wire_reads:
        raise _unavailable(WireFallbackReason.DISABLED)

    async def _read(token: str | None) -> object:
        return await flow_wire.read_project_page(profile_dir, token)

    try:
        return await sync_project_titles(
            _read, repo, profile_name, project_ids=project_ids, dry_run=dry_run
        )
    except WireReadUnavailable as exc:
        log.info("project_titles.unavailable", reason=exc.reason.value)
        raise _unavailable(exc.reason) from None
