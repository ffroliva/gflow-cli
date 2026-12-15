"""`gflow image layers` and `gflow image svg`: Nano Banana 3 layer decomposition and layered SVG."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

import click
from rich.console import Console
from rich.table import Table

from gflow_cli import json_output
from gflow_cli._cli_helpers import (
    _make_provider_dir,
    _resolve_profile,
    _validate_project_id,
    browser_visibility_option,
    client_visibility,
    default_project,
    output_format_option,
    print_result_warnings,
    refuse_image_prompts,
    reported_on_failure,
    run_with_handlers,
    safe_path_text,
    spends_credits,
)
from gflow_cli.api._flow_workspace import validate_image_file
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.dto import ProjectInfo
from gflow_cli.api.generation_route import Route
from gflow_cli.api.image import Aspect
from gflow_cli.api.image_layers import (
    MAX_SVG_IMAGE_INPUTS,
    DecomposeLayersResult,
    LayeredSvgResult,
    default_run_dir,
    input_stem,
    layers_payload,
    svg_payload,
    validate_svg_image_count,
)
from gflow_cli.api.video import is_media_uuid
from gflow_cli.config import Settings, get_settings
from gflow_cli.errors import ConfigurationError
from gflow_cli.services.provider_media import refuse_provider_media

if TYPE_CHECKING:
    from gflow_cli.api.submit_policy import BrowserVisibility

console = Console()
_LAYERS_PROJECT_TITLE = "gflow-cli layers"
_SVG_PROJECT_TITLE = "gflow-cli svg"
_ASPECT_CHOICES = ("1:1", "9:16", "16:9", "3:4", "4:3")


def _validate_image_source(raw: str, *, param_hint: str) -> Path | str:
    if is_media_uuid(raw):
        return raw
    path = Path(raw).expanduser().resolve()
    if not path.is_file():
        msg = f"{raw!r} is neither a Flow media UUID nor an existing local image file."
        raise click.BadParameter(msg, param_hint=param_hint)
    try:
        asyncio.run(validate_image_file(path))
    except ValueError as exc:
        raise click.BadParameter(str(exc), param_hint=param_hint) from exc
    return path


def _refuse_provider_sources(
    sources: tuple[Path | str | None, ...], *, command: str, as_json: bool
) -> None:
    """Refuse Gemini media IDs as a typed error, before a profile is resolved."""
    media_ids = [source for source in sources if isinstance(source, str)]

    async def refuse() -> None:
        refuse_provider_media(media_ids, route=command.replace(" ", "."))

    if media_ids:
        run_with_handlers(refuse, cli_command=command, as_json=as_json)


def _layer_visibility(settings: Settings, project_id: str | None) -> BrowserVisibility:
    if project_id is None:
        return client_visibility(settings)
    return client_visibility(settings, (Route.DIRECT,))


@spends_credits(True)
@click.command(
    "layers",
    short_help="Split an image into aligned background + transparent RGBA PNG layers (b7qELb).",
    help=(
        "Split one flat image (local PNG/JPEG/WebP/GIF or an existing Flow media UUID) into "
        "full-canvas layers in a single request on flow.google.com (Nano Banana 3 Image Extract, "
        "0 Veo credits, requires a paid Google AI plan).\n\n"
        "\b\n"
        "Examples:\n"
        "  gflow image layers ./character.png --project <id> --out-dir ./layers\n"
        "  gflow image layers ./eye.png --prompt 'Split into background, iris, eyelashes'\n"
    ),
)
@click.argument("source")
@click.option(
    "--prompt",
    default=None,
    help="Optional guidance describing which layers to separate (omitted uses automatic split).",
)
@click.option(
    "--project",
    "project_id",
    default=None,
    callback=_validate_project_id,
    help="Existing Flow project id (auto-resolved or created when omitted).",
)
@click.option(
    "--out-dir",
    "out_dir",
    type=click.Path(file_okay=False, resolve_path=True, path_type=Path),
    default=None,
    help="Directory to write the decomposed layer files (defaults inside configured output dir).",
)
@click.option("--profile", default=None, help="Profile name (overrides default).")
@browser_visibility_option()
@output_format_option(allow_id=False)
def layers(  # noqa: PLR0913
    source: str,
    prompt: str | None,
    project_id: str | None,
    out_dir: Path | None,
    profile: str | None,
    as_json: bool = False,
) -> None:
    """Split SOURCE into aligned background and transparent foreground PNG layers."""
    resolved_source = _validate_image_source(source, param_hint="SOURCE")
    _refuse_provider_sources((resolved_source,), command="image layers", as_json=as_json)
    profile_name = _resolve_profile(profile)
    resolved_project = default_project(project_id, None, profile_name)
    provider_dir = _make_provider_dir(profile_name)
    run_with_handlers(
        lambda: _run_layers(
            profile_dir=provider_dir,
            source=resolved_source,
            prompt=prompt.strip() if isinstance(prompt, str) and prompt.strip() else None,
            project_id=resolved_project,
            out_dir=out_dir,
            as_json=as_json,
        ),
        cli_command="image layers",
        as_json=as_json,
    )


@spends_credits(True)
@click.command(
    "svg",
    short_help="Generate a layered SVG (vector text/groups + RGBA PNG layers) via NY6MHc.",
    help=(
        "Generate a structured layered SVG on flow.google.com from a prompt and optional base or "
        f"reference images (combined --image and --ref limit: {MAX_SVG_IMAGE_INPUTS}; "
        "0 Veo credits, requires a paid Google AI plan).\n\n"
        "\b\n"
        "Examples:\n"
        "  gflow image svg 'TOKYO COFFEE minimalist poster' --aspect 3:4 --out-dir ./svg\n"
        "  gflow image svg 'Separate iris and lashes' --image ./eye.png --embed --json\n"
    ),
)
@click.argument("prompt", callback=refuse_image_prompts)
@click.option(
    "--aspect",
    type=click.Choice(_ASPECT_CHOICES),
    default=None,
    help="Target SVG aspect ratio (inferred from a local --image file when omitted, else 16:9).",
)
@click.option(
    "--image",
    default=None,
    help="Base image (local file path or Flow media UUID) to convert into SVG layers.",
)
@click.option(
    "--ref",
    "refs",
    multiple=True,
    help="Additional reference image (local file path or Flow media UUID; repeatable).",
)
@click.option(
    "--embed/--no-embed",
    default=False,
    help="Inline layer PNG/JPEG bytes as base64 data: URIs inside the SVG file.",
)
@click.option(
    "--project",
    "project_id",
    default=None,
    callback=_validate_project_id,
    help="Existing Flow project id (auto-resolved or created when omitted).",
)
@click.option(
    "--out-dir",
    "out_dir",
    type=click.Path(file_okay=False, resolve_path=True, path_type=Path),
    default=None,
    help="Directory to save the layered SVG and companion layer rasters.",
)
@click.option("--profile", default=None, help="Profile name (overrides default).")
@browser_visibility_option()
@output_format_option(allow_id=False)
def svg(  # noqa: PLR0913
    prompt: str,
    aspect: str | None,
    image: str | None,
    refs: tuple[str, ...],
    embed: bool,
    project_id: str | None,
    out_dir: Path | None,
    profile: str | None,
    as_json: bool = False,
) -> None:
    """Generate a layered SVG with editable groups/text and transparent layer PNGs."""
    clean_prompt = prompt.strip()
    if not clean_prompt:
        raise click.BadParameter("PROMPT must not be empty.", param_hint="PROMPT")
    base_img = _validate_image_source(image, param_hint="--image") if image is not None else None
    ref_items = tuple(_validate_image_source(r, param_hint="--ref") for r in refs)
    try:
        validate_svg_image_count(base_img, ref_items)
    except ConfigurationError as exc:
        raise click.BadParameter(exc.detail, param_hint="--ref") from exc
    _refuse_provider_sources((base_img, *ref_items), command="image svg", as_json=as_json)
    aspect_enum = Aspect.from_cli(aspect) if aspect is not None else None
    profile_name = _resolve_profile(profile)
    resolved_project = default_project(project_id, None, profile_name)
    provider_dir = _make_provider_dir(profile_name)
    run_with_handlers(
        lambda: _run_svg(
            profile_dir=provider_dir,
            prompt=clean_prompt,
            aspect=aspect_enum,
            base_image=base_img,
            references=ref_items,
            embed=embed,
            project_id=resolved_project,
            out_dir=out_dir,
            as_json=as_json,
        ),
        cli_command="image svg",
        as_json=as_json,
    )


async def _run_layers(  # noqa: PLR0913
    *,
    profile_dir: Path,
    source: Path | str,
    prompt: str | None,
    project_id: str | None,
    out_dir: Path | None,
    as_json: bool,
) -> None:
    settings = get_settings()
    target_dir = out_dir or default_run_dir(
        settings.output_dir, "layers", input_stem(source, "layers")
    )
    async with FlowApiClient(
        profile_dir=profile_dir,
        visibility=_layer_visibility(settings, project_id),
        out_dir=settings.output_dir,
    ) as client:
        project = (
            ProjectInfo(project_id=project_id, title=_LAYERS_PROJECT_TITLE)
            if project_id is not None
            else await client.create_project(title=_LAYERS_PROJECT_TITLE)
        )
        with reported_on_failure(project.title_warnings()):
            result = await client.decompose_image_layers(
                source, project_id=project.project_id, prompt=prompt, out_dir=target_dir
            )
    _emit_layers_result(result, target_dir, project, as_json=as_json)


async def _run_svg(  # noqa: PLR0913
    *,
    profile_dir: Path,
    prompt: str,
    aspect: Aspect | None,
    base_image: Path | str | None,
    references: tuple[Path | str, ...],
    embed: bool,
    project_id: str | None,
    out_dir: Path | None,
    as_json: bool,
) -> None:
    settings = get_settings()
    target_dir = out_dir or default_run_dir(
        settings.output_dir, "svg", input_stem(base_image, "svg")
    )
    async with FlowApiClient(
        profile_dir=profile_dir,
        visibility=_layer_visibility(settings, project_id),
        out_dir=settings.output_dir,
    ) as client:
        project = (
            ProjectInfo(project_id=project_id, title=_SVG_PROJECT_TITLE)
            if project_id is not None
            else await client.create_project(title=_SVG_PROJECT_TITLE)
        )
        with reported_on_failure(project.title_warnings()):
            result = await client.generate_svg_layers(
                prompt,
                project_id=project.project_id,
                aspect=aspect,
                base_image=base_image,
                references=references,
                out_dir=target_dir,
                embed=embed,
            )
    _emit_svg_result(result, target_dir, project, as_json=as_json)


def _emit_layers_result(
    result: DecomposeLayersResult, out_dir: Path, project: ProjectInfo, *, as_json: bool
) -> None:
    warnings = project.title_warnings()
    if as_json:
        json_output.emit(layers_payload(result, out_dir, warnings))
        return
    table = Table(title="Decomposed Image Layers")
    table.add_column("index", justify="right")
    table.add_column("mime")
    table.add_column("dimensions")
    table.add_column("media_id")
    table.add_column("path", overflow="fold")
    for layer in result.layers:
        dims = f"{layer.dimensions[0]}x{layer.dimensions[1]}" if layer.dimensions else "-"
        table.add_row(
            str(layer.index),
            layer.mime_type,
            dims,
            layer.media_id,
            safe_path_text(layer.path) if layer.path else "-",
        )
    console.print(table)
    print_result_warnings(console, warnings)


def _emit_svg_result(
    result: LayeredSvgResult, out_dir: Path, project: ProjectInfo, *, as_json: bool
) -> None:
    warnings = project.title_warnings()
    if as_json:
        json_output.emit(svg_payload(result, out_dir, warnings))
        return
    svg_label = safe_path_text(result.svg_path) if result.svg_path else "-"
    console.print(f"[bold green]Layered SVG:[/bold green] {svg_label}")
    console.print(
        f"[dim]Project:[/dim] {result.project_id}  "
        f"[dim]Layers:[/dim] {len(result.layers)}  "
        f"[dim]Embedded:[/dim] {result.embedded}"
    )
    print_result_warnings(console, warnings)
