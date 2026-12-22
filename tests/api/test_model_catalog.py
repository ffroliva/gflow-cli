"""Model retirement and Flow's model catalog (#1375, slice 1).

Flow lists three video model families as leaving on 2026-12-07 (index 6 of the family entry in
the ``HTrJv`` reply; it said 2026-12-05 until 2026-12-04, #1775). gflow carries those dates
statically; these tests pin them and compare them, offline, with a recorded ``HTrJv``
catalog (``tests/fixtures/flow_htrjv_model_families.json``). Only family keys and retirement
dates are asserted: the usage slots (cost, duration, limits) rest on one capture.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any

import pytest

from gflow_cli.api.image import Model as ImageModel
from gflow_cli.api.model_catalog import (
    CatalogResolution,
    CatalogSnapshot,
    CatalogSource,
    FamilySnapshot,
)
from gflow_cli.api.video import VideoModel
from tests._catalog_costs import recorded_families

LEAVING = {VideoModel.OMNI_FLASH, VideoModel.VEO_3_1_FAST, VideoModel.VEO_3_1_QUALITY}
_ON = date(2026, 12, 7)


def _recorded() -> list[Any]:
    return recorded_families()


def test_leaving_models_retire_on_2026_12_07() -> None:
    """Flow's catalog moved the date from 2026-12-05 to 2026-12-07 (measured 2026-12-04, #1775)."""
    from gflow_cli.api.model_catalog import retires_on

    for model in VideoModel:
        expected = _ON if model in LEAVING else None
        assert retires_on(model) == expected, model


def test_every_video_model_maps_to_a_family_in_the_recorded_catalog() -> None:
    from gflow_cli.api.model_catalog import FAMILY_KEY, parse_htrjv_families

    recorded = {family.key for family in parse_htrjv_families(_recorded())}
    for model in VideoModel:
        assert FAMILY_KEY[model] in recorded, f"{model} -> {FAMILY_KEY.get(model)} not in HTrJv"


def test_static_dates_match_the_recorded_catalog() -> None:
    """A refreshed fixture whose date moved fails here until retires_on is updated."""
    from gflow_cli.api.model_catalog import (
        FAMILY_KEY,
        IMAGE_FAMILY,
        parse_htrjv_families,
        retires_on,
    )

    by_key = {family.key: family for family in parse_htrjv_families(_recorded())}
    for model in VideoModel:
        assert by_key[FAMILY_KEY[model]].retires_on == retires_on(model), model
    for model, (key, _wire) in IMAGE_FAMILY.items():
        assert by_key[key].retires_on == retires_on(model), model


def test_the_recorded_catalog_parses_into_families() -> None:
    from gflow_cli.api.model_catalog import parse_htrjv_families

    families = {family.key: family for family in parse_htrjv_families(_recorded())}
    abra = families["abra"]
    assert (abra.display_name, abra.enabled, abra.retires_on) == (
        "Omni 1.1 Flash",
        True,
        _ON,
    )
    assert families["macaron_cookie"].retires_on is None


@pytest.mark.parametrize(
    "slot6",
    ["2026-12-05", [2026, 12], [2026, 13, 40], ["2026", 12, 5], {"y": 2026}, None],
    ids=["string", "two-ints", "impossible-date", "string-year", "dict", "null"],
)
def test_parser_tolerates_a_changed_date_slot(slot6: object) -> None:
    """A shape change at index 6 gives no date; it never raises (scenario 8)."""
    from gflow_cli.api.model_catalog import parse_htrjv_families

    entry = ["Veo 3.1 - Fast", [["veo_3_1_t2v_fast"]], True, "veo_3_1_fast", None, None, slot6]
    (family,) = parse_htrjv_families([entry])
    assert (family.key, family.retires_on) == ("veo_3_1_fast", None)


@pytest.mark.parametrize(
    ("row_tail", "readable"),
    [
        ([None, None, "2026-12-05"], False),
        ([None, None, [2026, 12]], False),
        ([None, None, [2026, 13, 40]], False),
        ([None], False),  # a short row: the slot is missing
        ([None, None, None], True),  # Flow sent the slot, and it is null: no date
        ([None, None, [2026, 12, 5]], True),
    ],
    ids=["string", "two-ints", "impossible", "short-row", "explicit-null", "date"],
)
def test_parser_tells_an_unreadable_date_slot_from_a_null_one(
    row_tail: list[object], readable: bool
) -> None:
    """Only a present, literally null slot says Flow withdrew a date (#1375)."""
    from gflow_cli.api.model_catalog import parse_htrjv_families

    entry = ["Veo 3.1 - Fast", [["veo_3_1_t2v_fast"]], True, "veo_3_1_fast", *row_tail]
    (family,) = parse_htrjv_families([entry])
    assert family.date_readable is readable


def test_parser_ignores_payloads_with_no_families() -> None:
    from gflow_cli.api.model_catalog import parse_htrjv_families

    assert parse_htrjv_families(None) == []
    assert parse_htrjv_families({"not": "a list"}) == []
    assert parse_htrjv_families([[1, 2, 3], ["only a name"]]) == []


# --- #1550: the cross-check. A refreshed fixture that adds or drops a model fails here. ---


def test_the_recorded_catalog_matches_gflows_mapping() -> None:
    """Every family is mapped or ignored, every mapped family is present, dates agree."""
    from gflow_cli.api.model_catalog import classify_catalog, parse_htrjv_families

    assert classify_catalog(parse_htrjv_families(_recorded()), today=_BEFORE) == []


def test_every_image_model_is_mapped_or_recorded_as_unlisted() -> None:
    from gflow_cli.api.image import Model
    from gflow_cli.api.model_catalog import IMAGE_FAMILY, UNLISTED_MODELS

    assert set(IMAGE_FAMILY).isdisjoint(UNLISTED_MODELS)
    assert set(IMAGE_FAMILY) | set(UNLISTED_MODELS) == set(Model)


def test_direct_transport_wire_names_are_the_catalog_keys() -> None:
    from gflow_cli.api.model_catalog import IMAGE_FAMILY
    from gflow_cli.api.transports.direct_http import _WIRE_MODEL

    for model, wire in _WIRE_MODEL.items():
        assert IMAGE_FAMILY[model][1] == wire, model


_BEFORE = date(2026, 11, 27)  # before the 2026-12-07 retirement


def _family(key: str, *, usages: tuple[str, ...] = (), when: date | None = None) -> Any:
    from gflow_cli.api.model_catalog import ModelFamily

    return ModelFamily(key=key, display_name=key, enabled=True, retires_on=when, usages=usages)


def _baseline() -> list[Any]:
    from gflow_cli.api.model_catalog import parse_htrjv_families

    return parse_htrjv_families(_recorded())


def _classify(families: list[Any], today: date = _BEFORE) -> list[tuple[str, str]]:
    from gflow_cli.api.model_catalog import classify_catalog

    return [(d.kind.value, d.line) for d in classify_catalog(families, today=today)]


def test_a_family_gflow_neither_maps_nor_ignores_is_added() -> None:
    assert _classify([*_baseline(), _family("veo_4")]) == [
        ("added", "added family veo_4 (veo_4): not mapped in gflow")
    ]


def test_a_mapped_family_dropped_before_any_retirement_is_a_break() -> None:
    families = [f for f in _baseline() if f.key != "veo_3_1_lite"]
    assert _classify(families) == [
        ("break", "removed family veo_3_1_lite: gflow maps veo_3_1_lite")
    ]


def test_the_retiring_families_dropped_on_their_date_are_retired_as_scheduled() -> None:
    """2026-12-07: Flow drops abra, veo_3_1_fast and veo_3_1_quality. Expected, not a break."""
    gone = {"abra", "veo_3_1_fast", "veo_3_1_quality"}
    families = [f for f in _baseline() if f.key not in gone]

    kinds = {kind for kind, _ in _classify(families, today=_ON)}
    assert kinds == {"retired"}
    assert len(_classify(families, today=_ON)) == 3
    assert {kind for kind, _ in _classify(families, today=date(2027, 1, 1))} == {"retired"}


def test_a_retiring_family_dropped_before_its_grace_is_a_break() -> None:
    families = [f for f in _baseline() if f.key != "abra"]
    assert _classify(families, today=date(2026, 12, 5)) == [
        ("break", "removed family abra: gflow maps omni_flash")
    ]


def test_upsampler_e_is_ignored_not_added() -> None:
    """#2068: an upscaler family gflow does not select by key."""
    from gflow_cli.api.model_catalog import IGNORED_FAMILIES

    assert "upscale" in IGNORED_FAMILIES["upsampler_e"]
    assert ("added", "added family upsampler_e (upsampler_e): not mapped in gflow") not in (
        _classify([*_baseline(), _family("upsampler_e")])
    )


def test_an_ignored_family_dropped_or_renamed_is_an_ignored_change() -> None:
    families = [
        _family("gemini_tts_2") if f.key == "gemini_tts" else f
        for f in _baseline()
        if f.key != "upsample_4k"
    ]
    assert _classify(families) == [
        ("added", "added family gemini_tts_2 (gemini_tts_2): not mapped in gflow"),
        ("ignored", "removed family upsample_4k: listed as ignored in gflow"),
        ("ignored", "removed family gemini_tts: listed as ignored in gflow"),
    ]


def test_an_image_wire_key_flow_dropped_is_a_break() -> None:
    families = [
        _family("harbor_seal", usages=("HARBOR_SEAL_2",)) if f.key == "harbor_seal" else f
        for f in _baseline()
    ]
    assert _classify(families) == [
        ("added", "family harbor_seal lists HARBOR_SEAL_2: gflow has no mapping for it"),
        ("break", "family harbor_seal no longer lists HARBOR_SEAL: gflow sends it for HARBOR_SEAL"),
    ]


def test_an_unmapped_key_inside_an_image_family_is_added() -> None:
    families = [
        _family("harbor_seal", usages=("HARBOR_SEAL", "HARBOR_SEAL_PRO"))
        if f.key == "harbor_seal"
        else f
        for f in _baseline()
    ]
    assert _classify(families) == [
        ("added", "family harbor_seal lists HARBOR_SEAL_PRO: gflow has no mapping for it")
    ]


def test_paper_volcano_maps_nano_banana_3_and_breaks_if_key_dropped() -> None:
    from gflow_cli.api.image import Model as ImageModel
    from gflow_cli.api.model_catalog import IMAGE_FAMILY

    assert IMAGE_FAMILY[ImageModel.BELUGA_THINKING_MED] == ("paper_volcano", "BELUGA_THINKING_MED")
    families = [
        _family("paper_volcano", usages=("BELUGA_THINKING_HIGH",))
        if f.key == "paper_volcano"
        else f
        for f in _baseline()
    ]
    assert _classify(families) == [
        ("added", "family paper_volcano lists BELUGA_THINKING_HIGH: gflow has no mapping for it"),
        (
            "break",
            "family paper_volcano no longer lists BELUGA_THINKING_MED: "
            "gflow sends it for BELUGA_THINKING_MED",
        ),
    ]


def _with_dates(moved: dict[str, date | None]) -> list[Any]:
    return [replace(f, retires_on=moved[f.key]) if f.key in moved else f for f in _baseline()]


def test_a_mapped_video_familys_new_later_or_withdrawn_date_is_information() -> None:
    families = _with_dates(
        {
            "veo_3_1_lite": date(2027, 1, 31),
            "veo_3_1_fast": date(2026, 12, 12),
            "veo_3_1_quality": None,
        }
    )
    assert _classify(families) == [
        ("added", "veo_3_1_lite: new retirement date 2027-01-31"),
        ("added", "veo_3_1_fast: retirement date moved 2026-12-07 -> 2026-12-12"),
        ("added", "veo_3_1_quality: retirement date 2026-12-07 withdrawn"),
    ]


def test_a_mapped_video_familys_date_moved_earlier_is_a_break() -> None:
    families = _with_dates({"veo_3_1_fast": date(2026, 12, 1)})
    assert _classify(families) == [
        ("break", "veo_3_1_fast: retirement date moved 2026-12-07 -> 2026-12-01")
    ]


@pytest.mark.parametrize(
    ("key", "kind"),
    [("veo_4", "added"), ("harbor_seal", "added"), ("gemini_tts", "ignored")],
)
def test_a_date_on_a_new_image_or_ignored_family_is_not_a_break(key: str, kind: str) -> None:
    """gflow carries no date for these families, so one is news, never exit 33."""
    when = date(2027, 3, 1)
    others = [f for f in _baseline() if f.key != key]
    usages = next((f.usages for f in _baseline() if f.key == key), ())
    diffs = _classify([*others, _family(key, usages=usages, when=when)])
    assert (kind, f"{key}: new retirement date {when}") in diffs
    assert all(k != "break" for k, _ in diffs)


def test_an_image_date_moved_earlier_is_a_break() -> None:
    families = [
        replace(f, retires_on=date(2026, 12, 15)) if f.key == "nano_banana_pro" else f
        for f in _baseline()
    ]
    assert _classify(families) == [
        ("break", "nano_banana_pro: retirement date moved 2026-12-22 -> 2026-12-15")
    ]


def test_an_unreadable_date_slot_is_not_a_withdrawn_date() -> None:
    families = [
        replace(f, retires_on=None, date_readable=False) if f.key == "nano_banana_pro" else f
        for f in _baseline()
    ]
    assert _classify(families) == []


@pytest.mark.parametrize(
    ("day", "kind"), [(date(2026, 12, 20), "break"), (date(2026, 12, 22), "retired")]
)
def test_an_image_family_dropped_on_its_date_is_retired_as_scheduled(day: date, kind: str) -> None:
    families = [f for f in _baseline() if f.key != "nano_banana_pro"]
    assert [k for k, _ in _classify(families, today=day)] == [kind]


def test_an_empty_catalog_is_a_break() -> None:
    [(kind, line)] = _classify([])
    assert kind == "break"
    assert "no model families" in line


def test_the_parser_keeps_each_familys_usage_keys() -> None:
    by_key = {f.key: f for f in _baseline()}
    assert by_key["nano_banana_pro"].usages == ("GEM_PIX_2",)
    assert "abra_t2v_4s" in by_key["abra"].usages


def test_the_retirement_day_has_one_day_of_grace_for_the_local_clock() -> None:
    """Flow's date has no zone and ``date.today()`` is local: due - 1 day counts as retired."""
    gone = {"abra", "veo_3_1_fast", "veo_3_1_quality"}
    families = [f for f in _baseline() if f.key not in gone]
    assert {k for k, _ in _classify(families, today=date(2026, 12, 6))} == {"retired"}
    assert {k for k, _ in _classify(families, today=date(2026, 12, 5))} == {"break"}


# --- #1375 slice 2: snapshot and resolution value objects --------------------


def test_catalog_snapshot_round_trips_and_resolves_per_model_dates() -> None:
    from datetime import UTC, datetime

    from gflow_cli.api.model_catalog import (
        CatalogResolution,
        CatalogSnapshot,
        CatalogSource,
        FamilySnapshot,
        parse_htrjv_families,
    )

    observed = datetime(2026, 12, 3, 21, 0, 0, tzinfo=UTC)
    snap = CatalogSnapshot.from_families(
        parse_htrjv_families(_recorded()), observed_at=observed, listed=frozenset()
    )
    reloaded = CatalogSnapshot.from_dict(snap.to_dict())
    assert reloaded == snap

    # Custom snapshot: moved date, withdrawn date, new date, and an absent family (abra).
    custom = CatalogSnapshot(
        observed_at=observed,
        families=(
            FamilySnapshot("veo_3_1_fast", date(2026, 12, 19)),
            FamilySnapshot("veo_3_1_quality", None),
            FamilySnapshot("veo_3_1_lite", date(2027, 2, 1)),
        ),
    )
    res = CatalogResolution(source=CatalogSource.LIVE, observed_at=observed, snapshot=custom)
    assert res.retires_on(VideoModel.VEO_3_1_FAST) == date(2026, 12, 19)
    assert res.retires_on(VideoModel.VEO_3_1_QUALITY) is None
    assert res.retires_on(VideoModel.VEO_3_1_LITE) == date(2027, 2, 1)
    # Absent family falls back to static table and reports static provenance for that model.
    assert res.retires_on(VideoModel.OMNI_FLASH) == _ON
    assert res.model_provenance(VideoModel.VEO_3_1_FAST) == (
        CatalogSource.LIVE,
        "2026-12-03T21:00:00Z",
    )
    assert res.model_provenance(VideoModel.OMNI_FLASH) == (CatalogSource.STATIC, None)
    assert res.provenance_dict() == {"source": "live", "observed_at": "2026-12-03T21:00:00Z"}


def test_catalog_snapshot_from_dict_rejects_malformed_shapes() -> None:
    from gflow_cli.api.model_catalog import CatalogSnapshot

    assert CatalogSnapshot.from_dict("not-a-dict") is None
    assert (
        CatalogSnapshot.from_dict(
            {"schema": 2, "observed_at": "2026-12-03T21:00:00Z", "families": []}
        )
        is None
    )
    assert (
        CatalogSnapshot.from_dict(
            {
                "schema": 1,
                "observed_at": "bad-ts",
                "families": [{"key": "abra", "enabled": True, "retires_on": None}],
            }
        )
        is None
    )
    assert (
        CatalogSnapshot.from_dict(
            {"schema": 1, "observed_at": "2026-12-03T21:00:00Z", "families": []}
        )
        is None
    )
    assert (
        CatalogSnapshot.from_dict(
            {
                "schema": 1,
                "observed_at": "2026-12-03T21:00:00Z",
                "families": [{"key": "abra", "enabled": True, "retires_on": "not-a-date"}],
            }
        )
        is None
    )


def test_snapshot_rejects_observed_at_that_overflows_utc_conversion() -> None:
    from gflow_cli.api.model_catalog import CatalogSnapshot

    doc = {
        "schema": 1,
        "observed_at": "0001-01-01T00:00:00+01:00",
        "families": [{"key": "abra", "retires_on": None}],
    }
    assert CatalogSnapshot.from_dict(doc) is None


def test_snapshot_family_without_retires_on_key_is_invalid() -> None:
    from gflow_cli.api.model_catalog import CatalogSnapshot

    base = {"schema": 1, "observed_at": "2026-12-03T21:00:00Z"}
    assert CatalogSnapshot.from_dict({**base, "families": [{"key": "abra"}]}) is None
    assert CatalogSnapshot.from_dict({**base, "families": [{"key": "abra", "retires_on": None}]})


@pytest.mark.parametrize(
    ("live", "expected"),
    [(date(2027, 1, 5), date(2027, 1, 5)), (None, None)],
    ids=["moved", "withdrawn"],
)
def test_an_image_models_live_date_wins_over_the_built_in_one(
    live: date | None, expected: date | None
) -> None:
    snapshot = CatalogSnapshot(
        observed_at=datetime(2026, 12, 13, tzinfo=UTC),
        families=(FamilySnapshot("nano_banana_pro", live),),
    )
    resolution = CatalogResolution(CatalogSource.LIVE, snapshot.observed_at, snapshot)
    assert resolution.retires_on(ImageModel.GEM_PIX_2) == expected
    assert CatalogResolution.static().retires_on(ImageModel.GEM_PIX_2) == date(2026, 12, 22)
