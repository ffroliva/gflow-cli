"""Prompt sending, generation submission, response polling and observation.

A part of `MigratedComposer`, moved byte-identical from
`migrated_composer.py` (#1249 wave 2).
"""

# pyright: reportPrivateUsage=false
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit

import structlog

from gflow_cli.api._flow_session import _is_target_closed  # pyright: ignore[reportPrivateUsage]
from gflow_cli.api.dto import GeneratedImage
from gflow_cli.api.submit_policy import CLIP_RECOVER_HINT, mark_possibly_billed
from gflow_cli.api.submit_policy import add_detail as _add_detail
from gflow_cli.api.submit_policy import note_finished as _note_finished
from gflow_cli.api.transports._mc_common import (
    _CARET_TO_END_JS,
    ABORTED_BEFORE_SEND,
    BATCHEXECUTE_GLOB,
    COMPOSER,
    COMPOSER_CHIP_SELECTORS,
    IMAGE_REPLY_BUDGET_S,
    IMAGE_STATUS_RPC,
    IMAGE_STATUS_SUBMIT_RPC,
    IMAGE_SUBMIT_RPC,
    LISTING_READ_BUDGET_S,
    LISTING_RPC,
    MIGRATED_PROJECT_URL,
    MODEL_KEY,
    RESULT_URL_GRACE_S,
    STATUS_RPCS,
    SUBMIT_BUTTON,
    SUBMIT_ENABLE_BUDGET_S,
    SUBMIT_ENABLE_POLL_S,
    SUBMIT_REPLY_BUDGET_S,
    SUBMIT_RPCS,
    VISIBLE_OVERLAY,
    _at,
    _ClipByPrompt,
    _frames,
    _grid_images,
    _guard_image_submit,
    _image_body_problem,
    _image_body_references,
    _ligature,
    _outcome_unknown,
    _raise_if_out_of_credits,
    _recover_images,
    _submit_body_problem,
    _submit_refusal,
    batch_rpcids,
    body_rpcid,
    body_without_prompt,
    carries_rpc,
    request_body,
    url_rpcid,
    url_rpcids,
)
from gflow_cli.api.transports._mc_mention import MentionMixin
from gflow_cli.api.transports._mc_page_guards import insert_prompt_text
from gflow_cli.api.transports.batchexecute import (
    GenerationRecord,
    generation_record,
    generation_records_carrying,
    image_records,
    parse_frames,
)
from gflow_cli.api.video import VideoStarted
from gflow_cli.errors import (
    FlowHostMigratedError,
    GFlowError,
    ModelQuotaReachedError,
    TransportTimeoutError,
    UiSelectorDriftError,
    WireFormatError,
    nothing_submitted,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Generator, Sequence

    from playwright.async_api import Locator, Page

    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.video import VideoStartedCallback

log = structlog.get_logger(__name__)

#: At most this many ``Zzl0ze`` reads recover one run whose status replies are lost
#: (#1484), the last read at the poll deadline included; each opens a second tab.
LISTING_REREADS_MAX = 3
#: Minimum spacing between those reads while status replies keep getting lost.
LISTING_REREAD_INTERVAL_S = 30.0


#: How long a settled run waits for the route guard to judge a request the listener flagged.
GUARD_JUDGE_WAIT_S = 5.0


class _VerdictTracker:
    """Pairs listener verdicts with route-guard judgments by request (#1518).

    The request event fires before the route guard (#1320), so a listener verdict is only
    the backstop for a request the guard let through or never saw. The guard records its
    judgment before it awaits ``abort()``; on settle, each flagged request is given up to
    :data:`GUARD_JUDGE_WAIT_S` to be judged. One aborted is dropped (it never left the
    browser); one let through, or never judged, is raised. Requests are compared by
    identity, so aborting request B never hides request A's verdict.
    """

    def __init__(self, *, guarded: bool) -> None:
        self._guarded = guarded
        self._verdicts: list[tuple[Any, GFlowError]] = []
        self._judged: dict[Any, bool] = {}  # request -> aborted
        self._changed = asyncio.Event()

    def record(self, request: Any, verdict: GFlowError) -> None:
        self._verdicts.append((request, verdict))

    def judged(self, request: Any, *, aborted: bool) -> None:
        self._judged[request] = aborted
        self._changed.set()

    def _awaiting_guard(self) -> bool:
        return self._guarded and any(req not in self._judged for req, _ in self._verdicts)

    async def raise_unguarded(
        self, *, completed_media_ids: Sequence[str] = (), recover_hint: str = ""
    ) -> None:
        """Raise the first verdict whose request left unguarded, naming any finished media."""
        deadline = time.monotonic() + GUARD_JUDGE_WAIT_S
        while self._awaiting_guard() and (remaining := deadline - time.monotonic()) > 0:
            self._changed.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), remaining)
        for request, verdict in self._verdicts:
            if not self._judged.get(request, False):
                _note_finished(verdict, completed_media_ids, recover_hint)
                raise verdict


#: Added to a request-check verdict only once the guard's abort is confirmed (#1529): the
#: same verdict is raised as possibly billed when its request left unguarded.
ABORTED_NOTE = "aborted before it left the browser, so Flow billed nothing"


async def _raise_if_refused(
    route_error: asyncio.Future[Any],
    verdicts: _VerdictTracker,
    submit_left: asyncio.Event,
    *,
    accepted: Sequence[str] | None = None,
    recover_hint: str = "",
) -> None:
    """Raise any unguarded observer verdict first, else a route-guard refusal (#1529).

    An unguarded request may have reached Flow, so its verdict (possibly billed) outranks
    a refusal of a request that never left. A refusal says nothing was billed and a retry
    is safe, which holds only while no submit of this run has left the browser
    (``submit_left``, set by the route guard when it lets one through). Once one has, the
    refused request was a stray that never reached Flow: it is logged and dropped, and the
    run's own outcome decides.

    ``accepted`` names the media of the run's accepted submit, once its outcome is in. A
    stray whose abort failed (``charged: maybe``) may have reached Flow: it is raised then,
    naming that media, like an unguarded verdict.
    """
    await verdicts.raise_unguarded(completed_media_ids=accepted or (), recover_hint=recover_hint)
    if not route_error.done():
        return
    refusal: GFlowError = route_error.result()
    if accepted is not None and refusal.charged == "maybe":
        _note_finished(refusal, accepted, recover_hint)
        raise refusal
    if accepted is None and not submit_left.is_set():
        raise refusal
    log.warning("migrated.stray_refused_after_submit", detail=refusal.detail)


def _page_closed() -> TransportTimeoutError:
    """A page closed between the submit click and the parsed reply (#1761).

    No media id is known yet, but Flow may have accepted the submit: reported as the
    retryable ``BrowserSessionClosedError`` (exit 15), it would invite a second billed
    submit."""
    unknown = _outcome_unknown(
        "migrated host: the page closed after submit was clicked and before Flow's "
        "reply was read; Flow may have accepted the generation"
    )
    unknown.next_action = "reconcile"
    return unknown


async def _raise_if_ended(
    route_error: asyncio.Future[Any],
    verdicts: _VerdictTracker,
    submit_left: asyncio.Event,
    closed: asyncio.Future[None],
    outcomes: Sequence[asyncio.Future[Any]],
    *,
    accepted: Sequence[str] | None = None,
) -> None:
    """:func:`_raise_if_refused`, then a page that closed before any of ``outcomes``."""
    await _raise_if_refused(route_error, verdicts, submit_left, accepted=accepted)
    if closed.done() and not any(f.done() for f in outcomes):
        raise _page_closed()


def _is_image_submit(url: str) -> bool:
    return IMAGE_SUBMIT_RPC in url_rpcids(url)


@contextlib.contextmanager
def _closed_after_click(
    page: Page, before_click: Callable[[], None] | None = None
) -> Generator[asyncio.Future[None]]:
    """Report a closed page inside as :func:`_page_closed`; any other failure travels
    unchanged. Yields a future set by the page's ``close`` event: a click that lands
    before the page closes raises nothing, and the reply wait would sit out its budget.

    ``before_click`` runs on entry, the last step before gflow's own submit click."""
    if before_click is not None:
        before_click()
    closed: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    def on_close(*_: Any) -> None:
        if not closed.done():
            closed.set_result(None)

    page.on("close", on_close)
    try:
        yield closed
    except Exception as exc:
        if isinstance(exc, GFlowError) or not _is_target_closed(exc):
            raise
        raise _page_closed() from exc
    finally:
        page.remove_listener("close", on_close)


def _refused(route_error: asyncio.Future[Any], submit_left: asyncio.Event) -> bool:
    """A guard refusal that ends the run: one recorded before any submit of it left."""
    return route_error.done() and not submit_left.is_set()


def _image_ids(images: list[GeneratedImage]) -> list[str]:
    return [i.media_name for i in images if i.media_name]


def _accepted(
    outcome: asyncio.Future[Any], media_ids: Callable[[Any], list[str]]
) -> list[str] | None:
    """The media of a run outcome that succeeded, else ``None``."""
    if not outcome.done() or outcome.cancelled() or outcome.exception() is not None:
        return None
    return media_ids(outcome.result())


#: How long a refusal of a request that is not a submit waits for the run's own submit to
#: pass the guard before it ends the run as unbilled (#1529).
STRAY_GRACE_S = 1.0


async def _wait_for_outcome(
    outcomes: set[asyncio.Future[Any]],
    route_error: asyncio.Future[Any],
    submit_left: asyncio.Event,
    timeout: float,
    submit_refused: asyncio.Event | None = None,
) -> None:
    """Wait for one of ``outcomes`` or a refusal, up to ``timeout``. A refusal once a
    submit of the run has left does not end the wait (#1529): see `_raise_if_refused`.

    ``submit_refused`` is set when a refused request carried a submit (``None``: every
    refusal does). A refusal of anything else waits up to :data:`STRAY_GRACE_S` for the
    run's own submit, which may still be leaving."""
    end = time.monotonic() + timeout

    def left() -> float:
        return max(0.0, end - time.monotonic())

    await asyncio.wait(
        {*outcomes, route_error}, timeout=left(), return_when=asyncio.FIRST_COMPLETED
    )
    if _refused(route_error, submit_left) and submit_refused and not submit_refused.is_set():
        # shortcut: a submit leaving later than the grace is still reported unbilled; a
        # longer grace delays every such refusal, so widen it only on a measured case.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(submit_left.wait(), min(STRAY_GRACE_S, left()))
    if route_error.done() and not _refused(route_error, submit_left):
        if not any(f.done() for f in outcomes):
            await asyncio.wait(outcomes, timeout=left(), return_when=asyncio.FIRST_COMPLETED)


#: The hint for a refusal whose abort failed: the request may have reached Flow.
ABORT_UNCONFIRMED = (
    "A request was refused, but aborting it failed, so it may have reached Flow and been "
    "billed. Check the project in Flow before re-running."
)


async def _abort_refused(route: Any, route_error: asyncio.Future[Any], refusal: GFlowError) -> None:
    """Record ``refusal`` BEFORE awaiting ``route.abort()`` (#1529): a reply budget running
    out during that round trip must read the refusal, not "outcome unknown". If the abort
    fails, the request may have left, so the recorded refusal stops saying "unbilled"."""
    if not route_error.done():
        route_error.set_result(refusal)
    try:
        await route.abort()
    except Exception:
        _unconfirmed(route_error)
        raise


def _unconfirmed(route_error: asyncio.Future[Any]) -> None:
    """A route that failed to settle may have let its request out: the recorded refusal
    no longer proves nothing was billed."""
    if route_error.done():
        recorded: GFlowError = route_error.result()
        recorded.charged, recorded.next_action, recorded.retryable = "maybe", "reconcile", False
        recorded.remediation_hint = ABORT_UNCONFIRMED


async def _aborted_by_check(
    route: Any,
    request_check: Callable[[str, str], GFlowError | None] | None,
    rpcid: str | None,
    body: str,
    route_error: asyncio.Future[GFlowError],
    *,
    on_aborted: Callable[[], None] | None = None,
) -> bool:
    """Abort a request ``request_check`` refuses, in the browser, and record it unsent.

    The guard judges here, before the request leaves (#1320): the request listener only
    records the same verdict as a backstop, because ending the wait from that event
    would unroute this guard before it runs."""
    verdict = request_check(rpcid, body) if request_check and rpcid else None
    if verdict is None:
        return False
    if on_aborted is not None:
        on_aborted()  # before the await: a settling run must not see it as unjudged
    verdict.charged = "no"
    # A host refusal (exit 36: e.g. an aspect the source clip does not have) is not
    # changed by a re-run; every other refused request is retried as before.
    if not isinstance(verdict, FlowHostMigratedError):
        verdict.next_action, verdict.retryable = "retry", True
    await _abort_refused(route, route_error, verdict)
    _add_detail(verdict, ABORTED_NOTE)
    log.warning("migrated.request_refused_before_send", rpc=rpcid)
    return True


def _submits_in(url: str, body: str, rpcs: Sequence[str]) -> list[str]:
    """Every rpc of ``rpcs`` a request carries, in every ``rpcids=`` entry and ``f.req``
    frame: a batch such as ``rpcids=uwAyfb,fZytfe`` carries its submit second (#1529)."""
    return [r for r in _sent_rpcids(url, body) if r in rpcs]


def _sent_rpcids(url: str, body: str) -> list[str]:
    sent = dict.fromkeys([*batch_rpcids(url_rpcids(url), body), body_rpcid(body) or ""])
    return [r for r in sent if r]


@dataclass
class _RpcLog:
    """What a video submit wait saw, for the message of a timeout (#639, #1990)."""

    needles: tuple[str | None, ...]  # this run's media ids
    prompt: str | None
    seen: set[str] = field(default_factory=set[str])
    #: Unwatched rpcs whose frame holds a video model key or one of ``needles``, with
    #: which of the two. Never adopted: a third submit rpc is measured, then added by name.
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
    """(problem, rpcid) of the first submit frame ``problem_of`` refuses, else
    ``(None, default)``: every submit frame of a batch is checked, not only the first (#1529)."""
    for rpcid in submits:
        if problem := problem_of(rpcid):
            return problem, rpcid
    return None, default


def _aborted_before_send(problem: str, rpcid: str) -> WireFormatError:
    """A submit the route guard aborted in the browser: Flow received and billed nothing."""
    refused = WireFormatError(
        detail=problem, route=f"batchexecute:{rpcid}", remediation_hint=ABORTED_BEFORE_SEND
    )
    refused.charged, refused.next_action, refused.retryable = "no", "retry", True  # #1320
    return refused


def _image_request_listener(
    route_error: asyncio.Future[WireFormatError],
    verdicts: _VerdictTracker,
    *,
    guarded: bool,
    problem_of: Callable[[Any], str | None],
) -> Callable[[Any], None]:
    """The image submit's request listener, feeding ``verdicts`` (#1518).

    A guarded run's verdict belongs to the route guard, which the request event precedes:
    setting ``route_error`` here would end the wait and unroute the guard before it
    aborts, letting the submit out (#1320). So on a guarded run the listener only records
    the problem in ``verdicts``, the backstop for a submit no guard saw, raised once the
    run settles."""

    def on_request(raw_request: Any) -> None:
        url = str(getattr(raw_request, "url", ""))
        if IMAGE_SUBMIT_RPC not in url_rpcids(url):
            return
        problem = problem_of(raw_request)
        if problem is None:
            return
        sent = WireFormatError(detail=problem, route=f"batchexecute:{IMAGE_SUBMIT_RPC}")
        verdicts.record(raw_request, sent)
        if not guarded and not route_error.done():
            route_error.set_result(sent)

    return on_request


#: ``Z9cAtf`` / ``iFxMud`` (#1954): other accounts are still served ``ogiZ0b``, so the
#: observer accepts both.
_STATUS_IMAGE_RPCS = (IMAGE_STATUS_SUBMIT_RPC, IMAGE_STATUS_RPC)
_ASB_URL = re.compile(r"https://lh3\.googleusercontent\.com/asb/[A-Za-z0-9_-]+")
_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_DIMS = re.compile(r"\[(\d{3,4})\s*,\s*(\d{3,4})\]")
_MIN_SIDE, _MAX_SIDE = 256, 8192


def _uuid_triple(items: Sequence[object]) -> tuple[str, str, str] | None:
    if len(items) < 3 or not all(
        isinstance(item, str) and _UUID_RE.fullmatch(item) for item in items[:3]
    ):
        return None
    return (cast(str, items[0]), cast(str, items[1]), cast(str, items[2]))


def _record_triple(node: Sequence[object]) -> tuple[str, str, str] | None:
    """Return ``(media, project, workflow)`` if ``node`` is a status record list."""
    if not node:
        return None
    head = node[0]
    if isinstance(head, list) and len(cast("list[object]", head)) == 3:
        return _uuid_triple(cast("list[object]", head))
    return _uuid_triple(node)


def _walk_status_records(
    node: object,
    records: list[tuple[tuple[str, str, str], Sequence[object]]],
    orphan_urls: list[str],
) -> None:
    if isinstance(node, list):
        items = cast("list[object]", node)
        triple = _record_triple(items)
        if triple is not None:
            records.append((triple, items))
            return
        for item in items:
            _walk_status_records(item, records, orphan_urls)
    elif isinstance(node, str):
        orphan_urls.extend(m[0] for m in _ASB_URL.finditer(node))


@dataclass(frozen=True)
class _StatusRecord:
    """One finished image a status frame names, with the project slot of its id triple."""

    rpcid: str
    image: GeneratedImage
    project: str


def _status_frame_images(
    payload: Any, request: GenerateImageRequest
) -> list[tuple[GeneratedImage, str]]:
    """The finished images one ``iFxMud``/``Z9cAtf`` frame names, ``[]`` while it has none.

    A running record carries no signed URL. A finished one is a JSON list beginning with
    its ``[media, project, workflow]`` id triple (flat or nested as element 0) and
    carrying one or more signed ``lh3.googleusercontent.com/asb/<token>`` URLs (a live
    ``iFxMud`` record carries three for the same image) plus its pixel size ``[w, h]``
    inside that same record. Bounding URL and dimension extraction to the owning record
    keeps extra URLs in the same record from triggering spurious warnings and prevents
    borrowing ids or dimensions from neighboring records (including ID-less ones).
    """
    records: list[tuple[tuple[str, str, str], Sequence[object]]] = []
    orphan_urls: list[str] = []
    _walk_status_records(payload, records, orphan_urls)
    for _ in orphan_urls:
        # The /asb/ token is the capability to fetch the image, never an id.
        log.warning("migrated.image_status_url_without_ids")
    found: dict[str, tuple[GeneratedImage, str]] = {}
    for (media, project, workflow), record in records:
        text = json.dumps(record)
        first_url = _ASB_URL.search(text)
        if first_url is None:
            continue
        size = next(
            (
                (int(m[1]), int(m[2]))
                for m in _DIMS.finditer(text)
                if m.start() > first_url.end()
                and _MIN_SIDE <= int(m[1]) <= _MAX_SIDE
                and _MIN_SIDE <= int(m[2]) <= _MAX_SIDE
            ),
            (0, 0),
        )
        found.setdefault(
            first_url[0],
            (
                GeneratedImage(
                    media_name=media,
                    workflow_id=workflow,
                    seed=0,
                    prompt=request.prompt,
                    model_name_type=None,  # #789: the reply names no model
                    aspect_ratio=request.aspect.value,
                    # The bare token redirects to a 512 px preview; ``=s0`` asks for the
                    # original size.
                    fife_url=first_url[0] + "=s0",
                    dimensions=size,
                ),
                project,
            ),
        )
    return list(found.values())


def _status_records(text: str, request: GenerateImageRequest) -> list[_StatusRecord]:
    """Finished images in a ``Z9cAtf``/``iFxMud`` reply; raises a refusal it states.

    A refusal stands even beside a status payload (the reply does not say whose it is until the
    run is settled): the error then reads as possibly billed, so the user checks the project.

    shortcut: an ``iFxMud`` failure is read with the ``Z9cAtf`` refusal reader; its own
    failure layout is not measured. Upgrade when a refused status reply is captured.

    shortcut: A status reply that is partly refused returns no images even if some finished,
    because the reader cannot know whose they are before the run settles. Upgrade by moving this
    decision into the watcher when such a reply is captured.
    """
    frames = [
        (rpcid, payload)
        for rpcid, payload in parse_frames(text)
        if rpcid in _STATUS_IMAGE_RPCS and payload is not None
    ]
    records = [
        _StatusRecord(rpcid, image, project)
        for rpcid, payload in frames
        for image, project in _status_frame_images(payload, request)
    ]
    for rpcid in (IMAGE_STATUS_SUBMIT_RPC, IMAGE_STATUS_RPC):
        refusal = _submit_refusal(text, (rpcid,), generation_record_exempts_quota=False)
        if refusal is None:
            continue
        # An iFxMud refusal follows an accepted Z9cAtf submit; any status payload counts.
        if rpcid == IMAGE_STATUS_RPC or frames:
            mark_possibly_billed(refusal)
        raise refusal
    return records


def status_reply_images(text: str, request: GenerateImageRequest) -> list[GeneratedImage]:
    """Finished images in a ``Z9cAtf``/``iFxMud`` reply; raises a refusal it states."""
    return [record.image for record in _status_records(text, request)]


def _status_submit_problem(body: str, expected_ids: Sequence[str]) -> str | None:
    """Why a ``Z9cAtf`` submit is not the run asked for, or ``None``.

    Its body layout is not measured, so the check is only that every reference and
    character id the run attached appears in it: an id missing from the body cannot
    have reached Flow. An empty ``body`` is one Playwright could not decode, which
    proves nothing either way.
    """
    missing = [i for i in expected_ids if i not in body]
    if not body or not missing:
        return None
    return (
        f"the {IMAGE_STATUS_SUBMIT_RPC} image submit does not carry "
        f"{len(missing)} attached reference(s): {', '.join(missing)}"
    )


def _failed_status_submit(status: int) -> WireFormatError:
    return WireFormatError(
        detail=f"migrated image submit answered HTTP {status}",
        status=status,
        route=f"batchexecute:{IMAGE_STATUS_SUBMIT_RPC}",
    )


@dataclass
class _StatusWire:
    """Page listeners for the ``Z9cAtf``/``iFxMud`` image wire (#1954).

    A status reply counts only once this run's own ``Z9cAtf`` left, never for an id the
    run attached or the grid held before the click, and only for a record this run's
    ``Z9cAtf`` reply names. When that reply names no id of a record (its layout is not
    measured), a record counts only if the grid was read before the click. Records seen
    before that reply are judged again once it is read.
    """

    request: GenerateImageRequest
    result: asyncio.Future[list[GeneratedImage]]
    body_lost: asyncio.Future[None]
    verdicts: _VerdictTracker
    submit_left: asyncio.Event
    known: set[str]
    attached: tuple[str, ...]
    baseline_read: bool
    submit_seen: asyncio.Event = field(default_factory=asyncio.Event)
    submit_ids: set[str] = field(default_factory=set[str])
    projects: set[str] = field(default_factory=set[str])
    submit_reply_read: bool = False
    seen: dict[str, _StatusRecord] = field(default_factory=dict[str, _StatusRecord])
    images: dict[str, GeneratedImage] = field(default_factory=dict[str, GeneratedImage])

    def on_request(self, raw_request: Any) -> None:
        if not carries_rpc(raw_request, frozenset((IMAGE_STATUS_SUBMIT_RPC,))):
            return
        self.submit_seen.set()
        problem = _status_submit_problem(request_body(raw_request), self.attached)
        # No route guard reads this body: judged here so the run does not wait for one.
        self.verdicts.judged(raw_request, aborted=False)
        self.submit_left.set()
        if problem is not None:
            # Raised once the run settles, naming the finished media, as for an ogiZ0b
            # submit no guard saw.
            self.verdicts.record(
                raw_request,
                WireFormatError(detail=problem, route=f"batchexecute:{IMAGE_STATUS_SUBMIT_RPC}"),
            )

    def _is_this_runs(self, record: _StatusRecord) -> bool:
        image = record.image
        if image.media_name in self.known:
            return False
        if record.rpcid == IMAGE_STATUS_SUBMIT_RPC or {image.workflow_id, image.media_name} & (
            self.submit_ids
        ):
            return True
        # shortcut: a submit reply naming only its project (or nothing) falls back to the
        # grid baseline; any other id in it disables the fallback. Upgrade when the
        # Z9cAtf reply layout is measured.
        names_only_projects = not (self.submit_ids - self.projects - self.known)
        return self.submit_reply_read and self.baseline_read and names_only_projects

    def _take(self, records: list[_StatusRecord], submit_ids: list[str] | None) -> None:
        """Note a reply's records (``submit_ids`` is ``None`` unless it is the submit's)."""
        if submit_ids is not None:
            self.submit_reply_read = True
            self.submit_ids.update(submit_ids)
        self.seen.update((record.image.media_name, record) for record in records)
        self.projects.update(record.project for record in records)
        for record in self.seen.values():
            if self._is_this_runs(record):
                self.images.setdefault(record.image.media_name, record.image)

    def _mark_refusal_if_accepted(self, error: GFlowError) -> None:
        """A later quota refusal cannot claim uncharged after this watcher saw acceptance."""
        if isinstance(error, ModelQuotaReachedError) and (self.submit_reply_read or self.images):
            mark_possibly_billed(error)

    async def on_response(self, response: Any) -> None:
        result = self.result
        if result.done() or self.body_lost.done() or not self.submit_seen.is_set():
            return
        rpcids = url_rpcids(str(getattr(response, "url", "")))
        if not any(r in _STATUS_IMAGE_RPCS for r in rpcids):
            return
        status = int(getattr(response, "status", 0) or 0)
        if status != 200:  # noqa: PLR2004
            if IMAGE_STATUS_SUBMIT_RPC in rpcids:  # the submit failed; a failed poll did not
                result.set_exception(_failed_status_submit(status))
            return
        try:
            text = await response.text()
            records = _status_records(text, self.request)
        except Exception as exc:  # noqa: BLE001 - delivered through the waiting future
            if result.done() or self.body_lost.done():
                return  # the other wire settled the run while this body was read
            if isinstance(exc, GFlowError):
                self._mark_refusal_if_accepted(exc)
                result.set_exception(exc)
            elif IMAGE_STATUS_SUBMIT_RPC in rpcids:  # #1075: read the image off the grid
                self.body_lost.set_result(None)
            return  # an unreadable poll: a later status reply carries the image again
        self._take(records, _UUID_RE.findall(text) if IMAGE_STATUS_SUBMIT_RPC in rpcids else None)
        if len(self.images) >= self.request.count and not result.done():
            log.info("migrated.image_from_status_reply", count=len(self.images))
            result.set_result(list(self.images.values())[: self.request.count])

    def settle_partial(self) -> None:
        """At the deadline, settle the run with the fewer images Flow finished, if any.

        The caller reports the shortfall; the run's verdicts are raised as on success.
        """
        if self.images and not self.result.done() and not self.body_lost.done():
            log.warning("migrated.image_status_partial", count=len(self.images))
            self.result.set_result(list(self.images.values()))


def _listen(act: Any, listeners: dict[str, tuple[Any, ...]]) -> None:
    """Add (``page.on``) or remove (``page.remove_listener``) each event's handlers."""
    for event, handlers in listeners.items():
        for handler in handlers:
            act(event, handler)


def ogiz0b_reply_images(text: str, request: GenerateImageRequest) -> list[GeneratedImage]:
    """Extract GeneratedImage DTOs from an ogiZ0b batchexecute response.

    Raises refusal exception (ContentPolicyError, WafRejectionError) if Flow refused the submit.
    Raises WireFormatError if no ogiZ0b frame or records were returned.
    """
    refusal = _submit_refusal(text, (IMAGE_SUBMIT_RPC,))
    if refusal is not None:
        raise refusal
    parsed = parse_frames(text)
    records = [
        record
        for rpcid, payload in parsed
        if rpcid == IMAGE_SUBMIT_RPC
        for record in image_records(rpcid, payload)
    ]
    if not records:
        log.warning(
            "migrated.image_submit_unparsed_reply",
            rpcid=IMAGE_SUBMIT_RPC,
            text_len=len(text),
            parsed_count=len(parsed),
            parsed_rpcids=[p[0] for p in parsed],
        )
        raise WireFormatError(
            detail="migrated image submit returned no ogiZ0b frame",
            route=f"batchexecute:{IMAGE_SUBMIT_RPC}",
        )
    return [
        GeneratedImage(
            media_name=record.media_id,
            workflow_id=record.workflow_id,
            seed=record.seed,
            prompt=record.prompt,
            # #789: the ogiZ0b reply carries no model field. Echoing
            # the request back would report an attribution this host
            # never confirmed — and with a hidden model picker (#788)
            # the selected model can differ from the requested one,
            # making the echo actively wrong on the single field a
            # user would check to find out.
            model_name_type=None,
            aspect_ratio=request.aspect.value,
            fife_url=record.image_url,
            dimensions=record.dimensions,
            display_name=record.display_name,
        )
        for record in records
    ]


class SubmitObserveMixin(MentionMixin):
    """Prompt sending, generation submission, response polling and observation."""

    # --- prompt + submit --------------------------------------------------------

    async def send_prompt(
        self, page: Page, prompt: str, *, append: bool = False, selector: str = COMPOSER
    ) -> None:
        """Type the prompt. ``append=True`` keeps what is already in the composer — the
        mention chips an r2v run just attached — and leaves the caret where the last one
        put it, rather than clicking and moving it."""
        composer = page.locator(selector).first
        if not await composer.count():
            raise UiSelectorDriftError(
                detail=f"migrated host: composer ({selector}) not found (host=migrated)",
            )
        if not append:
            # _close_pane's docstring names THIS click as the one that surfaced a
            # stuck settings pane as a bare 5 s TimeoutError naming only the composer.
            await self._click(page, composer, named=selector, timeout=5000)
        # insert_text dispatches input events without key presses: a newline in the
        # prompt lands as text instead of an Enter that might submit early.
        await insert_prompt_text(
            page,
            prompt,
            selector=selector,
            chip_selectors=COMPOSER_CHIP_SELECTORS,
            caret_to_end_js=_CARET_TO_END_JS,
            refocus=lambda: self._click(page, composer, named=selector, timeout=5000),
        )
        log.info("migrated.prompt_typed", chars=len(prompt))

    async def submit_and_observe(
        self,
        page: Page,
        *,
        poll_timeout_s: float,
        on_started: VideoStartedCallback | None,
        project_id: str | None,
        expect_media_id: str | None = None,
        expect_end_media_id: str | None = None,
        expect_reference_ids: tuple[str, ...] = (),
        submit_rpcs: tuple[str, ...] = SUBMIT_RPCS,
        submit_selector: str | None = None,
        request_check: Callable[[str, str], GFlowError | None] | None = None,
        adopt_ids: tuple[str, ...] = (),
        adopt_prompt: str | None = None,
        expect_prompt: str | None = None,
        before_click: Callable[[], None] | None = None,
    ) -> GenerationRecord:
        """Click submit, then read the page's own submit / ``jwpduf`` / ``as29s``
        replies until the record is terminal. Fires ``on_started`` as soon as the
        submit reply names the media id — before the poll, as the labs path does.

        ``submit_rpcs``, ``submit_selector`` and ``request_check`` let another surface
        reuse this observer (extend: ``fZytfe``, the editor's own submit button, and a
        verdict on every outgoing ``batchexecute`` request that fails the run at once).

        ``expect_media_id`` (i2v) and ``expect_reference_ids`` (r2v) inspect the
        submit *request* the app sends: its body must carry those ids and the
        matching model key, else the run is a :class:`WireFormatError` — the
        generation the user asked for is not the one Flow is billing. A bound end
        frame (``expect_end_media_id``) switches the submit to the interpolation
        rpc (``nprQif``), whose name travels in the ``f.req`` body rather than the
        URL; that body must carry the interpolation key and both frame ids.

        ``adopt_ids`` are media ids this run uploaded. When Chrome loses the submit reply
        body (#1112), the status poll whose record carries one of them is adopted as the
        submit; each upload is a run-unique copy (18 of 18 distinct reference ids in the
        2026-10-27 spike), so an older clip does not carry it.

        ``adopt_prompt`` does the same job when nothing was uploaded (t2v, one clip, #1141):
        see :class:`_ClipByPrompt`. A caller that passes neither keeps the immediate exit 9."""
        loop = asyncio.get_running_loop()
        submitted: asyncio.Future[GenerationRecord] = loop.create_future()
        route_error: asyncio.Future[GFlowError] = loop.create_future()
        verdicts = _VerdictTracker(guarded=True)  # the batchexecute guard below sees every submit
        submit_left = asyncio.Event()  # a submit of this run passed the guard: Flow may bill it
        submit_refused = asyncio.Event()  # a refused request carried a submit (#1529)
        # (request, rpcid) of each submit sent, to place a reply that names no rpcid.
        submit_requests: list[tuple[Any, str]] = []
        submit_key: dict[str, str] = {}
        clicked_at = 0.0
        by_prompt: _ClipByPrompt | None = None
        # Set when a candidate finishes: the listing does not name a clip still generating
        # (measured 2026-11-05, answered in 3 s without it, twice).
        candidate_seen: asyncio.Future[None] = loop.create_future()

        ids = (expect_media_id, expect_end_media_id, *expect_reference_ids, *adopt_ids)
        rpc_log = _RpcLog(ids, adopt_prompt or expect_prompt)

        def on_request(request: Any) -> None:
            url = str(getattr(request, "url", ""))
            if "batchexecute" not in url:
                return
            # The URL `rpcids` param is the normal carrier and is tried first. The
            # body fallback exists because the interpolation submit has been reported
            # without that param; on the account measured 2026-09-17 it DID carry it
            # (`nprQif` in the URL, key `omni_flash_i2v_8s_first_last`), so treat the
            # body as a second carrier rather than the rule — cohorts differ here.
            body = request_body(request)
            # Every rpc of a batch, as the route guard reads it: a submit can ride second
            # (#1990). Recorded here too, so a timeout shows what went out (#639).
            rpcids = _sent_rpcids(url, body)
            rpc_log.seen.update(rpcids)
            if not rpcids:
                return
            if request_check is not None:
                verdict = request_check(rpcids[0], body)
                if verdict is not None:
                    # The guard below judges first and aborts; ending the wait here would
                    # unroute it before it runs (#1320). Kept as the backstop for a request
                    # no guard saw, raised once the run settles.
                    verdicts.record(request, verdict)
                    return
            rpc_log.note_unwatched(body, submit_rpcs)
            rpcid = next((r for r in rpcids if r in submit_rpcs), None)
            if rpcid is not None:
                submit_requests.append((request, rpcid))
                # The prompt comes first in the body, and a prompt can read like a key.
                if key := MODEL_KEY.search(body_without_prompt(body, adopt_prompt)):
                    submit_key["key"] = key.group(0)
                try:
                    problem = _submit_body_problem(
                        rpcid,
                        body,
                        expect_media_id=expect_media_id,
                        expect_end_media_id=expect_end_media_id,
                        expect_reference_ids=expect_reference_ids,
                        prompt=expect_prompt,
                    )
                except Exception:  # noqa: BLE001 - a listener must not raise; the route
                    return  # guard runs the same check and aborts the submit on failure
                # Recorded, not raised: this event fires before the route guard, which
                # aborts the same request unsent and names it so. A problem only the
                # observer saw means the route missed it and Flow got the request.
                if problem is not None:
                    err = WireFormatError(detail=problem, route=f"batchexecute:{rpcid}")
                    verdicts.record(request, err)
                return
            # An unwatched rpcid is RECORDED (`rpc_log`, above) but never
            # adopted as our submit. Adopting by body content was tried and removed:
            # the predicate available here (`_i2v_body_problem`) requires `_i2v_` in
            # the key, which `veo_3_1_interpolation_lite` does not contain — so it
            # could never fire for the veo start+end case it was written for — while
            # for the omni `*_i2v_*_first_last` key it matched broadly enough that any
            # future rpc echoing composer state would be adopted, and a parse failure
            # on an adopted id calls `submitted.set_exception` (fatal) rather than
            # `continue`. That trades a named timeout for a hard failure on an
            # already-billed run. Both submit rpcids we have measured — `eb1hJf`
            # (start only) and `nprQif` (start+end, 2026-09-17) — are in SUBMIT_RPCS,
            # so nothing needs adopting; a third one should be measured and added by
            # name, not guessed at from a body.

        # ``terminal``: failed, or done WITH the signed URL. ``done_no_url``: the
        # first status-3 record that has no URL yet (a poll beats the result RPC).
        terminal: asyncio.Future[GenerationRecord] = loop.create_future()
        done_no_url: asyncio.Future[GenerationRecord] = loop.create_future()
        workflow: dict[str, str] = {}
        status_watch = _StatusWatch(terminal, done_no_url, workflow)
        # The submit rpc whose reply body was lost, while a status poll may still name it.
        lost: dict[str, str] = {}

        _settle = status_watch.settle

        def _adopt(rid: str, payload: Any) -> None:
            carrying = generation_records_carrying(rid, payload, adopt_ids)
            matches = {r.workflow_id: r for r in carrying}
            if len(matches) > 1:
                ids = ", ".join(sorted(r.media_id for r in matches.values()))
                log.warning("migrated.video_recovery_ambiguous", rpc=rid, media_ids=ids)
                submitted.set_exception(
                    _outcome_unknown(
                        f"migrated host: the {lost['rpc']} submit reply body was lost and "
                        f"{len(matches)} clips carry this run's upload ({ids})"
                    )
                )
            elif matches:
                (rec,) = matches.values()
                _accept(rid, rec)

        def _accept(rid: str, rec: GenerationRecord) -> None:
            workflow["id"] = rec.workflow_id
            log.info(
                "migrated.video_adopted_from_listing"
                if rid == LISTING_RPC
                else "migrated.video_adopted_from_status",
                rpc=rid,
                workflow_id=rec.workflow_id,
                media_id=rec.media_id,
                status=rec.status,
            )
            submitted.set_result(rec)
            if rid == LISTING_RPC and (rec.is_done or rec.is_failed):
                status_watch.settle_from_listing(rec)  # no signed URL follows a listing
            else:
                _settle(rec)

        def _note_poll(rid: str, payload: Any) -> None:
            assert by_prompt is not None  # noqa: S101 - set in the same branch as `lost`
            refusal = by_prompt.note_poll(rid, payload)
            if refusal is not None:
                submitted.set_exception(refusal)
            elif not candidate_seen.done() and any(
                not rec.is_running for rec in by_prompt.candidates.values()
            ):
                candidate_seen.set_result(None)

        def _decide_by_prompt(listing: Any | None) -> None:
            assert by_prompt is not None  # noqa: S101 - set in the same branch as `lost`
            try:
                _accept(LISTING_RPC, by_prompt.decide(listing))
            except TransportTimeoutError as refusal:
                submitted.set_exception(refusal)

        async def on_response(response: Any) -> None:
            url = str(getattr(response, "url", ""))
            if "batchexecute" not in url:
                return
            rpcids = url_rpcids(url)
            rpc_log.seen.update(rpcids)
            # No URL id falls through on purpose: the interpolation reply is a
            # bare `batchexecute` with no `rpcids` param, and `parse_frames` recovers
            # its id from the frame itself (measured 2026-09-17).
            if rpcids and {*submit_rpcs, *STATUS_RPCS}.isdisjoint(rpcids):
                return
            try:
                text = await response.text()
            except Exception:  # noqa: BLE001 - an aborted/streamed body is not our frame
                # #1009/#1010: Chrome can drop a reply body. On the submit reply that
                # loses the workflow id, so no status reply can settle the run either.
                # nprQif answers on a bare URL: tie it to the submit by its request.
                sent = getattr(response, "request", None)
                sub = next(
                    (r for r in rpcids if r in submit_rpcs),
                    next((r for q, r in submit_requests if q is sent), None),
                )
                status_watch.note_unreadable(next((r for r in rpcids if r in STATUS_RPCS), None))
                if sub is None or submitted.done():
                    return
                if adopt_prompt is not None and project_id and "key" in submit_key:
                    nonlocal by_prompt
                    by_prompt = _ClipByPrompt(
                        project_id, adopt_prompt, submit_key["key"], clicked_at
                    )
                if adopt_ids or by_prompt is not None:
                    lost["rpc"] = sub
                    log.warning(
                        "migrated.video_submit_reply_lost",
                        rpc=sub,
                        note="submit reply lost; following the clip in the project, no re-submit",
                    )
                else:
                    submitted.set_exception(
                        _outcome_unknown(
                            f"migrated host: the {sub} submit reply arrived but its "
                            "body was unreadable"
                        )
                    )
                return
            refusal = _submit_refusal(text, submit_rpcs)
            # An envelope arriving after an accepted submit is ignored: that run's outcome
            # is already decided, and it now belongs to the terminal wait.
            if refusal is not None and not submitted.done():
                submitted.set_exception(refusal)
                return
            for rid, payload in parse_frames(text):
                # Record the id the FRAME names, not just the URL's. The interpolation
                # reply arrives on a bare `batchexecute` with no `rpcids` param, so a
                # URL-only diagnostic reports "rpcs seen: none" for the very reply shape
                # whose absence it is trying to explain (#639).
                rpc_log.seen.add(rid)
                if rid in submit_rpcs and not submitted.done():
                    try:
                        rec = generation_record(rid, payload)
                    except WireFormatError as exc:
                        submitted.set_exception(exc)
                        return
                    workflow["id"] = rec.workflow_id
                    log.info(
                        "migrated.submit_observed",
                        rpc=rid,
                        workflow_id=rec.workflow_id,
                        media_id=rec.media_id,
                        status=rec.status,
                    )
                    submitted.set_result(rec)
                    _settle(rec)
                elif rid in STATUS_RPCS and lost and not workflow and not submitted.done():
                    if by_prompt is not None:
                        _note_poll(rid, payload)
                    else:
                        _adopt(rid, payload)
                elif rid in STATUS_RPCS and workflow:
                    status_watch.note_frame(rid, payload)

        page.on("response", on_response)

        async def guard(route: Any, request: Any) -> None:
            """Abort a wrong submit BEFORE it leaves the browser (#1178): the observer
            above only sees a request already on its way to Flow, which bills it."""
            url = str(getattr(request, "url", ""))
            # The URL alone first: a body that cannot be read still names its submit.
            submits = _submits_in(url, "", submit_rpcs)
            rpcid: str | None = submits[0] if submits else None

            def refused_here() -> None:
                verdicts.judged(request, aborted=True)
                if submits:
                    submit_refused.set()

            try:
                body = request_body(request)
                submits = _submits_in(url, body, submit_rpcs)
                if await _aborted_by_check(
                    route,
                    request_check,
                    url_rpcid(url) or body_rpcid(body),
                    body,
                    route_error,
                    on_aborted=refused_here,
                ):
                    return
                problem, rpcid = _first_problem(
                    submits,
                    lambda sub: _submit_body_problem(
                        sub,
                        body,
                        expect_media_id=expect_media_id,
                        expect_end_media_id=expect_end_media_id,
                        expect_reference_ids=expect_reference_ids,
                        prompt=expect_prompt,
                    ),
                    default=rpcid,
                )
            except Exception as exc:  # noqa: BLE001 - an unsettled route hangs the page
                problem = (
                    f"migrated host: the {rpcid} submit could not be checked ({type(exc).__name__})"
                    if submits
                    else None
                )
            # Judged before the await, so a run settling meanwhile reads the right verdict.
            if problem is None:
                verdicts.judged(request, aborted=False)
                if submits:
                    submit_left.set()
                # fallback, not continue_: an outer guard (extend) must still see it.
                await route.fallback()
                return
            refused_here()
            await _abort_refused(route, route_error, _aborted_before_send(problem, str(rpcid)))
            log.warning("migrated.submit_refused_before_send", rpc=rpcid)

        # Both are ALWAYS armed, t2v included: a stale End chip makes the app submit
        # `nprQif` on a run that asked for no end frame. The route guard is where refusing
        # is free (the request never leaves); the observer is the backstop for a request
        # the route never saw, whose verdict lands once the run settles or times out.
        # Gating on `expect_media_id` once left `_r2v_body_problem` unreached live.
        page.on("request", on_request)
        try:
            await page.route(BATCHEXECUTE_GLOB, guard)
            submit = (
                page.locator(submit_selector).first
                if submit_selector
                else page.locator("button").filter(has=_ligature(page, "arrow_forward")).first
            )
            await self._await_submit_enabled(
                page,
                submit,
                missing=(
                    "migrated host: the submit button "
                    f"({submit_selector or 'arrow_forward'}) is missing "
                    "after the prompt was typed (host=migrated)"
                ),
                disabled=(
                    "migrated host: the submit button "
                    f"({submit_selector or 'arrow_forward'}) stayed disabled for "
                    f"{SUBMIT_ENABLE_BUDGET_S:.0f}s after the prompt was typed (host=migrated)"
                ),
            )
            deadline = time.monotonic() + poll_timeout_s
            clicked_at = time.time()
            # The credit-spending click: a bare timeout here leaves "did it submit?"
            # unanswerable, which is the worst place in this driver to lose attribution.
            # #1761: from here on, Flow may have accepted the submit.
            with _closed_after_click(page, before_click) as closed:
                await self._click(page, submit, named=SUBMIT_BUTTON, timeout=5000)
                log.info("migrated.submit_clicked")
                budget = min(SUBMIT_REPLY_BUDGET_S, poll_timeout_s)
                await _wait_for_outcome(
                    {submitted, candidate_seen, closed},
                    route_error,
                    submit_left,
                    budget,
                    submit_refused,
                )
                if by_prompt is not None and by_prompt.candidates and not submitted.done():
                    await _wait_for_outcome(
                        {submitted, candidate_seen, closed},
                        route_error,
                        submit_left,
                        deadline - time.monotonic(),
                        submit_refused,
                    )
                refused = _refused(route_error, submit_left)
                if lost and not submitted.done() and not refused and project_id:
                    # No poll named it (their bodies can be lost too): the project listing,
                    # read in a tab opened only now, after the upload's file chooser is done.
                    listing = await self._read_listing(
                        page,
                        project_id,
                        budget_s=max(0.0, min(LISTING_READ_BUDGET_S, deadline - time.monotonic())),
                    )
                    if by_prompt is not None and not submitted.done():
                        _decide_by_prompt(listing)
                    elif listing is not None and not submitted.done():
                        _adopt(LISTING_RPC, listing)
                if lost and not submitted.done() and not refused:
                    # The clip is being made; a status poll may still name it before the deadline.
                    await _wait_for_outcome(
                        {submitted, closed},
                        route_error,
                        submit_left,
                        deadline - time.monotonic(),
                        submit_refused,
                    )
                # The request is inspected before its reply lands, so a wrong body is
                # named as such and not as whatever the reply then says (#1320).
                await _raise_if_ended(route_error, verdicts, submit_left, closed, (submitted,))
                if not submitted.done() and lost:
                    where = (
                        MIGRATED_PROJECT_URL.format(project_id=project_id) if project_id else "Flow"
                    )
                    raise _outcome_unknown(
                        f"migrated host: the {lost['rpc']} submit reply arrived but its body was "
                        f"unreadable, and no status reply named a clip carrying this run's upload "
                        f"within {poll_timeout_s:.0f}s; it may still finish in {where}"
                    )
                if not submitted.done():
                    raise _outcome_unknown(
                        f"migrated host: no {'/'.join(submit_rpcs)} reply within "
                        f"{budget:.0f}s of clicking submit (rpcs seen: {rpc_log.describe()})"
                    )
            try:
                final = await _finish_submitted(
                    self,
                    page,
                    first=submitted.result(),
                    project_id=project_id,
                    on_started=on_started,
                    status_watch=status_watch,
                    deadline=deadline,
                )
            except Exception as exc:
                # A stray submit that left during the wait outranks how the wait ended;
                # either error names the run's own clip, which Flow may still finish and
                # bill (#1529).
                accepted = [submitted.result().media_id]
                await _raise_if_refused(
                    route_error,
                    verdicts,
                    submit_left,
                    accepted=accepted,
                    recover_hint=CLIP_RECOVER_HINT,
                )
                if isinstance(exc, GFlowError):
                    _note_finished(exc, accepted, CLIP_RECOVER_HINT)
                raise
            # Listeners stay armed through the terminal wait; raise any unguarded verdict
            # recorded there so a late bad submit is not silently dropped (#1518), naming
            # the clip that finished so it can still be downloaded.
            await _raise_if_refused(
                route_error,
                verdicts,
                submit_left,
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
            return final
        finally:
            # A submit reply that failed to parse sets an exception on `submitted`;
            # when the body assertion raised first, nobody read it, and asyncio would
            # log "Future exception was never retrieved" at GC. Consume it.
            if submitted.done() and not submitted.cancelled():
                submitted.exception()
            page.remove_listener("response", on_response)
            page.remove_listener("request", on_request)
            try:
                await page.unroute(BATCHEXECUTE_GLOB, guard)
            except Exception as exc:  # noqa: BLE001 - must not mask the real outcome
                log.debug("migrated.submit_unroute_failed", error=type(exc).__name__)

    async def _read_listing(self, page: Page, project_id: str, *, budget_s: float) -> Any | None:
        """The project's ``Zzl0ze`` payload; see :func:`read_project_listing`."""
        return await read_project_listing(page, project_id, budget_s=budget_s)

    async def _verify_submit_target(self, page: Page, submit: Locator) -> None:
        """Prove the submit button is visible and receives pointer events."""
        try:
            if not await submit.is_visible():
                raise RuntimeError("image submit button is not visible")
            # The JS hit-test reads viewport coordinates; a below-the-fold submit
            # would fail it even though Playwright's click auto-scrolls. Bring the
            # button into the viewport the gate is about to measure.
            await submit.scroll_into_view_if_needed()
            box = await submit.bounding_box()
            if not isinstance(box, dict) or not all(
                isinstance(box.get(key), (int, float)) for key in ("x", "y", "width", "height")
            ):
                raise RuntimeError("image submit button has no usable bounding box")
            state: Any = await page.evaluate(
                """
                ({x, y}) => {
                    // #778's closed vocabulary: tag + framework class tokens. Never the
                    // id or the raw class list, which carry account identifiers (#890).
                    const describe = (element) => {
                        if (!element) return null;
                        const cls = [...element.classList]
                            .filter((c) => /^(cdk|mat|mdc|flow|glue)-/.test(c))
                            .slice(0, 3);
                        return element.tagName.toLowerCase() +
                            (cls.length ? '.' + cls.join('.') : '');
                    };
                    const submit = [...document.querySelectorAll('button')].find((button) =>
                        [...button.querySelectorAll('mat-icon')].some((icon) =>
                            (icon.textContent || '').trim() === 'arrow_forward'));
                    const top = document.elementFromPoint(x, y);
                    const topButton = top?.closest?.('button');
                    const target = Boolean(
                        submit &&
                        (top === submit || submit.contains(top) || topButton === submit)
                    );
                    return {
                        target,
                        top: describe(top),
                    };
                }
                """,
                {
                    "x": float(box["x"]) + float(box["width"]) / 2,
                    "y": float(box["y"]) + float(box["height"]) / 2,
                },
            )
        except UiSelectorDriftError:
            raise
        except Exception as error:
            detail = await self._ui_failure_detail(
                page,
                phase="pre_submit_button_gate",
                selector="button -> arrow_forward",
                detail=(
                    "migrated host: image submit button failed the visibility or pointer "
                    "target check (host=migrated)"
                ),
                error=error,
            )
            raise UiSelectorDriftError(detail=detail) from error
        state_dict: dict[str, Any] = cast(dict[str, Any], state) if isinstance(state, dict) else {}
        if not state_dict.get("target"):
            blocker = state_dict.get("top")
            detail = await self._ui_failure_detail(
                page,
                phase="pre_submit_button_gate",
                selector="button -> arrow_forward",
                detail=(
                    "migrated host: an unexpected element receives pointer events at the "
                    f"image submit target (blocker={blocker}) (host=migrated)"
                ),
                error="submit target is covered",
            )
            raise UiSelectorDriftError(detail=detail)

    async def _await_submit_enabled(
        self, page: Page, submit: Locator, *, disabled: str, missing: str | None = None
    ) -> None:
        """Wait for the submit button to be clickable; nothing has been sent yet (#1320).

        A credit shortfall and a moved frontend look identical here (the button is gone
        or never enables), so each give-up asks which one BEFORE naming a culprit:
        reporting a short balance as selector drift sends the user to file a frontend bug
        that no code change can fix."""
        with nothing_submitted():
            if missing is not None and not await submit.count():
                await _raise_if_out_of_credits(page)
                raise UiSelectorDriftError(detail=missing)
            enable_deadline = time.monotonic() + SUBMIT_ENABLE_BUDGET_S
            while not await submit.is_enabled():
                if time.monotonic() >= enable_deadline:
                    await _raise_if_out_of_credits(page)
                    raise UiSelectorDriftError(detail=disabled)
                await asyncio.sleep(SUBMIT_ENABLE_POLL_S)

    async def _pre_submit_gate(self, page: Page) -> Any:
        """Prove the composer is clear and submit is present and hit-testable.

        Runs before any network observer arms. Enablement is waited on

        downstream by the submit path itself (with the out-of-credits
        interrogation); this gate refuses missing/covered targets first.
        """
        with nothing_submitted():  # #1320: a gate before any request leaves
            await self._dismiss_cookie_bar(page)
            blockers = self._blocking_overlays(page)
            remaining = await blockers.count()
            if remaining:
                detail = await self._ui_failure_detail(
                    page,
                    phase="pre_submit_overlay_gate",
                    selector=VISIBLE_OVERLAY,
                    detail=(
                        f"migrated host: {remaining} blocking overlay(s) remain before image "
                        "Generate (host=migrated)"
                    ),
                    error=f"{remaining} blocking overlay(s)",
                )
                raise UiSelectorDriftError(detail=detail)
            submit = page.locator("button").filter(has=_ligature(page, "arrow_forward")).first
            if not await submit.count():
                await _raise_if_out_of_credits(page)
                detail = await self._ui_failure_detail(
                    page,
                    phase="pre_submit_button_gate",
                    selector="button -> arrow_forward",
                    detail="migrated host: image submit button is missing (host=migrated)",
                    error="submit button missing",
                )
                raise UiSelectorDriftError(detail=detail)
            await self._verify_submit_target(page, submit)
            return submit

    async def submit_images_and_observe(
        self,
        page: Page,
        request: GenerateImageRequest,
        *,
        reference_ids: tuple[str, ...] = (),
        entity_ids: tuple[str, ...] = (),
        before_click: Callable[[], None] | None = None,
    ) -> list[GeneratedImage]:
        """Submit Image mode and decode the completed ``ogiZ0b`` reply.

        ``reference_ids`` (media) and ``entity_ids`` (characters) are the EXACT reference
        set the submit may carry: missing or extra ids abort it before Flow acts (#723).
        """
        # Complete all UI gates before registering network observers or clicking
        # Generate. A deterministic DOM failure therefore cannot spend a request or
        # enter the transport retry loop.
        submit = await self._pre_submit_gate(page)
        loop = asyncio.get_running_loop()
        result: asyncio.Future[list[GeneratedImage]] = loop.create_future()
        route_error: asyncio.Future[WireFormatError] = loop.create_future()
        body_lost: asyncio.Future[None] = loop.create_future()
        grid = await _grid_images(page)
        # References and characters already exist; a late-listed upload is not output.
        baseline = None if grid is None else {*grid, *reference_ids, *entity_ids}

        guarded = bool(reference_ids or entity_ids)
        verdicts = _VerdictTracker(guarded=guarded)
        submit_left = asyncio.Event()  # the image submit passed the guard: Flow may bill it

        def problem_of(raw: Any) -> str | None:
            return _image_body_problem(request_body(raw), reference_ids, request.model, entity_ids)

        on_request = _image_request_listener(
            route_error, verdicts, guarded=guarded, problem_of=problem_of
        )

        async def on_response(response: Any) -> None:
            url = str(getattr(response, "url", ""))
            if IMAGE_SUBMIT_RPC not in url_rpcids(url) or result.done() or body_lost.done():
                return
            status = int(getattr(response, "status", 0) or 0)
            if status != 200:
                result.set_exception(
                    WireFormatError(
                        detail=f"migrated image submit answered HTTP {status}",
                        status=status,
                        route=f"batchexecute:{IMAGE_SUBMIT_RPC}",
                    )
                )
                return
            try:
                text = await response.text()
            except Exception:  # noqa: BLE001 - a raw Playwright error here was retried (#1010)
                # #1075: the image was made; read it off the grid instead of the reply.
                body_lost.set_result(None)
                return
            try:
                images = ogiz0b_reply_images(text, request)
            except Exception as exc:  # noqa: BLE001 - delivered through the waiting future
                result.set_exception(exc)
                return
            result.set_result(images)

        def _judge_image(raw_request: Any, problem: str | None) -> None:
            verdicts.judged(raw_request, aborted=problem is not None)
            if problem is None:
                submit_left.set()
            elif not route_error.done():  # before the abort is awaited (#1529)
                route_error.set_result(_aborted_before_send(problem, IMAGE_SUBMIT_RPC))

        async def guard(route: Any, raw_request: Any) -> None:
            try:
                problem = await _guard_image_submit(
                    route,
                    raw_request,
                    reference_ids,
                    request.model,
                    entity_ids,
                    on_judged=lambda problem: _judge_image(raw_request, problem),
                )
            except Exception:
                _unconfirmed(route_error)
                raise
            found = _image_body_references(request_body(raw_request))
            log.info(
                "migrated.image_submit_guarded",
                outcome="aborted" if problem else "passed",
                references=len(reference_ids),
                characters=len(entity_ids),
                # What the body actually carried, per slot (#723: extras rode slot 2).
                body_media=None if found is None else len(found[0]),
                body_characters=None if found is None else len(found[1]),
            )

        # The frontend some accounts are served since 2026-12-10 submits on ``Z9cAtf``
        # and delivers the image on ``iFxMud`` status replies (#1954).
        status = _StatusWire(
            request,
            result,
            body_lost,
            verdicts,
            submit_left,
            known={*(baseline or ()), *reference_ids, *entity_ids},
            attached=(*reference_ids, *entity_ids),
            baseline_read=baseline is not None,
        )

        listeners = {
            "request": (on_request, status.on_request),
            "response": (on_response, status.on_response),
        }
        _listen(page.on, listeners)
        try:
            if guarded:
                await page.route(_is_image_submit, guard)
            await self._await_submit_enabled(
                page, submit, disabled="migrated host: image submit stayed disabled (host=migrated)"
            )
            # #1761: from here on, Flow may have accepted the submit.
            with _closed_after_click(page, before_click) as closed:
                await self._click(page, submit, named=SUBMIT_BUTTON, timeout=5000)
                await _wait_for_outcome(
                    {result, body_lost, closed}, route_error, submit_left, IMAGE_REPLY_BUDGET_S
                )
                status.settle_partial()
                await _raise_if_ended(
                    route_error,
                    verdicts,
                    submit_left,
                    closed,
                    (result,),  # a lost body is no reply: a closed page still ends the run
                    accepted=_accepted(result, _image_ids),
                )
                if body_lost.done():
                    try:
                        images = await _recover_images(page, request, baseline)
                    except Exception:
                        await verdicts.raise_unguarded()
                        raise
                    await _raise_if_refused(
                        route_error, verdicts, submit_left, accepted=_image_ids(images)
                    )
                    return images
                if not result.done():
                    raise _outcome_unknown(
                        f"migrated host: no {IMAGE_SUBMIT_RPC} or {IMAGE_STATUS_RPC} image "
                        f"result within {IMAGE_REPLY_BUDGET_S:.0f}s of clicking submit"
                    )
                return result.result()
        finally:
            # Consume the future's exception even on the paths that never read it
            # (a route error raised first, a timeout): otherwise asyncio logs
            # "exception was never retrieved" at GC, in a process that has already
            # reported a different, correct error. Not a no-op — do not delete.
            if result.done() and not result.cancelled():
                result.exception()
            _listen(page.remove_listener, listeners)
            if guarded:
                try:
                    await page.unroute(_is_image_submit, guard)
                except Exception as exc:  # noqa: BLE001 - must not mask the real outcome
                    log.debug("migrated.image_submit_unroute_failed", error=type(exc).__name__)

    @staticmethod
    async def _await_terminal(
        terminal: asyncio.Future[GenerationRecord],
        done_no_url: asyncio.Future[GenerationRecord],
        *,
        deadline: float,
        workflow_id: str,
    ) -> GenerationRecord:
        """Wait for a terminal record; a done-without-URL record buys a short grace
        for the one that carries the URL, then stands on its own."""
        remaining = max(deadline - time.monotonic(), 0.01)
        done, _ = await asyncio.wait(
            {terminal, done_no_url}, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
        )
        if terminal.done():
            return terminal.result()
        if not done:
            raise _outcome_unknown(
                f"migrated host: generation {workflow_id} was not terminal within the poll timeout"
            )
        grace = min(RESULT_URL_GRACE_S, max(deadline - time.monotonic(), 0.01))
        try:
            return await asyncio.wait_for(terminal, timeout=grace)
        except TimeoutError:
            log.info("migrated.result_url_not_observed", grace_s=grace)
            return done_no_url.result()


def _without_listing_url(rec: GenerationRecord) -> GenerationRecord:
    """The listing's URL is an unsigned lh3 rendition that answers 302 (#948); without it
    the download takes the clip route, which fetches a signed one."""
    return replace(rec, video_url=None)  # NOSONAR(S5886) - replace() keeps the type


@dataclass
class _StatusWatch:
    """Tracks post-submit ``jwpduf``/``as29s`` health and recovers from ``Zzl0ze`` (#1484)."""

    terminal: asyncio.Future[GenerationRecord]
    done_no_url: asyncio.Future[GenerationRecord]
    workflow: dict[str, str]
    #: Set once a status body is lost; stays set, since a later readable frame can be a
    #: stale running one while the terminal poll that matters was the one lost.
    status_lost: asyncio.Event = field(default_factory=asyncio.Event)
    seen: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def settled(self) -> bool:
        return self.terminal.done() or self.done_no_url.done()

    def settle(self, rec: GenerationRecord) -> None:
        if rec.is_failed or (rec.is_done and rec.video_url):
            if not self.terminal.done():
                self.terminal.set_result(rec)
        elif rec.is_done and not self.done_no_url.done():
            self.done_no_url.set_result(rec)

    def note_unreadable(self, rpcid: str | None) -> None:
        if rpcid in STATUS_RPCS and self.workflow and not self.settled:
            self.status_lost.set()
            self.seen.set()  # an evicted poll is still Flow polling, not silence

    def settle_from_listing(self, rec: GenerationRecord) -> None:
        """Settle on a terminal listing record; no signed URL can follow it."""
        if not self.terminal.done():
            self.terminal.set_result(_without_listing_url(rec))

    def note_frame(self, rid: str, payload: Any) -> None:
        try:
            rec = generation_record(rid, payload, workflow_id=self.workflow["id"])
        except WireFormatError:
            return
        self.seen.set()
        log.info("migrated.status", rpc=rid, status=rec.status, bytes=rec.size_bytes)
        self.settle(rec)

    async def went_quiet(self, window_s: float, deadline: float) -> bool:
        """Wait until no status poll, readable or not, arrives for ``window_s``; ``False`` if the
        run settles or the deadline passes first. Flow polls every ~5 s while it works."""
        while not self.settled and time.monotonic() < deadline:
            self.seen.clear()
            await self.wait_until(self.seen, min(time.monotonic() + window_s, deadline))
            if not self.seen.is_set():
                return not self.settled and time.monotonic() < deadline
        return False

    async def wait_until(self, event: asyncio.Event, until: float) -> None:
        """Wait for ``event``, the run settling, or the monotonic time ``until``."""
        left_s = until - time.monotonic()
        if self.settled or left_s <= 0:
            return
        task = asyncio.create_task(event.wait())
        try:
            await asyncio.wait(
                {self.terminal, self.done_no_url, task},
                timeout=left_s,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            task.cancel()


@dataclass
class _ListingRecovery:
    """Settles a run from ``Zzl0ze`` when its status replies are lost, at a bounded rate."""

    composer: SubmitObserveMixin
    page: Page
    project_id: str | None
    workflow_id: str
    status_watch: _StatusWatch
    reads: int = 0
    last_read: float = float("-inf")

    @property
    def can_read(self) -> bool:
        return bool(self.project_id) and self.reads < LISTING_REREADS_MAX

    async def read_if_due(self, deadline: float) -> None:
        """Read once the interval since the last read is up, unless a poll comes first;
        the last read is kept for the poll deadline."""
        if self.reads >= LISTING_REREADS_MAX - 1:
            return
        # Flow sends no poll after the terminal one, so a loss inside the interval waits
        # it out rather than leaving the finished clip to the deadline read.
        due_in = LISTING_REREAD_INTERVAL_S - (time.monotonic() - self.last_read)
        watch = self.status_watch
        await watch.wait_until(watch.seen, min(time.monotonic() + due_in, deadline))
        if not watch.seen.is_set():
            await self.read(min(LISTING_READ_BUDGET_S, deadline - time.monotonic()))

    async def read(self, budget_s: float) -> None:
        """Read ``Zzl0ze`` once and settle the run if the listing reports it terminal."""
        if not self.can_read or self.status_watch.settled or budget_s <= 0:
            return
        self.reads += 1
        self.last_read = time.monotonic()
        assert self.project_id is not None  # noqa: S101 - checked by can_read
        listing = await self.composer._read_listing(self.page, self.project_id, budget_s=budget_s)
        if listing is None or self.status_watch.settled:
            return
        try:
            rec = generation_record(LISTING_RPC, listing, workflow_id=self.workflow_id)
        except WireFormatError:
            return
        if rec.is_done or rec.is_failed:
            log.info("migrated.status", rpc=LISTING_RPC, status=rec.status, bytes=rec.size_bytes)
            self.status_watch.settle_from_listing(rec)


async def _finish_submitted(
    composer: SubmitObserveMixin,
    page: Page,
    *,
    first: GenerationRecord,
    project_id: str | None,
    on_started: VideoStartedCallback | None,
    status_watch: _StatusWatch,
    deadline: float,
) -> GenerationRecord:
    """Fire ``on_started``, then wait for a terminal poll or recover from ``Zzl0ze`` (#1484)."""
    resolved_project_id = project_id or first.project_id
    started = VideoStarted(
        media_id=first.media_id,
        project_id=resolved_project_id,
        flow_operation_id=first.workflow_id,
        workflow_id=first.workflow_id,
    )
    if on_started is not None:
        maybe = on_started(started)
        if asyncio.iscoroutine(maybe):
            await maybe
    listing = _ListingRecovery(composer, page, resolved_project_id, first.workflow_id, status_watch)
    while not status_watch.settled and time.monotonic() < deadline:
        await status_watch.wait_until(status_watch.status_lost, deadline)
        # Once a status body is lost, polls going quiet is the sign the lost one was the
        # terminal poll: Flow sends none after it.
        if status_watch.status_lost.is_set() and await status_watch.went_quiet(
            RESULT_URL_GRACE_S, deadline
        ):
            await listing.read_if_due(deadline)
    # A last look past the poll deadline (up to LISTING_READ_BUDGET_S more): the clip is
    # billed, and the listing is the only record left once its polls stopped arriving.
    await listing.read(LISTING_READ_BUDGET_S)
    return await composer._await_terminal(
        status_watch.terminal,
        status_watch.done_no_url,
        deadline=deadline,
        workflow_id=first.workflow_id,
    )


async def read_project_listing(page: Page, project_id: str, *, budget_s: float) -> Any | None:
    """The project's ``Zzl0ze`` payload, read in a second tab; ``None`` if none came.

    Module-level since #1354: the agent-only composer reads it too.

    A second tab, because the generating page must not navigate mid-generation, and
    its own first-load listing was not observed to answer (spike 2026-10-27)."""
    got: asyncio.Future[Any] = asyncio.get_running_loop().create_future()

    async def on_response(response: Any) -> None:
        if got.done() or LISTING_RPC not in str(getattr(response, "url", "")):
            return
        try:
            text = await response.text()
        except Exception:  # noqa: BLE001 - a lost body leaves the fallback empty
            return
        for rid, payload in parse_frames(text):
            if rid == LISTING_RPC and not got.done():
                got.set_result(payload)

    from gflow_cli.api._engine import retryable_engine_errors  # noqa: PLC0415 - as _common

    if budget_s <= 0:  # goto(timeout=0) would wait without limit
        return None
    engine_errors = retryable_engine_errors()  # patchright's Error is a separate class
    end = time.monotonic() + budget_s
    tab: Page | None = None
    try:
        tab = await page.context.new_page()
        tab.on("response", on_response)
        await tab.goto(
            MIGRATED_PROJECT_URL.format(project_id=project_id),
            wait_until="domcontentloaded",
            timeout=budget_s * 1000,
        )
        return await asyncio.wait_for(got, max(0.0, end - time.monotonic()))
    # Engine TimeoutErrors are not the builtin one. Any failure here leaves the
    # caller's exit 9, which names the project; this runs after Flow has billed.
    except (TimeoutError, *engine_errors) as exc:
        log.warning(
            "migrated.video_listing_unanswered", budget_s=budget_s, error=type(exc).__name__
        )
        return None
    finally:
        if tab is not None:
            with contextlib.suppress(*engine_errors):
                await tab.close()
