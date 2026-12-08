"""The ``Zzl0ze`` project read on flow.google.com -> characters, voices, image media.

Fixture: ``tests/api/fixtures/zzl0ze_reply.json`` — a real reply captured 2026-10-16
(docs/superpowers/spikes/2026-10-16-migrated-character-lifecycle-wire.md), every URL
replaced by a placeholder and every UUID by a deterministic fake. Edge rows are built
in the tests from the measured shapes.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from gflow_cli.api.character import VOICE_NAMES, voice_from_wire
from gflow_cli.api.transports import migrated_character, migrated_composer
from gflow_cli.api.transports.migrated_character import ProjectRead, parse_project_read
from gflow_cli.errors import (
    RpcResponseUnavailableError,
    TransportTimeoutError,
    WireFormatError,
    is_retryable,
)

_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "zzl0ze_reply.json"
_PROJECT = "00000000-0000-4000-8000-000000000003"
_ENTITY = "00000000-0000-4000-8000-000000000004"
_PORTRAIT_WF = "00000000-0000-4000-8000-000000000005"
_BODY_WF = "00000000-0000-4000-8000-000000000001"


def _payload() -> list[Any]:
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))


def _read() -> ProjectRead:
    return parse_project_read(_payload())


@pytest.mark.parametrize("error", [TransportTimeoutError, RpcResponseUnavailableError])
async def test_trash_character_with_no_reply_requires_reconciliation(
    monkeypatch: pytest.MonkeyPatch,
    error: type[TransportTimeoutError] | type[RpcResponseUnavailableError],
) -> None:
    page = Mock()
    click = AsyncMock()
    page.locator.return_value.click = click
    monkeypatch.setattr(migrated_character, "_open_editor", AsyncMock())

    async def no_reply(_page, rpcid, action, *, timeout_s, write, accept):
        assert rpcid == migrated_character.PATCH_RPC
        assert write is True
        await action()
        raise error("missing reply")

    monkeypatch.setattr(migrated_composer, "rpc_reply", no_reply)
    with pytest.raises(RpcResponseUnavailableError) as exc:
        await migrated_character.trash_character(page, _PROJECT, _ENTITY)

    click.assert_awaited_once_with()
    assert not is_retryable(exc.value)
    assert exc.value.to_problem_details()["next_action"] == "reconcile"
    assert exc.value.to_problem_details()["charged"] == "no"
    assert "Trash" in str(exc.value.remediation_hint)


def _trash_with_reply(monkeypatch: pytest.MonkeyPatch, reply: object) -> Mock:
    page = Mock()
    page.locator.return_value.click = AsyncMock()
    monkeypatch.setattr(migrated_character, "_open_editor", AsyncMock())
    monkeypatch.setattr(migrated_composer, "rpc_reply", AsyncMock(return_value=reply))
    return page


async def test_trash_character_accepts_its_archive_echo_and_filters_other_characters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = _trash_with_reply(monkeypatch, [[_PROJECT, _ENTITY, None, [1, "Zoro", [], None, True]]])
    await migrated_character.trash_character(page, _PROJECT, _ENTITY)
    accept = migrated_composer.rpc_reply.await_args.kwargs["accept"]  # type: ignore[attr-defined]
    archived = [1, "Zoro", [], None, True]
    assert accept([[_PROJECT, _ENTITY, None, archived]])
    assert not accept([[_PROJECT, _PORTRAIT_WF, None, archived]])
    assert not accept([[_BODY_WF, _ENTITY, None, archived]])
    assert accept(["unparseable"])  # left to the drift check
    assert accept([[_PROJECT, 7, None, archived]])  # a changed id shape is drift, not a wait


@pytest.mark.parametrize(
    "row",
    [
        [_PROJECT, _ENTITY, None, [1, "Zoro", [], None, False]],
        [_PROJECT, _ENTITY, None, [1, "Zoro"]],
        [_PROJECT, _PORTRAIT_WF, None, [1, "Zoro", [], None, True]],
        [_BODY_WF, _ENTITY, None, [1, "Zoro", [], None, True]],
        [_PROJECT, _ENTITY, None, [2, "Zoro", [], None, True]],
    ],
    ids=["not-archived", "no-archive-slot", "other-entity", "other-project", "not-a-character"],
)
async def test_trash_character_refuses_an_echo_that_does_not_confirm_the_archive(
    monkeypatch: pytest.MonkeyPatch, row: list[Any]
) -> None:
    page = _trash_with_reply(monkeypatch, [row])
    with pytest.raises(WireFormatError, match="archived") as exc:
        await migrated_character.trash_character(page, _PROJECT, _ENTITY)
    assert not is_retryable(exc.value)
    assert exc.value.to_problem_details()["next_action"] == "reconcile"
    assert "Trash" in str(exc.value.remediation_hint)


async def test_trash_character_types_a_browser_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError

    from gflow_cli.errors import UiSelectorDriftError

    monkeypatch.setattr(
        migrated_character, "_open_editor", AsyncMock(side_effect=PlaywrightTimeoutError("x"))
    )
    with pytest.raises(UiSelectorDriftError, match="Trash"):
        await migrated_character.trash_character(Mock(), _PROJECT, _ENTITY)


class TestCharacters:
    def test_the_character_row_becomes_a_character(self) -> None:
        (char,) = _read().characters
        assert char.entity_id == _ENTITY
        assert char.project_id == _PROJECT
        assert char.display_name == "Personnage sans titre"
        assert char.workflow_ids == (_PORTRAIT_WF, _BODY_WF)
        assert char.personality == "soft"

    @pytest.mark.parametrize(("flag", "listed"), [(True, False), (False, True)])
    def test_project_read_uses_the_archived_flag(self, flag: bool, listed: bool) -> None:
        payload = _payload()
        info = payload[5][0][3]
        info[3:] = [None, flag]
        assert bool(parse_project_read(payload, project_id=_PROJECT).characters) is listed

    def test_each_workflow_maps_to_its_own_primary_media_id(self) -> None:
        """#1811: slot 1 items are ``[workflow id, _, _, [.., primary media id at 4], ..]``."""
        media = _read().primary_media_ids
        assert media[_PORTRAIT_WF] == "00000000-0000-4000-8000-000000000006"
        assert media[_BODY_WF] == "00000000-0000-4000-8000-000000000002"

    def test_a_media_id_that_is_not_a_uuid_is_left_out(self) -> None:
        """A URL here would be fetched by ``download`` with the session's cookies."""
        payload = _payload()
        payload[1][0][3][4] = "https://example.invalid/x"
        assert _BODY_WF not in parse_project_read(payload).primary_media_ids

    def test_an_item_without_a_media_id_is_left_out(self) -> None:
        payload = _payload()
        payload[1][0][3][4] = None
        payload[1].append("not an item")
        assert _BODY_WF not in parse_project_read(payload).primary_media_ids

    def test_the_read_counts_every_slot_1_item(self) -> None:
        """#1811: a listing at the measured page size may be capped; the count says so."""
        payload = _payload()
        payload[1].append("not an item")
        assert parse_project_read(payload).item_count == len(payload[1])

    def test_the_voice_is_canonical_not_wire_case(self) -> None:
        (char,) = _read().characters
        assert char.voice == "Aoede"

    def test_a_fresh_character_has_no_images_voice_or_personality(self) -> None:
        payload = _payload()
        row = copy.deepcopy(payload[5][0])
        row[1] = "00000000-0000-4000-8000-0000000000ff"
        row[3] = [1, "Personnage sans titre", []]
        row[4] = None
        payload[5].append(row)
        fresh = next(c for c in parse_project_read(payload).characters if c.entity_id == row[1])
        assert fresh.workflow_ids == ()
        assert fresh.voice is None
        assert fresh.personality is None
        assert fresh.thumbnail_media_id is None

    def test_a_null_voice_slot_with_a_personality(self) -> None:
        payload = _payload()
        payload[5][0][3] = [1, "Nora", [[[_PORTRAIT_WF]], None, "calm, precise"]]
        (char,) = parse_project_read(payload).characters
        assert char.voice is None
        assert char.personality == "calm, precise"
        assert char.workflow_ids == (_PORTRAIT_WF,)

    def test_a_project_with_no_characters_reads_as_empty_not_as_drift(self) -> None:
        payload = _payload()
        payload[5] = None
        assert parse_project_read(payload).characters == ()

    def test_parse_project_read_keeps_only_requested_projects_rows(self) -> None:
        payload = _payload()
        other_row = copy.deepcopy(payload[5][0])
        other_row[0] = "00000000-0000-4000-8000-000000000099"
        other_row[1] = "00000000-0000-4000-8000-0000000000aa"
        other_row[3][1] = "Wrong Project Character"
        payload[5].insert(0, other_row)

        chars = parse_project_read(payload, project_id=_PROJECT).characters
        assert [c.entity_id for c in chars] == [_ENTITY]

    def test_non_character_entity_kind_is_skipped(self) -> None:
        payload = _payload()
        scene_row = copy.deepcopy(payload[5][0])
        scene_row[1] = "00000000-0000-4000-8000-0000000000bb"
        scene_row[3] = [2, "A Scene", []]
        payload[5].append(scene_row)

        chars = parse_project_read(payload).characters
        assert [c.display_name for c in chars] == ["Personnage sans titre"]

    def test_the_character_dto_still_carries_no_url(self) -> None:
        (char,) = _read().characters
        assert "https://" not in repr(char)


class TestVoices:
    def test_the_live_catalog_is_read(self) -> None:
        voices = _read().voices
        assert len(voices) == 30
        names = [v.name for v in voices]
        assert "Enceladus" in names
        aoede = next(v for v in voices if v.name == "Aoede")
        assert aoede.description == "Female, breezy, mid pitch"

    def test_the_offline_list_has_caught_up_with_the_live_one(self) -> None:
        live = {v.name for v in _read().voices}
        assert live <= set(VOICE_NAMES)

    @pytest.mark.parametrize("given", ["Aoede", "aoede", "AOEDE"])
    def test_voice_case_round_trips(self, given: str) -> None:
        assert voice_from_wire(given) == "Aoede"

    def test_an_unknown_wire_voice_keeps_its_identity(self) -> None:
        # A voice Flow adds before gflow knows it must be kept verbatim, never renamed.
        assert voice_from_wire("myCustomVoice") == "myCustomVoice"


class TestDrift:
    def test_a_non_list_reply_is_wire_drift(self) -> None:
        with pytest.raises(WireFormatError) as exc:
            parse_project_read({"not": "a list"})
        assert exc.value.route == "batchexecute:Zzl0ze"

    def test_a_malformed_character_row_is_drift_not_silently_skipped(self) -> None:
        payload = _payload()
        payload[5][0] = ["only", "two"]
        with pytest.raises(WireFormatError) as exc:
            parse_project_read(payload)
        assert "Zzl0ze" in str(exc.value)

    def test_non_list_character_slot_is_wire_drift(self) -> None:
        payload = _payload()
        payload[5] = "not-a-list"
        with pytest.raises(WireFormatError, match=r"slot 5 \(characters\) is not a list"):
            parse_project_read(payload)

    def test_bool_entity_kind_is_wire_drift(self) -> None:
        payload = _payload()
        payload[5][0][3][0] = True
        with pytest.raises(WireFormatError, match="a character row has no"):
            parse_project_read(payload)

    def test_non_list_character_parts_is_wire_drift_while_none_parses(self) -> None:
        drifted = _payload()
        drifted[5][0][3] = [1, "Nora", "oops"]
        with pytest.raises(WireFormatError, match="character parts") as exc:
            parse_project_read(drifted)
        assert exc.value.route == "batchexecute:Zzl0ze"

        none_parts = _payload()
        none_parts[5][0][3] = [1, "Nora", None]
        (char,) = parse_project_read(none_parts).characters
        assert char.display_name == "Nora"
        assert char.workflow_ids == ()
        assert char.voice is None
        assert char.personality is None

    def test_malformed_image_refs_are_wire_drift(self) -> None:
        """CodeRabbit on #1306: a bad images container or ref read as "no workflows"."""
        bad_container = _payload()
        bad_container[5][0][3][2][0] = "oops"
        with pytest.raises(WireFormatError, match="character images are not"):
            parse_project_read(bad_container)

        bad_ref = _payload()
        bad_ref[5][0][3][2][0] = ["not-a-ref"]
        with pytest.raises(WireFormatError, match="character image ref is not"):
            parse_project_read(bad_ref)

        no_images = _payload()
        no_images[5][0][3][2][0] = None
        (char,) = parse_project_read(no_images).characters
        assert char.workflow_ids == ()

    def test_non_list_voice_refs_cell_is_wire_drift(self) -> None:
        payload = _payload()
        payload[5][0][3][2][1] = "aoede"
        with pytest.raises(WireFormatError, match="character voice refs are not"):
            parse_project_read(payload)

    def test_drifted_single_element_voice_ref_raises_wire_format_error(self) -> None:
        payload = _payload()
        payload[0] = "https://lh3.googleusercontent.com/asb/SECRET-VOICE-CAPABILITY"
        payload[5][0][3][2][1] = [["aoede"]]
        with pytest.raises(WireFormatError) as exc:
            parse_project_read(payload)
        assert exc.value.route == "batchexecute:Zzl0ze"
        assert "SECRET-VOICE-CAPABILITY" not in str(exc.value)
        assert "SECRET-VOICE-CAPABILITY" not in json.dumps(exc.value.discovery)

    def test_drift_detail_carries_no_capability_link(self) -> None:
        # Planted at index 0 so it sits inside the first 200 chars of discovery_head.
        payload = ["https://lh3.googleusercontent.com/asb/SECRET-PATH-xyz"]
        with pytest.raises(WireFormatError) as exc:
            parse_project_read(payload)
        head = (exc.value.discovery or {}).get("payload_head", "")
        assert "<redacted:url>" in head
        assert "SECRET-PATH" not in str(exc.value)
        assert "SECRET-PATH" not in json.dumps(exc.value.discovery)


def test_character_doc_matches_zzl0ze_row_and_voice_layout() -> None:
    doc = (Path(__file__).resolve().parents[3] / "docs" / "CHARACTER.md").read_text(
        encoding="utf-8"
    )
    assert "[project, entity_id, _, [1, name, [images, voices, personality]]" in doc
    assert '[[null, "<wire id>"]]' in doc
    assert "voiceRefs[0][0]" not in doc
    assert "[entityId, projectId," not in doc


async def test_a_reread_that_drifts_after_the_upload_still_warns_a_character_may_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1810: the project read is a free read only on its own. After the portrait upload
    left the page with no reply, a drifting re-read must keep the reconcile warning."""

    async def _sent_without_reply(
        _page: object, _project: str, _portrait: Path, sent: set[str]
    ) -> tuple[dict[str, Any], set[str]]:
        sent.add(migrated_character.CREATE_RPC)
        return {}, sent

    async def _drifting_read(_page: object, _project: str) -> ProjectRead:
        return parse_project_read(["bad"])

    monkeypatch.setattr(migrated_character, "_create_attempt", _sent_without_reply)
    monkeypatch.setattr(migrated_character, "read_project", _drifting_read)

    with pytest.raises(WireFormatError) as exc:
        await migrated_character._attempt_once(  # pyright: ignore[reportPrivateUsage]
            Mock(url=""), "proj-1", Path("portrait.png"), set()
        )

    problem = exc.value.to_problem_details()
    assert problem["charged"] == "maybe"
    assert problem["next_action"] == "reconcile"
    assert "may have created a character" in problem.get("remediation_hint", "")
