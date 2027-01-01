"""The sound plan: parsing and validation, before any request (#1797)."""

from __future__ import annotations

from typing import Any

import pytest

from gflow_cli.errors import ConfigurationError
from gflow_cli.services.sound_plan import Cost, Provenance, Sound, parse_sound_plan


def _plan(*sounds: dict[str, Any], **top: Any) -> dict[str, Any]:
    return {**top, "sounds": list(sounds)}


def _sound(**overrides: Any) -> dict[str, Any]:
    return {"id": "door", "prompt": "a door kicked open", "seconds": 2.0, **overrides}


def _refusal(data: dict[str, Any]) -> str:
    with pytest.raises(ConfigurationError) as caught:
        parse_sound_plan(data)
    assert caught.value.charged == "no"
    return caught.value.detail


def test_a_valid_plan_parses_with_defaults() -> None:
    plan = parse_sound_plan(_plan(_sound(), _sound(id="wind", seconds=3, influence=0.4)))
    assert plan.out == "."
    assert plan.sounds == (
        Sound("door", "a door kicked open", 2.0),
        Sound("wind", "a door kicked open", 3.0, influence=0.4),
    )
    assert plan.sounds[0].source == "elevenlabs"
    assert plan.sounds[0].file == "door.mp3"


def test_the_output_folder_is_read() -> None:
    assert parse_sound_plan(_plan(_sound(), out="sounds")).out == "sounds"


def test_a_plan_without_sounds_is_refused() -> None:
    assert "no sounds" in _refusal({"out": "x"})


def test_sounds_must_be_a_list_of_tables() -> None:
    assert "list of tables" in _refusal({"sounds": "door"})
    assert "list of tables" in _refusal({"sounds": ["door"]})


def test_the_output_folder_must_be_text() -> None:
    assert "out" in _refusal(_plan(_sound(), out=3))


def test_every_problem_is_reported_at_once() -> None:
    detail = _refusal(
        _plan(
            _sound(seconds="abc"),
            _sound(id="wind", prompt=""),
            _sound(id="wind", influence=1.5),
            {"prompt": "no id", "seconds": 1},
        )
    )
    for fragment in (
        "door: seconds must be a number",
        "wind: prompt",
        "wind is listed twice",
        "wind: influence must be a number from 0 to 1",
        "sound 4 needs an id",
    ):
        assert fragment in detail


@pytest.mark.parametrize("seconds", [0, -1, True, "2", None])
def test_seconds_must_be_a_positive_number(seconds: Any) -> None:
    assert "door: seconds" in _refusal(_plan(_sound(seconds=seconds)))


@pytest.mark.parametrize("influence", [-0.1, 1.01, False, "0.5"])
def test_influence_must_be_between_zero_and_one(influence: Any) -> None:
    assert "influence" in _refusal(_plan(_sound(influence=influence)))


@pytest.mark.parametrize("influence", [0, 1])
def test_influence_at_either_bound_is_accepted(influence: int) -> None:
    (sound,) = parse_sound_plan(_plan(_sound(influence=influence))).sounds
    assert sound.influence == influence


@pytest.mark.parametrize("sound_id", ["../escape", "a b", ".hidden", "", 7])
def test_an_id_must_be_a_plain_file_name(sound_id: Any) -> None:
    assert "id" in _refusal(_plan(_sound(id=sound_id)))


def test_an_unknown_source_is_refused() -> None:
    assert "source 'freesound'" in _refusal(_plan(_sound(source="freesound")))


def test_flow_music_source_is_accepted() -> None:
    (sound,) = parse_sound_plan(_plan(_sound(source="flow-music", seconds=30))).sounds
    assert sound.source == "flow-music"
    assert sound.seconds == 30.0


def test_an_unknown_field_is_refused_so_a_typo_is_not_ignored() -> None:
    assert "door: unknown field 'second'" in _refusal(_plan(_sound(second=2)))


def test_a_provenance_record_serialises_every_contract_field() -> None:
    record = Provenance(
        source="elevenlabs",
        prompt="rain",
        licence="ElevenLabs output terms",
        attribution="",
        cost=Cost(20, "credits"),
        requested_seconds=2.0,
        delivered_seconds=2.0,
        public_url=None,
    )
    assert record.payload() == {
        "source": "elevenlabs",
        "prompt": "rain",
        "licence": "ElevenLabs output terms",
        "attribution": "",
        "cost": {"amount": 20, "unit": "credits"},
        "requested_seconds": 2.0,
        "delivered_seconds": 2.0,
        "public_url": None,
        "estimated_cost": None,
    }


def test_ids_that_differ_only_in_case_are_duplicates() -> None:
    # door.mp3 and Door.mp3 are one file on Windows and macOS.
    assert "Door is listed twice" in _refusal(_plan(_sound(), _sound(id="Door")))


def test_an_unknown_top_level_key_is_refused() -> None:
    assert "unknown top-level field 'outdir'" in _refusal(_plan(_sound(), outdir="sounds"))


def test_an_id_too_long_for_its_attempt_file_name_is_refused() -> None:
    # <id>.<attempt>.mp3.part adds 32 characters; file names stop at 255 bytes.
    assert "at most 200 characters" in _refusal(_plan(_sound(id="a" * 201)))
    assert parse_sound_plan(_plan(_sound(id="a" * 200))).sounds[0].id == "a" * 200


def test_openverse_source_is_accepted() -> None:
    (sound,) = parse_sound_plan(_plan(_sound(source="openverse"))).sounds
    assert sound.source == "openverse"


def test_start_and_format_parse_for_flow_music() -> None:
    (sound,) = parse_sound_plan(
        _plan(_sound(source="flow-music", seconds=30, start=12.5, format="wav"))
    ).sounds
    assert sound.start == 12.5
    assert sound.format == "wav"
    assert sound.effective_format == "wav"
    assert sound.file == "door.wav"
    assert sound.full_file_name("wav") == "door.full.wav"


@pytest.mark.parametrize("start", [-0.1, float("nan"), float("inf"), True, "1"])
def test_start_must_be_a_non_negative_finite_number(start: Any) -> None:
    assert "door: start" in _refusal(_plan(_sound(source="flow-music", start=start)))


@pytest.mark.parametrize("fmt", ["ogg", "flac", 123, True])
def test_format_must_be_mp3_or_wav(fmt: Any) -> None:
    assert "door: format" in _refusal(_plan(_sound(source="flow-music", format=fmt)))


def test_provenance_omits_unset_optional_flow_music_fields() -> None:
    record = Provenance(
        source="flow-music",
        prompt="piano",
        licence="terms",
        attribution="",
        cost=Cost(5, "credits"),
        requested_seconds=2.0,
        delivered_seconds=2.0,
        public_url="https://media.flowmusic.app/clips/1.m4a",
        clip_id="clip-1",
        full_file="cue.full.m4a",
        start=1.5,
    )
    payload = record.payload()
    assert payload["clip_id"] == "clip-1"
    assert payload["full_file"] == "cue.full.m4a"
    assert payload["start"] == 1.5
    assert "wav_url" not in payload
    assert "lyrics" not in payload
