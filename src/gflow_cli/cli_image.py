"""`gflow image` command group — image asset operations.

Subcommands:

* ``upload PATH`` — uploads a local image into a Flow project's library and
  prints the resulting media UUID and inferred dimensions.
* ``t2i PROMPT`` — text-to-image generation (1-4 images per call).
* ``i2i PROMPT --ref PATH_OR_UUID`` — image-to-image with reference images.

The profile/auth helpers ``_resolve_profile`` and ``_make_provider_dir`` live
in :mod:`gflow_cli._cli_helpers` since T4b — a negative AST-based test in
``tests/cli/test_helpers.py`` prevents drift back into this module.
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

import click
import structlog
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from gflow_cli import cli_collections, json_output
from gflow_cli._cli_helpers import (
    _FLOW_ID_RE,
    OutputFormat,
    _handle_gflow_error,
    _make_provider_dir,
    _resolve_profile,
    _validate_project_id,
    apply_tool_option,
    browser_visibility_option,
    check_resolution_model,
    client_visibility,
    default_project,
    image_route,
    image_visibility,
    out_file_option,
    output_format_option,
    print_result_warnings,
    refuse_image_prompts,
    resolution_option,
    run_with_handlers,
    safe_path_text,
    slugify_project_name,
    spends_credits,
    thinking_level_option,
    tool_option,
    upscale_out_dir_option,
    upscale_visibility,
    validate_t2i_flags,
)
from gflow_cli.api import routes
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.dto import ProjectInfo
from gflow_cli.api.generation_route import Route
from gflow_cli.api.image import (
    IMAGES_MISSING_HINT,
    AgentInstruction,
    Aspect,
    GenerateImageRequest,
    ImageRef,
    ImageResolution,
    Model,
    ThinkingLevel,
    exit_if_partial,
    partial_missing_ids,
    recorded_in_project,
    reference_cap_for,
    saved_images_warnings,
)
from gflow_cli.api.image_upscale import TargetResolution, UpsampleImageRequest
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports import transport_choices
from gflow_cli.api.video import is_media_uuid
from gflow_cli.cli_image_gemini import (
    provider_option,
    refuse_gemini_options,
    run_gemini_image,
)
from gflow_cli.cli_image_layers import layers, svg
from gflow_cli.cli_image_params import (
    I2I_PROJECT_TITLE,
    I2IParams,
    i2i_request,
    validate_t2i_input,
)
from gflow_cli.cli_image_upload import upload
from gflow_cli.cli_models import IMAGE_MODEL_CHOICE
from gflow_cli.config import Settings, UiMode, get_settings, parse_jitter_range
from gflow_cli.data.models import AssetKind, OperationKind
from gflow_cli.data.recorder import (
    OperationRecorder,
    escalate_asset_collision,
    record_failed_operation_safe,
    record_undownloaded_images_safe,
)
from gflow_cli.data.repository import DataRepository, verified_local_path
from gflow_cli.data.store import DataStore
from gflow_cli.errors import (
    BatchPartialError,
    ConfigurationError,
    DataIntegrityError,
    DataStoreError,
    GFlowError,
)
from gflow_cli.image_batch import ALLOWED_ASPECT_RATIOS as _ALLOWED_ASPECT_RATIOS
from gflow_cli.image_batch import DEFAULT_ASPECT_RATIO as _DEFAULT_ASPECT_RATIO
from gflow_cli.image_batch import DEFAULT_COUNT as _DEFAULT_COUNT
from gflow_cli.image_batch import DEFAULT_MODEL as _DEFAULT_MODEL
from gflow_cli.image_batch import MAX_BATCH_PROMPTS as _MAX_BATCH_PROMPTS
from gflow_cli.image_batch import MAX_COUNT as _MAX_COUNT
from gflow_cli.image_batch import (
    MAX_PROMPT_FILE_BYTES,
    BatchPromptItem,
    parse_manifest_file,
    parse_prompt_lines,
    prompt_items_from_parsed,
    prompt_items_from_texts,
    read_prompt_file,
    refuse_retired_rows,
    render_image_batch_summary,
    resolve_exit_code,
    resolve_jitter_range,
    run_image_batch,
    run_manifest_image_batch,
)
from gflow_cli.image_batch import MIN_COUNT as _MIN_COUNT
from gflow_cli.paths import image_output_path, numbered_path, resolve_batch_output_dir
from gflow_cli.profile_store import account_locale_for
from gflow_cli.refresh_resolver import (
    _build_name_resolver as _build_name_resolver,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.refresh_resolver import wire_refresh_resolver as wire_refresh_resolver
from gflow_cli.services.model_catalog import check_request_models
from gflow_cli.services.provider_media import refuse_provider_media
from gflow_cli.services.reference_uploads import generate_reusing_uploads
from gflow_cli.storage import cloud_info_from_path

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from typing import Any

    from gflow_cli.api.dto import GeneratedImage

_CmdFn = TypeVar("_CmdFn", bound="Callable[..., object]")

# A `--ref` value shaped like a Flow media UUID (see `is_media_uuid`) is an
# already-uploaded asset passed through verbatim; anything else is a local
# path that needs to be uploaded first.

_CREATING_PROJECT_MSG = "  Creating project..."
_T2I_PROJECT_TITLE = "gflow-cli t2i"

# `_FLOW_ID_RE` / `_validate_project_id` (Flow project/character-entity id
# allowlist for --project / --reference-entity) live in gflow_cli._cli_helpers
# since they're shared with cli_video.py's --project option — see that
# module's docstring for the injection-surface rationale.


def _validate_entity_ids(
    _ctx: click.Context, param: click.Parameter, value: tuple[str, ...]
) -> tuple[str, ...]:
    """Reject any --reference-entity id that isn't alphanumeric/hyphen.

    Entity ids are interpolated into a CSS selector (`data-tile-id='fe_id_<id>'`);
    the allowlist also blocks quote/metacharacter selector-breakage.
    """
    for v in value:
        if not _FLOW_ID_RE.fullmatch(v):
            msg = f"invalid --reference-entity id {v!r}: expected 1-128 chars of [A-Za-z0-9-]."
            raise click.BadParameter(msg, param=param)
    return value


def _project_and_entity_options(*, single_prompt: bool) -> Callable[[_CmdFn], _CmdFn]:
    """Shared `--project` / `--reference-entity` / `--reference-entity-name` options.

    Applied to both `t2i` and `i2i` so the (identical) option definitions live in one
    place. ``single_prompt`` marks t2i, which takes several prompts: its
    ``--reference-entity`` help gets the single-prompt-only note and its ``--project``
    help says a multi-prompt run uses that project.
    """
    note = " Single-prompt only." if single_prompt else ""
    project_note = " With several prompts, every prompt runs in it." if single_prompt else ""

    def decorator(func: _CmdFn) -> _CmdFn:
        func = click.option(
            "--reference-entity-name",
            "reference_entity_names",
            multiple=True,
            help="Character display name paired with --reference-entity (UI picker fallback).",
        )(func)
        func = click.option(
            "--reference-entity",
            "reference_entities",
            multiple=True,
            callback=_validate_entity_ids,
            help=(
                "Flow CHARACTER entity id to reference for consistency (repeatable). "
                "The entity must live in the --project you target." + note
            ),
        )(func)
        func = cli_collections.collection_option(func)
        func = click.option(
            "--project-name",
            "--project-title",
            "project_name",
            default=None,
            help="Human-readable project title to use when creating a fresh Flow project.",
        )(func)
        return click.option(
            "--project",
            "project_id",
            default=None,
            callback=_validate_project_id,
            help=(
                "Generate in this existing Flow project id instead of creating a scratch "
                "project. Required to reference locked entities/assets that live in a "
                "specific project." + project_note
            ),
        )(func)

    return decorator


console = Console()
logger = structlog.get_logger(__name__)


def _warn_persistence_failed_after_success(
    *,
    exc: Exception,
    flow_media_id: str | None,
    local_path: Path | None,
) -> None:
    logger.warning(
        "data.persistence_failed_after_success",
        error_class=type(exc).__name__,
        # Since #900 every sqlite fault in a catalog write arrives as DataStoreError, a
        # real bug as well as a lock; the class alone no longer tells them apart.
        detail=getattr(exc, "detail", None) or str(exc),
        route=getattr(exc, "route", None),
        flow_media_id=flow_media_id,
        local_path=str(local_path) if local_path is not None else None,
    )
    console.print("[yellow]Generated media was saved, but local history was not updated.[/yellow]")


def _classify_ref(ref: str) -> ImageRef | Path:
    """Classify a ``--ref`` value as either a pre-uploaded UUID or a local path.

    UUIDs are wrapped in :class:`ImageRef` and returned verbatim. Path-like
    values are canonicalized via ``Path.resolve(strict=True)`` so that:

    * Symlinks are followed once at validation time, eliminating the
      symlink-laundering vector where ``./hero.png -> ~/.ssh/id_rsa`` would
      pass an ``exists()`` check and then be uploaded. This mirrors the
      ``resolve_path=True`` behavior of the ``upload`` subcommand.
    * Broken symlinks and non-existent paths surface as ``FileNotFoundError``
      (raised by ``strict=True``) which we re-raise as :class:`click.UsageError`
      for an exit-2 + friendly message.

    Centralized here so the ``i2i`` Click callback validates upfront and
    ``_run_i2i`` can split UUID refs (wire) from local paths (UI-attached)
    without duplicating the UUID regex check.

    A path that resolves to a folder is refused the same way: ``""`` and ``.``
    resolve to the current folder, which ``strict=True`` accepts.

    Raises:
        click.UsageError: if *ref* is neither a UUID nor an existing file.
    """
    if is_media_uuid(ref):
        return ImageRef(name=ref)
    hint = (
        "Pass either a local image path or a 32-char hex UUID with hyphens "
        "(from a prior `gflow image upload`)."
    )
    try:
        resolved = Path(ref).resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:  # also bad syntax, NUL, symlink loop
        msg = f"--ref {ref!r} does not exist as a file and is not a valid asset UUID. {hint}"
        raise click.UsageError(
            msg,
        ) from exc
    if not resolved.is_file():
        msg = f"--ref {ref!r} is not a file. {hint}"
        raise click.UsageError(msg)
    return resolved


def _require_image(media_id: str, kind: AssetKind) -> None:
    """Refuse a catalogued non-image: left untouched it would go direct as an image of
    another project, a billed submit (#933)."""
    if kind is not AssetKind.IMAGE:
        msg = f"--ref {media_id} is a {kind.value} in your catalog, not an image."
        raise click.UsageError(msg)


def _enrich_uuid_refs(
    refs: list[ImageRef], profile_name: str, *, project_id: str | None = None
) -> list[ImageRef]:
    """Give bare ``--ref <UUID>`` values their catalog name and local file.

    ``_classify_ref`` sees a string, not the catalog, so it can only produce
    ``ImageRef(name=<uuid>)``. The catalog supplies Flow's ``display_name`` for
    browser search while the UUID remains the exact tile identity. A surviving
    local file is retained as the #393 upload fallback when the named tile is no
    longer available in the target project's picker.

    One catalog session for the whole list — ``DataStore.open`` runs the
    migration check and nano2 allows 10 refs per call. Best-effort throughout:
    an unknown asset, an unavailable catalog, or a file since deleted leaves the
    ref untouched, and the transport still fails loud rather than generating
    without the reference.

    ``project_id`` is the project the generation runs in. A ref the catalog records
    in that same project is marked ``in_project`` (#995): flow.google.com references
    it in place rather than refusing it as a foreign media UUID.
    """
    if not refs:
        return refs

    def _with_catalog_metadata(ref: ImageRef, repo: DataRepository) -> ImageRef:
        try:
            asset = repo.get_asset_by_flow_media_id(profile_name, ref.name)
        except (DataStoreError, OSError) as exc:
            logger.debug("image.ref_enrich_skipped", media_id=ref.name, error=str(exc)[:120])
            return ref
        if asset is None:
            return ref
        _require_image(ref.name, asset.kind)

        display_name = ref.display_name
        recorded_name = asset.metadata_json.get("display_name")
        if not display_name and isinstance(recorded_name, str) and recorded_name:
            display_name = recorded_name

        local_path = ref.local_path
        local_sha256 = ref.local_sha256
        if not local_path:
            for local_file in asset.local_files:
                if (path := verified_local_path(local_file)) is not None:
                    local_path = str(path)
                    local_sha256 = local_file.sha256 or ""
                    break

        return replace(
            ref,
            display_name=display_name,
            local_path=local_path,
            local_sha256=local_sha256,
            in_project=ref.in_project or recorded_in_project(asset.flow_project_id, project_id),
        )

    try:
        settings = get_settings()
        with DataStore.open(settings.resolved_db_path()) as store:
            repo = DataRepository(store)
            return [_with_catalog_metadata(ref, repo) for ref in refs]
    except (DataStoreError, OSError) as exc:
        logger.debug("image.ref_enrich_skipped", error=str(exc)[:120])
        return refs


async def _resolve_project(
    client: FlowApiClient,
    *,
    project_id: str | None,
    title: str,
    as_json: bool,
) -> tuple[ProjectInfo, bool]:
    """Resolve the project to generate in.

    When ``project_id`` is given, generation runs in that EXISTING project (so
    its locked entities/assets are visible) and no scratch project is created —
    this is what ``--project`` buys. When it is ``None`` the historical behavior
    holds: create a fresh ``gflow-cli ...`` project.

    Returns ``(project, created)``. ``created`` is False for an existing
    ``--project`` so the recorder does NOT overwrite that project's real title /
    source in the local history DB (the synthesized ``title`` here is only a
    placeholder for the created path).
    """
    if project_id is not None:
        if not as_json:
            console.print(f"  Project: [dim]{project_id}[/dim] [dim](existing)[/dim]")
        return ProjectInfo(project_id=project_id, title=title), False
    if not as_json:
        console.print(_CREATING_PROJECT_MSG)
    project = await client.create_project(title=title)
    if not as_json:
        console.print(f"  Project: [dim]{project.project_id}[/dim]")
    return project, True


# ---------------------------------------------------------------------------
# Click group
# ---------------------------------------------------------------------------


@click.group()
def image() -> None:
    """Upload and generate images via Google Flow Imagen.

    Provides ``upload``, ``t2i``, and ``i2i``.
    """


image.add_command(upload)
image.add_command(layers)
image.add_command(svg)


# ---------------------------------------------------------------------------
# upscale subcommand
# ---------------------------------------------------------------------------


@spends_credits(True)  # 4K/8K Ultra upscales may spend credits; 2K is free (#2131)
@image.command(
    "upscale",
    short_help="Upscale a platform-generated image to 2K, 4K or 8K.",
    help=(
        "Upscale a Flow-generated image to 2K, 4K or 8K and save it locally.\n\n"
        "\b\n"
        "Examples:\n"
        "  gflow image upscale <mediaId> --scale 2k\n"
        "  gflow image upscale <mediaId> --scale 4k --out ~/Downloads\n\n"
        "MEDIA_ID is the UUID of a platform-generated image — find one with "
        "`gflow data list images`. Only images Flow generated can be upscaled "
        "(uploaded images are not supported). 4K and 8K require a Flow Ultra "
        "subscription (Flow offers 8K for Nano Banana 3 images); on other plans "
        "use --scale 2k."
    ),
)
@output_format_option(allow_id=False, is_upscale_out=True)
@click.argument("media_id")
@click.option(
    "--scale",
    required=True,
    help="Target resolution: 2k, 4k or 8k (4k/8k are Ultra-only). 1k is the original.",
)
@upscale_out_dir_option()
@click.option(
    "--project",
    "project_id",
    default=None,
    callback=_validate_project_id,
    help=(
        "Project that owns the image. Resolved from the local catalog when "
        "omitted; pass it explicitly for images gflow didn't record (e.g. "
        "generated in the web UI)."
    ),
)
@click.option("--profile", default=None, help="Profile name (overrides default).")
@click.option(
    "--transport",
    type=click.Choice(transport_choices(), case_sensitive=False),
    default=None,
    help="Override transport strategy (advanced).",
)
def upscale(
    media_id: str,
    scale: str,
    out_dir: Path | None,
    project_id: str | None,
    profile: str | None,
    transport: str | None,
    as_json: bool = False,
) -> None:
    """Upscale MEDIA_ID to the requested --scale and save it locally."""
    # Validate scale + mediaId format before doing anything (fail fast, exit 2).
    try:
        resolution = TargetResolution.from_cli(scale)
    except ValueError as exc:
        raise click.BadParameter(str(exc), param_hint="--scale") from exc
    if not is_media_uuid(media_id):
        raise click.BadParameter(
            "MEDIA_ID must be a bare UUID (8-4-4-4-12 hex).", param_hint="MEDIA_ID"
        )

    profile_name = _resolve_profile(profile)
    # Resolve the owning project (catalog lookup or explicit --project) BEFORE
    # launching the browser — no reCAPTCHA mint is spent on an unresolvable id.
    resolved_project = _resolve_upscale_project_id(
        media_id=media_id, explicit=project_id, profile_name=profile_name
    )
    # Final guard: both ids must be well-formed UUIDs (the wire requires it).
    try:
        UpsampleImageRequest(
            media_id=media_id, project_id=resolved_project, target_resolution=resolution
        )
    except ValueError as exc:
        raise click.BadParameter(str(exc)) from exc

    provider_dir = _make_provider_dir(profile_name)
    run_with_handlers(
        lambda: _run_upscale(
            profile_dir=provider_dir,
            media_id=media_id,
            project_id=resolved_project,
            resolution=resolution,
            scale_label=scale.strip().lower(),
            out_dir=out_dir,
            transport=transport,
            as_json=as_json,
        ),
        cli_command="image upscale",
        as_json=as_json,
    )


def _lookup_project_in_catalog(media_id: str, profile_name: str) -> str | None:
    """Return the owning projectId for *media_id* recorded under *profile_name*.

    Scoped to the authenticated profile on purpose: a hit means THIS account
    generated the image (ownership proof). Returns ``None`` if not recorded or
    the catalog is unavailable — the caller then asks for an explicit --project.
    """
    try:
        settings = get_settings()
        with DataStore.open(settings.resolved_db_path()) as store:
            asset = DataRepository(store).get_asset_by_flow_media_id(profile_name, media_id)
    except DataStoreError:
        return None
    if asset is not None and asset.flow_project_id:
        return asset.flow_project_id
    return None


def lookup_project_in_catalog(media_id: str, profile_name: str) -> str | None:
    """Public wrapper around _lookup_project_in_catalog for external callers."""
    return _lookup_project_in_catalog(media_id, profile_name)


def _resolve_upscale_project_id(*, media_id: str, explicit: str | None, profile_name: str) -> str:
    """Resolve the owning project: explicit --project wins, else the catalog.

    Fails fast with a usage error (exit 2) when neither yields a project, so no
    browser/reCAPTCHA work is wasted.
    """
    cataloged = _lookup_project_in_catalog(media_id, profile_name)
    if explicit is not None:
        if cataloged is not None and cataloged != explicit:
            Console(stderr=True).print(  # stderr: stdout may carry --json
                f"[yellow]Note:[/yellow] --project {explicit} differs from the catalog's "
                f"{cataloged} for this media id; using --project as given."
            )
        return explicit
    if cataloged is not None:
        return cataloged
    msg = (
        f"Could not resolve the owning project for media {media_id!r} from the local "
        f"catalog (profile {profile_name!r}). Pass --project <id> — find it in the Flow "
        f"editor URL (…/project/<id>/…) or via `gflow data list images`."
    )
    raise click.UsageError(msg)


def resolve_upscale_project_id(*, media_id: str, explicit: str | None, profile_name: str) -> str:
    """Public wrapper around _resolve_upscale_project_id for external callers."""
    return _resolve_upscale_project_id(
        media_id=media_id, explicit=explicit, profile_name=profile_name
    )


async def _run_upscale(
    *,
    profile_dir: Path,
    media_id: str,
    project_id: str,
    resolution: TargetResolution,
    scale_label: str,
    out_dir: Path | None,
    transport: str | None = None,
    as_json: bool = False,
) -> None:
    refuse_provider_media([media_id], route="image.upscale")
    settings = get_settings()
    output_root = out_dir if out_dir is not None else settings.output_dir
    out_path = output_root / "images" / date.today().isoformat() / f"{media_id}_{scale_label}.png"
    async with FlowApiClient(
        profile_dir=profile_dir,
        visibility=upscale_visibility(
            settings, profile_dir, media_id, scale_label, kind="image", transport=transport
        ),
        transport=transport,
        out_dir=output_root,
    ) as client:
        if not as_json:
            console.print(f"Upscaling [bold]{media_id}[/bold] to {scale_label.upper()}...")
        target = await client.upsample_image(
            media_id=media_id,
            project_id=project_id,
            target_resolution=resolution,
            out_path=out_path,
        )
    if as_json:
        json_output.emit(
            json_output.upscale_result(
                media_id=media_id,
                project_id=project_id,
                scale=scale_label,
                target=target,
                route=client.upscale_route.value,  # the route taken (#1592)
                visibility=client.visibility.value,
            )
        )
        return
    console.print(f"[bold green]Saved:[/bold green] {safe_path_text(target)}")


# ---------------------------------------------------------------------------
# t2i subcommand
# ---------------------------------------------------------------------------


def _validate_jitter_spec(
    _ctx: click.Context, param: click.Parameter, value: str | None
) -> str | None:
    """Fail fast (usage error) on an unparseable --jitter spec."""
    if value is not None:
        try:
            parse_jitter_range(value)
        except ValueError as exc:
            raise click.BadParameter(str(exc), param=param) from None
    return value


_jitter_option = click.option(
    "--jitter",
    "jitter_spec",
    default=None,
    callback=_validate_jitter_spec,
    help=(
        "Anti-bot pause between prompt submissions in multi-prompt runs: "
        "'MIN-MAX' seconds (e.g. 10-30), a single number for 0-N, or 0 to "
        "disable. Defaults to a small 0.5-1.5; GFLOW_CLI_JITTER_RANGE "
        "overrides the default. Widen if runs start hitting WAF 403s."
    ),
)

_ui_mode_option = click.option(
    "--ui-mode",
    "ui_mode",
    type=click.Choice([m.value for m in UiMode], case_sensitive=False),
    default=None,
    help=(
        "Which Flow UI arm to require: 'classic' (hard aspect controls), "
        "'agentic' (chat surface; needed for -i), or 'auto' (default) — which "
        "resolves to classic, the only arm that can satisfy an image request. "
        "gflow switches to it and aborts (exit 28, retryable) if it can't be "
        "reached. Overrides GFLOW_CLI_UI_MODE. Single-prompt only."
    ),
)


@spends_credits(True)
@image.command(
    "t2i",
    short_help="Generate image(s) from a text prompt.",
    help=(
        "Generate 1-4 images from a text prompt using Google Flow's Imagen / "
        "Nano Banana models.\n\n"
        "\b\n"
        "Examples:\n"
        '  gflow image t2i "a serene mountain lake at dawn"\n'
        '  gflow image t2i "prompt one" "prompt two" "prompt three"\n'
        "  gflow image t2i --prompts-file prompts.txt\n"
        "  cat prompts.txt | gflow image t2i --stdin\n"
        '  gflow image t2i "neon cyberpunk alley" --model nano3 --aspect 16:9\n'
        '  gflow image t2i "variations of a logo" -n 4 --aspect 1:1\n\n'
        "Tag a saved character/asset by name inline with @Name (same wire as "
        "--reference-entity; use --ref for a one-off image). See docs/REFERENCE_STRATEGIES.md."
    ),
)
@browser_visibility_option()
@click.argument("prompts", nargs=-1, required=False, callback=refuse_image_prompts)
@click.option(
    "--prompts-file",
    "prompts_file",
    default=None,
    type=click.Path(path_type=Path),
    help=(
        "Read prompts from a UTF-8 text file: one prompt per non-empty line; "
        "whole-line # comments skipped."
    ),
)
@click.option(
    "--stdin",
    "read_stdin",
    is_flag=True,
    help="Read prompts from stdin using the same format as --prompts-file.",
)
@click.option(
    "--continue-on-error/--fail-fast",
    default=True,
    show_default=True,
    help="In multi-prompt mode, continue after per-prompt failures or stop at the first failure.",
)
@_jitter_option
@provider_option()
@click.option(
    "--model",
    default=_DEFAULT_MODEL,
    show_default=True,
    type=IMAGE_MODEL_CHOICE,
    help="Image model alias. `--provider gemini` also takes nano-pro.",
)
@click.option(
    "--aspect",
    default=_DEFAULT_ASPECT_RATIO,
    show_default=True,
    type=click.Choice(_ALLOWED_ASPECT_RATIOS),
    help="Image aspect ratio.",
)
@click.option(
    "-n",
    "--count",
    "count",
    default=_DEFAULT_COUNT,
    show_default=True,
    type=click.IntRange(_MIN_COUNT, _MAX_COUNT),
    help=f"How many images to generate ({_MIN_COUNT}-{_MAX_COUNT}).",
)
@click.option(
    "--out",
    "out",
    default=None,
    type=click.Path(file_okay=False, path_type=Path),
    help=(
        "Directory to write generated PNGs. When omitted, files land under "
        "<output_dir>/images/<YYYY-MM-DD>/ (date-partitioned). When provided, "
        "files are written flat as <dir>/<media_name>_<n>.png."
    ),
)
@out_file_option(help="Explicit output file path for the generated asset.")
@click.option("--profile", default=None, help="Profile name (overrides default).")
@tool_option("image")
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
@_project_and_entity_options(single_prompt=True)
@output_format_option(has_out_file=True)
@click.option(
    "--instruction",
    "-i",
    "instructions",
    multiple=True,
    help="Custom agent instruction to add or enable (only in agentic mode).",
)
@_ui_mode_option
@thinking_level_option
@resolution_option
def t2i(  # NOSONAR
    prompts: tuple[str, ...],
    prompts_file: Path | None,
    read_stdin: bool,
    continue_on_error: bool,
    jitter_spec: str | None,
    ui_mode: str | None,
    thinking_level: str | None,
    provider: str,
    resolution: str | None,
    model: str,
    aspect: str,
    count: int,
    out: Path | None,
    output_file: Path | None,
    profile: str | None,
    tool_specs: tuple[str, ...],
    transport: str | None,
    project_id: str | None,
    project_name: str | None,
    collection: str | None,
    reference_entities: tuple[str, ...],
    reference_entity_names: tuple[str, ...],
    as_json: bool,
    instructions: tuple[str, ...],
    output_format: str = "table",
) -> None:
    """Generate image(s) from one or more text prompts."""
    is_multi_prompt = len(prompts) > 1 or prompts_file is not None or read_stdin
    validate_t2i_input(prompts, prompts_file, read_stdin)
    if provider.lower() == "gemini":
        refuse_gemini_options(
            profile=profile,
            project=project_id,
            project_name=project_name,
            collection=collection,
            reference_entity=reference_entities,
            reference_entity_name=reference_entity_names,
            instruction=instructions,
            ui_mode=ui_mode,
            thinking_level=thinking_level,
            resolution=resolution,
            transport=transport,
            tool=tool_specs,
            prompts_file=prompts_file,
            stdin=read_stdin,
            prompts=is_multi_prompt,
        )
        if not prompts:
            raise click.UsageError("Provide one prompt for Gemini image generation.")
        run_gemini_image(
            command="image t2i",
            request=lambda: GenerateImageRequest(
                prompt=prompts[0],
                aspect=Aspect.from_cli(aspect),
                model=Model.from_cli(model),
                count=count,
            ),
            count=count,
            out=out,
            output_file=output_file,
            as_json=as_json,
            output_format=output_format,
        )
        return

    validate_t2i_flags(
        is_multi_prompt=is_multi_prompt,
        output_file=output_file,
        instructions=instructions,
        reference_entities=reference_entities,
        as_json=as_json,
        output_format=output_format,
        ui_mode=ui_mode,
        thinking_level=thinking_level,
        resolution=resolution,
        collection=collection,
    )
    check_resolution_model(resolution, model)

    if not is_multi_prompt:
        if not prompts:
            msg = "Provide a prompt, multiple prompts, --prompts-file, or --stdin."
            raise click.UsageError(
                msg,
            )
        prompt = prompts[0]
        profile_name = _resolve_profile(profile)
        project_id = default_project(project_id, project_name, profile_name)
        provider_dir = _make_provider_dir(profile_name)
        settings = get_settings()
        run_with_handlers(
            lambda: _run_t2i(
                profile_name=profile_name,
                profile_dir=provider_dir,
                req=GenerateImageRequest(
                    prompt=prompt,
                    aspect=Aspect.from_cli(aspect),
                    model=Model.from_cli(model),
                    count=count,
                    reference_entities=tuple(reference_entities),
                    reference_entity_names=tuple(reference_entity_names),
                    original_prompt=None,
                    tool=None,
                    instructions=tuple(AgentInstruction(text=i) for i in instructions) or None,
                    ui_mode=UiMode(ui_mode) if ui_mode else None,
                    thinking_level=ThinkingLevel.from_cli(thinking_level),
                    resolution=ImageResolution.from_cli(resolution),
                ),
                count=count,
                out=out,
                output_file=output_file,
                output_root=settings.output_dir,
                transport=transport,
                project_id=project_id,
                project_name=project_name,
                collection=collection,
                as_json=as_json,
                output_format=output_format,
                tool_specs=tool_specs,
            ),
            cli_command="image t2i",
            as_json=as_json or output_format == OutputFormat.JSON.value,
            output_format=output_format,
        )

        return

    batch_prompts = _build_t2i_batch_prompts(
        prompts,
        prompts_file,
        read_stdin,
        aspect,
        model,
        count,
    )
    _execute_t2i_batch(
        batch_prompts,
        count,
        continue_on_error,
        profile,
        out,
        transport,
        jitter_spec,
        project_id,
        project_name,
        tool_specs,
    )


def _apply_tools_to_batch_prompts(
    batch_prompts: tuple[BatchPromptItem, ...],
    tool_specs: tuple[str, ...],
) -> tuple[BatchPromptItem, ...]:
    """Apply ``--tool`` to each batch item's text (sequential, ≤50 prompts).

    Returns new items carrying the rewritten ``text`` plus ``original_prompt`` /
    ``tool`` provenance. ``apply_tool_option`` is never-fatal per prompt (a
    missing key / API error degrades to the original text); an unknown tool or
    style still raises ``click.UsageError`` (pre-network) so the whole batch
    fails fast rather than silently skipping the tool.
    """
    from dataclasses import replace

    applied: list[BatchPromptItem] = []
    for item in batch_prompts:
        sent, original, tool = apply_tool_option(
            item.text, tool_specs, category="image", quiet=True
        )
        applied.append(replace(item, text=sent, original_prompt=original, tool=tool))
    return tuple(applied)


def _build_t2i_batch_prompts(
    prompts: tuple[str, ...],
    prompts_file: Path | None,
    read_stdin: bool,
    aspect: str,
    model: str,
    count: int,
) -> tuple[BatchPromptItem, ...]:
    """Build batch prompt items from whichever input source was given.

    Raises click.UsageError on stdin size overflow or malformed file content.
    """
    try:
        if prompts_file is not None:
            parsed = read_prompt_file(prompts_file)
            return prompt_items_from_parsed(parsed, aspect_ratio=aspect, model=model, count=count)
        if read_stdin:
            raw_stdin = sys.stdin.read(MAX_PROMPT_FILE_BYTES + 1)
            if len(raw_stdin) > MAX_PROMPT_FILE_BYTES:
                msg = (
                    f"Standard input exceeds the maximum allowed size of "
                    f"{MAX_PROMPT_FILE_BYTES // 1024} KiB."
                )
                raise click.UsageError(
                    msg,
                )
            parsed = parse_prompt_lines(raw_stdin, source_label="--stdin")
            return prompt_items_from_parsed(parsed, aspect_ratio=aspect, model=model, count=count)
        return prompt_items_from_texts(
            prompts,
            aspect_ratio=aspect,
            model=model,
            count=count,
            source_label="positional",
        )
    except ConfigurationError as exc:
        raise _as_usage_error(exc) from exc


def _execute_t2i_batch(
    batch_prompts: tuple[BatchPromptItem, ...],
    count: int,
    continue_on_error: bool,
    profile: str | None,
    out: Path | None,
    transport: str | None,
    jitter_spec: str | None = None,
    project_id: str | None = None,
    project_name: str | None = None,
    tool_specs: tuple[str, ...] = (),
) -> None:
    """Run a multi-prompt t2i batch and print the summary table.

    ``project_id`` runs every prompt in that existing project instead of a new one;
    otherwise the new project is titled ``project_name`` (default ``gflow-cli t2i``).
    """
    jitter_range = resolve_jitter_range(jitter_spec)
    profile_name = _resolve_profile(profile)
    project_id = default_project(project_id, project_name, profile_name)
    provider_dir = _make_provider_dir(profile_name)
    run_with_handlers(
        lambda: asyncio.to_thread(refuse_retired_rows, provider_dir, batch_prompts),
        cli_command="image t2i",
    )
    # --tool rewrites each prompt (sequential LLM calls, never fatal) after the project
    # title passed the name rule (#1808); an unknown tool/style is a UsageError here.
    if tool_specs:
        batch_prompts = _apply_tools_to_batch_prompts(batch_prompts, tool_specs)
    settings = get_settings()
    output_dir = resolve_batch_output_dir(
        cli_override=out,
        output_root=settings.output_dir,
        kind="images",
    )
    console.print(
        f"\n[bold]gflow image t2i[/bold] · profile=[bold]{profile_name}[/bold] "
        f"· {len(batch_prompts)} prompt(s) · up to {len(batch_prompts) * count} image(s)",
    )
    console.print(f"  output_dir: [dim]{safe_path_text(output_dir)}[/dim]")
    if not continue_on_error:
        console.print("  mode: [yellow]fail-fast[/yellow]")
    if project_id is None and project_name:  # a new project: Flow gets the stripped title
        project_name = project_name.strip()
    recorder = OperationRecorder.open(settings)
    title_warnings: list[dict[str, str]] = []  # #1804
    try:
        outcomes = asyncio.run(
            run_image_batch(
                profile_dir=provider_dir,
                transport=transport,
                prompts=batch_prompts,
                output_dir=output_dir,
                continue_on_error=continue_on_error,
                project_title=project_name or _T2I_PROJECT_TITLE,
                jitter_range=jitter_range,
                _profile_name=profile_name,
                _recorder=recorder,
                _command="image t2i",
                project_id=project_id,
                warning_sink=title_warnings,
            ),
        )
    except BaseException:
        print_result_warnings(console, title_warnings)  # #1820: the batch raised; keep them
        raise
    finally:
        recorder.close()
    exit_code = render_image_batch_summary(outcomes, title=_T2I_PROJECT_TITLE)
    print_result_warnings(console, title_warnings)
    if exit_code != 0:
        sys.exit(exit_code)


def _as_usage_error(exc: ConfigurationError) -> click.UsageError:
    return click.UsageError(str(exc))


async def _download_images(
    client: FlowApiClient,
    images: list[GeneratedImage],
    out: Path | None,
    output_root: Path,
    output_file: Path | None = None,
    saved_paths: list[Path] | None = None,
    requested: int = 1,
) -> list[Path]:
    """Download each generated image to its resolved target path.

    Appends to ``saved_paths`` when given, so the caller keeps the files written
    before a failure (#1035). ``requested`` picks the naming: a run that asked for
    several images keeps numbered names even when fewer came back (#1489).
    """
    saved_paths = [] if saved_paths is None else saved_paths
    for i, img in enumerate(images, start=1):
        if output_file is not None:
            if requested == 1:
                target = output_file
            else:
                target = numbered_path(output_file, i)
        elif out is not None:
            target = out / f"{img.media_name}_{i}.png"
        else:
            target = image_output_path(output_root, job_id=img.media_name, index=i)
        saved = await client.download_image(img, target)
        saved_paths.append(saved)
    return saved_paths


async def _generate_verify_download(
    client: FlowApiClient,
    *,
    recorder: OperationRecorder,
    profile_name: str,
    profile_dir: Path,
    project: ProjectInfo,
    project_created: bool,
    req: GenerateImageRequest,
    count: int,
    out: Path | None,
    output_root: Path,
    output_file: Path | None,
    operation_kind: str,
    undownloaded: list[str],
    input_media_ids: Sequence[str] = (),
    name_resolver: Callable[[str], str | None] | None = None,
) -> tuple[list[GeneratedImage], list[Path]]:
    """Generate ``count`` images, verify attribution, and download them (t2i/i2i shared tail).

    #1035: when the download fails, the images Flow returned are recorded as a
    STARTED operation and their ids land in ``undownloaded``; the caller's failure
    funnel passes them on so that row ends FAILED. Generation and attribution
    errors raise before the download and keep their own path.
    #1477: with some files saved, it returns a partial result (``saved_paths`` short).
    """
    project_id = project.project_id
    # Kwarg passed only when a resolver exists (#546) — duck-typed client
    # fakes in tests keep their pre-#546 signatures.
    resolver_kw: dict[str, Any] = {} if name_resolver is None else {"name_resolver": name_resolver}
    if count == 1:
        images = [await client.generate_image(project_id=project_id, req=req, **resolver_kw)]
    else:
        images = await client.generate_images_batch(
            project_id=project_id,
            req=req,
            count=count,
            **resolver_kw,
        )
    recorder.verify_media_attribution(profile_name=profile_name, images=images)
    saved_paths: list[Path] = []
    try:
        await _download_images(
            client,
            images,
            out,
            output_root,
            output_file=output_file,
            saved_paths=saved_paths,
            requested=count,
        )
    except BaseException as exc:  # Ctrl-C mid-download must keep the ids too
        if (missing := partial_missing_ids(images, saved_paths, exc)) is not None:
            _print_undownloaded_hint(client, profile_name, project_id, missing)
            return images, saved_paths
        undownloaded.extend(
            record_undownloaded_images_safe(
                recorder,
                logger=logger,
                profile_name=profile_name,
                profile_dir=profile_dir,
                project=project,
                project_created=project_created,
                request=req,
                images=images,
                saved_paths=saved_paths,
                input_media_ids=input_media_ids,
                operation_kind=operation_kind,
            )
        )
        _print_undownloaded_hint(client, profile_name, project_id, undownloaded)
        raise
    return images, saved_paths


def _print_undownloaded_hint(
    client: FlowApiClient, profile_name: str, project_id: str, media_ids: list[str]
) -> None:
    """Tell the user where the generated images still are (#1035). stderr only.

    Media ids and the project URL only, never ``fife_url`` (a signed URL). The URL
    is on the host this run's image was generated on; the page is already parked,
    so its URL cannot say.
    """
    try:
        url = routes.project_editor_url_or_none(account_locale_for(profile_name), project_id)
        if url is not None and getattr(client.transport, "last_image_route", None) == "migrated":
            from gflow_cli.api.transports.migrated_composer import MIGRATED_PROJECT_URL

            url = MIGRATED_PROJECT_URL.format(project_id=project_id)
    except Exception:  # noqa: BLE001 - a hint must never replace the real error
        url = None
    click.echo(
        f"Flow generated {len(media_ids)} image(s), but the download failed. They are "
        "still in the Flow project, and `gflow data list images` keeps their ids.",
        err=True,
    )
    click.echo(f"  media id(s): {', '.join(media_ids)}", err=True)
    click.echo(f"  project: {url or project_id}", err=True)


def _record_generated_images_safe(
    recorder: OperationRecorder,
    *,
    profile_name: str,
    profile_dir: Path,
    project: ProjectInfo,
    project_created: bool,
    request: GenerateImageRequest,
    images: list[GeneratedImage],
    saved_paths: list[Path],
    input_media_ids: list[str],
    operation_kind: str,
) -> None:
    """Persist generation metadata; warn on DataStoreError (never abort success).

    Tool provenance (``original_prompt`` / ``tool``) travels on ``request``, so
    the recorder reads it directly — no separate kwarg to drift out of sync.

    Collision escalation (issue #281, #282 review): a ``DataIntegrityError``
    whose ``route`` is the asset-collision constraint means the write itself
    violated a local DB constraint — most likely the per-profile uniqueness of
    ``flow_media_id`` — i.e. the just-downloaded file may be a pre-existing
    asset rather than genuinely new media. That is NOT a warn-and-continue
    case like a generic ``DataStoreError``; ``escalate_asset_collision``
    raises ``MediaAttributionError`` for that route and returns normally for
    any other (unrelated) ``DataIntegrityError``, in which case this falls
    through to the same warn-and-continue path as a plain ``DataStoreError``.
    """
    try:
        recorder.record_generated_images(
            profile_name=profile_name,
            profile_dir=profile_dir,
            project=project,
            project_created=project_created,
            request=request,
            images=images,
            saved_paths=saved_paths,
            cloud_storage_infos=[cloud_info_from_path(path) for path in saved_paths],
            input_media_ids=input_media_ids,
            operation_kind=operation_kind,
        )
    except DataStoreError as exc:
        if isinstance(exc, DataIntegrityError):
            escalate_asset_collision(exc, images=images, saved_paths=saved_paths)
        first_image = images[0] if images else None
        first_path = saved_paths[0] if saved_paths else None
        _warn_persistence_failed_after_success(
            exc=exc,
            flow_media_id=first_image.media_name if first_image else None,
            local_path=first_path,
        )


async def _run_t2i(
    *,
    profile_name: str,
    profile_dir: Path,
    req: GenerateImageRequest,
    count: int,
    out: Path | None,
    output_root: Path,
    output_file: Path | None = None,
    transport: str | None = None,
    project_id: str | None = None,
    project_name: str | None = None,
    collection: str | None = None,
    as_json: bool = False,
    output_format: str = "table",
    tool_specs: tuple[str, ...] = (),
) -> None:
    settings = get_settings()
    recorder = OperationRecorder.open(settings)
    project: ProjectInfo | None = None
    undownloaded: list[str] = []
    is_json = as_json or output_format == OutputFormat.JSON.value
    quiet_output = is_json or output_format == OutputFormat.ID.value
    try:
        check_request_models(profile_dir, [req.model])
        async with FlowApiClient(
            profile_dir=profile_dir,
            visibility=client_visibility(settings, (image_route(req, transport=transport),)),
            transport=transport,
            out_dir=out if out is not None else output_root,
        ) as client:
            effective_title = project_name or slugify_project_name(req.prompt, prefix="gflow-t2i")
            project, project_created = await _resolve_project(
                client, project_id=project_id, title=effective_title, as_json=quiet_output
            )

            # Resolve @-mentions and expand --tool specs (shared helper).
            from gflow_cli.services.mentions import resolve_and_apply

            req = await resolve_and_apply(
                client,
                req,
                path="image",
                project_id=project.project_id,
                tool_specs=tool_specs,
                quiet=quiet_output,
            )

            if not quiet_output:
                console.print(
                    f"  Generating {count} image(s) ({req.model.value}, {req.aspect.value})...",
                )

            images, saved_paths = await _generate_verify_download(
                client,
                recorder=recorder,
                profile_name=profile_name,
                profile_dir=profile_dir,
                project=project,
                project_created=project_created,
                req=req,
                count=count,
                out=out,
                output_root=output_root,
                output_file=output_file,
                operation_kind="t2i",
                undownloaded=undownloaded,
            )
            checks = [  # #1534, #1784
                *project.title_warnings(),
                *saved_images_warnings(req, images, saved_paths),
            ]
            _record_generated_images_safe(
                recorder,
                profile_name=profile_name,
                profile_dir=profile_dir,
                project=project,
                project_created=project_created,
                request=req,
                images=images,
                saved_paths=saved_paths,
                input_media_ids=[],
                operation_kind="t2i",
            )
            col_extra = await cli_collections.maybe_move_cli_images(
                project.project_id,
                images,
                collection,
                profile_name,
                output_format,
                client=client,
                saved_paths=None if out or output_file else saved_paths,
            )

            if output_format == OutputFormat.ID.value:
                for img in images[: len(saved_paths)]:
                    click.echo(img.media_name)
            elif is_json:
                json_output.emit(
                    json_output.image_result(
                        command="image t2i",
                        project_id=project.project_id,
                        model=req.model.value,
                        images=images,
                        saved_paths=saved_paths,
                        requested=count,
                        warnings=checks,
                    )
                    | col_extra,
                )
            else:
                _print_image_summary(_T2I_PROJECT_TITLE, images, saved_paths)
                _print_missing_images_note(count, len(images), checks)
                cli_collections.print_collection_move_note(col_extra, collection)

            exit_if_partial(images, saved_paths)
    except Exception as exc:
        # #341: persist the failure before re-raising. A failed download already
        # left a STARTED row for `undownloaded` (#1035); this turns it FAILED.
        record_failed_operation_safe(
            recorder,
            logger=logger,
            profile_name=profile_name,
            profile_dir=profile_dir,
            command="image t2i",
            mode=OperationKind.T2I,
            exc=exc,
            request=req,
            flow_project_id=project.project_id if project is not None else None,
            flow_media_ids=undownloaded,
        )
        raise
    finally:
        recorder.close()


def _print_missing_images_note(requested: int, returned: int, warnings: list[Any]) -> None:
    """Lines under the table: fewer images than requested (#1489), result checks (#1534)."""
    if returned < requested:
        console.print(f"{returned} of {requested} images returned. {IMAGES_MISSING_HINT}")
    print_result_warnings(console, warnings)


def _print_image_summary(title: str, images: list[GeneratedImage], saved_paths: list[Path]) -> None:
    """Render a Rich table of generated images and where they landed."""
    table = Table(title=title)
    table.add_column("media_name", overflow="fold")
    table.add_column("seed", justify="right")
    table.add_column("dimensions")
    table.add_column("output_path", overflow="fold")
    for img, path in zip(images, saved_paths, strict=False):  # a prefix when partial (#1477)
        w, h = img.dimensions
        table.add_row(img.media_name, str(img.seed), f"{w}x{h}", safe_path_text(path))
    console.print(table)


# ---------------------------------------------------------------------------
# batch subcommand
# ---------------------------------------------------------------------------

_BATCH_TITLE = "gflow-cli image batch"


@spends_credits(True)
@image.command(
    "batch",
    short_help=f"Batch-generate images from a manifest (max {_MAX_BATCH_PROMPTS}, shared project).",
    help=(
        "Generate images from a JSON or TSV manifest file "
        f"(up to {_MAX_BATCH_PROMPTS} prompts).\n\n"
        "All prompts share one Flow project (stay-mounted editor). A small\n"
        "0.5-1.5s jitter is applied between submissions as an anti-bot\n"
        "courtesy (configurable via --jitter or GFLOW_CLI_JITTER_RANGE).\n\n"
        "To generate each prompt in its own project, loop `gflow image t2i` instead.\n\n"
        "\b\n"
        "TSV format (tab-separated): prompt[\\tcount[\\taspect_ratio[\\tmodel]]]\n"
        "  Lines starting with # or blank lines are skipped.\n\n"
        'JSON format: [{"text": "...", "count": 2, "aspect_ratio": "16:9", '
        '"model": "nano2"}, ...]\n\n'
        "\b\n"
        "Examples:\n"
        "  gflow image batch prompts.tsv\n"
        "  gflow image batch prompts.json\n"
        "  gflow image batch prompts.tsv -n 4 --aspect 16:9 --out ./output\n"
    ),
)
@browser_visibility_option()
@click.argument(
    "manifest",
    type=click.Path(exists=True, dir_okay=False, readable=True, path_type=Path),
)
@click.option(
    "-n",
    "--count",
    "count",
    default=_DEFAULT_COUNT,
    show_default=True,
    type=click.IntRange(_MIN_COUNT, _MAX_COUNT),
    help=(
        "Default image count for manifest rows that do not specify one "
        f"({_MIN_COUNT}-{_MAX_COUNT})."
    ),
)
@click.option(
    "--aspect",
    default=_DEFAULT_ASPECT_RATIO,
    show_default=True,
    type=click.Choice(_ALLOWED_ASPECT_RATIOS),
    help="Default aspect ratio for rows that do not specify one.",
)
@click.option(
    "--model",
    default=_DEFAULT_MODEL,
    show_default=True,
    type=IMAGE_MODEL_CHOICE,
    help="Default model for rows that do not specify one.",
)
@click.option(
    "--continue-on-error/--fail-fast",
    default=True,
    show_default=True,
    help="Continue after per-prompt failures (default) or stop at the first failure.",
)
@_jitter_option
@click.option(
    "--out",
    "out",
    default=None,
    type=click.Path(file_okay=False, path_type=Path),
    help=(
        "Directory to write generated PNGs. When omitted, files land under "
        "<output_dir>/images/<YYYY-MM-DD>/."
    ),
)
@click.option("--profile", default=None, help="Profile name (overrides default).")
@tool_option("image")
@click.option(
    "--transport",
    type=click.Choice(transport_choices(), case_sensitive=False),
    default=None,
    help="Override transport strategy.",
)
def batch(
    manifest: Path,
    count: int,
    aspect: str,
    model: str,
    continue_on_error: bool,
    jitter_spec: str | None,
    out: Path | None,
    profile: str | None,
    tool_specs: tuple[str, ...],
    transport: str | None,
) -> None:
    """Run MANIFEST (JSON or TSV) through Flow's image generator."""
    try:
        prompts = parse_manifest_file(
            manifest,
            default_count=count,
            default_aspect_ratio=aspect,
            default_model=model,
        )
        for row in prompts:
            if row.ref is not None:
                # The stay-mounted batch path cannot reference an earlier row (#913).
                msg = (
                    f"prompts[{row.index}].ref: manifest references (an earlier row or a "
                    "local file) work with `gflow run --config`, not `gflow image batch`."
                )
                raise ConfigurationError(msg)
    except ConfigurationError as exc:
        # A manifest's contents are configuration, so exit 11 as `gflow run` (#935).
        console.print(f"[red]Manifest error:[/red] {escape(str(exc))}")
        sys.exit(resolve_exit_code(exc))

    profile_name = _resolve_profile(profile)
    provider_dir = _make_provider_dir(profile_name)
    # The manifest path never reaches the client's own warning, so it warns here.
    run_with_handlers(
        lambda: asyncio.to_thread(refuse_retired_rows, provider_dir, prompts, warn=True),
        cli_command="image batch",
    )
    # Apply --tool to each manifest row before submission (≤5 prompts, sequential,
    # never-fatal per row; unknown tool/style fails fast pre-network).
    if tool_specs:
        prompts = _apply_tools_to_batch_prompts(prompts, tool_specs)

    settings = get_settings()
    output_dir = resolve_batch_output_dir(
        cli_override=out,
        output_root=settings.output_dir,
        kind="images",
    )

    total_images = sum(p.count for p in prompts)
    console.print(
        f"\n[bold]{_BATCH_TITLE}[/bold] · profile=[bold]{profile_name}[/bold] "
        f"· {len(prompts)} prompt(s) · up to {total_images} image(s)",
    )
    console.print(f"  output_dir: [dim]{safe_path_text(output_dir)}[/dim]")
    if not continue_on_error:
        console.print("  mode: [yellow]fail-fast[/yellow]")

    recorder = OperationRecorder.open(settings)
    try:
        outcomes = asyncio.run(
            run_manifest_image_batch(
                profile_dir=provider_dir,
                transport=transport,
                prompts=prompts,
                output_dir=output_dir,
                continue_on_error=continue_on_error,
                jitter_range=resolve_jitter_range(jitter_spec),
                profile_name=profile_name,
                recorder=recorder,
            ),
        )
    except BatchPartialError as exc:
        # Fail-fast stop after some prompts finished: list what was saved, then the error.
        render_image_batch_summary(list(exc.partial_results), title=_BATCH_TITLE)
        sys.exit(_handle_gflow_error(exc, cli_command="image batch"))
    except GFlowError as exc:
        # A failure before any prompt ran (e.g. the migrated host) is not a
        # per-prompt outcome; report it like every other image command.
        sys.exit(_handle_gflow_error(exc, cli_command="image batch"))
    finally:
        recorder.close()
    exit_code = render_image_batch_summary(outcomes, title=_BATCH_TITLE)
    if exit_code != 0:
        sys.exit(exit_code)


# ---------------------------------------------------------------------------
# i2i subcommand
# ---------------------------------------------------------------------------


@spends_credits(True)
@image.command(
    "i2i",
    short_help="Generate image(s) from a prompt + one or more reference images.",
    help=(
        "Image-to-image generation: blend a text prompt with one or more "
        "reference images. Each --ref is either a local image path (auto-uploaded) "
        "or the media UUID of an already-uploaded asset (from a prior `gflow image upload`).\n\n"
        "\b\n"
        "Examples:\n"
        '  gflow image i2i "make it cinematic" --ref hero.png\n'
        '  gflow image i2i "blend these" --ref a.png --ref b.png\n'
        '  gflow image i2i "stylize" --ref ddb6ef97-262d-49f4-8269-4a28c0fae6a2\n'
        '  gflow image i2i "mix" --ref hero.png --ref ddb6ef97-262d-49f4-8269-4a28c0fae6a2\n\n'
        "For text-only generation, use `gflow image t2i` instead.\n"
        "Tag a saved character/asset by name inline with @Name (same wire as "
        "--reference-entity; --ref is for one-off images). See docs/REFERENCE_STRATEGIES.md."
    ),
)
@browser_visibility_option()
@click.argument("prompt", callback=refuse_image_prompts)
@click.option(
    "--ref",
    "refs",
    multiple=True,
    required=True,
    help=(
        "Reference image: either a local path (auto-uploaded) or the media UUID of an "
        "already-uploaded asset. Repeat to pass multiple refs (order is preserved). "
        "For text-only generation, use `gflow image t2i` instead."
    ),
)
@provider_option()
@click.option(
    "--model",
    default=_DEFAULT_MODEL,
    show_default=True,
    type=IMAGE_MODEL_CHOICE,
    help="Image model alias. `--provider gemini` also takes nano-pro.",
)
@click.option(
    "--aspect",
    default=_DEFAULT_ASPECT_RATIO,
    show_default=True,
    type=click.Choice(_ALLOWED_ASPECT_RATIOS),
    help="Image aspect ratio.",
)
@click.option(
    "-n",
    "--count",
    "count",
    default=1,
    show_default=True,
    type=click.IntRange(1, 4),
    help="How many images to generate (1-4).",
)
@click.option(
    "--out",
    "out",
    default=None,
    type=click.Path(file_okay=False, path_type=Path),
    help=(
        "Directory to write generated PNGs. When omitted, files land under "
        "<output_dir>/images/<YYYY-MM-DD>/ (date-partitioned). When provided, "
        "files are written flat as <dir>/<media_name>_<n>.png."
    ),
)
@click.option("--profile", default=None, help="Profile name (overrides default).")
@tool_option("image")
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
@_project_and_entity_options(single_prompt=False)
@output_format_option(has_out_file=True)
@out_file_option(help="Explicit output file path for the generated asset.")
@click.option(
    "--instruction",
    "-i",
    "instructions",
    multiple=True,
    help="Custom agent instruction to add or enable (only in agentic mode).",
)
@_ui_mode_option
@thinking_level_option
@resolution_option
def i2i(  # NOSONAR
    prompt: str,
    refs: tuple[str, ...],
    model: str,
    aspect: str,
    count: int,
    out: Path | None,
    output_file: Path | None,
    profile: str | None,
    tool_specs: tuple[str, ...],
    transport: str | None,
    project_id: str | None,
    project_name: str | None,
    collection: str | None,
    reference_entities: tuple[str, ...],
    reference_entity_names: tuple[str, ...],
    as_json: bool,
    instructions: tuple[str, ...],
    ui_mode: str | None,
    thinking_level: str | None,
    provider: str,
    resolution: str | None,
    output_format: str = "table",
) -> None:
    """Generate image(s) from PROMPT + reference image(s) (image-to-image)."""
    if ui_mode == UiMode.CLASSIC.value and instructions:
        msg = "--ui-mode classic is incompatible with -i (instructions need the agentic UI)."
        raise click.UsageError(msg)
    # Classify each --ref upfront: UUIDs become ImageRef, path-likes become
    # canonical Paths (with symlinks resolved). _classify_ref raises
    # click.UsageError on missing/broken paths, which Click maps to exit 2.
    # Click's `multiple=True` with `required=True` already rejects the
    # "no --ref" case with exit 2 before we get here.
    classified_refs: list[ImageRef | Path] = [_classify_ref(ref) for ref in refs]

    # Reject over-cap ref counts at the CLI boundary with a clear message (exit
    # 2) rather than letting the domain ValueError surface as a generic error.
    # GenerateImageRequest.__post_init__ enforces the same cap as an invariant.
    model_enum = Model.from_cli(model)
    check_resolution_model(resolution, model)
    cap = reference_cap_for(model_enum)
    # Image refs AND character entities share one per-model reference budget.
    n_refs = len(classified_refs) + len(reference_entities)
    if n_refs > cap:
        msg = f"{model_enum.value} accepts at most {cap} reference item(s); got {n_refs}"
        raise click.UsageError(msg)

    if provider.lower() == "gemini":
        refuse_gemini_options(
            profile=profile,
            project=project_id,
            project_name=project_name,
            collection=collection,
            reference_entity=reference_entities,
            reference_entity_name=reference_entity_names,
            instruction=instructions,
            ui_mode=ui_mode,
            thinking_level=thinking_level,
            resolution=resolution,
            transport=transport,
            tool=tool_specs,
        )
        run_gemini_image(
            command="image i2i",
            request=lambda: GenerateImageRequest(
                prompt=prompt,
                aspect=Aspect.from_cli(aspect),
                model=model_enum,
                count=count,
                refs=tuple(ref for ref in classified_refs if isinstance(ref, ImageRef)),
                ref_paths=tuple(ref for ref in classified_refs if isinstance(ref, Path)),
            ),
            count=count,
            out=out,
            output_file=output_file,
            as_json=as_json,
            output_format=output_format,
            references=classified_refs,
        )
        return

    profile_name = _resolve_profile(profile)
    project_id = default_project(project_id, project_name, profile_name)
    provider_dir = _make_provider_dir(profile_name)
    settings = get_settings()
    i2i_params = I2IParams(
        prompt=prompt,
        classified_refs=classified_refs,
        aspect=Aspect.from_cli(aspect),
        model=model_enum,
        reference_entities=tuple(reference_entities),
        reference_entity_names=tuple(reference_entity_names),
        original_prompt=None,
        tool=None,
        instructions=(
            tuple(AgentInstruction(text=i) for i in instructions) if instructions else None
        ),
        ui_mode=UiMode(ui_mode) if ui_mode else None,
        thinking_level=ThinkingLevel.from_cli(thinking_level),
        resolution=ImageResolution.from_cli(resolution),
    )
    is_json = as_json or output_format == OutputFormat.JSON.value
    run_with_handlers(
        lambda: _run_i2i(
            profile_name=profile_name,
            profile_dir=provider_dir,
            params=i2i_params,
            count=count,
            out=out,
            output_file=output_file,
            output_root=settings.output_dir,
            transport=transport,
            project_id=project_id,
            project_name=project_name,
            collection=collection,
            as_json=as_json,
            output_format=output_format,
            tool_specs=tool_specs,
        ),
        cli_command="image i2i",
        as_json=is_json,
        output_format=output_format,
    )


def _planned_i2i_visibility(
    settings: Settings,
    params: I2IParams,
    profile_name: str,
    project_id: str | None,
    transport: str | None,
) -> BrowserVisibility:
    """The launch visibility of an i2i request, decided before launch on the request the
    client sends. A new project holds none of the references, so a run without ``--project``
    routes UI."""
    if project_id is None:
        return client_visibility(settings, (Route.UI,))
    refs = [r for r in params.classified_refs if isinstance(r, ImageRef)]
    uuid_refs = _enrich_uuid_refs(refs, profile_name, project_id=project_id)
    request = i2i_request(params, uuid_refs)
    return image_visibility(settings, request, project_id=project_id, transport=transport)


async def _run_i2i(
    *,
    profile_name: str,
    profile_dir: Path,
    params: I2IParams,
    count: int,
    out: Path | None,
    output_root: Path,
    output_file: Path | None = None,
    transport: str | None = None,
    project_id: str | None = None,
    project_name: str | None = None,
    collection: str | None = None,
    as_json: bool = False,
    output_format: str = "table",
    tool_specs: tuple[str, ...] = (),
) -> None:
    refuse_provider_media(
        [ref.name for ref in params.classified_refs if isinstance(ref, ImageRef)],
        route="image.i2i",
    )
    settings = get_settings()
    recorder = OperationRecorder.open(settings)
    req: GenerateImageRequest | None = None
    project: ProjectInfo | None = None
    undownloaded: list[str] = []
    is_json = as_json or output_format == OutputFormat.JSON.value
    quiet_output = is_json or output_format == OutputFormat.ID.value
    try:
        check_request_models(profile_dir, [params.model])
        async with FlowApiClient(
            profile_dir=profile_dir,
            visibility=_planned_i2i_visibility(
                settings, params, profile_name, project_id, transport
            ),
            transport=transport,
            out_dir=out if out is not None else output_root,
        ) as client:
            effective_title = project_name or slugify_project_name(
                params.prompt, prefix="gflow-i2i"
            )
            project, project_created = await _resolve_project(
                client, project_id=project_id, title=effective_title, as_json=quiet_output
            )

            # Local paths attach through the editor dialog; REST uploadImage returns 401 (#15/#39).
            # UUID refs select existing Flow assets, falling back to verified catalog files;
            # a bare UUID has no fallback until the catalog supplies it (#393).
            uuid_refs_initial = _enrich_uuid_refs(
                [r for r in params.classified_refs if isinstance(r, ImageRef)],
                profile_name,
                project_id=project.project_id,
            )
            req = i2i_request(params, uuid_refs_initial)

            # Resolve @-mentions (entities → reference_entities, media → refs) and
            # expand --tool specs (shared helper).
            from gflow_cli.services.mentions import resolve_and_apply

            req = await resolve_and_apply(
                client,
                req,
                path="image",
                project_id=project.project_id,
                tool_specs=tool_specs,
                quiet=quiet_output,
            )

            n_refs = len(req.refs) + len(req.ref_paths)
            if not quiet_output:
                console.print(
                    f"  Generating {count} image(s) with {n_refs} ref(s) "
                    f"({req.model.value}, {req.aspect.value})...",
                )
            project_ = project  # narrowed for the closure

            async def _generate(
                request: GenerateImageRequest,
            ) -> tuple[list[GeneratedImage], list[Path]]:
                return await _generate_verify_download(
                    client,
                    recorder=recorder,
                    profile_name=profile_name,
                    profile_dir=profile_dir,
                    project=project_,
                    project_created=project_created,
                    req=request,
                    count=count,
                    out=out,
                    output_root=output_root,
                    output_file=output_file,
                    operation_kind="i2i",
                    undownloaded=undownloaded,
                    input_media_ids=[ref.name for ref in request.refs],
                    # #546 rename self-healing: on a picker miss for a UUID ref the
                    # transport re-fetches the project listing for the CURRENT name.
                    name_resolver=wire_refresh_resolver(
                        client, profile_name=profile_name, project_id=project_.project_id
                    ),
                )

            local_refs = req.ref_paths  # #1534: an uploaded ref keeps no local path
            # #772: a local --ref goes into the project once; later runs mention it.
            (images, saved_paths), req = await generate_reusing_uploads(
                client,
                req,
                recorder=recorder,
                profile_name=profile_name,
                profile_dir=profile_dir,
                project=project,
                generate=_generate,
            )
            checks = [  # #1534, #1784
                *project.title_warnings(),
                *saved_images_warnings(req, images, saved_paths, local_refs),
            ]
            _record_generated_images_safe(
                recorder,
                profile_name=profile_name,
                profile_dir=profile_dir,
                project=project,
                project_created=project_created,
                request=req,
                images=images,
                saved_paths=saved_paths,
                # Only uploaded UUID refs have a flow_media_id to persist as INPUT; the
                # recorder skips the rest.
                input_media_ids=[ref.name for ref in req.refs],
                operation_kind="i2i",
            )
            col_extra = await cli_collections.maybe_move_cli_images(
                project.project_id,
                images,
                collection,
                profile_name,
                output_format,
                client=client,
                saved_paths=None if out or output_file else saved_paths,
            )

            if output_format == OutputFormat.ID.value:
                for img in images[: len(saved_paths)]:
                    click.echo(img.media_name)
            elif is_json:
                json_output.emit(
                    json_output.image_result(
                        command="image i2i",
                        project_id=project.project_id,
                        model=req.model.value,
                        images=images,
                        saved_paths=saved_paths,
                        ref_count=n_refs,
                        requested=count,
                        warnings=checks,
                    )
                    | col_extra,
                )
            else:
                _print_image_summary(I2I_PROJECT_TITLE, images, saved_paths)
                _print_missing_images_note(count, len(images), checks)
                cli_collections.print_collection_move_note(col_extra, collection)

            exit_if_partial(images, saved_paths)
    except Exception as exc:
        # #341: persist the failure before re-raising. ``req`` is None when the
        # failure predates request construction (e.g. project resolution).
        record_failed_operation_safe(
            recorder,
            logger=logger,
            profile_name=profile_name,
            profile_dir=profile_dir,
            command="image i2i",
            mode=OperationKind.I2I,
            exc=exc,
            request=req,
            flow_project_id=project.project_id if project is not None else None,
            flow_media_ids=undownloaded,
        )
        raise
    finally:
        recorder.close()
