"""Tests for the pure ogiZ0b frame builder."""

from __future__ import annotations

import json
from urllib.parse import parse_qs

import pytest

from gflow_cli.api.image import Aspect
from gflow_cli.api.transports.frame_builder import build_ogiz0b_body


def _decode_body(body: str) -> tuple[str, list[object], str]:
    form = parse_qs(body)
    f_req_value = form["f.req"][0]
    outer = json.loads(f_req_value)
    rpcid, inner_json, _, _ = outer[0][0]
    return rpcid, json.loads(inner_json), inner_json


def test_builds_proven_ogiz0b_wire_shape() -> None:
    body = build_ogiz0b_body(
        prompt="a fox",
        model="IMAGEN",
        project_id="project-123",
        recaptcha_token="captcha-456",
        at_token="at-789",
        batch_id="batch-abc",
        entry_seeds=(12345,),
    )

    form = parse_qs(body)
    outer = json.loads(form["f.req"][0])
    assert len(outer) == 1
    assert len(outer[0]) == 1
    rpcid, inner_json, none_value, generic = outer[0][0]
    assert rpcid == "ogiZ0b"
    assert isinstance(inner_json, str)
    assert none_value is None
    assert generic == "generic"
    assert form["at"] == ["at-789"]

    inner = json.loads(inner_json)
    ctx = inner[3]
    entry = inner[1][0]
    assert len(ctx) == 11
    assert ctx[5] == "project-123"
    assert ctx[10] == ["captcha-456", 1]
    assert len(entry) == 12
    assert entry[3] == 12345
    assert entry[4] == 2
    assert entry[5] == "IMAGEN"
    assert entry[8] == [[["a fox"]]]
    assert inner[4] == ["batch-abc"]
    assert entry[7] == ctx
    assert entry[7] is not ctx


def test_build_is_deterministic_for_the_same_inputs() -> None:
    values = {
        "prompt": "a fox",
        "model": "IMAGEN",
        "project_id": "project-123",
        "recaptcha_token": "captcha-456",
        "at_token": "at-789",
        "batch_id": "batch-abc",
        "entry_seeds": (12345,),
    }

    assert build_ogiz0b_body(**values) == build_ogiz0b_body(**values)


def test_prompt_round_trips_through_form_and_compact_inner_json() -> None:
    prompt = 'a "fox" & café\n'
    body = build_ogiz0b_body(
        prompt=prompt,
        model="IMAGEN",
        project_id="project-123",
        recaptcha_token="captcha-456",
        at_token="at-789",
        batch_id="batch-abc",
        entry_seeds=(12345,),
    )

    rpcid, inner, inner_json = _decode_body(body)

    assert rpcid == "ogiZ0b"
    assert inner[1][0][8] == [[[prompt]]]
    assert inner_json == json.dumps(inner, separators=(",", ":"))


@pytest.mark.parametrize(
    ("aspect", "wire"),
    [
        (Aspect.SQUARE, 1),
        (Aspect.PORTRAIT, 2),
        (Aspect.LANDSCAPE, 3),
        (Aspect.PORTRAIT_THREE_FOUR, 4),
        (Aspect.LANDSCAPE_FOUR_THREE, 5),
    ],
)
def test_aspect_goes_to_entry_4_as_flows_own_enum(aspect: Aspect, wire: int) -> None:
    """Values measured 2026-11-22 from route-aborted captures of Flow's own submit."""
    _, inner, _ = _decode_body(_build(aspect=aspect))
    assert inner[1][0][4] == wire


def test_unmeasured_aspect_refuses_direct_wire_build() -> None:
    from gflow_cli.api.transports.frame_builder import build_ny6mhc_body

    with pytest.raises(ValueError, match="Unmeasured wire aspect"):
        _build(aspect=Aspect.PORTRAIT_FOUR_FIVE)
    with pytest.raises(ValueError, match="Unmeasured wire aspect"):
        build_ny6mhc_body(
            prompt="poster",
            aspect=Aspect.LANDSCAPE_TWENTY_ONE_NINE,
            project_id="project-123",
            recaptcha_token="captcha-456",
            at_token="at-789",
        )


def test_count_is_one_entry_per_image_each_with_its_own_seed() -> None:
    _, inner, _ = _decode_body(_build(entry_seeds=(11, 22)))
    entries = inner[1]
    assert [e[3] for e in entries] == [11, 22]
    assert all(e[7] == inner[3] for e in entries)
    assert entries[0] is not entries[1]
    assert inner[4] == ["batch-abc"]  # one batch id for the whole POST


def test_no_seed_is_refused() -> None:
    with pytest.raises(ValueError, match="entry_seeds"):
        _build(entry_seeds=())


def _build(**overrides: object) -> str:
    values: dict[str, object] = {
        "prompt": "a fox",
        "model": "IMAGEN",
        "project_id": "project-123",
        "recaptcha_token": "captcha-456",
        "at_token": "at-789",
        "batch_id": "batch-abc",
        "entry_seeds": (12345,),
    }
    return build_ogiz0b_body(**(values | overrides))  # type: ignore[arg-type]


def test_an_in_project_reference_rides_slot_2_and_a_prompt_chip() -> None:
    """Flow's own in-project I2I submit, captured 2026-11-22: the media id at entry[2], and
    the same id + display name as a chip ahead of the text (which gains two spaces)."""
    _, inner, _ = _decode_body(_build(references=(("media-1", "Lighthouse"),)))
    entry = inner[1][0]
    assert entry[2] == [["media-1", None, None, None, 1]]
    assert entry[8] == [[[None, [["media-1", "Lighthouse"]]], ["  a fox"]]]


def test_two_references_are_two_chips_with_a_spacer_between() -> None:
    """Flow's own two-reference I2I submit, captured 2026-12-08 (#1906): one chip run per
    image, a two-space text run between them, and the text after the last chip. A single
    chip run holding both images is refused by Flow (rpc error 3)."""
    _, inner, _ = _decode_body(_build(references=(("m-1", "Cliff"), ("m-2", "Dawn"))))
    entry = inner[1][0]
    assert entry[2] == [["m-1", None, None, None, 1], ["m-2", None, None, None, 1]]
    assert entry[8] == [
        [[None, [["m-1", "Cliff"]]], ["  "], [None, [["m-2", "Dawn"]]], ["  a fox"]]
    ]


def test_no_reference_keeps_the_plain_prompt_document() -> None:
    _, inner, _ = _decode_body(_build())
    assert inner[1][0][2] is None
    assert inner[1][0][8] == [[["a fox"]]]


def test_a_character_rides_slot_10_and_a_character_chip() -> None:
    """Flow's own @Character submit, captured 2026-11-23: the entity id at entry[10], and a
    character chip [null, [null, null, [id, name]]] ahead of the text (one leading space)."""
    _, inner, _ = _decode_body(_build(characters=(("entity-1", "Skipper"),)))
    entry = inner[1][0]
    assert entry[10] == [["entity-1"]]
    assert entry[2] is None
    assert entry[8] == [[[None, [None, None, ["entity-1", "Skipper"]]], [" a fox"]]]


def test_no_character_leaves_slot_10_empty() -> None:
    _, inner, _ = _decode_body(_build())
    assert inner[1][0][10] is None


def test_multi_image_reference_repeats_slot_2_and_chip_on_every_entry() -> None:
    """#1455: count > 1 repeats entry[2] and the entry[8] chip identically across entries."""
    _, inner, _ = _decode_body(
        _build(entry_seeds=(11, 22, 33), references=(("media-1", "Lighthouse"),))
    )
    entries = inner[1]
    assert [e[3] for e in entries] == [11, 22, 33]
    for entry in entries:
        assert entry[2] == [["media-1", None, None, None, 1]]
        assert entry[8] == [[[None, [["media-1", "Lighthouse"]]], ["  a fox"]]]
        assert entry[10] is None


def test_multi_image_character_repeats_slot_10_and_chip_on_every_entry() -> None:
    """#1455: count > 1 repeats entry[10] and the entry[8] chip identically across entries."""
    _, inner, _ = _decode_body(
        _build(entry_seeds=(11, 22, 33), characters=(("entity-1", "Skipper"),))
    )
    entries = inner[1]
    assert [e[3] for e in entries] == [11, 22, 33]
    for entry in entries:
        assert entry[2] is None
        assert entry[8] == [[[None, [None, None, ["entity-1", "Skipper"]]], [" a fox"]]]
        assert entry[10] == [["entity-1"]]


def test_an_upload_body_matches_flows_own_maseq_frame() -> None:
    """Captured 2026-11-23 from Flow's own upload: ctx with the token, inline base64 bytes,
    MIME type, 1, four nulls, the display name, null, two client UUIDs."""
    from gflow_cli.api.transports.frame_builder import build_maseq_body

    body = build_maseq_body(
        project_id="project-123",
        recaptcha_token="captcha-456",
        at_token="at-789",
        image_bytes=b"\x89PNG\r\n",
        mime="image/png",
        display_name="face-1a2b3c4d.png",
        request_ids=("ID-A", "ID-B"),
    )
    form = parse_qs(body)
    assert form["at"] == ["at-789"]
    rpcid, inner_json, _, generic = json.loads(form["f.req"][0])[0][0]
    assert (rpcid, generic) == ("maseQ", "generic")
    frame = json.loads(inner_json)
    assert frame[0] == [
        None,
        22,
        None,
        None,
        None,
        "project-123",
        None,
        None,
        None,
        None,
        ["captcha-456", 1],
    ]
    assert frame[1] == "iVBORw0K"  # base64 of the bytes
    assert frame[2:8] == ["image/png", 1, None, None, None, None]
    assert frame[8:] == ["face-1a2b3c4d.png", None, "ID-A", "ID-B"]
    assert inner_json == json.dumps(frame, separators=(",", ":"))
