"""Multi-record submit and poll observer for ``gflow video edit --count 2-4``."""

# pyright: reportPrivateUsage=false
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import structlog

from gflow_cli.api.submit_policy import CLIP_RECOVER_HINT, mark_possibly_billed
from gflow_cli.api.submit_policy import note_finished as _note_finished
from gflow_cli.api.transports._mc_common import (
    BATCHEXECUTE_GLOB,
    LISTING_READ_BUDGET_S,
    LISTING_RPC,
    MIGRATED_PROJECT_URL,
    RESULT_URL_GRACE_S,
    STATUS_RPCS,
    SUBMIT_BUTTON,
    SUBMIT_ENABLE_BUDGET_S,
    SUBMIT_REPLY_BUDGET_S,
    _ligature,
    _outcome_unknown,
    _submit_body_problem,
    _submit_refusal,
    body_rpcid,
    request_body,
    url_rpcid,
)
from gflow_cli.api.transports._mc_submit_observe import (
    LISTING_REREAD_INTERVAL_S,
    LISTING_REREADS_MAX,
    _abort_refused,
    _aborted_before_send,
    _aborted_by_check,
    _closed_after_click,
    _first_problem,
    _raise_if_ended,
    _raise_if_refused,
    _refused,
    _submits_in,
    _VerdictTracker,
    _wait_for_outcome,
    _without_listing_url,
)
from gflow_cli.api.transports.batchexecute import (
    GenerationRecord,
    generation_records,
    generation_records_carrying,
    parse_frames,
)
from gflow_cli.api.video import VideoResult, VideoStarted, VideoStatus
from gflow_cli.errors import GFlowError, WireFormatError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from playwright.async_api import Page

    from gflow_cli.api.transports._mc_submit_observe import SubmitObserveMixin
    from gflow_cli.api.transports.migrated_composer import ClipSaver, MigratedComposer
    from gflow_cli.api.video import VideoStartedCallback

log = structlog.get_logger(__name__)

_PARTIAL_SUBMIT_GRACE_S = 5.0


@dataclass
class _WatchEntry:
    initial: GenerationRecord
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
            self.terminal.set_result(_without_listing_url(rec))


def _empty_entries() -> list[_WatchEntry]:
    return []


def _empty_wf_map() -> dict[str, _WatchEntry]:
    return {}


@dataclass
class _MultiStatusWatch:
    """Tracks post-submit polls concurrently across N workflow ids."""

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
        self, records: Sequence[GenerationRecord], *, from_listing: bool = False
    ) -> list[GenerationRecord]:
        added: list[GenerationRecord] = []
        for rec in records:
            entry = self.by_wf.get(rec.workflow_id)
            if entry is None:
                entry = _WatchEntry(
                    initial=rec,
                    terminal=self.loop.create_future(),
                    done_no_url=self.loop.create_future(),
                )
                self.ordered.append(entry)
                self.by_wf[rec.workflow_id] = entry
                added.append(rec)
            if from_listing and (rec.is_done or rec.is_failed):
                entry.settle_from_listing(rec)
            else:
                entry.settle(rec)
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
            entry.settle(rec)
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
                entry.settle_from_listing(rec)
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
    reads: int = 0
    last_read: float = float("-inf")

    @property
    def can_read(self) -> bool:
        return bool(self.project_id) and self.reads < LISTING_REREADS_MAX

    async def read(self, budget_s: float) -> None:
        if not self.can_read or self.status_watch.all_settled or budget_s <= 0:
            return
        self.reads += 1
        self.last_read = time.monotonic()
        assert self.project_id is not None  # noqa: S101 - checked by can_read
        listing = await self.composer._read_listing(self.page, self.project_id, budget_s=budget_s)
        if listing is not None and not self.status_watch.all_settled:
            self.status_watch.settle_from_listing(listing)

    async def read_if_due(self, deadline: float) -> None:
        if self.reads >= LISTING_REREADS_MAX - 1:
            return
        due_in = LISTING_REREAD_INTERVAL_S - (time.monotonic() - self.last_read)
        await self.status_watch.wait_until(
            self.status_watch.seen, min(time.monotonic() + due_in, deadline)
        )
        if not self.status_watch.seen.is_set():
            await self.read(min(LISTING_READ_BUDGET_S, deadline - time.monotonic()))


async def _emit_started(
    records: Sequence[GenerationRecord],
    *,
    project_id: str | None,
    on_started: VideoStartedCallback | None,
) -> None:
    if on_started is None:
        return
    for rec in records:
        started = VideoStarted(
            media_id=rec.media_id,
            project_id=project_id or rec.project_id,
            flow_operation_id=rec.workflow_id,
            workflow_id=rec.workflow_id,
        )
        maybe = on_started(started)
        if asyncio.iscoroutine(maybe):
            await maybe


async def _resolve_entry_record(entry: _WatchEntry, *, deadline: float) -> GenerationRecord | None:
    if entry.terminal.done():
        return entry.terminal.result()
    if entry.done_no_url.done():
        grace = min(RESULT_URL_GRACE_S, max(deadline - time.monotonic(), 0.01))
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


async def _finish_multi_submitted(
    composer: SubmitObserveMixin,
    page: Page,
    *,
    watch: _MultiStatusWatch,
    project_id: str | None,
    deadline: float,
) -> list[GenerationRecord]:
    resolved_project_id = project_id or watch.ordered[0].initial.project_id
    listing = _MultiListingRecovery(composer, page, resolved_project_id, watch)
    while not watch.all_settled and time.monotonic() < deadline:
        await watch.wait_until(watch.status_lost, deadline)
        if watch.status_lost.is_set() and await watch.went_quiet(RESULT_URL_GRACE_S, deadline):
            await listing.read_if_due(deadline)
    if not watch.all_settled:
        await listing.read(LISTING_READ_BUDGET_S)

    resolved: list[GenerationRecord | None] = []
    for entry in watch.ordered:
        resolved.append(await _resolve_entry_record(entry, deadline=deadline))
    if not any(rec is not None for rec in resolved):
        wfs = ", ".join(entry.workflow_id for entry in watch.ordered)
        raise _outcome_unknown(
            f"migrated host: none of generations [{wfs}] reached terminal status "
            "within poll timeout"
        )
    finals: list[GenerationRecord] = []
    for entry, rec in zip(watch.ordered, resolved, strict=True):
        if rec is not None:
            finals.append(rec)
        else:
            finals.append(
                replace(
                    entry.initial,
                    status=4,
                    error_code=0,
                    error_message="poll timeout before terminal status",
                )
            )
    return finals


class _MultiObserver:
    """Network listener & route guard state for multi-clip submit observation."""

    def __init__(  # noqa: PLR0913
        self,
        *,
        expected_count: int,
        project_id: str | None,
        submit_rpcs: tuple[str, ...],
        request_check: Callable[[str, str], GFlowError | None] | None,
        entry_counter: Callable[[str, str], int] | None,
        adopt_ids: tuple[str, ...],
        on_started: VideoStartedCallback | None,
    ) -> None:
        self.loop = asyncio.get_running_loop()
        self.expected_count = expected_count
        self.project_id = project_id
        self.submit_rpcs = submit_rpcs
        self.request_check = request_check
        self.entry_counter = entry_counter
        self.adopt_ids = adopt_ids
        self.on_started = on_started
        self.submitted: asyncio.Future[list[GenerationRecord]] = self.loop.create_future()
        self.route_error: asyncio.Future[GFlowError] = self.loop.create_future()
        self.verdicts = _VerdictTracker(guarded=True)
        self.submit_left = asyncio.Event()
        self.submit_refused = asyncio.Event()
        self.partial_seen: asyncio.Future[None] = self.loop.create_future()
        self.submit_requests: list[tuple[Any, str]] = []
        self.seen_submit_rpcs: set[str] = set()
        self.watch = _MultiStatusWatch(self.loop)
        self.lost: dict[str, str] = {}
        self._forwarded_entries = 0

    def on_request(self, request: Any) -> None:
        url = str(getattr(request, "url", ""))
        if "batchexecute" not in url:
            return
        body = request_body(request)
        rpcid = url_rpcid(url) or body_rpcid(body)
        if rpcid is not None:
            self.seen_submit_rpcs.add(rpcid)
        if rpcid is None:
            return
        if self.request_check is not None:
            if (verdict := self.request_check(rpcid, body)) is not None:
                self.verdicts.record(request, verdict)
                return
        if rpcid in self.submit_rpcs:
            self.submit_requests.append((request, rpcid))
            try:
                problem = _submit_body_problem(
                    rpcid,
                    body,
                    expect_media_id=None,
                    expect_end_media_id=None,
                    expect_reference_ids=(),
                )
            except Exception:  # noqa: BLE001 - guard runs the same check
                return
            if problem is not None:
                err = WireFormatError(detail=problem, route=f"batchexecute:{rpcid}")
                self.verdicts.record(request, err)

    async def _accept_records(
        self, rid: str, recs: Sequence[GenerationRecord], *, from_listing: bool = False
    ) -> None:
        added = self.watch.register(recs, from_listing=from_listing)
        for rec in added:
            log.info(
                "migrated.submit_observed",
                rpc=rid,
                workflow_id=rec.workflow_id,
                media_id=rec.media_id,
                status=rec.status,
            )
        await _emit_started(added, project_id=self.project_id, on_started=self.on_started)
        if not self.partial_seen.done() and self.watch.ordered:
            self.partial_seen.set_result(None)
        if len(self.watch.ordered) >= self.expected_count and not self.submitted.done():
            self.submitted.set_result([e.initial for e in self.watch.ordered])

    def _adopt(self, rid: str, payload: Any) -> list[GenerationRecord]:
        carrying = generation_records_carrying(rid, payload, self.adopt_ids)
        dedup: dict[str, GenerationRecord] = {r.workflow_id: r for r in carrying}
        return list(dedup.values())

    async def on_response(self, response: Any) -> None:
        url = str(getattr(response, "url", ""))
        if "batchexecute" not in url:
            return
        rpcid = url_rpcid(url)
        if rpcid is not None:
            self.seen_submit_rpcs.add(rpcid)
        if rpcid is not None and rpcid not in self.submit_rpcs and rpcid not in STATUS_RPCS:
            return
        try:
            text = await response.text()
        except Exception:  # noqa: BLE001
            self._note_unreadable_response(response, rpcid)
            return
        await self._handle_response_text(text)

    def _note_unreadable_response(self, response: Any, rpcid: str | None) -> None:
        sent = getattr(response, "request", None)
        sub = (
            rpcid
            if rpcid in self.submit_rpcs
            else next((r for q, r in self.submit_requests if q is sent), None)
        )
        self.watch.note_unreadable(rpcid)
        if sub is None or self.submitted.done():
            return
        if self.watch.ordered:
            log.warning(
                "migrated.video_submit_sibling_reply_lost",
                rpc=sub,
                acknowledged=len(self.watch.ordered),
            )
            return
        if self.adopt_ids:
            self.lost["rpc"] = sub
            log.warning(
                "migrated.video_submit_reply_lost",
                rpc=sub,
                note="multi submit reply lost; following clips carrying run upload",
            )
        else:
            self.submitted.set_exception(
                _outcome_unknown(
                    f"migrated host: the {sub} submit reply arrived but its body was unreadable"
                )
            )

    async def _handle_response_text(self, text: str) -> None:
        refusal = _submit_refusal(text, self.submit_rpcs)
        if refusal is not None and not self.submitted.done() and not self.watch.ordered:
            self.submitted.set_exception(refusal)
            return
        for rid, payload in parse_frames(text):
            self.seen_submit_rpcs.add(rid)
            if rid in self.submit_rpcs and not self.submitted.done():
                try:
                    recs = generation_records(rid, payload)
                except WireFormatError as exc:
                    if not self.watch.ordered:
                        self.submitted.set_exception(exc)
                    return
                await self._accept_records(rid, recs)
            elif rid in STATUS_RPCS:
                if (
                    self.lost
                    and not self.submitted.done()
                    and len(self.watch.ordered) < self.expected_count
                ):
                    if adopted := self._adopt(rid, payload):
                        await self._accept_records(rid, adopted)
                if self.watch.by_wf:
                    self.watch.note_frame(rid, payload)

    def _check_entry_budget(
        self, rpcid: str | None, body: str, submits: Sequence[str]
    ) -> str | None:
        if not submits or self.entry_counter is None:
            return None
        sub_rpc = rpcid or submits[0]
        n = self.entry_counter(sub_rpc, body)
        if self._forwarded_entries + n > self.expected_count:
            return (
                f"migrated host: {sub_rpc} submit would send {self._forwarded_entries + n} "
                f"entries across POSTs for --count {self.expected_count} — refused"
            )
        self._forwarded_entries += n
        return None

    async def guard(self, route: Any, request: Any) -> None:
        url = str(getattr(request, "url", ""))
        submits = _submits_in(url, "", self.submit_rpcs)
        rpcid: str | None = submits[0] if submits else None

        def refused_here() -> None:
            self.verdicts.judged(request, aborted=True)
            if submits:
                self.submit_refused.set()

        try:
            body = request_body(request)
            submits = _submits_in(url, body, self.submit_rpcs)
            req_rpc = url_rpcid(url) or body_rpcid(body)
            if await _aborted_by_check(
                route,
                self.request_check,
                req_rpc,
                body,
                self.route_error,
                on_aborted=refused_here,
            ):
                return
            problem, rpcid = _first_problem(
                submits,
                lambda sub: _submit_body_problem(
                    sub,
                    body,
                    expect_media_id=None,
                    expect_end_media_id=None,
                    expect_reference_ids=(),
                ),
                default=rpcid,
            )
            if problem is None:
                problem = self._check_entry_budget(req_rpc, body, submits)
        except Exception as exc:  # noqa: BLE001
            problem = (
                f"migrated host: the {rpcid} submit could not be checked ({type(exc).__name__})"
                if submits
                else None
            )
        if problem is None:
            self.verdicts.judged(request, aborted=False)
            if submits:
                self.submit_left.set()
            await route.fallback()
            return
        refused_here()
        await _abort_refused(route, self.route_error, _aborted_before_send(problem, str(rpcid)))
        log.warning("migrated.submit_refused_before_send", rpc=rpcid)

    async def _await_partial_grace(self, *, closed: asyncio.Future[None], deadline: float) -> None:
        if not self.partial_seen.done() or self.submitted.done():
            return
        grace = min(_PARTIAL_SUBMIT_GRACE_S, max(0.0, deadline - time.monotonic()))
        if grace > 0:
            await _wait_for_outcome(
                {self.submitted, closed},
                self.route_error,
                self.submit_left,
                grace,
                self.submit_refused,
            )
        if self.watch.ordered and not self.submitted.done():
            self.submitted.set_result([e.initial for e in self.watch.ordered])

    async def _recover_lost_submit(
        self,
        composer: SubmitObserveMixin,
        page: Page,
        *,
        closed: asyncio.Future[None],
        deadline: float,
    ) -> None:
        if not self.lost or self.submitted.done() or _refused(self.route_error, self.submit_left):
            return
        if self.project_id:
            read_budget = max(0.0, min(LISTING_READ_BUDGET_S, deadline - time.monotonic()))
            if read_budget > 0:
                listing = await composer._read_listing(page, self.project_id, budget_s=read_budget)
                if listing is not None and not self.submitted.done():
                    if adopted := self._adopt(LISTING_RPC, listing):
                        await self._accept_records(LISTING_RPC, adopted, from_listing=True)
                        if not self.submitted.done():
                            self.submitted.set_result([e.initial for e in self.watch.ordered])
        if not self.submitted.done() and not _refused(self.route_error, self.submit_left):
            remaining = max(0.0, deadline - time.monotonic())
            if remaining > 0:
                await _wait_for_outcome(
                    {self.submitted, self.partial_seen, closed},
                    self.route_error,
                    self.submit_left,
                    remaining,
                    self.submit_refused,
                )
                await self._await_partial_grace(closed=closed, deadline=deadline)

    async def await_submit(
        self,
        composer: SubmitObserveMixin,
        page: Page,
        *,
        closed: asyncio.Future[None],
        poll_timeout_s: float,
        deadline: float,
    ) -> list[GenerationRecord]:
        budget = min(SUBMIT_REPLY_BUDGET_S, max(0.0, deadline - time.monotonic()))
        await _wait_for_outcome(
            {self.submitted, self.partial_seen, closed},
            self.route_error,
            self.submit_left,
            budget,
            self.submit_refused,
        )
        await self._await_partial_grace(closed=closed, deadline=deadline)
        await self._recover_lost_submit(composer, page, closed=closed, deadline=deadline)
        await _raise_if_ended(
            self.route_error, self.verdicts, self.submit_left, closed, (self.submitted,)
        )
        if not self.submitted.done() and self.lost:
            where = (
                MIGRATED_PROJECT_URL.format(project_id=self.project_id)
                if self.project_id
                else "Flow"
            )
            raise _outcome_unknown(
                f"migrated host: the {self.lost['rpc']} submit reply arrived but its body was "
                f"unreadable, and no status reply named clips carrying this run's upload within "
                f"{poll_timeout_s:.0f}s; they may still finish in {where}"
            )
        if not self.submitted.done():
            seen = ", ".join(sorted(self.seen_submit_rpcs)) or "none"
            raise _outcome_unknown(
                f"migrated host: no {'/'.join(self.submit_rpcs)} reply within "
                f"{budget:.0f}s of clicking submit (rpcs seen: {seen})"
            )
        return self.submitted.result()


async def submit_and_observe_many(  # noqa: PLR0913
    composer: SubmitObserveMixin,
    page: Page,
    *,
    expected_count: int,
    poll_timeout_s: float,
    on_started: VideoStartedCallback | None,
    project_id: str | None,
    submit_rpcs: tuple[str, ...],
    submit_selector: str | None = None,
    request_check: Callable[[str, str], GFlowError | None] | None = None,
    entry_counter: Callable[[str, str], int] | None = None,
    adopt_ids: tuple[str, ...] = (),
) -> list[GenerationRecord]:
    """Submit once and observe 1..``expected_count`` concurrent generation records."""
    obs = _MultiObserver(
        expected_count=expected_count,
        project_id=project_id,
        submit_rpcs=submit_rpcs,
        request_check=request_check,
        entry_counter=entry_counter,
        adopt_ids=adopt_ids,
        on_started=on_started,
    )
    page.on("request", obs.on_request)
    page.on("response", obs.on_response)
    try:
        await page.route(BATCHEXECUTE_GLOB, obs.guard)
        submit = (
            page.locator(submit_selector).first
            if submit_selector
            else page.locator("button").filter(has=_ligature(page, "arrow_forward")).first
        )
        await composer._await_submit_enabled(
            page,
            submit,
            missing=(
                f"migrated host: the submit button ({submit_selector or 'arrow_forward'}) "
                "is missing after the prompt was typed (host=migrated)"
            ),
            disabled=(
                f"migrated host: the submit button ({submit_selector or 'arrow_forward'}) "
                f"stayed disabled for {SUBMIT_ENABLE_BUDGET_S:.0f}s after the prompt was typed "
                "(host=migrated)"
            ),
        )
        deadline = time.monotonic() + poll_timeout_s
        with _closed_after_click(page) as closed:
            await composer._click(page, submit, named=SUBMIT_BUTTON, timeout=5000)
            log.info("migrated.submit_clicked", expected_count=expected_count)
            records = await obs.await_submit(
                composer, page, closed=closed, poll_timeout_s=poll_timeout_s, deadline=deadline
            )
        try:
            finals = await _finish_multi_submitted(
                composer, page, watch=obs.watch, project_id=project_id, deadline=deadline
            )
        except Exception as exc:
            accepted = [r.media_id for r in records]
            await _raise_if_refused(
                obs.route_error,
                obs.verdicts,
                obs.submit_left,
                accepted=accepted,
                recover_hint=CLIP_RECOVER_HINT,
            )
            if isinstance(exc, GFlowError):
                _note_finished(exc, accepted, CLIP_RECOVER_HINT)
            raise
        await _raise_if_refused(
            obs.route_error,
            obs.verdicts,
            obs.submit_left,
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
    finally:
        if obs.submitted.done() and not obs.submitted.cancelled():
            obs.submitted.exception()
        page.remove_listener("response", obs.on_response)
        page.remove_listener("request", obs.on_request)
        try:
            await page.unroute(BATCHEXECUTE_GLOB, obs.guard)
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
        status = VideoStatus(
            media_id=record.media_id,
            status="MEDIA_GENERATION_STATUS_FAILED",
            error_message=record.failure_message,
        )
        return (
            VideoResult(
                status=status,
                local_path=None,
                project_id=project_id,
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
            return (
                VideoResult(
                    status=VideoStatus(
                        media_id=record.media_id,
                        status="MEDIA_GENERATION_STATUS_SUCCESSFUL",
                        error_message=None,
                    ),
                    local_path=None,
                    project_id=project_id,
                    flow_operation_id=record.workflow_id,
                    workflow_id=record.workflow_id,
                    quoted_credits=quoted_credits,
                    download_error=str(exc),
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
            project_id=project_id,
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
    if download_errors and not delivered:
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
    return replace(primary, variants=tuple(results))
