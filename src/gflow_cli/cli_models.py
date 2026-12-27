"""`gflow models` (list/show) — enumerate the image + video models the CLI accepts.

The catalog is assembled from the `Model` / `VideoModel` enums, their alias
maps, and the per-model reference caps, so it can never drift from what the
generation commands actually accept. ``--json`` emits it machine-readably (the
shape a UI populates model pickers + reference-slot counts from); otherwise a
Rich table is printed. Bare `gflow models` is `gflow models list`; `gflow models
show <id>` prints one catalog entry, the same object `gflow_list_models` carries.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, cast

import click
from rich.console import Console
from rich.table import Table

from gflow_cli import json_output
from gflow_cli._cli_helpers import output_format_option, spends_credits
from gflow_cli.api import image as image_api
from gflow_cli.api import model_catalog
from gflow_cli.api import video as video_api
from gflow_cli.docs_catalog import closest_matches
from gflow_cli.image_batch import ALLOWED_MODELS as _IMAGE_CLI_MODELS
from gflow_cli.image_batch import OFFERED_MODELS
from gflow_cli.services.api_image_generation import API_MODELS
from gflow_cli.services.model_catalog import resolve_catalog

if TYPE_CHECKING:
    from collections.abc import Sequence

console = Console()


# The CLI aliases each generation command's `--model` actually accepts. The
# catalog MUST advertise only these (a UI picks one and passes it straight to
# `image t2i --model` / `video t2v --model`); listing the broader internal
# alias set would offer values the gen commands reject (Click usage error).
#   image  → image_batch.ALLOWED_MODELS (shared with cli_image's --model Choice)
#   video  → _VIDEO_CLI_MODELS (shared with cli_video's --model Choice)
_VIDEO_CLI_MODELS: tuple[str, ...] = ("omni-1.2-flash", "omni-1.2", "veo-lite", "veo-lite-lp")


class ModelChoice(click.Choice[str]):
    """``--model``: offers ``choices``, and lets a ``retired`` name through to the command's own
    check, which names the replacement (exit 11, #2068)."""

    def __init__(
        self, choices: Sequence[str], retired: Sequence[str], *, case_sensitive: bool = True
    ) -> None:
        super().__init__(choices, case_sensitive=case_sensitive)
        self._retired = frozenset(retired)

    def convert(self, value: Any, param: click.Parameter | None, ctx: click.Context | None) -> str:
        name = str(value) if self.case_sensitive else str(value).lower()
        return name if name in self._retired else super().convert(value, param, ctx)


IMAGE_MODEL_CHOICE = ModelChoice(OFFERED_MODELS, _IMAGE_CLI_MODELS)
VIDEO_MODEL_CHOICE = ModelChoice(_VIDEO_CLI_MODELS, ("omni-flash", "veo-fast", "veo-quality"))

# Aspects the video generation commands' `--aspect` Choice actually accepts.
# `video_api.aspect_choices()` returns 9:16, 16:9, AND 1:1 because the underlying
# `Aspect` enum has SQUARE — but `cli_video.py`'s `t2v` / `i2v` / `r2v` `--aspect`
# options are `click.Choice(["9:16", "16:9"])` (no 1:1). Advertising 1:1 in the
# catalog would mislead a UI into passing a value the gen command rejects.
_VIDEO_CLI_ASPECTS: tuple[str, ...] = ("9:16", "16:9")


def build_catalog(
    resolution: model_catalog.CatalogResolution | None = None,
) -> dict[str, Any]:
    """Assemble the image + video model/aspect catalog (pure, no I/O)."""
    resolved = resolution or model_catalog.CatalogResolution.static()

    def retirement(m: video_api.VideoModel | image_api.Model) -> dict[str, str | None]:
        day = resolved.retires_on(m)
        source, observed_at = resolved.model_provenance(m)
        return {
            "retires_on": day.isoformat() if day else None,
            "retires_on_source": source.value,
            "retires_on_observed_at": observed_at,
        }

    image_models = [
        {
            "name": m.value,
            "label": image_api.MODEL_LABELS[m],
            # Only aliases the `--model` Choice accepts, mapped back to this model.
            "aliases": [a for a in _IMAGE_CLI_MODELS if image_api.Model.from_cli(a) is m],
            "ref_cap": image_api.reference_cap_for(m),
            "default": m is image_api.Model.NARWHAL,
            "providers": [
                *([] if m in model_catalog.RETIRED else ["flow"]),
                *(["gemini"] if m in API_MODELS else []),
            ],
            **retirement(m),
        }
        for m in image_api.Model
        if m not in model_catalog.RETIRED or m in API_MODELS
    ]
    image_aspects = [
        {"ratio": ratio, "wire": wire} for ratio, wire in image_api.aspect_choices().items()
    ]
    video_models: list[dict[str, Any]] = []
    for m in video_api.VideoModel:
        if m in model_catalog.RETIRED:
            continue
        video_models.append(
            {
                "name": m.value,
                # Only aliases the `--model` Choice accepts, mapped back to this model.
                "aliases": [a for a in _VIDEO_CLI_MODELS if video_api.VideoModel.from_cli(a) is m],
                "ref_cap": video_api.reference_cap_for(m),  # applies to r2v
                "max_duration": video_api.max_duration_for(m),
                "durations": list(video_api.duration_choices_for(m)),
                # #1375: the day Flow retires this model (ISO date), or null, plus provenance.
                **retirement(m),
            }
        )
    # Only aspects the `--aspect` Choice accepts (see _VIDEO_CLI_ASPECTS).
    video_aspects = [
        {"ratio": ratio, "wire": wire}
        for ratio, wire in video_api.aspect_choices().items()
        if ratio in _VIDEO_CLI_ASPECTS
    ]
    return {
        "image": {"models": image_models, "aspects": image_aspects},
        "video": {
            "models": video_models,
            "aspects": video_aspects,
            "tiers": [t.value for t in video_api.Tier],
        },
        "provenance": resolved.provenance_dict(),
    }


_format_flag = output_format_option(help="Output format (json|table|id).")
_profile_flag = click.option(
    "--profile",
    default=None,
    help="Profile for live retirement dates from Flow's model catalog (falls back to static).",
)
_refresh_flag = click.option(
    "--refresh",
    is_flag=True,
    default=False,
    help="Bypass the 24 h local snapshot and read Flow's live catalog (no browser, no spend).",
)


@spends_credits(False)
@click.group("models", invoke_without_command=True)
@_format_flag
@_profile_flag
@_refresh_flag
@click.pass_context
def models(
    ctx: click.Context,
    output_format: str,
    as_json: bool,
    profile: str | None,
    refresh: bool,
) -> None:
    """List the image + video models, their aliases, and reference caps.

    Bare `gflow models` is `gflow models list`.
    """
    if ctx.invoked_subcommand is None:
        ctx.invoke(
            models_list,
            output_format=output_format,
            as_json=as_json,
            profile=profile,
            refresh=refresh,
        )


@spends_credits(False)
@models.command("list")
@_format_flag
@_profile_flag
@_refresh_flag
@click.pass_context
def models_list(
    ctx: click.Context,
    output_format: str,
    as_json: bool,
    profile: str | None,
    refresh: bool,
) -> None:
    """List the image + video models, their aliases, and reference caps."""
    resolved = asyncio.run(
        resolve_catalog(
            profile=_effective_profile(ctx, profile),
            refresh=_effective_refresh(ctx, refresh),
        )
    )
    catalog = build_catalog(resolved)
    fmt = output_format if output_format != "table" else (_group_format(ctx) or output_format)
    if fmt == "json":
        json_output.emit(catalog)
        return
    elif fmt == "id":
        all_models = cast(list[dict[str, Any]], catalog["image"]["models"]) + cast(
            list[dict[str, Any]], catalog["video"]["models"]
        )
        for entry in all_models:
            click.echo(entry["name"])
        return
    _render_catalog(catalog)


@spends_credits(False)
@models.command("show")
@click.argument("model_id")
@_format_flag
@_profile_flag
@_refresh_flag
@click.pass_context
def models_show(
    ctx: click.Context,
    model_id: str,
    output_format: str,
    as_json: bool,
    profile: str | None,
    refresh: bool,
) -> None:
    """Show one model by name or any spelling `--model` accepts."""
    # A typo exits 2 before any catalog read (which can be a network call).
    find_model(build_catalog(model_catalog.CatalogResolution.static()), model_id)
    resolved = asyncio.run(
        resolve_catalog(
            profile=_effective_profile(ctx, profile),
            refresh=_effective_refresh(ctx, refresh),
        )
    )
    catalog = build_catalog(resolved)
    kind, entry = find_model(catalog, model_id)
    fmt = output_format if output_format != "table" else (_group_format(ctx) or output_format)
    if fmt == "json":
        json_output.emit(entry)
        return
    elif fmt == "id":
        click.echo(entry["name"])
        return
    _render_model(catalog, kind, entry)


def _group_format(ctx: click.Context) -> str | None:
    """`gflow models -o id show X` must inherit parent format."""
    if not ctx.parent:
        return None
    parent_fmt = ctx.parent.params.get("output_format")
    if parent_fmt and parent_fmt != "table":
        return parent_fmt
    if ctx.parent.params.get("json_alias") or ctx.parent.params.get("as_json"):
        return "json"
    return parent_fmt


def _effective_profile(ctx: click.Context, profile: str | None) -> str | None:
    if profile is not None:
        return profile
    if ctx.parent:
        parent_profile = ctx.parent.params.get("profile")
        if isinstance(parent_profile, str):
            return parent_profile
    return None


def _effective_refresh(ctx: click.Context, refresh: bool) -> bool:
    if refresh:
        return True
    return bool(ctx.parent and ctx.parent.params.get("refresh"))


def _resolve(model_id: str) -> tuple[str, str] | None:
    """(kind, model name) via the generate commands' own alias resolution, or None."""
    for kind, from_cli in (
        ("image", image_api.Model.from_cli),
        ("video", video_api.VideoModel.from_cli),
    ):
        try:
            model = from_cli(model_id)
        except ValueError:
            continue
        if model is not None:
            return kind, model.value
    return None


def find_model(catalog: dict[str, Any], model_id: str) -> tuple[str, dict[str, Any]]:
    """The catalog entry for *model_id*: its name or any spelling `--model` accepts.

    Raises a usage error (exit 2) naming the closest models, one id each, when nothing
    matches.
    """
    hit = _resolve(model_id)
    if hit is not None:
        kind, name = hit
        for entry in catalog[kind]["models"]:
            if entry["name"] == name:
                return kind, entry
        raise click.UsageError(f"Flow has retired {model_id!r}. See `gflow models list`.")
    owner = {
        ident.lower(): (ident, m["name"])
        for kind in ("image", "video")
        for m in catalog[kind]["models"]
        for ident in (m["name"], *m["aliases"])
    }
    seen: dict[str, str] = {}  # model name -> the first id that suggested it
    for near in closest_matches(model_id.strip().lower(), list(owner), n=len(owner)):
        ident, name = owner[near]
        seen.setdefault(name, ident)
    suggestions = list(seen.values())[:3]
    hint = f" Did you mean: {', '.join(suggestions)}?" if suggestions else ""
    raise click.UsageError(f"no model named {model_id!r}.{hint} See `gflow models list`.")


#: The `list` table's column names, so `show` reads the same.
_LABELS = {
    "name": "model",
    "label": "Flow name",
    "aliases": "aliases",
    "ref_cap": "ref cap",
    "default": "default",
    "providers": "providers",
    "max_duration": "max dur (s)",
    "durations": "durations (s)",
    "retires_on": "retires on (Flow)",
    "retires_on_source": "retires source",
    "retires_on_observed_at": "observed at",
}


def _cell(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        return ", ".join(str(v) for v in cast(list[object], value))
    return str(value)


def _render_model(catalog: dict[str, Any], kind: str, entry: dict[str, Any]) -> None:
    table = Table(title=f"{kind} model {entry['name']}", show_header=False)
    table.add_column("field", style="bold")
    table.add_column("value", overflow="fold")
    for key, value in entry.items():
        table.add_row(_LABELS.get(key, key), _cell(value))
    table.add_row("aspects", ", ".join(a["ratio"] for a in catalog[kind]["aspects"]))
    console.print(table)


def _render_catalog(catalog: dict[str, Any]) -> None:
    for kind in ("image", "video"):
        section = catalog[kind]
        table = Table(title=f"{kind} models")
        table.add_column("model", style="bold")
        if kind == "image":
            table.add_column("Flow name")
        table.add_column("aliases", overflow="fold")
        table.add_column("ref cap", justify="right")
        if kind == "video":
            table.add_column("max dur (s)", justify="right")
        table.add_column("retires on", no_wrap=True)
        for m in section["models"]:
            row = [m["name"], ", ".join(m["aliases"]), str(m["ref_cap"])]
            if kind == "image":
                row.insert(1, m["label"])
            if kind == "video":
                row.append(str(m["max_duration"]))
            table.add_row(*row, _cell(m["retires_on"]))
        console.print(table)
        if kind == "image":  # a column would not fit an 80-column terminal
            both = [m["name"] for m in section["models"] if len(m["providers"]) == 2]
            only = [m["name"] for m in section["models"] if m["providers"] == ["gemini"]]
            console.print(f"  also through --provider gemini: {', '.join(both)}")
            console.print(f"  only through --provider gemini: {', '.join(only)}")
            console.print("  retirement dates are Flow's")
        ratios = ", ".join(a["ratio"] for a in section["aspects"])
        console.print(f"  aspects: {ratios}\n")
    provenance = catalog.get("provenance")
    if isinstance(provenance, dict):
        prov = cast("dict[str, Any]", provenance)
        source = prov.get("source", "static")
        observed_at = prov.get("observed_at")
        suffix = f" (observed {observed_at})" if observed_at else ""
        console.print(f"  retirement dates: {source}{suffix}\n")
