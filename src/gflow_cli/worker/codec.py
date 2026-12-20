"""Versioned worker-queue payload codec (Task C2, design spec §3).

``generation_queue.payload_json`` stores a caller-supplied dict of top-level
fields. This module is the single place that:

- decodes a payload dict into the existing typed ``GenerateImageRequest`` /
  ``GenerateVideoRequest`` DTOs, validating task discriminator, required
  fields, enums, and bounded counts BEFORE any browser is launched; and
- encodes a decoded payload back to wire form, stamped at the codec's
  current schema version.

Versioning contract: ``schema_version`` is an ADDITIVE top-level key, never
a wrapper — a payload with no ``schema_version`` key is legacy V0 and
decodes through the same field lookups as V1 (the shape is otherwise
identical). Any other version is unknown and raises :class:`QueueSchemaError`
rather than being interpreted optimistically.

The typed-request builders below (``build_image_request`` /
``build_video_request``) are moved here from ``worker/daemon.py`` — the
single mapping from a queue payload dict to the existing request DTOs,
shared by the codec's pre-flight validation and the worker's execution path
so the two can never drift apart.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from gflow_cli.api.image import (
    AgentInstruction,
    GenerateImageRequest,
    ImageRef,
    ImageResolution,
    ThinkingLevel,
    images_missing_warning,
    partial_result_fields,
    recorded_in_project,
)
from gflow_cli.api.image import Aspect as ImageAspect
from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.submit_policy import VisibilitySetting
from gflow_cli.api.video import (
    EDIT_DEFAULT_MODEL,
    EditVideoRequest,
    GenerateVideoRequest,
    VideoModel,
)
from gflow_cli.api.video import Aspect as VideoAspect
from gflow_cli.api.video import Mode as VideoMode
from gflow_cli.api.video import Tier as VideoTier
from gflow_cli.api.video_extend import MigratedExtendRequest
from gflow_cli.config import UiMode
from gflow_cli.data.redaction import redact_error_detail
from gflow_cli.errors import ConfigurationError, QueueSchemaError, outcome_members
from gflow_cli.movie_manifest import MovieManifest
from gflow_cli.services.image_ports import GEMINI_PROFILE
from gflow_cli.services.model_catalog import retires_on_local

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from gflow_cli.worker.queue import QueueTask

__all__ = [
    "CURRENT_SCHEMA_VERSION",
    "DecodedPayload",
    "browser_visibility",
    "MovieTaskRequest",
    "build_image_request",
    "build_movie_request",
    "build_video_edit_request",
    "build_video_extend_request",
    "build_video_request",
    "decode_payload",
    "encode_payload",
    "partition_output_files",
    "task_partial",
    "task_warnings",
]

_IMAGE_TASK_TYPES = frozenset({"t2i", "i2i"})
_VIDEO_TASK_TYPES = frozenset({"t2v", "i2v", "r2v"})
_VIDEO_EXTEND_TASK_TYPES = frozenset({"extend"})
_VIDEO_EDIT_TASK_TYPES = frozenset({"edit"})
_MOVIE_TASK_TYPES = frozenset({"movie"})
_KNOWN_TASK_TYPES = (
    _IMAGE_TASK_TYPES
    | _VIDEO_TASK_TYPES
    | _VIDEO_EXTEND_TASK_TYPES
    | _VIDEO_EDIT_TASK_TYPES
    | _MOVIE_TASK_TYPES
)

# The only version this codec writes. 0 (an absent key) is read-only legacy
# compatibility — nothing ever deliberately encodes as V0.
CURRENT_SCHEMA_VERSION = 1
_KNOWN_SCHEMA_VERSIONS = (0, CURRENT_SCHEMA_VERSION)

# RFC 9457 `route` stamped on every QueueSchemaError raised from this codec.
_CODEC_ROUTE = "worker.queue.codec"
_BAD_MAX_CREDITS = "max_credits must be a non-negative integer"

_JsonObject = dict[str, object]
_JsonList = list[object]


@dataclass(frozen=True)
class MovieTaskRequest:
    """A queued ``gflow_movie_run`` (#1459): paths are absolute, already confined by the tool."""

    manifest_path: Path
    out_dir: Path
    max_credits: int
    fail_fast: bool


@dataclass(frozen=True)
class DecodedPayload:
    """A validated queue payload, mapped onto its typed request DTO.

    ``schema_version`` is the version AS READ (0 for legacy/missing, 1 for
    explicit) — informational, not prescriptive: :func:`encode_payload`
    always writes the codec's current version. ``fields`` is the original
    top-level payload with ``schema_version`` stripped, kept verbatim so
    :func:`encode_payload` can round-trip without reconstructing a minimal
    dict from a fully-defaulted typed request.
    """

    schema_version: int
    task_type: str
    request: (
        GenerateImageRequest
        | GenerateVideoRequest
        | MigratedExtendRequest
        | EditVideoRequest
        | MovieTaskRequest
    )
    fields: dict[str, Any]
    #: The MCP twin of ``--browser-visibility``; ``None`` keeps the configured setting.
    browser_visibility: VisibilitySetting | None = None


def decode_payload(task_type: str, payload: dict[str, Any]) -> DecodedPayload:
    """Decode + validate one queue payload BEFORE Playwright starts.

    Raises :class:`QueueSchemaError` for an unknown ``schema_version``, an
    unknown ``task_type`` discriminator, or a payload that fails structural
    validation (missing required field, invalid enum, out-of-range count,
    malformed path) when mapped onto the typed request DTO. The error detail
    is redacted and never echoes prompt text.
    """
    version = payload.get("schema_version", 0)
    if version not in _KNOWN_SCHEMA_VERSIONS:
        raise QueueSchemaError(
            f"unknown schema_version {version!r} (known: {_KNOWN_SCHEMA_VERSIONS})",
            route=_CODEC_ROUTE,
        )
    if task_type not in _KNOWN_TASK_TYPES:
        raise QueueSchemaError(
            f"unknown task_type {task_type!r} (known: {sorted(_KNOWN_TASK_TYPES)})",
            route=_CODEC_ROUTE,
        )

    fields = {k: v for k, v in payload.items() if k != "schema_version"}
    visibility = browser_visibility(fields)

    try:
        request: (
            GenerateImageRequest
            | GenerateVideoRequest
            | MigratedExtendRequest
            | EditVideoRequest
            | MovieTaskRequest
        )
        if task_type in _MOVIE_TASK_TYPES:
            request = build_movie_request(fields)
        elif task_type in _IMAGE_TASK_TYPES:
            request = build_image_request(fields)
        elif task_type in _VIDEO_EXTEND_TASK_TYPES:
            request = build_video_extend_request(fields)
        elif task_type in _VIDEO_EDIT_TASK_TYPES:
            request = build_video_edit_request(fields)
        else:
            request = build_video_request(fields)
    except (KeyError, ValueError, TypeError) as exc:
        detail = redact_error_detail(f"{task_type} payload rejected: {exc}")
        raise QueueSchemaError(detail, route=_CODEC_ROUTE) from exc

    return DecodedPayload(
        schema_version=version,
        task_type=task_type,
        request=request,
        fields=fields,
        browser_visibility=visibility,
    )


def browser_visibility(payload: dict[str, Any]) -> VisibilitySetting | None:
    """The payload's ``browser_visibility`` (any task type), or ``None`` when absent.

    Raises :class:`QueueSchemaError` for a value that is not ``auto``/``headless``/``headed``.
    """
    raw = payload.get("browser_visibility")
    if raw is None:
        return None
    try:
        return VisibilitySetting(raw.lower() if isinstance(raw, str) else raw)
    except ValueError as exc:
        expected = [v.value for v in VisibilitySetting]
        raise QueueSchemaError(
            f"browser_visibility must be one of {expected}", route=_CODEC_ROUTE
        ) from exc


def build_movie_request(fields: dict[str, Any]) -> MovieTaskRequest:
    """Map a ``movie`` payload onto its request; raises ``ValueError`` on a bad field."""
    manifest_path = Path(str(fields["manifest_path"]))
    out_dir = Path(str(fields["out_dir"]))
    if not (manifest_path.is_absolute() and out_dir.is_absolute()):
        raise ValueError("manifest_path and out_dir must be absolute")
    max_credits = fields["max_credits"]
    if isinstance(max_credits, bool) or not isinstance(max_credits, int) or max_credits < 0:
        raise ValueError(_BAD_MAX_CREDITS)
    return MovieTaskRequest(
        manifest_path=manifest_path,
        out_dir=out_dir,
        max_credits=max_credits,
        fail_fast=bool(fields.get("fail_fast", False)),
    )


def encode_payload(task_type: str, decoded: DecodedPayload) -> dict[str, Any]:
    """Serialize a decoded payload back to wire form at the CURRENT schema
    version.

    Every freshly encoded payload uses the codec's current version,
    regardless of the version it was decoded from — a V0 legacy payload
    upgrades to V1 on encode.
    """
    del task_type  # kept for symmetry with decode_payload's signature
    return {**decoded.fields, "schema_version": CURRENT_SCHEMA_VERSION}


# ---------------------------------------------------------------------------
# Typed-request builders
# ---------------------------------------------------------------------------


def _instruction_from_dict(item: dict[str, object]) -> AgentInstruction:
    """Build one AgentInstruction from a queue-payload dict item."""
    enabled_val = item.get("enabled")
    return AgentInstruction(
        text=str(item.get("text") or ""),
        enabled=bool(enabled_val) if enabled_val is not None else True,
        image_media_ids=tuple(
            str(m) for m in cast(list[object], item.get("image_media_ids") or [])
        ),
        character_ids=tuple(str(c) for c in cast(list[object], item.get("character_ids") or [])),
        title=str(item.get("title") or ""),
    )


def _parse_agent_instructions(
    instructions_val: object,
) -> tuple[AgentInstruction, ...] | None:
    """Parse queue-payload ``instructions`` into ``AgentInstruction`` objects.

    Accepts a list of plain strings (ephemeral enabled cards) or dicts
    (``text``/``enabled``/``image_media_ids``/``character_ids``/``title``).
    Returns ``None`` when absent or not a list/tuple.
    """
    if not isinstance(instructions_val, (list, tuple)):
        return None
    insts: list[AgentInstruction] = []
    for item in cast(list[object], instructions_val):
        if isinstance(item, str):
            insts.append(AgentInstruction(text=item, enabled=True))
        elif isinstance(item, dict):
            insts.append(_instruction_from_dict(cast(dict[str, object], item)))
    return tuple(insts)


def build_image_request(payload: dict[str, Any]) -> GenerateImageRequest:
    """Map a t2i/i2i queue payload dict onto ``GenerateImageRequest``.

    Raises ``KeyError``/``ValueError``/``TypeError`` on malformed input.
    Callers needing a stable typed failure use :func:`decode_payload`, which
    wraps these into ``QueueSchemaError``.
    """
    prompt = payload["prompt"]

    aspect_val = payload.get("aspect")
    aspect = ImageAspect.from_cli(aspect_val) if aspect_val else ImageAspect.PORTRAIT

    model_val = payload.get("model")
    model = ImageModel.from_cli(model_val) if model_val else ImageModel.NARWHAL

    # ref_meta (set by the MCP layer's _enrich_image_refs) carries the
    # display_name + on-disk local_path per media-id ref, so the transport
    # can select the EXISTING asset in the picker (preferred, no duplicate)
    # and fall back to uploading local_path only if it can't be located.
    # Its flow_project_id marks a ref of this task's own project in_project (#995).
    ref_meta: dict[str, dict[str, str]] = payload.get("ref_meta", {})
    project_id = payload.get("project_id")
    refs = tuple(
        ImageRef(
            r,
            display_name=ref_meta.get(r, {}).get("display_name", ""),
            local_path=ref_meta.get(r, {}).get("local_path", ""),
            local_sha256=ref_meta.get(r, {}).get("local_sha256", ""),
            in_project=recorded_in_project(
                ref_meta.get(r, {}).get("flow_project_id"),
                project_id if isinstance(project_id, str) else None,
            ),
        )
        for r in payload.get("refs", [])
    )
    ref_paths = tuple(Path(p) for p in payload.get("ref_paths", []))
    # NOTE: the payload may carry "ref_names" (the MCP layer resolves them
    # for the video request); the image transport attaches remote refs by
    # media id, so GenerateImageRequest has no ref_names field and must
    # not receive one.
    reference_entities = tuple(payload.get("reference_entities", []))
    reference_entity_names = tuple(payload.get("reference_entity_names", []))
    count = payload.get("count", 1)
    return GenerateImageRequest(
        prompt=prompt,
        aspect=aspect,
        model=model,
        refs=refs,
        ref_paths=ref_paths,
        reference_entities=reference_entities,
        reference_entity_names=reference_entity_names,
        count=count,
        instructions=_parse_agent_instructions(payload.get("instructions")),
        ui_mode=UiMode(payload["ui_mode"]) if payload.get("ui_mode") else None,
        thinking_level=(
            ThinkingLevel.from_cli(payload["thinking_level"])
            if payload.get("thinking_level")
            else None
        ),
        resolution=ImageResolution.from_cli(payload.get("resolution")),
    )


def task_warnings(task: QueueTask) -> dict[str, Any]:
    """``{"warnings": [...]}`` for the MCP reply of ``task``, else ``{}``.

    A movie task that did not complete adds its scenes (#1459): which were billed, which
    are on disk, which never started.
    """
    warnings = [
        *_retirement_warnings(task),
        *_missing_image_warnings(task),
        *_result_check_warnings(task),
    ]
    extra: dict[str, Any] = {"warnings": warnings} if warnings else {}
    if task.task_type in _MOVIE_TASK_TYPES and task.status != "completed":
        from gflow_cli.services.movie_run import movie_task_reply  # noqa: PLC0415 - cycle

        return movie_task_reply(task.payload, finished=False) | extra
    return extra


def _asset_location(local_file: Any) -> str | None:
    """Local path or cloud URI for a catalogued ``local_files`` entry."""
    if local_file.path is not None:
        return str(local_file.path)
    cloud_uri = getattr(local_file, "cloud_uri", None)
    return str(cloud_uri) if cloud_uri else None


def _collect_locations(
    output_assets: Sequence[Any], *, include_media: Callable[[Any], bool]
) -> list[str]:
    seen: dict[str, None] = {}
    for out in output_assets:
        if not include_media(out):
            continue
        for lf in out.local_files:
            loc = _asset_location(lf)
            if loc is not None:
                seen[loc] = None
    return list(seen)


def partition_output_files(
    output_assets: Sequence[Any], checkpoint: Any, *, requested: int = 1
) -> tuple[list[str], list[str]]:
    """Split output locations into delivered ``files`` and ``fallback_files`` from checkpoint."""
    cp = cast(_JsonObject, checkpoint) if isinstance(checkpoint, dict) else {}
    if requested > 1 and cp.get("phase") != "completed":
        return [], _collect_locations(output_assets, include_media=lambda _: True)
    raw_missing: object = cp.get("missing_media_ids", []) if cp else []
    missing_ids = (
        {str(m) for m in cast(_JsonList, raw_missing)}
        if isinstance(raw_missing, list)
        else set[str]()
    )
    delivered = _collect_locations(
        output_assets, include_media=lambda out: out.flow_media_id not in missing_ids
    )
    # A saved image whose catalog write failed is still on disk; its warning names the path.
    warned: object = cp.get("result_warnings")
    for item in cast(_JsonList, warned) if isinstance(warned, list) else []:
        warning = cast(_JsonObject, item) if isinstance(item, dict) else {}
        path = warning.get("path")
        if warning.get("type") == "catalog_not_updated" and isinstance(path, str):
            delivered.append(path)
    delivered = list(dict.fromkeys(delivered))
    delivered_set = set(delivered)
    fallback = [
        loc
        for loc in _collect_locations(
            output_assets, include_media=lambda out: out.flow_media_id in missing_ids
        )
        if loc not in delivered_set
    ]
    return delivered, fallback


def _str_id_list(raw: object) -> list[str]:
    return [str(m) for m in cast(_JsonList, raw)] if isinstance(raw, list) else []


def _unverified_edit_partial(requested: int, cp: dict[str, object] | None) -> dict[str, Any]:
    if requested <= 1:
        return {}
    started_ids = _str_id_list(cp.get("media_ids")) if cp is not None else []
    return {
        "partial": True,
        "requested": requested,
        "returned": 0,
        "missing_media_ids": started_ids,
        **outcome_members("maybe", "reconcile"),
    }


def _edit_variant_fields(
    variant_results: list[dict[str, Any]], requested: int, returned: int
) -> dict[str, Any]:
    if not variant_results:
        return {}
    pending_count = sum(1 for item in variant_results if item.get("outcome") == "unknown")
    failed_count = sum(1 for item in variant_results if item.get("outcome") == "failed")
    fields: dict[str, Any] = {
        "requested": requested,
        "returned": returned,
        "failed_count": failed_count,
        "results": variant_results,
    }
    if pending_count:
        fields["pending_count"] = pending_count
    return fields


def _video_edit_task_partial(task: QueueTask) -> dict[str, Any]:
    """Partial/per-variant members for a completed ``video edit`` task."""
    checkpoint: object = task.checkpoint
    raw_req: object = task.payload.get("count", 1)
    requested = raw_req if type(raw_req) is int else 1
    cp = cast(_JsonObject, checkpoint) if isinstance(checkpoint, dict) else None
    if cp is None or (requested > 1 and cp.get("phase") != "completed"):
        return _unverified_edit_partial(requested, cp)
    raw_variants = cp.get("variant_results")
    variant_results = (
        [
            dict(cast("dict[str, Any]", item))
            for item in cast(_JsonList, raw_variants)
            if isinstance(item, dict)
        ]
        if isinstance(raw_variants, list)
        else []
    )
    media_ids = _str_id_list(cp.get("media_ids"))
    missing_ids = _str_id_list(cp.get("missing_media_ids", []))
    if media_ids:
        returned = max(0, len(media_ids) - len(missing_ids))
    elif variant_results:
        returned = sum(1 for item in variant_results if item.get("succeeded") is True)
    else:
        return {}
    if not variant_results and not missing_ids and returned >= requested:
        return {}
    fields = _edit_variant_fields(variant_results, requested, returned)
    if missing_ids or returned < requested:
        fields.update(
            {
                "partial": True,
                "requested": requested,
                "returned": returned,
                "missing_media_ids": missing_ids,
                **outcome_members("yes", "reconcile"),
            }
        )
    return fields


def task_partial(task: QueueTask) -> dict[str, Any]:
    """#1477: the partial-result members of a completed multi-output task, else ``{}``.

    Read from the checkpoint the worker wrote at completion, so ``wait=true`` and
    ``tasks/get`` say the same thing. A movie task's members are its run's result (#1459).
    """
    if task.task_type in _MOVIE_TASK_TYPES:
        from gflow_cli.services.movie_run import movie_task_reply  # noqa: PLC0415 - cycle

        return {"status": "completed"} | movie_task_reply(
            task.payload, finished=True, task_id=task.task_id
        )
    if task.task_type in _VIDEO_EDIT_TASK_TYPES:
        return _video_edit_task_partial(task)
    checkpoint: object = task.checkpoint
    requested: object = task.payload.get("count", 1)
    # isinstance: a hand-edited row; the reply must still go out
    if not isinstance(checkpoint, dict) or type(requested) is not int:
        return {}
    cp = cast(_JsonObject, checkpoint)
    missing, media_ids = cp.get("missing_media_ids"), cp.get("media_ids")
    if not isinstance(missing, list) or not isinstance(media_ids, list):
        return {}
    missing_ids = [str(m) for m in cast(_JsonList, missing)]
    returned = len(cast(_JsonList, media_ids)) - len(missing_ids)
    return partial_result_fields(requested, returned, missing_ids)


def _missing_image_warnings(task: QueueTask) -> list[dict[str, Any]]:
    """#1489: an image task whose checkpoint names fewer images than it asked for.

    Counted from the checkpoint, not the saved files: those resolve through the catalog,
    which falls back to one asset for an unlinked task.
    """
    if task.task_type not in _IMAGE_TASK_TYPES:
        return []
    requested: object = task.payload.get("count", 1)
    checkpoint: object = task.checkpoint
    # isinstance: a hand-edited row; the reply must still go out
    if not isinstance(checkpoint, dict) or type(requested) is not int:
        return []
    media_ids: object = cast(_JsonObject, checkpoint).get("media_ids")
    if not isinstance(media_ids, list) or not media_ids:
        return []
    return images_missing_warning(requested, len(cast(_JsonList, media_ids)))


def _result_check_warnings(task: QueueTask) -> list[dict[str, Any]]:
    """Warnings the worker wrote into the completion checkpoint."""
    checkpoint: object = task.checkpoint
    found = (
        cast(_JsonObject, checkpoint).get("result_warnings")
        if isinstance(checkpoint, dict)
        else None
    )
    if not isinstance(found, list):  # absent, or a hand-edited row; the reply must still go out
        return []
    return [cast("dict[str, Any]", w) for w in cast(_JsonList, found) if isinstance(w, dict)]


def _parse_manifest_models(manifest: MovieManifest) -> list[VideoModel | ImageModel]:
    """Distinct models a movie manifest uses (entity character images, then scene videos)."""
    models: dict[VideoModel | ImageModel, None] = {}
    for char in manifest.characters.values():
        if char.identity == "entity":
            with contextlib.suppress(ValueError):
                models[ImageModel.from_cli(char.model)] = None
    for scene in manifest.scenes:
        if scene.model:
            with contextlib.suppress(ValueError):
                if (model := VideoModel.from_cli(scene.model)) is not None:
                    models[model] = None
    return list(models)


def _movie_manifest_models(payload: dict[str, Any]) -> list[VideoModel | ImageModel]:
    """Models from the movie manifest in ``payload``; an unreadable manifest yields ``[]``."""
    raw_path = payload.get("manifest_path")
    if not isinstance(raw_path, str) or not raw_path:
        return []
    try:
        manifest = MovieManifest.from_toml_path(Path(raw_path))
    except (ConfigurationError, OSError, ValueError):
        return []
    return _parse_manifest_models(manifest)


def _task_models(task: QueueTask) -> list[VideoModel | ImageModel]:
    """Distinct models ``task`` generates with, from its payload or movie manifest."""
    if task.task_type in _MOVIE_TASK_TYPES:
        return _movie_manifest_models(task.payload)
    if task.task_type in (_VIDEO_TASK_TYPES | _VIDEO_EDIT_TASK_TYPES):
        parse = VideoModel.from_cli
    elif task.task_type in _IMAGE_TASK_TYPES and task.payload.get("provider", "flow") == "flow":
        parse = ImageModel.from_cli  # the dates are Flow's; another provider has its own
    else:
        return []
    alias = task.payload.get("model")
    if not isinstance(alias, str) or not alias:  # absent or hand-edited; reply still goes out
        return []
    try:
        model = parse(alias)
    except ValueError:  # a row an older gflow queued; the reply must still go out
        return []
    return [model] if model is not None else []


def _retirement_warnings(task: QueueTask) -> list[dict[str, Any]]:
    """#1375, #2048: warnings for every retiring model ``task`` uses, else ``[]``.

    Read from the queued payload's ``model`` (or a movie manifest's entity characters and
    scenes). Dates come from the local catalog snapshot when the reply is built, so
    ``wait=true`` and ``tasks/get`` agree unless the snapshot expires or is refreshed between
    the two calls.
    """
    warnings: list[dict[str, Any]] = []
    for model in _task_models(task):
        if task.profile_name == GEMINI_PROFILE:  # Flow's retirement dates, not the API's
            break
        when = retires_on_local(model, profile_name=task.profile_name)
        if when is not None:
            warnings.append(
                {"type": "model_retiring", "model": model.value, "retires_on": when.isoformat()}
            )
    return warnings


def _frame_in_project(payload: dict[str, Any], ref_id: str | None, key: str) -> bool:
    """True when ``ref_id`` is catalogued in this video task's ``project_id`` (#1542)."""
    if not ref_id:
        return False
    project_id = payload.get("project_id")
    return recorded_in_project(
        payload.get(key), project_id if isinstance(project_id, str) else None
    )


def build_video_request(payload: dict[str, Any]) -> GenerateVideoRequest:
    """Map a t2v/i2v/r2v queue payload dict onto ``GenerateVideoRequest``.

    Raises ``KeyError``/``ValueError``/``TypeError`` on malformed input.
    Callers needing a stable typed failure use :func:`decode_payload`, which
    wraps these into ``QueueSchemaError``.
    """
    prompt = payload["prompt"]

    mode_val = payload.get("mode")
    mode = VideoMode(mode_val) if mode_val else VideoMode.T2V

    aspect_val = payload.get("aspect")
    aspect = VideoAspect.from_cli(aspect_val) if aspect_val else VideoAspect.PORTRAIT

    tier_val = payload.get("tier")
    tier = VideoTier(tier_val) if tier_val else VideoTier.FAST

    model_val = payload.get("model")
    model = VideoModel.from_cli(model_val) if model_val else None

    duration = payload.get("duration")
    count = payload.get("count", 1)
    seed = payload.get("seed")
    raw_max_credits = payload.get("max_credits")
    if raw_max_credits is not None and (
        isinstance(raw_max_credits, bool)
        or not isinstance(raw_max_credits, int)
        or raw_max_credits < 0
    ):
        raise ValueError(_BAD_MAX_CREDITS)
    max_credits = raw_max_credits

    start_image = Path(payload["start_image"]) if payload.get("start_image") else None
    start_image_ref_id = payload.get("start_image_ref")
    start_image_ref_name = payload.get("start_image_ref_name")
    start_image_ref_display_name = payload.get("start_image_ref_display_name", "")
    start_image_ref_local_path = (
        Path(payload["start_image_ref_local_path"])
        if payload.get("start_image_ref_local_path")
        else None
    )
    start_image_ref_local_sha256 = payload.get("start_image_ref_local_sha256", "")
    end_image = Path(payload["end_image"]) if payload.get("end_image") else None
    end_image_ref_id = payload.get("end_image_ref")
    end_image_ref_name = payload.get("end_image_ref_name")
    end_image_ref_display_name = payload.get("end_image_ref_display_name", "")
    end_image_ref_local_path = (
        Path(payload["end_image_ref_local_path"])
        if payload.get("end_image_ref_local_path")
        else None
    )
    end_image_ref_local_sha256 = payload.get("end_image_ref_local_sha256", "")
    reference_images = tuple(Path(p) for p in payload.get("reference_images", []))
    ref_names = tuple(payload.get("ref_names", []))
    reference_entities = tuple(payload.get("reference_entities", []))
    reference_entity_names = tuple(payload.get("reference_entity_names", []))
    reference_audio = payload.get("reference_audio")
    resolution = payload.get("resolution")
    # #299: the video payload carries ui_mode like the image payload does —
    # an image-only decode here silently dropped the MCP param.
    ui_mode = UiMode(payload["ui_mode"]) if payload.get("ui_mode") else None

    return GenerateVideoRequest(
        prompt=prompt,
        mode=mode,
        aspect=aspect,
        tier=tier,
        model=model,
        duration=duration,
        resolution=resolution,
        count=count,
        seed=seed,
        start_image=start_image,
        start_image_ref_id=start_image_ref_id,
        start_image_ref_name=start_image_ref_name,
        start_image_ref_display_name=start_image_ref_display_name,
        start_image_ref_local_path=start_image_ref_local_path,
        start_image_ref_local_sha256=start_image_ref_local_sha256,
        start_image_ref_in_project=_frame_in_project(
            payload, start_image_ref_id, "start_image_ref_flow_project_id"
        ),
        end_image=end_image,
        end_image_ref_id=end_image_ref_id,
        end_image_ref_name=end_image_ref_name,
        end_image_ref_display_name=end_image_ref_display_name,
        end_image_ref_local_path=end_image_ref_local_path,
        end_image_ref_local_sha256=end_image_ref_local_sha256,
        end_image_ref_in_project=_frame_in_project(
            payload, end_image_ref_id, "end_image_ref_flow_project_id"
        ),
        reference_images=reference_images,
        ref_names=ref_names,
        reference_entities=reference_entities,
        reference_entity_names=reference_entity_names,
        reference_audio=reference_audio,
        ui_mode=ui_mode,
        max_credits=max_credits,
    )


def _optional_str(payload: dict[str, Any], key: str) -> str | None:
    value = payload.get(key)
    if value is not None and not isinstance(value, str):
        msg = f"{key} must be a string"
        raise TypeError(msg)
    return value


def _optional_int(payload: dict[str, Any], key: str) -> int | None:
    value = payload.get(key)
    if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
        msg = f"{key} must be an integer"
        raise TypeError(msg)
    return value


def build_video_extend_request(payload: dict[str, Any]) -> MigratedExtendRequest:
    """Map an ``extend`` queue payload dict onto :class:`MigratedExtendRequest`.

    Every wrong type is a ``TypeError``/``ValueError`` here, so :func:`decode_payload`
    reports it as :class:`QueueSchemaError` (exit 30) rather than failing later.
    """
    prompt = payload["prompt"]
    if not isinstance(prompt, str):
        msg = "prompt must be a string"
        raise TypeError(msg)
    for key in ("project_id", "project_name", "output_file"):
        _optional_str(payload, key)
    source_video = _optional_str(payload, "source_video")
    raw_refs = payload.get("reference_images", [])
    if not isinstance(raw_refs, list) or not all(
        isinstance(p, str) for p in cast("list[Any]", raw_refs)
    ):
        msg = "reference_images must be a list of paths"
        raise TypeError(msg)
    return MigratedExtendRequest(
        prompt=prompt,
        source_video=Path(source_video) if source_video else None,
        source_media_id=_optional_str(payload, "source_media_id"),
        duration=_optional_int(payload, "duration"),
        reference_images=tuple(Path(p) for p in cast("list[str]", raw_refs)),
        aspect=_optional_str(payload, "aspect"),
        max_credits=_optional_int(payload, "max_credits"),
    )


def build_video_edit_request(payload: dict[str, Any]) -> EditVideoRequest:
    """Map an ``edit`` queue payload dict onto :class:`EditVideoRequest`.

    Every wrong type is a ``TypeError``/``ValueError`` here, so :func:`decode_payload`
    reports it as :class:`QueueSchemaError` (exit 30) rather than failing later.
    """
    prompt = payload["prompt"]
    if not isinstance(prompt, str):
        msg = "prompt must be a string"
        raise TypeError(msg)
    for key in ("project_id", "project_name", "output_file"):
        _optional_str(payload, key)
    source_video = _optional_str(payload, "source_video")
    aspect_val = _optional_str(payload, "aspect")
    model_val = _optional_str(payload, "model")
    raw_max_credits = _optional_int(payload, "max_credits")
    if raw_max_credits is not None and raw_max_credits < 0:
        raise ValueError(_BAD_MAX_CREDITS)
    raw_count = _optional_int(payload, "count")
    raw_refs = payload.get("reference_images", [])
    if not isinstance(raw_refs, list) or not all(
        isinstance(p, str) for p in cast("list[Any]", raw_refs)
    ):
        msg = "reference_images must be a list of paths"
        raise TypeError(msg)
    return EditVideoRequest(
        prompt=prompt,
        source_video=Path(source_video) if source_video else None,
        source_media_id=_optional_str(payload, "source_media_id"),
        reference_images=tuple(Path(p) for p in cast("list[str]", raw_refs)),
        model=VideoModel.from_cli(model_val) or EDIT_DEFAULT_MODEL,
        aspect=VideoAspect.from_cli(aspect_val) if aspect_val else None,
        resolution=_optional_str(payload, "resolution"),
        count=raw_count if raw_count is not None else 1,
        max_credits=raw_max_credits,
    )
