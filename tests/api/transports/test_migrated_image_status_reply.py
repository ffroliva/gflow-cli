"""The ``Z9cAtf``/``iFxMud`` image wire some flow.google.com accounts are served (#1954).

Since about 2026-12-10 02:20 UTC those accounts submit an image on ``Z9cAtf`` and receive
the finished image on an ``iFxMud`` status reply, so a run that waited for ``ogiZ0b`` timed
out after Flow had made the image. Other accounts are still served ``ogiZ0b``; that path is
pinned in ``test_migrated_composer.py`` and must keep working beside this one.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from gflow_cli.api.image import GenerateImageRequest
from gflow_cli.api.transports import _mc_submit_observe
from gflow_cli.api.transports._mc_common import IMAGE_STATUS_SUBMIT_RPC, SubmitWatch
from gflow_cli.api.transports._mc_submit_observe import status_reply_images
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.errors import (
    ModelQuotaReachedError,
    TransportTimeoutError,
    WafRejectionError,
    WireFormatError,
)
from tests.api.transports.test_migrated_composer import (
    LOST_BODY,
    FakePage,
    FakeResponse,
    _batch_url,
    _frame,
    _image_frame,
    _refusal_status,
    _tile,
)

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "ifxmud_image_status.json").read_text("utf-8")
)
MEDIA = "11111111-1111-4111-8111-111111111111"
WORKFLOW = "33333333-3333-4333-8333-333333333333"
REF = "44444444-4444-4444-8444-444444444444"
ASB = "https://lh3.googleusercontent.com/asb/AF1QipTestToken_abc-123"
PROJECT = "22222222-2222-4222-8222-222222222222"
OTHER = "66666666-6666-4666-8666-666666666666"
SECOND = "55555555-5555-4555-8555-555555555555"


def _status(name: str, rpcid: str = "iFxMud") -> tuple[str, str]:
    return (_batch_url(rpcid), _frame(rpcid, FIXTURE[name]))


def _page(*responses: tuple[str, ...], submit_body: str = "f.req=Z9cAtf") -> FakePage:
    page = FakePage()
    page.dom.prompt = "a blue cup"
    page.scripted_request = ("Z9cAtf", submit_body)
    page.scripted_responses = list(responses)
    return page


def _request(**kw: Any) -> GenerateImageRequest:
    return GenerateImageRequest(prompt="a blue cup", **kw)


@pytest.fixture
def short_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_mc_submit_observe, "IMAGE_REPLY_BUDGET_S", 0.2)


async def test_the_image_is_read_from_the_done_status_reply() -> None:
    page = _page(_status("z9_submitted", "Z9cAtf"), _status("ifx_running"), _status("ifx_done"))

    images = await MigratedComposer().submit_images_and_observe(page, _request())

    assert len(images) == 1
    image = images[0]
    assert (image.media_name, image.workflow_id) == (MEDIA, WORKFLOW)
    # =s0 asks for the original size; the bare token redirects to a 512 px preview.
    assert image.fife_url == ASB + "=s0"
    assert image.dimensions == (768, 1376)
    assert image.model_name_type is None


async def test_a_status_reply_before_this_runs_submit_does_not_settle_it(
    short_budget: None,
) -> None:
    """Without a Z9cAtf of this run, an iFxMud poll may be about any other image."""
    page = _page(_status("ifx_done"))
    page.scripted_request = None

    with pytest.raises(TransportTimeoutError, match="iFxMud"):
        await MigratedComposer().submit_images_and_observe(page, _request())


async def test_an_image_already_on_the_grid_is_not_this_runs_output(short_budget: None) -> None:
    page = _page(_status("z9_submitted", "Z9cAtf"), _status("ifx_done"))
    page.dom.grid_reads = [[_tile(MEDIA)]]

    with pytest.raises(TransportTimeoutError):
        await MigratedComposer().submit_images_and_observe(page, _request())


async def test_the_ogiz0b_reply_still_settles_a_run_on_accounts_served_it() -> None:
    page = _page((_batch_url("ogiZ0b"), _image_frame()))
    page.scripted_request = None

    images = await MigratedComposer().submit_images_and_observe(page, _request())

    assert images[0].fife_url.startswith("https://flow-content.google/image/")


async def test_a_reference_run_whose_submit_carries_the_reference_succeeds() -> None:
    page = _page(_z9_reply(PROJECT), _status("ifx_done"), submit_body=f"f.req=%5B%22{REF}%22%5D")

    images = await MigratedComposer().submit_images_and_observe(
        page, _request(), reference_ids=(REF,)
    )

    assert images[0].media_name == MEDIA


async def test_a_reference_missing_from_the_status_submit_is_raised_naming_the_image() -> None:
    """No route guard reads a Z9cAtf body, so a dropped upload must not come back as i2i."""
    page = _page(_z9_reply(PROJECT), _status("ifx_done"), submit_body="f.req=no-reference-here")

    with pytest.raises(WireFormatError) as info:
        await MigratedComposer().submit_images_and_observe(page, _request(), reference_ids=(REF,))

    assert REF in str(info.value)
    assert MEDIA in str(info.value)  # the image Flow made is named, so it can be kept
    assert info.value.route == "batchexecute:Z9cAtf"


async def test_fewer_images_than_asked_are_returned_at_the_deadline(short_budget: None) -> None:
    page = _page(_status("z9_submitted", "Z9cAtf"), _status("ifx_done"))

    images = await MigratedComposer().submit_images_and_observe(page, _request(count=2))

    assert [i.media_name for i in images] == [MEDIA]


async def test_the_composer_error_row_does_not_cut_a_multi_image_wait_2168(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One image in, the row up, the second still coming: the watch is for one image only."""
    monkeypatch.setattr(_mc_submit_observe, "AGENT_COMPOSER_ERROR_POLL_S", 0.01)
    monkeypatch.setattr(_mc_submit_observe, "IMAGE_REPLY_BUDGET_S", 1.0)
    second = FakeResponse(
        _batch_url("iFxMud"), _frame("iFxMud", [[_record(OTHER, SECOND, ASB + "2")]])
    )
    evaluate = FakePage.evaluate

    async def with_error_row(self: FakePage, expression: str, argument: Any = None) -> Any:
        if expression == _mc_submit_observe._NEW_COMPOSER_ERROR_JS:  # pyright: ignore[reportPrivateUsage]
            return True
        return await evaluate(self, expression, argument)

    monkeypatch.setattr(FakePage, "evaluate", with_error_row)
    page = _page(_z9_reply(PROJECT), _status("ifx_done"))
    submit = page._fire_submit  # pyright: ignore[reportPrivateUsage]

    def submit_then_second() -> None:
        submit()
        asyncio.get_running_loop().call_later(
            0.2,
            page._fire_response,  # pyright: ignore[reportPrivateUsage]
            second,
        )

    page._fire_submit = submit_then_second  # type: ignore[method-assign]

    images = await MigratedComposer().submit_images_and_observe(page, _request(count=2))

    assert [i.media_name for i in images] == [MEDIA, SECOND]


async def test_a_refused_status_submit_is_the_typed_refusal() -> None:
    refusal = [["wrb.fr", "Z9cAtf", None, None, None, _refusal_status("declined:unusual")]]
    page = _page((_batch_url("Z9cAtf"), ")]}'\n\n10\n" + json.dumps(refusal) + "\n"))

    with pytest.raises(WafRejectionError):
        await MigratedComposer().submit_images_and_observe(page, _request())


async def test_a_failed_status_poll_is_not_the_runs_verdict() -> None:
    page = _page((_batch_url("iFxMud"), "", 503), _z9_reply(PROJECT), _status("ifx_done"))

    images = await MigratedComposer().submit_images_and_observe(page, _request())

    assert images[0].media_name == MEDIA


def _record(workflow: str, media: str, url: str | None, size: int = 1024) -> list[Any]:
    done = None if url is None else [[url, [size, size]]]
    return [[media, PROJECT, workflow], 3 if url else 2, done]


def test_a_frame_naming_several_images_pairs_each_url_with_its_own_ids() -> None:
    body = [[_record(WORKFLOW, MEDIA, ASB + "1", 1024), _record(OTHER, SECOND, ASB + "2", 768)]]

    images = status_reply_images(_frame("iFxMud", body), _request(count=2))

    assert [(i.media_name, i.fife_url, i.dimensions) for i in images] == [
        (MEDIA, ASB + "1=s0", (1024, 1024)),
        (SECOND, ASB + "2=s0", (768, 768)),
    ]


def test_a_running_record_listed_first_does_not_lend_its_ids_to_a_finished_one() -> None:
    body = [[_record(OTHER, SECOND, None), _record(WORKFLOW, MEDIA, ASB)]]

    images = status_reply_images(_frame("iFxMud", body), _request(count=2))

    assert [(i.media_name, i.workflow_id) for i in images] == [(MEDIA, WORKFLOW)]


def test_flat_records_in_a_status_head_keep_their_own_ids_and_dimensions() -> None:
    flat1 = [MEDIA, PROJECT, WORKFLOW, None, ASB + "1", [1024, 1024]]
    flat2 = [SECOND, PROJECT, OTHER, None, ASB + "2", [768, 768]]

    images = status_reply_images(_frame("iFxMud", [[flat1, flat2], 874]), _request(count=2))

    assert [(i.workflow_id, i.media_name, i.fife_url, i.dimensions) for i in images] == [
        (WORKFLOW, MEDIA, ASB + "1=s0", (1024, 1024)),
        (OTHER, SECOND, ASB + "2=s0", (768, 768)),
    ]


def test_flat_running_record_does_not_lend_its_ids_to_a_finished_record() -> None:
    flat1 = [SECOND, PROJECT, OTHER, None, None, [1024, 1024]]
    flat2 = [MEDIA, PROJECT, WORKFLOW, None, ASB + "2", [768, 768]]

    images = status_reply_images(_frame("iFxMud", [[flat1, flat2], 874]), _request(count=2))

    assert [(i.workflow_id, i.media_name) for i in images] == [(WORKFLOW, MEDIA)]


def test_a_url_without_its_ids_is_not_an_image_and_its_token_is_never_an_id() -> None:
    """The /asb/ token is the capability to fetch the image: it must not become an id."""
    assert status_reply_images(_frame("iFxMud", [[ASB, [1024, 1024]]]), _request()) == []


def test_a_running_frame_names_no_image() -> None:
    assert status_reply_images(_frame("iFxMud", FIXTURE["ifx_running"]), _request()) == []


def _z9_reply(*ids: str) -> tuple[str, str]:
    return (_batch_url("Z9cAtf"), _frame("Z9cAtf", [[list(ids), 1]]))


async def test_another_runs_finished_image_does_not_settle_this_one(short_budget: None) -> None:
    """The Z9cAtf reply names this run's workflow; an older run's record is not it."""
    page = _page(_z9_reply(OTHER, PROJECT), _status("ifx_done"))

    with pytest.raises(TransportTimeoutError):
        await MigratedComposer().submit_images_and_observe(page, _request())


async def test_a_submit_reply_naming_only_the_project_falls_back_to_the_grid_baseline() -> None:
    page = _page(_z9_reply(PROJECT), _status("ifx_done"))

    images = await MigratedComposer().submit_images_and_observe(page, _request())

    assert images[0].media_name == MEDIA


async def test_without_submit_ids_or_a_grid_baseline_no_status_record_is_trusted(
    short_budget: None,
) -> None:
    page = _page(_status("ifx_done"))
    page.dom.grid_reads = [None]  # the grid could not be read before the click

    with pytest.raises(TransportTimeoutError):
        await MigratedComposer().submit_images_and_observe(page, _request())


async def test_a_failed_status_submit_is_raised_at_once_not_after_the_budget() -> None:
    page = _page((_batch_url("Z9cAtf"), "", 500), _status("ifx_done"))

    with pytest.raises(WireFormatError, match="HTTP 500"):
        await MigratedComposer().submit_images_and_observe(page, _request())


async def test_a_refusal_on_a_status_reply_is_the_typed_refusal() -> None:
    refusal = [["wrb.fr", "iFxMud", None, None, None, _refusal_status("declined:unusual")]]
    page = _page(
        _z9_reply(WORKFLOW, PROJECT),
        (_batch_url("iFxMud"), ")]}'\n\n10\n" + json.dumps(refusal) + "\n"),
    )

    with pytest.raises(WafRejectionError) as info:
        await MigratedComposer().submit_images_and_observe(page, _request())

    # The Z9cAtf submit was already accepted: a refused poll is no proof nothing was billed.
    assert info.value.charged == "maybe"


def test_a_status_submit_counts_as_a_generation_submit() -> None:
    """A stray Z9cAtf before the click withholds the region's ``charged: no`` claim."""
    assert IMAGE_STATUS_SUBMIT_RPC in SubmitWatch._RPCS  # pyright: ignore[reportPrivateUsage]


async def test_a_done_record_seen_before_the_submit_reply_waits_for_that_reply() -> None:
    """Before this run's Z9cAtf reply, a done poll may be about a still-running older image."""
    page = _page(_status("ifx_done"), _z9_reply(WORKFLOW, PROJECT))

    images = await MigratedComposer().submit_images_and_observe(page, _request())

    assert images[0].media_name == MEDIA


async def test_an_older_runs_poll_before_the_submit_reply_never_settles_the_run(
    short_budget: None,
) -> None:
    page = _page(_status("ifx_done"))  # no Z9cAtf reply ever read

    with pytest.raises(TransportTimeoutError):
        await MigratedComposer().submit_images_and_observe(page, _request())


def test_an_id_triple_lends_its_ids_to_one_url_only() -> None:
    """If a finished record carries no triple of its own, it must not borrow the previous."""
    body = [[_record(WORKFLOW, MEDIA, ASB + "1"), [3, [[ASB + "2", [768, 768]]]]]]

    images = status_reply_images(_frame("iFxMud", body), _request(count=2))

    assert [i.fife_url for i in images] == [ASB + "1=s0"]


def test_a_record_without_a_size_does_not_take_the_next_records_size() -> None:
    body = [
        [[[MEDIA, PROJECT, WORKFLOW], 3, [[ASB + "1"]]], _record(OTHER, SECOND, ASB + "2", 768)]
    ]

    images = status_reply_images(_frame("iFxMud", body), _request(count=2))

    assert [i.dimensions for i in images] == [(0, 0), (768, 768)]


async def test_a_lost_status_submit_body_is_recovered_from_the_new_grid_tile() -> None:
    """#1075 on the new wire: without the Z9cAtf reply the run reads the new grid tile."""
    new_tile = "77777777-7777-4777-8777-777777777777"
    page = _page((_batch_url("Z9cAtf"), LOST_BODY))
    page.dom.grid_reads = [[], [_tile(new_tile)]]

    images = await MigratedComposer().submit_images_and_observe(page, _request())

    assert [i.media_name for i in images] == [new_tile]


async def test_an_unreadable_status_submit_body_does_not_report_its_references_missing() -> None:
    """An undecodable body proves nothing about the references, after a billed run."""
    page = _page(_z9_reply(PROJECT), _status("ifx_done"), submit_body="")

    images = await MigratedComposer().submit_images_and_observe(
        page, _request(), reference_ids=(REF,)
    )

    assert images[0].media_name == MEDIA


def test_a_multi_url_record_keeps_its_dimensions_without_spurious_warnings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real iFxMud record carries three /asb/ URLs and puts [w, h] after the second."""
    warnings: list[str] = []
    monkeypatch.setattr(
        _mc_submit_observe.log, "warning", lambda event, **kw: warnings.append(str(event))
    )
    body = [
        [
            [
                MEDIA,
                PROJECT,
                WORKFLOW,
                None,
                None,
                [[1797042350, 25233000], None, [3], 1, ASB + "1", None, None, 1956007],
                [
                    [None, 1463075925, "a blue cup", ASB + "2", 2, None, "image/jpeg"],
                    None,
                    [1530, 2720],
                    None,
                    None,
                    [ASB + "3"],
                ],
            ]
        ],
        874,
    ]

    images = status_reply_images(_frame("iFxMud", body), _request())

    assert len(images) == 1
    assert (images[0].media_name, images[0].workflow_id) == (MEDIA, WORKFLOW)
    assert images[0].fife_url == ASB + "1=s0"
    assert images[0].dimensions == (1530, 2720)
    assert "migrated.image_status_url_without_ids" not in warnings


def test_a_record_without_a_size_does_not_take_an_idless_neighbors_size() -> None:
    """An ID-less neighboring record's dimensions must not be attributed to the previous record."""
    body = [[[[MEDIA, PROJECT, WORKFLOW], 3, [[ASB + "1"]]], [3, [[ASB + "2", [768, 768]]]]]]

    images = status_reply_images(_frame("iFxMud", body), _request(count=2))

    assert [(i.fife_url, i.dimensions) for i in images] == [(ASB + "1=s0", (0, 0))]


def _refusal_reply(rpcid: str, reason: str | None) -> tuple[str, str]:
    """A null payload with a gRPC status, and Flow's ErrorInfo reason when it gives one."""
    info = [["type.googleapis.com/google.rpc.ErrorInfo", [reason]]]
    status = [5] if reason is None else [8, None, info]
    frame = [["wrb.fr", rpcid, None, None, None, status]]
    return _batch_url(rpcid), ")]}'\n\n10\n" + json.dumps(frame) + "\n"


UNKNOWN = "PUBLIC_ERROR_A_REASON_GFLOW_DOES_NOT_KNOW"


@pytest.mark.parametrize(
    ("rpcids", "charged"),
    [(("Z9cAtf",), "no"), (("Z9cAtf", "iFxMud"), "maybe")],
    ids=["on-the-submit", "on-a-status-poll"],
)
async def test_a_daily_limit_alone_on_the_status_wire_ends_the_run(
    short_budget: None, rpcids: tuple[str, ...], charged: str
) -> None:
    *accepted, refused = rpcids
    reason = "PUBLIC_ERROR_PER_MODEL_DAILY_QUOTA_REACHED"
    replies = [_z9_reply(PROJECT) for _ in accepted] + [_refusal_reply(refused, reason)]

    with pytest.raises(ModelQuotaReachedError) as raised:
        await MigratedComposer().submit_images_and_observe(_page(*replies), _request())

    assert raised.value.charged == charged


async def test_an_unknown_reason_on_the_status_submit_ends_the_run_at_once() -> None:
    page = _page(_refusal_reply("Z9cAtf", UNKNOWN))
    run = MigratedComposer().submit_images_and_observe(page, _request())

    with pytest.raises(WireFormatError) as raised:
        await asyncio.wait_for(run, timeout=5)  # the reply budget is minutes

    assert UNKNOWN in raised.value.detail
    assert (raised.value.charged, raised.value.resolved_next_action()) == ("maybe", "reconcile")


@pytest.mark.parametrize(
    "reply",
    [_refusal_reply("Z9cAtf", None), _refusal_reply("iFxMud", UNKNOWN)],
    ids=["bare-status-on-the-submit", "unknown-reason-on-a-poll"],
)
async def test_an_error_that_is_not_the_submits_verdict_leaves_the_run_waiting(
    reply: tuple[str, str],
) -> None:
    """A bare status is not a refusal (#723), and a later poll can still carry the image."""
    page = _page(reply, _z9_reply(PROJECT), _status("ifx_done"))

    images = await MigratedComposer().submit_images_and_observe(page, _request())

    assert images[0].media_name == MEDIA


async def test_an_unknown_reason_beside_a_status_payload_leaves_the_run_waiting() -> None:
    url, body = _refusal_reply("Z9cAtf", UNKNOWN)
    accepted = ["wrb.fr", "Z9cAtf", json.dumps(FIXTURE["z9_submitted"]), None, None, None]
    rows = [*json.loads(body.split("\n")[3]), accepted]
    page = _page((url, ")]}'\n\n10\n" + json.dumps(rows) + "\n"), _status("ifx_done"))

    images = await MigratedComposer().submit_images_and_observe(page, _request())

    assert images[0].media_name == MEDIA


@pytest.mark.parametrize("text", ["Not available.", "UNAVAILABLE"])
async def test_the_error_names_the_reason_and_not_the_text_flow_sends_before_it(text: str) -> None:
    url, body = _refusal_reply("Z9cAtf", UNKNOWN)
    rows = json.loads(body.split("\n")[3])
    message = ["type.googleapis.com/google.rpc.LocalizedMessage", ["en", text]]
    rows[0][5][2].insert(0, message)
    page = _page((url, ")]}'\n\n10\n" + json.dumps(rows) + "\n"))

    with pytest.raises(WireFormatError) as raised:
        await asyncio.wait_for(
            MigratedComposer().submit_images_and_observe(page, _request()), timeout=5
        )

    assert f"image request: {UNKNOWN} (gRPC 8)" in raised.value.detail


async def test_an_unknown_reason_after_an_accepted_submit_keeps_the_image() -> None:
    """A second submit reply is not the run's verdict: a later poll still carries the image."""
    page = _page(_z9_reply(PROJECT), _refusal_reply("Z9cAtf", UNKNOWN), _status("ifx_done"))

    images = await MigratedComposer().submit_images_and_observe(page, _request())

    assert images[0].media_name == MEDIA


def _send_two_submits(page: FakePage) -> None:
    send = page._fire_submit

    def send_two() -> None:
        page._fire_request(_batch_url("Z9cAtf"))
        send()

    page._fire_submit = send_two


async def test_a_refusal_read_before_the_accepted_reply_of_two_submits_keeps_the_image() -> None:
    """Replies are read in no fixed order, so with two submits one refusal is not the verdict."""
    page = _page(_refusal_reply("Z9cAtf", UNKNOWN), _z9_reply(PROJECT), _status("ifx_done"))
    _send_two_submits(page)

    images = await MigratedComposer().submit_images_and_observe(page, _request())

    assert images[0].media_name == MEDIA


async def test_a_refusal_that_does_not_end_the_run_is_not_an_accepted_submit(
    short_budget: None,
) -> None:
    """No reply has named this run's image, so a poll's record may be an older run's."""
    page = _page(_refusal_reply("Z9cAtf", UNKNOWN), _status("ifx_done"))
    _send_two_submits(page)

    with pytest.raises(TransportTimeoutError):
        await MigratedComposer().submit_images_and_observe(page, _request())


async def test_a_refusal_with_two_submits_never_claims_nothing_was_charged(
    short_budget: None,
) -> None:
    """The other submit may still be billed."""
    page = _page(_refusal_reply("Z9cAtf", "PUBLIC_ERROR_PER_MODEL_DAILY_QUOTA_REACHED"))
    _send_two_submits(page)

    with pytest.raises(ModelQuotaReachedError) as raised:
        await MigratedComposer().submit_images_and_observe(page, _request())

    assert (raised.value.charged, raised.value.next_action) == ("maybe", "reconcile")
