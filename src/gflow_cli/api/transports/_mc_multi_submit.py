"""Multi-record status watch, finisher, and unified video submit observer (#1948)."""

# pyright: reportPrivateUsage=false
from __future__ import annotations

import asyncio
import contextlib
import inspect
import time
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import structlog

from gflow_cli.api.submit_policy import CLIP_RECOVER_HINT, mark_possibly_billed
from gflow_cli.api.submit_policy import add_detail as _add_detail
from gflow_cli.api.submit_policy import note_finished as _note_finished
from gflow_cli.api.transports import _mc_submit_observe as _obs
from gflow_cli.api.transports._mc_clip_by_prompt import _ClipByPrompt
from gflow_cli.api.transports._mc_common import (
    BATCHEXECUTE_GLOB,
    DIRECT_COMMAND_CHANNEL_FRAGMENT,
    DIRECT_COMMAND_SUBMIT_RPC,
    LISTING_RPC,
    MIGRATED_PROJECT_URL,
    MODEL_KEY,
    STATUS_RPCS,
    SUBMIT_BUTTON,
    SUBMIT_ENABLE_BUDGET_S,
    SUBMIT_REPLY_BUDGET_S,
    SUBMIT_RPCS,
    _at,
    _frames,
    _ligature,
    _outcome_unknown,
    _submit_body_problem,
    batch_rpcids,
    body_rpcid,
    body_without_prompt,
    request_body,
)
from gflow_cli.api.transports._mc_refusal import _submit_refusal
from gflow_cli.api.transports.batchexecute import (
    STATUS_RUNNING,
    GenerationRecord,
    generation_record,
    generation_records,
    generation_records_carrying,
    parse_frames,
)
from gflow_cli.api.video import VideoResult, VideoStarted, VideoStatus
from gflow_cli.errors import (
    FlowHostMigratedError,
    GFlowError,
    TransportTimeoutError,
    WafRejectionError,
    WireFormatError,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Collection, Sequence
    from pathlib import Path

    from playwright.async_api import Page

    from gflow_cli.api.transports._mc_submit_observe import SubmitObserveMixin
    from gflow_cli.api.transports.migrated_composer import ClipSaver, MigratedComposer
    from gflow_cli.api.video import VideoStartedCallback

log = structlog.get_logger(__name__)

_PARTIAL_SUBMIT_GRACE_S = 5.0
_ADOPT_ORDER_BASE = 1_000_000_000
ABORTED_NOTE = "aborted before it left the browser, so Flow billed nothing"


async def _abort_refused(
    route: Any,
    route_error: asyncio.Future[Any],
    refusal: GFlowError,
    pending_aborts: list[GFlowError],
    aborts_settled: asyncio.Event,
) -> None:
    """Record ``refusal`` BEFORE awaiting ``route.abort()`` (#1529): a reply budget
    running out during that round trip reads the refusal, not 'outcome unknown'. If the
    abort fails (or is still unconfirmed when the run exits), mark it
    unconfirmed so it stops saying 'unbilled'."""
    if not route_error.done():
        route_error.set_result(refusal)
    pending_aborts.append(refusal)
    aborts_settled.clear()
    try:
        await route.abort()
    except Exception:
        _obs._unconfirmed(route_error)
        raise
    finally:
        if refusal in pending_aborts:
            pending_aborts.remove(refusal)
        if not pending_aborts:
            aborts_settled.set()


async def _aborted_by_check(  # noqa: PLR0913
    route: Any,
    request_check: Callable[[str, str], GFlowError | None] | None,
    rpcid: str | None,
    body: str,
    route_error: asyncio.Future[GFlowError],
    pending_aborts: list[GFlowError],
    aborts_settled: asyncio.Event,
    *,
    on_aborted: Callable[[], None] | None = None,
) -> bool:
    """Abort a request ``request_check`` refuses, in the browser, and record it unsent."""
    verdict = request_check(rpcid, body) if request_check and rpcid else None
    if verdict is None:
        return False
    if on_aborted is not None:
        on_aborted()
    verdict.charged = "no"
    if not isinstance(verdict, FlowHostMigratedError):
        verdict.next_action, verdict.retryable = "retry", True
    await _abort_refused(route, route_error, verdict, pending_aborts, aborts_settled)
    if verdict.charged == "no":
        _add_detail(verdict, ABORTED_NOTE)
    log.warning("migrated.request_refused_before_send", rpc=rpcid)
    return True


def _submits_in(url: str, body: str, rpcs: Sequence[str]) -> list[str]:
    """Every rpc of ``rpcs`` carried in ``rpcids=`` entries or ``f.req`` frames."""
    return [r for r in _sent_rpcids(url, body) if r in rpcs]


def _sent_rpcids(url: str, body: str) -> list[str]:
    sent = dict.fromkeys([*batch_rpcids(_obs.url_rpcids(url), body), body_rpcid(body) or ""])
    return [r for r in sent if r]


@dataclass
class _RpcLog:
    """What a video submit wait saw, for the message of a timeout (#639, #1990)."""

    needles: tuple[str | None, ...]
    prompt: str | None
    seen: set[str] = field(default_factory=set[str])
    carriers: dict[str, set[str]] = field(default_factory=dict[str, set[str]])

    def note_unwatched(self, body: str, submit_rpcs: Collection[str]) -> None:
        for frame in _frames(body):
            rpcid, inner = str(_at(frame, 0)), str(_at(frame, 1))
            held = {"upload"} if any(n and n in inner for n in self.needles) else set[str]()
            if MODEL_KEY.search(body_without_prompt(inner, self.prompt)):
                held.add("model key")
            if held and rpcid not in STATUS_RPCS and rpcid not in submit_rpcs:
                self.carriers.setdefault(rpcid, set()).update(held)

    def describe(self) -> str:
        seen = ", ".join(sorted(self.seen)) or "none"
        if not self.carriers:
            return seen
        held = ", ".join(f"{r} ({' + '.join(sorted(h))})" for r, h in sorted(self.carriers.items()))
        return f"{seen}; unwatched rpcs carrying this run: {held}"


def _first_problem(
    submits: Sequence[str], problem_of: Callable[[str], str | None], *, default: str | None
) -> tuple[str | None, str | None]:
    """``(problem, rpcid)`` of the first submit frame ``problem_of`` refuses."""
    for rpcid in submits:
        if problem := problem_of(rpcid):
            return problem, rpcid
    return None, default


def _strip_listing_url(rec: GenerationRecord) -> GenerationRecord:
    """The listing URL is unsigned (302); drop it so download fetches the signed route."""
    return replace(rec, video_url=None)  # NOSONAR(S5886) - replace() keeps the type


@dataclass
class _WatchEntry:
    initial: GenerationRecord
    latest: GenerationRecord
    order_key: tuple[int, int, int]
    terminal: asyncio.Future[GenerationRecord]
    done_no_url: asyncio.Future[GenerationRecord]

    @property
    def workflow_id(self) -> str:
        return self.initial.workflow_id

    @property
    def media_id(self) -> str:
        return self.initial.media_id

    @property
    def settled(self) -> bool:
        return self.terminal.done() or self.done_no_url.done()

    def settle(self, rec: GenerationRecord) -> None:
        if rec.is_failed or (rec.is_done and rec.video_url):
            if not self.terminal.done():
                self.terminal.set_result(rec)
        elif rec.is_done and not self.done_no_url.done():
            self.done_no_url.set_result(rec)

    def settle_from_listing(self, rec: GenerationRecord) -> None:
        if not self.terminal.done():
            self.terminal.set_result(_strip_listing_url(rec))

    def update(self, rec: GenerationRecord, *, from_listing: bool = False) -> None:
        if rec.status is not None and (not from_listing or rec.is_done or rec.is_failed):
            self.latest = rec
        if from_listing and (rec.is_done or rec.is_failed):
            self.settle_from_listing(rec)
        else:
            self.settle(rec)


def _empty_entries() -> list[_WatchEntry]:
    return []


def _empty_wf_map() -> dict[str, _WatchEntry]:
    return {}


@dataclass
class _MultiStatusWatch:
    """Tracks post-submit polls concurrently across N workflow ids in submit order."""

    loop: asyncio.AbstractEventLoop
    ordered: list[_WatchEntry] = field(default_factory=_empty_entries)
    by_wf: dict[str, _WatchEntry] = field(default_factory=_empty_wf_map)
    status_lost: asyncio.Event = field(default_factory=asyncio.Event)
    seen: asyncio.Event = field(default_factory=asyncio.Event)
    all_settled_event: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def all_settled(self) -> bool:
        return bool(self.ordered) and all(entry.settled for entry in self.ordered)

    def _sync_settled_event(self) -> None:
        if self.all_settled:
            self.all_settled_event.set()
        else:
            self.all_settled_event.clear()

    def register(
        self,
        records: Sequence[GenerationRecord],
        *,
        from_listing: bool = False,
        order_base: tuple[int, int] = (0, 0),
    ) -> list[GenerationRecord]:
        added: list[GenerationRecord] = []
        for idx, rec in enumerate(records):
            entry = self.by_wf.get(rec.workflow_id)
            if entry is None:
                entry = _WatchEntry(
                    initial=rec,
                    latest=rec,
                    order_key=(*order_base, idx),
                    terminal=self.loop.create_future(),
                    done_no_url=self.loop.create_future(),
                )
                self.ordered.append(entry)
                self.ordered.sort(key=lambda e: e.order_key)
                self.by_wf[rec.workflow_id] = entry
                added.append(rec)
            entry.update(rec, from_listing=from_listing)
        self._sync_settled_event()
        return added

    def note_unreadable(self, rpcid: str | None) -> None:
        if rpcid in STATUS_RPCS and self.by_wf and not self.all_settled:
            self.status_lost.set()
            self.seen.set()

    def note_frame(self, rid: str, payload: Any) -> None:
        try:
            recs = generation_records(rid, payload)
        except WireFormatError:
            return
        matched = False
        for rec in recs:
            entry = self.by_wf.get(rec.workflow_id)
            if entry is None:
                continue
            matched = True
            log.info(
                "migrated.status",
                rpc=rid,
                workflow_id=rec.workflow_id,
                status=rec.status,
                bytes=rec.size_bytes,
            )
            entry.update(rec)
        if matched:
            self.seen.set()
            self._sync_settled_event()

    def settle_from_listing(self, listing: Any) -> bool:
        try:
            recs = generation_records(LISTING_RPC, listing)
        except WireFormatError:
            return False
        settled_any = False
        for rec in recs:
            entry = self.by_wf.get(rec.workflow_id)
            if entry is None or entry.settled:
                continue
            if rec.is_done or rec.is_failed:
                log.info(
                    "migrated.status",
                    rpc=LISTING_RPC,
                    workflow_id=rec.workflow_id,
                    status=rec.status,
                    bytes=rec.size_bytes,
                )
                entry.update(rec, from_listing=True)
                settled_any = True
        self._sync_settled_event()
        return settled_any

    async def wait_until(self, event: asyncio.Event, until: float) -> None:
        left_s = until - time.monotonic()
        if self.all_settled or left_s <= 0:
            return
        ev_task = asyncio.create_task(event.wait())
        settled_task = asyncio.create_task(self.all_settled_event.wait())
        try:
            await asyncio.wait(
                {ev_task, settled_task},
                timeout=left_s,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            ev_task.cancel()
            settled_task.cancel()

    async def went_quiet(self, window_s: float, deadline: float) -> bool:
        while not self.all_settled and time.monotonic() < deadline:
            self.seen.clear()
            await self.wait_until(self.seen, min(time.monotonic() + window_s, deadline))
            if not self.seen.is_set():
                return not self.all_settled and time.monotonic() < deadline
        return False


@dataclass
class _MultiListingRecovery:
    composer: SubmitObserveMixin
    page: Page
    project_id: str | None
    status_watch: _MultiStatusWatch
    adopt_listing: Callable[[Any], None] | None = None
    needs_more: Callable[[], bool] | None = None
    reads: int = 0
    last_read: float = float("-inf")

    @property
    def can_read(self) -> bool:
        return bool(self.project_id) and self.reads < _obs.LISTING_REREADS_MAX

    async def read(self, budget_s: float) -> None:
        want_more = self.needs_more is not None and self.needs_more()
        if not self.can_read or (self.status_watch.all_settled and not want_more) or budget_s <= 0:
            return
        self.reads += 1
        self.last_read = time.monotonic()
        assert self.project_id is not None  # noqa: S101 - checked by can_read
        listing = await self.composer._read_listing(self.page, self.project_id, budget_s=budget_s)
        if listing is None:
            return
        if self.adopt_listing is not None:
            self.adopt_listing(listing)
        if not self.status_watch.all_settled:
            self.status_watch.settle_from_listing(listing)

    async def read_if_due(self, deadline: float) -> None:
        if self.reads >= _obs.LISTING_REREADS_MAX - 1:
            return
        due_in = _obs.LISTING_REREAD_INTERVAL_S - (time.monotonic() - self.last_read)
        await self.status_watch.wait_until(
            self.status_watch.seen, min(time.monotonic() + due_in, deadline)
        )
        if not self.status_watch.seen.is_set():
            await self.read(min(_obs.LISTING_READ_BUDGET_S, deadline - time.monotonic()))


async def _resolve_entry_record(entry: _WatchEntry, *, deadline: float) -> GenerationRecord | None:
    if entry.terminal.done():
        return entry.terminal.result()
    if entry.done_no_url.done():
        grace = min(_obs.RESULT_URL_GRACE_S, max(deadline - time.monotonic(), 0.01))
        try:
            return await asyncio.wait_for(entry.terminal, timeout=grace)
        except TimeoutError:
            log.info(
                "migrated.result_url_not_observed",
                workflow_id=entry.workflow_id,
                grace_s=grace,
            )
            return entry.done_no_url.result()
    return None


async def _drain_started_tasks(tasks: set[asyncio.Task[None]]) -> None:
    while tasks:
        batch = list(tasks)
        tasks.clear()
        results = await asyncio.gather(*batch, return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result


async def _follow_status_frames(
    watch: _MultiStatusWatch, listing: _MultiListingRecovery, deadline: float
) -> None:
    """Wait on status frames, reading the listing when they go quiet after being lost."""
    while not watch.all_settled and time.monotonic() < deadline:
        await watch.wait_until(watch.status_lost, deadline)
        if watch.status_lost.is_set() and await watch.went_quiet(_obs.RESULT_URL_GRACE_S, deadline):
            await listing.read_if_due(deadline)


async def _poll_until_settled(
    watch: _MultiStatusWatch,
    listing: _MultiListingRecovery,
    *,
    deadline: float,
    needs_more: Callable[[], bool] | None,
) -> None:
    """Poll status frames, then the project listing, until every clip settles or time runs out."""
    while True:
        await _follow_status_frames(watch, listing, deadline)
        if watch.all_settled and not (needs_more is not None and needs_more()):
            return
        before_count = len(watch.ordered)
        await listing.read(_obs.LISTING_READ_BUDGET_S)
        # Resume polling if listing recovery discovered new running variant(s) within budget.
        if (
            len(watch.ordered) > before_count
            and not watch.all_settled
            and time.monotonic() < deadline
        ):
            continue
        return


async def _final_records(watch: _MultiStatusWatch, *, deadline: float) -> list[GenerationRecord]:
    """One record per clip, in submit order; a clip still running keeps its latest status."""
    resolved = [await _resolve_entry_record(entry, deadline=deadline) for entry in watch.ordered]
    if not any(rec is not None for rec in resolved):
        wfs = ", ".join(entry.workflow_id for entry in watch.ordered)
        raise _outcome_unknown(
            f"migrated host: none of generations [{wfs}] reached terminal status "
            "within poll timeout"
        )
    finals: list[GenerationRecord] = []
    for entry, rec in zip(watch.ordered, resolved, strict=True):
        if rec is None:
            log.info(
                "migrated.variant_timeout_non_terminal",
                workflow_id=entry.workflow_id,
                media_id=entry.media_id,
                status=entry.latest.status,
            )
        finals.append(rec if rec is not None else entry.latest)
    return finals


async def _finish_multi_submitted(  # noqa: PLR0913
    composer: SubmitObserveMixin,
    page: Page,
    *,
    watch: _MultiStatusWatch,
    project_id: str | None,
    deadline: float,
    adopt_listing: Callable[[Any], None] | None = None,
    needs_more: Callable[[], bool] | None = None,
    pending_started: set[asyncio.Task[None]] | None = None,
) -> list[GenerationRecord]:
    resolved_project_id = project_id or watch.ordered[0].initial.project_id
    listing = _MultiListingRecovery(
        composer,
        page,
        resolved_project_id,
        watch,
        adopt_listing=adopt_listing,
        needs_more=needs_more,
    )
    await _poll_until_settled(watch, listing, deadline=deadline, needs_more=needs_more)
    if pending_started is not None:
        await _drain_started_tasks(pending_started)
    return await _final_records(watch, deadline=deadline)


@dataclass(frozen=True)
class SubmitConfig:
    composer: SubmitObserveMixin
    page: Page
    poll_timeout_s: float
    on_started: VideoStartedCallback | None
    project_id: str | None
    expect_media_id: str | None = None
    expect_end_media_id: str | None = None
    expect_reference_ids: tuple[str, ...] = ()
    submit_rpcs: tuple[str, ...] = SUBMIT_RPCS
    submit_selector: str | None = None
    request_check: Callable[[str, str], GFlowError | None] | None = None
    adopt_ids: tuple[str, ...] = ()
    adopt_prompt: str | None = None
    #: With ``adopt_prompt``: the workflow a clip-editor edit was submitted against (#2041).
    adopt_edit_of: str | None = None
    expect_prompt: str | None = None
    before_click: Callable[[], None] | None = None
    expected_count: int = 1
    entry_counter: Callable[[Sequence[str], str], int] | None = None
    multi: bool = False
    enable_budget_s: float = SUBMIT_ENABLE_BUDGET_S
    reply_budget_s: float = SUBMIT_REPLY_BUDGET_S
    # Parameterized so submit_and_observe keeps reading _mc_submit_observe._submit_body_problem
    # for tests patched against _mc_submit_observe (test_migrated_composer_contract.py).
    body_problem_fn: Callable[..., str | None] = _submit_body_problem


async def _await_started(coro: Awaitable[Any]) -> None:
    await coro


async def _fail_started(exc: Exception) -> None:
    raise exc


class VideoSubmitSession:
    """Unified request/response/route observer for single- and multi-clip video submits."""

    def __init__(self, cfg: SubmitConfig) -> None:
        self.cfg = cfg
        self.loop = asyncio.get_running_loop()
        self.route_error: asyncio.Future[GFlowError] = self.loop.create_future()
        self.pending_aborts: list[GFlowError] = []
        self._aborts_settled = asyncio.Event()
        self._aborts_settled.set()
        self.verdicts = _obs._VerdictTracker(guarded=True)
        self.submit_left = asyncio.Event()
        self.submit_refused = asyncio.Event()
        self.submit_requests: list[tuple[Any, str]] = []
        self.submit_key: dict[str, str] = {}
        self.request_order: dict[int, int] = {}
        self._next_post_seq = 0
        self.in_flight_submits: set[int] = set()
        self._in_flight_done = asyncio.Event()
        self._in_flight_done.set()
        self.clicked_at = 0.0
        self.lost: dict[str, str] = {}
        self.direct_command_seen = False
        self.agent_send_seen = False
        ids = (
            cfg.expect_media_id,
            cfg.expect_end_media_id,
            *cfg.expect_reference_ids,
            *cfg.adopt_ids,
        )
        self.rpc_log = _RpcLog(ids, cfg.adopt_prompt or cfg.expect_prompt)
        self.submitted: asyncio.Future[GenerationRecord] = self.loop.create_future()
        self.terminal: asyncio.Future[GenerationRecord] = self.loop.create_future()
        self.done_no_url: asyncio.Future[GenerationRecord] = self.loop.create_future()
        self.workflow: dict[str, str] = {}
        self.status_watch = _obs._StatusWatch(self.terminal, self.done_no_url, self.workflow)
        self.by_prompt: _ClipByPrompt | None = None
        self.candidate_seen: asyncio.Future[None] = self.loop.create_future()
        self.multi_watch = _MultiStatusWatch(self.loop)
        self.partial_seen: asyncio.Future[None] = self.loop.create_future()
        self.all_registered: asyncio.Future[list[GenerationRecord]] = self.loop.create_future()
        self.multi_refusal: asyncio.Future[Any] = self.loop.create_future()
        self.first_reply_error: GFlowError | None = None
        self.started_tasks: set[asyncio.Task[None]] = set()
        self.adopt_seq = 0

    def _assign_order(self, request: Any) -> int:
        key = id(request)
        if key not in self.request_order:
            self.request_order[key] = self._next_post_seq
            self._next_post_seq += 1
        return self.request_order[key]

    def on_request(self, request: Any) -> None:
        url = str(getattr(request, "url", ""))
        if "batchexecute" not in url:
            if (
                DIRECT_COMMAND_SUBMIT_RPC in self.cfg.submit_rpcs
                and DIRECT_COMMAND_CHANNEL_FRAGMENT in url
                and str(getattr(request, "method", "POST")).upper() != "GET"
            ):
                self.direct_command_seen = True
                self.agent_send_seen = True
                self.submit_left.set()
            return
        body = request_body(request)
        rpcids = _sent_rpcids(url, body)
        self.rpc_log.seen.update(rpcids)
        if not rpcids:
            return
        submits = _submits_in(url, body, self.cfg.submit_rpcs)
        if self.cfg.request_check is not None:
            for candidate in dict.fromkeys([*submits, *rpcids]):
                verdict = self.cfg.request_check(candidate, body)
                if verdict is not None:
                    self.verdicts.record(request, verdict)
                    return
        self.rpc_log.note_unwatched(body, self.cfg.submit_rpcs)
        if submits:
            if DIRECT_COMMAND_SUBMIT_RPC in submits:
                self.direct_command_seen = True
            self._record_submits(request, body, submits)

    def _record_submits(self, request: Any, body: str, submits: Sequence[str]) -> None:
        self._assign_order(request)
        for rpcid in submits:
            self.submit_requests.append((request, rpcid))
        if key := MODEL_KEY.search(body_without_prompt(body, self.cfg.adopt_prompt)):
            self.submit_key["key"] = key.group(0)
        try:
            problem, bad_rpc = _first_problem(
                submits,
                lambda sub: self.cfg.body_problem_fn(
                    sub,
                    body,
                    expect_media_id=self.cfg.expect_media_id,
                    expect_end_media_id=self.cfg.expect_end_media_id,
                    expect_reference_ids=self.cfg.expect_reference_ids,
                    prompt=self.cfg.expect_prompt,
                ),
                default=submits[0],
            )
        except Exception:  # noqa: BLE001
            return
        if problem is not None:
            err = WireFormatError(detail=problem, route=f"batchexecute:{bad_rpc}")
            self.verdicts.record(request, err)

    def _check_one_submit(self, submits: Sequence[str], body: str) -> tuple[str | None, str | None]:
        """A multi-clip run lets one submit out, carrying every clip (#1948)."""
        if not submits or not self.cfg.multi or self.cfg.entry_counter is None:
            return None, None
        billed = [rpc for rpc in submits if rpc != DIRECT_COMMAND_SUBMIT_RPC]
        if not billed:
            return None, None
        n = self.cfg.entry_counter(billed, body)
        if n != self.cfg.expected_count:
            problem = (
                f"migrated host: {billed[0]} submit carries {n} entries; --count "
                f"{self.cfg.expected_count} needs all of them in one submit — refused"
            )
        elif self.submit_left.is_set() or self.submit_refused.is_set():
            problem = (
                f"migrated host: a {billed[0]} submit of this run was already sent or "
                "refused — refused"
            )
        else:
            return None, None
        return problem, billed[0]

    # The guard judges a submit BEFORE it leaves the browser (#1178): on_request only sees one
    # already on its way to Flow, which bills it. On a guarded run on_request therefore only
    # records: ending the wait there would unroute the guard before it aborts (#1320, #1518).
    async def guard(self, route: Any, request: Any) -> None:
        url = str(getattr(request, "url", ""))
        submits = _submits_in(url, "", self.cfg.submit_rpcs)
        rpcid: str | None = submits[0] if submits else None

        def refused_here() -> None:
            self.verdicts.judged(request, aborted=True)
            if submits:
                self.submit_refused.set()

        try:
            body = request_body(request)
            submits = _submits_in(url, body, self.cfg.submit_rpcs)
            rpcids = _sent_rpcids(url, body)
            for candidate in dict.fromkeys([*submits, *rpcids]):
                if await _aborted_by_check(
                    route,
                    self.cfg.request_check,
                    candidate,
                    body,
                    self.route_error,
                    self.pending_aborts,
                    self._aborts_settled,
                    on_aborted=refused_here,
                ):
                    return
            problem, rpcid = _first_problem(
                submits,
                lambda sub: self.cfg.body_problem_fn(
                    sub,
                    body,
                    expect_media_id=self.cfg.expect_media_id,
                    expect_end_media_id=self.cfg.expect_end_media_id,
                    expect_reference_ids=self.cfg.expect_reference_ids,
                    prompt=self.cfg.expect_prompt,
                ),
                default=rpcid,
            )
            if problem is None:
                count_problem, bad_rpc = self._check_one_submit(submits, body)
                if count_problem is not None:
                    problem, rpcid = count_problem, bad_rpc
        except Exception as exc:  # noqa: BLE001
            problem = (
                f"migrated host: the {rpcid} submit could not be checked ({type(exc).__name__})"
                if submits
                else None
            )
        await self._finish_guard(route, request, submits, rpcid, problem, refused_here)

    async def _finish_guard(  # noqa: PLR0913
        self,
        route: Any,
        request: Any,
        submits: Sequence[str],
        rpcid: str | None,
        problem: str | None,
        refused_here: Callable[[], None],
    ) -> None:
        if problem is None:
            self.verdicts.judged(request, aborted=False)
            if submits:
                self._assign_order(request)
                self.in_flight_submits.add(id(request))
                self._in_flight_done.clear()
                self.submit_left.set()
            await route.fallback()
            return
        refused_here()
        await _abort_refused(
            route,
            self.route_error,
            _obs._aborted_before_send(problem, str(rpcid)),
            self.pending_aborts,
            self._aborts_settled,
        )
        log.warning("migrated.submit_refused_before_send", rpc=rpcid)

    def _adopt_single(self, rid: str, payload: Any) -> None:
        carrying = generation_records_carrying(rid, payload, self.cfg.adopt_ids)
        matches = {r.workflow_id: r for r in carrying}
        if len(matches) > 1:
            ids = ", ".join(sorted(r.media_id for r in matches.values()))
            log.warning("migrated.video_recovery_ambiguous", rpc=rid, media_ids=ids)
            self.submitted.set_exception(
                _outcome_unknown(
                    "migrated host: no usable submit reply and "
                    f"{len(matches)} clips carry this run's upload ({ids})"
                )
            )
        elif matches:
            (rec,) = matches.values()
            self._accept_single(rid, rec)

    def _accept_single(self, rid: str, rec: GenerationRecord) -> None:
        self.workflow["id"] = rec.workflow_id
        log.info(
            "migrated.video_adopted_from_listing"
            if rid == LISTING_RPC
            else "migrated.video_adopted_from_status",
            rpc=rid,
            workflow_id=rec.workflow_id,
            media_id=rec.media_id,
            status=rec.status,
        )
        self.submitted.set_result(rec)
        if rid == LISTING_RPC and (rec.is_done or rec.is_failed):
            self.status_watch.settle_from_listing(rec)
        else:
            self.status_watch.settle(rec)

    def _note_poll(self, rid: str, payload: Any) -> None:
        assert self.by_prompt is not None  # noqa: S101
        refusal = self.by_prompt.note_poll(rid, payload)
        if refusal is not None:
            self.submitted.set_exception(refusal)
        elif not self.candidate_seen.done() and any(
            not rec.is_running for rec in self.by_prompt.candidates.values()
        ):
            self.candidate_seen.set_result(None)

    def _decide_by_prompt(self, listing: Any | None) -> None:
        assert self.by_prompt is not None  # noqa: S101
        try:
            self._accept_single(LISTING_RPC, self.by_prompt.decide(listing))
        except TransportTimeoutError as refusal:
            self.submitted.set_exception(refusal)

    def _adopt_many(self, rid: str, payload: Any) -> list[GenerationRecord]:
        carrying = generation_records_carrying(rid, payload, self.cfg.adopt_ids)
        return list({r.workflow_id: r for r in carrying}.values())

    def _accept_multi_records(
        self,
        rid: str,
        recs: Sequence[GenerationRecord],
        *,
        order_base: tuple[int, int],
        from_listing: bool,
    ) -> None:
        added = self.multi_watch.register(recs, from_listing=from_listing, order_base=order_base)
        for rec in added:
            log.info(
                "migrated.submit_observed",
                rpc=rid,
                workflow_id=rec.workflow_id,
                media_id=rec.media_id,
                status=rec.status,
            )
            if self.cfg.on_started is not None:
                started = VideoStarted(
                    media_id=rec.media_id,
                    project_id=self.cfg.project_id or rec.project_id,
                    flow_operation_id=rec.workflow_id,
                    workflow_id=rec.workflow_id,
                )
                try:
                    maybe = self.cfg.on_started(started)
                # Raised at the drain, as an async callback's error is.
                except Exception as exc:  # noqa: BLE001
                    maybe = _fail_started(exc)
                if inspect.isawaitable(maybe):
                    self.started_tasks.add(asyncio.create_task(_await_started(maybe)))
        if not self.partial_seen.done() and self.multi_watch.ordered:
            self.partial_seen.set_result(None)
        if (
            len(self.multi_watch.ordered) >= self.cfg.expected_count
            and not self.all_registered.done()
        ):
            self.all_registered.set_result([e.initial for e in self.multi_watch.ordered])

    def _adopt_from_listing(self, listing: Any) -> None:
        if adopted := self._adopt_many(LISTING_RPC, listing):
            self.adopt_seq += 1
            self._accept_multi_records(
                LISTING_RPC,
                adopted,
                order_base=(_ADOPT_ORDER_BASE + self.adopt_seq, 0),
                from_listing=True,
            )

    def _mark_request_finished(self, sent: Any) -> None:
        if sent is not None:
            self.in_flight_submits.discard(id(sent))
        if not self.in_flight_submits:
            self._in_flight_done.set()
            if (
                self.cfg.multi
                and not self.multi_watch.ordered
                and not self.lost
                and self.first_reply_error is not None
                and not self.multi_refusal.done()
            ):
                self.multi_refusal.set_exception(self.first_reply_error)

    async def on_response(self, response: Any) -> None:
        url = str(getattr(response, "url", ""))
        if "batchexecute" not in url:
            return
        rpcids = _obs.url_rpcids(url)
        self.rpc_log.seen.update(rpcids)
        sent = getattr(response, "request", None)
        tracked_sub = next((r for q, r in self.submit_requests if q is sent), None)
        if (
            rpcids
            and tracked_sub is None
            and {*self.cfg.submit_rpcs, *STATUS_RPCS}.isdisjoint(rpcids)
        ):
            self._mark_request_finished(sent)
            return
        try:
            text = await response.text()
        except Exception:  # noqa: BLE001
            self._note_unreadable(rpcids, tracked_sub)
            self._mark_request_finished(sent)
            return
        self._handle_response_text(text, sent=sent)
        self._mark_request_finished(sent)

    # #1009/#1010: Chrome can drop a reply body. On the submit reply that loses the workflow id,
    # so no status reply can settle the run either. The run then follows the clip by the media
    # ids it uploaded (adopt_ids, #1112: each upload is a run-unique copy) or, when nothing was
    # uploaded, by its prompt (adopt_prompt, #1141: t2v, one clip; adopt_edit_of, #2041: an
    # existing clip's edit). Never a second submit.
    def _note_unreadable(self, rpcids: Sequence[str], tracked_sub: str | None) -> None:
        sub = next((r for r in rpcids if r in self.cfg.submit_rpcs), tracked_sub)
        status_rpc = next((r for r in rpcids if r in STATUS_RPCS), None)
        if not self.cfg.multi:
            self._note_single_unreadable(sub, status_rpc)
            return
        self.multi_watch.note_unreadable(status_rpc)
        if sub is None or len(self.multi_watch.ordered) >= self.cfg.expected_count:
            return
        if self.cfg.adopt_ids:
            self.lost["rpc"] = sub
            log.warning(
                "migrated.video_submit_reply_lost",
                rpc=sub,
                acknowledged=len(self.multi_watch.ordered),
                note="submit reply lost; following clips carrying run upload",
            )
            return
        if self.multi_watch.ordered:
            log.warning(
                "migrated.video_submit_sibling_reply_lost",
                rpc=sub,
                acknowledged=len(self.multi_watch.ordered),
            )
        if self.first_reply_error is None:
            self.first_reply_error = _outcome_unknown(
                f"migrated host: the {sub} submit reply arrived but its body was unreadable"
            )

    def _note_single_unreadable(self, sub: str | None, status_rpc: str | None) -> None:
        self.status_watch.note_unreadable(status_rpc)
        if sub is None or self.submitted.done():
            return
        source = self.cfg.adopt_edit_of
        if (
            self.cfg.adopt_prompt is not None
            and self.cfg.project_id
            and (source is not None or "key" in self.submit_key)
        ):
            self.by_prompt = _ClipByPrompt(
                self.cfg.project_id,
                self.cfg.adopt_prompt,
                self.submit_key.get("key", ""),
                self.clicked_at,
                source_workflow_id=source,
            )
        if self.cfg.adopt_ids or self.by_prompt is not None:
            self.lost["rpc"] = sub
            log.warning(
                "migrated.video_submit_reply_lost",
                rpc=sub,
                note="submit reply lost; following the clip in the project, no re-submit",
            )
        else:
            self.submitted.set_exception(
                _outcome_unknown(
                    f"migrated host: the {sub} submit reply arrived but its body was unreadable"
                )
            )

    def _handle_response_text(self, text: str, *, sent: Any) -> None:
        refusal = _submit_refusal(text, self.cfg.submit_rpcs)
        if refusal is not None:
            if not self.cfg.multi:
                if not self.submitted.done():
                    self.submitted.set_exception(refusal)
                    return
            elif self.first_reply_error is None:
                self.first_reply_error = refusal
            # A refusal envelope has no payload: the frames below are other rpcs' answers.
        for frame_idx, (rid, payload) in enumerate(parse_frames(text)):
            self.rpc_log.seen.add(rid)
            if not self.cfg.multi:
                if not self._handle_single_frame(rid, payload):
                    return
            else:
                self._handle_multi_frame(rid, payload, sent=sent, frame_idx=frame_idx)

    def _handle_single_frame(self, rid: str, payload: Any) -> bool:
        if rid == DIRECT_COMMAND_SUBMIT_RPC and rid in self.cfg.submit_rpcs:
            self.direct_command_seen = True
            if payload is None:
                return True
        if rid in self.cfg.submit_rpcs and not self.submitted.done():
            try:
                rec = generation_record(rid, payload)
            except WireFormatError as exc:
                self.submitted.set_exception(exc)
                return False
            self.workflow["id"] = rec.workflow_id
            log.info(
                "migrated.submit_observed",
                rpc=rid,
                workflow_id=rec.workflow_id,
                media_id=rec.media_id,
                status=rec.status,
            )
            self.submitted.set_result(rec)
            self.status_watch.settle(rec)
        elif (
            rid in STATUS_RPCS
            and self._reply_missing()
            and not self.workflow
            and not self.submitted.done()
        ):
            if self.by_prompt is not None:
                self._note_poll(rid, payload)
            else:
                self._adopt_single(rid, payload)
        elif (
            rid in STATUS_RPCS or (rid == DIRECT_COMMAND_SUBMIT_RPC and rid in self.cfg.submit_rpcs)
        ) and self.workflow:
            self.status_watch.note_frame(rid, payload)
        return True

    def _reply_missing(self) -> bool:
        """The submit left but its reply may never come: lost, or an agent channel send. A
        ``bOKtO`` record fetch alone does not count: a classic page makes those too."""
        return bool(self.lost) or self.agent_send_seen

    def _can_adopt_more(self) -> bool:
        """A lost reply can still be recovered by id: fewer clips are known than were asked for."""
        return bool((self.lost or self.direct_command_seen) and self.cfg.adopt_ids) and (
            len(self.multi_watch.ordered) < self.cfg.expected_count
        )

    def _accept_submit_reply(self, rid: str, payload: Any, *, sent: Any, frame_idx: int) -> None:
        if rid == DIRECT_COMMAND_SUBMIT_RPC and payload is None:
            return
        try:
            recs = generation_records(rid, payload)
        except WireFormatError as exc:
            if self.first_reply_error is None:
                self.first_reply_error = exc
            return
        post_seq = self._assign_order(sent) if sent is not None else self._next_post_seq
        self._accept_multi_records(rid, recs, order_base=(post_seq, frame_idx), from_listing=False)

    def _handle_multi_frame(self, rid: str, payload: Any, *, sent: Any, frame_idx: int) -> None:
        if rid == DIRECT_COMMAND_SUBMIT_RPC and rid in self.cfg.submit_rpcs:
            self.direct_command_seen = True
        if rid in self.cfg.submit_rpcs and len(self.multi_watch.ordered) < self.cfg.expected_count:
            self._accept_submit_reply(rid, payload, sent=sent, frame_idx=frame_idx)
        elif (
            rid == DIRECT_COMMAND_SUBMIT_RPC
            and rid in self.cfg.submit_rpcs
            and self.multi_watch.by_wf
        ):
            self.multi_watch.note_frame(rid, payload)
        elif rid in STATUS_RPCS:
            if self._can_adopt_more() and (adopted := self._adopt_many(rid, payload)):
                self.adopt_seq += 1
                self._accept_multi_records(
                    rid,
                    adopted,
                    order_base=(_ADOPT_ORDER_BASE + self.adopt_seq, frame_idx),
                    from_listing=False,
                )
            if self.multi_watch.by_wf:
                self.multi_watch.note_frame(rid, payload)

    async def _finalize_pending_aborts(self) -> None:
        if not self.pending_aborts:
            return
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._aborts_settled.wait(), _obs.GUARD_JUDGE_WAIT_S)
        if self.pending_aborts:
            _obs._unconfirmed(self.route_error)

    async def _await_single(self, *, closed: _obs.Ended, deadline: float) -> GenerationRecord:
        composer = self.cfg.composer
        page = self.cfg.page
        budget = min(self.cfg.reply_budget_s, self.cfg.poll_timeout_s)
        await _obs._wait_for_outcome(
            {self.submitted, self.candidate_seen, closed},
            self.route_error,
            self.submit_left,
            budget,
            self.submit_refused,
        )
        if self.by_prompt is not None and self.by_prompt.candidates and not self.submitted.done():
            await _obs._wait_for_outcome(
                {self.submitted, self.candidate_seen, closed},
                self.route_error,
                self.submit_left,
                deadline - time.monotonic(),
                self.submit_refused,
            )
        refused = _obs._refused(self.route_error, self.submit_left)
        if (
            self._reply_missing()
            and not self.submitted.done()
            and not refused
            and self.cfg.project_id
        ):
            listing = await composer._read_listing(
                page,
                self.cfg.project_id,
                budget_s=max(0.0, min(_obs.LISTING_READ_BUDGET_S, deadline - time.monotonic())),
            )
            if self.by_prompt is not None and not self.submitted.done():
                self._decide_by_prompt(listing)
            elif listing is not None and not self.submitted.done():
                self._adopt_single(LISTING_RPC, listing)
        if self._reply_missing() and not self.submitted.done() and not refused:
            await _obs._wait_for_outcome(
                {self.submitted, closed},
                self.route_error,
                self.submit_left,
                deadline - time.monotonic(),
                self.submit_refused,
            )
        await self._finalize_pending_aborts()
        if self.lost and not self.submitted.done() and closed.done() and closed.result():
            # #2168, #2226: the body was lost after the composer's error row, or a refusal
            # read from the channel, was stored. The run may be billed, as when the watch sees
            # the loss first: wait again without it.
            # shortcut: the second pass reads the listing again, may end up to one reply
            # budget past the deadline, and does not see a page that closed before it;
            # pass those in if a late loss is ever measured.
            with _obs._closed_after_click(page) as unwatched:
                return await self._await_single(closed=unwatched, deadline=deadline)
        await _obs._raise_if_ended(
            self.route_error, self.verdicts, self.submit_left, closed, (self.submitted,)
        )
        self._raise_if_single_unsubmitted(budget)
        return self.submitted.result()

    def _raise_if_single_unsubmitted(self, budget: float) -> None:
        if self.submitted.done():
            return
        if self.lost:
            where = (
                MIGRATED_PROJECT_URL.format(project_id=self.cfg.project_id)
                if self.cfg.project_id
                else "Flow"
            )
            raise _outcome_unknown(
                f"migrated host: the {self.lost['rpc']} submit reply arrived but its body was "
                f"unreadable, and no status reply named a clip carrying this run's upload "
                f"within {self.cfg.poll_timeout_s:.0f}s; it may still finish in {where}"
            )
        raise _outcome_unknown(
            f"migrated host: no {'/'.join(self.cfg.submit_rpcs)} reply within "
            f"{self.cfg.poll_timeout_s if self.agent_send_seen else budget:.0f}s of clicking "
            f"submit (rpcs seen: {self.rpc_log.describe()})"
        )

    async def _finish_single(
        self, *, first: GenerationRecord, deadline: float
    ) -> list[GenerationRecord]:
        try:
            final = await _obs._finish_submitted(
                self.cfg.composer,
                self.cfg.page,
                first=first,
                project_id=self.cfg.project_id,
                on_started=self.cfg.on_started,
                status_watch=self.status_watch,
                deadline=deadline,
            )
        except Exception as exc:
            accepted = [first.media_id]
            await self._finalize_pending_aborts()
            await _obs._raise_if_refused(
                self.route_error,
                self.verdicts,
                self.submit_left,
                accepted=accepted,
                recover_hint=CLIP_RECOVER_HINT,
            )
            if isinstance(exc, GFlowError):
                _note_finished(exc, accepted, CLIP_RECOVER_HINT)
            raise
        await self._finalize_pending_aborts()
        await _obs._raise_if_refused(
            self.route_error,
            self.verdicts,
            self.submit_left,
            accepted=[final.media_id] if final.is_done else [],
            recover_hint=CLIP_RECOVER_HINT,
        )
        log.info(
            "migrated.result",
            status=final.status,
            done=final.is_done,
            url_host=urlsplit(final.video_url).hostname if final.video_url else None,
            bytes=final.size_bytes,
        )
        return [final]

    async def _await_partial_grace(self, *, closed: _obs.Ended, deadline: float) -> None:
        if (
            not self.partial_seen.done()
            or self.all_registered.done()
            or self.multi_refusal.done()
            or _obs._refused(self.route_error, self.submit_left)
        ):
            return
        grace = min(_PARTIAL_SUBMIT_GRACE_S, max(0.0, deadline - time.monotonic()))
        if grace > 0:
            await _obs._wait_for_outcome(
                {self.all_registered, self.multi_refusal, closed},
                self.route_error,
                self.submit_left,
                grace,
                self.submit_refused,
            )
        await self._await_in_flight_submits(closed=closed, deadline=deadline)

    async def _await_in_flight_submits(self, *, closed: _obs.Ended, deadline: float) -> None:
        if (
            not self.in_flight_submits
            or self.all_registered.done()
            or self.multi_refusal.done()
            or _obs._refused(self.route_error, self.submit_left)
        ):
            return
        wait_budget = min(self.cfg.reply_budget_s, max(0.0, deadline - time.monotonic()))
        if wait_budget <= 0:
            return
        drained = asyncio.create_task(self._in_flight_done.wait())
        try:
            await _obs._wait_for_outcome(
                {self.all_registered, self.multi_refusal, closed, drained},
                self.route_error,
                self.submit_left,
                wait_budget,
                self.submit_refused,
            )
        finally:
            drained.cancel()

    async def _await_multi(self, *, closed: _obs.Ended, deadline: float) -> list[GenerationRecord]:
        budget = min(self.cfg.reply_budget_s, max(0.0, deadline - time.monotonic()))
        await _obs._wait_for_outcome(
            {self.all_registered, self.partial_seen, self.multi_refusal, closed},
            self.route_error,
            self.submit_left,
            budget,
            self.submit_refused,
        )
        await self._await_partial_grace(closed=closed, deadline=deadline)
        await self._recover_lost_multi(closed=closed, deadline=deadline)
        await self._finalize_pending_aborts()
        await _obs._raise_if_ended(
            self.route_error,
            self.verdicts,
            self.submit_left,
            closed,
            (self.all_registered, self.partial_seen, self.multi_refusal),
        )
        self._raise_if_multi_unsubmitted(budget)
        await _drain_started_tasks(self.started_tasks)
        return [e.initial for e in self.multi_watch.ordered]

    async def _recover_lost_multi(self, *, closed: _obs.Ended, deadline: float) -> None:
        if (
            not (self.lost or self.direct_command_seen)
            or not self.cfg.adopt_ids
            or self.all_registered.done()
            or self.multi_refusal.done()
            or _obs._refused(self.route_error, self.submit_left)
        ):
            return
        if self.cfg.project_id:
            read_budget = max(0.0, min(_obs.LISTING_READ_BUDGET_S, deadline - time.monotonic()))
            if read_budget > 0:
                listing = await self.cfg.composer._read_listing(
                    self.cfg.page, self.cfg.project_id, budget_s=read_budget
                )
                if listing is not None and len(self.multi_watch.ordered) < self.cfg.expected_count:
                    self._adopt_from_listing(listing)
        if (
            (self.lost or self.direct_command_seen)
            and not self.multi_watch.ordered
            and not _obs._refused(self.route_error, self.submit_left)
        ):
            remaining = max(0.0, deadline - time.monotonic())
            if remaining > 0:
                await _obs._wait_for_outcome(
                    {self.all_registered, self.partial_seen, self.multi_refusal, closed},
                    self.route_error,
                    self.submit_left,
                    remaining,
                    self.submit_refused,
                )
                await self._await_partial_grace(closed=closed, deadline=deadline)

    def _raise_if_multi_unsubmitted(self, budget: float) -> None:
        if self.multi_watch.ordered:
            return
        if self.lost:
            where = (
                MIGRATED_PROJECT_URL.format(project_id=self.cfg.project_id)
                if self.cfg.project_id
                else "Flow"
            )
            raise _outcome_unknown(
                f"migrated host: the {self.lost['rpc']} submit reply arrived but its body was "
                f"unreadable, and no status reply named clips carrying this run's upload within "
                f"{self.cfg.poll_timeout_s:.0f}s; they may still finish in {where}"
            )
        if self.multi_refusal.done() and not self.multi_refusal.cancelled():
            self.multi_refusal.result()
        if self.first_reply_error is not None:
            raise self.first_reply_error
        raise _outcome_unknown(
            f"migrated host: no {'/'.join(self.cfg.submit_rpcs)} reply within "
            f"{budget:.0f}s of clicking submit (rpcs seen: {self.rpc_log.describe()})"
        )

    async def _finish_multi(self, *, deadline: float) -> list[GenerationRecord]:
        try:
            finals = await _finish_multi_submitted(
                self.cfg.composer,
                self.cfg.page,
                watch=self.multi_watch,
                project_id=self.cfg.project_id,
                deadline=deadline,
                adopt_listing=self._adopt_from_listing
                if ((self.lost or self.direct_command_seen) and self.cfg.adopt_ids)
                else None,
                needs_more=self._can_adopt_more,
                pending_started=self.started_tasks,
            )
        except Exception as exc:
            accepted = [e.media_id for e in self.multi_watch.ordered]
            await self._finalize_pending_aborts()
            await _obs._raise_if_refused(
                self.route_error,
                self.verdicts,
                self.submit_left,
                accepted=accepted,
                recover_hint=CLIP_RECOVER_HINT,
            )
            if isinstance(exc, GFlowError):
                _note_finished(exc, accepted, CLIP_RECOVER_HINT)
            raise
        await self._finalize_pending_aborts()
        await _obs._raise_if_refused(
            self.route_error,
            self.verdicts,
            self.submit_left,
            accepted=[r.media_id for r in finals if r.is_done],
            recover_hint=CLIP_RECOVER_HINT,
        )
        for rec in finals:
            log.info(
                "migrated.result",
                workflow_id=rec.workflow_id,
                media_id=rec.media_id,
                status=rec.status,
                done=rec.is_done,
                url_host=urlsplit(rec.video_url).hostname if rec.video_url else None,
                bytes=rec.size_bytes,
            )
        return finals

    def _consume_futures(self) -> None:
        for fut in (self.submitted, self.all_registered, self.multi_refusal):
            if fut.done() and not fut.cancelled():
                fut.exception()
        for task in self.started_tasks:
            if not task.done():
                task.cancel()
            elif not task.cancelled():
                task.exception()
        self.started_tasks.clear()

    async def run(self) -> list[GenerationRecord]:
        cfg = self.cfg
        page = cfg.page
        composer = cfg.composer
        page.on("request", self.on_request)
        page.on("response", self.on_response)
        try:
            await page.route(BATCHEXECUTE_GLOB, self.guard)
            submit = (
                page.locator(cfg.submit_selector).first
                if cfg.submit_selector
                else page.locator("button").filter(has=_ligature(page, "arrow_forward")).first
            )
            await composer._await_submit_enabled(
                page,
                submit,
                missing=(
                    "migrated host: the submit button "
                    f"({cfg.submit_selector or 'arrow_forward'}) is missing "
                    "after the prompt was typed (host=migrated)"
                ),
                disabled=(
                    "migrated host: the submit button "
                    f"({cfg.submit_selector or 'arrow_forward'}) stayed disabled for "
                    f"{cfg.enable_budget_s:.0f}s after the prompt was typed (host=migrated)"
                ),
            )
            deadline = time.monotonic() + cfg.poll_timeout_s
            self.clicked_at = time.time()
            if cfg.multi:
                with _obs._closed_after_click(page, cfg.before_click) as closed:
                    await composer._click(page, submit, named=SUBMIT_BUTTON, timeout=5000)
                    log.info("migrated.submit_clicked", expected_count=cfg.expected_count)
                    await self._await_multi(closed=closed, deadline=deadline)
                return await self._finish_multi(deadline=deadline)
            async with _obs._closed_or_composer_error(
                page, cfg.before_click, lambda: bool(self.lost)
            ) as closed:
                await composer._click(page, submit, named=SUBMIT_BUTTON, timeout=5000)
                log.info("migrated.submit_clicked")
                try:
                    first = await self._await_single(closed=closed, deadline=deadline)
                except TransportTimeoutError as exc:
                    # A lost reply hid it: no clip came, so what Flow stated is the outcome.
                    stated = closed.result() if closed.done() else None
                    if isinstance(stated, WafRejectionError):
                        raise stated from exc
                    raise
            return await self._finish_single(first=first, deadline=deadline)
        finally:
            self._consume_futures()
            page.remove_listener("response", self.on_response)
            page.remove_listener("request", self.on_request)
            try:
                await page.unroute(BATCHEXECUTE_GLOB, self.guard)
            except Exception as exc:  # noqa: BLE001
                log.debug("migrated.submit_unroute_failed", error=type(exc).__name__)


async def _finish_variant(  # noqa: PLR0913
    composer: MigratedComposer,
    page: Page,
    record: GenerationRecord,
    *,
    project_id: str,
    quoted_credits: int | None,
    save: ClipSaver,
    download: bool,
) -> tuple[VideoResult, Exception | None]:
    if not record.is_done:
        if record.is_failed:
            status = VideoStatus(
                media_id=record.media_id,
                status="MEDIA_GENERATION_STATUS_FAILED",
                error_message=record.failure_message,
            )
        else:
            wire_status = (
                "MEDIA_GENERATION_STATUS_ACTIVE"
                if record.status == STATUS_RUNNING
                else "MEDIA_GENERATION_STATUS_PENDING"
            )
            status = VideoStatus(
                media_id=record.media_id,
                status=wire_status,
                error_message=None,
            )
        return (
            VideoResult(
                status=status,
                local_path=None,
                project_id=record.project_id or project_id,
                flow_operation_id=record.workflow_id,
                workflow_id=record.workflow_id,
                quoted_credits=quoted_credits,
            ),
            None,
        )
    local_path: Path | None = None
    if download:
        try:
            local_path = await composer.download(page, record, save)
        except Exception as exc:  # noqa: BLE001 - aggregate partial download failures
            log.warning(
                "migrated.variant_download_failed",
                media_id=record.media_id,
                error=type(exc).__name__,
            )
            refusal = exc.refusal_reason if isinstance(exc, GFlowError) else None
            return (
                VideoResult(
                    status=VideoStatus(
                        media_id=record.media_id,
                        status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
                        error_message=None,
                    ),
                    local_path=None,
                    project_id=record.project_id or project_id,
                    flow_operation_id=record.workflow_id,
                    workflow_id=record.workflow_id,
                    quoted_credits=quoted_credits,
                    download_error=(
                        f"{type(exc).__name__}: download failed{f' ({refusal})' if refusal else ''}"
                    ),
                ),
                exc,
            )
    return (
        VideoResult(
            status=VideoStatus(
                media_id=record.media_id,
                status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
                error_message=None,
            ),
            local_path=local_path,
            project_id=record.project_id or project_id,
            flow_operation_id=record.workflow_id,
            workflow_id=record.workflow_id,
            quoted_credits=quoted_credits,
        ),
        None,
    )


async def finish_video_results(  # noqa: PLR0913
    composer: MigratedComposer,
    page: Page,
    records: Sequence[GenerationRecord],
    *,
    project_id: str,
    quoted_credits: int | None,
    save: ClipSaver,
    download: bool,
) -> VideoResult:
    """Build an aggregated :class:`VideoResult` across 1..N ``GenerationRecord`` outcomes."""
    results: list[VideoResult] = []
    download_errors: list[Exception] = []
    for record in records:
        item, dl_exc = await _finish_variant(
            composer,
            page,
            record,
            project_id=project_id,
            quoted_credits=quoted_credits,
            save=save,
            download=download,
        )
        results.append(item)
        if dl_exc is not None:
            download_errors.append(dl_exc)
    delivered = any(r.status.succeeded and r.download_error is None for r in results)
    # A raised error would drop the id of a clip still rendering, so that run returns instead.
    settled = all(r.is_done or r.is_failed for r in records)
    if download_errors and not delivered and settled:
        exc = download_errors[0]
        completed = [r.media_id for r in records if r.is_done]
        if quoted_credits is not None:
            setattr(exc, "quoted_credits", quoted_credits)  # noqa: B010
        setattr(exc, "completed_media_ids", completed)  # noqa: B010
        if completed and isinstance(exc, GFlowError):
            mark_possibly_billed(exc)
        raise exc
    primary = next(
        (r for r in results if r.status.succeeded and r.download_error is None),
        results[0],
    )
    return replace(primary, variants=tuple(results))  # NOSONAR(S5886) - replace() keeps the type
