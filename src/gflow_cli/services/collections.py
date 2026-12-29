"""Domain service for Google Flow project collections (folders).

Coordinates direct wire RPCs (``Zzl0ze``, ``Uxbujd``, ``O2COMe``, ``cz8Z4b``, ``pGCYOe``)
with automatic headless browser page-evaluation fallback when direct HTTP is unavailable
(e.g. when a system proxy is configured). Credit-free (0 credits).

Idempotent reads/mutations (``Zzl0ze``, ``O2COMe``, ``cz8Z4b``, ``pGCYOe``) follow
``settings.wire_reads`` (matching ``media_trash.py``); non-idempotent collection creation
(``Uxbujd``) follows ``settings.wire_writes`` (matching ``jHPbke`` project creation) and
never retries through the browser after a lost reply.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any, TypeVar

import structlog

from gflow_cli import profile_store
from gflow_cli.api import flow_wire
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.flow_wire import WireReadUnavailable
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports._collections_wire import (
    CollectionItem,
    CollectionRecord,
    parse_collections_from_zzl0ze,
    resolve_collection_target,
    validate_collection_title,
)
from gflow_cli.api.video import is_media_uuid
from gflow_cli.config import get_settings
from gflow_cli.data.models import AssetKind
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.errors import ConfigurationError, TransportTimeoutError, free_read
from gflow_cli.services import collection_mirror
from gflow_cli.services.catalog_sync import parse_project_contents

log = structlog.get_logger(__name__)
_T = TypeVar("_T")

# Flow's project listing shows a write late: 3 to 12 s, measured 2026-12-28. Every write here
# waits for it, because the next command reads that listing to decide what already exists.
_SETTLE_SECONDS = 45.0
_SETTLE_POLL_SECONDS = 2.0
_Listing = tuple[list[CollectionRecord], list[CollectionItem]]


def _resolve_profile(profile: str | None) -> tuple[str, Path]:
    settings = get_settings()
    name = profile_store.resolve_profile(profile)
    return name, settings.profile_subdir(name)


def _require_project_uuid(project_id: str, *, route: str) -> str:
    clean = project_id.strip()
    if not is_media_uuid(clean):
        raise ConfigurationError(
            detail=f"Invalid Flow project UUID: {project_id!r}",
            route=route,
            charged="no",
        )
    return clean


def _split_segments(raw: str, *, route: str) -> list[str]:
    segments = [seg.strip() for seg in raw.split("/") if seg.strip()]
    if not segments:
        raise ConfigurationError(
            detail="Collection name or path must contain at least one non-empty segment.",
            route=route,
            charged="no",
        )
    try:
        return [validate_collection_title(seg, field="collection segment") for seg in segments]
    except ValueError as exc:
        raise ConfigurationError(detail=str(exc), route=route, charged="no") from None


def _resolve_collection(cols: list[CollectionRecord], ref: str, *, route: str) -> CollectionRecord:
    try:
        return resolve_collection_target(cols, ref)
    except (KeyError, ValueError) as exc:
        raise ConfigurationError(detail=str(exc), route=route, charged="no") from None


async def _run_write_with_fallback(
    profile_dir: Path,
    *,
    wire_enabled: bool,
    action: str,
    wire_fn: Callable[[], Awaitable[_T]],
    ui_fn: Callable[[FlowApiClient], Awaitable[_T]],
    client: FlowApiClient | None = None,
    visibility: BrowserVisibility = BrowserVisibility.HEADLESS,
) -> tuple[_T, str, str | None]:
    """Try a direct wire write when enabled; fall back to page evaluation (``visibility``).

    ``client`` is one the caller already holds open on this profile: it is used as it is,
    because ``ProfileLease`` refuses a second holder in the same process.
    """
    if client is not None:
        return await ui_fn(client), "ui", client.visibility.value
    if wire_enabled:
        try:
            return await wire_fn(), "direct", None
        except WireReadUnavailable as exc:
            log.info(f"collections.{action}_wire_fallback", reason=exc.reason.value)
    async with FlowApiClient(profile_dir=profile_dir, visibility=visibility) as client:
        res = await ui_fn(client)
    return res, "ui", visibility.value


async def _unused_wire() -> None:
    """The ``wire_fn`` of a write that has already given up on the wire."""


def _reconcile(
    db_path: Path,
    profile_name: str,
    project_id: str,
    frame: object,
    items: list[CollectionItem],
) -> None:
    """Note deletions made in the browser; an unreadable listing changes nothing."""
    try:
        listing = parse_project_contents(frame)
    except ValueError:
        return
    collection_mirror.apply_listing(
        db_path,
        profile_name,
        project_id,
        present=listing.present,
        archived=[i for it in items if it.archived for i in _ids(it)],
        complete=listing.complete,
    )


async def _fetch_collections_and_items(
    profile_dir: Path,
    project_id: str,
    *,
    wire_reads: bool,
    client: FlowApiClient | None = None,
    frames: list[object] | None = None,
) -> tuple[list[CollectionRecord], list[CollectionItem], str, str | None]:
    """Return ``(collections, items, route, visibility)`` via direct wire or headless fallback."""

    async def _wire() -> tuple[list[CollectionRecord], list[CollectionItem]]:
        frame = await flow_wire.read_project_contents(profile_dir, project_id)
        if frames is not None:
            frames.append(frame)
        return parse_collections_from_zzl0ze(frame, project_id)

    (cols, items), route, visibility = await _run_write_with_fallback(
        profile_dir,
        wire_enabled=wire_reads,
        action="list",
        wire_fn=_wire,
        ui_fn=lambda ui: ui.list_collections(project_id, frames=frames),
        client=client,
    )
    return cols, items, route, visibility


@dataclasses.dataclass
class _Budget:
    """The listing wait one command has left, shared by all its confirmations."""

    left: float = dataclasses.field(default_factory=lambda: _SETTLE_SECONDS)


async def _settled(
    profile_dir: Path,
    project_id: str,
    done: Callable[[list[CollectionRecord], list[CollectionItem]], bool],
    *,
    wire_reads: bool,
    client: FlowApiClient | None = None,
    budget: _Budget | None = None,
    visibility: BrowserVisibility = BrowserVisibility.HEADLESS,
    must_read: bool = False,
) -> bool:
    """Wait until Flow's listing shows a write; ``False`` when it did not in time.

    One deadline covers the direct reads and the browser, stalled replies included.

    A failed read is logged, not raised, because the write already succeeded; ``must_read``
    raises it, for a read before the write.
    """

    async def _poll(read: Callable[[], Awaitable[_Listing]]) -> bool:
        while not done(*await read()):
            await asyncio.sleep(_SETTLE_POLL_SECONDS)
        return True

    async def _wire() -> _Listing:
        frame = await flow_wire.read_project_contents(profile_dir, project_id)
        return parse_collections_from_zzl0ze(frame, project_id)

    budget = budget or _Budget()
    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        # A spent budget still gets one poll interval, to read what is already there.
        async with asyncio.timeout(max(budget.left, _SETTLE_POLL_SECONDS)):
            shown, _, _ = await _run_write_with_fallback(
                profile_dir,
                wire_enabled=wire_reads,
                action="settle",
                wire_fn=lambda: _poll(_wire),
                ui_fn=lambda ui: _poll(lambda: ui.list_collections(project_id)),
                client=client,
                visibility=visibility,
            )
        return shown
    except TimeoutError:
        log.info("collections.listing_pending", project_id=project_id)
    except Exception as exc:
        if must_read:
            raise
        log.warning("collections.settle_read_failed", error=str(exc))
    finally:
        budget.left = max(budget.left - (loop.time() - started), 0.0)
    return False


def _resolve_local_wire_ids(
    media_ids: list[str], profile_name: str, project_id: str, items: list[CollectionItem]
) -> tuple[list[str], set[str]]:
    """Map user-supplied IDs (catalog id, flow_media_id, or flow_workflow_id) to Flow item_ids.

    The second value holds catalogued media ids whose item id only Flow's listing can tell.
    """
    unlisted: dict[str, str | None] = {}
    item_id_set = {it.item_id.lower(): it.item_id for it in items}
    primary_to_item = {
        it.primary_media_id.lower(): it.item_id for it in items if it.primary_media_id
    }

    resolved: list[str] = []
    unresolved_indices: list[tuple[int, str]] = []
    for raw_id in media_ids:
        clean = raw_id.strip()
        if not clean:
            continue
        low = clean.lower()
        if low in item_id_set:
            resolved.append(item_id_set[low])
        elif low in primary_to_item:
            resolved.append(primary_to_item[low])
        else:
            unresolved_indices.append((len(resolved), clean))
            resolved.append(clean)

    if unresolved_indices:
        settings = get_settings()
        with DataStore.open(settings.resolved_db_path()) as store:
            repo = DataRepository(store)
            for idx, clean in unresolved_indices:
                matches = repo.find_assets_by_any_id(clean, profile_name=profile_name)
                if len(matches) > 1:
                    matches = [m for m in matches if m.flow_project_id == project_id] or matches
                if matches:
                    asset = matches[0]
                    if asset.kind is AssetKind.IMAGE and asset.flow_workflow_id:
                        resolved[idx] = asset.flow_workflow_id
                    else:
                        resolved[idx] = asset.flow_media_id
                        unlisted[asset.flow_media_id.lower()] = asset.flow_project_id

    here = {media_id for media_id, owner in unlisted.items() if owner == project_id}
    return list(dict.fromkeys(resolved)), here


def _with_full_path(
    rec: CollectionRecord,
    cols: list[CollectionRecord],
    parent_id: str | None,
    project_id: str,
) -> CollectionRecord:
    parent_path = (
        next((c.path for c in cols if c.collection_id == parent_id), "") if parent_id else ""
    )
    full_path = f"{parent_path}/{rec.title}" if parent_path else rec.title
    return CollectionRecord(
        collection_id=rec.collection_id,
        title=rec.title,
        parent_collection_id=parent_id,
        project_id=project_id,
        path=full_path,
    )


def _walk_existing_segments(
    cols: list[CollectionRecord],
    segments: list[str],
    parent_id: str | None,
    *,
    route_label: str,
) -> tuple[str | None, CollectionRecord | None, list[str]]:
    """Match leading existing path segments; return ``(cur_parent, last_match, remaining)``."""
    cur_parent = parent_id
    last_record: CollectionRecord | None = None
    for idx, seg in enumerate(segments):
        matches = [
            c
            for c in cols
            if c.parent_collection_id == cur_parent and c.title.lower() == seg.lower()
        ]
        if len(matches) > 1:
            ids = ", ".join(f"{c.path} ({c.collection_id})" for c in matches)
            raise ConfigurationError(
                detail=(
                    f"Multiple sibling collections named {seg!r} exist under parent "
                    f"{cur_parent or '(root)'}: {ids}. Pass collection_id to disambiguate."
                ),
                route=route_label,
                charged="no",
            )
        if not matches:
            return cur_parent, last_record, list(segments[idx:])
        cur_parent = matches[0].collection_id
        last_record = matches[0]
    return cur_parent, last_record, []


async def _ensure_collection_path(
    profile_dir: Path,
    project_id: str,
    segments: list[str],
    *,
    parent_id: str | None,
    existing: list[CollectionRecord],
    wire_writes: bool,
    route_label: str,
    client: FlowApiClient | None = None,
    budget: _Budget | None = None,
) -> tuple[CollectionRecord, bool, str, str | None, bool]:
    """Find or create ``segments``; the last value is whether Flow's listing shows the result.

    A path created in part is waited for too, or a retry would create that part again.
    """
    known = len(existing)

    async def _shown() -> bool:
        if len(existing) == known:
            return True
        newest = existing[-1].collection_id
        return await _settled(
            profile_dir,
            project_id,
            lambda now, _items: any(c.collection_id == newest for c in now),
            wire_reads=get_settings().wire_reads,
            client=client,
            budget=budget,
        )

    try:
        found = await _create_missing_segments(
            profile_dir,
            project_id,
            segments,
            parent_id=parent_id,
            existing=existing,
            wire_writes=wire_writes,
            route_label=route_label,
            client=client,
        )
    except Exception:
        await _shown()
        raise
    return *found, await _shown()


async def _create_missing_segments(
    profile_dir: Path,
    project_id: str,
    segments: list[str],
    *,
    parent_id: str | None,
    existing: list[CollectionRecord],
    wire_writes: bool,
    route_label: str,
    client: FlowApiClient | None = None,
) -> tuple[CollectionRecord, bool, str, str | None]:
    """Walk ``segments`` under ``parent_id``, creating any missing collections idempotently."""
    if not segments:
        raise ConfigurationError(
            detail="Collection path must contain at least one segment.",
            route=route_label,
            charged="no",
        )

    cols = existing  # appended to, so callers see what was created
    cur_parent, last_record, remaining = _walk_existing_segments(
        cols, segments, parent_id, route_label=route_label
    )
    if not remaining and last_record is not None:
        return last_record, False, "direct", None

    if wire_writes and client is None:
        try:
            while remaining:
                rec = await flow_wire.direct_create_collection(
                    profile_dir, project_id, remaining[0], parent_collection_id=cur_parent
                )
                rec = _with_full_path(rec, cols, cur_parent, project_id)
                cols.append(rec)
                cur_parent = rec.collection_id
                last_record = rec
                remaining.pop(0)
            if last_record is not None:
                return last_record, True, "direct", None
        except WireReadUnavailable as exc:
            log.info("collections.create_wire_fallback", reason=exc.reason.value)

    async def _create(ui: FlowApiClient) -> None:
        nonlocal cur_parent, last_record
        for title in remaining:
            rec = await ui.create_collection(project_id, title, parent_collection_id=cur_parent)
            rec = _with_full_path(rec, cols, cur_parent, project_id)
            cols.append(rec)
            cur_parent = rec.collection_id
            last_record = rec

    _, route, visibility = await _run_write_with_fallback(
        profile_dir,
        wire_enabled=False,
        action="create",
        wire_fn=_unused_wire,
        ui_fn=_create,
        client=client,
    )

    if last_record is None:
        raise ConfigurationError(
            detail="Failed to create collection path.", route=route_label, charged="no"
        )
    return last_record, True, route, visibility


def _sibling_folders(siblings: list[CollectionRecord]) -> dict[str, str]:
    """A distinct folder name for each of these siblings, by collection id.

    Names collide also by case only, as macOS and Windows see it. Of a colliding group, the
    collection whose title is already the folder name keeps it (identical titles go by id);
    the others, in id order, take the first id suffix nothing else holds.
    """
    plain = {c.collection_id: collection_mirror.safe_folder_name(c.title) for c in siblings}
    taken = {name.casefold() for name in plain.values()}
    groups: dict[str, list[CollectionRecord]] = {}
    for c in sorted(siblings, key=lambda c: (c.title, c.collection_id)):
        groups.setdefault(plain[c.collection_id].casefold(), []).append(c)
    folders: dict[str, str] = {}
    others: list[CollectionRecord] = []
    for group in groups.values():
        exact = [c for c in group if plain[c.collection_id] == c.title]
        keeper = group[0] if len(group) == 1 else exact[0] if exact else None
        if keeper:
            folders[keeper.collection_id] = plain[keeper.collection_id]
        others += [c for c in group if c is not keeper]
    for c in sorted(others, key=lambda c: c.collection_id):
        cid = c.collection_id
        tags = itertools.chain((cid[:4], cid[:8], cid), (f"{cid}-{n}" for n in itertools.count(2)))
        names = (collection_mirror.clash_folder_name(c.title, tag) for tag in tags)
        folders[cid] = next(name for name in names if name.casefold() not in taken)
        taken.add(folders[cid].casefold())
    return folders


def _folders(
    cols: list[CollectionRecord], collection_id: str, path: str
) -> tuple[list[str], list[str]]:
    """``(folder names from the root, notes where a folder differs from its title)``.

    Followed by parent id, since a title may itself hold ``/``.
    """
    by_id = {c.collection_id: c for c in cols}
    chain: list[CollectionRecord] = []
    current = by_id.get(collection_id)
    seen: set[str] = set()
    while current and current.collection_id not in seen:
        seen.add(current.collection_id)
        chain.append(current)
        current = by_id.get(current.parent_collection_id or "")
    if not chain:
        return [s for s in path.split("/") if s], []
    folders: list[str] = []
    notes: list[str] = []
    for record in reversed(chain):
        siblings = [c for c in cols if c.parent_collection_id == record.parent_collection_id]
        folder = _sibling_folders(siblings)[record.collection_id]
        folders.append(folder)
        if folder != record.title:
            notes.append(f"Collection {record.title!r} is saved in folder {folder!r}.")
    return folders, notes


def _ids(item: CollectionItem) -> tuple[str, str]:
    """The ids the catalog may know a Flow item by (empty strings are ignored downstream)."""
    return item.item_id, item.primary_media_id or item.item_id


def _subtree(cols: list[CollectionRecord], root_id: str) -> list[CollectionRecord]:
    """``root_id`` and its descendants, by parent id: two folders may share a display path."""
    ids = {root_id}
    while children := {c.collection_id for c in cols if c.parent_collection_id in ids} - ids:
        ids |= children
    return [c for c in cols if c.collection_id in ids]


async def list_collections_service(
    project_id: str,
    *,
    profile: str | None = None,
    include_items: bool = False,
    collection: str | None = None,
) -> dict[str, Any]:
    """List Flow collections (and optionally items) in ``project_id``."""
    clean_proj = _require_project_uuid(project_id, route="collections.list")
    settings = get_settings()
    profile_name, profile_dir = _resolve_profile(profile)
    frames: list[object] = []
    cols, items, route, visibility = await _fetch_collections_and_items(
        profile_dir, clean_proj, wire_reads=settings.wire_reads, frames=frames
    )
    if frames:
        _reconcile(settings.resolved_db_path(), profile_name, clean_proj, frames[-1], items)
    path_by_id = {c.collection_id: c.path for c in cols}

    target_col: CollectionRecord | None = None
    if collection is not None and collection.strip():
        target_col = _resolve_collection(cols, collection, route="collections.list")

    filtered_cols = _subtree(cols, target_col.collection_id) if target_col is not None else cols
    result: dict[str, Any] = {
        "status": "ok",
        "project_id": clean_proj,
        "profile": profile_name,
        "collections": [c.as_dict() for c in filtered_cols],
        "count": len(filtered_cols),
        "charged": "no",
        "route": route,
        "visibility": visibility,
    }
    if gone := collection_mirror.list_out_of_sync(
        settings.resolved_db_path(), profile_name, clean_proj
    ):
        result["out_of_sync"] = gone
    if include_items:
        target_ids = {c.collection_id for c in filtered_cols} if target_col is not None else None
        filtered_items = [
            it
            for it in items
            if not it.archived and (target_ids is None or (it.collection_id in target_ids))
        ]
        result["items"] = [
            it.as_dict(collection_path=path_by_id.get(it.collection_id or ""))
            for it in filtered_items
        ]
        result["item_count"] = len(filtered_items)
    return result


async def create_collection_service(
    project_id: str,
    name: str,
    *,
    parent: str | None = None,
    profile: str | None = None,
) -> dict[str, Any]:
    """Create a collection (or nested slash path) in ``project_id`` idempotently."""
    clean_proj = _require_project_uuid(project_id, route="collections.create")
    segments = _split_segments(name, route="collections.create")
    settings = get_settings()
    profile_name, profile_dir = _resolve_profile(profile)
    cols, _, list_route, list_vis = await _fetch_collections_and_items(
        profile_dir, clean_proj, wire_reads=settings.wire_reads
    )

    parent_id: str | None = None
    if parent is not None and parent.strip():
        parent_id = _resolve_collection(cols, parent, route="collections.create").collection_id

    rec, created, route, visibility, shown = await _ensure_collection_path(
        profile_dir,
        clean_proj,
        segments,
        parent_id=parent_id,
        existing=cols,
        wire_writes=settings.wire_writes,
        route_label="collections.create",
    )
    if not created:
        route, visibility = list_route, list_vis
    return {
        **({} if shown else {"listing_pending": True}),
        "status": "ok",
        "created": created,
        "collection": rec.as_dict(),
        "project_id": clean_proj,
        "profile": profile_name,
        "charged": "no",
        "route": route,
        "visibility": visibility,
    }


async def rename_collection_service(
    project_id: str,
    collection: str,
    new_name: str,
    *,
    profile: str | None = None,
) -> dict[str, Any]:
    """Rename an existing Flow collection."""
    clean_proj = _require_project_uuid(project_id, route="collections.rename")
    try:
        clean_title = validate_collection_title(new_name, field="new_name")
    except ValueError as exc:
        raise ConfigurationError(
            detail=str(exc), route="collections.rename", charged="no"
        ) from None
    settings = get_settings()
    profile_name, profile_dir = _resolve_profile(profile)
    cols, items, _, _ = await _fetch_collections_and_items(
        profile_dir, clean_proj, wire_reads=settings.wire_reads
    )
    target = _resolve_collection(cols, collection, route="collections.rename")

    rec, route, visibility = await _run_write_with_fallback(
        profile_dir,
        wire_enabled=settings.wire_reads,
        action="rename",
        wire_fn=lambda: flow_wire.direct_rename_collection(
            profile_dir, target.collection_id, clean_proj, clean_title
        ),
        ui_fn=lambda client: client.rename_collection(
            target.collection_id, clean_proj, clean_title
        ),
    )

    updated = dataclasses.replace(
        _with_full_path(rec, cols, target.parent_collection_id, clean_proj),
        item_count=target.item_count,
    )
    renamed = [
        dataclasses.replace(c, title=rec.title) if c.collection_id == target.collection_id else c
        for c in cols
    ]
    local: dict[str, Any] = {"moved": [], "errors": []}
    notes: list[str] = []
    for folder in _subtree(cols, target.collection_id):
        segments, differs = _folders(renamed, folder.collection_id, folder.path)
        report = collection_mirror.move_local_files(
            settings.resolved_db_path(),
            settings.output_dir,
            profile_name,
            clean_proj,
            [i for it in items if it.collection_id == folder.collection_id for i in _ids(it)],
            segments,
        )
        local["moved"] += report["moved"]
        if report["moved"]:
            notes += [n for n in differs if n not in notes]
        local["errors"] += report["errors"]
    if notes:
        local["notes"] = notes
    shown = await _settled(
        profile_dir,
        clean_proj,
        lambda now, _items: any(
            c.collection_id == target.collection_id and c.title == rec.title for c in now
        ),
        wire_reads=settings.wire_reads,
    )

    return {
        **({} if shown else {"listing_pending": True}),
        **({"local_files": local} if local["moved"] or local["errors"] else {}),
        "status": "ok",
        "collection": updated.as_dict(),
        "previous_path": target.path,
        "project_id": clean_proj,
        "profile": profile_name,
        "charged": "no",
        "route": route,
        "visibility": visibility,
    }


async def delete_collection_service(
    project_id: str,
    collection: str,
    *,
    profile: str | None = None,
) -> dict[str, Any]:
    """Delete a Flow collection (moves the collection and its items to Trash)."""
    clean_proj = _require_project_uuid(project_id, route="collections.delete")
    settings = get_settings()
    profile_name, profile_dir = _resolve_profile(profile)
    cols, items, _, _ = await _fetch_collections_and_items(
        profile_dir, clean_proj, wire_reads=settings.wire_reads
    )
    target = _resolve_collection(cols, collection, route="collections.delete")
    doomed = {c.collection_id for c in _subtree(cols, target.collection_id)}

    _, route, visibility = await _run_write_with_fallback(
        profile_dir,
        wire_enabled=settings.wire_reads,
        action="delete",
        wire_fn=lambda: flow_wire.direct_delete_collection(
            profile_dir, target.collection_id, clean_proj
        ),
        ui_fn=lambda client: client.delete_collection(target.collection_id, clean_proj),
    )
    collection_mirror.mark_out_of_sync(
        settings.resolved_db_path(),
        profile_name,
        [i for it in items if it.collection_id in doomed for i in _ids(it)],
    )
    shown = await _settled(
        profile_dir,
        clean_proj,
        lambda now, _items: all(c.collection_id != target.collection_id for c in now),
        wire_reads=settings.wire_reads,
    )

    return {
        **({} if shown else {"listing_pending": True}),
        "status": "ok",
        "deleted": target.as_dict(),
        "project_id": clean_proj,
        "profile": profile_name,
        "charged": "no",
        "route": route,
        "visibility": visibility,
    }


async def listed_item_id(
    profile_dir: Path, project_id: str, media_id: str, *, wait: bool, visibility: BrowserVisibility
) -> str | None:
    """The item id Flow lists ``media_id`` under; ``None`` when unlisted.

    ``wait`` is for an item that must be listed: it gives a new one the time Flow takes, and
    a listing that cannot be read raises. Without it, such a listing is ``None``.
    """
    wanted = media_id.lower()
    found: list[str] = []
    was_read = False

    def _listed(_cols: list[CollectionRecord], items: list[CollectionItem]) -> bool:
        nonlocal was_read
        was_read = True
        # An item id wins: the same id can also be another item's media id.
        found.extend(it.item_id for it in items if it.item_id.lower() == wanted)
        found.extend(it.item_id for it in items if (it.primary_media_id or "").lower() == wanted)
        return bool(found) or not wait

    reads = get_settings().wire_reads
    with free_read():
        try:
            await _settled(
                profile_dir,
                project_id,
                _listed,
                wire_reads=reads,
                visibility=visibility,
                must_read=wait,
            )
        except ValueError:
            _require_project_uuid(project_id, route="media")  # the wire's refusal is untyped
            raise
        if wait and not was_read:
            raise TransportTimeoutError(
                detail="Flow did not answer the project listing in time, so nothing was sent."
            )
    return found[0] if found else None


async def _listed_wire_ids(
    profile_dir: Path,
    project_id: str,
    media_ids: list[str],
    profile_name: str,
    items: list[CollectionItem],
    *,
    client: FlowApiClient | None,
    budget: _Budget,
) -> tuple[list[str], list[CollectionItem]]:
    """The item ids to move and the listing they came from.

    Flow moves by item id, and only its listing tells the one of a new upload: wait for it.
    """
    wire_ids, unlisted = _resolve_local_wire_ids(media_ids, profile_name, project_id, items)
    if not unlisted:
        return wire_ids, items
    latest = [items]

    def _listed(_cols: list[CollectionRecord], now: list[CollectionItem]) -> bool:
        latest[0] = now
        return unlisted <= {i.lower() for it in now for i in (it.item_id, it.primary_media_id) if i}

    reads = get_settings().wire_reads
    if not await _settled(
        profile_dir, project_id, _listed, wire_reads=reads, client=client, budget=budget
    ):
        raise ConfigurationError(  # Flow refuses a media id as not found
            detail="Flow's listing does not show the new item yet, so it was not moved.",
            route="collections.move",
            charged="no",
            remediation_hint="Run the move again in a minute.",
        )
    wire_ids, _ = _resolve_local_wire_ids(media_ids, profile_name, project_id, latest[0])
    return wire_ids, latest[0]


async def move_to_collection_service(
    project_id: str,
    media_ids: list[str],
    collection: str | None = "",
    *,
    profile: str | None = None,
    create_if_missing: bool = False,
    client: FlowApiClient | None = None,
    adopt: Sequence[Path] = (),
) -> dict[str, Any]:
    """Move one or more items into ``collection`` (UUID/path) or project root (``""``)."""
    clean_proj = _require_project_uuid(project_id, route="collections.move")
    clean_ids = [m.strip() for m in media_ids if m and m.strip()]
    if not clean_ids:
        raise ConfigurationError(
            detail="media_ids must contain at least one identifier.",
            route="collections.move",
            charged="no",
        )
    settings = get_settings()
    profile_name, profile_dir = _resolve_profile(profile)
    cols, items, _, _ = await _fetch_collections_and_items(
        profile_dir, clean_proj, wire_reads=settings.wire_reads, client=client
    )

    budget = _Budget()
    target_id: str | None = None
    target_path = ""
    created_collection = False
    shown = True
    if collection is not None and collection.strip():
        clean_col = collection.strip()
        try:
            col_rec = resolve_collection_target(cols, clean_col)
            target_id = col_rec.collection_id
            target_path = col_rec.path
        except KeyError:
            if not create_if_missing or is_media_uuid(clean_col):
                raise ConfigurationError(
                    detail=f"Collection {collection!r} not found in project {clean_proj}.",
                    route="collections.move",
                    charged="no",
                    remediation_hint=(
                        "Call gflow_list_collections to inspect existing folders, or pass "
                        "create_if_missing=True with a slash path."
                    ),
                ) from None
            segments = _split_segments(clean_col, route="collections.move")
            col_rec, created_collection, _, _, shown = await _ensure_collection_path(
                profile_dir,
                clean_proj,
                segments,
                parent_id=None,
                existing=cols,
                wire_writes=settings.wire_writes,
                route_label="collections.move",
                client=client,
                budget=budget,
            )
            target_id = col_rec.collection_id
            target_path = col_rec.path
        except ValueError as exc:
            raise ConfigurationError(
                detail=str(exc), route="collections.move", charged="no"
            ) from None

    wire_ids, items = await _listed_wire_ids(
        profile_dir, clean_proj, clean_ids, profile_name, items, client=client, budget=budget
    )

    moved, route, visibility = await _run_write_with_fallback(
        profile_dir,
        wire_enabled=settings.wire_reads,
        action="move",
        wire_fn=lambda: flow_wire.direct_move_to_collection(
            profile_dir, wire_ids, clean_proj, target_id
        ),
        ui_fn=lambda ui: ui.move_media_to_collection(wire_ids, clean_proj, target_id),
        client=client,
    )

    moved_ids = {str(m.get("item_id", "")).lower() for m in moved}
    missing_ids = [wid for wid in wire_ids if wid.lower() not in moved_ids]
    segments, differs = _folders(cols, target_id or "", target_path)
    local = collection_mirror.move_local_files(
        settings.resolved_db_path(),
        settings.output_dir,
        profile_name,
        clean_proj,
        [*moved_ids, *(it.primary_media_id for it in items if it.item_id.lower() in moved_ids)],
        segments,
        adopt=adopt,
    )
    if local["moved"] and differs:
        local["notes"] = differs
    # Also after a generation: a rename or delete that read a stale listing would leave the
    # new local file behind.
    shown &= await _settled(
        profile_dir,
        clean_proj,
        lambda _cols, now: (
            moved_ids <= {i.item_id.lower() for i in now if i.collection_id == target_id}
        ),
        wire_reads=settings.wire_reads,
        client=client,
        budget=budget,
    )

    res: dict[str, Any] = {
        **({} if shown else {"listing_pending": True}),
        "status": "ok",
        "project_id": clean_proj,
        "profile": profile_name,
        "collection_id": target_id,
        "collection_path": target_path or "(root)",
        "created_collection": created_collection,
        "moved": moved,
        "moved_count": len(moved),
        "charged": "no",
        "route": route,
        "visibility": visibility,
    }
    if missing_ids:
        res["missing_ids"] = missing_ids
    if local["moved"] or local["errors"]:
        res["local_files"] = local
    return res
