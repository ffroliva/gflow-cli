"""#2055: Flow refuses an image model the account cannot use with a named reason.

``PUBLIC_ERROR_MODEL_ACCESS_DENIED`` on an image submit used to fall through to the generic
rpc error, so the caller was told the request may have been accepted and charged.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from gflow_cli.api import flow_wire
from gflow_cli.api.submit_policy import Indeterminate, classify_reply
from gflow_cli.api.transports._mc_refusal import _submit_refusal  # pyright: ignore[reportPrivateUsage]
from gflow_cli.api.transports.direct_http._gateway import SubmitAttempt, _client, _post_request
from gflow_cli.api.transports.migrated_character import (
    _unsafe_to_retry,  # pyright: ignore[reportPrivateUsage]
)
from gflow_cli.errors import ModelAccessDeniedError, exit_code_for, is_retryable
from tests.api.test_submit_policy import (  # pyright: ignore[reportPrivateUsage]
    _envelope_with_error_and_record,
)
from tests.api.transports.test_direct_http_gateway import (  # noqa: F401
    _SPEC,
    _TOKENS,
    FakeTokenSource,
    _clean_flow_wire,
    stub_mint_and_body,
)

DENIED = "PUBLIC_ERROR_MODEL_ACCESS_DENIED"


def _reply(rpcid: str, *reasons: str) -> str:
    """A null payload and an ErrorInfo status, the shape of every named refusal."""
    status = [7, None, [["type.googleapis.com/google.rpc.ErrorInfo", list(reasons)]]]
    return f")]}}'\n{json.dumps([['wrb.fr', rpcid, None, None, None, status, 'generic']])}\n"


@pytest.mark.asyncio
async def test_the_direct_image_submit_ends_in_an_uncharged_typed_refusal(tmp_path: Path) -> None:
    """Past the send, only an allow-listed error leaves the attempt unwrapped."""
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, text=_reply("ogiZ0b", DENIED))

    request = _post_request("ogiZ0b", "/project/p", _TOKENS, {"cookie": "SID=x"}, "f.req=x")
    attempt = SubmitAttempt(_SPEC, tmp_path, FakeTokenSource())
    async with _client(httpx.MockTransport(handler)) as client:
        with pytest.raises(ModelAccessDeniedError) as caught:
            async with attempt:
                await attempt.send(client, request)

    err = caught.value
    assert len(sent) == 1
    assert exit_code_for(err) == 11
    assert (err.charged, err.next_action, is_retryable(err)) == ("no", "fix_input", False)
    assert err.route == "batchexecute:ogiZ0b"
    assert DENIED in err.detail
    assert "--model" in err.remediation_hint


@pytest.mark.parametrize("rpcid", ["ogiZ0b", "Z9cAtf", "iFxMud"])
def test_the_ui_observed_image_submit_refusal_is_typed(rpcid: str) -> None:
    err = _submit_refusal(_reply(rpcid, DENIED), (rpcid,))

    assert isinstance(err, ModelAccessDeniedError)
    assert (err.charged, err.route) == ("no", f"batchexecute:{rpcid}")


def test_it_wins_over_unusual_activity_without_crashing_the_refusal_reader() -> None:
    body = _reply("ogiZ0b", DENIED, "PUBLIC_ERROR_UNUSUAL_ACTIVITY")

    assert isinstance(_submit_refusal(body, ("ogiZ0b",)), ModelAccessDeniedError)


def test_a_generation_record_beside_the_frame_stays_indeterminate() -> None:
    body = _envelope_with_error_and_record("ogiZ0b", DENIED)

    assert isinstance(classify_reply("ogiZ0b", 200, body), Indeterminate)
    assert _submit_refusal(body, ("ogiZ0b",)) is None


def test_on_a_status_reply_a_record_of_another_image_does_not_hide_it() -> None:
    body = _envelope_with_error_and_record("Z9cAtf", DENIED)

    err = _submit_refusal(body, ("Z9cAtf",), generation_record_exempts=False)

    assert isinstance(err, ModelAccessDeniedError)


def test_a_denial_on_a_failed_http_reply_stays_indeterminate() -> None:
    """Only a 200 reply says nothing was charged."""
    assert isinstance(classify_reply("ogiZ0b", 500, _reply("ogiZ0b", DENIED)), Indeterminate)


@pytest.mark.asyncio
async def test_a_raised_refusal_drops_the_cached_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dropped: list[Path] = []
    monkeypatch.setattr(flow_wire, "forget_tokens", dropped.append)
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=_reply("ogiZ0b", DENIED)))
    request = _post_request("ogiZ0b", "/project/p", _TOKENS, {"cookie": "SID=x"}, "f.req=x")
    attempt = SubmitAttempt(_SPEC, tmp_path, FakeTokenSource())
    async with _client(transport) as client:
        with pytest.raises(ModelAccessDeniedError):
            async with attempt:
                await attempt.send(client, request)

    assert dropped == [tmp_path]


@pytest.mark.parametrize("rpcid", ["SPrCad", "p0UkFb"])
def test_upscale_submits_keep_their_own_reading_of_the_reason(rpcid: str) -> None:
    """Exit 22 on the upscale routes is decided downstream of ``Indeterminate.reasons``."""
    outcome = classify_reply(rpcid, 200, _reply(rpcid, DENIED))

    assert isinstance(outcome, Indeterminate)
    assert outcome.reasons == (DENIED,)
    assert _submit_refusal(_reply(rpcid, DENIED), (rpcid,)) is None


def test_after_a_character_step_the_refusal_is_possibly_billed() -> None:
    """Flow may already hold a character, so the run as a whole is not known to be free."""
    err = _unsafe_to_retry(ModelAccessDeniedError(detail=DENIED), "Check the project.")

    assert (err.charged, err.next_action, err.retryable) == ("maybe", "reconcile", False)
