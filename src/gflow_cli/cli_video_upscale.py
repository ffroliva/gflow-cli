"""``gflow video upscale``: export a Flow-generated video at 4K, 1080p, 720p or as a 270p GIF."""

from __future__ import annotations

from pathlib import Path

import click
from rich.console import Console

from gflow_cli import json_output
from gflow_cli._cli_helpers import (
    _make_provider_dir,
    _resolve_profile,
    _validate_project_id,
    browser_visibility_option,
    output_format_option,
    run_with_handlers,
    spends_credits,
    upscale_out_dir_option,
    upscale_visibility,
)
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.generation_route import Route
from gflow_cli.api.video import is_media_uuid
from gflow_cli.config import get_settings
from gflow_cli.services.provider_media import refuse_provider_media
from gflow_cli.storage import AnyPath

console = Console()


@spends_credits(True)
@click.command(
    "upscale",
    short_help="Upscale a Flow-generated video to 4K/1080p (or export as 270p GIF).",
    help=(
        "Upscale a Flow-generated video to 4K (Ultra, spends credits) or 1080p Full HD, "
        "download it at 720p, or export as a 270p animated GIF and save it locally.\n\n"
        "MEDIA_ID is the UUID of a platform video — find one with `gflow data list videos`.\n\n"
        "\b\n"
        "Examples:\n"
        "  gflow video upscale <mediaId>\n"
        "  gflow video upscale <mediaId> --scale 4k\n"
        "  gflow video upscale <mediaId> --scale 1080p\n"
        "  gflow video upscale <mediaId> --scale 720p\n"
        "  gflow video upscale <mediaId> --scale 270p\n"
        "  gflow video upscale <mediaId> --scale 1080p --out ~/Downloads\n"
    ),
)
@browser_visibility_option()
@output_format_option(allow_id=False, is_upscale_out=True)
@click.argument("media_id")
@click.option(
    "--scale",
    type=click.Choice(["4k", "1080p", "720p", "270p"], case_sensitive=False),
    default=None,
    help=(
        "Target quality: 4k (Ultra 2160p upscale; spends credits), 1080p (enhanced Full HD), "
        "720p (the original download, or Flow's upscale of a smaller original), or 270p "
        "(animated GIF export). Flow lists only some scales for some clips; "
        "an unlisted one exits 22. Default: 1080p, else 720p, else the 270p GIF, "
        "whichever Flow lists for the clip (never 4k, which spends credits)."
    ),
)
@upscale_out_dir_option()
@click.option(
    "--project",
    "project_id",
    default=None,
    callback=_validate_project_id,
    help=(
        "Project that owns the video. Resolved from the local catalog when "
        "omitted; pass it explicitly for videos gflow didn't record."
    ),
)
@click.option("--profile", default=None, help="Profile name (overrides default).")
def upscale(
    media_id: str,
    scale: str | None,
    out_dir: Path | None,
    project_id: str | None,
    profile: str | None,
    as_json: bool = False,
) -> None:
    """Upscale or export MEDIA_ID to --scale (or the default rule) and save it locally."""
    if not is_media_uuid(media_id):
        raise click.BadParameter(
            "MEDIA_ID must be a bare UUID (8-4-4-4-12 hex).", param_hint="MEDIA_ID"
        )
    profile_name = _resolve_profile(profile)
    from gflow_cli.cli_image import resolve_upscale_project_id

    resolved_project = resolve_upscale_project_id(
        media_id=media_id, explicit=project_id, profile_name=profile_name
    )
    provider_dir = _make_provider_dir(profile_name)
    run_with_handlers(
        lambda: _run_video_upscale(
            profile_dir=provider_dir,
            media_id=media_id,
            project_id=resolved_project,
            scale=scale.lower() if scale else None,
            out_dir=out_dir,
            as_json=as_json,
        ),
        cli_command="video upscale",
        as_json=as_json,
    )


async def _run_video_upscale(
    *,
    profile_dir: Path,
    media_id: str,
    project_id: str,
    scale: str | None,
    out_dir: Path | None,
    as_json: bool = False,
) -> None:
    refuse_provider_media([media_id], route="video.upscale")
    from datetime import date

    settings = get_settings()
    output_root = out_dir if out_dir is not None else settings.output_dir
    from gflow_cli.api.transports.migrated_video_upscale import DEFAULT_VIDEO_SCALE

    # shortcut: the default's launch is planned as 1080p (headed menu, or the direct route),
    # since the scale is known only once the menu opens; headed is the safe side for 720p/270p.
    planned = scale or DEFAULT_VIDEO_SCALE
    ext = "gif" if planned == "270p" else "mp4"
    out_path = output_root / "videos" / date.today().isoformat() / f"{media_id}_{planned}.{ext}"

    from gflow_cli.api._flow_media_edit import listed_row_scope
    from gflow_cli.services.video_upscale import upscale_without_browser

    if not as_json:
        target_text = scale or "1080p, else 720p, else the 270p GIF"
        console.print(f"Upscaling video [bold]{media_id}[/bold] to {target_text}...")
    with listed_row_scope(profile_dir, media_id):
        saved = await upscale_without_browser(
            settings, profile_dir, media_id, project_id, scale, out_path
        )
        if saved is not None:  # read with the stored cookies: no browser was launched
            _report_video_upscale(
                media_id, project_id, saved.scale, saved.target, Route.DIRECT.value, None, as_json
            )
            return
        async with FlowApiClient(
            profile_dir=profile_dir,
            visibility=upscale_visibility(settings, profile_dir, media_id, planned),
            out_dir=output_root,
        ) as client:
            target = await client.upsample_video(
                media_id=media_id,
                project_id=project_id,
                scale=scale,
                out_path=out_path,
            )
    _report_video_upscale(
        media_id,
        project_id,
        scale or client.upscale_scale,
        target,
        client.upscale_route.value,
        client.visibility.value,
        as_json,
    )


def _report_video_upscale(
    media_id: str,
    project_id: str,
    scale: str,
    target: AnyPath,
    route: str,
    visibility: str | None,
    as_json: bool,
) -> None:
    """The ``--json`` result or the ``Saved:`` line; ``visibility`` is None with no browser."""
    from gflow_cli._cli_helpers import safe_path_text

    if as_json:
        json_output.emit(
            json_output.upscale_result(
                media_id=media_id,
                project_id=project_id,
                scale=scale,
                target=target,
                route=route,
                visibility=visibility,
            )
        )
        return
    console.print(f"[bold green]Saved:[/bold green] {safe_path_text(target)}")
