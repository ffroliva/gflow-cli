"""Generate images through an API image provider: check, resolve references, call, save, record.

Shared by the CLI and the worker. Every refusal happens before any operation is recorded and
before any checkpoint. ``-n N`` makes N calls, each saved and recorded before the next; the
first failure stops the run, and a failure after a saved image is a partial result. History
records that run as succeeded, as it does a partial Flow run.
"""

from __future__ import annotations

import asyncio
import errno
import mimetypes
import os
import tempfile
import uuid
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import structlog

from gflow_cli import telemetry
from gflow_cli.api import _flow_session
from gflow_cli.api.credit_cap import mark_prior_work_billed
from gflow_cli.api.dto import GeneratedImage, GenerationCheckpoint
from gflow_cli.api.image import ASPECT_TO_CLI, Model, saved_images_warnings
from gflow_cli.data.models import AssetKind, OperationKind
from gflow_cli.data.recorder import OperationRecorder
from gflow_cli.data.repository import verified_local_path
from gflow_cli.errors import ConfigurationError, GFlowError, WireFormatError
from gflow_cli.paths import (
    adjust_key_extension,
    extension_from_magic,
    image_dimensions,
    image_output_path,
    numbered_path,
)
from gflow_cli.redaction import redact_prompt, redact_sensitive_text
from gflow_cli.services.image_decode import check_image_decodes
from gflow_cli.services.image_ports import GEMINI_PROFILE, ImageCall, ReferenceImage
from gflow_cli.services.mentions import parse_mentions
from gflow_cli.storage import cloud_info_from_path, is_cloud_path, write_asset_async

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from gflow_cli.api.dto import GenerationCheckpointObserver
    from gflow_cli.api.image import GenerateImageRequest, ImageRef
    from gflow_cli.config import Settings
    from gflow_cli.data.models import AssetLookup
    from gflow_cli.data.repository import DataRepository
    from gflow_cli.services.image_ports import ImageProvider, ImageResult

logger = structlog.get_logger(__name__)

#: The Flow image models the API serves, by the provider port's model name.
API_MODELS = {
    Model.NARWHAL: "nano2",
    Model.BELUGA_THINKING_MED: "nano3",
    Model.GEM_PIX_2: "nano-pro",
    Model.HARBOR_SEAL: "nano2-lite",
}
#: The API takes 20 MB per request; the rest is base64 growth and the prompt.
_MAX_REFERENCE_BYTES = 14 * 1024 * 1024
_ROUTE = "gemini:interactions"
_INTERRUPTED = "Interrupted while an image request was in flight; it may have been charged."
_RECONCILE_HINT = (
    "Check the usage of this API key in Google AI Studio before running the command again."
)
# Request value -> what the refusal calls it.
_FLOW_ONLY_LABELS = {
    "reference_entities": "a character reference",
    "reference_entity_names": "a character reference",
    "instructions": "instruction cards",
    "ui_mode": "a UI mode",
    "thinking_level": "a thinking level",
    "tools": "a prompt tool",
    "@Name mentions": "an @Name mention",
}


@dataclass(frozen=True)
class ApiImageOutcome:
    images: list[GeneratedImage]
    saved_paths: list[Path]
    requested: int
    error: GFlowError | None  # set only for a partial result
    warnings: list[dict[str, Any]]


@dataclass(frozen=True)
class _References:
    images: tuple[ReferenceImage, ...]
    files: tuple[Path, ...]
    asset_ids: tuple[str, ...]
    #: Set when the one reference is a stored interaction; ``images`` is then the resend.
    continuation: str | None


async def generate_api_images(
    provider: ImageProvider,
    request: GenerateImageRequest,
    *,
    count: int,
    out: Path | None,
    output_file: Path | None,
    settings: Settings,
    command: str,
    observe: GenerationCheckpointObserver = lambda cp: None,
    references: Sequence[ImageRef | Path] | None = None,
) -> ApiImageOutcome:
    """``references`` is the typed order of ``request.refs`` and ``request.ref_paths``; the
    images are sent in that order. Without it, the media IDs go first."""
    _refuse_flow_only(request)
    request = replace(request, prompt=request.prompt.replace("@@", "@"))  # the mention escape
    model = API_MODELS.get(request.model)
    if model is None:
        raise _refusal(f"The model {request.model.value} is not available through the API.")
    try:
        recorder = OperationRecorder.open(settings)
    except Exception as exc:
        raise _refusal(
            f"The local catalog could not be opened ({type(exc).__name__}).",
            hint="Restore access to the local catalog, then run the command again.",
        ) from None
    try:
        ordered = (*request.refs, *request.ref_paths) if references is None else references
        refs = _resolve_references(request, ordered, recorder.repository, settings)

        def target(index: int, media_id: str) -> Path:
            return _target(settings, out, output_file, index, count, media_id)

        for index in range(1, count + 1):
            _probe_writable(settings, target(index, "probe"))
        try:
            op_id = recorder.start_api_image(
                profile_dir=settings.profile_subdir(GEMINI_PROFILE),
                command=command,
                mode=OperationKind.I2I if refs.files or refs.asset_ids else OperationKind.T2I,
                request=request,
                input_asset_ids=refs.asset_ids,
            )
        except Exception as exc:
            raise _refusal(
                f"The local catalog could not record the run ({type(exc).__name__}).",
                hint="Restore access to the local catalog, then run the command again.",
            ) from None
        return await _run(
            provider, request, model, refs, count, target, recorder, op_id, settings, observe
        )
    finally:
        recorder.close()


@dataclass(frozen=True)
class _PendingImage:
    image: GeneratedImage
    result: ImageResult
    position: int
    saved_path: Path | None = None


async def _run(
    provider: ImageProvider,
    request: GenerateImageRequest,
    model: str,
    refs: _References,
    count: int,
    target: Callable[[int, str], Path],
    recorder: OperationRecorder,
    op_id: str,
    settings: Settings,
    observe: GenerationCheckpointObserver,
) -> ApiImageOutcome:
    call = ImageCall(
        prompt=request.prompt,
        model=model,
        aspect=ASPECT_TO_CLI[request.aspect],
        references=() if refs.continuation else refs.images,
        previous_interaction_id=refs.continuation,
    )
    images: list[GeneratedImage] = []
    saved: list[Path] = []
    warnings: list[dict[str, Any]] = []
    pending: _PendingImage | None = None
    error: GFlowError | None = None
    try:
        for position in range(count):
            call, result = await _call(provider, call, refs, observe, billed_before=bool(saved))
            image = _generated(request, result)
            pending = _PendingImage(image=image, result=result, position=position)
            path, save_warning = await _save(
                settings, target(position + 1, image.media_name), result
            )
            pending = _PendingImage(image=image, result=result, position=position, saved_path=path)
            if (decode_reason := await check_image_decodes(result.data)) is not None:
                raise _decode_error(decode_reason, path, result)
            if save_warning is not None:
                warnings.append(save_warning)
            images.append(image)
            saved.append(path)
            if len(saved) == 1:
                telemetry.note_transport("api")
            pending = None
            _record(
                warnings,
                image,
                path,
                partial(
                    recorder.add_api_image,
                    op_id=op_id,
                    image=image,
                    saved_path=path,
                    position=position,
                    interaction_id=result.interaction_id,
                    stored=settings.gemini_store,
                    usage=result.usage,
                    cloud_info=cloud_info_from_path(path),
                ),
                prompt=request.prompt,
            )
            media_ids = tuple(i.media_name for i in images)
            observe(GenerationCheckpoint(phase="remote_started", media_ids=media_ids))
    except Exception as exc:
        _record_unsaved(
            recorder,
            op_id=op_id,
            pending=pending,
            stored=settings.gemini_store,
            prompt=request.prompt,
        )
        # A failure after a saved image is a partial result: the saved images were billed.
        if not saved:
            _finish_quietly(recorder, op_id, exc)
            raise
        if isinstance(exc, GFlowError):
            error = exc
        else:
            error = _untyped_after_save(exc)
        # A plain re-run would pay for the saved images again; asking only for the missing
        # ones is safe only when the failed call itself was not billed.
        billed = f"{len(saved)} of {count} images were billed and saved"
        hint = (
            f"{billed}; ask only for the missing ones."
            if error.charged == "no"
            else f"{billed}. {_RECONCILE_HINT}"
        )
        mark_prior_work_billed(error, True, hint=hint)
    except BaseException:  # Ctrl-C, task cancel: the call in flight may have been billed
        _record_unsaved(
            recorder,
            op_id=op_id,
            pending=pending,
            stored=settings.gemini_store,
            prompt=request.prompt,
        )
        _finish_quietly(recorder, op_id, _interrupted(pending))
        raise
    _record(
        warnings,
        None,
        None,
        partial(recorder.finish_api_image, op_id=op_id, error=None),
        prompt=request.prompt,
    )
    checks = saved_images_warnings(request, images, saved, reference_files=refs.files)
    return ApiImageOutcome(images, saved, count, error, [*checks, *warnings])


async def _call(
    provider: ImageProvider,
    call: ImageCall,
    refs: _References,
    observe: GenerationCheckpointObserver,
    *,
    billed_before: bool,
) -> tuple[ImageCall, ImageResult]:
    """One call, and the one resend a gone interaction allows; returns the call to repeat."""
    observe(GenerationCheckpoint(phase="submit_attempted"))
    try:
        return call, await provider.generate(call)
    except GFlowError as exc:
        if exc.charged == "no" and not billed_before:
            observe(GenerationCheckpoint(phase="submit_refused"))
        gone = exc.status == 404 and isinstance(exc, ConfigurationError)
        if not (gone and call.previous_interaction_id and refs.images):
            raise
    call = replace(call, references=refs.images, previous_interaction_id=None)
    observe(GenerationCheckpoint(phase="submit_attempted"))
    try:
        return call, await provider.generate(call)
    except GFlowError as exc:
        if exc.charged == "no" and not billed_before:
            observe(GenerationCheckpoint(phase="submit_refused"))
        raise


def _generated(request: GenerateImageRequest, result: ImageResult) -> GeneratedImage:
    return GeneratedImage(
        media_name=str(uuid.uuid4()),
        workflow_id="",
        seed=0,
        prompt=request.prompt,
        model_name_type=request.model.value,
        aspect_ratio=request.aspect.value,
        fife_url="",
        dimensions=image_dimensions(result.data) or (0, 0),
        transport="gemini_api",
    )


def _target(
    settings: Settings,
    out: Path | None,
    output_file: Path | None,
    index: int,
    count: int,
    media_id: str,
) -> Path:
    """The same names as a Flow image (``cli_image._download_images``)."""
    if output_file is not None:
        return output_file if count == 1 else numbered_path(output_file, index)
    if out is not None:
        return out / f"{media_id}_{index}.png"
    return image_output_path(settings.output_dir, job_id=media_id, index=index)


async def _inspect_declared_target(declared: Path) -> Literal["free", "occupied", "unverified"]:
    """Inspect whether *declared* is free, occupied, or unverified on cloud storage."""
    if is_cloud_path(declared):
        try:
            return "occupied" if await asyncio.to_thread(declared.exists) else "free"
        except Exception:  # noqa: BLE001 - cloud backends raise non-OSError (e.g. gcsfs HttpError)
            return "unverified"
    return "occupied" if os.path.lexists(declared) else "free"


async def _save(
    settings: Settings, path: Path, result: ImageResult
) -> tuple[Path, dict[str, Any] | None]:
    suffix_warning: dict[str, Any] | None = None
    try:
        path = adjust_key_extension(_flow_session.write_target(settings, path), result.data)
        if (
            extension_from_magic(result.data[:12]) is None
            and result.mime_type.startswith("image/")
            and mimetypes.guess_type(path.name)[0] != result.mime_type
        ):
            # Unknown bytes: name the file by the type the provider declared.
            declared = path.with_suffix(mimetypes.guess_extension(result.mime_type) or path.suffix)
            # The preflight could not know this name: take it only when nothing is there.
            # lexists: a dangling Windows junction is neither a symlink nor existing.
            if declared != path:
                state = await _inspect_declared_target(declared)
                if state == "free":
                    path = declared
                elif state == "occupied":
                    suffix_warning = {
                        "type": "declared_suffix_kept_existing",
                        "path": str(path),
                        "existing_path": str(declared),
                        "mime_type": result.mime_type,
                        "message": (
                            f"{declared} already exists and was kept; saved the "
                            f"{result.mime_type} image at {path} instead."
                        ),
                    }
                else:
                    suffix_warning = {
                        "type": "declared_suffix_unverified",
                        "path": str(path),
                        "existing_path": str(declared),
                        "mime_type": result.mime_type,
                        "message": (
                            f"Could not verify whether {declared} already exists; saved the "
                            f"{result.mime_type} image at {path} instead."
                        ),
                    }
        await write_asset_async(path, result.data, charged="yes", next_action="reconcile")
    except Exception as exc:  # noqa: BLE001 - every fault here comes after a billed image
        said = exc.detail if isinstance(exc, ConfigurationError) else type(exc).__name__
        error = ConfigurationError(
            detail=(
                f"{said}. The image was generated (interaction {result.interaction_id}) "
                "but not saved."
            ),
            route=_ROUTE,
            remediation_hint=(
                "Point --out (or GFLOW_CLI_OUTPUT_DIR / GFLOW_CLI_STORAGE_URI) at a location "
                "this process can write. The image was charged and is not saved."
            ),
            charged="yes",
            next_action="reconcile",
        )
        raise error from None
    return path, suffix_warning


# The first bytes of each format the writer renames a file for.
_HEADS = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF89a", b"RIFF\x00\x00\x00\x00WEBP")


def _probe_writable(settings: Settings, target: Path) -> None:
    """Fail before any call when the output location cannot take a file."""
    if settings.storage_uri:
        try:
            _flow_session.write_target(settings, target)
        except (ImportError, ValueError) as exc:
            raise _refusal(f"GFLOW_CLI_STORAGE_URI cannot be used: {exc}") from None
        return
    directory = target.parent
    try:
        # The saved name takes the extension of the bytes that come back.
        # A symlink could carry the image out of this directory; a pipe would block the write.
        for path in sorted({target, *(adjust_key_extension(target, head) for head in _HEADS)}):
            if os.path.lexists(path) and (
                path.is_symlink() or not (path.is_file() and os.access(path, os.W_OK))
            ):
                raise OSError(errno.EACCES, f"{path.name} is not a writable file")
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=directory):
            pass
    except OSError as exc:
        raise _refusal(
            f"The output directory cannot be written ({exc.strerror or type(exc).__name__}).",
            hint="Point --out or --out-file at a directory this process can write.",
        ) from None


def _record(
    warnings: list[dict[str, Any]],
    image: GeneratedImage | None,
    path: Path | None,
    write: Callable[[], object],
    *,
    prompt: str,
) -> None:
    """A catalog write; a fault warns and keeps the run, because the image is already paid."""
    try:
        write()
    except Exception as exc:  # noqa: BLE001 - the file is saved; the catalog is secondary
        detail = redact_prompt(str(exc), prompt)
        detail = redact_sensitive_text(detail)
        logger.warning(
            "data.persistence_failed_after_success",
            error_class=type(exc).__name__,
            detail=detail,
            media_id=image.media_name if image else None,
            local_path=str(path) if path else None,
        )
        message = "The local history was not updated."
        warning: dict[str, Any] = {"type": "catalog_not_updated", "message": message}
        if image is not None and path is not None:
            message = f"{path} was saved, but the local history was not updated."
            warning |= {"message": message, "media_name": image.media_name, "path": str(path)}
        warnings.append(warning)


def _record_unsaved(
    recorder: OperationRecorder,
    *,
    op_id: str,
    pending: _PendingImage | None,
    stored: bool,
    prompt: str,
) -> None:
    """Catalog a paid image whose save failed or was interrupted (#2074)."""
    if pending is None:
        return
    try:
        recorder.add_api_image(
            op_id=op_id,
            image=pending.image,
            saved_path=pending.saved_path,
            position=pending.position,
            interaction_id=pending.result.interaction_id,
            stored=stored,
            usage=pending.result.usage,
            cloud_info=(
                cloud_info_from_path(pending.saved_path) if pending.saved_path is not None else None
            ),
        )
    except Exception as exc:  # noqa: BLE001 - never mask the save error or interrupt
        detail = redact_sensitive_text(redact_prompt(str(exc), prompt))
        logger.warning(
            "data.persistence_failed_after_success",
            error_class=type(exc).__name__,
            detail=detail,
            media_id=pending.image.media_name,
            local_path=str(pending.saved_path) if pending.saved_path is not None else None,
        )


def _decode_error(reason: str, path: Path, result: ImageResult) -> WireFormatError:
    """A returned paid image failed to decode after its raw bytes were preserved at *path*."""
    interaction = f" (interaction {result.interaction_id})" if result.interaction_id else ""
    error = WireFormatError(
        detail=(
            f"The returned image{interaction} did not decode ({reason}); "
            f"raw bytes were kept at {path}."
        ),
        route=_ROUTE,
        remediation_hint=f"Inspect the preserved bytes at {path}. {_RECONCILE_HINT}",
    )
    error.title = "Gemini API returned an unreadable image"
    error.args = (f"{error.title}: {error.detail}",)
    error.charged = "yes"  # the API returned an image, as when saving it fails
    error.next_action = "reconcile"
    error.retryable = False
    return error


def _finish_quietly(recorder: OperationRecorder, op_id: str, error: BaseException | None) -> None:
    try:
        recorder.finish_api_image(op_id=op_id, error=error)
    except Exception as exc:  # noqa: BLE001 - never mask the error being raised
        logger.warning("failure_record_skipped", error_class=type(exc).__name__)


def _untyped_after_save(exc: Exception) -> GFlowError:
    """Only the class name: an untyped message can carry a prompt or a key."""
    logger.warning("api_image.untyped_failure_after_save", error_class=type(exc).__name__)
    error = GFlowError(
        f"The run stopped after a saved image ({type(exc).__name__}).",
        route=_ROUTE,
        remediation_hint=_RECONCILE_HINT,
        charged="yes",
        next_action="reconcile",
    )
    error.__cause__ = exc
    return error


def _interrupted(pending: _PendingImage | None = None) -> GFlowError:
    detail = _INTERRUPTED
    charged = "maybe"
    if pending is not None:
        interaction = pending.result.interaction_id
        if pending.saved_path is not None:
            detail = (
                f"Image generation completed (interaction {interaction}) and was saved at "
                f"{pending.saved_path}, but verification was interrupted."
            )
        else:
            detail = (
                f"Image generation completed (interaction {interaction}), "
                "but saving was interrupted."
            )
        charged = "yes"
    return GFlowError(
        detail,
        route=_ROUTE,
        remediation_hint=_RECONCILE_HINT,
        charged=charged,
        next_action="reconcile",
    )


# --- checks and references -----------------------------------------------------------------


def _refusal(detail: str, *, hint: str | None = None) -> ConfigurationError:
    return ConfigurationError(
        detail=detail,
        route=_ROUTE,
        remediation_hint=hint or "Change the request; nothing was sent or charged.",
        charged="no",
        next_action="fix_input",
    )


def _refuse_flow_only(request: GenerateImageRequest) -> None:
    values = {
        "reference_entities": request.reference_entities,
        "reference_entity_names": request.reference_entity_names,
        "instructions": request.instructions,
        "ui_mode": request.ui_mode,
        "thinking_level": request.thinking_level,
        "tools": request.tool,
        "@Name mentions": parse_mentions(request.prompt),
    }
    used = dict.fromkeys(label for key, label in _FLOW_ONLY_LABELS.items() if values[key])
    if used:
        raise _refusal(
            f"The API provider does not take {', '.join(used)}; those are Flow features.",
            hint="Drop them, or generate with the Flow provider.",
        )


def _resolve_references(
    request: GenerateImageRequest,
    references: Sequence[ImageRef | Path],
    repo: DataRepository,
    settings: Settings,
) -> _References:
    files: list[Path] = []
    optional_files: list[Path] = []
    asset_ids: list[str] = []
    continuation: str | None = None
    for ref in references:
        if isinstance(ref, Path):
            files.append(ref)
            continue
        asset = _catalog_image(repo, ref.name)
        asset_ids.append(asset.id)
        local = _local_copy(asset)
        interaction = _continuable(repo, asset, request, settings)
        if interaction and len(references) == 1:
            continuation = interaction
            if local is not None:
                optional_files.append(local)
        elif local is None:
            raise _refusal(f"The image {ref.name} has no local copy to send.")
        else:
            files.append(local)
    if continuation is not None and not files:
        resend = _read_optional_resend(optional_files)
        # A copy too large to resend is not read again by the post-save check either.
        checked = tuple(optional_files) if resend else ()
        return _References(resend, checked, tuple(asset_ids), continuation)
    return _References(_read_references(files), tuple(files), tuple(asset_ids), continuation)


def _read_optional_resend(files: list[Path]) -> tuple[ReferenceImage, ...]:
    """Read local bytes only for a 404 resend; never block a stored-interaction edit."""
    if not files:
        return ()
    try:
        return _read_references(files)
    except ConfigurationError:
        return ()


def _catalog_image(repo: DataRepository, media_id: str) -> AssetLookup:
    found = repo.find_assets_by_any_id(media_id)
    images = [a for a in found if a.kind is AssetKind.IMAGE]
    if not images:
        what = "is not an image" if found else "is not in the local catalog"
        raise _refusal(f"The reference {media_id} {what}.")
    # Prefer the API's own record: only it can carry a stored interaction.
    return next((a for a in images if a.profile_name == GEMINI_PROFILE), images[0])


def _local_copy(asset: AssetLookup) -> Path | None:
    return next((p for f in asset.local_files if (p := verified_local_path(f))), None)


def _continuable(
    repo: DataRepository, asset: AssetLookup, request: GenerateImageRequest, settings: Settings
) -> str | None:
    """The stored interaction to continue, when storage is on and the model is the same."""
    meta = asset.metadata_json
    interaction = meta.get("interaction_id")
    if (
        asset.profile_name != GEMINI_PROFILE
        or not settings.gemini_store
        or meta.get("stored") is not True
        or not isinstance(interaction, str)
        or repo.get_asset_model(asset.id) != request.model.value
    ):
        return None
    return interaction


def _read_references(files: list[Path]) -> tuple[ReferenceImage, ...]:
    """Size, then type, then the bytes: nothing is read in full before both checks pass."""
    total = 0
    for path in files:
        try:
            total += path.stat().st_size
        except OSError:
            raise _refusal(f"The reference file {path} cannot be read.") from None
    if total > _MAX_REFERENCE_BYTES:
        raise _refusal(f"The references total {total} bytes; the limit is 14 MB.")
    try:
        mimes = [_mime(path) for path in files]
        return tuple(ReferenceImage(p.read_bytes(), m) for p, m in zip(files, mimes, strict=True))
    except OSError as exc:
        raise _refusal(f"A reference file cannot be read ({type(exc).__name__}).") from None


def _mime(path: Path) -> str:
    with path.open("rb") as fh:
        head = fh.read(12)
    extension = extension_from_magic(head)
    mime = (
        {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp"}.get(extension)
        if extension
        else None
    )
    if mime is not None:
        return mime
    raise _refusal(f"The reference file {path} is not a PNG, JPEG or WEBP image.")
