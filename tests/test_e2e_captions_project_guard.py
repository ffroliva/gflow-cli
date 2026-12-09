"""The captions e2e fails, not skips, on a configured project it cannot use (#1904).

A skip there was a bare count in the nightly canary, so a project that lost its named media
or a listing Flow cut short hid the caption sweep's loss of coverage. Lives in ``tests/``
because everything under ``tests/e2e/`` is deselected by default.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.e2e.test_data_sync_captions_e2e import _require_usable_listing


@pytest.mark.parametrize(
    "parsed",
    [
        SimpleNamespace(names={}, complete=True),
        SimpleNamespace(names={"m1": "a caption"}, complete=False),
    ],
)
def test_an_unusable_configured_project_fails_naming_the_variable(parsed: object) -> None:
    with pytest.raises(pytest.fail.Exception, match="GFLOW_CLI_E2E_PROJECT"):
        _require_usable_listing(parsed)


def test_a_complete_listing_with_named_media_passes() -> None:
    _require_usable_listing(SimpleNamespace(names={"m1": "a caption"}, complete=True))
