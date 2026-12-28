"""Local folders follow Flow collections; files gone from Flow are flagged (#2332)."""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path

import pytest

from gflow_cli.data.models import (
    AssetKind,
    AssetRecord,
    LocalFileRecord,
    ProjectRecord,
)
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.services import collection_mirror as mirror

PROFILE = "default"
PROJECT = "11111111-1111-4111-8111-111111111111"
MEDIA = "22222222-2222-4222-8222-222222222222"
WORKFLOW = "33333333-3333-4333-8333-333333333333"


def _catalog(db: Path, path: Path, *, media: str = MEDIA, workflow: str = WORKFLOW) -> None:
    with DataStore.open(db) as store:
        repo = DataRepository(store)
        repo.upsert_profile(PROFILE, db.parent / "profile")
        repo.upsert_project(
            ProjectRecord(
                id=str(uuid.uuid4()),
                profile_name=PROFILE,
                flow_project_id=PROJECT,
                title="t",
                source="created",
            )
        )
        asset_id = str(uuid.uuid4())
        repo.upsert_asset(
            AssetRecord(
                id=asset_id,
                profile_name=PROFILE,
                flow_project_id=PROJECT,
                flow_media_id=media,
                flow_workflow_id=workflow,
                flow_media_generation_id=None,
                kind=AssetKind.IMAGE,
                status="ready",
                model=None,
                aspect_ratio=None,
                width=None,
                height=None,
                duration_seconds=None,
                seed=None,
                metadata_json={},
            )
        )
        repo.upsert_local_file(
            LocalFileRecord(
                id=str(uuid.uuid4()),
                profile_name=PROFILE,
                asset_id=asset_id,
                path=path,
                media_type="image/png",
                bytes=3,
                sha256=None,
            )
        )


@pytest.fixture(autouse=True)
def _settled_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test rows are seconds old and canned listings never change: no grace, no wait."""
    from gflow_cli.services import collections as svc

    monkeypatch.setattr(mirror, "_LISTING_LAG", timedelta(seconds=-1))
    monkeypatch.setattr(svc, "_SETTLE_SECONDS", 0)


def _paths(db: Path, media: str = MEDIA) -> list[Path | None]:
    with DataStore.open(db) as store:
        asset = DataRepository(store).get_asset_by_flow_media_id(PROFILE, media)
        assert asset is not None
        return [f.path for f in asset.local_files]


def _flagged(db: Path) -> list[str]:
    return [row["media_id"] for row in mirror.list_out_of_sync(db, PROFILE, PROJECT)]


def _file(path: Path, content: bytes = b"png") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Props", "Props"),
        ("..", "_"),
        (".", "_"),
        ("", "_"),
        ("../../etc", "_._.._etc"),
        ("a/b\\c", "a_b_c"),
        ('x<y>z:"|?*', "x_y_z_____"),
        ("tab\there", "tab_here"),
        ("trailing. . ", "trailing"),
        ("CON", "CON_"),
        ("lpt1.png", "lpt1_.png"),
        ("con.a.b", "con_.a.b"),
        (".hidden", "_hidden"),
    ],
)
def test_flow_titles_become_safe_folder_names(title: str, expected: str) -> None:
    assert mirror.safe_folder_name(title) == expected


def test_long_titles_are_capped_in_bytes() -> None:
    assert len(mirror.safe_folder_name("é" * 500).encode()) <= 120


def test_a_symlink_out_of_the_output_dir_is_refused(tmp_path: Path) -> None:
    root, outside = tmp_path / "out", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    try:
        (root / "World").symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:  # symlinks need a Windows privilege
            raise
        pytest.skip("this account cannot create symlinks")
    with pytest.raises(OSError, match="outside the output directory"):
        mirror.mirror_dir(root, ["World", "Props"])
    assert not list(outside.iterdir())


def test_a_reupload_that_was_not_recorded_keeps_the_old_record(tmp_path: Path) -> None:
    db = tmp_path / "g.db"
    path = _file(tmp_path / "a.png")
    _catalog(db, path)
    mirror.mark_out_of_sync(db, "default", [MEDIA])
    mirror.settle_reupload(db, "default", path, "never-recorded-id")
    assert _flagged(db) != []


def test_a_reupload_recorded_only_for_another_path_keeps_the_old_record(tmp_path: Path) -> None:
    db = tmp_path / "g.db"
    path = _file(tmp_path / "a.png")
    _catalog(db, path)
    other = str(uuid.uuid4())
    _catalog(db, _file(tmp_path / "b.png"), media=other, workflow=str(uuid.uuid4()))
    mirror.mark_out_of_sync(db, "default", [MEDIA])
    mirror.settle_reupload(db, "default", path, other)
    assert _flagged(db) != []


def test_adopted_download_moves_into_the_mirrored_folder(tmp_path: Path) -> None:
    db, root = tmp_path / "db.sqlite", tmp_path / "out"
    old = _file(root / "images" / "d" / "a.png")
    _catalog(db, old)
    report = mirror.move_local_files(
        db, root, PROFILE, PROJECT, [WORKFLOW], ["World", "Props"], adopt=[old]
    )
    new = root / "World" / "Props" / "a.png"
    assert new.read_bytes() == b"png" and not old.exists()
    assert report == {"moved": [{"from": str(old), "to": str(new)}], "errors": []}
    assert _paths(db) == [new]


def test_only_files_gflow_mirrored_move_later(tmp_path: Path) -> None:
    db, root = tmp_path / "db.sqlite", tmp_path / "out"
    explicit = _file(tmp_path / "mine" / "a.png")
    _catalog(db, explicit)
    report = mirror.move_local_files(db, root, PROFILE, PROJECT, [WORKFLOW], ["World"])
    assert report == {"moved": [], "errors": []}
    assert explicit.exists()


def test_a_mirrored_file_follows_later_moves_and_never_overwrites(tmp_path: Path) -> None:
    db, root = tmp_path / "db.sqlite", tmp_path / "out"
    old = _file(root / "images" / "d" / "a.png")
    _catalog(db, old)
    mirror.move_local_files(db, root, PROFILE, PROJECT, [MEDIA], ["A"], adopt=[old])
    taken = _file(root / "B" / "a.png", b"someone else")
    mirror.move_local_files(db, root, PROFILE, PROJECT, [MEDIA], ["B"])
    assert taken.read_bytes() == b"someone else"
    assert _paths(db) == [root / "B" / "a_2.png"]
    mirror.move_local_files(db, root, PROFILE, PROJECT, [MEDIA], [])
    assert _paths(db) == [root / "a_2.png"]


def test_a_local_failure_is_reported_and_keeps_the_file(tmp_path: Path) -> None:
    db, root = tmp_path / "db.sqlite", tmp_path / "out"
    old = _file(root / "images" / "d" / "a.png")
    _catalog(db, old)
    _file(root / "World")  # a file where the folder should be
    report = mirror.move_local_files(db, root, PROFILE, PROJECT, [MEDIA], ["World"], adopt=[old])
    assert report["moved"] == [] and len(report["errors"]) == 1
    assert old.exists() and _paths(db) == [old]


# Each call under test is its own operation with one query; the test makes several.
@pytest.mark.sharpit(allow_n_plus_one=True)
def test_only_a_complete_read_flags_an_absent_item(tmp_path: Path) -> None:
    db = tmp_path / "db.sqlite"
    _catalog(db, _file(tmp_path / "a.png"))
    other = "44444444-4444-4444-8444-444444444444"
    mirror.apply_listing(db, PROFILE, PROJECT, present={other}, archived=set(), complete=False)
    assert _flagged(db) == []
    mirror.apply_listing(db, PROFILE, PROJECT, present=set(), archived=set(), complete=True)
    assert _flagged(db) == []  # an empty listing is not believed
    mirror.apply_listing(db, PROFILE, PROJECT, present={other}, archived=set(), complete=True)
    assert _flagged(db) == [MEDIA]
    mirror.apply_listing(db, PROFILE, PROJECT, present={WORKFLOW}, archived=set(), complete=False)
    assert _flagged(db) == []  # seen again


def test_a_trashed_item_is_flagged_and_its_file_kept(tmp_path: Path) -> None:
    db = tmp_path / "db.sqlite"
    path = _file(tmp_path / "a.png")
    _catalog(db, path)
    mirror.apply_listing(
        db, PROFILE, PROJECT, present={WORKFLOW}, archived={WORKFLOW}, complete=False
    )
    assert _flagged(db) == [MEDIA]
    assert path.exists()


def test_an_item_with_no_local_file_is_not_flagged(tmp_path: Path) -> None:
    db = tmp_path / "db.sqlite"
    path = _file(tmp_path / "a.png")
    _catalog(db, path)
    path.unlink()
    mirror.mark_out_of_sync(db, PROFILE, [MEDIA])
    assert _flagged(db) == []


# Each call under test is its own operation with one query; the test makes several.
@pytest.mark.sharpit(allow_n_plus_one=True)
def test_reupload_of_a_flagged_file_clears_the_flag(tmp_path: Path) -> None:
    db, root = tmp_path / "db.sqlite", tmp_path / "out"
    old = _file(root / "images" / "d" / "a.png")
    _catalog(db, old)
    mirror.move_local_files(db, root, PROFILE, PROJECT, [MEDIA], ["A"], adopt=[old])
    mirrored = root / "A" / "a.png"
    mirror.mark_out_of_sync(db, PROFILE, [MEDIA])
    new_media = "55555555-5555-4555-8555-555555555555"
    _catalog(db, mirrored, media=new_media, workflow="")
    mirror.settle_reupload(db, PROFILE, mirrored, new_media)
    assert _flagged(db) == []
    # The new copy inherits "mirrored", so it follows the chosen collection.
    mirror.move_local_files(db, root, PROFILE, PROJECT, [new_media], ["B"])
    assert (root / "B" / "a.png").exists()
    # A later read without the old id must not flag it again.
    mirror.apply_listing(db, PROFILE, PROJECT, present={new_media}, archived=set(), complete=True)
    assert _flagged(db) == []


def test_a_just_saved_file_is_not_flagged_by_absence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Flow lists a new item seconds late, so its absence proves nothing yet."""
    monkeypatch.setattr(mirror, "_LISTING_LAG", timedelta(minutes=10))
    db = tmp_path / "db.sqlite"
    _catalog(db, _file(tmp_path / "a.png"))
    other = "44444444-4444-4444-8444-444444444444"
    mirror.apply_listing(db, PROFILE, PROJECT, present={other}, archived=set(), complete=True)
    assert _flagged(db) == []
    mirror.apply_listing(db, PROFILE, PROJECT, present={other}, archived={MEDIA}, complete=True)
    assert _flagged(db) == [MEDIA]  # trashed is a fact, however new the file


@pytest.mark.parametrize("restore_works", [True, False])
def test_a_failed_catalog_write_never_loses_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restore_works: bool
) -> None:
    db, root = tmp_path / "db.sqlite", tmp_path / "out"
    old = _file(root / "images" / "d" / "a.png")
    _catalog(db, old)

    def _locked(*_a: object) -> None:
        if not restore_works:
            _file(old, b"someone else")  # the old name is taken meanwhile
        raise RuntimeError("database is locked")

    monkeypatch.setattr(DataRepository, "set_mirrored_path", _locked)
    report = mirror.move_local_files(db, root, PROFILE, PROJECT, [MEDIA], ["W"], adopt=[old])
    new = root / "W" / "a.png"
    assert report["moved"] == [] and "database is locked" in report["errors"][0]
    if restore_works:
        assert old.read_bytes() == b"png" and not new.exists()
    else:
        assert old.read_bytes() == b"someone else" and new.read_bytes() == b"png"
        assert str(new) in report["errors"][0]


def test_a_relative_output_dir_is_stored_absolute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    db = tmp_path / "db.sqlite"
    old = _file(tmp_path / "out" / "a.png")
    _catalog(db, old)
    mirror.move_local_files(db, Path("out"), PROFILE, PROJECT, [MEDIA], ["W"], adopt=[old])
    assert _paths(db) == [tmp_path / "out" / "W" / "a.png"]


def test_every_record_of_a_moved_file_follows_it(tmp_path: Path) -> None:
    db, root = tmp_path / "db.sqlite", tmp_path / "out"
    old = _file(root / "a.png")
    _catalog(db, old)
    mirror.move_local_files(db, root, PROFILE, PROJECT, [MEDIA], ["A"], adopt=[old])
    again = "55555555-5555-4555-8555-555555555555"
    _catalog(db, root / "A" / "a.png", media=again, workflow="")
    report = mirror.move_local_files(
        db, root, PROFILE, PROJECT, [MEDIA, again], ["B"], adopt=[root / "A" / "a.png"]
    )
    assert report["errors"] == [] and len(report["moved"]) == 1
    assert _paths(db) == _paths(db, again) == [root / "B" / "a.png"]


def test_an_empty_id_moves_nothing(tmp_path: Path) -> None:
    db, root = tmp_path / "db.sqlite", tmp_path / "out"
    old = _file(root / "a.png")
    _catalog(db, old, workflow="")
    report = mirror.move_local_files(db, root, PROFILE, PROJECT, [""], ["A"], adopt=[old])
    assert report == {"moved": [], "errors": []} and old.exists()


def test_a_flagged_file_the_user_deleted_is_not_listed(tmp_path: Path) -> None:
    db = tmp_path / "db.sqlite"
    path = _file(tmp_path / "a.png")
    _catalog(db, path)
    mirror.mark_out_of_sync(db, PROFILE, [MEDIA])
    assert _flagged(db) == [MEDIA]
    path.unlink()
    assert _flagged(db) == []


def test_sync_checks_the_newest_downloads_first_and_names_the_rest() -> None:
    from types import SimpleNamespace

    from gflow_cli import cli_data
    from gflow_cli.services.catalog_sync import ListingParse, run_sync

    read: list[str] = []
    repo = SimpleNamespace(
        list_nameless_asset_projects=lambda *_a, **_k: [],
        downloaded_projects=lambda _p: ["new", "mid", "old"],
        list_missing_remote_media=lambda *_a: [],
        current_files=lambda *_a, **_k: [],
        set_out_of_sync=lambda *_a, **_k: None,
    )
    client = SimpleNamespace(fetch_project_listing=read.append)
    summary = run_sync(
        client,
        repo,
        SimpleNamespace(history_prompts="store", jitter_range="0-0"),
        profile_name=PROFILE,
        max_projects=2,
        parse_listing=lambda _r: ListingParse(
            names={}, present=frozenset(), complete=False, dropped=0
        ),
    )
    assert read == ["new", "mid"]
    # Said whether or not progress is shown, in text and in the JSON warnings.
    assert summary.downloaded_unchecked == 1
    warnings = cli_data._media_sync_warnings(summary)
    assert any("1 project(s)" in w and "--max-projects" in w for w in warnings)


# ── wiring: services, sync, upload, listings, CLI and MCP ──────────────────

COL = "66666666-6666-4666-8666-666666666666"
SUB = "77777777-7777-4777-8777-777777777777"


def _frame(*, archived: bool = False, items: bool = True) -> list[object]:
    """A ``Zzl0ze`` reply: World/Props holding one item."""
    meta = ["cap", [1], True if archived else None, None, MEDIA]
    cols = [
        [COL, None, ["World", None, None, [1]], PROJECT],
        [SUB, COL, ["Props", None, None, [1]], PROJECT],
    ]
    return [cols, [[WORKFLOW, SUB, None, meta, PROJECT]] if items else [], []]


class _Settings:
    wire_reads = True
    wire_writes = False
    history_prompts = "store"
    jitter_range = "0-0"

    def __init__(self, root: Path) -> None:
        self.root = root
        self.output_dir = root / "out"

    def resolved_db_path(self) -> Path:
        return self.root / "db.sqlite"

    def profile_subdir(self, name: str) -> Path:
        return self.root / name


@pytest.fixture
def flow(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Settings:
    """Services wired to a canned listing and successful writes; no network."""
    from gflow_cli.services import collections as svc
    from gflow_cli.services import media_trash

    settings = _Settings(tmp_path)
    monkeypatch.setattr(svc, "get_settings", lambda: settings)
    monkeypatch.setattr(media_trash, "get_settings", lambda: settings)
    monkeypatch.setattr(svc.profile_store, "resolve_profile", lambda _p: PROFILE)

    async def _read(*_a: object) -> list[object]:
        return _frame()

    async def _rename(_dir: object, col: str, project: str, title: str) -> object:
        from gflow_cli.api.transports._collections_wire import CollectionRecord

        return CollectionRecord(col, title, None, project, title)

    async def _delete(*_a: object) -> None:
        return None

    monkeypatch.setattr(svc.flow_wire, "read_project_contents", _read)
    monkeypatch.setattr(svc.flow_wire, "direct_rename_collection", _rename)
    monkeypatch.setattr(svc.flow_wire, "direct_delete_collection", _delete)
    return settings


def _mirrored(settings: _Settings) -> Path:
    old = _file(settings.output_dir / "images" / "d" / "a.png")
    _catalog(settings.resolved_db_path(), old)
    mirror.move_local_files(
        settings.resolved_db_path(),
        settings.output_dir,
        PROFILE,
        PROJECT,
        [WORKFLOW],
        ["World", "Props"],
        adopt=[old],
    )
    return settings.output_dir / "World" / "Props" / "a.png"


async def test_renaming_a_parent_moves_the_files_below_it(flow: _Settings) -> None:
    from gflow_cli.services.collections import rename_collection_service

    old = _mirrored(flow)
    res = await rename_collection_service(PROJECT, "World", "Earth")
    new = flow.output_dir / "Earth" / "Props" / "a.png"
    assert new.exists() and not old.exists()
    assert res["local_files"]["moved"] == [{"from": str(old), "to": str(new)}]


async def test_deleting_a_collection_keeps_and_flags_its_files(flow: _Settings) -> None:
    from gflow_cli.services.collections import delete_collection_service

    path = _mirrored(flow)
    await delete_collection_service(PROJECT, "World")
    assert path.exists()
    assert _flagged(flow.resolved_db_path()) == [MEDIA]


async def test_listing_notices_a_browser_deletion_and_reports_it(
    flow: _Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.services import collections as svc

    path = _mirrored(flow)

    async def _trashed(*_a: object) -> list[object]:
        return _frame(archived=True)

    monkeypatch.setattr(svc.flow_wire, "read_project_contents", _trashed)
    res = await svc.list_collections_service(PROJECT)
    assert [(e["media_id"], e["local_path"]) for e in res["out_of_sync"]] == [(MEDIA, str(path))]


async def test_a_browser_listing_notices_deletions_too(
    flow: _Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """macOS and proxies have no direct read; the headless one must reconcile as well."""
    from gflow_cli.api.transports import _collections_wire
    from gflow_cli.services import collections as svc

    _mirrored(flow)
    flow.wire_reads = False

    async def _exec(*_a: object, **_k: object) -> object:
        return _frame(archived=True)

    monkeypatch.setattr(_collections_wire, "page_exec_batchexecute", _exec)

    class _Client:
        def __init__(self, **_kw: object) -> None: ...

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_a: object) -> None: ...

        async def list_collections(
            self, project: str, *, frames: list[object] | None = None
        ) -> object:
            return await _collections_wire.page_list_collections(
                None,  # type: ignore[arg-type]
                project,
                frames=frames,
            )

    monkeypatch.setattr(svc, "FlowApiClient", _Client)
    res = await svc.list_collections_service(PROJECT)
    assert res["route"] == "ui"
    assert [e["media_id"] for e in res["out_of_sync"]] == [MEDIA]


# Each call under test is its own operation with one query; the test makes several.
@pytest.mark.sharpit(allow_n_plus_one=True)
async def test_trash_flags_and_restore_clears(
    flow: _Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.services import media_trash

    _mirrored(flow)

    async def _dispatch(*_a: object, archived: bool, **_kw: object) -> tuple[dict, None]:
        return {"archived": archived}, None

    monkeypatch.setattr(media_trash, "_dispatch_mutation", _dispatch)
    await media_trash.trash_media_service(MEDIA, profile=PROFILE, project_id=PROJECT)
    assert _flagged(flow.resolved_db_path()) == [MEDIA]
    await media_trash.restore_media_service(MEDIA, profile=PROFILE, project_id=PROJECT)
    assert _flagged(flow.resolved_db_path()) == []


class _ListingClient:
    def __init__(self, reply: object) -> None:
        self.reply = reply

    def fetch_project_listing(self, _project_id: str) -> object:
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.mark.parametrize(
    ("reply", "dry_run", "expected"),
    [
        (_frame(archived=True), False, [MEDIA]),
        (_frame(archived=True), True, []),
        (_frame(), False, []),
        ("gone", False, [MEDIA]),
    ],
)
def test_sync_reads_downloaded_projects_and_flags_deletions(
    tmp_path: Path, reply: object, dry_run: bool, expected: list[str]
) -> None:
    from gflow_cli.services.catalog_sync import ProjectGone, parse_project_contents, run_sync

    settings = _Settings(tmp_path)
    db = settings.resolved_db_path()
    _catalog(db, _file(tmp_path / "a.png"))
    with DataStore.open(db) as store:  # named, so only the download brings it into the sweep
        DataRepository(store).set_asset_display_name(PROFILE, MEDIA, "n", source="sync")
    with DataStore.open(db) as store:
        summary = run_sync(
            _ListingClient(ProjectGone(PROJECT) if reply == "gone" else reply),
            DataRepository(store),
            settings,
            profile_name=PROFILE,
            dry_run=dry_run,
            parse_listing=parse_project_contents,
        )
    assert summary.projects_visited == 1
    assert _flagged(db) == expected


def test_a_failed_sync_read_flags_nothing(tmp_path: Path) -> None:
    from gflow_cli.services.catalog_sync import run_sync

    settings = _Settings(tmp_path)
    db = settings.resolved_db_path()
    _catalog(db, _file(tmp_path / "a.png"))
    with DataStore.open(db) as store, pytest.raises(RuntimeError):
        run_sync(
            _ListingClient(RuntimeError("boom")),
            DataRepository(store),
            settings,
            profile_name=PROFILE,
        )
    assert _flagged(db) == []


def test_listings_show_the_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from gflow_cli.data.queries import get_prompt_history, list_images

    db = tmp_path / "db.sqlite"
    _catalog(db, _file(tmp_path / "a.png"))
    mirror.mark_out_of_sync(db, PROFILE, [MEDIA])
    for all_copies in (False, True):
        row = list_images(db_path=db, profile=None, limit=5, offset=0, all_copies=all_copies)[0]
        assert row.out_of_sync_at
    assert get_prompt_history(db_path=db, profile_name=PROFILE, media_id=MEDIA)["out_of_sync_at"]


@pytest.mark.parametrize("move_fails", [False, True])
async def test_reupload_into_a_collection_clears_the_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, move_fails: bool
) -> None:
    from gflow_cli import cli_image_upload as upload
    from gflow_cli.api.dto import AssetInfo

    settings = _Settings(tmp_path)
    path = _file(tmp_path / "a.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    _catalog(settings.resolved_db_path(), path)
    mirror.mark_out_of_sync(settings.resolved_db_path(), PROFILE, [MEDIA])
    new_media = "55555555-5555-4555-8555-555555555555"

    class _Client:
        def __init__(self, **_kw: object) -> None: ...

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_a: object) -> None: ...

    async def _upload(*_a: object) -> AssetInfo:
        return AssetInfo(
            name=new_media, project_id=PROJECT, workflow_id="", display_name="a", width=0, height=0
        )

    async def _move(*_a: object, **kw: object) -> dict[str, object]:
        assert isinstance(kw["client"], _Client)  # a second client would hit the profile lease
        if move_fails:
            raise RuntimeError("no move")
        return {"collection_id": COL, "collection_path": "World", "moved_count": 1}

    def _record(*_a: object) -> None:
        _catalog(settings.resolved_db_path(), path, media=new_media, workflow="")

    monkeypatch.setattr(upload, "get_settings", lambda: settings)
    monkeypatch.setattr(upload, "FlowApiClient", _Client)
    monkeypatch.setattr(upload, "_upload", _upload)
    monkeypatch.setattr(upload, "_record", _record)
    monkeypatch.setattr(upload, "move_to_collection_service", _move)
    monkeypatch.setattr(upload, "_visibility", lambda *_a: None)

    res = await upload._run_upload(
        profile_name=PROFILE,
        profile_dir=tmp_path,
        image_path=path,
        project_id=PROJECT,
        collection="World",
        quiet=True,
    )
    assert res["media_id"] == new_media
    assert ("collection_move_error" in res) is move_fails
    assert _flagged(settings.resolved_db_path()) == []


async def test_mcp_upload_refuses_a_non_image(tmp_path: Path) -> None:
    from gflow_cli.mcp.collection_tools import gflow_upload_image

    res = await gflow_upload_image(str(_file(tmp_path / "a.png", b"not an image")))
    assert res["error"]["title"] == "Invalid Image"


async def test_cli_generate_reports_the_mirrored_path(
    flow: _Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli import cli_collections
    from gflow_cli.services import collections as svc

    async def _move(*_a: object, adopt: object, **_kw: object) -> dict[str, object]:
        report = mirror.move_local_files(
            flow.resolved_db_path(),
            flow.output_dir,
            PROFILE,
            PROJECT,
            [WORKFLOW],
            ["World"],
            adopt=adopt,  # type: ignore[arg-type]
        )
        return {"collection_path": "World", "moved_count": 1, "local_files": report}

    monkeypatch.setattr(cli_collections, "move_to_collection_service", _move)
    assert svc
    old = _file(flow.output_dir / "images" / "d" / "a.png")
    _catalog(flow.resolved_db_path(), old)
    image = type("Img", (), {"workflow_id": WORKFLOW, "media_name": MEDIA})()
    saved = [old]
    await cli_collections.maybe_move_cli_images(
        PROJECT, [image], "World", PROFILE, saved_paths=saved
    )
    assert saved == [flow.output_dir / "World" / "a.png"]


@pytest.mark.parametrize("explicit", [False, True])
async def test_mcp_generate_reports_the_mirrored_path(
    flow: _Settings, monkeypatch: pytest.MonkeyPatch, explicit: bool
) -> None:
    from gflow_cli.mcp import image_tools
    from gflow_cli.services import collections as svc

    async def _move(*_a: object, adopt: list[Path], **_kw: object) -> dict[str, object]:
        report = mirror.move_local_files(
            flow.resolved_db_path(),
            flow.output_dir,
            PROFILE,
            PROJECT,
            [WORKFLOW],
            ["World"],
            adopt=adopt,
        )
        return {"collection_path": "World", "moved_count": 1, "local_files": report}

    monkeypatch.setattr(svc, "move_to_collection_service", _move)
    old = _file(flow.output_dir / "images" / "d" / "a.png")
    _catalog(flow.resolved_db_path(), old)
    result = {
        "status": "completed",
        "flow_project_id": PROJECT,
        "flow_workflow_id": WORKFLOW,
        "files": [str(old)],
    }
    await image_tools._maybe_move_to_collection(
        result,
        collection="World",
        project=PROJECT,
        profile=PROFILE,
        wait=True,
        explicit_output=explicit,
    )
    new = flow.output_dir / "World" / "a.png"
    assert result["files"] == [str(old if explicit else new)]
    assert new.exists() is not explicit


def test_cli_prints_local_moves_and_the_out_of_sync_table(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from gflow_cli import cli_collections

    cli_collections._result_notes({})
    cli_collections._result_notes(
        {"local_files": {"moved": [{"from": "a", "to": "b"}], "errors": ["c: busy"]}}
    )
    cli_collections._emit_list_result(
        {
            "project_id": PROJECT,
            "collections": [],
            "out_of_sync": [{"media_id": MEDIA, "local_path": "kept.png"}],
        },
        "table",
        False,
    )
    captured = capsys.readouterr()
    assert "a -> b" in captured.err and "c: busy" in captured.err
    assert "kept.png" in captured.out


@pytest.mark.parametrize("error", [None, "no move"])
def test_upload_report_names_the_collection_or_the_failure(
    capsys: pytest.CaptureFixture[str], error: str | None
) -> None:
    from gflow_cli import cli_image_upload as upload
    from gflow_cli.api.dto import AssetInfo, ProjectInfo

    asset = AssetInfo(
        name=MEDIA, project_id=PROJECT, workflow_id="", display_name="a", width=1, height=1
    )
    extra = (
        {"collection_move_error": error} if error else {"collection": {"collection_path": "World"}}
    )
    upload._report(asset, ProjectInfo(project_id=PROJECT, title="t"), extra, as_json=False)
    assert (error or "World") in capsys.readouterr().out


async def test_mcp_upload_runs_under_the_resolved_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from gflow_cli.mcp import collection_tools

    seen: dict[str, object] = {}

    async def _run(**kwargs: object) -> dict[str, object]:
        seen.update(kwargs)
        return {"status": "ok"}

    monkeypatch.setattr(collection_tools, "_run_upload", _run)
    monkeypatch.setattr(collection_tools, "_resolve_lock_profile", lambda _p: (PROFILE, None))
    image = _file(tmp_path / "a.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    res = await collection_tools.gflow_upload_image(str(image), project=PROJECT, collection="W")
    assert res["status"] == "ok"
    assert (seen["collection"], seen["quiet"], seen["project_id"]) == ("W", True, PROJECT)


async def test_mcp_upload_uses_the_pinned_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import click

    from gflow_cli.mcp import collection_tools

    seen: dict[str, object] = {}

    async def _run(**kwargs: object) -> dict[str, object]:
        seen.update(kwargs)
        return {"status": "ok"}

    def _foreign(*_a: object) -> str:
        raise click.UsageError("is a project of profile 'other'")

    monkeypatch.setattr(collection_tools, "_run_upload", _run)
    monkeypatch.setattr(collection_tools, "_resolve_lock_profile", lambda _p: (PROFILE, None))
    monkeypatch.setattr(collection_tools, "default_project", lambda *_a: PROJECT, raising=False)
    image = str(_file(tmp_path / "a.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 64))
    await collection_tools.gflow_upload_image(image)
    assert seen["project_id"] == PROJECT

    seen.clear()
    monkeypatch.setattr(collection_tools, "default_project", _foreign)
    res = await collection_tools.gflow_upload_image(image)
    assert "other" in str(res) and not seen


@pytest.mark.parametrize(
    "title", ["CON." + "é" * 57 + "xA", "CON.txt", "lpt1.png", "What?", ".x", "é" * 500, "a. "]
)
def test_a_safe_folder_name_stays_the_same_when_made_safe_again(title: str) -> None:
    once = mirror.safe_folder_name(title)
    assert mirror.safe_folder_name(once) == once


def _records(*specs: tuple[str, str, str | None]) -> list[object]:
    from gflow_cli.api.transports._collections_wire import CollectionRecord

    return [CollectionRecord(cid, title, parent, PROJECT, title) for cid, title, parent in specs]


@pytest.mark.parametrize(
    ("specs", "expected"),
    [
        # Two titles that sanitize alike: both were changed, so both take their id.
        ([("aaaa1111", "What?", None), ("bbbb2222", "What*", None)],
         {"aaaa1111": "What_~aaaa", "bbbb2222": "What_~bbbb"}),
        # The exact title keeps the plain folder.
        ([("aaaa1111", "What?", None), ("bbbb2222", "What_", None)],
         {"aaaa1111": "What_~aaaa", "bbbb2222": "What_"}),
        # Case only: macOS and Windows see one folder.
        ([("bbbb2222", "props", None), ("aaaa1111", "Props", None)],
         {"aaaa1111": "Props", "bbbb2222": "props~bbbb"}),
        # The same title twice.
        ([("bbbb2222", "Props", None), ("aaaa1111", "Props", None)],
         {"aaaa1111": "Props", "bbbb2222": "Props~bbbb"}),
        # A sibling already holds the suffixed name: the suffix grows.
        ([("aaaa1111", "Props", None), ("bbbb2222", "Props", None),
          ("cccc3333", "Props~BBBB", None)],
         {"aaaa1111": "Props", "bbbb2222": "Props~bbbb2222", "cccc3333": "Props~BBBB"}),
        # Every id suffix is some sibling's title: a counter settles it.
        ([("aaaa1111", "Props", None), ("bbbb2222-x", "Props", None),
          ("c1", "Props~bbbb", None), ("c2", "Props~bbbb2222", None),
          ("c3", "Props~bbbb2222-x", None)],
         {"bbbb2222-x": "Props~bbbb2222-x-2"}),
        # Ids that start alike still get different suffixes.
        ([("bbbb2222", "What*", None), ("bbbb1111", "What?", None)],
         {"bbbb1111": "What_~bbbb", "bbbb2222": "What_~bbbb2222"}),
        # Different parents do not clash.
        ([("aaaa1111", "A", None), ("bbbb2222", "A", "aaaa1111")],
         {"aaaa1111": "A", "bbbb2222": "A"}),
    ],
)  # fmt: skip
def test_clashing_sibling_titles_get_their_own_folders(
    specs: list[tuple[str, str, str | None]], expected: dict[str, str]
) -> None:
    from gflow_cli.services.collections import _folders

    cols = _records(*specs)
    for cid, folder in expected.items():
        assert _folders(cols, cid, "")[0][-1] == folder  # type: ignore[arg-type]


def test_a_folder_that_differs_from_its_title_is_noted() -> None:
    from gflow_cli.services.collections import _folders

    cols = _records(("aaaa1111", "World", None), ("bbbb2222", "Act 1: Intro", "aaaa1111"))
    folders, notes = _folders(cols, "bbbb2222", "")  # type: ignore[arg-type]
    assert folders == ["World", "Act 1_ Intro"]
    assert notes == ["Collection 'Act 1: Intro' is saved in folder 'Act 1_ Intro'."]


async def test_moving_into_a_clashing_collection_uses_its_own_folder_and_says_so(
    flow: _Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from gflow_cli import cli_collections
    from gflow_cli.services import collections as svc

    async def _clash(*_a: object) -> list[object]:
        frame = _frame()
        frame[0] = [  # type: ignore[index]
            [COL, None, ["What?", None, None, [1]], PROJECT],
            [SUB, None, ["What*", None, None, [1]], PROJECT],
        ]
        return frame

    async def _move(_dir: object, ids: list[str], _p: str, _c: str) -> list[dict[str, str]]:
        return [{"item_id": i} for i in ids]

    monkeypatch.setattr(svc.flow_wire, "read_project_contents", _clash)
    monkeypatch.setattr(svc.flow_wire, "direct_move_to_collection", _move)
    _mirrored(flow)
    res = await svc.move_to_collection_service(PROJECT, [WORKFLOW], collection=COL)
    folder = f"What_~{COL[:4]}"
    assert (flow.output_dir / folder / "a.png").exists()
    cli_collections._result_notes(res)
    assert f"saved in folder '{folder}'" in capsys.readouterr().err


async def test_a_fresh_upload_is_moved_by_its_item_id(
    flow: _Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An upload is catalogued without a workflow id, the only id Flow moves by, and Flow
    lists it late: sending the media id was refused as not found (live e2e 2026-12-28)."""
    from gflow_cli.services import collections as svc

    _catalog(flow.resolved_db_path(), _file(flow.output_dir / "up.png"), workflow="")
    reads: list[None] = []
    sent: list[str] = []

    async def _read(*_a: object) -> list[object]:
        reads.append(None)
        return _frame(items=len(reads) > 2)

    async def _move(_dir: object, ids: list[str], *_a: object) -> list[dict[str, str]]:
        sent.extend(ids)
        return [{"item_id": i} for i in ids]

    monkeypatch.setattr(svc, "_SETTLE_SECONDS", 5)
    monkeypatch.setattr(svc.flow_wire, "read_project_contents", _read)
    monkeypatch.setattr(svc.flow_wire, "direct_move_to_collection", _move)

    await svc.move_to_collection_service(PROJECT, [MEDIA], "World/Props")
    assert sent == [WORKFLOW]

    # An id nothing knows is sent as given, without waiting for a listing.
    reads.clear()
    monkeypatch.setattr(svc, "_settled", _never_settles)
    await svc.move_to_collection_service(PROJECT, [COL], "World/Props")
    assert len(reads) == 1


async def _never_settles(*_a: object, **_kw: object) -> bool:
    return False


@pytest.mark.sharpit(allow_n_plus_one=True)  # re-reads the file after each listing
def test_a_character_image_missing_from_the_listing_is_not_called_gone(tmp_path: Path) -> None:
    """Flow's listing leaves out some character images that still exist."""
    from gflow_cli.data.models import OperationAssetRole, OperationKind, OperationRecord

    db = tmp_path / "g.db"
    _catalog(db, _file(tmp_path / "a.png"))

    def absent() -> str | None:
        mirror.apply_listing(db, PROFILE, PROJECT, present=["other"], archived=[], complete=True)
        with DataStore.open(db) as store:
            return DataRepository(store).current_files(PROFILE)[0].out_of_sync_at

    with DataStore.open(db) as store:
        repo = DataRepository(store)
        repo.insert_operation(
            OperationRecord.minimal(
                id="op",
                profile_name=PROFILE,
                flow_project_id=PROJECT,
                mode=OperationKind.CHARACTER,
            )
        )
        asset = repo.current_files(PROFILE)[0].asset_id
        repo.link_operation_asset("op", asset, OperationAssetRole.OUTPUT, 0)
    assert absent() is None

    with DataStore.open(db) as store, store.transaction():
        store.conn.execute("UPDATE operations SET mode = 't2i'")
    assert absent()
