from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
import re
import sys
from copy import copy
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import click
from rich.console import Console
from rich.markup import escape
from rich.style import Style
from rich.table import Table
from rich.text import Text

from gflow_cli import json_output, paths, profile_store
from gflow_cli._cli_helpers import (
    OutputFormat,
    forgive_console_encoding,
    out_file_option,
    output_format_option,
    run_with_handlers,
    safe_path_text,
    spends_credits,
)
from gflow_cli.api import routes
from gflow_cli.config import LogLevel, get_settings
from gflow_cli.data.queries import (
    ImageRow,
    OperationErrorRow,
    ProfileRow,
    ProjectRow,
    VideoRow,
    export_errors,
    get_prompt_history,
    list_errors,
    list_images,
    list_profiles,
    list_projects,
    list_videos,
    usage_stats,
)
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.errors import (
    AuthExpiredError,
    DataStoreError,
    GFlowError,
    SyncPartialError,
    WireFormatError,
)
from gflow_cli.observability import resolves_to_json

# run_sync is bound in THIS module's namespace so tests can monkeypatch
# ``gflow_cli.cli_data.run_sync`` (same pattern as ``cli_doctor.run_all``).
from gflow_cli.services.catalog_sync import (
    ensure_prompts_stored,
    parse_project_contents,
    run_sync,
)
from gflow_cli.services.image_usage import collect_image_usage
from gflow_cli.services.media_recovery import (
    _ROUTE_DATA_MEDIA as _ROUTE_DATA_MEDIA,
)
from gflow_cli.services.media_recovery import (
    MediaCheck,
    check_media,
    describe_media,
    download_media,
    resolve_asset,
)
from gflow_cli.services.project_title_sync import (
    CONTENTS_ROUTE,
    MAX_TITLE_PAGES,
    TitleSyncSummary,
    read_project_contents_from_flow,
    sync_titles_from_flow,
)
from gflow_cli.services.project_title_sync import (
    ROUTE as TITLE_SYNC_ROUTE,
)
from gflow_cli.telemetry import CANONICAL_PATH_ATTR

console = Console()

__all__ = [
    "_db_path",
    "_emit_projects_table",
    "_guard",
]

# ---------------------------------------------------------------------------
# Helpers for `gflow data list` output
# ---------------------------------------------------------------------------


def _db_path() -> Path:
    """Resolve the catalog DB path: ``GFLOW_CLI_DB_PATH`` env first, then
    the canonical resolver used by the rest of the codebase.

    The env-var check is direct (not via ``Settings``) so test
    ``monkeypatch.setenv`` calls take effect even when ``get_settings()`` is
    already cached.  When the env var is absent, delegates to
    ``paths.database_path(home)`` via ``Settings.resolved_db_path`` — the
    SAME resolver as ``data media`` and the recorder, so all subcommands
    agree on the path.  The prior platformdirs lookup here used the wrong
    appauthor + filename and resolved to a non-existent path on Windows
    (``AppData\\Local\\gflow-cli\\gflow-cli\\data.db`` vs the real
    ``AppData\\Local\\ffroliva\\gflow-cli\\gflow.db``).
    """
    if env := paths.env_db_path():
        return env
    return get_settings().resolved_db_path()


def _truncate(s: str | None, n: int = 40) -> str:
    if s is None:
        return ""
    return s if len(s) <= n else s[: n - 1] + "…"


def _row_json(row: Any) -> str:
    """Serialize a frozen catalog row to one JSON line (datetimes → ISO, Paths → str)."""
    d = dataclasses.asdict(row)
    for k, v in d.items():
        if isinstance(v, datetime):
            d[k] = v.isoformat()
        elif isinstance(v, Path):
            d[k] = str(v)
    return json.dumps(d)


def _emit_jsonl(rows: list[Any]) -> None:
    for row in rows:
        click.echo(_row_json(row))


def _emit_projects_table(rows: list[ProjectRow]) -> None:
    tbl = Table(show_header=True, header_style="bold")
    for col in ("PROJECT_ID", "TITLE", "PROFILE", "CREATED", "IMG", "VID"):
        tbl.add_column(col)
    for r in rows:
        # #587: the id links to the account-correct editor URL. Costs no column
        # width and degrades to plain text without OSC-8.
        # `Style(link=url)`, never markup and never a style STRING. Both are
        # parsed: "[link=...]" ends at the first "]" in the URL (MarkupError), and
        # "link {url}" ends at the first space, letting the rest of an id become
        # style tokens — an id like "x https://evil" then renders this project's
        # name pointing somewhere else entirely. A Style object parses nothing.
        url = routes.project_editor_url_or_none(
            profile_store.account_locale_for(r.profile), r.project_id
        )
        tbl.add_row(
            Text(r.project_id, style=Style(link=url) if url else ""),
            _truncate(r.title),
            r.profile,
            r.created_at.strftime("%Y-%m-%d %H:%M"),
            str(r.image_count),
            str(r.video_count),
        )
    Console().print(tbl)


def _emit_images_table(rows: list[ImageRow]) -> None:
    tbl = Table(show_header=True, header_style="bold")
    for col in (
        "MEDIA_ID",
        "PROFILE",
        "PROJECT_ID",
        "PROMPT",
        "ASPECT",
        "MODEL",
        "CREATED",
        "COPIES",
        "LOCAL_PATH",
        "OUT_OF_SYNC",
    ):
        tbl.add_column(col)
    for r in rows:
        tbl.add_row(
            r.media_id,
            r.profile,
            r.project_id,
            _truncate(r.prompt),
            r.aspect,
            r.model,
            r.created_at.strftime("%Y-%m-%d %H:%M"),
            str(r.copy_count),
            r.local_path or "",
            (r.out_of_sync_at or "")[:10],
        )
    Console().print(tbl)


def _emit_videos_table(rows: list[VideoRow]) -> None:
    tbl = Table(show_header=True, header_style="bold")
    for col in (
        "MEDIA_ID",
        "PROFILE",
        "PROJECT_ID",
        "PROMPT",
        "ASPECT",
        "MODEL",
        "DURATION",
        "CREATED",
        "STATUS",
        "COPIES",
        "LOCAL_PATH",
        "OUT_OF_SYNC",
    ):
        tbl.add_column(col)
    for r in rows:
        tbl.add_row(
            r.media_id,
            r.profile,
            r.project_id,
            _truncate(r.prompt),
            r.aspect,
            r.model,
            f"{r.duration:g}s" if r.duration is not None else "",
            r.created_at.strftime("%Y-%m-%d %H:%M"),
            escape(r.status or ""),
            str(r.copy_count),
            r.local_path or "",
            (r.out_of_sync_at or "")[:10],
        )
    Console().print(tbl)


def _emit_errors_table(rows: list[OperationErrorRow]) -> None:
    tbl = Table(show_header=True, header_style="bold")
    for col in ("STARTED", "COMMAND", "MODE", "MODEL", "PROFILE", "ERROR_TYPE", "ERROR_DETAIL"):
        tbl.add_column(col)
    for r in rows:
        # Every column comes from the persisted DB, not live enums — escape
        # them all so bracketed content can't be parsed as Rich markup.
        tbl.add_row(
            r.started_at.strftime("%Y-%m-%d %H:%M"),
            escape(r.command or ""),
            escape(r.mode),
            escape(r.model or ""),
            escape(r.profile),
            escape(r.error_type or ""),
            escape(_truncate(r.error_detail)),
        )
    Console().print(tbl)


def _emit_profiles_table(rows: list[ProfileRow]) -> None:
    tbl = Table(show_header=True, header_style="bold")
    for col in ("PROFILE_NAME", "LAST_USED", "PROJECTS", "IMAGES", "VIDEOS"):
        tbl.add_column(col)
    for r in rows:
        tbl.add_row(
            r.profile_name,
            r.last_used_at.strftime("%Y-%m-%d %H:%M"),
            str(r.project_count),
            str(r.image_count),
            str(r.video_count),
        )
    Console().print(tbl)


def _emit(
    rows: list[Any],
    as_json: bool,
    table_fn: Any,
    empty_msg: str,
    output_format: str = OutputFormat.TABLE.value,
    id_attr: str | None = None,
) -> None:
    if not rows:
        if not as_json and output_format != OutputFormat.ID.value and sys.stdout.isatty():
            click.echo(empty_msg)
        return
    if output_format == OutputFormat.ID.value:
        if id_attr is not None:
            for r in rows:
                val = getattr(r, id_attr, None)
                if val is not None:
                    click.echo(val)
        return
    ctx = click.get_current_context(silent=True)
    explicit_table = (
        ctx is not None
        and ctx.get_parameter_source("output_format") == click.core.ParameterSource.COMMANDLINE
        and output_format == OutputFormat.TABLE.value
    )
    if as_json or output_format == OutputFormat.JSON.value:
        _emit_jsonl(rows)
    elif explicit_table or sys.stdout.isatty():
        table_fn(rows)
    else:
        _emit_jsonl(rows)


def _guard(fn: Any) -> Any:
    """Decorator: map DataStoreError → exit 16."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except DataStoreError as exc:
            click.echo(f"Data store error: {exc}", err=True)
            raise click.exceptions.Exit(16) from None

    return wrapper


# Shared option factories
_PROFILE_OPT = click.option("--profile", default=None, help="Filter by profile name.")
_LIMIT_OPT = click.option(
    "--limit",
    type=click.IntRange(1, 1000),
    default=20,
    show_default=True,
    help="Maximum number of rows to return.",
)
_OFFSET_OPT = click.option(
    "--offset",
    type=click.IntRange(0),
    default=0,
    show_default=True,
    help="Number of rows to skip (pagination).",
)
_FORMAT_OPT = output_format_option(help="Output format (json|table|id).")


@click.group()
def data() -> None:
    """Read and reconcile local gflow media history."""


def _catalog_alias(command: click.Command, name: str, canonical: str) -> click.Command:
    """Give an existing command its own name and help while sharing its callback."""
    alias = copy(command)
    alias.name = name
    # Click temporarily appends its generated --help option to this list.
    alias.params = command.params.copy()
    alias.epilog = f"Alias for `gflow {canonical}`."
    setattr(alias, CANONICAL_PATH_ATTR, canonical)
    if isinstance(alias, click.Group):
        alias.commands = {
            child: _catalog_alias(cmd, child, f"{canonical} {child}")
            for child, cmd in alias.commands.items()
        }
    return alias


def register_catalog_aliases(root: click.Group) -> None:
    generations = click.Group("generations", help="Aliases for the gflow data catalog commands.")
    generations.add_command(_catalog_alias(list_group, "list", "data list"))
    generations.add_command(_catalog_alias(media, "show", "data media"))
    generations.add_command(_catalog_alias(prune_cmd, "purge", "data prune"))
    root.add_command(generations)
    root.add_command(_catalog_alias(download, "download", "data download"))


@spends_credits(False)
@data.command("media")
@click.argument("media_id")
@click.option(
    "--profile",
    default=None,
    help="Scope the lookup to a specific profile. Default: search all profiles.",
)
@click.option("--check", is_flag=True, help="Read Flow's generation status without downloading.")
@output_format_option(allow_id=False, help="Output format (json|table).")
def media(media_id: str, profile: str | None, check: bool, as_json: bool) -> None:
    """Show local metadata for a media asset by its Flow media ID.

    Includes the original prompt, the prompt sent to Flow and each --tool step.

    Without ``--profile`` the lookup spans every profile in the catalog —
    matching the cross-profile default of ``gflow data list``. Pass
    ``--profile NAME`` to disambiguate the rare case where the same Flow
    media ID exists under multiple profiles.
    """
    run_with_handlers(
        lambda: _run_media(profile=profile, media_id=media_id, check=check, as_json=as_json),
        cli_command="data media",
        as_json=as_json,
    )


def _print_media_check(result: MediaCheck, *, as_json: bool) -> None:
    if as_json:
        click.echo(json.dumps(result.as_dict()))
        return
    table = Table(title="gflow data media check")
    table.add_column("field")
    table.add_column("value", overflow="fold")
    for key, value in result.as_dict().items():
        table.add_row(key, json.dumps(value) if isinstance(value, list) else str(value or ""))
    console.print(table)


async def _run_media(
    *, profile: str | None, media_id: str, check: bool = False, as_json: bool = False
) -> None:
    """Resolve ``media_id`` to its catalog row.

    When *profile* is given, the lookup is scoped to that profile (existing
    behaviour for explicit ``--profile``). When *profile* is ``None`` (the
    new default), every profile in the catalog is searched. Multiple matches
    across profiles raise a typed ``DataStoreError`` with a clear
    disambiguation hint. Closes #87.
    """
    import asyncio

    if check:
        _print_media_check(await check_media(media_id=media_id, profile=profile), as_json=as_json)
        return
    if as_json:
        record = await asyncio.to_thread(
            describe_media, media_id=media_id, profile=profile, route=_ROUTE_DATA_MEDIA
        )
        click.echo(json.dumps(record))
        return
    asset = await asyncio.to_thread(
        resolve_asset, media_id, profile=profile, route=_ROUTE_DATA_MEDIA
    )
    history = await asyncio.to_thread(
        get_prompt_history, db_path=_db_path(), profile_name=asset.profile_name, media_id=media_id
    )

    forgive_console_encoding()  # the prompt is free text
    table = Table(title="gflow data media")
    table.add_column("field")
    table.add_column("value", overflow="fold")
    table.add_row("profile", asset.profile_name)
    table.add_row("media_id", asset.flow_media_id)
    table.add_row("project_id", asset.flow_project_id or "")
    table.add_row("kind", asset.kind.value)
    table.add_row("prompt", escape(history["prompt"] or ""))
    if history["tools"]:
        table.add_row("submitted_prompt", escape(history["submitted_prompt"] or ""))
    for idx, step in enumerate(history["tools"], start=1):
        text = f"{step.get('name')} ({step.get('outcome')}) {step['text'] or ''}"
        table.add_row(f"tool_{idx}", escape(text.rstrip()))
    for idx, local_file in enumerate(asset.local_files, start=1):
        if local_file.path is not None:
            table.add_row(f"local_path_{idx}", safe_path_text(local_file.path))
        else:
            table.add_row(f"cloud_uri_{idx}", local_file.cloud_uri or "")
    if history.get("out_of_sync_at"):
        table.add_row("out_of_sync", f"gone from Flow, still local ({history['out_of_sync_at']})")
    console.print(table)


@spends_credits(False)
@data.command("download")
@click.argument("media_id")
@click.option(
    "--out",
    "out_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory to write the file into. Default: $GFLOW_CLI_OUTPUT_DIR.",
)
@click.option(
    "--profile",
    default=None,
    help="Scope the lookup to a specific profile. Default: search all profiles.",
)
@output_format_option(help="Output format (json|table|id).")
def download(
    media_id: str,
    out_dir: Path | None,
    profile: str | None,
    as_json: bool,
    output_format: str = "table",
) -> None:
    """Fetch an already-generated video from Flow by its media ID.

    For a generation that finished and was billed but whose download failed, which leaves
    the clip in the project and `local_path: null` in the catalog. Recovering it costs
    nothing; the generation was already paid for.

    Opens the clip's own route, takes the signed URL Flow reports for it, and verifies
    the bytes against the size Flow records before writing. Also writes the
    `local_files` row, so `gflow data list videos` stops showing `copy_count: 0`.

    Video only. The signed URL comes from a record Flow emits when a clip's own route
    loads; an image's route does not carry one, so an image media ID is refused
    immediately with exit 11 rather than opening a browser. See issue #877.
    """
    run_with_handlers(
        lambda: _run_download(
            media_id=media_id,
            out_dir=out_dir,
            profile=profile,
            as_json=as_json,
            output_format=output_format,
        ),
        cli_command="data download",
        as_json=as_json,
        output_format=output_format,
    )


async def _run_download(
    *,
    media_id: str,
    out_dir: Path | None,
    profile: str | None,
    as_json: bool,
    output_format: str = "table",
) -> None:
    result = await download_media(media_id=media_id, profile=profile, out_dir=out_dir)
    if output_format == OutputFormat.ID.value:
        click.echo(result.media_id)
        return
    if as_json or output_format == OutputFormat.JSON.value:
        click.echo(
            json.dumps(
                {
                    "media_id": result.media_id,
                    "workflow_id": result.workflow_id,
                    "profile": result.profile_name,
                    "project_id": result.project_id,
                    "path": str(result.path),
                    "bytes": result.bytes,
                }
            )
        )
        return
    table = Table(title="gflow data download")
    table.add_column("field")
    table.add_column("value", overflow="fold")
    table.add_row("media_id", result.media_id)
    table.add_row("profile", result.profile_name)
    table.add_row("project_id", result.project_id)
    table.add_row("path", safe_path_text(result.path))
    table.add_row("bytes", str(result.bytes))
    console.print(table)


# ---------------------------------------------------------------------------
# `gflow data list` subgroup
# ---------------------------------------------------------------------------


@data.group(name="list")
def list_group() -> None:
    """List entries from the catalog."""


@spends_credits(False)
@list_group.command(name="projects")
@_PROFILE_OPT
@_LIMIT_OPT
@_OFFSET_OPT
@_FORMAT_OPT
@_guard
def list_projects_cmd(
    profile: str | None,
    limit: int,
    offset: int,
    as_json: bool,
    output_format: str = "table",
) -> None:
    """List projects newest-first."""
    rows = list_projects(db_path=_db_path(), profile=profile, limit=limit, offset=offset)
    _emit(
        rows,
        as_json,
        _emit_projects_table,
        "No projects recorded.",
        output_format=output_format,
        id_attr="project_id",
    )


_ALL_COPIES_OPT = click.option(
    "--all-copies",
    "all_copies",
    is_flag=True,
    help="Show one row per local file instead of one row per asset.",
)


@spends_credits(False)
@list_group.command(name="images")
@_PROFILE_OPT
@_LIMIT_OPT
@_OFFSET_OPT
@_FORMAT_OPT
@_ALL_COPIES_OPT
@_guard
def list_images_cmd(
    profile: str | None,
    limit: int,
    offset: int,
    as_json: bool,
    all_copies: bool,
    output_format: str = "table",
) -> None:
    """List images newest-first.

    By default shows one row per asset with a copy-count.  Use --all-copies to
    see every local path separately.
    """
    rows = list_images(
        db_path=_db_path(),
        profile=profile,
        limit=limit,
        offset=offset,
        all_copies=all_copies,
    )
    _emit(
        rows,
        as_json,
        _emit_images_table,
        "No images recorded.",
        output_format=output_format,
        id_attr="media_id",
    )


@spends_credits(False)
@list_group.command(name="videos")
@_PROFILE_OPT
@_LIMIT_OPT
@_OFFSET_OPT
@_FORMAT_OPT
@_ALL_COPIES_OPT
@_guard
def list_videos_cmd(
    profile: str | None,
    limit: int,
    offset: int,
    as_json: bool,
    all_copies: bool,
    output_format: str = "table",
) -> None:
    """List videos newest-first.

    By default shows one row per asset with a copy-count.  Use --all-copies to
    see every local path separately.
    """
    rows = list_videos(
        db_path=_db_path(),
        profile=profile,
        limit=limit,
        offset=offset,
        all_copies=all_copies,
    )
    _emit(
        rows,
        as_json,
        _emit_videos_table,
        "No videos recorded.",
        output_format=output_format,
        id_attr="media_id",
    )


@spends_credits(False)
@list_group.command(name="errors")
@_PROFILE_OPT
@_LIMIT_OPT
@_OFFSET_OPT
@_FORMAT_OPT
@_guard
def list_errors_cmd(
    profile: str | None,
    limit: int,
    offset: int,
    as_json: bool,
    output_format: str = "table",
) -> None:
    """List failed generation operations newest-first (#341).

    Shows when each failure happened, which command/mode/model it hit, and the
    stable error_type (waf-rejection, content-policy, ...) plus redacted
    detail — the dataset for WAF-cadence and reliability analysis.
    """
    rows = list_errors(db_path=_db_path(), profile=profile, limit=limit, offset=offset)
    _emit(
        rows,
        as_json,
        _emit_errors_table,
        "No failed operations recorded.",
        output_format=output_format,
        id_attr="error_type",
    )


@spends_credits(False)
@list_group.command(name="profiles")
@_LIMIT_OPT
@_OFFSET_OPT
@_FORMAT_OPT
@_guard
def list_profiles_cmd(
    limit: int,
    offset: int,
    as_json: bool,
    output_format: str = "table",
) -> None:
    """List catalog-known profiles (not auth-known)."""
    rows = list_profiles(db_path=_db_path(), limit=limit, offset=offset)
    _emit(
        rows,
        as_json,
        _emit_profiles_table,
        "No profiles recorded.",
        output_format=output_format,
        id_attr="profile_name",
    )


# ---------------------------------------------------------------------------
# `gflow data stats` (#1164)
# ---------------------------------------------------------------------------


def collect_usage_stats(weeks: int, db_path: Path | None = None) -> dict[str, Any]:
    """Collect usage statistics over the last ``weeks`` weeks (#1164)."""
    from gflow_cli import telemetry

    # 1. Telemetry state
    state, switch = telemetry.state()
    upload_reason = telemetry.upload_disabled_reason()
    telemetry_info = {
        "state": state,
        "switch": switch,
        "upload": {
            "enabled": upload_reason is None,
            "reason": upload_reason,
        },
        "report": telemetry.build_report(telemetry.iso_week()),
    }

    # 2. Commands: null when off, or list sorted by n desc then command
    if telemetry_info["state"] == "off":
        commands = None
    else:
        counters = telemetry.read_counters(weeks=weeks)
        totals: dict[tuple[str, str], int] = {}
        for c in counters:
            if c.kind == "command":
                pair = (c.surface, c.key)
                totals[pair] = totals.get(pair, 0) + c.n
        sorted_items = sorted(totals.items(), key=lambda item: (-item[1], item[0][1]))
        commands = [
            {"surface": surface, "command": cmd, "n": count}
            for (surface, cmd), count in sorted_items
        ]

    # 3. Generations: from catalog usage_stats
    target_db = db_path if db_path is not None else _db_path()
    gen_rows = usage_stats(db_path=target_db, weeks=weeks)
    generations = [
        {
            "command": r.command,
            "model": r.model,
            "status": r.status,
            "month": r.month,
            "n": r.n,
        }
        for r in gen_rows
    ]

    return {
        "weeks": weeks,
        "commands": commands,
        "generations": generations,
        "telemetry": telemetry_info,
    }


def _emit_stats(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        click.echo(json.dumps(payload))
        return

    commands = payload["commands"]
    generations = payload["generations"]
    telemetry_info = payload["telemetry"]
    state = telemetry_info["state"]
    switch = telemetry_info["switch"]

    if state == "on" and (not commands) and (not generations):
        click.echo("No usage recorded.")
        return

    if state == "off":
        click.echo(f"Usage counters are off ({switch}).")
    elif commands:
        tbl = Table(title="Top Commands", show_header=True, header_style="bold")
        tbl.add_column("SURFACE")
        tbl.add_column("COMMAND")
        tbl.add_column("N", justify="right")
        for c in commands:
            tbl.add_row(c["surface"], c["command"], str(c["n"]))
        Console().print(tbl)
    else:
        click.echo("No commands recorded.")

    if generations:
        tbl = Table(title="Generations", show_header=True, header_style="bold")
        tbl.add_column("COMMAND")
        tbl.add_column("MODEL")
        tbl.add_column("STATUS")
        tbl.add_column("MONTH")
        tbl.add_column("N", justify="right")
        for g in generations:
            tbl.add_row(
                escape(g["command"]),
                escape(g["model"] or ""),
                escape(g["status"]),
                escape(g["month"]),
                str(g["n"]),
            )
        Console().print(tbl)
    elif state != "off" or commands:
        click.echo("No generations recorded.")

    if state == "on":
        click.echo("Usage counters are on.")


@spends_credits(False)
@data.command("stats")
@click.option(
    "--weeks",
    type=click.IntRange(1, 53),
    default=12,
    show_default=True,
    help="Number of weeks to summarize (1..53).",
)
@output_format_option(allow_id=False, help="Output format (json|table).")
@_guard
def stats_cmd(weeks: int, as_json: bool, output_format: str = "table") -> None:
    """Summarize local usage from counters and catalog (#1164)."""
    payload = collect_usage_stats(weeks=weeks)
    _emit_stats(payload, as_json or output_format == OutputFormat.JSON.value)


# ---------------------------------------------------------------------------
# `gflow data usage`
# ---------------------------------------------------------------------------


def _emit_image_usage(windows: list[dict[str, Any]]) -> None:
    if not windows:
        click.echo("No images generated in a current 24-hour window.")
        return
    table = Table("Profile", "Model pool", "Images", "First use (local)", "Resets (local, est.)")
    for w in windows:
        local = [
            datetime.fromisoformat(w[key]).astimezone().strftime("%Y-%m-%d %H:%M")
            for key in ("first_use", "resets_at")
        ]
        table.add_row(escape(w["profile"]), escape(w["pool"]), str(w["images"]), *local)
    Console().print(table)


@spends_credits(False)
@data.command("usage")
@_PROFILE_OPT
@output_format_option(allow_id=False, help="Output format (json|table).")
@_guard
def usage_cmd(profile: str | None, as_json: bool, output_format: str = "table") -> None:
    """Count the images gflow generated per Flow daily limit, with the estimated reset."""
    payload = collect_image_usage(profile)
    if as_json or output_format == OutputFormat.JSON.value:
        click.echo(json.dumps(payload))
        return
    _emit_image_usage(payload["windows"])
    click.echo(payload["note"])


# ---------------------------------------------------------------------------
# `gflow data prune`
# ---------------------------------------------------------------------------


@spends_credits(False)
@data.command("prune")
@click.option("--dry-run", is_flag=True, help="Report dead rows without deleting them.")
@click.option("--profile", default=None, help="Limit scan to a specific profile.")
@_guard
def prune_cmd(dry_run: bool, profile: str | None) -> None:
    """Remove local_files rows whose paths no longer exist on disk.

    Useful after test runs that wrote files to temporary directories, or after
    manually deleting downloaded media.  Pass --dry-run to preview what would
    be removed.
    """
    db = _db_path()
    with DataStore.open(db) as store:
        rows = store.conn.execute(
            "SELECT id, path FROM local_files"
            " WHERE storage_provider IS NULL"
            " AND (:profile IS NULL OR profile_name = :profile)",
            {"profile": profile},
        ).fetchall()

        dead = [r for r in rows if not Path(str(r["path"])).exists()]

        if not dead:
            click.echo("No dead local_files rows found.")
            return

        if dry_run:
            for r in dead:
                click.echo(f"  [dead] {r['path']}")
            click.echo(f"{len(dead)} dead row(s) found. --dry-run: no changes made.")
            return

        dead_ids = [r["id"] for r in dead]
        # SQLite variable limit is usually 999; 500 is safe.
        chunk_size = 500
        pruned_count = 0
        with store.transaction(immediate=True):
            for i in range(0, len(dead_ids), chunk_size):
                chunk = dead_ids[i : i + chunk_size]
                placeholders = ",".join("?" * len(chunk))
                store.conn.execute(f"DELETE FROM local_files WHERE id IN ({placeholders})", chunk)  # noqa: S608 - constants and ? placeholders only, values stay bound
                pruned_count += len(chunk)

        click.echo(f"Pruned {pruned_count} dead local_files row(s).")


# ---------------------------------------------------------------------------
# `gflow data errors` — bounded retention + export for failed history (#345)
# ---------------------------------------------------------------------------


_AGE_RE = re.compile(r"^\s*(\d+)\s*([dhm])\s*$")
_AGE_UNITS = {"d": "days", "h": "hours", "m": "minutes"}
_OLDER_THAN_HELP = "Age like 90d / 24h / 30m (d=days, h=hours, m=minutes)."


def _parse_older_than(text: str) -> timedelta:
    """Parse a retention age like ``90d`` / ``24h`` / ``30m`` → ``timedelta``.

    Units: ``d`` days, ``h`` hours, ``m`` minutes; the value must be a positive
    integer. Raises ``click.BadParameter`` on anything else so deletion stays an
    explicit, unambiguous operator choice.
    """
    match = _AGE_RE.match(text)
    if match is None:
        raise click.BadParameter(
            f"Invalid age {text!r}. Use <number><unit> with unit d/h/m (e.g. 90d, 24h, 30m)."
        )
    value = int(match.group(1))
    if value <= 0:
        raise click.BadParameter(f"Age must be a positive number, got {text!r}.")
    return timedelta(**{_AGE_UNITS[match.group(2)]: value})


@data.group(name="errors")
def errors_group() -> None:
    """Maintain the failed-operation history: export (archive) and prune (#345)."""


@spends_credits(False)
@errors_group.command(name="export")
@_PROFILE_OPT
@click.option(
    "--older-than",
    "older_than",
    default=None,
    metavar="AGE",
    help=f"Only export failures older than this. {_OLDER_THAN_HELP} Default: all.",
)
@out_file_option("output", help="Write JSONL to this file. Default: stdout.")
@output_format_option(has_out_file=True, allow_id=False)
@_guard
def errors_export_cmd(
    profile: str | None,
    older_than: str | None,
    output: Path | None,
    as_json: bool = False,
    output_format: str = "json",
) -> None:
    """Export failed operations as JSONL — archive history before pruning (#345).

    Unbounded (no --limit): dumps every failure newest-first. Pair with
    ``gflow data errors prune`` to reclaim space after archiving.
    """
    delta = _parse_older_than(older_than) if older_than else None
    rows = export_errors(db_path=_db_path(), profile=profile, older_than=delta)
    if output is None:
        _emit_jsonl(rows)
        return
    with output.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(_row_json(row) + "\n")
    click.echo(f"Exported {len(rows)} failed operation(s) to {output}.")


@spends_credits(False)
@errors_group.command(name="prune")
@_PROFILE_OPT
@click.option(
    "--older-than",
    "older_than",
    required=True,
    metavar="AGE",
    help=f"Delete failures older than this (required). {_OLDER_THAN_HELP}",
)
@click.option("--dry-run", is_flag=True, help="Report what would be deleted without deleting.")
@_guard
def errors_prune_cmd(profile: str | None, older_than: str, dry_run: bool) -> None:
    """Delete failed operations older than AGE — explicit retention (#345).

    No automatic/background pruning: deletion is always a deliberate operator
    action. Archive first with ``gflow data errors export`` if you need the
    history for offline analysis. ``--older-than`` is required. A failed Gemini API
    operation that saved an image is kept.
    """
    delta = _parse_older_than(older_than)
    with DataStore.open(_db_path()) as store:
        count = DataRepository(store).prune_failed_operations(
            older_than=delta, profile=profile, dry_run=dry_run
        )
    if count == 0:
        click.echo("No failed operations older than the cutoff.")
    elif dry_run:
        click.echo(
            f"{count} failed operation(s) older than {older_than} would be deleted. "
            "--dry-run: no changes made."
        )
    else:
        click.echo(f"Pruned {count} failed operation(s) older than {older_than}.")


# ---------------------------------------------------------------------------
# `gflow data sync` — catalog name/presence reconciliation (#543)
# ---------------------------------------------------------------------------


def _logs_narrate_progress() -> bool:
    """True when the log stream itself narrates sync progress: TEXT logs (a stderr
    TTY under AUTO) at INFO or DEBUG, where the per-project ``sync.project_started``
    events show. Gates the human progress echo, so there is exactly one channel.
    Since #1041 the default level is WARNING, which hides those events."""
    settings = get_settings()
    return not resolves_to_json(settings.log_format) and settings.log_level in (
        LogLevel.DEBUG,
        LogLevel.INFO,
    )


def _sync_profile_name(profile: str | None) -> str:
    """Resolve the profile whose catalog rows to sync.

    Same precedence as ``_resolve_profile`` (flag > env > config default >
    single discovered profile) but falls back to ``"default"`` instead of
    exiting: sync reads the local catalog first, and an unknown profile just
    yields zero nameless rows. Auth is enforced lazily at the first remote
    fetch (``_ThreadSafeListingClient._ensure``).
    """
    if profile:
        return profile
    try:
        return profile_store.resolve_profile(None)
    except (profile_store.NoProfilesError, profile_store.NoDefaultProfileError):
        return "default"


class _ThreadSafeListingClient:
    """Lazy bridge from the sync ``run_sync`` loop to the async FlowApiClient.

    ``run_sync`` is synchronous and runs in a worker thread
    (``asyncio.to_thread``) while the event loop stays on the main thread;
    each ``fetch_project_listing`` call is marshalled back onto the loop with
    ``run_coroutine_threadsafe``. The client is constructed and entered
    LAZILY on the first fetch — so a monkeypatched ``run_sync`` (unit tests)
    or an empty work list never launches a browser. ``aclose`` exits the
    client if it was ever entered.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop, profile_name: str) -> None:
        self._loop = loop
        self._profile_name = profile_name
        self._client: Any = None

    async def _ensure(self) -> Any:
        if self._client is None:
            from gflow_cli._cli_helpers import _make_provider_dir
            from gflow_cli.api.client import FlowApiClient

            profile_dir = _make_provider_dir(self._profile_name)
            client = FlowApiClient(profile_dir=profile_dir)
            await client.__aenter__()
            self._client = client
        return self._client

    def fetch_project_listing(self, project_id: str) -> Any:
        """Sync facade called by ``run_sync`` from the worker thread."""

        async def _fetch() -> Any:
            client = await self._ensure()
            return await client.fetch_project_listing(project_id)

        return asyncio.run_coroutine_threadsafe(_fetch(), self._loop).result(timeout=60.0)

    async def aclose(self) -> None:
        if self._client is not None:
            client, self._client = self._client, None
            await client.__aexit__(None, None, None)


class _WireListingClient:
    """``run_sync``'s client on flow.google.com: each project's ``Zzl0ze`` frame, read directly
    with no browser (#1815) and marshalled onto the loop like :class:`_ThreadSafeListingClient`.
    """

    def __init__(
        self, loop: asyncio.AbstractEventLoop, profile_dir: Path, *, wire_reads: bool
    ) -> None:
        self._loop = loop
        self._profile_dir = profile_dir
        self._wire_reads = wire_reads

    def fetch_project_listing(self, project_id: str) -> Any:
        read = read_project_contents_from_flow(
            self._profile_dir, project_id, wire_reads=self._wire_reads
        )
        return asyncio.run_coroutine_threadsafe(read, self._loop).result(timeout=60.0)


def _echo_progress(event: str) -> None:
    """Human progress line ("[i/N] project <id>") on stderr — stdout stays
    reserved for the summary / --json payload (single-channel rule)."""
    click.echo(event, err=True)


def _echo_sync_summary(summary: Any, *, dry_run: bool) -> None:
    prefix = "Sync (dry-run)" if dry_run else "Sync"
    click.echo(
        f"{prefix}: {summary.projects_visited} project(s) visited, "
        f"{summary.names_written} name(s) written, "
        f"{summary.ghosts_marked} ghost(s) marked, "
        f"{summary.ghosts_cleared} ghost(s) cleared, "
        f"{summary.rows_still_nameless} still nameless, "
        f"{len(summary.failures)} failure(s)."
    )


def _sync_payload(summary: Any, *, dry_run: bool) -> dict[str, Any]:
    return {
        "status": "ok",
        "dry_run": dry_run,
        "projects_visited": summary.projects_visited,
        "names_written": summary.names_written,
        "ghosts_marked": summary.ghosts_marked,
        "ghosts_cleared": summary.ghosts_cleared,
        "rows_still_nameless": summary.rows_still_nameless,
        "downloaded_projects_unchecked": getattr(summary, "downloaded_unchecked", 0),
        "failures": [
            {"project_id": pid, "error": type(err).__name__} for pid, err in summary.failures
        ],
    }


def _serves_flow_google_com(settings: Any, profile_name: str) -> bool:
    """Route on the host Flow served (#1799), never on a property of the account.

    ``GFLOW_CLI_FLOW_HOST`` decides when it names a host; under ``auto`` the profile's last
    observed host does. With no observation the labs sync runs, exactly as before.
    """
    if settings.flow_host != "auto":
        return bool(settings.flow_host == "flow.google.com")
    observed = profile_store.observed_host_for(profile_name)
    return observed is not None and observed.host == "flow.google.com"


def _title_sync_warnings(summary: TitleSyncSummary) -> list[str]:
    if not summary.truncated:
        return []
    return [
        f"Flow's project listing was cut short (the {MAX_TITLE_PAGES}-page cap or a repeated "
        "page token); projects past that point were not synced."
    ]


async def _run_title_sync(
    *,
    settings: Any,
    profile_name: str,
    project_ids: tuple[str, ...],
    limit: int | None,
    since: datetime | None,
    max_projects: int,
    dry_run: bool,
    as_json: bool,
) -> None:
    """flow.google.com: project titles from ``UpteDb`` (#1799), then media captions and
    presence from each nameless project's ``Zzl0ze`` (#1815), both read with no browser."""
    from gflow_cli._cli_helpers import _make_provider_dir

    profile_dir = _make_provider_dir(profile_name)
    progress = None if as_json or _logs_narrate_progress() else _echo_progress
    with DataStore.open(_db_path()) as store:
        titles = await sync_titles_from_flow(  # module-global lookup: tests monkeypatch it
            profile_dir,
            DataRepository(store),
            profile_name,
            wire_reads=settings.wire_reads,
            project_ids=project_ids or None,
            dry_run=dry_run,
            on_progress=progress,
        )
    warnings = _title_sync_warnings(summary=titles)
    prefix = "Sync titles (dry-run)" if dry_run else "Sync titles"
    if not as_json:
        for warning in warnings:
            click.echo(f"Warning: {warning}", err=True)
        click.echo(
            f"{prefix}: {titles.projects_listed} project(s) listed in {titles.pages} page(s), "
            f"{titles.titles_written} title(s) written."
        )
    adapter = _WireListingClient(
        asyncio.get_running_loop(), profile_dir, wire_reads=settings.wire_reads
    )
    title_report = {
        "mode": "titles_and_media",
        "route": TITLE_SYNC_ROUTE,
        "media_route": CONTENTS_ROUTE,
        "projects_listed": titles.projects_listed,
        "pages": titles.pages,
        "titles_written": titles.titles_written,
        "truncated": titles.truncated,
    }
    db_path = _db_path()

    def _media_worker() -> Any:
        with DataStore.open(db_path) as store:  # opened in the worker thread (#543)
            return run_sync(  # module-global lookup — tests monkeypatch cli_data.run_sync
                adapter,
                DataRepository(store),
                settings,
                profile_name=profile_name,
                dry_run=dry_run,
                max_projects=max_projects,
                limit=limit,
                since=since,
                project_ids=project_ids or None,
                on_progress=progress,
                parse_listing=parse_project_contents,
            )

    try:
        media = await asyncio.to_thread(_media_worker)
    except GFlowError as exc:
        partial = getattr(exc, "summary", None)
        if partial is not None and not as_json:
            _echo_sync_summary(partial, dry_run=dry_run)
        # The titles (and any earlier projects) are already written: say so in the error.
        exc.sync_report = {  # type: ignore[attr-defined]
            **title_report,
            **(_served_media_counts(partial) if partial is not None else {}),
        }
        raise
    warnings += _media_sync_warnings(media)
    if as_json:
        json_output.emit(
            {
                **_sync_payload(media, dry_run=dry_run),
                **_served_media_counts(media),
                **title_report,
                "warnings": warnings,
            }
        )
        return
    for warning in _media_sync_warnings(media):
        click.echo(f"Warning: {warning}", err=True)
    _echo_sync_summary(media, dry_run=dry_run)


def _served_media_counts(summary: Any) -> dict[str, Any]:
    counts = _sync_payload(summary, dry_run=False)
    del counts["status"], counts["dry_run"]
    counts["projects_gone"] = getattr(summary, "projects_gone", 0)
    counts["incomplete_projects"] = getattr(summary, "incomplete_projects", 0)
    return counts


def _media_sync_warnings(summary: Any) -> list[str]:
    warnings: list[str] = []
    if gone := getattr(summary, "projects_gone", 0):
        warnings.append(
            f"{gone} project(s) were deleted in Flow and were skipped; their catalog rows are "
            "left as they are."
        )
    if incomplete := getattr(summary, "incomplete_projects", 0):
        warnings.append(
            f"{incomplete} project(s) returned a listing gflow cannot prove complete; their "
            "captions were written but no ghost marks were set."
        )
    if unchecked := getattr(summary, "downloaded_unchecked", 0):
        warnings.append(
            f"{unchecked} project(s) with downloaded files were not checked for deletions; "
            "raise --max-projects or --limit to include them."
        )
    return warnings


async def _run_data_sync(
    *,
    profile: str | None,
    project_ids: tuple[str, ...],
    limit: int | None,
    since: datetime | None,
    max_projects: int,
    dry_run: bool,
    as_json: bool,
) -> None:
    settings = get_settings()
    # Privacy gate FIRST — before profile resolution, store open, or any
    # client construction (exit 11, remediation names the env var).
    ensure_prompts_stored(settings)
    profile_name = _sync_profile_name(profile)
    if _serves_flow_google_com(settings, profile_name):
        await _run_title_sync(
            settings=settings,
            profile_name=profile_name,
            project_ids=project_ids,
            limit=limit,
            since=since,
            max_projects=max_projects,
            dry_run=dry_run,
            as_json=as_json,
        )
        return
    adapter = _ThreadSafeListingClient(asyncio.get_running_loop(), profile_name)
    on_progress = None if _logs_narrate_progress() else _echo_progress
    db_path = _db_path()

    def _sync_worker() -> Any:
        # Store lifecycle lives INSIDE the worker thread: sqlite3 connections
        # default to check_same_thread=True, and run_sync executes via
        # asyncio.to_thread — a store opened on the main thread raises
        # ProgrammingError on the repo's first statement (live-caught, #543).
        with DataStore.open(db_path) as store:
            return run_sync(  # module-global lookup — tests monkeypatch cli_data.run_sync
                adapter,
                DataRepository(store),
                settings,
                profile_name=profile_name,
                dry_run=dry_run,
                max_projects=max_projects,
                limit=limit,
                since=since,
                project_ids=project_ids or None,
                on_progress=on_progress,
            )

    try:
        try:
            summary = await asyncio.to_thread(_sync_worker)
        except (WireFormatError, AuthExpiredError) as exc:
            # No host observed yet: the account may be served flow.google.com. The host hint
            # goes first so an agent records the host instead of looping on re-login.
            if (
                settings.flow_host == "auto"
                and profile_store.observed_host_for(profile_name) is None
            ):
                exc.remediation = (
                    "If Flow now serves this account on flow.google.com, run "
                    f"`gflow credits user --profile {profile_name}` once to record the host, "
                    f"then sync again. Otherwise: {exc.remediation}"
                )
            raise
        except SyncPartialError as exc:
            # Show what DID land before the standard handler exits 34
            # (text mode only — --json emits exactly one error document).
            partial = getattr(exc, "summary", None)
            if partial is not None and not as_json:
                _echo_sync_summary(partial, dry_run=dry_run)
            raise
    finally:
        await adapter.aclose()
    if as_json:
        json_output.emit(_sync_payload(summary, dry_run=dry_run))
    else:
        for warning in _media_sync_warnings(summary):
            click.echo(f"Warning: {warning}", err=True)
        _echo_sync_summary(summary, dry_run=dry_run)


@spends_credits(False)
@data.command("sync")
@click.option(
    "--names",
    is_flag=True,
    required=True,
    help=(
        "Sync display names + presence; on flow.google.com, project titles too "
        "(the only sync mode; explicit by design)."
    ),
)
@click.option(
    "--project",
    "project_ids",
    multiple=True,
    help=(
        "Limit the sweep to specific Flow project id(s); on flow.google.com, also the "
        "projects whose titles are written. Repeatable."
    ),
)
@click.option(
    "--limit",
    type=click.IntRange(1),
    default=None,
    help="Visit at most N projects: nameless ones first, then downloaded ones. On "
    "flow.google.com it bounds the caption sweep, not the title sync.",
)
@click.option(
    "--since",
    type=click.DateTime(),
    default=None,
    help=(
        "Only consider rows created at/after this time (e.g. 2026-08-01 or "
        "2026-08-01T12:00:00). On flow.google.com it scopes the caption sweep, not the "
        "title sync."
    ),
)
@click.option(
    "--all",
    "sweep_all",
    is_flag=True,
    help=(
        "Explicit full sweep of all nameless projects (this is also the default scope). "
        "On flow.google.com the title sync always reads every project."
    ),
)
@click.option(
    "--max-projects",
    type=click.IntRange(1),
    default=50,
    show_default=True,
    help="Hard cap on projects visited per run. On flow.google.com it caps the caption "
    "sweep, not the title sync.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help=(
        "Fetch listings and preview what would be written (no DB writes). "
        "Without it, sync WRITES by default."
    ),
)
@output_format_option(allow_id=False, help="Output format (json|table).")
@click.option("--profile", default=None, help="Profile whose catalog rows to sync.")
def sync_cmd(
    names: bool,
    project_ids: tuple[str, ...],
    limit: int | None,
    since: datetime | None,
    sweep_all: bool,
    max_projects: int,
    dry_run: bool,
    as_json: bool,
    profile: str | None,
    output_format: str = "table",
) -> None:
    """Reconcile nameless catalog rows against remote Flow project listings.

    Fetches each project's listing (credit-free, session-cookie auth), writes
    display names for rows that gained captions, and ghost-marks rows whose
    media no longer exists remotely — only when the listing is provably
    complete. Writes by default; pass --dry-run to preview.

    Exits 34 when some projects fail (re-run continues where it left off).

    On flow.google.com (GFLOW_CLI_FLOW_HOST=flow.google.com, or auto when the
    profile's last observed host is flow.google.com) it first syncs project
    titles from Flow's own project listing, then display names and presence
    from each project's own listing, both with no browser.
    """
    del names, sweep_all  # required scope flag / explicit-default marker only
    is_json = as_json or output_format == OutputFormat.JSON.value
    run_with_handlers(
        lambda: _run_data_sync(
            profile=profile,
            project_ids=project_ids,
            limit=limit,
            since=since,
            max_projects=max_projects,
            dry_run=dry_run,
            as_json=is_json,
        ),
        cli_command="data sync",
        as_json=is_json,
    )
