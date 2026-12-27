"""Catalog-side behaviour of `gflow data download` (#865, #871).

The browser half is covered by `tests/api/transports/test_migrated_recover.py` and
proved live by `tests/e2e/test_data_download_e2e.py`. What is tested here is the join:
which catalog row a media id resolves to, how ambiguity and absence are reported, and
that a recovered file is recorded so `data list` stops saying `copy_count: 0`.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore
from gflow_cli.errors import (
    AuthExpiredError,
    AuthMissingError,
    ConfigurationError,
    DataStoreError,
    WireFormatError,
)
from gflow_cli.services.media_recovery import (
    DownloadedMedia,
    check_media,
    download_media,
    record_local_file,
    resolve_asset,
)
from tests.fixtures.seeded_catalog import build_seeded_catalog

_ROUTE = "test.route"
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 60


@pytest.fixture
def catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / "catalog.db"
    store, _ = build_seeded_catalog(db)
    store.close()
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(db))
    from gflow_cli.config import reset_settings

    reset_settings()
    return db


class TestResolveAsset:
    def test_finds_a_media_id_across_all_profiles(self, catalog: Path) -> None:
        asset = resolve_asset("vid-media-alice-0", profile=None, route=_ROUTE)

        assert asset.profile_name == "alice"
        assert asset.flow_project_id == "flow-proj-alice-000"

    def test_finds_a_media_id_within_one_profile(self, catalog: Path) -> None:
        asset = resolve_asset("vid-media-alice-0", profile="alice", route=_ROUTE)

        assert asset.flow_media_id == "vid-media-alice-0"

    def test_reports_an_unknown_media_id(self, catalog: Path) -> None:
        with pytest.raises(DataStoreError, match="No local media record found"):
            resolve_asset("nope", profile=None, route=_ROUTE)

    def test_reports_an_unknown_media_id_within_a_profile(self, catalog: Path) -> None:
        """The scoped miss names the profile, so the fix is obvious from the message."""
        with pytest.raises(DataStoreError, match="profile='alice'"):
            resolve_asset("vid-media-bob-0", profile="alice", route=_ROUTE)

    def test_refuses_to_guess_between_profiles(self, catalog: Path) -> None:
        """Same media id under two profiles: name both rather than pick one."""
        with DataStore.open(catalog) as store:
            repo = DataRepository(store)
            row = repo.get_asset_by_flow_media_id("alice", "vid-media-alice-0")
            assert row is not None
            store.conn.execute(
                "INSERT INTO assets (id, profile_name, flow_project_id, flow_media_id, kind,"
                " status, created_at)"
                " VALUES (?, 'bob', 'flow-proj-bob-000', ?, 'video', 'completed', ?)",
                ("dup-asset-id", "vid-media-alice-0", "2026-09-17T00:00:00Z"),
            )
            store.conn.commit()

        with pytest.raises(DataStoreError, match="multiple profiles") as exc:
            resolve_asset("vid-media-alice-0", profile=None, route=_ROUTE)
        assert "alice" in str(exc.value)
        assert "bob" in str(exc.value)


class TestRecordLocalFile:
    def test_writes_a_row_with_size_and_checksum(self, catalog: Path, tmp_path: Path) -> None:
        asset = resolve_asset("vid-media-alice-0", profile="alice", route=_ROUTE)
        written = tmp_path / "clip.mp4"
        written.write_bytes(MP4)

        record_local_file(asset, written, len(MP4))

        with DataStore.open(catalog) as store:
            after = DataRepository(store).get_asset_by_flow_media_id("alice", "vid-media-alice-0")
        assert after is not None
        row = next(f for f in after.local_files if f.path == written)
        assert row.bytes == len(MP4)
        assert row.media_type == "video/mp4"
        # A real checksum, so `verified_local_path` can later tell this file from a
        # replaced one — a stubbed hash would silently defeat that check.
        assert row.sha256 == hashlib.sha256(MP4).hexdigest()

    def test_is_idempotent_for_the_same_path(self, catalog: Path, tmp_path: Path) -> None:
        """Re-running a recovery must not accumulate duplicate rows for one file."""
        asset = resolve_asset("vid-media-alice-0", profile="alice", route=_ROUTE)
        written = tmp_path / "clip.mp4"
        written.write_bytes(MP4)

        record_local_file(asset, written, len(MP4))
        record_local_file(asset, written, len(MP4))

        with DataStore.open(catalog) as store:
            after = DataRepository(store).get_asset_by_flow_media_id("alice", "vid-media-alice-0")
        assert after is not None
        assert [f.path for f in after.local_files].count(written) == 1

    def test_same_hash_paths_remain_active(self, catalog: Path, tmp_path: Path) -> None:
        asset = resolve_asset("vid-media-alice-0", profile="alice", route=_ROUTE)
        paths = [tmp_path / "original.mp4", tmp_path / "copy.mp4"]
        for path in paths:
            path.write_bytes(MP4)
            record_local_file(asset, path, len(MP4))
        with DataStore.open(catalog) as store:
            after = DataRepository(store).get_asset_by_flow_media_id("alice", "vid-media-alice-0")
        assert after is not None
        assert {f.path for f in after.local_files} == set(paths)

    def test_new_path_supersedes_earlier_local_file_rows(
        self, catalog: Path, tmp_path: Path
    ) -> None:
        """#2060: recovering a newer clip path supersedes earlier local_files rows."""
        asset = resolve_asset("vid-media-alice-0", profile="alice", route=_ROUTE)
        first = tmp_path / "vid-media-alice-0.mp4"
        first.write_bytes(MP4)
        record_local_file(asset, first, len(MP4))

        newer_bytes = MP4 + b"-edited"
        second = tmp_path / "vid-media-alice-0_wf2.mp4"
        second.write_bytes(newer_bytes)
        record_local_file(asset, second, len(newer_bytes))

        with DataStore.open(catalog) as store:
            after = DataRepository(store).get_asset_by_flow_media_id("alice", "vid-media-alice-0")
            rows = store.conn.execute(
                "SELECT path, superseded_at FROM local_files WHERE asset_id = ? ORDER BY path",
                (asset.id,),
            ).fetchall()
        assert after is not None
        assert [f.path for f in after.local_files] == [second]
        by_path = {Path(r["path"]): r["superseded_at"] for r in rows}
        assert by_path[first] is not None
        assert by_path[second] is None


class TestSettleOnRecovery:
    # Every non-terminal status the recorder writes: a timed-out variant is PENDING (#2034).
    @pytest.mark.parametrize(
        "status", ["pending", "MEDIA_GENERATION_STATUS_PENDING", "MEDIA_GENERATION_STATUS_ACTIVE"]
    )
    def test_an_unfinished_asset_is_settled_2034(
        self, catalog: Path, tmp_path: Path, status: str
    ) -> None:
        media_id = "vid-media-alice-0"
        _set_asset_status(catalog, status, media_id)
        _set_operation_status(catalog, "started")
        clip = tmp_path / "clip.mp4"
        clip.write_bytes(MP4)

        record_local_file(resolve_asset(media_id, profile="alice", route=_ROUTE), clip, len(MP4))

        with DataStore.open(catalog) as store:
            repo = DataRepository(store)
            asset = repo.get_asset_by_flow_media_id("alice", media_id)
            operation = repo.get_operation_for_output_asset("alice", media_id, None)
        assert asset is not None
        assert asset.status == "MEDIA_GENERATION_STATUS_SUCCESSFUL"
        assert operation is not None
        assert operation.status.value == "succeeded"

    @pytest.mark.asyncio
    async def test_a_killed_edit_is_not_settled_when_flow_serves_an_older_version_2066(
        self, catalog: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#2066: a killed uncatalogued edit stays STARTED when Flow serves the source."""
        from gflow_cli.api.transports.migrated_recover import RecoveredClip
        from gflow_cli.api.video import EditVideoRequest, VideoStarted
        from gflow_cli.data.recorder import OperationRecorder

        media_id = "00000000-0000-0000-0000-000000000001"
        with DataStore.open(catalog) as store:
            recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
            recorder.record_started_video(
                profile_name="alice",
                profile_dir=tmp_path / "profile_alice",
                request=EditVideoRequest(prompt="sunny sky", source_media_id=media_id),
                started=VideoStarted(
                    media_id=media_id,
                    project_id="flow-proj-alice-000",
                    flow_operation_id="wf-edit-new",
                    workflow_id="wf-edit-new",
                ),
            )

        written = tmp_path / "out" / f"{media_id}.mp4"
        written.parent.mkdir(parents=True)
        written.write_bytes(MP4)

        async def _serve_source(_page: Any, **kwargs: Any) -> RecoveredClip:
            return RecoveredClip(
                media_id=kwargs["media_id"],
                workflow_id="wf-source-old",
                path=written,
                bytes=len(MP4),
            )

        monkeypatch.setattr("gflow_cli.services.media_recovery._session_dir", lambda _n: tmp_path)
        monkeypatch.setattr("gflow_cli.api.client.FlowApiClient", _Client)
        monkeypatch.setattr("gflow_cli.api.transports.migrated_recover.recover_clip", _serve_source)

        await download_media(media_id=media_id, profile="alice", out_dir=tmp_path / "out")

        with DataStore.open(catalog) as store:
            repo = DataRepository(store)
            after = repo.get_asset_by_flow_media_id("alice", media_id)
            operation = repo.get_operation_for_output_asset("alice", media_id, None)
        assert after is not None
        assert written in [f.path for f in after.local_files]
        assert operation is not None
        assert operation.status.value == "started"
        assert operation.completed_at is None

    @pytest.mark.asyncio
    async def test_a_killed_edit_is_settled_when_flow_serves_its_version_2066(
        self, catalog: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#2066: when Flow serves the edit's own workflow version, the STARTED edit settles."""
        from gflow_cli.api.transports.migrated_recover import RecoveredClip
        from gflow_cli.api.video import EditVideoRequest, VideoStarted
        from gflow_cli.data.recorder import OperationRecorder

        media_id = "00000000-0000-0000-0000-000000000002"
        with DataStore.open(catalog) as store:
            recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
            recorder.record_started_video(
                profile_name="alice",
                profile_dir=tmp_path / "profile_alice",
                request=EditVideoRequest(prompt="sunny sky", source_media_id=media_id),
                started=VideoStarted(
                    media_id=media_id,
                    project_id="flow-proj-alice-000",
                    flow_operation_id="wf-edit-done",
                    workflow_id="wf-edit-done",
                ),
            )

        written = tmp_path / "out" / f"{media_id}.mp4"
        written.parent.mkdir(parents=True)
        written.write_bytes(MP4)

        async def _serve_edit(_page: Any, **kwargs: Any) -> RecoveredClip:
            return RecoveredClip(
                media_id=kwargs["media_id"],
                workflow_id="wf-edit-done",
                path=written,
                bytes=len(MP4),
            )

        monkeypatch.setattr("gflow_cli.services.media_recovery._session_dir", lambda _n: tmp_path)
        monkeypatch.setattr("gflow_cli.api.client.FlowApiClient", _Client)
        monkeypatch.setattr("gflow_cli.api.transports.migrated_recover.recover_clip", _serve_edit)

        await download_media(media_id=media_id, profile="alice", out_dir=tmp_path / "out")

        with DataStore.open(catalog) as store:
            operation = DataRepository(store).get_operation_for_output_asset(
                "alice", media_id, None
            )
        assert operation is not None
        assert operation.status.value == "succeeded"
        assert operation.completed_at is not None

    def test_an_edit_without_a_matching_version_stays_started_2066(
        self, catalog: Path, tmp_path: Path
    ) -> None:
        """#2066: without a served workflow matching the edit, record_local_file does not settle."""
        from gflow_cli.api.video import EditVideoRequest, VideoStarted
        from gflow_cli.data.recorder import OperationRecorder

        media_id = "00000000-0000-0000-0000-000000000003"
        with DataStore.open(catalog) as store:
            recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
            recorder.record_started_video(
                profile_name="alice",
                profile_dir=tmp_path / "profile_alice",
                request=EditVideoRequest(prompt="sunny sky", source_media_id=media_id),
                started=VideoStarted(
                    media_id=media_id,
                    project_id="flow-proj-alice-000",
                    flow_operation_id="wf-edit-1",
                    workflow_id="wf-edit-1",
                ),
            )
        clip = tmp_path / "clip.mp4"
        clip.write_bytes(MP4)

        record_local_file(resolve_asset(media_id, profile="alice", route=_ROUTE), clip, len(MP4))

        with DataStore.open(catalog) as store:
            operation = DataRepository(store).get_operation_for_output_asset(
                "alice", media_id, None
            )
        assert operation is not None
        assert operation.status.value == "started"

    @pytest.mark.asyncio
    async def test_a_killed_t2v_still_settles_when_flow_serves_an_edited_workflow_2066(
        self, catalog: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#2066: the version check applies to edits only; a t2v at w1 settles if Flow serves w2."""
        from gflow_cli.api.transports.migrated_recover import RecoveredClip
        from gflow_cli.api.video import Aspect, GenerateVideoRequest, Mode, VideoStarted
        from gflow_cli.data.recorder import OperationRecorder

        media_id = "00000000-0000-0000-0000-000000000004"
        with DataStore.open(catalog) as store:
            recorder = OperationRecorder(DataRepository(store), prompt_mode="store")
            recorder.record_started_video(
                profile_name="alice",
                profile_dir=tmp_path / "profile_alice",
                request=GenerateVideoRequest(
                    prompt="ocean", mode=Mode.T2V, aspect=Aspect.LANDSCAPE
                ),
                started=VideoStarted(
                    media_id=media_id,
                    project_id="flow-proj-alice-000",
                    flow_operation_id="w1",
                    workflow_id="w1",
                ),
            )

        written = tmp_path / "out" / f"{media_id}.mp4"
        written.parent.mkdir(parents=True)
        written.write_bytes(MP4)

        async def _serve_edited(_page: Any, **kwargs: Any) -> RecoveredClip:
            return RecoveredClip(
                media_id=kwargs["media_id"],
                workflow_id="w2",
                path=written,
                bytes=len(MP4),
            )

        monkeypatch.setattr("gflow_cli.services.media_recovery._session_dir", lambda _n: tmp_path)
        monkeypatch.setattr("gflow_cli.api.client.FlowApiClient", _Client)
        monkeypatch.setattr("gflow_cli.api.transports.migrated_recover.recover_clip", _serve_edited)

        await download_media(media_id=media_id, profile="alice", out_dir=tmp_path / "out")

        with DataStore.open(catalog) as store:
            operation = DataRepository(store).get_operation_for_output_asset(
                "alice", media_id, None
            )
        assert operation is not None
        assert operation.status.value == "succeeded"
        assert operation.completed_at is not None


class TestDownloadMedia:
    @pytest.mark.asyncio
    async def test_refuses_a_row_with_no_project_id(
        self, catalog: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without a project id the clip route cannot be built — fail before the browser."""
        with DataStore.open(catalog) as store:
            store.conn.execute(
                "UPDATE assets SET flow_project_id = NULL WHERE flow_media_id = ?",
                ("vid-media-alice-0",),
            )
            store.conn.commit()

        def _boom(*_a: Any, **_k: Any) -> None:  # pragma: no cover - must not run
            raise AssertionError("a browser was launched for an unroutable row")

        monkeypatch.setattr("gflow_cli.services.media_recovery._session_dir", _boom)

        with pytest.raises(DataStoreError, match="no project id"):
            await download_media(media_id="vid-media-alice-0", profile="alice", out_dir=None)

    @pytest.mark.asyncio
    async def test_refuses_an_image_before_launching_a_browser(
        self, catalog: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#877: recovery is video-only, and the refusal has to be immediate.

        The signed URL comes from the ``as29s`` record a clip route emits; an image's
        route never emits one, so the old code accepted the id, opened Chrome, waited
        45 s and then blamed the project, the trash and the user's prompt — three
        guesses, all false, for a condition the catalog row states outright.
        """

        def _boom(*_a: Any, **_k: Any) -> None:  # pragma: no cover - must not run
            raise AssertionError("a browser was launched for an image media id")

        monkeypatch.setattr("gflow_cli.services.media_recovery._session_dir", _boom)

        with pytest.raises(ConfigurationError, match="video") as excinfo:
            await download_media(media_id="img-media-alice-0-0", profile="alice", out_dir=None)

        detail = str(excinfo.value)
        assert "877" in detail, detail
        # Never repeat the old guesses: the row says it is an image.
        assert "trash" not in detail.lower(), detail

        # The REMEDIATION, not just the detail. A live run caught this: the first
        # version of the fix left ConfigurationError's class default in place, so the
        # message said "check that the transport name is registered via
        # make_transport()" — one misleading hint swapped for another, with every
        # test still green because they only read the detail.
        hint = excinfo.value.remediation_hint
        assert "make_transport" not in hint, hint
        assert "transport" not in hint.lower(), hint
        assert "image" in hint.lower(), hint

    @pytest.mark.asyncio
    async def test_the_mcp_twin_refuses_an_image_too(
        self, catalog: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The MCP tool is a separate surface, so it gets its own assertion.

        It shares the service, and the service was never the risk — the adapter is.
        Here the adapter deliberately does NOT re-raise: `_guarded` funnels a
        `GFlowError` into a problem-details envelope. So the thing to pin is that the
        reason survives that conversion — an agent that got a generic failure would
        retry a media id that can never work.
        """
        from gflow_cli.mcp import tools as mcp_tools

        def _boom(*_a: Any, **_k: Any) -> None:  # pragma: no cover - must not run
            raise AssertionError("the MCP twin launched a browser for an image")

        monkeypatch.setattr("gflow_cli.services.media_recovery._session_dir", _boom)

        result = await mcp_tools.gflow_download_media(
            media_id="img-media-alice-0-0", profile="alice"
        )

        assert result["status"] == "error", result
        blob = str(result)
        assert "video only" in blob, blob
        assert "877" in blob, blob
        # Not the masked generic envelope — that would lose the reason entirely.
        assert "unexpected" not in blob.lower(), blob

    @pytest.mark.asyncio
    async def test_reports_the_written_file_and_records_it(
        self, catalog: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The whole join, with the browser half stubbed at the transport boundary."""
        from gflow_cli.api.transports.migrated_recover import RecoveredClip

        written = tmp_path / "out" / "vid-media-alice-0.mp4"
        written.parent.mkdir(parents=True)
        written.write_bytes(MP4)

        # Model the orphan state: Flow finished, but persistence stopped after STARTED.
        with DataStore.open(catalog) as store:
            store.conn.execute(
                "UPDATE assets SET status = 'pending' WHERE flow_media_id = ?",
                ("vid-media-alice-0",),
            )
            store.conn.execute(
                "UPDATE operations SET status = 'started', completed_at = NULL "
                "WHERE id = (SELECT oa.operation_id FROM operation_assets oa "
                "JOIN assets a ON a.id = oa.asset_id WHERE a.flow_media_id = ?)",
                ("vid-media-alice-0",),
            )
            store.conn.commit()

        class _Client:
            page = object()

            async def __aenter__(self) -> _Client:
                return self

            async def __aexit__(self, *_: object) -> None:
                return None

        async def _fake_recover(_page: Any, **kwargs: Any) -> RecoveredClip:
            assert kwargs["project_id"] == "flow-proj-alice-000"
            assert kwargs["out_dir"] == tmp_path / "out"
            return RecoveredClip(
                media_id=kwargs["media_id"],
                workflow_id="wf-1",
                path=written,
                bytes=len(MP4),
            )

        monkeypatch.setattr("gflow_cli.services.media_recovery._session_dir", lambda _n: tmp_path)
        monkeypatch.setattr("gflow_cli.api.client.FlowApiClient", lambda **_k: _Client())
        monkeypatch.setattr("gflow_cli.api.transports.migrated_recover.recover_clip", _fake_recover)

        result = await download_media(
            media_id="vid-media-alice-0", profile="alice", out_dir=tmp_path / "out"
        )

        assert isinstance(result, DownloadedMedia)
        assert result.workflow_id == "wf-1"
        assert result.profile_name == "alice"
        assert result.project_id == "flow-proj-alice-000"
        assert result.bytes == len(MP4)

        # The catalog write is the half that stops `data list` reporting copy_count: 0.
        with DataStore.open(catalog) as store:
            repo = DataRepository(store)
            after = repo.get_asset_by_flow_media_id("alice", "vid-media-alice-0")
            operation = repo.get_operation_for_output_asset("alice", "vid-media-alice-0", None)
        assert after is not None
        assert written in [f.path for f in after.local_files]
        assert after.status == "MEDIA_GENERATION_STATUS_SUCCESSFUL"
        assert operation is not None
        assert operation.status.value == "succeeded"
        assert operation.completed_at is not None

    @pytest.mark.asyncio
    async def test_a_failed_download_is_an_uncharged_retry_1810(
        self, catalog: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The byte check shared with billed fetches says ``maybe`` / ``reconcile``; here it
        fails a free recovery of a clip already billed, so nothing new is charged."""
        from gflow_cli.api.transports.migrated_recover import (
            _verify,  # pyright: ignore[reportPrivateUsage]
        )

        async def _not_an_mp4(_page: Any, **kwargs: Any) -> None:
            _verify(b"<!DOCTYPE html>", expected=None, media_id=kwargs["media_id"])

        monkeypatch.setattr("gflow_cli.services.media_recovery._session_dir", lambda _n: tmp_path)
        monkeypatch.setattr("gflow_cli.api.client.FlowApiClient", _Client)
        monkeypatch.setattr("gflow_cli.api.transports.migrated_recover.recover_clip", _not_an_mp4)

        with DataStore.open(catalog) as store:
            before = DataRepository(store).get_asset_by_flow_media_id("alice", "vid-media-alice-0")
        assert before is not None

        with pytest.raises(WireFormatError) as exc:
            await download_media(media_id="vid-media-alice-0", profile="alice", out_dir=None)

        problem = exc.value.to_problem_details()
        assert (problem["charged"], problem["next_action"]) == ("no", "retry")
        assert "simpler prompt" not in problem.get("remediation_hint", "")
        with DataStore.open(catalog) as store:
            after = DataRepository(store).get_asset_by_flow_media_id("alice", "vid-media-alice-0")
        assert after is not None
        assert (after.status, after.local_files) == (before.status, before.local_files)


class _Client:
    """Stands in for ``FlowApiClient``: the page is never touched by the stubs."""

    page = object()
    opened = 0

    def __init__(self, **_kw: Any) -> None:
        _Client.opened += 1

    async def __aenter__(self) -> _Client:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None


def _flow_record(status: int, *, error: tuple[int, str] | None = None) -> Any:
    from gflow_cli.api.transports.batchexecute import GenerationRecord

    return GenerationRecord(
        workflow_id="wf-1",
        project_id="flow-proj-alice-000",
        media_id="vid-media-alice-0",
        status=status,
        error_code=error[0] if error else None,
        error_message=error[1] if error else None,
    )


@pytest.fixture
def flow_answers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[Any]:
    """Stub the browser half: ``read_clip_record`` answers with the first queued value."""
    answers: list[Any] = []

    async def _read(_page: Any, **kwargs: Any) -> Any:
        assert kwargs["project_id"] == "flow-proj-alice-000"
        answer = answers.pop(0)
        if callable(answer):
            answer = answer()
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def _never(*_a: Any, **_k: Any) -> None:  # pragma: no cover - must not run
        raise AssertionError("the check downloaded the clip")

    _Client.opened = 0
    monkeypatch.setattr("gflow_cli.services.media_recovery._session_dir", lambda _n: tmp_path)
    monkeypatch.setattr("gflow_cli.api.client.FlowApiClient", _Client)
    monkeypatch.setattr("gflow_cli.api.transports.migrated_recover.read_clip_record", _read)
    monkeypatch.setattr("gflow_cli.api.transports.migrated_recover.recover_clip", _never)
    monkeypatch.setattr("gflow_cli.api.transports.migrated_recover._fetch_verified", _never)
    return answers


def _set_asset_status(catalog: Path, status: str, media_id: str = "vid-media-alice-0") -> None:
    with DataStore.open(catalog) as store:
        store.conn.execute(
            "UPDATE assets SET status = ? WHERE flow_media_id = ?", (status, media_id)
        )
        store.conn.commit()


def _set_operation_status(catalog: Path, status: str) -> None:
    with DataStore.open(catalog) as store:
        store.conn.execute(
            "UPDATE operations SET status = ? WHERE id IN ("
            " SELECT oa.operation_id FROM operation_assets oa"
            " JOIN assets a ON a.id = oa.asset_id WHERE a.flow_media_id = ?)",
            (status, "vid-media-alice-0"),
        )
        store.conn.commit()


class TestCheckMedia:
    """#897: `--check` answers from Flow's own `as29s` record, the download's oracle."""

    @pytest.mark.parametrize(
        ("record", "state"),
        [
            (3, "generated"),
            (2, "still_running"),
            (6, "still_running"),
            (None, "not_found_on_flow"),
        ],
    )
    @pytest.mark.asyncio
    async def test_the_state_is_flows_record_not_the_catalog_897(
        self, catalog: Path, flow_answers: list[Any], record: int | None, state: str
    ) -> None:
        """Finding 1: the catalog row says `ready`; only Flow's record decides the state."""
        flow_answers.append(None if record is None else _flow_record(record))

        result = await check_media(media_id="vid-media-alice-0", profile=None)

        assert result.state == state
        assert result.flow_status == record
        assert result.profile_name == "alice"
        assert result.project_id == "flow-proj-alice-000"
        assert _Client.opened == 1

    @pytest.mark.asyncio
    async def test_a_failed_record_reports_flows_failure_message_897(
        self, catalog: Path, flow_answers: list[Any]
    ) -> None:
        flow_answers.append(_flow_record(4, error=(13, "Generation job failed")))

        result = await check_media(media_id="vid-media-alice-0", profile="alice")

        assert result.state == "failed"
        assert result.failure_message == (
            "Flow failed the generation (code 13): Generation job failed"
        )
        assert result.as_dict()["failure_message"] == result.failure_message

    @pytest.mark.asyncio
    async def test_a_pending_row_whose_operation_failed_is_not_still_running_897(
        self, catalog: Path, flow_answers: list[Any]
    ) -> None:
        """Finding 2: a failure marks the OPERATION failed and leaves the asset pending."""
        _set_asset_status(catalog, "pending")
        _set_operation_status(catalog, "failed")
        flow_answers.append(None)

        result = await check_media(media_id="vid-media-alice-0", profile="alice")

        assert result.local_state == "failed"
        assert result.catalog_status == "pending"

    @pytest.mark.parametrize("has_local_file", [False, True])
    @pytest.mark.asyncio
    async def test_successful_clip_wins_over_failed_download_operation_896(
        self,
        catalog: Path,
        flow_answers: list[Any],
        tmp_path: Path,
        has_local_file: bool,
    ) -> None:
        _set_asset_status(catalog, "MEDIA_GENERATION_STATUS_SUCCESSFUL")
        _set_operation_status(catalog, "failed")
        if has_local_file:
            asset = resolve_asset("vid-media-alice-0", profile="alice", route=_ROUTE)
            written = tmp_path / "recovered.mp4"
            written.write_bytes(MP4)
            record_local_file(asset, written, len(MP4))
        flow_answers.append(_flow_record(3))

        result = await check_media(media_id="vid-media-alice-0", profile="alice")

        assert result.local_state == ("stored" if has_local_file else "generated_not_stored")

    @pytest.mark.asyncio
    async def test_a_file_recorded_during_the_flow_read_is_reported_897(
        self, catalog: Path, flow_answers: list[Any], tmp_path: Path
    ) -> None:
        def _recovered_meanwhile() -> Any:
            asset = resolve_asset("vid-media-alice-0", profile="alice", route=_ROUTE)
            written = tmp_path / "meanwhile.mp4"
            written.write_bytes(MP4)
            record_local_file(asset, written, len(MP4))
            return _flow_record(3)

        flow_answers.append(_recovered_meanwhile)

        result = await check_media(media_id="vid-media-alice-0", profile="alice")

        assert result.local_state == "stored"
        assert str(tmp_path / "meanwhile.mp4") in result.local_files

    @pytest.mark.parametrize("call", ["check", "download"])
    @pytest.mark.asyncio
    async def test_a_profile_without_a_session_is_a_typed_error_not_an_exit_897(
        self, catalog: Path, monkeypatch: pytest.MonkeyPatch, call: str
    ) -> None:
        """`sys.exit` is not an `Exception`: under MCP it escapes the error funnel."""
        monkeypatch.setattr("gflow_cli.api.client.FlowApiClient", _Client)
        _Client.opened = 0

        with pytest.raises(AuthMissingError, match="No session for profile 'alice'"):
            if call == "check":
                await check_media(media_id="vid-media-alice-0", profile="alice")
            else:
                await download_media(media_id="vid-media-alice-0", profile="alice", out_dir=None)

        assert _Client.opened == 0

    @pytest.mark.asyncio
    async def test_unknown_flow_status_is_not_reported_as_failed_897(
        self, catalog: Path, flow_answers: list[Any]
    ) -> None:
        flow_answers.append(_flow_record(None))

        result = await check_media(media_id="vid-media-alice-0", profile="alice")

        assert result.state == "unknown"
        assert result.failure_message is None

    @pytest.mark.asyncio
    async def test_an_unreadable_flow_reply_is_not_reported_as_not_found_1484(
        self, catalog: Path, flow_answers: list[Any]
    ) -> None:
        flow_answers.append(
            WireFormatError(
                detail="unreadable status reply after 3 loads",
                remediation_hint="If playable, re-run once.",
                route="batchexecute:as29s",
            )
        )

        with pytest.raises(WireFormatError, match="unreadable status reply") as exc:
            await check_media(media_id="vid-media-alice-0", profile="alice")

        assert "re-run once" in (exc.value.remediation_hint or "")
        # #1810: the check is a free read, so its failure is an uncharged retry.
        problem = exc.value.to_problem_details()
        assert (problem["charged"], problem["next_action"]) == ("no", "retry")

    @pytest.mark.asyncio
    async def test_a_signed_out_check_keeps_reauth_and_reads_uncharged_1810(
        self, catalog: Path, flow_answers: list[Any]
    ) -> None:
        flow_answers.append(AuthExpiredError(detail="signed out"))

        with pytest.raises(AuthExpiredError) as exc:
            await check_media(media_id="vid-media-alice-0", profile="alice")

        problem = exc.value.to_problem_details()
        assert (problem["charged"], problem["next_action"]) == ("no", "reauth")

    @pytest.mark.parametrize("raw", ["pending", "MEDIA_GENERATION_STATUS_ACTIVE"])
    @pytest.mark.asyncio
    async def test_an_unfinished_row_is_pending_locally_not_running_897(
        self, catalog: Path, flow_answers: list[Any], raw: str
    ) -> None:
        """The catalog saw the start and never the end; that is all it can say."""
        _set_asset_status(catalog, raw)
        _set_operation_status(catalog, "started")
        flow_answers.append(_flow_record(2))

        result = await check_media(media_id="vid-media-alice-0", profile="alice")

        assert result.local_state == "pending"
        assert result.state == "still_running"

    @pytest.mark.asyncio
    async def test_stored_requires_the_file_to_exist_on_disk_897(
        self, catalog: Path, flow_answers: list[Any]
    ) -> None:
        """Finding 3: the #896 orphan has a successful row and no file on disk."""
        _set_asset_status(catalog, "MEDIA_GENERATION_STATUS_SUCCESSFUL")
        flow_answers.append(_flow_record(3))

        result = await check_media(media_id="vid-media-alice-0", profile="alice")

        # The seeded row names /tmp/gflow/.../video_0.mp4, which does not exist.
        assert result.local_state == "generated_not_stored"
        assert result.local_files == ()

    @pytest.mark.asyncio
    async def test_an_existing_local_file_is_stored_and_listed_897(
        self, catalog: Path, flow_answers: list[Any], tmp_path: Path
    ) -> None:
        asset = resolve_asset("vid-media-alice-0", profile="alice", route=_ROUTE)
        written = tmp_path / "clip.mp4"
        written.write_bytes(MP4)
        record_local_file(asset, written, len(MP4))
        flow_answers.append(_flow_record(3))

        result = await check_media(media_id="vid-media-alice-0", profile="alice")

        assert result.local_state == "stored"
        assert result.local_files == (str(written),)

    @pytest.mark.asyncio
    async def test_an_image_is_refused_before_a_browser_opens_897(
        self, catalog: Path, flow_answers: list[Any]
    ) -> None:
        """Same rule as the download: `as29s` is a clip-route record (#877)."""
        with pytest.raises(ConfigurationError, match="877"):
            await check_media(media_id="img-media-alice-0-0", profile="alice")
        assert _Client.opened == 0

    @pytest.mark.asyncio
    async def test_an_id_under_two_profiles_is_the_shared_ambiguity_error_897(
        self, catalog: Path, flow_answers: list[Any]
    ) -> None:
        """Finding 6/7: the same error `data media` and `data download` raise, tagged
        with the `data media` route, and no browser."""
        with DataStore.open(catalog) as store:
            store.conn.execute(
                "INSERT INTO assets (id, profile_name, flow_project_id, flow_media_id, kind,"
                " status, created_at)"
                " VALUES ('dup', 'bob', 'flow-proj-bob-000', 'vid-media-alice-0', 'video',"
                " 'ready', '2026-09-17T00:00:00Z')"
            )
            store.conn.commit()

        with pytest.raises(DataStoreError, match="multiple profiles") as exc:
            await check_media(media_id="vid-media-alice-0", profile=None)
        assert exc.value.route == "data.media"
        assert _Client.opened == 0
