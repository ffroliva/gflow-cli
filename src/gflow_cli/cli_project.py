"""`gflow project` subcommand group — project lifecycle & dual-side title sync."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import click
import structlog
from rich.console import Console
from rich.markup import escape

from gflow_cli import json_output
from gflow_cli._cli_helpers import (
    _direct_transport,  # pyright: ignore[reportPrivateUsage]
    _make_provider_dir,
    _resolve_profile,
    _validate_project_id,
    output_format_option,
    print_result_warnings,
    reported_on_failure,
    run_with_handlers,
    spends_credits,
)
from gflow_cli.api import flow_wire, routes
from gflow_cli.api.client import (
    FlowApiClient,
    _default_project_title,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.api.flow_wire import WireReadUnavailable
from gflow_cli.cli_data import _db_path, _emit_projects_table
from gflow_cli.config import get_settings
from gflow_cli.data.models import ProjectRecord
from gflow_cli.data.queries import list_projects
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.display_names import check_name
from gflow_cli.profile_store import account_locale_for

if TYPE_CHECKING:
    from pathlib import Path

    from gflow_cli.api.dto import ProjectInfo

#: ``route`` in ``project create --json``: no browser started, or Flow's own page/session.
ROUTE_DIRECT, ROUTE_BROWSER = "direct", "browser"

console = Console()
logger = structlog.get_logger(__name__)


@click.group()
def project() -> None:
    """Manage Google Flow projects."""


@spends_credits(False)
@project.command("list")
@click.option("--profile", default=None, help="Profile name to filter projects by.")
@click.option(
    "--limit", default=50, show_default=True, type=int, help="Maximum projects to return."
)
@output_format_option()
def list_subcommand(profile: str | None, limit: int, output_format: str, as_json: bool) -> None:
    """List Flow projects recorded in the local catalog."""
    db_path = _db_path()
    resolved_profile = _resolve_profile(profile) if profile else None
    rows = list_projects(
        db_path=db_path,
        profile=resolved_profile,
        limit=limit,
        offset=0,
    )
    if output_format == "json":
        json_output.emit(
            {
                "status": "ok",
                "projects": [
                    {
                        "project_id": r.project_id,
                        "title": r.title,
                        "profile": r.profile,
                        "created_at": r.created_at.isoformat(),
                        "image_count": r.image_count,
                        "video_count": r.video_count,
                        # #587: account-correct, from the locale cached per
                        # profile. Unknown locale => bare URL, never a guessed
                        # `en` — that guess was the original defect (#580).
                        "url": routes.project_editor_url_or_none(
                            account_locale_for(r.profile), r.project_id
                        ),
                    }
                    for r in rows
                ],
                "total": len(rows),
            }
        )
    elif output_format == "id":
        for r in rows:
            click.echo(r.project_id)
    else:
        _emit_projects_table(rows)


@spends_credits(False)
@project.command("show")
@click.argument("project_id", callback=_validate_project_id)
@click.option("--profile", default=None, help="Profile name.")
@output_format_option()
def show_subcommand(
    project_id: str, profile: str | None, output_format: str, as_json: bool
) -> None:
    """Show details of a recorded project by project ID."""
    db_path = _db_path()
    resolved_profile = _resolve_profile(profile) if profile else None
    repo = DataRepository(DataStore.open(db_path))
    record = repo.get_project(resolved_profile, project_id)
    if record is None:
        if output_format == "json":
            json_output.emit(
                {
                    "status": "error",
                    "error": {
                        "title": "Project Not Found",
                        "detail": f"No project found with ID {project_id!r}",
                        "status": 404,
                    },
                }
            )
            raise SystemExit(1)
        elif output_format == "id":
            click.echo(f"Project not found: {project_id}", err=True)
            raise SystemExit(1)
        console.print(f"[yellow]Project not found:[/yellow] {project_id}")
        raise SystemExit(1)

    url = routes.project_editor_url_or_none(
        account_locale_for(record.profile_name), record.flow_project_id
    )
    if output_format == "json":
        json_output.emit(
            {
                "status": "ok",
                "project": {
                    "id": record.id,
                    "flow_project_id": record.flow_project_id,
                    "title": record.title,
                    "profile": record.profile_name,
                    "source": record.source,
                    "created_at": record.created_at,
                    "url": url,
                },
            }
        )
    elif output_format == "id":
        click.echo(record.flow_project_id)
    else:
        console.print(f"[bold]Project ID:[/bold] {record.flow_project_id}")
        console.print(f"[bold]Title:[/bold] {record.title or '<unnamed>'}")
        console.print(f"[bold]Profile:[/bold] {record.profile_name}")
        console.print(f"[bold]Source:[/bold] {record.source}")
        if record.created_at:
            console.print(f"[bold]Created:[/bold] {record.created_at}")
        if url:
            # soft_wrap: without it Rich folds the URL at the terminal width,
            # leaving a dangling "URL:" label and a link broken for copy-paste
            # and for `| grep URL`.
            console.print(f"[bold]URL:[/bold] {url}", soft_wrap=True)


async def _direct_create(provider_dir: Path, title: str | None) -> ProjectInfo | None:
    """The direct tier (#1798): ``None`` when it is off or Flow created nothing.

    Runs before any browser opens, because a running browser locks the cookie store. A
    reply lost after the send propagates: a browser create then could make a second project.
    """
    settings = get_settings()
    if (
        not settings.wire_writes
        or settings.flow_host == "labs.google"
        or not _direct_transport(settings.transport)  # the kill switch pins the UI route
    ):
        return None
    try:
        return await flow_wire.direct_create_project(
            provider_dir, title or _default_project_title(), settings=settings
        )
    except WireReadUnavailable as exc:
        logger.info("project.create_wire_fallback", reason=exc.reason.value)
        return None


async def _browser_create(provider_dir: Path, title: str | None) -> ProjectInfo:
    async with FlowApiClient(profile_dir=provider_dir) as client:
        return await client.create_project(title=title)


async def _run_create_project(
    profile_name: str,
    provider_dir: Path,
    title: str | None,
) -> tuple[ProjectInfo, str]:
    """Create the project, catalog it, and return it with the route that created it."""
    info, route = await _direct_create(provider_dir, title), ROUTE_DIRECT
    if info is None:
        info, route = await _browser_create(provider_dir, title), ROUTE_BROWSER
    with reported_on_failure(info.title_warnings()):  # Flow's create already happened
        repo = DataRepository(DataStore.open(_db_path()))
        repo.upsert_profile(profile_name, provider_dir)
        rec = ProjectRecord(
            id=str(uuid.uuid4()),
            profile_name=profile_name,
            flow_project_id=info.project_id,
            title=info.title,
            source="gflow-cli",
        )
        repo.upsert_project(rec)
    return info, route


@spends_credits(False)
@project.command("create")
@click.option("--name", "--title", "--project-name", "title", default=None, help="Project title.")
@click.option("--profile", default=None, help="Profile name.")
@output_format_option()
def create_subcommand(
    title: str | None, profile: str | None, output_format: str, as_json: bool
) -> None:
    """Create a fresh Flow project and report its saved title."""
    if title is not None:
        title = check_name(title, field="title")
    profile_name = _resolve_profile(profile)
    provider_dir = _make_provider_dir(profile_name)

    async def _act() -> None:
        info, route = await _run_create_project(profile_name, provider_dir, title)
        project_id, project_title, title_warnings = (
            info.project_id,
            info.title,
            info.title_warnings(),
        )
        if output_format == "json":
            json_output.emit(
                {
                    "status": "ok",
                    "project_id": project_id,
                    "title": project_title,
                    "profile": profile_name,
                    "route": route,
                    **({"warnings": title_warnings} if title_warnings else {}),
                }
            )
        elif output_format == "id":
            click.echo(project_id)
            print_result_warnings(Console(stderr=True), title_warnings)  # stdout stays the id
        else:
            console.print(
                f"[green]Project created:[/green] [bold]{project_id}[/bold] "
                f"(title: {escape(project_title)})"
            )
            print_result_warnings(console, title_warnings)

    run_with_handlers(
        _act,
        cli_command="project create",
        as_json=as_json,
        output_format=output_format,
    )


async def _run_rename_project(
    profile_name: str,
    provider_dir: Path,
    project_id: str,
    new_title: str,
) -> ProjectInfo:
    """Rename the project and catalog the title Flow saved, which may not be ``new_title``."""
    async with FlowApiClient(profile_dir=provider_dir) as client:
        renamed = await client.rename_project(project_id, new_title)
        with reported_on_failure(renamed.title_warnings()):  # Flow's rename already happened
            repo = DataRepository(DataStore.open(_db_path()))
            repo.upsert_profile(profile_name, provider_dir)
            repo.update_project_title(profile_name, project_id, renamed.title)
        return renamed


@spends_credits(False)
@project.command("rename")
@click.argument("project_id", callback=_validate_project_id)
@click.argument("new_title")
@click.option("--profile", default=None, help="Profile name.")
@output_format_option()
def rename_subcommand(
    project_id: str, new_title: str, profile: str | None, output_format: str, as_json: bool
) -> None:
    """Rename a Flow project with dual-side title synchronization."""
    new_title = check_name(new_title, field="new_title")
    profile_name = _resolve_profile(profile)
    provider_dir = _make_provider_dir(profile_name)

    async def _act() -> None:
        renamed = await _run_rename_project(profile_name, provider_dir, project_id, new_title)
        title_warnings = renamed.title_warnings()
        if output_format == "json":
            json_output.emit(
                {
                    "status": "ok",
                    "project_id": project_id,
                    "title": renamed.title,
                    "profile": profile_name,
                    **({"warnings": title_warnings} if title_warnings else {}),
                }
            )
        elif output_format == "id":
            click.echo(project_id)
            print_result_warnings(Console(stderr=True), title_warnings)  # stdout stays the id
        else:
            console.print(
                f"[green]Renamed project[/green] [bold]{project_id}[/bold] "
                f"to '[bold]{escape(renamed.title)}[/bold]'"
            )
            print_result_warnings(console, title_warnings)

    run_with_handlers(
        _act,
        cli_command="project rename",
        as_json=as_json,
        output_format=output_format,
    )
