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


def recorded_families() -> list[Any]:
    """The fixture's family entries, each tracked usage entry carrying gflow's cost slot."""
    families: list[Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))["families"]
    return _with_costs(families)
