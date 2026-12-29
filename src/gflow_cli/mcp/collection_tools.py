"""Credit-free MCP tools for managing Google Flow project collections (folders)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click

from gflow_cli._cli_helpers import default_project
from gflow_cli.api._flow_workspace import validate_image_file
from gflow_cli.api.video import is_media_uuid
from gflow_cli.cli_image_upload import _run_upload  # pyright: ignore[reportPrivateUsage]
from gflow_cli.config import get_settings
from gflow_cli.error_docs import mcp_docs_pointer
from gflow_cli.mcp import tools as common
from gflow_cli.mcp.out_file import checked_input
from gflow_cli.mcp.server import server
from gflow_cli.services.collections import (
    create_collection_service,
    delete_collection_service,
    list_collections_service,
    move_to_collection_service,
    rename_collection_service,
)


def _resolve_lock_profile(profile: str | None) -> tuple[str | None, dict[str, Any] | None]:
    """Resolve and validate the real on-disk profile name before acquiring the lock."""
    resolved = common._resolve_and_validate_profile(profile or "default")  # pyright: ignore[reportPrivateUsage]
    if isinstance(resolved, dict):
        return None, resolved
    return resolved, None


@server.tool(
    name="gflow_list_collections",
    description=(
        "List nested collections (folders) inside a Google Flow project over the wire "
        "(RPC Zzl0ze, 0 credits). Returns each collection's collection_id, title, "
        "parent_collection_id, full slash path (e.g. 'World/Locs/Area/Assets'), and item_count. "
        "Set include_items=True to also return non-archived media items (item_id, "
        "primary_media_id, caption, collection_path). Optional collection filters to a subtree "
        "by UUID or full path. out_of_sync lists downloaded files whose item is gone from Flow."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_list_collections(
    project: str,
    profile: str | None = None,
    include_items: bool = False,
    collection: str | None = None,
) -> dict[str, Any]:
    """List Flow collections (folders) in a project."""
    if not project or not project.strip():
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Project", "project must be a non-empty Flow project UUID."
        )
    lock_profile, err = _resolve_lock_profile(profile)
    if err is not None or lock_profile is None:
        return err or {}
    async with common._profile_lock(lock_profile):  # pyright: ignore[reportPrivateUsage]
        return await list_collections_service(
            project,
            profile=lock_profile,
            include_items=include_items,
            collection=collection,
        )


@server.tool(
    name="gflow_create_collection",
    description=(
        "Create a collection (folder) or nested slash path inside a Google Flow project "
        "(RPC Uxbujd, 0 credits). Idempotent: if the folder already exists under parent, "
        "returns the existing collection with created=False. Supports slash paths like "
        "'World/Locs/Area/Assets' or a single name with optional parent (UUID or path). "
        "Waits until Flow lists the folder (about 10 s); listing_pending=True means it did not "
        "yet: list it before creating the same path again."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_create_collection(
    project: str,
    name: str,
    parent: str | None = None,
    profile: str | None = None,
) -> dict[str, Any]:
    """Create a Flow collection (folder) or nested path idempotently."""
    if not project or not project.strip():
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Project", "project must be a non-empty Flow project UUID."
        )
    if not name or not name.strip():
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Collection Name", "name must not be empty."
        )
    lock_profile, err = _resolve_lock_profile(profile)
    if err is not None or lock_profile is None:
        return err or {}
    async with common._profile_lock(lock_profile):  # pyright: ignore[reportPrivateUsage]
        return await create_collection_service(
            project,
            name,
            parent=parent,
            profile=lock_profile,
        )


@server.tool(
    name="gflow_move_to_collection",
    description=(
        "Move one or more generated media items into a Google Flow collection (folder), or "
        "back to the project root when collection is '' (RPC pGCYOe, 0 credits). Accepts "
        "flow_media_id, flow_workflow_id, or local catalog IDs in media_ids. Target collection "
        "can be a collection UUID or a slash path (e.g. 'World/Locs/Area/Assets'). Set "
        "create_if_missing=True to auto-create missing path segments. Local files gflow keeps in "
        "collection folders move along (local_files)."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_move_to_collection(
    project: str,
    media_ids: list[str],
    collection: str = "",
    profile: str | None = None,
    create_if_missing: bool = False,
) -> dict[str, Any]:
    """Move media items into a Flow collection (or project root)."""
    if not project or not project.strip():
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Project", "project must be a non-empty Flow project UUID."
        )
    if not media_ids:
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Media IDs", "media_ids must contain at least one ID."
        )
    lock_profile, err = _resolve_lock_profile(profile)
    if err is not None or lock_profile is None:
        return err or {}
    async with common._profile_lock(lock_profile):  # pyright: ignore[reportPrivateUsage]
        return await move_to_collection_service(
            project,
            media_ids,
            collection=collection,
            profile=lock_profile,
            create_if_missing=create_if_missing,
        )


@server.tool(
    name="gflow_rename_collection",
    description=(
        "Rename an existing Google Flow collection (folder) in place (RPC O2COMe, 0 credits). "
        "collection can be a UUID or a full slash path. The local folder's files move along "
        "(local_files)."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_rename_collection(
    project: str,
    collection: str,
    new_name: str,
    profile: str | None = None,
) -> dict[str, Any]:
    """Rename a Flow collection."""
    if not project or not project.strip():
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Project", "project must be a non-empty Flow project UUID."
        )
    if not collection or not collection.strip() or not new_name or not new_name.strip():
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Arguments", "collection and new_name must not be empty."
        )
    lock_profile, err = _resolve_lock_profile(profile)
    if err is not None or lock_profile is None:
        return err or {}
    async with common._profile_lock(lock_profile):  # pyright: ignore[reportPrivateUsage]
        return await rename_collection_service(
            project,
            collection,
            new_name,
            profile=lock_profile,
        )


@server.tool(
    name="gflow_delete_collection",
    description=(
        "Delete a Google Flow collection (moves the collection and its contents to Trash, "
        "RPC cz8Z4b, 0 credits). collection is a UUID or a full slash path; local files are kept "
        "and flagged out of sync. Requires explicit confirm=True."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_delete_collection(
    project: str,
    collection: str,
    profile: str | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Delete a Flow collection. Requires confirm=True."""
    if not project or not project.strip() or not collection or not collection.strip():
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Arguments", "project and collection must not be empty."
        )
    if not confirm:
        confirm_type = "https://gflow-cli.dev/errors/confirmation-required"
        return {
            "status": "error",
            "error": {
                "type": confirm_type,
                "title": "Confirmation required",
                "status": 400,
                "detail": (
                    f"Deleting collection {collection!r} moves the folder and all items inside it "
                    "to Flow's Trash. Call with confirm=True to confirm."
                ),
                "remediation": "Call gflow_delete_collection with confirm=True to confirm.",
                "remediation_hint": "Call gflow_delete_collection with confirm=True to confirm.",
                "docs": mcp_docs_pointer(confirm_type),
                **common.outcome_members("no", "fix_input"),  # pyright: ignore[reportPrivateUsage]
            },
        }
    lock_profile, err = _resolve_lock_profile(profile)
    if err is not None or lock_profile is None:
        return err or {}
    async with common._profile_lock(lock_profile):  # pyright: ignore[reportPrivateUsage]
        return await delete_collection_service(
            project,
            collection,
            profile=lock_profile,
        )


@server.tool(
    name="gflow_upload_image",
    description=(
        "Upload one local image (PNG/JPEG/WebP/GIF, up to 20 MB) into a Google Flow project "
        "(0 credits) and return its media_id. Optional collection (UUID or slash path, created "
        "if missing) files it. Uploading a file flagged out of sync clears the flag. Without "
        "project, GFLOW_CLI_PROJECT is used; with neither, a new project is created."
    ),
)
@common._guarded  # pyright: ignore[reportPrivateUsage]
async def gflow_upload_image(
    path: str,
    project: str | None = None,
    collection: str | None = None,
    profile: str | None = None,
) -> dict[str, Any]:
    """Upload a local image into a Flow project."""
    checked, refusal = checked_input(path)
    if refusal:
        return common._bad_param("Invalid Path", refusal)  # pyright: ignore[reportPrivateUsage]
    if project and project.strip() and not is_media_uuid(project.strip()):
        return common._bad_param(  # pyright: ignore[reportPrivateUsage]
            "Invalid Project", f"project must be a Flow project UUID, got {project!r}"
        )
    image = Path(checked).expanduser().resolve()
    try:
        await validate_image_file(image)
    except (OSError, ValueError) as exc:
        return common._bad_param("Invalid Image", str(exc))  # pyright: ignore[reportPrivateUsage]
    lock_profile, err = _resolve_lock_profile(profile)
    if err is not None or lock_profile is None:
        return err or {}
    try:  # as the CLI: an omitted project means the GFLOW_CLI_PROJECT pin
        pinned = default_project((project or "").strip() or None, None, lock_profile)
    except (ValueError, click.ClickException) as exc:
        return common._bad_param("Invalid Project", str(exc))  # pyright: ignore[reportPrivateUsage]
    async with common._profile_lock(lock_profile):  # pyright: ignore[reportPrivateUsage]
        return await _run_upload(
            profile_name=lock_profile,
            profile_dir=get_settings().profile_subdir(lock_profile),
            image_path=image,
            project_id=pinned,
            collection=collection,
            quiet=True,
        )
