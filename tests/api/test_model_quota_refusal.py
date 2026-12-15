"""Flow's per-model daily image quota refusal is a definite, uncharged answer (#1999).

The reply is an HTTP 200 error frame whose ErrorInfo reason starts with
``PUBLIC_ERROR_PER_MODEL_DAILY_QUOTA_REACHED``. It used to fall through to the generic rpc
error path and surface as a maybe-charged network error (exit 6, ``reconcile``).
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from gflow_cli.api.image import GenerateImageRequest
from gflow_cli.api.submit_policy import (
    DirectAttemptEnded,
    Indeterminate,
    RefusedNotBilled,
    classify_reply,
)
from gflow_cli.api.transports import _mc_submit_observe
from gflow_cli.api.transports._mc_refusal import _submit_refusal  # pyright: ignore[reportPrivateUsage]
from gflow_cli.api.transports._mc_submit_observe import ogiz0b_reply_images, status_reply_images
from gflow_cli.api.transports.batchexecute import find_record
from gflow_cli.api.transports.direct_http._gateway import SubmitAttempt, _client, _post_request
from gflow_cli.api.transports.migrated_composer import MigratedComposer
from gflow_cli.errors import (
    ModelQuotaReachedError,
    WafRejectionError,
    exit_code_for,
    is_retryable,
)
from gflow_cli.mcp.tools import _gflow_error_dict
from tests.api.test_submit_policy import (  # pyright: ignore[reportPrivateUsage]
    _envelope_with_error_and_record,
    _video_record,
)
from tests.api.transports.test_direct_http_gateway import (  # noqa: F401
    _SPEC,
    _TOKENS,
    FakeTokenSource,
    _clean_flow_wire,
    stub_mint_and_body,
)
from tests.api.transports.test_migrated_composer import _batch_url
from tests.api.transports.test_migrated_image_status_reply import FIXTURE, _page, _status
from tests.api.transports.test_migrated_images import MEDIA, image_payload

UPGRADEABLE = "PUBLIC_ERROR_PER_MODEL_DAILY_QUOTA_REACHED_UPGRADEABLE"


def _reply(rpcid: str, reason: str, code: int = 8) -> str:
    """Flow's reply as recorded in #1999: a null payload and an ErrorInfo status."""
    status = [code, None, [["type.googleapis.com/google.rpc.ErrorInfo", [reason]]]]
    frame = [["wrb.fr", rpcid, None, None, None, status, "generic"]]
    return f")]}}'\n{json.dumps(frame)}\n"


def _quota_error(reason: str = UPGRADEABLE):
    from gflow_cli.errors import ModelQuotaReachedError

    with pytest.raises(ModelQuotaReachedError) as caught:
        classify_reply("ogiZ0b", 200, _reply("ogiZ0b", reason))
    return caught.value


@pytest.mark.parametrize(
    "reason",
    [UPGRADEABLE, "PUBLIC_ERROR_PER_MODEL_DAILY_QUOTA_REACHED"],
)
def test_the_direct_reply_raises_the_typed_quota_error(reason: str) -> None:
    err = _quota_error(reason)

    assert exit_code_for(err) == 47
    assert (err.charged, err.next_action, is_retryable(err)) == ("no", "wait", False)
    assert err.route == "batchexecute:ogiZ0b"
    assert reason in err.detail


def test_the_hint_names_the_model_and_the_24_hour_reset() -> None:
    err = _quota_error().with_model("Nano Banana 3")

    assert "Nano Banana 3" in err.remediation_hint
    assert "24 hours after the first generation" in err.remediation_hint
    assert "nothing was charged" in err.remediation_hint
    assert "reconcile" not in err.remediation_hint


def test_the_hint_tracks_possible_billing_without_image_only_advice() -> None:
    from gflow_cli.api.submit_policy import mark_possibly_billed

    err = _quota_error().with_model("Nano Banana 2.1")
    mark_possibly_billed(err)

    assert err.charged == "maybe"
    assert err.next_action == "reconcile"
    assert "nothing was charged" not in err.remediation_hint
    assert "Check the project" in err.remediation_hint
    assert "--model" not in err.remediation_hint


def test_quota_hint_explains_shared_pools_and_all_generation_surfaces() -> None:
    hint = _quota_error().remediation_hint

    assert "Nano Banana 2.1" in hint and "2 Lite" in hint
    assert "1K" in hint and "2K" in hint
    assert "video submits" in hint
    assert "image layers" in hint and "image svg" in hint
    assert "character creation" in hint


def test_quota_documentation_precedes_provider_credits_and_describes_pool_edges() -> None:
    root = Path(__file__).resolve().parents[2]
    errors = (root / "docs/ERRORS.md").read_text(encoding="utf-8")
    quota = errors.index("`model-quota-reached` (exit 47)")
    provider = errors.index("### Provider credits")
    assert quota < provider
    quota_text = errors[quota:provider]
    assert "Nano Banana 2.1 and Nano Banana 2 Lite share one limit" in quota_text
    assert "Nano Banana 3 has separate 1K and 2K limits" in quota_text
    assert "video submits" in quota_text and "character creation" in quota_text
    assert "pick another `--model`" not in quota_text


def test_quota_skill_distinguishes_the_model_pool_from_monthly_credits() -> None:
    root = Path(__file__).resolve().parents[2]
    skill = (root / "skills/gflow-cli/SKILL.md").read_text(encoding="utf-8")

    assert "`model-quota-reached` (exit 47)" in skill
    assert "monthly credits" not in skill
    assert "`insufficient-credits` (exit 37)" in skill


def test_a_frame_for_another_rpc_is_not_a_quota_refusal() -> None:
    outcome = classify_reply("ogiZ0b", 200, _reply("Z9cAtf", UPGRADEABLE))

    assert isinstance(outcome, Indeterminate)


@pytest.mark.asyncio
async def test_the_attempt_passes_the_quota_error_through_uncharged(tmp_path: Path) -> None:
    """Not wrapped as ``Indeterminate``: the retry loop would mark it maybe-charged."""
    from gflow_cli.errors import ModelQuotaReachedError

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=_reply("ogiZ0b", UPGRADEABLE))

    request = _post_request("ogiZ0b", "/project/p", _TOKENS, {"cookie": "SID=x"}, "f.req=x")
    attempt = SubmitAttempt(_SPEC, tmp_path, FakeTokenSource())
    async with _client(httpx.MockTransport(handler)) as client:
        with pytest.raises(ModelQuotaReachedError) as caught:
            async with attempt:
                await attempt.send(client, request)
    assert not isinstance(caught.value, DirectAttemptEnded)
    assert (caught.value.charged, caught.value.next_action) == ("no", "wait")


@pytest.mark.parametrize("rpcid", ["ogiZ0b", "Z9cAtf"])
def test_the_ui_observed_submit_refusal_is_the_typed_quota_error(rpcid: str) -> None:
    from gflow_cli.errors import ModelQuotaReachedError

    err = _submit_refusal(_reply(rpcid, UPGRADEABLE), (rpcid,))

    assert isinstance(err, ModelQuotaReachedError)
    assert (err.charged, err.next_action, exit_code_for(err)) == ("no", "wait", 47)
    assert err.route == f"batchexecute:{rpcid}"


def test_quota_and_unusual_activity_together_do_not_raise_in_refusal_handler() -> None:
    text = _reply("ogiZ0b", UPGRADEABLE)
    frame = json.loads(text.split("\n", 1)[1])
    frame[0][5][2][0][1].append("PUBLIC_ERROR_UNUSUAL_ACTIVITY")
    both = f")]}}'\n{json.dumps(frame)}\n"

    err = _submit_refusal(both, ("ogiZ0b",))

    from gflow_cli.errors import ModelQuotaReachedError

    assert isinstance(err, ModelQuotaReachedError)


def test_the_ui_reader_does_not_drop_a_record_sent_beside_the_quota_frame() -> None:
    body = _envelope_with_error_and_record("ogiZ0b", UPGRADEABLE)

    assert _submit_refusal(body, ("ogiZ0b",)) is None


def test_a_record_for_another_rpc_does_not_suppress_the_submit_quota_refusal() -> None:
    refused = json.loads(_reply("ogiZ0b", UPGRADEABLE).split("\n", 1)[1])[0]
    other_record = [
        "wrb.fr",
        "jwpduf",
        json.dumps([None, 881, [[_video_record()]]]),
        None,
        None,
        None,
        "generic",
    ]
    body = f")]}}'\n{json.dumps([refused, other_record])}\n"

    err = _submit_refusal(body, ("ogiZ0b",))

    assert isinstance(err, ModelQuotaReachedError)
    assert (err.charged, err.next_action, err.route) == ("no", "wait", "batchexecute:ogiZ0b")
    assert (
        _submit_refusal(_envelope_with_error_and_record("ogiZ0b", UPGRADEABLE), ("ogiZ0b",)) is None
    )


def test_the_ui_image_reader_returns_the_image_sent_beside_the_quota_frame() -> None:
    refused = json.loads(_reply("ogiZ0b", UPGRADEABLE).split("\n", 1)[1])[0]
    made = ["wrb.fr", "ogiZ0b", json.dumps(image_payload()), None, None, None, "generic"]

    images = ogiz0b_reply_images(
        f")]}}'\n{json.dumps([refused, made])}\n", GenerateImageRequest(prompt="a blue cup")
    )

    assert [image.media_name for image in images] == [MEDIA]


@pytest.mark.parametrize("rpcid", ["Z9cAtf", "iFxMud"])
def test_a_status_reply_with_an_image_beside_the_quota_frame_is_possibly_billed(
    rpcid: str,
) -> None:
    refused = json.loads(_reply(rpcid, UPGRADEABLE).split("\n", 1)[1])[0]
    done = ["wrb.fr", rpcid, json.dumps(FIXTURE["ifx_done"]), None, None, None, "generic"]

    with pytest.raises(ModelQuotaReachedError) as raised:
        status_reply_images(
            f")]}}'\n{json.dumps([refused, done])}\n", GenerateImageRequest(prompt="a blue cup")
        )

    assert (raised.value.charged, raised.value.resolved_next_action()) == ("maybe", "reconcile")


@pytest.mark.parametrize(
    ("payload_rpcid", "payload"),
    [("Z9cAtf", FIXTURE["z9_submitted"]), ("iFxMud", FIXTURE["ifx_running"])],
    ids=["accepted-z9", "running-ifx"],
)
def test_a_status_reply_with_an_unfinished_payload_beside_quota_is_possibly_billed(
    payload_rpcid: str, payload: object
) -> None:
    refused = json.loads(_reply("Z9cAtf", UPGRADEABLE).split("\n", 1)[1])[0]
    accepted = ["wrb.fr", payload_rpcid, json.dumps(payload), None, None, None, "generic"]

    with pytest.raises(ModelQuotaReachedError) as raised:
        status_reply_images(
            f")]}}'\n{json.dumps([refused, accepted])}\n", GenerateImageRequest(prompt="a blue cup")
        )

    assert (raised.value.charged, raised.value.resolved_next_action()) == ("maybe", "reconcile")


def test_a_quota_refusal_alone_on_z9catf_stays_uncharged() -> None:
    with pytest.raises(ModelQuotaReachedError) as raised:
        status_reply_images(
            _reply("Z9cAtf", UPGRADEABLE), GenerateImageRequest(prompt="a blue cup")
        )

    assert (raised.value.charged, raised.value.resolved_next_action()) == ("no", "wait")


@pytest.mark.parametrize("rpcid", ["Z9cAtf", "iFxMud"])
def test_a_flat_generation_record_does_not_suppress_a_status_quota_refusal(rpcid: str) -> None:
    refused = json.loads(_reply(rpcid, UPGRADEABLE).split("\n", 1)[1])[0]
    # Batchexecute recognizes this flat record by three UUIDs and a list at slot 5.
    # Its signed URL and dimensions also make the status reader return a finished image.
    record = [
        "11111111-1111-4111-8111-111111111111",
        "22222222-2222-4222-8222-222222222222",
        "33333333-3333-4333-8333-333333333333",
        None,
        None,
        ["https://lh3.googleusercontent.com/asb/signed-token", [768, 1376]],
    ]
    done = ["wrb.fr", rpcid, json.dumps(record), None, None, None, "generic"]
    request = GenerateImageRequest(prompt="a blue cup")
    assert _mc_submit_observe._status_frame_images(record, request)[0][0].dimensions == (768, 1376)  # pyright: ignore[reportPrivateUsage]

    with pytest.raises(ModelQuotaReachedError) as raised:
        status_reply_images(f")]}}'\n{json.dumps([refused, done])}\n", request)

    assert exit_code_for(raised.value) == 47
    assert (raised.value.charged, raised.value.resolved_next_action()) == ("maybe", "reconcile")


def _quota_beside(payload: object, reason: str = UPGRADEABLE) -> tuple[str, str]:
    """An ``iFxMud`` reply carrying one refusal frame and one status record frame."""
    refused = json.loads(_reply("iFxMud", reason).split("\n", 1)[1])[0]
    record = ["wrb.fr", "iFxMud", json.dumps(payload), None, None, None, "generic"]
    return (_batch_url("iFxMud"), f")]}}'\n{json.dumps([refused, record])}\n")


def _foreign_done() -> object:
    text = json.dumps(FIXTURE["ifx_done"])
    for ours, other in (("11111111", "66666666"), ("33333333", "55555555")):
        text = text.replace(ours, other)
    return json.loads(text)


async def _submit(reply: tuple[str, str], monkeypatch: pytest.MonkeyPatch, count: int = 1) -> list:
    monkeypatch.setattr(_mc_submit_observe, "IMAGE_REPLY_BUDGET_S", 0.2)
    page = _page(_status("z9_submitted", "Z9cAtf"), reply)
    request = GenerateImageRequest(prompt="a blue cup", count=count)
    return await MigratedComposer().submit_images_and_observe(page, request)


def _table_record(*, finished: bool = False) -> list[object]:
    details: list[object] = (
        ["https://lh3.googleusercontent.com/asb/signed-token", [768, 1376]]
        if finished
        else [None, [768, 1376]]
    )
    return [
        "11111111-1111-4111-8111-111111111111",
        "22222222-2222-4222-8222-222222222222",
        "33333333-3333-4333-8333-333333333333",
        None,
        None,
        details,
    ]


@pytest.mark.parametrize(
    ("route", "shape", "expected"),
    [
        ("direct", "quota_alone", (47, "no", "wait")),
        ("direct", "same_rpc_record", (None, None, None)),
        ("direct", "other_rpc_record", (47, "no", "wait")),
        ("ui_submit", "quota_alone", (47, "no", "wait")),
        ("ui_submit", "same_rpc_record", (None, None, None)),
        ("ui_submit", "other_rpc_record", (47, "no", "wait")),
        ("status", "quota_alone", (47, "no", "wait")),
        ("status", "same_rpc_record", (47, "maybe", "reconcile")),
        ("status", "other_rpc_record", (47, "no", "wait")),
        ("status", "accepted_unfinished", (47, "maybe", "reconcile")),
        ("status_watcher", "later_quota_after_accepted", (47, "maybe", "reconcile")),
    ],
)
async def test_quota_refusal_record_scope_and_billing_table(
    route: str,
    shape: str,
    expected: tuple[int | None, str | None, str | None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rpcid = "ogiZ0b" if route in {"direct", "ui_submit"} else "Z9cAtf"
    refused = json.loads(_reply(rpcid, UPGRADEABLE).split("\n", 1)[1])[0]
    record_rpc = "otherRpc" if shape == "other_rpc_record" else rpcid
    record = _table_record(finished=shape == "same_rpc_record")
    record_frame = ["wrb.fr", record_rpc, json.dumps(record), None, None, None, "generic"]
    body_frames = [refused]
    if shape in {"same_rpc_record", "other_rpc_record"}:
        assert find_record(record) == record
        body_frames.append(record_frame)
    elif shape == "accepted_unfinished":
        accepted_record = _table_record()
        assert find_record(accepted_record) == accepted_record
        body_frames.append(
            ["wrb.fr", "Z9cAtf", json.dumps(accepted_record), None, None, None, "generic"]
        )
    body = f")]}}'\n{json.dumps(body_frames)}\n"

    outcome: tuple[int | None, str | None, str | None]
    try:
        if route == "direct":
            classified = classify_reply(rpcid, 200, body)
            outcome = (
                (None, None, None) if isinstance(classified, Indeterminate) else (0, "no", "wait")
            )
        elif route == "ui_submit":
            refusal = _submit_refusal(body, (rpcid,))
            outcome = (
                (None, None, None)
                if refusal is None
                else (exit_code_for(refusal), refusal.charged, refusal.resolved_next_action())
            )
        elif route == "status":
            status_reply_images(body, GenerateImageRequest(prompt="a blue cup"))
            outcome = (None, None, None)
        else:
            assert route == "status_watcher"
            assert shape == "later_quota_after_accepted"
            monkeypatch.setattr(_mc_submit_observe, "IMAGE_REPLY_BUDGET_S", 0.2)
            accepted = _status("z9_submitted", "Z9cAtf")
            later_refusal = (_batch_url("Z9cAtf"), _reply("Z9cAtf", UPGRADEABLE))
            await MigratedComposer().submit_images_and_observe(
                _page(accepted, later_refusal), GenerateImageRequest(prompt="a blue cup")
            )
            outcome = (None, None, None)
    except ModelQuotaReachedError as exc:
        outcome = (exit_code_for(exc), exc.charged, exc.resolved_next_action())

    assert outcome == expected


async def test_any_later_status_refusal_after_acceptance_is_possibly_billed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_mc_submit_observe, "IMAGE_REPLY_BUDGET_S", 0.2)
    refused = (_batch_url("Z9cAtf"), _reply("Z9cAtf", "PUBLIC_ERROR_UNUSUAL_ACTIVITY"))

    with pytest.raises(WafRejectionError) as raised:
        await MigratedComposer().submit_images_and_observe(
            _page(_status("z9_submitted", "Z9cAtf"), refused),
            GenerateImageRequest(prompt="a blue cup"),
        )

    assert raised.value.charged == "maybe"
    assert raised.value.next_action == "reconcile"
    assert "nothing was charged" not in raised.value.remediation_hint
    assert "may already have accepted" in raised.value.remediation_hint


@pytest.mark.parametrize(
    ("record_rpc", "outcome"),
    [("ogiZ0b", Indeterminate), ("otherRpc", RefusedNotBilled)],
)
def test_only_the_refused_rpcs_record_keeps_unusual_activity_from_being_resent(
    record_rpc: str, outcome: type
) -> None:
    refused = json.loads(_reply("ogiZ0b", "PUBLIC_ERROR_UNUSUAL_ACTIVITY").split("\n", 1)[1])[0]
    record = ["wrb.fr", record_rpc, json.dumps(_table_record()), None, None, None, "generic"]
    body = f")]}}'\n{json.dumps([refused, record])}\n"

    assert isinstance(classify_reply("ogiZ0b", 200, body), outcome)


@pytest.mark.parametrize(
    ("record", "count"),
    [(FIXTURE["ifx_done"], 1), (FIXTURE["ifx_done"], 3), (_foreign_done(), 1)],
    ids=["this-run", "one-of-three", "another-run"],
)
async def test_a_status_quota_refusal_ends_the_run_as_possibly_billed(
    record: object, count: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ModelQuotaReachedError) as raised:
        await _submit(_quota_beside(record), monkeypatch, count)

    assert (raised.value.charged, raised.value.resolved_next_action()) == ("maybe", "reconcile")


async def test_another_refusal_beside_an_image_still_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reply = _quota_beside(FIXTURE["ifx_done"], "PUBLIC_ERROR_UNUSUAL_ACTIVITY")

    with pytest.raises(WafRejectionError):
        await _submit(reply, monkeypatch)


def test_a_hint_assigned_after_construction_is_kept() -> None:
    err = _quota_error()

    err.remediation_hint = "The character was created; do not run this again."

    assert err.remediation_hint == "The character was created; do not run this again."


def test_the_mcp_envelope_carries_the_same_outcome() -> None:
    got = _gflow_error_dict(_quota_error().with_model("Nano Banana 3"))

    assert got["type"].endswith("/model-quota-reached")
    assert (got["charged"], got["next_action"], got["retryable"]) == ("no", "wait", False)
    assert "Nano Banana 3" in got["remediation_hint"]


@pytest.mark.asyncio
async def test_a_direct_submit_ends_as_the_typed_error_and_never_falls_back_to_the_ui(
    tmp_path: Path,
    stub_mint_and_body: list[str],  # noqa: F811 - the imported fixture, requested by name
) -> None:
    from gflow_cli.api.image import GenerateImageRequest
    from gflow_cli.errors import ModelQuotaReachedError
    from tests.api.transports.test_direct_http_gateway import _SHELL_HTML, _transport, _watch_ui

    posts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal posts
        if request.method == "GET":
            return httpx.Response(200, text=_SHELL_HTML)
        posts += 1
        return httpx.Response(200, text=_reply("ogiZ0b", UPGRADEABLE))

    transport = _transport(tmp_path, handler)
    ui = _watch_ui(transport)
    with pytest.raises(ModelQuotaReachedError) as caught:
        await transport.generate_images(
            project_id="proj-123", request=GenerateImageRequest(prompt="x")
        )
    assert (caught.value.charged, caught.value.next_action) == ("no", "wait")
    assert (posts, ui) == (1, [])  # sent once, not resent, no UI fallback


@pytest.mark.asyncio
async def test_the_client_names_the_requested_model_on_every_transport() -> None:
    from unittest.mock import AsyncMock, MagicMock

    from gflow_cli.api._flow_generation import GenerationSurface
    from gflow_cli.api.image import MODEL_LABELS, GenerateImageRequest, Model
    from gflow_cli.errors import ModelQuotaReachedError

    client = MagicMock()
    client.transport.uses_page_owned_image_recaptcha.return_value = True
    client.transport.generate_images = AsyncMock(side_effect=_quota_error())
    with pytest.raises(ModelQuotaReachedError) as caught:
        await GenerationSurface._drive_images_generation(  # pyright: ignore[reportPrivateUsage]
            client,
            project_id="p",
            req=GenerateImageRequest(prompt="x", model=Model.BELUGA_THINKING_MED),
            recaptcha_action="imageGeneration",
        )
    assert MODEL_LABELS[Model.BELUGA_THINKING_MED] == "Nano Banana 3"
    assert "Nano Banana 3" in caught.value.remediation_hint
