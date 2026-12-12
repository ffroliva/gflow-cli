"""A dropdown aspect ratio is refused before submit where it cannot be sent (#1967)."""

from __future__ import annotations

import pytest

from gflow_cli.api.image import Aspect, GenerateImageRequest, ImageRef, Model
from gflow_cli.api.transports._mc_common import _unported_image_form
from gflow_cli.api.transports.experimental.bearer import BearerTransport
from gflow_cli.api.transports.experimental.evaluate_fetch import EvaluateFetchTransport
from gflow_cli.api.transports.experimental.sapisidhash import SapisidhashTransport
from gflow_cli.errors import ConfigurationError

_UUID = "0b6e1c2a-1111-4222-8333-944455556666"


def _request(aspect: str, **kw: object) -> GenerateImageRequest:
    return GenerateImageRequest(
        prompt="p",
        aspect=Aspect.from_cli(aspect),
        model=Model.from_cli("nano2"),
        **kw,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    "transport", [BearerTransport, EvaluateFetchTransport, SapisidhashTransport]
)
async def test_experimental_transports_refuse_a_dropdown_aspect(transport: type) -> None:
    # No setup(): the refusal comes before any credential or page is read.
    with pytest.raises(ConfigurationError, match="'4:5' is not offered") as refused:
        await transport.__new__(transport).generate_images(project_id="p1", request=_request("4:5"))
    assert refused.value.charged == "no"
    hint = refused.value.remediation_hint or ""
    assert "default transport" in hint and "account" not in hint


@pytest.mark.parametrize(
    "ref",
    [
        ImageRef(name=_UUID, display_name="apple"),
        ImageRef(name=_UUID, in_project=True),
    ],
)
def test_the_unsendable_reference_reason_names_the_dropdown_aspect(ref: ImageRef) -> None:
    at_dropdown = _unported_image_form(_request("4:5", refs=(ref,))) or ""
    assert "4:5 is not sent over direct HTTP" in at_dropdown
    assert "4:5" not in (_unported_image_form(_request("1:1", refs=(ref,))) or "")
