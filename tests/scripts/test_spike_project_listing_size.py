"""The listing-size probe compares IDs in memory and publishes counts only."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from scripts.dev import spike_project_listing_size as probe

PROJECT, FIRST, SECOND, WORKFLOW, SECOND_WF = (str(UUID(int=n, version=4)) for n in range(5))


def _reply(media: str, workflow: str, *, archived: bool = False) -> str:
    item = [media, None, None, ["private caption", None, archived, None, workflow]]
    return json.dumps([["wrb.fr", "Zzl0ze", json.dumps([None, [item], []])]])


@pytest.mark.asyncio
async def test_one_read_counts_later_frames_without_exposing_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    response = _reply(FIRST, WORKFLOW) + "\n" + _reply(SECOND, SECOND_WF)
    read = AsyncMock(return_value=response)
    monkeypatch.setattr(probe.flow_wire, "read_text", read)
    report = await probe.inspect_listing(tmp_path, PROJECT, {FIRST: WORKFLOW, SECOND: SECOND_WF})
    read.assert_awaited_once_with(
        tmp_path, "Zzl0ze", [f"projects/{PROJECT}", None, None, None, [1]]
    )
    assert report["controls"] == 2
    assert report["first_active"] == 1
    assert report["only_in_later_frames"] == 1
    assert report["matching_workflows"] == 1
    assert report["confirmed_unroutable"] == 1
    assert report["oldest_active"] is True and report["newest_active"] is False
    assert (
        report["frames"]
        == [{"items": 1, "media": 0, "marker": False, "complete": True, "dropped": 0}] * 2
    )
    for private in (FIRST, SECOND, WORKFLOW, SECOND_WF, PROJECT, "private caption"):
        assert private not in json.dumps(report)


@pytest.mark.parametrize("archived", [False, True])
def test_a_different_workflow_or_archived_clip_is_not_a_confirmed_candidate(
    archived: bool,
) -> None:
    frame = json.loads(json.loads(_reply(FIRST, WORKFLOW, archived=archived))[0][2])
    frame.append("possible continuation")
    report = probe.summarize([frame], {FIRST: WORKFLOW if archived else SECOND_WF})
    assert report["confirmed_unroutable"] == 0
    assert report["matching_workflows"] == int(archived)
    assert report["first_active"] == int(not archived)
    assert report["frames"][0]["marker"] is True
    assert report["frames"][0]["complete"] is False


def test_a_media_record_without_a_listing_item_is_not_an_active_clip() -> None:
    report = probe.summarize([[[], [], [[FIRST]]]], {FIRST: WORKFLOW})
    assert report["first_active"] == 0
    assert report["oldest_active"] is False and report["newest_active"] is False


def test_the_probe_never_contacts_the_migrated_host_when_labs_is_forced(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import sys

    from gflow_cli.config import reset_settings

    monkeypatch.setenv("GFLOW_CLI_FLOW_HOST", "labs.google")
    monkeypatch.setenv("GFLOW_CLI_WIRE_READS", "1")
    monkeypatch.setattr(probe.flow_wire, "proxy_configured", lambda: False)
    monkeypatch.setattr(sys, "argv", ["probe", "--profile", "example", "--project", PROJECT])
    reset_settings()
    probe.get_settings().profile_subdir("example").mkdir(parents=True)
    read = AsyncMock()
    monkeypatch.setattr(probe.flow_wire, "read_text", read)
    with pytest.raises(SystemExit) as exc:
        probe.main()
    assert exc.value.code == 2
    assert "flow.google.com" in capsys.readouterr().err
    read.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    ["", '[["wrb.fr","Zzl0ze","{}"]]', '[["wrb.fr","Zzl0ze",null,null,null,[7]]]'],
)
async def test_missing_malformed_and_refused_replies_are_not_empty_listings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: str
) -> None:
    read = AsyncMock(return_value=reply)
    monkeypatch.setattr(probe.flow_wire, "read_text", read)
    with pytest.raises(ValueError):
        await probe.inspect_listing(tmp_path, PROJECT, {FIRST: WORKFLOW})
    assert read.await_count == 1
