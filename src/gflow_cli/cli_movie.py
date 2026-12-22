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
import sys
from pathlib import Path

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
)
from gflow_cli.api.image import PARTIAL_RESULT_EXIT_CODE
from gflow_cli.composition import (
    Scene,
    StyleSpec,
    compose_prompt,
)
from gflow_cli.config import get_settings
from gflow_cli.display_names import NameRuleError
from gflow_cli.errors import (
    ConfigurationError,
)
from gflow_cli.movie_manifest import (
    MovieManifest,
    MovieState,
)
from gflow_cli.paths import resolve_batch_output_dir
from gflow_cli.services.movie_run import (
    MovieRunResult,
    needs_fetch,
    run_lock,
    run_movie,
)
from gflow_cli.services.provider_media import refuse_provider_media

console = Console()
log = structlog.get_logger(__name__)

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
    try:
        state = MovieState.load(state_path, title=manifest.title, project=manifest.project)
    except ConfigurationError as exc:
        console.print(f"[red]State error:[/red] {escape(str(exc))}")
        sys.exit(11)
    try:
        manifest.check_new_character_names(state.characters)
    except NameRuleError as exc:  # #1808: a character name gflow would create
        raise click.BadParameter(str(exc)) from None

    if refs := manifest.card_refs():
        run_with_handlers(
            lambda: asyncio.to_thread(refuse_provider_media, refs, route="movie.run"),
            cli_command="movie run",
        )

    _print_header(manifest, out_dir=out_dir, dry_run=dry_run)

    if dry_run:
        _print_plan(manifest, state, max_credits=effective_max_credits)
        return

    profile_name = _resolve_profile(profile)
    pdir = _make_provider_dir(profile_name)

    async def _run_cli() -> None:
        with run_lock(manifest_path, "gflow movie run"):
            # Read again under the lock: a queued run of this manifest may have just ended.
            fresh = MovieState.load(state_path, title=manifest.title, project=manifest.project)
            result = await _run_locked(fresh)
        if result.partial:
            # #1717: some scenes delivered, not all — the same contract as a partial image run.
            raise SystemExit(PARTIAL_RESULT_EXIT_CODE)

    async def _run_locked(state: MovieState) -> MovieRunResult:
        return await run_movie(
            manifest=manifest,
            state=state,
            state_path=state_path,
            profile_name=profile_name,
            profile_dir=pdir,
            out_dir=out_dir,
            continue_on_error=continue_on_error,
            stitch=stitch,
            max_credits=effective_max_credits,
            progress=console.print,
        )

    run_with_handlers(_run_cli, cli_command="movie run")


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
    s: Scene,
    style: StyleSpec,
    *,
    done: bool,
    stale: bool,
    fetch: bool = False,
    unconfirmed: bool = False,
) -> str:
    """Return the single-line plan summary for one scene."""
    mode = "r2v" if s.characters else "t2v"
    refs = f"  refs=\\[{', '.join(s.characters)}]" if s.characters else ""
    framing_tag = f"  {s.framing}" if s.framing else ""
    model_tag = f"  {s.model}" if s.model else ""
    dur_tag = f"  {s.duration}s" if s.duration else ""
    if done and fetch:
        status = "fetch (billed, not downloaded)"
    elif unconfirmed:
        status = "skip (unconfirmed: check the Flow project)"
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
        if done_state is not None and done_state.status in ("submitted", "submitting"):
            done = True  # sent, may be billed: fetched or reported, never re-submitted
        elif done_state is not None and done_state.status == "completed":
            stale = done_state.is_stale_for(compose_prompt(manifest.style, s, manifest.characters))
            done = not stale
        if not done:
            pending_operations += 1
        fetch = done and done_state is not None and needs_fetch(done_state)
        unconfirmed = done_state is not None and done_state.status == "submitting"
        console.print(
            _format_scene_line(
                s, manifest.style, done=done, stale=stale, fetch=fetch, unconfirmed=unconfirmed
            )
        )

    operation_noun = "operation" if pending_operations == 1 else "operations"
    console.print(f"\n  {pending_operations} pending video {operation_noun}")
    if max_credits is not None:
        console.print(f"  max credits: {max_credits}")
    console.print(
        "  Video operations may consume credits. Current cost varies by model, duration, "
        "account tier, and Flow policy; check Google Flow before submitting."
    )
