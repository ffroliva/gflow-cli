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

import structlog

from gflow_cli.api._flow_session import _is_target_closed  # pyright: ignore[reportPrivateUsage]
from gflow_cli.api.dto import GeneratedImage
from gflow_cli.api.submit_policy import mark_possibly_billed
from gflow_cli.api.submit_policy import note_finished as _note_finished
from gflow_cli.api.transports._mc_channel_refusal import ChannelRefusalWatch
from gflow_cli.api.transports._mc_common import (
    _CARET_TO_END_JS,
    ABORTED_BEFORE_SEND,
    AGENT_COMPOSER_ERROR,
    AGENT_COMPOSER_ERROR_POLL_S,
    COMPOSER,
    COMPOSER_CHIP_SELECTORS,
    DIRECT_COMMAND_SUBMIT_RPC,
    IMAGE_REPLY_BUDGET_S,
    IMAGE_STATUS_RPC,
    IMAGE_STATUS_SUBMIT_RPC,
    IMAGE_SUBMIT_RPC,
    LISTING_READ_BUDGET_S,
    LISTING_RPC,
    MIGRATED_PROJECT_URL,
    RESULT_URL_GRACE_S,
    STATUS_RPCS,
    SUBMIT_BUTTON,
    SUBMIT_ENABLE_BUDGET_S,
    SUBMIT_ENABLE_POLL_S,
    SUBMIT_REPLY_BUDGET_S,
    SUBMIT_RPCS,
    VISIBLE_OVERLAY,
    _grid_images,
    _guard_image_submit,
    _image_body_problem,
    _image_body_references,
    _ligature,
    _outcome_unknown,
    _raise_if_out_of_credits,
    _recover_images,
    _submit_body_problem,
    carries_rpc,
    request_body,
    url_rpcids,
)
from gflow_cli.api.transports._mc_mention import MentionMixin
from gflow_cli.api.transports._mc_page_guards import insert_prompt_text
from gflow_cli.api.transports._mc_refusal import _submit_refusal
from gflow_cli.api.transports.batchexecute import (
    GenerationRecord,
    RpcError,
    generation_record,
    image_records,
    parse_frames,
    rpc_errors,
)
from gflow_cli.api.video import VideoStarted
from gflow_cli.errors import (
    GFlowError,
    TransportTimeoutError,
    UiSelectorDriftError,
    WafRejectionError,
    WireFormatError,
    nothing_submitted,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Sequence

    from playwright.async_api import Locator, Page

    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.api.video import VideoStartedCallback

log = structlog.get_logger(__name__)

#: Ends the reply wait early: ``None`` when the page closed, else the error to raise.
Ended = asyncio.Future[TransportTimeoutError | WafRejectionError | None]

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
        self._judged: dict[int, tuple[Any, bool]] = {}  # id(request) -> (request, aborted)
        self._changed = asyncio.Event()

    def record(self, request: Any, verdict: GFlowError) -> None:
        self._verdicts.append((request, verdict))

    def judged(self, request: Any, *, aborted: bool) -> None:
        self._judged[id(request)] = (request, aborted)
        self._changed.set()

    def _awaiting_guard(self) -> bool:
        return self._guarded and any(id(req) not in self._judged for req, _ in self._verdicts)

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
            if not self._judged.get(id(request), (request, False))[1]:
                _note_finished(verdict, completed_media_ids, recover_hint)
                raise verdict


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
    closed: Ended,
    outcomes: Sequence[asyncio.Future[Any]],
    *,
    accepted: Sequence[str] | None = None,
    replied: Sequence[asyncio.Future[Any]] = (),
) -> None:
    """:func:`_raise_if_refused`, then a page that closed before any of ``outcomes``, or a
    composer that reported an error before any of ``outcomes`` or ``replied``."""
    await _raise_if_refused(route_error, verdicts, submit_left, accepted=accepted)
    if not closed.done() or any(f.done() for f in outcomes):
        return
    composer_error = closed.result()
    if composer_error is None:
        raise _page_closed()
    if not any(f.done() for f in replied):
        raise composer_error


def _is_image_submit(url: str) -> bool:
    return IMAGE_SUBMIT_RPC in url_rpcids(url)


def _raise_stated_refusal(closed: Ended, lost: Exception) -> None:
    """A lost reply hid the refusal Flow stated; nothing came, so it is the outcome (#2226)."""
    stated = closed.result() if closed.done() else None
    if isinstance(stated, WafRejectionError):
        raise stated from lost


async def _raise_known_outcome(verdicts: Any, closed: Ended, lost: Exception) -> None:
    await verdicts.raise_unguarded()
    _raise_stated_refusal(closed, lost)


def _composer_error() -> TransportTimeoutError:
    """Flow's agent composer showed its error row before a usable reply was seen (#2168).

    Whether it billed is not known from the page, so the outcome stays the one a reply
    timeout reports, without the wait."""
    unknown = _outcome_unknown(
        "migrated host: Flow's composer showed an error before gflow saw a usable reply "
        "for this run"
    )
    unknown.next_action = "reconcile"
    return unknown


# Flow's composer card shows one response header, the latest run's. A row already visible
# when the watch starts is the earlier run's: a visible row counts only after a poll has
# seen the card without one, so an unchanged row Flow renders again is not taken for new.
_COMPOSER_ERROR_ARM_JS = """sel => {
  const shown = [...document.querySelectorAll(sel)].some(e => e.checkVisibility());
  window.__gflowComposerErrorArmed = !shown;
}"""

#: True on the agent composer, whose card holds the error row and whose channel carries the
#: refusal: a classic page gets no CDP session.
_AGENT_LAYOUT_JS = "() => document.querySelector('flow-creative-agent-prompt-box') !== null"

_NEW_COMPOSER_ERROR_JS = """sel => {
  const shown = [...document.querySelectorAll(sel)].some(e => e.checkVisibility());
  if (window.__gflowComposerErrorArmed !== true) {
    window.__gflowComposerErrorArmed = !shown;
    return false;
  }
  return shown;
}"""


async def _poll_composer_error(
    page: Page, ended: Ended, lost: Callable[[], bool] = lambda: False
) -> None:
    """Set ``ended`` to :func:`_composer_error` once this run's error row is visible.

    If the page cannot be read, the watch stops and the reply wait continues as before."""
    try:
        while not ended.done():
            await asyncio.sleep(AGENT_COMPOSER_ERROR_POLL_S)
            if await page.evaluate(_NEW_COMPOSER_ERROR_JS, AGENT_COMPOSER_ERROR):
                if not ended.done() and not lost():
                    log.warning("migrated.composer_error_row")
                    ended.set_result(_composer_error())
                return
    except Exception as exc:  # noqa: BLE001 - the reply wait still bounds the run
        log.debug("migrated.composer_error_watch_failed", error=type(exc).__name__)


@contextlib.asynccontextmanager
async def _closed_or_composer_error(
    page: Page,
    before_click: Callable[[], None] | None = None,
    lost: Callable[[], bool] = lambda: False,
    *,
    watch: bool = True,
) -> AsyncGenerator[Ended]:
    """:func:`_closed_after_click`, whose future the composer's error row, or a refusal read
    from the agent channel, also sets (#2168, #2226).

    Once ``lost()`` says a reply arrived with an unreadable body, the row is ignored: that
    run may be billed, and a status reply can still deliver it.

    ``watch=False`` leaves the row alone: a run of several images ends on its replies, as
    a run of several clips does, because one row does not say the others will not arrive.

    On the agent composer the channel's stream is read too (#2226): a stated reCAPTCHA refusal
    ends the wait as the classic layout's ``WafRejectionError``. Only a single-result run is
    watched, and a classic page opens no CDP session.

    The card and the layout are read, and the CDP session is opened, before ``before_click``
    runs, so nothing is awaited between it and the click. If the card cannot be read, the
    reply wait runs unwatched, as before. The watch task is awaited on exit."""
    agent = False
    if watch:
        try:
            await page.evaluate(_COMPOSER_ERROR_ARM_JS, AGENT_COMPOSER_ERROR)
        except Exception as exc:  # noqa: BLE001 - without a first read the wait runs unwatched
            log.debug("migrated.composer_error_watch_failed", error=type(exc).__name__)
            watch = False
    if not watch:
        with _closed_after_click(page, before_click) as closed:
            yield closed
        return
    with contextlib.suppress(Exception):  # a page that cannot be read is not the agent layout
        agent = bool(await page.evaluate(_AGENT_LAYOUT_JS))
    async with contextlib.AsyncExitStack() as stack:
        channel = await stack.enter_async_context(ChannelRefusalWatch(page)) if agent else None
        with _closed_after_click(page, before_click) as closed:
            if channel is not None:
                channel.ended = closed
            poll = asyncio.get_running_loop().create_task(_poll_composer_error(page, closed, lost))
            try:
                yield closed
            finally:
                poll.cancel()
                await asyncio.wait({poll})


@contextlib.contextmanager
def _closed_after_click(
    page: Page, before_click: Callable[[], None] | None = None
) -> Generator[Ended]:
    """Report a closed page inside as :func:`_page_closed`; any other failure travels
    unchanged. Yields a future set by the page's ``close`` event (or, under
    :func:`_closed_or_composer_error`, to the composer's error or a channel refusal): a click
    that lands before the page closes raises nothing, and the reply wait would sit out its
    budget.

    ``before_click`` runs on entry, the last step before gflow's own submit click."""
    if before_click is not None:
        before_click()
    closed: Ended = asyncio.get_running_loop().create_future()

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


def _unconfirmed(route_error: asyncio.Future[Any]) -> None:
    """A route that failed to settle may have let its request out: the recorded refusal
    no longer proves nothing was billed."""
    if route_error.done():
        recorded: GFlowError = route_error.result()
        recorded.charged, recorded.next_action, recorded.retryable = "maybe", "reconcile", False
        recorded.remediation = ABORT_UNCONFIRMED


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


#: ``Z9cAtf`` / ``bOKtO`` / ``iFxMud`` (#1954, #2109): other accounts are still served
#: ``ogiZ0b``, so the observer accepts both.
_IMAGE_SUBMIT_WIRE_RPCS = frozenset((IMAGE_STATUS_SUBMIT_RPC, DIRECT_COMMAND_SUBMIT_RPC))
_STATUS_IMAGE_RPCS = (IMAGE_STATUS_SUBMIT_RPC, DIRECT_COMMAND_SUBMIT_RPC, IMAGE_STATUS_RPC)
_STATUS_IMAGE_RPC_SET = frozenset(_STATUS_IMAGE_RPCS)
_ASB_URL = re.compile(r"https://lh3\.googleusercontent\.com/asb/[A-Za-z0-9_-]+")
_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_REASON_RE = re.compile(r"PUBLIC_ERROR_[A-Z0-9_]{1,80}")
_DIMS = re.compile(r"\[(\d{3,4})\s*,\s*(\d{3,4})\]")
_MIN_SIDE, _MAX_SIDE = 256, 8192
# A bare-name ``cast(...)`` target so the quoted ``"list[object]"`` is not repeated
# (SonarCloud S1192); the alias also keeps ruff's TC006 quiet at the call sites.
_ObjList = list[object]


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
    if isinstance(head, list) and len(cast(_ObjList, head)) == 3:
        return _uuid_triple(cast(_ObjList, head))
    return _uuid_triple(node)


def _walk_status_records(
    node: object,
    records: list[tuple[tuple[str, str, str], Sequence[object]]],
    orphan_urls: list[str],
) -> None:
    if isinstance(node, list):
        items = cast(_ObjList, node)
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


def _status_records(
    text: str, request: GenerateImageRequest, undecided: bool = True
) -> list[_StatusRecord]:
    """Finished images in a ``Z9cAtf``/``iFxMud`` reply; raises a refusal it states.

    A recognised refusal stands even beside a status payload (the reply does not say whose it is
    until the run is settled): the error then reads as possibly billed, so the user checks the
    project. An unrecognised one ends the run only while ``undecided``: no payload in this reply,
    one submit sent, none accepted.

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
    for rpcid in (IMAGE_STATUS_SUBMIT_RPC, DIRECT_COMMAND_SUBMIT_RPC, IMAGE_STATUS_RPC):
        refusal = _submit_refusal(text, (rpcid,), generation_record_exempts=False)
        if refusal is None:
            continue
        # An iFxMud refusal follows an accepted Z9cAtf/bOKtO submit; any status payload counts.
        if rpcid == IMAGE_STATUS_RPC or frames:
            mark_possibly_billed(refusal)
        raise refusal
    if not frames and undecided:
        _raise_unknown_submit_refusal(text)
    return records


def _public_reason(err: RpcError) -> str | None:
    """Flow's reason code: error details also carry free text, only PUBLIC_ERROR is a reason."""
    return next((r for r in err.reasons if _REASON_RE.fullmatch(r)), None)


def _refuses_submit(text: str) -> bool:
    """A submit reply that only refuses; it must not count as the accepted one (#2059)."""
    return any(
        err.rpcid in _IMAGE_SUBMIT_WIRE_RPCS and _public_reason(err) for err in rpc_errors(text)
    ) and not any(
        rpcid in _IMAGE_SUBMIT_WIRE_RPCS and payload is not None
        for rpcid, payload in parse_frames(text)
    )


def _raise_unknown_submit_refusal(text: str) -> None:
    """An unrecognised reason on the run's only submit ends the run (#2059). On a poll, after
    an accepted submit or with several submits, it does not: a later poll can carry the image."""
    for err in rpc_errors(text):
        reason = _public_reason(err)
        if err.rpcid in _IMAGE_SUBMIT_WIRE_RPCS and reason:
            raise WireFormatError(
                detail=f"Flow refused the image request: {reason} (gRPC {err.code})",
                route=f"batchexecute:{err.rpcid}",
                remediation_hint=(
                    "Check the project before you retry: Flow may have made the image. "
                    "Please report the reason at https://github.com/ffroliva/gflow-cli/issues."
                ),
            )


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
    submits: int = 0
    seen: dict[str, _StatusRecord] = field(default_factory=dict[str, _StatusRecord])
    images: dict[str, GeneratedImage] = field(default_factory=dict[str, GeneratedImage])

    def on_request(self, raw_request: Any) -> None:
        if not carries_rpc(raw_request, _IMAGE_SUBMIT_WIRE_RPCS):
            return
        self.submits += 1
        self.submit_seen.set()
        # No route guard reads this body: judged here so the run does not wait for one.
        self.verdicts.judged(raw_request, aborted=False)
        self.submit_left.set()
        if not carries_rpc(raw_request, frozenset((IMAGE_STATUS_SUBMIT_RPC,))):
            return
        problem = _status_submit_problem(request_body(raw_request), self.attached)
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
        if record.rpcid in _IMAGE_SUBMIT_WIRE_RPCS or {image.workflow_id, image.media_name} & (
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
        """No later refusal can claim uncharged after this watcher saw acceptance, nor while
        another submit of this run may still be billed."""
        if self.submit_reply_read or self.images or self.submits > 1:
            mark_possibly_billed(error)

    async def on_response(self, response: Any) -> None:
        result = self.result
        if result.done() or self.body_lost.done() or not self.submit_seen.is_set():
            return
        rpcids = url_rpcids(str(getattr(response, "url", "")))
        if _STATUS_IMAGE_RPC_SET.isdisjoint(rpcids):
            return
        is_submit_rpc = not _IMAGE_SUBMIT_WIRE_RPCS.isdisjoint(rpcids)
        status = int(getattr(response, "status", 0) or 0)
        if status != 200:  # noqa: PLR2004
            if is_submit_rpc:  # the submit failed; a failed poll did not
                result.set_exception(_failed_status_submit(status))
            return
        try:
            text = await response.text()
            # Replies are read in no fixed order, so with several submits an unknown refusal
            # cannot be told apart from the accepted one's verdict.
            # shortcut: a run of several submits, all refused, still waits out its budget;
            # upgrade by matching replies to requests when two submits are measured.
            undecided = not self.submit_reply_read and self.submits == 1
            records = _status_records(text, self.request, undecided)
        except Exception as exc:  # noqa: BLE001 - delivered through the waiting future
            if result.done() or self.body_lost.done():
                return  # the other wire settled the run while this body was read
            if isinstance(exc, GFlowError):
                self._mark_refusal_if_accepted(exc)
                result.set_exception(exc)
            elif is_submit_rpc:  # #1075: read the image off the grid
                self.body_lost.set_result(None)
            return  # an unreadable poll: a later status reply carries the image again
        is_submit = is_submit_rpc and not _refuses_submit(text)
        self._take(records, _UUID_RE.findall(text) if is_submit else None)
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
    from gflow_cli.api._flow_characters import (  # noqa: PLC0415 - cycle
        _full_size_media_url,  # pyright: ignore[reportPrivateUsage]
    )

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
            # #2086: details[13] is the bare /asb/ token, which redirects to a 512 px
            # preview — the status path's rule (=s0 = original size), applied here too.
            fife_url=_full_size_media_url(record.image_url),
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

    async def _observe_video_submits(self, **kwargs: Any) -> list[GenerationRecord]:
        from gflow_cli.api.transports._mc_multi_submit import (  # noqa: PLC0415
            SubmitConfig,
            VideoSubmitSession,
        )

        cfg = SubmitConfig(composer=self, **kwargs)
        return await VideoSubmitSession(cfg).run()

    async def submit_and_observe(  # noqa: PLR0913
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
        adopt_edit_of: str | None = None,
        expect_prompt: str | None = None,
        before_click: Callable[[], None] | None = None,
    ) -> GenerationRecord:
        """Click submit, then read the page's own submit / ``jwpduf`` / ``as29s``
        replies until the record is terminal. Fires ``on_started`` as soon as the
        submit reply names the media id — before the poll, as the labs path does."""
        records = await self._observe_video_submits(
            page=page,
            poll_timeout_s=poll_timeout_s,
            on_started=on_started,
            project_id=project_id,
            expect_media_id=expect_media_id,
            expect_end_media_id=expect_end_media_id,
            expect_reference_ids=expect_reference_ids,
            submit_rpcs=submit_rpcs,
            submit_selector=submit_selector,
            request_check=request_check,
            adopt_ids=adopt_ids,
            adopt_prompt=adopt_prompt,
            adopt_edit_of=adopt_edit_of,
            expect_prompt=expect_prompt,
            before_click=before_click,
            expected_count=1,
            multi=False,
            enable_budget_s=SUBMIT_ENABLE_BUDGET_S,
            reply_budget_s=SUBMIT_REPLY_BUDGET_S,
            body_problem_fn=_submit_body_problem,
        )
        return records[0]

    async def submit_and_observe_many(  # noqa: PLR0913
        self,
        page: Page,
        *,
        expected_count: int,
        poll_timeout_s: float,
        on_started: VideoStartedCallback | None,
        project_id: str | None,
        submit_rpcs: tuple[str, ...] = SUBMIT_RPCS,
        submit_selector: str | None = None,
        request_check: Callable[[str, str], GFlowError | None] | None = None,
        entry_counter: Callable[[Sequence[str], str], int] | None = None,
        adopt_ids: tuple[str, ...] = (),
        before_click: Callable[[], None] | None = None,
    ) -> list[GenerationRecord]:
        """Submit once and observe 1..``expected_count`` concurrent generation records."""
        return await self._observe_video_submits(
            page=page,
            poll_timeout_s=poll_timeout_s,
            on_started=on_started,
            project_id=project_id,
            submit_rpcs=submit_rpcs,
            submit_selector=submit_selector,
            request_check=request_check,
            adopt_ids=adopt_ids,
            before_click=before_click,
            expected_count=expected_count,
            entry_counter=entry_counter,
            multi=True,
            enable_budget_s=SUBMIT_ENABLE_BUDGET_S,
            reply_budget_s=SUBMIT_REPLY_BUDGET_S,
            body_problem_fn=_submit_body_problem,
        )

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
            async with _closed_or_composer_error(
                page, before_click, body_lost.done, watch=request.count == 1
            ) as closed:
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
                    replied=(body_lost,),  # but a composer error does not
                )
                if body_lost.done():
                    try:
                        images = await _recover_images(page, request, baseline)
                    except Exception as exc:
                        await _raise_known_outcome(verdicts, closed, exc)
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


async def _finish_submitted(  # pyright: ignore[reportUnusedFunction]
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


_LISTING_TAB_CLOSE_BUDGET_S = 5.0


async def _open_listing_tab(
    page: Page, project_id: str, *, end: float, on_response: Callable[[Any], Awaitable[None]]
) -> Page | None:
    remaining = end - time.monotonic()
    if remaining <= 0:
        return None
    tab = await asyncio.wait_for(page.context.new_page(), timeout=remaining)
    try:
        tab.on("response", on_response)
        remaining = end - time.monotonic()
        if remaining <= 0:
            return tab
        await tab.goto(
            MIGRATED_PROJECT_URL.format(project_id=project_id),
            wait_until="domcontentloaded",
            timeout=remaining * 1000,
        )
        return tab
    except BaseException:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(tab.close(), timeout=_LISTING_TAB_CLOSE_BUDGET_S)
        raise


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
        tab = await _open_listing_tab(page, project_id, end=end, on_response=on_response)
        if tab is None:
            return None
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
            with contextlib.suppress(TimeoutError, *engine_errors):
                await asyncio.wait_for(tab.close(), timeout=_LISTING_TAB_CLOSE_BUDGET_S)
