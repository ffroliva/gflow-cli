"""`gflow movie` — produce a multi-scene AI movie from a movie.toml project file.

A movie.toml describes a film with a global ``[style]``, reusable
``[[characters]]`` (text identity in P1), and an ordered list of ``[[scenes]]``
where **one scene = one clip = one generation**. The runner:

  1. Composes each scene's Veo prompt deterministically from the style +
     characters + scene fields (see :mod:`gflow_cli.composition`).
  2. Generates each clip in order (T2V, or R2V when the scene names characters),
     persisting crash-recoverable state keyed on ``scene.id``.
  3. Writes a versioned ``<stem>-handoff.json`` manifest (a pure projection of
     the run state) that a downstream editor / assembler can consume.

By default the run is **generate-only**. Pass ``--stitch`` for an optional
ffmpeg hard-concat *preview* (no transitions, not a deliverable). A dry-run
(``--dry-run``) prints the pending video operation plan without making API calls.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import click
import structlog
from rich.console import Console
from rich.markup import escape

from gflow_cli._cli_helpers import (
    _make_provider_dir,
    _resolve_profile,
    browser_visibility_option,
    no_max_credits_option,
    resolve_max_credits,
    run_with_handlers,
    spends_credits,
    ui_surface_visibility,
    video_client_visibility,
    video_route,
)
from gflow_cli.api._engine import retryable_engine_errors
from gflow_cli.api.character import CharacterImageRequest
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.credit_cap import (
    CreditBudget,
    mark_prior_work_billed,
    merged_media_ids,
    preserve_credit_cap_partials,
)
from gflow_cli.api.generation_route import Route
from gflow_cli.api.image import PARTIAL_RESULT_EXIT_CODE, AgentInstruction
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports._common import recoverable_clip_hint
from gflow_cli.api.transports.migrated_recover import recover_clip
from gflow_cli.api.video import (
    Aspect,
    GenerateVideoRequest,
    Mode,
    VideoModel,
    VideoStarted,
    raise_if_video_failed,
)
from gflow_cli.composition import (
    Character,
    ManifestCard,
    Scene,
    SceneInstructions,
    StyleSpec,
    build_handoff,
    compose_prompt,
    resume_hash,
)
from gflow_cli.config import get_settings
from gflow_cli.data.models import OperationKind
from gflow_cli.data.recorder import OperationRecorder, record_failed_operation_safe
from gflow_cli.errors import (
    ConfigurationError,
    ContentPolicyError,
    CreditCapExceededError,
    DataStoreError,
    GFlowError,
    MediaDownloadError,
    WireFormatError,
)
from gflow_cli.movie_manifest import (
    CharacterState,
    MovieManifest,
    MovieState,
    SceneState,
)
from gflow_cli.paths import resolve_batch_output_dir
from gflow_cli.services.character_create import character_create
from gflow_cli.services.media_recovery import record_local_file, resolve_asset
from gflow_cli.storage import (
    cloud_info_from_path,
    is_cloud_path,
    refuse_cloud_storage_for_local_file,
)

console = Console()
log = structlog.get_logger(__name__)
_COMMAND = "movie run"

# ---------------------------------------------------------------------------
# Template
# ---------------------------------------------------------------------------

_TEMPLATE = """\
# movie.toml — gflow movie project (scene = clip)
# Run with: gflow movie run movie.toml
schema_version = 1
title = "My Short Film"
project = "YOUR_FLOW_PROJECT_ID"
output_dir = "./out/my-movie"  # optional

[style]
look = "cinematic, shallow depth of field"
palette = "warm golden tones"
negative = "no text, no watermark"
suffix = "Black and white cinematic street photography, photorealistic, film grain."

  [style.variants.warm]
  suffix = "Warm golden-hour cinematic grade."

[[characters]]
name = "Alice"
appearance = "Young woman with curly red hair, green eyes, warm smile"
voice = "alnilam"  # optional voice preset (P2)
  [characters.variants]
  silhouette = "shown only in silhouette"

[[scenes]]
id = "establishing"
action = "A futuristic city skyline at golden hour"
framing = "establishing"
aspect = "16:9"
# Veo 3.1 accepts 4/6/8 seconds; omni-1.2 accepts every integer from 3 to 15.
duration = 8
model = "omni-1.2"

[[scenes]]
id = "arrival"
action = "walks through a busy futuristic plaza, looking around with wonder"
framing = "wide"
characters = ["Alice"]
style_variant = "warm"  # select [style.variants.warm]; omit for base style
aspect = "16:9"

[[scenes]]
id = "close-up"
action = "smiles with excitement"
framing = "close-up"
characters = ["Alice"]
speaker = "Alice"
line = "We made it!"
style_suffix = "golden hour light"  # appended after the variant/base suffix
aspect = "16:9"
model = "veo-lite"  # Veo accepts 4/6/8 seconds
"""

# ---------------------------------------------------------------------------
# Click group
# ---------------------------------------------------------------------------


@click.group()
def movie() -> None:
    """Produce a multi-scene AI movie from a movie.toml project file."""


# ---------------------------------------------------------------------------
# template
# ---------------------------------------------------------------------------


@spends_credits(False)
@movie.command("template")
@click.argument("output", default="movie.toml", type=click.Path(dir_okay=False, path_type=Path))
@click.option("--force", is_flag=True, default=False, help="Overwrite OUTPUT if it already exists.")
def template(output: Path, force: bool) -> None:
    """Write a starter movie.toml to OUTPUT (default: ./movie.toml).

    Edit the file to define your style, characters, and scenes, then run:

    \b
      gflow movie run movie.toml
    """
    output = output.expanduser()
    if output.exists() and not force:
        console.print(f"[red]{output}[/red] already exists. Use [bold]--force[/bold] to overwrite.")
        sys.exit(1)
    output.write_text(_TEMPLATE, encoding="utf-8")
    console.print(f"[bold green]Created:[/bold green] {output}")
    console.print("  Edit the file, then run [bold]gflow movie run movie.toml[/bold]")


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------


@spends_credits(True)
@movie.command("run")
@click.argument(
    "manifest_path", metavar="MANIFEST", type=click.Path(dir_okay=False, path_type=Path)
)
@click.option("--profile", default=None, help="Profile name (overrides default).")
@no_max_credits_option
@click.option(
    "--max-credits",
    type=click.IntRange(min=0),
    default=None,
    help="Refuse before submit if Flow's quote exceeds this per-command cap.",
)
@click.option(
    "--out-dir",
    "out_dir_override",
    default=None,
    type=click.Path(file_okay=False, path_type=Path),
    help="Override output directory from the manifest.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Print the pending video operation plan; make no API calls.",
)
@click.option(
    "--continue-on-error/--fail-fast",
    "continue_on_error",
    default=True,
    show_default=True,
    help=(
        "On scene failure: --continue-on-error attempts remaining scenes (default); "
        "--fail-fast stops immediately."
    ),
)
@click.option(
    "--stitch",
    is_flag=True,
    default=False,
    help=(
        "After generating, hard-concat all clips into one PREVIEW mp4 "
        "(ffmpeg, no transitions). Not a deliverable."
    ),
)
@browser_visibility_option()
def run(
    manifest_path: Path,
    profile: str | None,
    out_dir_override: Path | None,
    dry_run: bool,
    continue_on_error: bool,
    stitch: bool,
    max_credits: int | None,
) -> None:
    """Execute a movie.toml — compose prompts and generate every scene.

    On the first run every scene is generated from scratch. On subsequent runs
    the sibling <manifest>-state.json is consulted (keyed on scene.id) and
    already-completed scenes are skipped, making the command safe to re-run
    after a crash or interruption. A versioned handoff manifest is always
    written at the end.

    \b
    Examples:
      gflow movie run movie.toml
      gflow movie run movie.toml --dry-run
      gflow movie run movie.toml --fail-fast --out-dir ./out/film1
      gflow movie run movie.toml --stitch
    """
    manifest_path = manifest_path.expanduser().resolve()
    try:
        manifest = MovieManifest.from_toml_path(manifest_path)
    except ConfigurationError as exc:
        console.print(f"[red]Manifest error:[/red] {escape(str(exc))}")
        sys.exit(11)

    settings = get_settings()
    effective_max_credits = resolve_max_credits(max_credits, settings.max_credits)
    out_dir = resolve_batch_output_dir(
        cli_override=out_dir_override,
        config_value=manifest.output_dir,
        output_root=settings.output_dir,
        kind="videos",
    ).resolve()

    state_path = MovieState.state_path_for(manifest_path)
    state = MovieState.load(state_path, title=manifest.title, project=manifest.project)

    _print_header(manifest, out_dir=out_dir, dry_run=dry_run)

    if dry_run:
        _print_plan(manifest, state, max_credits=effective_max_credits)
        return

    profile_name = _resolve_profile(profile)
    pdir = _make_provider_dir(profile_name)

    async def _run_cli() -> None:
        partial = await _run_movie(
            manifest=manifest,
            state=state,
            state_path=state_path,
            profile_name=profile_name,
            profile_dir=pdir,
            out_dir=out_dir,
            continue_on_error=continue_on_error,
            stitch=stitch,
            max_credits=effective_max_credits,
        )
        if partial:
            # #1717: some scenes delivered, not all — the same contract as a partial image run.
            raise SystemExit(PARTIAL_RESULT_EXIT_CODE)

    run_with_handlers(_run_cli, cli_command=_COMMAND)


# ---------------------------------------------------------------------------
# Dry-run plan printer
# ---------------------------------------------------------------------------


def _print_header(manifest: MovieManifest, *, out_dir: Path, dry_run: bool) -> None:
    tag = " [dim](dry-run)[/dim]" if dry_run else ""
    console.print(f"\n[bold]gflow movie run[/bold]{tag} · [bold]{manifest.title}[/bold]")
    console.print(f"  project:    {manifest.project}")
    console.print(f"  output_dir: [dim]{out_dir}[/dim]")
    console.print(f"  characters: {len(manifest.characters)}  scenes: {len(manifest.scenes)}")


def _style_tag(s: Scene, style: StyleSpec) -> str:
    """Return the resolved-style fragment for the plan line, or ''."""
    bits: list[str] = []
    if s.style_variant:
        bits.append(f"style={s.style_variant}")
    elif style.suffix:
        bits.append("style=base")
    if s.style_suffix:
        bits.append("+style_suffix")
    return ("  " + " ".join(bits)) if bits else ""


def _format_scene_line(
    s: Scene, style: StyleSpec, *, done: bool, stale: bool, fetch: bool = False
) -> str:
    """Return the single-line plan summary for one scene."""
    mode = "r2v" if s.characters else "t2v"
    refs = f"  refs=\\[{', '.join(s.characters)}]" if s.characters else ""
    framing_tag = f"  {s.framing}" if s.framing else ""
    model_tag = f"  {s.model}" if s.model else ""
    dur_tag = f"  {s.duration}s" if s.duration else ""
    if done and fetch:
        status = "fetch (billed, not downloaded)"
    elif done:
        status = "[dim]skip (done)[/dim]"
    elif stale:
        status = "pending (re-run: style changed)"
    else:
        status = "pending"
    style_tag = _style_tag(s, style)
    return f"    \\[{mode}] {s.id!r}{framing_tag}{model_tag}{dur_tag}{refs}{style_tag}  {status}"


def _print_plan(
    manifest: MovieManifest, state: MovieState, *, max_credits: int | None = None
) -> None:
    console.print("\n[bold]Plan:[/bold]")

    # Characters (text identity only in P1)
    if manifest.characters:
        console.print("\n  Characters:")
        for name, c in manifest.characters.items():
            console.print(f"    {name!r}  [dim]({c.identity})[/dim]")
    else:
        console.print("\n  Characters: [dim]none[/dim]")

    # Scenes
    console.print("\n  Scenes:")
    pending_operations = 0
    for s in manifest.scenes:
        done_state = state.scenes.get(s.id)
        done = False
        stale = False
        if done_state is not None and done_state.status == "completed":
            stale = done_state.is_stale_for(compose_prompt(manifest.style, s, manifest.characters))
            done = not stale
        if not done:
            pending_operations += 1
        fetch = done and done_state is not None and _needs_fetch(done_state)
        console.print(_format_scene_line(s, manifest.style, done=done, stale=stale, fetch=fetch))

    operation_noun = "operation" if pending_operations == 1 else "operations"
    console.print(f"\n  {pending_operations} pending video {operation_noun}")
    if max_credits is not None:
        console.print(f"  max credits: {max_credits}")
    console.print(
        "  Video operations may consume credits. Current cost varies by model, duration, "
        "account tier, and Flow policy; check Google Flow before submitting."
    )


# ---------------------------------------------------------------------------
# Core async orchestrator
# ---------------------------------------------------------------------------


# A card-set signature: (title, text, refs, enabled) per card, order-independent.
# Comparing signatures lets consecutive scenes that resolve to the *same* brief
# skip a redundant fetch + reference re-upload + PATCH (the common case, where
# every scene shares the global cards and adds no per-scene override).
_CardSetSignature = tuple[tuple[str, str, tuple[str, ...], bool], ...]


@dataclass
class _BriefSyncCache:
    """Per-run memo of the last brief card-set synced to the project.

    ``_sync_scene_instructions`` runs once per scene, but a movie's scenes usually
    share one global card set. Without this memo every scene would re-fetch the
    brief, re-upload each local reference image, and re-PATCH the identical set —
    N round-trips and N uploads for a set that never changed. Storing the last
    synced signature turns that into one sync for the whole run (plus one extra
    per scene that genuinely overrides the brief, and one to restore it after).
    """

    signature: _CardSetSignature | None = None


async def _sync_scene_instructions(
    client: FlowApiClient,
    project_id: str,
    global_cards: tuple[ManifestCard, ...],
    scene_inst: SceneInstructions | None,
    cache: _BriefSyncCache,
) -> None:
    """Full-sync the scene's effective brief card set to the project.

    The manifest is authoritative: the PATCH **replaces** the project's cards with
    exactly this set (like ``gflow instructions apply``), so any card a user added
    out-of-band in the Flow web UI that is not in the manifest is removed. This
    keeps a version-controlled ``movie.toml`` reproducible; see ``docs/MOVIE.md``.

    ``cache`` skips the fetch/upload/PATCH when the effective set is byte-for-byte
    the set the previous scene already synced.
    """
    cards_map: dict[str, ManifestCard] = {c.title.casefold(): c for c in global_cards}

    if scene_inst is not None:
        for title in scene_inst.disable:
            key = title.casefold()
            if key in cards_map:
                cards_map[key] = ManifestCard(
                    title=cards_map[key].title,
                    text=cards_map[key].text,
                    ref=cards_map[key].ref,
                    enabled=False,
                )
        for c in scene_inst.card:
            cards_map[c.title.casefold()] = c

    if not cards_map:
        return

    # Skip the network work when this scene's brief is identical to the last synced
    # one. Computed before any I/O so an unchanged set costs nothing.
    desired_sig: _CardSetSignature = tuple(
        (mc.title, mc.text, tuple(mc.ref), mc.enabled) for _, mc in sorted(cards_map.items())
    )
    if desired_sig == cache.signature:
        return

    # Read-modify-write: fetch first to preserve each card's stable server id.
    brief = await client.get_agent_info(project_id)
    server_cards_map = {c.resolved_title().casefold(): c for c in brief.cards}

    # Imported at call time (not module top) so tests can patch
    # ``gflow_cli.cli_instructions.classify_refs`` and it takes effect here.
    from gflow_cli.cli_instructions import build_card, classify_refs

    final_cards: list[AgentInstruction] = []
    for key, manifest_card in cards_map.items():
        image_ids, char_ids = await classify_refs(client, project_id, manifest_card.ref)

        server_card = server_cards_map.get(key)
        card_id = server_card.id if server_card else ""

        final_cards.append(
            build_card(
                title=manifest_card.title,
                text=manifest_card.text,
                image_ids=image_ids,
                char_ids=char_ids,
                enabled=manifest_card.enabled,
                card_id=card_id,
            )
        )

    await client.patch_agent_info(project_id, enabled=True, cards=tuple(final_cards))
    cache.signature = desired_sig


def _preserve_movie_cap_partials(
    exc: Exception,
    manifest: MovieManifest,
    state: MovieState,
    run_media_ids: list[str],
) -> None:
    if isinstance(exc, CreditCapExceededError):
        completed = [
            state.scenes[scene.id].media_id
            for scene in manifest.scenes
            if scene.id in state.scenes
            and state.scenes[scene.id].status == "completed"
            and state.scenes[scene.id].media_id
            and state.scenes[scene.id].media_id in run_media_ids
        ]
        preserve_credit_cap_partials(exc, completed)


@dataclass(frozen=True)
class MovieRunContext:
    manifest: MovieManifest
    state: MovieState
    state_path: Path
    profile_name: str
    profile_dir: Path
    out_dir: Path
    brief_cache: _BriefSyncCache
    budget: CreditBudget
    # Errors a continue-on-error run swallowed; the first is raised when nothing was delivered.
    errors: list[BaseException] = field(default_factory=list[BaseException])
    # Media ids Flow accepted in this run, attached to that raised error.
    run_media_ids: list[str] = field(default_factory=list[str])


def _on_disk(scene_state: SceneState) -> bool:
    """The scene's clip is stored. A cloud ``local_path`` is trusted as stored: checking it
    would re-download every run."""
    path = scene_state.local_path
    return bool(path) and (is_cloud_path(path) or Path(path).is_file())


def _needs_fetch(scene_state: SceneState) -> bool:
    """#1717: Flow billed the scene (it has a media id) but its clip is not on disk."""
    return (
        scene_state.status == "completed"
        and bool(scene_state.media_id)
        and not _on_disk(scene_state)
    )


async def _fetch_billed_clip(
    client: FlowApiClient, scene: Scene, scene_state: SceneState, context: MovieRunContext
) -> None:
    """#1717: download a billed scene's clip by its media id. Submits nothing, spends nothing.

    shortcut: writes to the local output dir even under a cloud ``storage_uri``, like
    ``gflow data download``; route it through the storage layer if a user needs cloud here.
    """
    media_id = scene_state.media_id
    console.print(f"  Scene {scene.id!r} — billed, not downloaded; fetching {media_id}…")
    try:  # the catalog row, as `gflow data download` uses it: its project id comes first
        asset = resolve_asset(media_id, profile=context.profile_name, route="movie.run")
    except DataStoreError:
        asset = None
    project_id = (asset.flow_project_id if asset else None) or context.manifest.project
    try:
        clip = await recover_clip(
            client.page, project_id=project_id, media_id=media_id, out_dir=context.out_dir
        )
    except (
        GFlowError,
        ValueError,
        OSError,
        *retryable_engine_errors(),
    ) as exc:  # OSError: TimeoutError
        log.warning(
            "movie.refetch_failed",
            scene_id=scene.id,
            media_id=media_id,
            error_class=type(exc).__name__,
        )
        context.errors.append(_typed_fetch_error(exc, media_id))
        console.print(f"    [yellow]Fetch failed:[/yellow] {escape(str(exc))}")
        return
    context.state.scenes[scene.id] = replace(
        scene_state, local_path=str(clip.path), flow_operation_id=clip.workflow_id
    )
    context.state.save(context.state_path)
    if asset is not None:
        try:  # the local_files row, so `gflow data list` sees the copy
            record_local_file(asset, clip.path, clip.bytes)
        except (DataStoreError, OSError) as exc:
            log.warning("movie.refetch_not_catalogued", media_id=media_id, error=str(exc))
    console.print(f"    saved: {clip.path}")


def _typed_fetch_error(exc: BaseException, media_id: str) -> GFlowError:
    """A fetch failure as a GFlowError, so a run that delivered nothing exits with a typed
    code. The clip is billed and still in Flow."""
    if isinstance(exc, GFlowError):
        return exc
    typed = MediaDownloadError(
        media_id=media_id,
        detail=f"fetching billed clip {media_id} failed ({type(exc).__name__})",
        remediation_hint=recoverable_clip_hint(media_id),
        retryable=False,
    )
    typed.__cause__ = exc
    return typed


def _record_scene_success(
    video_result: Any,
    scene: Scene,
    prompt: str,
    reference_entities: tuple[str, ...],
    context: MovieRunContext,
    run_media_ids: list[str] | None,
) -> None:
    if run_media_ids is not None:
        run_media_ids.append(video_result.status.media_id)
    local_path_str = str(video_result.local_path) if video_result.local_path is not None else None
    context.state.scenes[scene.id] = SceneState(
        media_id=video_result.status.media_id,
        flow_operation_id=video_result.flow_operation_id,
        local_path=local_path_str,
        status="completed",
        prompt=prompt,
        consistency_method="entity" if reference_entities else "text",
        style_hash=resume_hash(prompt),
    )
    context.state.save(context.state_path)
    try:
        context.budget.record_spend(video_result.quoted_credits)
    except CreditCapExceededError as exc:
        exc.completed_media_ids = [video_result.status.media_id]
        raise


def _handle_scene_failure(
    exc: Exception,
    scene: Scene,
    prompt: str,
    reference_entities: tuple[str, ...],
    context: MovieRunContext,
    run_media_ids: list[str] | None,
) -> None:
    scene_media_ids = getattr(exc, "completed_media_ids", [])
    billed_quote = getattr(exc, "quoted_credits", None)
    prior_work_billed = bool(set(run_media_ids or []) - set(scene_media_ids)) or (
        bool(scene_media_ids) and not isinstance(exc, CreditCapExceededError)
    )
    if run_media_ids is not None:
        run_media_ids.extend(
            media_id for media_id in scene_media_ids if media_id not in run_media_ids
        )
    if context.budget.remaining is not None and (billed_quote is not None or scene_media_ids):
        if billed_quote is None:
            context.budget.remaining = 0
        else:
            context.budget.record_spend(billed_quote)
    _preserve_movie_cap_partials(exc, context.manifest, context.state, run_media_ids or [])
    mark_prior_work_billed(exc, prior_work_billed)
    log.error(
        "movie.scene_failed",
        scene_id=scene.id,
        error=str(exc),
        exc_info=True,
    )
    if reference_entities and isinstance(exc, WireFormatError):
        failed_method = "degraded"
    else:
        failed_method = "text"
    context.state.scenes[scene.id] = SceneState(
        media_id=scene_media_ids[0] if scene_media_ids else "",
        flow_operation_id=None,
        local_path=None,
        # A content-safety refusal rendered nothing; other billed failures (a failed
        # download, a timeout) may have a clip in Flow, so the scene stays fetchable (#1717).
        status=(
            "completed" if scene_media_ids and not isinstance(exc, ContentPolicyError) else "failed"
        ),
        prompt=prompt,
        consistency_method=failed_method,
        style_hash=resume_hash(prompt),
    )
    context.state.save(context.state_path)


async def _run_one_scene(
    *,
    client: FlowApiClient,
    recorder: OperationRecorder,
    scene: Scene,
    context: MovieRunContext,
    generated_any: bool,
    run_media_ids: list[str] | None = None,
    continue_on_error: bool,
) -> Path | None:
    """Generate one scene clip and persist its state.

    Returns the local video path on success, ``None`` on a handled failure
    (continue_on_error).  Re-raises on an unhandled failure (fail-fast).
    """
    prompt = compose_prompt(context.manifest.style, scene, context.manifest.characters)
    reference_entities: tuple[str, ...] = ()

    try:
        reference_entities = _resolve_entities(scene, context.manifest, context.state)
        reference_entity_names = _resolve_entity_names(scene, context.manifest)
        if generated_any:
            await asyncio.sleep(5)

        await _sync_scene_instructions(
            client=client,
            project_id=context.manifest.project,
            global_cards=context.manifest.instructions,
            scene_inst=scene.instructions,
            cache=context.brief_cache,
        )

        video_result = await _generate_scene(
            client=client,
            recorder=recorder,
            scene=scene,
            prompt=prompt,
            reference_entities=reference_entities,
            reference_entity_names=reference_entity_names,
            reference_audio=None,
            profile_name=context.profile_name,
            profile_dir=context.profile_dir,
            out_dir=context.out_dir,
            project_id=context.manifest.project,
            max_credits=context.budget.max_credits,
        )
        _record_scene_success(
            video_result, scene, prompt, reference_entities, context, run_media_ids
        )
        console.print(f"    saved: {video_result.local_path}")
        return video_result.local_path

    except Exception as exc:
        _handle_scene_failure(
            exc,
            scene,
            prompt,
            reference_entities,
            context,
            run_media_ids,
        )
        if continue_on_error and not isinstance(exc, CreditCapExceededError):
            console.print(f"    [red]Scene failed:[/red] {escape(str(exc))}")
            context.errors.append(exc)
            return None
        if run_media_ids and isinstance(exc, GFlowError):
            exc.completed_media_ids = list(run_media_ids)
        raise


def _write_handoff(
    manifest: MovieManifest,
    state: MovieState,
    state_path: Path,
    out_dir: Path,
    include_prompts: bool,
) -> None:
    """Write the versioned handoff manifest alongside the state file."""
    handoff = build_handoff(manifest, state, out_dir=out_dir, include_prompts=include_prompts)
    handoff_path = state_path.with_name(state_path.stem.replace("-state", "") + "-handoff.json")
    handoff_path.parent.mkdir(parents=True, exist_ok=True)
    handoff_path.write_text(json.dumps(handoff, indent=2, ensure_ascii=False), encoding="utf-8")
    console.print(f"  handoff: {handoff_path}")


async def _run_movie(
    *,
    manifest: MovieManifest,
    state: MovieState,
    state_path: Path,
    profile_name: str,
    profile_dir: Path,
    out_dir: Path,
    continue_on_error: bool,
    stitch: bool = False,
    max_credits: int | None = None,
) -> bool:
    """Run the movie; True when it ended partial (some scenes delivered, not all).

    A run that delivered no scene raises the first scene error it swallowed (#1717).
    """
    settings = get_settings()
    if stitch:
        # ffmpeg concatenates the clips from disk (#1008).
        refuse_cloud_storage_for_local_file(settings.storage_uri, "movie run --stitch")
    recorder = OperationRecorder.open(settings)
    include_prompts = getattr(settings, "history_prompts", "store") == "store"
    budget = CreditBudget(max_credits)
    errors: list[BaseException] = []
    run_media_ids: list[str] = []

    try:
        # A run with any UI scene launches headed for the whole run (SCENARIO.md row 34),
        # except a plain movie, a measured headless UI surface (#1554).
        routes = _planned_routes(manifest, max_credits)
        visibility = await video_client_visibility(settings, profile_dir, routes)
        plain = _plain_movie(manifest) and settings.flow_host != "labs.google"
        if plain:
            visibility = ui_surface_visibility(settings, _COMMAND)
        async with FlowApiClient(
            profile_dir=profile_dir,
            out_dir=out_dir,
            visibility=visibility,
            measured_ui_surface=plain and visibility is BrowserVisibility.HEADLESS,
        ) as client:
            # ------------------------------------------------------------------
            # Phase 1: Characters — create native (entity-identity) characters.
            # text-identity characters need no creation; they are folded into
            # the composed prompt. entity-identity characters become a Flow
            # CHARACTER entity (face + optional body + optional embedded voice)
            # whose id is later attached as a reference to R2V scenes.
            # ------------------------------------------------------------------
            await _create_movie_characters(
                client=client,
                recorder=recorder,
                manifest=manifest,
                state=state,
                state_path=state_path,
                profile_name=profile_name,
                profile_dir=profile_dir,
            )

            # ------------------------------------------------------------------
            # Scenes — one scene = one clip = one generation
            # ------------------------------------------------------------------
            context = MovieRunContext(
                manifest=manifest,
                state=state,
                state_path=state_path,
                profile_name=profile_name,
                profile_dir=profile_dir,
                out_dir=out_dir,
                # One memo for the whole run so scenes sharing a brief sync it once.
                brief_cache=_BriefSyncCache(),
                budget=budget,
                errors=errors,
                run_media_ids=run_media_ids,
            )
            await _run_scenes(client, recorder, context, continue_on_error=continue_on_error)

    finally:
        recorder.close()
        # Always write the handoff manifest (pure projection of run state).
        _write_handoff(manifest, state, state_path, out_dir, include_prompts)

    delivered = _print_summary(manifest=manifest, state=state)

    if stitch:
        completed = [Path(s.local_path) for s in delivered if s.local_path]
        if len(completed) >= 2:
            preview = out_dir / "preview.mp4"
            _ffmpeg_concat(completed, preview)
            if preview.exists():
                console.print(f"  [dim]stitch preview:[/dim] {preview}")
        else:
            console.print("  [dim]stitch skipped — need ≥2 completed clips.[/dim]")

    return _is_partial(delivered, manifest, errors, run_media_ids)


def _is_partial(
    delivered: list[SceneState],
    manifest: MovieManifest,
    errors: list[BaseException],
    run_media_ids: list[str],
) -> bool:
    """#1717: False when every scene is on disk, True when some are; none raises the first error.

    The raised error carries every media id this run billed, like the fail-fast path.
    """
    if len(delivered) == len(manifest.scenes):
        return False
    if not delivered and errors:
        error = errors[0]
        if run_media_ids and isinstance(error, GFlowError):
            error.completed_media_ids = list(run_media_ids)
            mark_prior_work_billed(error, True)
        raise error
    return True


async def _run_scenes(
    client: FlowApiClient,
    recorder: OperationRecorder,
    context: MovieRunContext,
    *,
    continue_on_error: bool,
) -> None:
    """Scenes — one scene = one clip = one generation; then fetch billed clips not on disk."""
    console.print("\n[bold]Scenes[/bold]")
    # Collected before any generation runs, so a cap or fail-fast stop on an earlier scene
    # still fetches a later billed one.
    to_fetch = _billed_clips_to_fetch(context)

    try:
        await _generate_scenes(client, recorder, context, continue_on_error)
    except Exception:
        await _fetch_billed_clips(client, to_fetch, context)
        raise
    await _fetch_billed_clips(client, to_fetch, context)


def _billed_clips_to_fetch(context: MovieRunContext) -> list[tuple[Scene, SceneState]]:
    """Unchanged scenes Flow billed whose clip is not on disk (#1717)."""
    manifest, state = context.manifest, context.state
    found: list[tuple[Scene, SceneState]] = []
    for scene in manifest.scenes:
        scene_state = state.scenes.get(scene.id)
        if (
            scene_state is not None
            and _needs_fetch(scene_state)
            and not scene_state.is_stale_for(
                compose_prompt(manifest.style, scene, manifest.characters)
            )
        ):
            found.append((scene, scene_state))
    return found


async def _fetch_billed_clips(
    client: FlowApiClient, to_fetch: list[tuple[Scene, SceneState]], context: MovieRunContext
) -> None:
    # After the generations: a clip's route replaces the page (migrated_recover).
    for scene, scene_state in to_fetch:
        await _fetch_billed_clip(client, scene, scene_state, context)


async def _generate_scenes(
    client: FlowApiClient,
    recorder: OperationRecorder,
    context: MovieRunContext,
    continue_on_error: bool,
) -> None:
    """Generate each pending scene in order; completed scenes are skipped or fetched."""
    manifest, state = context.manifest, context.state
    generated_any = False
    for scene in manifest.scenes:
        scene_state = state.scenes.get(scene.id)
        if scene_state is not None and scene_state.status == "completed":
            prompt_now = compose_prompt(manifest.style, scene, manifest.characters)
            if scene_state.is_stale_for(prompt_now):
                console.print(
                    f"  Scene {scene.id!r} — prompt/style changed since last run; regenerating."
                )
            else:
                if not _needs_fetch(scene_state):
                    console.print(f"  [dim]Scene {scene.id!r} — already generated, skipping.[/dim]")
                generated_any = True
                continue

        console.print(f"\n  Generating scene [bold]{scene.id!r}[/bold]…")
        await _run_one_scene(
            client=client,
            recorder=recorder,
            scene=scene,
            context=context,
            generated_any=generated_any,
            run_media_ids=context.run_media_ids,
            continue_on_error=continue_on_error,
        )
        generated_any = True


# ---------------------------------------------------------------------------
# Character creation helper (entity identity)
# ---------------------------------------------------------------------------


async def _create_movie_characters(
    *,
    client: FlowApiClient,
    recorder: OperationRecorder,
    manifest: MovieManifest,
    state: MovieState,
    state_path: Path,
    profile_name: str,
    profile_dir: Path,
) -> None:
    entity_chars = [
        char
        for char in manifest.characters.values()
        if char.identity == "entity" and char.name not in state.characters
    ]
    if entity_chars:
        console.print("\n[bold]Characters[/bold]")
    for char in entity_chars:
        console.print(f"\n  Creating character [bold]{char.name}[/bold]…")
        await _create_character(
            client=client,
            recorder=recorder,
            char=char,
            project_id=manifest.project,
            profile_name=profile_name,
            profile_dir=profile_dir,
            state=state,
            state_path=state_path,
        )


async def _create_character(
    *,
    client: FlowApiClient,
    recorder: OperationRecorder,
    char: Character,
    project_id: str,
    profile_name: str,
    profile_dir: Path,
    state: MovieState,
    state_path: Path,
) -> None:
    """Create one native (entity-identity) character and persist its state.

    Builds the face (slot 0) and optional body (slot 1) image requests, runs
    the persist-before-spend ``character_create`` saga (forwarding the
    manifest character's ``voice`` so it is embedded on the entity — the
    preferred identity-carrying path, council C2), then records the resulting
    ``entity_id`` + downloaded image paths to the crash-recoverable run state
    immediately (persist-before-spend discipline).
    """
    # identity == "entity" guarantees a face_prompt (validated in the manifest
    # parser), so this is never None for the characters we create here.
    face = CharacterImageRequest(
        prompt=char.face_prompt or "",
        model=char.model,
        image_reference_index=0,
    )
    body: CharacterImageRequest | None = None
    if char.body_prompt:
        body = CharacterImageRequest(
            prompt=char.body_prompt,
            model=char.model,
            image_reference_index=1,
        )

    result = await character_create(
        client,
        recorder,
        profile_name=profile_name,
        profile_dir=profile_dir,
        project_id=project_id,
        name=char.name,
        face=face,
        body=body,
        voice=char.voice,
    )

    image_paths: list[str | None] = []
    for p in result.image_paths:
        if p is None:
            image_paths.append(None)
        elif hasattr(p, "as_posix"):
            image_paths.append(p.as_posix())  # type: ignore[union-attr]
        else:
            image_paths.append(str(p))

    state.characters[char.name] = CharacterState(
        entity_id=result.entity_id,
        image_paths=image_paths,
    )
    state.save(state_path)
    console.print(f"    entity_id: {result.entity_id}")
    for slot, p in enumerate(image_paths):
        if slot == 0:
            label = "face"
        elif slot == 1:
            label = "body"
        else:
            label = f"slot{slot}"
        path_display = p or "(unavailable)"
        console.print(f"    {label}: {path_display}")


def _resolve_entities(
    scene: Scene,
    manifest: MovieManifest,
    state: MovieState,
) -> tuple[str, ...]:
    """Resolve a scene's entity-identity characters to their created entity ids.

    For each character named by *scene* whose manifest identity is ``"entity"``,
    look up its ``entity_id`` in the run state.  Raises :class:`ConfigurationError`
    (pre-flight fail-loud) if an entity-identity character was never created —
    the reference is never silently dropped (council C4).  text-identity
    characters contribute no entities (they are folded into the prompt).
    """
    entities: list[str] = []
    for name in scene.characters:
        char = manifest.characters.get(name)
        if char is None or char.identity != "entity":
            continue
        cstate = state.characters.get(name)
        if cstate is None or not cstate.entity_id:
            msg = (
                f"Scene {scene.id!r} references entity-identity character {name!r} "
                "but no entity was created for it (missing entity_id in run state)."
            )
            raise ConfigurationError(msg)
        entities.append(cstate.entity_id)
    return tuple(entities)


def _resolve_entity_names(
    scene: Scene,
    manifest: MovieManifest,
) -> tuple[str, ...]:
    """Return the display names of entity-identity characters named by *scene*.

    Parallel to :func:`_resolve_entities` — produces the same characters in the
    same order, but returns the character *name* (display name) rather than the
    entity id.  These names are passed to the UI picker so it can select tiles
    by their visible label instead of a UUID (which the picker never displays).
    text-identity characters are excluded (they produce no entity reference).
    """
    names: list[str] = []
    for name in scene.characters:
        char = manifest.characters.get(name)
        if char is None or char.identity != "entity":
            continue
        names.append(name)
    return tuple(names)


# ---------------------------------------------------------------------------
# Scene generation helper
# ---------------------------------------------------------------------------


def _scene_request(
    scene: Scene,
    prompt: str,
    *,
    reference_entities: tuple[str, ...] = (),
    reference_entity_names: tuple[str, ...] = (),
    max_credits: int | None = None,
) -> GenerateVideoRequest:
    # R2V needs at least one reference (image or, in P2, entity). P1 has none,
    # so a named-character scene degrades to T2V (text identity in the prompt).
    use_r2v = bool(scene.characters) and bool(reference_entities)
    return GenerateVideoRequest(
        prompt=prompt,
        mode=Mode.R2V if use_r2v else Mode.T2V,
        aspect=Aspect.from_cli(scene.aspect),
        model=VideoModel.from_cli(scene.model),
        duration=scene.duration,
        count=scene.count,
        reference_entities=reference_entities,
        reference_entity_names=reference_entity_names,
        max_credits=max_credits,
    )


def _plain_movie(manifest: MovieManifest) -> bool:
    """No characters and no instruction cards: every scene is a prompt-only clip, the
    measured headless ``movie run`` surface (#1554)."""
    return not (
        manifest.characters
        or manifest.instructions
        or any(s.characters or s.instructions for s in manifest.scenes)
    )


def _planned_routes(manifest: MovieManifest, max_credits: int | None) -> list[Route]:
    """The route of every scene, in order, decided before launch."""
    return [_planned_scene_route(manifest, scene, max_credits) for scene in manifest.scenes]


def _planned_scene_route(manifest: MovieManifest, scene: Scene, max_credits: int | None) -> Route:
    """The route a scene takes, decided before launch.

    Characters (created or attached in the Flow UI) and instruction cards need the UI; any
    other scene routes on its request.
    """
    if not _plain_movie(manifest):
        return Route.UI
    prompt = compose_prompt(manifest.style, scene, manifest.characters)
    return video_route(_scene_request(scene, prompt, max_credits=max_credits))


async def _generate_scene(
    *,
    client: FlowApiClient,
    recorder: OperationRecorder,
    scene: Scene,
    prompt: str,
    reference_entities: tuple[str, ...] = (),
    reference_entity_names: tuple[str, ...] = (),
    reference_audio: str | None = None,
    profile_name: str,
    profile_dir: Path,
    out_dir: Path,
    project_id: str | None = None,
    max_credits: int | None = None,
) -> Any:
    """Generate one clip for *scene* using the pre-composed *prompt*.

    Signature is pinned (P2 fills ``reference_entities`` / ``reference_audio``).
    Mode is R2V when the scene names characters AND references are present;
    in P1 identity is text (no references), so character scenes still submit as
    T2V with the character description embedded in the composed prompt. P2 adds
    ``reference_entities`` which flips these scenes to R2V.
    """
    del reference_audio  # reserved for P2 (native identity / voice)
    request = _scene_request(
        scene,
        prompt,
        reference_entities=reference_entities,
        reference_entity_names=reference_entity_names,
        max_credits=max_credits,
    )

    started_media_ids: list[str] = []

    def on_started(started: VideoStarted) -> None:
        started_media_ids.append(started.media_id)
        try:
            recorder.record_started_video(
                profile_name=profile_name,
                profile_dir=profile_dir,
                request=request,
                started=started,
            )
        except DataStoreError as exc:
            log.warning("movie.persistence_failed_on_start", error=str(exc))

    try:
        result = await client.generate_video(
            req=request,
            project_id=project_id,
            out_dir=out_dir,
            download=True,
            on_started=on_started,
        )
    except Exception as exc:
        if started_media_ids:
            setattr(exc, "completed_media_ids", merged_media_ids(started_media_ids, exc))  # noqa: B010
        # #341: persist the scene failure before the per-scene handler in
        # `_run_one_scene` decides continue-vs-abort.
        record_failed_operation_safe(
            recorder,
            logger=log,
            profile_name=profile_name,
            profile_dir=profile_dir,
            command=_COMMAND,
            mode=OperationKind(request.mode.value),
            exc=exc,
            request=request,
            flow_project_id=project_id,
            flow_media_ids=started_media_ids,
        )
        raise

    try:
        recorder.record_completed_video(
            profile_name=profile_name,
            _profile_dir=profile_dir,
            request=request,
            result=result,
            cloud_storage_info=(
                cloud_info_from_path(result.local_path) if result.local_path is not None else None
            ),
        )
    except DataStoreError as exc:
        log.warning("movie.persistence_failed_on_complete", error=str(exc))

    raise_if_video_failed(result, result.status.media_id)
    return result


# ---------------------------------------------------------------------------
# Stitch preview (ffmpeg hard-concat — NOT a deliverable)
# ---------------------------------------------------------------------------


def _ffmpeg_concat(clips: list[Path], out: Path) -> None:
    """Hard-concat *clips* into *out* via the ffmpeg concat demuxer (stream copy).

    Skips with a warning if ffmpeg is not on PATH — the preview is non-essential.
    """
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        log.warning("movie.stitch_skipped_no_ffmpeg")
        console.print("  [yellow]stitch skipped — ffmpeg not found on PATH.[/yellow]")
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        for c in clips:
            f.write(f"file '{c.as_posix()}'\n")
        listfile = f.name
    try:
        # ffmpeg path comes from shutil.which and all args are fixed literals —
        # no shell, no user-controlled tokens.
        subprocess.run(  # noqa: S603  # NOSONAR
            [
                ffmpeg,
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                listfile,
                "-c",
                "copy",
                str(out),
            ],
            check=True,
        )
    finally:
        try:
            Path(listfile).unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Post-run summary
# ---------------------------------------------------------------------------


def _print_summary(*, manifest: MovieManifest, state: MovieState) -> list[SceneState]:
    """Print delivered / billed-not-downloaded / failed scenes; return the delivered ones."""
    delivered: list[SceneState] = []
    billed: list[str] = []
    failed = 0
    for scene in manifest.scenes:
        scene_state = state.scenes.get(scene.id)
        if scene_state is not None and scene_state.status == "completed":
            if _on_disk(scene_state):
                delivered.append(scene_state)
                continue
            if scene_state.media_id:
                billed.append(scene_state.media_id)
                continue
        failed += 1

    total = len(manifest.scenes)
    console.print(f"\n[bold green]Movie run complete:[/bold green] {len(delivered)}/{total} scenes")
    if billed:
        console.print(
            f"  [yellow]{len(billed)} scene(s) billed, not downloaded[/yellow] "
            f"({', '.join(billed)}) — re-run to fetch them, no new generation; "
            "if a fetch keeps failing, check the clip in the Flow project."
        )
    if failed:
        console.print(f"  [yellow]{failed} scene(s) failed[/yellow] — re-run to retry.")

    if delivered:
        console.print("\n  Completed clips:")
        for scene_state in delivered:
            console.print(f"    {scene_state.local_path}")
    return delivered
