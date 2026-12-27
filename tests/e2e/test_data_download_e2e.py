"""Live proof that `gflow data download` recovers an already-generated clip (#865, #871).

**Why this can only be proved live.** The offline tests in
`tests/api/transports/test_migrated_recover.py` replay a scripted `batchexecute` frame,
so they assert our decoding of a shape we chose. What they cannot show is that Flow still
serves that shape: that opening `/project/<pid>/edit/<mid>` makes the app fetch the
clip's status at all, that the reply carries a signed `flow-content.google` URL rather
than the poster token, and that the bytes behind it are the original rather than one of
the transcodes Flow also serves for the same clip.

Spends **zero credits**: every asset it touches was generated and billed already. The
test picks an existing video from the local catalog — preferring one with no local file,
which is precisely the stranded state #865 reports — and proves it can be fetched.

Opt-in: ``-m e2e_data`` with ``GFLOW_CLI_E2E_PROFILE`` set.
`[[feedback-e2e-is-the-required-evidence-layer]]`
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sqlite3
from pathlib import Path

import pytest
from click.testing import CliRunner

from gflow_cli._cli_helpers import client_visibility
from gflow_cli.config import get_settings
from gflow_cli.data.queries import VideoRow, list_videos
from gflow_cli.data.repository import DataRepository
from gflow_cli.data.store import DataStore

pytestmark = [pytest.mark.e2e, pytest.mark.e2e_data]


@pytest.fixture
def real_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    """Read the user's actual catalog, not the per-test isolated one.

    ``tests/conftest.py::_isolate_settings`` redirects ``GFLOW_CLI_DB_PATH`` to a tmp
    file, and ``e2e_profile_dir`` restores only ``GFLOW_CLI_HOME``. Without this the
    lookup runs against an empty database and the test skips itself for "no catalogued
    videos" — a green run that verified nothing. Same idiom as
    ``test_asset_tagging_e2e``.
    """
    from gflow_cli.config import reset_settings

    monkeypatch.delenv("GFLOW_CLI_DB_PATH", raising=False)
    reset_settings()


@pytest.fixture
def catalog_copy(real_catalog: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A disposable copy of the user's catalog, for tests that record a download.

    Recording one supersedes the asset's other copies (#2060), so deleting the new row
    afterwards would not undo the change to the real catalog.
    """
    from gflow_cli.config import reset_settings

    test_db = tmp_path / "catalog.db"
    with (
        contextlib.closing(sqlite3.connect(get_settings().resolved_db_path())) as source,
        contextlib.closing(sqlite3.connect(test_db)) as target,
    ):
        source.backup(target)
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(test_db))
    reset_settings()
    return test_db


def _catalog_video(profile: str) -> VideoRow:
    """A real video row for *profile*, preferring a stranded one (no local file).

    `copy_count == 0` is the #865 state: the generation was billed, the clip is in the
    Flow project, and nothing is on disk. When no orphan exists the test still runs —
    re-fetching an already-downloaded clip exercises the identical path.
    """
    rows = list_videos(
        db_path=get_settings().resolved_db_path(), profile=profile, limit=200, offset=0
    )
    usable = [r for r in rows if r.project_id and r.status != "MEDIA_GENERATION_STATUS_FAILED"]
    if not usable:
        pytest.skip(f"no catalogued videos for profile {profile!r} to recover")
    return next((r for r in usable if r.copy_count == 0), usable[0])


async def test_download_recovers_a_billed_clip_and_records_it(
    e2e_profile_dir: Path, catalog_copy: Path, tmp_path: Path
) -> None:
    """The whole path: catalog row -> clip route -> signed URL -> verified bytes -> DB."""
    from gflow_cli.services.media_recovery import download_media

    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    row = _catalog_video(profile)

    result = await download_media(media_id=row.media_id, profile=profile, out_dir=tmp_path)

    assert result.media_id == row.media_id
    assert result.project_id == row.project_id
    # A workflow id only exists if a real status record came back off the wire — it is
    # not in the catalog for a stranded clip (measured: both #865 orphans had NULL).
    assert result.workflow_id, "no workflow id: the status record never arrived"

    written = result.path
    assert written.exists(), f"reported {written} but nothing was written"
    body = written.read_bytes()
    assert len(body) == result.bytes
    # The two checks that distinguish the asset from what else Flow will serve here:
    # `ftyp` rejects the poster JPEG, and the size rejects the 360p/720p transcodes.
    assert body[4:8] == b"ftyp", f"not an MP4: {body[:8].hex()}"
    assert len(body) > 100_000, f"implausibly small for an 8s clip: {len(body)} B"

    # The catalog must now know about the file, or `data list` keeps reporting
    # `copy_count: 0` for an asset that is on disk — the bug that hid the orphan.
    with DataStore.open(catalog_copy) as store:
        asset = DataRepository(store).get_asset_by_flow_media_id(profile, row.media_id)
    assert asset is not None
    recorded = {str(f.path) for f in asset.local_files if f.path is not None}
    assert str(written) in recorded, f"local_files has {recorded}, not {written}"


async def test_download_reports_an_unknown_media_id_as_a_catalog_miss(
    e2e_profile_dir: Path, real_catalog: None
) -> None:
    """An id with no catalog row fails before any browser work, with a typed error."""
    from gflow_cli.errors import DataStoreError
    from gflow_cli.services.media_recovery import download_media

    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    with pytest.raises(DataStoreError, match="No local media record found"):
        await download_media(
            media_id="00000000-0000-0000-0000-000000000000",
            profile=profile,
            out_dir=None,
        )


async def test_cli_download_settles_an_unfinished_catalog_record(
    e2e_profile_dir: Path, real_catalog: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The actual CLI recovers the configured finished clip and settles a disposable catalog."""
    from gflow_cli.cli import main

    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    project_id = os.environ.get("GFLOW_CLI_E2E_PROJECT", "").strip()
    media_id = os.environ.get("GFLOW_CLI_E2E_EXTEND_MEDIA", "").strip()
    if not project_id or not media_id:
        pytest.skip("set GFLOW_CLI_E2E_PROJECT and GFLOW_CLI_E2E_EXTEND_MEDIA to a finished clip")
    source_db = get_settings().resolved_db_path()
    test_db = tmp_path / "catalog.db"
    with (
        contextlib.closing(sqlite3.connect(source_db)) as source,
        contextlib.closing(sqlite3.connect(test_db)) as target,
    ):
        source.backup(target)
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(test_db))
    from gflow_cli.config import reset_settings

    reset_settings()
    with DataStore.open(test_db) as store:
        repo = DataRepository(store)
        asset = repo.get_asset_by_flow_media_id(profile, media_id)
        assert asset is not None, f"{media_id} is not catalogued for {profile}"
        assert asset.flow_project_id == project_id
        store.conn.execute("UPDATE assets SET status = 'pending' WHERE id = ?", (asset.id,))
        operation = repo.get_operation_for_output_asset(profile, media_id, None)
        assert operation is not None, f"{media_id} has no output operation"
        store.conn.execute(
            "UPDATE operations SET status = 'started', completed_at = NULL WHERE id = ?",
            (operation.id,),
        )
        store.conn.commit()

    result = await asyncio.to_thread(
        CliRunner().invoke,
        main,
        ["data", "download", media_id, "--profile", profile, "--out", str(tmp_path)],
    )
    assert result.exit_code == 0, result.output
    with DataStore.open(test_db) as store:
        repo = DataRepository(store)
        settled_asset = repo.get_asset_by_flow_media_id(profile, media_id)
        settled_operation = repo.get_operation_for_output_asset(profile, media_id, None)
    assert settled_asset is not None
    assert settled_asset.status == "MEDIA_GENERATION_STATUS_SUCCESSFUL"
    assert settled_asset.local_files
    assert settled_operation is not None
    assert settled_operation.status.value == "succeeded"


async def test_download_recovers_after_the_first_as29s_reply_body_is_evicted_1484(
    e2e_profile_dir: Path, catalog_copy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1484: when Chrome evicts the first route-load `as29s` body, `_await_signed_record`
    re-opens the clip route and recovers the MP4 at $0."""
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api._generated import Response

    from gflow_cli.services.media_recovery import download_media

    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    row = _catalog_video(profile)
    real_text = Response.text
    evicted = {"count": 0}

    async def text(self: Response) -> str:
        if "as29s" in self.url and evicted["count"] == 0:
            evicted["count"] += 1
            raise PlaywrightError(
                "Response.text: Protocol error (Network.getResponseBody): "
                "No data found for resource with given identifier"
            )
        return await real_text(self)

    monkeypatch.setattr(Response, "text", text)
    result = await download_media(media_id=row.media_id, profile=profile, out_dir=tmp_path)
    assert evicted["count"] == 1
    assert result.path.exists()
    body = result.path.read_bytes()
    assert body[4:8] == b"ftyp" and len(body) == result.bytes


async def test_a_lost_status_poll_settles_the_run_from_the_live_listing_1484(
    e2e_profile_dir: Path, real_catalog: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1484, generation path at $0: a finished, already-billed clip stands in for a run
    whose terminal status poll body Chrome evicted. The recovery must open the real
    project listing in a second tab, settle the run from it, and hand back a record with
    no listing URL, so the download takes the clip route (#948)."""
    import asyncio
    import time

    from gflow_cli.api.client import FlowApiClient
    from gflow_cli.api.transports import _mc_submit_observe as observe
    from gflow_cli.api.transports._mc_common import LISTING_RPC
    from gflow_cli.api.transports.batchexecute import generation_record
    from gflow_cli.api.transports.migrated_composer import MigratedComposer
    from gflow_cli.exceptions import WireFormatError

    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    row = _catalog_video(profile)
    assert row.project_id is not None
    monkeypatch.setattr(observe, "RESULT_URL_GRACE_S", 0.5)
    settings = get_settings()
    async with FlowApiClient(
        profile_dir=e2e_profile_dir, visibility=client_visibility(settings)
    ) as client:
        page = client._page  # noqa: SLF001 - the e2e drives the transport on the real page
        assert page is not None
        setup = await observe.read_project_listing(page, row.project_id, budget_s=60.0)
        if setup is None:
            pytest.skip("Flow did not answer the project listing; nothing to recover from")
        try:
            first = generation_record(LISTING_RPC, setup, media_id=row.media_id)
        except WireFormatError:
            pytest.skip(f"catalogued clip {row.media_id} is not in its project listing")
        if not first.is_done:
            pytest.skip(f"catalogued clip {row.media_id} is not done in its listing")
        loop = asyncio.get_running_loop()
        watch = observe._StatusWatch(  # noqa: SLF001
            loop.create_future(), loop.create_future(), {"id": first.workflow_id}
        )
        watch.status_lost.set()  # the terminal jwpduf body was evicted
        composer = MigratedComposer()
        reads: list[float] = []
        real_read = composer._read_listing  # noqa: SLF001

        async def counted(*args: object, **kw: float) -> object:
            reads.append(kw["budget_s"])
            return await real_read(*args, **kw)  # type: ignore[arg-type]

        monkeypatch.setattr(composer, "_read_listing", counted)
        rec = await observe._finish_submitted(  # noqa: SLF001
            composer,
            page,
            first=first,
            project_id=row.project_id,
            on_started=None,
            status_watch=watch,
            deadline=time.monotonic() + 120.0,
        )
    assert rec.workflow_id == first.workflow_id and rec.media_id == row.media_id
    assert rec.is_done and rec.video_url is None
    assert len(reads) == 1


@pytest.mark.e2e
@pytest.mark.e2e_data
async def test_download_preserves_earlier_version_2060(
    e2e_profile_dir: Path, real_catalog: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recover at zero credits without changing the real catalog or earlier bytes."""
    from gflow_cli.cli import main
    from gflow_cli.config import reset_settings
    from gflow_cli.services.media_recovery import record_local_file, resolve_asset

    profile = os.environ["GFLOW_CLI_E2E_PROFILE"].strip()
    row = _catalog_video(profile)
    test_db = tmp_path / "catalog.db"
    with (
        contextlib.closing(sqlite3.connect(get_settings().resolved_db_path())) as source,
        contextlib.closing(sqlite3.connect(test_db)) as target,
    ):
        source.backup(target)
    monkeypatch.setenv("GFLOW_CLI_DB_PATH", str(test_db))
    reset_settings()
    earlier = tmp_path / f"{row.media_id}.mp4"
    original = b"earlier local version"
    earlier.write_bytes(original)
    asset = resolve_asset(row.media_id, profile=profile, route="test")
    record_local_file(asset, earlier, len(original))
    result = await asyncio.to_thread(
        CliRunner().invoke,
        main,
        ["data", "download", row.media_id, "--profile", profile, "--out", str(tmp_path)],
    )
    assert result.exit_code == 0, result.output
    assert earlier.read_bytes() == original
    tagged = list(tmp_path.glob(f"{row.media_id}_*.mp4"))
    assert len(tagged) == 1
    assert tagged[0].read_bytes()[4:8] == b"ftyp"
    with DataStore.open(test_db) as store:
        rows = store.conn.execute(
            "SELECT path, superseded_at FROM local_files WHERE asset_id = ?", (asset.id,)
        ).fetchall()
    copies = {Path(r["path"]): r["superseded_at"] for r in rows}
    assert copies[earlier] is not None
    assert copies[tagged[0]] is None
