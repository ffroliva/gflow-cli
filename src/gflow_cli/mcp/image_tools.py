"""MCP tool ``gflow_generate_image``: Google Flow image generation (text and image input)."""

# This split module reuses private names from tools.py.
# pyright: reportPrivateUsage=false

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, cast

import click
import structlog
from pydantic import Field

from gflow_cli._cli_helpers import default_project
from gflow_cli.config import get_settings
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.mcp import tools as common
from gflow_cli.mcp.gemini_image_tools import generate_gemini_image
from gflow_cli.mcp.generation_params import BrowserVisibilityParam, checked_prompt_files
from gflow_cli.mcp.generation_params import adapt_tools as _adapt_tools
from gflow_cli.mcp.generation_params import bad_param as _bad_param
from gflow_cli.mcp.generation_params import validate_image_options as _validate_image_options
from gflow_cli.mcp.idempotency import IdempotencyKeyParam
from gflow_cli.mcp.out_file import OutFileParam
from gflow_cli.mcp.server import server

# Shared tool parameter aliases and the default profile live in tools.py with the other tools.
from gflow_cli.mcp.tools import (  # pyright: ignore[reportPrivateUsage]
    _DEFAULT_PROFILE,
    _ENTITIES_DESCRIPTION,
    _EntityNamesParam,
    _ToolsParam,
    _WaitParam,
)
from gflow_cli.worker.queue import QueueRepository

log = structlog.get_logger()

_ImageEntitiesParam = Annotated[list[str] | None, Field(description=_ENTITIES_DESCRIPTION)]
_GEMINI_BILLING = (
    "provider='gemini' bills the configured Gemini API key per call and refuses Flow-only "
    "parameters"
)
_ProviderParam = Annotated[
    str,
    Field(
        description=f"'flow' (default) generates on the Flow account; {_GEMINI_BILLING} "
        "(profile, project, project_name, collection, reference_entities, "
        "reference_entity_names, tools, instructions, ui_mode, thinking_level, "
        "browser_visibility, @Name mentions).",
        json_schema_extra={"enum": ["flow", "gemini"]},
    ),
]


async def _rate_limited() -> dict[str, Any] | None:
    """The rate-limit refusal for this tool, or ``None`` once a token is taken."""
    if await common._rate_limiter.acquire():
        return None
    log.warning("mcp.tool.rate_limited", tool="gflow_generate_image")
    return common._rate_limited_envelope()


def _resolve_image_output(
    out_file: str | None, collection: str | None, *, flow: bool
) -> str | None | dict[str, Any]:
    output = common._resolve_out_file(out_file)
    if isinstance(output, dict):
        return output
    if not flow and collection is not None and collection.strip():
        return _bad_param(
            "Collection Unsupported For Gemini",
            "collection is only supported when provider='flow'.",
        )
    return output


def _image_reference_payload(
    reference_images: list[str] | None,
) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
    """Resolve Flow image refs while keeping this tool's routing within its size budget."""
    if not reference_images:
        return "t2i", None, None
    ref_data, error = common._resolve_image_references(reference_images)
    return "i2i", ref_data, error


def _optional_image_fields(
    *,
    instructions: list[str] | None,
    project: str | None,
    project_name: str | None,
    output: str | None,
    reference_entities: list[str] | None,
    reference_entity_names: list[str] | None,
) -> dict[str, Any]:
    """The queued-payload keys that are written only when the caller set them."""
    fields: dict[str, Any] = {}
    if instructions:
        fields["instructions"] = list(instructions)
    if project is not None:
        fields["project_id"] = project
    if project_name is not None:
        fields["project_name"] = project_name
    if output is not None:
        fields["output_file"] = output
    # Omitted rather than written empty when unused: `codec.build_image_request`
    # already reads both keys, so an empty list is a real (and wrong) instruction.
    if reference_entities:
        fields["reference_entities"] = list(reference_entities)
    if reference_entity_names:
        fields["reference_entity_names"] = list(reference_entity_names)
    return fields


def _db_collection_target_ids(profile: str, task_id: str, primary_media_id: str) -> list[str]:
    """Read all output item IDs for a completed image task from the local catalog."""
    try:
        with DataStore.open(get_settings().resolved_db_path()) as store:
            completed = QueueRepository(store).get_task(task_id)
            if completed is None:
                return []
            cp = completed.checkpoint if isinstance(completed.checkpoint, dict) else {}
            assets = common._task_output_assets(
                DataRepository(store), profile, primary_media_id, completed.task_type, cp
            )
            ids = [
                str(a.flow_workflow_id or a.flow_media_id)
                for a in assets
                if a.flow_workflow_id or a.flow_media_id
            ]
            return list(dict.fromkeys(ids))
    except Exception as exc:  # noqa: BLE001 - fall back to primary IDs in result envelope
        log.debug("mcp.tool.generate_image_collection_db_lookup_skipped", error=str(exc))
        return []


def _collect_collection_target_ids(profile: str, result: dict[str, Any]) -> list[str]:
    """Collect Flow item IDs for all generated images of a completed task (including count > 1)."""
    task_id = result.get("task_id")
    primary_media_id = result.get("flow_media_id")
    if isinstance(task_id, str) and task_id and isinstance(primary_media_id, str):
        if db_ids := _db_collection_target_ids(profile, task_id, primary_media_id):
            return db_ids
    if wf_id := result.get("flow_workflow_id"):
        return [str(wf_id)]
    if m_id := result.get("flow_media_id"):
        return [str(m_id)]
    return []


def _apply_moved_paths(result: dict[str, Any], local: dict[str, Any]) -> None:
    result["collection"]["local_files"] = local
    moved = {Path(m["from"]).resolve(): m["to"] for m in local["moved"]}
    for key, value in result.items():
        if key == "files":
            result[key] = [moved.get(Path(f).resolve(), f) for f in value]
        elif isinstance(value, str) and key != "status" and value:
            result[key] = moved.get(Path(value).resolve(), value)


async def _maybe_move_to_collection(
    result: dict[str, Any],
    *,
    collection: str | None,
    project: str | None,
    profile: str,
    wait: bool,
    explicit_output: bool = False,
) -> None:
    """Move completed image(s) into ``collection`` without hiding generated files on failure."""
    if not (collection and collection.strip() and wait and result.get("status") == "completed"):
        return
    if result.get("idempotent_replay"):
        # The queue records generation, not the subsequent Flow move and local file adoption.
        if "collection" not in result and "collection_move_error" not in result:
            result["collection_move_error"] = (
                "The original collection move outcome is unknown. Replay skipped the move. "
                "Check the collection before moving the images."
            )
        return
    move_project = result.get("flow_project_id") or project
    target_ids = _collect_collection_target_ids(profile, result)
    if not move_project or not target_ids:
        result["collection_move_error"] = (
            "The images were not moved: their Flow project or item ids are not known."
        )
        return
    try:
        from gflow_cli.services.collections import move_to_collection_service

        async with common._profile_lock(profile):  # pyright: ignore[reportPrivateUsage]
            move_res = await move_to_collection_service(
                str(move_project),
                target_ids,
                collection=collection,
                profile=profile,
                create_if_missing=True,
                adopt=[]
                if explicit_output
                else [Path(str(f)) for f in cast("list[object]", result.get("files") or [])],
            )
        result["collection"] = {
            "collection_id": move_res.get("collection_id"),
            "collection_path": move_res.get("collection_path"),
            "created_collection": move_res.get("created_collection", False),
            "moved_count": move_res.get("moved_count", 0),
        }
        optional = ("listing_pending", "missing_ids")
        result["collection"] |= {k: move_res[k] for k in optional if move_res.get(k)}
        if local := move_res.get("local_files"):
            _apply_moved_paths(result, local)
        saved = len(result.get("files") or [])
        if len(target_ids) < saved:
            result["collection_move_error"] = (
                f"Only {len(target_ids)} of {saved} images could be identified for the move; "
                "the others are still outside the collection."
            )
    except Exception as exc:  # noqa: BLE001 - never hide generated files on post-move failure
        log.warning(
            "mcp.tool.generate_image_collection_move_failed",
            collection=collection,
            error=str(exc),
        )
        result["collection_move_error"] = str(exc)


@server.tool(
    name="gflow_generate_image",
    description=(
        "Generate an image using Google Flow's image models or the configured Gemini API key; "
        f"{_GEMINI_BILLING}. "
        "With provider='gemini': nano2, nano2-lite, nano-pro or nano3; a media id "
        "of an earlier Gemini image edits it; the result has route 'api' and provider 'gemini'; "
        "after a partial run status is 'failed' and error.files lists the saved images, so do "
        "not request them again. The account, UUID and browser rules below are Flow's. "
        "Produces 1-4 images from a text prompt. out_file must resolve inside the configured "
        "output directory. Models: nano2 (Nano Banana 2.1, fast; 'nano2.1'), nano2-lite, "
        "nano3 (Nano Banana 3); nano-pro only with provider='gemini'. "
        "Aspects: 1:1, 9:16, 16:9, 4:3, 3:4, plus 9 flow.google.com dropdown ratios "
        "(8:1, 4:1, 21:9, 3:2, 5:4, 1:8, 1:4, 2:3, 4:5; UI-routed). "
        "Prompt @AssetName mentions tag saved project characters/assets by name "
        "(resolves to referenceEntities/referenceImages). Reference a SAVED named asset via "
        "@Name; reference an arbitrary one-off image via reference_images. See "
        "docs/REFERENCE_STRATEGIES.md. "
        "On accounts served from flow.google.com, use an existing project and local "
        "reference files. The picker uses @Name or reference_entity_names to find characters. "
        "Same-project catalogued UUIDs attach in place (#995). At count 1, nano3 sends "
        "text alone or one or two distinct captioned images from this project over direct "
        "HTTP at all five classic aspects. Foreign or uncatalogued UUIDs require direct HTTP "
        "(#933). With nano3 use one image at 9:16 or 2 to 5 distinct captioned images at "
        "3:4, count 1. With nano2-lite use one at 9:16, count 1. With nano2 use one at a "
        "classic aspect, count 1-4, or 2-4 distinct captioned images at 9:16, count 1. "
        "Uncaptioned references go alone over direct HTTP (#1906, #1922). "
        "Omit thinking_level and resolution for direct requests. Resolution (1k/2k, "
        "nano3 only) requires the UI (#1985). An unknown id is exit 32. Unsupported "
        "UUID combinations and character IDs without names fail before submit. An "
        "agent-only composer (#799) supports text-to-image only. Direct HTTP uses a "
        "browser to mint the reCAPTCHA token. Local nano3 files launch headed under auto "
        "and may go direct after upload. The result names route, visibility and retried. "
        "Returns local file paths to the generated images; fewer than count adds images_missing "
        "to warnings, a saved image off the requested aspect, identical to a reference or under "
        "8 KB adds aspect_mismatch, echoed_reference or tiny_file, a model Flow is retiring adds "
        "model_retiring (with retires_on), and a new project Flow saved "
        "under another title adds project_title_unconfirmed. "
        "Pass optional collection (collection UUID or slash path like 'World/Locs/Area/Assets') "
        "to automatically move generated image(s) into that Flow folder (creating missing path "
        "segments if needed, 0 credits; requires wait=True). An idempotent replay never repeats "
        "the move and reports an unknown move outcome in collection_move_error."
    ),
)
@common._guarded
async def gflow_generate_image(
    prompt: str,
    provider: _ProviderParam = "flow",
    model: str = "nano2",
    aspect: str = "1:1",
    count: int = 1,
    reference_images: list[str] | None = None,
    reference_entities: _ImageEntitiesParam = None,
    reference_entity_names: _EntityNamesParam = None,
    tools: _ToolsParam = None,
    profile: str = _DEFAULT_PROFILE,
    project: str | None = None,
    project_name: str | None = None,
    collection: str | None = None,
    instructions: list[str] | None = None,
    ui_mode: str | None = None,
    thinking_level: str | None = None,
    resolution: str | None = None,
    out_file: OutFileParam = None,
    wait: _WaitParam = True,
    browser_visibility: BrowserVisibilityParam = None,
    idempotency_key: IdempotencyKeyParam = None,
) -> dict[str, Any]:
    """Generate an image via Google Flow's Imagen.

    ``next_action: "consent"`` on a local image upload (exit 46): ask the account owner to accept
    Flow's upload-rights confirmation. Another dialog: 27, ``none``; already open, ``fix_input``.

    Args:
        prompt: The text prompt describing the desired image. Supports ``@AssetName``
            mentions to tag a saved project character or media asset by name (resolves to
            referenceEntities / referenceImages, deduped against reference_images). Use
            ``@Name`` for a saved named asset; use ``reference_images`` for an arbitrary
            one-off image. See ``docs/REFERENCE_STRATEGIES.md``.
        model: 'nano2' (Nano Banana 2.1; 'nano2.1'), 'nano2-lite', 'nano3';
            'nano-pro' only with provider 'gemini'.
        provider: ``flow`` (default) or ``gemini``, which bills the configured Gemini API key
            per call and refuses Flow-only parameters.
        aspect: '1:1', '9:16', '16:9', '4:3', '3:4', or flow.google.com dropdown ratios
            ('8:1', '4:1', '21:9', '3:2', '5:4', '1:8', '1:4', '2:3', '4:5'; UI-routed).
        count: Number of images to generate (1-4).
        reference_images: Optional list of reference images for image-to-image generation.
            Can be local file paths or UUIDs of previously uploaded assets.
        reference_entities: Saved Flow CHARACTER entity **ids** to attach
            (mirrors the CLI ``--reference-entity``). Same wire as an ``@Name``
            mention (``referenceEntities``) and dedupes against it; use ids when
            a display name would be ambiguous, since names are not unique.
        reference_entity_names: Display names paired positionally with
            ``reference_entities`` (mirrors ``--reference-entity-name``). A matching
            prompt mention can fill a missing name on flow.google.com.
        tools: Optional list of prompt tools to apply before generation.
            Each item is ``{"name": str, "options": dict}``.  Valid names
            include ``"creative-director"`` (which supports an ``options``
            key of ``"style"`` for domain-vocabulary injection).
            Requires an OpenAI-compatible endpoint (GFLOW_CLI_LLM_API_KEY
            and/or GFLOW_CLI_LLM_BASE_URL); degrades gracefully to the
            original prompt when unavailable (mirrors the CLI ``--tool/-t``
            flag).
        profile: gflow-cli profile name (a plain name, never a path).  Leave as ``"default"`` (or
            omit) to auto-resolve using the same precedence as the CLI:
            ``GFLOW_CLI_PROFILE`` env var → ``config.toml`` default →
            auto-select if exactly one profile exists.
        project: Optional existing Flow project id to generate into (mirrors the
            CLI ``--project`` flag). When omitted, ``GFLOW_CLI_PROJECT`` is used if set
            and ``project_name`` is not; otherwise a fresh project is created —
            on labs.google or flow.google.com, whichever serves the account.
        project_name: Optional human-readable project title to use when creating a
            fresh Flow project.
        instructions: Optional list of custom agent instructions to add or enable
            (only in agentic mode).
        ui_mode: Required Flow UI arm — 'classic' (hard aspect controls),
            'agentic' (chat surface; forced automatically when instructions are
            given), or 'auto' (bind whatever renders, the default). On the UI
            path, if the arm can't be reached, generation aborts before
            submitting (no credits); 'agentic' always takes the UI path, while
            'classic' and 'auto' may run on the direct path, which has no editor
            to verify. Overrides GFLOW_CLI_UI_MODE.
        thinking_level: Optional image thinking level in Flow's settings pane —
            'low', 'medium', or 'high' (mirrors CLI ``--thinking-level``; omit
            to leave Flow's current setting untouched).
        resolution: Optional '1k' or '2k' for model 'nano3' only (mirrors CLI ``--resolution``;
            another model is refused before a browser opens; the pane default was 2K on the
            measured account, and 2K and 1K draw different daily quotas); always takes the UI
            route.
        out_file: Optional file to write, inside the configured output dir: a relative path
            is taken relative to it; an escape or a directory is refused (400 Invalid Output).
        wait: Block until the generation finishes (default) or run it in the background;
            agents read it from the tool schema (#481).
        browser_visibility: Browser window policy for this job (mirrors the CLI
            ``--browser-visibility``; overrides ``GFLOW_CLI_BROWSER_VISIBILITY``): 'auto',
            'headless' or 'headed', case-insensitive; any other value is a 400.
            Under 'auto', one local reference file in an existing project runs in a headless
            browser when it is the only reason for the UI path.

    Returns:
        Dict with 'status', 'files' (list of local file paths), and metadata.
        'route' ('direct' or 'ui'), 'visibility' ('headless'/'headed', null when the run
        did not report it) and 'retried' (a not-charged refusal was retried once) say
        which path produced 'flow_media_id', as the CLI's ``--json`` does.
        'seed' is the catalogued seed of 'flow_media_id': the seed Flow chose on the
        classic image paths; 0 on the agentic / agent-only arms, which observe none;
        null when none was recorded. It cannot be requested.
        When a download fails after some images were saved, the task is still
        'completed': 'files' lists the saved ones, and 'partial' (true), 'requested',
        'returned', 'missing_media_ids', 'charged' ('no'), 'next_action' ('reconcile')
        and 'retryable' are added (#1477).
        On failure, 'status' is 'failed' or 'error' with an RFC 9457 'error' dict; when
        Flow made media before the failure, 'flow_media_id' and 'flow_project_id' name it.
        With provider 'gemini', a completed result has 'route' 'api',
        'visibility' null, 'retried' false and 'provider' 'gemini'; a run that saved only some
        images is 'failed' with the saved paths in 'error.files'.
    """
    if (proj_err := common._validate_project(project)) is not None:
        return proj_err
    flow = provider.lower() == "flow"
    output = _resolve_image_output(out_file, collection, flow=flow)
    if isinstance(output, dict):
        return output

    if not flow:  # the adapter refuses any provider but gemini
        return await generate_gemini_image(
            provider=provider,
            prompt=prompt,
            model=model,
            aspect=aspect,
            count=count,
            reference_images=reference_images,
            profile=profile,
            project=project,
            project_name=project_name,
            reference_entities=reference_entities,
            reference_entity_names=reference_entity_names,
            tools=tools,
            instructions=instructions,
            ui_mode=ui_mode,
            thinking_level=thinking_level,
            resolution=resolution,
            browser_visibility=browser_visibility,
            output_file=output,
            wait=wait,
            idempotency_key=idempotency_key,
            rate_limited=_rate_limited,
        )

    image_opts, ui_err = _validate_image_options(ui_mode, thinking_level, resolution, model)
    if ui_err is not None:
        return ui_err
    if collection is not None and collection.strip() and not wait:
        return _bad_param(
            "Collection Requires wait=True",
            "collection requires wait=True; async queued runs do not auto-move to a collection.",
        )

    # Before the rate limiter: a refused tools item spends no token and no lookup (#1831).
    adapted = _adapt_tools(tools, category="image", prompt=prompt)
    if isinstance(adapted, dict):
        return adapted
    tool_specs = adapted

    if (limited := await _rate_limited()) is not None:
        return limited

    # Resolve and validate the profile BEFORE acquiring the per-profile lock so
    # that the lock key matches the real on-disk profile name, not the sentinel.
    resolved = common._resolve_and_validate_profile(profile)
    if isinstance(resolved, dict):
        return resolved  # profile error — bail out early
    resolved_profile = resolved
    try:
        project = default_project(project, project_name, resolved_profile)
    except click.UsageError as exc:
        return _bad_param("Default Project Belongs To Another Profile", exc.message)

    log.info(
        "mcp.tool.generate_image",
        prompt=prompt[:80],
        model=model,
        aspect=aspect,
        count=count,
        profile=resolved_profile,
    )

    payload: dict[str, Any] = {
        "prompt": prompt,
        "model": model,
        "aspect": aspect,
        "count": count,
        "browser_visibility": browser_visibility,
    }
    payload |= image_opts
    payload |= _optional_image_fields(
        instructions=instructions,
        project=project,
        project_name=project_name,
        output=output,
        reference_entities=reference_entities,
        reference_entity_names=reference_entity_names,
    )

    task_type, ref_data, err = _image_reference_payload(reference_images)
    if err is not None:
        return err
    if ref_data is not None:
        payload["refs"] = ref_data["refs"]
        payload["ref_paths"] = ref_data["ref_paths"]

    if tool_specs:
        payload["tool_specs"] = list(tool_specs)
        payload["prompt_files"] = checked_prompt_files(prompt, tool_specs)[0]
    if collection:  # applied below, after the job; recorded so an idempotency_key covers it
        payload["collection"] = collection

    result = await common._run_generation_task(
        profile=resolved_profile,
        task_type=task_type,
        payload=payload,
        wait=wait,
        idempotency_key=idempotency_key,
    )

    await _maybe_move_to_collection(
        result,
        collection=collection,
        project=project,
        profile=resolved_profile,
        wait=wait,
        explicit_output=bool(output),
    )

    # Annotate the result with the original request parameters for context.
    result["params"] = {
        "prompt": prompt,
        "model": model,
        "aspect": aspect,
        "count": count,
        "reference_images": reference_images,
        "tools": tools or [],
        "tool_specs": list(tool_specs),
        "profile": resolved_profile,
        "requested_profile": profile,
        "project": project,
        "collection": collection,
    }
    return result
