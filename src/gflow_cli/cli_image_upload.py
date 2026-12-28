"""`gflow image upload`: upload one local image into a Flow project and print its media id.

On flow.google.com the upload is the app's own ``maseQ`` write, the one a local
``image i2i --ref`` file already goes through (``FlowApiClient.upload_reference_in_place``);
where Flow serves labs.google it is the REST ``uploadImage`` (#1200).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import click
import structlog
from rich.console import Console
from rich.markup import escape

from gflow_cli import json_output
from gflow_cli._cli_helpers import (
    _make_provider_dir,
    _resolve_profile,
    _validate_project_id,
    client_visibility,
    default_project,
    output_format_option,
    print_result_warnings,
    reported_on_failure,
    run_with_handlers,
    spends_credits,
    ui_surface_visibility,
)
from gflow_cli.api._flow_workspace import validate_image_file
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.dto import AssetInfo, ProjectInfo
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports import transport_choices
from gflow_cli.config import Settings, get_settings
from gflow_cli.data.recorder import OperationRecorder
from gflow_cli.errors import DataStoreError
from gflow_cli.paths import extension_from_magic, image_dimensions
from gflow_cli.services import collection_mirror
from gflow_cli.services.collections import move_to_collection_service

console = Console()
log = structlog.get_logger(__name__)
_PROJECT_TITLE = "gflow-cli upload"


@spends_credits(False)
@click.command(
    "upload",
    short_help="Upload a local image into a Flow project and print its media id.",
    help=(
        "Upload a local image (PNG/JPEG/WebP/GIF, up to 20 MB) into a Flow project and "
        "print its media id. Works where Flow serves flow.google.com and labs.google.\n\n"
        "\b\n"
        "Examples:\n"
        "  gflow image upload hero.png --project <id>\n"
        "  gflow image upload ./shots/01.jpg --json\n\n"
        "Upload into the project you will generate in: on flow.google.com an uploaded id "
        "is taken by `image i2i --ref` and `video i2v --initial-frame` only in the same "
        "--project. Without --project (or GFLOW_CLI_PROJECT) a new project is created."
    ),
)
@click.argument(
    "path",
    type=click.Path(
        exists=True,
        dir_okay=False,
        readable=True,
        # resolve_path follows symlinks AND canonicalises the path. Closes the
        # exfiltration vector where `./hero.png -> ~/.ssh/id_rsa` would pass
        # `exists=True` and silently upload a private key; the magic-byte check
        # below is the second layer of defense.
        resolve_path=True,
        path_type=Path,
    ),
)
@click.option(
    "--project",
    "project_id",
    default=None,
    callback=_validate_project_id,
    help="Upload into this existing Flow project id instead of creating one.",
)
@click.option("--profile", default=None, help="Profile name (overrides default).")
@click.option(
    "--transport",
    type=click.Choice(transport_choices(), case_sensitive=False),
    default=None,
    help=(
        "Override transport strategy. Falls back to GFLOW_CLI_TRANSPORT env var "
        "or built-in default (direct_http; ui_automation is the kill switch). Set "
        "GFLOW_CLI_EXPERIMENTAL_TRANSPORTS=1 to enable "
        "evaluate_fetch/bearer/sapisidhash."
    ),
)
@click.option(
    "--collection",
    "collection",
    default=None,
    help=(
        "Put the uploaded image into this collection (UUID or slash path, created if missing). "
        "Uploading a file flagged out of sync clears its flag."
    ),
)
@output_format_option(allow_id=False)
def upload(
    path: Path,
    project_id: str | None,
    profile: str | None,
    transport: str | None,
    collection: str | None = None,
    as_json: bool = False,
) -> None:
    """Upload PATH and print its media id."""
    try:  # size and image header, before any browser starts (exit 2)
        asyncio.run(validate_image_file(path))
    except ValueError as exc:
        raise click.BadParameter(str(exc), param_hint="PATH") from exc
    profile_name = _resolve_profile(profile)
    project_id = default_project(project_id, None, profile_name)
    provider_dir = _make_provider_dir(profile_name)
    run_with_handlers(
        lambda: _run_upload(
            profile_name=profile_name,
            profile_dir=provider_dir,
            image_path=path,
            project_id=project_id,
            transport=transport,
            collection=collection,
            as_json=as_json,
        ),
        cli_command="image upload",
        as_json=as_json,
    )


def _visibility(
    settings: Settings, project_id: str | None, transport: str | None
) -> BrowserVisibility:
    """An upload into an existing project is the measured ``image i2i --ref`` upload (#1554);
    creating a project goes through Flow's UI, which stays headed."""
    if project_id is None:
        return client_visibility(settings)
    return ui_surface_visibility(settings, "image i2i --ref", transport=transport)


async def _run_upload(
    *,
    profile_name: str,
    profile_dir: Path,
    image_path: Path,
    project_id: str | None = None,
    transport: str | None = None,
    collection: str | None = None,
    as_json: bool = False,
    quiet: bool = False,
) -> dict[str, Any]:
    """Upload, catalog, settle the out-of-sync flag and file into ``collection``.

    ``quiet`` prints nothing and only returns the result, for the MCP tool.
    """
    silent = as_json or quiet
    settings = get_settings()
    data = await asyncio.to_thread(image_path.read_bytes)  # validated: at most 20 MB
    recorder = OperationRecorder.open(settings)
    try:
        async with FlowApiClient(
            profile_dir=profile_dir,
            visibility=_visibility(settings, project_id, transport),
            transport=transport,
            out_dir=settings.output_dir,
        ) as client:
            if project_id is None:
                if not silent:
                    console.print("  Creating project...")
                project = await client.create_project(title=_PROJECT_TITLE)
            else:
                project = ProjectInfo(project_id=project_id, title=_PROJECT_TITLE)
            if not silent:
                console.print(f"  Project: [dim]{project.project_id}[/dim]")
                console.print(f"  Uploading {image_path.name}...")
            with reported_on_failure(project.title_warnings()):  # #1820: the project exists
                asset = await _upload(client, project.project_id, image_path, data)
            # Inside the client: a close that hangs or raises must not hide a stored upload.
            _record(recorder, profile_name, profile_dir, project, asset, image_path, silent)
            collection_mirror.settle_reupload(
                settings.resolved_db_path(), profile_name, image_path, asset.name
            )
            extra = await _file_into_collection(
                client, project.project_id, asset.name, collection, profile_name
            )
            payload = _payload(asset, project, data) | extra
            if not quiet:
                _report(asset, project, payload, as_json=as_json)
            return payload
    finally:
        recorder.close()


async def _file_into_collection(
    client: FlowApiClient,
    project_id: str,
    media_id: str,
    collection: str | None,
    profile_name: str,
) -> dict[str, Any]:
    """Move the stored upload; a failure is reported beside the successful upload."""
    if not collection or not collection.strip():
        return {}
    try:
        res = await move_to_collection_service(
            project_id,
            [media_id],
            collection=collection,
            profile=profile_name,
            create_if_missing=True,
            client=client,
        )
    except Exception as exc:  # noqa: BLE001 - the upload itself succeeded
        log.warning("cli.image_upload.collection_move_failed", error=str(exc))
        return {"collection_move_error": str(exc)}
    if res.get("missing_ids"):
        return {"collection_move_error": "Flow did not report the upload as moved."}
    summary = {k: res.get(k) for k in ("collection_id", "collection_path", "moved_count")}
    summary |= {k: res[k] for k in ("listing_pending", "local_files") if res.get(k)}
    return {"collection": summary}


def _payload(asset: AssetInfo, project: ProjectInfo, data: bytes) -> dict[str, Any]:
    ext = extension_from_magic(data[:12]) or ""  # validated: always a known image
    title_warnings = project.title_warnings()  # #1804
    return {
        "status": "ok",
        "media_id": asset.name,
        "mime": "image/" + ext.lstrip(".").replace("jpg", "jpeg"),
        "bytes": len(data),
        "project_id": project.project_id,
        "display_name": asset.display_name,
        "width": asset.width or None,  # null when the header is unreadable
        "height": asset.height or None,
        **({"warnings": title_warnings} if title_warnings else {}),
    }


def _report(
    asset: AssetInfo, project: ProjectInfo, payload: dict[str, Any], *, as_json: bool
) -> None:
    if as_json:
        json_output.emit(payload)
        return
    # Render the id prominently: it is the load-bearing output.
    console.print(f"[bold green]Asset UUID:[/bold green] [bold]{asset.name}[/bold]")
    console.print(
        f"[dim]Dimensions:[/dim] {asset.width} x {asset.height}  "
        f"[dim]Project:[/dim] {project.project_id}",
    )
    if summary := payload.get("collection"):
        console.print(f"  Collection: {escape(str(summary['collection_path']))}")
    if error := payload.get("collection_move_error"):
        console.print(
            "[yellow]The image was uploaded, but not moved to the collection: "
            f"{escape(str(error))}[/yellow]"
        )
    print_result_warnings(console, project.title_warnings())


async def _upload(
    client: FlowApiClient, project_id: str, image_path: Path, data: bytes
) -> AssetInfo:
    """The in-place upload on flow.google.com, else the labs REST upload."""
    ref = await client.upload_reference_in_place(project_id, image_path)
    if ref is None:
        return await client.upload_image(project_id, image_path)
    width, height = image_dimensions(data) or (0, 0)  # maseQ's reply names no dimensions
    return AssetInfo(
        name=ref.name,
        project_id=project_id,
        workflow_id="",
        display_name=ref.display_name,
        width=width,
        height=height,
    )


def _record(
    recorder: OperationRecorder,
    profile_name: str,
    profile_dir: Path,
    project: ProjectInfo,
    asset: AssetInfo,
    image_path: Path,
    as_json: bool,
) -> None:
    """Catalog the upload: its caption is what a later ``--ref <id>`` finds in place.

    A catalog failure never fails the upload; the console line is skipped under ``--json``
    so stdout stays one JSON document."""
    try:
        recorder.record_upload_image(
            profile_name=profile_name,
            profile_dir=profile_dir,
            project=project,
            asset=asset,
            image_path=image_path,
        )
    except DataStoreError as exc:
        log.warning(
            "data.persistence_failed_after_success",
            error_class=type(exc).__name__,
            detail=exc.detail or str(exc),
            route=exc.route,
            flow_media_id=asset.name,
            local_path=str(image_path),
        )
        if not as_json:
            console.print(
                "[yellow]The image was uploaded, but local history was not updated.[/yellow]"
            )
