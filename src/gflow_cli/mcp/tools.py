# SPDX-License-Identifier: MIT
"""MCP tool definitions — maps MCP tools to gflow-cli core functions.

Each tool is registered on the shared MCPServer instance and delegates
to FlowWorker / DataStore / data.queries for actual execution.

Rate limiting: a token-bucket (capacity=8, refill=1/20s) prevents runaway
agentic loops from burning credits. Per-call spend is capped by ``max_credits``
on ``gflow_generate_video`` (#1355); there is no per-session or daily budget (#495).

Task claiming: the direct-execution path enqueues a task then claims it via
the atomic ``QueueRepository.claim_task`` (the same BEGIN IMMEDIATE claim the
daemon poll loop uses), so the two paths can never execute the same row. The
former per-profile asyncio lock is gone — serialising concurrent same-profile
BROWSER sessions is the browser lease's job (production-readiness plan slice
D); until it lands, two distinct same-profile tasks may drive two browsers
concurrently (the claim still prevents double-executing one task).
"""

from __future__ import annotations

import asyncio
import functools
import time
import uuid
import weakref
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any, cast

import click
import structlog
from mcp.server.mcpserver.context import Context
from pydantic import Field

from gflow_cli import auth as auth_mod
from gflow_cli import telemetry, telemetry_upload
from gflow_cli._cli_helpers import _FLOW_ID_RE, default_project, upscale_visibility
from gflow_cli.api import flow_wire, routes
from gflow_cli.api._flow_workspace import require_labs_instructions
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.image import AgentInstruction
from gflow_cli.api.image_upscale import TargetResolution
from gflow_cli.api.video import VIDEO_DURATION_CHOICES, is_media_uuid, is_video_file
from gflow_cli.auth import verification
from gflow_cli.cli_data import collect_usage_stats
from gflow_cli.cli_image import lookup_project_in_catalog
from gflow_cli.cli_instructions import classify_refs
from gflow_cli.config import UiMode, get_settings
from gflow_cli.data.models import AssetKind, AssetLookup
from gflow_cli.data.queries import list_projects
from gflow_cli.data.repository import DataRepository, verified_local_path
from gflow_cli.data.store import DataStore
from gflow_cli.display_names import NameRuleError, check_lookup_name
from gflow_cli.error_docs import mcp_docs_pointer, with_mcp_docs
from gflow_cli.errors import (
    ConfigurationError,
    GFlowError,
    exit_code_for,
    free_read,
    is_retryable,
    outcome_members,
)
from gflow_cli.mcp.auth_status_errors import auth_status_error
from gflow_cli.mcp.envelope_status import outcome_of
from gflow_cli.mcp.generation_params import BrowserVisibilityParam, VideoPayloadInputs
from gflow_cli.mcp.generation_params import adapt_tools as _adapt_tools
from gflow_cli.mcp.generation_params import bad_param as _bad_param
from gflow_cli.mcp.generation_params import browser_visibility as _browser_visibility
from gflow_cli.mcp.generation_params import build_video_payload as _build_video_payload
from gflow_cli.mcp.generation_params import path_fields as _path_fields
from gflow_cli.mcp.generation_params import profile_error as _profile_error
from gflow_cli.mcp.generation_params import upscale_route_for as _upscale_route
from gflow_cli.mcp.generation_params import (
    validate_image_resolution as _validate_image_resolution,
)
from gflow_cli.mcp.generation_params import (
    validate_image_ui_and_thinking as _validate_image_ui_and_thinking,
)
from gflow_cli.mcp.generation_params import visibility_setting as _visibility_setting
from gflow_cli.mcp.out_file import OutFileParam
from gflow_cli.mcp.rate_limit import _TokenBucket  # pyright: ignore[reportPrivateUsage]
from gflow_cli.mcp.server import no_spend_active, server
from gflow_cli.mcp.tasks_extension import detach
from gflow_cli.profile_store import (
    NoDefaultProfileError,
    NoProfilesError,
    account_locale_for,
    refuse_if_account_mismatch,
    resolve_profile,
)
from gflow_cli.services.credits import inspect_all_profiles as inspect_all_credit_profiles
from gflow_cli.services.credits import inspect_profile as inspect_credit_profile
from gflow_cli.services.media_recovery import download_media
from gflow_cli.storage import refuse_cloud_storage_for_local_file
from gflow_cli.worker import codec
from gflow_cli.worker.daemon import FlowWorker, run_counted, with_browser_visibility
from gflow_cli.worker.queue import QueueRepository, QueueTask, mark_interrupted

log = structlog.get_logger()

# #481: a schema description, not a docstring ``Args:`` entry — the docstring never
# reaches ``tools/list``.
_WAIT_DESCRIPTION = (
    "true (default): run the generation inside this call and return the finished "
    "result. The call stays open for the whole generation, minutes for a video, which "
    "can outlast an MCP client's tool timeout; raise that timeout, or use false. "
    "false: return {status: 'pending', task_id} at once and run the job in the "
    "background of this server process. With the SEP-2663 Tasks extension, poll tasks/get "
    "by task_id: while it runs the status is working; once done it is completed and its "
    "result field holds the same reply wait=true would (files, project id, seed). A failed "
    "generation is also completed, with result.isError true, so check isError. "
    "tasks/cancel aborts the job locally; tasks/get then reads cancelled. A job not yet "
    "submitted to Flow stops before submitting and nothing is charged; once a gflow worker "
    "has submitted it, Flow cannot cancel it, so it may still be charged (statusMessage "
    "says which). gflow cancel <id> is the CLI twin. The job runs only while "
    "this server runs: if the client closes the server, it is cancelled."
)
_WaitParam = Annotated[bool, Field(description=_WAIT_DESCRIPTION)]

# Same reason as `wait`: a tool-selection eval showed agents guessing both shapes
# (tests/mcp/test_reference_and_tools_params_documented.py).
_ToolsParam = Annotated[
    list[dict[str, Any]] | None,
    Field(
        description=(
            'Prompt tools applied before generation. Each item is {"name": <slug>, '
            '"options": {...}}, e.g. [{"name": "creative-director"}]. gflow_list_tools '
            'lists the valid names. For storyboard, set "options": {"panels": "6"} '
            "to request a panel count (1-20, default 4)."
        )
    ),
]
_ENTITIES_DESCRIPTION = (
    "Saved character entity ids to attach. On flow.google.com each id needs its display "
    "name at the same position in reference_entity_names or a matching @Name "
    "in the prompt. gflow_character_list returns ids and names."
)
_ImageEntitiesParam = Annotated[list[str] | None, Field(description=_ENTITIES_DESCRIPTION)]
_VideoEntitiesParam = Annotated[
    list[str] | None,
    Field(description=_ENTITIES_DESCRIPTION + " Character references need mode r2v there."),
]
_EntityNamesParam = Annotated[
    list[str] | None,
    Field(
        description=(
            "Display names in reference_entities order. On flow.google.com, a "
            "matching @Name in the prompt can supply a missing name."
        )
    ),
]

# ---------------------------------------------------------------------------
# Token bucket rate limiter
# ---------------------------------------------------------------------------

_rate_limiter = _TokenBucket()


_profile_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)


def _profile_lock(profile: str) -> asyncio.Lock:
    """Serialize this server's browser work on one profile (#862).

    Tool calls run in the server's own process, and a second same-process lease on a
    profile fails fast by design (waiting on yourself would deadlock), so two calls
    arriving together — a client retry, two agents on one server — must queue here.
    Different profiles still run concurrently. Held per loop — weakly, so a finished
    loop takes its locks with it — because an `asyncio.Lock` belongs to the loop that
    first contends it, and a loop id can be reused once that loop is gone.
    """
    locks = _profile_locks.setdefault(asyncio.get_running_loop(), {})
    return locks.setdefault(profile, asyncio.Lock())


def _rate_limited_envelope() -> dict[str, Any]:
    """The ONE rate-limited refusal shape (#498) — RFC 9457 problem details.

    Both generate tools refuse with this exact envelope; the refusal happens
    before the ``@_guarded`` funnel, which is why #473's unification missed it.
    Built from the canonical ``RateLimitError`` via ``_gflow_error_dict`` so
    the type URI, ``message``, and ``retryable`` stay identical to every other
    surface (post-merge review of the #495-#501 wave: a hand-rolled literal
    here minted a second '…/rate-limited' spelling and dropped ``retryable``
    from the canonical retryable case).
    """
    from gflow_cli.errors import RateLimitError

    err = RateLimitError(
        "Generation rate limit reached (token bucket: capacity 8, "
        "refill 1 per 20 s). Please wait before making another request."
    )
    return {"status": "rate_limited", "error": _gflow_error_dict(err)}


# Sentinel meaning "auto-resolve the profile like the CLI" (see
# _resolve_and_validate_profile). Shared constant, not a repeated literal (S1192).
_DEFAULT_PROFILE = "default"


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


_UNKNOWN_ERROR_TYPE = "https://gflow-cli.dev/errors/unknown"


def _masked_unexpected_dict(exc: Exception) -> dict[str, Any]:
    """RFC-9457 envelope for a non-GFlowError (issue #473).

    The exception CLASS name is safe to share; the message is NOT — it can
    embed filesystem paths, profile names, or token text — so it goes to the
    server-side log only, never to the MCP client."""
    detail = f"Unexpected {type(exc).__name__}; details were logged server-side."
    return {
        "type": _UNKNOWN_ERROR_TYPE,
        "title": "Unexpected Error",
        "status": 500,
        "detail": detail,
        # Same key set as _gflow_error_dict so clients see ONE envelope schema.
        "message": detail,
        "docs": mcp_docs_pointer(_UNKNOWN_ERROR_TYPE),
        # #1201: an unclassified failure proves nothing about billing.
        **outcome_members("maybe", "none"),
    }


async def _record_tool_use(
    name: str,
    outcome: str,
    duration_s: float,
    ctx: Context[Any, Any] | None,
    crash: Exception | None,
) -> None:
    """Count one MCP tool call: invocation, client and crash. Never raises."""
    try:
        disabled = telemetry.killed()
    except Exception:  # noqa: BLE001 — a kill-switch read must not fail the tool
        disabled = False
    # A kill-switch no-op does not need a worker-thread handoff.
    if disabled:
        return
    try:

        def record_and_maybe_upload() -> None:
            telemetry.record("mcp", name, (), outcome, duration_s)
            telemetry_upload.maybe_upload()

        await asyncio.to_thread(record_and_maybe_upload)
    except Exception:  # noqa: BLE001 — telemetry must never affect an MCP result
        pass
    try:
        params = ctx.request_context.session.client_params if ctx is not None else None
        client_name = params.client_info.name if params is not None else None
    except Exception:  # noqa: BLE001 — metadata may be absent outside a request
        client_name = None
    client_name = telemetry_client.get() or client_name
    if client_name is not None:
        try:
            await asyncio.to_thread(
                telemetry.record_counter, "mcp", "client", client_key(client_name)
            )
        except Exception:  # noqa: BLE001 — telemetry must never affect an MCP result
            pass
    if crash is not None:
        try:
            await asyncio.to_thread(telemetry.record_crash, "mcp", crash)
        except Exception:  # noqa: BLE001 — telemetry must never affect an MCP result
            pass


def _guarded(
    fn: Callable[..., Awaitable[dict[str, Any]]],
) -> Callable[..., Awaitable[dict[str, Any]]]:
    """Single error funnel every MCP tool routes through (issue #473).

    GFlowError -> structured problem-details envelope; anything else -> the
    masked generic envelope + a full server-side log. Tool-specific except
    blocks may still run first for richer envelopes (task ids, partial
    results); this is the outermost backstop, so raw exception text can
    never reach the client via the framework's default str(exc) path."""

    @functools.wraps(fn)
    async def wrapper(
        *args: Any, ctx: Context[Any, Any] | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        started = time.monotonic()
        outcome = "1"
        crash: Exception | None = None
        run = telemetry.begin_run()  # #1326: this call's browser facts, apart from others'
        try:
            try:
                result = await fn(*args, **kwargs)
            except GFlowError as exc:
                outcome = str(exit_code_for(exc))
                log.error("mcp.tool.gflow_error", tool=fn.__name__, error=str(exc))
                result = _error_payload(_gflow_error_dict(exc))
            except NameRuleError as exc:  # #1808: a title or name refused at any depth
                result = _bad_param("Invalid Parameter", str(exc), errors=[exc.member()])
                outcome = outcome_of(result)
            except Exception as exc:  # noqa: BLE001 — the funnel IS the handler
                outcome = "1"
                crash = exc
                log.exception("mcp.tool.unexpected_error", tool=fn.__name__, exc_info=exc)
                result = _error_payload(_masked_unexpected_dict(exc))
            else:
                outcome = outcome_of(result)
            return result
        finally:
            await _record_tool_use(fn.__name__, outcome, time.monotonic() - started, ctx, crash)
            telemetry.end_run(run)

    # MCP's installed SDK discovers context from annotations and injects it without
    # adding it to the public tool schema; functools.wraps preserves each tool's schema.
    wrapper.__annotations__["ctx"] = Context
    wrapper.__gflow_guarded__ = True  # type: ignore[attr-defined]
    return wrapper


KNOWN_MCP_CLIENTS = frozenset(
    {
        "codex-mcp-client",  # observed with Codex 0.166.0 on 2026-11-06
        "claude-code",  # observed with Claude Code 2.1.319 on 2026-11-06
        "mcp",  # SDK default: mcp/client/session.py:67; observed with ClientSession on 2026-11-06
        "openai-http",  # gflow serve's OpenAI-compatible route (#1365), set by the route itself
    }
)

#: Telemetry client name for a call that arrives without an MCP session. The OpenAI
#: route sets it, so its requests are told apart from MCP clients' tool calls.
telemetry_client: ContextVar[str | None] = ContextVar("telemetry_client", default=None)


def client_key(name: str | None) -> str:
    """Keep known MCP client names; group every other supplied name together."""
    return name if name in KNOWN_MCP_CLIENTS else "other"


def _resolve_and_validate_profile(profile: str) -> str | dict[str, Any]:
    """Resolve the requested profile name using the same precedence as the CLI.

    When *profile* is ``"default"`` (the MCP sentinel meaning "auto-pick"),
    this runs the full CLI resolution chain:

    1. ``GFLOW_CLI_PROFILE`` env var
    2. ``config.toml`` ``default_profile``
    3. Auto-select the only profile that exists on disk

    When *profile* is any other value (an explicit name the agent passed in),
    it is forwarded to ``resolve_profile()`` as-is so the same validation runs.

    Returns the resolved profile name string on success, or a ready-to-return
    error dict on failure.
    """
    try:
        # Pass None when the agent omitted the profile (left it as "default")
        # so resolve_profile runs the full auto-detection chain.
        cli_flag: str | None = None if profile == "default" else profile
        resolved = resolve_profile(cli_flag)
    except NoProfilesError:
        return _profile_error(
            "no-profile",
            "No Profile Found",
            "No gflow profiles exist. Run `gflow auth login --browser chrome` first.",
            next_action="reauth",
        )
    except NoDefaultProfileError as exc:
        return _profile_error(
            "no-default-profile",
            "No Default Profile",
            f"Multiple profiles exist ({', '.join(exc.available)}) but none is set as "
            "default. Pass profile=<name> explicitly, or run "
            "`gflow auth use <name>` / set GFLOW_CLI_PROFILE.",
            next_action="fix_input",
            extra={"available_profiles": exc.available},
        )

    # Sanity-check: the profile directory must exist on disk. If auth was never
    # completed the FlowApiClient would fail with a cryptic Playwright error;
    # surface a clear message here instead.
    # A name with a separator or drive would point Chrome's user-data-dir outside gflow's
    # home, and an MCP caller may be steered by untrusted content (GHSA-hqfj-4jww-76f2).
    if Path(resolved).name != resolved:
        return _bad_param("Invalid Profile", f"Profile {resolved!r} is not a profile name.")
    settings = get_settings()
    profile_dir = settings.profile_subdir(resolved)
    if not profile_dir.exists():
        return _profile_error(
            "no-profile",
            "Profile Directory Not Found",
            f"Profile {resolved!r} resolved but its directory does not exist: "
            f"{profile_dir}. Run `gflow auth login --browser chrome` first.",
            next_action="reauth",
        )

    log.debug("mcp.tool.profile_resolved", requested=profile, resolved=resolved)
    return resolved


def _enqueue_generation_task(
    *,
    profile: str,
    task_type: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Enqueue a generation task into generation_queue and return task handle immediately."""
    settings = get_settings()
    db_path = settings.resolved_db_path()
    task_id = str(uuid.uuid4())

    with DataStore.open(db_path) as store:
        data_repo = DataRepository(store)
        profile_dir = settings.profile_subdir(profile)
        data_repo.upsert_profile(profile, profile_dir)

        ref_err = _resolve_payload_refs(data_repo, profile, payload, task_type)
        if ref_err is not None:
            return ref_err

        versioned_payload = dict(payload)
        versioned_payload.setdefault("schema_version", codec.CURRENT_SCHEMA_VERSION)

        QueueRepository(store).enqueue_task(
            task_id=task_id,
            profile_name=profile,
            task_type=task_type,
            payload=versioned_payload,
        )

    log.info("mcp.tool.task_enqueued", task_id=task_id, task_type=task_type)
    return {
        "status": "pending",
        "task_id": task_id,
        "task_type": task_type,
    }


async def _execute_claimed(profile: str, task_id: str, db_path: Path) -> None:
    """Claim exactly ``task_id`` and run it on this profile, one browser job at a time.

    Claiming by id, never ``claim_next_pending``, is what keeps rows queued by older
    releases (whose ``wait=false`` ran nothing) from starting to bill (#1097). A None
    claim = invalid payload failed at claim time (no browser) or already taken; the
    read-back reports it.
    """
    async with _profile_lock(profile):
        worker = FlowWorker(profile_name=profile, db_path=str(db_path))
        try:
            claimed = worker.repo.claim_task(task_id, claimant=f"mcp:{profile}")
            if claimed is not None:
                await worker.process_task(claimed)  # scoped by the wrapper or _run_detached
        finally:
            worker.close()


async def _run_detached(profile: str, task_id: str, db_path: Path) -> None:
    """Run a ``wait=false`` job in the server's own loop and leave its row truthful.

    ``process_task`` settles a row it claimed. This covers a crash before the claim or
    one that escapes ``process_task``; ``detach`` settles a cancelled job.
    """
    log.info("mcp.task.detached_started", task_id=task_id, profile=profile)
    try:  # the tool call has returned, so this job counts its own browser facts (#1326)
        await run_counted(_execute_claimed(profile, task_id, db_path))
    except Exception as exc:
        # The error class only: a payload or exception locals can carry prompts.
        log.error("mcp.task.detached_failed", task_id=task_id, error_class=type(exc).__name__)
        _settle_unfinished(task_id, db_path, "crashed")


def _settle_unfinished(task_id: str, db_path: Path, reason: str) -> None:
    # Guarded like process_task's own handler: a DB fault here must never replace the
    # cancellation or crash being handled. `only_from` leaves a row process_task settled.
    try:
        with DataStore.open(db_path) as store:
            repo = QueueRepository(store)
            mark_interrupted(
                repo,
                task_id,
                repo.read_checkpoint(task_id),
                reason,
                only_from=("pending", "processing"),
            )
    except Exception as exc:
        log.warning("mcp.task.settle_failed", task_id=task_id, error_class=type(exc).__name__)


def _completed_outputs(
    store: DataStore, profile: str, task: QueueTask
) -> tuple[str | None, str | None, int | None, list[str], dict[str, Any]]:
    """Project id, workflow id, seed, every local file and the path fields of a completed
    task (#1469)."""
    if not task.flow_media_id:
        return None, None, None, [], _path_fields(None)
    repo = DataRepository(store)
    cp = task.checkpoint if isinstance(task.checkpoint, dict) else {}
    catalog_op_id = cp.get("catalog_operation_id")
    output_assets = repo.get_task_output_assets(
        profile,
        task.flow_media_id,
        operation_id=catalog_op_id if isinstance(catalog_op_id, str) else None,
        mode=task.task_type,
    )
    asset = next(
        (out for out in output_assets if out.flow_media_id == task.flow_media_id), None
    ) or repo.get_asset_by_flow_media_id(profile, task.flow_media_id)
    if not output_assets and asset is not None:
        output_assets = [asset]
    files = list(
        dict.fromkeys(
            str(lf.path) for out in output_assets for lf in out.local_files if lf.path is not None
        )
    )
    if asset is None:
        return None, None, None, files, _path_fields(None)
    # The catalogued seed (#1013): Flow's own on the classic image paths, the
    # requested one for video, a 0 placeholder on the agentic/agent-only arms.
    return asset.flow_project_id, asset.flow_workflow_id, asset.seed, files, _path_fields(asset)


def task_payload(profile: str, task_id: str, db_path: Path) -> dict[str, Any]:
    """The tool reply for a finished task: what ``wait=true`` returns and ``tasks/get`` carries."""
    with DataStore.open(db_path) as store:
        completed_task = QueueRepository(store).get_task(task_id)
        if completed_task is None:
            indeterminate_type = "https://gflow-cli.dev/errors/indeterminate-outcome"
            err = {
                "type": indeterminate_type,
                "title": "Task Not Found",
                "detail": f"Task {task_id!r} was not found after execution; the job may have run.",
                "docs": mcp_docs_pointer(indeterminate_type),
                **outcome_members("maybe", "reconcile"),
            }
            return {"status": "error", "task_id": task_id, "error": err}

        # Treat anything other than an explicit "completed" as a failure —
        # a row stuck in "processing"/"pending" must not be reported as a
        # success with an empty file list.
        if completed_task.status != "completed":
            log.warning(
                "mcp.tool.task_failed",
                task_id=task_id,
                status=completed_task.status,
                error=completed_task.error,
            )
            raw_error = completed_task.error or {
                "detail": f"Task ended in unexpected status {completed_task.status!r}",
                **outcome_members("maybe", "reconcile"),
            }
            failed: dict[str, Any] = {
                "status": "failed",
                "task_id": task_id,
                "error": with_mcp_docs(raw_error),
            }
            # #1035/#895: media Flow generated before the failure (a lost
            # download) is still reachable by these ids.
            if completed_task.flow_media_id:
                failed["flow_media_id"] = completed_task.flow_media_id
                asset = DataRepository(store).get_asset_by_flow_media_id(
                    profile, completed_task.flow_media_id
                )
                if asset is not None:
                    failed["flow_project_id"] = asset.flow_project_id
            if completed_task.status in ("pending", "processing"):
                # Unfinished, not failed: another claimant may still complete it.
                failed["task_status"] = completed_task.status
            return failed | codec.task_warnings(completed_task)

        flow_project_id, flow_workflow_id, seed, file_paths, path_fields = _completed_outputs(
            store, profile, completed_task
        )

    log.info(
        "mcp.tool.task_completed",
        task_id=task_id,
        flow_project_id=flow_project_id,
        flow_media_id=completed_task.flow_media_id,
        file_count=len(file_paths),
    )

    return (
        {
            "status": "completed",
            "task_id": task_id,
            "flow_project_id": flow_project_id,
            "flow_media_id": completed_task.flow_media_id,
            "flow_workflow_id": flow_workflow_id,
            "seed": seed,
            "files": file_paths,
            **path_fields,
        }
        | codec.task_partial(completed_task)
        | codec.task_warnings(completed_task)
    )


async def _run_generation_task(
    *,
    profile: str,
    task_type: str,
    payload: dict[str, Any],
    wait: bool = True,
) -> dict[str, Any]:
    """Enqueue a generation task and either return handle immediately or wait for completion."""
    visibility = _browser_visibility(payload.pop("browser_visibility", None))
    if isinstance(visibility, dict):
        return visibility
    if visibility is not None:
        payload["browser_visibility"] = visibility
    if not wait:
        handle = _enqueue_generation_task(
            profile=profile,
            task_type=task_type,
            payload=payload,
        )
        if handle.get("status") == "pending":
            db_path = get_settings().resolved_db_path()
            task_id = handle["task_id"]
            detach(
                task_id,
                _run_detached(profile, task_id, db_path),
                functools.partial(_settle_unfinished, task_id, db_path, "cancelled"),
            )
        return handle

    settings = get_settings()
    db_path = settings.resolved_db_path()

    task_id = str(uuid.uuid4())

    try:
        # 1. Enqueue the task (short-lived connection, closed before the worker
        #    opens its own — WAL allows a single writer at a time).
        with DataStore.open(db_path) as store:
            data_repo = DataRepository(store)

            # Ensure the profile FK exists before inserting the queue row.
            profile_dir = settings.profile_subdir(profile)
            data_repo.upsert_profile(profile, profile_dir)

            # Resolve remote-ref UUIDs to local file paths (video paths only) so
            # the attach reuses the proven local-upload path; an unresolvable
            # UUID fails fast here instead of timing out in the browser (#237).
            ref_err = _resolve_payload_refs(data_repo, profile, payload, task_type)
            if ref_err is not None:
                return ref_err

            # Task C2: stamp the current queue schema version onto every
            # freshly built payload at the enqueue site (additive, top-level —
            # setdefault so it never overwrites a version already present).
            # Encoding is centralized here; decoding is centralized at
            # claim/execution.
            versioned_payload = dict(payload)
            versioned_payload.setdefault("schema_version", codec.CURRENT_SCHEMA_VERSION)

            QueueRepository(store).enqueue_task(
                task_id=task_id,
                profile_name=profile,
                task_type=task_type,
                payload=versioned_payload,
            )

        log.info(
            "mcp.tool.task_enqueued",
            task_id=task_id,
            task_type=task_type,
            profile=profile,
        )

        await _execute_claimed(profile, task_id, db_path)
        return task_payload(profile, task_id, db_path)

    except GFlowError as exc:
        log.error("mcp.tool.gflow_error", task_id=task_id, error=str(exc))
        return {
            "status": "error",
            "task_id": task_id,
            "error": _gflow_error_dict(exc),
        }
    except Exception as exc:
        log.exception("mcp.tool.unexpected_error", task_id=task_id, exc_info=exc)
        return {
            "status": "error",
            "task_id": task_id,
            "error": _masked_unexpected_dict(exc),
        }


def _confine_to_output_dir(value: str) -> Path:
    """Resolve a caller-supplied path and require it to stay inside the output directory.

    MCP callers may be driven by untrusted content, so ``output`` / ``out_dir`` must not be
    able to write outside ``settings.output_dir``. Relative values are taken relative to it.
    Raises ``ValueError`` for escapes (``..``, absolute paths elsewhere, symlinks out).
    """
    base = get_settings().output_dir.resolve()
    candidate = (base / Path(value)).resolve()  # absolute `value` replaces base; checked below
    if not candidate.is_relative_to(base):
        raise ValueError(
            f"path {value!r} is outside the configured output directory; pass a path relative to it"
        )
    return candidate


def _confined_output_file(output: str) -> str | dict[str, Any]:
    """``output`` resolved inside the output dir, or the 400 envelope refusing it."""
    try:
        path = _confine_to_output_dir(output)
    except ValueError as exc:
        return _bad_param("Invalid Output", str(exc))
    # Mirrors the CLI's dir_okay=False: the file would land inside it, unrecorded (#1114).
    # The output dir itself counts even before it exists ("" or ".").
    if path.is_dir() or path == get_settings().output_dir.resolve():
        return _bad_param("Invalid Output", f"Output '{output}' is a directory, not a file.")
    return str(path)


def _resolve_out_file(
    out_file: str | None, *, local_only: bool = False
) -> str | None | dict[str, Any]:
    """The confined file path from ``out_file`` (#1158).

    Refuses a local file under cloud storage when ``local_only``,
    and returns a 400 envelope or the path.
    """
    if out_file is None:
        return None
    if local_only:
        refuse_cloud_storage_for_local_file(get_settings().storage_uri, "out_file")
    return _confined_output_file(out_file)


def _video_clip_as_reference() -> dict[str, Any]:
    """The 400 for a video clip in ``reference_images``, by path or catalog UUID (#1540)."""
    return _bad_param(
        "Video Clip As Reference",
        "reference_images takes images, not a video clip. To edit a clip with reference "
        "images, call gflow_edit_video(source=<clip>, prompt, reference_images=[<image>]).",
    )


def _resolve_ref_local_path(
    data_repo: DataRepository,
    profile: str,
    ref_id: str,
) -> tuple[str | None, dict[str, Any] | None]:
    """Resolve a remote media-id reference to a local image file path.

    v0.25.0 (#237 fix): generated media do not appear in Flow's frame/reference
    picker search — Flow does not index generation prompts and generated assets
    carry no display name — so a UUID ref cannot be attached by a picker name
    search (that was the release-blocking bug). Instead it is attached by
    re-using its already-on-disk file through the proven local-upload path.

    Returns ``(local_path, None)`` or ``(None, error_envelope)``. Fail-fast
    cases: a UUID absent from the catalog → *Reference Not Found*; a catalogued
    video → *Video Clip As Reference* (#1540); a catalogued asset with no local
    file on disk → *Reference Not On Disk*. (Automatic
    download-by-media-id for the on-disk-missing case is a planned follow-up;
    for now the caller re-generates or passes a local path.)
    """
    asset = data_repo.get_asset_by_any_id(profile, ref_id)
    if asset is None:
        return None, _bad_param(
            "Reference Not Found",
            f"'{ref_id}' was not found in your asset catalog for profile "
            f"{profile!r}. Generate the image first, or pass a local file path.",
        )
    if asset.kind is AssetKind.VIDEO:  # #1540: a clip's UUID would resolve to its .mp4
        return None, _video_clip_as_reference()
    for local_file in asset.local_files:
        if (path := verified_local_path(local_file)) is not None:
            return str(path), None
    return None, _bad_param(
        "Reference Not On Disk",
        f"'{ref_id}' is in your catalog but has no local image file on disk to "
        "attach. Re-generate it, or pass a local file path for the frame.",
    )


# Video task types whose media-id refs are resolved to local file paths and
# attached via the local-upload path (#237 fix — see _resolve_ref_local_path):
# the video FRAME picker does not surface generated media, so there is no
# existing tile to select. Image task types DO surface generated media in the
# reference picker, so their refs are enriched (not rewritten) and attached by
# selecting the existing asset — see _enrich_image_refs.
_VIDEO_TASK_TYPES = frozenset({"t2v", "i2v", "r2v", "extend", "edit"})


def _enrich_image_refs(
    data_repo: DataRepository,
    profile: str,
    payload: dict[str, Any],
) -> dict[str, Any] | None:
    """Annotate each media-id ref in an image ``payload`` with its Flow ``display_name``,
    on-disk ``local_path`` and project (best-effort), and send the asset's own media id. An
    uncatalogued UUID passes through (PR #245); a catalogued clip is a 400 (#933)."""
    refs: list[str] = payload.get("refs") or []
    meta: dict[str, dict[str, str]] = {}
    for i, ref in enumerate(refs):
        if (asset := data_repo.get_asset_by_any_id(profile, ref)) is None:
            continue
        if asset.kind is not AssetKind.IMAGE:  # it would go direct as an image (#933)
            return _video_clip_as_reference()
        refs[i] = ref = asset.flow_media_id  # matched by workflow or local id: send the media id
        entry = _ref_meta_entry(asset)
        # Kept out of _ref_meta_entry so a bare flow_project_id alone never satisfies
        # the i2v "usable frame" check (#995/#1542).
        if asset.flow_project_id:
            entry["flow_project_id"] = asset.flow_project_id
        if entry:
            meta[ref] = entry
    if meta:
        payload["ref_meta"] = meta
    return None


def _ref_meta_entry(asset: AssetLookup) -> dict[str, str]:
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


def _resolve_i2v_payload_refs(
    data_repo: DataRepository, profile: str, payload: dict[str, Any]
) -> dict[str, Any] | None:
    """Enrich i2v UUID frames with catalog caption, local fallback, and project id (#1542)."""
    for ref_key in ("start_image_ref", "end_image_ref"):
        ref_id = payload.get(ref_key)
        if ref_id is None:
            continue
        asset = data_repo.get_asset_by_flow_media_id(profile, ref_id)
        if asset is None:
            return _bad_param(
                "Reference Not Found",
                f"'{ref_id}' was not found in your asset catalog for profile "
                f"{profile!r}. Generate the image first, or pass a local file path.",
            )
        if asset.kind is not AssetKind.IMAGE:
            return _bad_param(
                "Reference Not Usable",
                f"'{ref_id}' is not an image asset and cannot be an I2V frame.",
            )
        entry = _ref_meta_entry(asset)
        if not entry:
            return _bad_param(
                "Reference Not Usable",
                f"'{ref_id}' has neither a catalog display name nor a verified "
                "local image fallback.",
            )
        if display_name := entry.get("display_name"):
            payload[f"{ref_key}_display_name"] = display_name
        if local_path := entry.get("local_path"):
            payload[f"{ref_key}_local_path"] = local_path
            payload[f"{ref_key}_local_sha256"] = entry["local_sha256"]
        if asset.flow_project_id:
            payload[f"{ref_key}_flow_project_id"] = asset.flow_project_id
    return None


def _resolve_payload_refs(
    data_repo: DataRepository,
    profile: str,
    payload: dict[str, Any],
    task_type: str,
) -> dict[str, Any] | None:
    """Resolve media-id refs in ``payload`` in place, by task type."""
    if task_type not in _VIDEO_TASK_TYPES:
        return _enrich_image_refs(data_repo, profile, payload)
    if task_type == "i2v":
        return _resolve_i2v_payload_refs(data_repo, profile, payload)
    if "refs" in payload:
        resolved_paths: list[str] = []
        for ref in payload["refs"]:
            path, err = _resolve_ref_local_path(data_repo, profile, ref)
            if err is not None:
                return err
            assert path is not None
            resolved_paths.append(path)
        payload["reference_images"] = list(payload.get("reference_images", [])) + resolved_paths
        del payload["refs"]
    return None


def _validate_project(project: str | None) -> dict[str, Any] | None:
    """Return a bad-parameter error dict if ``project`` is set but not a valid
    Flow project id, else ``None``. Reuses the CLI's ``_FLOW_ID_RE`` so the MCP
    ``project`` arg is validated identically to the CLI ``--project`` flag.
    """
    if project is not None and not _FLOW_ID_RE.fullmatch(project):
        return _bad_param(
            "Invalid Project Id",
            f"Project id '{project}' is not a valid Flow project id.",
        )
    return None


def _resolve_image_path(
    raw: str, *, title: str, label: str
) -> tuple[str | None, dict[str, Any] | None]:
    """Resolve a user-supplied image path.

    Returns ``(resolved_path, None)`` when ``raw`` is an existing file, or
    ``(None, error_dict)`` with an RFC 9457 bad-parameter error otherwise.
    Shared by the image and video tools so the validation message stays uniform.
    """
    path = Path(raw).resolve()
    if not path.is_file():
        return None, _bad_param(title, f"{label} '{raw}' does not exist or is not a file.")
    return str(path), None


def _resolve_image_references(
    reference_images: list[str],
) -> tuple[dict[str, list[str]] | None, dict[str, Any] | None]:
    """Split image ``reference_images`` into Flow-media-id refs vs resolved
    on-disk paths. Returns ``({"refs", "ref_paths"}, None)`` or ``(None, error)``.
    """
    refs: list[str] = []
    ref_paths: list[str] = []
    for ref in reference_images:
        if is_media_uuid(ref):
            refs.append(ref)
            continue
        resolved, err = _resolve_image_path(
            ref, title="Invalid Reference Image", label="Reference image path"
        )
        if err is not None:
            return None, err
        assert resolved is not None
        ref_paths.append(resolved)
    return {"refs": refs, "ref_paths": ref_paths}, None


def _build_video_media_inputs(
    *,
    mode: str,
    initial_frame: str | None,
    end_frame: str | None,
    reference_images: list[str] | None,
    reference_entities: list[str] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Validate + resolve the media inputs (start/end/reference frames) for a
    video request. Returns ``(payload_fragment, None)`` or ``(None, error)``.

    Enforces mutual exclusivity (r2v refs vs i2v frames) and the mode-specific
    required inputs at the tool boundary, so a missing frame fails fast with a
    clear 400 instead of a cryptic worker ``ValueError``.
    """
    if reference_images and (initial_frame or end_frame):
        return None, _bad_param(
            "Mutually Exclusive Arguments",
            "reference_images (for r2v) cannot be used alongside initial_frame or "
            "end_frame (for i2v).",
        )
    if mode == "i2v" and initial_frame is None:
        return None, _bad_param(
            "Missing Start Image", "i2v (image-to-video) requires 'initial_frame'."
        )
    # A saved CHARACTER entity is a reference in its own right: GenerateVideoRequest
    # accepts "reference_images, ref_names, OR reference_entities" for r2v, so this
    # guard must not be stricter than the domain rule it fronts (#689).
    if mode == "r2v" and not reference_images and not reference_entities:
        return None, _bad_param(
            "Missing References",
            "r2v (reference-to-video) requires 'reference_images' or 'reference_entities'.",
        )

    media: dict[str, Any] = {}
    for frame, ref_key, path_key, noun in (
        (initial_frame, "start_image_ref", "start_image", "Start"),
        (end_frame, "end_image_ref", "end_image", "End"),
    ):
        if frame is None:
            continue
        if is_media_uuid(frame):
            media[ref_key] = frame
            continue
        resolved, err = _resolve_image_path(
            frame, title=f"Invalid {noun} Image", label=f"{noun} image path"
        )
        if err is not None:
            return None, err
        media[path_key] = resolved
    if reference_images:
        ref_data, err = _resolve_image_references(reference_images)
        if err is not None:
            return None, err
        assert ref_data is not None
        if ref_data["ref_paths"]:
            media["reference_images"] = ref_data["ref_paths"]
        if ref_data["refs"]:
            media["refs"] = ref_data["refs"]
    return media, None


# ---------------------------------------------------------------------------
# MCP Tools
# ---------------------------------------------------------------------------


@server.tool(
    name="gflow_generate_image",
    description=(
        "Generate an image using Google Flow's image models. "
        "Produces 1-4 images from a text prompt. out_file must resolve inside the configured "
        "output directory. Models: nano2 (Nano Banana 2.1, fast; 'nano2.1'), nano2-lite, "
        "nano-pro (Nano Banana Pro), nano3 (Nano Banana 3), image4 (no longer in Flow's menu). "
        "Aspects: 1:1, 9:16, 16:9, 4:3, 3:4, plus 9 flow.google.com dropdown ratios "
        "(8:1, 4:1, 21:9, 3:2, 5:4, 1:8, 1:4, 2:3, 4:5; UI-routed). "
        "Prompt @AssetName mentions tag saved project characters/assets by name "
        "(resolves to referenceEntities/referenceImages). Reference a SAVED named asset via "
        "@Name; reference an arbitrary one-off image via reference_images. See "
        "docs/REFERENCE_STRATEGIES.md. "
        "On accounts served from flow.google.com, use an existing project and local "
        "reference files. The picker uses @Name or reference_entity_names to find characters. "
        "Same-project catalogued UUIDs attach in place (#995); uncaptioned refs need direct HTTP "
        "with nano2 at a classic aspect; UI refuses them. Other UUIDs can only go by id over HTTP: "
        "one with nano2 at one of the five classic aspects, or 2-4 with nano2 (captioned, "
        "in-project ones with no local file kept, 9:16, count 1), or one with "
        "nano2-lite/nano-pro/nano3 at 9:16, count 1, never with a "
        "thinking_level (#933, #1906, #1922; an unknown id is exit 32). Any other UUID, an entity "
        "id with no name (not in reference_entity_names nor an @Name in the prompt), and image4 "
        "are not ported to it yet and fail before submit; retrying will not clear it. On an "
        "agent-only composer (#799) only text-to-image runs, so reference_images and character "
        "references fail there too. Measured shapes are sent over direct HTTP with a headless "
        "browser that only mints the reCAPTCHA token; other shapes open a visible browser "
        "(browser_visibility overrides). The result names route, visibility and retried. "
        "Returns local file paths to the generated images; fewer than count adds images_missing "
        "to warnings, a saved image off the requested aspect, identical to a reference or under "
        "8 KB adds aspect_mismatch, echoed_reference or tiny_file, and a new project Flow saved "
        "under another title adds project_title_unconfirmed."
    ),
)
@_guarded
async def gflow_generate_image(
    prompt: str,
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
    instructions: list[str] | None = None,
    ui_mode: str | None = None,
    thinking_level: str | None = None,
    resolution: str | None = None,
    out_file: OutFileParam = None,
    wait: _WaitParam = True,
    browser_visibility: BrowserVisibilityParam = None,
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
        model: 'nano2' (Nano Banana 2.1; 'nano2.1'), 'nano2-lite', 'nano-pro', 'nano3', 'image4'.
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
        resolution: Optional native image resolution, '1k' or '2k' (case-insensitive), for
            model 'nano3' only (mirrors CLI ``--resolution``; any other model is refused
            before a browser opens). Omit to leave Flow's pane as it is; the pane default was
            2K on the measured account, and 2K and 1K draw different daily quotas. An explicit
            value always takes the UI route (the direct request is unmeasured with it).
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
    """
    if (proj_err := _validate_project(project)) is not None:
        return proj_err
    if isinstance(resolved := _resolve_out_file(out_file), dict):
        return resolved
    output = resolved

    ui_mode, thinking_level, ui_err = _validate_image_ui_and_thinking(ui_mode, thinking_level)
    if ui_err is not None:
        return ui_err
    resolution, res_err = _validate_image_resolution(resolution, model)
    if res_err is not None:
        return res_err

    # Before the rate limiter: a refused tools item spends no token and no lookup (#1831).
    adapted = _adapt_tools(tools, category="image")
    if isinstance(adapted, dict):
        return adapted
    tool_specs = adapted

    if not await _rate_limiter.acquire():
        log.warning("mcp.tool.rate_limited", tool="gflow_generate_image")
        return _rate_limited_envelope()

    # Resolve and validate the profile BEFORE acquiring the per-profile lock so
    # that the lock key matches the real on-disk profile name, not the sentinel.
    resolved = _resolve_and_validate_profile(profile)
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
    if instructions:
        payload["instructions"] = list(instructions)
    if ui_mode is not None:
        payload["ui_mode"] = ui_mode
    if thinking_level is not None:
        payload["thinking_level"] = thinking_level
    if resolution is not None:
        payload["resolution"] = resolution
    if project is not None:
        payload["project_id"] = project
    if project_name is not None:
        payload["project_name"] = project_name
    if output is not None:
        payload["output_file"] = output
    # Omitted rather than written empty when unused: `codec.build_image_request`
    # already reads both keys, so an empty list is a real (and wrong) instruction.
    if reference_entities:
        payload["reference_entities"] = list(reference_entities)
    if reference_entity_names:
        payload["reference_entity_names"] = list(reference_entity_names)

    task_type = "t2i"
    if reference_images:
        ref_data, err = _resolve_image_references(reference_images)
        if err is not None:
            return err
        assert ref_data is not None
        payload["refs"] = ref_data["refs"]
        payload["ref_paths"] = ref_data["ref_paths"]
        task_type = "i2i"

    if tool_specs:
        payload["tool_specs"] = list(tool_specs)

    result = await _run_generation_task(
        profile=resolved_profile,
        task_type=task_type,
        payload=payload,
        wait=wait,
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
    }
    return result


@server.tool(
    name="gflow_generate_video",
    description=(
        "Generate a video using Google Flow's Veo model. "
        "Modes: t2v (text-to-video), i2v (image-to-video), r2v (reference-to-video). "
        "Aspects: 9:16, 16:9. "
        "Optional model (veo_lite/veo_fast/veo_quality/omni_flash/omni_1_2_flash), "
        "duration (seconds; omni_1_2_flash takes 3-15, at most 10 with an end_frame), "
        "and count select the Veo model, clip length, and batch size (CLI parity). "
        "Tag a saved project character by name with @CharacterName (referenceEntities). "
        "On flow.google.com, video mentions require r2v. For r2v, supply reference_images or "
        "reference_entities alongside the mention. A matching @Name can supply an explicit id's "
        "name on flow.google.com. Use reference_images for one-off ingredients. "
        "See docs/REFERENCE_STRATEGIES.md. "
        "A video clip is not a reference: to edit a clip with reference images, call "
        "gflow_edit_video(source=<clip>, prompt, reference_images=[<image>]). "
        "max_credits uses Flow's quote as a hard cap and refuses missing or over-limit quotes. "
        "Optional ui_mode ('classic'/'auto') verifies the classic editor pre-submit on the UI "
        "path and aborts before spending credits if unreachable (the direct path has no "
        "editor); 'agentic' is not supported for video. "
        "out_file, if given, must resolve inside the configured output directory. "
        "Text-to-video and start-frame image-to-video at measured model keys go over direct "
        "HTTP with a headless browser that only mints the reCAPTCHA token; a refusal Flow "
        "did not charge is retried once from a new headless browser, and a second one is "
        "final (retryable false, next_action wait). A capped text-to-video of an explicit "
        "measured key reads the quote in a headless browser, and an r2v from one local "
        "reference image runs headless; other shapes and other capped "
        "videos open a visible one; browser_visibility overrides. The result names route, "
        "visibility and retried. "
        "On flow.google.com, an i2v initial_frame or end_frame may be a Flow image UUID the "
        "catalog records in project with a caption; it is bound on the UI path with no upload, "
        "while a cross-project UUID (or un-captioned UUID with a local fallback) returns the "
        "exit-36 envelope and an uncatalogued/unusable UUID returns 400. "
        "Returns the local path; warnings may carry model_retiring or project_title_unconfirmed."
    ),
)
@_guarded
async def gflow_generate_video(  # NOSONAR
    prompt: str,
    mode: str = "t2v",
    aspect: str = "9:16",
    initial_frame: str | None = None,
    end_frame: str | None = None,
    reference_images: list[str] | None = None,
    reference_entities: _VideoEntitiesParam = None,
    reference_entity_names: _EntityNamesParam = None,
    model: str | None = None,
    duration: int | None = None,
    resolution: str | None = None,
    count: int = 1,
    max_credits: Annotated[int | None, Field(ge=0)] = None,
    tools: _ToolsParam = None,
    profile: str = _DEFAULT_PROFILE,
    project: str | None = None,
    project_name: str | None = None,
    ui_mode: str | None = None,
    out_file: OutFileParam = None,
    wait: _WaitParam = True,
    browser_visibility: BrowserVisibilityParam = None,
) -> dict[str, Any]:
    """Generate a video via Google Flow's Veo.

    ``next_action: "consent"`` on a local image upload (exit 46): ask the account owner to accept
    Flow's upload-rights confirmation. Another dialog: 27, ``none``; already open, ``fix_input``.

    Args:
        prompt: The text prompt describing the desired video. Supports ``@CharacterName``
            mentions to tag a saved project character by name (resolves to referenceEntities).
            On flow.google.com, video character mentions require ``r2v``. Use
            ``reference_images`` for ingredients. See ``docs/REFERENCE_STRATEGIES.md``.
        mode: Generation mode — 't2v', 'i2v', or 'r2v'.
        aspect: Aspect ratio — '9:16' or '16:9'.
        initial_frame: Path or in-project Flow media UUID for the start frame (required
            for i2v). On flow.google.com, a local file at the measured key goes over
            direct HTTP, otherwise uploads on the UI path under a run-unique name (#792);
            captioned image UUIDs catalogued in ``project`` bind in place on the UI path
            with zero upload (#1542). Cross-project UUIDs (or un-captioned UUIDs with a
            verified local fallback) return the exit-36-equivalent envelope, while
            uncatalogued/unusable UUIDs and non-path strings such as ``@Name`` return 400
            before dispatch.
        end_frame: Optional end frame (local file or in-project captioned image UUID on
            flow.google.com, #1542); follows the same 400 / exit-36 rules as ``initial_frame``.
        reference_images: Local image paths or catalog UUIDs with verified local files.
            For r2v, supply these or reference_entities even if the prompt contains a mention.
            A video clip is a 400 naming ``gflow_edit_video`` (#1540).
        reference_entities: Saved Flow CHARACTER entity **ids** to attach
            (mirrors the CLI ``--reference-entity``). Same wire as an
            ``@Name`` mention (``referenceEntities``) and dedupes against it;
            use ids when a display name would be ambiguous, since names are
            not unique. Satisfies r2v's reference requirement on its own.
        reference_entity_names: Display names paired positionally with
            ``reference_entities`` (mirrors ``--reference-entity-name``). A matching
            prompt mention can fill a missing name on flow.google.com.
        model: Optional Veo model — 'veo_lite', 'veo_fast', 'veo_quality',
            'omni_flash', 'omni_1_2_flash' (aliases accepted, mirrors the CLI ``--model``). When
            omitted, Flow's UI default applies EXCEPT for i2v with frames,
            where the transport defaults to veo-lite. Every model supports i2v
            with a start frame and with an end frame; 'omni_flash' was the last
            exception and its end-frame route was wire-verified 2026-09-02
            (refs #125, #626).
        duration: Optional clip length in seconds (mirrors the CLI ``--duration``):
            Every integer 3–15 on explicit ``omni_1_2_flash`` (11–15 needs a Google AI
            plan; with an ``end_frame`` at most 10, #1178), 4/6/8 on Veo 3.1, 4/6/8/10
            on ``omni_flash``; whether the account's cohort renders the control is
            decided pre-submit at zero cost.
            When omitted, Flow's per-model default applies. On the migrated
            flow.google.com host an 'r2v' request with explicit omni_flash accepts
            4/6/8/10, and explicit ``omni_1_2_flash`` every integer 3-15 through its
            duration slider. Veo or an unspecified model accepts only 8: measured
            shorter Veo requests dropped references and billed text-to-video instead.
            Omitted r2v duration still pins 8 to avoid inherited editor settings.
        resolution: Optional video resolution — '360p' or '720p' (Omni models only,
            mirrors the CLI ``--resolution``). When omitted, Flow's default applies. On any
            other model, or on the labs editor, the job fails pre-submit with the
            exit-11-equivalent envelope and no credits spent.
        count: Number of videos to generate (mirrors the CLI ``--count``; default 1).
        max_credits: Flow quote cap. Omission uses the environment default, which MCP cannot clear.
        tools: Optional list of prompt tools to apply before generation.
            Each item is ``{"name": str, "options": dict}``.  Valid names
            include ``"creative-director"`` (which supports an ``options``
            key of ``"style"`` for domain-vocabulary injection).
            Requires an OpenAI-compatible endpoint (GFLOW_CLI_LLM_API_KEY
            and/or GFLOW_CLI_LLM_BASE_URL); degrades gracefully to the
            original prompt when unavailable (mirrors the CLI ``--tool/-t``
            flag on ``video t2v``).
        profile: gflow-cli profile name (a plain name, never a path).  Leave as ``"default"`` (or
            omit) to auto-resolve using the same precedence as the CLI:
            ``GFLOW_CLI_PROFILE`` env var → ``config.toml`` default →
            auto-select if exactly one profile exists.
        project: Optional existing Flow project id to generate into (mirrors the
            CLI ``--project`` flag on ``video t2v``/``i2v``/``r2v``). When
            omitted, ``GFLOW_CLI_PROJECT`` is used if set and ``project_name`` is
            not; otherwise a fresh project is created (titled ``project_name`` when
            given) on labs.google or flow.google.com, whichever serves the
            account. On flow.google.com (``GFLOW_CLI_FLOW_HOST``), ported modes are
            't2v'; 'i2v' with local frames or captioned image UUIDs catalogued in
            ``project`` (#1542); and 'r2v' with local ``reference_images`` and/or named
            ``reference_entities`` (#723). Cross-project UUID frames (or un-captioned UUIDs
            with a verified local fallback), r2v ``ref_names``, and ``reference_entities``
            on 't2v' or missing a name from either the names list or a matching prompt mention
            return exit 36 equivalents. Agent-only composers (#799) take 't2v' only.
        ui_mode: Required Flow UI arm (mirrors the CLI ``--ui-mode`` on
            ``video t2v``/``i2v``; applies to every mode of this tool,
            including 'r2v'; the direct path has no editor to verify). Labs video only
            has a classic driver:
            'classic'/'auto' verify the classic editor pre-submit (best-effort
            DOM probe) and abort before spending credits if it is unreachable;
            'agentic' is not yet supported for video and is rejected (400). An
            agent-only flow.google.com composer (#799) is routed to its own
            driver before that check, so 't2v' runs there under 'auto' or
            'classic'.
        out_file: Optional file to write, inside the configured output dir: a relative path
            is taken relative to it; an escape or a directory is refused (400 Invalid Output).
        wait: Block until the generation finishes (default) or run it in the background;
            agents read it from the tool schema (#481).
        browser_visibility: Browser window policy for this job (mirrors the CLI
            ``--browser-visibility``; overrides ``GFLOW_CLI_BROWSER_VISIBILITY``): 'auto',
            'headless' or 'headed', case-insensitive; any other value is a 400.
        **kwargs: Additional optional keyword arguments such as ``project_name``.

    Returns:
        Dict with 'status', 'files' (list of local file paths), and metadata.
        'route', 'visibility' and 'retried' say which path produced the clip, as the
        CLI's ``--json`` does; a capped video (max_credits) always takes the 'ui' route.
        'seed' is the catalogued seed of 'flow_media_id' — for video, one a CLI
        ``--seed`` recorded (this tool takes none), never one observed from Flow; null
        when none was recorded.
        On failure, 'status' is 'failed' or 'error' with an RFC 9457 'error' dict; when
        Flow made media before the failure, 'flow_media_id' and 'flow_project_id' name it.
    """
    if (proj_err := _validate_project(project)) is not None:
        return proj_err
    if any(is_video_file(ref) for ref in reference_images or ()):  # #1540
        return _video_clip_as_reference()
    if max_credits is not None and max_credits < 0:
        return _bad_param("Invalid max_credits", "max_credits must be >= 0.")
    # #1008: a video moved to a local file cannot live in a cloud bucket.
    if isinstance(resolved := _resolve_out_file(out_file, local_only=True), dict):
        return resolved
    output = resolved
    if ui_mode is not None:
        # Normalize case to mirror the CLI's click.Choice(case_sensitive=False);
        # both invalid branches answer with the same _bad_param RFC 9457
        # envelope as every other 400 from this tool (a flat-string error
        # would crash clients reading error["title"]).
        ui_mode = ui_mode.lower()
        if ui_mode not in {m.value for m in UiMode}:
            return _bad_param(
                "Invalid ui_mode",
                f"Expected one of {[m.value for m in UiMode]}, got {ui_mode!r}.",
            )
        if ui_mode == UiMode.AGENTIC.value:
            # #299: no agentic VIDEO driver exists — mirror the CLI edge's
            # rejection instead of an exit-28 whose retry hint would mislead.
            return _bad_param(
                "Unsupported ui_mode for video",
                "ui_mode 'agentic' is not supported for video generation yet "
                "(no agentic video driver exists; refs #299). Use 'classic' "
                "or 'auto'.",
            )

    from gflow_cli.api.video import I2V_DEFAULT_MODEL, VideoModel, validate_duration_for_model

    # Validate the model alias up front (mirrors the CLI's pre-spend check) so an
    # unknown model fails fast with a 400 instead of dying deep in the worker.
    try:
        VideoModel.from_cli(model)
    except ValueError as exc:
        return _bad_param("Invalid Video Model", str(exc))

    # Centralized duration validation: validate_duration_for_model rejects an
    # invalid duration before queuing the job so the agent gets a clean 400
    # instead of a ValueError inside the worker. Mirrors the CLI's pre-spend
    # checks: i2v binds I2V_DEFAULT_MODEL when `model` is omitted (so "no model"
    # is not "no opinion" there), while t2v/r2v inherit Flow's sticky UI default,
    # which is unknowable here, so they are held to the legacy 4/6/8/10 set.
    if duration is not None:
        # #659: the CLI's --duration is a click.Choice, so 99 never reaches the
        # transport there; here it did, and queued a browser run that died at claim.
        if duration not in VIDEO_DURATION_CHOICES:
            return _bad_param(
                "Unsupported duration",
                f"duration must be one of {list(VIDEO_DURATION_CHOICES)} seconds; got {duration}",
            )
        effective = VideoModel.from_cli(model) if model is not None else None
        if effective is None and mode == "i2v" and (initial_frame or end_frame):
            effective = I2V_DEFAULT_MODEL
        try:
            validate_duration_for_model(
                effective, duration, end_frame=mode == "i2v" and bool(end_frame)
            )
        except ValueError as exc:
            return _bad_param("Unsupported duration for model", str(exc))

    # Before the rate limiter: a refused tools item spends no token and no lookup (#1831).
    adapted = _adapt_tools(tools, category="video")
    if isinstance(adapted, dict):
        return adapted
    tool_specs = adapted

    if not await _rate_limiter.acquire():
        log.warning("mcp.tool.rate_limited", tool="gflow_generate_video")
        return _rate_limited_envelope()

    # Resolve and validate the profile BEFORE acquiring the per-profile lock so
    # that the lock key matches the real on-disk profile name, not the sentinel.
    resolved_profile = _resolve_and_validate_profile(profile)
    if isinstance(resolved_profile, dict):
        return resolved_profile  # profile error — bail out early
    try:
        project = default_project(project, project_name, resolved_profile)
    except click.UsageError as exc:
        return _bad_param("Default Project Belongs To Another Profile", exc.message)

    log.info(
        "mcp.tool.generate_video",
        prompt=prompt[:80],
        mode=mode,
        aspect=aspect,
        profile=resolved_profile,
    )

    media, media_err = _build_video_media_inputs(
        mode=mode,
        initial_frame=initial_frame,
        end_frame=end_frame,
        reference_images=reference_images,
        reference_entities=reference_entities,
    )
    if media_err is not None:
        return media_err
    assert media is not None

    payload = _build_video_payload(
        VideoPayloadInputs(
            prompt=prompt,
            mode=mode,
            aspect=aspect,
            count=count,
            model=model,
            duration=duration,
            resolution=resolution,
            tool_specs=tool_specs,
            project=project,
            project_name=project_name,
            output=output,
            ui_mode=ui_mode,
            reference_entities=reference_entities,
            reference_entity_names=reference_entity_names,
            max_credits=max_credits,
        )
    )
    payload.update(media)
    payload["browser_visibility"] = browser_visibility

    # task_type matches the mode ("t2v", "i2v", "r2v")
    result = await _run_generation_task(
        profile=resolved_profile, task_type=mode, payload=payload, wait=wait
    )

    # Annotate the result with the original request parameters for context.
    result["params"] = {
        "prompt": prompt,
        "mode": mode,
        "aspect": aspect,
        "initial_frame": initial_frame,
        "end_frame": end_frame,
        "reference_images": reference_images or [],
        "model": model,
        "duration": duration,
        "resolution": resolution,
        "count": count,
        "max_credits": max_credits,
        "tools": tools or [],
        "tool_specs": list(tool_specs),
        "profile": resolved_profile,
        "requested_profile": profile,
        "project": project,
        "project_name": project_name,
    }
    return result


@server.tool(
    name="gflow_list_tools",
    description=(
        "List available gflow prompt tools: name, title, description, category, options "
        "(option keys), styles (name and the generation category each applies to) and "
        "requires_env (the settings the tool names; an LLM endpoint is GFLOW_CLI_LLM_API_KEY "
        "or a non-default GFLOW_CLI_LLM_BASE_URL alone, and without one the original prompt is "
        "used unchanged)."
    ),
)
@_guarded
async def gflow_list_tools() -> dict[str, Any]:
    """List available prompt tools that can be passed to gflow_generate_image/video.

    Returns:
        Dict with 'tools' list; each entry has name, title, description, category,
        options, styles and requires_env.
    """
    from gflow_cli.tools.registry import iter_tools

    return {
        "tools": [
            {
                "name": s.name,
                "title": s.title,
                "description": s.description,
                "category": s.category,
                "options": sorted(s.options_schema),
                "styles": [{"name": d.name, "category": d.category} for d in s.config.domains],
                "requires_env": list(s.requires_env),
            }
            for s in iter_tools()
        ]
    }


@server.tool(
    name="gflow_list_models",
    description=(
        "List the image and video models the generate tools accept: name, Flow's menu label "
        "(image), aliases, reference cap, max duration, retires_on (video; ISO date or null), "
        "retires_on_source/retires_on_observed_at and catalog provenance (live vs static, "
        "observed_at), aspects and tiers. Reads retirement dates from Flow's live HTrJv catalog "
        "(or its 24 h per-profile snapshot) with no browser and no spend, falling back to static; "
        "set refresh=true to bypass the snapshot. Same as `gflow models --json`."
    ),
)
@_guarded
async def gflow_list_models(
    profile: str | None = None,
    refresh: bool = False,
) -> dict[str, Any]:
    """Return the model catalog (``cli_models.build_catalog``), the MCP twin of
    ``gflow models --json`` (#883, #1375).
    """
    from gflow_cli.cli_models import build_catalog
    from gflow_cli.services.model_catalog import resolve_catalog

    return build_catalog(await resolve_catalog(profile=profile, refresh=refresh))


@server.tool(
    name="gflow_get_credits",
    description=(
        "Read the current Google Flow credit balance for one saved profile or all profiles "
        "- the number Flow's account menu shows. Read directly from flow.google.com with "
        "the profile's saved session (no browser) when Flow accepts it; otherwise read in "
        "that profile's browser (one browser launch per profile, sequential for "
        "all_profiles). The direct read is off on macOS by default, behind a proxy, or with "
        "GFLOW_CLI_WIRE_READS=0. HTTP 429/503 returns a retryable error with no browser "
        "fallback: wait, do not loop. "
        "Spends no credits. Set all_profiles=true when choosing an "
        "account for generation; partial profile failures remain visible in the result. "
        "Set refresh=true to renew a signed-out session (rewrites that profile's saved "
        "cookies) in a headless browser and read again "
        "(slower - one more Chrome launch per signed-out profile; a revoked session still "
        "needs `gflow auth login`). The tier fields (sku, service_tier, user_paygate_tier, "
        "subscription_credits) are always null: flow.google.com does not report them."
    ),
)
@_guarded
async def gflow_get_credits(
    profile: str = _DEFAULT_PROFILE,
    all_profiles: bool = False,
    refresh: bool = False,
) -> dict[str, Any]:
    """Inspect current Flow credits through the shared CLI service."""

    if all_profiles:
        return await inspect_all_credit_profiles(refresh=refresh)
    resolved = _resolve_and_validate_profile(profile)
    if isinstance(resolved, dict):
        return resolved
    async with _profile_lock(resolved):
        return await inspect_credit_profile(resolved, refresh=refresh)


def _character_to_dict(char: Any) -> dict[str, Any]:
    """Serialise a Character for the wire.

    Mirrors `Character`'s own rule: only stable identifiers. Signed CDN URLs
    (``fifeUrl``, ``thumbnailUrl``) are excluded upstream so persisted or logged data
    never carries credential-bearing URLs, and this must not reintroduce them.
    """
    return {
        "entity_id": char.entity_id,
        "display_name": char.display_name,
        "project_id": char.project_id,
        "workflow_ids": list(char.workflow_ids),
        "voice": char.voice,
        "personality": char.personality,
        "thumbnail_media_id": char.thumbnail_media_id,
    }


@server.tool(
    name="gflow_character_list",
    description=(
        "List the saved Flow CHARACTER entities in a project. Read-only, spends no credits. "
        "On flow.google.com, returns each character's entity_id, display_name, voice, "
        "personality, workflow_ids and thumbnail_media_id; characters moved to the "
        "project's Trash are omitted. Pass entity_id in "
        "reference_entities paired with display_name in reference_entity_names (image and "
        "video r2v). Trashed characters are omitted from this catalog and from @Name lookup. "
        "If the catalog is unavailable, image mentions can still use the @ picker and "
        "video mentions fail with exit 29 (mention index unavailable). Drives a browser."
    ),
)
@_guarded
async def gflow_character_list(
    project: str,
    profile: str = _DEFAULT_PROFILE,
) -> dict[str, Any]:
    """List a project's Flow Character entities (#499)."""
    log.info("mcp.tool.character_list", project=project, profile=profile)
    resolved = _resolve_and_validate_profile(profile)
    if isinstance(resolved, dict):
        return resolved

    settings = get_settings()
    async with (
        _profile_lock(resolved),
        FlowApiClient(
            profile_dir=settings.profile_subdir(resolved),
        ) as client,
    ):
        with free_read():
            chars = await client.list_characters(project)

    return {
        "status": "ok",
        "project": project,
        "characters": [_character_to_dict(c) for c in chars],
        "count": len(chars),
    }


@server.tool(
    name="gflow_character_show",
    description=(
        "Show one saved Flow CHARACTER entity by id or by exact display name. "
        "Read-only, spends no credits. On flow.google.com, returns the character's "
        "entity_id, display_name, voice, personality, workflow_ids and thumbnail_media_id; a "
        "character in the project's Trash is not found (character-not-found, exit 11). "
        "Exactly one of entity_id or name is required; ambiguous names fail. Drives a browser."
    ),
)
@_guarded
async def gflow_character_show(
    project: str,
    entity_id: str | None = None,
    name: str | None = None,
    profile: str = _DEFAULT_PROFILE,
) -> dict[str, Any]:
    """Show one Flow Character by id or exact display name.

    Args:
        project: Flow project id the character belongs to.
        entity_id: The character's entity id (mirrors the CLI ``--id``).
        name: Exact display name (mirrors ``--name``). Case-sensitive, and ambiguous
            names are refused rather than resolved arbitrarily.
        profile: gflow-cli profile name.

    Returns:
        ``{"status": "ok", "character": {...}}``.
    """
    if (entity_id is None) == (name is None):
        return _bad_param(
            "Ambiguous Character Selector",
            "Provide exactly one of 'entity_id' or 'name'.",
        )
    if name is not None:
        check_lookup_name(name, field="name")
    log.info("mcp.tool.character_show", project=project, by="id" if entity_id else "name")
    resolved = _resolve_and_validate_profile(profile)
    if isinstance(resolved, dict):
        return resolved

    settings = get_settings()
    async with (
        _profile_lock(resolved),
        FlowApiClient(
            profile_dir=settings.profile_subdir(resolved),
        ) as client,
    ):
        with free_read():
            char = await client.get_character(project, entity_id=entity_id, name=name)

    return {"status": "ok", "project": project, "character": _character_to_dict(char)}


@server.tool(
    name="gflow_download_media",
    description=(
        "Fetch an already-generated VIDEO from Flow by its media ID and write it to "
        "disk. For a generation that finished and was billed but whose download failed "
        "— the clip is in the Flow project and the local catalog shows no file for it. "
        "Spends no credits: the generation was already paid for. The bytes are verified "
        "against the size Flow reports before the file is written. out_dir, if given, "
        "must resolve inside the configured output directory. Video only: an image "
        "media ID is refused immediately (exit 11) because the signed URL this needs "
        "comes from a record only a clip's route emits. See issue #877. "
        "The transfer already retries a dropped connection internally, so a failure "
        "marked retryable means wait a moment and call again — never immediately, and "
        "never in a tight loop: each call opens a browser under a per-profile lease, and "
        "a second concurrent call fails on that lease instead (exit 11)."
    ),
)
@_guarded
async def gflow_download_media(
    media_id: str,
    out_dir: str | None = None,
    profile: str | None = None,
) -> dict[str, Any]:
    """Recover an already-generated asset by media id.

    Args:
        media_id: The Flow media ID, as shown by ``gflow_list_projects`` assets or the
            catalog. This is the id a failed-download generation left behind.
        out_dir: Directory to write into, inside the configured output dir (the default).
        profile: Restrict the catalog lookup to one profile. Omit to search all —
            an id present under several profiles is reported as an error naming them.

    Returns:
        Dict with the written ``path``, ``bytes``, ``media_id``, ``workflow_id``,
        ``project_id`` and ``profile``.
    """
    log.info("mcp.tool.download_media", media_id=media_id, profile=profile)
    try:
        safe_out_dir = _confine_to_output_dir(out_dir) if out_dir else None
    except ValueError as exc:
        return _bad_param("Invalid out_dir", str(exc))
    result = await download_media(
        media_id=media_id,
        profile=profile,
        out_dir=safe_out_dir,
    )
    return {
        "status": "ok",
        "media_id": result.media_id,
        "workflow_id": result.workflow_id,
        "profile": result.profile_name,
        "project_id": result.project_id,
        "path": str(result.path),
        "bytes": result.bytes,
    }


@server.tool(
    name="gflow_upscale_image",
    description=(
        "Upscale a platform-generated Flow image to 2K or 4K and save it locally. "
        "media_id is the UUID of the image to upscale. "
        "scale is '2k' or '4k' (4k requires Ultra subscription; Pro/Plus accounts support 2k). "
        "project is optional (resolved from the local catalog when omitted). "
        "out_dir is the output directory (defaults to configured images directory; "
        "must resolve inside the configured output directory). "
        "profile selects the auth profile (defaults to the active profile). "
        "On flow.google.com it goes over direct HTTP with a reCAPTCHA token minted headless "
        "(GFLOW_CLI_BROWSER_VISIBILITY overrides it); under auto a refused token is retried once "
        "headed. A 2K refusal with a named reason returns UpscaleUnavailableError (exit 22); a "
        "refused 4K goes to the download menu, which returns exit 22 when it lacks the scale. "
        "No-spend mode allows only 2K, which spends no credits. The cost of 4K is unmeasured."
    ),
)
@_guarded
async def gflow_upscale_image(
    media_id: str,
    scale: str = "2k",
    project: str | None = None,
    out_dir: str | None = None,
    profile: str = _DEFAULT_PROFILE,
) -> dict[str, Any]:
    """Upscale a platform-generated image to 2K or 4K.

    Args:
        media_id: The Flow media ID (UUID) of the generated image.
        scale: Target resolution: '2k' or '4k' (4k is Ultra-only).
        project: Project UUID that owns the media. Resolved from local catalog when omitted.
        out_dir: Output directory, inside the configured output dir (the default).
        profile: Profile name (overrides default).

    Returns:
        Dict with status, media_id, project_id, scale, path, and size bytes.
    """
    try:
        resolution = TargetResolution.from_cli(scale)
    except ValueError as exc:
        return _bad_param("Invalid Scale", str(exc))

    if no_spend_active() and resolution is not TargetResolution.RES_2K:
        raise ConfigurationError(
            "MCP no-spend mode allows only 2k image upscales.",
            status=403,
            remediation_hint=(
                "A 4k upscale needs an MCP server started without --no-spend "
                "(and without GFLOW_MCP_NO_SPEND); "
                "scale='2k' stays available here and draws from the image quota."
            ),
        )

    resolved = _resolve_and_validate_profile(profile)
    if isinstance(resolved, dict):
        return resolved

    return await _run_upscale_tool(
        kind="image",
        profile=resolved,
        media_id=media_id,
        project=project,
        out_dir=out_dir,
        scale_label=scale.strip().lower(),
        ext="png",
        upscale=lambda client, project_id, out_path: client.upsample_image(
            media_id=media_id,
            project_id=project_id,
            target_resolution=resolution,
            out_path=out_path,
        ),
    )


@server.tool(
    name="gflow_upscale_video",
    description=(
        "Upscale or export a platform-generated Flow video to 4K Ultra, 1080p Full HD, "
        "720p, or 270p GIF. "
        "media_id is the UUID of the video to upscale. "
        "scale is '4k' (Ultra 2160p upscale; spends credits), '1080p' (Full HD), "
        "'720p' (original, or Flow's upscale of a smaller original), or '270p' (animated GIF). "
        "project is optional (resolved from the local catalog when omitted). "
        "out_dir is the output directory (defaults to configured videos directory; "
        "must resolve inside the configured output directory). "
        "profile selects the auth profile (defaults to the active profile). "
        "flow.google.com only (GFLOW_CLI_FLOW_HOST=labs.google refuses it). "
        "Flow decides which scales a clip offers (4k needs Flow "
        "Ultra); an unlisted scale returns UpscaleUnavailableError (exit 22) naming the listed "
        "ones. Scale omitted: 1080p, else 720p, else the 270p GIF (never 4k), planned like 1080p; "
        "the result's scale names the one exported. 1080p, 720p and the GIF spend 0 credits; 4k "
        "spends credits (50 measured on Omni 1.2 Flash). With GFLOW_CLI_WIRE_READS on, the project "
        "listing is read first; its workflow and 16:9/9:16 aspect beat the local catalog (a clip "
        "extended since). Such a clip goes direct: 1080p and 720p of a smaller clip mint a token "
        "headless; the 720p original, the GIF and an existing export need no browser. Reads off: "
        "the catalog decides. 4k goes direct only if the listing confirms the catalog row and "
        "GFLOW_CLI_MAX_CREDITS is unset. Other clips use the download menu: 720p, 270p, 4k "
        "headless, 1080p headed (browser_visibility overrides). The result names route and "
        "visibility (null when no browser ran)."
    ),
)
@_guarded
async def gflow_upscale_video(
    media_id: str,
    scale: str | None = None,
    project: str | None = None,
    out_dir: str | None = None,
    profile: str = _DEFAULT_PROFILE,
    browser_visibility: BrowserVisibilityParam = None,
) -> dict[str, Any]:
    """Upscale or export a platform-generated video to 4k, 1080p, 720p, or 270p.

    Args:
        media_id: The Flow media ID (UUID) of the generated video.
        scale: Target quality: '4k' (Ultra 2160p, spends credits), '1080p' (enhanced),
            '720p' (original or upscaled), or '270p' (GIF); one Flow does not list for
            the clip is refused. Omitted: 1080p, else 720p, else the 270p GIF,
            whichever Flow lists (never 4k); the reply's 'scale' names it.
        project: Project UUID that owns the media. Resolved from local catalog when omitted.
        out_dir: Output directory, inside the configured output dir (the default).
        profile: Profile name (overrides default).
        browser_visibility: Browser window policy for this job (mirrors the CLI
            ``--browser-visibility``; overrides ``GFLOW_CLI_BROWSER_VISIBILITY``): 'auto',
            'headless' or 'headed', case-insensitive; any other value is a 400.

    Returns:
        status, media_id, project_id, scale, path, bytes, route, visibility (None: no browser).
    """
    visibility = _browser_visibility(browser_visibility)
    if isinstance(visibility, dict):
        return visibility
    resolved = _resolve_and_validate_profile(profile)
    if isinstance(resolved, dict):
        return resolved

    requested = None if scale is None else scale.strip().lower()
    from gflow_cli.api.transports.migrated_video_upscale import (
        DEFAULT_VIDEO_SCALE,
        VALID_VIDEO_SCALES,
    )

    if requested is not None and requested not in VALID_VIDEO_SCALES:
        msg = f"Scale must be one of {VALID_VIDEO_SCALES}, got {scale!r}"
        return _bad_param("Invalid Scale", msg)
    # shortcut: the default's launch is planned as 1080p (the scale is known only once the
    # menu opens); headed is the safe side for 720p/270p. The client names the file it got.
    scale_label = requested or DEFAULT_VIDEO_SCALE

    return await _run_upscale_tool(
        kind="video",
        profile=resolved,
        media_id=media_id,
        project=project,
        out_dir=out_dir,
        scale_label=scale_label,
        ext="gif" if scale_label == "270p" else "mp4",
        browser_visibility=visibility,
        upscale=lambda client, project_id, out_path: client.upsample_video(
            media_id=media_id,
            project_id=project_id,
            scale=requested,
            out_path=out_path,
        ),
        scale_from_client=requested is None,
    )


async def _run_upscale_tool(
    *,
    kind: str,
    profile: str,
    media_id: str,
    project: str | None,
    out_dir: str | None,
    scale_label: str,
    ext: str,
    upscale: Callable[[FlowApiClient, str, Path], Awaitable[Any]],
    browser_visibility: str | None = None,
    scale_from_client: bool = False,
) -> dict[str, Any]:
    """Shared tail of the upscale tools: validate ids, resolve the project, run, report.

    ``scale_from_client`` reports the scale the client exported (a default video upscale,
    #1344) instead of ``scale_label``, the one planned.
    """
    if not is_media_uuid(media_id):
        return _bad_param("Invalid Media ID", f"Media ID {media_id!r} is not a valid UUID")

    if (proj_err := _validate_project(project)) is not None:
        return proj_err

    resolved_project = project or lookup_project_in_catalog(media_id, profile)
    if not resolved_project:
        return _bad_param(
            "Project Required",
            f"Could not resolve the owning project for media {media_id!r} from the local catalog "
            f"(profile {profile!r}). Pass project parameter explicitly.",
        )

    settings = with_browser_visibility(get_settings(), _visibility_setting(browser_visibility))
    profile_dir = settings.profile_subdir(profile)
    try:
        output_root = (
            _confine_to_output_dir(out_dir) if out_dir is not None else settings.output_dir
        )
    except ValueError as exc:
        return _bad_param("Invalid out_dir", str(exc))
    from datetime import date

    out_path = (
        output_root / f"{kind}s" / date.today().isoformat() / f"{media_id}_{scale_label}.{ext}"
    )

    log.info(f"mcp.tool.upscale_{kind}", media_id=media_id, scale=scale_label, profile=profile)
    from gflow_cli.api._flow_media_edit import listed_row_scope
    from gflow_cli.json_output import upscale_result
    from gflow_cli.services.video_upscale import upscale_without_browser as no_browser

    async with _profile_lock(profile):
        with listed_row_scope(profile_dir, media_id):
            requested = None if scale_from_client else scale_label
            args = settings, profile_dir, media_id, resolved_project, requested, out_path
            if kind == "video" and (saved := await no_browser(*args)):  # no browser (#1554)
                return upscale_result(
                    media_id=media_id,
                    project_id=resolved_project,
                    scale=saved.scale,
                    target=saved.target,
                    route="direct",
                    visibility=None,
                )
            rt = _upscale_route(settings, profile_dir, media_id, scale_label, kind)
            vis = upscale_visibility(settings, profile_dir, media_id, scale_label, kind, route=rt)
            async with FlowApiClient(
                profile_dir=profile_dir, visibility=vis, out_dir=output_root, settings=settings
            ) as client:
                target = await upscale(client, resolved_project, out_path)

    return upscale_result(
        media_id=media_id,
        project_id=resolved_project,
        scale=client.upscale_scale if scale_from_client else scale_label,
        target=target,
        route=client.upscale_route.value,  # the route taken, not the planned one
        visibility=client.visibility.value,
    )


@server.tool(
    name="gflow_list_projects",
    description=(
        "List all projects in the local gflow catalog. "
        "Returns project IDs, names, and creation dates from the SQLite database."
    ),
)
@_guarded
async def gflow_list_projects(
    profile: str = _DEFAULT_PROFILE,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """List projects from the local SQLite catalog.

    Args:
        profile: gflow-cli profile name to filter by.
        limit: Maximum number of projects to return per page.
        offset: Number of rows to skip — pass the previous page's
            ``next_offset`` to fetch the next page (#498).

    Returns:
        Dict with 'projects' list and honest pagination info: ``count``
        (rows in this page), ``offset``, ``has_more``, ``next_offset``.
    """
    log.info("mcp.tool.list_projects", profile=profile, limit=limit)

    settings = get_settings()
    db_path = settings.resolved_db_path()

    # No local funnel: @_guarded produces the ONE consistent error envelope.
    # An inner `except Exception` here used to swallow GFlowErrors (e.g.
    # DataStoreError) into a masked string, and gave this tool a second,
    # incompatible error shape (council review of #473).
    # Clamp before touching SQL: limit<=0 previously produced has_more=True
    # with an empty page and next_offset==offset (a documented-loop trap), and
    # negative limits reached SQLite as LIMIT -1 (unbounded read).
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    # Fetch one extra row to learn whether another page exists without a
    # separate COUNT query (#498) — the page itself is rows[:limit].
    fetched = list_projects(
        db_path=db_path,
        profile=profile if profile != "default" else None,
        limit=limit + 1,
        offset=offset,
    )
    rows = fetched[:limit]
    has_more = len(fetched) > limit
    return {
        "status": "ok",
        "projects": [
            {
                "project_id": r.project_id,
                "title": r.title,
                "profile": r.profile,
                "created_at": r.created_at.isoformat(),
                "image_count": r.image_count,
                "video_count": r.video_count,
                # #587: account-correct editor link from the locale cached per
                # profile. Bare URL when unknown — never a guessed `en`.
                "url": routes.project_editor_url_or_none(
                    account_locale_for(r.profile), r.project_id
                ),
            }
            for r in rows
        ],
        "count": len(rows),
        "offset": offset,
        "has_more": has_more,
        "next_offset": offset + limit if has_more else None,
    }


@server.tool(
    name="gflow_usage_stats",
    description=(
        "Summarize local gflow-cli usage statistics over the last N weeks. "
        "Returns command invocation counts from local telemetry (when enabled) "
        "and generation counts from the local catalog. Like every gflow tool call, it may "
        "start the weekly background upload of usage totals when one is due (only on machines "
        "where a person has seen the usage notice; see the telemetry block's upload state)."
    ),
)
@_guarded
async def gflow_usage_stats(weeks: int = 12) -> dict[str, Any]:
    """Return local usage statistics for the last ``weeks`` weeks (#1164).

    Args:
        weeks: Number of ISO weeks to summarize (1..53, default 12).

    Returns:
        Dict with 'weeks', 'commands', 'generations', and 'telemetry' status.
    """
    log.info("mcp.tool.usage_stats", weeks=weeks)
    if weeks < 1 or weeks > 53:
        return _bad_param("Invalid Weeks", f"weeks must be in 1..53; got {weeks}")
    return await asyncio.to_thread(collect_usage_stats, weeks)


@server.tool(
    name="gflow_auth_status",
    description=(
        "Non-interactive, credit-free Flow session probe (#497). Call it before a generation tool "
        "to fail fast on expired auth. The result has isError true unless `status` is "
        "`authenticated`. Never starts an interactive login. May boot a short-lived headless "
        "browser (the usual path on flow.google.com) and take up to ~2 min on a slow network. A "
        "profile a failed `gflow auth login --account` marked returns the exit-38 `flow-account-"
        "chooser` error naming the account to sign in as, with no probe. Every session result also"
        " carries `wire: {status, build}`, the health of the direct (browser-free) credits read, "
        "probed first with one GET and one POST to flow.google.com unless the direct read is off. "
        "`wire.status` is `accepted` (the saved cookies work), `signed_out_shell` or `http_401` "
        "(Flow refused the saved session), `store_unreadable` (Chrome has the profile open, or it "
        "has no saved session), `disabled` (GFLOW_CLI_WIRE_READS=0 or the macOS default), "
        "`proxy_configured`, `throttled`, `no_chrome_version`, `network`, `redirect`, `http_400`, "
        "`http_error`, `unparseable` or `unexpected`. With `accepted`, credit reads need no "
        "browser; any other status means they use the browser and does not change `status`, except"
        " `throttled`: the probe is skipped and the result is `status: throttled` with a retryable"
        " 429 `error` carrying `retry_after` seconds. `build` is Flow's build label when read, "
        "else null."
    ),
)
@_guarded
async def gflow_auth_status(profile: str = _DEFAULT_PROFILE) -> dict[str, Any]:
    """Probe the profile's Flow session without any interaction.

    Wraps :func:`gflow_cli.auth.verification.verify_flow_profile` — the same
    fail-closed probe behind ``gflow auth status``. Login/logout stay CLI-only
    (genuinely interactive); this tool only *reports*.

    Args:
        profile: gflow-cli profile name (``"default"`` auto-resolves like the CLI).

    Returns:
        ``{"status": "authenticated", "profile", "user_email", "wire"}`` on success;
        otherwise ``{"status": <outcome>, "profile", "error": {...problem
        details with remediation_hint...}, "wire"}``. ``wire`` is
        :func:`gflow_cli.api.flow_wire.health` (status enum + build label). A
        throttled wire skips the browser probe: ``{"status": "throttled", ...}``.
    """
    resolved = _resolve_and_validate_profile(profile)
    if isinstance(resolved, dict):
        return resolved
    log.info("mcp.tool.auth_status", profile=resolved)
    refuse_if_account_mismatch(auth_mod.profile_dir(resolved))  # #773: no probe for a marked one
    # The wire first: a browser probe holding the profile would lock the cookie jar (#1229).
    wire = await flow_wire.health(auth_mod.profile_dir(resolved))
    if wire["status"] == "throttled":
        # The browser probe would send more requests to an account Flow is rate-limiting.
        from gflow_cli.errors import RateLimitError

        retry_after = wire.get("retry_after")
        throttled = RateLimitError(
            "Flow is throttling this account",
            status=429,
            route="auth_status",
            retry_after=retry_after,
            remediation_hint="Wait, then call gflow_auth_status again; re-login does not help.",
        )
        return {
            "status": "throttled",
            "profile": resolved,
            "error": {**_gflow_error_dict(throttled), "retry_after": retry_after},
            "wire": wire,
        }
    status = await verification.verify_flow_profile(auth_mod.profile_dir(resolved), source="mcp")
    if status.authenticated:
        return {
            "status": "authenticated",
            "profile": resolved,
            "user_email": status.user_email,
            "wire": wire,
        }
    error = auth_status_error(status)
    if error is None:
        from gflow_cli.errors import AuthExpiredError

        error = {
            **_gflow_error_dict(AuthExpiredError(status.detail)),
            # AuthExpiredError only carries an HTTP status when built from a
            # real response; a dead/missing session is semantically a 401.
            "status": 401,
            # #1201: a credit-free probe; AuthExpiredError's default "maybe" covers polls.
            "charged": "no",
            "remediation_hint": (
                f"Run 'gflow auth login --profile {resolved}' in your local "
                "terminal (interactive; not available through MCP)."
            ),
        }
    return {
        "status": status.outcome.value,
        "profile": resolved,
        "error": error,
        "wire": wire,
    }


# gflow_list_characters was removed in #499: it was a stub that always
# answered {"status": "ok", "characters": []} — an agent reads that as "the
# user has no characters" and acts on the lie. Re-add only when it can
# return real Flow-side data (needs project_id + a browser session).


# ---------------------------------------------------------------------------
# Instructions — persistent Agent-Mode brief cards (CLI parity: `gflow instructions`)
# ---------------------------------------------------------------------------
#
# These are credits-free brief PATCHes, not queued generations, so they open a
# FlowApiClient session directly (like the CLI `_run_*` helpers) instead of
# going through FlowWorker. All mutations are read-modify-write against the
# LIVE server brief with card ids preserved — same contract cli_instructions
# pins. No token-bucket: only generations burn credits; the per-profile lock
# still serialises browser sessions.


def _ok_payload(project: str, **extra: Any) -> dict[str, Any]:
    """Standard success envelope for the instructions tools."""
    return {"status": "ok", "project_id": project, **extra}


def _error_payload(error: dict[str, Any]) -> dict[str, Any]:
    """Standard failure envelope (mirrors the generate tools' shape)."""
    return {"status": "error", "error": error}


def _format_mcp_error(exc: GFlowError) -> str:
    """Format a GFlowError for MCP tool error responses.

    Includes the error class name, detail (or title if detail is empty),
    and remediation hint if present:
    `[error_class] detail (Remediation: remediation_hint)`
    """
    error_class = type(exc).__name__
    main_msg = exc.detail if exc.detail else exc.title
    if exc.remediation_hint:
        return f"[{error_class}] {main_msg} (Remediation: {exc.remediation_hint})"
    return f"[{error_class}] {main_msg}"


def _gflow_error_dict(exc: GFlowError) -> dict[str, Any]:
    """Problem-details dict + the shared retryable flag (``errors.is_retryable``)
    so the MCP envelope's retry signal stays identical to CLI ``--json`` and the
    worker queue — never fork a private retryable list here (§6.5)."""
    return {
        **exc.to_problem_details(),
        "message": _format_mcp_error(exc),
        "retryable": is_retryable(exc),
        "docs": mcp_docs_pointer(exc.problem_type),
    }


def _selector_error(title: str | None, card_id: str | None) -> dict[str, Any] | None:
    """Enforce exactly one of title / card_id (mirrors the CLI selector rule)."""
    if (title is None) == (card_id is None):
        return _bad_param("Invalid Card Selector", "Provide exactly one of 'title' or 'card_id'.")
    return None


async def _run_instructions_op(
    *,
    tool: str,
    profile: str,
    project: str,
    op: Callable[[FlowApiClient], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """Shared plumbing for the instructions tools.

    Validates the project id, resolves the profile, serialises on the
    per-profile lock, opens a FlowApiClient session, and maps failures to the
    standard envelopes: ``ValueError`` (card selection / card invariants) →
    RFC 9457 bad-parameter, ``GFlowError`` → its problem details, anything
    else → 500.
    """
    if not project:
        return _bad_param(
            "Missing Project Id",
            "'project' is required — persistent "
            "instruction cards only exist on a real Flow project.",
        )
    if (proj_err := _validate_project(project)) is not None:
        return proj_err

    resolved = _resolve_and_validate_profile(profile)
    if isinstance(resolved, dict):
        return resolved

    settings = get_settings()
    profile_dir = settings.profile_subdir(resolved)
    log.info("mcp.tool.instructions", tool=tool, project=project, profile=resolved)
    try:
        async with (
            _profile_lock(resolved),
            FlowApiClient(profile_dir=profile_dir) as client,
        ):
            # ValueError is scoped to op() ONLY — brief.find (not-found /
            # ambiguous) and AgentInstruction invariants raise it with
            # user-facing messages built from the caller's own card data. A
            # ValueError from client session setup/teardown could embed
            # paths/URLs and must fall through to @_guarded's masked envelope
            # instead (council review of #473).
            try:
                return await op(client)
            except ValueError as exc:
                return _bad_param("Invalid Instructions Request", str(exc))
    except GFlowError as exc:
        log.error("mcp.tool.instructions_gflow_error", tool=tool, error=str(exc))
        return _error_payload(_gflow_error_dict(exc))
    except Exception as exc:
        log.exception("mcp.tool.instructions_unexpected_error", tool=tool, exc_info=exc)
        return _error_payload(_masked_unexpected_dict(exc))


@server.tool(
    name="gflow_instructions_list",
    description=(
        "List a Flow project's persistent Agent-Mode instruction cards "
        "(reads the live server brief). Credits-free."
    ),
)
@_guarded
async def gflow_instructions_list(
    project: str,
    profile: str = _DEFAULT_PROFILE,
) -> dict[str, Any]:
    """List the instruction cards on the project's brief.

    Args:
        project: Flow project id (required — briefs are project-scoped).
        profile: gflow-cli profile name; 'default' auto-resolves like the CLI.

    Returns:
        Dict with 'status', 'project_id', 'enabled' (brief master switch) and
        'cards' (id/title/enabled/text/image_media_ids/character_ids each).
    """

    async def _op(client: FlowApiClient) -> dict[str, Any]:
        with free_read():
            brief = await client.get_agent_info(project)
        return _ok_payload(
            project,
            enabled=brief.enabled,
            cards=[c.as_card() for c in brief.cards],
        )

    return await _run_instructions_op(
        tool="gflow_instructions_list", profile=profile, project=project, op=_op
    )


@server.tool(
    name="gflow_instructions_add",
    description=(
        "Add a persistent instruction card to a Flow project's Agent-Mode brief "
        "(credits-free). Each ref is classified automatically: local image path "
        "→ uploaded as an image reference; asset UUID → image reference; "
        "anything else → character id/name."
    ),
)
@_guarded
async def gflow_instructions_add(
    project: str,
    title: str,
    text: str,
    refs: list[str] | None = None,
    enabled: bool = True,
    profile: str = _DEFAULT_PROFILE,
) -> dict[str, Any]:
    """Add an instruction card to the project's brief.

    Args:
        project: Flow project id (required).
        title: Human-readable card label (used for later selection by title).
        text: Guideline text the agent folds into every generation.
        refs: Optional references — local image paths, asset UUIDs, or
            character ids/names (classified automatically, like CLI --ref).
        enabled: Create the card enabled (default) or disabled.
        profile: gflow-cli profile name.

    Returns:
        Dict with 'status', 'project_id', and the created 'card'.
    """

    async def _op(client: FlowApiClient) -> dict[str, Any]:
        brief = await client.get_agent_info(project)
        image_ids, char_ids = await classify_refs(client, project, tuple(refs or ()))
        card = AgentInstruction(
            text=text,
            enabled=enabled,
            image_media_ids=tuple(image_ids),
            character_ids=tuple(char_ids),
            title=title,
        )
        # Send the FULL card set (existing + new): patch_agent_info REPLACES the
        # brief's cards, and existing cards keep their ids via read-modify-write.
        await client.patch_agent_info(project, enabled=True, cards=(*brief.cards, card))
        return _ok_payload(project, card=card.as_card())

    return await _run_instructions_op(
        tool="gflow_instructions_add", profile=profile, project=project, op=_op
    )


@server.tool(
    name="gflow_instructions_set_enabled",
    description=(
        "Enable or disable one instruction card on a Flow project's brief, "
        "selected by title or card id (exactly one). Credits-free."
    ),
)
@_guarded
async def gflow_instructions_set_enabled(
    project: str,
    enabled: bool,
    title: str | None = None,
    card_id: str | None = None,
    profile: str = _DEFAULT_PROFILE,
) -> dict[str, Any]:
    """Flip one card's enabled flag (covers CLI `instructions enable`/`disable`).

    Args:
        project: Flow project id (required).
        enabled: True to enable the card, False to disable it.
        title: Select the card by title (case-insensitive, must be unambiguous).
        card_id: Select the card by its stable server id.
        profile: gflow-cli profile name.

    Returns:
        Dict with 'status', 'project_id', and the updated 'card'.
    """
    if (sel_err := _selector_error(title, card_id)) is not None:
        return sel_err

    async def _op(client: FlowApiClient) -> dict[str, Any]:
        brief = await client.get_agent_info(project)
        card = brief.find(title=title) if card_id is None else brief.find(card_id=card_id)
        # Replace the target in place (preserving its id) and PATCH the FULL set.
        # cast: replace() loses the concrete type for Sonar S5655 (see sonar-dataclasses-replace).
        updated = cast("AgentInstruction", replace(card, enabled=enabled))  # pyright: ignore[reportUnnecessaryCast]
        new_cards = tuple(updated if c is card else c for c in brief.cards)
        await client.patch_agent_info(project, enabled=True, cards=new_cards)
        return _ok_payload(project, card=updated.as_card())

    return await _run_instructions_op(
        tool="gflow_instructions_set_enabled", profile=profile, project=project, op=_op
    )


@server.tool(
    name="gflow_instructions_rm",
    description=(
        "Remove one instruction card from a Flow project's brief, selected by "
        "title or card id (exactly one). Credits-free."
    ),
)
@_guarded
async def gflow_instructions_rm(
    project: str,
    title: str | None = None,
    card_id: str | None = None,
    profile: str = _DEFAULT_PROFILE,
) -> dict[str, Any]:
    """Remove the selected card from the project's brief.

    Args:
        project: Flow project id (required).
        title: Select the card by title (case-insensitive, must be unambiguous).
        card_id: Select the card by its stable server id.
        profile: gflow-cli profile name.

    Returns:
        Dict with 'status', 'project_id', and the removed 'card'.
    """
    if (sel_err := _selector_error(title, card_id)) is not None:
        return sel_err

    async def _op(client: FlowApiClient) -> dict[str, Any]:
        brief = await client.get_agent_info(project)
        card = brief.find(title=title) if card_id is None else brief.find(card_id=card_id)
        # Drop the target; send the remaining set (possibly empty -> clears it).
        new_cards = tuple(c for c in brief.cards if c is not card)
        await client.patch_agent_info(project, enabled=True, cards=new_cards)
        return _ok_payload(project, card=card.as_card())

    return await _run_instructions_op(
        tool="gflow_instructions_rm", profile=profile, project=project, op=_op
    )


@server.tool(
    name="gflow_instructions_toggle_mode",
    description=(
        "Turn a Flow project's brief master switch on or off. When off, NO "
        "cards apply even if individually enabled. Cards are left untouched. "
        "Credits-free."
    ),
)
@_guarded
async def gflow_instructions_toggle_mode(
    project: str,
    enabled: bool,
    profile: str = _DEFAULT_PROFILE,
) -> dict[str, Any]:
    """Toggle the brief-level master switch (CLI `instructions toggle-mode`).

    Args:
        project: Flow project id (required).
        enabled: True for --on, False for --off.
        profile: gflow-cli profile name.

    Returns:
        Dict with 'status', 'project_id', and 'agent_mode_enabled'.
    """

    async def _op(client: FlowApiClient) -> dict[str, Any]:
        # Master switch only — cards are left untouched (no cards= mask sent).
        await client.patch_agent_info(project, enabled=enabled)
        return _ok_payload(project, agent_mode_enabled=enabled)

    return await _run_instructions_op(
        tool="gflow_instructions_toggle_mode", profile=profile, project=project, op=_op
    )


@server.tool(
    name="gflow_instructions_apply",
    description=(
        "Declaratively FULL-SYNC a Flow project's brief: REPLACES all existing "
        "instruction cards with the given set (destructive — cards not listed "
        "are removed). Each card is {'title', 'text', 'ref': [...], 'enabled'}. "
        "Credits-free."
    ),
)
@_guarded
async def gflow_instructions_apply(
    project: str,
    cards: list[dict[str, Any]],
    profile: str = _DEFAULT_PROFILE,
) -> dict[str, Any]:
    """Full-sync the project's brief from a declarative card list.

    Args:
        project: Flow project id (required).
        cards: Declarative card entries; each is a dict with 'title' (str),
            'text' (str), optional 'ref' (list of image paths / asset UUIDs /
            character ids) and optional 'enabled' (bool, default True).
            This is the same entry shape as the CLI `instructions apply` file.
        profile: gflow-cli profile name.

    Returns:
        Dict with 'status', 'project_id', and the applied 'cards'.
    """

    async def _op(client: FlowApiClient) -> dict[str, Any]:
        require_labs_instructions(client, route="agentInfo")  # before the uploads (#1812)
        built: list[AgentInstruction] = []
        for entry in cards:
            raw_refs = entry.get("ref", [])
            if not isinstance(raw_refs, list):
                msg = "each card's 'ref' must be a list of strings."
                raise ValueError(msg)
            refs = tuple(str(r) for r in cast("list[Any]", raw_refs))
            image_ids, char_ids = await classify_refs(client, project, refs)
            built.append(
                AgentInstruction(
                    text=str(entry.get("text", "")),
                    enabled=bool(entry.get("enabled", True)),
                    image_media_ids=tuple(image_ids),
                    character_ids=tuple(char_ids),
                    title=str(entry.get("title", "")),
                )
            )
        # Full replace: the given list is the declarative source of truth.
        await client.patch_agent_info(project, enabled=True, cards=tuple(built))
        return _ok_payload(project, cards=[c.as_card() for c in built])

    return await _run_instructions_op(
        tool="gflow_instructions_apply", profile=profile, project=project, op=_op
    )


# Re-export Path so tests that import it directly still work
__all__ = [
    "gflow_generate_image",
    "gflow_generate_video",
    "gflow_list_tools",
    "gflow_list_models",
    "gflow_list_projects",
    "gflow_usage_stats",
    "gflow_download_media",
    "gflow_upscale_image",
    "gflow_upscale_video",
    "gflow_auth_status",
    "gflow_instructions_list",
    "gflow_instructions_add",
    "gflow_instructions_set_enabled",
    "gflow_instructions_rm",
    "gflow_instructions_toggle_mode",
    "gflow_instructions_apply",
    "_TokenBucket",
    "_adapt_tools",
    "_format_mcp_error",
    "_gflow_error_dict",
    "_run_generation_task",
]
from gflow_cli.mcp.video_assembly import gflow_video_assemble  # noqa: E402, F401  # pyright: ignore[reportUnusedImport]
