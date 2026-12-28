"""Wire payload encoding, response parsing, and page evaluation for Flow collections.

Flow stores project collections (folders) and media item assignments over batchexecute:
- ``Zzl0ze``: reads project contents (slot 0 = collection records, slot 1 = item records
  with ``item[1]`` = ``collection_id``).
- ``Uxbujd``: creates a collection (top-level or nested via ``parent_collection_id``).
- ``O2COMe``: updates collection metadata (field mask ``metadata.display_name`` for rename).
- ``cz8Z4b``: deletes a collection (moves collection and its contents to Trash).
- ``pGCYOe``: updates media item fields (field mask ``collection_id`` moves items into a
  collection or back to root with ``""``).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from gflow_cli.api.transports._media_trash_wire import page_exec_batchexecute
from gflow_cli.errors import (
    AuthExpiredError,
    FlowApiError,
    RpcResponseUnavailableError,
    WireFormatError,
)

if TYPE_CHECKING:
    from playwright.async_api import Page

LIST_COLLECTIONS_RPC = "Zzl0ze"
CREATE_COLLECTION_RPC = "Uxbujd"
UPDATE_COLLECTION_RPC = "O2COMe"
DELETE_COLLECTION_RPC = "cz8Z4b"
MOVE_MEDIA_COLLECTION_RPC = "pGCYOe"


@dataclass(frozen=True)
class CollectionRecord:
    """A Flow collection (folder) inside a project."""

    collection_id: str
    title: str
    parent_collection_id: str | None
    project_id: str
    path: str = ""
    item_count: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "collection_id": self.collection_id,
            "title": self.title,
            "parent_collection_id": self.parent_collection_id,
            "project_id": self.project_id,
            "path": self.path or self.title,
            "item_count": self.item_count,
        }


@dataclass(frozen=True)
class CollectionItem:
    """A media/workflow item entry from ``Zzl0ze`` slot 1."""

    item_id: str
    primary_media_id: str
    collection_id: str | None
    caption: str
    archived: bool
    project_id: str

    def as_dict(self, collection_path: str | None = None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "item_id": self.item_id,
            "primary_media_id": self.primary_media_id,
            "collection_id": self.collection_id,
            "caption": self.caption,
            "archived": self.archived,
            "project_id": self.project_id,
        }
        if collection_path is not None:
            out["collection_path"] = collection_path
        return out


def _as_list(val: object) -> list[object] | None:
    return cast("list[object]", val) if isinstance(val, list) else None


def _normalize_path(raw: str) -> str:
    parts = [p.strip() for p in raw.split("/") if p.strip()]
    return "/".join(parts)


def create_outcome_unknown() -> RpcResponseUnavailableError:
    """``Uxbujd`` is not idempotent: a retry without looking can make a second folder."""
    return RpcResponseUnavailableError(
        "Uxbujd reply unavailable",
        route="collections.create_wire",
        remediation_hint=(
            "The collection create reached Flow but its reply was lost or unreadable, so the "
            "folder may already exist. List project collections before retrying."
        ),
        charged="no",
        next_action="reconcile",
    )


def delete_outcome_unknown() -> RpcResponseUnavailableError:
    """A second delete could report "not found" for one that worked, so it is never resent."""
    return RpcResponseUnavailableError(
        "cz8Z4b reply unavailable",
        route="collections.delete_wire",
        remediation_hint=(
            "The collection delete reached Flow but its reply was lost or unreadable, so the "
            "folder may already be gone. List project collections before retrying."
        ),
        charged="no",
        next_action="reconcile",
    )


def _may_have_run(exc: FlowApiError) -> bool:
    """An RPC code or a 4xx says Flow refused the write; anything else may have run."""
    return exc.code is None and not 400 <= (exc.status or 0) < 500


def require_delete_ack(frame: object) -> None:
    """``cz8Z4b`` acknowledges with ``[]``; anything else does not confirm the delete."""
    if frame != []:
        raise RpcResponseUnavailableError(
            "cz8Z4b acknowledgement unreadable",
            route="collections.delete",
            remediation_hint=(
                "Flow did not confirm the delete. List project collections before retrying."
            ),
            charged="no",
            next_action="reconcile",
        )


def validate_collection_title(title: str, *, field: str = "title") -> str:
    """Validate a single collection folder title (non-empty, no ``/`` or control chars)."""
    clean = title.strip()
    if not clean:
        msg = f"{field} must not be empty."
        raise ValueError(msg)
    if "/" in clean:
        msg = f"{field} must not contain '/': {title!r}"
        raise ValueError(msg)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in clean):
        msg = f"{field} must not contain control characters."
        raise ValueError(msg)
    return clean


def _compute_paths(
    raw_records: list[CollectionRecord],
    counts: dict[str, int],
) -> list[CollectionRecord]:
    by_id = {r.collection_id: r for r in raw_records}

    def build_path(cid: str) -> str:
        parts: list[str] = []
        seen: set[str] = set()
        cur: str | None = cid
        while cur and cur not in seen and cur in by_id:
            seen.add(cur)
            rec = by_id[cur]
            parts.append(rec.title)
            cur = rec.parent_collection_id
        parts.reverse()
        return "/".join(parts)

    enriched = [
        CollectionRecord(
            collection_id=r.collection_id,
            title=r.title,
            parent_collection_id=r.parent_collection_id,
            project_id=r.project_id,
            path=build_path(r.collection_id),
            item_count=counts.get(r.collection_id, 0),
        )
        for r in raw_records
    ]
    enriched.sort(key=lambda c: (c.path.lower(), c.collection_id))
    return enriched


def _filter_archived_descendants(
    raw_records: list[CollectionRecord],
    archived_ids: set[str],
    all_parents: dict[str, str | None],
) -> list[CollectionRecord]:
    """Drop collections whose ancestor collection is archived."""
    if not archived_ids:
        return raw_records

    def has_archived_ancestor(cid: str) -> bool:
        seen: set[str] = set()
        cur = all_parents.get(cid)
        while cur and cur not in seen:
            if cur in archived_ids:
                return True
            seen.add(cur)
            cur = all_parents.get(cur)
        return False

    return [r for r in raw_records if not has_archived_ancestor(r.collection_id)]


def parse_collections_from_zzl0ze(
    frame: object, project_id: str
) -> tuple[list[CollectionRecord], list[CollectionItem]]:
    """Extract collections (slot 0) and items (slot 1) from a ``Zzl0ze`` frame."""
    slots = _as_list(frame)
    if slots is None:
        raise WireFormatError(
            f"Unexpected Zzl0ze response frame: {type(frame).__name__}", charged="no"
        )

    raw_cols = _as_list(slots[0]) if len(slots) > 0 else []
    raw_items = _as_list(slots[1]) if len(slots) > 1 else []

    items: list[CollectionItem] = []
    counts: dict[str, int] = {}
    for entry in raw_items or []:
        row = _as_list(entry)
        if not row or not isinstance(row[0], str):
            continue
        item_id = row[0]
        col_id = row[1] if len(row) > 1 and isinstance(row[1], str) and row[1].strip() else None
        meta = _as_list(row[3]) if len(row) > 3 else None
        caption = str(meta[0]) if meta and len(meta) > 0 and meta[0] is not None else ""
        archived = bool(meta[2]) if meta and len(meta) > 2 and meta[2] is not None else False
        primary_id = str(meta[4]) if meta and len(meta) > 4 and isinstance(meta[4], str) else ""
        row_proj = str(row[4]) if len(row) > 4 and isinstance(row[4], str) else project_id
        items.append(
            CollectionItem(
                item_id=item_id,
                primary_media_id=primary_id,
                collection_id=col_id,
                caption=caption,
                archived=archived,
                project_id=row_proj,
            )
        )
        if col_id and not archived:
            counts[col_id] = counts.get(col_id, 0) + 1

    raw_records: list[CollectionRecord] = []
    archived_ids: set[str] = set()
    all_parents: dict[str, str | None] = {}
    for entry in raw_cols or []:
        row = _as_list(entry)
        # A blank id would read as "the project root" wherever it is used as a target.
        if not row or not isinstance(row[0], str) or not row[0].strip():
            continue
        cid = row[0]
        parent_id = row[1] if len(row) > 1 and isinstance(row[1], str) and row[1].strip() else None
        meta = _as_list(row[2]) if len(row) > 2 else None
        title = str(meta[0]) if meta and len(meta) > 0 and meta[0] is not None else ""
        archived = bool(meta[2]) if meta and len(meta) > 2 and meta[2] is not None else False
        all_parents[cid] = parent_id
        if archived:
            archived_ids.add(cid)
            continue
        row_proj = str(row[3]) if len(row) > 3 and isinstance(row[3], str) else project_id
        raw_records.append(
            CollectionRecord(
                collection_id=cid,
                title=title,
                parent_collection_id=parent_id,
                project_id=row_proj,
            )
        )

    active_records = _filter_archived_descendants(raw_records, archived_ids, all_parents)
    return _compute_paths(active_records, counts), items


def resolve_collection_target(collections: list[CollectionRecord], ref: str) -> CollectionRecord:
    """Resolve a collection UUID or its full slash path.

    A bare title is a root path, never a search: ``Props`` must not reach ``World/Props``,
    or repeating a delete would trash a different collection.
    """
    clean = ref.strip()
    if not clean:
        msg = "Collection reference must not be empty."
        raise ValueError(msg)

    # 1. Exact collection_id match
    low = clean.lower()
    for col in collections:
        if col.collection_id.lower() == low:
            return col

    # 2. Exact slash-separated path match (case-insensitive)
    norm = _normalize_path(clean).lower()
    if not norm:
        msg = f"Collection reference {ref!r} contains no path segments."
        raise ValueError(msg)
    path_matches = [c for c in collections if c.path.lower() == norm]
    if len(path_matches) == 1:
        return path_matches[0]
    if len(path_matches) > 1:
        ids = ", ".join(f"{c.path} ({c.collection_id})" for c in path_matches)
        msg = f"Multiple collections match path {ref!r}: {ids}. Pass collection_id to disambiguate."
        raise ValueError(msg)

    available = ", ".join(c.path for c in collections[:20]) or "(none)"
    msg = f"Collection {ref!r} not found. Available collections: {available}"
    raise KeyError(msg)


def build_create_collection_payload(
    project_id: str,
    title: str,
    *,
    parent_collection_id: str | None = None,
    collection_id: str | None = None,
) -> list[Any]:
    """Return inner batchexecute JSON payload for ``Uxbujd`` (create collection)."""
    cid = collection_id or str(uuid.uuid4())
    return [
        f"projects/{project_id}",
        [cid, parent_collection_id, [title], project_id],
    ]


def parse_collection_record(frame: object, project_id: str) -> CollectionRecord:
    """Parse ``Uxbujd`` or ``O2COMe`` response frame into a :class:`CollectionRecord`."""
    row = _as_list(frame)
    if not row or not isinstance(row[0], str) or not row[0].strip():
        raise WireFormatError(f"Unexpected collection response frame: {frame!r}", charged="no")
    cid = row[0]
    parent_id = row[1] if len(row) > 1 and isinstance(row[1], str) and row[1].strip() else None
    meta = _as_list(row[2]) if len(row) > 2 else None
    title = str(meta[0]) if meta and len(meta) > 0 and meta[0] is not None else ""
    if not title.strip():
        raise WireFormatError(f"Collection response has no title: {frame!r}", charged="no")
    row_proj = str(row[3]) if len(row) > 3 and isinstance(row[3], str) else project_id
    return CollectionRecord(
        collection_id=cid,
        title=title,
        parent_collection_id=parent_id,
        project_id=row_proj,
        path=title,
    )


def build_rename_collection_payload(collection_id: str, project_id: str, title: str) -> list[Any]:
    """Return inner batchexecute JSON payload for ``O2COMe`` (rename collection)."""
    return [
        [collection_id, None, [title], project_id],
        [["metadata.display_name"]],
    ]


def build_delete_collection_payload(collection_id: str, project_id: str) -> list[Any]:
    """Return inner batchexecute JSON payload for ``cz8Z4b`` (delete collection)."""
    return [[collection_id], None, project_id]


def build_move_to_collection_payload(
    item_ids: list[str], project_id: str, collection_id: str | None
) -> list[Any]:
    """Return inner batchexecute JSON payload for ``pGCYOe`` (assign ``collection_id``)."""
    target = collection_id or ""
    return [
        [[iid, target, None, [], project_id] for iid in item_ids],
        [["collection_id"]],
    ]


def parse_move_to_collection_response(frame: object) -> list[dict[str, Any]]:
    """Parse ``pGCYOe`` response for a collection move mutation."""
    rows = _as_list(frame)
    if not rows or not rows[0]:
        raise WireFormatError(f"Unexpected pGCYOe move response frame: {frame!r}", charged="no")
    items_list = _as_list(rows[0])
    if items_list is None:
        raise WireFormatError(f"Unexpected pGCYOe move response frame: {frame!r}", charged="no")
    moved: list[dict[str, Any]] = []
    for entry in items_list:
        item = _as_list(entry)
        if not item or not isinstance(item[0], str):
            continue
        col_id = item[1] if len(item) > 1 and isinstance(item[1], str) and item[1].strip() else None
        meta = _as_list(item[3]) if len(item) > 3 else None
        primary_id = str(meta[4]) if meta and len(meta) > 4 and isinstance(meta[4], str) else ""
        proj_id = str(item[4]) if len(item) > 4 and isinstance(item[4], str) else ""
        moved.append(
            {
                "item_id": item[0],
                "collection_id": col_id,
                "primary_media_id": primary_id,
                "project_id": proj_id,
            }
        )
    if not moved:
        raise WireFormatError(f"pGCYOe move response contained no items: {frame!r}", charged="no")
    return moved


async def page_list_collections(
    page: Page, project_id: str, *, frames: list[object] | None = None
) -> tuple[list[CollectionRecord], list[CollectionItem]]:
    """Fetch project collections and items via ``Zzl0ze`` inside Playwright page context.

    The raw reply is appended to ``frames`` when given.
    """
    frame = await page_exec_batchexecute(
        page,
        LIST_COLLECTIONS_RPC,
        [f"projects/{project_id}", None, None, None, [1]],
        at_label="migrated.collections.list",
    )
    if frames is not None:
        frames.append(frame)
    return parse_collections_from_zzl0ze(frame, project_id)


async def page_create_collection(
    page: Page,
    project_id: str,
    title: str,
    *,
    parent_collection_id: str | None = None,
) -> CollectionRecord:
    """Create a Flow collection via ``Uxbujd`` inside Playwright page context."""
    payload = build_create_collection_payload(
        project_id, title, parent_collection_id=parent_collection_id
    )
    try:
        frame = await page_exec_batchexecute(
            page, CREATE_COLLECTION_RPC, payload, at_label="migrated.collections.create"
        )
        return parse_collection_record(frame, project_id)
    except WireFormatError:
        raise create_outcome_unknown() from None
    except AuthExpiredError:  # no token: nothing was sent
        raise
    except FlowApiError as exc:
        if _may_have_run(exc):
            raise create_outcome_unknown() from None
        raise


async def page_rename_collection(
    page: Page, collection_id: str, project_id: str, title: str
) -> CollectionRecord:
    """Rename a Flow collection via ``O2COMe`` inside Playwright page context."""
    payload = build_rename_collection_payload(collection_id, project_id, title)
    frame = await page_exec_batchexecute(
        page, UPDATE_COLLECTION_RPC, payload, at_label="migrated.collections.rename"
    )
    return parse_collection_record(frame, project_id)


async def page_delete_collection(page: Page, collection_id: str, project_id: str) -> None:
    """Delete a Flow collection via ``cz8Z4b`` inside Playwright page context."""
    payload = build_delete_collection_payload(collection_id, project_id)
    try:
        frame = await page_exec_batchexecute(
            page, DELETE_COLLECTION_RPC, payload, at_label="migrated.collections.delete"
        )
    except AuthExpiredError:  # no token: nothing was sent
        raise
    except FlowApiError as exc:
        if _may_have_run(exc):
            raise delete_outcome_unknown() from None
        raise
    require_delete_ack(frame)


async def page_move_to_collection(
    page: Page,
    item_ids: list[str],
    project_id: str,
    collection_id: str | None,
) -> list[dict[str, Any]]:
    """Move one or more items into ``collection_id`` (or root if empty) via ``pGCYOe``."""
    payload = build_move_to_collection_payload(item_ids, project_id, collection_id)
    frame = await page_exec_batchexecute(
        page, MOVE_MEDIA_COLLECTION_RPC, payload, at_label="migrated.collections.move"
    )
    return parse_move_to_collection_response(frame)
