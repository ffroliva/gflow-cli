"""Project title sync from Flow's own project listing (#1799).

``gflow data sync --names`` on flow.google.com: page through ``UpteDb`` directly
(``flow_wire.read_project_page``, 100 projects a page, the largest page Flow accepts) and set
the catalog title of every ``(profile, flow_project_id)`` row Flow lists. Flow wins for the
title; every other column keeps its own rule (#1022), and a project the catalog does not hold
is never inserted.

Every page is read before anything is written, and the writes run in one transaction, so a
read that fails on any page, or a write that fails on any row, changes nothing. The read is
fresh and uncached (account state, the read-count spike's cache rules table) and is never on
a generation's critical path: only this command sends it.

:func:`read_project_contents_from_flow` reads one project's contents (``Zzl0ze``, #1815) over
the same rules and typed errors, for the caption and presence sweep that follows the titles.
"""

from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

import structlog

from gflow_cli.api import flow_wire
from gflow_cli.api.flow_wire import WireFallbackReason, WireReadUnavailable
from gflow_cli.errors import (
    AuthExpiredError,
    AuthMissingError,
    ConfigurationError,
    FlowAccountChooserError,
    FlowApiError,
    GFlowError,
    NetworkError,
    RateLimitError,
    WireFormatError,
)
from gflow_cli.profile_store import refuse_if_account_mismatch
from gflow_cli.services.catalog_sync import ProjectGone

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Generator, Sequence
    from pathlib import Path

    from gflow_cli.data.repository import DataRepository

    PageReader = Callable[[str | None], Awaitable[object]]
    Progress = Callable[[str], None]

log = structlog.get_logger(__name__)

# 50 pages of 100 is 5,000 projects; a listing longer than that is reported as truncated.
MAX_TITLE_PAGES = 50
_RPC_NOT_FOUND = 5
ROUTE = "project_titles_wire"
CONTENTS_ROUTE = "project_contents_wire"

# Titles are remote bytes later rendered in terminals: strip C0/C1 controls, as
# catalog_sync does for captions.
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_PROFILE_UNREADABLE = frozenset(
    {WireFallbackReason.STORE_UNREADABLE, WireFallbackReason.NO_CHROME_VERSION}
)
_REFUSED = frozenset(
    {WireFallbackReason.HTTP_400, WireFallbackReason.HTTP_ERROR, WireFallbackReason.RPC_ERROR}
)
_MALFORMED = frozenset({WireFallbackReason.UNPARSEABLE, WireFallbackReason.UNEXPECTED})


@dataclass(frozen=True)
class TitleSyncSummary:
    """Outcome of one title sync."""

    projects_listed: int
    pages: int
    titles_written: int
    #: The listing did not end on its own (page cap or a repeated token).
    truncated: bool


def _parse_page(frame: object, *, first: bool) -> tuple[dict[str, str], set[str], str | None]:
    """``[rows, next_token, …]`` -> ({project_id: title}, every listed id, next token or None).

    ``[]`` is an account with no projects on page 1 and a broken listing after it: Flow
    answers ``[]`` to a token it never issued, and its last page is ``[rows]`` (#1799 spike).
    Empty rows are likewise an empty account on page 1 and a broken listing after it, and
    empty rows that still carry a token never end, so both are unparseable.
    """
    if first and frame == []:
        return {}, set(), None
    slots = cast("list[Any]", frame) if isinstance(frame, list) else []
    if not slots or not isinstance(slots[0], list):
        raise WireReadUnavailable(WireFallbackReason.UNPARSEABLE)
    token = slots[1] if len(slots) > 1 else None
    if token is not None and not isinstance(token, str):  # not a last page: an unreadable one
        raise WireReadUnavailable(WireFallbackReason.UNPARSEABLE)
    token = token or None
    rows = cast("list[Any]", slots[0])
    if not rows and (not first or token is not None):
        raise WireReadUnavailable(WireFallbackReason.UNPARSEABLE)
    titles: dict[str, str] = {}
    listed: set[str] = set()
    for row in rows:
        if not isinstance(row, list) or len(cast("list[Any]", row)) < 2:
            continue
        pid, meta = cast("list[Any]", row)[:2]
        title = cast("list[Any]", meta)[0] if isinstance(meta, list) and meta else None
        if isinstance(pid, str):
            listed.add(pid)  # listed even when its title is unusable
        if not isinstance(pid, str) or not isinstance(title, str):
            continue
        clean = _CONTROL_CHARS.sub("", title)
        if clean.strip():
            titles[pid] = clean
    return titles, listed, token


async def _collect(
    read_page: PageReader, wanted: set[str] | None, on_progress: Progress | None
) -> tuple[dict[str, str], set[str], int, bool]:
    """(usable titles, every listed id, pages read, truncated)."""
    titles: dict[str, str] = {}
    listed: set[str] = set()
    seen: set[str] = set()
    token: str | None = None
    for page in range(1, MAX_TITLE_PAGES + 1):
        if on_progress is not None:
            on_progress(f"reading page {page}")
        page_titles, page_ids, token = _parse_page(await read_page(token), first=page == 1)
        titles.update(page_titles)
        listed |= page_ids
        if token is None or (wanted is not None and wanted <= listed):
            return titles, listed, page, False
        if token in seen:
            log.warning("project_titles.repeated_token", page=page)
            return titles, listed, page, True
        seen.add(token)
    log.warning("project_titles.page_cap", pages=MAX_TITLE_PAGES)
    return titles, listed, MAX_TITLE_PAGES, True


async def sync_project_titles(
    read_page: PageReader,
    repo: DataRepository,
    profile_name: str,
    *,
    project_ids: Sequence[str] | None = None,
    dry_run: bool = False,
    on_progress: Progress | None = None,
) -> TitleSyncSummary:
    """Read the listing through ``read_page`` (stopping early once every wanted project is
    listed), then write the titles that changed, in one transaction."""
    wanted = set(project_ids) if project_ids else None
    titles, listed, pages, truncated = await _collect(read_page, wanted, on_progress)
    catalog = repo.project_titles(profile_name)  # one read, not one per listed project
    changed = {
        pid: title
        for pid, title in titles.items()
        if pid in catalog and catalog[pid] != title and (wanted is None or pid in wanted)
    }
    if changed and not dry_run:
        repo.update_project_titles(profile_name, changed)
    written = len(changed)
    summary = TitleSyncSummary(len(listed), pages, written, truncated)
    log.info(
        "project_titles.synced",
        projects_listed=summary.projects_listed,
        pages=pages,
        titles_written=written,
        truncated=truncated,
        dry_run=dry_run,
    )
    return summary


def _unavailable(reason: WireFallbackReason, route: str = ROUTE) -> GFlowError:
    if route == CONTENTS_ROUTE:  # mid-sweep: titles and earlier projects are already saved
        detail = (
            f"The direct project contents read is unavailable ({reason.value}); this project "
            "was not read, and what earlier steps wrote is kept."
        )
    else:
        detail = (
            f"The direct project listing read is unavailable ({reason.value}); nothing changed."
        )
    if reason in flow_wire.AUTH_REASONS:
        return AuthExpiredError(
            detail,
            route=route,
            charged="no",
            remediation_hint=(
                "Run `gflow auth renew` (or `gflow auth login`) for the profile, "
                "then run this again."
            ),
        )
    if reason in _PROFILE_UNREADABLE:
        return AuthMissingError(
            detail,
            route=route,
            charged="no",
            remediation_hint=(
                "Close any Chrome window using the profile, then run "
                "`gflow auth login --browser chrome` for it."
            ),
        )
    # A read's lost reply changed nothing in Flow: the same as a network failure.
    if reason in (WireFallbackReason.NETWORK, WireFallbackReason.REPLY_LOST):
        return NetworkError(detail, route=route, charged="no")
    if reason in _REFUSED:
        return FlowApiError(
            detail,
            route=route,
            charged="no",
            remediation_hint="Flow refused the listing read. Sync again later; `gflow doctor` "
            "shows the direct read's health.",
        )
    if reason in _MALFORMED:
        return WireFormatError(
            detail,
            route=route,
            charged="no",
            next_action="none",
            remediation_hint="Flow's listing reply has a shape gflow does not read; please "
            "report it with `gflow doctor` output.",
        )
    if reason is WireFallbackReason.ACCOUNT_MISMATCH:  # #773
        return FlowAccountChooserError(
            detail,
            route=route,
            remediation_hint=(
                "A failed `gflow auth login --account` marked the profile. Run "
                "`gflow auth login --profile <name> --account <email>` as the required "
                "account, then sync again."
            ),
        )
    hint = "`gflow doctor` shows the direct read's health and what blocks it."
    if reason is WireFallbackReason.DISABLED:
        hint = f"Set GFLOW_CLI_WIRE_READS=1 to allow direct reads. {hint}"
    return ConfigurationError(detail, route=route, remediation_hint=hint)


async def sync_titles_from_flow(
    profile_dir: Path,
    repo: DataRepository,
    profile_name: str,
    *,
    wire_reads: bool,
    project_ids: Sequence[str] | None = None,
    dry_run: bool = False,
    on_progress: Progress | None = None,
) -> TitleSyncSummary:
    """:func:`sync_project_titles` over ``flow_wire``; an unavailable read raises a typed error.

    A throttle window (``RateLimitError`` / ``NetworkError`` from the wire) is raised again
    with this route and ``charged="no"``: the wire's own carry the credits read's.
    """
    if not wire_reads:
        raise _unavailable(WireFallbackReason.DISABLED)

    async def _read(token: str | None) -> object:
        return await flow_wire.read_project_page(profile_dir, token)

    with _typed_wire_errors(profile_dir, ROUTE):
        return await sync_project_titles(
            _read,
            repo,
            profile_name,
            project_ids=project_ids,
            dry_run=dry_run,
            on_progress=on_progress,
        )


async def read_project_contents_from_flow(
    profile_dir: Path, project_id: str, *, wire_reads: bool
) -> object:
    """One project's ``Zzl0ze`` frame over ``flow_wire`` (#1815); failures as for the titles.

    Flow's status 5 (the project was deleted in Flow, measured 2026-12-08) raises
    :class:`~gflow_cli.services.catalog_sync.ProjectGone`, which the sweep skips."""
    if not wire_reads:
        raise _unavailable(WireFallbackReason.DISABLED, CONTENTS_ROUTE)
    with _typed_wire_errors(profile_dir, CONTENTS_ROUTE):
        try:
            return await flow_wire.read_project_contents(profile_dir, project_id)
        except WireReadUnavailable as exc:
            if set(exc.codes) == {_RPC_NOT_FOUND}:
                raise ProjectGone(project_id) from None
            raise


@contextmanager
def _typed_wire_errors(profile_dir: Path, route: str) -> Generator[None]:
    """An unavailable read raises its typed error, and a throttle window (``RateLimitError`` /
    ``NetworkError`` from the wire) is raised again with ``route`` and ``charged="no"``: the
    wire's own carry the credits read's."""
    try:
        yield
    except WireReadUnavailable as exc:
        log.info("project_titles.unavailable", reason=exc.reason.value, route=route)
        if exc.reason is WireFallbackReason.ACCOUNT_MISMATCH:
            refuse_if_account_mismatch(profile_dir)  # #773: names the account to sign in as
        raise _unavailable(exc.reason, route) from None
    except RateLimitError as exc:
        raise RateLimitError(
            exc.detail,
            status=exc.status,
            route=route,
            retry_after=exc.retry_after,
            charged="no",
            remediation_hint="Flow is throttling this account; wait a minute, then sync again.",
        ) from exc
    except NetworkError as exc:
        raise NetworkError(exc.detail, status=exc.status, route=route, charged="no") from exc
