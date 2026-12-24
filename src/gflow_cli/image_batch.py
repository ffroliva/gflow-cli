"""Shared image-batch helpers for JSON runs and shell multi-prompt t2i."""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from gflow_cli._cli_helpers import (
    client_visibility,
    ensure_project,
    image_route,
    safe_path_text,
)
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.dto import BatchSubmissionResult, ProjectInfo
from gflow_cli.api.generation_route import Route
from gflow_cli.api.image import (
    Aspect,
    GenerateImageRequest,
    ImageRef,
    Model,
    aspect_choices,
    describe_result_warning,
    saved_images_warnings,
)
from gflow_cli.api.model_catalog import RETIRED
from gflow_cli.api.transports.ui_automation import UiAutomationTransport
from gflow_cli.config import get_settings, parse_jitter_range
from gflow_cli.data.models import OperationKind
from gflow_cli.data.recorder import (
    OperationRecorder,
    escalate_asset_collision,
    record_failed_operation_safe,
    record_undownloaded_images_safe,
)
from gflow_cli.errors import (
    BatchIntegrityError,
    BatchPartialError,
    ConfigurationError,
    DataIntegrityError,
    DataStoreError,
    GFlowError,
    MediaAttributionError,
    ModelQuotaReachedError,
    RpcResponseUnavailableError,
    active_exit_code,
    exit_code_for,
    legacy_exit_code_for,
)
from gflow_cli.redaction import redact_sensitive_text
from gflow_cli.services.model_catalog import check_request_models
from gflow_cli.storage import cloud_info_from_path

if TYPE_CHECKING:
    from collections.abc import Callable, Container, Coroutine

    from gflow_cli.api.dto import GeneratedImage
    from gflow_cli.api.submit_policy import BrowserVisibility
    from gflow_cli.tools.invocation import AppliedTool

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
        flow_media_id=flow_media_id,
        local_path=str(local_path) if local_path is not None else None,
    )
    console.print("[yellow]Generated media was saved, but local history was not updated.[/yellow]")


def _prompt_hash(text: str) -> str:
    """Short, deterministic, non-reversible hash for observability."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


ALLOWED_ASPECT_RATIOS: tuple[str, ...] = tuple(aspect_choices())
ALLOWED_MODELS: tuple[str, ...] = (
    "nano2",
    "nano21",
    "nano2.1",
    "nano-2.1",
    "nano-pro",
    "nano2-lite",
    "nano3",
    "nano-3",
    "image4",
    "imagen4",
)
#: ``ALLOWED_MODELS`` without the names of models Flow has retired (#2068).
OFFERED_MODELS: tuple[str, ...] = tuple(
    name for name in ALLOWED_MODELS if Model.from_cli(name) not in RETIRED
)
MIN_PROMPTS = 1
MAX_PROMPTS = 50
# Maximum prompts allowed in a manifest batch. Intentionally small to keep
# batch runs predictable; change here or override via config if needed.
MAX_BATCH_PROMPTS: int = 5
MIN_TEXT_LEN = 1
MAX_TEXT_LEN = 2000
MIN_COUNT = 1
MAX_COUNT = 4
DEFAULT_ASPECT_RATIO = "9:16"
# Default anti-bot jitter range (seconds) between prompt submissions in
# multi-prompt runs. Deliberately small — enough to break a perfectly uniform
# burst signature without wasting wall-clock. Widen via --jitter or
# GFLOW_CLI_JITTER_RANGE (e.g. 10-30) when runs start tripping the WAF.
JITTER_MIN_SECONDS: float = 0.5
JITTER_MAX_SECONDS: float = 1.5


def resolve_jitter_range(spec: str | None) -> tuple[float, float]:
    """Resolve the anti-bot jitter range.

    Precedence: explicit ``spec`` (the ``--jitter`` flag) > the ``jitter_range``
    setting (``GFLOW_CLI_JITTER_RANGE`` env var or ``.env``) > the small
    0.5-1.5 s default. Formats per :func:`gflow_cli.config.parse_jitter_range`:
    ``MIN-MAX`` (e.g. ``10-30``), a single number ``N`` meaning uniform
    ``[0, N]`` (mirrors ``video chain --jitter``), or ``0`` to disable.

    Raises:
        ConfigurationError: when an explicit ``spec`` is unparseable. (A bad
            settings value fails earlier, at settings load.)
    """
    if spec is None:
        spec = get_settings().jitter_range
    if spec is None:
        return (JITTER_MIN_SECONDS, JITTER_MAX_SECONDS)
    try:
        return parse_jitter_range(spec)
    except ValueError as exc:
        raise ConfigurationError(str(exc)) from None


DEFAULT_MODEL = "nano2"
DEFAULT_COUNT = 1
MAX_PROMPT_FILE_BYTES = 512 * 1024

_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


@dataclass(frozen=True)
class BatchPromptItem:
    """One prompt entry for image batch execution.

    ``text`` is the prompt actually submitted (already tool-expanded when a
    ``--tool`` was applied). ``original_prompt`` / ``tool`` carry the provenance
    the recorder writes; both are ``None`` when no tool ran.
    """

    text: str
    aspect_ratio: str = DEFAULT_ASPECT_RATIO
    model: str = DEFAULT_MODEL
    count: int = DEFAULT_COUNT
    output_filename: str | None = None
    index: int = 0
    original_prompt: str | None = None
    tool: AppliedTool | None = None
    ref: str | None = None
    reference_entity: str | None = None


_BATCH_REF = re.compile(r"batch:(0|[1-9][0-9]*)", re.ASCII)
_MEDIA_ID = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")


def batch_parent(item: BatchPromptItem) -> int | None:
    """The row index ``item.ref`` names (``"batch:N"``), or None without a reference.

    Raises ConfigurationError for anything but the exact ``batch:<index>`` form: ``int()``
    alone would accept ``"batch: 1"``, ``"batch:01"``, ``"batch:1_0"`` (10) and non-ASCII
    digits (#913).
    """
    if item.ref is None or not item.ref.startswith("batch:"):
        return None  # no reference, or a local file
    match = _BATCH_REF.fullmatch(item.ref)
    if match is None:
        msg = (
            f"prompts[{item.index}].ref {item.ref!r} is not a batch reference: "
            'use "batch:<row index>", e.g. "batch:0".'
        )
        raise ConfigurationError(msg)
    return int(match.group(1))


def order_batch_rows(rows: list[BatchPromptItem]) -> list[BatchPromptItem]:
    """Validate intra-batch references and return the rows in a stable run order.

    File order is kept; a row is deferred only until the row it references has run, so a
    manifest that is already in order runs unchanged (the #317 resolver reshuffled it).
    A referenced row must make exactly one image: ``batch:N`` names one image.
    """
    by_index = {row.index: row for row in rows}
    parents: dict[int, int] = {}
    for row in rows:
        parent = batch_parent(row)
        if parent is None:
            continue
        if parent == row.index:
            msg = f"prompts[{row.index}].ref {row.ref!r} references itself."
            raise ConfigurationError(msg)
        if parent not in by_index:
            msg = f"prompts[{row.index}].ref {row.ref!r} names a row that does not exist."
            raise ConfigurationError(msg)
        if by_index[parent].count != 1:
            msg = (
                f"prompts[{parent}] makes {by_index[parent].count} images, so "
                f"prompts[{row.index}].ref {row.ref!r} is ambiguous: a referenced row "
                'needs "count": 1.'
            )
            raise ConfigurationError(msg)
        parents[row.index] = parent

    ordered: list[BatchPromptItem] = []
    done: set[int] = set()
    pending = list(rows)
    while pending:
        ready = [r for r in pending if parents.get(r.index) in (None, *done)]
        if not ready:
            cycle = sorted(r.index for r in pending)
            msg = f"prompts{cycle} reference each other in a cycle; no row can run first."
            raise ConfigurationError(msg)
        # One row per pass, the earliest ready in file order: a child runs as soon as its
        # parent has, never ahead of an earlier independent row.
        first = ready[0]
        ordered.append(first)
        done.add(first.index)
        pending.remove(first)
    return ordered


@dataclass(frozen=True)
class ParsedPromptLine:
    """A prompt line with source metadata for diagnostics."""

    text: str
    source_label: str
    line_number: int
    prompt_index: int


@dataclass
class BatchOutcome:
    """Single-prompt outcome tracked in the run loop."""

    index: int
    prompt: BatchPromptItem
    status: str
    saved_paths: list[Path] = field(default_factory=lambda: [])
    error: str | None = None
    exit_code: int = 0
    # What Flow generated, kept apart from the download result: a row whose transfer
    # failed still has its image in the project, and a `batch:N` child references it
    # (#913, SCENARIO #35).
    images: list[GeneratedImage] = field(default_factory=lambda: [])
    # #1534: the saved-file checks (aspect, echoed reference, tiny file); shown on the row.
    warnings: list[dict[str, Any]] = field(default_factory=lambda: [])


def resolve_exit_code(exc: GFlowError) -> int:
    return exit_code_for(exc)


def safe_terminal_text(value: str) -> str:
    """Strip ANSI controls and escape Rich markup before terminal rendering."""
    return escape(_ANSI_RE.sub("", value))


def safe_prompt_preview(prompt: str, *, max_chars: int = 60) -> str:
    """Display-safe, bounded prompt preview. Does not mutate request prompts."""
    clean = safe_terminal_text(prompt)
    return clean if len(clean) <= max_chars else clean[: max_chars - 3] + "..."


def _prompt_file_label(path: Path) -> str:
    return f"--prompts-file {safe_terminal_text(path.name)}"


def _validate_prompt_count(count: int) -> None:
    if not (MIN_PROMPTS <= count <= MAX_PROMPTS):
        msg = (
            f"Prompt source must contain between {MIN_PROMPTS} and {MAX_PROMPTS} "
            f"prompts (got {count})."
        )
        raise ConfigurationError(
            msg,
        )


def _validate_prompt_text(text: str, *, source_label: str, line_number: int | None) -> None:
    if not (MIN_TEXT_LEN <= len(text) <= MAX_TEXT_LEN):
        location = source_label
        if line_number is not None:
            location += f" line {line_number}"
        msg = (
            f"{location}: prompt length must be between {MIN_TEXT_LEN} and "
            f"{MAX_TEXT_LEN} characters (got {len(text)})."
        )
        raise ConfigurationError(
            msg,
        )


def parse_prompt_lines(text: str, *, source_label: str) -> tuple[ParsedPromptLine, ...]:
    """Parse shell prompt text: one prompt per line, blanks/comments skipped."""
    parsed: list[ParsedPromptLine] = []
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        if line_number == 1:
            raw_line = raw_line.removeprefix("\ufeff")
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        _validate_prompt_text(line, source_label=source_label, line_number=line_number)
        parsed.append(
            ParsedPromptLine(
                text=line,
                source_label=source_label,
                line_number=line_number,
                prompt_index=len(parsed),
            ),
        )
    _validate_prompt_count(len(parsed))
    return tuple(parsed)


def read_prompt_file(path: Path) -> tuple[ParsedPromptLine, ...]:
    """Read and parse a prompt file using basename-only diagnostics."""
    label = _prompt_file_label(path)
    try:
        stat = path.stat()
    except OSError as exc:
        msg = f"{label}: file not found or is not readable."
        raise ConfigurationError(msg) from exc
    if not path.is_file():
        msg = f"{label}: must be a regular file."
        raise ConfigurationError(msg)
    if stat.st_size > MAX_PROMPT_FILE_BYTES:
        msg = f"{label}: file must be at most 512 KiB."
        raise ConfigurationError(msg)
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        msg = f"{label}: file must be valid UTF-8."
        raise ConfigurationError(msg) from exc
    except OSError as exc:
        msg = f"{label}: failed to read file."
        raise ConfigurationError(msg) from exc
    return parse_prompt_lines(text, source_label=label)


_ALLOWED_PROMPT_KEYS: frozenset[str] = frozenset(
    {"text", "aspect_ratio", "model", "count", "output_filename", "ref", "reference_entity"},
)


def parse_batch_item_dict(p: dict[str, Any], idx: int) -> BatchPromptItem:
    """Parse and validate a dictionary (e.g. from JSON) into a BatchPromptItem.

    Used by `gflow run` to centralize validation logic.
    """
    unknown = set(p) - _ALLOWED_PROMPT_KEYS
    if unknown:
        msg = (
            f"prompts[{idx}] has unknown key(s) {sorted(unknown)!r}. "
            f"Valid: {sorted(_ALLOWED_PROMPT_KEYS)!r}."
        )
        raise ConfigurationError(
            msg,
        )
    text_raw = p.get("text")
    if not isinstance(text_raw, str):
        msg = f"prompts[{idx}].text must be a string."
        raise ConfigurationError(msg)
    if not (MIN_TEXT_LEN <= len(text_raw) <= MAX_TEXT_LEN):
        msg = (
            f"prompts[{idx}].text length must be between {MIN_TEXT_LEN} "
            f"and {MAX_TEXT_LEN} (got {len(text_raw)})."
        )
        raise ConfigurationError(
            msg,
        )
    aspect_ratio = p.get("aspect_ratio", DEFAULT_ASPECT_RATIO)
    if aspect_ratio not in ALLOWED_ASPECT_RATIOS:
        msg = (
            f"prompts[{idx}].aspect_ratio {aspect_ratio!r} is invalid. "
            f"Valid: {list(ALLOWED_ASPECT_RATIOS)!r}."
        )
        raise ConfigurationError(
            msg,
        )
    model = p.get("model", DEFAULT_MODEL)
    if model not in ALLOWED_MODELS:
        msg = f"prompts[{idx}].model {model!r} is invalid. Valid: {list(OFFERED_MODELS)!r}."
        raise ConfigurationError(
            msg,
        )
    count = p.get("count", DEFAULT_COUNT)
    if not isinstance(count, int) or isinstance(count, bool):
        msg = f"prompts[{idx}].count must be an integer."
        raise ConfigurationError(msg)
    if not (MIN_COUNT <= count <= MAX_COUNT):
        msg = f"prompts[{idx}].count must be between {MIN_COUNT} and {MAX_COUNT} (got {count})."
        raise ConfigurationError(
            msg,
        )
    output_filename = p.get("output_filename")
    if output_filename is not None and (
        not isinstance(output_filename, str) or not output_filename
    ):
        msg = f"prompts[{idx}].output_filename must be a non-empty string."
        raise ConfigurationError(msg)
    ref = p.get("ref")
    if ref is not None and not isinstance(ref, str):
        msg = f"prompts[{idx}].ref must be a string."
        raise ConfigurationError(msg)
    reference_entity = p.get("reference_entity")
    if reference_entity is not None and not isinstance(reference_entity, str):
        msg = f"prompts[{idx}].reference_entity must be a string."
        raise ConfigurationError(msg)
    # #913: both fields were parsed and then silently ignored (the row ran as plain
    # text-to-image, exit 0). `"ref"` takes an earlier row (`batch:N`, validated by
    # `order_batch_rows`) or a local image file (resolved and checked when the run
    # config is loaded); a media id and `reference_entity` are refused.
    for key, value in (("ref", ref), ("reference_entity", reference_entity)):
        if key == "ref" and isinstance(value, str) and not _MEDIA_ID.fullmatch(value):
            continue
        if value is not None:
            msg = (
                f"prompts[{idx}].{key} is not supported yet: manifest references were "
                "never applied (#913). A row's `ref` names an earlier row "
                '("batch:N") or a local image file, not a media id; for that use '
                "`gflow image i2i --ref <media id>`."
            )
            raise ConfigurationError(msg)
    return BatchPromptItem(
        text=text_raw,
        aspect_ratio=aspect_ratio,
        model=model,
        count=count,
        output_filename=output_filename,
        index=idx,
        ref=ref,
        reference_entity=reference_entity,
    )


def _validate_item_values(
    *,
    aspect_ratio: str,
    model: str,
    count: object,
    label: str,
) -> None:
    if aspect_ratio not in ALLOWED_ASPECT_RATIOS:
        msg = (
            f"{label}.aspect_ratio {aspect_ratio!r} is invalid. "
            f"Valid: {list(ALLOWED_ASPECT_RATIOS)!r}."
        )
        raise ConfigurationError(
            msg,
        )
    if model not in ALLOWED_MODELS:
        msg = f"{label}.model {model!r} is invalid. Valid: {list(OFFERED_MODELS)!r}."
        raise ConfigurationError(
            msg,
        )
    if not isinstance(count, int) or isinstance(count, bool):
        msg = f"{label}.count must be an integer."
        raise ConfigurationError(msg)
    if not (MIN_COUNT <= count <= MAX_COUNT):
        msg = f"{label}.count must be between {MIN_COUNT} and {MAX_COUNT} (got {count})."
        raise ConfigurationError(
            msg,
        )


def prompt_items_from_parsed(
    parsed: tuple[ParsedPromptLine, ...],
    *,
    aspect_ratio: str,
    model: str,
    count: int,
) -> tuple[BatchPromptItem, ...]:
    _validate_item_values(
        aspect_ratio=aspect_ratio,
        model=model,
        count=count,
        label="prompt",
    )
    return tuple(
        BatchPromptItem(
            text=item.text,
            aspect_ratio=aspect_ratio,
            model=model,
            count=count,
            output_filename=f"prompt_{item.prompt_index}",
            index=item.prompt_index,
        )
        for item in parsed
    )


def prompt_items_from_texts(
    prompts: tuple[str, ...],
    *,
    aspect_ratio: str,
    model: str,
    count: int,
    source_label: str,
) -> tuple[BatchPromptItem, ...]:
    _validate_prompt_count(len(prompts))
    _validate_item_values(
        aspect_ratio=aspect_ratio,
        model=model,
        count=count,
        label="prompt",
    )
    items: list[BatchPromptItem] = []
    for index, text in enumerate(prompts):
        _validate_prompt_text(text, source_label=source_label, line_number=None)
        items.append(
            BatchPromptItem(
                text=text,
                aspect_ratio=aspect_ratio,
                model=model,
                count=count,
                output_filename=f"prompt_{index}",
                index=index,
            ),
        )
    return tuple(items)


def planned_row_route(item: BatchPromptItem, transport: str | None) -> Route:
    """The route a row takes, decided before launch.

    A row referencing an image or a character routes to the UI: whether its reference can
    be sent direct is known only once the referenced image exists in the project.
    """
    if item.ref is not None or item.reference_entity is not None:
        return Route.UI
    return image_route(_to_request(item), transport=transport)


def _row_error(exc: GFlowError) -> str:
    """A failed row keeps one string, so a quota reset estimate goes in it (#2000)."""
    error = f"{type(exc).__name__}: {exc}"
    if isinstance(exc, ModelQuotaReachedError) and exc.resets_at:
        error += f" (estimated reset: {exc.resets_at})"
    return error


async def run_one_image_prompt(
    *,
    client: Any,
    project_id: str | None,
    idx: int,
    item: BatchPromptItem,
    output_dir: Path,
    recorder: OperationRecorder | None = None,
    profile_name: str | None = None,
    profile_dir: Path | None = None,
    command: str = "image t2i",
    project_title: str | None = None,
    reference: ImageRef | None = None,
    project_created: bool = True,
    reference_file: Path | None = None,
) -> BatchOutcome:
    """Generate images for one prompt and download them.

    ``reference_file`` is the local copy of ``reference``, for the echo check (#1534).

    When ``project_id`` is ``None``, the client creates a new Flow project for
    this prompt (isolation mode). Pass an explicit ID to reuse a shared project.

    When ``recorder``/``profile_name``/``profile_dir`` are provided, a failed
    prompt also persists a FAILED operation row (#341) before the outcome is
    returned, and a successful one is recorded with its images (#913).
    """
    req = GenerateImageRequest(
        prompt=item.text,
        aspect=Aspect.from_cli(item.aspect_ratio),
        model=Model.from_cli(item.model),
        original_prompt=item.original_prompt,
        tool=item.tool,
        # An image already in this run's project (`batch:N`, or a local file uploaded
        # once), referenced in place. Never a `local_path`: that fallback would
        # re-upload a duplicate (#913).
        refs=(reference,) if reference is not None else (),
    )
    stem = item.output_filename or f"prompt_{idx}"
    mode = OperationKind.I2I if req.refs else OperationKind.T2I

    def record_failure(exc: BaseException, flow_media_ids: list[str] | None = None) -> None:
        if profile_name is not None and profile_dir is not None:
            record_failed_operation_safe(
                recorder,
                logger=logger,
                profile_name=profile_name,
                profile_dir=profile_dir,
                command=command,
                mode=mode,
                exc=exc,
                request=req,
                flow_project_id=project_id,
                flow_media_ids=flow_media_ids or (),
            )

    try:
        if item.count == 1:
            img = await client.generate_image(project_id=project_id, req=req)
            images: list[GeneratedImage] = [img]
        else:
            images = await client.generate_images_batch(
                project_id=project_id,
                req=req,
                count=item.count,
            )
    except Exception as exc:
        # #341: both typed and unexpected failures reach the funnel (the
        # single-prompt CLI paths catch `Exception`; batch coverage must not
        # be narrower). Batch semantics unchanged: GFlowError becomes a "fail"
        # outcome, anything else still propagates.
        record_failure(exc)
        if not isinstance(exc, GFlowError):
            raise
        return BatchOutcome(
            index=idx,
            prompt=item,
            status="fail",
            error=_row_error(exc),
            exit_code=legacy_exit_code_for(exc),
        )

    saved: list[Path] = []
    try:
        for img_idx, img in enumerate(images):
            target = output_dir / f"{stem}_{img_idx}.png"
            saved.append(await client.download_image(img, target))
    except BaseException as exc:
        # The images exist in Flow; only the local copy failed. Report the row as failed
        # but keep what Flow generated, so a `batch:N` child can still reference it, and
        # record it (#1035): STARTED here, turned FAILED by record_failure.
        logger.warning("batch.download_failed", index=idx, error_class=type(exc).__name__)
        started: list[str] = []
        # shortcut: with no project_id here (or no recorder context) the ids are only in
        # the outcome and this log line, not the catalog; record_failure writes a bare row.
        logger.warning(
            "batch.download_failed_ids", index=idx, flow_media_ids=[i.media_name for i in images]
        )
        if profile_name is not None and profile_dir is not None and project_id:
            started = record_undownloaded_images_safe(
                recorder,
                logger=logger,
                profile_name=profile_name,
                profile_dir=profile_dir,
                project=ProjectInfo(project_id=project_id, title=project_title or ""),
                project_created=project_created,
                request=req,
                images=images,
                saved_paths=saved,
                input_media_ids=[ref.name for ref in req.refs],
                operation_kind=mode.value,
            )
        if not isinstance(exc, Exception):  # Ctrl-C / cancel: keep the STARTED row, stop
            raise
        record_failure(exc, started)
        return BatchOutcome(
            index=idx,
            prompt=item,
            status="fail",
            saved_paths=saved,
            images=list(images),
            error=f"download failed: {type(exc).__name__}: {exc}",
            exit_code=legacy_exit_code_for(exc) if isinstance(exc, GFlowError) else 1,
        )
    if recorder is not None and profile_name is not None and profile_dir is not None and project_id:
        try:
            _record_row_success(
                recorder=recorder,
                profile_name=profile_name,
                profile_dir=profile_dir,
                project=ProjectInfo(project_id=project_id, title=project_title or ""),
                request=req,
                images=list(images),
                saved=saved,
                operation_kind=mode.value,
                project_created=project_created,
            )
        except MediaAttributionError as exc:
            # Same as the manifest path: the generation succeeded, so this row fails
            # without a FAILED-operation record, and the run goes on (#913 review).
            logger.warning("batch.media_attribution_collision", index=idx, error=str(exc))
            return BatchOutcome(
                index=idx,
                prompt=item,
                status="fail",
                saved_paths=saved,
                images=list(images),
                error=f"{type(exc).__name__}: {exc}",
                exit_code=legacy_exit_code_for(exc),
            )
    return BatchOutcome(
        index=idx,
        prompt=item,
        status="ok",
        saved_paths=saved,
        images=list(images),
        warnings=saved_images_warnings(
            req, images, saved, [reference_file] if reference_file else []
        ),
    )


def _record_row_success(
    *,
    recorder: OperationRecorder,
    profile_name: str,
    profile_dir: Path,
    project: ProjectInfo,
    request: GenerateImageRequest,
    images: list[GeneratedImage],
    saved: list[Path],
    operation_kind: str,
    project_created: bool = True,
) -> None:
    """Record one successful row; a store failure warns and never fails the row.

    Same collision escalation as the manifest path's :func:`_try_record_images`.
    """
    try:
        recorder.record_generated_images(
            profile_name=profile_name,
            profile_dir=profile_dir,
            project=project,
            request=request,
            images=images,
            saved_paths=saved,
            cloud_storage_infos=[cloud_info_from_path(path) for path in saved],
            input_media_ids=[ref.name for ref in request.refs],
            operation_kind=operation_kind,
            project_created=project_created,
        )
    except DataStoreError as exc:
        if isinstance(exc, DataIntegrityError):
            escalate_asset_collision(exc, images=images, saved_paths=saved)
        _warn_persistence_failed_after_success(
            exc=exc,
            flow_media_id=images[0].media_name if images else None,
            local_path=saved[0] if saved else None,
        )


def saved_title(warnings: list[dict[str, str]], project_id: str, requested: str) -> str:
    """The title Flow saved when it kept another one, else the requested one (#1804)."""
    return next(
        (
            w["saved_title"]
            for w in warnings
            if w.get("type") == "project_title_unconfirmed" and w.get("project_id") == project_id
        ),
        requested,
    )


def refuse_retired_rows(
    profile_dir: Path,
    prompts: tuple[BatchPromptItem, ...],
    resumed: Container[int] = (),
    *,
    warn: bool = False,
) -> None:
    """#2068: refuse the run if a row still to submit has a retired model. The commands call it
    before a prompt tool or the project. ``warn``: see :func:`check_request_models`."""
    models = [Model.from_cli(item.model) for item in prompts if item.index not in resumed]
    check_request_models(profile_dir, models, warn=warn)


async def run_image_batch(
    *,
    profile_dir: Path,
    transport: str | None,
    prompts: tuple[BatchPromptItem, ...],
    output_dir: Path,
    continue_on_error: bool,
    project_title: str,
    client_factory: Callable[..., Any] | None = None,
    jitter_range: tuple[float, float] | None = None,
    _profile_name: str | None = None,
    _recorder: OperationRecorder | None = None,
    # Required (no default): a mislabeling default would silently stamp a new
    # caller's failure rows with another command's name (#341 review).
    _command: str,
    project_id: str | None = None,
    resumed: dict[int, BatchOutcome] | None = None,
    warning_sink: list[dict[str, str]] | None = None,
) -> list[BatchOutcome]:
    """Run prompts sequentially through one FlowApiClient session.

    Rows run in dependency order (``order_batch_rows``) but keep their own index for
    file names and results, which are returned in file order. A row whose ``batch:N``
    parent produced no image is skipped with the reason, never submitted without it.

    ``project_id`` generates every row into that existing project instead of a new
    one titled ``project_title``; its catalog title is then left as it is.

    ``resumed`` maps a row index to the outcome a previous run already produced in this
    project (#934): that row is not submitted, and a ``batch:N`` child references it.

    ``warning_sink`` collects the result warnings of creating the project (#1804).
    """
    results: dict[int, BatchOutcome] = {}
    # One upload per distinct local file per run (one run, one project).
    uploads: dict[str, ImageRef] = {}
    # Uploads whose outcome is unknown (#1009): they may have saved, so never re-upload.
    lost_uploads: dict[str, RpcResponseUnavailableError] = {}
    project_created = project_id is None
    sink = warning_sink if warning_sink is not None else []

    async def image_worker(
        client: Any,
        project_id: str,
        _position: int,
        item: BatchPromptItem,
    ) -> BatchOutcome:
        if resumed and (done := resumed.get(item.index)) is not None:
            results[item.index] = done
            return done
        parent = batch_parent(item)
        reference: ImageRef | None = None
        reference_file: Path | None = None
        if parent is not None:
            parent_outcome = results.get(parent)
            if parent_outcome is None or not parent_outcome.images:
                skipped = parent_outcome is not None and parent_outcome.status == "skipped"
                outcome = BatchOutcome(
                    index=item.index,
                    prompt=item,
                    status="skipped",
                    error=f"parent row {parent} {'was skipped' if skipped else 'failed'}",
                )
                results[item.index] = outcome
                return outcome
            image = parent_outcome.images[0]
            reference_file = next(iter(parent_outcome.saved_paths), None)
            reference = ImageRef(
                name=image.media_name, display_name=image.display_name or "", in_project=True
            )
        elif item.ref is not None:
            # A local file, validated when the config was loaded: uploaded into this
            # run's project once, then referenced in place by every row that names it.
            cached = uploads.get(item.ref)
            if cached is None:
                try:
                    if item.ref in lost_uploads:
                        raise lost_uploads[item.ref]
                    cached = await client.upload_reference(project_id, Path(item.ref))
                except Exception as exc:  # noqa: BLE001 - one row's upload must not end the run
                    # Like a generation failure: the row fails with the reason and the run
                    # goes on. Not cached, so a later row naming the file retries it --
                    # unless the outcome is unknown: then a retry could duplicate the asset.
                    if isinstance(exc, RpcResponseUnavailableError):
                        lost_uploads[item.ref] = exc
                    logger.warning(
                        "batch.reference_upload_failed",
                        index=item.index,
                        error_class=type(exc).__name__,
                    )
                    outcome = BatchOutcome(
                        index=item.index,
                        prompt=item,
                        status="fail",
                        error=f"reference upload failed: {type(exc).__name__}: {exc}",
                        exit_code=legacy_exit_code_for(exc) if isinstance(exc, GFlowError) else 1,
                    )
                    results[item.index] = outcome
                    return outcome
                uploads[item.ref] = cached
            reference, reference_file = cached, Path(item.ref)
        outcome = await run_one_image_prompt(
            client=client,
            project_id=project_id,
            idx=item.index,
            item=item,
            output_dir=output_dir,
            recorder=_recorder,
            profile_name=_profile_name,
            profile_dir=profile_dir,
            command=_command,
            project_title=saved_title(sink, project_id, project_title),
            reference=reference,
            project_created=project_created,
            reference_file=reference_file,
        )
        results[item.index] = outcome
        return outcome

    outcomes = await run_sequential_batch(
        profile_dir=profile_dir,
        # A run with any UI row launches headed for the whole run (SCENARIO.md row 34).
        visibility=client_visibility(
            get_settings(), [planned_row_route(item, transport) for item in prompts]
        ),
        transport=transport,
        items=tuple(order_batch_rows(list(prompts))),
        continue_on_error=continue_on_error,
        project_title=project_title,
        worker=image_worker,
        client_factory=client_factory,
        output_dir=output_dir,
        jitter_range=jitter_range,
        project_id=project_id,
        warning_sink=sink,
    )
    return sorted(outcomes, key=lambda outcome: outcome.index)


async def run_sequential_batch(
    *,
    profile_dir: Path,
    visibility: BrowserVisibility,
    transport: str | None,
    items: tuple[Any, ...],
    continue_on_error: bool,
    project_title: str,
    worker: Callable[[Any, str, int, Any], Coroutine[Any, Any, BatchOutcome]],
    output_dir: Path | None = None,
    client_factory: Callable[..., Any] | None = None,
    jitter_range: tuple[float, float] | None = None,
    project_id: str | None = None,
    warning_sink: list[dict[str, str]] | None = None,
) -> list[BatchOutcome]:
    """Generic sequential orchestrator for Flow API batches.

    ``project_id`` runs the batch in that existing project; otherwise one is created,
    and ``warning_sink`` receives its title warning when Flow kept another title (#1804).

    ``jitter_range`` paces submissions with a random ``uniform(min, max)`` sleep
    before every prompt after the first (anti-bot cadence, same contract as the
    manifest batch path). ``None`` (the default) resolves the configured range
    via :func:`resolve_jitter_range`; ``(0, 0)`` disables pacing.
    """
    if jitter_range is None:
        jitter_range = resolve_jitter_range(None)
    if output_dir:
        output_dir.mkdir(parents=True, exist_ok=True)

    outcomes: list[BatchOutcome] = []
    factory = client_factory or FlowApiClient
    async with factory(
        profile_dir=profile_dir, visibility=visibility, transport=transport
    ) as client:
        run_project_id, title_warnings = await ensure_project(client, project_id, project_title)
        if warning_sink is not None:
            warning_sink.extend(title_warnings)
        for idx, item in enumerate(items):
            if idx > 0 and jitter_range and jitter_range[1] > 0:
                delay = random.uniform(*jitter_range)  # noqa: S311 - pacing, not crypto
                logger.info("batch_jitter_sleep", seconds=round(delay, 2), index=idx)
                await asyncio.sleep(delay)
            outcome = await worker(client, run_project_id, idx, item)
            outcomes.append(outcome)
            if outcome.status == "fail" and not continue_on_error:
                for skip_idx in range(idx + 1, len(items)):
                    outcomes.append(
                        BatchOutcome(
                            # The row's own index: under dependency order the loop
                            # position is not the row (#913).
                            index=getattr(items[skip_idx], "index", skip_idx),
                            prompt=items[skip_idx],
                            status="skipped",
                        ),
                    )
                break
    return outcomes


# ---------------------------------------------------------------------------
# Manifest parsing — TSV and JSON formats for `gflow image batch`
# ---------------------------------------------------------------------------


def _validate_batch_prompt_count(count: int) -> None:
    if not (1 <= count <= MAX_BATCH_PROMPTS):
        msg = f"Manifest must contain between 1 and {MAX_BATCH_PROMPTS} prompts (got {count})."
        raise ConfigurationError(
            msg,
        )


def _tsv_parse_count(
    raw_count: str,
    *,
    default_count: int,
    source_label: str,
    line_number: int,
) -> int:
    """Parse the ``count`` column of a TSV row. Empty falls back to the default."""
    if not raw_count:
        return default_count
    try:
        count = int(raw_count)
    except ValueError as exc:
        msg = f"{source_label} line {line_number}: count {raw_count!r} is not an integer."
        raise ConfigurationError(
            msg,
        ) from exc
    if not (MIN_COUNT <= count <= MAX_COUNT):
        msg = (
            f"{source_label} line {line_number}: count must be {MIN_COUNT}–{MAX_COUNT} "
            f"(got {count})."
        )
        raise ConfigurationError(
            msg,
        )
    return count


def _tsv_parse_aspect(
    raw_aspect: str,
    *,
    default_aspect_ratio: str,
    source_label: str,
    line_number: int,
) -> str:
    """Parse the ``aspect_ratio`` column of a TSV row, validating against the allowed set."""
    aspect_ratio = raw_aspect or default_aspect_ratio
    if aspect_ratio not in ALLOWED_ASPECT_RATIOS:
        msg = (
            f"{source_label} line {line_number}: aspect_ratio {aspect_ratio!r} invalid. "
            f"Valid: {list(ALLOWED_ASPECT_RATIOS)!r}."
        )
        raise ConfigurationError(
            msg,
        )
    return aspect_ratio


def _tsv_parse_model(
    raw_model: str,
    *,
    default_model: str,
    source_label: str,
    line_number: int,
) -> str:
    """Parse the ``model`` column of a TSV row, validating against the allowed set."""
    model = raw_model or default_model
    if model not in ALLOWED_MODELS:
        msg = (
            f"{source_label} line {line_number}: model {model!r} invalid. "
            f"Valid: {list(OFFERED_MODELS)!r}."
        )
        raise ConfigurationError(
            msg,
        )
    return model


def parse_tsv_manifest(
    text: str,
    *,
    default_count: int = DEFAULT_COUNT,
    default_aspect_ratio: str = DEFAULT_ASPECT_RATIO,
    default_model: str = DEFAULT_MODEL,
    source_label: str = "manifest.tsv",
) -> tuple[BatchPromptItem, ...]:
    """Parse an image batch TSV manifest.

    Columns (tab-separated): ``prompt``, ``count`` (optional), ``aspect_ratio``
    (optional), ``model`` (optional). Lines starting with ``#`` and blank lines
    are skipped. Missing or empty optional columns fall back to their defaults.
    """
    items: list[BatchPromptItem] = []
    for line_number, raw in enumerate(text.splitlines(), start=1):
        if line_number == 1:
            raw = raw.removeprefix("﻿")
        # Blank/comment detection uses stripped form; column split uses raw
        # so that a leading tab (empty prompt column) is preserved.
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        cols = raw.split("\t")
        prompt = cols[0].strip()
        if not prompt:
            msg = f"{source_label} line {line_number}: prompt column is required."
            raise ConfigurationError(
                msg,
            )
        _validate_prompt_text(prompt, source_label=source_label, line_number=line_number)

        count = _tsv_parse_count(
            cols[1].strip() if len(cols) > 1 else "",
            default_count=default_count,
            source_label=source_label,
            line_number=line_number,
        )
        aspect_ratio = _tsv_parse_aspect(
            cols[2].strip() if len(cols) > 2 else "",
            default_aspect_ratio=default_aspect_ratio,
            source_label=source_label,
            line_number=line_number,
        )
        model = _tsv_parse_model(
            cols[3].strip() if len(cols) > 3 else "",
            default_model=default_model,
            source_label=source_label,
            line_number=line_number,
        )

        items.append(
            BatchPromptItem(
                text=prompt,
                aspect_ratio=aspect_ratio,
                model=model,
                count=count,
                output_filename=f"prompt_{len(items)}",
                index=len(items),
            ),
        )

    _validate_batch_prompt_count(len(items))
    return tuple(items)


def parse_json_manifest(
    data: Any,
    *,
    default_count: int = DEFAULT_COUNT,
    default_aspect_ratio: str = DEFAULT_ASPECT_RATIO,
    default_model: str = DEFAULT_MODEL,
) -> tuple[BatchPromptItem, ...]:
    """Parse a JSON manifest (already decoded) into BatchPromptItems.

    Each entry may specify: ``text`` (required), ``count``, ``aspect_ratio``,
    ``model``, ``output_filename``. Missing optional fields fall back to
    defaults before validation.
    """
    if not isinstance(data, list):
        msg = "JSON manifest must be a top-level array."
        raise ConfigurationError(msg)
    items: list[BatchPromptItem] = []
    for idx, raw_entry in enumerate(data):  # type: ignore[union-attr]
        if not isinstance(raw_entry, dict):
            msg = f"prompts[{idx}] must be an object."
            raise ConfigurationError(msg)
        entry: dict[str, Any] = raw_entry  # type: ignore[assignment]
        # Inject defaults for missing optional keys before delegating validation.
        entry_with_defaults: dict[str, Any] = {
            "count": default_count,
            "aspect_ratio": default_aspect_ratio,
            "model": default_model,
            **entry,
        }
        items.append(parse_batch_item_dict(entry_with_defaults, idx))
    _validate_batch_prompt_count(len(items))
    return tuple(items)


def parse_manifest_file(
    path: Path,
    *,
    default_count: int = DEFAULT_COUNT,
    default_aspect_ratio: str = DEFAULT_ASPECT_RATIO,
    default_model: str = DEFAULT_MODEL,
) -> tuple[BatchPromptItem, ...]:
    """Read and parse a manifest file, dispatching on ``.json`` / ``.tsv`` extension."""
    if not path.is_file():
        msg = f"Manifest file not found: {path}"
        raise ConfigurationError(msg)
    suffix = path.suffix.lower()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        msg = f"Cannot read manifest {path.name}: {exc}"
        raise ConfigurationError(msg) from exc
    if suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            msg = f"Manifest {path.name} is not valid JSON: {exc}"
            raise ConfigurationError(msg) from exc
        return parse_json_manifest(
            data,
            default_count=default_count,
            default_aspect_ratio=default_aspect_ratio,
            default_model=default_model,
        )
    if suffix == ".tsv":
        return parse_tsv_manifest(
            text,
            default_count=default_count,
            default_aspect_ratio=default_aspect_ratio,
            default_model=default_model,
            source_label=path.name,
        )
    msg = f"Unsupported manifest format {suffix!r}. Use .json or .tsv."
    raise ConfigurationError(msg)


# ---------------------------------------------------------------------------
# Manifest batch runner — used by `gflow image batch`
# ---------------------------------------------------------------------------


def _to_request(item: BatchPromptItem) -> GenerateImageRequest:
    """Convert a BatchPromptItem to a GenerateImageRequest for the transport."""
    return GenerateImageRequest(
        prompt=item.text,
        aspect=Aspect.from_cli(item.aspect_ratio),
        model=Model.from_cli(item.model),
        count=item.count,
        original_prompt=item.original_prompt,
        tool=item.tool,
    )


async def _download_item_images(
    *,
    client: Any,
    item: BatchPromptItem,
    result: BatchSubmissionResult,
    output_dir: Path,
    saved: list[Path],
) -> list[Path]:
    """Download all images for one ok BatchSubmissionResult into ``saved``; return it."""
    stem = item.output_filename or f"prompt_{item.index}"
    for img_idx, img in enumerate(result.images):
        target = output_dir / f"{stem}_{img_idx}.png"
        path = await client.download_image(img, target)
        saved.append(path)
        try:
            sha = hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]
        except (OSError, TypeError):
            sha = "unreadable"
        logger.info(
            "image_batch.row_completed",
            row_idx=item.index,
            output_idx=img_idx,
            prompt_hash=result.prompt_hash,
            project_id=result.project_id,
            sha256_prefix=sha,
            outcome="ok",
        )
    return saved


def _try_record_images(
    *,
    recorder: OperationRecorder | None,
    profile_name: str | None,
    profile_dir: Path | None,
    item: BatchPromptItem,
    result: BatchSubmissionResult,
    saved: list[Path],
) -> None:
    """Persist generated-image metadata; warn on DataStoreError (non-fatal).

    Collision escalation (issue #281/#282 review): a ``DataIntegrityError``
    whose ``route`` is the asset-collision constraint means the write itself
    violated a local DB constraint — most likely the per-profile uniqueness of
    ``flow_media_id`` — i.e. the just-downloaded file may be a pre-existing
    asset rather than genuinely new media. ``escalate_asset_collision`` raises
    ``MediaAttributionError`` for that route and returns normally for any
    other (unrelated) ``DataIntegrityError``, in which case this falls through
    to the same warn-and-continue path as a plain ``DataStoreError``.
    """
    if recorder is None or profile_name is None or profile_dir is None:
        return
    _record_row_success(
        recorder=recorder,
        profile_name=profile_name,
        profile_dir=profile_dir,
        project=ProjectInfo(project_id=result.project_id, title="gflow-cli image batch"),
        request=_to_request(item),
        images=list(result.images),
        saved=saved,
        operation_kind="t2i",
    )


def _record_download_failure(
    *,
    recorder: OperationRecorder | None,
    profile_name: str | None,
    profile_dir: Path | None,
    item: BatchPromptItem,
    result: BatchSubmissionResult,
    saved: list[Path],
    exc: BaseException,
) -> None:
    """Record what Flow generated when downloading a row fails (#1035).

    Writes a STARTED operation with any files saved so far, then updates that
    same row to FAILED for ``Exception`` subclasses (leaving interrupts as
    STARTED).
    """
    if recorder is None or profile_name is None or profile_dir is None:
        return
    request = _to_request(item)
    started = record_undownloaded_images_safe(
        recorder,
        logger=logger,
        profile_name=profile_name,
        profile_dir=profile_dir,
        project=ProjectInfo(project_id=result.project_id, title="gflow-cli image batch"),
        request=request,
        images=result.images,
        saved_paths=saved,
        operation_kind="t2i",
    )
    if isinstance(exc, Exception):
        record_failed_operation_safe(
            recorder,
            logger=logger,
            profile_name=profile_name,
            profile_dir=profile_dir,
            command="image batch",
            mode=OperationKind.T2I,
            exc=exc,
            request=request,
            flow_project_id=result.project_id,
            flow_media_ids=started,
        )


def _download_failed_outcome(
    item: BatchPromptItem,
    result: BatchSubmissionResult,
    saved: list[Path],
    exc: Exception,
) -> BatchOutcome:
    """Build a fail outcome for a row whose download failed after generation."""
    logger.warning(
        "image_batch.download_failed",
        row_idx=item.index,
        prompt_hash=result.prompt_hash,
        project_id=result.project_id,
        error_class=type(exc).__name__,
        saved=len(saved),
    )
    return BatchOutcome(
        index=item.index,
        prompt=item,
        status="fail",
        saved_paths=saved,
        images=list(result.images),
        error=f"download failed: {type(exc).__name__}: {redact_sensitive_text(str(exc))}",
        exit_code=legacy_exit_code_for(exc) if isinstance(exc, GFlowError) else 1,
    )


def _attribution_collision_outcome(
    item: BatchPromptItem,
    result: BatchSubmissionResult,
    saved: list[Path],
    exc: MediaAttributionError,
) -> BatchOutcome:
    """Build a fail outcome for a media attribution collision (not recorded as FAILED)."""
    logger.warning(
        "image_batch.media_attribution_collision",
        row_idx=item.index,
        prompt_hash=result.prompt_hash,
        project_id=result.project_id,
        error=str(exc),
    )
    # NOT recorded as a FAILED operation (#341 review): by this point the
    # generation itself succeeded and credits were spent — the collision is
    # local attribution bookkeeping, and recording it would pollute the
    # failure dataset the feature exists to build.
    return BatchOutcome(
        index=item.index,
        prompt=item,
        status="fail",
        saved_paths=saved,
        images=list(result.images) if saved else [],
        error=f"{type(exc).__name__}: {exc}",
        exit_code=legacy_exit_code_for(exc),
    )


async def _process_ok_row(
    *,
    client: Any,
    item: BatchPromptItem,
    result: BatchSubmissionResult,
    output_dir: Path,
    profile_name: str | None,
    profile_dir: Path | None,
    recorder: OperationRecorder | None,
    continue_on_error: bool = False,
) -> BatchOutcome:
    """Verify attribution, download, and (optionally) record ONE 'ok' row.

    Raises ``MediaAttributionError`` if a collision is detected — either the
    pre-download guard (``recorder.verify_media_attribution``) or the
    post-download collision escalation inside ``_try_record_images`` — and any
    download error unless ``continue_on_error`` is True, in which case both
    become a "fail" outcome preserving any files already saved. Interrupts
    (``CancelledError``, ``KeyboardInterrupt``) always propagate.
    """
    saved: list[Path] = []
    try:
        if recorder is not None and profile_name is not None:
            recorder.verify_media_attribution(profile_name=profile_name, images=result.images)
        try:
            await _download_item_images(
                client=client, item=item, result=result, output_dir=output_dir, saved=saved
            )
        except BaseException as exc:
            _record_download_failure(
                recorder=recorder,
                profile_name=profile_name,
                profile_dir=profile_dir,
                item=item,
                result=result,
                saved=saved,
                exc=exc,
            )
            if not isinstance(exc, Exception) or not continue_on_error:
                raise
            return _download_failed_outcome(item, result, saved, exc)

        _try_record_images(
            recorder=recorder,
            profile_name=profile_name,
            profile_dir=profile_dir,
            item=item,
            result=result,
            saved=saved,
        )
    except MediaAttributionError as exc:
        if not continue_on_error:
            raise
        return _attribution_collision_outcome(item, result, saved, exc)

    return BatchOutcome(
        index=item.index,
        prompt=item,
        status="ok",
        saved_paths=saved,
        images=list(result.images),
        warnings=saved_images_warnings(_to_request(item), result.images, saved),
    )


async def _download_results(
    *,
    client: Any,
    prompts: tuple[BatchPromptItem, ...],
    results: list[BatchSubmissionResult],
    output_dir: Path,
    profile_name: str | None = None,
    profile_dir: Path | None = None,
    recorder: OperationRecorder | None = None,
    continue_on_error: bool = True,
) -> list[BatchOutcome]:
    """Download images from ok BatchSubmissionResults and build BatchOutcome list.

    ``continue_on_error`` contract (#281/#282, #2278): a per-row download
    failure or ``MediaAttributionError`` collision inside
    :func:`_process_ok_row` is converted to a "fail" outcome when
    ``continue_on_error`` is True so later rows still download (keeping any
    images already saved for the failing row). When ``continue_on_error`` is
    False the error aborts the batch. ``CancelledError`` and
    ``KeyboardInterrupt`` always propagate.
    """
    outcomes: list[BatchOutcome] = []
    for item, result in zip(prompts, results, strict=False):
        if result.status != "ok":
            if result.error is not None and profile_name is not None and profile_dir is not None:
                record_failed_operation_safe(
                    recorder,
                    logger=logger,
                    profile_name=profile_name,
                    profile_dir=profile_dir,
                    command="image batch",
                    mode=OperationKind.T2I,
                    exc=result.error,
                    request=_to_request(item),
                    flow_project_id=result.project_id,
                )
            outcomes.append(
                BatchOutcome(
                    index=item.index,
                    prompt=item,
                    status="fail",
                    error=(
                        f"{type(result.error).__name__}: {result.error}"
                        if result.error
                        else "unknown"
                    ),
                ),
            )
            logger.info(
                "image_batch.row_completed",
                row_idx=item.index,
                prompt_hash=result.prompt_hash,
                project_id=result.project_id,
                outcome="fail",
            )
            continue

        outcomes.append(
            await _process_ok_row(
                client=client,
                item=item,
                result=result,
                output_dir=output_dir,
                profile_name=profile_name,
                profile_dir=profile_dir,
                recorder=recorder,
                continue_on_error=continue_on_error,
            )
        )

    return outcomes


async def run_manifest_image_batch(
    *,
    profile_dir: Path,
    transport: str | None,
    prompts: tuple[BatchPromptItem, ...],
    output_dir: Path,
    continue_on_error: bool,
    jitter_range: tuple[float, float] | None = None,
    client_factory: Callable[..., Any] | None = None,
    profile_name: str | None = None,
    recorder: OperationRecorder | None = None,
) -> list[BatchOutcome]:
    """Run a manifest batch via the transport's stay-mounted batch method.

    All prompts share one Flow project (always-same-project semantics; there
    is no per-prompt project toggle). The transport opens the editor once and
    runs **strictly serially**: each prompt is configured, submitted, and its
    generation awaited before the next prompt is submitted (see
    ``_run_one_prompt_in_batch`` — configure → attach listener → submit →
    await → detach → parse), with a random ``jitter_range`` pause between
    submissions (``None`` resolves the configured range via
    :func:`resolve_jitter_range`). Returns per-prompt
    ``BatchSubmissionResult`` records once every row has resolved.

    Jitter is the *submission-cadence* anti-bot control on top of that serial
    rhythm — only one generation is ever in flight at a time.

    Raises:
        RuntimeError: if the resolved transport is not
            ``UiAutomationTransport`` (the only transport that implements
            ``generate_images_batch``).
        BatchPartialError: on fail-fast when some prompts already produced
            downloadable images before the failing prompt. The orchestrator
            downloads the partial results before re-raising so no paid credits
            are lost.
        BatchIntegrityError: when fewer files were saved than the images Flow
            returned (silent mis-delivery guard).
    """
    if jitter_range is None:
        jitter_range = resolve_jitter_range(None)
    requests = [_to_request(item) for item in prompts]
    output_dir.mkdir(parents=True, exist_ok=True)
    factory = client_factory or FlowApiClient
    # The stay-mounted batch drives the Flow UI for every row: the UI-path visibility.
    async with factory(
        profile_dir=profile_dir,
        transport=transport,
        out_dir=output_dir,
    ) as client:
        # Capability check: only UiAutomationTransport implements generate_images_batch.
        if not isinstance(client.transport, UiAutomationTransport):
            msg = (
                f"gflow image batch requires the ui_automation transport; "
                f"got {type(client.transport).__name__}"
            )
            raise RuntimeError(
                msg,
            )

        # Single delegation — transport handles editor/listener/jitter logic.
        batch_start = time.monotonic()
        last_submit_ts: float | None = None
        try:
            results = await client.transport.generate_images_batch(
                prompts=requests,
                jitter_range=jitter_range,
                continue_on_error=continue_on_error,
            )
        except BatchPartialError as exc:
            # Fail-fast salvage: download partial results before re-raising.
            partial_outcomes = await _download_results(
                client=client,
                prompts=prompts,
                results=list(exc.partial_results),
                output_dir=output_dir,
                profile_name=profile_name,
                profile_dir=profile_dir,
                recorder=recorder,
                continue_on_error=continue_on_error,
            )
            raise BatchPartialError(
                detail=exc.detail,
                route=exc.route,
                partial_results=tuple(partial_outcomes),
                cause=exc.cause,
            ) from exc.cause

        # Emit per-prompt observability events now that the transport has
        # returned real project_id values (spec §5.4).  We reconstruct a
        # monotone "submission timestamp" by spacing results 1 ms apart so
        # inter_submission_latency_ms is well-defined without live clocks.
        for idx, (item, result) in enumerate(zip(prompts, results, strict=False)):
            now = batch_start + idx * 0.001  # synthetic monotone tick per result
            t_since_prev = None if last_submit_ts is None else int((now - last_submit_ts) * 1000)
            if t_since_prev is not None:
                logger.info(
                    "image_batch.inter_submission_latency_ms",
                    row_idx=idx,
                    latency_ms=t_since_prev,
                )
            logger.info(
                "image_batch.submission_attempt",
                row_idx=idx,
                prompt_hash=_prompt_hash(item.text),
                aspect=item.aspect_ratio,
                model=item.model,
                jitter_enabled=jitter_range != (0.0, 0.0),
                t_since_prev_submit_ms=t_since_prev,
                project_id=result.project_id,
            )
            logger.info(
                "image_batch.submission_result",
                row_idx=idx,
                outcome=result.status,
                project_id=result.project_id,
            )
            last_submit_ts = now

        # Happy path: download every ok result.
        outcomes = await _download_results(
            client=client,
            prompts=prompts,
            results=results,
            output_dir=output_dir,
            profile_name=profile_name,
            profile_dir=profile_dir,
            recorder=recorder,
            continue_on_error=continue_on_error,
        )

        # Post-download integrity check, against what Flow returned: a short reply is
        # reported on the row (#1489), a file lost after it is not.
        ok_outcomes = [o for o in outcomes if o.status == "ok"]
        expected_files = sum(len(o.images) for o in ok_outcomes)
        actual_files = sum(len(o.saved_paths) for o in ok_outcomes)
        if actual_files != expected_files:
            missing_indices = tuple(
                o.index for o in ok_outcomes if len(o.saved_paths) < len(o.images)
            )
            raise BatchIntegrityError(
                detail=f"expected {expected_files} files, got {actual_files}",
                route="run_manifest_image_batch",
                prompt_indices=missing_indices,
            )

        return outcomes


def _row_status_and_detail(outcome: BatchOutcome) -> tuple[str, str]:
    """The summary table's ``status`` and ``detail`` cells for one row."""
    if outcome.status == "fail":
        detail = outcome.error or ""
        if outcome.saved_paths:
            saved_text = " · ".join(safe_path_text(path) for path in outcome.saved_paths)
            detail = f"saved: {saved_text} · {detail}" if detail else f"saved: {saved_text}"
        return "[red]FAIL[/red]", detail
    if outcome.status not in ("ok", "resumed"):
        return "[yellow]SKIPPED[/yellow]", outcome.error or "(not attempted)"
    detail = " · ".join(safe_path_text(path) for path in outcome.saved_paths)
    if outcome.status == "resumed":
        return "[cyan]RESUMED[/cyan]", detail
    saved, requested = len(outcome.saved_paths), outcome.prompt.count
    if saved < requested:  # #1489
        detail += f" · {saved} of {requested} images returned"
    for warning in outcome.warnings:  # #1534
        detail += f" · {safe_terminal_text(describe_result_warning(warning))}"
    return "[green]OK[/green]", detail


def render_image_batch_summary(outcomes: list[BatchOutcome], *, title: str) -> int:
    """Print a Rich table + return the aggregate exit code."""
    table = Table(title=title)
    table.add_column("#", justify="right")
    table.add_column("prompt", overflow="fold")
    table.add_column("ratio")
    table.add_column("status")
    table.add_column("detail", overflow="fold")
    for outcome in outcomes:
        status_str, detail = _row_status_and_detail(outcome)
        table.add_row(
            str(outcome.index),
            safe_prompt_preview(outcome.prompt.text),
            outcome.prompt.aspect_ratio,
            status_str,
            safe_terminal_text(detail),
        )
    console.print(table)
    tally = Counter(outcome.status for outcome in outcomes)
    console.print(
        f"\n{tally['ok']}/{len(outcomes)} succeeded · {tally['fail']} failure(s)"
        f" · {tally['skipped']} skipped"
        + (f" · {tally['resumed']} resumed" if tally["resumed"] else ""),
    )
    # Rows hold legacy codes so the priority between failures never depends on the mode.
    return active_exit_code(max((outcome.exit_code for outcome in outcomes), default=0))
