"""Parameter validation and payload helpers shared by the MCP generation tools.

Kept out of :mod:`gflow_cli.mcp.tools`, which re-binds each under its historical private
name, so the tool module does not grow.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal, cast

import click
import structlog
from pydantic import Field, ValidationError

from gflow_cli._cli_helpers import image_upscale_route, resolve_tool_specs, upscale_route
from gflow_cli.api.generation_route import Route
from gflow_cli.api.image import recorded_in_project
from gflow_cli.api.submit_policy import VisibilitySetting
from gflow_cli.config import UiMode
from gflow_cli.data.models import AssetKind, AssetLookup
from gflow_cli.data.repository import DataRepository, verified_local_path
from gflow_cli.error_docs import mcp_docs_pointer
from gflow_cli.errors import NextAction, outcome_members
from gflow_cli.mcp.out_file import checked_input
from gflow_cli.tools.invocation import ToolInvocation
from gflow_cli.tools.registry import tool_names
from gflow_cli.tools.runtime import names_media_file

log = structlog.get_logger()

_BAD_PARAM_TYPE = "https://gflow-cli.dev/errors/bad-parameter"


def bad_param(
    title: str, detail: str, *, errors: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Build the standard RFC 9457 bad-parameter (400) error envelope.

    ``errors`` (#1808) lists each violation as ``{field, rule, limit}``."""
    return {
        "status": "error",
        "error": {
            "type": _BAD_PARAM_TYPE,
            "title": title,
            "status": 400,
            "detail": detail,
            "docs": mcp_docs_pointer(_BAD_PARAM_TYPE),
            **outcome_members("no", "fix_input"),
            **({"errors": errors} if errors else {}),
        },
    }


def profile_error(
    slug: str,
    title: str,
    detail: str,
    *,
    next_action: NextAction,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build an MCP profile-resolution error envelope with ``docs`` attached."""
    problem_type = f"https://gflow-cli.dev/errors/{slug}"
    return {
        "status": "error",
        "error": {
            "type": problem_type,
            "title": title,
            "status": 400,
            "detail": detail,
            "docs": mcp_docs_pointer(problem_type),
            **(extra or {}),
            **outcome_members("no", next_action),
        },
    }


#: The twin of the CLI's ``--browser-visibility`` (GFLOW_CLI_BROWSER_VISIBILITY when unset).
BrowserVisibilityParam = Annotated[
    str | None,
    Field(
        description=(
            "Browser window policy for this job; overrides GFLOW_CLI_BROWSER_VISIBILITY. "
            "'auto' (the default): shapes the direct path can send run with a headless "
            "browser that only mints the reCAPTCHA token, and a refusal Flow did not charge "
            "is retried once from a new headless browser; shapes it cannot send open a "
            "visible browser, except the Flow UI shapes that run headless, listed with "
            "their conditions in gflow://docs/browser-modes. "
            "'headed' "
            "always shows the window. 'headless' also runs other Flow UI shapes headless, "
            "which is unsupported. "
            "Case-insensitive; any other value is a 400."
        )
    ),
]


def browser_visibility(value: str | None) -> str | dict[str, Any] | None:
    """``browser_visibility`` lower-cased, ``None`` when unset, or the 400 envelope."""
    if value is None:
        return None
    allowed = [v.value for v in VisibilitySetting]
    if (norm := value.lower()) not in allowed:
        return bad_param("Invalid browser_visibility", f"Expected one of {allowed}, got {value!r}.")
    return norm


def visibility_setting(value: str | None) -> VisibilitySetting | None:
    """A validated ``browser_visibility`` as the setting, ``None`` when unset or empty."""
    return VisibilitySetting(value) if value else None


def path_fields(asset: AssetLookup | None, provider: object = None) -> dict[str, Any]:
    """Which path produced a result, as the CLI's ``--json`` reports it (Task 17).

    ``provider`` is the queued task's: a completed run can have no catalog row."""
    if provider == "gemini":  # the API answered; no browser, no Flow route
        return {"route": "api", "visibility": None, "retried": False, "provider": "gemini"}
    if asset is None:
        return {"route": None, "visibility": None, "retried": False}
    meta = asset.metadata_json
    transport_route = "direct" if meta.get("transport") == "direct_http" else "ui"
    return {
        "route": meta.get("route") or transport_route,
        "visibility": meta.get("visibility"),
        "retried": meta.get("retried") is True,
    }


def validate_image_ui_and_thinking(
    ui_mode: str | None, thinking_level: str | None
) -> tuple[str | None, str | None, dict[str, Any] | None]:
    norm_ui = None
    if ui_mode is not None:
        norm_ui = ui_mode.lower()
        if norm_ui not in {m.value for m in UiMode}:
            return (
                None,
                None,
                bad_param(
                    "Invalid ui_mode",
                    f"Expected one of {[m.value for m in UiMode]}, got {norm_ui!r}.",
                ),
            )
    norm_think = None
    if thinking_level is not None:
        from gflow_cli.api.image import ThinkingLevel

        try:
            resolved = ThinkingLevel.from_cli(thinking_level)
        except ValueError:
            return (
                None,
                None,
                bad_param(
                    "Invalid thinking_level",
                    f"Expected one of {[t.value for t in ThinkingLevel]}, got {thinking_level!r}.",
                ),
            )
        norm_think = resolved.value if resolved is not None else None
    return norm_ui, norm_think, None


def validate_image_options(
    ui_mode: str | None, thinking_level: str | None, resolution: str | None, model: str
) -> tuple[dict[str, str], dict[str, Any] | None]:
    """Normalised image options as payload keys (omitted ones absent), or an error envelope."""
    norm_ui, norm_think, err = validate_image_ui_and_thinking(ui_mode, thinking_level)
    if err is None and resolution is not None:
        norm_res, err = _validate_image_resolution(resolution, model)
    else:
        norm_res = None
    values = {"ui_mode": norm_ui, "thinking_level": norm_think, "resolution": norm_res}
    return {k: v for k, v in values.items() if v is not None}, err


def _validate_image_resolution(
    resolution: str, model: str
) -> tuple[str | None, dict[str, Any] | None]:
    """Normalise ``resolution`` ('1k' or '2k') and refuse it for a model without the control."""
    from gflow_cli.api.image import (
        RESOLUTION_MODEL_REFUSAL,
        RESOLUTION_MODELS,
        ImageResolution,
        Model,
    )

    try:
        resolved = ImageResolution.from_cli(resolution)
    except ValueError:
        allowed = [r.value for r in ImageResolution]
        return None, bad_param(
            "Invalid resolution", f"Expected one of {allowed}, got {resolution!r}."
        )
    try:
        known = Model.from_cli(model)
    except ValueError:
        known = None  # an unknown model is refused later, with its own message
    if known is not None and known not in RESOLUTION_MODELS:
        return None, bad_param("Resolution Needs Nano Banana 3", RESOLUTION_MODEL_REFUSAL)
    return resolved.value if resolved else None, None


@dataclass(frozen=True)
class VideoPayloadInputs:
    """A ``gflow_generate_video`` call's options, as the queued payload carries them."""

    prompt: str
    mode: str
    aspect: str
    count: int
    model: str | None
    duration: int | None
    resolution: str | None
    tool_specs: Any
    project: str | None
    project_name: str | None
    output: str | None = None
    ui_mode: str | None = None
    reference_entities: list[str] | None = None
    reference_entity_names: list[str] | None = None
    max_credits: int | None = None


def build_video_payload(inputs: VideoPayloadInputs) -> dict[str, Any]:
    """The queued video payload: the required keys, then every option that is set."""
    i = inputs
    payload: dict[str, Any] = {
        "prompt": i.prompt,
        "mode": i.mode,
        "aspect": i.aspect,
        "count": i.count,
    }
    names = list(i.reference_entity_names) if i.reference_entity_names else None
    refs = list(i.reference_entities) if i.reference_entities else None
    payload.update(
        {
            key: value
            for key, value in (
                ("ui_mode", i.ui_mode),
                ("model", i.model),
                ("duration", i.duration),
                ("resolution", i.resolution),
                ("project_id", i.project),
                ("project_name", i.project_name),
                ("output_file", i.output),
                ("max_credits", i.max_credits),
                ("tool_specs", list(i.tool_specs) if i.tool_specs else None),
                ("prompt_files", checked_prompt_files(i.prompt, i.tool_specs)[0] or None),
                ("reference_entities", refs),
                ("reference_entity_names", names),
            )
            if value is not None
        }
    )
    return payload


def upscale_route_for(
    settings: Any, profile_dir: Path, media_id: str, scale: str, kind: str
) -> Route:
    """The route an upscale takes, with no network read: a video upscale routes on its local
    catalog row, an image upscale on the settings. ``upscale_visibility`` decides the launch."""
    if kind != "video":
        return image_upscale_route(scale)
    from gflow_cli.api._flow_media_edit import upscale_catalog_row  # noqa: PLC0415

    return upscale_route(scale, upscale_catalog_row(settings, profile_dir, media_id))


def adapt_tools(
    tools: list[dict[str, Any]] | None, *, category: Literal["image", "video"], prompt: str
) -> tuple[str, ...] | dict[str, Any]:
    """Validate + adapt MCP ``tools`` items to CLI specs, and check the file a prompt names.

    Never echoes a ``tools`` item."""
    if not tools:
        return ()
    tool_names()  # a broken user tool file is a configuration error even if an item is misshapen
    specs: list[str] = []
    for index, item in enumerate(tools):
        try:
            spec = ToolInvocation.model_validate(item).to_spec()
            resolve_tool_specs((spec,), category=category)  # the CLI's pre-network checks
            specs.append(spec)
        except click.UsageError:
            # The message quotes the agent's own names, so only the index goes back (#1831).
            log.warning("mcp.tool.unknown_tool", index=index, category=category)
            msg = (
                f"Item {index} in 'tools' names a tool, option or style that does not exist "
                f"for {category} generation; gflow_list_tools lists tools, options and styles."
            )
            return _invalid_tools(msg, rule="registered")
        except ValidationError as exc:
            errors = exc.errors(include_input=False, include_context=False)
            errs = [{"type": e["type"], "loc": list(e["loc"][:1])} for e in errors]
            log.warning("mcp.tool.invalid_tools", index=index, errors=errs)
            reason = next(
                (e["msg"] for e in errors if e["type"] in ("invalid_panels", "invalid_option")),
                "each item must be {'name': <slug>, 'options': {k: v}}.",
            )
            msg = f"Item {index} in 'tools' is invalid: {reason}"
            return _invalid_tools(msg, rule="schema")
    return checked_prompt_files(prompt, specs)[1] or tuple(specs)


def checked_prompt_files(
    prompt: str, tool_specs: Iterable[str]
) -> tuple[dict[str, str], dict[str, Any] | None]:
    """``({prompt: path}, None)`` for the file a ``reverse-engineer`` prompt names, or a refusal.

    The worker opens only what this returns (``tools.runtime.prompt_files``).
    """
    named = any(spec.partition(":")[0] == "reverse-engineer" for spec in tool_specs)
    if not named or not names_media_file(prompt):
        return {}, None
    path, refusal = checked_input(prompt)
    if not refusal and not names_media_file(path):  # the worker would take the name for text
        refusal = f"'{prompt}' links to a file without an image or video extension; use a copy."
    return ({}, bad_param("Invalid Input", refusal)) if refusal else ({prompt: path}, None)


def _checkpoint_media_ids(cp: dict[str, Any]) -> list[str]:
    if cp.get("catalog_operation_id") is not None:
        return []
    raw_ids = cp.get("media_ids")
    if not isinstance(raw_ids, list):
        return []
    str_ids = [mid for mid in cast("list[object]", raw_ids) if isinstance(mid, str)]
    return str_ids if len(str_ids) > 1 else []


def task_output_assets(
    repo: Any, profile: str, flow_media_id: str, task_type: str, cp: dict[str, Any]
) -> list[AssetLookup]:
    """Resolve completed task assets in submission order, honoring multi-id checkpoints."""
    catalog_op_id = cp.get("catalog_operation_id")
    return list(
        repo.get_task_output_assets(
            profile,
            flow_media_id,
            operation_id=catalog_op_id if isinstance(catalog_op_id, str) else None,
            media_ids=_checkpoint_media_ids(cp) or None,
            mode=task_type,
        )
    )


def _invalid_tools(detail: str, *, rule: str) -> dict[str, Any]:
    member: dict[str, Any] = {"field": "tools", "rule": rule, "limit": None}
    return {
        "status": "invalid_tools",
        "error": bad_param("Invalid Tools", detail, errors=[member])["error"],
    }


def ref_meta_entry(asset: AssetLookup) -> dict[str, str]:
    """Build the ``display_name``/``local_path`` metadata entry for one catalog asset."""
    entry: dict[str, str] = {}
    name = asset.metadata_json.get("display_name")
    if isinstance(name, str) and name:
        entry["display_name"] = name
    for local_file in asset.local_files:
        if (path := verified_local_path(local_file)) is not None:
            entry["local_path"] = str(path)
            entry["local_sha256"] = local_file.sha256 or ""
            break
    return entry


def resolve_i2v_frame_ref(
    data_repo: DataRepository,
    profile: str,
    payload: dict[str, Any],
    ref_key: str,
    target_project: str | None,
    *,
    allow_by_id: bool,
) -> dict[str, Any] | None:
    """Resolve and enrich one i2v frame UUID (``start_image_ref`` or ``end_image_ref``)."""
    ref_id = payload.get(ref_key)
    if ref_id is None:
        return None
    asset = data_repo.get_asset_by_flow_media_id(profile, ref_id)
    if asset is None:
        return bad_param(
            "Reference Not Found",
            f"'{ref_id}' was not found in your asset catalog for profile "
            f"{profile!r}. Generate the image first, or pass a local file path.",
        )
    if asset.kind is not AssetKind.IMAGE:
        return bad_param(
            "Reference Not Usable",
            f"'{ref_id}' is not an image asset and cannot be an I2V frame.",
        )
    entry = ref_meta_entry(asset)
    if not entry and not (
        allow_by_id and recorded_in_project(asset.flow_project_id, target_project)
    ):
        return bad_param(
            "Reference Not Usable",
            f"'{ref_id}' has neither a catalog display name nor a verified local image fallback.",
        )
    if display_name := entry.get("display_name"):
        payload[f"{ref_key}_display_name"] = display_name
    if local_path := entry.get("local_path"):
        payload[f"{ref_key}_local_path"] = local_path
        payload[f"{ref_key}_local_sha256"] = entry["local_sha256"]
    if asset.flow_project_id:
        payload[f"{ref_key}_flow_project_id"] = asset.flow_project_id
    return None
