"""Credit costs in Flow's model catalog, and their drift (#1555).

Each ``HTrJv`` usage entry carries ``[[tier, [[null, credits]]], ...]`` at index 4. The
recorded fixture (``tests/fixtures/flow_credit_quotes.json``) holds Flow's own pre-submit quote
for 23 settings on two accounts beside the cost slot of the usage key each setting bills under.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from gflow_cli.api.model_catalog import (
    CREDIT_COSTS,
    ModelFamily,
    classify_catalog,
    parse_htrjv_families,
)

FIXTURE = Path(__file__).parent.parent / "fixtures" / "flow_credit_quotes.json"
FAMILIES = Path(__file__).parent.parent / "fixtures" / "flow_htrjv_model_families.json"
_TODAY = date(2026, 11, 27)


def _fixture() -> dict[str, Any]:
    doc: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return doc


def _costs(families: list[ModelFamily]) -> dict[str, dict[int, int | None]]:
    found: dict[str, dict[int, int | None]] = {}
    for family in families:
        for key, tier, credits in family.costs:
            found.setdefault(key, {})[tier] = credits
    return found


def test_each_measured_quote_is_count_times_one_tiers_catalog_cost() -> None:
    doc = _fixture()
    costs = _costs(parse_htrjv_families(doc["families"]))
    assert len(doc["accounts"]) >= 2
    for account in doc["accounts"]:
        models = {row["key"].split("_t2v")[0] for row in account["quotes"]}
        assert len(models) >= 2
        for row in account["quotes"]:
            assert {1, 2, 3} <= costs[row["key"]].keys(), f"{row['key']}: a tier is missing"
        tiers = {
            tier
            for tier in (1, 2, 3)
            if all(
                row["quote"] == row["count"] * (costs[row["key"]][tier] or 0)
                and costs[row["key"]][tier] is not None
                for row in account["quotes"]
            )
        }
        assert tiers, f"account {account['account']}: no tier's costs match every quote"


def test_gflows_credit_costs_match_the_recorded_catalog() -> None:
    costs = _costs(parse_htrjv_families(_fixture()["families"]))
    assert {key: costs[key] for key in CREDIT_COSTS} == {
        key: dict(tiers) for key, tiers in CREDIT_COSTS.items()
    }


def test_the_parser_reads_an_unoffered_tier_and_skips_a_malformed_slot() -> None:
    usage = [
        "k_t2v_4s",
        None,
        None,
        None,
        [[1, [None, []]], [2, [[None, 12]]], ["3", [[None, 9]]], [4, [[None, "9"]]], 5],
    ]
    [family] = parse_htrjv_families([["Name", [usage], True, "fam"]])
    assert family.costs == (("k_t2v_4s", 1, None), ("k_t2v_4s", 2, 12))


def test_a_catalog_whose_tracked_keys_carry_no_cost_slot_reports_each_cost_unreadable() -> None:
    """A cost slot Flow moved for every key at once must not read as "all mapped" either."""
    families = parse_htrjv_families(json.loads(FAMILIES.read_text(encoding="utf-8"))["families"])
    assert all(not family.costs for family in families)
    assert _price_lines(families) == [
        f"credit cost of {key} (tier {tier}) unreadable"
        for key, tiers in CREDIT_COSTS.items()
        for tier in tiers
    ]


def _with_cost(key: str, tier: int, credits: int | None) -> list[ModelFamily]:
    families = parse_htrjv_families(_fixture()["families"])
    return [
        replace(
            family,
            costs=tuple(
                (k, t, credits if (k, t) == (key, tier) else c) for k, t, c in family.costs
            ),
        )
        for family in families
    ]


def _price_lines(families: list[ModelFamily]) -> list[str]:
    return [d.line for d in classify_catalog(families, today=_TODAY) if d.kind.value == "price"]


def test_the_recorded_costs_report_no_price_change() -> None:
    assert _price_lines(parse_htrjv_families(_fixture()["families"])) == []


@pytest.mark.parametrize(
    ("credits", "expected"),
    [
        (30, "credit cost of macaron_cookie_t2v_8s (tier 1) changed 24 -> 30"),
        (None, "credit cost of macaron_cookie_t2v_8s (tier 1) changed 24 -> not offered"),
    ],
)
def test_a_changed_credit_cost_is_price_information(credits: int | None, expected: str) -> None:
    assert _price_lines(_with_cost("macaron_cookie_t2v_8s", 1, credits)) == [expected]


def test_a_newly_offered_tier_is_price_information() -> None:
    families = _with_cost("veo_3_1_t2v_fast", 3, 12)
    assert _price_lines(families) == [
        "credit cost of veo_3_1_t2v_fast (tier 3) changed not offered -> 12"
    ]


def test_a_tracked_key_gone_from_the_catalog_is_not_a_price_change() -> None:
    families = [
        replace(
            f,
            usages=tuple(u for u in f.usages if u != "abra_t2v_4s"),
            costs=tuple(c for c in f.costs if c[0] != "abra_t2v_4s"),
        )
        for f in parse_htrjv_families(_fixture()["families"])
    ]
    assert _price_lines(families) == []


def test_an_unreadable_cost_slot_on_a_tracked_key_is_reported_not_dropped() -> None:
    payload = json.loads(json.dumps(_fixture()["families"]))

    def poison(node: Any) -> None:
        if isinstance(node, list):
            if node and node[0] == "macaron_cookie_t2v_8s" and len(node) > 4:
                node[4][0] = [1, [[None, None]]]
            for child in node:
                poison(child)

    poison(payload)
    assert _price_lines(parse_htrjv_families(payload)) == [
        "credit cost of macaron_cookie_t2v_8s (tier 1) unreadable"
    ]


def _reshaped(mutate: Any) -> list[ModelFamily]:
    """The recorded families with ``mutate`` applied to the macaron_cookie_t2v_8s usage entry."""
    payload = json.loads(json.dumps(_fixture()["families"]))

    def walk(node: Any) -> None:
        if isinstance(node, list):
            if node and node[0] == "macaron_cookie_t2v_8s" and len(node) > 4:
                mutate(node)
                return
            for child in node:
                walk(child)

    walk(payload)
    return parse_htrjv_families(payload)


_ALL_TIERS = [
    f"credit cost of macaron_cookie_t2v_8s (tier {tier}) unreadable" for tier in (1, 2, 3)
]


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        pytest.param(
            lambda n: n[4].__setitem__(0, [1, [[None, 24]], "meta"]),
            _ALL_TIERS[:1],
            id="extra-trailing-field",
        ),
        pytest.param(lambda n: n[4].__setitem__(0, [1]), _ALL_TIERS[:1], id="bare-tier"),
        pytest.param(lambda n: n[4].__setitem__(0, "slot"), _ALL_TIERS[:1], id="non-list-slot"),
        pytest.param(lambda n: n.__setitem__(4, "costs"), _ALL_TIERS, id="non-list-cost-slot"),
        pytest.param(lambda n: n.__delitem__(slice(4, None)), _ALL_TIERS, id="no-cost-slot"),
    ],
)
def test_every_unparseable_cost_shape_on_a_tracked_key_is_unreadable(
    mutate: Any, expected: list[str]
) -> None:
    """#1555: a reshaped cost slot must never read as "all mapped"."""
    assert _price_lines(_reshaped(mutate)) == expected
