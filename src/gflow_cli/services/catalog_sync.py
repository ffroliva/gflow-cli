"""Catalog name/presence sync from Flow project listings (#543).

Source endpoint: ``GET .../trpc/flow.projectInitialData?input=…`` with
``toolName="PINHOLE"`` — the Flow editor's own initial-data call, live-verified
2026-08-16 (~0.5s, session-cookie auth, no page navigation, credit-free).
:meth:`FlowApiClient.fetch_project_listing` returns its tRPC envelope
verbatim; this module turns it into catalog writes.

Identity model: the media UUID is the identity; display names are SEARCH KEYS
only (captions the Flow UI shows). Names come exclusively from
``workflows[].metadata`` (``primaryMediaId`` -> ``displayName``); presence
comes exclusively from ``media[].name``. ``externalReferenceMedia`` (preset
voices etc.) contributes neither — keying a ghost-mark sweep on it would
falsely retain or resurrect rows.

On flow.google.com the labs route is retired, so the listing is the project page's own
``Zzl0ze`` read (:func:`parse_project_contents`, #1815), sent directly with no browser.

Safety rails (PLAN risk register):

- Harvested ids are remote bytes later interpolated into selectors — anything
  failing strict UUID validation is dropped and counted, never stored.
- Absence proves nothing on a partial listing: any pagination marker anywhere
  in the payload flips ``complete`` to False, and an incomplete listing must
  never ghost-mark.
"""

from __future__ import annotations

import random
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

import structlog

from gflow_cli.api.video import is_media_uuid
from gflow_cli.config import parse_jitter_range
from gflow_cli.data.repository import ProjectWork
from gflow_cli.errors import (
    AuthExpiredError,
    ConfigurationError,
    SyncPartialError,
    WafRejectionError,
    free_read,
)
from gflow_cli.services import collection_mirror

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

log = structlog.get_logger(__name__)

# Seam for tests to patch — jitter sleeps between project fetches route here.
_sleep = time.sleep

# Minimal-jitter default (seconds) between consecutive project fetches when
# settings carry no jitter_range — enough to break the burst signature without
# wasting wall-clock; widen via GFLOW_CLI_JITTER_RANGE on observed WAF 403s.
_DEFAULT_JITTER_RANGE = (0.5, 1.5)

# Keys whose presence (with a truthy value — `totalCount: 0` / `hasMore: false`
# deliberately do not flag) anywhere in the payload signals the listing is
# paginated — i.e. NOT the complete project.
PAGINATION_MARKER_KEYS = frozenset(
    {
        "nextPageToken",
        "pageToken",
        "cursor",
        "totalCount",
        "hasMore",
        "pageInfo",
        "continuationToken",
    }
)

# ponytail: bounded recursion — real payloads nest ~6 deep; 16 is headroom,
# and anything deeper is not a shape we should trust anyway.
_MARKER_WALK_MAX_DEPTH = 16

# Harvested captions are remote bytes later rendered in terminals and stored
# in the catalog — strip C0/C1 control chars (ESC/BEL etc.) at parse time.
# Same character class as doctor's _scrub, deliberately not imported from it.
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f]")


# The largest Zzl0ze reply measured complete (377 records, 2026-12-08, #1815). One this size
# or larger may be a first page, so absence in it proves nothing: it is not called complete.
ZZL0ZE_LARGEST_MEASURED = 377


class ProjectGone(Exception):  # noqa: N818
    """Flow answers that the project does not exist (deleted in Flow): skipped, not failed."""

    def __init__(self, project_id: str) -> None:
        super().__init__(project_id)
        self.project_id = project_id


@dataclass(frozen=True)
class ListingParse:
    """Parsed view of one project listing.

    ``names`` maps media UUID -> displayName; ``present`` is the set of media
    UUIDs the listing contains; ``complete`` is False when any pagination
    marker was seen; ``dropped`` counts harvested ids rejected by strict UUID
    validation.
    """

    names: dict[str, str]
    present: frozenset[str]
    complete: bool
    dropped: int
    archived: frozenset[str] = frozenset()


@dataclass(frozen=True)
class SyncSummary:
    """Outcome of one ``gflow data sync --names`` run."""

    projects_visited: int
    names_written: int
    ghosts_marked: int
    rows_still_nameless: int
    #: (project_id, error) records for per-project fetch/parse failures.
    failures: tuple[tuple[str, Exception], ...]
    #: Ghost-marked rows un-tombstoned because their media reappeared.
    ghosts_cleared: int = 0
    #: Projects Flow says no longer exist: skipped, never ghost-marked (#1815).
    projects_gone: int = 0
    #: Projects with absent rows whose listing was not known complete, so no ghost marks.
    incomplete_projects: int = 0
    #: Projects with downloads that ``--max-projects`` left unchecked for deletions.
    downloaded_unchecked: int = 0


def _has_pagination_marker(node: Any, depth: int = 0) -> bool:
    """True if any pagination-marker key holds a truthy value, recursively."""
    if depth > _MARKER_WALK_MAX_DEPTH:
        # An uninspectable container past the depth ceiling counts as a marker:
        # "complete" is the license to ghost-mark, so err toward incomplete.
        return isinstance(node, (dict, list))
    if isinstance(node, dict):
        mapping = cast("dict[str, Any]", node)
        return any(
            (key in PAGINATION_MARKER_KEYS and bool(value))
            or _has_pagination_marker(value, depth + 1)
            for key, value in mapping.items()
        )
    if isinstance(node, list):
        items = cast("list[Any]", node)
        return any(_has_pagination_marker(item, depth + 1) for item in items)
    return False


@dataclass(frozen=True, slots=True)
class MediaAttribution:
    """What the SERVER says produced a media — observed, never inferred.

    gflow records attribution from two sources today: the classic
    ``batchGenerateImages`` response (observed) and, on the agentic arm, the
    request we sent (assumed — ``agentic.py`` synthesises ``model_name_type``,
    ``seed``, ``aspect_ratio`` and more because they live in a Web-Worker SSE
    stream Playwright cannot observe). Both land in the same catalog column.

    Observed 2026-08-26: an agentic run requested ``GEM_PIX_2`` and Flow
    generated with ``NARWHAL``; the CLI exited 0 and recorded the request.

    ``flow.projectInitialData`` carries the truth for BOTH arms, keyed by the
    media UUID the agentic scraper already extracts — so "unobservable from the
    DOM" was never the same as "unknowable".
    """

    model_name_type: str | None
    seed: int | None
    aspect_ratio: str | None


def parse_media_attribution(payload: dict[str, Any]) -> dict[str, MediaAttribution]:
    """Map media UUID -> server-side attribution from a project listing.

    Rows without ``image.generatedImage`` are OMITTED rather than defaulted: a
    placeholder would be indistinguishable from an observation, which is the
    defect this function exists to detect.

    Raises ``ValueError`` on an unrecognised envelope, matching
    :func:`parse_project_listing` — returning ``{}`` would read as "the server
    attributes nothing", which a caller would take as agreement.
    """
    contents = _project_contents(payload)
    out: dict[str, MediaAttribution] = {}
    for item in cast("list[Any]", contents.get("media") or []):
        if not isinstance(item, dict):
            continue
        entry = cast("dict[str, Any]", item)
        name = entry.get("name")
        if not isinstance(name, str) or not is_media_uuid(name):
            continue
        image = entry.get("image")
        if not isinstance(image, dict):
            continue
        gen = cast("dict[str, Any]", image).get("generatedImage")
        if not isinstance(gen, dict):
            continue
        g = cast("dict[str, Any]", gen)
        raw_seed = g.get("seed")
        seed: int | None
        try:
            # The wire sends seed as a STRING; the catalog column is an int, so
            # a raw passthrough would compare unequal to every recorded row.
            seed = int(raw_seed) if raw_seed is not None else None
        except (TypeError, ValueError):
            seed = None
        model = g.get("modelNameType")
        aspect = g.get("aspectRatio")
        out[name] = MediaAttribution(
            model_name_type=model if isinstance(model, str) else None,
            seed=seed,
            aspect_ratio=aspect if isinstance(aspect, str) else None,
        )
    return out


def _project_contents(payload: dict[str, Any]) -> dict[str, Any]:
    """Shared envelope unwrap — one definition, so the two parsers cannot drift."""
    try:
        raw: Any = payload["result"]["data"]["json"]["projectContents"]
    except (KeyError, TypeError) as exc:
        msg = "payload has no result.data.json.projectContents"
        raise ValueError(msg) from exc
    if not isinstance(raw, dict):
        msg = "projectContents is not an object"
        raise ValueError(msg)
    return cast("dict[str, Any]", raw)


def parse_project_listing(payload: dict[str, Any]) -> ListingParse:
    """Extract names + presence from a ``flow.projectInitialData`` envelope.

    Raises ``ValueError`` when ``result.data.json.projectContents`` is absent
    — an unrecognized envelope must fail loudly, not sync an empty project.
    """
    contents = _project_contents(payload)

    dropped = 0

    present: set[str] = set()
    for item in cast("list[Any]", contents.get("media") or []):
        entry = cast("dict[str, Any]", item) if isinstance(item, dict) else None
        name: Any = entry.get("name") if entry is not None else None
        if isinstance(name, str) and is_media_uuid(name):
            present.add(name)
        elif name is not None:
            dropped += 1

    names: dict[str, str] = {}
    for wf in cast("list[Any]", contents.get("workflows") or []):
        wf_entry = cast("dict[str, Any]", wf) if isinstance(wf, dict) else None
        raw_meta: Any = wf_entry.get("metadata") if wf_entry is not None else None
        if not isinstance(raw_meta, dict):
            continue
        meta = cast("dict[str, Any]", raw_meta)
        media_id: Any = meta.get("primaryMediaId")
        display_name: Any = meta.get("displayName")
        if isinstance(display_name, str):
            display_name = _CONTROL_CHARS.sub("", display_name)
        if media_id is None or not isinstance(display_name, str) or not display_name.strip():
            # Degenerate workflow (no join key / no usable caption): skip,
            # uncounted. A caption that is empty after .strip() would store ""
            # — the row would look synced yet still match the nameless query,
            # resweeping forever.
            continue
        if isinstance(media_id, str) and is_media_uuid(media_id):
            names[media_id] = display_name
        else:
            dropped += 1

    return ListingParse(
        names=names,
        present=frozenset(present),
        complete=not _has_pagination_marker(payload),
        dropped=dropped,
    )


def _uuids(values: Sequence[Any]) -> tuple[set[str], int]:
    """(the values that are media UUIDs, how many others were not None)."""
    good = {v for v in values if isinstance(v, str) and is_media_uuid(v)}
    return good, sum(1 for v in values if v is not None and not (isinstance(v, str) and v in good))


def parse_project_contents(frame: Any) -> ListingParse:
    """Extract names + presence from a flow.google.com ``Zzl0ze`` reply (#1815).

    Slot 1 holds the project's items, ``[item_id, _, _, [caption, ts, archived, _,
    primary_media_id, …], project_id]``: for an image the item id is the id gflow records as
    its workflow id and the primary media id its media id, for a video the other way round,
    so both ids are named and present. Slot 2 holds media records keyed by media id at 0. A
    trashed item was still listed in the one measurement. No page token has been observed;
    the listing is called complete only when no top-level slot is a string (where a token
    would be), no page-marker key appears anywhere, and it holds fewer records than
    :data:`ZZL0ZE_LARGEST_MEASURED`. Raises ``ValueError`` on any other shape.
    """
    slots = cast("list[Any]", frame) if isinstance(frame, list) else None
    if (
        slots is None
        or len(slots) < 3
        or not all(x is None or isinstance(x, list) for x in slots[1:3])
    ):
        msg = "Zzl0ze reply has no item and media slots"
        raise ValueError(msg)
    names: dict[str, str] = {}
    present: set[str] = set()
    archived: set[str] = set()
    dropped = 0
    for raw in cast("list[Any]", slots[1] or []):
        item = cast("list[Any]", raw) if isinstance(raw, list) else []
        meta = cast("list[Any]", item[3]) if len(item) > 3 and isinstance(item[3], list) else []
        ids, bad = _uuids([item[0] if item else None, meta[4] if len(meta) > 4 else None])
        present |= ids
        dropped += bad
        if len(meta) > 2 and meta[2]:
            archived |= ids
        caption = _CONTROL_CHARS.sub("", meta[0]) if meta and isinstance(meta[0], str) else ""
        if caption.strip():
            names.update({media_id: caption for media_id in ids})
    for raw in cast("list[Any]", slots[2] or []):
        ids, bad = _uuids([cast("list[Any]", raw)[0] if isinstance(raw, list) and raw else None])
        present |= ids
        dropped += bad
    return ListingParse(
        names=names,
        present=frozenset(present),
        complete=not any(isinstance(x, str) for x in slots)
        and not _has_pagination_marker(slots)
        and max(len(slots[1] or []), len(slots[2] or [])) < ZZL0ZE_LARGEST_MEASURED,
        dropped=dropped,
        archived=frozenset(archived),
    )


def _read_listing(
    client: Any, project_id: str, parse: Callable[[Any], ListingParse]
) -> ListingParse:
    """One project's parsed listing; the read writes nothing in Flow, so a failure is an
    uncharged retry (#1810)."""
    with free_read():
        return parse(client.fetch_project_listing(project_id))


def ensure_prompts_stored(settings: Any) -> None:
    """Privacy gate shared by ``run_sync`` and the CLI boundary (#543).

    Raises ``ConfigurationError`` (exit 11) when ``history_prompts`` is
    ``redacted`` — sync stores remote display names, which are prompt-derived
    captions. Exposed so the CLI can refuse BEFORE building any repo/client.
    """
    if getattr(settings, "history_prompts", None) == "redacted":
        msg = (
            "history_prompts is 'redacted' — sync stores remote display names, "
            "which are prompt-derived captions."
        )
        raise ConfigurationError(
            msg,
            remediation_hint=(
                "Set GFLOW_CLI_HISTORY_PROMPTS=store to allow storing prompt-derived display names."
            ),
        )


@dataclass(frozen=True)
class _ProjectCounts:
    names: int
    ghosts: int
    cleared: int
    nameless: int
    absent_unproven: bool


def _apply_project(
    repo: Any, profile_name: str, project_id: str, row: Any, parsed: ListingParse, *, dry_run: bool
) -> _ProjectCounts:
    """Write one project's names, ghost marks and cleared ghosts from its parsed listing."""
    # Mass-tombstone guard (shape-drift defense): ghost-marking requires a
    # complete listing AND at least one present UUID. A Flow shape drift
    # that hides media[] must not tombstone entire projects; a genuinely
    # emptied project's rows stay nameless and retry harmlessly.
    may_ghost = parsed.complete and bool(parsed.present)

    # Un-ghost on reappearance: presence is definitive evidence of
    # existence (complete or not), so any ghost-marked row of this project
    # whose UUID is back in media[] gets its tombstone cleared. Cleared
    # rows that are still nameless re-enter the work list next run — they
    # are no longer excluded; this pass never tries to name them.
    project_cleared = 0
    for ghost_id in repo.list_missing_remote_media(profile_name, project_id):
        if ghost_id in parsed.present and (
            True if dry_run else repo.clear_missing_remote(profile_name, ghost_id)
        ):
            project_cleared += 1

    project_names = 0
    project_ghosts = 0
    project_nameless = 0
    absent_unproven = False
    for media_id in row.media_ids:
        named = media_id in parsed.names
        if named and (
            True
            if dry_run
            else repo.set_asset_display_name(
                profile_name, media_id, parsed.names[media_id], source="sync"
            )
        ):
            project_names += 1
        # Absence proves nothing on a partial listing — ghost-mark ONLY
        # when the listing is complete and yielded present UUIDs.
        ghost = may_ghost and media_id not in parsed.present
        if ghost and (True if dry_run else repo.mark_asset_missing_remote(profile_name, media_id)):
            project_ghosts += 1
        if not named and not ghost:
            project_nameless += 1
        if not parsed.complete and media_id not in parsed.present:
            absent_unproven = True
    log.info(
        "sync.project_done",
        project_id=project_id,
        names=project_names,
        ghosts=project_ghosts,
        ghosts_cleared=project_cleared,
        still_nameless=project_nameless,
        dropped=parsed.dropped,
        complete=parsed.complete,
    )
    return _ProjectCounts(
        project_names, project_ghosts, project_cleared, project_nameless, absent_unproven
    )


def _downloaded_work(
    repo: Any,
    profile_name: str,
    since: Any,
    work: Sequence[ProjectWork],
    project_ids: Sequence[str] | None,
    limit: int | None,
    on_progress: Callable[[Any], None] | None,
) -> tuple[list[ProjectWork], int]:
    """Projects with downloaded files, read to notice deletions made in the browser (#2332)."""
    downloaded = getattr(repo, "downloaded_projects", None)
    if downloaded is None or since is not None:  # ``since`` scopes nameless rows only
        return [], 0
    listed = {str(row.flow_project_id) for row in work}
    extra = [
        ProjectWork(flow_project_id=pid, media_ids=())
        for pid in downloaded(profile_name)
        if pid not in listed and (project_ids is None or pid in project_ids)
    ]
    room = len(extra) if limit is None else max(limit - len(work), 0)
    if len(extra) > room and on_progress is not None:
        on_progress(
            f"{len(extra) - room} project(s) with downloaded files not checked for "
            "deletions; raise --max-projects to include them"
        )
    return extra[:room], max(len(extra) - room, 0)


def run_sync(
    client: Any,
    repo: Any,
    settings: Any,
    *,
    profile_name: str,
    dry_run: bool = False,
    max_projects: int | None = None,
    limit: int | None = None,
    since: datetime | None = None,
    project_ids: Sequence[str] | None = None,
    on_progress: Callable[[Any], None] | None = None,
    parse_listing: Callable[[Any], ListingParse] = parse_project_listing,
) -> SyncSummary:
    """Sweep nameless catalog rows' projects and write names / ghost marks.

    Seams: ``client.fetch_project_listing(project_id)``;
    ``repo.list_nameless_asset_projects`` / ``set_asset_display_name`` /
    ``mark_asset_missing_remote`` / ``list_missing_remote_media`` /
    ``clear_missing_remote``. Contract: tests/services/test_catalog_sync.py.

    ``limit`` / ``since`` / ``project_ids`` pass straight through to the repo
    query; ``max_projects`` is the hard visit cap and is folded into the repo
    ``limit`` (``min`` of the two when both are set). ``parse_listing`` turns
    what the client returns into a :class:`ListingParse`: the labs envelope by
    default, :func:`parse_project_contents` on flow.google.com (#1815).

    Raises:
        ConfigurationError: ``history_prompts == "redacted"`` — refused before
            any repo/client call (sync stores remote display names).
        WafRejectionError: re-raised RAW mid-sweep; the whole run aborts
            (continuing escalates the WAF score), earlier writes stay committed.
        AuthExpiredError: re-raised RAW mid-sweep; systemic — every later
            project would 401 too. The standard handler renders the
            "gflow auth login" remediation; earlier writes stay committed.
        SyncPartialError: some projects failed, at least one succeeded —
            ``.summary`` carries the SyncSummary including failure records.
        Exception: all visited projects failed — the FIRST failure re-raised.
            Repo write errors also propagate raw: local failures are systemic,
            earlier writes stay committed, and an idempotent re-run resumes.
    """
    ensure_prompts_stored(settings)

    # Scoping is pushed down to the repo (SQL-side): ``max_projects`` folds
    # into the ``limit`` passed through, so the DB caps the project count
    # instead of Python slicing an over-fetched list.
    effective_limit = (
        limit
        if max_projects is None
        else max_projects
        if limit is None
        else min(limit, max_projects)
    )
    work = list(
        repo.list_nameless_asset_projects(
            profile_name, limit=effective_limit, since=since, project_ids=project_ids
        )
    )
    mirrors = hasattr(repo, "downloaded_projects")
    extra, unchecked = _downloaded_work(
        repo, profile_name, since, work, project_ids, effective_limit, on_progress
    )
    work += extra
    if max_projects is not None:
        # ponytail: safety-net slice for repo implementations that ignore
        # ``limit`` — the SQL cap above is the real mechanism.
        work = work[:max_projects]
    jitter_spec: Any = getattr(settings, "jitter_range", None)
    jitter_low, jitter_high = (
        parse_jitter_range(jitter_spec)
        if isinstance(jitter_spec, str) and jitter_spec.strip()
        else _DEFAULT_JITTER_RANGE
    )

    names_written = 0
    ghosts_marked = 0
    ghosts_cleared = 0
    projects_gone = 0
    incomplete_projects = 0
    rows_still_nameless = 0
    failures: list[tuple[str, Exception]] = []

    for index, row in enumerate(work):
        project_id = str(row.flow_project_id)
        if index > 0 and jitter_high > 0:
            _sleep(random.uniform(jitter_low, jitter_high))  # noqa: S311  # cadence, not crypto
        if on_progress is not None:
            on_progress(f"[{index + 1}/{len(work)}] project {project_id}")
        log.info("sync.project_started", project_id=project_id, index=index, total=len(work))
        try:
            parsed = _read_listing(client, project_id, parse_listing)
        except ProjectGone:
            # Deleted in Flow: nothing to name, and its rows are left as they are (#1815).
            projects_gone += 1
            if not dry_run and mirrors:
                collection_mirror.mark_project_gone(repo, profile_name, project_id)
            log.info("sync.project_gone", project_id=project_id)
            continue
        except (WafRejectionError, AuthExpiredError):
            # Systemic failures abort the whole run, propagated raw. WAF 403:
            # continuing escalates the WAF score. Auth expiry: every later
            # project would 401 too (the standard handler renders the
            # "gflow auth login" remediation). Earlier writes stay committed.
            raise
        except Exception as exc:  # noqa: BLE001 — per-project isolation is the contract
            failures.append((project_id, exc))
            log.info("sync.project_failed", project_id=project_id, error=type(exc).__name__)
            continue

        counts = _apply_project(repo, profile_name, project_id, row, parsed, dry_run=dry_run)
        if not dry_run and mirrors:
            collection_mirror.apply_listing_to(
                repo,
                profile_name,
                project_id,
                present=parsed.present,
                archived=parsed.archived,
                complete=parsed.complete,
            )
        names_written += counts.names
        ghosts_marked += counts.ghosts
        ghosts_cleared += counts.cleared
        rows_still_nameless += counts.nameless
        incomplete_projects += counts.absent_unproven

    summary = SyncSummary(
        downloaded_unchecked=unchecked,
        projects_visited=len(work),
        names_written=names_written,
        ghosts_marked=ghosts_marked,
        rows_still_nameless=rows_still_nameless,
        failures=tuple(failures),
        ghosts_cleared=ghosts_cleared,
        projects_gone=projects_gone,
        incomplete_projects=incomplete_projects,
    )
    log.info(
        "sync.summary",
        projects_visited=summary.projects_visited,
        names_written=summary.names_written,
        ghosts_marked=summary.ghosts_marked,
        ghosts_cleared=summary.ghosts_cleared,
        rows_still_nameless=summary.rows_still_nameless,
        failures=len(summary.failures),
        dry_run=dry_run,
    )
    if failures:
        if len(failures) == len(work):
            raise failures[0][1]  # every project failed — surface the first typed error raw
        msg = (
            f"{len(failures)} of {len(work)} projects failed; "
            f"{names_written} names written, {ghosts_marked} ghosts marked"
        )
        raise SyncPartialError(msg, summary=summary)
    return summary
