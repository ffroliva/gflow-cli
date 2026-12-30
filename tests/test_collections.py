"""Unit and integration tests for Google Flow project collections (wire, service, MCP, CLI)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from click.testing import CliRunner

from gflow_cli import profile_store
from gflow_cli.api import flow_wire
from gflow_cli.api.client import FlowApiClient
from gflow_cli.api.dto import GeneratedImage
from gflow_cli.api.flow_wire import WireFallbackReason, WireReadUnavailable
from gflow_cli.api.submit_policy import BrowserVisibility
from gflow_cli.api.transports import _collections_wire as wire
from gflow_cli.api.transports import _media_trash_wire as trash_wire
from gflow_cli.cli import main as cli_main
from gflow_cli.cli_collections import maybe_move_cli_images, print_collection_move_note
from gflow_cli.config import reset_settings
from gflow_cli.data.models import AssetKind, AssetRecord
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.errors import (
    AuthExpiredError,
    ConfigurationError,
    FlowApiError,
    RateLimitError,
    RpcResponseUnavailableError,
    WireFormatError,
)
from gflow_cli.mcp import collection_tools, image_tools
from gflow_cli.mcp import tools as mcp_common
from gflow_cli.services import collections as svc
from gflow_cli.worker.queue import QueueRepository

PROJECT_ID = "00000000-0000-4000-8000-000000000001"
COL_ROOT = "00000000-0000-4000-8000-000000000010"
COL_LOCS = "00000000-0000-4000-8000-000000000011"
COL_AREA = "00000000-0000-4000-8000-000000000012"
COL_ASSETS = "00000000-0000-4000-8000-000000000013"
COL_OTHER_ASSETS = "00000000-0000-4000-8000-000000000014"
COL_CHARS = "00000000-0000-4000-8000-000000000015"
COL_ARCHIVED = "00000000-0000-4000-8000-000000000016"
COL_ARCHIVED_CHILD = "00000000-0000-4000-8000-000000000017"
ITEM_WF_1 = "00000000-0000-4000-8000-000000000101"
ITEM_MEDIA_1 = "00000000-0000-4000-8000-000000000102"
ITEM_WF_2 = "00000000-0000-4000-8000-000000000103"
ITEM_MEDIA_2 = "00000000-0000-4000-8000-000000000104"


@pytest.fixture(autouse=True)
def _no_settle_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Canned listings never change, so a write must not wait for one to."""
    monkeypatch.setattr(svc, "_SETTLE_SECONDS", 0)
    monkeypatch.setattr(svc, "_SETTLE_POLL_SECONDS", 0)


def _sample_zzl0ze_frame(*, include_archived: bool = False) -> list[Any]:
    cols: list[Any] = [
        [COL_ROOT, None, ["World", None, None, [1700000000], None, [1700000001]], PROJECT_ID],
        [COL_LOCS, COL_ROOT, ["Locs", None, None, [1700000000], None, [1700000001]], PROJECT_ID],
        [COL_AREA, COL_LOCS, ["Area", None, None, [1700000000], None, [1700000001]], PROJECT_ID],
        [
            COL_ASSETS,
            COL_AREA,
            ["Assets", None, None, [1700000000], None, [1700000001]],
            PROJECT_ID,
        ],
        [
            COL_CHARS,
            COL_ROOT,
            ["Chars", None, None, [1700000000], None, [1700000001]],
            PROJECT_ID,
        ],
        [
            COL_OTHER_ASSETS,
            COL_CHARS,
            ["Assets", None, None, [1700000000], None, [1700000001]],
            PROJECT_ID,
        ],
    ]
    if include_archived:
        cols.append(
            [
                COL_ARCHIVED,
                COL_ROOT,
                ["Old", None, True, [1700000000], None, [1700000001]],
                PROJECT_ID,
            ]
        )
        cols.append(
            [
                COL_ARCHIVED_CHILD,
                COL_ARCHIVED,
                ["Orphan", None, None, [1700000000], None, [1700000001]],
                PROJECT_ID,
            ]
        )
    items = [
        [
            ITEM_WF_1,
            COL_ASSETS,
            None,
            ["Stone pillar", [1700000010], None, None, ITEM_MEDIA_1],
            PROJECT_ID,
        ],
        [
            ITEM_WF_2,
            COL_ASSETS,
            None,
            ["Archived draft", [1700000011], True, None, ITEM_MEDIA_2],
            PROJECT_ID,
        ],
    ]
    return [cols, items]


def _batchexecute_body(rpcid: str, payload: Any) -> str:
    outer = [["wrb.fr", rpcid, json.dumps(payload), None, None, None, "generic"]]
    return ")]}'\n\n" + json.dumps(outer)


def _batchexecute_error_body(rpcid: str, code: int) -> str:
    outer = [["wrb.fr", rpcid, None, None, None, [code], "generic"]]
    return ")]}'\n\n" + json.dumps(outer)


# ---------------------------------------------------------------------------
# Wire parsing, validation, and payload builders
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_parse_collections_reconstructs_nested_paths_and_drops_archived() -> None:
    cols, items = wire.parse_collections_from_zzl0ze(
        _sample_zzl0ze_frame(include_archived=True), PROJECT_ID
    )
    by_path = {c.path: c for c in cols}
    assert "World" in by_path
    assert "World/Locs/Area/Assets" in by_path
    assert "World/Chars/Assets" in by_path
    # Archived folder and its non-archived descendant must both be excluded.
    assert "World/Old" not in by_path
    assert "Orphan" not in by_path
    assert by_path["World/Locs/Area/Assets"].item_count == 1
    assert len(items) == 2
    assert items[0].primary_media_id == ITEM_MEDIA_1
    assert items[0].as_dict(collection_path="World/Locs/Area/Assets")["collection_path"] == (
        "World/Locs/Area/Assets"
    )


@pytest.mark.unit
def test_sparse_collection_items_keep_the_response_specific_project_default() -> None:
    row = [ITEM_WF_1, " ", None, [0, None, True, None, 7]]
    _, items = wire.parse_collections_from_zzl0ze([[], [row]], PROJECT_ID)
    assert items == [wire.CollectionItem(ITEM_WF_1, "", None, "0", True, PROJECT_ID)]
    assert wire.parse_move_to_collection_response([[row]]) == [
        {"item_id": ITEM_WF_1, "collection_id": None, "primary_media_id": "", "project_id": ""}
    ]


@pytest.mark.unit
def test_parse_collections_handles_cycles_and_malformed_frames() -> None:
    # Cyclic parent references must terminate cleanly without infinite recursion.
    cyclic = [
        [
            [COL_ROOT, COL_LOCS, ["A"], PROJECT_ID],
            [COL_LOCS, COL_ROOT, ["B"], PROJECT_ID],
            "not-a-row",
        ],
        ["not-an-item"],
    ]
    cols, items = wire.parse_collections_from_zzl0ze(cyclic, PROJECT_ID)
    assert len(cols) == 2
    assert items == []

    with pytest.raises(WireFormatError):
        wire.parse_collections_from_zzl0ze({"bad": True}, PROJECT_ID)


@pytest.mark.unit
def test_validate_collection_title_and_resolve_targets() -> None:
    assert wire.validate_collection_title("  Hero Props  ") == "Hero Props"
    with pytest.raises(ValueError, match="empty"):
        wire.validate_collection_title("   ")
    with pytest.raises(ValueError, match="'/'"):
        wire.validate_collection_title("Bad/Name")
    with pytest.raises(ValueError, match="control"):
        wire.validate_collection_title("Bad\x00Name")

    cols, _ = wire.parse_collections_from_zzl0ze(_sample_zzl0ze_frame(), PROJECT_ID)
    assert wire.resolve_collection_target(cols, COL_ASSETS).path == "World/Locs/Area/Assets"
    assert wire.resolve_collection_target(cols, "world/locs/area/assets").collection_id == (
        COL_ASSETS
    )
    assert wire.resolve_collection_target(cols, "World").collection_id == COL_ROOT
    # A bare title is a root path, never a search: "Area" exists only as World/Locs/Area.
    with pytest.raises(KeyError, match="not found"):
        wire.resolve_collection_target(cols, "Area")

    with pytest.raises(ValueError, match="empty"):
        wire.resolve_collection_target(cols, "   ")
    with pytest.raises(ValueError, match="no path segments"):
        wire.resolve_collection_target(cols, "///")
    with pytest.raises(KeyError, match="not found"):
        wire.resolve_collection_target(cols, "World/Missing")

    # Duplicate exact paths require collection_id disambiguation.
    dup = [
        wire.CollectionRecord(COL_ASSETS, "Assets", COL_AREA, PROJECT_ID, "World/Assets"),
        wire.CollectionRecord(COL_OTHER_ASSETS, "Assets", COL_AREA, PROJECT_ID, "World/Assets"),
    ]
    with pytest.raises(ValueError, match="Multiple collections match path"):
        wire.resolve_collection_target(dup, "World/Assets")


@pytest.mark.unit
def test_collection_wire_payload_builders_and_parsers() -> None:
    create_payload = wire.build_create_collection_payload(
        PROJECT_ID,
        "Props",
        parent_collection_id=COL_AREA,
        collection_id=COL_ASSETS,
    )
    assert create_payload == [
        f"projects/{PROJECT_ID}",
        [COL_ASSETS, COL_AREA, ["Props"], PROJECT_ID],
    ]

    rec = wire.parse_collection_record(
        [COL_ASSETS, COL_AREA, ["Props", None, None], PROJECT_ID], PROJECT_ID
    )
    assert rec.collection_id == COL_ASSETS
    assert rec.parent_collection_id == COL_AREA
    assert rec.title == "Props"
    with pytest.raises(WireFormatError):
        wire.parse_collection_record("bad", PROJECT_ID)

    assert wire.build_rename_collection_payload(COL_ASSETS, PROJECT_ID, "Renamed") == [
        [COL_ASSETS, None, ["Renamed"], PROJECT_ID],
        [["metadata.display_name"]],
    ]
    assert wire.build_delete_collection_payload(COL_ASSETS, PROJECT_ID) == [
        [COL_ASSETS],
        None,
        PROJECT_ID,
    ]
    assert wire.build_move_to_collection_payload([ITEM_WF_1], PROJECT_ID, None) == [
        [[ITEM_WF_1, "", None, [], PROJECT_ID]],
        [["collection_id"]],
    ]

    moved = wire.parse_move_to_collection_response(
        [[[ITEM_WF_1, COL_ASSETS, None, ["cap", None, None, None, ITEM_MEDIA_1], PROJECT_ID]]]
    )
    assert moved == [
        {
            "item_id": ITEM_WF_1,
            "collection_id": COL_ASSETS,
            "primary_media_id": ITEM_MEDIA_1,
            "project_id": PROJECT_ID,
        }
    ]
    with pytest.raises(WireFormatError):
        wire.parse_move_to_collection_response([])
    with pytest.raises(WireFormatError):
        wire.parse_move_to_collection_response(["bad"])
    with pytest.raises(WireFormatError):
        wire.parse_move_to_collection_response([["not-a-row"]])


# ---------------------------------------------------------------------------
# Page-context batchexecute evaluation & FlowApiClient wrappers
# ---------------------------------------------------------------------------


class _FakePage:
    def __init__(
        self,
        *,
        url: str = "https://flow.google.com/project/1",
        wiz: dict[str, str] | None = None,
        content_html: str = "",
        fetch_status: int = 200,
        fetch_text: str = "",
    ) -> None:
        self.url = url
        self._wiz = wiz if wiz is not None else {"at": "tok1", "fsid": "123", "bl": "b1"}
        self._content = content_html
        self._fetch_status = fetch_status
        self._fetch_text = fetch_text
        self.goto_urls: list[str] = []

    async def goto(self, url: str, **_kwargs: Any) -> None:
        self.goto_urls.append(url)
        self.url = url

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        if "WIZ_global_data" in script:
            return self._wiz
        assert isinstance(arg, dict) and "url" in arg and "body" in arg
        return {"status": self._fetch_status, "text": self._fetch_text}

    async def content(self) -> str:
        return self._content


@pytest.mark.unit
async def test_page_collection_wrappers_and_origin_check(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _noop_landing(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(trash_wire, "raise_if_known_landing", _noop_landing)

    # Host spoofing check (N1): flow.google.com.evil.example must trigger goto().
    spoof_page = _FakePage(
        url="https://flow.google.com.evil.example/x",
        fetch_text=_batchexecute_body("Zzl0ze", _sample_zzl0ze_frame()),
    )
    cols, items = await wire.page_list_collections(spoof_page, PROJECT_ID)  # type: ignore[arg-type]
    assert spoof_page.goto_urls == ["https://flow.google.com"]
    assert len(cols) == 6
    assert len(items) == 2

    # Missing 'at' falls back to HTML scraping; still missing raises AuthExpiredError.
    no_tok_page = _FakePage(wiz={}, content_html="<html></html>")
    with pytest.raises(AuthExpiredError):
        await wire.page_list_collections(no_tok_page, PROJECT_ID)  # type: ignore[arg-type]

    # Non-200 HTTP and RPC error raise FlowApiError.
    err_http = _FakePage(fetch_status=500, fetch_text="oops")
    with pytest.raises(RpcResponseUnavailableError):  # a 500 may follow a done delete
        await wire.page_delete_collection(err_http, COL_ASSETS, PROJECT_ID)  # type: ignore[arg-type]

    err_rpc = _FakePage(fetch_text=_batchexecute_error_body("cz8Z4b", 7))
    with pytest.raises(FlowApiError, match="code=7"):
        await wire.page_delete_collection(err_rpc, COL_ASSETS, PROJECT_ID)  # type: ignore[arg-type]

    # Happy paths for create, rename, delete, move via page wrappers and FlowApiClient.
    p_create = _FakePage(
        fetch_text=_batchexecute_body("Uxbujd", [COL_ASSETS, None, ["New"], PROJECT_ID])
    )
    rec = await wire.page_create_collection(p_create, PROJECT_ID, "New")  # type: ignore[arg-type]
    assert rec.collection_id == COL_ASSETS

    p_rename = _FakePage(
        fetch_text=_batchexecute_body("O2COMe", [COL_ASSETS, None, ["Renamed"], PROJECT_ID])
    )
    rec2 = await wire.page_rename_collection(
        p_rename,
        COL_ASSETS,
        PROJECT_ID,
        "Renamed",  # type: ignore[arg-type]
    )
    assert rec2.title == "Renamed"

    p_del = _FakePage(fetch_text=_batchexecute_body("cz8Z4b", []))
    await wire.page_delete_collection(p_del, COL_ASSETS, PROJECT_ID)  # type: ignore[arg-type]

    p_move = _FakePage(
        fetch_text=_batchexecute_body(
            "pGCYOe", [[[ITEM_WF_1, COL_ASSETS, None, ["", None, None, None, ""], PROJECT_ID]]]
        )
    )
    moved = await wire.page_move_to_collection(
        p_move,
        [ITEM_WF_1],
        PROJECT_ID,
        COL_ASSETS,  # type: ignore[arg-type]
    )
    assert moved[0]["item_id"] == ITEM_WF_1

    # FlowApiClient thin wrappers delegate cleanly to page_* helpers.
    client = FlowApiClient.__new__(FlowApiClient)
    pages = iter([spoof_page, p_create, p_rename, p_del, p_move])

    async def _checkout() -> Any:
        return next(pages)

    client._checkout_page = _checkout  # type: ignore[method-assign]
    client._checkin_page = lambda _p: None  # type: ignore[method-assign]

    c_cols, _ = await client.list_collections(PROJECT_ID)
    assert len(c_cols) == 6
    assert (await client.create_collection(PROJECT_ID, "New")).title == "New"
    assert (await client.rename_collection(COL_ASSETS, PROJECT_ID, "Renamed")).title == "Renamed"
    await client.delete_collection(COL_ASSETS, PROJECT_ID)
    assert len(await client.move_media_to_collection([ITEM_WF_1], PROJECT_ID, COL_ASSETS)) == 1


# ---------------------------------------------------------------------------
# Direct wire (flow_wire.py) helpers
# ---------------------------------------------------------------------------


@pytest.mark.unit
async def test_flow_wire_direct_collection_rpcs_and_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    req = httpx.Request("POST", "https://flow.google.com/_/LabsUi/data/batchexecute")

    async def _fake_exec(
        _dir: Path, rpcid: str, payload: list[Any], **_kw: Any
    ) -> tuple[httpx.Response, float]:
        if rpcid == "Uxbujd":
            body = _batchexecute_body("Uxbujd", [COL_ASSETS, None, [payload[1][2][0]], PROJECT_ID])
        elif rpcid == "O2COMe":
            body = _batchexecute_body("O2COMe", [COL_ASSETS, None, [payload[0][2][0]], PROJECT_ID])
        elif rpcid == "cz8Z4b":
            body = _batchexecute_body("cz8Z4b", [])
        else:
            body = _batchexecute_body(
                "pGCYOe", [[[ITEM_WF_1, COL_ASSETS, None, ["", None, None, None, ""], PROJECT_ID]]]
            )
        return httpx.Response(200, text=body, request=req), 0.05

    monkeypatch.setattr(flow_wire, "_execute_direct_rpc", _fake_exec)
    monkeypatch.setattr(flow_wire, "_record_wire_host", lambda *_a, **_k: None)

    created = await flow_wire.direct_create_collection(tmp_path, PROJECT_ID, "Props")
    assert created.title == "Props"
    renamed = await flow_wire.direct_rename_collection(tmp_path, COL_ASSETS, PROJECT_ID, "Props2")
    assert renamed.title == "Props2"
    await flow_wire.direct_delete_collection(tmp_path, COL_ASSETS, PROJECT_ID)
    moved = await flow_wire.direct_move_to_collection(tmp_path, [ITEM_WF_1], PROJECT_ID, COL_ASSETS)
    assert moved[0]["collection_id"] == COL_ASSETS

    # In-band gRPC code 8 -> RateLimitError (H4).
    async def _throttled(*_a: Any, **_k: Any) -> tuple[httpx.Response, float]:
        return httpx.Response(200, text=_batchexecute_error_body("O2COMe", 8), request=req), 0.01

    monkeypatch.setattr(flow_wire, "_execute_direct_rpc", _throttled)
    with pytest.raises(RateLimitError):
        await flow_wire.direct_rename_collection(tmp_path, COL_ASSETS, PROJECT_ID, "X")

    # Other RPC error -> FlowApiError.
    async def _rpc_err(*_a: Any, **_k: Any) -> tuple[httpx.Response, float]:
        return httpx.Response(200, text=_batchexecute_error_body("O2COMe", 3), request=req), 0.01

    monkeypatch.setattr(flow_wire, "_execute_direct_rpc", _rpc_err)
    with pytest.raises(FlowApiError, match="code=3"):
        await flow_wire.direct_rename_collection(tmp_path, COL_ASSETS, PROJECT_ID, "X")

    # Empty/unparseable reply on idempotent rename -> WireReadUnavailable; on non-idempotent
    # create -> RpcResponseUnavailableError (B3.3).
    async def _empty(*_a: Any, **_k: Any) -> tuple[httpx.Response, float]:
        return httpx.Response(200, text=")]}'\n\n[]", request=req), 0.01

    monkeypatch.setattr(flow_wire, "_execute_direct_rpc", _empty)
    with pytest.raises(WireReadUnavailable):
        await flow_wire.direct_rename_collection(tmp_path, COL_ASSETS, PROJECT_ID, "X")
    with pytest.raises(RpcResponseUnavailableError):
        await flow_wire.direct_create_collection(tmp_path, PROJECT_ID, "Props")

    # REPLY_LOST during direct_create_collection must raise RpcResponseUnavailableError (no retry).
    async def _reply_lost(*_a: Any, **_k: Any) -> tuple[httpx.Response, float]:
        raise WireReadUnavailable(WireFallbackReason.REPLY_LOST)

    monkeypatch.setattr(flow_wire, "_execute_direct_rpc", _reply_lost)
    with pytest.raises(RpcResponseUnavailableError):
        await flow_wire.direct_create_collection(tmp_path, PROJECT_ID, "Props")


# ---------------------------------------------------------------------------
# Service layer tests (direct wire, headless fallback, edge cases)
# ---------------------------------------------------------------------------


@dataclass
class _DummySettings:
    root: Path
    wire_reads: bool = True
    wire_writes: bool = True

    @property
    def output_dir(self) -> Path:
        return self.root / "out"

    def profile_subdir(self, name: str) -> Path:
        return self.root / f"profile_{name}"

    def resolved_db_path(self) -> Path:
        return self.root / "gflow.db"


@pytest.mark.unit
async def test_services_list_create_rename_delete_move_direct(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(svc, "get_settings", lambda: _DummySettings(tmp_path))
    monkeypatch.setattr(svc.profile_store, "resolve_profile", lambda p: p or "tester")

    async def _fake_read(_dir: Path, _proj: str) -> Any:
        return _sample_zzl0ze_frame()

    created_calls: list[tuple[str, str | None]] = []

    async def _fake_create(
        _dir: Path, proj: str, title: str, *, parent_collection_id: str | None = None
    ) -> wire.CollectionRecord:
        created_calls.append((title, parent_collection_id))
        return wire.CollectionRecord(
            collection_id=f"00000000-0000-4000-8000-0000000009{len(created_calls):02d}",
            title=title,
            parent_collection_id=parent_collection_id,
            project_id=proj,
            path=title,
        )

    async def _fake_rename(_dir: Path, cid: str, proj: str, title: str) -> wire.CollectionRecord:
        return wire.CollectionRecord(cid, title, COL_AREA, proj, title)

    deleted_calls: list[str] = []

    async def _fake_delete(_dir: Path, cid: str, _proj: str) -> None:
        deleted_calls.append(cid)

    moved_calls: list[tuple[list[str], str | None]] = []

    async def _fake_move(
        _dir: Path, item_ids: list[str], proj: str, col_id: str | None
    ) -> list[dict[str, Any]]:
        moved_calls.append((list(item_ids), col_id))
        # Simulate partial move when more than 1 item requested: return only first item.
        return [
            {
                "item_id": item_ids[0],
                "collection_id": col_id,
                "primary_media_id": ITEM_MEDIA_1,
                "project_id": proj,
            }
        ]

    monkeypatch.setattr(svc.flow_wire, "read_project_contents", _fake_read)
    monkeypatch.setattr(svc.flow_wire, "direct_create_collection", _fake_create)
    monkeypatch.setattr(svc.flow_wire, "direct_rename_collection", _fake_rename)
    monkeypatch.setattr(svc.flow_wire, "direct_delete_collection", _fake_delete)
    monkeypatch.setattr(svc.flow_wire, "direct_move_to_collection", _fake_move)

    listed = await svc.list_collections_service(
        PROJECT_ID, include_items=True, collection="World/Locs"
    )
    assert listed["status"] == "ok"
    assert listed["route"] == "direct"
    assert [c["path"] for c in listed["collections"]] == [
        "World/Locs",
        "World/Locs/Area",
        "World/Locs/Area/Assets",
    ]
    assert listed["item_count"] == 1

    # Idempotent create on existing path creates nothing.
    existing = await svc.create_collection_service(PROJECT_ID, "World/Locs/Area/Assets")
    assert existing["created"] is False
    assert existing["collection"]["collection_id"] == COL_ASSETS

    # Nested create with --parent creates only missing child segments.
    nested = await svc.create_collection_service(PROJECT_ID, "Props/Sub", parent="World/Locs/Area")
    assert nested["created"] is True
    assert nested["collection"]["path"] == "World/Locs/Area/Props/Sub"
    assert [t for t, _ in created_calls] == ["Props", "Sub"]

    # Rename updates path while preserving parent prefix.
    renamed = await svc.rename_collection_service(PROJECT_ID, "World/Locs/Area/Assets", "Props3D")
    assert renamed["previous_path"] == "World/Locs/Area/Assets"
    assert renamed["collection"]["path"] == "World/Locs/Area/Props3D"

    # Delete calls wire delete with resolved collection_id.
    deleted = await svc.delete_collection_service(PROJECT_ID, "World/Locs/Area/Assets")
    assert deleted_calls == [COL_ASSETS]
    assert deleted["deleted"]["collection_id"] == COL_ASSETS

    # Move resolves primary_media_id via Zzl0ze WITHOUT opening SQLite (N4) and reports missing_ids.
    db_file = tmp_path / "gflow.db"
    assert not db_file.exists()
    moved = await svc.move_to_collection_service(
        PROJECT_ID, [ITEM_MEDIA_1], collection="World/Locs/Area/Assets"
    )
    assert not db_file.exists()  # N4: lazy SQLite open
    assert moved["moved_count"] == 1
    assert "missing_ids" not in moved
    assert moved_calls[-1] == ([ITEM_WF_1], COL_ASSETS)

    # Partial move reports missing_ids, and moving with collection="" targets project root.
    partial = await svc.move_to_collection_service(
        PROJECT_ID, [ITEM_MEDIA_1, "00000000-0000-4000-8000-000000009999"], collection=""
    )
    assert partial["collection_path"] == "(root)"
    assert partial["missing_ids"] == ["00000000-0000-4000-8000-000000009999"]


@pytest.mark.unit
async def test_ensure_collection_path_bugs_midpath_fallback_repeated_segment_and_slash(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Regression tests for B3.1 (mid-path fallback), B3.2 (A/B/A/C), B4 (slash-only), M2."""
    monkeypatch.setattr(svc, "get_settings", lambda: _DummySettings(tmp_path))
    monkeypatch.setattr(svc.profile_store, "resolve_profile", lambda p: p or "tester")

    # B3.1: direct wire succeeds for segment 0 ("A"), then raises WireReadUnavailable on "B".
    # Headless fallback MUST only create "B" under id_A (NOT A/A/B!).
    wire_created: list[tuple[str, str | None]] = []
    ui_created: list[tuple[str, str | None]] = []

    async def _wire_fail_second(
        _dir: Path, proj: str, title: str, *, parent_collection_id: str | None = None
    ) -> wire.CollectionRecord:
        if title == "B":
            raise WireReadUnavailable(WireFallbackReason.PROXY_CONFIGURED)
        wire_created.append((title, parent_collection_id))
        return wire.CollectionRecord("col-A", title, parent_collection_id, proj, title)

    class _FakeClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

        async def create_collection(
            self, proj: str, title: str, *, parent_collection_id: str | None = None
        ) -> wire.CollectionRecord:
            ui_created.append((title, parent_collection_id))
            return wire.CollectionRecord(
                f"col-{title}-{len(ui_created)}", title, parent_collection_id, proj, title
            )

    monkeypatch.setattr(svc.flow_wire, "direct_create_collection", _wire_fail_second)
    monkeypatch.setattr(svc, "FlowApiClient", _FakeClient)

    rec, created, route, vis, _ = await svc._ensure_collection_path(
        tmp_path,
        PROJECT_ID,
        ["A", "B"],
        parent_id=None,
        existing=[],
        wire_writes=True,
        route_label="collections.create",
    )
    assert created is True
    assert route == "ui"
    assert vis == "headless"
    assert wire_created == [("A", None)]
    assert ui_created == [("B", "col-A")]
    assert rec.path == "A/B"

    # B3.2: repeated segment names ["A", "B", "A", "C"] where A/B already exist.
    ui_created.clear()
    existing_ab = [
        wire.CollectionRecord("id-a", "A", None, PROJECT_ID, "A"),
        wire.CollectionRecord("id-b", "B", "id-a", PROJECT_ID, "A/B"),
    ]
    rec2, created2, _, _, _ = await svc._ensure_collection_path(
        tmp_path,
        PROJECT_ID,
        ["A", "B", "A", "C"],
        parent_id=None,
        existing=existing_ab,
        wire_writes=False,
        route_label="collections.create",
    )
    assert created2 is True
    assert [t for t, _ in ui_created] == ["A", "C"]
    assert ui_created[0][1] == "id-b"
    assert rec2.path == "A/B/A/C"

    # Duplicate sibling ambiguity raises ConfigurationError.
    dup_siblings = [
        wire.CollectionRecord("id-1", "Dup", None, PROJECT_ID, "Dup"),
        wire.CollectionRecord("id-2", "Dup", None, PROJECT_ID, "Dup"),
    ]
    with pytest.raises(ConfigurationError, match="Multiple sibling collections"):
        await svc._ensure_collection_path(
            tmp_path,
            PROJECT_ID,
            ["Dup", "Child"],
            parent_id=None,
            existing=dup_siblings,
            wire_writes=False,
            route_label="collections.create",
        )

    # B4: move_to_collection_service with collection="/" and create_if_missing=True raises
    # ConfigurationError (never AssertionError).
    async def _fake_read(_dir: Path, _proj: str) -> Any:
        return _sample_zzl0ze_frame()

    monkeypatch.setattr(svc.flow_wire, "read_project_contents", _fake_read)
    with pytest.raises(ConfigurationError):
        await svc.move_to_collection_service(
            PROJECT_ID, [ITEM_WF_1], collection="/", create_if_missing=True
        )


@pytest.mark.unit
async def test_services_validation_errors_and_headless_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        svc, "get_settings", lambda: _DummySettings(tmp_path, wire_reads=True, wire_writes=False)
    )
    monkeypatch.setattr(svc.profile_store, "resolve_profile", lambda p: p or "tester")

    # Input validation raises ConfigurationError (exit 11, not DataStoreError).
    with pytest.raises(ConfigurationError, match="Invalid Flow project UUID"):
        await svc.list_collections_service("not-a-uuid")
    with pytest.raises(ConfigurationError, match="segment"):
        await svc.create_collection_service(PROJECT_ID, "   /  ")
    with pytest.raises(ConfigurationError, match="'/'"):
        await svc.rename_collection_service(PROJECT_ID, "World", "Bad/Name")
    with pytest.raises(ConfigurationError, match="at least one"):
        await svc.move_to_collection_service(PROJECT_ID, ["   "])

    # Wire fallback on PROXY_CONFIGURED for list/rename/delete/move (and wire_writes=False create).
    async def _proxy_err(*_a: Any, **_k: Any) -> Any:
        raise WireReadUnavailable(WireFallbackReason.PROXY_CONFIGURED)

    class _FakeClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *_a: Any) -> None:
            return None

        async def list_collections(
            self, proj: str, *, frames: list[object] | None = None
        ) -> tuple[list[wire.CollectionRecord], list[wire.CollectionItem]]:
            return wire.parse_collections_from_zzl0ze(_sample_zzl0ze_frame(), proj)

        async def create_collection(
            self, proj: str, title: str, *, parent_collection_id: str | None = None
        ) -> wire.CollectionRecord:
            return wire.CollectionRecord("col-ui", title, parent_collection_id, proj, title)

        async def rename_collection(self, cid: str, proj: str, title: str) -> wire.CollectionRecord:
            return wire.CollectionRecord(cid, title, None, proj, title)

        async def delete_collection(self, _cid: str, _proj: str) -> None:
            return None

        async def move_media_to_collection(
            self, ids: list[str], proj: str, col_id: str | None
        ) -> list[dict[str, Any]]:
            return [
                {
                    "item_id": iid,
                    "collection_id": col_id,
                    "primary_media_id": "",
                    "project_id": proj,
                }
                for iid in ids
            ]

    monkeypatch.setattr(svc.flow_wire, "read_project_contents", _proxy_err)
    monkeypatch.setattr(svc.flow_wire, "direct_rename_collection", _proxy_err)
    monkeypatch.setattr(svc.flow_wire, "direct_delete_collection", _proxy_err)
    monkeypatch.setattr(svc.flow_wire, "direct_move_to_collection", _proxy_err)
    monkeypatch.setattr(svc, "FlowApiClient", _FakeClient)

    res = await svc.move_to_collection_service(
        PROJECT_ID, [ITEM_WF_1], collection="World/NewDir", create_if_missing=True
    )
    assert res["route"] == "ui"
    assert res["visibility"] == "headless"
    assert res["created_collection"] is True

    # Missing UUID with create_if_missing=True must NOT create a folder named like a UUID.
    with pytest.raises(ConfigurationError, match="not found"):
        await svc.move_to_collection_service(
            PROJECT_ID,
            [ITEM_WF_1],
            collection="00000000-0000-4000-8000-000000008888",
            create_if_missing=True,
        )

    ren = await svc.rename_collection_service(PROJECT_ID, "World", "Realm")
    assert ren["route"] == "ui"
    dele = await svc.delete_collection_service(PROJECT_ID, "World")
    assert dele["route"] == "ui"


@pytest.mark.unit
def test_resolve_local_wire_ids_sqlite_image_and_video(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(svc, "get_settings", lambda: _DummySettings(tmp_path))
    db_path = tmp_path / "gflow.db"
    with DataStore.open(db_path) as store:
        repo = DataRepository(store)
        repo.upsert_profile("tester", tmp_path / "profile_tester")
        repo.upsert_asset(
            AssetRecord(
                id="asset-img",
                profile_name="tester",
                flow_project_id=PROJECT_ID,
                flow_media_id=ITEM_MEDIA_1,
                flow_workflow_id=ITEM_WF_1,
                flow_media_generation_id=None,
                kind=AssetKind.IMAGE,
                status="ready",
                model="nano3",
                aspect_ratio="1:1",
                width=None,
                height=None,
                duration_seconds=None,
                seed=None,
                metadata_json=None,
            )
        )
        repo.upsert_asset(
            AssetRecord(
                id="asset-vid",
                profile_name="tester",
                flow_project_id=PROJECT_ID,
                flow_media_id=ITEM_MEDIA_2,
                flow_workflow_id=ITEM_WF_2,
                flow_media_generation_id=None,
                kind=AssetKind.VIDEO,
                status="ready",
                model="veo-fast",
                aspect_ratio="16:9",
                width=None,
                height=None,
                duration_seconds=None,
                seed=None,
                metadata_json=None,
            )
        )

    # Image resolves to flow_workflow_id; video resolves to flow_media_id.
    resolved, unlisted = svc._resolve_local_wire_ids(
        [ITEM_MEDIA_1, ITEM_MEDIA_2, "  "], "tester", PROJECT_ID, []
    )
    assert resolved == [ITEM_WF_1, ITEM_MEDIA_2]
    assert unlisted == {ITEM_MEDIA_2.lower()}  # only the listing can tell its item id


# ---------------------------------------------------------------------------
# MCP tools & image auto-routing tests
# ---------------------------------------------------------------------------


@pytest.mark.unit
async def test_mcp_collection_tools_happy_and_error_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    locked_profiles: list[str] = []

    class _DummyLock:
        def __init__(self, name: str) -> None:
            self.name = name

        async def __aenter__(self) -> None:
            locked_profiles.append(self.name)

        async def __aexit__(self, *_a: Any) -> None:
            return None

    monkeypatch.setattr(mcp_common, "_resolve_and_validate_profile", lambda _p: "real_profile")
    monkeypatch.setattr(mcp_common, "_profile_lock", lambda name: _DummyLock(name))

    async def _ok_list(proj: str, **kw: Any) -> dict[str, Any]:
        return {"status": "ok", "project_id": proj, "profile": kw["profile"], "collections": []}

    async def _ok_create(proj: str, name: str, **kw: Any) -> dict[str, Any]:
        return {"status": "ok", "project_id": proj, "name": name, "profile": kw["profile"]}

    async def _ok_move(proj: str, ids: list[str], **kw: Any) -> dict[str, Any]:
        return {"status": "ok", "project_id": proj, "ids": ids, "profile": kw["profile"]}

    async def _ok_rename(proj: str, col: str, new: str, **kw: Any) -> dict[str, Any]:
        return {"status": "ok", "project_id": proj, "col": col, "new": new}

    async def _ok_delete(proj: str, col: str, **kw: Any) -> dict[str, Any]:
        return {"status": "ok", "project_id": proj, "deleted": col}

    monkeypatch.setattr(collection_tools, "list_collections_service", _ok_list)
    monkeypatch.setattr(collection_tools, "create_collection_service", _ok_create)
    monkeypatch.setattr(collection_tools, "move_to_collection_service", _ok_move)
    monkeypatch.setattr(collection_tools, "rename_collection_service", _ok_rename)
    monkeypatch.setattr(collection_tools, "delete_collection_service", _ok_delete)

    # Validation refusals
    assert (await collection_tools.gflow_list_collections(""))["status"] == "error"
    assert (await collection_tools.gflow_create_collection(PROJECT_ID, ""))["status"] == "error"
    assert (await collection_tools.gflow_move_to_collection(PROJECT_ID, []))["status"] == "error"
    assert (await collection_tools.gflow_rename_collection(PROJECT_ID, "A", ""))[
        "status"
    ] == "error"
    assert (await collection_tools.gflow_delete_collection(PROJECT_ID, "", confirm=True))[
        "status"
    ] == "error"

    no_confirm = await collection_tools.gflow_delete_collection(
        PROJECT_ID, "World/Temp", confirm=False
    )
    assert no_confirm["status"] == "error"
    assert no_confirm["error"]["type"].endswith("/confirmation-required")

    # Happy paths verify real resolved profile is used for BOTH lock and service (H3).
    assert (await collection_tools.gflow_list_collections(PROJECT_ID))["profile"] == "real_profile"
    assert (await collection_tools.gflow_create_collection(PROJECT_ID, "X"))["status"] == "ok"
    assert (await collection_tools.gflow_move_to_collection(PROJECT_ID, [ITEM_WF_1], "X"))[
        "status"
    ] == "ok"
    assert (await collection_tools.gflow_rename_collection(PROJECT_ID, "X", "Y"))["status"] == "ok"
    assert (await collection_tools.gflow_delete_collection(PROJECT_ID, "Y", confirm=True))[
        "status"
    ] == "ok"
    assert locked_profiles == ["real_profile"] * 5

    # Profile error propagates cleanly.
    monkeypatch.setattr(
        mcp_common, "_resolve_and_validate_profile", lambda _p: {"status": "error", "p": True}
    )
    assert (await collection_tools.gflow_list_collections(PROJECT_ID))["p"] is True


@pytest.mark.unit
async def test_mcp_generate_image_collection_refusals_and_multi_asset_move(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Refused for provider='gemini'.
    res_gem = await image_tools.gflow_generate_image(
        prompt="a stone arch",
        provider="gemini",
        collection="World/Locs/Area/Assets",
    )
    assert res_gem["status"] == "error"
    assert "provider='flow'" in res_gem["error"]["detail"]

    # Refused for wait=False (H1).
    res_async = await image_tools.gflow_generate_image(
        prompt="a stone arch",
        provider="flow",
        collection="World/Locs/Area/Assets",
        wait=False,
    )
    assert res_async["status"] == "error"
    assert "wait=True" in res_async["error"]["detail"]

    # Real SQLite round-trip for _db_collection_target_ids (count=2 multi-asset move).
    db_path = tmp_path / "gflow.db"
    monkeypatch.setattr(image_tools, "get_settings", lambda: _DummySettings(tmp_path))
    with DataStore.open(db_path) as store:
        repo = DataRepository(store)
        repo.upsert_profile("tester", tmp_path / "profile_tester")
        a1 = AssetRecord(
            id="asset-1",
            profile_name="tester",
            flow_project_id=PROJECT_ID,
            flow_media_id=ITEM_MEDIA_1,
            flow_workflow_id=ITEM_WF_1,
            flow_media_generation_id=None,
            kind=AssetKind.IMAGE,
            status="ready",
            model="nano3",
            aspect_ratio="1:1",
            width=None,
            height=None,
            duration_seconds=None,
            seed=None,
            metadata_json=None,
        )
        a2 = AssetRecord(
            id="asset-2",
            profile_name="tester",
            flow_project_id=PROJECT_ID,
            flow_media_id=ITEM_MEDIA_2,
            flow_workflow_id=ITEM_WF_2,
            flow_media_generation_id=None,
            kind=AssetKind.IMAGE,
            status="ready",
            model="nano3",
            aspect_ratio="1:1",
            width=None,
            height=None,
            duration_seconds=None,
            seed=None,
            metadata_json=None,
        )
        repo.upsert_asset(a1)
        repo.upsert_asset(a2)
        qrepo = QueueRepository(store)
        task_id = "task-multi"
        qrepo.enqueue_task(task_id, "tester", "image_t2i", {"prompt": "p", "count": 2})

    monkeypatch.setattr(mcp_common, "_task_output_assets", lambda *_a, **_k: [a1, a2])

    assert image_tools._db_collection_target_ids("tester", task_id, ITEM_MEDIA_1) == [
        ITEM_WF_1,
        ITEM_WF_2,
    ]

    # Auto-move via _maybe_move_to_collection moves all count=2 assets and handles move failure.
    moved_payloads: list[tuple[str, list[str], str | None]] = []

    async def _fake_move(
        proj_id: str, media_ids: list[str], collection: str | None = "", **_kw: Any
    ) -> dict[str, Any]:
        moved_payloads.append((proj_id, list(media_ids), collection))
        return {
            "status": "ok",
            "collection_id": COL_ASSETS,
            "collection_path": "World/Locs/Area/Assets",
            "created_collection": False,
            "moved_count": len(media_ids),
        }

    monkeypatch.setattr(svc, "move_to_collection_service", _fake_move)

    result: dict[str, Any] = {
        "status": "completed",
        "task_id": task_id,
        "flow_project_id": PROJECT_ID,
        "flow_media_id": ITEM_MEDIA_1,
        "flow_workflow_id": ITEM_WF_1,
    }
    await image_tools._maybe_move_to_collection(
        result, collection="World/Locs/Area/Assets", project=PROJECT_ID, profile="tester", wait=True
    )
    assert moved_payloads == [(PROJECT_ID, [ITEM_WF_1, ITEM_WF_2], "World/Locs/Area/Assets")]
    assert result["collection"]["moved_count"] == 2

    # Non-fatal move error preserves completed status.
    async def _boom(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise RuntimeError("wire down")

    monkeypatch.setattr(svc, "move_to_collection_service", _boom)
    result2: dict[str, Any] = {
        "status": "completed",
        "flow_project_id": PROJECT_ID,
        "flow_workflow_id": ITEM_WF_1,
    }
    await image_tools._maybe_move_to_collection(
        result2, collection="World/Locs", project=PROJECT_ID, profile="tester", wait=True
    )
    assert result2["status"] == "completed"
    assert "wire down" in result2["collection_move_error"]


# ---------------------------------------------------------------------------
# CLI subcommands & image post-move helpers
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_cli_collection_subcommands_all_formats_and_confirmations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli import cli_collections, cli_media

    async def _list(proj: str, **kw: Any) -> dict[str, Any]:
        res: dict[str, Any] = {
            "status": "ok",
            "project_id": proj,
            "profile": "tester",
            "collections": [
                {
                    "collection_id": COL_ASSETS,
                    "title": "Assets",
                    "parent_collection_id": COL_AREA,
                    "project_id": proj,
                    "path": "World/Locs/Area/Assets",
                    "item_count": 1,
                }
            ],
            "count": 1,
            "charged": "no",
            "route": "direct",
            "visibility": None,
        }
        if kw.get("include_items"):
            res["items"] = [
                {
                    "item_id": ITEM_WF_1,
                    "primary_media_id": ITEM_MEDIA_1,
                    "collection_id": COL_ASSETS,
                    "collection_path": "World/Locs/Area/Assets",
                    "caption": "Stone pillar",
                    "archived": False,
                    "project_id": proj,
                }
            ]
            res["item_count"] = 1
        return res

    async def _create(proj: str, name: str, **_kw: Any) -> dict[str, Any]:
        return {
            "status": "ok",
            "created": True,
            "collection": {"collection_id": COL_ASSETS, "path": name, "title": name},
            "project_id": proj,
            "profile": "tester",
            "charged": "no",
            "route": "ui",
            "visibility": "headless",
        }

    async def _move(proj: str, ids: list[str], **_kw: Any) -> dict[str, Any]:
        return {
            "status": "ok",
            "project_id": proj,
            "profile": "tester",
            "collection_id": COL_ASSETS,
            "collection_path": "World/Locs/Area/Assets",
            "created_collection": False,
            "moved": [{"item_id": i} for i in ids],
            "moved_count": len(ids),
            "charged": "no",
            "route": "direct",
            "visibility": None,
        }

    async def _rename(proj: str, _col: str, new_name: str, **_kw: Any) -> dict[str, Any]:
        return {
            "status": "ok",
            "collection": {"collection_id": COL_ASSETS, "path": new_name, "title": new_name},
            "previous_path": "Old",
            "project_id": proj,
            "profile": "tester",
            "charged": "no",
            "route": "direct",
            "visibility": None,
        }

    async def _delete(proj: str, _col: str, **_kw: Any) -> dict[str, Any]:
        return {
            "status": "ok",
            "deleted": {"collection_id": COL_ASSETS, "path": "World/Temp"},
            "project_id": proj,
            "profile": "tester",
            "charged": "no",
            "route": "direct",
            "visibility": None,
        }

    monkeypatch.setattr(cli_collections, "list_collections_service", _list)
    monkeypatch.setattr(cli_collections, "create_collection_service", _create)
    monkeypatch.setattr(cli_collections, "move_to_collection_service", _move)
    monkeypatch.setattr(cli_collections, "rename_collection_service", _rename)
    monkeypatch.setattr(cli_collections, "delete_collection_service", _delete)

    runner = CliRunner()

    # list: json, id, table + --items
    r_json = runner.invoke(cli_main, ["collection", "list", "--project", PROJECT_ID, "--json"])
    assert r_json.exit_code == 0, r_json.output
    assert json.loads(r_json.output)["count"] == 1

    r_id = runner.invoke(cli_main, ["collection", "list", "--project", PROJECT_ID, "-o", "id"])
    assert r_id.exit_code == 0
    assert r_id.output.strip() == COL_ASSETS

    r_tbl = runner.invoke(
        cli_main,
        ["collection", "list", "--project", PROJECT_ID, "--items", "--collection", "World"],
    )
    assert r_tbl.exit_code == 0
    assert "Stone pillar" in r_tbl.output

    # create: json, id, table
    for args in (
        ["collection", "create", "World/Props", "--project", PROJECT_ID, "--json"],
        ["collection", "create", "World/Props", "--project", PROJECT_ID, "-o", "id"],
        ["collection", "create", "World/Props", "--project", PROJECT_ID],
    ):
        r = runner.invoke(cli_main, args)
        assert r.exit_code == 0, r.output

    # move: json, id, table
    for args in (
        ["collection", "move", ITEM_WF_1, "--project", PROJECT_ID, "--json"],
        ["collection", "move", ITEM_WF_1, "--project", PROJECT_ID, "-o", "id"],
        ["collection", "move", ITEM_WF_1, "--project", PROJECT_ID, "--collection", "World"],
    ):
        r = runner.invoke(cli_main, args)
        assert r.exit_code == 0, r.output

    # rename: json, id, table
    for args in (
        ["collection", "rename", "Old", "New", "--project", PROJECT_ID, "--json"],
        ["collection", "rename", "Old", "New", "--project", PROJECT_ID, "-o", "id"],
        ["collection", "rename", "Old", "New", "--project", PROJECT_ID],
    ):
        r = runner.invoke(cli_main, args)
        assert r.exit_code == 0, r.output

    # delete: non-interactive without --yes (json + text)
    monkeypatch.setattr(cli_media, "_is_interactive", lambda: False)
    r_no_yes_json = runner.invoke(
        cli_main, ["collection", "delete", "World/Temp", "--project", PROJECT_ID, "--json"]
    )
    assert r_no_yes_json.exit_code == 2
    assert json.loads(r_no_yes_json.output)["type"].endswith("/confirmation-required")

    r_no_yes_txt = runner.invoke(
        cli_main, ["collection", "delete", "World/Temp", "--project", PROJECT_ID]
    )
    assert r_no_yes_txt.exit_code == 2

    # delete: interactive abort vs confirm
    monkeypatch.setattr(cli_media, "_is_interactive", lambda: True)
    r_abort = runner.invoke(
        cli_main, ["collection", "delete", "World/Temp", "--project", PROJECT_ID], input="n\n"
    )
    assert r_abort.exit_code == 0
    assert "Aborted." in r_abort.output

    # delete: --yes in json, id, table
    for args in (
        ["collection", "delete", "World/Temp", "--project", PROJECT_ID, "--yes", "--json"],
        ["collection", "delete", "World/Temp", "--project", PROJECT_ID, "--yes", "-o", "id"],
        ["collection", "delete", "World/Temp", "--project", PROJECT_ID, "--yes"],
    ):
        r = runner.invoke(cli_main, args)
        assert r.exit_code == 0, r.output

    # Multi-prompt --collection refusal on image t2i (M2).
    r_multi = runner.invoke(
        cli_main,
        ["image", "t2i", "p1", "p2", "--collection", "World/Locs"],
    )
    assert r_multi.exit_code != 0
    assert "--collection is single-prompt only" in r_multi.output


@pytest.mark.parametrize(
    "args",
    [
        ["collection", "list", "--project", PROJECT_ID],
        ["collection", "create", "World/Props", "--project", PROJECT_ID],
        ["collection", "move", ITEM_WF_1, "--project", PROJECT_ID],
        ["collection", "rename", "World/Old", "New", "--project", PROJECT_ID],
        ["collection", "delete", "World/Old", "--project", PROJECT_ID, "--yes"],
    ],
    ids=["list", "create", "move", "rename", "delete"],
)
@pytest.mark.parametrize(
    "profile_error",
    [
        profile_store.NoProfilesError("No profiles found. Run `gflow auth login` to create one."),
        profile_store.NoDefaultProfileError(["alpha", "beta"]),
    ],
    ids=["no-profile", "ambiguous-profile"],
)
def test_collection_profile_resolution_errors_are_preflight_json(
    args: list[str], profile_error: Exception
) -> None:
    from unittest.mock import patch

    with patch.object(profile_store, "resolve_profile", side_effect=profile_error):
        result = CliRunner().invoke(cli_main, [*args, "--json"])

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["status"] == "fail"
    assert payload["error"]["exit_code"] == 2
    assert payload["error"]["charged"] == "no"
    assert payload["error"]["class"] == type(profile_error).__name__


@pytest.mark.unit
@pytest.mark.parametrize(
    ("options", "error"),
    [
        (
            ["-o", "id"],
            profile_store.NoProfilesError("Run `gflow auth login` to create a profile."),
        ),
        (["--output", "ID"], profile_store.NoDefaultProfileError(["alpha[chain]", "beta"])),
    ],
)
def test_collection_id_mode_keeps_profile_errors_off_stdout(
    options: list[str], error: Exception
) -> None:
    from unittest.mock import patch

    with patch.object(profile_store, "resolve_profile", side_effect=error):
        result = CliRunner().invoke(
            cli_main, ["collection", "list", "--project", PROJECT_ID, *options]
        )

    assert result.exit_code == 2
    assert result.stdout == ""
    assert result.stderr == f"{error}\n"


@pytest.mark.unit
def test_collection_profile_resolution_error_human_output_is_actionable() -> None:
    from unittest.mock import patch

    error = profile_store.NoDefaultProfileError(["alpha", "beta"])
    with patch.object(profile_store, "resolve_profile", side_effect=error):
        result = CliRunner().invoke(cli_main, ["collection", "list", "--project", PROJECT_ID])

    assert result.exit_code == 2
    assert "Run `gflow auth use <name>`" in result.output
    assert "pass --profile" in result.output


@pytest.mark.unit
def test_collection_delete_confirmation_precedes_profile_lookup() -> None:
    from unittest.mock import patch

    with patch.object(profile_store, "resolve_profile", side_effect=AssertionError):
        result = CliRunner().invoke(
            cli_main, ["collection", "delete", "World/Old", "--project", PROJECT_ID, "--json"]
        )

    assert result.exit_code == 2
    assert json.loads(result.stdout)["type"].endswith("/confirmation-required")


@pytest.mark.unit
async def test_maybe_move_cli_images_success_empty_and_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli import cli_collections

    assert await maybe_move_cli_images(PROJECT_ID, [], "World", "tester") == {}

    img = GeneratedImage(
        media_name=ITEM_MEDIA_1,
        workflow_id=ITEM_WF_1,
        fife_url="https://x",
        seed=1,
        prompt="p",
        model_name_type="NANO3",
        aspect_ratio="1:1",
        dimensions=(512, 512),
    )
    assert await maybe_move_cli_images(PROJECT_ID, [img], None, "tester") == {}

    async def _ok_move(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return {
            "collection_id": COL_ASSETS,
            "collection_path": "World/Assets",
            "created_collection": False,
            "moved_count": 1,
        }

    monkeypatch.setattr(cli_collections, "move_to_collection_service", _ok_move)
    ok_res = await maybe_move_cli_images(PROJECT_ID, [img], "World/Assets", "tester")
    assert ok_res["collection"]["moved_count"] == 1
    print_collection_move_note(ok_res, "World/Assets")

    async def _fail_move(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise RuntimeError("boom")

    monkeypatch.setattr(cli_collections, "move_to_collection_service", _fail_move)
    err_res = await maybe_move_cli_images(PROJECT_ID, [img], "World/Assets", "tester", "id")
    assert "boom" in err_res["collection_move_error"]
    print_collection_move_note(err_res, "World/Assets")
    print_collection_move_note({}, "World/Assets")


# ---------------------------------------------------------------------------
# Review fixes: routing, profile selection, unknown outcomes, reporting
# ---------------------------------------------------------------------------


def _image() -> GeneratedImage:
    return GeneratedImage(
        media_name=ITEM_MEDIA_1,
        workflow_id=ITEM_WF_1,
        fife_url="https://x",
        seed=1,
        prompt="p",
        model_name_type="NANO3",
        aspect_ratio="1:1",
        dimensions=(512, 512),
    )


@pytest.mark.unit
def test_i2i_passes_collection_to_the_runner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from gflow_cli import cli_image

    seen: dict[str, Any] = {}

    async def _fake_run(**kwargs: Any) -> None:
        seen.update(kwargs)

    monkeypatch.setattr(cli_image, "_run_i2i", _fake_run)
    ref = tmp_path / "ref.png"
    ref.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    monkeypatch.setenv("GFLOW_CLI_PROFILE", "tester")
    (tmp_path / "profile_tester").mkdir()
    monkeypatch.setenv("GFLOW_CLI_HOME", str(tmp_path))
    reset_settings()

    res = CliRunner().invoke(
        cli_main,
        ["image", "i2i", "a prompt", "--ref", str(ref), "--collection", "World/Assets"],
    )

    assert res.exit_code == 0, res.output
    assert seen["collection"] == "World/Assets"


@pytest.mark.unit
async def test_move_reuses_an_open_client_and_opens_no_second_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A second client on a held profile is refused by ProfileLease."""
    monkeypatch.setattr(svc, "get_settings", lambda: _DummySettings(tmp_path, wire_writes=False))
    monkeypatch.setattr(svc.profile_store, "resolve_profile", lambda p: p or "tester")

    def _no_second_client(*_a: Any, **_kw: Any) -> None:
        raise AssertionError("opened a second client")

    monkeypatch.setattr(svc, "FlowApiClient", _no_second_client)

    async def _no_wire(*_a: Any, **_kw: Any) -> None:
        raise AssertionError("direct wire used beside an open client")

    for name in ("read_project_contents", "direct_move_to_collection", "direct_create_collection"):
        monkeypatch.setattr(svc.flow_wire, name, _no_wire)

    class _OpenClient:
        visibility = BrowserVisibility.HEADED

        async def list_collections(self, project_id: str, *, frames: Any = None) -> Any:
            return wire.parse_collections_from_zzl0ze(_sample_zzl0ze_frame(), project_id)

        async def create_collection(
            self, project_id: str, title: str, *, parent_collection_id: str | None = None
        ) -> wire.CollectionRecord:
            return wire.CollectionRecord(
                COL_OTHER_ASSETS, title, parent_collection_id, project_id, title
            )

        async def move_media_to_collection(
            self, item_ids: list[str], project_id: str, collection_id: str | None
        ) -> list[dict[str, Any]]:
            return [{"item_id": i, "collection_id": collection_id} for i in item_ids]

    res = await maybe_move_cli_images(
        PROJECT_ID, [_image()], "World/New", "tester", client=_OpenClient()
    )

    assert res["collection"]["moved_count"] == 1
    assert res["collection"]["created_collection"] is True


@pytest.mark.unit
def test_explicit_default_profile_is_not_replaced_by_the_env_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(svc, "get_settings", lambda: _DummySettings(tmp_path))
    monkeypatch.setenv("GFLOW_CLI_PROFILE", "work")

    assert svc._resolve_profile("default")[0] == "default"
    assert svc._resolve_profile(None)[0] == "work"


@pytest.mark.unit
@pytest.mark.parametrize("status", [202, 204, 302, 500])
def test_create_status_after_send_is_an_unknown_outcome(tmp_path: Path, status: int) -> None:
    """Falling back to the browser would send a second create with a new UUID."""
    with pytest.raises(WireReadUnavailable) as caught:
        flow_wire._check(httpx.Response(status), tmp_path, rpcid="Uxbujd")

    assert caught.value.reason is WireFallbackReason.REPLY_LOST


@pytest.mark.unit
@pytest.mark.parametrize("blank", ["", "  "])
def test_blank_collection_id_in_a_reply_is_refused(blank: str) -> None:
    """A blank id would later move items to the project root and report success."""
    with pytest.raises(WireFormatError):
        wire.parse_collection_record([blank, None, ["World"], PROJECT_ID], PROJECT_ID)


@pytest.mark.unit
@pytest.mark.parametrize(
    "failure",
    [
        FlowApiError("Uxbujd rejected by Flow (code=None)", status=200, code=None),
        FlowApiError("HTTP 500 from Flow page evaluation (Uxbujd)", status=500),
        WireFormatError("Unexpected collection response frame: None"),
    ],
)
async def test_browser_create_with_no_readable_reply_is_unknown(
    monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    async def _exec(*_a: Any, **_kw: Any) -> object:
        raise failure

    monkeypatch.setattr(wire, "page_exec_batchexecute", _exec)

    with pytest.raises(RpcResponseUnavailableError):
        await wire.page_create_collection(None, PROJECT_ID, "World")  # type: ignore[arg-type]


@pytest.mark.unit
async def test_browser_create_explicit_refusal_stays_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _exec(*_a: Any, **_kw: Any) -> object:
        raise FlowApiError("Uxbujd rejected by Flow (code=7)", status=200, code=7)

    monkeypatch.setattr(wire, "page_exec_batchexecute", _exec)

    with pytest.raises(FlowApiError) as caught:
        await wire.page_create_collection(None, PROJECT_ID, "World")  # type: ignore[arg-type]

    assert not isinstance(caught.value, RpcResponseUnavailableError)


@pytest.mark.unit
@pytest.mark.parametrize("ack", [None, "x", [1]])
async def test_unreadable_delete_ack_is_not_reported_as_deleted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ack: object
) -> None:
    async def _exec(*_a: Any, **_kw: Any) -> object:
        return ack

    monkeypatch.setattr(wire, "page_exec_batchexecute", _exec)
    with pytest.raises(RpcResponseUnavailableError):
        await wire.page_delete_collection(None, COL_ASSETS, PROJECT_ID)  # type: ignore[arg-type]

    monkeypatch.setattr(flow_wire, "_direct_collection_rpc", _exec)
    with pytest.raises(RpcResponseUnavailableError):
        await flow_wire.direct_delete_collection(tmp_path, COL_ASSETS, PROJECT_ID)


@pytest.mark.unit
def test_listing_skips_a_blank_id_and_refuses_a_titleless_record() -> None:
    frame = [[["  ", None, ["Ghost", None, None, [1]], PROJECT_ID]], []]
    cols, _ = wire.parse_collections_from_zzl0ze(frame, PROJECT_ID)
    assert cols == []
    with pytest.raises(WireFormatError, match="no title"):
        wire.parse_collection_record(["abc"], PROJECT_ID)


@pytest.mark.parametrize("status", [202, 204])
async def test_browser_create_on_another_2xx_is_unknown(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    async def _exec(*_a: object, **_k: object) -> object:
        raise FlowApiError("x", status=status, route="Uxbujd")

    monkeypatch.setattr(wire, "page_exec_batchexecute", _exec)
    with pytest.raises(RpcResponseUnavailableError):
        await wire.page_create_collection(None, PROJECT_ID, "A")  # type: ignore[arg-type]


async def test_browser_create_whose_fetch_fails_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from playwright.async_api import Error as PlaywrightError

    from gflow_cli.api.transports import _media_trash_wire as page_wire

    async def _tokens(*_a: object, **_k: object) -> object:
        return page_wire.Tokens(at="a", fsid="1", bl="b")

    class _Page:
        async def evaluate(self, *_a: object) -> object:
            raise PlaywrightError("Failed to fetch")

    monkeypatch.setattr(page_wire, "page_scrape_wiz_tokens", _tokens)
    with pytest.raises(RpcResponseUnavailableError):
        await wire.page_create_collection(_Page(), PROJECT_ID, "A")  # type: ignore[arg-type]


async def test_a_lost_delete_reply_is_unknown_and_not_resent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def _lost(*_a: object, **_k: object) -> object:
        raise flow_wire.WireReadUnavailable(flow_wire.WireFallbackReason.REPLY_LOST)

    monkeypatch.setattr(flow_wire, "_execute_direct_rpc", _lost)
    with pytest.raises(RpcResponseUnavailableError) as err:
        await flow_wire.direct_delete_collection(tmp_path, "c1", PROJECT_ID)
    assert err.value.route == "collections.delete_wire"


async def test_an_upload_flow_never_lists_is_not_sent_to_move(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(svc, "_resolve_local_wire_ids", lambda *_a: (["m1"], {"m1"}))

    async def _never(*_a: object, **_k: object) -> bool:
        return False

    monkeypatch.setattr(svc, "_settled", _never)
    with pytest.raises(ConfigurationError, match="does not show"):
        await svc._listed_wire_ids(
            Path(), PROJECT_ID, ["m1"], "default", [], client=None, budget=svc._Budget()
        )


async def test_confirmations_share_one_wait_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(svc, "_SETTLE_SECONDS", 0.2)
    monkeypatch.setattr(svc, "_SETTLE_POLL_SECONDS", 0.01)

    async def _stall(*_a: object) -> object:
        await asyncio.sleep(5)
        raise AssertionError("unreachable")

    monkeypatch.setattr(flow_wire, "read_project_contents", _stall)
    budget = svc._Budget()
    started = asyncio.get_running_loop().time()
    for _ in range(3):
        assert not await svc._settled(
            Path(), PROJECT_ID, lambda _c, _i: True, wire_reads=True, budget=budget
        )
    assert asyncio.get_running_loop().time() - started < 0.4


async def test_browser_create_signed_out_before_the_send_stays_an_auth_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _exec(*_a: object, **_k: object) -> object:
        raise AuthExpiredError("Signed out of Flow")

    monkeypatch.setattr(wire, "page_exec_batchexecute", _exec)
    with pytest.raises(AuthExpiredError):
        await wire.page_create_collection(None, PROJECT_ID, "A")  # type: ignore[arg-type]


async def test_browser_delete_whose_fetch_fails_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _exec(*_a: object, **_k: object) -> object:
        raise FlowApiError("No reply", route="cz8Z4b")

    monkeypatch.setattr(wire, "page_exec_batchexecute", _exec)
    with pytest.raises(RpcResponseUnavailableError):
        await wire.page_delete_collection(None, "c1", PROJECT_ID)  # type: ignore[arg-type]


def test_move_note_prints_bracketed_names_literally(capsys: pytest.CaptureFixture[str]) -> None:
    print_collection_move_note(
        {"collection": {"moved_count": 1, "collection_path": "World/[/bold]"}}, "World/[/bold]"
    )
    print_collection_move_note({"collection_move_error": "bad [/] name"}, "[/]")

    out = capsys.readouterr().out
    assert "World/[/bold]" in out
    assert "[/]" in out


@pytest.mark.unit
async def test_partial_move_is_reported_on_stderr_in_id_mode(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from gflow_cli import cli_collections

    async def _partial(*_a: Any, **_kw: Any) -> dict[str, Any]:
        return {"moved_count": 1, "collection_path": "World", "missing_ids": [ITEM_WF_2]}

    monkeypatch.setattr(cli_collections, "move_to_collection_service", _partial)

    res = await maybe_move_cli_images(PROJECT_ID, [_image()], "World", "tester", "id")

    assert res["collection"]["missing_ids"] == [ITEM_WF_2]
    captured = capsys.readouterr()
    assert ITEM_WF_2 in captured.err
    assert captured.out == ""


@pytest.mark.unit
def test_delete_without_yes_says_how_to_recover() -> None:
    res = CliRunner().invoke(
        cli_main, ["collection", "delete", COL_ASSETS, "--project", PROJECT_ID, "--json"]
    )

    assert res.exit_code == 2
    assert json.loads(res.output)["next_action"] == "fix_input"


@pytest.mark.unit
async def test_subtree_listing_follows_ids_not_display_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(svc, "get_settings", lambda: _DummySettings(tmp_path))
    monkeypatch.setattr(svc.profile_store, "resolve_profile", lambda p: p or "tester")
    frame = [
        [
            [COL_ROOT, None, ["World"], PROJECT_ID],
            [COL_LOCS, None, ["World"], PROJECT_ID],
            [COL_AREA, COL_LOCS, ["Props"], PROJECT_ID],
        ],
        [[ITEM_WF_1, COL_AREA, None, ["c", None, False, None, ITEM_MEDIA_1], PROJECT_ID]],
    ]

    async def _read(*_a: Any) -> Any:
        return frame

    monkeypatch.setattr(svc.flow_wire, "read_project_contents", _read)

    res = await svc.list_collections_service(PROJECT_ID, include_items=True, collection=COL_ROOT)

    assert [c["collection_id"] for c in res["collections"]] == [COL_ROOT]
    assert res["items"] == []


@pytest.mark.unit
async def test_mcp_move_holds_the_profile_lock_and_reports_unidentified_images(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    locked: list[bool] = []

    async def _move(*_a: Any, **_kw: Any) -> dict[str, Any]:
        locked.append(mcp_common._profile_lock("tester").locked())
        return {"moved_count": 1, "collection_path": "World"}

    monkeypatch.setattr(svc, "move_to_collection_service", _move)
    monkeypatch.setattr(image_tools, "_db_collection_target_ids", lambda *_a: [])
    result: dict[str, Any] = {
        "status": "completed",
        "task_id": "t",
        "flow_project_id": PROJECT_ID,
        "flow_media_id": ITEM_MEDIA_1,
        "flow_workflow_id": ITEM_WF_1,
        "files": ["a.png", "b.png"],
    }

    await image_tools._maybe_move_to_collection(
        result, collection="World", project=None, profile="tester", wait=True
    )

    assert locked == [True]
    assert "1 of 2" in result["collection_move_error"]


class _LaggingFlow:
    """Flow whose listing shows a write only after ``lag`` more reads (measured: ~10 s)."""

    def __init__(self, lag: int) -> None:
        self.lag = lag
        self.reads = 0
        self.cols: list[tuple[int, list[Any]]] = []
        self.gone: dict[str, int] = {}
        self.item_col: list[tuple[int, str | None]] = [(0, None)]
        self.titles: dict[str, list[tuple[int, str]]] = {}

    async def read(self, _dir: Path, _proj: str) -> Any:
        self.reads += 1
        now = self.reads
        cols = [
            [
                row[0],
                row[1],
                [[t for at, t in self.titles[row[0]] if at <= now][-1]],
                PROJECT_ID,
            ]
            for at, row in self.cols
            if at <= now and self.gone.get(row[0], now + 1) > now
        ]
        where = [c for at, c in self.item_col if at <= now][-1]
        return [
            cols,
            [[ITEM_WF_1, where, None, ["x", [1], None, None, ITEM_MEDIA_1], PROJECT_ID]],
            [],
        ]

    async def create(
        self, _dir: Path, proj: str, title: str, *, parent_collection_id: str | None = None
    ) -> wire.CollectionRecord:
        cid = f"00000000-0000-4000-8000-0000000007{len(self.cols):02d}"
        at = self.reads + self.lag
        self.cols.append((at, [cid, parent_collection_id]))
        self.titles[cid] = [(0, title)]
        return wire.CollectionRecord(cid, title, parent_collection_id, proj, title)

    async def delete(self, _dir: Path, cid: str, _proj: str) -> None:
        self.gone[cid] = self.reads + self.lag

    async def rename(self, _dir: Path, cid: str, proj: str, title: str) -> wire.CollectionRecord:
        self.titles[cid].append((self.reads + self.lag, title))
        return wire.CollectionRecord(cid, title, None, proj, title)

    async def move(
        self, _dir: Path, ids: list[str], proj: str, col: str | None
    ) -> list[dict[str, Any]]:
        self.item_col.append((self.reads + self.lag, col))
        return [{"item_id": i, "collection_id": col, "project_id": proj} for i in ids]


@pytest.fixture
def lagging(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _LaggingFlow:
    flow = _LaggingFlow(lag=3)
    monkeypatch.setattr(svc, "_SETTLE_SECONDS", 5)
    monkeypatch.setattr(svc, "get_settings", lambda: _DummySettings(tmp_path))
    monkeypatch.setattr(svc.profile_store, "resolve_profile", lambda p: p or "tester")
    monkeypatch.setattr(svc.flow_wire, "read_project_contents", flow.read)
    monkeypatch.setattr(svc.flow_wire, "direct_create_collection", flow.create)
    monkeypatch.setattr(svc.flow_wire, "direct_delete_collection", flow.delete)
    monkeypatch.setattr(svc.flow_wire, "direct_rename_collection", flow.rename)
    monkeypatch.setattr(svc.flow_wire, "direct_move_to_collection", flow.move)
    return flow


@pytest.mark.unit
async def test_creating_the_same_path_twice_leaves_one_folder(lagging: _LaggingFlow) -> None:
    first = await svc.create_collection_service(PROJECT_ID, "World/Props")
    again = await svc.create_collection_service(PROJECT_ID, "World/Props")
    assert first["created"] is True and again["created"] is False
    assert again["collection"]["collection_id"] == first["collection"]["collection_id"]
    assert len(lagging.cols) == 2
    assert "listing_pending" not in first


@pytest.mark.unit
async def test_each_write_is_visible_to_the_next_command(lagging: _LaggingFlow) -> None:
    moved = await svc.move_to_collection_service(
        PROJECT_ID, [ITEM_WF_1], collection="A", create_if_missing=True
    )
    listed = await svc.list_collections_service(PROJECT_ID, include_items=True)
    assert listed["items"][0]["collection_id"] == moved["collection_id"]
    await svc.rename_collection_service(PROJECT_ID, "A", "B")
    assert [c["path"] for c in (await svc.list_collections_service(PROJECT_ID))["collections"]] == [
        "B"
    ]
    await svc.delete_collection_service(PROJECT_ID, "B")
    # Not the folder that was just deleted.
    assert (await svc.create_collection_service(PROJECT_ID, "B"))["created"] is True


@pytest.mark.unit
async def test_a_write_flow_never_lists_is_reported_not_failed(
    lagging: _LaggingFlow, monkeypatch: pytest.MonkeyPatch
) -> None:
    lagging.lag = 10_000
    monkeypatch.setattr(svc, "_SETTLE_SECONDS", 0)
    res = await svc.create_collection_service(PROJECT_ID, "A")
    assert res["created"] is True and res["listing_pending"] is True

    async def _down(*_a: Any) -> Any:
        raise FlowApiError("listing down", status=503)

    monkeypatch.setattr(svc.flow_wire, "read_project_contents", _down)
    assert (
        await svc._settled(Path("p"), PROJECT_ID, lambda _c, _i: True, wire_reads=True)
    ) is False


@pytest.mark.unit
async def test_deleting_a_root_name_twice_never_reaches_a_nested_one(
    lagging: _LaggingFlow,
) -> None:
    await svc.create_collection_service(PROJECT_ID, "Props")
    await svc.create_collection_service(PROJECT_ID, "World/Props")
    await svc.delete_collection_service(PROJECT_ID, "Props")
    with pytest.raises(ConfigurationError, match="not found"):
        await svc.delete_collection_service(PROJECT_ID, "Props")
    paths = [c["path"] for c in (await svc.list_collections_service(PROJECT_ID))["collections"]]
    assert paths == ["World", "World/Props"]


@pytest.mark.unit
async def test_a_retry_after_a_failed_move_reuses_the_new_folder(
    lagging: _LaggingFlow, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _refuse(*_a: Any) -> None:
        raise FlowApiError("pGCYOe rejected by Flow (code=5)", status=200, code=5)

    monkeypatch.setattr(svc.flow_wire, "direct_move_to_collection", _refuse)
    for _ in range(2):
        with pytest.raises(FlowApiError):
            await svc.move_to_collection_service(
                PROJECT_ID, [ITEM_WF_1], "New", create_if_missing=True
            )
    assert len(lagging.cols) == 1


@pytest.mark.unit
async def test_a_stalled_listing_does_not_hold_the_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _hang(*_a: Any) -> Any:
        await asyncio.sleep(60)

    monkeypatch.setattr(svc, "_SETTLE_SECONDS", 0.05)
    monkeypatch.setattr(svc.flow_wire, "read_project_contents", _hang)
    async with asyncio.timeout(3):
        assert not await svc._settled(Path(), PROJECT_ID, lambda _c, _i: True, wire_reads=True)


@pytest.mark.unit
async def test_a_generation_waits_so_a_following_rename_finds_its_file(
    lagging: _LaggingFlow, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Open:
        visibility = BrowserVisibility.HEADLESS

        async def list_collections(self, project_id: str, *, frames: Any = None) -> Any:
            return wire.parse_collections_from_zzl0ze(await lagging.read(Path(), ""), project_id)

        async def move_media_to_collection(self, ids: list[str], proj: str, col: Any) -> Any:
            return await lagging.move(Path(), ids, proj, col)

    await svc.create_collection_service(PROJECT_ID, "World")
    res = await svc.move_to_collection_service(
        PROJECT_ID, [ITEM_WF_1], "World", client=cast(Any, _Open())
    )
    assert res["moved_count"] == 1
    listed = await svc.list_collections_service(PROJECT_ID, include_items=True)
    assert [i["collection_path"] for i in listed["items"]] == ["World"]


@pytest.mark.unit
async def test_renaming_a_title_with_a_slash_reports_the_real_path(
    lagging: _LaggingFlow,
) -> None:
    rec = await lagging.create(Path(), PROJECT_ID, "A/B")
    lagging.reads = lagging.lag
    res = await svc.rename_collection_service(PROJECT_ID, rec.collection_id, "C")
    assert res["collection"]["path"] == "C"


@pytest.mark.unit
def test_a_pending_listing_is_said_in_every_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gflow_cli import cli_collections

    async def _create(*_a: Any, **_kw: Any) -> dict[str, Any]:
        col = {"path": "New", "collection_id": COL_ROOT}
        return {"created": True, "collection": col, "listing_pending": True}

    monkeypatch.setattr(cli_collections, "create_collection_service", _create)
    args = ["collection", "create", "New", "--project", PROJECT_ID]
    table = CliRunner().invoke(cli_main, args)
    assert "does not list this change yet" in table.stderr
    as_json = CliRunner().invoke(cli_main, [*args, "--json"])
    assert json.loads(as_json.stdout)["listing_pending"] is True


@pytest.mark.unit
async def test_mcp_upload_refuses_a_malformed_project(tmp_path: Path) -> None:
    from gflow_cli.mcp import collection_tools

    res = await collection_tools.gflow_upload_image(str(tmp_path / "a.png"), project="nope")
    assert res["status"] != "ok"


@pytest.mark.unit
async def test_a_page_call_that_never_answers_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    from gflow_cli.api.transports import _media_trash_wire as page_wire

    async def _tokens(*_a: Any, **_kw: Any) -> Any:
        return page_wire.Tokens(at="t", fsid=None, bl=None)

    class _Stalled:
        async def evaluate(self, *_a: Any) -> Any:
            await asyncio.sleep(60)

    monkeypatch.setattr(page_wire, "page_scrape_wiz_tokens", _tokens)
    monkeypatch.setattr(page_wire, "_PAGE_RPC_SECONDS", 0.05)
    async with asyncio.timeout(3):
        with pytest.raises(FlowApiError, match="No reply"):
            await wire.page_list_collections(cast(Any, _Stalled()), PROJECT_ID)
        # A create that got no answer may have run.
        with pytest.raises(RpcResponseUnavailableError):
            await wire.page_create_collection(cast(Any, _Stalled()), PROJECT_ID, "World")


@pytest.mark.unit
async def test_mcp_says_when_the_images_cannot_be_moved() -> None:
    result: dict[str, Any] = {"status": "completed", "files": ["a.png"]}
    await image_tools._maybe_move_to_collection(
        result, collection="World", project=None, profile="tester", wait=True
    )
    assert "not moved" in result["collection_move_error"]
