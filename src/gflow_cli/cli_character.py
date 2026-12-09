"""`gflow character` — manage Flow Character entities (list / show / voices)."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import click
import structlog
from rich.console import Console

from gflow_cli import json_output
from gflow_cli._cli_helpers import (
    _make_provider_dir,
    _resolve_profile,
    output_format_option,
    print_result_warnings,
    run_with_handlers,
    spends_credits,
)
from gflow_cli.api.character import (
    VOICES,
    Character,
    CharacterCreateResult,
    CharacterImageRequest,
    canonical_voice,
)
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.image import describe_result_warning
from gflow_cli.api.transports.migrated_character import validate_character_locale
from gflow_cli.config import get_settings
from gflow_cli.data.recorder import OperationRecorder
from gflow_cli.display_names import check_lookup_name, check_name
from gflow_cli.errors import FlowHostMigratedError, free_read
from gflow_cli.services.character_create import (
    character_create,
    character_create_from_files,
    character_create_from_prompts,
)

console = Console()
log = structlog.get_logger(__name__)


# ---------------------------------------------------------------------------
# Voice validation
# ---------------------------------------------------------------------------


def _normalize_voice(value: str | None) -> str | None:
    """Validate ``value`` against the voice catalog case-insensitively.

    Returns the canonical Capitalized voice name (so ``charon`` and ``Charon``
    both normalize to ``"Charon"``), or ``None`` when ``value`` is ``None``.

    Raises:
        click.BadParameter: when ``value`` is not a known voice. The message is
            language-agnostic and points at ``gflow character voices``.
    """
    if value is None:
        return None
    canonical = canonical_voice(value)
    if canonical is None:
        raise click.BadParameter(
            f"unknown voice: {value!r} — run `gflow character voices` for valid names",
            param_hint="--voice",
        )
    return canonical


# ---------------------------------------------------------------------------
# Group
# ---------------------------------------------------------------------------


@click.group()
def character() -> None:
    """Manage Flow Character entities for a project."""


# ---------------------------------------------------------------------------
# create
# ---------------------------------------------------------------------------


def _one_file(ctx: click.Context, param: click.Parameter, value: tuple[Path, ...]) -> Path | None:
    """Refuse a repeated file option: Flow's editor has one slot for it (#1385)."""
    if len(value) > 1:
        raise click.UsageError(
            f"--{(param.name or '').replace('_', '-')} given more than once", ctx
        )
    return value[0] if value else None


@spends_credits(True)
@character.command("create")
@click.option("--project", "project_id", required=True, help="Flow project id.")
@click.option("--name", required=True, help="Display name for the new character.")
@click.option(
    "--face-prompt",
    default=None,
    help="Prompt for the face reference image. Required unless --image is given.",
)
@click.option(
    "--image",
    "image",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    multiple=True,
    callback=_one_file,
    help=(
        "Build the character from this local image as its portrait instead of generating "
        "one (flow.google.com). Nothing is generated: no credits, no image quota."
    ),
)
@click.option(
    "--body-image",
    "body_image",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    multiple=True,
    callback=_one_file,
    help="Local image for the body slot; only with --image.",
)
@click.option(
    "--body-prompt",
    default=None,
    help=(
        "Body/clothing DESCRIPTION (optional). gflow wraps it in a "
        "self-contained front/side/back triptych instruction and seeds it with "
        "the generated face, so one generation yields all three angles. This is "
        "a description of the body and outfit, not a full prompt."
    ),
)
@click.option(
    "--voice",
    default=None,
    help="Preset voice name (e.g. Charon); case-insensitive. See `gflow character voices`.",
)
@click.option("--personality", default=None, help="Personality notes for the character.")
@click.option(
    "--model",
    type=click.Choice(["nano2", "nanopro"], case_sensitive=False),
    default="nano2",
    show_default=True,
    help=(
        "Character model: nano2 (default) or nanopro (Nano Banana Pro). On "
        "flow.google.com the editor's selected model is used; nanopro is refused "
        "when Pro is not offered."
    ),
)
@click.option(
    "--format-prompt",
    is_flag=True,
    default=False,
    help=(
        "Click Flow's in-editor Format button and wait for Flow to rewrite the "
        "prompt into its character prompt-engineering shape before submitting. "
        "Flow rewrites server-side, so this adds a few seconds, and the reshaped "
        "prompt is longer and more detailed — which makes the generation itself "
        "slower too (measured: roughly double). Best-effort: if the button is "
        "missing, or the rewrite does not arrive in time, the prompt is submitted "
        "as typed and a warning names which of the two happened."
    ),
)
@click.option("--profile", default=None, help="Profile name (overrides default).")
@click.option(
    "--locale",
    default=None,
    help=(
        "BCP-47 locale for the character editor URL (?hl on flow.google.com). When omitted, "
        "flow.google.com receives no hl parameter; Flow uses the account's locale."
    ),
)
@output_format_option()
def create(
    project_id: str,  # NOSONAR(S107) - one parameter per Click option
    name: str,
    face_prompt: str | None,
    image: Path | None,
    body_image: Path | None,
    body_prompt: str | None,
    voice: str | None,
    personality: str | None,
    model: str,
    format_prompt: bool,
    profile: str | None,
    locale: str | None,
    output_format: str,
    as_json: bool,
) -> None:
    """Create a new Character entity in a project.

    With --face-prompt (and optionally --body-prompt) Flow's character editor on
    flow.google.com generates the face and body images (image quota, no credits), then
    gflow sets the name, personality and voice. --format-prompt asks Flow to rewrite
    each prompt before generation, and --locale selects the editor's language.
    --model nanopro is refused (exit 36) when the editor does not offer Pro. With
    GFLOW_CLI_FLOW_HOST=labs.google the labs persist-before-spend saga runs instead.

    With --image (and optionally --body-image) the character is built from local
    files instead: uploaded through Flow's character editor on flow.google.com, then
    named and given the voice and personality. Nothing is generated.
    """
    name = check_name(name, field="name")
    try:
        locale = validate_character_locale(locale)
    except ValueError as exc:
        raise click.BadParameter(str(exc), param_hint="--locale") from exc
    _check_create_sources(face_prompt, image, body_image, body_prompt, format_prompt, locale)
    voice = _normalize_voice(voice)
    profile_name = _resolve_profile(profile)
    pdir = _make_provider_dir(profile_name)
    settings = get_settings()
    if image is not None:
        portrait = image
        run_with_handlers(
            lambda: _run_create_from_files(
                profile_name=profile_name,
                profile_dir=pdir,
                project_id=project_id,
                name=name,
                portrait=portrait,
                body=body_image,
                voice=voice,
                personality=personality,
                output_format=output_format,
                settings=settings,
            ),
            cli_command="character create",
            as_json=as_json,
            output_format=output_format,
        )
        return
    face = cast("str", face_prompt)  # _check_create_sources: no --image means a face prompt
    if settings.flow_host != "labs.google":
        unported = _unported_prompt_options(model)
        run_with_handlers(
            lambda: _run_create_from_prompts(
                profile_name=profile_name,
                profile_dir=pdir,
                project_id=project_id,
                name=name,
                face_prompt=face,
                body_prompt=body_prompt,
                voice=voice,
                personality=personality,
                format_prompt=format_prompt,
                locale=locale,
                unported=unported,
                output_format=output_format,
                settings=settings,
            ),
            cli_command="character create",
            as_json=as_json,
            output_format=output_format,
        )
        return
    run_with_handlers(
        lambda: _run_create(
            profile_name=profile_name,
            profile_dir=pdir,
            project_id=project_id,
            name=name,
            face_prompt=face,
            body_prompt=body_prompt,
            voice=voice,
            personality=personality,
            model=model,
            format_prompt=format_prompt,
            locale=locale,
            output_format=output_format,
            as_json=as_json,
            settings=settings,
        ),
        cli_command="character create",
        as_json=as_json,
        output_format=output_format,
    )


async def _run_create(
    *,
    profile_name: str,
    profile_dir: Path,
    project_id: str,
    name: str,
    face_prompt: str,
    body_prompt: str | None,
    voice: str | None,
    personality: str | None,
    model: str,
    format_prompt: bool,
    locale: str | None,
    output_format: str = "table",
    as_json: bool = False,
    settings: object,
) -> None:
    face = CharacterImageRequest(
        prompt=face_prompt,
        model=model,
        image_reference_index=0,
    )
    body: CharacterImageRequest | None = None
    if body_prompt is not None:
        body = CharacterImageRequest(
            prompt=body_prompt,
            model=model,
            image_reference_index=1,
        )

    async with FlowApiClient(profile_dir=profile_dir) as client:
        recorder = OperationRecorder.open(settings)  # type: ignore[arg-type]
        try:
            result: CharacterCreateResult = await character_create(
                client,
                recorder,
                profile_name=profile_name,
                profile_dir=profile_dir,
                project_id=project_id,
                name=name,
                face=face,
                body=body,
                voice=voice,
                personality=personality,
                locale=locale,
                format_prompt=format_prompt,
            )
        finally:
            recorder.close()
    _emit_created(result, output_format)


def _check_create_sources(
    face_prompt: str | None,
    image: Path | None,
    body_image: Path | None,
    body_prompt: str | None,
    format_prompt: bool,
    locale: str | None,
) -> None:
    """Exactly one portrait source; the body source must match it; generation-only flags
    are refused on a file-built character instead of being silently ignored."""
    if face_prompt is not None and not face_prompt.strip():
        raise click.UsageError("--face-prompt is blank")
    if body_prompt is not None and not body_prompt.strip():
        raise click.UsageError("--body-prompt is blank")
    if (face_prompt is None) == (image is None):
        raise click.UsageError("give exactly one of --face-prompt or --image")
    if image is None:
        if body_image is not None:
            raise click.UsageError(
                "--body-image needs --image (a generated face takes --body-prompt)"
            )
        return
    if body_prompt is not None:
        raise click.UsageError(
            "a character built from --image takes --body-image, not --body-prompt"
        )
    source = click.get_current_context().get_parameter_source("model")
    if format_prompt or source is click.core.ParameterSource.COMMANDLINE:
        raise click.UsageError(
            "--format-prompt and --model apply to generated images; --image generates nothing"
        )
    if locale is not None:
        raise click.UsageError(
            "--locale applies to the generated-face editor; --image does not use it"
        )


async def _run_create_from_files(
    *,
    profile_name: str,
    profile_dir: Path,
    project_id: str,
    name: str,
    portrait: Path,
    body: Path | None,
    voice: str | None,
    personality: str | None,
    output_format: str,
    settings: object,
) -> None:
    async with FlowApiClient(profile_dir=profile_dir) as client:
        recorder = OperationRecorder.open(settings)  # type: ignore[arg-type]
        try:
            result = await character_create_from_files(
                client,
                recorder,
                profile_name=profile_name,
                profile_dir=profile_dir,
                project_id=project_id,
                name=name,
                portrait=portrait,
                body=body,
                voice=voice,
                personality=personality,
            )
        finally:
            recorder.close()
    _emit_created(result, output_format)


def _unported_prompt_options(model: str) -> list[str]:
    """Model choices absent from the measured flow.google.com editor (#1908)."""
    return [f"--model {model}"] if model.lower() == "nanopro" else []


async def _run_create_from_prompts(
    *,
    profile_name: str,
    profile_dir: Path,
    project_id: str,
    name: str,
    face_prompt: str,
    body_prompt: str | None,
    voice: str | None,
    personality: str | None,
    format_prompt: bool,
    locale: str | None,
    unported: list[str],
    output_format: str,
    settings: object,
) -> None:
    if unported:
        raise FlowHostMigratedError(
            detail=(
                f"{', '.join(unported)}: the measured flow.google.com character editor "
                "does not offer this model option, so it is not ported yet (#1908)."
            ),
            remediation_hint=f"Drop {', '.join(unported)} or choose a model offered by "
            "the character editor.",
            route="character_editor",
            charged="no",
        )
    async with FlowApiClient(profile_dir=profile_dir) as client:
        recorder = OperationRecorder.open(settings)  # type: ignore[arg-type]
        try:
            result = await character_create_from_prompts(
                client,
                recorder,
                profile_name=profile_name,
                profile_dir=profile_dir,
                project_id=project_id,
                name=name,
                face_prompt=face_prompt,
                body_prompt=body_prompt,
                voice=voice,
                personality=personality,
                format_prompt=format_prompt,
                locale=locale,
            )
        finally:
            recorder.close()
    _emit_created(result, output_format)


def _emit_created(result: CharacterCreateResult, output_format: str) -> None:
    if output_format == "json":
        json_output.emit(
            {
                "status": "ok",
                "character": {
                    "entity_id": result.entity_id,
                    "project_id": result.project_id,
                    "name": result.name,
                    "workflow_ids": list(result.workflow_ids),
                    "primary_media_ids": list(result.primary_media_ids),
                    "voice": result.voice,
                    "image_paths": [str(p) if p is not None else None for p in result.image_paths],
                },
                **({"warnings": list(result.warnings)} if result.warnings else {}),
            }
        )
    elif output_format == "id":
        click.echo(result.entity_id)
        for warning in result.warnings:
            click.echo(describe_result_warning(warning), err=True)
    else:
        console.print(f"[bold green]Character created:[/bold green] {result.entity_id}")
        for wf_id in result.workflow_ids:
            console.print(f"  workflow: {wf_id}")
        # Human-readable saved-image lines (slot 0 = face, slot 1 = body).
        slot_labels = ("face", "body")
        for slot, path in enumerate(result.image_paths):
            label = slot_labels[slot] if slot < len(slot_labels) else f"slot{slot}"
            console.print(f"  {label}: {path if path is not None else '(not saved)'}")
        print_result_warnings(console, result.warnings)


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------


@spends_credits(False)
@character.command("list")
@click.option("--project", "project_id", required=True, help="Flow project id.")
@output_format_option()
@click.option("--profile", default=None, help="Profile name (overrides default).")
def list_cmd(project_id: str, output_format: str, as_json: bool, profile: str | None) -> None:
    """List all Character entities in a project."""
    profile_name = _resolve_profile(profile)
    pdir = _make_provider_dir(profile_name)
    run_with_handlers(
        lambda: _run_list(
            profile_dir=pdir,
            project_id=project_id,
            output_format=output_format,
            as_json=as_json,
        ),
        cli_command="character list",
        as_json=as_json,
        output_format=output_format,
    )


async def _run_list(
    *,
    profile_dir: Path,
    project_id: str,
    output_format: str = "table",
    as_json: bool = False,
) -> None:
    async with FlowApiClient(profile_dir=profile_dir) as client:
        with free_read():
            chars = await client.list_characters(project_id)
    if output_format == "json":
        json_output.emit({"status": "ok", "characters": [_char_to_dict(c) for c in chars]})
    elif output_format == "id":
        for c in chars:
            click.echo(c.entity_id)
    else:
        if not chars:
            console.print("[dim]No characters found.[/dim]")
            return
        for c in chars:
            _render_character_line(c)


# ---------------------------------------------------------------------------
# show
# ---------------------------------------------------------------------------


@spends_credits(False)
@character.command("show")
@click.option("--project", "project_id", required=True, help="Flow project id.")
@click.option("--id", "entity_id", default=None, help="Character entity id.")
@click.option("--name", "name", default=None, help="Character display name (exact match).")
@output_format_option()
@click.option("--profile", default=None, help="Profile name (overrides default).")
def show(
    project_id: str,
    entity_id: str | None,
    name: str | None,
    output_format: str,
    as_json: bool,
    profile: str | None,
) -> None:
    """Show a single Character by --id or --name.

    Exactly one of --id or --name must be supplied.
    An ambiguous name (multiple characters share it) exits with code 11.
    """
    if entity_id is None and name is None:
        raise click.UsageError("Provide either --id or --name.")
    if entity_id is not None and name is not None:
        raise click.UsageError("--id and --name are mutually exclusive.")
    if name is not None:
        check_lookup_name(name, field="name")
    profile_name = _resolve_profile(profile)
    pdir = _make_provider_dir(profile_name)
    run_with_handlers(
        lambda: _run_show(
            profile_dir=pdir,
            project_id=project_id,
            entity_id=entity_id,
            name=name,
            output_format=output_format,
            as_json=as_json,
        ),
        cli_command="character show",
        as_json=as_json,
        output_format=output_format,
    )


async def _run_show(
    *,
    profile_dir: Path,
    project_id: str,
    entity_id: str | None,
    name: str | None,
    output_format: str = "table",
    as_json: bool = False,
) -> None:
    async with FlowApiClient(profile_dir=profile_dir) as client:
        with free_read():
            char = await client.get_character(project_id, entity_id=entity_id, name=name)
    if output_format == "json":
        json_output.emit({"status": "ok", "character": _char_to_dict(char)})
    elif output_format == "id":
        click.echo(char.entity_id)
    else:
        _render_character_detail(char)


# ---------------------------------------------------------------------------
# rm
# ---------------------------------------------------------------------------


@spends_credits(False)
@character.command("rm")
@click.option("--project", "project_id", required=True, help="Flow project id.")
@click.option("--id", "entity_id", default=None, help="Character entity id.")
@click.option("--name", "name", default=None, help="Character display name (exact match).")
@click.option("--yes", "-y", "assume_yes", is_flag=True, default=False, help="Skip confirmation.")
@output_format_option()
@click.option("--profile", default=None, help="Profile name (overrides default).")
def rm(
    project_id: str,
    entity_id: str | None,
    name: str | None,
    assume_yes: bool,
    output_format: str,
    as_json: bool,
    profile: str | None,
) -> None:
    """Remove a Character by --id or --name.

    On flow.google.com the character moves to Trash and can be restored there.

    Exactly one of --id or --name must be supplied.  An ambiguous name (multiple
    characters share it) exits with code 11; use --id to disambiguate.  FREE —
    no reCAPTCHA, no credit.
    """
    if entity_id is None and name is None:
        raise click.UsageError("Provide either --id or --name.")
    if entity_id is not None and name is not None:
        raise click.UsageError("--id and --name are mutually exclusive.")
    if name is not None:
        check_lookup_name(name, field="name")
    profile_name = _resolve_profile(profile)
    pdir = _make_provider_dir(profile_name)
    run_with_handlers(
        lambda: _run_rm(
            profile_dir=pdir,
            project_id=project_id,
            entity_id=entity_id,
            name=name,
            assume_yes=assume_yes,
            output_format=output_format,
            as_json=as_json,
        ),
        cli_command="character rm",
        as_json=as_json,
        output_format=output_format,
    )


def _character_rm_route(client: FlowApiClient) -> str:
    route = client.served_route(prefer_migrated=False)
    if route == "blocked":
        raise FlowHostMigratedError(
            detail=(
                "Flow served this project on flow.google.com, which the labs host setting disables."
            ),
            remediation_hint="Set GFLOW_CLI_FLOW_HOST=auto to move the character to Trash.",
        )
    return route


async def _run_rm(
    *,
    profile_dir: Path,
    project_id: str,
    entity_id: str | None,
    name: str | None,
    assume_yes: bool,
    output_format: str = "table",
    as_json: bool = False,
) -> None:
    async with FlowApiClient(profile_dir=profile_dir) as client:
        _character_rm_route(client)
        char = await client.get_character(project_id, entity_id=entity_id, name=name)
        trash = _character_rm_route(client) == "migrated"
        if not assume_yes and not as_json and output_format != "id":
            prompt = "Move to Trash" if trash else "Delete"
            click.confirm(
                f"{prompt} character {char.display_name!r} ({char.entity_id})?", abort=True
            )
        if trash:
            await client.trash_character(project_id, char.entity_id)
        else:
            await client.delete_characters(project_id, [char.entity_id])
    if output_format == "json":
        json_output.emit(
            {
                "status": "ok",
                ("trashed" if trash else "deleted"): {
                    "entity_id": char.entity_id,
                    "display_name": char.display_name,
                },
            }
        )
    elif output_format == "id":
        click.echo(char.entity_id)
    else:
        verb = "Trashed" if trash else "Deleted"
        click.echo(f"{verb} character {char.display_name!r} ({char.entity_id}).")


# ---------------------------------------------------------------------------
# voices
# ---------------------------------------------------------------------------


@spends_credits(False)
@character.command("voices")
@output_format_option()
def voices(output_format: str, as_json: bool) -> None:
    """List preset voices available for Character TTS."""
    if output_format == "json":
        json_output.emit(
            {
                "status": "ok",
                "voices": [
                    {"name": v.name, "description": v.description, "sample_url": v.sample_url}
                    for v in VOICES
                ],
            }
        )
    elif output_format == "id":
        for v in VOICES:
            click.echo(v.name)
    else:
        width = max(len(v.name) for v in VOICES)
        for v in VOICES:
            desc = v.description or "-"
            console.print(f"{v.name:<{width}}  {desc}  (sample: {v.sample_url})")


# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------


def _char_to_dict(c: Character) -> dict[str, object]:
    return {
        "entity_id": c.entity_id,
        "display_name": c.display_name,
        "project_id": c.project_id,
        "workflow_ids": list(c.workflow_ids),
        "voice": c.voice,
        "personality": c.personality,
        "thumbnail_media_id": c.thumbnail_media_id,
    }


def _render_character_line(c: Character) -> None:
    wf_count = len(c.workflow_ids)
    voice_str = c.voice or "-"
    console.print(
        f"[bold]{c.display_name}[/bold]  "
        f"[dim]{c.entity_id}[/dim]  "
        f"voice={voice_str}  "
        f"refs={wf_count}"
    )


def _render_character_detail(c: Character) -> None:
    console.print(f"[bold green]Character:[/bold green] [bold]{c.display_name}[/bold]")
    console.print(f"  entity_id:  {c.entity_id}")
    console.print(f"  project_id: {c.project_id}")
    console.print(f"  voice:      {c.voice or '-'}")
    console.print(f"  personality:{c.personality or '-'}")
    console.print(f"  refs ({len(c.workflow_ids)}):")
    for wf in c.workflow_ids:
        console.print(f"    {wf}")
