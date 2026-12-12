"""Reporting, plan rendering, and output formatting helpers for `gflow video` (#1158).

Extracted from cli_video.py to keep the module below file length and complexity limits.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import click
import structlog
from rich.console import Console
from rich.markup import escape

from gflow_cli import json_output
from gflow_cli._cli_helpers import OutputFormat, print_result_warnings, safe_path_text
from gflow_cli.api.image import PARTIAL_RESULT_EXIT_CODE
from gflow_cli.api.transports import migrated_extend
from gflow_cli.errors import DataStoreError, FlowApiError, GFlowError

if TYPE_CHECKING:
    from gflow_cli.api.video import VideoResult
    from gflow_cli.data.recorder import OperationRecorder
    from gflow_cli.storage import AnyPath

_logger = structlog.get_logger(__name__)

__all__ = [
    "_chain_json",
    "_emit_chain_result",
    "_emit_extend_json_payload",
    "_emit_extend_session_result",
    "_emit_video_result",
    "_free_rerender_hint",
    "_migrated_extend_payload",
    "_print_chain_plan",
    "_print_extend_plan",
    "_record_migrated_extend",
    "_relocate_and_record_completed_video",
    "_report_migrated_extend",
]

_EXTEND_COMMAND = "video extend"
_EXTEND_SEGMENT_SECONDS = 8
_EXTEND_CONTENT_SECONDS = 7


def _record_one_video(
    recorder: OperationRecorder,
    *,
    profile_name: str,
    profile_dir: Path,
    request: Any,
    item: VideoResult,
    resolve_cloud: Callable[[Path], Any],
    on_error: Callable[[DataStoreError, VideoResult], None],
) -> None:
    try:
        recorder.record_completed_video(
            profile_name=profile_name,
            _profile_dir=profile_dir,
            request=request,
            result=item,
            cloud_storage_info=(
                resolve_cloud(item.local_path) if item.local_path is not None else None
            ),
        )
    except DataStoreError as exc:
        on_error(exc, item)


def _relocate_and_record_completed_video(
    recorder: OperationRecorder,
    *,
    profile_name: str,
    profile_dir: Path,
    request: Any,
    result: VideoResult,
    output_file: Path | None,
    on_error: Callable[[DataStoreError, VideoResult], None],
    cloud_info_fn: Callable[[Path], Any] | None = None,
    output_root: Path | None = None,
) -> VideoResult:
    """Relocate ``result.local_path`` (or variants) and persist completed catalog rows."""
    from gflow_cli.paths import relocate_video_variants
    from gflow_cli.storage import cloud_info_from_path

    resolve_cloud = cloud_info_fn or cloud_info_from_path
    relocated: VideoResult = relocate_video_variants(result, output_file, output_root=output_root)
    for item in relocated.variants or (relocated,):
        _record_one_video(
            recorder,
            profile_name=profile_name,
            profile_dir=profile_dir,
            request=request,
            item=item,
            resolve_cloud=resolve_cloud,
            on_error=on_error,
        )
    return relocated


def _is_variant_delivered(item: VideoResult) -> bool:
    return item.status.succeeded and item.download_error is None


def _variant_reason(item: VideoResult) -> str:
    if item.download_error is not None:
        return f"download failed: {item.download_error}"
    st = item.status
    if not st.is_terminal:
        return (
            f"outcome unknown (still rendering: {st.status}; may still be billed — "
            f"recover with gflow data download {st.media_id})"
        )
    return ", ".join(st.failure_reasons) or st.error_message or "unknown reason"


def _emit_multi_table(  # noqa: PLR0913
    variants: Sequence[VideoResult],
    succeeded: Sequence[VideoResult],
    requested: int,
    noun: str,
    console: Console,
    *,
    warnings: list[dict[str, str]] | None = None,
) -> None:
    if not succeeded:
        console.print(f"[red]{noun} failed (0/{requested} succeeded):[/red]")
        for idx, item in enumerate(variants, 1):
            console.print(f"  [dim][{idx}][/dim] {escape(_variant_reason(item))}")
        if len(variants) < requested:
            short = requested - len(variants)
            console.print(
                f"  [yellow]{short} requested clip(s) were not observed before timeout "
                "(check Flow before re-running).[/yellow]"
            )
        print_result_warnings(console, warnings or [])
        raise SystemExit(1)
    console.print(f"[bold green]Saved {len(succeeded)}/{requested} clip(s):[/bold green]")
    for idx, item in enumerate(variants, 1):
        if _is_variant_delivered(item):
            saved = (
                safe_path_text(item.local_path)
                if isinstance(item.local_path, Path)
                else str(item.local_path)
            )
            console.print(f"  [{idx}] {escape(saved)}")
        elif not item.status.is_terminal and item.download_error is None:
            console.print(f"  [yellow][{idx}] unknown:[/yellow] {escape(_variant_reason(item))}")
        else:
            console.print(f"  [yellow][{idx}] failed:[/yellow] {escape(_variant_reason(item))}")
    if len(variants) < requested:
        short = requested - len(variants)
        console.print(
            f"  [yellow]{short} requested clip(s) were not observed before timeout "
            "(check Flow before re-running).[/yellow]"
        )
    print_result_warnings(console, warnings or [])


def _emit_multi_video_result(  # noqa: PLR0913
    command: str,
    request: Any,
    result: VideoResult,
    output_format: str,
    is_json: bool,
    console: Console,
    *,
    noun: str,
    build: Callable[..., dict[str, Any]],
    warnings: list[dict[str, str]] | None = None,
) -> None:
    variants = result.variants
    requested = max(int(getattr(request, "count", len(variants)) or len(variants)), len(variants))
    succeeded = [item for item in variants if _is_variant_delivered(item)]
    is_partial = 0 < len(succeeded) < requested
    if output_format == OutputFormat.ID.value:
        stderr = Console(stderr=True)
        print_result_warnings(stderr, warnings or [])
        if not succeeded:
            stderr.print(f"[red]{noun} failed:[/red] {escape(_variant_reason(result))}")
            raise SystemExit(1)
        for item in succeeded:
            if item.status.media_id:
                click.echo(item.status.media_id)
        if is_partial:
            missing_ids = [
                item.status.media_id
                for item in variants
                if not _is_variant_delivered(item) and item.status.media_id
            ]
            stderr.print(
                f"[yellow]{noun} partial ({len(succeeded)}/{requested} saved"
                + (f"; missing: {', '.join(missing_ids)}" if missing_ids else "")
                + ")[/yellow]"
            )
            raise SystemExit(PARTIAL_RESULT_EXIT_CODE)
        return
    if is_json or output_format == OutputFormat.JSON.value:
        extra = {"warnings": warnings} if warnings else {}
        json_output.emit(build(command=command, request=request, result=result, **extra))
        if not succeeded:
            raise SystemExit(1)
        if is_partial:
            raise SystemExit(PARTIAL_RESULT_EXIT_CODE)
        return
    _emit_multi_table(variants, succeeded, requested, noun, console, warnings=warnings)
    if is_partial:
        raise SystemExit(PARTIAL_RESULT_EXIT_CODE)


def _emit_video_result(  # noqa: PLR0913
    command: str,
    request: Any,
    result: VideoResult,
    output_format: str,
    is_json: bool,
    console: Console,
    *,
    noun: str = "Video generation",
    build: Callable[..., dict[str, Any]] = json_output.video_result,
    warnings: list[dict[str, str]] | None = None,
) -> None:
    """Emit a single- or multi-clip video result according to format (id, json, or human table).

    ``warnings`` (#1804) ride along under ``warnings`` / as console lines; none, no key."""
    if result.variants:
        _emit_multi_video_result(
            command,
            request,
            result,
            output_format,
            is_json,
            console,
            noun=noun,
            build=build,
            warnings=warnings,
        )
        return
    st = result.status
    reasons = _variant_reason(result)
    if output_format == OutputFormat.ID.value:
        print_result_warnings(Console(stderr=True), warnings or [])  # stdout stays the id
        if not st.succeeded:
            Console(stderr=True).print(f"[red]{noun} failed:[/red] {escape(reasons)}")
            raise SystemExit(1)
        if st.media_id:
            click.echo(st.media_id)
        return

    if is_json or output_format == OutputFormat.JSON.value:
        extra = {"warnings": warnings} if warnings else {}
        json_output.emit(build(command=command, request=request, result=result, **extra))
        if not st.succeeded:
            raise SystemExit(1)
        return

    if not st.succeeded:
        console.print(f"[red]{noun} failed:[/red] {escape(reasons)}")
        print_result_warnings(console, warnings or [])
        raise SystemExit(1)

    local = result.local_path
    # Escaped: a path may contain Rich markup such as "[red]".
    saved = safe_path_text(local) if isinstance(local, Path) else str(local)
    console.print(f"[bold green]Saved:[/bold green] {escape(saved)}")
    print_result_warnings(console, warnings or [])


def _emit_chain_result(
    results: list[Any],
    chain_id: str,
    partial: bool,
    output_format: str,
    as_json: bool,
    console: Console,
) -> None:
    """Emit video chain results formatted as id list, json, or human table."""
    if output_format == OutputFormat.ID.value:
        for r in results:
            click.echo(r.media_id or chain_id)
        return

    if as_json or output_format == OutputFormat.JSON.value:
        json_output.emit(
            _chain_json(
                chain_id=chain_id,
                results=results,
                partial=partial,
                completed_paths=[r.local_path for r in results],
            )
        )
        return

    console.print(f"[bold green]Chain complete:[/bold green] {len(results)} link(s)")
    for r in results:
        console.print(f"  [{r.index}] {r.local_path}")
    console.print(f"[dim]Stitch into one file with `gflow scene` (chain_id {chain_id}).[/dim]")


def _emit_extend_json_payload(
    payload: dict[str, Any],
    result: Any,
    rendered: str | None,
    model_key: str,
    aspect: str,
    segments: int,
    seed: int | None,
) -> None:
    last_media = result.completed_media_ids[-1] if result.completed_media_ids else None
    outcome: dict[str, str] = {}
    if result.aborted or result.error is not None:
        error = result.error
        if isinstance(error, GFlowError):
            outcome = {
                "charged": error.charged,
                "next_action": error.resolved_next_action(),
            }
        elif error is None:
            billed = bool(result.completed_media_ids) or result.credits_spent > 0
            outcome = {"charged": "yes" if billed else "maybe", "next_action": "reconcile"}
        operation_id = getattr(result.error, "operation_id", "")
        if operation_id:
            outcome["operation_id"] = operation_id
    payload.update(
        {
            "status": "ok" if not result.aborted and result.error is None else "fail",
            "command": _EXTEND_COMMAND,
            "media_id": last_media,
            "generation_status": (
                "MEDIA_GENERATION_STATUS_COMPLETED"
                if not result.aborted and result.error is None
                else "MEDIA_GENERATION_STATUS_FAILED"
            ),
            "succeeded": not result.aborted and result.error is None,
            "local_path": rendered,
            **outcome,
            "failure_reasons": [],
            "error_message": str(result.error) if result.error is not None else None,
            "request": {
                "model": model_key,
                "mode": "extend",
                "aspect": aspect,
                "duration": segments * _EXTEND_CONTENT_SECONDS,
                "count": segments,
                "seed": seed,
            },
        }
    )
    json_output.emit(payload)


def _emit_extend_id_result(result: Any) -> None:
    if result.aborted or result.error is not None:
        if result.error is not None:
            raise result.error
        raise SystemExit(1)
    if result.completed_media_ids:
        click.echo(result.completed_media_ids[-1])


def _emit_extend_session_result(  # noqa: PLR0913
    result: Any,
    rendered: str | None,
    profile_name: str,
    project_id: str,
    model_key: str,
    aspect: str,
    segments: int,
    seed: int | None,
    target_scene: str | None,
    rerender: str,
    output_format: str,
    as_json: bool,
    console: Console,
) -> None:
    """Emit extend session outcome and exit cleanly or raise mapped error."""
    if output_format == OutputFormat.ID.value:
        _emit_extend_id_result(result)
        return

    payload: dict[str, Any] = {
        "scene_id": target_scene,
        "project_id": project_id,
        "model": model_key,
        "segments_requested": segments,
        "segments_completed": len(result.completed_media_ids),
        "media_ids": result.completed_media_ids,
        "credits_spent": result.credits_spent,
        "seconds_added": len(result.completed_media_ids) * _EXTEND_CONTENT_SECONDS,
        "seconds_billed": len(result.completed_media_ids) * _EXTEND_SEGMENT_SECONDS,
        "output": rendered,
        "aborted": result.aborted,
        "profile": profile_name,
    }

    if as_json or output_format == OutputFormat.JSON.value:
        _emit_extend_json_payload(payload, result, rendered, model_key, aspect, segments, seed)
    else:
        state = (
            "[yellow]Partial[/yellow]" if result.aborted else "[bold green]Extended[/bold green]"
        )
        console.print(
            f"{state} — {len(result.completed_media_ids)}/{segments} segment(s), "
            f"{result.credits_spent} credits, scene {target_scene}"
        )
        if rendered:
            console.print(f"  wrote: {rendered}")
        elif result.completed_media_ids:
            console.print(f"  render one file: {rerender}")

    if result.error is not None:
        if as_json or output_format == OutputFormat.JSON.value:
            raise SystemExit(json_output.exit_code_for(result.error))
        raise result.error

    if result.aborted:
        raise SystemExit(1)


def _migrated_extend_payload(
    outcome: migrated_extend.ExtendOutcome,
    rendered: str | None,
    *,
    profile_name: str,
    media_id: str,
    project_id: str,
    aspect: str | None,
    visibility: str | None = None,
    warnings: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """The ``--json`` result of one migrated extend (``rendered`` is the file, if any).

    ``warnings`` (#1804) adds the key only when it holds something."""
    record = outcome.record
    ok = rendered is not None
    effective_source_id = outcome.source_media_id or media_id
    added, billed = _EXTEND_CONTENT_SECONDS, _EXTEND_SEGMENT_SECONDS
    if record.media_id == effective_source_id:
        added = billed = migrated_extend.extend_key_seconds(outcome.model_key)
    return {
        "status": "ok" if ok else "fail",
        "command": _EXTEND_COMMAND,
        "media_id": record.media_id,
        "generation_status": (
            "MEDIA_GENERATION_STATUS_COMPLETED" if ok else "MEDIA_GENERATION_STATUS_FAILED"
        ),
        "succeeded": ok,
        "local_path": rendered,
        "output": rendered,
        "failure_reasons": [],
        "error_message": None if ok else record.failure_message,
        "scene_id": outcome.scene_id,
        "project_id": project_id,
        "model": outcome.model_key,
        "segments_requested": 1,
        "segments_completed": 1 if ok else 0,
        "media_ids": [record.media_id],
        # The pre-submit quote, not a final charge: Flow reports no spend on this host.
        "quoted_credits": outcome.quoted_credits,
        "credits_spent": None,
        "seconds_added": added if ok else 0,
        "seconds_billed": billed,
        "aborted": not ok,
        "profile": profile_name,
        "host": "flow.google.com",
        # The page builds the submit (route "ui"); ``visibility`` is the browser it ran in.
        "route": "ui",
        "visibility": visibility,
        "retried": False,
        **({} if ok else {"charged": "maybe", "next_action": "reconcile"}),
        **({"warnings": warnings} if warnings else {}),
        "request": {
            "model": outcome.model_key,
            "mode": "extend",
            "aspect": outcome.aspect or aspect,
            "duration": added,
            "count": 1,
            "seed": None,
        },
    }


def _record_migrated_extend(  # noqa: PLR0913
    recorder: OperationRecorder | None,
    target: AnyPath | None,
    *,
    profile_name: str,
    profile_dir: Path | None,
    media_id: str,
    project_id: str | None,
    outcome: migrated_extend.ExtendOutcome,
    visibility: str | None = None,
) -> None:
    """Catalog a migrated extend; a catalog failure never fails the paid run."""
    if recorder is None:
        return
    try:
        recorder.record_migrated_extend(
            target,
            profile_name=profile_name,
            profile_dir=profile_dir,
            media_id=outcome.source_media_id or media_id,
            project_id=project_id,
            outcome=outcome,
            visibility=visibility,
        )
    except DataStoreError as exc:
        _logger.warning("extend_record_failed", error_class=type(exc).__name__)


def _report_migrated_extend(  # noqa: PLR0913
    outcome: migrated_extend.ExtendOutcome,
    target: AnyPath | None,
    *,
    profile_name: str,
    media_id: str,
    project_id: str,
    aspect: str | None,
    as_json: bool,
    output_format: str = "table",
    console: Console | None = None,
    visibility: str | None = None,
    warnings: list[dict[str, str]] | None = None,
) -> None:
    """Emit the migrated extend's result, then raise if Flow did not complete it."""
    c = console or Console()
    record = outcome.record
    ok = target is not None
    rendered = str(target) if target is not None else None
    if output_format == OutputFormat.ID.value:
        print_result_warnings(Console(stderr=True), warnings or [])  # stdout stays the id
        if not ok:
            raise FlowApiError("Extend failed to render")
        click.echo(record.media_id)
        return
    if as_json or output_format == OutputFormat.JSON.value:
        json_output.emit(
            _migrated_extend_payload(
                outcome,
                rendered,
                profile_name=profile_name,
                media_id=media_id,
                project_id=project_id,
                aspect=aspect,
                visibility=visibility,
                warnings=warnings,
            )
        )
    else:
        state = "[bold green]Extended[/bold green]" if ok else "[red]Failed[/red]"
        c.print(f"{state} — {record.media_id}, scene {outcome.scene_id or 'unknown'}")
        if rendered:
            c.print(f"  wrote: {rendered}")
        print_result_warnings(c, warnings or [])
    if not ok:
        err = FlowApiError(
            f"extend of {media_id} failed: {record.failure_message}; it may have been billed",
            route="batchexecute:fZytfe",
        )
        if as_json or output_format == OutputFormat.JSON.value:
            raise SystemExit(json_output.exit_code_for(err))
        raise err


def _print_chain_plan(
    *,
    chain_id: str,
    aspect: str,
    model: Any,
    links: Sequence[Any],
    skipped: int = 0,
    max_credits: int | None = None,
    console: Console | None = None,
) -> None:
    """Print human-readable chain plan before execution."""
    c = console or Console()
    remaining = len(links) - skipped
    operation_noun = "operation" if remaining == 1 else "operations"
    c.print(f"[bold]Chain plan[/bold] ([dim]{chain_id}[/dim])")
    c.print(
        f"  {len(links)} link(s), aspect {aspect}, model {model.value}"
        + (f" — {skipped} already completed, {remaining} to generate" if skipped else "")
    )
    c.print(f"  [yellow]{remaining} pending video {operation_noun}[/yellow]")
    if max_credits is not None:
        c.print(f"  max credits : {max_credits}")
    c.print(
        "  Video operations may consume credits. Current cost varies by model, duration, "
        "account tier, and Flow policy; check Google Flow before submitting."
    )
    for idx, spec in enumerate(links):
        mode = "t2v" if idx == 0 else "i2v"
        link_model = spec.model.value if spec.model is not None else model.value
        status = " [dim](done)[/dim]" if idx < skipped else ""
        c.print(f"  [{idx}] {mode} · {link_model} · {spec.prompt!r}{status}")


def _print_extend_plan(  # noqa: PLR0913
    *,
    media_id: str,
    prompt: str,
    aspect: str,
    segments: int,
    migrated: bool = False,
    duration: int | None = None,
    ref_count: int = 0,
    max_credits: int | None = None,
    console: Console | None = None,
) -> None:
    """Show what will be submitted BEFORE a client exists."""
    c = console or Console()
    c.print("[bold]Extend plan[/bold]")
    c.print(f"  source clip : {media_id}")
    c.print(f"  prompt      : {prompt}")
    c.print(f"  aspect      : {aspect}")
    if duration is not None:
        c.print(f"  duration    : {duration}s")
    if ref_count:
        c.print(f"  references  : {ref_count} image(s)")
    if max_credits is not None:
        c.print(f"  max credits : {max_credits}")
    if migrated:
        c.print(
            "  cost        : spends credits — flow.google.com checks Flow's pre-submit "
            "credit quote when --max-credits is set"
        )
        c.print("  length      : --duration (3-10s), else Flow's current setting; measured")
        c.print(
            "                2026-11-08, the Omni key grows the source clip in place "
            "(Veo: a separate ~7s clip)"
        )
        return
    footage = segments * _EXTEND_CONTENT_SECONDS
    billed = segments * _EXTEND_SEGMENT_SECONDS
    c.print(
        f"  segments    : {segments} x ~{_EXTEND_CONTENT_SECONDS}s = ~{footage}s of new "
        f"footage (Flow bills {billed}s)"
    )
    c.print("  cost        : spends credits — exact amount is shown before submitting")


def _free_rerender_hint(project_id: str, profile: str, clips: list[str], *, resumed: bool) -> str:
    """The `gflow scene create` command that renders this extend run without credits."""
    refs = " ".join(clips) if clips else "<clip-workflow-id> ..."
    command = (
        f"gflow scene create --project {project_id} --profile {profile} {refs} --out-file <path>"
    )
    if resumed:
        return (
            f"{command}. This run resumed a scene: put its earlier clips before these, in "
            "the order and with the trims `gflow scene show` lists."
        )
    return command


def _chain_json(
    *,
    chain_id: str,
    results: list[Any],
    partial: bool,
    completed_paths: list[Path],
    error: GFlowError | None = None,
) -> dict[str, Any]:
    """Machine-readable chain result payload."""
    members: dict[str, Any] = {}
    if error is not None:
        members["charged"] = error.charged
        members["next_action"] = error.resolved_next_action()
        ids: object = getattr(error, "completed_media_ids", None)
        if isinstance(ids, (list, tuple)) and ids:
            members["completed_media_ids"] = [
                str(media_id) for media_id in cast("list[object]", ids)
            ]
    return {
        **members,
        "status": "fail" if partial else "ok",
        "command": "video chain",
        "chain_id": chain_id,
        "partial": partial,
        "links": [
            {
                "index": r.index,
                "media_id": r.media_id,
                "local_path": str(r.local_path),
            }
            for r in results
        ],
        "completed_paths": [str(p) for p in completed_paths],
    }
