"""`gflow collection` subcommand group — manage Google Flow project collections (folders)."""

from __future__ import annotations

from collections.abc import Callable, Coroutine, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click
import structlog
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from gflow_cli import json_output, profile_store
from gflow_cli._cli_helpers import (
    OutputFormat,
    _profile_resolution_error,
    _validate_project_id,
    output_format_option,
    run_with_handlers,
    spends_credits,
)
from gflow_cli.cli_media import require_destructive_confirmation
from gflow_cli.services.collections import (
    create_collection_service,
    delete_collection_service,
    list_collections_service,
    move_to_collection_service,
    rename_collection_service,
)

if TYPE_CHECKING:
    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.api.dto import GeneratedImage

console = Console()
logger = structlog.get_logger(__name__)


def _run_collection_with_handlers(
    coro_factory: Callable[[], Coroutine[Any, Any, None]],
    *,
    cli_command: str,
    as_json: bool,
    output_format: str,
) -> None:
    async def _run() -> None:
        try:
            await coro_factory()
        except (profile_store.NoProfilesError, profile_store.NoDefaultProfileError) as exc:
            _profile_resolution_error(exc)

    run_with_handlers(_run, cli_command=cli_command, as_json=as_json, output_format=output_format)


collection_option = click.option(
    "--collection",
    "collection",
    default=None,
    help=(
        "Move generated image(s) into this Flow collection UUID or slash path "
        "(e.g. 'World/Locs/Area/Assets'), creating missing folders if needed (0 credits)."
    ),
)


def _require_confirmation(
    collection_ref: str, project_id: str, *, yes: bool, is_json: bool
) -> None:
    """Enforce --yes in non-interactive shells or prompt interactively before deletion."""
    require_destructive_confirmation(
        "--yes is required when running non-interactively to delete a collection.",
        (
            f"Delete collection {collection_ref!r} and move its contents to Trash "
            f"in project {project_id}?"
        ),
        yes=yes,
        is_json=is_json,
        next_action="fix_input",
    )


def _missing_ids_warning(missing: Sequence[str]) -> str:
    return f"Warning: Flow did not confirm the move of {len(missing)} item(s): {', '.join(missing)}"


def print_collection_move_note(col_extra: dict[str, Any], collection: str | None) -> None:
    """Print human-readable collection move result or warning after image output."""
    if not col_extra:
        return
    if "collection" in col_extra:
        summary = col_extra["collection"]
        console.print(
            f"  Moved {summary['moved_count']} image(s) to collection "
            f"[bold]{escape(str(summary['collection_path']))}[/bold]."
        )
        if missing := summary.get("missing_ids"):
            console.print(f"[yellow]{escape(_missing_ids_warning(missing))}[/yellow]")
    elif "collection_move_error" in col_extra:
        console.print(
            f"[yellow]Images were saved, but moving to collection {escape(repr(collection))} "
            f"failed: {escape(str(col_extra['collection_move_error']))}[/yellow]"
        )


def _report_new_files(local: dict[str, Any], saved_paths: list[Path] | None) -> None:
    """Point ``saved_paths`` at moved files, and say on stderr what was not as asked."""
    if saved_paths is not None:
        moved = {Path(m["from"]).resolve(): Path(m["to"]) for m in local["moved"]}
        saved_paths[:] = [moved.get(p.resolve(), p) for p in saved_paths]
    _echo_problems(local)


def _echo_problems(local: dict[str, Any]) -> None:
    for note in local.get("notes", []):
        click.echo(f"Note: {note}", err=True)
    for error in local["errors"]:
        click.echo(
            f"Warning: a local file did not follow its collection (nothing was deleted): {error}",
            err=True,
        )


def _pending_note(result: dict[str, Any]) -> None:
    if result.get("listing_pending"):
        click.echo(
            "Note: Flow does not list this change yet. Check `gflow collection list` before you "
            "create the same path again.",
            err=True,
        )


async def maybe_move_cli_images(
    project_id: str,
    images: Sequence[GeneratedImage],
    collection: str | None,
    profile_name: str,
    output_format: str = "table",
    client: FlowApiClient | None = None,
    saved_paths: list[Path] | None = None,
) -> dict[str, Any]:
    """Post-move generated CLI images into ``collection`` without hiding saved files on error."""
    if not collection or not collection.strip() or not images:
        return {}
    target_ids = list(
        dict.fromkeys(
            str(img.workflow_id or img.media_name)
            for img in images
            if img.workflow_id or img.media_name
        )
    )
    if not target_ids:
        return {}
    try:
        res = await move_to_collection_service(
            project_id,
            target_ids,
            collection=collection,
            profile=profile_name,
            create_if_missing=True,
            client=client,
            adopt=saved_paths or (),
        )
        summary: dict[str, Any] = {
            "collection_id": res.get("collection_id"),
            "collection_path": res.get("collection_path"),
            "created_collection": res.get("created_collection", False),
            "moved_count": res.get("moved_count", 0),
        }
        if missing := res.get("missing_ids"):
            summary["missing_ids"] = missing
            if output_format == OutputFormat.ID.value:
                click.echo(_missing_ids_warning(missing), err=True)
        if res.get("listing_pending"):
            summary["listing_pending"] = True
            _pending_note(summary)
        if local := res.get("local_files"):
            summary["local_files"] = local
            _report_new_files(local, saved_paths)
        return {"collection": summary}
    except Exception as exc:  # noqa: BLE001 - never hide generated files on post-move failure
        logger.warning("cli.image.collection_move_failed", collection=collection, error=str(exc))
        if output_format == OutputFormat.ID.value:
            click.echo(
                f"Warning: images saved, but moving to collection {collection!r} failed: {exc}",
                err=True,
            )
        return {"collection_move_error": str(exc)}


def _result_notes(result: dict[str, Any]) -> None:
    """What else happened; on stderr, so id and table output stay as they are."""
    _pending_note(result)
    if local := result.get("local_files"):
        for item in local["moved"]:
            click.echo(f"Local file moved: {item['from']} -> {item['to']}", err=True)
        _echo_problems(local)


def _emit_list_result(result: dict[str, Any], output_format: str, is_json: bool) -> None:
    if is_json or output_format == OutputFormat.JSON.value:
        json_output.emit(result)
        return
    cols = result.get("collections", [])
    if output_format == OutputFormat.ID.value:
        for c in cols:
            click.echo(c["collection_id"])
        return
    table = Table(title=f"Collections ({result['project_id']})")
    table.add_column("Path", style="bold")
    table.add_column("Collection ID", overflow="fold")
    table.add_column("Items", justify="right")
    for c in cols:
        table.add_row(escape(str(c["path"])), str(c["collection_id"]), str(c["item_count"]))
    console.print(table)
    if gone := result.get("out_of_sync"):
        gone_table = Table(title="Out of sync (gone from Flow, still local)")
        gone_table.add_column("Media ID", overflow="fold")
        gone_table.add_column("Local file", overflow="fold")
        for entry in gone:
            gone_table.add_row(str(entry["media_id"]), escape(str(entry["local_path"])))
        console.print(gone_table)
    if "items" in result:
        item_table = Table(title=f"Items ({result['item_count']})")
        item_table.add_column("Collection")
        item_table.add_column("Item ID", overflow="fold")
        item_table.add_column("Primary Media ID", overflow="fold")
        item_table.add_column("Caption", overflow="fold")
        for it in result["items"]:
            item_table.add_row(
                escape(str(it.get("collection_path") or "(root)")),
                str(it["item_id"]),
                str(it.get("primary_media_id") or ""),
                escape(str(it.get("caption") or "")[:60]),
            )
        console.print(item_table)


@spends_credits(False)
@click.group("collection")
def collection_group() -> None:
    """Manage Google Flow project collections (folders), credit-free."""


@spends_credits(False)
@collection_group.command("list")
@click.option(
    "--project",
    "project_id",
    required=True,
    callback=_validate_project_id,
    help="Flow project UUID.",
)
@click.option("--profile", default=None, help="Profile name (overrides default).")
@click.option(
    "--items",
    "--include-items",
    "include_items",
    is_flag=True,
    default=False,
    help="Include non-archived media items in the output.",
)
@click.option(
    "--collection",
    "collection",
    default=None,
    help="Filter to a collection subtree by UUID or slash path.",
)
@output_format_option(default="table", help="Output format (json|table|id).")
def list_subcommand(
    project_id: str,
    profile: str | None,
    include_items: bool,
    collection: str | None,
    output_format: str = "table",
    as_json: bool = False,
) -> None:
    """List nested collections (folders) in a Flow project (0 credits)."""
    is_json = as_json or output_format == OutputFormat.JSON.value

    async def _run() -> None:
        result = await list_collections_service(
            project_id,
            profile=profile,
            include_items=include_items,
            collection=collection,
        )
        _emit_list_result(result, output_format, is_json)

    _run_collection_with_handlers(
        _run, cli_command="collection list", as_json=is_json, output_format=output_format
    )


@spends_credits(False)
@collection_group.command("create")
@click.argument("name")
@click.option(
    "--project",
    "project_id",
    required=True,
    callback=_validate_project_id,
    help="Flow project UUID.",
)
@click.option("--parent", default=None, help="Parent collection UUID or slash path.")
@click.option("--profile", default=None, help="Profile name (overrides default).")
@output_format_option(default="table", help="Output format (json|table|id).")
def create_subcommand(
    name: str,
    project_id: str,
    parent: str | None,
    profile: str | None,
    output_format: str = "table",
    as_json: bool = False,
) -> None:
    """Create a Flow collection or nested slash path idempotently (0 credits)."""
    is_json = as_json or output_format == OutputFormat.JSON.value

    async def _run() -> None:
        result = await create_collection_service(project_id, name, parent=parent, profile=profile)
        if not is_json:
            _result_notes(result)
        if is_json or output_format == OutputFormat.JSON.value:
            json_output.emit(result)
        elif output_format == OutputFormat.ID.value:
            click.echo(result["collection"]["collection_id"])
        else:
            verb = "Created" if result["created"] else "Existing"
            col = result["collection"]
            click.echo(f"{verb} collection {col['path']} ({col['collection_id']}).")

    _run_collection_with_handlers(
        _run, cli_command="collection create", as_json=is_json, output_format=output_format
    )


@spends_credits(False)
@collection_group.command("move")
@click.argument("media_ids", nargs=-1, required=True)
@click.option(
    "--project",
    "project_id",
    required=True,
    callback=_validate_project_id,
    help="Flow project UUID.",
)
@click.option(
    "--collection",
    "collection",
    default="",
    help="Target collection UUID or slash path (empty string moves to project root).",
)
@click.option(
    "--create-if-missing",
    "create_if_missing",
    is_flag=True,
    default=False,
    help="Create missing slash-path segments automatically.",
)
@click.option("--profile", default=None, help="Profile name (overrides default).")
@output_format_option(default="table", help="Output format (json|table|id).")
def move_subcommand(
    media_ids: tuple[str, ...],
    project_id: str,
    collection: str,
    create_if_missing: bool,
    profile: str | None,
    output_format: str = "table",
    as_json: bool = False,
) -> None:
    """Move media items into a Flow collection or project root (0 credits)."""
    is_json = as_json or output_format == OutputFormat.JSON.value

    async def _run() -> None:
        result = await move_to_collection_service(
            project_id,
            list(media_ids),
            collection=collection,
            profile=profile,
            create_if_missing=create_if_missing,
        )
        if is_json or output_format == OutputFormat.JSON.value:
            json_output.emit(result)
        elif output_format == OutputFormat.ID.value:
            for item in result["moved"]:
                click.echo(item["item_id"])
        else:
            click.echo(
                f"Moved {result['moved_count']} item(s) to {result['collection_path']} "
                f"(project: {result['project_id']})."
            )
        if not (is_json or output_format == OutputFormat.JSON.value):
            if missing := result.get("missing_ids"):
                click.echo(_missing_ids_warning(missing), err=True)
            _result_notes(result)

    _run_collection_with_handlers(
        _run, cli_command="collection move", as_json=is_json, output_format=output_format
    )


@spends_credits(False)
@collection_group.command("rename")
@click.argument("collection", metavar="COLLECTION")
@click.argument("new_name", metavar="NEW_NAME")
@click.option(
    "--project",
    "project_id",
    required=True,
    callback=_validate_project_id,
    help="Flow project UUID.",
)
@click.option("--profile", default=None, help="Profile name (overrides default).")
@output_format_option(default="table", help="Output format (json|table|id).")
def rename_subcommand(
    collection: str,
    new_name: str,
    project_id: str,
    profile: str | None,
    output_format: str = "table",
    as_json: bool = False,
) -> None:
    """Rename an existing Flow collection in place (0 credits)."""
    is_json = as_json or output_format == OutputFormat.JSON.value

    async def _run() -> None:
        result = await rename_collection_service(project_id, collection, new_name, profile=profile)
        if not is_json:
            _result_notes(result)
        if is_json or output_format == OutputFormat.JSON.value:
            json_output.emit(result)
        elif output_format == OutputFormat.ID.value:
            click.echo(result["collection"]["collection_id"])
        else:
            col = result["collection"]
            click.echo(
                f"Renamed {result['previous_path']} -> {col['path']} ({col['collection_id']})."
            )

    _run_collection_with_handlers(
        _run, cli_command="collection rename", as_json=is_json, output_format=output_format
    )


@spends_credits(False)
@collection_group.command("delete")
@click.argument("collection", metavar="COLLECTION")
@click.option(
    "--project",
    "project_id",
    required=True,
    callback=_validate_project_id,
    help="Flow project UUID.",
)
@click.option(
    "-y",
    "--yes",
    is_flag=True,
    default=False,
    help="Confirm deleting the collection without an interactive prompt.",
)
@click.option("--profile", default=None, help="Profile name (overrides default).")
@output_format_option(default="table", help="Output format (json|table|id).")
def delete_subcommand(
    collection: str,
    project_id: str,
    yes: bool,
    profile: str | None,
    output_format: str = "table",
    as_json: bool = False,
) -> None:
    """Delete a Flow collection and move its contents to Trash (0 credits)."""
    is_json = as_json or output_format == OutputFormat.JSON.value
    _require_confirmation(collection, project_id, yes=yes, is_json=is_json)

    async def _run() -> None:
        result = await delete_collection_service(project_id, collection, profile=profile)
        if not is_json:
            _result_notes(result)
        if is_json or output_format == OutputFormat.JSON.value:
            json_output.emit(result)
        elif output_format == OutputFormat.ID.value:
            click.echo(result["deleted"]["collection_id"])
        else:
            deleted = result["deleted"]
            click.echo(
                f"Deleted collection {deleted['path']} ({deleted['collection_id']}) "
                f"in project {result['project_id']}."
            )

    _run_collection_with_handlers(
        _run, cli_command="collection delete", as_json=is_json, output_format=output_format
    )
