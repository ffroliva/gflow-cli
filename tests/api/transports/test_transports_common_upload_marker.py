"""``upload_marker`` quotes an upload name so any name survives in an error (#1917)."""

from __future__ import annotations

import json
import re

import pytest

from gflow_cli.api.transports._common import upload_marker

_MARKER = re.compile(r'\(upload=("(?:[^"\\]|\\.)*")\)')


@pytest.mark.parametrize("name", ["photo (1).png", 'say "hi".png', "naïve.png", r"back\slash"])
def test_a_marker_round_trips_any_name(name: str) -> None:
    found = _MARKER.search(f"detail {upload_marker(name)} tail")
    assert found is not None
    assert json.loads(found.group(1)) == name
