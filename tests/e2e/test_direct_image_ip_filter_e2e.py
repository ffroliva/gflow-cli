"""E2E: an IP-filter refusal on the direct image submit is a content-policy error (#2215).

Selected by ``-m e2e_image``.

**Why an e2e.** The offline tests feed a scripted Flow. Only a real run proves that the
direct image path mints a reCAPTCHA token headless, sends the real ``ogiZ0b`` POST through
the client's own HTTP transport, and reads a refusal frame there as ``ContentPolicyError``
(exit 5, ``fix_input``) rather than as a retryable ``NetworkError``.

**How.** The direct path sends its requests over httpx, so a pass-through httpx transport
is given to the direct transport: the mint and every other request are real, and only the
``ogiZ0b`` reply is replaced by the error frame Flow sends for
``PUBLIC_ERROR_IMAGE_OUTPUT_IP_FILTER``. The replaced request is not sent to Flow.

**Cost.** None: the submit never leaves the machine, so nothing is generated or billed and
no credits are spent. The project is the one of the profile's newest catalogued image.

Run with:
    GFLOW_CLI_E2E_PROFILE=<profile> uv run pytest -m e2e_image -o faulthandler_timeout=0 \
        tests/e2e/test_direct_image_ip_filter_e2e.py -v
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
from typing import TYPE_CHECKING

import httpx
import pytest

from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.image import GenerateImageRequest
from gflow_cli.api.transports.direct_http import DirectHttpTransport
from gflow_cli.config import get_settings, reset_settings
from gflow_cli.errors import ContentPolicyError, is_retryable

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_image]

_IP_FILTER = "PUBLIC_ERROR_IMAGE_OUTPUT_IP_FILTER"
_STATUS = [7, None, [["type.googleapis.com/google.rpc.ErrorInfo", [_IP_FILTER]]]]
_FRAME = [["wrb.fr", "ogiZ0b", None, None, None, _STATUS, "generic"]]
_REFUSAL = ")]}'\n\n1234\n" + json.dumps(_FRAME)


class _SwapSubmit(httpx.AsyncBaseTransport):
    """Passes every request to the network, except the ``ogiZ0b`` submit, which is answered."""

    def __init__(self) -> None:
        self._inner = httpx.AsyncHTTPTransport()
        self.sent: list[str] = []
        self.answered = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        rpcid = request.url.params.get("rpcids", "")
        self.sent.append(rpcid)
        if rpcid == "ogiZ0b":
            self.answered += 1
            return httpx.Response(200, text=_REFUSAL)
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


def _catalogued_project(profile: str) -> str:
    db = get_settings().resolved_db_path().as_uri() + "?mode=ro"
    row = None
    with contextlib.suppress(sqlite3.OperationalError):
        with contextlib.closing(sqlite3.connect(db, uri=True)) as conn:
            row = conn.execute(
                "SELECT flow_project_id FROM assets WHERE kind = 'image' AND profile_name = ? "
                "AND flow_project_id IS NOT NULL ORDER BY created_at DESC LIMIT 1",
                (profile,),
            ).fetchone()
    if row is None:
        pytest.skip(f"no catalogued image project for profile {profile!r}")
    return str(row[0])


async def _refuse_ui_fallback(*_args: object, **_kwargs: object) -> None:
    pytest.fail("the direct path ended before the submit; the UI fallback would bill a real run")


@pytest.mark.asyncio
async def test_an_ip_filter_reply_to_the_direct_image_submit_is_not_retried(
    e2e_profile_dir: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile = os.environ.get("GFLOW_CLI_E2E_PROFILE", "").strip()
    if not profile:
        pytest.skip("GFLOW_CLI_E2E_PROFILE required")
    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)  # the user's real catalog
    reset_settings()
    project_id = _catalogued_project(profile)
    swap = _SwapSubmit()

    client = FlowApiClient(profile_dir=e2e_profile_dir, out_dir=tmp_path, transport="direct_http")
    async with client:
        assert isinstance(client.transport, DirectHttpTransport)
        client.transport._http_transport = swap  # noqa: SLF001
        # A UI fallback would run a real generation: refuse it so the test cannot bill.
        monkeypatch.setattr(DirectHttpTransport, "generate_images_ui", _refuse_ui_fallback)
        with pytest.raises(ContentPolicyError) as caught:
            await client.generate_image(
                project_id=project_id, req=GenerateImageRequest(prompt="a paper boat on a pond")
            )

    err = caught.value
    assert swap.answered == 1, "the refusal did not come from the replaced reply"
    assert swap.sent.count("ogiZ0b") == 1, swap.sent  # no resend: the token is single-use
    problem = err.to_problem_details()
    assert problem["next_action"] == "fix_input", problem
    assert problem["charged"] == "maybe", problem  # billing of an IP-filtered submit: unmeasured
    assert not is_retryable(err)
    assert "intellectual property" in err.remediation_hint.lower()
