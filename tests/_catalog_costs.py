"""The 2026-11-19 catalog fixture with gflow's own credit costs in its tracked usage entries.

``tests/fixtures/flow_htrjv_model_families.json`` keeps only each usage entry's key, and
``classify_catalog`` reports a listed tracked key with no readable cost as unreadable (#1555).
Tests of the retirement and mapping comparison load the fixture through here so that its prices
match gflow's. These cost slots are copied from ``CREDIT_COSTS``, not recorded; price drift is
tested on the 2026-12-04 recording in ``tests/api/test_model_catalog_credit_costs.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from gflow_cli.api.model_catalog import CREDIT_COSTS

FIXTURE = Path(__file__).parent / "fixtures" / "flow_htrjv_model_families.json"


def _with_costs(node: Any) -> Any:
    if not isinstance(node, list):
        return node
    if node and isinstance(node[0], str) and node[0] in CREDIT_COSTS:  # a tracked usage entry
        tiers = CREDIT_COSTS[node[0]].items()
        slots = [[tier, [None, []] if cost is None else [[None, cost]]] for tier, cost in tiers]
        return [node[0], None, None, None, slots]
    return [_with_costs(child) for child in node]


#: Dates Flow set after the 2026-12-04 recording (#2048: Nano Banana Pro, read 2026-12-13).
_LATER_DATES = {"nano_banana_pro": [2026, 12, 22]}

#: Families Flow added after it (#2068). Only the key is known, so the usage entry repeats it.
_LATER_FAMILIES: list[Any] = [["upsampler_e", [["upsampler_e"]], True, "upsampler_e"]]


def recorded_families() -> list[Any]:
    """The fixture's family entries, each tracked usage entry carrying gflow's cost slot, each
    family dated since the recording its date slot, and the families Flow added since."""
    families: list[Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))["families"]
    # Only where the entry has no date slot, so a re-recorded date is still compared.
    dated = [
        [*f, None, None, _LATER_DATES[f[3]]] if f[3] in _LATER_DATES and len(f) == 4 else f
        for f in families
    ]
    return _with_costs(dated + _LATER_FAMILIES)


#: Every mapped family Flow is not retiring: a full listing once the retiring ones are gone.
LIVE_VIDEO = ("macaron_cookie", "veo_3_1_lite", "veo_3_1_lite_low_priority")
LIVE_IMAGE = ("beluga_display", "harbor_seal", "paper_volcano")
LIVE_KEYS = (*LIVE_VIDEO, *LIVE_IMAGE)
