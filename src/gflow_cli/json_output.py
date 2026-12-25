"""Machine-readable ``--json`` payload builders + emitter.

Pure module (no I/O beyond the single :func:`emit` ``click.echo``): every
builder takes already-constructed domain objects and returns a JSON-native
``dict``. Kept dependency-light (only :mod:`gflow_cli.errors` + typing at module
level) so it can be imported from both ``_cli_helpers`` (error path) and the command
modules without an import cycle, and unit-tested without a browser/network. Anything
from :mod:`gflow_cli.api` is imported inside the builder that needs it: the package
``__init__`` loads the client and Playwright.

The shapes here are the stable contract a programmatic caller (e.g. a worker
that shells out to ``gflow``) parses instead of scraping the Rich tables.
"""

from __future__ import annotations

import json
import traceback
from typing import TYPE_CHECKING, Any, Literal

from gflow_cli.error_docs import cli_docs_pointer
from gflow_cli.errors import GFlowError, is_retryable, legacy_exit_code_for, outcome_members

# Re-exported: command modules emitting their own --json payload exit with the same code.
from gflow_cli.errors import exit_code_for as exit_code_for

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from gflow_cli.api.dto import GeneratedImage
    from gflow_cli.api.video import EditVideoRequest, GenerateVideoRequest, VideoResult
    from gflow_cli.errors import Charged, NextAction
    from gflow_cli.services.doctor import DoctorReport


#: ``ctx.meta`` key a bridge verb (``image generate`` / ``video generate``, #1193) sets to
#: the mode it resolved to. :func:`emit` adds it to every document, so no emit path can forget it.
BRIDGE_MODE_META = "gflow.bridge_mode"


def dumps(payload: dict[str, Any]) -> str:
    """The one ``--json`` serialization; MCP resources that mirror a command reuse it."""
    return json.dumps(payload, indent=2)


def emit(payload: dict[str, Any]) -> None:
    """Print *payload* as indented JSON on stdout (the only side effect here)."""
    import click

    ctx = click.get_current_context(silent=True)
    mode = ctx.meta.get(BRIDGE_MODE_META) if ctx is not None else None
    if mode:
        payload = {**payload, "mode": mode}
    click.echo(dumps(payload))


# Backwards-compatible private alias (kept for the existing error path call
# sites in this module).
_exit_code = exit_code_for


def error_payload(exc: GFlowError) -> dict[str, Any]:
    """``{status: fail, error: {...RFC 9457..., class, exit_code, exit_code_legacy, retryable}}``.

    Reuses :meth:`GFlowError.to_problem_details` so the JSON error carries the
    same fields (title/detail/remediation_hint/type) the Rich path prints,
    plus the concrete class name, mapped process exit code, legacy exit code,
    and the retryable flag the caller branches on.
    """
    error: dict[str, Any] = {
        **exc.to_problem_details(),
        "class": type(exc).__name__,
        "exit_code": _exit_code(exc),
        "exit_code_legacy": legacy_exit_code_for(exc),
        "retryable": is_retryable(exc),
    }
    if exc.result_warnings:  # #1804: e.g. the project it made before failing kept no title
        error["warnings"] = exc.result_warnings
    ref = exc.incident_ref
    if ref is not None and ref.path is not None:
        # Local CLI surface only: enrich the remote-safe {id, capture_status}
        # with the bundle path + artifact names (S21 — remote envelopes reuse
        # to_problem_details() and never see these).
        error["incident"] = {
            "id": ref.id,
            "capture_status": ref.capture_status,
            "path": str(ref.path),
            "artifacts": list(ref.artifacts),
        }
    return {"status": "fail", "error": error}


#: Failures raised before a command's handler ran, with the type URI and outcome the MCP
#: server already uses for the same failure (``mcp/tools.py``), so both surfaces agree.
PreflightKind = Literal[
    "no-profile", "no-default-profile", "bad-parameter", "confirmation-required"
]
_PREFLIGHT_KINDS: dict[PreflightKind, tuple[str, NextAction]] = {
    "no-profile": ("No Profile Found", "reauth"),
    "no-default-profile": ("No Default Profile", "fix_input"),
    "bad-parameter": ("Invalid Parameter", "fix_input"),
    "confirmation-required": ("Confirmation required", "fix_input"),
}


def preflight_payload(
    detail: str,
    *,
    kind: PreflightKind,
    cls: str,
    exit_code: int = 2,
    title: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """A failure raised before the command's handler ran (#1589): nothing reached Flow.

    ``kind`` is ``no-profile`` (no profile, or no saved session for it),
    ``no-default-profile``, ``bad-parameter`` (a usage error raised by the command) or
    ``confirmation-required`` (a billed run needs ``--yes`` and stdin is not a terminal).
    ``title`` and ``extra`` members follow the MCP envelope for the same failure, such as
    the ``errors`` list of ``{field, rule, limit}`` a refused title or name carries (#1808).
    """
    default_title, next_action = _PREFLIGHT_KINDS[kind]
    problem_type = f"https://gflow-cli.dev/errors/{kind}"
    return {
        "status": "fail",
        "error": {
            "type": problem_type,
            "title": title or default_title,
            "detail": detail,
            **outcome_members("no", next_action),
            "docs": cli_docs_pointer(problem_type),
            "class": cls,
            "exit_code": exit_code,
            "exit_code_legacy": exit_code,
            **extra,
        },
    }


def report_advice(incident_ref: Any | None) -> str:
    """How to report an unexpected error: from its own bundle, or by hand when there is none."""
    if incident_ref is not None and getattr(incident_ref, "path", None) is not None:
        return (
            f"Run `gflow feedback {incident_ref.id}` (MCP: `gflow_feedback`) to draft a bug report."
        )
    return "Report it, with the signature, at https://github.com/ffroliva/gflow-cli/issues."


def unexpected_remediation(incident_ref: Any | None) -> str:
    return (
        f"{report_advice(incident_ref)} `GFLOW_CLI_DEBUG_TRACEBACK=1` shows the full error on a "
        "new run, but running a generation again makes a new one and may charge again."
    )


def crash_signature(exc: BaseException) -> str | None:
    """Compute ``telemetry.crash_key(exc)`` without ever failing an error handler."""
    from gflow_cli import telemetry

    try:
        return telemetry.crash_key(exc)
    except Exception:  # noqa: BLE001 - crash reporting must never replace the handled error
        return None


def unexpected_payload(
    debug: BaseException | None = None,
    *,
    exc: BaseException | None = None,
    incident_ref: Any = None,
    warnings: list[dict[str, str]] | None = None,
    charged: Charged = "maybe",
) -> dict[str, Any]:
    """Privacy-safe payload for a non-:class:`GFlowError`, by default.

    Mirrors ``_handle_unhandled_error``: reports the exception class, the crash
    signature from ``telemetry.crash_key``, and ``gflow feedback`` guidance,
    never the raw message or stack — unless ``debug`` is passed (the caller has
    already confirmed GFLOW_CLI_DEBUG_TRACEBACK=1), in which case
    ``detail``/``traceback`` carry the real exception. Always exit code 1.
    ``incident_ref`` (an ``IncidentRef``, when capture staged a bundle for the
    unexpected exception) surfaces the local bundle path — without it the
    evidence would be written and never found. ``warnings`` (#1820) are the
    command's result warnings, e.g. a project title Flow did not keep. ``charged``
    defaults to ``"maybe"`` and is ``"no"`` when a pre-submit or free-read region
    proved nothing was submitted (#1968); ``next_action`` stays ``"none"`` and
    ``retryable`` stays ``False``.
    """
    source = exc if exc is not None else debug
    error: dict[str, Any] = {
        "class": "UnexpectedError",
        "title": "Unexpected error",
        "remediation": unexpected_remediation(incident_ref),
        "exit_code": 1,
        "exit_code_legacy": 1,
        "docs": cli_docs_pointer("https://gflow-cli.dev/errors/unknown"),
        # #1201/#1968: "no" when a pre-submit or free-read region proved nothing left.
        **outcome_members(charged, "none"),
    }
    if source is not None:
        error["exception_class"] = type(source).__name__
        if (signature := crash_signature(source)) is not None:
            error["fingerprint"] = signature
    if debug is not None:
        error["detail"] = str(debug)
        error["traceback"] = "".join(traceback.format_exception(debug))
    if incident_ref is not None and getattr(incident_ref, "path", None) is not None:
        error["incident"] = {
            "id": incident_ref.id,
            "capture_status": incident_ref.capture_status,
            "path": str(incident_ref.path),
            "artifacts": list(incident_ref.artifacts),
        }
    if warnings:
        error["warnings"] = warnings
    return {"status": "fail", "error": error}


def doctor_payload(report: DoctorReport) -> dict[str, Any]:
    """``{overall_status, checks: [...]}`` envelope for ``gflow doctor --json``.

    Experimental shape (#542): ``overall_status`` and per-check
    ``check``/``severity`` are the pinned contract; the remaining fields
    surface the finding verbatim (already redacted by the service layer).
    """
    return {
        "overall_status": report.overall_status,
        "checks": [
            {
                "check": finding.check,
                "severity": finding.severity,
                "summary": finding.summary,
                "remediation": finding.remediation,
                "row_uuids": list(finding.row_uuids),
            }
            for finding in report.findings
        ],
    }


def image_result(
    *,
    command: str,
    project_id: str,
    model: str,
    images: list[GeneratedImage],
    saved_paths: list[Path],
    ref_count: int | None = None,
    requested: int | None = None,
    warnings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Complete result for a single-prompt ``image t2i`` / ``image i2i`` run.

    Every field captured by :class:`gflow_cli.api.dto.GeneratedImage` is
    surfaced (nothing dropped); ``local_path`` is the on-disk PNG the CLI
    downloaded. ``ref_count`` is set only by i2i (None ⇒ key omitted).
    ``requested`` adds ``warnings`` when Flow returned fewer images (#1489);
    ``warnings`` appends the saved-file checks (#1534, ``saved_images_warnings``).
    ``saved_paths`` shorter than ``images`` is a partial result (#1477): the saved
    ones are listed and the rest named in ``missing_media_ids``.
    """
    from gflow_cli.api.image import images_missing_warning, partial_result_fields

    items: list[dict[str, Any]] = []
    for img, path in zip(images, saved_paths, strict=False):  # saved_paths is a prefix
        width, height = img.dimensions
        items.append(
            {
                "media_name": img.media_name,
                "workflow_id": img.workflow_id,
                "seed": img.seed,
                "prompt": img.prompt,
                "model_name_type": img.model_name_type,
                "aspect_ratio": img.aspect_ratio,
                "dimensions": {"width": width, "height": height},
                "fife_url": img.fife_url,
                "is_signed_url": img.is_signed_url,
                "local_path": str(path),
            },
        )
    payload: dict[str, Any] = {
        "status": "ok",
        "command": command,
        "project_id": project_id,
        "model": model,
        "count": len(items),
        "images": items,
    }
    if images:
        payload.update(_path_fields(images[0]))  # one submit: every image shares its path
    if ref_count is not None:
        payload["ref_count"] = ref_count
    found = images_missing_warning(requested, len(images)) if requested is not None else []
    if found := [*found, *(warnings or [])]:
        payload["warnings"] = found
    missing = [img.media_name for img in images[len(items) :]]
    payload.update(partial_result_fields(requested or len(images), len(items), missing))
    return payload


def _path_fields(result: GeneratedImage | VideoResult) -> dict[str, Any]:
    """Which path produced a result: ``route`` (direct/ui), ``visibility``, ``retried``."""
    return {"route": result.route, "visibility": result.visibility, "retried": result.retried}


def _clip_payload(
    command: str,
    result: VideoResult,
    request_block: dict[str, Any],
    warnings: list[dict[str, Any]] | None = None,
    **ids: Any,
) -> dict[str, Any]:
    """The result fields every one-clip video command shares, plus its ``request`` block.

    ``warnings`` (#1804, e.g. a project Flow saved under another title) adds the key only
    when there is something to say, as ``image_result`` does."""
    st = result.status
    payload: dict[str, Any] = {
        "status": "ok" if st.succeeded else "fail",
        "command": command,
        "media_id": st.media_id,
        **ids,
        "generation_status": st.status,
        "succeeded": st.succeeded,
        "local_path": str(result.local_path) if result.local_path is not None else None,
        "failure_reasons": list(st.failure_reasons),
        "error_message": st.error_message,
        "request": request_block,
        **_path_fields(result),
    }
    if result.quoted_credits is not None:
        payload["quoted_credits"] = result.quoted_credits
    if warnings:
        payload["warnings"] = warnings
    if not st.succeeded:
        # #1201: Flow took the submit, so the clip's outcome needs settling (#1159).
        payload.update(charged="maybe", next_action="reconcile")
        if st.media_id:
            payload["operation_id"] = st.media_id
    return payload


def video_result(
    *,
    command: str,
    request: GenerateVideoRequest,
    result: VideoResult,
    warnings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Complete result for a ``video t2v`` / ``i2v`` / ``r2v`` run.

    Shape follows what Flow actually returns for video (``VideoResult`` +
    ``VideoStatus``): no ``fife_url``/``dimensions``/per-output ``seed`` like
    images — those simply do not exist on the video wire, so they are absent
    rather than faked. ``status`` is "ok"/"fail" mirroring ``succeeded``;
    ``generation_status`` is the raw ``MEDIA_GENERATION_STATUS_*`` wire value.
    """
    # A bare t2v names no model; the direct path reports the request it resolved and sent.
    sent = result.sent_request or request
    return _clip_payload(
        command,
        result,
        {
            "model": sent.model.value if sent.model is not None else None,
            "mode": request.mode.value,
            "aspect": request.aspect.value,
            "duration": sent.duration,
            "resolution": sent.resolution,
            "count": request.count,
            "seed": request.seed,
        },
        warnings,
    )


def _variant_outcome(item: VideoResult) -> str:
    if item.status.succeeded and item.download_error is None:
        return "succeeded"
    if not item.status.is_terminal and item.download_error is None:
        return "unknown"
    return "failed"


def edit_variant_item(index: int, item: VideoResult) -> dict[str, Any]:
    """One ``results[]`` entry of a multi-clip edit."""
    st = item.status
    delivered = st.succeeded and item.download_error is None
    entry: dict[str, Any] = {
        "index": index,
        "media_id": st.media_id,
        "workflow_id": item.workflow_id,
        "generation_status": st.status,
        "succeeded": delivered,
        "outcome": _variant_outcome(item),
        "local_path": str(item.local_path) if item.local_path is not None else None,
        "failure_reasons": list(st.failure_reasons),
        "error_message": st.error_message,
    }
    if item.download_error is not None:
        entry["download_error"] = item.download_error
    return entry


def _add_variant_summary(
    payload: dict[str, Any], count: int, variants: Sequence[VideoResult]
) -> None:
    """Add the per-clip results and the partial or failed verdict of a multi-clip edit."""
    items = [edit_variant_item(i, v) for i, v in enumerate(variants, 1)]
    requested = max(count, len(variants))
    succ = [v for v in variants if v.status.succeeded and v.download_error is None]
    pending = [v for v in variants if not v.status.is_terminal and v.download_error is None]
    failed = [v for v in variants if v not in succ and v not in pending]
    missing_ids = [v.status.media_id for v in variants if v not in succ and v.status.media_id]
    if not succ:
        payload["status"] = "fail"
        payload["succeeded"] = False
        payload.update(
            charged="yes" if any(v.status.succeeded for v in variants) else "maybe",
            next_action="reconcile",
            retryable=False,
        )
        if missing_ids:
            payload["missing_media_ids"] = missing_ids
    elif len(succ) < requested:
        payload.update(
            partial=True,
            requested=requested,
            returned=len(succ),
            missing_media_ids=missing_ids,
            charged="yes",
            next_action="reconcile",
            retryable=False,
        )
    payload.update(
        {
            "requested": requested,
            "returned": len(succ),
            "failed_count": len(failed),
            "local_paths": [str(v.local_path) for v in succ if v.local_path is not None],
            "media_ids": [v.status.media_id for v in succ if v.status.media_id],
            "results": items,
        }
    )
    if pending:
        payload["pending_count"] = len(pending)


def edit_video_result(
    *,
    command: str,
    request: EditVideoRequest,
    result: VideoResult,
    warnings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Complete result for a ``video edit`` run (the video shape plus project and workflow)."""
    request_block: dict[str, Any] = {
        "source_video": str(request.source_video) if request.source_video is not None else None,
        "source_media_id": request.source_media_id,
        "model": request.model.value,
        "mode": "edit",
        "aspect": request.aspect.value if request.aspect is not None else None,
        "resolution": request.resolution,
        "reference_count": len(request.reference_images),
    }
    if request.count > 1 or result.variants:
        request_block["count"] = request.count
    payload = _clip_payload(
        command,
        result,
        request_block,
        warnings,
        project_id=result.project_id,
        workflow_id=result.workflow_id,
    )
    if result.variants:
        _add_variant_summary(payload, request.count, result.variants)
    return payload


def upscale_result(
    *,
    media_id: str,
    project_id: str,
    scale: str,
    target: Any,
    route: str,
    visibility: str | None,
) -> dict[str, Any]:
    """The result of ``image upscale`` / ``video upscale``, shared by ``--json`` and MCP.

    ``route`` is the route taken (``direct`` or ``ui``); ``visibility`` is the browser's launch
    mode, ``None`` when no browser ran; ``bytes`` is 0 for a cloud target.
    """
    from pathlib import Path

    from gflow_cli.storage import is_cloud_path

    path = Path(str(target))
    size = path.stat().st_size if not is_cloud_path(target) and path.exists() else 0
    return {
        "status": "ok",
        "media_id": media_id,
        "project_id": project_id,
        "scale": scale,
        "path": str(target),
        "bytes": size,
        "route": route,
        "visibility": visibility,
    }
